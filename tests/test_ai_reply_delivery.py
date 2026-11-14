import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from services.ai_reply_delivery import AIReplyDeliveryService, migrate


class TempDB:
    def __init__(self):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(
            """
            CREATE TABLE cookies(id TEXT PRIMARY KEY,user_id INTEGER,status INTEGER DEFAULT 1);
            CREATE TABLE item_info(cookie_id TEXT NOT NULL,item_id TEXT NOT NULL,PRIMARY KEY(cookie_id,item_id));
            CREATE TABLE ai_conversations(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,chat_id TEXT NOT NULL,user_id TEXT NOT NULL,item_id TEXT NOT NULL,
                role TEXT NOT NULL,content TEXT NOT NULL,delivery_state TEXT NOT NULL DEFAULT 'received',
                event_id TEXT,reply_to_id TEXT,metadata_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE ai_conversation_sessions(
                cookie_id TEXT NOT NULL,chat_id TEXT NOT NULL,buyer_id TEXT NOT NULL,item_id TEXT NOT NULL,
                latest_event_id TEXT NOT NULL,generation INTEGER NOT NULL,
                PRIMARY KEY(cookie_id,chat_id,buyer_id,item_id)
            );
            """
        )
        migrate(self.conn.cursor())
        self.conn.commit()

    def seed_account(self, cookie_id="acct", owner=7, item_id="item"):
        self.conn.execute("INSERT INTO cookies(id,user_id) VALUES(?,?)", (cookie_id, owner))
        self.conn.execute("INSERT INTO item_info(cookie_id,item_id) VALUES(?,?)", (cookie_id, item_id))
        self.conn.commit()

    def seed_inbound(
        self,
        *,
        cookie_id="acct",
        owner=7,
        event_id="event-1",
        chat_id="chat",
        buyer_id="buyer",
        item_id="item",
        generation=1,
        content="你好",
        now=None,
        ttl=900,
    ):
        now = float(now if now is not None else time.time())
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,event_id) "
                "VALUES(?,?,?,?,? ,?,'received',?)",
                (cookie_id, chat_id, buyer_id, item_id, "user", content, event_id),
            )
            inbound_id = int(cursor.lastrowid)
            self.conn.execute(
                "INSERT OR REPLACE INTO ai_conversation_sessions"
                "(cookie_id,chat_id,buyer_id,item_id,latest_event_id,generation) VALUES(?,?,?,?,?,?)",
                (cookie_id, chat_id, buyer_id, item_id, event_id, generation),
            )
            job_id = AIReplyDeliveryService.enqueue_inbound_txn(
                self.conn,
                owner_id=owner,
                cookie_id=cookie_id,
                event_id=event_id,
                inbound_row_id=inbound_id,
                chat_id=chat_id,
                buyer_id=buyer_id,
                item_id=item_id,
                generation=generation,
                now=now,
                ttl_seconds=ttl,
            )
        return job_id

    def seed_reply(
        self,
        *,
        cookie_id="acct",
        event_id="event-1",
        chat_id="chat",
        buyer_id="buyer",
        item_id="item",
        state="pending",
        content="回复",
    ):
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,reply_to_id) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (cookie_id, chat_id, buyer_id, item_id, "assistant", content, state, event_id),
            )
        return int(cursor.lastrowid)


class AIReplyDeliveryServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDB()
        self.db.seed_account()
        self.service = AIReplyDeliveryService(self.db)

    def tearDown(self):
        self.db.conn.close()

    def claim(self, event_id="event-1", now=None):
        return self.service.claim_event(
            owner_id=7,
            cookie_id="acct",
            event_id=event_id,
            now=now,
        )

    def test_inbound_and_job_rollback_together(self):
        try:
            with self.db.lock, self.db.conn:
                cursor = self.db.conn.execute(
                    "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,event_id) "
                    "VALUES('acct','chat','buyer','item','user','回滚','received','rollback-event')"
                )
                self.db.conn.execute(
                    "INSERT INTO ai_conversation_sessions VALUES('acct','chat','buyer','item','rollback-event',1)"
                )
                AIReplyDeliveryService.enqueue_inbound_txn(
                    self.db.conn,
                    owner_id=7,
                    cookie_id="acct",
                    event_id="rollback-event",
                    inbound_row_id=int(cursor.lastrowid),
                    chat_id="chat",
                    buyer_id="buyer",
                    item_id="item",
                    generation=1,
                )
                raise RuntimeError("rollback")
        except RuntimeError:
            pass
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM ai_conversations WHERE event_id='rollback-event'").fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM ai_reply_jobs WHERE event_id='rollback-event'").fetchone()[0],
            0,
        )

    def test_success_is_terminal_and_not_reclaimed(self):
        self.db.seed_inbound()
        self.db.seed_reply()
        job = self.claim()
        self.assertIsNotNone(job)
        self.assertEqual(
            self.service.prepare_segment(
                job["id"], job["lease_token"],
                chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
            ),
            "marked",
        )
        self.assertTrue(self.service.mark_segment_outcome(job["id"], job["lease_token"], outcome="succeeded"))
        self.assertTrue(self.service.finish_success(job["id"], job["lease_token"]))
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "succeeded")
        self.assertEqual((current["submitted_count"], current["succeeded_count"]), (1, 1))
        self.assertIsNone(self.claim())

    def test_duplicate_enqueue_keeps_existing_send_evidence(self):
        job_id = self.db.seed_inbound()
        self.db.seed_reply()
        job = self.claim()
        self.service.prepare_segment(
            job["id"], job["lease_token"],
            chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
        )
        self.service.mark_segment_outcome(
            job["id"], job["lease_token"], outcome="uncertain", reason="ack_unknown"
        )
        inbound_id = self.db.conn.execute(
            "SELECT id FROM ai_conversations WHERE role='user' AND event_id='event-1'"
        ).fetchone()[0]
        with self.db.lock, self.db.conn:
            duplicate_id = AIReplyDeliveryService.enqueue_inbound_txn(
                self.db.conn,
                owner_id=7,
                cookie_id="acct",
                event_id="event-1",
                inbound_row_id=inbound_id,
                chat_id="chat",
                buyer_id="buyer",
                item_id="item",
                generation=1,
            )
        self.assertEqual(duplicate_id, job_id)
        current = self.service.get_job(job_id)
        self.assertEqual(current["state"], "uncertain")
        self.assertEqual(current["submitted_count"], 1)
        self.assertEqual(current["uncertain_count"], 1)

    def test_explicit_rejection_is_terminal(self):
        self.db.seed_inbound()
        self.db.seed_reply()
        job = self.claim()
        self.service.prepare_segment(
            job["id"], job["lease_token"],
            chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
        )
        self.assertTrue(
            self.service.mark_segment_outcome(
                job["id"], job["lease_token"], outcome="failed", reason="platform_rejected"
            )
        )
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "failed")
        self.assertEqual(current["submitted_count"], 1)
        self.assertIsNone(self.claim())

    def test_unknown_ack_is_terminal_and_not_reclaimed(self):
        self.db.seed_inbound()
        self.db.seed_reply()
        job = self.claim()
        self.service.prepare_segment(
            job["id"], job["lease_token"],
            chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
        )
        self.service.mark_segment_outcome(
            job["id"], job["lease_token"], outcome="uncertain", reason="ack_unknown"
        )
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "uncertain")
        self.assertEqual(current["uncertain_count"], 1)
        self.assertIsNone(self.claim())

    def test_crash_after_write_before_send_becomes_uncertain_when_lease_expires(self):
        now = time.time()
        self.db.seed_inbound(now=now)
        self.db.seed_reply()
        job = self.service.claim_event(
            owner_id=7, cookie_id="acct", event_id="event-1", now=now, lease_seconds=10
        )
        self.service.prepare_segment(
            job["id"], job["lease_token"],
            chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
        )
        self.assertIsNone(
            self.service.claim_event(
                owner_id=7, cookie_id="acct", event_id="event-1", now=now + 11
            )
        )
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "uncertain")
        self.assertEqual(current["stage"], "lease_expired_after_submit")

    def test_crash_after_positive_ack_requires_persisted_workflow_completion(self):
        now = time.time()
        self.db.seed_inbound(now=now)
        self.db.seed_reply()
        job = self.service.claim_event(
            owner_id=7, cookie_id="acct", event_id="event-1", now=now, lease_seconds=10
        )
        self.service.prepare_segment(
            job["id"], job["lease_token"],
            chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
        )
        self.service.mark_segment_outcome(job["id"], job["lease_token"], outcome="succeeded")
        self.assertIsNone(
            self.service.claim_event(
                owner_id=7, cookie_id="acct", event_id="event-1", now=now + 11
            )
        )
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "uncertain")
        self.assertEqual(current["stage"], "workflow_completion_unknown")
        self.assertEqual((current["submitted_count"], current["succeeded_count"]), (1, 1))
        self.assertEqual(current["uncertain_count"], 0)

    def test_database_reopen_after_first_ack_does_not_complete_whole_round(self):
        now = time.time()
        self.db.seed_inbound(now=now)
        self.db.seed_reply(content="第一段；第二段尚未创建")
        job = self.service.claim_event(
            owner_id=7, cookie_id="acct", event_id="event-1", now=now, lease_seconds=10,
        )
        self.assertEqual(self.service.prepare_segment(
            job["id"], job["lease_token"],
            chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
        ), "marked")
        self.assertTrue(self.service.mark_segment_outcome(
            job["id"], job["lease_token"], outcome="succeeded",
        ))
        # 模拟重启：只带持久数据库，不带 listener 的内存完成标记。
        with tempfile.TemporaryDirectory(prefix="reply-recovery-test-") as directory:
            path = Path(directory) / "recovery.sqlite3"
            stored = sqlite3.connect(path)
            try:
                self.db.conn.backup(stored)
            finally:
                stored.close()
            reopened = sqlite3.connect(path)
            try:
                recovered = AIReplyDeliveryService(SimpleNamespace(
                    conn=reopened, lock=threading.RLock(),
                ))
                self.assertIsNone(recovered.claim_event(
                    owner_id=7, cookie_id="acct", event_id="event-1", now=now + 11,
                ))
                current = recovered.get_job(job["id"])
                self.assertEqual(current["state"], "uncertain")
                self.assertEqual(current["reason"], "workflow_completion_unknown")
                self.assertEqual((current["submitted_count"], current["succeeded_count"]), (1, 1))
                self.assertIsNone(recovered.claim_event(
                    owner_id=7, cookie_id="acct", event_id="event-1", now=now + 12,
                ))
            finally:
                reopened.close()

    def test_persisted_workflow_success_stays_success_after_lease_deadline(self):
        now = time.time()
        self.db.seed_inbound(now=now)
        self.db.seed_reply()
        job = self.service.claim_event(
            owner_id=7, cookie_id="acct", event_id="event-1", now=now, lease_seconds=10,
        )
        self.assertEqual(self.service.prepare_segment(
            job["id"], job["lease_token"],
            chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
        ), "marked")
        self.assertTrue(self.service.mark_segment_outcome(
            job["id"], job["lease_token"], outcome="succeeded",
        ))
        self.assertTrue(self.service.finish_success(job["id"], job["lease_token"]))
        self.assertIsNone(self.claim(now=now + 11))
        current = self.service.get_job(job["id"])
        self.assertEqual((current["state"], current["stage"]), ("succeeded", "completed"))

    def test_proven_not_sent_can_retry_with_attempt_budget(self):
        now = time.time()
        self.db.seed_inbound(now=now)
        first = self.claim(now=now)
        self.assertTrue(
            self.service.retry(first["id"], first["lease_token"], reason="connection_changed", delay_seconds=2)
        )
        self.assertIsNone(self.claim(now=now + 1))
        second = self.claim(now=now + 3)
        self.assertIsNotNone(second)
        self.assertEqual(second["attempts"], 2)

    def test_cancel_before_submit_is_retryable(self):
        now = time.time()
        self.db.seed_inbound(now=now)
        first = self.claim(now=now)
        self.assertTrue(
            self.service.retry(
                first["id"], first["lease_token"], reason="processing_cancelled", delay_seconds=0.1
            )
        )
        second = self.claim(now=now + 1)
        self.assertIsNotNone(second)
        self.assertEqual(second["submitted_count"], 0)

    def test_background_recovery_respects_debounce_grace(self):
        now = time.time()
        self.db.seed_inbound(now=now)
        self.assertIsNone(
            self.service.claim_next(owner_id=7, cookie_id="acct", now=now + 0.5)
        )
        self.assertIsNotNone(
            self.service.claim_next(owner_id=7, cookie_id="acct", now=now + 1.1)
        )

    def test_expired_unsubmitted_job_is_terminal(self):
        now = time.time()
        job_id = self.db.seed_inbound(now=now, ttl=30)
        self.assertIsNone(
            self.service.claim_next(owner_id=7, cookie_id="acct", now=now + 31)
        )
        current = self.service.get_job(job_id)
        self.assertEqual(current["state"], "expired")
        self.assertEqual(current["stage"], "expired")

    def test_waiting_login_needs_explicit_wake(self):
        self.db.seed_inbound()
        job = self.claim()
        self.assertTrue(
            self.service.defer(
                job["id"], job["lease_token"], stage="waiting_login",
                reason="session_requires_human_action", refund_attempt=True,
            )
        )
        self.assertIsNone(self.claim(now=time.time() + 500))
        self.assertEqual(self.service.wake_waiting(owner_id=7, cookie_id="acct", stage="waiting_login"), 1)
        self.assertIsNotNone(self.claim(now=time.time() + 1))

    def test_new_generation_supersedes_old_unsubmitted_job(self):
        self.db.seed_inbound(event_id="old-event", generation=1)
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE ai_conversation_sessions SET latest_event_id='new-event',generation=2 "
                "WHERE cookie_id='acct' AND chat_id='chat' AND buyer_id='buyer' AND item_id='item'"
            )
        self.assertIsNone(self.claim(event_id="old-event"))
        old = self.service.get_event(owner_id=7, cookie_id="acct", event_id="old-event")
        self.assertEqual(old["state"], "superseded")

    def test_owner_change_and_cross_tenant_reads_fail_closed(self):
        self.db.seed_inbound(content="联系 test@example.com https://example.test/ 123456789")
        self.assertIsNone(self.service.claim_event(owner_id=8, cookie_id="acct", event_id="event-1"))
        self.assertEqual(self.service.recent("acct", 8), [])
        self.assertIsNone(self.service.load_inbound(1, owner_id=8, cookie_id="acct"))
        recent = self.service.recent("acct", 7)
        self.assertEqual(len(recent), 1)
        self.assertNotIn("event_id", recent[0])
        self.assertNotIn("chat_id", recent[0])
        self.assertNotIn("buyer_id", recent[0])
        self.assertNotIn("item_id", recent[0])
        self.assertNotIn("http", recent[0]["question_preview"])
        self.assertNotIn("@", recent[0]["question_preview"])
        self.assertNotIn("123456789", recent[0]["question_preview"])

    def test_multi_segment_partial_success_never_reclaims_whole_round(self):
        self.db.seed_inbound()
        self.db.seed_reply(content="第一段")
        self.db.seed_reply(content="第二段")
        job = self.claim()
        self.assertEqual(
            self.service.prepare_segment(
                job["id"], job["lease_token"],
                chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
            ),
            "marked",
        )
        self.service.mark_segment_outcome(job["id"], job["lease_token"], outcome="succeeded")
        self.assertEqual(
            self.service.prepare_segment(
                job["id"], job["lease_token"],
                chat_id="chat", buyer_id="buyer", item_id="item", event_id="event-1",
            ),
            "marked",
        )
        self.service.mark_segment_outcome(
            job["id"], job["lease_token"], outcome="uncertain", reason="transport_outcome_unknown"
        )
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "uncertain")
        self.assertEqual(current["submitted_count"], 2)
        self.assertEqual(current["succeeded_count"], 1)
        self.assertEqual(current["uncertain_count"], 1)
        self.assertIsNone(self.claim())

    def test_backfill_scope_does_not_adopt_other_chat_outcome(self):
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,reply_to_id) "
                "VALUES('acct','other-chat','buyer','item','assistant','旧回复','ambiguous','same-event')"
            )
        self.db.seed_inbound(event_id="same-event")
        job = self.service.get_event(owner_id=7, cookie_id="acct", event_id="same-event")
        self.assertEqual(job["state"], "pending")


if __name__ == "__main__":
    unittest.main()
