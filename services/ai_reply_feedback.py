"""Durable, tenant-scoped feedback workflow for delivered AI replies.

The workflow is deliberately conservative:

* feedback must point at an existing, delivered automatic reply;
* an incorrect reply creates only a candidate, never live FAQ knowledge;
* a human correction becomes a private FAQ candidate draft immediately;
* a passing, draft-bound manual review and an explicit approval are required;
* publication and rollback are versioned and protected against stale writes.

The module owns no global database singleton.  ``AIReplyFeedbackService`` accepts
the existing DBManager-shaped object (``conn`` plus ``lock``), which keeps tests
isolated and gives ``reply_server`` a small install seam.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from difflib import SequenceMatcher
import hashlib
import json
import re
import sqlite3
import time
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence


class FeedbackError(RuntimeError):
    """Base error for the reply-feedback workflow."""


class FeedbackValidationError(FeedbackError):
    """The caller supplied invalid or ineligible input."""


class FeedbackNotFoundError(FeedbackError):
    """A resource is missing or outside the caller's tenant."""


class FeedbackConflictError(FeedbackError):
    """The workflow state changed and the requested write is stale."""


class FeedbackSchemaError(FeedbackError):
    """The feedback migration has not been installed."""


FEEDBACK_VERDICTS = frozenset({"helpful", "incorrect"})
FEEDBACK_REASON_CATEGORIES = frozenset(
    {
        "helpful",
        "repeated_followup",
        "omission",
        "factual_error",
        "unnecessary_order_block",
        "seller_correction",
    }
)
CANDIDATE_STATES = frozenset(
    {"proposed", "draft", "approved", "rejected", "published", "rolled_back"}
)
AUTOMATIC_REPLY_SOURCES = frozenset({"assistant_generated", "keyword"})
DELIVERED_REPLY_STATES = frozenset({"succeeded"})

_EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
_LONG_NUMBER_RE = re.compile(r"(?<!\d)\d{12,}(?!\d)")
_SECRET_VALUE_RE = re.compile(
    r"(?i)(密码|口令|验证码|api[_\s-]?key|access[_\s-]?token|token|secret|cookie)"
    r"\s*[:：=]\s*([^\s,，;；]{3,})"
)
_CASE_SPECIFIC_RE = re.compile(
    r"(?:我的|我这边|我这个|本人|你的|您这边|你这边|这笔|该笔|这个订单|这张订单)"
    r".{0,12}(?:邮箱|订单|余额|点数|积分|额度|账号|账户|付款|退款)|"
    r"(?:我的|我这边|本人).{0,10}(?:收到|到账|付款|退款|邀请|兑换)|"
    r"订单号|单号|\[(?:邮箱|手机号|编号|订单号|买家标识|私人数值)\]",
    re.IGNORECASE,
)
_AMBIGUOUS_SHORT_RE = re.compile(
    r"^(?:还)?(?:有|没有|没|是|不是|可以|不可以|能|不能)(?:吗|么|嘛|呢)?[？?。！!]*$|"
    r"^(?:还是)?(?:有|没有|没)(?:吗|么|嘛|呢)?[？?。！!]*$"
)

_SCHEMA_TABLES = (
    "ai_reply_feedback",
    "ai_reply_feedback_candidates",
    "ai_reply_feedback_evaluations",
    "ai_reply_feedback_versions",
)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _parse_json(raw: Any, fallback: Any) -> Any:
    try:
        value = json.loads(str(raw or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback
    return value


def _normalized_text(value: Any) -> str:
    return " ".join(str(value or "").strip().split())


def _text_hash(value: Any) -> str:
    return hashlib.sha256(_normalized_text(value).encode("utf-8")).hexdigest()


def _payload_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _bounded_text(
    value: Any,
    *,
    label: str,
    maximum: int,
    required: bool = False,
) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise FeedbackValidationError(f"{label}不能为空")
    if len(text) > maximum:
        raise FeedbackValidationError(f"{label}不能超过 {maximum} 个字符")
    return text


def _redact_reusable_text(
    value: Any,
    *,
    context_values: Sequence[Sequence[str]] = (),
) -> tuple[str, List[str]]:
    """Remove source-case identifiers before text can become reusable knowledge."""

    text = str(value or "").strip()
    redactions: List[str] = []

    def replace_pattern(pattern: re.Pattern[str], placeholder: str, label: str) -> None:
        nonlocal text
        updated, count = pattern.subn(placeholder, text)
        if count:
            redactions.append(label)
            text = updated

    replace_pattern(_EMAIL_RE, "[邮箱]", "email")
    replace_pattern(_PHONE_RE, "[手机号]", "phone")

    def secret_replacement(match: re.Match[str]) -> str:
        redactions.append("secret")
        return f"{match.group(1)}：[敏感信息]"

    text = _SECRET_VALUE_RE.sub(secret_replacement, text)
    replace_pattern(_LONG_NUMBER_RE, "[编号]", "long_number")

    for pair in context_values:
        if len(pair) < 2:
            continue
        label = str(pair[0] or "identifier")
        raw = str(pair[1] or "").strip()
        if len(raw) < 4 or raw not in text:
            continue
        text = text.replace(raw, f"[{label}]")
        redactions.append(label)

    return text.strip(), sorted(set(redactions))


def _has_reusable_substance(value: str) -> bool:
    without_placeholders = re.sub(r"\[[^\]]+\]", "", str(value or ""))
    return bool(without_placeholders.strip(" ，。！？；：,.!?;:-_"))


def _knowledge_version_from_metadata(raw: Any) -> int:
    """Return only the version captured when the reply was generated.

    Feedback must never consult today's published knowledge version because that
    would rewrite history when a product profile changes after the reply.
    """

    metadata = _parse_json(raw, {})
    if not isinstance(metadata, Mapping):
        return 0
    candidates = [
        metadata.get("knowledge_version"),
        metadata.get("item_knowledge_version"),
    ]
    knowledge = metadata.get("knowledge")
    if isinstance(knowledge, Mapping):
        candidates.append(knowledge.get("version"))
    for value in candidates:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        try:
            version = int(value)
        except (TypeError, ValueError):
            continue
        if version >= 0:
            return version
    return 0


def _redact_context_text(
    value: Any,
    *,
    context_values: Sequence[Sequence[str]] = (),
) -> tuple[str, List[str]]:
    """Redact review context more aggressively than reusable FAQ copy.

    Historical dialogue is useful to a reviewer, but a buyer's private balance,
    points or quota amount is case evidence rather than reusable product
    knowledge.  Keep the semantic cue while removing the personal number.
    """

    text, redactions = _redact_reusable_text(value, context_values=context_values)
    private_patterns = (
        re.compile(
            r"((?:我(?:的|这边)?|本人|自己|账号|账户|当前|现在|目前).{0,10}"
            r"(?:余额|点数|积分|额度)(?:为|是|有|剩余|显示)?\s*)\d+(?:\.\d+)?",
            re.IGNORECASE,
        ),
        re.compile(
            r"((?:余额|点数|积分|额度)(?:为|是|有|剩余|显示)?\s*)\d+(?:\.\d+)?"
            r"(?=.{0,8}(?:我|本人|自己|账号|账户|当前|现在|目前|$))",
            re.IGNORECASE,
        ),
    )
    for pattern in private_patterns:
        updated, count = pattern.subn(r"\1[私人数值]", text)
        if count:
            text = updated
            redactions.append("private_account_value")
    return text.strip(), sorted(set(redactions))


def _question_key(value: Any) -> str:
    return re.sub(r"[\W_]+", "", str(value or "").lower(), flags=re.UNICODE)


def _question_similarity(left: Any, right: Any) -> float:
    first = _question_key(left)
    second = _question_key(right)
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    return float(SequenceMatcher(None, first, second).ratio())


def _selected_order_from_metadata(raw: Any) -> str:
    metadata = _parse_json(raw, {})
    if not isinstance(metadata, Mapping):
        return ""
    for key in ("selected_order_id", "resolved_order_id", "order_id"):
        value = str(metadata.get(key) or "").strip()
        if value:
            return value
    return ""


def _reply_to_record_id_from_metadata(raw: Any) -> Optional[int]:
    metadata = _parse_json(raw, {})
    if not isinstance(metadata, Mapping):
        return None
    try:
        value = int(metadata.get("reply_to_record_id") or 0)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _generic_knowledge_eligibility(question: str, redactions: Sequence[str]) -> tuple[bool, List[str]]:
    reasons: List[str] = []
    normalized = _normalized_text(question)
    compact = re.sub(r"\s+", "", normalized)
    if len(compact) <= 8 and _AMBIGUOUS_SHORT_RE.fullmatch(compact):
        reasons.append("ambiguous_short_question")
    # Product vocabulary is not private data. Distinguish a reusable rule such
    # as "余额为0时检查邀请页面" from a customer's current balance statement.
    conditional_rule = bool(
        re.search(r"如果|若|当.{0,40}时|(?:余额|点数|积分|额度).{0,12}(?:时|的话)", normalized)
        and not re.search(r"我的|我这边|本人|现已", normalized)
    )
    if _CASE_SPECIFIC_RE.search(normalized) and not conditional_rule:
        reasons.append("case_specific_state")
    if "private_account_value" in redactions and not conditional_rule:
        reasons.append("case_specific_state")
    if any(value in {"email", "phone", "long_number", "订单号", "买家标识", "secret"} for value in redactions):
        reasons.append("case_identifier_redacted")
    return not reasons, reasons


def _row_dict(cursor: sqlite3.Cursor, row: Optional[Sequence[Any]]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    names = [str(column[0]) for column in cursor.description or ()]
    return dict(zip(names, row))


def migrate(cursor: sqlite3.Cursor, _db_path: str = "") -> None:
    """Create the feedback workflow tables.

    This function intentionally follows the repository migration callable
    signature ``(cursor, db_path)``.  It does not commit; MigrationRunner owns
    the surrounding transaction.
    """

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_reply_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            cookie_id TEXT NOT NULL,
            reply_id INTEGER NOT NULL,
            question_id INTEGER NOT NULL,
            chat_id TEXT NOT NULL,
            buyer_user_id TEXT NOT NULL DEFAULT '',
            item_id TEXT NOT NULL,
            order_id TEXT,
            reply_source TEXT NOT NULL,
            reply_delivery_state TEXT NOT NULL,
            reply_event_hash TEXT NOT NULL DEFAULT '',
            reply_metadata_hash TEXT NOT NULL DEFAULT '',
            question_link_type TEXT NOT NULL DEFAULT 'preceding'
                CHECK(question_link_type IN ('explicit', 'preceding')),
            reply_content_hash TEXT NOT NULL,
            question_content_hash TEXT NOT NULL,
            item_knowledge_version INTEGER NOT NULL DEFAULT 0
                CHECK(item_knowledge_version >= 0),
            verdict TEXT NOT NULL CHECK(verdict IN ('helpful', 'incorrect')),
            reason_category TEXT NOT NULL DEFAULT 'helpful',
            correction_text TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(owner_user_id, reply_id),
            FOREIGN KEY(owner_user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(cookie_id) REFERENCES cookies(id) ON DELETE CASCADE,
            FOREIGN KEY(reply_id) REFERENCES ai_conversations(id) ON DELETE CASCADE,
            FOREIGN KEY(question_id) REFERENCES ai_conversations(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute("PRAGMA table_info(ai_reply_feedback)")
    feedback_columns = {str(row[1]) for row in cursor.fetchall()}
    for column_name, column_sql in (
        ("reply_event_hash", "TEXT NOT NULL DEFAULT ''"),
        ("reply_metadata_hash", "TEXT NOT NULL DEFAULT ''"),
        (
            "question_link_type",
            "TEXT NOT NULL DEFAULT 'preceding' "
            "CHECK(question_link_type IN ('explicit', 'preceding'))",
        ),
        ("reason_category", "TEXT NOT NULL DEFAULT 'helpful'"),
    ):
        if column_name not in feedback_columns:
            cursor.execute(
                f"ALTER TABLE ai_reply_feedback ADD COLUMN {column_name} {column_sql}"
            )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_reply_feedback_owner_time
        ON ai_reply_feedback(owner_user_id, created_at DESC, id DESC)
        """
    )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_reply_feedback_reply
        ON ai_reply_feedback(cookie_id, reply_id)
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_reply_feedback_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            feedback_id INTEGER NOT NULL UNIQUE,
            cookie_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            question_id INTEGER NOT NULL,
            source_reply_id INTEGER NOT NULL,
            item_knowledge_version INTEGER NOT NULL DEFAULT 0
                CHECK(item_knowledge_version >= 0),
            question_text TEXT NOT NULL,
            suggested_correction TEXT NOT NULL,
            candidate_kind TEXT NOT NULL DEFAULT 'correction',
            reason_category TEXT NOT NULL DEFAULT 'seller_correction',
            generic_knowledge_eligible INTEGER NOT NULL DEFAULT 1
                CHECK(generic_knowledge_eligible IN (0, 1)),
            state TEXT NOT NULL DEFAULT 'proposed'
                CHECK(state IN (
                    'proposed', 'draft', 'approved', 'rejected',
                    'published', 'rolled_back'
                )),
            target_mode TEXT NOT NULL DEFAULT 'create'
                CHECK(target_mode IN ('create', 'update')),
            faq_entry_id INTEGER,
            draft_question TEXT NOT NULL DEFAULT '',
            draft_phrasings_json TEXT NOT NULL DEFAULT '[]',
            draft_intent TEXT NOT NULL DEFAULT 'default',
            draft_answers_json TEXT NOT NULL DEFAULT '{}',
            draft_evidence_json TEXT NOT NULL DEFAULT '{}',
            draft_hash TEXT NOT NULL DEFAULT '',
            base_faq_hash TEXT NOT NULL DEFAULT '',
            review_confirmation_hash TEXT NOT NULL DEFAULT '',
            review_confirmation_by_user_id INTEGER,
            review_confirmation_at REAL,
            approved_evaluation_id INTEGER,
            drafted_by_user_id INTEGER,
            drafted_at REAL,
            reviewed_by_user_id INTEGER,
            reviewed_at REAL,
            published_by_user_id INTEGER,
            published_at REAL,
            published_version_id INTEGER,
            rejection_reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            FOREIGN KEY(owner_user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(feedback_id) REFERENCES ai_reply_feedback(id) ON DELETE CASCADE,
            FOREIGN KEY(cookie_id) REFERENCES cookies(id) ON DELETE CASCADE,
            FOREIGN KEY(question_id) REFERENCES ai_conversations(id) ON DELETE CASCADE,
            FOREIGN KEY(source_reply_id) REFERENCES ai_conversations(id) ON DELETE CASCADE,
            FOREIGN KEY(faq_entry_id) REFERENCES ai_faq_entries(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute("PRAGMA table_info(ai_reply_feedback_candidates)")
    candidate_columns = {str(row[1]) for row in cursor.fetchall()}
    for column_name, column_sql in (
        ("candidate_kind", "TEXT NOT NULL DEFAULT 'correction'"),
        ("reason_category", "TEXT NOT NULL DEFAULT 'seller_correction'"),
        (
            "generic_knowledge_eligible",
            "INTEGER NOT NULL DEFAULT 1 CHECK(generic_knowledge_eligible IN (0, 1))",
        ),
        ("review_confirmation_hash", "TEXT NOT NULL DEFAULT ''"),
        ("review_confirmation_by_user_id", "INTEGER"),
        ("review_confirmation_at", "REAL"),
    ):
        if column_name not in candidate_columns:
            cursor.execute(
                f"ALTER TABLE ai_reply_feedback_candidates ADD COLUMN {column_name} {column_sql}"
            )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_reply_feedback_candidates_queue
        ON ai_reply_feedback_candidates(
            owner_user_id, cookie_id, state, updated_at DESC, id DESC
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_reply_feedback_evaluations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            candidate_id INTEGER NOT NULL,
            owner_user_id INTEGER NOT NULL,
            suite_name TEXT NOT NULL,
            dataset_version TEXT NOT NULL,
            review_mode TEXT NOT NULL DEFAULT 'manual_review'
                CHECK(review_mode = 'manual_review'),
            evidence_json TEXT NOT NULL,
            case_count INTEGER NOT NULL CHECK(case_count > 0),
            passed_count INTEGER NOT NULL CHECK(passed_count >= 0),
            failed_count INTEGER NOT NULL CHECK(failed_count >= 0),
            passed INTEGER NOT NULL CHECK(passed IN (0, 1)),
            candidate_draft_hash TEXT NOT NULL,
            recorded_by_user_id INTEGER NOT NULL,
            created_at REAL NOT NULL,
            FOREIGN KEY(candidate_id)
                REFERENCES ai_reply_feedback_candidates(id) ON DELETE CASCADE,
            FOREIGN KEY(owner_user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(recorded_by_user_id) REFERENCES users(id) ON DELETE RESTRICT
        )
        """
    )
    cursor.execute("PRAGMA table_info(ai_reply_feedback_evaluations)")
    evaluation_columns = {str(row[1]) for row in cursor.fetchall()}
    if "review_mode" not in evaluation_columns:
        cursor.execute(
            "ALTER TABLE ai_reply_feedback_evaluations "
            "ADD COLUMN review_mode TEXT NOT NULL DEFAULT 'manual_review' "
            "CHECK(review_mode = 'manual_review')"
        )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_reply_feedback_evaluations_candidate
        ON ai_reply_feedback_evaluations(candidate_id, created_at DESC, id DESC)
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_reply_feedback_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            cookie_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            faq_entry_id INTEGER NOT NULL,
            candidate_id INTEGER,
            version_no INTEGER NOT NULL CHECK(version_no > 0),
            action TEXT NOT NULL CHECK(action IN ('publish', 'rollback')),
            parent_version_id INTEGER,
            rollback_of_version_id INTEGER,
            previous_snapshot_json TEXT NOT NULL,
            applied_snapshot_json TEXT NOT NULL,
            draft_hash TEXT NOT NULL DEFAULT '',
            evaluation_id INTEGER,
            reviewed_by_user_id INTEGER,
            performed_by_user_id INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0, 1)),
            created_at REAL NOT NULL,
            UNIQUE(owner_user_id, faq_entry_id, version_no),
            FOREIGN KEY(owner_user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(cookie_id) REFERENCES cookies(id) ON DELETE CASCADE,
            FOREIGN KEY(faq_entry_id) REFERENCES ai_faq_entries(id) ON DELETE CASCADE,
            FOREIGN KEY(candidate_id)
                REFERENCES ai_reply_feedback_candidates(id) ON DELETE SET NULL,
            FOREIGN KEY(parent_version_id)
                REFERENCES ai_reply_feedback_versions(id) ON DELETE SET NULL,
            FOREIGN KEY(rollback_of_version_id)
                REFERENCES ai_reply_feedback_versions(id) ON DELETE SET NULL,
            FOREIGN KEY(evaluation_id)
                REFERENCES ai_reply_feedback_evaluations(id) ON DELETE SET NULL,
            FOREIGN KEY(performed_by_user_id) REFERENCES users(id) ON DELETE RESTRICT
        )
        """
    )
    cursor.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_reply_feedback_versions_active
        ON ai_reply_feedback_versions(owner_user_id, faq_entry_id)
        WHERE is_active = 1
        """
    )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_reply_feedback_versions_history
        ON ai_reply_feedback_versions(
            owner_user_id, cookie_id, item_id, created_at DESC, id DESC
        )
        """
    )


def install_schema(connection: sqlite3.Connection) -> None:
    """Install the schema on an isolated/test connection."""

    cursor = connection.cursor()
    migrate(cursor, "")
    connection.commit()


class AIReplyFeedbackService:
    """Tenant-scoped reply feedback, review, publication and rollback service."""

    def __init__(self, db: Any):
        self.db = db
        self.conn: sqlite3.Connection = db.conn
        self.lock = getattr(db, "lock", None)

    def _lock_context(self):
        return self.lock if self.lock is not None else nullcontext()

    def _ensure_schema(self) -> None:
        with self._lock_context():
            found = {
                str(row[0])
                for row in self.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name IN (?, ?, ?, ?)",
                    _SCHEMA_TABLES,
                ).fetchall()
            }
        if found != set(_SCHEMA_TABLES):
            raise FeedbackSchemaError("AI回复反馈功能尚未完成数据库迁移")

    @contextmanager
    def _write(self):
        self._ensure_schema()
        with self._lock_context():
            nested = bool(self.conn.in_transaction)
            savepoint = f"reply_feedback_{uuid.uuid4().hex}" if nested else ""
            cursor = self.conn.cursor()
            try:
                if nested:
                    cursor.execute(f"SAVEPOINT {savepoint}")
                else:
                    cursor.execute("BEGIN IMMEDIATE")
                yield cursor
                if nested:
                    cursor.execute(f"RELEASE SAVEPOINT {savepoint}")
                else:
                    self.conn.commit()
            except Exception:
                if nested:
                    try:
                        cursor.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    finally:
                        cursor.execute(f"RELEASE SAVEPOINT {savepoint}")
                else:
                    self.conn.rollback()
                raise

    def _fetchone(
        self,
        sql: str,
        params: Sequence[Any] = (),
    ) -> Optional[Dict[str, Any]]:
        self._ensure_schema()
        with self._lock_context():
            cursor = self.conn.execute(sql, tuple(params))
            return _row_dict(cursor, cursor.fetchone())

    def _fetchall(
        self,
        sql: str,
        params: Sequence[Any] = (),
    ) -> List[Dict[str, Any]]:
        self._ensure_schema()
        with self._lock_context():
            cursor = self.conn.execute(sql, tuple(params))
            return [
                value
                for row in cursor.fetchall()
                if (value := _row_dict(cursor, row)) is not None
            ]

    @staticmethod
    def _faq_snapshot_from_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "id": int(row["id"]),
            "cookie_id": str(row["cookie_id"]),
            "item_id": str(row.get("item_id") or ""),
            "question": str(row.get("question") or ""),
            "phrasings": _parse_json(row.get("phrasings_json"), []),
            "intent": str(row.get("intent") or "default"),
            "answers": _parse_json(row.get("answers_json"), {}),
            "status": str(row.get("status") or "draft"),
            "source": str(row.get("source") or ""),
            "evidence": _parse_json(row.get("evidence_json"), {}),
            "hit_count": int(row.get("hit_count") or 0),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "published_at": row.get("published_at"),
        }

    @classmethod
    def _faq_hash(cls, snapshot: Mapping[str, Any]) -> str:
        return _payload_hash(
            {
                "cookie_id": str(snapshot.get("cookie_id") or ""),
                "item_id": str(snapshot.get("item_id") or ""),
                "question": str(snapshot.get("question") or ""),
                "phrasings": list(snapshot.get("phrasings") or []),
                "intent": str(snapshot.get("intent") or "default"),
                "answers": dict(snapshot.get("answers") or {}),
                "status": str(snapshot.get("status") or "draft"),
                "source": str(snapshot.get("source") or ""),
                "evidence": dict(snapshot.get("evidence") or {}),
                "published_at": snapshot.get("published_at"),
            }
        )

    @classmethod
    def _faq_snapshot(
        cls,
        cursor: sqlite3.Cursor,
        faq_entry_id: int,
        cookie_id: str,
        item_id: str,
    ) -> Optional[Dict[str, Any]]:
        cursor.execute(
            """
            SELECT id, cookie_id, item_id, question, phrasings_json, intent,
                   answers_json, status, source, evidence_json, hit_count,
                   created_at, updated_at, published_at
            FROM ai_faq_entries
            WHERE id = ? AND cookie_id = ? AND item_id = ?
            """,
            (int(faq_entry_id), str(cookie_id), str(item_id)),
        )
        row = _row_dict(cursor, cursor.fetchone())
        return cls._faq_snapshot_from_row(row) if row else None

    @staticmethod
    def _draft_payload(
        question: str,
        phrasings: Sequence[str],
        intent: str,
        answers: Mapping[str, str],
        evidence: Mapping[str, Any],
    ) -> Dict[str, Any]:
        return {
            "question": question,
            "phrasings": list(phrasings),
            "intent": intent,
            "answers": dict(answers),
            "evidence": dict(evidence),
        }

    @staticmethod
    def _normalize_phrasings(values: Optional[Iterable[Any]]) -> List[str]:
        normalized: List[str] = []
        for raw in values or ():
            text = _bounded_text(raw, label="相似问法", maximum=500)
            if text and text not in normalized:
                normalized.append(text)
            if len(normalized) > 20:
                raise FeedbackValidationError("相似问法最多 20 条")
        return normalized

    @staticmethod
    def _normalize_answers(
        answers: Optional[Mapping[Any, Any]],
        answer: Any = "",
    ) -> Dict[str, str]:
        source: Mapping[Any, Any]
        if answers:
            source = answers
        elif str(answer or "").strip():
            source = {"*": answer}
        else:
            source = {}
        normalized: Dict[str, str] = {}
        for raw_key, raw_value in source.items():
            key = _bounded_text(raw_key, label="答案阶段", maximum=64, required=True)
            value = _bounded_text(raw_value, label="FAQ答案", maximum=3000, required=True)
            normalized[key] = value
        if not normalized:
            raise FeedbackValidationError("至少填写一个FAQ答案")
        if len(normalized) > 20:
            raise FeedbackValidationError("FAQ答案阶段最多 20 个")
        return normalized

    @staticmethod
    def _candidate_from_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        result = dict(row)
        for key in ("id", "owner_user_id", "feedback_id", "question_id", "source_reply_id"):
            if result.get(key) is not None:
                result[key] = int(result[key])
        for key in (
            "faq_entry_id",
            "approved_evaluation_id",
            "drafted_by_user_id",
            "reviewed_by_user_id",
            "published_by_user_id",
            "published_version_id",
            "review_confirmation_by_user_id",
        ):
            if result.get(key) is not None:
                result[key] = int(result[key])
        result["item_knowledge_version"] = int(result.get("item_knowledge_version") or 0)
        result["generic_knowledge_eligible"] = bool(result.get("generic_knowledge_eligible", 1))
        result["draft_phrasings"] = _parse_json(result.pop("draft_phrasings_json", "[]"), [])
        result["draft_answers"] = _parse_json(result.pop("draft_answers_json", "{}"), {})
        result["draft_evidence"] = _parse_json(result.pop("draft_evidence_json", "{}"), {})
        return result

    @staticmethod
    def _feedback_from_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        result = dict(row)
        for key in ("id", "owner_user_id", "reply_id", "question_id"):
            result[key] = int(result[key])
        result["item_knowledge_version"] = int(result.get("item_knowledge_version") or 0)
        for key in (
            "reply_content_hash",
            "question_content_hash",
            "reply_event_hash",
            "reply_metadata_hash",
        ):
            result.pop(key, None)
        return result

    @staticmethod
    def _evaluation_from_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        result = dict(row)
        for key in (
            "id",
            "candidate_id",
            "owner_user_id",
            "case_count",
            "passed_count",
            "failed_count",
            "recorded_by_user_id",
        ):
            result[key] = int(result[key])
        result["passed"] = bool(result.get("passed"))
        result["evidence"] = _parse_json(result.pop("evidence_json", "{}"), {})
        return result

    @staticmethod
    def _version_from_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        result = dict(row)
        for key in (
            "id",
            "owner_user_id",
            "faq_entry_id",
            "version_no",
            "performed_by_user_id",
        ):
            result[key] = int(result[key])
        for key in (
            "candidate_id",
            "parent_version_id",
            "rollback_of_version_id",
            "evaluation_id",
            "reviewed_by_user_id",
        ):
            if result.get(key) is not None:
                result[key] = int(result[key])
        result["is_active"] = bool(result.get("is_active"))
        result["previous_snapshot"] = _parse_json(
            result.pop("previous_snapshot_json", "{}"), {}
        )
        result["applied_snapshot"] = _parse_json(
            result.pop("applied_snapshot_json", "{}"), {}
        )
        result["can_rollback"] = bool(result["is_active"] and result.get("action") == "publish")
        return result

    def _owned_candidate(
        self,
        cursor: sqlite3.Cursor,
        owner_user_id: int,
        candidate_id: int,
    ) -> Dict[str, Any]:
        cursor.execute(
            "SELECT * FROM ai_reply_feedback_candidates "
            "WHERE id = ? AND owner_user_id = ?",
            (int(candidate_id), int(owner_user_id)),
        )
        row = _row_dict(cursor, cursor.fetchone())
        if not row:
            raise FeedbackNotFoundError("反馈候选不存在")
        self._assert_cookie_owner(cursor, owner_user_id, str(row['cookie_id']))
        return row

    @staticmethod
    def _assert_cookie_owner(
        cursor: sqlite3.Cursor,
        owner_user_id: int,
        cookie_id: str,
    ) -> None:
        cursor.execute(
            "SELECT 1 FROM cookies WHERE id = ? AND user_id = ? LIMIT 1",
            (str(cookie_id), int(owner_user_id)),
        )
        if not cursor.fetchone():
            raise FeedbackNotFoundError("账号不存在或已不属于当前用户")

    @staticmethod
    def _context_evidence(
        cursor: sqlite3.Cursor,
        *,
        cookie_id: str,
        chat_id: str,
        buyer_id: str,
        item_id: str,
        reply_id: int,
        reply_created_at: Any,
        context_values: Sequence[Sequence[str]],
        limit: int = 12,
    ) -> List[Dict[str, Any]]:
        """Return bounded, redacted dialogue that existed before the rated reply."""

        cursor.execute("PRAGMA table_info(ai_conversations)")
        columns = {str(row[1]) for row in cursor.fetchall()}
        metadata_expr = "metadata_json" if "metadata_json" in columns else "'{}'"
        cursor.execute(
            f"""
            SELECT id, chat_id, user_id, role, content, source, delivery_state,
                   created_at, {metadata_expr} AS metadata_json
            FROM ai_conversations
            WHERE cookie_id = ? AND item_id = ? AND id < ?
              AND created_at <= ?
              AND source IN ('buyer','assistant_generated','keyword','system','seller_human')
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (
                str(cookie_id),
                str(item_id),
                int(reply_id),
                reply_created_at,
                max(1, min(int(limit), 30)),
            ),
        )
        rows = [_row_dict(cursor, row) for row in cursor.fetchall()]
        result: List[Dict[str, Any]] = []
        for row in reversed([value for value in rows if value]):
            source = str(row.get("source") or "")
            row_user = str(row.get("user_id") or "")
            row_chat = str(row.get("chat_id") or "")
            metadata = _parse_json(row.get("metadata_json"), {})
            metadata_buyer = (
                str(metadata.get("buyer_id") or "") if isinstance(metadata, Mapping) else ""
            )
            if source == "buyer" and row_user != str(buyer_id):
                continue
            if metadata_buyer and metadata_buyer != str(buyer_id):
                continue
            if source != "buyer" and not (
                metadata_buyer == str(buyer_id) or row_user == str(buyer_id)
            ):
                # A chat id cannot override an unknown or different recipient.
                # Old seller rows without a proven buyer link stay out of the
                # reusable-case evidence, even when they share the chat id.
                continue
            if source != "buyer" and str(row.get("delivery_state") or "") not in {
                "succeeded",
                "received",
            }:
                continue
            safe_text, redactions = _redact_context_text(
                row.get("content"),
                context_values=context_values,
            )
            if not safe_text:
                continue
            result.append(
                {
                    "record_id": int(row["id"]),
                    "same_chat": row_chat == str(chat_id),
                    "role": "buyer" if source == "buyer" else "assistant",
                    "content": safe_text[:800],
                    "source": source,
                    "delivery_state": str(row.get("delivery_state") or ""),
                    "created_at": row.get("created_at"),
                    "redactions": redactions,
                }
            )
        return result[-max(1, min(int(limit), 30)) :]

    @staticmethod
    def _conflict_preview(value: Any, maximum: int = 300) -> str:
        text, _ = _redact_context_text(value)
        return text[:maximum]

    @classmethod
    def _review_conflicts(
        cls,
        cursor: sqlite3.Cursor,
        *,
        owner_user_id: int,
        cookie_id: str,
        item_id: str,
        question: str,
        phrasings: Sequence[str] = (),
        candidate_id: Optional[int] = None,
        target_faq_entry_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Surface textual overlap for review without making a semantic judgement."""

        targets = [
            text
            for text in [str(question or "").strip(), *[str(v or "").strip() for v in phrasings]]
            if text
        ]
        if not targets:
            return []

        def relation_for(source_values: Sequence[str]):
            best_score = 0.0
            best_target = ""
            best_source = ""
            for target in targets:
                for source_text in source_values:
                    score = _question_similarity(target, source_text)
                    if score > best_score:
                        best_score = score
                        best_target = target
                        best_source = source_text
            if best_score >= 0.999999:
                return "duplicate", best_score, best_target, best_source
            if best_score >= 0.60:
                return "potential_conflict", best_score, best_target, best_source
            return "", best_score, best_target, best_source

        records: List[Dict[str, Any]] = []
        cursor.execute(
            """
            SELECT id, question, phrasings_json, answers_json, status, source
            FROM ai_faq_entries
            WHERE cookie_id = ? AND item_id = ? AND status IN ('draft','published')
            ORDER BY id ASC
            """,
            (str(cookie_id), str(item_id)),
        )
        for row in cursor.fetchall():
            faq_id = int(row[0])
            source_values = [str(row[1] or "")]
            source_values.extend(
                str(value or "") for value in _parse_json(row[2], []) if str(value or "").strip()
            )
            relation, score, matched_target, matched_source = relation_for(source_values)
            if not relation:
                continue
            answers = _parse_json(row[3], {})
            answer_preview = ""
            if isinstance(answers, Mapping):
                answer_preview = next(
                    (cls._conflict_preview(value) for value in answers.values() if str(value or "").strip()),
                    "",
                )
            records.append(
                {
                    "relation": relation,
                    "source_type": "faq",
                    "source_id": faq_id,
                    "source_state": str(row[4] or ""),
                    "source_origin": str(row[5] or ""),
                    "source_content_hash": _payload_hash(
                        {
                            "question": str(row[1] or ""),
                            "phrasings": _parse_json(row[2], []),
                            "answers": answers,
                            "status": str(row[4] or ""),
                        }
                    ),
                    "is_update_target": bool(
                        target_faq_entry_id is not None
                        and faq_id == int(target_faq_entry_id)
                    ),
                    "matched_draft_text": cls._conflict_preview(matched_target),
                    "matched_existing_text": cls._conflict_preview(matched_source),
                    "answer_preview": answer_preview,
                    "similarity": round(score, 4),
                    "match_method": "normalized_sequence_similarity",
                    "potential_conflict_threshold": 0.60,
                    "semantic_status": "not_adjudicated",
                    "manual_confirmation_required": True,
                }
            )

        candidate_params: List[Any] = [int(owner_user_id), str(cookie_id), str(item_id)]
        candidate_where = [
            "owner_user_id = ?",
            "cookie_id = ?",
            "item_id = ?",
            "state NOT IN ('rejected','rolled_back')",
        ]
        if candidate_id is not None:
            candidate_where.append("id <> ?")
            candidate_params.append(int(candidate_id))
        cursor.execute(
            "SELECT id, question_text, draft_question, draft_phrasings_json, "
            "suggested_correction, draft_answers_json, state FROM ai_reply_feedback_candidates "
            f"WHERE {' AND '.join(candidate_where)} ORDER BY id ASC",
            tuple(candidate_params),
        )
        for row in cursor.fetchall():
            source_values = [str(row[2] or row[1] or "")]
            source_values.extend(
                str(value or "") for value in _parse_json(row[3], []) if str(value or "").strip()
            )
            relation, score, matched_target, matched_source = relation_for(source_values)
            if not relation:
                continue
            answers = _parse_json(row[5], {})
            answer_preview = ""
            if isinstance(answers, Mapping):
                answer_preview = next(
                    (cls._conflict_preview(value) for value in answers.values() if str(value or "").strip()),
                    "",
                )
            if not answer_preview:
                answer_preview = cls._conflict_preview(row[4])
            records.append(
                {
                    "relation": relation,
                    "source_type": "candidate",
                    "source_id": int(row[0]),
                    "source_state": str(row[6] or ""),
                    "source_origin": "reply_feedback",
                    "is_update_target": False,
                    "source_content_hash": _payload_hash(
                        {
                            "question": str(row[2] or row[1] or ""),
                            "phrasings": _parse_json(row[3], []),
                            "correction": str(row[4] or ""),
                            "answers": answers,
                            "state": str(row[6] or ""),
                        }
                    ),
                    "matched_draft_text": cls._conflict_preview(matched_target),
                    "matched_existing_text": cls._conflict_preview(matched_source),
                    "answer_preview": answer_preview,
                    "similarity": round(score, 4),
                    "match_method": "normalized_sequence_similarity",
                    "potential_conflict_threshold": 0.60,
                    "semantic_status": "not_adjudicated",
                    "manual_confirmation_required": True,
                }
            )

        records.sort(
            key=lambda value: (
                0 if value["relation"] == "duplicate" else 1,
                -float(value.get("similarity") or 0),
                str(value.get("source_type") or ""),
                int(value.get("source_id") or 0),
            )
        )
        return records[:30]

    @staticmethod
    def _review_confirmation_hash(draft_hash: str, conflicts: Sequence[Mapping[str, Any]]) -> str:
        if not conflicts:
            return ""
        return _payload_hash(
            {
                "draft_hash": str(draft_hash or ""),
                "conflicts": list(conflicts),
            }
        )

    def _decorate_candidate_review_state(self, candidate: Dict[str, Any]) -> Dict[str, Any]:
        """Attach live textual-overlap review state for API/UI consumers."""

        result = dict(candidate)
        question = str(result.get("draft_question") or result.get("question_text") or "")
        phrasings = result.get("draft_phrasings")
        if not isinstance(phrasings, list):
            phrasings = []
        self._ensure_schema()
        with self._lock_context():
            cursor = self.conn.cursor()
            conflicts = self._review_conflicts(
                cursor,
                owner_user_id=int(result.get("owner_user_id") or 0),
                cookie_id=str(result.get("cookie_id") or ""),
                item_id=str(result.get("item_id") or ""),
                question=question,
                phrasings=phrasings,
                candidate_id=int(result.get("id") or 0),
                target_faq_entry_id=(
                    int(result["faq_entry_id"])
                    if result.get("faq_entry_id") is not None
                    else None
                ),
            )
        draft_hash = str(result.get("draft_hash") or "")
        expected_hash = self._review_confirmation_hash(draft_hash, conflicts) if draft_hash else ""
        stored_hash = str(result.get("review_confirmation_hash") or "")
        result["reviewable_conflicts"] = conflicts
        result["has_reviewable_conflicts"] = bool(conflicts)
        result["review_confirmation_required"] = bool(conflicts and draft_hash)
        result["conflict_review_hash"] = expected_hash
        result["conflicts_confirmed"] = bool(
            not conflicts or (expected_hash and stored_hash == expected_hash)
        )
        try:
            self._assert_reusable_candidate(result)
            result["knowledge_publication_allowed"] = True
        except FeedbackValidationError:
            result["knowledge_publication_allowed"] = False
        return result

    @staticmethod
    def _assert_reusable_candidate(candidate: Mapping[str, Any]) -> None:
        """Stage-specific FAQ rows still apply to every matching buyer.

        Preserve private case evidence, but never publish it by changing '*' to
        a trade-stage key. Check again for old draft/approved candidates.
        """
        evidence = candidate.get("draft_evidence") or _parse_json(
            candidate.get("draft_evidence_json"), {}
        )
        if not isinstance(evidence, Mapping):
            evidence = {}
        applicability = evidence.get("applicability") or {}
        if (not candidate.get("generic_knowledge_eligible", True)
                or evidence.get("generic_knowledge_eligible") is False
                or (isinstance(applicability, Mapping) and applicability.get("order_scoped"))):
            raise FeedbackValidationError("该材料仅可保留为个案证据，不能作为面向其他买家的FAQ发布")
        answers = candidate.get("draft_answers") or _parse_json(candidate.get("draft_answers_json"), {})
        phrasings = candidate.get("draft_phrasings") or _parse_json(candidate.get("draft_phrasings_json"), [])
        if not isinstance(answers, Mapping) or not isinstance(phrasings, list):
            raise FeedbackValidationError("知识草稿格式无效")
        material = [str(candidate.get("draft_question") or candidate.get("question_text") or ""),
                    *phrasings, *answers.values()]
        for value in material:
            text = str(value or "")
            _, redactions = _redact_context_text(text)
            eligible, _ = _generic_knowledge_eligibility(text, redactions)
            unsafe_redactions = set(redactions) - {"private_account_value"}
            if unsafe_redactions or not eligible:
                raise FeedbackValidationError("草稿包含私人个案信息，不能作为面向其他买家的FAQ发布")

    def submit_feedback(
        self,
        owner_user_id: int,
        reply_id: int,
        verdict: str,
        *,
        correction_text: str = "",
        note: str = "",
        reason_category: str = "",
    ) -> Dict[str, Any]:
        verdict_value = str(verdict or "").strip().lower()
        if verdict_value not in FEEDBACK_VERDICTS:
            raise FeedbackValidationError("verdict 只能是 helpful 或 incorrect")
        correction = _bounded_text(
            correction_text,
            label="纠正内容",
            maximum=3000,
            required=verdict_value == "incorrect",
        )
        note_value = _bounded_text(note, label="反馈说明", maximum=1000)
        if verdict_value == "helpful" and correction:
            raise FeedbackValidationError("有帮助反馈不应包含纠正内容")
        category = str(reason_category or "").strip().lower()
        if not category:
            category = "helpful" if verdict_value == "helpful" else "seller_correction"
        if category not in FEEDBACK_REASON_CATEGORIES:
            raise FeedbackValidationError("无效的反馈分类")
        if verdict_value == "helpful" and category != "helpful":
            raise FeedbackValidationError("有帮助反馈只能使用 helpful 分类")
        if verdict_value == "incorrect" and category == "helpful":
            raise FeedbackValidationError("错误反馈不能使用 helpful 分类")

        now = time.time()
        with self._write() as cursor:
            cursor.execute("PRAGMA table_info(ai_conversations)")
            conversation_columns = {str(row[1]) for row in cursor.fetchall()}
            event_select = (
                "r.event_id AS reply_event_id"
                if "event_id" in conversation_columns
                else "NULL AS reply_event_id"
            )
            reply_to_select = (
                "r.reply_to_id AS reply_to_id"
                if "reply_to_id" in conversation_columns
                else "NULL AS reply_to_id"
            )
            metadata_select = (
                "r.metadata_json AS reply_metadata_json"
                if "metadata_json" in conversation_columns
                else "NULL AS reply_metadata_json"
            )
            cursor.execute(
                f"""
                SELECT c.user_id AS owner_user_id,
                       r.id, r.cookie_id, r.chat_id, r.user_id, r.item_id,
                       r.order_id, r.role, r.content, r.source,
                       r.delivery_state, r.created_at,
                       {event_select}, {reply_to_select}, {metadata_select}
                FROM ai_conversations AS r
                JOIN cookies AS c ON c.id = r.cookie_id
                WHERE r.id = ? AND c.user_id = ?
                """,
                (int(reply_id), int(owner_user_id)),
            )
            reply = _row_dict(cursor, cursor.fetchone())
            if not reply:
                raise FeedbackNotFoundError("回复不存在")
            if str(reply.get("role") or "").strip().lower() != "assistant":
                raise FeedbackValidationError("只能评价自动回复")
            if str(reply.get("source") or "") not in AUTOMATIC_REPLY_SOURCES:
                raise FeedbackValidationError("这条记录不是可学习的自动回复")
            if str(reply.get("delivery_state") or "") not in DELIVERED_REPLY_STATES:
                raise FeedbackValidationError("只有平台确认送达的回复才能评价")

            cookie_id = str(reply["cookie_id"])
            item_id = str(reply.get("item_id") or "").strip()
            if not item_id:
                raise FeedbackValidationError("回复没有关联商品，不能进入学习流程")
            cursor.execute(
                "SELECT 1 FROM item_info WHERE cookie_id = ? AND item_id = ?",
                (cookie_id, item_id),
            )
            if not cursor.fetchone():
                raise FeedbackValidationError("回复关联的商品不存在")

            reply_metadata = reply.get("reply_metadata_json")
            reply_metadata_value = _parse_json(reply_metadata, {})
            order_id = str(reply.get("order_id") or "").strip()
            if not order_id:
                order_id = _selected_order_from_metadata(reply_metadata)
            explicit_reply_to = str(reply.get("reply_to_id") or "").strip()
            chat_id = str(reply.get("chat_id") or "")
            buyer_id = ""
            if isinstance(reply_metadata_value, Mapping):
                buyer_id = str(reply_metadata_value.get("buyer_id") or "").strip()
            if not buyer_id:
                buyer_id = str(reply.get("user_id") or "").strip()

            question: Optional[Dict[str, Any]] = None
            if explicit_reply_to:
                # Runtime reply_to_id is a TEXT platform event key.  Older rows
                # may contain a numeric conversation id, so event identity wins
                # and the legacy numeric fallback is attempted without coercing
                # arbitrary platform ids through int().
                if "event_id" in conversation_columns:
                    cursor.execute(
                        """
                        SELECT id, user_id, content, order_id
                        FROM ai_conversations
                        WHERE event_id = ? AND cookie_id = ? AND chat_id = ?
                          AND user_id = ? AND item_id = ? AND id < ? AND source = 'buyer'
                        ORDER BY id DESC LIMIT 1
                        """,
                        (explicit_reply_to, cookie_id, chat_id, buyer_id, item_id, int(reply_id)),
                    )
                    question = _row_dict(cursor, cursor.fetchone())
                legacy_record_id = _reply_to_record_id_from_metadata(reply_metadata)
                if question is None and legacy_record_id is not None:
                    cursor.execute(
                        """
                        SELECT id, user_id, content, order_id
                        FROM ai_conversations
                        WHERE id = ? AND cookie_id = ? AND chat_id = ?
                          AND user_id = ? AND item_id = ? AND id < ? AND source = 'buyer'
                        LIMIT 1
                        """,
                        (legacy_record_id, cookie_id, chat_id, buyer_id, item_id, int(reply_id)),
                    )
                    question = _row_dict(cursor, cursor.fetchone())
                question_link_type = "explicit"
            else:
                if order_id:
                    cursor.execute(
                        """
                        SELECT id, user_id, content, order_id
                        FROM ai_conversations
                        WHERE cookie_id = ? AND chat_id = ? AND item_id = ?
                          AND user_id = ? AND id < ? AND source = 'buyer'
                          AND (COALESCE(order_id, '') = ? OR COALESCE(order_id, '') = '')
                        ORDER BY (COALESCE(order_id, '') = ?) DESC,
                                 created_at DESC, id DESC
                        LIMIT 1
                        """,
                        (cookie_id, chat_id, item_id, buyer_id, int(reply_id), order_id, order_id),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT id, user_id, content, order_id
                        FROM ai_conversations
                        WHERE cookie_id = ? AND chat_id = ? AND item_id = ?
                          AND user_id = ? AND id < ? AND source = 'buyer'
                          AND COALESCE(order_id, '') = ''
                        ORDER BY created_at DESC, id DESC
                        LIMIT 1
                        """,
                        (cookie_id, chat_id, item_id, buyer_id, int(reply_id)),
                    )
                question = _row_dict(cursor, cursor.fetchone())
                question_link_type = "preceding"
            if not question or not str(question.get("content") or "").strip():
                raise FeedbackValidationError("找不到这条回复对应的真实买家提问")

            question_order_id = str(question.get("order_id") or "").strip()
            if order_id:
                cursor.execute(
                    """
                    SELECT 1 FROM orders
                    WHERE order_id = ? AND cookie_id = ? AND buyer_id = ? AND item_id = ?
                    LIMIT 1
                    """,
                    (order_id, cookie_id, str(question.get("user_id") or ""), item_id),
                )
                if not cursor.fetchone():
                    raise FeedbackValidationError("回复关联订单与账号、买家或商品不匹配")
                if question_order_id and question_order_id != order_id:
                    raise FeedbackValidationError("回复与买家提问关联了不同订单")

            knowledge_version = _knowledge_version_from_metadata(reply_metadata)

            context_values = (
                ("订单号", order_id),
                ("买家标识", str(question.get("user_id") or "")),
            )
            safe_question, question_redactions = _redact_reusable_text(
                question.get("content"),
                context_values=context_values,
            )
            if len(safe_question) > 500:
                safe_question = f"{safe_question[:497]}..."
                question_redactions = sorted(set([*question_redactions, "truncated"]))
            safe_correction = correction
            correction_redactions: List[str] = []
            if verdict_value == "incorrect":
                safe_correction, correction_redactions = _redact_reusable_text(
                    correction,
                    context_values=context_values,
                )
                if not _has_reusable_substance(safe_correction):
                    raise FeedbackValidationError("纠正内容只包含敏感信息，不能形成可复用答案")
            safe_reply, reply_redactions = _redact_reusable_text(
                reply.get("content"),
                context_values=context_values,
            )
            generic_redactions = sorted(
                set([*question_redactions, *correction_redactions, *reply_redactions])
            )
            question_eligible, question_exclusions = _generic_knowledge_eligibility(
                safe_question,
                question_redactions,
            )
            answer_material = safe_reply if verdict_value == "helpful" else safe_correction
            answer_redactions = reply_redactions if verdict_value == "helpful" else correction_redactions
            answer_eligible, answer_exclusions = _generic_knowledge_eligibility(
                answer_material,
                answer_redactions,
            )
            generic_eligible = bool(question_eligible and answer_eligible)
            exclusion_reasons = sorted(set([*question_exclusions, *answer_exclusions]))
            if order_id:
                generic_eligible = False
                exclusion_reasons = sorted(set([*exclusion_reasons, "order_scoped_case"]))
            prior_context = self._context_evidence(
                cursor,
                cookie_id=cookie_id,
                chat_id=chat_id,
                buyer_id=str(question.get("user_id") or buyer_id),
                item_id=item_id,
                reply_id=int(reply_id),
                reply_created_at=reply.get("created_at"),
                context_values=context_values,
            )

            cursor.execute(
                "SELECT * FROM ai_reply_feedback "
                "WHERE owner_user_id = ? AND reply_id = ?",
                (int(owner_user_id), int(reply_id)),
            )
            existing = _row_dict(cursor, cursor.fetchone())
            if existing:
                same = (
                    str(existing.get("verdict") or "") == verdict_value
                    and str(existing.get("reason_category") or "") == category
                    and str(existing.get("correction_text") or "") == safe_correction
                    and str(existing.get("note") or "") == note_value
                )
                if not same:
                    raise FeedbackConflictError("这条回复已经提交过不同的反馈")
                feedback = self._feedback_from_row(existing)
                cursor.execute(
                    "SELECT * FROM ai_reply_feedback_candidates WHERE feedback_id = ?",
                    (int(existing["id"]),),
                )
                candidate_row = _row_dict(cursor, cursor.fetchone())
                return {
                    "feedback": feedback,
                    "candidate": self._candidate_from_row(candidate_row)
                    if candidate_row
                    else None,
                    "created": False,
                }

            cursor.execute(
                """
                INSERT INTO ai_reply_feedback (
                    owner_user_id, cookie_id, reply_id, question_id, chat_id,
                    buyer_user_id, item_id, order_id, reply_source,
                    reply_delivery_state, reply_event_hash,
                    reply_metadata_hash, question_link_type, reply_content_hash,
                    question_content_hash, item_knowledge_version, verdict,
                    reason_category, correction_text, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULLIF(?, ''), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(owner_user_id),
                    cookie_id,
                    int(reply_id),
                    int(question["id"]),
                    str(reply.get("chat_id") or ""),
                    str(question.get("user_id") or ""),
                    item_id,
                    order_id,
                    str(reply.get("source") or ""),
                    str(reply.get("delivery_state") or ""),
                    _text_hash(reply.get("reply_event_id"))
                    if str(reply.get("reply_event_id") or "").strip()
                    else "",
                    _text_hash(reply.get("reply_metadata_json"))
                    if str(reply.get("reply_metadata_json") or "").strip()
                    else "",
                    question_link_type,
                    _text_hash(reply.get("content")),
                    _text_hash(question.get("content")),
                    knowledge_version,
                    verdict_value,
                    category,
                    safe_correction,
                    note_value,
                    now,
                    now,
                ),
            )
            feedback_id = int(cursor.lastrowid)
            candidate_id: Optional[int] = None
            candidate_kind = "excellent_example" if verdict_value == "helpful" else "correction"
            suggested = safe_reply if verdict_value == "helpful" else safe_correction
            if verdict_value == "helpful" and not _has_reusable_substance(suggested):
                generic_eligible = False
                exclusion_reasons = sorted(set([*exclusion_reasons, "reply_has_no_reusable_substance"]))

            target_mode = "create"
            faq_entry_id: Optional[int] = None
            base_faq_hash = _payload_hash(
                {"mode": "create", "cookie_id": cookie_id, "item_id": item_id, "question": safe_question}
            )
            if verdict_value == "incorrect" and generic_eligible:
                cursor.execute(
                    "SELECT id FROM ai_faq_entries WHERE cookie_id = ? AND item_id = ? AND question = ? LIMIT 1",
                    (cookie_id, item_id, safe_question),
                )
                faq_row = cursor.fetchone()
                if faq_row:
                    target_mode = "update"
                    faq_entry_id = int(faq_row[0])
                    snapshot = self._faq_snapshot(cursor, faq_entry_id, cookie_id, item_id)
                    if not snapshot:
                        raise FeedbackConflictError("FAQ更新目标已不存在")
                    base_faq_hash = self._faq_hash(snapshot)

            conflicts = self._review_conflicts(
                cursor,
                owner_user_id=int(owner_user_id),
                cookie_id=cookie_id,
                item_id=item_id,
                question=safe_question,
                candidate_id=None,
                target_faq_entry_id=faq_entry_id,
            )

            evidence = {
                "source": "reply_feedback",
                "feedback_id": feedback_id,
                "reply_id": int(reply_id),
                "question_id": int(question["id"]),
                "item_knowledge_version": knowledge_version,
                "reason_category": category,
                "candidate_kind": candidate_kind,
                "context": {
                    "question": safe_question,
                    "reply": safe_reply if verdict_value == "helpful" else "",
                    "question_link_type": question_link_type,
                    "history": prior_context,
                },
                "applicability": {
                    "cookie_id": cookie_id,
                    "item_id": item_id,
                    "order_scoped": bool(order_id),
                },
                "exclusions": exclusion_reasons,
                "basis": {
                    "seller_correction": verdict_value == "incorrect",
                    "helpful_feedback_only": verdict_value == "helpful",
                    "ai_answer_is_not_proof": True,
                },
                "product_scope": {"cookie_id": cookie_id, "item_id": item_id},
                "conflicts": conflicts,
                "manual_review_required": True,
                "evaluation_mode": "manual_review",
                "original_reply_used_as_answer": False,
                "generic_knowledge_eligible": bool(generic_eligible),
                "redactions": generic_redactions,
            }
            auto_draft = verdict_value == "incorrect" and generic_eligible
            draft_answers = {"*": safe_correction} if auto_draft else {}
            draft_payload = self._draft_payload(safe_question, [], "default", draft_answers, evidence)
            draft_hash = _payload_hash(
                {
                    "draft": draft_payload,
                    "target_mode": target_mode,
                    "faq_entry_id": faq_entry_id,
                    "base_faq_hash": base_faq_hash,
                }
            ) if auto_draft else ""
            cursor.execute(
                """
                INSERT INTO ai_reply_feedback_candidates (
                    owner_user_id, feedback_id, cookie_id, item_id,
                    question_id, source_reply_id, item_knowledge_version,
                    question_text, suggested_correction, candidate_kind,
                    reason_category, generic_knowledge_eligible, state, target_mode,
                    faq_entry_id, draft_question, draft_phrasings_json,
                    draft_intent, draft_answers_json, draft_evidence_json,
                    draft_hash, base_faq_hash, drafted_by_user_id,
                    drafted_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(owner_user_id), feedback_id, cookie_id, item_id,
                    int(question["id"]), int(reply_id), knowledge_version,
                    safe_question, suggested, candidate_kind, category, int(generic_eligible),
                    "draft" if auto_draft else "proposed", target_mode, faq_entry_id,
                    safe_question if auto_draft else "", _canonical_json([]), "default",
                    _canonical_json(draft_answers), _canonical_json(evidence), draft_hash,
                    base_faq_hash, int(owner_user_id) if auto_draft else None,
                    now if auto_draft else None, now, now,
                ),
            )
            candidate_id = int(cursor.lastrowid)

            cursor.execute("SELECT * FROM ai_reply_feedback WHERE id = ?", (feedback_id,))
            feedback_row = _row_dict(cursor, cursor.fetchone())
            candidate_row = None
            if candidate_id is not None:
                cursor.execute(
                    "SELECT * FROM ai_reply_feedback_candidates WHERE id = ?",
                    (candidate_id,),
                )
                candidate_row = _row_dict(cursor, cursor.fetchone())
            return {
                "feedback": self._feedback_from_row(feedback_row or {}),
                "candidate": self._candidate_from_row(candidate_row)
                if candidate_row
                else None,
                "created": True,
            }

    def get_feedback(self, owner_user_id: int, feedback_id: int) -> Dict[str, Any]:
        row = self._fetchone(
            "SELECT f.* FROM ai_reply_feedback f JOIN cookies c "
            "ON c.id=f.cookie_id AND c.user_id=f.owner_user_id "
            "WHERE f.id = ? AND f.owner_user_id = ?",
            (int(feedback_id), int(owner_user_id)),
        )
        if not row:
            raise FeedbackNotFoundError("反馈不存在")
        result = self._feedback_from_row(row)
        candidate = self._fetchone(
            "SELECT * FROM ai_reply_feedback_candidates "
            "WHERE feedback_id = ? AND owner_user_id = ?",
            (int(feedback_id), int(owner_user_id)),
        )
        result["candidate"] = (
            self._decorate_candidate_review_state(self._candidate_from_row(candidate))
            if candidate
            else None
        )
        return result

    def list_recent_replies(
        self,
        owner_user_id: int,
        *,
        cookie_id: str,
        limit: int = 30,
    ) -> List[Dict[str, Any]]:
        """Return only platform-confirmed automatic replies that can be rated."""

        cookie_value = str(cookie_id or "").strip()
        if not cookie_value:
            raise FeedbackValidationError("cookie_id不能为空")
        rows = self._fetchall(
            """
            SELECT r.id, r.cookie_id, r.chat_id, r.item_id, r.order_id,
                   r.content, r.source, r.delivery_state, r.created_at,
                   r.reply_to_id, r.metadata_json,
                   f.id AS feedback_id, f.verdict, f.reason_category,
                   COALESCE(
                       (SELECT q.content FROM ai_conversations q
                        WHERE q.cookie_id=r.cookie_id AND q.chat_id=r.chat_id
                          AND q.user_id=r.user_id AND q.item_id=r.item_id AND q.source='buyer'
                          AND q.event_id=r.reply_to_id AND q.id < r.id
                        ORDER BY q.id DESC LIMIT 1),
                       (SELECT q.content FROM ai_conversations q
                        WHERE q.cookie_id=r.cookie_id AND q.chat_id=r.chat_id
                          AND q.user_id=r.user_id AND q.item_id=r.item_id AND q.source='buyer' AND q.id < r.id
                          AND (COALESCE(r.order_id,'') = '' AND COALESCE(q.order_id,'') = ''
                               OR COALESCE(r.order_id,'') <> '' AND
                                  (COALESCE(q.order_id,'') = COALESCE(r.order_id,'') OR COALESCE(q.order_id,'') = ''))
                        ORDER BY q.created_at DESC, q.id DESC LIMIT 1)
                   ) AS question_text
            FROM ai_conversations r
            JOIN cookies c ON c.id=r.cookie_id AND c.user_id=?
            LEFT JOIN ai_reply_feedback f ON f.owner_user_id=? AND f.reply_id=r.id
            WHERE r.cookie_id=? AND r.role='assistant'
              AND r.source IN ('assistant_generated','keyword')
              AND r.delivery_state='succeeded'
              AND TRIM(COALESCE(r.item_id,'')) <> ''
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT ?
            """,
            (int(owner_user_id), int(owner_user_id), cookie_value, max(1, min(int(limit), 100))),
        )
        result: List[Dict[str, Any]] = []
        for row in rows:
            metadata = row.pop("metadata_json", "{}")
            row["id"] = int(row["id"])
            row["feedback_id"] = int(row["feedback_id"]) if row.get("feedback_id") is not None else None
            row["item_knowledge_version"] = _knowledge_version_from_metadata(metadata)
            row["question_text"] = str(row.get("question_text") or "")
            result.append(row)
        return result

    def list_candidates(
        self,
        owner_user_id: int,
        *,
        cookie_id: str = "",
        state: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        state_value = str(state or "").strip().lower()
        if state_value and state_value not in CANDIDATE_STATES:
            raise FeedbackValidationError("无效的候选状态")
        clauses = ["owner_user_id = ?"]
        params: List[Any] = [int(owner_user_id)]
        clauses.append(
            "EXISTS (SELECT 1 FROM cookies c WHERE c.id=ai_reply_feedback_candidates.cookie_id "
            "AND c.user_id=ai_reply_feedback_candidates.owner_user_id)"
        )
        cookie_value = str(cookie_id or "").strip()
        if cookie_value:
            clauses.append("cookie_id = ?")
            params.append(cookie_value)
        if state_value:
            clauses.append("state = ?")
            params.append(state_value)
        params.append(max(1, min(int(limit), 200)))
        rows = self._fetchall(
            "SELECT * FROM ai_reply_feedback_candidates "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY updated_at DESC, id DESC LIMIT ?",
            params,
        )
        return [
            self._decorate_candidate_review_state(self._candidate_from_row(row))
            for row in rows
        ]

    def get_candidate(self, owner_user_id: int, candidate_id: int) -> Dict[str, Any]:
        row = self._fetchone(
            "SELECT f.* FROM ai_reply_feedback_candidates f JOIN cookies c "
            "ON c.id=f.cookie_id AND c.user_id=f.owner_user_id "
            "WHERE f.id = ? AND f.owner_user_id = ?",
            (int(candidate_id), int(owner_user_id)),
        )
        if not row:
            raise FeedbackNotFoundError("反馈候选不存在")
        result = self._decorate_candidate_review_state(self._candidate_from_row(row))
        evaluations = self._fetchall(
            "SELECT * FROM ai_reply_feedback_evaluations "
            "WHERE candidate_id = ? AND owner_user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (int(candidate_id), int(owner_user_id)),
        )
        result["evaluations"] = [self._evaluation_from_row(value) for value in evaluations]
        result["publish_ready"] = bool(
            result.get("state") == "approved"
            and result.get("approved_evaluation_id")
            and result.get("reviewed_by_user_id")
            and result.get("conflicts_confirmed")
            and result.get("knowledge_publication_allowed")
        )
        return result

    def create_faq_draft(
        self,
        owner_user_id: int,
        candidate_id: int,
        *,
        question: str = "",
        phrasings: Optional[Iterable[Any]] = None,
        intent: str = "default",
        answers: Optional[Mapping[Any, Any]] = None,
        answer: str = "",
        target_faq_entry_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        now = time.time()
        with self._write() as cursor:
            candidate = self._owned_candidate(cursor, owner_user_id, candidate_id)
            if str(candidate.get("state") or "") not in {"proposed", "draft"}:
                raise FeedbackConflictError("候选当前状态不能编辑草稿")
            question_value = _bounded_text(
                question or candidate.get("question_text"),
                label="FAQ问题",
                maximum=500,
                required=True,
            )
            phrasing_values = self._normalize_phrasings(phrasings)
            intent_value = _bounded_text(
                intent or "default",
                label="FAQ意图",
                maximum=64,
                required=True,
            )
            answer_values = self._normalize_answers(answers, answer)

            cursor.execute(
                "SELECT reply_content_hash, verdict FROM ai_reply_feedback WHERE id = ? "
                "AND owner_user_id = ?",
                (int(candidate["feedback_id"]), int(owner_user_id)),
            )
            feedback_row = cursor.fetchone()
            if not feedback_row:
                raise FeedbackNotFoundError("反馈不存在")
            wrong_reply_hash = str(feedback_row[0] or "")
            if str(feedback_row[1] or "") == "incorrect" and any(
                _text_hash(value) == wrong_reply_hash for value in answer_values.values()
            ):
                raise FeedbackValidationError("FAQ答案不能照搬被纠正的旧回复")

            existing_evidence = _parse_json(candidate.get("draft_evidence_json"), {})
            if not isinstance(existing_evidence, dict):
                existing_evidence = {}
            cookie_id = str(candidate["cookie_id"])
            item_id = str(candidate["item_id"])

            requested_target = target_faq_entry_id
            if requested_target is None and str(candidate.get("target_mode") or "") == "update":
                requested_target = candidate.get("faq_entry_id")
            mode = "update" if requested_target is not None else "create"
            if mode == "update":
                faq_entry_id = int(requested_target or 0)
                snapshot = self._faq_snapshot(cursor, faq_entry_id, cookie_id, item_id)
                if not snapshot:
                    raise FeedbackNotFoundError("目标FAQ条目不存在")
                if snapshot["status"] not in {"draft", "published"}:
                    raise FeedbackValidationError("被拒绝的FAQ不能直接作为更新目标")
                base_hash = self._faq_hash(snapshot)
            else:
                cursor.execute(
                    """
                    SELECT id FROM ai_faq_entries
                    WHERE cookie_id = ? AND item_id = ? AND question = ?
                    LIMIT 1
                    """,
                    (cookie_id, item_id, question_value),
                )
                if cursor.fetchone():
                    raise FeedbackConflictError(
                        "同一商品已有相同问题的FAQ，请明确选择该条目作为更新目标"
                    )
                # Keep new FAQ drafts private to this gated workflow.  Writing
                # them into ai_faq_entries here would let the legacy FAQ API
                # publish them without evaluation evidence and human review.
                faq_entry_id = None
                base_hash = _payload_hash(
                    {
                        "mode": "create",
                        "cookie_id": cookie_id,
                        "item_id": item_id,
                        "question": question_value,
                    }
                )

            draft_redactions: List[str] = []
            new_exclusions: List[str] = []
            new_reusable = True
            for phrasing in [question_value, *phrasing_values]:
                _, phrasing_redactions = _redact_context_text(phrasing)
                eligible, reasons = _generic_knowledge_eligibility(
                    phrasing,
                    phrasing_redactions,
                )
                new_reusable = bool(new_reusable and eligible)
                new_exclusions.extend(reasons)
                draft_redactions.extend(phrasing_redactions)
            answer_material = " ".join(answer_values.values())
            _, answer_redactions = _redact_context_text(answer_material)
            answer_eligible, answer_exclusions = _generic_knowledge_eligibility(
                answer_material,
                answer_redactions,
            )
            new_reusable = bool(new_reusable and answer_eligible)
            new_exclusions.extend(answer_exclusions)
            draft_redactions.extend(answer_redactions)
            new_exclusions = sorted(set(new_exclusions))
            draft_redactions = sorted(set(draft_redactions))
            original_exclusions = existing_evidence.get("exclusions")
            if not isinstance(original_exclusions, list):
                original_exclusions = []
            original_eligible = bool(
                existing_evidence.get(
                    "generic_knowledge_eligible",
                    candidate.get("generic_knowledge_eligible", 1),
                )
            )
            applicability = existing_evidence.get("applicability")
            order_scoped = bool(
                isinstance(applicability, Mapping) and applicability.get("order_scoped")
            )
            reusable = bool(original_eligible and new_reusable and not order_scoped)
            exclusions = sorted(
                set(
                    [
                        *[str(value) for value in original_exclusions if str(value)],
                        *new_exclusions,
                        *(["order_scoped_case"] if order_scoped else []),
                    ]
                )
            )
            if not reusable and "*" in answer_values:
                raise FeedbackValidationError("该问法缺少可泛化的适用条件，不能直接保存通用FAQ答案")
            # Draft case evidence remains private, but strip personal values
            # from all draft fields as well as the surrounding history.
            redact_draft = _redact_reusable_text if reusable else _redact_context_text
            question_value = redact_draft(question_value)[0]
            phrasing_values = [redact_draft(value)[0] for value in phrasing_values]
            answer_values = {key: redact_draft(value)[0] for key, value in answer_values.items()}

            conflicts = self._review_conflicts(
                cursor,
                owner_user_id=int(owner_user_id),
                cookie_id=cookie_id,
                item_id=item_id,
                question=question_value,
                phrasings=phrasing_values,
                candidate_id=int(candidate_id),
                target_faq_entry_id=faq_entry_id,
            )
            evidence = {
                **existing_evidence,
                "source": "reply_feedback",
                "feedback_id": int(candidate["feedback_id"]),
                "candidate_id": int(candidate["id"]),
                "reply_id": int(candidate["source_reply_id"]),
                "question_id": int(candidate["question_id"]),
                "item_knowledge_version": int(candidate.get("item_knowledge_version") or 0),
                "human_authored": True,
                "original_reply_used_as_answer": False,
                "manual_review_required": True,
                "evaluation_mode": "manual_review",
                "generic_knowledge_eligible": reusable,
                "exclusions": exclusions,
                "conflicts": conflicts,
                "redactions": sorted(
                    set(
                        [
                            *[str(value) for value in existing_evidence.get("redactions", []) if str(value)],
                            *draft_redactions,
                        ]
                    )
                ),
            }
            draft_payload = self._draft_payload(
                question_value,
                phrasing_values,
                intent_value,
                answer_values,
                evidence,
            )
            draft_hash = _payload_hash(draft_payload)

            cursor.execute(
                """
                UPDATE ai_reply_feedback_candidates
                SET state = 'draft', target_mode = ?, faq_entry_id = ?,
                    generic_knowledge_eligible = ?,
                    draft_question = ?, draft_phrasings_json = ?,
                    draft_intent = ?, draft_answers_json = ?,
                    draft_evidence_json = ?, draft_hash = ?, base_faq_hash = ?,
                    approved_evaluation_id = NULL,
                    review_confirmation_hash = '',
                    review_confirmation_by_user_id = NULL,
                    review_confirmation_at = NULL,
                    drafted_by_user_id = ?, drafted_at = ?,
                    reviewed_by_user_id = NULL, reviewed_at = NULL,
                    rejection_reason = '', updated_at = ?
                WHERE id = ? AND owner_user_id = ?
                """,
                (
                    mode,
                    faq_entry_id,
                    int(reusable),
                    question_value,
                    _canonical_json(phrasing_values),
                    intent_value,
                    _canonical_json(answer_values),
                    _canonical_json(evidence),
                    draft_hash,
                    base_hash,
                    int(owner_user_id),
                    now,
                    now,
                    int(candidate_id),
                    int(owner_user_id),
                ),
            )
        return self.get_candidate(owner_user_id, candidate_id)

    def record_evaluation(
        self,
        owner_user_id: int,
        candidate_id: int,
        *,
        suite_name: str,
        dataset_version: str,
        cases: Sequence[Mapping[str, Any]],
        review_mode: str = "manual_review",
    ) -> Dict[str, Any]:
        if str(review_mode or "") != "manual_review":
            raise FeedbackValidationError("反馈评测仅支持 manual_review 人工复核")
        suite = _bounded_text(suite_name, label="评测集名称", maximum=120, required=True)
        dataset = _bounded_text(
            dataset_version,
            label="评测集版本",
            maximum=120,
            required=True,
        )
        if not cases or len(cases) > 100:
            raise FeedbackValidationError("评测用例数量必须在 1 到 100 之间")
        sanitized: List[Dict[str, Any]] = []
        seen_ids = set()
        for case in cases:
            case_id = _bounded_text(
                case.get("case_id"),
                label="评测用例ID",
                maximum=128,
                required=True,
            )
            if case_id in seen_ids:
                raise FeedbackValidationError("评测用例ID不能重复")
            seen_ids.add(case_id)
            passed_value = case.get("passed")
            if not isinstance(passed_value, bool):
                raise FeedbackValidationError("评测结果必须明确为通过或失败")
            note = _bounded_text(case.get("note"), label="评测备注", maximum=500)
            sanitized.append({"case_id": case_id, "passed": passed_value, "note": note})

        passed_count = sum(1 for case in sanitized if case["passed"])
        failed_count = len(sanitized) - passed_count
        passed = failed_count == 0
        now = time.time()
        with self._write() as cursor:
            candidate = self._owned_candidate(cursor, owner_user_id, candidate_id)
            if str(candidate.get("state") or "") != "draft":
                raise FeedbackConflictError("只有待评测草稿可以记录评测证据")
            draft_hash = str(candidate.get("draft_hash") or "")
            if not draft_hash:
                raise FeedbackConflictError("候选没有可评测的草稿版本")
            evidence = {
                "suite_name": suite,
                "dataset_version": dataset,
                "review_mode": "manual_review",
                "cases": sanitized,
            }
            cursor.execute(
                """
                INSERT INTO ai_reply_feedback_evaluations (
                    candidate_id, owner_user_id, suite_name, dataset_version,
                    review_mode, evidence_json, case_count, passed_count, failed_count,
                    passed, candidate_draft_hash, recorded_by_user_id, created_at
                ) VALUES (?, ?, ?, ?, 'manual_review', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(candidate_id),
                    int(owner_user_id),
                    suite,
                    dataset,
                    _canonical_json(evidence),
                    len(sanitized),
                    passed_count,
                    failed_count,
                    int(passed),
                    draft_hash,
                    int(owner_user_id),
                    now,
                ),
            )
            evaluation_id = int(cursor.lastrowid)
            cursor.execute(
                "SELECT * FROM ai_reply_feedback_evaluations WHERE id = ?",
                (evaluation_id,),
            )
            row = _row_dict(cursor, cursor.fetchone())
            return self._evaluation_from_row(row or {})

    def review_candidate(
        self,
        owner_user_id: int,
        candidate_id: int,
        *,
        decision: str,
        evaluation_id: Optional[int] = None,
        reason: str = "",
        confirm_conflicts: bool = False,
        conflict_review_hash: str = "",
    ) -> Dict[str, Any]:
        decision_value = str(decision or "").strip().lower()
        if decision_value not in {"approve", "reject"}:
            raise FeedbackValidationError("decision 只能是 approve 或 reject")
        reason_value = _bounded_text(reason, label="审核说明", maximum=1000)
        now = time.time()
        with self._write() as cursor:
            candidate = self._owned_candidate(cursor, owner_user_id, candidate_id)
            state = str(candidate.get("state") or "")
            allowed_states = {"draft", "approved"}
            if decision_value == "reject":
                allowed_states.add("proposed")
            if state not in allowed_states:
                raise FeedbackConflictError("候选当前状态不能审核")

            if decision_value == "approve":
                self._assert_reusable_candidate(candidate)
                selected_evaluation_id = evaluation_id
                if selected_evaluation_id is None and state == "approved":
                    selected_evaluation_id = candidate.get("approved_evaluation_id")
                if selected_evaluation_id is None:
                    raise FeedbackValidationError("审核通过必须选择一份评测证据")
                cursor.execute(
                    """
                    SELECT * FROM ai_reply_feedback_evaluations
                    WHERE id = ? AND candidate_id = ? AND owner_user_id = ?
                    """,
                    (int(selected_evaluation_id), int(candidate_id), int(owner_user_id)),
                )
                evaluation = _row_dict(cursor, cursor.fetchone())
                if not evaluation:
                    raise FeedbackNotFoundError("评测证据不存在")
                if not bool(evaluation.get("passed")):
                    raise FeedbackValidationError("评测未全部通过，不能审核通过")
                if str(evaluation.get("candidate_draft_hash") or "") != str(
                    candidate.get("draft_hash") or ""
                ):
                    raise FeedbackConflictError("评测证据不属于当前草稿版本")
                draft_hash = str(candidate.get("draft_hash") or "")
                conflicts = self._review_conflicts(
                    cursor,
                    owner_user_id=int(owner_user_id),
                    cookie_id=str(candidate["cookie_id"]),
                    item_id=str(candidate["item_id"]),
                    question=str(candidate.get("draft_question") or candidate.get("question_text") or ""),
                    phrasings=_parse_json(candidate.get("draft_phrasings_json"), []),
                    candidate_id=int(candidate_id),
                    target_faq_entry_id=(
                        int(candidate["faq_entry_id"])
                        if candidate.get("faq_entry_id") is not None
                        else None
                    ),
                )
                expected_review_hash = self._review_confirmation_hash(draft_hash, conflicts)
                if conflicts:
                    if not confirm_conflicts:
                        raise FeedbackValidationError(
                            "存在重复或潜在冲突记录，审核通过前必须显式人工确认"
                        )
                    supplied_hash = _bounded_text(
                        conflict_review_hash,
                        label="冲突审查哈希",
                        maximum=128,
                        required=True,
                    )
                    if supplied_hash != expected_review_hash:
                        raise FeedbackConflictError("冲突审查内容已变化，请重新核对后确认")
                elif state == "approved":
                    raise FeedbackConflictError("候选已经审核通过")
                cursor.execute(
                    """
                    UPDATE ai_reply_feedback_candidates
                    SET state = 'approved', approved_evaluation_id = ?,
                        reviewed_by_user_id = ?, reviewed_at = ?,
                        review_confirmation_hash = ?,
                        review_confirmation_by_user_id = ?,
                        review_confirmation_at = ?,
                        rejection_reason = '', updated_at = ?
                    WHERE id = ? AND owner_user_id = ?
                    """,
                    (
                        int(selected_evaluation_id),
                        int(owner_user_id),
                        now,
                        expected_review_hash,
                        int(owner_user_id) if conflicts else None,
                        now if conflicts else None,
                        now,
                        int(candidate_id),
                        int(owner_user_id),
                    ),
                )
            else:
                if str(candidate.get("target_mode") or "") == "create" and candidate.get(
                    "faq_entry_id"
                ):
                    snapshot = self._faq_snapshot(
                        cursor,
                        int(candidate["faq_entry_id"]),
                        str(candidate["cookie_id"]),
                        str(candidate["item_id"]),
                    )
                    if not snapshot:
                        raise FeedbackConflictError("候选关联的FAQ草稿已不存在")
                    if self._faq_hash(snapshot) != str(candidate.get("base_faq_hash") or ""):
                        raise FeedbackConflictError("FAQ草稿已被其他操作修改，请先重新核对")
                    cursor.execute(
                        """
                        UPDATE ai_faq_entries
                        SET status = 'rejected', updated_at = CURRENT_TIMESTAMP,
                            published_at = NULL
                        WHERE id = ? AND cookie_id = ? AND item_id = ?
                        """,
                        (
                            int(candidate["faq_entry_id"]),
                            str(candidate["cookie_id"]),
                            str(candidate["item_id"]),
                        ),
                    )
                cursor.execute(
                    """
                    UPDATE ai_reply_feedback_candidates
                    SET state = 'rejected', approved_evaluation_id = NULL,
                        reviewed_by_user_id = ?, reviewed_at = ?,
                        review_confirmation_hash = '',
                        review_confirmation_by_user_id = NULL,
                        review_confirmation_at = NULL,
                        rejection_reason = ?, updated_at = ?
                    WHERE id = ? AND owner_user_id = ?
                    """,
                    (
                        int(owner_user_id),
                        now,
                        reason_value,
                        now,
                        int(candidate_id),
                        int(owner_user_id),
                    ),
                )
        return self.get_candidate(owner_user_id, candidate_id)

    def publish_candidate(
        self,
        owner_user_id: int,
        candidate_id: int,
    ) -> Dict[str, Any]:
        now = time.time()
        with self._write() as cursor:
            candidate = self._owned_candidate(cursor, owner_user_id, candidate_id)
            self._assert_cookie_owner(cursor, owner_user_id, str(candidate["cookie_id"]))
            if str(candidate.get("state") or "") != "approved":
                raise FeedbackConflictError("候选尚未完成人工审核")
            self._assert_reusable_candidate(candidate)
            if not candidate.get("reviewed_by_user_id") or not candidate.get(
                "approved_evaluation_id"
            ):
                raise FeedbackConflictError("候选缺少人工审核或评测证据")
            evaluation_id = int(candidate["approved_evaluation_id"])
            cursor.execute(
                """
                SELECT * FROM ai_reply_feedback_evaluations
                WHERE id = ? AND candidate_id = ? AND owner_user_id = ?
                """,
                (evaluation_id, int(candidate_id), int(owner_user_id)),
            )
            evaluation = _row_dict(cursor, cursor.fetchone())
            if not evaluation or not bool(evaluation.get("passed")):
                raise FeedbackConflictError("发布所需评测证据不存在或未通过")
            if str(evaluation.get("candidate_draft_hash") or "") != str(
                candidate.get("draft_hash") or ""
            ):
                raise FeedbackConflictError("评测证据与待发布草稿不一致")
            cookie_id = str(candidate["cookie_id"])
            item_id = str(candidate["item_id"])
            question = str(candidate.get("draft_question") or "")
            phrasings_json = str(candidate.get("draft_phrasings_json") or "[]")
            conflicts = self._review_conflicts(
                cursor,
                owner_user_id=int(owner_user_id),
                cookie_id=cookie_id,
                item_id=item_id,
                question=question,
                phrasings=_parse_json(phrasings_json, []),
                candidate_id=int(candidate_id),
                target_faq_entry_id=(
                    int(candidate["faq_entry_id"])
                    if candidate.get("faq_entry_id") is not None
                    else None
                ),
            )
            expected_review_hash = self._review_confirmation_hash(
                str(candidate.get("draft_hash") or ""),
                conflicts,
            )
            if conflicts and (
                str(candidate.get("review_confirmation_hash") or "") != expected_review_hash
                or not candidate.get("review_confirmation_by_user_id")
            ):
                raise FeedbackConflictError("重复或潜在冲突记录已变化，请重新人工确认后发布")
            intent = str(candidate.get("draft_intent") or "default")
            answers_json = str(candidate.get("draft_answers_json") or "{}")
            publish_evidence = _parse_json(candidate.get("draft_evidence_json"), {})
            if not isinstance(publish_evidence, dict):
                publish_evidence = {}
            publish_evidence["conflicts"] = conflicts
            if conflicts:
                publish_evidence["conflict_review"] = {
                    "confirmed": True,
                    "semantic_status": "not_adjudicated",
                    "review_hash": expected_review_hash,
                    "confirmed_by_user_id": int(candidate["review_confirmation_by_user_id"]),
                    "confirmed_at": candidate.get("review_confirmation_at"),
                }
            else:
                publish_evidence.pop("conflict_review", None)
            evidence_json = _canonical_json(publish_evidence)
            target_mode = str(candidate.get("target_mode") or "create")
            if target_mode == "create":
                try:
                    cursor.execute(
                        """
                        INSERT INTO ai_faq_entries (
                            cookie_id, item_id, question, phrasings_json, intent,
                            answers_json, status, source, evidence_json,
                            hit_count, updated_at, published_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'published',
                                  'reply_feedback', ?, 0,
                                  CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                        """,
                        (
                            cookie_id,
                            item_id,
                            question,
                            phrasings_json,
                            intent,
                            answers_json,
                            evidence_json,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise FeedbackConflictError(
                        "同一商品已有相同问题的FAQ，请重新选择更新目标"
                    ) from exc
                faq_entry_id = int(cursor.lastrowid)
                applied = self._faq_snapshot(cursor, faq_entry_id, cookie_id, item_id)
                if not applied:
                    raise FeedbackConflictError("FAQ发布后未能回读")
                # The prior state was candidate-only.  Represent that private
                # draft in the version ledger so rollback can take the newly
                # created FAQ offline without exposing it before publication.
                previous = dict(applied)
                previous["status"] = "draft"
                previous["published_at"] = None
            else:
                if not candidate.get("faq_entry_id"):
                    raise FeedbackConflictError("候选尚未关联FAQ更新目标")
                faq_entry_id = int(candidate["faq_entry_id"])
                previous = self._faq_snapshot(cursor, faq_entry_id, cookie_id, item_id)
                if not previous:
                    raise FeedbackConflictError("候选关联的FAQ条目已不存在")
                if self._faq_hash(previous) != str(candidate.get("base_faq_hash") or ""):
                    raise FeedbackConflictError("FAQ条目已被其他操作修改，请重新建候选")
                try:
                    cursor.execute(
                        """
                        UPDATE ai_faq_entries
                        SET question = ?, phrasings_json = ?, intent = ?,
                            answers_json = ?, status = 'published',
                            source = 'reply_feedback', evidence_json = ?,
                            updated_at = CURRENT_TIMESTAMP,
                            published_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND cookie_id = ? AND item_id = ?
                        """,
                        (
                            question,
                            phrasings_json,
                            intent,
                            answers_json,
                            evidence_json,
                            faq_entry_id,
                            cookie_id,
                            item_id,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise FeedbackConflictError("发布内容与现有FAQ条目冲突") from exc
                if cursor.rowcount != 1:
                    raise FeedbackConflictError("FAQ条目发布失败")
                applied = self._faq_snapshot(cursor, faq_entry_id, cookie_id, item_id)
                if not applied:
                    raise FeedbackConflictError("FAQ发布后未能回读")

            cursor.execute(
                """
                SELECT id FROM ai_reply_feedback_versions
                WHERE owner_user_id = ? AND faq_entry_id = ? AND is_active = 1
                LIMIT 1
                """,
                (int(owner_user_id), faq_entry_id),
            )
            active_row = cursor.fetchone()
            parent_version_id = int(active_row[0]) if active_row else None
            if parent_version_id is not None:
                cursor.execute(
                    "UPDATE ai_reply_feedback_versions SET is_active = 0 "
                    "WHERE id = ? AND owner_user_id = ?",
                    (parent_version_id, int(owner_user_id)),
                )
            cursor.execute(
                "SELECT COALESCE(MAX(version_no), 0) + 1 "
                "FROM ai_reply_feedback_versions "
                "WHERE owner_user_id = ? AND faq_entry_id = ?",
                (int(owner_user_id), faq_entry_id),
            )
            version_no = int(cursor.fetchone()[0])
            cursor.execute(
                """
                INSERT INTO ai_reply_feedback_versions (
                    owner_user_id, cookie_id, item_id, faq_entry_id,
                    candidate_id, version_no, action, parent_version_id,
                    rollback_of_version_id, previous_snapshot_json,
                    applied_snapshot_json, draft_hash, evaluation_id,
                    reviewed_by_user_id, performed_by_user_id,
                    is_active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'publish', ?, NULL, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    int(owner_user_id),
                    cookie_id,
                    item_id,
                    faq_entry_id,
                    int(candidate_id),
                    version_no,
                    parent_version_id,
                    _canonical_json(previous),
                    _canonical_json(applied),
                    str(candidate.get("draft_hash") or ""),
                    evaluation_id,
                    int(candidate["reviewed_by_user_id"]),
                    int(owner_user_id),
                    now,
                ),
            )
            version_id = int(cursor.lastrowid)
            cursor.execute(
                """
                UPDATE ai_reply_feedback_candidates
                SET state = 'published', faq_entry_id = ?, published_by_user_id = ?,
                    published_at = ?, published_version_id = ?, updated_at = ?
                WHERE id = ? AND owner_user_id = ?
                """,
                (
                    faq_entry_id,
                    int(owner_user_id),
                    now,
                    version_id,
                    now,
                    int(candidate_id),
                    int(owner_user_id),
                ),
            )
            cursor.execute(
                "SELECT * FROM ai_reply_feedback_versions WHERE id = ?",
                (version_id,),
            )
            version_row = _row_dict(cursor, cursor.fetchone())
            return {
                "candidate_id": int(candidate_id),
                "faq_entry_id": faq_entry_id,
                "version": self._version_from_row(version_row or {}),
                "faq": applied,
            }

    def list_versions(
        self,
        owner_user_id: int,
        *,
        cookie_id: str = "",
        item_id: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses = ["owner_user_id = ?"]
        params: List[Any] = [int(owner_user_id)]
        clauses.append(
            "EXISTS (SELECT 1 FROM cookies c WHERE c.id=ai_reply_feedback_versions.cookie_id "
            "AND c.user_id=ai_reply_feedback_versions.owner_user_id)"
        )
        cookie_value = str(cookie_id or "").strip()
        item_value = str(item_id or "").strip()
        if cookie_value:
            clauses.append("cookie_id = ?")
            params.append(cookie_value)
        if item_value:
            clauses.append("item_id = ?")
            params.append(item_value)
        params.append(max(1, min(int(limit), 200)))
        rows = self._fetchall(
            "SELECT * FROM ai_reply_feedback_versions "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            params,
        )
        return [self._version_from_row(row) for row in rows]

    @staticmethod
    def _restore_snapshot(
        cursor: sqlite3.Cursor,
        snapshot: Mapping[str, Any],
        faq_entry_id: int,
        cookie_id: str,
        item_id: str,
    ) -> None:
        cursor.execute(
            """
            UPDATE ai_faq_entries
            SET question = ?, phrasings_json = ?, intent = ?,
                answers_json = ?, status = ?, source = ?, evidence_json = ?,
                updated_at = CURRENT_TIMESTAMP, published_at = ?
            WHERE id = ? AND cookie_id = ? AND item_id = ?
            """,
            (
                str(snapshot.get("question") or ""),
                _canonical_json(list(snapshot.get("phrasings") or [])),
                str(snapshot.get("intent") or "default"),
                _canonical_json(dict(snapshot.get("answers") or {})),
                str(snapshot.get("status") or "draft"),
                str(snapshot.get("source") or ""),
                _canonical_json(dict(snapshot.get("evidence") or {})),
                snapshot.get("published_at"),
                int(faq_entry_id),
                str(cookie_id),
                str(item_id),
            ),
        )
        if cursor.rowcount != 1:
            raise FeedbackConflictError("FAQ版本回退失败")

    def rollback_version(
        self,
        owner_user_id: int,
        version_id: int,
    ) -> Dict[str, Any]:
        now = time.time()
        with self._write() as cursor:
            cursor.execute(
                "SELECT * FROM ai_reply_feedback_versions "
                "WHERE id = ? AND owner_user_id = ?",
                (int(version_id), int(owner_user_id)),
            )
            version = _row_dict(cursor, cursor.fetchone())
            if not version:
                raise FeedbackNotFoundError("FAQ版本不存在")
            self._assert_cookie_owner(cursor, owner_user_id, str(version["cookie_id"]))
            if not bool(version.get("is_active")) or str(version.get("action") or "") != "publish":
                raise FeedbackConflictError("只有当前生效的发布版本可以回退")

            faq_entry_id = int(version["faq_entry_id"])
            cookie_id = str(version["cookie_id"])
            item_id = str(version["item_id"])
            current = self._faq_snapshot(cursor, faq_entry_id, cookie_id, item_id)
            if not current:
                raise FeedbackConflictError("FAQ条目已不存在")
            expected_applied = _parse_json(version.get("applied_snapshot_json"), {})
            if self._faq_hash(current) != self._faq_hash(expected_applied):
                raise FeedbackConflictError("FAQ条目已在发布后被修改，不能直接回退")
            previous = _parse_json(version.get("previous_snapshot_json"), {})
            if not previous:
                raise FeedbackConflictError("版本缺少可恢复快照")

            try:
                self._restore_snapshot(
                    cursor,
                    previous,
                    faq_entry_id,
                    cookie_id,
                    item_id,
                )
            except sqlite3.IntegrityError as exc:
                raise FeedbackConflictError("历史FAQ快照与当前条目冲突") from exc
            restored = self._faq_snapshot(cursor, faq_entry_id, cookie_id, item_id)
            if not restored:
                raise FeedbackConflictError("FAQ回退后未能回读")

            cursor.execute(
                "UPDATE ai_reply_feedback_versions SET is_active = 0 "
                "WHERE id = ? AND owner_user_id = ?",
                (int(version_id), int(owner_user_id)),
            )
            cursor.execute(
                "SELECT COALESCE(MAX(version_no), 0) + 1 "
                "FROM ai_reply_feedback_versions "
                "WHERE owner_user_id = ? AND faq_entry_id = ?",
                (int(owner_user_id), faq_entry_id),
            )
            next_version = int(cursor.fetchone()[0])
            cursor.execute(
                """
                INSERT INTO ai_reply_feedback_versions (
                    owner_user_id, cookie_id, item_id, faq_entry_id,
                    candidate_id, version_no, action, parent_version_id,
                    rollback_of_version_id, previous_snapshot_json,
                    applied_snapshot_json, draft_hash, evaluation_id,
                    reviewed_by_user_id, performed_by_user_id,
                    is_active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'rollback', ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    int(owner_user_id),
                    cookie_id,
                    item_id,
                    faq_entry_id,
                    version.get("candidate_id"),
                    next_version,
                    int(version_id),
                    int(version_id),
                    _canonical_json(current),
                    _canonical_json(restored),
                    str(version.get("draft_hash") or ""),
                    version.get("evaluation_id"),
                    version.get("reviewed_by_user_id"),
                    int(owner_user_id),
                    now,
                ),
            )
            rollback_id = int(cursor.lastrowid)
            if version.get("candidate_id") is not None:
                cursor.execute(
                    """
                    UPDATE ai_reply_feedback_candidates
                    SET state = 'rolled_back', updated_at = ?
                    WHERE id = ? AND owner_user_id = ? AND state = 'published'
                    """,
                    (
                        now,
                        int(version["candidate_id"]),
                        int(owner_user_id),
                    ),
                )
            cursor.execute(
                "SELECT * FROM ai_reply_feedback_versions WHERE id = ?",
                (rollback_id,),
            )
            rollback_row = _row_dict(cursor, cursor.fetchone())
            return {
                "faq_entry_id": faq_entry_id,
                "rolled_back_version_id": int(version_id),
                "version": self._version_from_row(rollback_row or {}),
                "faq": restored,
            }
