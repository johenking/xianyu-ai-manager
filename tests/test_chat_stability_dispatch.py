import asyncio
import atexit
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


_ORIGINAL_CWD = os.getcwd()
_TEST_ROOT = Path(tempfile.mkdtemp(prefix="chat-stability-test-"))
os.environ["DB_PATH"] = str(_TEST_ROOT / "chat-stability.db")
os.environ["SYSTEM_SECRET_KEY_FILE"] = str(_TEST_ROOT / ".system-key")
os.environ["ACCOUNT_CREDENTIAL_KEY_FILE"] = str(_TEST_ROOT / ".account-key")
os.environ["AI_PROVIDER_KEY_FILE"] = str(_TEST_ROOT / ".provider-key")
os.chdir(_TEST_ROOT)

from XianyuAutoAsync import CustomerMessageOutcomeUnknown, XianyuLive
from services.chat_send_scheduler import ChatSendScheduler, NotSent, SendPolicy
from utils.xianyu_session_probe import PROBE_SUCCESS, SessionProbeResult

os.chdir(_ORIGINAL_CWD)
atexit.register(shutil.rmtree, _TEST_ROOT, ignore_errors=True)


def decoded_message(message_id: str, text: str, create_time: int) -> dict:
    return {
        "1": {
            "2": "chat-fixture@goofish",
            "5": create_time,
            "10": {
                "bizTag": json.dumps({"messageId": message_id}),
                "senderUserId": "buyer-fixture",
                "reminderContent": text,
            },
        }
    }


def seed_quality_history(
    *,
    cookie_id: str,
    event_id: str,
    content: str,
    delivery_state: str | None = None,
) -> object:
    from db_manager import db_manager
    from services.ai_conversation_state import AIConversationStateService

    db_manager.save_cookie(
        cookie_id,
        f"unb={cookie_id}; cookie2=fixture",
        user_id=1,
    )
    with db_manager.lock, db_manager.conn:
        db_manager.conn.execute(
            "INSERT OR IGNORE INTO item_info(cookie_id,item_id,item_title) VALUES(?,?,?)",
            (cookie_id, "item-fixture", "fixture item"),
        )
    service = AIConversationStateService(db_manager)
    with patch("services.ai_conversation_state.quality_mode", return_value="on"):
        inbound = service.record_inbound(
            cookie_id=cookie_id,
            chat_id="chat-fixture",
            buyer_id="buyer-fixture",
            item_id="item-fixture",
            event_id=event_id,
            content=content,
            observed_at=1789440000,
            metadata={"message_kind": "customer_chat"},
        )
    if delivery_state is not None:
        with db_manager.lock, db_manager.conn:
            db_manager.conn.execute(
                "INSERT INTO ai_conversations "
                "(cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,reply_to_id,metadata_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    cookie_id,
                    "chat-fixture",
                    "buyer-fixture",
                    "item-fixture",
                    "assistant",
                    "fixture reply",
                    "system",
                    delivery_state,
                    event_id,
                    "{}",
                ),
            )
    return service, inbound


class ChatDedupLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def make_live(self, *, debounce_delay: float = 0) -> XianyuLive:
        live = object.__new__(XianyuLive)
        live.cookie_id = "account-fixture"
        live.processed_message_ids = {}
        live.processed_message_ids_lock = asyncio.Lock()
        live.processed_message_ids_max_size = 10000
        live.message_expire_time = 3600
        live.message_debounce_tasks = {}
        live.message_debounce_lock = asyncio.Lock()
        live.message_debounce_delay = debounce_delay
        live.background_tasks = set()
        live.user_id = 1
        live._chat_stability_policy = lambda: {"enabled": True}
        live._process_chat_message_reply = AsyncMock()
        return live

    async def schedule(self, live: XianyuLive, message: dict, text: str) -> None:
        await live._schedule_debounced_reply(
            chat_id="chat-fixture",
            message_data=message,
            websocket=object(),
            send_user_name="buyer",
            send_user_id="buyer-fixture",
            send_message=text,
            item_id="item-fixture",
            msg_time="2026-09-15 10:00:00",
        )

    async def drain(self, live: XianyuLive) -> None:
        if live.background_tasks:
            await asyncio.gather(*tuple(live.background_tasks), return_exceptions=True)
        await asyncio.sleep(0)

    async def test_same_text_with_distinct_platform_ids_is_processed_twice(self):
        live = self.make_live()
        first = decoded_message("mid-1", "还在吗", 1789440000000)
        second = decoded_message("mid-2", "还在吗", 1789440005000)

        await self.schedule(live, first, "还在吗")
        await self.drain(live)
        await self.schedule(live, second, "还在吗")
        await self.drain(live)

        self.assertEqual(live._process_chat_message_reply.await_count, 2)
        self.assertEqual(live.processed_message_ids["mid-1"]["state"], "completed")
        self.assertEqual(live.processed_message_ids["mid-2"]["state"], "completed")

    async def test_cancelled_debounce_releases_pending_message(self):
        live = self.make_live(debounce_delay=0.05)
        first = decoded_message("mid-cancelled", "第一条", 1789440000000)
        second = decoded_message("mid-new", "第二条", 1789440000100)

        await self.schedule(live, first, "第一条")
        self.assertEqual(
            live.processed_message_ids["mid-cancelled"]["state"],
            "pending",
        )
        await self.schedule(live, second, "第二条")
        await self.drain(live)

        self.assertNotIn("mid-cancelled", live.processed_message_ids)
        self.assertEqual(live.processed_message_ids["mid-new"]["state"], "completed")
        self.assertEqual(live._process_chat_message_reply.await_count, 1)

        # 被取消的原消息若平台再次投递，应能重新进入处理，而不是被 pending 吃掉。
        await self.schedule(live, first, "第一条")
        await self.drain(live)
        self.assertEqual(live._process_chat_message_reply.await_count, 2)

    async def test_duplicate_pending_frame_does_not_create_second_task(self):
        live = self.make_live(debounce_delay=0.02)
        message = decoded_message("mid-dup", "同一条", 1789440000000)

        await self.schedule(live, message, "同一条")
        first_task = live.message_debounce_tasks["chat-fixture"]["task"]
        await self.schedule(live, message, "同一条")

        self.assertIs(live.message_debounce_tasks["chat-fixture"]["task"], first_task)
        await self.drain(live)
        self.assertEqual(live._process_chat_message_reply.await_count, 1)

    async def test_proven_not_sent_releases_pending_for_safe_redelivery(self):
        live = self.make_live(debounce_delay=0)
        live._process_chat_message_reply = AsyncMock(side_effect=NotSent("queue_full"))
        message = decoded_message("mid-not-sent", "再试一次", 1789440000000)

        await self.schedule(live, message, "再试一次")
        await self.drain(live)
        self.assertNotIn("mid-not-sent", live.processed_message_ids)

        await self.schedule(live, message, "再试一次")
        await self.drain(live)
        self.assertEqual(live._process_chat_message_reply.await_count, 2)

    async def test_started_processing_cancel_keeps_completed_dedup(self):
        live = self.make_live(debounce_delay=0)
        started = asyncio.Event()
        never = asyncio.Event()

        async def processing(*_args, **_kwargs):
            started.set()
            await never.wait()

        live._process_chat_message_reply = AsyncMock(side_effect=processing)
        message = decoded_message("mid-started", "不要重发", 1789440000000)

        await self.schedule(live, message, "不要重发")
        task = live.message_debounce_tasks["chat-fixture"]["task"]
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

        self.assertEqual(live.processed_message_ids["mid-started"]["state"], "completed")
        await self.schedule(live, message, "不要重发")
        await self.drain(live)
        self.assertEqual(live._process_chat_message_reply.await_count, 1)

    async def test_gate_off_keeps_legacy_raw_frame_dedup_contract(self):
        live = self.make_live(debounce_delay=0)
        live._chat_stability_policy = lambda: None
        raw_frame = {"body": {"syncPushPackage": {"data": []}}}

        await self.schedule(live, raw_frame, "相同文本")
        await self.drain(live)
        await self.schedule(live, raw_frame, "相同文本")
        await self.drain(live)

        self.assertEqual(live._process_chat_message_reply.await_count, 1)
        self.assertIn("chat-fixture_相同文本_0", live.processed_message_ids)

    async def test_handle_message_decrypt_plumbing_respects_stability_gate(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                live = object.__new__(XianyuLive)
                live.cookie_id = "account-fixture"
                live.user_id = 1
                live.myid = "seller-fixture"
                live.order_status_handler = None
                live.last_message_received_time = 0
                live.last_inbound_at = 0
                live.last_inbound_kind = ""
                live.is_sync_package = Mock(return_value=True)
                live._extract_order_id = Mock(return_value=None)
                live.extract_item_id_from_message = Mock(return_value="item-fixture")
                live.is_chat_message = Mock(return_value=True)
                live._safe_str = str
                live._reply_account_event = AsyncMock(return_value=False)
                live._schedule_debounced_reply = AsyncMock()
                live._chat_stability_policy = lambda: ({"enabled": True} if enabled else None)
                message = decoded_message("mid-e2e", "你好", 1789440000000)
                frame = {
                    "body": {
                        "syncPushPackage": {
                            "data": [{
                                "data": __import__("base64").b64encode(
                                    json.dumps(message, ensure_ascii=False).encode()
                                ).decode()
                            }]
                        }
                    }
                }
                manager = Mock()
                manager.get_cookie_status.return_value = True

                with (
                    patch("cookie_manager.manager", manager),
                    patch("XianyuAutoAsync._upsert_realtime_customer_profile"),
                    patch("XianyuAutoAsync.conversation_quality_mode", return_value="off"),
                ):
                    await live.handle_message(frame, AsyncMock(), acknowledge=False)

                kwargs = live._schedule_debounced_reply.await_args.kwargs
                self.assertIs(kwargs["message_data"], frame)
                if enabled:
                    self.assertEqual(kwargs["decoded_message"], message)
                else:
                    self.assertNotIn("decoded_message", kwargs)

    async def test_quality_duplicate_is_rescheduled_after_cancelled_pending(self):
        live = self.make_live(debounce_delay=0.03)
        live.myid = "seller-fixture"
        live.order_status_handler = None
        live.last_message_received_time = 0
        live.last_inbound_at = 0
        live.last_inbound_kind = ""
        live.is_sync_package = Mock(return_value=True)
        live._extract_order_id = Mock(return_value=None)
        live.extract_item_id_from_message = Mock(return_value="item-fixture")
        live.is_chat_message = Mock(return_value=True)
        live._safe_str = str
        live._reply_account_event = AsyncMock(return_value=False)

        first = decoded_message("mid-q1", "第一条", 1789440000000)
        second = decoded_message("mid-q2", "第二条", 1789440000100)

        def frame(message):
            return {
                "body": {
                    "syncPushPackage": {
                        "data": [{
                            "data": __import__("base64").b64encode(
                                json.dumps(message, ensure_ascii=False).encode()
                            ).decode()
                        }]
                    }
                }
            }

        service = Mock()
        service.record_inbound.side_effect = [
            SimpleNamespace(event_id="mid-q1", generation=1, mode="on", duplicate=False),
            SimpleNamespace(event_id="mid-q2", generation=2, mode="on", duplicate=False),
            SimpleNamespace(event_id="mid-q1", generation=1, mode="on", duplicate=True),
        ]
        manager = Mock()
        manager.get_cookie_status.return_value = True

        with (
            patch("cookie_manager.manager", manager),
            patch("XianyuAutoAsync._upsert_realtime_customer_profile"),
            patch("XianyuAutoAsync.conversation_quality_mode", return_value="on"),
            patch("XianyuAutoAsync.AIConversationStateService", return_value=service),
            patch("ai_reply_engine.ai_reply_engine.is_ai_enabled", return_value=True),
        ):
            await live.handle_message(frame(first), AsyncMock(), acknowledge=False)
            await live.handle_message(frame(second), AsyncMock(), acknowledge=False)
            await live.handle_message(frame(first), AsyncMock(), acknowledge=False)
            await self.drain(live)

        self.assertEqual(live._process_chat_message_reply.await_count, 1)
        self.assertEqual(
            live._process_chat_message_reply.await_args.args[4],
            "第一条",
        )
        self.assertEqual(live.processed_message_ids["mid-q1"]["state"], "completed")
        self.assertNotIn("mid-q2", live.processed_message_ids)

    async def test_restart_duplicate_with_durable_success_or_unknown_never_resends(self):
        from cookie_manager import manager as cookie_manager

        for delivery_state in ("succeeded", "ambiguous"):
            with self.subTest(delivery_state=delivery_state):
                cookie_id = f"account-durable-{delivery_state}"
                event_id = f"mid-durable-{delivery_state}"
                service, original = seed_quality_history(
                    cookie_id=cookie_id,
                    event_id=event_id,
                    content="持久去重",
                    delivery_state=delivery_state,
                )
                self.assertFalse(original.duplicate)

                live = self.make_live(debounce_delay=0)
                live.cookie_id = cookie_id
                live.myid = "seller-fixture"
                live.order_status_handler = None
                live.last_message_received_time = 0
                live.last_inbound_at = 0
                live.last_inbound_kind = ""
                live.is_sync_package = Mock(return_value=True)
                live._extract_order_id = Mock(return_value=None)
                live.extract_item_id_from_message = Mock(return_value="item-fixture")
                live.is_chat_message = Mock(return_value=True)
                live._safe_str = str
                live._reply_account_event = AsyncMock(return_value=False)
                message = decoded_message(event_id, "持久去重", 1789440000000)
                frame = {
                    "body": {
                        "syncPushPackage": {
                            "data": [{
                                "data": __import__("base64").b64encode(
                                    json.dumps(message, ensure_ascii=False).encode()
                                ).decode()
                            }]
                        }
                    }
                }
                manager = Mock(wraps=cookie_manager)
                manager.get_cookie_status.return_value = True

                with (
                    patch("cookie_manager.manager", manager),
                    patch("XianyuAutoAsync._upsert_realtime_customer_profile"),
                    patch("XianyuAutoAsync.conversation_quality_mode", return_value="on"),
                    patch("services.ai_conversation_state.quality_mode", return_value="on"),
                    patch("XianyuAutoAsync.AIConversationStateService", return_value=service),
                    patch("ai_reply_engine.ai_reply_engine.is_ai_enabled", return_value=True),
                ):
                    await live.handle_message(frame, AsyncMock(), acknowledge=False)

                self.assertEqual(live._process_chat_message_reply.await_count, 0)
                self.assertEqual(live.background_tasks, set())
                self.assertEqual(
                    live.processed_message_ids[event_id]["state"],
                    "completed",
                )

    async def test_restart_duplicate_with_only_inbound_history_is_rescheduled(self):
        cookie_id = "account-durable-inbound-only"
        event_id = "mid-durable-inbound-only"
        service, original = seed_quality_history(
            cookie_id=cookie_id,
            event_id=event_id,
            content="只记录入站",
        )
        self.assertFalse(original.duplicate)

        live = self.make_live(debounce_delay=0)
        live.cookie_id = cookie_id
        live.myid = "seller-fixture"
        live.order_status_handler = None
        live.last_message_received_time = 0
        live.last_inbound_at = 0
        live.last_inbound_kind = ""
        live.is_sync_package = Mock(return_value=True)
        live._extract_order_id = Mock(return_value=None)
        live.extract_item_id_from_message = Mock(return_value="item-fixture")
        live.is_chat_message = Mock(return_value=True)
        live._safe_str = str
        live._reply_account_event = AsyncMock(return_value=False)
        message = decoded_message(event_id, "只记录入站", 1789440000000)
        frame = {
            "body": {
                "syncPushPackage": {
                    "data": [{
                        "data": __import__("base64").b64encode(
                            json.dumps(message, ensure_ascii=False).encode()
                        ).decode()
                    }]
                }
            }
        }
        manager = Mock()
        manager.get_cookie_status.return_value = True

        with (
            patch("cookie_manager.manager", manager),
            patch("XianyuAutoAsync._upsert_realtime_customer_profile"),
            patch("XianyuAutoAsync.conversation_quality_mode", return_value="on"),
            patch("services.ai_conversation_state.quality_mode", return_value="on"),
            patch("XianyuAutoAsync.AIConversationStateService", return_value=service),
            patch("ai_reply_engine.ai_reply_engine.is_ai_enabled", return_value=True),
        ):
            await live.handle_message(frame, AsyncMock(), acknowledge=False)
            await self.drain(live)

        self.assertEqual(live._process_chat_message_reply.await_count, 1)
        self.assertEqual(live.processed_message_ids[event_id]["state"], "completed")


class ChatAckAndTokenPolicyTests(unittest.TestCase):
    def test_customer_send_status_requires_explicit_success_code(self):
        self.assertEqual(
            XianyuLive._customer_send_status({"code": 200, "headers": {"mid": "m1"}}),
            "succeeded",
        )
        self.assertEqual(
            XianyuLive._customer_send_status({"code": 403, "headers": {"mid": "m2"}}),
            "failed",
        )
        self.assertEqual(
            XianyuLive._customer_send_status({"headers": {"mid": "m3"}}),
            "ambiguous",
        )
        self.assertEqual(XianyuLive._customer_send_status(True), "ambiguous")

    def test_unchanged_token_only_skips_reconnect_when_policy_is_enabled(self):
        live = object.__new__(XianyuLive)
        live._chat_stability_policy = lambda: None
        self.assertTrue(live._token_refresh_requires_reconnect("same", "same"))

        live._chat_stability_policy = lambda: {"enabled": True}
        self.assertFalse(live._token_refresh_requires_reconnect("same", "same"))
        self.assertTrue(live._token_refresh_requires_reconnect("old", "new"))
        self.assertTrue(live._token_refresh_requires_reconnect(None, "new"))

    def test_policy_lookup_tolerates_legacy_fixture_without_user_id(self):
        live = object.__new__(XianyuLive)
        live.cookie_id = "account-fixture"
        with patch(
            "services.chat_send_scheduler.chat_stability_policy",
            return_value=None,
        ) as policy:
            self.assertIsNone(live._chat_stability_policy())
        policy.assert_called_once()
        self.assertIsNone(policy.call_args.args[1])


class DurableSendMarkerTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def delivery_state(cookie_id: str, event_id: str) -> str:
        from db_manager import db_manager

        with db_manager.lock:
            row = db_manager.conn.execute(
                "SELECT delivery_state FROM ai_conversations "
                "WHERE cookie_id=? AND reply_to_id=? AND role='assistant' "
                "ORDER BY id DESC LIMIT 1",
                (cookie_id, event_id),
            ).fetchone()
        return str(row[0] or "") if row else ""

    def make_live(self, cookie_id: str) -> XianyuLive:
        live = object.__new__(XianyuLive)
        live.cookie_id = cookie_id
        live.user_id = 1
        live.myid = "seller-fixture"
        live._chat_stability_policy = lambda: {"enabled": True}
        return live

    async def test_send_start_marks_exact_outbound_ambiguous_before_transport(self):
        cookie_id = "account-send-start-unknown"
        event_id = "mid-send-start-unknown"
        seed_quality_history(
            cookie_id=cookie_id,
            event_id=event_id,
            content="发送前标记",
            delivery_state="pending",
        )
        live = self.make_live(cookie_id)

        async def run_now(**kwargs):
            return await kwargs["send_callable"]()

        async def transport(*_args, **_kwargs):
            self.assertEqual(self.delivery_state(cookie_id, event_id), "ambiguous")
            raise RuntimeError("transport outcome unknown")

        live._run_chat_stability_send = AsyncMock(side_effect=run_now)
        live._request_lwp_response = AsyncMock(side_effect=transport)

        with self.assertRaisesRegex(RuntimeError, "transport outcome unknown"):
            await live.send_msg(
                object(),
                "chat-fixture",
                "buyer-fixture",
                "fixture reply",
                wait_for_response=True,
                item_id="item-fixture",
                quality_event_id=event_id,
                quality_generation=1,
            )

        self.assertEqual(self.delivery_state(cookie_id, event_id), "ambiguous")
        replacement = self.make_live(cookie_id)
        self.assertTrue(
            await replacement._durable_quality_reply_blocks_duplicate(
                chat_id="chat-fixture",
                buyer_id="buyer-fixture",
                item_id="item-fixture",
                event_id=event_id,
            )
        )

    async def test_queue_not_sent_leaves_pending_record_retryable(self):
        cookie_id = "account-send-start-not-sent"
        event_id = "mid-send-start-not-sent"
        seed_quality_history(
            cookie_id=cookie_id,
            event_id=event_id,
            content="排队未发送",
            delivery_state="pending",
        )
        live = self.make_live(cookie_id)
        live._run_chat_stability_send = AsyncMock(side_effect=NotSent("queue_full"))
        live._request_lwp_response = AsyncMock(
            side_effect=AssertionError("transport must not start after NotSent")
        )

        with self.assertRaises(NotSent):
            await live.send_msg(
                object(),
                "chat-fixture",
                "buyer-fixture",
                "fixture reply",
                wait_for_response=True,
                item_id="item-fixture",
                quality_event_id=event_id,
                quality_generation=1,
            )

        self.assertEqual(self.delivery_state(cookie_id, event_id), "pending")
        self.assertFalse(
            await live._durable_quality_reply_blocks_duplicate(
                chat_id="chat-fixture",
                buyer_id="buyer-fixture",
                item_id="item-fixture",
                event_id=event_id,
            )
        )

    async def test_existing_uncertainty_is_not_reclassified_as_a_retryable_unsent_message(self):
        cookie_id = "account-already-submitted"
        event_id = "mid-already-submitted"
        seed_quality_history(
            cookie_id=cookie_id, event_id=event_id, content="已有发送记录", delivery_state="ambiguous",
        )
        live = self.make_live(cookie_id)

        async def run_now(**kwargs):
            return await kwargs["send_callable"]()

        live._run_chat_stability_send = AsyncMock(side_effect=run_now)
        live._request_lwp_response = AsyncMock()
        with self.assertRaises(CustomerMessageOutcomeUnknown) as failure:
            await live.send_msg(
                object(), "chat-fixture", "buyer-fixture", "fixture reply", item_id="item-fixture",
                quality_event_id=event_id, quality_generation=1,
            )
        self.assertEqual(live._chat_not_sent_reason(failure.exception), "")
        self.assertEqual(self.delivery_state(cookie_id, event_id), "ambiguous")
        live._request_lwp_response.assert_not_awaited()


class ChatSendGateIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def make_live(self, *, enabled: bool) -> tuple[XianyuLive, object, SendPolicy]:
        live = object.__new__(XianyuLive)
        live.cookie_id = "account-send-fixture"
        live.user_id = 7
        live.myid = "seller-fixture"
        websocket = type("FakeSocket", (), {"closed": False})()
        live.ws = websocket
        live._sanitize_customer_reply = Mock(side_effect=lambda value: value)
        live._request_lwp_response = AsyncMock(
            return_value={"code": 200, "headers": {"mid": "ack-fixture"}}
        )
        live._ws_send_guarded = AsyncMock()
        policy = SendPolicy(
            rate_per_second=5.0,
            burst=8,
            max_pending=16,
            max_wait_seconds=3.0,
        )
        live._chat_stability_policy = lambda: policy if enabled else None
        return live, websocket, policy

    async def test_gate_off_keeps_fire_and_forget_send_contract(self):
        live, websocket, _ = self.make_live(enabled=False)

        result = await live.send_msg(
            websocket,
            "chat-fixture",
            "buyer-fixture",
            "hello",
            wait_for_response=False,
        )

        self.assertIs(result, True)
        live._ws_send_guarded.assert_awaited_once()
        live._request_lwp_response.assert_not_awaited()

    async def test_gate_on_queues_customer_send_and_waits_for_mid_ack(self):
        live, websocket, _ = self.make_live(enabled=True)
        scheduler = ChatSendScheduler()
        database = Mock()
        database.get_cookie_user_id.return_value = 7
        database.get_cookie_status.return_value = True
        database.get_account_session_refresh.return_value = {}

        with (
            patch("services.chat_send_scheduler.get_chat_send_scheduler", return_value=scheduler),
            patch("XianyuAutoAsync.db_manager", database),
        ):
            result = await live.send_msg(
                websocket,
                "chat-fixture",
                "buyer-fixture",
                "hello",
                wait_for_response=False,
            )
            await scheduler.wait_idle()

        self.assertEqual(XianyuLive._customer_send_status(result), "succeeded")
        live._request_lwp_response.assert_awaited_once()
        live._ws_send_guarded.assert_not_awaited()

    async def test_gate_on_unknown_ack_raises_unknown_outcome_without_retry(self):
        live, websocket, _ = self.make_live(enabled=True)
        live._request_lwp_response.return_value = {"headers": {"mid": "unknown-mid"}}
        scheduler = ChatSendScheduler()
        database = Mock()
        database.get_cookie_user_id.return_value = 7
        database.get_cookie_status.return_value = True
        database.get_account_session_refresh.return_value = {}

        with (
            patch("services.chat_send_scheduler.get_chat_send_scheduler", return_value=scheduler),
            patch("XianyuAutoAsync.db_manager", database),
        ):
            with self.assertRaises(CustomerMessageOutcomeUnknown):
                await live.send_msg(
                    websocket,
                    "chat-fixture",
                    "buyer-fixture",
                    "hello",
                )
            await scheduler.wait_idle()

        live._request_lwp_response.assert_awaited_once()

    async def test_gate_on_image_send_uses_same_queue_and_ack_contract(self):
        live, websocket, _ = self.make_live(enabled=True)
        live._is_cdn_url = Mock(return_value=True)
        scheduler = ChatSendScheduler()
        database = Mock()
        database.get_cookie_user_id.return_value = 7
        database.get_cookie_status.return_value = True
        database.get_account_session_refresh.return_value = {}

        with (
            patch("services.chat_send_scheduler.get_chat_send_scheduler", return_value=scheduler),
            patch("XianyuAutoAsync.db_manager", database),
        ):
            result = await live.send_image_msg(
                websocket,
                "chat-fixture",
                "buyer-fixture",
                "https://img.alicdn.com/fixture.jpg",
            )
            await scheduler.wait_idle()

        self.assertEqual(XianyuLive._customer_send_status(result), "succeeded")
        live._request_lwp_response.assert_awaited_once()
        live._ws_send_guarded.assert_not_awaited()

    async def test_pre_send_validation_fails_closed_before_message_send(self):
        scenarios = (
            "connection",
            "human",
            "pause",
            "generation",
            "disabled",
            "owner",
            "rollout",
            "disabled_after_generation",
        )
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                live, websocket, policy = self.make_live(enabled=True)
                scheduler = ChatSendScheduler()
                database = Mock()
                database.get_cookie_user_id.return_value = 7
                database.get_cookie_status.return_value = True
                database.get_account_session_refresh.return_value = {}
                service = Mock()
                service.is_current.return_value = True

                if scenario == "connection":
                    live.ws = type("OtherSocket", (), {"closed": False})()
                elif scenario == "human":
                    database.get_account_session_refresh.return_value = {
                        "state": "manual_reauth_required",
                        "error_code": "session_expired",
                    }
                elif scenario == "generation":
                    service.is_current.return_value = False
                elif scenario == "disabled":
                    database.get_cookie_status.return_value = False
                elif scenario == "owner":
                    database.get_cookie_user_id.return_value = 8
                elif scenario == "rollout":
                    live._chat_stability_policy = lambda: None
                elif scenario == "disabled_after_generation":
                    def generation_then_disable(**_kwargs):
                        database.get_cookie_status.return_value = False
                        return True

                    service.is_current.side_effect = generation_then_disable

                with (
                    patch("services.chat_send_scheduler.get_chat_send_scheduler", return_value=scheduler),
                    patch("XianyuAutoAsync.db_manager", database),
                    patch("XianyuAutoAsync.AIConversationStateService", return_value=service),
                    patch(
                        "XianyuAutoAsync.pause_manager.is_chat_paused",
                        return_value=(scenario == "pause"),
                    ),
                ):
                    with self.assertRaises(NotSent):
                        await live._run_chat_stability_send(
                            policy=policy,
                            websocket=websocket,
                            chat_id="chat-fixture",
                            send_callable=live._request_lwp_response,
                            respect_pause=(scenario == "pause"),
                            buyer_id="buyer-fixture",
                            item_id="item-fixture",
                            quality_event_id=(
                                "event-fixture"
                                if scenario in {"generation", "disabled_after_generation"}
                                else ""
                            ),
                            quality_generation=(
                                2
                                if scenario in {"generation", "disabled_after_generation"}
                                else 0
                            ),
                        )
                    await scheduler.wait_idle()

                live._request_lwp_response.assert_not_awaited()

    async def test_control_ack_frame_bypasses_business_send_scheduler(self):
        live, websocket, _ = self.make_live(enabled=True)
        live._chat_stability_policy = Mock(side_effect=AssertionError("control frame queued"))

        result = await live._send_message_ack(
            {"headers": {"mid": "push-mid", "sid": "push-sid"}},
            websocket,
        )

        self.assertTrue(result)
        live._ws_send_guarded.assert_awaited_once()
        live._chat_stability_policy.assert_not_called()


class TokenProbeCoordinationTests(unittest.IsolatedAsyncioTestCase):
    def make_live(self, *, enabled: bool) -> XianyuLive:
        live = object.__new__(XianyuLive)
        live.cookie_id = "account-probe-fixture"
        live.user_id = 7
        live.myid = "seller-fixture"
        live.cookies_str = "unb=seller-fixture; cookie2=cookie-two; _m_h5_tk=token_old"
        live.cookies = {
            "unb": "seller-fixture",
            "cookie2": "cookie-two",
            "_m_h5_tk": "token_old",
        }
        live.browser_user_agent = "Fixture-UA"
        live.device_id = "fixture-did"
        live.current_token = "old-access-token"
        live.last_token_refresh_time = 0
        live.last_message_received_time = 0
        live.last_token_refresh_status = None
        live._chat_stability_policy = lambda: ({"enabled": True} if enabled else None)
        live._try_password_login_refresh = AsyncMock(return_value=False)
        live._mark_retryable_token_probe_failure = AsyncMock()
        live._mark_human_verification_required = AsyncMock()
        live._safe_str = str
        return live

    def database(self) -> Mock:
        database = Mock()
        database.get_account_session_refresh.return_value = {}
        database.get_cookie_details.return_value = {
            "user_id": 7,
            "xianyu_unb": "seller-fixture",
            "value": "unb=seller-fixture; cookie2=cookie-two; _m_h5_tk=token_old",
            "cookie_revision": 8,
            "browser_user_agent": "Fixture-UA",
        }
        database.get_account_proxy_config.return_value = {"enabled": False}
        database.compare_and_swap_cookie_session.return_value = {
            "state": "unchanged",
            "cookie_revision": 8,
        }
        database.update_account_session_refresh.return_value = True
        return database

    @staticmethod
    def probe_result() -> SessionProbeResult:
        return SessionProbeResult(
            status=PROBE_SUCCESS,
            cookies={
                "unb": "seller-fixture",
                "cookie2": "cookie-two",
                "_m_h5_tk": "token_new",
            },
            access_token="new-access-token",
        )

    async def test_gate_on_routes_identical_probe_through_coordinator(self):
        live = self.make_live(enabled=True)
        database = self.database()
        probe = AsyncMock(return_value=self.probe_result())

        async def coalesce(*, scope, cookie_string, user_agent, context, probe):
            self.assertEqual(scope, (7, "account-probe-fixture", 8))
            self.assertEqual(cookie_string, live.cookies_str)
            self.assertEqual(user_agent, "Fixture-UA")
            self.assertEqual(context["device_id"], "fixture-did")
            self.assertEqual(context["proxy"], {"enabled": False})
            return await probe(cookie_string, user_agent, **context)

        coordinator = AsyncMock(side_effect=coalesce)
        with (
            patch("db_manager.db_manager", database),
            patch("XianyuAutoAsync.probe_message_session_async", probe),
            patch(
                "services.session_probe_coordinator.coalesce_session_probe",
                coordinator,
            ),
        ):
            result = await live.refresh_token()

        self.assertEqual(result, "new-access-token")
        coordinator.assert_awaited_once()
        probe.assert_awaited_once_with(
            "unb=seller-fixture; cookie2=cookie-two; _m_h5_tk=token_old",
            "Fixture-UA",
            proxy={"enabled": False},
            device_id="fixture-did",
        )

    async def test_gate_off_calls_original_probe_without_coordinator(self):
        live = self.make_live(enabled=False)
        database = self.database()
        probe = AsyncMock(return_value=self.probe_result())
        coordinator = AsyncMock(side_effect=AssertionError("coordinator used while gate off"))

        with (
            patch("db_manager.db_manager", database),
            patch("XianyuAutoAsync.probe_message_session_async", probe),
            patch(
                "services.session_probe_coordinator.coalesce_session_probe",
                coordinator,
            ),
        ):
            result = await live.refresh_token()

        self.assertEqual(result, "new-access-token")
        coordinator.assert_not_awaited()
        probe.assert_awaited_once_with(
            "unb=seller-fixture; cookie2=cookie-two; _m_h5_tk=token_old",
            "Fixture-UA",
            proxy={"enabled": False},
            device_id="fixture-did",
        )


class FulfillmentAckSemanticsTests(unittest.IsolatedAsyncioTestCase):
    def make_live(self) -> XianyuLive:
        live = object.__new__(XianyuLive)
        live.cookie_id = "account-fulfillment-fixture"
        live.user_id = 7
        live._chat_stability_policy = lambda: {"enabled": True}
        live._auto_delivery = AsyncMock(return_value="delivery-code")
        live.send_msg = AsyncMock(return_value={"headers": {"mid": "unknown-mid"}})
        live.send_image_msg = AsyncMock()
        return live

    async def test_ambiguous_buyer_ack_never_commits_fulfillment(self):
        live = self.make_live()
        database = Mock()
        database.begin_fulfillment_attempt.return_value = {
            "outcome": "acquired",
            "attempt_id": 11,
        }
        database.mark_fulfillment_sending.return_value = True
        database.mark_fulfillment_manual_review.return_value = True

        result = await live._execute_fulfillment_attempt(
            websocket=object(),
            order_id="order-fixture",
            item_id="item-fixture",
            buyer_id="buyer-fixture",
            chat_id="chat-fixture",
            expected_quantity=1,
            confirm_platform=False,
            database=database,
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "buyer_message_ambiguous")
        self.assertTrue(result["manual_review"])
        database.commit_fulfillment_attempt.assert_not_called()
        database.mark_fulfillment_manual_review.assert_called_once_with(
            11,
            "buyer_message_ambiguous",
            sent_count=0,
        )

    async def test_queue_not_sent_never_commits_fulfillment(self):
        live = self.make_live()
        live.send_msg.side_effect = NotSent("queue_timeout")
        database = Mock()
        database.begin_fulfillment_attempt.return_value = {
            "outcome": "acquired",
            "attempt_id": 12,
        }
        database.mark_fulfillment_sending.return_value = True
        database.mark_fulfillment_manual_review.return_value = True

        result = await live._execute_fulfillment_attempt(
            websocket=object(),
            order_id="order-fixture-2",
            item_id="item-fixture",
            buyer_id="buyer-fixture",
            chat_id="chat-fixture",
            expected_quantity=1,
            confirm_platform=False,
            database=database,
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "buyer_message_not_sent")
        self.assertEqual(result["not_sent_reason"], "queue_timeout")
        database.commit_fulfillment_attempt.assert_not_called()


if __name__ == "__main__":
    unittest.main()
