"""Durable recovery ledger for ordinary buyer-chat replies.

This module intentionally contains no rollout, quota, eligibility, prompt or model
policy.  A caller must explicitly enqueue only *new* inbound chat events and must
pass the currently trusted owner/event/generation when claiming work.

The central invariant is transport safety: a segment is transactionally moved to
``fenced`` *before* the caller attempts a buyer-visible send.  Once fenced, that
segment is never automatically returned to ``pending``.  A process crash therefore
may lose a reply, but cannot silently duplicate one whose send outcome is unknown.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence


DEFAULT_TTL_SECONDS = 15 * 60.0
DEFAULT_LEASE_SECONDS = 120.0
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 60.0

JOB_TERMINAL_STATES = frozenset(
    {"succeeded", "failed", "unknown", "disabled", "superseded", "expired"}
)
SEGMENT_TERMINAL_STATES = frozenset({"succeeded", "rejected", "unknown"})


class RecoveryConflict(RuntimeError):
    """Raised when a caller tries to mutate an already-sealed durable plan."""


class _RowConnectionAdapter:
    """Query adapter that yields sqlite3.Row without mutating connection row_factory."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, parameters: Sequence[Any] = ()) -> sqlite3.Cursor:
        cursor = self._conn.cursor()
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters)


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return min(maximum, max(minimum, float(value)))


def _backoff(attempts: int, base_seconds: float = DEFAULT_BACKOFF_SECONDS) -> float:
    exponent = max(0, min(int(attempts) - 1, 8))
    return min(MAX_BACKOFF_SECONDS, max(0.1, float(base_seconds)) * (2 ** exponent))


def _payload_hash(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _json_refs(values: Iterable[Any] | None) -> str:
    refs = []
    for value in values or ():
        if isinstance(value, dict):
            url = str(value.get("url") or "").strip()
        elif isinstance(value, str):
            url = value.strip()
        else:
            url = str(getattr(value, "url", "") or "").strip()
        if url:
            refs.append({"url": url})
    return json.dumps(refs[:8], ensure_ascii=False, separators=(",", ":"))


def _plan_hash(payloads: Sequence[str]) -> str:
    canonical = json.dumps(
        [_payload_hash(value) for value in payloads],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_SCHEMA_STATEMENTS = (
    """
        CREATE TABLE IF NOT EXISTS reply_recovery_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            cookie_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            generation INTEGER NOT NULL CHECK(generation >= 0),
            quality_event_id TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            buyer_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            message TEXT NOT NULL,
            image_refs_json TEXT NOT NULL DEFAULT '[]',
            order_id TEXT NOT NULL DEFAULT '',
            order_scope TEXT NOT NULL DEFAULT '',
            msg_time TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'pending',
            stage TEXT NOT NULL DEFAULT 'received',
            reason TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
            max_attempts INTEGER NOT NULL CHECK(max_attempts >= 1),
            lease_token TEXT NOT NULL DEFAULT '',
            lease_owner TEXT NOT NULL DEFAULT '',
            lease_until REAL NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL DEFAULT 0,
            expires_at REAL NOT NULL,
            segment_plan_sealed INTEGER NOT NULL DEFAULT 0 CHECK(segment_plan_sealed IN (0,1)),
            segment_plan_hash TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(cookie_id, event_id)
        )
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_reply_recovery_due
            ON reply_recovery_jobs(cookie_id, owner_user_id, state, next_attempt_at, expires_at)
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_reply_recovery_scope
            ON reply_recovery_jobs(cookie_id, chat_id, buyer_id, item_id, generation)
    """,
    """
        CREATE TABLE IF NOT EXISTS reply_recovery_segments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL,
            segment_index INTEGER NOT NULL CHECK(segment_index >= 0),
            payload TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            fence_token TEXT NOT NULL DEFAULT '',
            fenced_at REAL NOT NULL DEFAULT 0,
            outcome_reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(job_id, segment_index),
            FOREIGN KEY(job_id) REFERENCES reply_recovery_jobs(id) ON DELETE CASCADE
        )
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_reply_recovery_segments_pending
            ON reply_recovery_segments(job_id, state, segment_index)
    """,
)


def migrate(cursor: Any, db_path: str | Path | None = None) -> None:
    """Create recovery schema inside the caller-owned transaction.

    ``db_path`` is accepted for migration-framework compatibility and is
    intentionally unused.  This function never commits or rolls back.
    """

    del db_path
    for statement in _SCHEMA_STATEMENTS:
        cursor.execute(statement)


def install_schema(conn: sqlite3.Connection) -> None:
    """Install schema without committing the caller's surrounding transaction."""

    migrate(conn)


def enqueue_txn(
    cursor: sqlite3.Cursor,
    *,
    owner_id: int,
    cookie_id: str,
    event_id: str,
    generation: int,
    payload: dict[str, Any],
    quality_event_id: str | None = None,
    now: float | None = None,
    ttl_seconds: float = DEFAULT_TTL_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> int:
    """Persist one newly observed inbound event inside the caller's transaction.

    The unique key is ``(cookie_id,event_id)`` rather than owner/generation.  If an
    event is later observed under a different owner or generation, the original
    durable identity is preserved and the claim path fails closed instead of
    creating a second sendable job.
    """

    current = float(now if now is not None else time.time())
    ttl = _clamp(ttl_seconds, 30.0, 60.0 * 60.0)
    attempts_cap = max(1, min(int(max_attempts), 10))
    clean_payload = dict(payload or {})
    required = ("chat_id", "buyer_id", "item_id")
    missing = [key for key in required if not str(clean_payload.get(key) or "").strip()]
    if missing:
        raise ValueError(f"missing recovery payload fields: {','.join(missing)}")
    message = str(clean_payload.get("message") or "")
    image_refs_json = _json_refs(clean_payload.get("image_refs"))
    if not message.strip() and image_refs_json == "[]":
        raise ValueError("recovery payload requires message or image_refs")
    cursor.execute(
        """
        INSERT OR IGNORE INTO reply_recovery_jobs
            (owner_user_id,cookie_id,event_id,generation,quality_event_id,chat_id,buyer_id,item_id,
             message,image_refs_json,order_id,order_scope,msg_time,
             state,stage,reason,attempts,max_attempts,lease_token,lease_owner,
             lease_until,next_attempt_at,expires_at,segment_plan_sealed,segment_plan_hash,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'pending','received','',0,?,'','',0,0,?,0,'',?,?)
        """,
        (
            int(owner_id),
            str(cookie_id),
            str(event_id),
            max(0, int(generation)),
            str(quality_event_id or event_id),
            str(clean_payload["chat_id"]),
            str(clean_payload["buyer_id"]),
            str(clean_payload["item_id"]),
            message,
            image_refs_json,
            str(clean_payload.get("order_id") or ""),
            str(clean_payload.get("order_scope") or ""),
            str(clean_payload.get("msg_time") or ""),
            attempts_cap,
            current + ttl,
            current,
            current,
        ),
    )
    row = cursor.execute(
        "SELECT id FROM reply_recovery_jobs WHERE cookie_id=? AND event_id=?",
        (str(cookie_id), str(event_id)),
    ).fetchone()
    if not row:
        raise RuntimeError("ai_reply_recovery_enqueue_failed")
    return int(row[0])


class AIReplyRecoveryStore:
    """Small SQLite transaction store safe for restart and concurrent claimers."""

    def __init__(
        self,
        db: Any | None = None,
        *,
        db_path: str | Path | None = None,
        busy_timeout_seconds: float = 5.0,
    ) -> None:
        self._db = db if db is not None and hasattr(db, "conn") and hasattr(db, "lock") else None
        chosen_path = db_path if db_path is not None else (db if self._db is None else None)
        self.db_path = str(Path(chosen_path)) if chosen_path is not None else ""
        if self._db is None and not self.db_path:
            raise ValueError("db or db_path is required")
        self.busy_timeout_seconds = _clamp(busy_timeout_seconds, 0.1, 30.0)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=self.busy_timeout_seconds,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_seconds * 1000)}")
        return conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        if self._db is not None:
            with self._db.lock:
                conn = self._db.conn
                if conn is None:
                    raise RuntimeError("recovery database is not connected")
                if conn.in_transaction:
                    raise RecoveryConflict("shared_connection_already_in_transaction")
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    yield _RowConnectionAdapter(conn)
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
            return
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        if self._db is not None:
            with self._db.lock:
                conn = self._db.conn
                if conn is None:
                    raise RuntimeError("recovery database is not connected")
                yield _RowConnectionAdapter(conn)
            return
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _job(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        raw_refs = result.get("image_refs_json")
        if raw_refs is not None:
            try:
                decoded = json.loads(str(raw_refs or "[]"))
            except (TypeError, ValueError):
                decoded = []
            result["image_refs"] = tuple(
                {"url": str(value.get("url"))}
                for value in decoded
                if isinstance(value, dict) and str(value.get("url") or "").strip()
            )
        return result

    @staticmethod
    def _segment(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self._read() as conn:
            return self._job(
                conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            )

    def enqueue(
        self,
        *,
        owner_id: int,
        cookie_id: str,
        event_id: str,
        generation: int,
        payload: dict[str, Any],
        quality_event_id: str | None = None,
        now: float | None = None,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> int:
        """Persist one *new* inbound job in its own BEGIN IMMEDIATE transaction."""

        with self._write() as conn:
            return enqueue_txn(
                conn,
                owner_id=owner_id,
                cookie_id=cookie_id,
                event_id=event_id,
                generation=generation,
                payload=payload,
                quality_event_id=quality_event_id,
                now=now,
                ttl_seconds=ttl_seconds,
                max_attempts=max_attempts,
            )

    def get_event(self, cookie_id: str, event_id: str) -> dict[str, Any] | None:
        with self._read() as conn:
            return self._job(
                conn.execute(
                    "SELECT * FROM reply_recovery_jobs WHERE cookie_id=? AND event_id=?",
                    (str(cookie_id), str(event_id)),
                ).fetchone()
            )

    def get_segments(self, job_id: int) -> list[dict[str, Any]]:
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM reply_recovery_segments WHERE job_id=? ORDER BY segment_index",
                (int(job_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _segment_counts(conn: sqlite3.Connection, job_id: int) -> dict[str, int]:
        counts = {"pending": 0, "fenced": 0, "succeeded": 0, "rejected": 0, "unknown": 0}
        rows = conn.execute(
            "SELECT state,COUNT(*) FROM reply_recovery_segments WHERE job_id=? GROUP BY state",
            (int(job_id),),
        ).fetchall()
        for state, count in rows:
            counts[str(state)] = int(count)
        counts["total"] = sum(counts.values())
        return counts

    @staticmethod
    def _clear_lease_values() -> tuple[str, str, float]:
        return "", "", 0.0

    def _terminalize(
        self,
        conn: sqlite3.Connection,
        job_id: int,
        *,
        state: str,
        stage: str,
        reason: str,
        now: float,
    ) -> None:
        conn.execute(
            "UPDATE reply_recovery_jobs SET state=?,stage=?,reason=?,lease_token='',"
            "lease_owner='',lease_until=0,updated_at=? WHERE id=?",
            (str(state), str(stage), str(reason), float(now), int(job_id)),
        )

    def _reconcile_job(self, conn: sqlite3.Connection, row: sqlite3.Row, now: float) -> sqlite3.Row:
        job_id = int(row["id"])
        state = str(row["state"])
        if state in JOB_TERMINAL_STATES:
            return row

        counts = self._segment_counts(conn, job_id)
        expired = float(row["expires_at"] or 0) <= now
        lease_expired = state == "leased" and float(row["lease_until"] or 0) > 0 and float(row["lease_until"] or 0) <= now
        dynamic_send_started = (
            int(row["segment_plan_sealed"] or 0) == 0
            and (counts["fenced"] + counts["succeeded"] + counts["rejected"] + counts["unknown"]) > 0
        )

        if counts["fenced"] > 0 and (expired or lease_expired):
            conn.execute(
                "UPDATE reply_recovery_segments SET state='unknown',outcome_reason='recovered_fenced_unknown',"
                "updated_at=? WHERE job_id=? AND state='fenced'",
                (now, job_id),
            )
            self._terminalize(
                conn, job_id, state="unknown", stage="recovered_after_fence",
                reason="send_outcome_unknown", now=now,
            )
        elif dynamic_send_started and (expired or lease_expired):
            self._terminalize(
                conn, job_id, state="unknown", stage="partial_send_review",
                reason="dynamic_send_started_before_crash", now=now,
            )
        elif expired:
            self._terminalize(conn, job_id, state="expired", stage="expired", reason="ttl_expired", now=now)
        elif lease_expired:
            if int(row["segment_plan_sealed"] or 0) == 1 and counts["total"] > 0 and counts["succeeded"] == counts["total"]:
                self._terminalize(
                    conn, job_id, state="succeeded", stage="recovered_complete",
                    reason="all_segments_acknowledged", now=now,
                )
            elif int(row["attempts"] or 0) >= int(row["max_attempts"] or 1):
                self._terminalize(
                    conn, job_id, state="failed", stage="retry_exhausted",
                    reason="lease_expired_attempt_limit", now=now,
                )
            else:
                next_at = now + _backoff(int(row["attempts"] or 0))
                conn.execute(
                    "UPDATE reply_recovery_jobs SET state='waiting',stage='lease_recovered',"
                    "reason='lease_expired_before_send',lease_token='',lease_owner='',lease_until=0,"
                    "next_attempt_at=?,updated_at=? WHERE id=?",
                    (next_at, now, job_id),
                )

        return conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (job_id,)).fetchone()

    def list_due(self, *, owner_id: int, cookie_id: str, now: float | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """List candidate identities for a caller-owned recovery loop.

        This does not claim or validate current generation.  The caller must load
        current policy/session state and then call :meth:`claim_event`.
        """

        current = float(now if now is not None else time.time())
        capped = max(1, min(int(limit), 100))
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * "
                "FROM reply_recovery_jobs WHERE owner_user_id=? AND cookie_id=? "
                "AND state IN ('pending','waiting','leased') AND expires_at>? "
                "AND (state='pending' OR (state='waiting' AND next_attempt_at<=?) "
                "OR (state='leased' AND lease_until<=?)) ORDER BY created_at,id LIMIT ?",
                (int(owner_id), str(cookie_id), current, current, current, capped),
            ).fetchall()
        return [job for row in rows if (job := self._job(row)) is not None]

    due_jobs = list_due

    def claim_event(
        self,
        *,
        owner_id: int,
        cookie_id: str,
        event_id: str,
        current_event_id: str,
        current_generation: int,
        worker_id: str,
        ai_enabled: bool,
        now: float | None = None,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
    ) -> dict[str, Any] | None:
        """Claim one job iff owner and current quality-event generation still match.

        ``event_id`` identifies the durable inbound job. ``current_event_id`` is
        the authoritative latest quality/session event id read immediately before
        claiming; it is compared with the stored ``quality_event_id``.
        """

        current = float(now if now is not None else time.time())
        lease = _clamp(lease_seconds, 1.0, 10.0 * 60.0)
        with self._write() as conn:
            row = conn.execute(
                "SELECT * FROM reply_recovery_jobs WHERE cookie_id=? AND event_id=?",
                (str(cookie_id), str(event_id)),
            ).fetchone()
            if row is None:
                return None
            row = self._reconcile_job(conn, row, current)
            if str(row["state"]) in JOB_TERMINAL_STATES:
                return None

            # A still-valid lease belongs to the currently executing turn.  A
            # second claimer must not reinterpret its pre-send fence as a crash:
            # only _reconcile_job may turn a fenced segment unknown, and only
            # after that lease (or the job TTL) has actually expired.
            if str(row["state"]) == "leased" and float(row["lease_until"] or 0) > current:
                return None

            job_id = int(row["id"])
            counts = self._segment_counts(conn, job_id)
            if counts["fenced"] > 0:
                conn.execute(
                    "UPDATE reply_recovery_segments SET state='unknown',outcome_reason='fence_observed_on_claim',"
                    "updated_at=? WHERE job_id=? AND state='fenced'",
                    (current, job_id),
                )
                self._terminalize(
                    conn, job_id, state="unknown", stage="fence_observed_on_claim",
                    reason="send_outcome_unknown", now=current,
                )
                return None

            if not ai_enabled:
                self._terminalize(
                    conn, job_id, state="disabled", stage="disabled", reason="ai_disabled", now=current,
                )
                return None
            if int(row["owner_user_id"]) != int(owner_id):
                self._terminalize(
                    conn, job_id, state="superseded", stage="owner_changed", reason="owner_changed", now=current,
                )
                return None
            if (
                str(row["quality_event_id"]) != str(current_event_id)
                or int(row["generation"]) != int(current_generation)
            ):
                self._terminalize(
                    conn, job_id, state="superseded", stage="newer_generation", reason="newer_generation", now=current,
                )
                return None
            if float(row["expires_at"] or 0) <= current:
                self._terminalize(conn, job_id, state="expired", stage="expired", reason="ttl_expired", now=current)
                return None
            if int(row["attempts"] or 0) >= int(row["max_attempts"] or 1):
                self._terminalize(
                    conn, job_id, state="failed", stage="retry_exhausted", reason="attempt_limit", now=current,
                )
                return None
            if str(row["state"]) == "waiting" and float(row["next_attempt_at"] or 0) > current:
                return None
            if str(row["state"]) not in {"pending", "waiting"}:
                return None

            token = uuid.uuid4().hex
            updated = conn.execute(
                "UPDATE reply_recovery_jobs SET state='leased',stage='claimed',reason='',"
                "attempts=attempts+1,lease_token=?,lease_owner=?,lease_until=?,updated_at=? "
                "WHERE id=? AND state IN ('pending','waiting') AND attempts<max_attempts",
                (token, str(worker_id), current + lease, current, job_id),
            )
            if updated.rowcount != 1:
                return None
            return self._job(conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (job_id,)).fetchone())

    def renew_lease(
        self,
        job_id: int,
        lease_token: str,
        *,
        now: float | None = None,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
    ) -> bool:
        current = float(now if now is not None else time.time())
        lease = _clamp(lease_seconds, 1.0, 10.0 * 60.0)
        with self._write() as conn:
            cursor = conn.execute(
                "UPDATE reply_recovery_jobs SET lease_until=?,updated_at=? WHERE id=? AND lease_token=? "
                "AND state='leased' AND lease_until>? AND expires_at>?",
                (current + lease, current, int(job_id), str(lease_token), current, current),
            )
            return cursor.rowcount == 1

    def plan_segments(
        self,
        job_id: int,
        lease_token: str,
        segments: Sequence[str],
        *,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Persist the full ordered reply plan before any segment is fenced."""

        payloads = [str(value) for value in segments]
        if not payloads or any(not value for value in payloads):
            raise ValueError("segments must contain non-empty payloads")
        wanted_plan_hash = _plan_hash(payloads)
        current = float(now if now is not None else time.time())
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if (
                job is None
                or str(job["lease_token"]) != str(lease_token)
                or str(job["state"]) != "leased"
                or float(job["lease_until"] or 0) <= current
                or float(job["expires_at"] or 0) <= current
            ):
                raise RecoveryConflict("lease_not_sendable")

            existing = conn.execute(
                "SELECT segment_index,payload,payload_hash,state FROM reply_recovery_segments "
                "WHERE job_id=? ORDER BY segment_index",
                (int(job_id),),
            ).fetchall()
            if int(job["segment_plan_sealed"] or 0) == 1:
                comparable = [(int(row[0]), str(row[1]), str(row[2])) for row in existing]
                wanted = [(index, payload, _payload_hash(payload)) for index, payload in enumerate(payloads)]
                if comparable != wanted or str(job["segment_plan_hash"] or "") != wanted_plan_hash:
                    raise RecoveryConflict("sealed_segment_plan_mismatch")
                return [dict(row) for row in conn.execute(
                    "SELECT * FROM reply_recovery_segments WHERE job_id=? ORDER BY segment_index",
                    (int(job_id),),
                ).fetchall()]
            if existing:
                raise RecoveryConflict("unsealed_segment_rows_exist")

            for index, payload in enumerate(payloads):
                conn.execute(
                    "INSERT INTO reply_recovery_segments"
                    "(job_id,segment_index,payload,payload_hash,state,fence_token,fenced_at,outcome_reason,created_at,updated_at) "
                    "VALUES(?,?,?,?, 'pending','',0,'',?,?)",
                    (int(job_id), index, payload, _payload_hash(payload), current, current),
                )
            conn.execute(
                "UPDATE reply_recovery_jobs SET segment_plan_sealed=1,segment_plan_hash=?,"
                "stage='planned',updated_at=? WHERE id=?",
                (wanted_plan_hash, current, int(job_id)),
            )
            return [dict(row) for row in conn.execute(
                "SELECT * FROM reply_recovery_segments WHERE job_id=? ORDER BY segment_index",
                (int(job_id),),
            ).fetchall()]

    def append_segment(
        self,
        job_id: int,
        lease_token: str,
        segment_index: int,
        payload: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Append one dynamic segment before it is fenced for sequential send.

        Dynamic mode deliberately does not seal a whole-turn plan.  Therefore a
        crash after any dynamic segment has crossed a send fence is not recoverable
        by regenerating the turn; :meth:`_reconcile_job` moves it to ``unknown``.
        """

        index = max(0, int(segment_index))
        text = str(payload)
        if not text:
            raise ValueError("dynamic segment payload must be non-empty")
        current = float(now if now is not None else time.time())
        digest = _payload_hash(text)
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if (
                job is None
                or str(job["lease_token"]) != str(lease_token)
                or str(job["state"]) != "leased"
                or int(job["segment_plan_sealed"] or 0) != 0
                or float(job["lease_until"] or 0) <= current
                or float(job["expires_at"] or 0) <= current
            ):
                raise RecoveryConflict("lease_not_dynamic_sendable")
            existing = conn.execute(
                "SELECT * FROM reply_recovery_segments WHERE job_id=? AND segment_index=?",
                (int(job_id), index),
            ).fetchone()
            if existing is not None:
                if str(existing["payload_hash"]) != digest or str(existing["payload"]) != text:
                    raise RecoveryConflict("dynamic_segment_mismatch")
                return dict(existing)
            count = int(conn.execute(
                "SELECT COUNT(*) FROM reply_recovery_segments WHERE job_id=?", (int(job_id),)
            ).fetchone()[0])
            if index != count:
                raise RecoveryConflict("dynamic_segment_order_gap")
            conn.execute(
                "INSERT INTO reply_recovery_segments"
                "(job_id,segment_index,payload,payload_hash,state,fence_token,fenced_at,outcome_reason,created_at,updated_at) "
                "VALUES(?,?,?,?, 'pending','',0,'',?,?)",
                (int(job_id), index, text, digest, current, current),
            )
            conn.execute(
                "UPDATE reply_recovery_jobs SET stage='dynamic_segment_ready',updated_at=? WHERE id=?",
                (current, int(job_id)),
            )
            return dict(conn.execute(
                "SELECT * FROM reply_recovery_segments WHERE job_id=? AND segment_index=?",
                (int(job_id), index),
            ).fetchone())

    def reset_pending_dynamic_plan(
        self,
        job_id: int,
        lease_token: str,
        *,
        now: float | None = None,
    ) -> bool:
        """Drop only never-fenced dynamic pending rows for a freshly claimed retry.

        Scheduler admission can reject a dynamic segment before ``transport()``
        reaches the durable send fence.  A later safe retry is allowed to
        regenerate different text, so those pre-fence pending rows must not pin
        the old payload hash forever.  Any evidence that a segment ever crossed
        a fence/ACK boundary makes the plan immutable and this method fails.
        """

        current = float(now if now is not None else time.time())
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if (
                job is None
                or str(job["lease_token"]) != str(lease_token)
                or str(job["state"]) != "leased"
                or int(job["segment_plan_sealed"] or 0) != 0
                or float(job["lease_until"] or 0) <= current
                or float(job["expires_at"] or 0) <= current
            ):
                return False
            counts = self._segment_counts(conn, int(job_id))
            if counts["fenced"] or counts["succeeded"] or counts["rejected"] or counts["unknown"]:
                return False
            conn.execute(
                "DELETE FROM reply_recovery_segments WHERE job_id=? AND state='pending'",
                (int(job_id),),
            )
            conn.execute(
                "UPDATE reply_recovery_jobs SET stage='claimed',updated_at=? WHERE id=? AND lease_token=?",
                (current, int(job_id), str(lease_token)),
            )
            return True

    def _fence_row_locked(
        self,
        conn: sqlite3.Connection,
        *,
        job_id: int,
        lease_token: str,
        row: sqlite3.Row,
        now: float,
    ) -> dict[str, Any] | None:
        fence_token = uuid.uuid4().hex
        updated = conn.execute(
            "UPDATE reply_recovery_segments SET state='fenced',fence_token=?,fenced_at=?,updated_at=? "
            "WHERE id=? AND job_id=? AND state='pending'",
            (fence_token, now, now, int(row["id"]), int(job_id)),
        )
        if updated.rowcount != 1:
            return None
        conn.execute(
            "UPDATE reply_recovery_jobs SET stage='sending',updated_at=? WHERE id=? AND lease_token=?",
            (now, int(job_id), str(lease_token)),
        )
        return self._segment(
            conn.execute("SELECT * FROM reply_recovery_segments WHERE id=?", (int(row["id"]),)).fetchone()
        )

    def fence_segment(
        self,
        job_id: int,
        lease_token: str,
        segment_index: int,
        *,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Irreversibly fence one planned segment immediately before network send."""

        current = float(now if now is not None else time.time())
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if (
                job is None
                or str(job["lease_token"]) != str(lease_token)
                or str(job["state"]) != "leased"
                or float(job["lease_until"] or 0) <= current
                or float(job["expires_at"] or 0) <= current
            ):
                return None
            row = conn.execute(
                "SELECT * FROM reply_recovery_segments WHERE job_id=? AND segment_index=? AND state='pending'",
                (int(job_id), max(0, int(segment_index))),
            ).fetchone()
            if row is None:
                return None
            return self._fence_row_locked(
                conn, job_id=int(job_id), lease_token=str(lease_token), row=row, now=current
            )

    def fence_next_segment(
        self,
        job_id: int,
        lease_token: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Commit an irreversible pre-send fence and return its durable payload."""

        current = float(now if now is not None else time.time())
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if (
                job is None
                or str(job["lease_token"]) != str(lease_token)
                or str(job["state"]) != "leased"
                or float(job["lease_until"] or 0) <= current
                or float(job["expires_at"] or 0) <= current
            ):
                return None
            row = conn.execute(
                "SELECT * FROM reply_recovery_segments WHERE job_id=? AND state='pending' "
                "ORDER BY segment_index LIMIT 1",
                (int(job_id),),
            ).fetchone()
            if row is None:
                counts = self._segment_counts(conn, int(job_id))
                if counts["total"] > 0 and counts["succeeded"] == counts["total"]:
                    self._terminalize(
                        conn, int(job_id), state="succeeded", stage="completed",
                        reason="all_segments_acknowledged", now=current,
                    )
                return None
            return self._fence_row_locked(
                conn, job_id=int(job_id), lease_token=str(lease_token), row=row, now=current
            )

    def record_ack(
        self,
        job_id: int,
        segment_id: int,
        fence_token: str,
        *,
        outcome: str,
        reason: str = "",
        now: float | None = None,
    ) -> bool:
        """Persist one correlated ACK result; unknown/rejected are no-retry terminal."""

        normalized = str(outcome or "").strip().lower()
        if normalized not in {"succeeded", "rejected", "unknown"}:
            raise ValueError("invalid ack outcome")
        current = float(now if now is not None else time.time())
        with self._write() as conn:
            row = conn.execute(
                "SELECT * FROM reply_recovery_segments WHERE id=? AND job_id=?",
                (int(segment_id), int(job_id)),
            ).fetchone()
            if row is None or str(row["fence_token"] or "") != str(fence_token or ""):
                return False
            old_state = str(row["state"])
            if old_state == normalized:
                return True
            if old_state not in {"fenced", "unknown"}:
                return False
            conn.execute(
                "UPDATE reply_recovery_segments SET state=?,outcome_reason=?,updated_at=? WHERE id=?",
                (normalized, str(reason or "")[:160], current, int(segment_id)),
            )
            if normalized == "rejected":
                self._terminalize(
                    conn, int(job_id), state="failed", stage="platform_rejected",
                    reason=str(reason or "platform_rejected")[:160], now=current,
                )
            elif normalized == "unknown":
                self._terminalize(
                    conn, int(job_id), state="unknown", stage="ack_unknown",
                    reason=str(reason or "ack_unknown")[:160], now=current,
                )
            else:
                job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
                counts = self._segment_counts(conn, int(job_id))
                if (
                    job is not None
                    and int(job["segment_plan_sealed"] or 0) == 1
                    and counts["total"] > 0
                    and counts["succeeded"] == counts["total"]
                ):
                    self._terminalize(
                        conn, int(job_id), state="succeeded", stage="completed",
                        reason="all_segments_acknowledged", now=current,
                    )
                elif job is not None and str(job["state"]) == "unknown":
                    # A late correlated success can resolve the fenced segment,
                    # but must not resurrect the job into an auto-sendable state.
                    # Only an all-segments-success state is safe to promote.
                    pass
                else:
                    conn.execute(
                        "UPDATE reply_recovery_jobs SET stage='ack_success',updated_at=? WHERE id=?",
                        (current, int(job_id)),
                    )
            return True

    def retry_unsubmitted(
        self,
        job_id: int,
        lease_token: str,
        *,
        reason: str,
        now: float | None = None,
        delay_seconds: float | None = None,
    ) -> bool:
        """Release a lease only while no segment has an unresolved send fence."""

        current = float(now if now is not None else time.time())
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if job is None or str(job["lease_token"]) != str(lease_token) or str(job["state"]) != "leased":
                return False
            counts = self._segment_counts(conn, int(job_id))
            if counts["fenced"] or counts["unknown"] or counts["rejected"]:
                return False
            if int(job["segment_plan_sealed"] or 0) == 0 and counts["succeeded"]:
                self._terminalize(
                    conn, int(job_id), state="unknown", stage="partial_send_review",
                    reason="dynamic_send_started_before_retry", now=current,
                )
                return False
            if int(job["attempts"] or 0) >= int(job["max_attempts"] or 1):
                self._terminalize(
                    conn, int(job_id), state="failed", stage="retry_exhausted",
                    reason=str(reason or "retry_exhausted")[:160], now=current,
                )
                return True
            if float(job["expires_at"] or 0) <= current:
                self._terminalize(conn, int(job_id), state="expired", stage="expired", reason="ttl_expired", now=current)
                return True
            delay = _backoff(int(job["attempts"] or 0)) if delay_seconds is None else _clamp(delay_seconds, 0.1, MAX_BACKOFF_SECONDS)
            conn.execute(
                "UPDATE reply_recovery_jobs SET state='waiting',stage='retry_wait',reason=?,"
                "lease_token='',lease_owner='',lease_until=0,next_attempt_at=?,updated_at=? WHERE id=?",
                (str(reason or "retryable")[:160], current + delay, current, int(job_id)),
            )
            return True

    def defer(
        self,
        job_id: int,
        lease_token: str,
        *,
        reason: str,
        stage: str = "deferred",
        now: float | None = None,
        delay_seconds: float = 5.0,
    ) -> bool:
        """Defer unsent work without consuming an attempt (e.g. login recovery)."""

        current = float(now if now is not None else time.time())
        delay = _clamp(delay_seconds, 0.1, MAX_BACKOFF_SECONDS)
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if job is None or str(job["lease_token"]) != str(lease_token) or str(job["state"]) != "leased":
                return False
            counts = self._segment_counts(conn, int(job_id))
            if counts["fenced"] or counts["unknown"] or counts["rejected"]:
                return False
            if int(job["segment_plan_sealed"] or 0) == 0 and counts["succeeded"]:
                self._terminalize(
                    conn, int(job_id), state="unknown", stage="partial_send_review",
                    reason="dynamic_send_started_before_defer", now=current,
                )
                return False
            if float(job["expires_at"] or 0) <= current:
                self._terminalize(conn, int(job_id), state="expired", stage="expired", reason="ttl_expired", now=current)
                return True
            conn.execute(
                "UPDATE reply_recovery_jobs SET state='waiting',stage=?,reason=?,"
                "attempts=CASE WHEN attempts>0 THEN attempts-1 ELSE 0 END,"
                "lease_token='',lease_owner='',lease_until=0,next_attempt_at=?,updated_at=? WHERE id=?",
                (
                    str(stage or "deferred")[:80],
                    str(reason or "deferred")[:160],
                    current + delay,
                    current,
                    int(job_id),
                ),
            )
            return True

    def finish_job(
        self,
        job_id: int,
        lease_token: str,
        *,
        outcome: str,
        reason: str = "",
        now: float | None = None,
    ) -> bool:
        """Seal a recovery job without creating a retryable send state.

        ``succeeded`` is accepted only when a sealed segment plan exists and every
        segment has a positive ACK.  Pre-send terminal outcomes may be marked
        failed/disabled/superseded/expired.  An already-fenced job can only be
        conservatively finished as ``unknown``.
        """

        normalized = str(outcome or "").strip().lower()
        if normalized not in {"succeeded", "failed", "unknown", "disabled", "superseded", "expired"}:
            raise ValueError("invalid recovery finish outcome")
        current = float(now if now is not None else time.time())
        with self._write() as conn:
            job = conn.execute("SELECT * FROM reply_recovery_jobs WHERE id=?", (int(job_id),)).fetchone()
            if job is None:
                return False
            if str(job["state"]) in JOB_TERMINAL_STATES:
                return str(job["state"]) == normalized
            if str(job["lease_token"]) != str(lease_token) or str(job["state"]) != "leased":
                return False
            counts = self._segment_counts(conn, int(job_id))
            if normalized == "succeeded":
                if not (
                    counts["total"] > 0
                    and counts["succeeded"] == counts["total"]
                ):
                    return False
            elif counts["fenced"]:
                if normalized != "unknown":
                    return False
                conn.execute(
                    "UPDATE reply_recovery_segments SET state='unknown',outcome_reason=?,updated_at=? "
                    "WHERE job_id=? AND state='fenced'",
                    (str(reason or "send_outcome_unknown")[:160], current, int(job_id)),
                )
            elif counts["unknown"] and normalized != "unknown":
                return False
            self._terminalize(
                conn,
                int(job_id),
                state=normalized,
                stage="finished",
                reason=str(reason or normalized)[:160],
                now=current,
            )
            return True

    def invalidate_scope(
        self,
        *,
        cookie_id: str,
        chat_id: str,
        buyer_id: str,
        item_id: str,
        current_owner_id: int,
        current_event_id: str,
        current_generation: int,
        ai_enabled: bool,
        now: float | None = None,
    ) -> int:
        """Fail closed stale *unfenced* jobs after policy/ownership/generation changes."""

        current = float(now if now is not None else time.time())
        changed = 0
        with self._write() as conn:
            rows = conn.execute(
                "SELECT * FROM reply_recovery_jobs WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=? "
                "AND state NOT IN ('succeeded','failed','unknown','disabled','superseded','expired')",
                (str(cookie_id), str(chat_id), str(buyer_id), str(item_id)),
            ).fetchall()
            for row in rows:
                counts = self._segment_counts(conn, int(row["id"]))
                if counts["fenced"] > 0:
                    continue
                state = stage = reason = ""
                if float(row["expires_at"] or 0) <= current:
                    state, stage, reason = "expired", "expired", "ttl_expired"
                elif not ai_enabled:
                    state, stage, reason = "disabled", "disabled", "ai_disabled"
                elif int(row["owner_user_id"]) != int(current_owner_id):
                    state, stage, reason = "superseded", "owner_changed", "owner_changed"
                elif (
                    str(row["quality_event_id"]) != str(current_event_id)
                    or int(row["generation"]) != int(current_generation)
                ):
                    state, stage, reason = "superseded", "newer_generation", "newer_generation"
                if state:
                    self._terminalize(conn, int(row["id"]), state=state, stage=stage, reason=reason, now=current)
                    changed += 1
        return changed


def for_database(db: Any) -> AIReplyRecoveryStore:
    """Return a recovery store bound to the application's existing DB/RLock."""

    return AIReplyRecoveryStore(db)


__all__ = [
    "AIReplyRecoveryStore",
    "DEFAULT_BACKOFF_SECONDS",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_TTL_SECONDS",
    "JOB_TERMINAL_STATES",
    "RecoveryConflict",
    "SEGMENT_TERMINAL_STATES",
    "enqueue_txn",
    "for_database",
    "install_schema",
    "migrate",
]
