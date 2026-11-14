import ast
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import types
import unittest
from types import SimpleNamespace

from services.ai_reply_delivery import AIReplyDeliveryService, NO_RETRY_STATES, migrate
from services.chat_send_scheduler import NotSent


ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / "XianyuAutoAsync.py"


def load_live_methods(*names):
    """从当前 XianyuLive 类提取指定方法，执行的仍是维护源方法体。"""
    tree = ast.parse(SOURCE_PATH.read_text(encoding="utf-8"))
    live = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "XianyuLive")
    selected = [node for node in live.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError(f"missing methods: {sorted(missing)}")
    module = ast.Module(
        body=[
            ast.ClassDef(
                name="XianyuLive",
                bases=[],
                keywords=[],
                body=selected,
                decorator_list=[],
            )
        ],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    namespace = {
        "asyncio": asyncio,
        "base64": base64,
        "hashlib": hashlib,
        "json": json,
        "re": re,
        "time": time,
        "AIReplyDeliveryService": AIReplyDeliveryService,
        "CustomerMessageOutcomeUnknown": type("CustomerMessageOutcomeUnknown", (RuntimeError,), {}),
    }
    exec(compile(module, str(SOURCE_PATH), "exec"), namespace)
    return namespace, namespace["XianyuLive"]


class RuntimeDB:
    def __init__(self):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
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
        self.conn.execute("INSERT INTO cookies(id,user_id) VALUES('acct',7)")
        self.conn.execute("INSERT INTO item_info(cookie_id,item_id) VALUES('acct','item')")
        self.conn.commit()

    def get_item_info(self, cookie_id, item_id):
        row = self.conn.execute(
            "SELECT 1 FROM item_info WHERE cookie_id=? AND item_id=?",
            (cookie_id, item_id),
        ).fetchone()
        return {"item_id": item_id} if row else None

    def seed_job(self, event_id="event-1", *, chat_id="chat", buyer_id="buyer", item_id="item"):
        now = time.time()
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO item_info(cookie_id,item_id) VALUES('acct',?)",
                (item_id,),
            )
            inbound = self.conn.execute(
                "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,event_id) "
                "VALUES('acct',?,?,?,'user','问题','received',?)",
                (chat_id, buyer_id, item_id, event_id),
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO ai_conversation_sessions VALUES('acct',?,?,?,?,1)",
                (chat_id, buyer_id, item_id, event_id),
            )
            AIReplyDeliveryService.enqueue_inbound_txn(
                self.conn,
                owner_id=7,
                cookie_id="acct",
                event_id=event_id,
                inbound_row_id=int(inbound.lastrowid),
                chat_id=chat_id,
                buyer_id=buyer_id,
                item_id=item_id,
                generation=1,
                now=now,
            )
            self.conn.execute(
                "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,reply_to_id) "
                "VALUES('acct',?,?,?,'assistant','回复','pending',?)",
                (chat_id, buyer_id, item_id, event_id),
            )
        return AIReplyDeliveryService(self).claim_event(
            owner_id=7,
            cookie_id="acct",
            event_id=event_id,
        )


class FakeLogger:
    def warning(self, *args, **kwargs):
        return None


class DeliveryTransportIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = RuntimeDB()
        self.service = AIReplyDeliveryService(self.db)
        self.ns, base = load_live_methods(
            "_request_customer_send_with_delivery",
            "_customer_send_status",
            "_direct_frame_error_summary",
        )
        self.ns["db_manager"] = self.db

        class Harness(base):
            outcome = {"code": 200}
            validation_error = None

            async def _validate_ai_reply_delivery_send(inner, **kwargs):
                if inner.validation_error:
                    raise inner.validation_error
                return inner.context

            async def _request_lwp_response(inner, *args, **kwargs):
                if isinstance(inner.outcome, BaseException):
                    raise inner.outcome
                return inner.outcome

        self.Harness = Harness

    async def asyncTearDown(self):
        self.db.conn.close()

    def harness(self, job):
        value = self.Harness()
        value.context = {
            "job_id": job["id"],
            "lease_token": job["lease_token"],
            "event_id": job["event_id"],
            "generation": job["generation"],
        }
        return value

    async def call(self, live):
        return await live._request_customer_send_with_delivery(
            websocket=object(),
            body=[{"fake": True}],
            chat_id="chat",
            buyer_id="buyer",
            item_id="item",
            event_id="event-1",
            generation=1,
            respect_pause=True,
        )

    async def test_positive_correlated_ack_persists_success(self):
        job = self.db.seed_job()
        live = self.harness(job)
        response = await self.call(live)
        self.assertEqual(response["code"], 200)
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "submitted")
        self.assertEqual((current["submitted_count"], current["succeeded_count"]), (1, 1))
        delivery = self.db.conn.execute(
            "SELECT delivery_state FROM ai_conversations WHERE reply_to_id='event-1' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        self.assertEqual(delivery, "ambiguous")

    async def test_explicit_platform_rejection_is_failed(self):
        job = self.db.seed_job()
        live = self.harness(job)
        live.outcome = {"code": 403, "reason": "denied"}
        await self.call(live)
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "failed")
        self.assertEqual(current["stage"], "platform_rejected")

    async def test_transport_timeout_after_submit_is_uncertain(self):
        job = self.db.seed_job()
        live = self.harness(job)
        live.outcome = ConnectionError("fake timeout")
        with self.assertRaises(ConnectionError):
            await self.call(live)
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "uncertain")
        self.assertEqual(current["reason"], "transport_outcome_unknown")
        self.assertIsNone(
            self.service.claim_event(owner_id=7, cookie_id="acct", event_id="event-1")
        )

    async def test_cancel_after_submit_is_uncertain(self):
        job = self.db.seed_job()
        live = self.harness(job)
        live.outcome = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.call(live)
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "uncertain")
        self.assertEqual(current["reason"], "send_cancelled_after_submit")
        self.assertIsNone(
            self.service.claim_event(owner_id=7, cookie_id="acct", event_id="event-1")
        )

    async def test_pre_send_not_sent_keeps_job_unsubmitted(self):
        job = self.db.seed_job()
        live = self.harness(job)
        live.validation_error = NotSent("connection_changed")
        with self.assertRaises(NotSent):
            await self.call(live)
        current = self.service.get_job(job["id"])
        self.assertEqual(current["state"], "leased")
        self.assertEqual(current["submitted_count"], 0)


class ClaimedDeliveryIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = RuntimeDB()
        self.service = AIReplyDeliveryService(self.db)
        self.ns, base = load_live_methods(
            "_run_claimed_ai_reply_delivery",
            "_handle_ai_reply_delivery_not_sent",
            "_ai_reply_delivery_retry_delay",
            "_chat_not_sent_reason",
            "_request_customer_send_with_delivery",
            "_customer_send_status",
            "_direct_frame_error_summary",
            "_delivery_context_matches",
            "_delivery_context",
            "_record_ai_reply_delivery_generation_result",
            "_mark_ai_reply_delivery_workflow_complete",
        )
        self.ns.update({
            "db_manager": self.db,
            "NO_RETRY_STATES": NO_RETRY_STATES,
            "logger": FakeLogger(),
        })
        self.a_ready = asyncio.Event()
        self.b_sent = asyncio.Event()
        self.first_segment_sent = asyncio.Event()
        self.never = asyncio.Event()

        class Harness(base):
            cookie_id = "acct"
            user_id = 7
            last_ai_result = "never"

            def __init__(inner):
                inner._active_ai_reply_deliveries = {}

            async def _validate_ai_reply_delivery_send(inner, **kwargs):
                context = inner._delivery_context(kwargs["event_id"], kwargs["generation"])
                if context is None:
                    raise NotSent("delivery_job_context_missing")
                return context

            async def _request_lwp_response(inner, *_args, **_kwargs):
                return {"code": 200, "headers": {"mid": "ack"}}

            async def _process_chat_message_reply(inner, *_args, **kwargs):
                quality_event = _args[-1] if _args else kwargs.get("quality_event")
                event_id = str(getattr(quality_event, "event_id", "") or "")
                generation = int(getattr(quality_event, "generation", 0) or 0)
                if event_id == "event-a":
                    inner._record_ai_reply_delivery_generation_result(
                        event_id, generation, "provider_error:synthetic",
                    )
                    inner.last_ai_result = "provider_error:synthetic"
                    self.a_ready.set()
                    await self.b_sent.wait()
                    # B intentionally overwrote the listener-wide metric before A returns.
                    self.assertEqual(inner.last_ai_result, "sent")
                    return
                if event_id == "event-b":
                    await self.a_ready.wait()
                    await inner._request_customer_send_with_delivery(
                        websocket=object(), body=[{"segment": "b"}],
                        chat_id="chat-b", buyer_id="buyer", item_id="item",
                        event_id=event_id, generation=generation, respect_pause=True,
                    )
                    inner._record_ai_reply_delivery_generation_result(event_id, generation, "generated")
                    inner._mark_ai_reply_delivery_workflow_complete(event_id, generation)
                    inner.last_ai_result = "sent"
                    self.b_sent.set()
                    return
                if event_id == "event-partial":
                    await inner._request_customer_send_with_delivery(
                        websocket=object(), body=[{"segment": 1}],
                        chat_id="chat-partial", buyer_id="buyer", item_id="item",
                        event_id=event_id, generation=generation, respect_pause=True,
                    )
                    self.first_segment_sent.set()
                    await self.never.wait()
                if event_id == "event-post":
                    await inner._request_customer_send_with_delivery(
                        websocket=object(), body=[{"segment": 1}],
                        chat_id="chat-post", buyer_id="buyer", item_id="item",
                        event_id=event_id, generation=generation, respect_pause=True,
                    )
                    inner._mark_ai_reply_delivery_workflow_complete(event_id, generation)
                    raise RuntimeError("synthetic post-send bookkeeping failure")

        self.live = Harness()

    async def asyncTearDown(self):
        self.db.conn.close()

    @staticmethod
    def quality_event(event_id):
        return SimpleNamespace(event_id=event_id, generation=1, mode="on")

    async def run_job(self, job, *, chat_id, event_id):
        return await self.live._run_claimed_ai_reply_delivery(
            job,
            websocket=object(),
            send_user_name="buyer",
            send_user_id="buyer",
            send_message="问题",
            item_id="item",
            chat_id=chat_id,
            msg_time="2026-09-16 00:00:00",
            quality_event=self.quality_event(event_id),
        )

    async def test_concurrent_generation_failure_is_scoped_to_its_job(self):
        job_a = self.db.seed_job("event-a", chat_id="chat-a")
        job_b = self.db.seed_job("event-b", chat_id="chat-b")
        results = await asyncio.gather(
            self.run_job(job_a, chat_id="chat-a", event_id="event-a"),
            self.run_job(job_b, chat_id="chat-b", event_id="event-b"),
            return_exceptions=True,
        )
        self.assertIsInstance(results[0], NotSent)
        self.assertIsNone(results[1])
        current_a = self.service.get_job(job_a["id"])
        current_b = self.service.get_job(job_b["id"])
        self.assertEqual((current_a["state"], current_a["stage"], current_a["reason"]),
                         ("pending", "retry_wait", "generation_failed"))
        self.assertEqual((current_b["state"], current_b["stage"]),
                         ("succeeded", "completed"))

    async def test_cancel_after_first_of_multiple_segments_is_partial_not_success(self):
        job = self.db.seed_job("event-partial", chat_id="chat-partial")
        task = asyncio.create_task(
            self.run_job(job, chat_id="chat-partial", event_id="event-partial")
        )
        await asyncio.wait_for(self.first_segment_sent.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        current = self.service.get_job(job["id"])
        self.assertEqual((current["state"], current["stage"], current["reason"]),
                         ("uncertain", "partial", "cancelled_after_partial"))
        self.assertEqual((current["submitted_count"], current["succeeded_count"]), (1, 1))

    async def test_one_segment_complete_then_post_send_error_stays_success(self):
        job = self.db.seed_job("event-post", chat_id="chat-post")
        await self.run_job(job, chat_id="chat-post", event_id="event-post")
        current = self.service.get_job(job["id"])
        self.assertEqual((current["state"], current["stage"]),
                         ("succeeded", "post_send_error"))
        self.assertEqual((current["submitted_count"], current["succeeded_count"]), (1, 1))


class AckPreservationIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = RuntimeDB()
        self.ns, base = load_live_methods("_preserve_ack_failed_normal_chat")
        self.ns.update(
            {
                "db_manager": self.db,
                "conversation_quality_mode": lambda _cookie_id: "on",
                "IMAGE_PLACEHOLDER": "[图片]",
                "logger": FakeLogger(),
                "decrypt": lambda value: value,
                "normalize_operation_message": lambda value: value,
                "extract_inbound_content": lambda message: SimpleNamespace(
                    text=str(message["1"]["10"].get("reminderContent") or ""),
                    images=(),
                ),
            }
        )

        class AtomicState:
            def __init__(inner, db):
                inner.db = db

            def record_inbound(inner, **kwargs):
                now = float(kwargs.get("observed_at") or time.time())
                with inner.db.lock, inner.db.conn:
                    cursor = inner.db.conn.execute(
                        "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,event_id) "
                        "VALUES(?,?,?,?,? ,?,'received',?)",
                        (
                            kwargs["cookie_id"], kwargs["chat_id"], kwargs["buyer_id"],
                            kwargs["item_id"], "user", kwargs["content"], kwargs["event_id"],
                        ),
                    )
                    inner.db.conn.execute(
                        "INSERT OR REPLACE INTO ai_conversation_sessions VALUES(?,?,?,?,?,1)",
                        (
                            kwargs["cookie_id"], kwargs["chat_id"], kwargs["buyer_id"],
                            kwargs["item_id"], kwargs["event_id"],
                        ),
                    )
                    AIReplyDeliveryService.enqueue_inbound_txn(
                        inner.db.conn,
                        owner_id=7,
                        cookie_id=kwargs["cookie_id"],
                        event_id=kwargs["event_id"],
                        inbound_row_id=int(cursor.lastrowid),
                        chat_id=kwargs["chat_id"],
                        buyer_id=kwargs["buyer_id"],
                        item_id=kwargs["item_id"],
                        generation=1,
                        image_refs=kwargs.get("image_refs"),
                        now=now,
                    )
                return SimpleNamespace(mode="on", conversation_id=int(cursor.lastrowid), generation=1)

        self.ns["AIConversationStateService"] = AtomicState
        ai_module = types.ModuleType("ai_reply_engine")
        ai_module.ai_reply_engine = SimpleNamespace(is_ai_enabled=lambda _cookie_id: True)
        self.previous_ai_module = sys.modules.get("ai_reply_engine")
        sys.modules["ai_reply_engine"] = ai_module

        class Harness(base):
            cookie_id = "acct"
            myid = "seller"

            def _ai_reply_repair_enabled(inner):
                return True

            def is_sync_package(inner, _message_data):
                return True

            def is_chat_message(inner, _message):
                return True

            def _is_auto_delivery_trigger(inner, _message):
                return False

            def extract_item_id_from_message(inner, _message):
                return "item"

            def _extract_message_id(inner, _message):
                return "ack-event"

        self.live = Harness()

    async def asyncTearDown(self):
        if self.previous_ai_module is None:
            sys.modules.pop("ai_reply_engine", None)
        else:
            sys.modules["ai_reply_engine"] = self.previous_ai_module
        self.db.conn.close()

    async def test_ack_false_preserves_only_normal_chat_as_inbound_and_job(self):
        message = {
            "1": {
                "2": "chat@goofish",
                "5": int(time.time() * 1000),
                "10": {
                    "senderUserId": "buyer",
                    "reminderContent": "还在吗",
                    "reminderUrl": "https://example.invalid/?itemId=item&x=1",
                },
            }
        }
        encoded = base64.b64encode(json.dumps(message).encode()).decode()
        frame = {"body": {"syncPushPackage": {"data": [{"data": encoded}]}}}
        self.assertTrue(await self.live._preserve_ack_failed_normal_chat(frame))
        inbound = self.db.conn.execute(
            "SELECT event_id,content FROM ai_conversations WHERE role='user'"
        ).fetchall()
        jobs = self.db.conn.execute("SELECT event_id,state FROM ai_reply_jobs").fetchall()
        self.assertEqual(inbound, [("ack-event", "还在吗")])
        self.assertEqual(jobs, [("ack-event", "pending")])


class AckBranchStructureTests(unittest.TestCase):
    def test_ack_failure_branches_preserve_then_close(self):
        tree = ast.parse(SOURCE_PATH.read_text(encoding="utf-8"))
        live = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "XianyuLive")
        methods = {
            node.name: node
            for node in live.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for name in ("handle_message", "_websocket_reader_loop"):
            calls = [
                node.func.attr
                for node in ast.walk(methods[name])
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            ]
            self.assertIn("_preserve_ack_failed_normal_chat", calls)
            self.assertIn("_close_dead_websocket", calls)


if __name__ == "__main__":
    unittest.main()
