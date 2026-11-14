import json
import os
import sqlite3
import sys
import threading
import types
import unittest


try:
    import loguru  # noqa: F401
except ModuleNotFoundError:
    class _Logger:
        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    module = types.ModuleType("loguru")
    module.logger = _Logger()
    sys.modules["loguru"] = module


from services.ai_conversation_state import (  # noqa: E402
    AIConversationStateService,
    QUALITY_ACCOUNTS_ENV,
    QUALITY_MODE_ENV,
    migrate as migrate_state,
)
from services.ai_reply_delivery import AIReplyDeliveryService, migrate as migrate_delivery  # noqa: E402


class TempDB:
    def __init__(self):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.executescript(
            """
            CREATE TABLE cookies(id TEXT PRIMARY KEY,user_id INTEGER NOT NULL);
            CREATE TABLE item_info(cookie_id TEXT NOT NULL,item_id TEXT NOT NULL,PRIMARY KEY(cookie_id,item_id));
            CREATE TABLE system_settings(key TEXT PRIMARY KEY,value TEXT);
            """
        )
        self.conn.execute("INSERT INTO cookies VALUES('acct',7)")
        self.conn.execute("INSERT INTO item_info VALUES('acct','item')")
        self.conn.execute(
            "INSERT INTO system_settings VALUES('ai_reply_repair_rollout',?)",
            (json.dumps({"mode": "on", "accounts": [{"user_id": 7, "account_id": "acct"}]}),),
        )
        migrate_state(self.conn.cursor())
        migrate_delivery(self.conn.cursor())
        self.conn.commit()


class RecordInboundDeliveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.old_mode = os.environ.get(QUALITY_MODE_ENV)
        self.old_accounts = os.environ.get(QUALITY_ACCOUNTS_ENV)
        os.environ[QUALITY_MODE_ENV] = "on"
        os.environ[QUALITY_ACCOUNTS_ENV] = "acct"
        self.db = TempDB()
        self.state = AIConversationStateService(self.db)
        self.delivery = AIReplyDeliveryService(self.db)

    def tearDown(self):
        self.db.conn.close()
        if self.old_mode is None:
            os.environ.pop(QUALITY_MODE_ENV, None)
        else:
            os.environ[QUALITY_MODE_ENV] = self.old_mode
        if self.old_accounts is None:
            os.environ.pop(QUALITY_ACCOUNTS_ENV, None)
        else:
            os.environ[QUALITY_ACCOUNTS_ENV] = self.old_accounts

    def test_new_inbound_atomically_creates_same_generation_job(self):
        event = self.state.record_inbound(
            cookie_id="acct",
            chat_id="chat",
            buyer_id="buyer",
            item_id="item",
            event_id="event-1",
            content="问题",
        )
        self.assertEqual((event.mode, event.generation, event.duplicate), ("on", 1, False))
        job = self.delivery.get_event(owner_id=7, cookie_id="acct", event_id="event-1")
        self.assertIsNotNone(job)
        self.assertEqual(job["inbound_row_id"], event.conversation_id)
        self.assertEqual(job["generation"], event.generation)
        self.assertEqual(job["state"], "pending")

    def test_duplicate_inbound_reuses_job_without_resetting_unknown(self):
        event = self.state.record_inbound(
            cookie_id="acct", chat_id="chat", buyer_id="buyer", item_id="item",
            event_id="event-1", content="问题",
        )
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE ai_reply_jobs SET state='uncertain',stage='ack_unknown',submitted_count=1,uncertain_count=1 "
                "WHERE event_id='event-1'"
            )
        duplicate = self.state.record_inbound(
            cookie_id="acct", chat_id="chat", buyer_id="buyer", item_id="item",
            event_id="event-1", content="问题",
        )
        self.assertTrue(duplicate.duplicate)
        self.assertEqual(duplicate.conversation_id, event.conversation_id)
        job = self.delivery.get_event(owner_id=7, cookie_id="acct", event_id="event-1")
        self.assertEqual(job["state"], "uncertain")
        self.assertEqual(job["submitted_count"], 1)
        self.assertEqual(job["uncertain_count"], 1)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM ai_reply_jobs").fetchone()[0], 1)

    def test_rollout_off_records_quality_event_without_delivery_job(self):
        self.db.conn.execute(
            "UPDATE system_settings SET value=? WHERE key='ai_reply_repair_rollout'",
            (json.dumps({"mode": "on", "accounts": [{"user_id": 8, "account_id": "acct"}]}),),
        )
        self.db.conn.commit()
        event = self.state.record_inbound(
            cookie_id="acct", chat_id="chat", buyer_id="buyer", item_id="item",
            event_id="event-off", content="问题",
        )
        self.assertEqual(event.mode, "on")
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM ai_reply_jobs WHERE event_id='event-off'").fetchone()[0],
            0,
        )


if __name__ == "__main__":
    unittest.main()
