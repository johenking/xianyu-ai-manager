"""Exercise the real listener methods with no application startup/network/real DB.

RELIABILITY_SOURCE_ROOT also runs these same tests against a frozen production
candidate or the original, so a green test is not merely testing a test double.
"""
import ast
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from services.chat_send_scheduler import NotSent
from services import chat_reply_reliability as recovery
from services.ai_turn_budget import AITurnUnavailable


ROOT = Path(os.environ.get("RELIABILITY_SOURCE_ROOT", Path(__file__).resolve().parents[1]))
TREE = ast.parse((ROOT / "XianyuAutoAsync.py").read_text())
CLASS = next(n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == "XianyuLive")
METHODS = {
    "_auto_delivery", "_match_rules_with_site_fallback", "_customer_send_status",
    "_process_chat_message_reply", "_send_reply_with_recovery", "_chat_not_sent_reason",
    "_schedule_debounced_reply", "_schedule_debounced_reply_legacy", "_processed_message_record",
    "_dedup_message_id", "_extract_message_id", "_mark_message_completed", "_release_pending_message_id",
    "_direct_frame_error_summary", "_process_delivery_content_with_description",
    "get_ai_reply", "_get_ai_reply_with_availability",
}
selected = [n for n in CLASS.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in METHODS]
listener = ast.ClassDef(name="Listener", bases=[], keywords=[], body=selected, decorator_list=[])


class UnknownOutcome(RuntimeError):
    pass


ENV = {
    "asyncio": asyncio, "time": time, "json": json, "re": re, "hashlib": hashlib,
    "logger": Mock(), "AUTO_REPLY": {"enabled": True}, "pause_manager": Mock(),
    "conversation_quality_mode": lambda _: "off", "CustomerMessageOutcomeUnknown": UnknownOutcome,
    "db_manager": Mock(), "os": os,
}
ENV["pause_manager"].is_chat_paused.return_value = False
exec(compile(ast.fix_missing_locations(ast.Module(body=[listener], type_ignores=[])), str(ROOT / "XianyuAutoAsync.py"), "exec"), ENV)
Listener = ENV["Listener"]
ENV["XianyuLive"] = Listener


class SendRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_queue_not_sent_retries_and_reuses_same_payload(self):
        send = AsyncMock(side_effect=[NotSent("queue_full"), NotSent("queue_timeout"), {"code": 200}])
        with patch.object(recovery, "SEND_RECOVERY_DELAYS", (0, 0)):
            result = await recovery.send_reply_segment(send, "same payload", event="same-event")
        self.assertEqual(result, {"code": 200})
        self.assertEqual(send.await_count, 3)
        self.assertEqual(send.await_args_list[0], send.await_args_list[-1])

    async def test_human_owner_generation_and_connection_do_not_loop(self):
        for reason in ("session_requires_human_action", "paused", "owner_changed", "generation_changed", "connection_changed"):
            with self.subTest(reason=reason):
                send = AsyncMock(side_effect=NotSent(reason))
                with self.assertRaises(NotSent):
                    await recovery.send_reply_segment(send)
                self.assertEqual(send.await_count, 1)

    async def test_ambiguous_exception_and_rejected_ack_never_retry(self):
        send = AsyncMock(side_effect=RuntimeError("no ACK"))
        with self.assertRaises(RuntimeError):
            await recovery.send_reply_segment(send)
        self.assertEqual(send.await_count, 1)
        rejected = AsyncMock(return_value={"code": 403})
        self.assertEqual(await recovery.send_reply_segment(rejected), {"code": 403})
        self.assertEqual(rejected.await_count, 1)

    async def test_inflight_timeout_is_not_reclassified_not_sent(self):
        async def stuck():
            await asyncio.Event().wait()
        send = AsyncMock(side_effect=stuck)
        with patch.object(recovery, "SEND_RECOVERY_BUDGET_SECONDS", 0.01):
            with self.assertRaises(TimeoutError):
                await recovery.send_reply_segment(send)
        self.assertEqual(send.await_count, 1)

    async def test_retry_exhaustion_preserves_known_unsent(self):
        send = AsyncMock(side_effect=NotSent("queue_full"))
        with patch.object(recovery, "SEND_RECOVERY_DELAYS", (0, 0)):
            with self.assertRaises(NotSent):
                await recovery.send_reply_segment(send)
        self.assertEqual(send.await_count, 3)

    async def test_budget_includes_backoff(self):
        send = AsyncMock(side_effect=NotSent("queue_full"))
        with patch.object(recovery, "SEND_RECOVERY_BUDGET_SECONDS", 0.01):
            with self.assertRaisesRegex(NotSent, "retry_budget_exhausted"):
                await recovery.send_reply_segment(send)
        self.assertEqual(send.await_count, 1)

    async def test_cancelled_inflight_does_not_retry(self):
        entered = asyncio.Event()
        async def stuck():
            entered.set()
            await asyncio.Event().wait()
        send = AsyncMock(side_effect=stuck)
        task = asyncio.create_task(recovery.send_reply_segment(send))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(send.await_count, 1)


class ListenerRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.live = Listener()
        live = self.live
        live.cookie_id, live.user_id, live.myid = "fixture-account", 7, "fixture-seller"
        live.last_ai_result = "generated"
        live._safe_str = str
        live._ai_reply_repair_enabled = lambda: False
        live._chat_stability_policy = lambda: {"enabled": True}
        live.get_keyword_reply = AsyncMock(return_value=None)
        live.get_faq_reply = AsyncMock(return_value=None)
        live.get_ai_reply = AsyncMock(return_value="fixture reply")
        live.get_default_reply = AsyncMock(return_value=None)
        live._mark_ai_reply_delivery = AsyncMock()
        live._mark_ai_reply_delivery_workflow_complete = Mock()
        live._record_ai_reply_delivery_generation_result = Mock()
        live._ai_item_info = lambda value: {"title": "fixture item"}
        live._schedule_ai_shadow_reply = Mock()
        live.send_msg = AsyncMock(return_value={"code": 200, "headers": {"mid": "ack-fixture"}})
        live.send_image_msg = AsyncMock(return_value={"code": 200})
        live._is_cdn_url = lambda _: True
        live._get_image_size_from_url = AsyncMock(return_value=(100, 100))
        live.processed_message_ids = {}
        live.processed_message_ids_lock = asyncio.Lock()
        live.processed_message_ids_max_size = 100
        live.message_expire_time = 3600
        live.message_debounce_tasks = {}
        live.message_debounce_lock = asyncio.Lock()
        live.message_debounce_delay = 0
        live.background_tasks = set()
        def track(coro):
            task = asyncio.create_task(coro)
            live.background_tasks.add(task)
            return task
        live._create_tracked_task = track
        ai = ModuleType("ai_reply_engine")
        ai.ai_reply_engine = Mock()
        ai.ai_reply_engine.is_ai_enabled.return_value = True
        ai.ai_reply_engine.generate_reply_async = AsyncMock()
        self.engine = ai.ai_reply_engine
        database_module = ModuleType("db_manager")
        database_module.db_manager = Mock()
        database_module.db_manager.get_item_info.return_value = {}
        support = ModuleType("support_handoff")
        route = SimpleNamespace(route=AsyncMock(return_value=None))
        support.SupportService = lambda _: route
        self.modules = patch.dict(sys.modules, {"ai_reply_engine": ai, "support_handoff": support, "db_manager": database_module})
        self.modules.start()
        self.delays = patch.object(recovery, "SEND_RECOVERY_DELAYS", (0, 0))
        self.delays.start()
        self.addCleanup(self.modules.stop)
        self.addCleanup(self.delays.stop)

    async def process(self):
        return await self.live._process_chat_message_reply({}, object(), "buyer", "buyer-fixture", "hello", "item-fixture", "chat-fixture", "fixture-time")

    async def schedule(self):
        await self.live._schedule_debounced_reply(
            "chat-fixture", {"1": {"10": {"bizTag": '{"messageId":"same-event"}'}}},
            object(), "buyer", "buyer-fixture", "hello", "item-fixture", "fixture-time",
        )
        await asyncio.gather(*tuple(self.live.background_tasks))

    async def test_known_unsent_is_not_overwritten_ambiguous(self):
        self.live.send_msg.side_effect = NotSent("session_requires_human_action")
        with self.assertRaises(NotSent):
            await self.process()
        states = [call.args[3] for call in self.live._mark_ai_reply_delivery.await_args_list]
        self.assertIn("failed", states)
        self.assertNotIn("ambiguous", states)

    async def test_send_queue_recovers_without_regenerating_model_reply(self):
        self.live.send_msg.side_effect = [NotSent("queue_full"), {"code": 200}]
        await self.process()
        self.assertEqual(self.live.send_msg.await_count, 2)
        self.assertEqual(self.live.get_ai_reply.await_count, 1)
        self.assertEqual(self.live._mark_ai_reply_delivery.await_args.args[3], "succeeded")

    async def test_real_process_failure_releases_stability_pending(self):
        self.live.send_msg.side_effect = NotSent("session_requires_human_action")
        await self.schedule()
        self.assertNotIn("same-event", self.live.processed_message_ids)
        self.live.send_msg.side_effect = None
        await self.schedule()
        self.assertEqual(self.live.processed_message_ids["same-event"]["state"], "completed")

    async def test_real_process_failure_releases_legacy_pending(self):
        self.live._chat_stability_policy = lambda: None
        self.live.send_msg.side_effect = NotSent("session_requires_human_action")
        await self.schedule()
        self.assertNotIn("same-event", self.live.processed_message_ids)

    async def test_unknown_send_is_never_retried_and_keeps_dedup(self):
        self.live.send_msg.side_effect = RuntimeError("ACK lost")
        await self.schedule()
        self.assertEqual(self.live.send_msg.await_count, 1)
        self.assertEqual(self.live.processed_message_ids["same-event"]["state"], "completed")
        self.assertEqual(self.live._mark_ai_reply_delivery.await_args.args[3], "ambiguous")

    async def test_partial_default_image_does_not_release_whole_turn(self):
        self.live.get_ai_reply.return_value = None
        self.live.get_default_reply.return_value = {"image_url": "https://img.alicdn.com/fixture.jpg", "text": "fixture text"}
        self.live.send_msg.side_effect = NotSent("session_requires_human_action")
        await self.schedule()
        self.assertEqual(self.live.send_image_msg.await_count, 1)
        self.assertEqual(self.live.processed_message_ids["same-event"]["state"], "completed")
        await self.schedule()
        self.assertEqual(self.live.send_image_msg.await_count, 1)

    async def test_completed_event_never_repeats_on_either_dispatch_path(self):
        for enabled in (True, False):
            with self.subTest(stability=enabled):
                self.live._chat_stability_policy = lambda: {"enabled": True} if enabled else None
                self.live.processed_message_ids.clear()
                self.live.send_msg.reset_mock()
                await self.schedule()
                await self.schedule()
                self.assertEqual(self.live.send_msg.await_count, 1)

    async def test_platform_rejection_is_failed_not_retryable(self):
        self.live.send_msg.return_value = {"code": 403}
        await self.schedule()
        self.assertEqual(self.live.send_msg.await_count, 1)
        self.assertEqual(self.live._mark_ai_reply_delivery.await_args.args[3], "failed")
        self.assertEqual(self.live.processed_message_ids["same-event"]["state"], "completed")

    async def test_post_ack_bookkeeping_error_does_not_overwrite_success(self):
        self.live._mark_ai_reply_delivery.side_effect = RuntimeError("fixture bookkeeping failure")
        await self.schedule()
        self.assertEqual(self.live.send_msg.await_count, 1)
        self.assertEqual(self.live._mark_ai_reply_delivery.await_count, 1)
        self.assertEqual(self.live._mark_ai_reply_delivery.await_args.args[3], "succeeded")

    async def test_default_image_known_unsent_does_not_fall_through_to_text(self):
        self.live.get_ai_reply.return_value = None
        self.live.get_default_reply.return_value = {"image_url": "https://img.alicdn.com/fixture.jpg", "text": "fixture text"}
        self.live.send_image_msg.side_effect = NotSent("session_requires_human_action")
        for enabled in (True, False):
            with self.subTest(stability=enabled):
                self.live._chat_stability_policy = lambda: {"enabled": True} if enabled else None
                await self.schedule()
                self.live.send_msg.assert_not_awaited()
                self.assertNotIn("same-event", self.live.processed_message_ids)

    async def test_generation_unavailable_without_fallback_is_not_completed(self):
        for reason in ("queue_full", "queue_timeout", "deadline", "cooperative_abort"):
            for fallback in (None, "EMPTY_REPLY", {"text": "  "}):
                with self.subTest(reason=reason, fallback=fallback):
                    self.live.get_ai_reply.side_effect = AITurnUnavailable(reason)
                    self.live.get_default_reply.return_value = fallback
                    await self.schedule()
                    self.live.send_msg.assert_not_awaited()
                    self.assertNotIn("same-event", self.live.processed_message_ids)

    async def test_generation_deadline_can_use_existing_text_fallback(self):
        self.live.get_ai_reply.side_effect = AITurnUnavailable("deadline")
        self.live.get_default_reply.return_value = {"text": "configured fixture fallback"}
        await self.schedule()
        self.assertEqual(self.live.send_msg.await_count, 1)
        self.assertEqual(self.live.send_msg.await_args.args[3], "configured fixture fallback")
        self.assertEqual(self.live.processed_message_ids["same-event"]["state"], "completed")

    async def test_generation_deadline_can_use_existing_image_only_fallback(self):
        self.live.get_ai_reply.side_effect = AITurnUnavailable("deadline")
        self.live.get_default_reply.return_value = {"image_url": "https://img.alicdn.com/fixture.jpg"}
        await self.schedule()
        self.assertEqual(self.live.send_image_msg.await_count, 1)
        self.live.send_msg.assert_not_awaited()
        self.assertEqual(self.live.processed_message_ids["same-event"]["state"], "completed")

    async def test_intentionally_empty_model_result_keeps_existing_no_reply_behavior(self):
        self.live.get_ai_reply.return_value = None
        await self.schedule()
        self.live.send_msg.assert_not_awaited()
        self.assertEqual(self.live.processed_message_ids["same-event"]["state"], "completed")

    async def test_actual_getter_propagates_budget_signal_but_preserves_regular_error_behavior(self):
        self.engine.generate_reply_async.side_effect = AITurnUnavailable("deadline")
        with self.assertRaises(AITurnUnavailable):
            await Listener.get_ai_reply(self.live, "buyer", "buyer-fixture", "hello", "item-fixture", "chat-fixture")
        self.assertEqual(self.live.last_ai_result, "generation_unavailable:deadline")
        self.engine.generate_reply_async.side_effect = RuntimeError("fixture provider error")
        self.assertIsNone(await Listener.get_ai_reply(self.live, "buyer", "buyer-fixture", "hello", "item-fixture", "chat-fixture"))


class BindingFastPathTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        configuration = ModuleType("config")
        configuration.config = {"ITEM_DETAIL": {"auto_fetch": {"enabled": True}}}
        module_patch = patch.dict(sys.modules, {"config": configuration})
        module_patch.start()
        self.addCleanup(module_patch.stop)

    def live_db(self, *, explicit=True, status="active"):
        live = Listener()
        live.cookie_id, live.order_status_handler = "fixture-account", None
        live._safe_str = str
        live.save_item_info_to_db = AsyncMock()
        live.save_item_detail_only = AsyncMock()
        live.fetch_item_detail_from_api = AsyncMock(return_value="fixture detail")
        db = Mock()
        db.get_cookie_user_id.return_value = 7
        db.get_item_info.return_value = {"item_title": "fixture title", "item_detail": ""}
        db.get_item_multi_spec_status.return_value = False
        rule = {"id": 1, "card_id": 1, "card_name": "fixture", "card_type": "text", "text_content": "BOUND", "card_text_content": "BOUND", "source": "item_binding", "keyword": "fixture"}
        db.get_item_delivery_binding_status.return_value = {"binding_explicit": explicit, "status": status, "rule": rule}
        db.get_delivery_rules_by_keyword.return_value = [rule]
        return live, db

    async def deliver(self, live, db):
        return await live._auto_delivery("item-fixture", order_id="order-fixture", send_user_id="buyer-fixture", database=db)

    async def test_bound_resource_does_not_fetch_optional_detail(self):
        live, db = self.live_db()
        self.assertEqual(await self.deliver(live, db), "BOUND")
        live.fetch_item_detail_from_api.assert_not_awaited()
        db.get_delivery_rules_by_keyword.assert_not_called()

    async def test_disabled_explicit_modes_do_not_fetch_or_fallback(self):
        for status in ("disabled", "explicit_off", "invite", "missing", "out_of_stock"):
            with self.subTest(status=status):
                live, db = self.live_db(status=status)
                self.assertIsNone(await self.deliver(live, db))
                live.fetch_item_detail_from_api.assert_not_awaited()
                db.get_delivery_rules_by_keyword.assert_not_called()

    async def test_unknown_binding_and_missing_owner_fail_before_fetch(self):
        for failure in ("binding", "owner"):
            live, db = self.live_db()
            if failure == "binding":
                db.get_item_delivery_binding_status.return_value = None
            else:
                db.get_cookie_user_id.return_value = None
            self.assertIsNone(await self.deliver(live, db))
            live.fetch_item_detail_from_api.assert_not_awaited()

    async def test_multispec_untrusted_snapshot_remains_blocked(self):
        live, db = self.live_db()
        db.get_item_multi_spec_status.return_value = True
        db.get_order_by_id.return_value = {"cookie_id": "other-account"}
        self.assertIsNone(await self.deliver(live, db))
        live.fetch_item_detail_from_api.assert_not_awaited()

    async def test_unbound_legacy_keyword_still_fetches_and_matches(self):
        live, db = self.live_db(explicit=False)
        self.assertEqual(await self.deliver(live, db), "BOUND")
        live.fetch_item_detail_from_api.assert_awaited_once()
        db.get_delivery_rules_by_keyword.assert_called()


if __name__ == "__main__":
    unittest.main()
