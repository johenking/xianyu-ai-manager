"""普通买家聊天的持久投递恢复账本。

账本与既有发送调度器彼此独立：平台入站事件先得到一个持久处理任务，只有“确认尚未
开始发送”的任务才能在断线或进程重启后恢复。一旦任一买家可见分段开始发送，缺失或
未知回执只进入待核对状态，绝不自动二发。

是否启用由调用方使用 ``services.ai_reply_policy.repair_enabled`` 判断；本模块不拥有灰度
配置，也不自行创建后台线程。
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Iterable


DEFAULT_TTL_SECONDS = 15 * 60
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_LEASE_SECONDS = 120
DEFAULT_RECOVERY_GRACE_SECONDS = 1.0

TERMINAL_STATES = frozenset({
    "succeeded",
    "uncertain",
    "failed",
    "superseded",
    "disabled",
    "cancelled",
    "expired",
})
NO_RETRY_STATES = TERMINAL_STATES | {"submitted"}

_REASON_SAFE = re.compile(r"[^A-Za-z0-9_.:-]+")


def _reason(value: Any, default: str = "") -> str:
    text = _REASON_SAFE.sub("_", str(value or default)).strip("_")
    return text[:96]


def _safe_preview(value: Any, maximum: int = 96) -> str:
    """生成后台可展示的短预览，隐藏链接、联系方式和长编号。"""

    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"https?://\S+", "[链接]", text, flags=re.I)
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[邮箱]", text)
    text = re.sub(r"(?<!\d)\d{7,}(?!\d)", "[编号]", text)
    text = re.sub(
        r"(?:验证码|密码|卡密|兑换码|token|cookie)\s*[:：]?\s*\S+",
        "[已隐藏]",
        text,
        flags=re.I,
    )
    return text[:maximum]


def _json_list(values: Iterable[Any] | None) -> str:
    result = [str(value) for value in (values or ()) if str(value).strip()]
    return json.dumps(result[:8], ensure_ascii=False, separators=(",", ":"))


def migrate(cursor: Any, _db_path: str = "") -> None:
    """安装追加式回复恢复账本。"""

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_reply_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            cookie_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            inbound_row_id INTEGER,
            chat_id TEXT NOT NULL,
            buyer_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
            order_id TEXT NOT NULL DEFAULT '',
            image_refs_json TEXT NOT NULL DEFAULT '[]',
            state TEXT NOT NULL DEFAULT 'pending',
            stage TEXT NOT NULL DEFAULT 'received',
            reason TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
            lease_token TEXT NOT NULL DEFAULT '',
            lease_until REAL NOT NULL DEFAULT 0,
            expires_at REAL NOT NULL,
            next_attempt_at REAL NOT NULL DEFAULT 0,
            submitted_count INTEGER NOT NULL DEFAULT 0 CHECK(submitted_count >= 0),
            succeeded_count INTEGER NOT NULL DEFAULT 0 CHECK(succeeded_count >= 0),
            uncertain_count INTEGER NOT NULL DEFAULT 0 CHECK(uncertain_count >= 0),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(owner_user_id, cookie_id, event_id)
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ai_reply_jobs_due "
        "ON ai_reply_jobs(owner_user_id,cookie_id,state,next_attempt_at,expires_at)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ai_reply_jobs_inbound "
        "ON ai_reply_jobs(cookie_id,inbound_row_id)"
    )


class AIReplyDeliveryService:
    """按租户隔离的持久处理与发送状态机。"""

    def __init__(self, db: Any):
        self.db = db
        self.conn = db.conn
        self.lock = db.lock

    @staticmethod
    def enqueue_inbound_txn(
        cursor: Any,
        *,
        owner_id: int,
        cookie_id: str,
        event_id: str,
        inbound_row_id: int,
        chat_id: str,
        buyer_id: str,
        item_id: str,
        generation: int,
        order_id: str = "",
        image_refs: Iterable[Any] | None = None,
        now: float | None = None,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> int | None:
        """在调用方已有事务中写任务，使入站行与任务同成同败。

        本方法不加锁也不提交；重复平台事件保留原任务及已有发送证据。
        """

        current = float(now if now is not None else time.time())
        ttl = max(30.0, min(float(ttl_seconds), 60 * 60))
        prior = cursor.execute(
            "SELECT delivery_state FROM ai_conversations WHERE cookie_id=? AND chat_id=? "
            "AND user_id=? AND item_id=? AND reply_to_id=? "
            "AND role IN ('assistant','assistant_generated') ORDER BY id DESC LIMIT 1",
            (str(cookie_id), str(chat_id), str(buyer_id), str(item_id), str(event_id)),
        ).fetchone()
        prior_state = str(prior[0] or "").strip().lower() if prior else ""
        if prior_state == "succeeded":
            initial_state, initial_stage = "succeeded", "preexisting_success"
            submitted_count, succeeded_count, uncertain_count = 1, 1, 0
        elif prior_state == "ambiguous":
            initial_state, initial_stage = "uncertain", "preexisting_unknown"
            submitted_count, succeeded_count, uncertain_count = 1, 0, 1
        elif prior_state == "failed":
            # 旧 failed 行不能证明传输从未开始；回填成可重试会有重复发送风险。
            initial_state, initial_stage = "failed", "preexisting_failed"
            submitted_count, succeeded_count, uncertain_count = 0, 0, 0
        else:
            initial_state, initial_stage = "pending", "received"
            submitted_count, succeeded_count, uncertain_count = 0, 0, 0
        cursor.execute(
            """
            INSERT OR IGNORE INTO ai_reply_jobs
                (owner_user_id,cookie_id,event_id,inbound_row_id,chat_id,buyer_id,item_id,
                 generation,order_id,image_refs_json,state,stage,reason,attempts,
                 lease_token,lease_until,expires_at,next_attempt_at,submitted_count,
                 succeeded_count,uncertain_count,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,'',0,?,0,?,?,?, ?,?)
            """,
            (
                int(owner_id),
                str(cookie_id),
                str(event_id),
                int(inbound_row_id),
                str(chat_id),
                str(buyer_id),
                str(item_id),
                max(0, int(generation)),
                str(order_id or ""),
                _json_list(image_refs),
                initial_state,
                initial_stage,
                "",
                current + ttl,
                submitted_count,
                succeeded_count,
                uncertain_count,
                current,
                current,
            ),
        )
        row = cursor.execute(
            "SELECT id FROM ai_reply_jobs WHERE owner_user_id=? AND cookie_id=? AND event_id=?",
            (int(owner_id), str(cookie_id), str(event_id)),
        ).fetchone()
        return int(row[0]) if row else None

    def ready(self) -> bool:
        try:
            with self.lock:
                row = self.conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_reply_jobs'"
                ).fetchone()
            return bool(row)
        except Exception:
            return False

    @staticmethod
    def _row_dict(row: Any) -> dict[str, Any] | None:
        if not row:
            return None
        keys = (
            "id", "owner_user_id", "cookie_id", "event_id", "inbound_row_id",
            "chat_id", "buyer_id", "item_id", "generation", "order_id",
            "image_refs_json", "state", "stage", "reason", "attempts",
            "lease_token", "lease_until", "expires_at", "next_attempt_at",
            "submitted_count", "succeeded_count", "uncertain_count",
            "created_at", "updated_at",
        )
        data = dict(zip(keys, row))
        try:
            decoded = json.loads(str(data.get("image_refs_json") or "[]"))
        except (TypeError, ValueError):
            decoded = []
        data["image_refs"] = tuple(str(value) for value in decoded if isinstance(value, str))
        return data

    @classmethod
    def _select(cls) -> str:
        return (
            "SELECT id,owner_user_id,cookie_id,event_id,inbound_row_id,chat_id,buyer_id,item_id,"
            "generation,order_id,image_refs_json,state,stage,reason,attempts,lease_token,"
            "lease_until,expires_at,next_attempt_at,submitted_count,succeeded_count,"
            "uncertain_count,created_at,updated_at FROM ai_reply_jobs"
        )

    def get_event(self, *, owner_id: int, cookie_id: str, event_id: str) -> dict[str, Any] | None:
        if not self.ready():
            return None
        with self.lock:
            row = self.conn.execute(
                self._select() + " WHERE owner_user_id=? AND cookie_id=? AND event_id=? LIMIT 1",
                (int(owner_id), str(cookie_id), str(event_id)),
            ).fetchone()
        return self._row_dict(row)

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        if not self.ready():
            return None
        with self.lock:
            row = self.conn.execute(self._select() + " WHERE id=?", (int(job_id),)).fetchone()
        return self._row_dict(row)

    def load_inbound(self, job_id: int, *, owner_id: int, cookie_id: str) -> dict[str, Any] | None:
        """只读取恢复当前归属任务所需的持久入站字段。"""

        with self.lock:
            row = self.conn.execute(
                "SELECT j.id,j.event_id,j.chat_id,j.buyer_id,j.item_id,j.generation,j.order_id,"
                "j.image_refs_json,j.created_at,c.content "
                "FROM ai_reply_jobs j JOIN cookies k ON k.id=j.cookie_id AND k.user_id=j.owner_user_id "
                "JOIN ai_conversations c ON c.id=j.inbound_row_id AND c.cookie_id=j.cookie_id "
                "WHERE j.id=? AND j.owner_user_id=? AND j.cookie_id=? "
                "AND c.chat_id=j.chat_id AND c.user_id=j.buyer_id AND c.item_id=j.item_id "
                "AND c.event_id=j.event_id LIMIT 1",
                (int(job_id), int(owner_id), str(cookie_id)),
            ).fetchone()
        if not row:
            return None
        try:
            refs = json.loads(str(row[7] or "[]"))
        except (TypeError, ValueError):
            refs = []
        return {
            "job_id": int(row[0]),
            "event_id": str(row[1] or ""),
            "chat_id": str(row[2] or ""),
            "buyer_id": str(row[3] or ""),
            "item_id": str(row[4] or ""),
            "generation": int(row[5] or 0),
            "order_id": str(row[6] or ""),
            "image_refs": tuple(str(value) for value in refs if isinstance(value, str)),
            "observed_at": float(row[8] or 0),
            "content": str(row[9] or ""),
        }

    def _expire_and_recover_leases(self, now: float, *, owner_id: int, cookie_id: str) -> None:
        scope = (int(owner_id), str(cookie_id))
        # 已提交分段全部收到 ACK，不等于计划中的全部分段已经提交。
        # workflow_complete 仅保存在 listener 内存中，崩溃后不能用计数相等
        # 推断整轮完成。已由 finish_success 落盘的成功终态保持不变。
        self.conn.execute(
            "UPDATE ai_reply_jobs SET state='uncertain',stage='workflow_completion_unknown',"
            "reason='workflow_completion_unknown',"
            "lease_token='',lease_until=0,updated_at=? "
            "WHERE owner_user_id=? AND cookie_id=? AND state='submitted' AND lease_until>0 AND lease_until<=? "
            "AND submitted_count>0 AND succeeded_count=submitted_count AND uncertain_count=0",
            (now, *scope, now),
        )
        # 已经开始发送的任务即使进程崩溃，也只能判为结果未知，不能恢复为可重试。
        self.conn.execute(
            "UPDATE ai_reply_jobs SET state='uncertain',stage='lease_expired_after_submit',"
            "reason='send_outcome_unknown',uncertain_count=MAX(uncertain_count,submitted_count-succeeded_count),"
            "lease_token='',lease_until=0,updated_at=? "
            "WHERE owner_user_id=? AND cookie_id=? AND state='submitted' AND lease_until>0 AND lease_until<=? "
            "AND submitted_count>0 AND succeeded_count<submitted_count",
            (now, *scope, now),
        )
        # 新一代入站已经覆盖旧代次时，旧任务永久结束，不等待 TTL。
        self.conn.execute(
            "UPDATE ai_reply_jobs SET state='superseded',stage='superseded',reason='newer_generation',"
            "lease_token='',lease_until=0,updated_at=? "
            "WHERE owner_user_id=? AND cookie_id=? AND state IN ('pending','waiting','leased') "
            "AND submitted_count=0 AND NOT EXISTS (SELECT 1 FROM ai_conversation_sessions s "
            "WHERE s.cookie_id=ai_reply_jobs.cookie_id AND s.chat_id=ai_reply_jobs.chat_id "
            "AND s.buyer_id=ai_reply_jobs.buyer_id AND s.item_id=ai_reply_jobs.item_id "
            "AND s.latest_event_id=ai_reply_jobs.event_id AND s.generation=ai_reply_jobs.generation)",
            (now, *scope),
        )
        self.conn.execute(
            "UPDATE ai_reply_jobs SET state='expired',stage='expired',reason='ttl_expired',"
            "lease_token='',lease_until=0,updated_at=? "
            "WHERE owner_user_id=? AND cookie_id=? AND expires_at<=? AND submitted_count=0 "
            "AND state NOT IN ('succeeded','uncertain','failed','superseded','disabled','cancelled','expired')",
            (now, *scope, now),
        )
        self.conn.execute(
            "UPDATE ai_reply_jobs SET state='pending',stage='lease_recovered',reason='lease_expired',"
            "lease_token='',lease_until=0,next_attempt_at=?,updated_at=? "
            "WHERE owner_user_id=? AND cookie_id=? AND state='leased' AND lease_until>0 AND lease_until<=? "
            "AND submitted_count=0 AND uncertain_count=0 AND succeeded_count=0",
            (now, now, *scope, now),
        )

    def _claim(
        self,
        *,
        owner_id: int,
        cookie_id: str,
        event_id: str | None,
        now: float | None,
        lease_seconds: float,
        max_attempts: int,
        minimum_age_seconds: float,
    ) -> dict[str, Any] | None:
        if not self.ready():
            return None
        current = float(now if now is not None else time.time())
        lease = max(10.0, min(float(lease_seconds), 10 * 60))
        budget = max(1, min(int(max_attempts), 10))
        minimum_age = max(0.0, min(float(minimum_age_seconds), 30.0))
        with self.lock, self.conn:
            owned = self.conn.execute(
                "SELECT 1 FROM cookies WHERE id=? AND user_id=? LIMIT 1",
                (str(cookie_id), int(owner_id)),
            ).fetchone()
            if not owned:
                return None
            self._expire_and_recover_leases(
                current,
                owner_id=int(owner_id),
                cookie_id=str(cookie_id),
            )
            where = [
                "owner_user_id=?", "cookie_id=?", "expires_at>?", "attempts<?",
                "created_at<=?",
                "submitted_count=0", "uncertain_count=0", "succeeded_count=0",
                "(state='pending' OR (state='waiting' AND next_attempt_at>0 AND next_attempt_at<=?))",
                "next_attempt_at<=?",
                "EXISTS (SELECT 1 FROM cookies c JOIN item_info i ON i.cookie_id=c.id "
                "WHERE c.id=ai_reply_jobs.cookie_id AND c.user_id=ai_reply_jobs.owner_user_id "
                "AND i.item_id=ai_reply_jobs.item_id)",
                "EXISTS (SELECT 1 FROM ai_conversation_sessions s "
                "WHERE s.cookie_id=ai_reply_jobs.cookie_id AND s.chat_id=ai_reply_jobs.chat_id "
                "AND s.buyer_id=ai_reply_jobs.buyer_id AND s.item_id=ai_reply_jobs.item_id "
                "AND s.latest_event_id=ai_reply_jobs.event_id AND s.generation=ai_reply_jobs.generation)",
            ]
            params: list[Any] = [
                int(owner_id), str(cookie_id), current, budget,
                current - minimum_age, current, current,
            ]
            if event_id is not None:
                where.append("event_id=?")
                params.append(str(event_id))
            row = self.conn.execute(
                self._select() + " WHERE " + " AND ".join(where) + " ORDER BY created_at,id LIMIT 1",
                tuple(params),
            ).fetchone()
            if not row:
                return None
            job = self._row_dict(row)
            if not job:
                return None
            token = uuid.uuid4().hex
            updated = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='leased',stage='claimed',reason='',attempts=attempts+1,"
                "lease_token=?,lease_until=?,updated_at=? WHERE id=? AND state IN ('pending','waiting') "
                "AND submitted_count=0 AND uncertain_count=0 AND succeeded_count=0",
                (token, current + lease, current, int(job["id"])),
            )
            if updated.rowcount != 1:
                return None
            row = self.conn.execute(self._select() + " WHERE id=?", (int(job["id"]),)).fetchone()
        return self._row_dict(row)

    def claim_next(
        self,
        *,
        owner_id: int,
        cookie_id: str,
        now: float | None = None,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        minimum_age_seconds: float = DEFAULT_RECOVERY_GRACE_SECONDS,
    ) -> dict[str, Any] | None:
        return self._claim(
            owner_id=owner_id, cookie_id=cookie_id, event_id=None, now=now,
            lease_seconds=lease_seconds, max_attempts=max_attempts,
            minimum_age_seconds=minimum_age_seconds,
        )

    def claim_event(
        self,
        *,
        owner_id: int,
        cookie_id: str,
        event_id: str,
        now: float | None = None,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> dict[str, Any] | None:
        return self._claim(
            owner_id=owner_id, cookie_id=cookie_id, event_id=event_id, now=now,
            lease_seconds=lease_seconds, max_attempts=max_attempts,
            minimum_age_seconds=0.0,
        )

    def lease_valid(self, job_id: int, lease_token: str, *, now: float | None = None) -> bool:
        current = float(now if now is not None else time.time())
        with self.lock:
            row = self.conn.execute(
                "SELECT state,lease_token,lease_until,expires_at FROM ai_reply_jobs WHERE id=?",
                (int(job_id),),
            ).fetchone()
        return bool(
            row and str(row[0]) in {"leased", "submitted"}
            and str(row[1] or "") == str(lease_token or "")
            and float(row[2] or 0) > current
            and float(row[3] or 0) > current
        )

    def defer(
        self,
        job_id: int,
        lease_token: str,
        *,
        stage: str,
        reason: str,
        next_attempt_at: float = 0,
        refund_attempt: bool = False,
    ) -> bool:
        now = time.time()
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='waiting',stage=?,reason=?,next_attempt_at=?,"
                "attempts=MAX(0,attempts-?),lease_token='',lease_until=0,updated_at=? "
                "WHERE id=? AND lease_token=? AND state='leased' AND submitted_count=0",
                (
                    _reason(stage, "waiting"),
                    _reason(reason, "deferred"),
                    max(0.0, float(next_attempt_at or 0)),
                    1 if refund_attempt else 0,
                    now,
                    int(job_id),
                    str(lease_token),
                ),
            )
        return cursor.rowcount == 1

    def wake_waiting(self, *, owner_id: int, cookie_id: str, stage: str) -> int:
        now = time.time()
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='pending',stage='resumed',reason='',next_attempt_at=?,updated_at=? "
                "WHERE owner_user_id=? AND cookie_id=? AND state='waiting' AND stage=? "
                "AND submitted_count=0 AND expires_at>?",
                (now, now, int(owner_id), str(cookie_id), _reason(stage), now),
            )
        return int(cursor.rowcount or 0)

    def retry(
        self,
        job_id: int,
        lease_token: str,
        *,
        reason: str,
        delay_seconds: float,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> bool:
        now = time.time()
        job = self.get_job(job_id)
        if not job or job.get("lease_token") != str(lease_token):
            return False
        if int(job.get("submitted_count") or 0) > 0:
            return False
        if int(job.get("attempts") or 0) >= max(1, int(max_attempts)) or float(job.get("expires_at") or 0) <= now:
            return self.terminal(job_id, lease_token, state="failed", stage="retry_exhausted", reason=reason)
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='pending',stage='retry_wait',reason=?,next_attempt_at=?,"
                "lease_token='',lease_until=0,updated_at=? WHERE id=? AND lease_token=? "
                "AND state='leased' AND submitted_count=0",
                (
                    _reason(reason, "retryable"),
                    now + max(0.1, min(float(delay_seconds), 5 * 60)),
                    now,
                    int(job_id),
                    str(lease_token),
                ),
            )
        return cursor.rowcount == 1

    def terminal(
        self,
        job_id: int,
        lease_token: str,
        *,
        state: str,
        stage: str,
        reason: str,
    ) -> bool:
        if state not in TERMINAL_STATES:
            raise ValueError("invalid terminal state")
        now = time.time()
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state=?,stage=?,reason=?,lease_token='',lease_until=0,updated_at=? "
                "WHERE id=? AND lease_token=? AND state='leased' AND submitted_count=0 "
                "AND succeeded_count=0 AND uncertain_count=0",
                (state, _reason(stage, state), _reason(reason), now, int(job_id), str(lease_token)),
            )
        return cursor.rowcount == 1

    def mark_segment_submitted(self, job_id: int, lease_token: str) -> bool:
        now = time.time()
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='submitted',stage='sending',reason='',"
                "submitted_count=submitted_count+1,updated_at=? WHERE id=? AND lease_token=? "
                "AND lease_until>? AND expires_at>? AND state IN ('leased','submitted')",
                (now, int(job_id), str(lease_token), now, now),
            )
        return cursor.rowcount == 1

    def prepare_segment(
        self,
        job_id: int,
        lease_token: str,
        *,
        chat_id: str,
        buyer_id: str,
        item_id: str,
        event_id: str,
    ) -> str:
        """在传输前原子写入“已开始发送、结果未知”的双重证据。

        助手草稿与恢复任务同一事务推进；提交后即使进程崩溃，也不会自动重发。
        """

        now = time.time()
        with self.lock, self.conn:
            job = self.conn.execute(
                "SELECT state,lease_token,lease_until,expires_at,submitted_count "
                "FROM ai_reply_jobs WHERE id=?",
                (int(job_id),),
            ).fetchone()
            if not job or str(job[1] or "") != str(lease_token or ""):
                return "lease_lost"
            if str(job[0] or "") not in {"leased", "submitted"}:
                return "job_not_sendable"
            if float(job[2] or 0) <= now or float(job[3] or 0) <= now:
                return "lease_expired"

            row = self.conn.execute(
                "SELECT id,delivery_state FROM ai_conversations "
                "WHERE cookie_id=(SELECT cookie_id FROM ai_reply_jobs WHERE id=?) "
                "AND chat_id=? AND user_id=? AND item_id=? "
                "AND role IN ('assistant','assistant_generated') AND reply_to_id=? "
                "AND delivery_state IN ('draft','pending') ORDER BY id DESC LIMIT 1",
                (
                    int(job_id),
                    str(chat_id),
                    str(buyer_id),
                    str(item_id),
                    str(event_id),
                ),
            ).fetchone()
            if not row:
                already = self.conn.execute(
                    "SELECT delivery_state FROM ai_conversations "
                    "WHERE cookie_id=(SELECT cookie_id FROM ai_reply_jobs WHERE id=?) "
                    "AND chat_id=? AND user_id=? AND item_id=? "
                    "AND role IN ('assistant','assistant_generated') AND reply_to_id=? "
                    "AND delivery_state IN ('succeeded','ambiguous') LIMIT 1",
                    (
                        int(job_id),
                        str(chat_id),
                        str(buyer_id),
                        str(item_id),
                        str(event_id),
                    ),
                ).fetchone()
                if already:
                    return "already_succeeded" if str(already[0]) == "succeeded" else "already_uncertain"
                return "draft_missing"

            updated = self.conn.execute(
                "UPDATE ai_conversations SET delivery_state='ambiguous' "
                "WHERE id=? AND delivery_state IN ('draft','pending')",
                (int(row[0]),),
            )
            if updated.rowcount != 1:
                return "draft_raced"
            updated = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='submitted',stage='sending',reason='',"
                "submitted_count=submitted_count+1,updated_at=? "
                "WHERE id=? AND lease_token=? AND lease_until>? AND expires_at>? "
                "AND state IN ('leased','submitted')",
                (now, int(job_id), str(lease_token), now, now),
            )
            if updated.rowcount != 1:
                raise RuntimeError("reply_delivery_job_prepare_race")
        return "marked"

    def adopt_preexisting_outcome(
        self,
        job_id: int,
        lease_token: str,
        *,
        outcome: str,
    ) -> bool:
        """把并发发现的既有持久发送证据并入任务，禁止再次发送。"""

        normalized = str(outcome or "").strip().lower()
        if normalized not in {"succeeded", "uncertain"}:
            raise ValueError("invalid preexisting outcome")
        now = time.time()
        if normalized == "succeeded":
            state, stage, success, uncertain = "succeeded", "preexisting_success", 1, 0
        else:
            state, stage, success, uncertain = "uncertain", "preexisting_unknown", 0, 1
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state=?,stage=?,reason='durable_outbound_exists',"
                "submitted_count=MAX(submitted_count,1),succeeded_count=MAX(succeeded_count,?),"
                "uncertain_count=MAX(uncertain_count,?),lease_token='',lease_until=0,updated_at=? "
                "WHERE id=? AND lease_token=? AND state='leased' AND submitted_count=0",
                (
                    state,
                    stage,
                    success,
                    uncertain,
                    now,
                    int(job_id),
                    str(lease_token),
                ),
            )
        return cursor.rowcount == 1

    def mark_segment_outcome(
        self,
        job_id: int,
        lease_token: str,
        *,
        outcome: str,
        reason: str = "",
    ) -> bool:
        now = time.time()
        normalized = str(outcome or "").strip().lower()
        if normalized == "succeeded":
            state, stage = "submitted", "ack_success"
            counters = "succeeded_count=succeeded_count+1"
            clear = False
        elif normalized == "uncertain":
            state, stage = "uncertain", "ack_unknown"
            counters = "uncertain_count=uncertain_count+1"
            clear = True
        elif normalized == "failed":
            state, stage = "failed", "platform_rejected"
            counters = "uncertain_count=uncertain_count"
            clear = True
        else:
            raise ValueError("invalid segment outcome")
        with self.lock, self.conn:
            cursor = self.conn.execute(
                f"UPDATE ai_reply_jobs SET state=?,stage=?,reason=?,{counters},"
                "lease_token=CASE WHEN ? THEN '' ELSE lease_token END,"
                "lease_until=CASE WHEN ? THEN 0 ELSE lease_until END,updated_at=? "
                "WHERE id=? AND lease_token=? AND submitted_count>0 AND state IN ('submitted','uncertain')",
                (
                    state,
                    stage,
                    _reason(reason, "platform_rejected" if normalized == "failed" else ""),
                    1 if clear else 0,
                    1 if clear else 0,
                    now,
                    int(job_id),
                    str(lease_token),
                ),
            )
        return cursor.rowcount == 1

    def finish_success(self, job_id: int, lease_token: str, *, stage: str = "completed") -> bool:
        now = time.time()
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='succeeded',stage=?,reason='',lease_token='',lease_until=0,updated_at=? "
                "WHERE id=? AND lease_token=? AND state='submitted' AND submitted_count>0 "
                "AND uncertain_count=0 AND succeeded_count=submitted_count",
                (_reason(stage, "completed"), now, int(job_id), str(lease_token)),
            )
        return cursor.rowcount == 1

    def mark_partial(self, job_id: int, lease_token: str, *, reason: str) -> bool:
        now = time.time()
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE ai_reply_jobs SET state='uncertain',stage='partial',reason=?,lease_token='',lease_until=0,updated_at=? "
                "WHERE id=? AND lease_token=? AND submitted_count>0",
                (_reason(reason, "partial"), now, int(job_id), str(lease_token)),
            )
        return cursor.rowcount == 1

    def recent(self, cookie_id: str, owner_id: int, limit: int = 30) -> list[dict[str, Any]]:
        """返回后台安全视图，不包含聊天路由标识或图片地址。"""

        capped = max(1, min(int(limit), 100))
        if not self.ready():
            return []
        with self.lock:
            owned = self.conn.execute(
                "SELECT 1 FROM cookies WHERE id=? AND user_id=? LIMIT 1",
                (str(cookie_id), int(owner_id)),
            ).fetchone()
            if not owned:
                return []
            rows = self.conn.execute(
                "SELECT j.id,j.state,j.stage,j.reason,j.attempts,j.created_at,j.updated_at,j.expires_at,"
                "j.next_attempt_at,j.submitted_count,j.succeeded_count,j.uncertain_count,c.content "
                "FROM ai_reply_jobs j LEFT JOIN ai_conversations c ON c.id=j.inbound_row_id AND c.cookie_id=j.cookie_id "
                "WHERE j.cookie_id=? AND j.owner_user_id=? ORDER BY j.updated_at DESC,j.id DESC LIMIT ?",
                (str(cookie_id), int(owner_id), capped),
            ).fetchall()
        return [
            {
                "id": int(row[0]),
                "state": str(row[1] or ""),
                "stage": str(row[2] or ""),
                "reason": _reason(row[3]),
                "attempts": int(row[4] or 0),
                "question_preview": _safe_preview(row[12]),
                "created_at": float(row[5] or 0),
                "updated_at": float(row[6] or 0),
                "expires_at": float(row[7] or 0),
                "next_attempt_at": float(row[8] or 0),
                "submitted_count": int(row[9] or 0),
                "succeeded_count": int(row[10] or 0),
                "uncertain_count": int(row[11] or 0),
            }
            for row in rows
        ]


__all__ = [
    "AIReplyDeliveryService",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_RECOVERY_GRACE_SECONDS",
    "DEFAULT_TTL_SECONDS",
    "NO_RETRY_STATES",
    "TERMINAL_STATES",
    "migrate",
]
