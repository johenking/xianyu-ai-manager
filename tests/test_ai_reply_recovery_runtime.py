import asyncio
import contextvars
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


if "loguru" not in sys.modules:
    loguru = types.ModuleType("loguru")

    class _Logger:
        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    loguru.logger = _Logger()
    sys.modules["loguru"] = loguru


if "services.chat_send_scheduler" not in sys.modules:
    scheduler = types.ModuleType("services.chat_send_scheduler")

    class NotSent(Exception):
        def __init__(self, reason: str):
            self.reason = str(reason)
            super().__init__(self.reason)

    scheduler.NotSent = NotSent
    sys.modules["services.chat_send_scheduler"] = scheduler


from services.ai_reply_recovery import AIReplyRecoveryStore, install_schema  # noqa: E402
import services.ai_reply_recovery_runtime as runtime_mod  # noqa: E402


NotSent = sys.modules["services.chat_send_scheduler"].NotSent


class RuntimeDB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS cookies(
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cookie_status(
                cookie_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS ai_conversation_sessions(
                cookie_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                buyer_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                latest_event_id TEXT NOT NULL,
                generation INTEGER NOT NULL,
                PRIMARY KEY(cookie_id,chat_id,buyer_id,item_id)
            );
            CREATE TABLE IF NOT EXISTS ai_conversations(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                delivery_state TEXT NOT NULL DEFAULT 'pending',
                reply_to_id TEXT
            );
            """
        )
        install_schema(self.conn)
        self.conn.commit()
        self.refresh = {}

    def close(self):
        self.conn.close()

    def seed_account(self, cookie_id: str, owner_id: int = 7):
        with self.lock, self.conn:
            self.conn.execute("INSERT OR REPLACE INTO users(id,is_active) VALUES(?,1)", (owner_id,))
            self.conn.execute("INSERT OR REPLACE INTO cookies(id,user_id) VALUES(?,?)", (cookie_id, owner_id))
            self.conn.execute("INSERT OR REPLACE INTO cookie_status(cookie_id,enabled) VALUES(?,1)", (cookie_id,))

    def seed_session(self, cookie_id: str, chat_id: str, buyer_id: str, item_id: str,
                     quality_event_id: str, generation: int = 1):
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO ai_conversation_sessions"
                "(cookie_id,chat_id,buyer_id,item_id,latest_event_id,generation) VALUES(?,?,?,?,?,?)",
                (cookie_id, chat_id, buyer_id, item_id, quality_event_id, generation),
            )

    def get_cookie_user_id(self, cookie_id):
        with self.lock:
            row = self.conn.execute("SELECT user_id FROM cookies WHERE id=?", (cookie_id,)).fetchone()
        return row[0] if row else None

    def get_cookie_status(self, cookie_id):
        with self.lock:
            row = self.conn.execute("SELECT enabled FROM cookie_status WHERE cookie_id=?", (cookie_id,)).fetchone()
        return bool(row[0]) if row else True

    def get_account_session_refresh(self, cookie_id):
        return dict(self.refresh.get(cookie_id, {"state": "success"}))

    def get_all_cookies(self):
        with self.lock:
            rows = self.conn.execute("SELECT id FROM cookies ORDER BY id").fetchall()
        return {row[0]: "redacted" for row in rows}


class PauseManager:
    def __init__(self):
        self.paused = set()

    def is_chat_paused(self, chat_id, cookie_id):
        return (str(cookie_id), str(chat_id)) in self.paused

    def get_remaining_pause_time(self, chat_id, cookie_id):
        return 30 if self.is_chat_paused(chat_id, cookie_id) else 0


class FakeWebSocket:
    def __init__(self):
        self.closed = False


class FakeLive:
    registry = {}

    def __init__(self, cookie_id: str, owner_id: int):
        self.cookie_id = cookie_id
        self.user_id = owner_id
        self.ws = FakeWebSocket()
        self._websocket_bootstrap_active = False
        self.message_debounce_delay = 1
        self.process_handler = None
        self.request_handler = None
        self.request_calls = []
        self.scheduler_calls = []
        self.legacy_marker_calls = []
        self.legacy_marker_result = "marked"
        self.legacy_marker_handler = None
        FakeLive.registry[cookie_id] = self

    @classmethod
    def get_instance(cls, cookie_id):
        return cls.registry.get(cookie_id)

    def _extract_message_id(self, message_data):
        return str((message_data or {}).get("event_id") or "")

    def _session_refresh_blocks_listener(self, refresh):
        return str((refresh or {}).get("state") or "") in {
            "manual_reauth_required", "human_verification_required", "verification_required"
        }

    async def _process_chat_message_reply(self, *args):
        if self.process_handler is None:
            return None
        return await self.process_handler(*args)

    async def _request_lwp_response(self, websocket, route, body=None, timeout=None):
        self.request_calls.append((websocket, route, body, timeout))
        if self.request_handler is not None:
            return await self.request_handler(websocket, route, body, timeout)
        return {"code": 200}

    def _customer_send_status(self, response):
        code = int((response or {}).get("code") or 0)
        if code == 200:
            return "succeeded"
        if code:
            return "failed"
        return "ambiguous"

    async def _mark_quality_send_started_ambiguous(self, *, chat_id, buyer_id, item_id, event_id):
        call = {
            "chat_id": str(chat_id),
            "buyer_id": str(buyer_id),
            "item_id": str(item_id),
            "event_id": str(event_id),
        }
        self.legacy_marker_calls.append(call)
        if self.legacy_marker_handler is not None:
            return await self.legacy_marker_handler(**call)
        return self.legacy_marker_result

    async def _run_chat_stability_send(self, **kwargs):
        self.scheduler_calls.append({k: v for k, v in kwargs.items() if k != "send_callable"})
        # Deliberately execute the closure in a fresh Context: runtime correctness
        # must come from the explicit ReplyTurn capture, not inherited ContextVar.
        task = asyncio.create_task(kwargs["send_callable"](), context=contextvars.Context())
        return await task


class EngineGate:
    def __init__(self):
        self.enabled = {}

    def is_ai_enabled(self, cookie_id):
        return self.enabled.get(str(cookie_id), True)


ENGINE = EngineGate()
QUALITY = {}
PAUSE = PauseManager()


def install_runtime_dependency_fixtures(db: RuntimeDB):
    ai_module = types.ModuleType("ai_reply_engine")
    ai_module.ai_reply_engine = ENGINE
    sys.modules["ai_reply_engine"] = ai_module

    config = types.ModuleType("config")
    config.AUTO_REPLY = {"enabled": True}
    sys.modules["config"] = config

    state = types.ModuleType("services.ai_conversation_state")

    class AIConversationStateService:
        def __init__(self, database):
            self.db = database

        def get_session(self, cookie_id, chat_id, buyer_id, item_id):
            with self.db.lock:
                row = self.db.conn.execute(
                    "SELECT latest_event_id,generation FROM ai_conversation_sessions "
                    "WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=?",
                    (cookie_id, chat_id, buyer_id, item_id),
                ).fetchone()
            if not row:
                return {}
            return {"latest_event_id": row[0], "generation": row[1]}

    state.AIConversationStateService = AIConversationStateService
    state.quality_mode = lambda cookie_id: QUALITY.get(str(cookie_id), "on")
    sys.modules["services.ai_conversation_state"] = state

    xianyu = types.ModuleType("XianyuAutoAsync")
    xianyu.XianyuLive = FakeLive
    xianyu.pause_manager = PAUSE

    class CustomerMessageOutcomeUnknown(RuntimeError):
        pass

    xianyu.CustomerMessageOutcomeUnknown = CustomerMessageOutcomeUnknown
    sys.modules["XianyuAutoAsync"] = xianyu

    db_mod = types.ModuleType("db_manager")
    db_mod.db_manager = db
    sys.modules["db_manager"] = db_mod


class RuntimeSQLiteIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeLive.registry.clear()
        ENGINE.enabled.clear()
        QUALITY.clear()
        PAUSE.paused.clear()
        self.tmp = tempfile.TemporaryDirectory(prefix="ai-reply-runtime-")
        self.path = Path(self.tmp.name) / "runtime.sqlite3"
        self.db = RuntimeDB(self.path)
        install_runtime_dependency_fixtures(self.db)
        self.store = AIReplyRecoveryStore(self.db)
        self.runtime = runtime_mod.ReplyRecoveryRuntime(self.db)

    async def asyncTearDown(self):
        await self.runtime.stop()
        self.db.close()
        self.tmp.cleanup()

    def seed(self, suffix="1", *, cookie_id="acct", owner=7, generation=1,
             event_id=None, quality_event_id=None, now=None):
        event_id = event_id or f"platform-{suffix}"
        quality_event_id = quality_event_id or f"quality-{suffix}"
        chat = f"chat-{suffix}"
        buyer = f"buyer-{suffix}"
        item = f"item-{suffix}"
        self.db.seed_account(cookie_id, owner)
        self.db.seed_session(cookie_id, chat, buyer, item, quality_event_id, generation)
        ENGINE.enabled[cookie_id] = True
        QUALITY[cookie_id] = "on"
        job_id = self.store.enqueue(
            owner_id=owner,
            cookie_id=cookie_id,
            event_id=event_id,
            quality_event_id=quality_event_id,
            generation=generation,
            payload={
                "message": f"message-{suffix}",
                "chat_id": chat,
                "buyer_id": buyer,
                "item_id": item,
                "image_refs": [],
                "order_id": "",
                "order_scope": "",
                "msg_time": "2026-09-16 11:45:00",
            },
            now=now,
        )
        return self.store.get_job(job_id)

    @staticmethod
    def turn_from_args(live, args):
        buyer_id, message, item_id, chat_id, quality_event = args[3], args[4], args[5], args[6], args[10]
        turn = runtime_mod.active_reply_context(
            live, chat_id, buyer_id, item_id, str(quality_event.event_id)
        )
        return turn, quality_event, message

    async def test_durable_entry_claims_before_processing_and_uses_distinct_event_identities(self):
        job = self.seed("entry", event_id="platform-entry", quality_event_id="quality-entry")
        live = FakeLive("acct", 7)
        seen = {}

        async def process(*args):
            current = self.store.get_job(job["id"])
            turn, quality_event, _message = self.turn_from_args(live, args)
            seen.update(state=current["state"], lease=bool(current["lease_token"]),
                        quality_event=str(quality_event.event_id), turn=turn,
                        send_user_name=str(args[2]))

        live.process_handler = process
        handled = await runtime_mod.durable_reply_entry(
            live,
            message_data={"event_id": "platform-entry"},
            websocket=live.ws,
            send_user_name="原始买家昵称",
            send_user_id="buyer-entry",
            send_message="message-entry",
            item_id="item-entry",
            chat_id="chat-entry",
            msg_time="2026-09-16 11:45:00",
            quality_event=SimpleNamespace(event_id="quality-entry", generation=1, mode="on"),
        )
        self.assertTrue(handled)
        self.assertEqual(seen["state"], "leased")
        self.assertTrue(seen["lease"])
        self.assertEqual(seen["quality_event"], "quality-entry")
        self.assertEqual(seen["send_user_name"], "原始买家昵称")
        self.assertIsNotNone(seen["turn"])
        self.assertEqual(self.store.get_job(job["id"])["state"], "failed")  # business no-reply

    async def test_runtime_for_singleton_start_and_stop_are_idempotent(self):
        first = runtime_mod.runtime_for(self.db)
        second = runtime_mod.runtime_for(self.db)
        self.assertIs(first, second)
        self.runtime = first
        await first.start()
        loop_task = first._loop_task
        self.assertIsNotNone(loop_task)
        await first.start()
        self.assertIs(first._loop_task, loop_task)
        await first.stop()
        self.assertIsNone(first._loop_task)
        self.assertFalse(first._tasks)
        self.assertFalse(first._dispatch_tasks)

    async def test_budget_not_sent_persists_retry_wait(self):
        job = self.seed("budget")
        live = FakeLive("acct", 7)

        async def process(*_args):
            raise NotSent("ai_turn_unavailable_deadline")

        live.process_handler = process
        with self.assertRaises(NotSent):
            await self.runtime.execute(live, job)
        current = self.store.get_job(job["id"])
        self.assertEqual((current["state"], current["stage"]), ("waiting", "retry_wait"))
        self.assertEqual(current["attempts"], 1)
        self.assertGreater(current["next_attempt_at"], current["updated_at"])

    async def test_store_active_fence_is_not_misclassified_by_second_claim(self):
        job = self.seed("active", now=100.0)
        claimed = self.store.claim_event(
            owner_id=7, cookie_id="acct", event_id=job["event_id"],
            current_event_id=job["quality_event_id"], current_generation=1,
            worker_id="worker-a", ai_enabled=True, now=101.0, lease_seconds=20,
        )
        self.store.append_segment(claimed["id"], claimed["lease_token"], 0, "payload", now=101.1)
        fenced = self.store.fence_segment(claimed["id"], claimed["lease_token"], 0, now=101.2)
        self.assertIsNotNone(fenced)
        duplicate = self.store.claim_event(
            owner_id=7, cookie_id="acct", event_id=job["event_id"],
            current_event_id=job["quality_event_id"], current_generation=1,
            worker_id="worker-b", ai_enabled=True, now=102.0, lease_seconds=20,
        )
        self.assertIsNone(duplicate)
        self.assertEqual(self.store.get_job(job["id"])["state"], "leased")
        self.assertEqual(self.store.get_segments(job["id"])[0]["state"], "fenced")

    async def test_same_job_concurrent_execute_sends_once(self):
        job = self.seed("once")
        live = FakeLive("acct", 7)
        both_entered = asyncio.Event()

        async def process(*args):
            turn, quality_event, _message = self.turn_from_args(live, args)
            both_entered.set()
            await runtime_mod.send_durable_message(
                live, turn, live.ws, [{"text": "only-once", "uuid": "transport-a"}], policy=object()
            )

        live.process_handler = process
        await asyncio.gather(self.runtime.execute(live, job), self.runtime.execute(live, job))
        self.assertTrue(both_entered.is_set())
        self.assertEqual(len(live.request_calls), 1)
        self.assertEqual(self.store.get_job(job["id"])["state"], "succeeded")

    async def test_two_chats_shared_scheduler_do_not_cross_explicit_turn_context(self):
        job_a = self.seed("a", cookie_id="acct")
        job_b = self.seed("b", cookie_id="acct")
        live = FakeLive("acct", 7)
        ready = set()
        gate = asyncio.Event()

        async def process(*args):
            turn, quality_event, _message = self.turn_from_args(live, args)
            chat_id = str(args[6])
            ready.add(chat_id)
            if len(ready) == 2:
                gate.set()
            await gate.wait()
            await runtime_mod.send_durable_message(
                live,
                turn,
                live.ws,
                [{"chat": chat_id, "quality": str(quality_event.event_id), "uuid": chat_id}],
                policy=object(),
            )

        live.process_handler = process
        await asyncio.gather(self.runtime.execute(live, job_a), self.runtime.execute(live, job_b))
        self.assertEqual(len(live.request_calls), 2)
        self.assertEqual(self.store.get_job(job_a["id"])["state"], "succeeded")
        self.assertEqual(self.store.get_job(job_b["id"])["state"], "succeeded")
        payload_a = self.store.get_segments(job_a["id"])[0]["payload"]
        payload_b = self.store.get_segments(job_b["id"])[0]["payload"]
        self.assertIn('"chat":"chat-a"', payload_a)
        self.assertNotIn('"chat":"chat-b"', payload_a)
        self.assertIn('"chat":"chat-b"', payload_b)
        self.assertNotIn('"chat":"chat-a"', payload_b)
        quality_ids = {call["quality_event_id"] for call in live.scheduler_calls}
        self.assertEqual(quality_ids, {"quality-a", "quality-b"})

    async def test_successful_multi_segment_turn_finishes_explicitly(self):
        job = self.seed("multi")
        live = FakeLive("acct", 7)

        async def process(*args):
            turn, _quality, _message = self.turn_from_args(live, args)
            await runtime_mod.send_durable_message(live, turn, live.ws, [{"text": "one"}], policy=object())
            await runtime_mod.send_durable_message(live, turn, live.ws, [{"text": "two"}], policy=object())

        live.process_handler = process
        await self.runtime.execute(live, job)
        current = self.store.get_job(job["id"])
        segments = self.store.get_segments(job["id"])
        self.assertEqual(current["state"], "succeeded")
        self.assertEqual([row["state"] for row in segments], ["succeeded", "succeeded"])
        self.assertEqual(len(live.request_calls), 2)

    async def test_queue_not_sent_can_regenerate_changed_dynamic_text_before_any_fence(self):
        job = self.seed("queue-change")
        live = FakeLive("acct", 7)
        attempt = 0
        original_scheduler = live._run_chat_stability_send

        async def queue_reject_once(**kwargs):
            nonlocal attempt
            if attempt == 1:
                raise NotSent("chat_send_queue_timeout")
            return await original_scheduler(**kwargs)

        live._run_chat_stability_send = queue_reject_once

        async def process(*args):
            nonlocal attempt
            attempt += 1
            turn, _quality, _message = self.turn_from_args(live, args)
            await runtime_mod.send_durable_message(
                live,
                turn,
                live.ws,
                [{"text": "first-generated" if attempt == 1 else "second-generated"}],
                policy=object(),
            )

        live.process_handler = process
        with self.assertRaises(NotSent):
            await self.runtime.execute(live, job)
        after_queue_reject = self.store.get_job(job["id"])
        first_segments = self.store.get_segments(job["id"])
        self.assertEqual(after_queue_reject["state"], "waiting")
        self.assertEqual([row["state"] for row in first_segments], ["pending"])
        self.assertIn("first-generated", first_segments[0]["payload"])
        self.assertEqual(len(live.request_calls), 0)
        self.assertEqual(live.legacy_marker_calls, [])

        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE reply_recovery_jobs SET next_attempt_at=? WHERE id=?",
                (time.time() - 0.1, job["id"]),
            )
        await self.runtime.execute(live, self.store.get_job(job["id"]))
        current = self.store.get_job(job["id"])
        segments = self.store.get_segments(job["id"])
        self.assertEqual(current["state"], "succeeded")
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["state"], "succeeded")
        self.assertIn("second-generated", segments[0]["payload"])
        self.assertNotIn("first-generated", segments[0]["payload"])
        self.assertEqual(len(live.request_calls), 1)
        self.assertEqual(len(live.legacy_marker_calls), 1)

    async def test_cross_version_legacy_marker_is_after_new_fence_and_before_network(self):
        job = self.seed("rollback-fence")
        live = FakeLive("acct", 7)
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO ai_conversations"
                "(cookie_id,chat_id,user_id,item_id,role,content,delivery_state,reply_to_id) "
                "VALUES(?,?,?,?,?,'reply','pending',?)",
                (
                    job["cookie_id"], job["chat_id"], job["buyer_id"], job["item_id"],
                    "assistant", job["quality_event_id"],
                ),
            )

        async def legacy_marker(**scope):
            segments = self.store.get_segments(job["id"])
            self.assertEqual(len(segments), 1)
            self.assertEqual(segments[0]["state"], "fenced")
            self.assertEqual(live.request_calls, [])
            with self.db.lock, self.db.conn:
                row = self.db.conn.execute(
                    "SELECT id,delivery_state FROM ai_conversations WHERE cookie_id=? AND chat_id=? "
                    "AND user_id=? AND item_id=? AND reply_to_id=? ORDER BY id DESC LIMIT 1",
                    (
                        job["cookie_id"], scope["chat_id"], scope["buyer_id"], scope["item_id"],
                        scope["event_id"],
                    ),
                ).fetchone()
                self.assertEqual(row[1], "pending")
                updated = self.db.conn.execute(
                    "UPDATE ai_conversations SET delivery_state='ambiguous' "
                    "WHERE id=? AND delivery_state IN ('draft','pending')",
                    (row[0],),
                )
                self.assertEqual(updated.rowcount, 1)
            return "marked"

        async def crash_after_network_write(*_args):
            with self.db.lock:
                state = self.db.conn.execute(
                    "SELECT delivery_state FROM ai_conversations WHERE reply_to_id=? ORDER BY id DESC LIMIT 1",
                    (job["quality_event_id"],),
                ).fetchone()[0]
            self.assertEqual(state, "ambiguous")
            raise ConnectionError("synthetic crash after MessageSend write")

        live.legacy_marker_handler = legacy_marker
        live.request_handler = crash_after_network_write

        async def process(*args):
            turn, _quality, _message = self.turn_from_args(live, args)
            await runtime_mod.send_durable_message(
                live, turn, live.ws, [{"text": "rollback-safe"}], policy=object()
            )

        live.process_handler = process
        await self.runtime.execute(live, job)

        current = self.store.get_job(job["id"])
        segment = self.store.get_segments(job["id"])[0]
        with self.db.lock:
            legacy_state = self.db.conn.execute(
                "SELECT delivery_state FROM ai_conversations WHERE reply_to_id=? ORDER BY id DESC LIMIT 1",
                (job["quality_event_id"],),
            ).fetchone()[0]
        self.assertEqual(current["state"], "unknown")
        self.assertEqual(segment["state"], "unknown")
        self.assertEqual(legacy_state, "ambiguous")
        self.assertEqual(len(live.legacy_marker_calls), 1)
        self.assertEqual(len(live.request_calls), 1)

    async def test_legacy_marker_non_marked_stops_network_and_seals_new_segment_unknown(self):
        for suffix, marker_state in (("already", "already_submitted"), ("missing", "missing")):
            with self.subTest(marker_state=marker_state):
                job = self.seed(f"marker-{suffix}")
                live = FakeLive("acct", 7)
                live.legacy_marker_result = marker_state

                async def process(*args):
                    turn, _quality, _message = self.turn_from_args(live, args)
                    await runtime_mod.send_durable_message(
                        live, turn, live.ws, [{"text": f"blocked-{suffix}"}], policy=object()
                    )

                live.process_handler = process
                await self.runtime.execute(live, job)
                current = self.store.get_job(job["id"])
                segments = self.store.get_segments(job["id"])
                self.assertEqual(current["state"], "unknown")
                self.assertEqual([row["state"] for row in segments], ["unknown"])
                self.assertEqual(len(live.request_calls), 0)
                self.assertEqual(len(live.legacy_marker_calls), 1)

    async def test_unknown_fence_and_partial_success_never_replay_after_runtime_rebuild(self):
        unknown = self.seed("unknown")
        live = FakeLive("acct", 7)

        async def fail_transport(*_args):
            raise ConnectionError("synthetic unknown")

        live.request_handler = fail_transport

        async def unknown_process(*args):
            turn, _quality, _message = self.turn_from_args(live, args)
            await runtime_mod.send_durable_message(live, turn, live.ws, [{"text": "uncertain"}], policy=object())

        live.process_handler = unknown_process
        await self.runtime.execute(live, unknown)
        self.assertEqual(self.store.get_job(unknown["id"])["state"], "unknown")
        first_count = len(live.request_calls)

        rebuilt = runtime_mod.ReplyRecoveryRuntime(self.db)
        try:
            await rebuilt.execute(live, self.store.get_job(unknown["id"]))
        finally:
            await rebuilt.stop()
        self.assertEqual(len(live.request_calls), first_count)

        partial = self.seed("partial")
        live.request_handler = None

        async def partial_process(*args):
            turn, _quality, _message = self.turn_from_args(live, args)
            await runtime_mod.send_durable_message(live, turn, live.ws, [{"text": "first"}], policy=object())
            raise RuntimeError("crash after first ack")

        live.process_handler = partial_process
        await self.runtime.execute(live, partial)
        self.assertEqual(self.store.get_job(partial["id"])["state"], "unknown")
        count_after_partial = len(live.request_calls)
        rebuilt2 = runtime_mod.ReplyRecoveryRuntime(self.db)
        try:
            await rebuilt2.execute(live, self.store.get_job(partial["id"]))
        finally:
            await rebuilt2.stop()
        self.assertEqual(len(live.request_calls), count_after_partial)

    async def test_reopened_database_recovers_only_expired_unfenced_lease(self):
        job = self.seed("reopen")
        claimed = self.store.claim_event(
            owner_id=7, cookie_id="acct", event_id=job["event_id"],
            current_event_id=job["quality_event_id"], current_generation=1,
            worker_id="crashed", ai_enabled=True, lease_seconds=1,
        )
        self.assertIsNotNone(claimed)
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE reply_recovery_jobs SET lease_until=? WHERE id=?",
                (time.time() - 0.1, job["id"]),
            )

        self.db.close()
        self.db = RuntimeDB(self.path)
        install_runtime_dependency_fixtures(self.db)
        self.store = AIReplyRecoveryStore(self.db)
        rebuilt = runtime_mod.ReplyRecoveryRuntime(self.db)
        self.runtime = rebuilt
        live = FakeLive("acct", 7)
        started = asyncio.Event()

        async def process(*_args):
            started.set()

        live.process_handler = process
        await rebuilt.execute(live, self.store.get_job(job["id"]))
        waiting = self.store.get_job(job["id"])
        self.assertEqual(waiting["state"], "waiting")
        # Advance the persisted retry clock without changing any send evidence.
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE reply_recovery_jobs SET next_attempt_at=? WHERE id=?",
                (time.time() - 0.1, job["id"]),
            )
        await rebuilt.execute(live, self.store.get_job(job["id"]))
        self.assertTrue(started.is_set())
        self.assertEqual(self.store.get_job(job["id"])["state"], "failed")  # valid recovered turn, no reply

    async def test_fail_closed_policy_and_connection_gates_never_send(self):
        cases = []

        ai_off = self.seed("aioff")
        ENGINE.enabled["acct"] = False
        cases.append(("ai_off", ai_off, "disabled"))
        live = FakeLive("acct", 7)
        await self.runtime.execute(live, ai_off)
        self.assertEqual(self.store.get_job(ai_off["id"])["state"], "disabled")
        ENGINE.enabled["acct"] = True

        owner = self.seed("owner")
        with self.db.lock, self.db.conn:
            self.db.conn.execute("INSERT OR REPLACE INTO users(id,is_active) VALUES(8,1)")
            self.db.conn.execute("UPDATE cookies SET user_id=8 WHERE id='acct'")
        live.user_id = 8
        await self.runtime.execute(live, owner)
        self.assertEqual(self.store.get_job(owner["id"])["state"], "superseded")
        with self.db.lock, self.db.conn:
            self.db.conn.execute("UPDATE cookies SET user_id=7 WHERE id='acct'")
        live.user_id = 7

        generation = self.seed("generation")
        self.db.seed_session("acct", "chat-generation", "buyer-generation", "item-generation", "quality-new", 2)
        await self.runtime.execute(live, generation)
        self.assertEqual(self.store.get_job(generation["id"])["state"], "superseded")

        login = self.seed("login")
        self.db.refresh["acct"] = {"state": "manual_reauth_required"}
        await self.runtime.execute(live, login)
        current = self.store.get_job(login["id"])
        self.assertEqual((current["state"], current["attempts"]), ("waiting", 0))
        self.db.refresh["acct"] = {"state": "success"}

        paused = self.seed("pause")
        PAUSE.paused.add(("acct", "chat-pause"))
        await self.runtime.execute(live, paused)
        current = self.store.get_job(paused["id"])
        self.assertEqual((current["state"], current["attempts"]), ("waiting", 0))
        PAUSE.paused.clear()

        new_ws = self.seed("newws")
        old_ws = live.ws

        async def swap_ws_before_send(*args):
            turn, _quality, _message = self.turn_from_args(live, args)
            live.ws = FakeWebSocket()
            await runtime_mod.send_durable_message(
                live, turn, old_ws, [{"text": "must-not-send"}], policy=object()
            )

        live.process_handler = swap_ws_before_send
        with self.assertRaises(NotSent):
            await self.runtime.execute(live, new_ws)
        current = self.store.get_job(new_ws["id"])
        self.assertEqual((current["state"], current["attempts"]), ("waiting", 0))
        self.assertEqual(len(live.request_calls), 0)

    async def test_poll_does_not_wait_for_batch_and_stop_drains_active_turn(self):
        original_workers = runtime_mod.RECOVERY_WORKERS
        runtime_mod.RECOVERY_WORKERS = 2
        try:
            now = time.time() - 10
            job_a = self.seed("poll-a", cookie_id="acct-a", now=now)
            self.db.seed_account("acct-b", 7)
            live_a = FakeLive("acct-a", 7)
            live_b = FakeLive("acct-b", 7)
            a_started = asyncio.Event()
            b_started = asyncio.Event()
            never = asyncio.Event()

            async def block_a(*_args):
                a_started.set()
                await never.wait()

            async def finish_b(*_args):
                b_started.set()

            live_a.process_handler = block_a
            live_b.process_handler = finish_b

            started = time.monotonic()
            await self.runtime.poll_once()
            self.assertLess(time.monotonic() - started, 0.2)
            await asyncio.wait_for(a_started.wait(), timeout=1)

            job_b = self.seed("poll-b", cookie_id="acct-b", now=now)
            started = time.monotonic()
            await self.runtime.poll_once()
            self.assertLess(time.monotonic() - started, 0.2)
            await asyncio.wait_for(b_started.wait(), timeout=1)
            for _ in range(100):
                if self.store.get_job(job_b["id"])["state"] != "leased":
                    break
                await asyncio.sleep(0.005)
            self.assertEqual(self.store.get_job(job_b["id"])["state"], "failed")

            await self.runtime.stop()
            self.assertFalse(self.runtime._tasks)
            self.assertFalse(self.runtime._dispatch_tasks)
            current_a = self.store.get_job(job_a["id"])
            self.assertEqual((current_a["state"], current_a["attempts"]), ("waiting", 0))
        finally:
            runtime_mod.RECOVERY_WORKERS = original_workers

    async def test_stop_collects_inflight_real_store_claim_without_stranding_lease(self):
        job = self.seed("claim-stop")
        live = FakeLive("acct", 7)
        lock_held = threading.Event()

        class FastPolicyRuntime(runtime_mod.ReplyRecoveryRuntime):
            def _policy(inner, current_job, current_live):
                return {
                    "owner_id": 7,
                    "enabled": True,
                    "event_id": current_job["quality_event_id"],
                    "generation": int(current_job["generation"]),
                    "permanent": "",
                    "temporary": "",
                }

        runtime = FastPolicyRuntime(self.db)
        self.runtime = runtime

        def hold_real_db_lock():
            with self.db.lock:
                lock_held.set()
                time.sleep(0.08)

        holder = threading.Thread(target=hold_real_db_lock)
        holder.start()
        self.assertTrue(lock_held.wait(0.5))

        dispatch = asyncio.create_task(runtime.execute(live, job), name="claim-stop-dispatch")
        runtime._dispatch_tasks[int(job["id"])] = dispatch
        dispatch.add_done_callback(
            lambda done, jid=int(job["id"]): runtime._dispatch_done(jid, done)
        )
        await asyncio.sleep(0.01)
        await runtime.stop()
        holder.join(timeout=0.5)

        self.assertTrue(dispatch.done())
        self.assertFalse(runtime._tasks)
        self.assertFalse(runtime._dispatch_tasks)
        current = self.store.get_job(job["id"])
        self.assertEqual(current["state"], "waiting")
        self.assertFalse(current["lease_token"])
        self.assertEqual(current["attempts"], 0)


if __name__ == "__main__":
    unittest.main()
