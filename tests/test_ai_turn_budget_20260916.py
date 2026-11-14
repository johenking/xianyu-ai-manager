import asyncio
import importlib
import os
import sys
import threading
import time
import types
import unittest
from pathlib import Path


ROOT = Path(os.environ.get('RELIABILITY_SOURCE_ROOT', Path(__file__).resolve().parents[1]))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.ai_turn_budget import (  # noqa: E402
    AITurnAbort,
    AITurnBudgetController,
    AITurnCapacityExceeded,
    AITurnUnavailable,
    AITurnWorkerSlot,
    ai_turn_timeout_seconds,
    bind_ai_turn,
    budgeted_thread_lock,
    checkpoint_ai_turn,
)


class TurnBudgetServiceTests(unittest.TestCase):
    def test_provider_timeout_is_clamped_to_remaining_turn_budget(self):
        controller = AITurnBudgetController(total_seconds=0.08)
        lease = controller.new_lease()
        with bind_ai_turn(lease):
            timeout = ai_turn_timeout_seconds(30)
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 0.08)

    def test_chat_lock_wait_cannot_cross_turn_deadline(self):
        controller = AITurnBudgetController(total_seconds=0.05)
        lease = controller.new_lease()
        lock = threading.Lock()
        lock.acquire()
        started = time.monotonic()
        try:
            with self.assertRaises(AITurnAbort):
                with bind_ai_turn(lease):
                    with budgeted_thread_lock(lock, 'test_chat_lock'):
                        self.fail('unreachable')
        finally:
            lock.release()
        self.assertLess(time.monotonic() - started, 0.2)

    def test_pending_queue_is_bounded_while_active_worker_is_held(self):
        async def scenario():
            controller = AITurnBudgetController(
                total_seconds=1.0,
                queue_wait_seconds=0.5,
                max_active=1,
                max_pending=1,
            )
            lease1 = controller.new_lease()
            lease2 = controller.new_lease()
            lease3 = controller.new_lease()

            self.assertTrue(await controller.acquire(lease1))
            second = asyncio.create_task(controller.acquire(lease2))
            await asyncio.sleep(0.03)
            self.assertEqual(controller.snapshot()['active'], 1)
            self.assertEqual(controller.snapshot()['pending'], 1)

            with self.assertRaises(AITurnCapacityExceeded) as raised:
                await controller.acquire(lease3)
            self.assertEqual(raised.exception.reason, 'queue_full')

            controller.worker_finished(lease1)
            self.assertTrue(await second)
            controller.worker_finished(lease2)
            snapshot = controller.snapshot()
            self.assertEqual(snapshot['active'], 0)
            self.assertEqual(snapshot['pending'], 0)
            self.assertEqual(snapshot['rejected'], 1)

        asyncio.run(scenario())

    def test_queue_timeout_reason_is_distinct_from_queue_full(self):
        async def scenario():
            controller = AITurnBudgetController(
                total_seconds=1.0,
                queue_wait_seconds=0.03,
                max_active=1,
                max_pending=1,
            )
            active = controller.new_lease()
            queued = controller.new_lease()
            self.assertTrue(await controller.acquire(active))
            try:
                with self.assertRaises(AITurnUnavailable) as raised:
                    await controller.acquire(queued)
                self.assertEqual(raised.exception.reason, 'queue_timeout')
            finally:
                controller.worker_finished(active)

        asyncio.run(scenario())

    def test_queued_worker_slot_releases_once_and_cannot_start_after_release(self):
        async def scenario():
            controller = AITurnBudgetController(
                total_seconds=1.0,
                queue_wait_seconds=0.1,
                max_active=1,
                max_pending=1,
            )
            lease = controller.new_lease()
            self.assertTrue(await controller.acquire(lease))
            slot = AITurnWorkerSlot(controller, lease)
            self.assertEqual(controller.snapshot()['active'], 1)
            self.assertTrue(slot.release_if_not_started())
            self.assertEqual(controller.snapshot()['active'], 0)
            self.assertFalse(slot.mark_started())
            self.assertFalse(slot.finish_started())
            self.assertFalse(slot.release_if_not_started())
            self.assertEqual(controller.snapshot()['active'], 0)

        asyncio.run(scenario())


def _install_engine_import_stubs() -> None:
    """Install import-only stubs; engine integration test never calls real DB/model code."""

    if 'loguru' not in sys.modules:
        loguru = types.ModuleType('loguru')

        class _Logger:
            def __getattr__(self, _name):
                return lambda *args, **kwargs: None

        loguru.logger = _Logger()
        sys.modules['loguru'] = loguru

    if 'openai' not in sys.modules:
        openai = types.ModuleType('openai')
        openai.OpenAI = object
        sys.modules['openai'] = openai

    if 'db_manager' not in sys.modules:
        db_mod = types.ModuleType('db_manager')
        db_mod.db_manager = object()
        sys.modules['db_manager'] = db_mod

    if 'services.ai_conversation_state' not in sys.modules:
        state_mod = types.ModuleType('services.ai_conversation_state')
        state_mod.AIConversationStateService = object
        state_mod.quality_mode = lambda _cookie_id: 'off'
        sys.modules['services.ai_conversation_state'] = state_mod

    if 'services.ai_reply_policy' not in sys.modules:
        policy_mod = types.ModuleType('services.ai_reply_policy')
        policy_mod.amount_purpose = lambda *args, **kwargs: None
        policy_mod.remove_unnecessary_requests = lambda reply, *_args, **_kwargs: reply
        policy_mod.repair_enabled = lambda *_args, **_kwargs: False
        policy_mod.requested_field = lambda *_args, **_kwargs: None
        policy_mod.unnecessary_requests = lambda *_args, **_kwargs: []
        sys.modules['services.ai_reply_policy'] = policy_mod

    if 'utils.outbound_http' not in sys.modules:
        if 'utils' not in sys.modules:
            utils_mod = types.ModuleType('utils')
            utils_mod.__path__ = []
            sys.modules['utils'] = utils_mod
        outbound_mod = types.ModuleType('utils.outbound_http')

        class OutboundRequestError(Exception):
            code = 'stub'

        outbound_mod.OutboundRequestError = OutboundRequestError
        outbound_mod.request_public_http_sync = lambda *args, **kwargs: None
        sys.modules['utils.outbound_http'] = outbound_mod


class TurnBudgetEngineIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_engine_import_stubs()
        cls.engine_mod = importlib.import_module('ai_reply_engine')

    def test_timed_out_worker_keeps_capacity_until_exit_and_cannot_late_write(self):
        async def scenario():
            engine = object.__new__(self.engine_mod.AIReplyEngine)
            engine._turn_budget_controller = AITurnBudgetController(
                total_seconds=0.05,
                queue_wait_seconds=0.02,
                max_active=1,
                max_pending=2,
                cancel_grace_seconds=0.0,
            )

            worker_started = threading.Event()
            allow_worker_to_continue = threading.Event()
            stale_write_blocked = threading.Event()
            stale_write_happened = threading.Event()

            def fake_generate_reply(**_kwargs):
                worker_started.set()
                # Deliberately ignore the cooperative lease while blocked.  This
                # simulates a third-party call that cannot be interrupted by Python.
                allow_worker_to_continue.wait(0.5)
                try:
                    checkpoint_ai_turn('late_state_write')
                except AITurnAbort:
                    stale_write_blocked.set()
                    raise
                stale_write_happened.set()
                return 'should-not-publish'

            engine.generate_reply = fake_generate_reply

            call = asyncio.create_task(engine.generate_reply_async(
                message='x', item_info={}, chat_id='chat', cookie_id='cookie',
                user_id='buyer', item_id='item', skip_wait=True,
            ))
            for _ in range(50):
                if worker_started.is_set():
                    break
                await asyncio.sleep(0.005)
            self.assertTrue(worker_started.is_set())

            with self.assertRaises(AITurnUnavailable) as raised:
                await call
            self.assertEqual(raised.exception.reason, 'deadline')
            # The await has timed out, but the real thread is still blocked and
            # therefore still owns the only active slot.
            self.assertEqual(engine.ai_turn_budget_snapshot()['active'], 1)

            allow_worker_to_continue.set()
            for _ in range(100):
                if stale_write_blocked.is_set() and engine.ai_turn_budget_snapshot()['active'] == 0:
                    break
                await asyncio.sleep(0.005)

            self.assertTrue(stale_write_blocked.is_set())
            self.assertFalse(stale_write_happened.is_set())
            self.assertEqual(engine.ai_turn_budget_snapshot()['active'], 0)
            self.assertEqual(engine.ai_turn_budget_snapshot()['timed_out'], 1)

        asyncio.run(scenario())

    def test_worker_cooperative_abort_is_typed_and_distinct(self):
        async def scenario():
            engine = object.__new__(self.engine_mod.AIReplyEngine)
            engine._turn_budget_controller = AITurnBudgetController(
                total_seconds=1.0,
                queue_wait_seconds=0.1,
                max_active=1,
                max_pending=1,
                cancel_grace_seconds=0.0,
            )

            def fake_generate_reply(**_kwargs):
                raise AITurnAbort('test_abort')

            engine.generate_reply = fake_generate_reply
            with self.assertRaises(AITurnUnavailable) as raised:
                await engine.generate_reply_async(
                    message='x', item_info={}, chat_id='chat', cookie_id='cookie',
                    user_id='buyer', item_id='item', skip_wait=True,
                )
            self.assertEqual(raised.exception.reason, 'cooperative_abort')

        asyncio.run(scenario())

    def test_non_budget_none_and_error_keep_legacy_none_semantics(self):
        async def scenario():
            for behavior in ('none', 'error'):
                engine = object.__new__(self.engine_mod.AIReplyEngine)
                engine._turn_budget_controller = AITurnBudgetController(
                    total_seconds=1.0,
                    queue_wait_seconds=0.1,
                    max_active=1,
                    max_pending=1,
                    cancel_grace_seconds=0.0,
                )
                if behavior == 'none':
                    engine.generate_reply = lambda **_kwargs: None
                else:
                    def raise_model_error(**_kwargs):
                        raise RuntimeError('ordinary-model-error')
                    engine.generate_reply = raise_model_error
                result = await engine.generate_reply_async(
                    message='x', item_info={}, chat_id='chat', cookie_id='cookie',
                    user_id='buyer', item_id='item', skip_wait=True,
                )
                self.assertIsNone(result)

        asyncio.run(scenario())

    def test_cancelled_before_worker_callable_starts_releases_active_slot(self):
        async def scenario():
            engine = object.__new__(self.engine_mod.AIReplyEngine)
            engine._turn_budget_controller = AITurnBudgetController(
                total_seconds=1.0,
                queue_wait_seconds=0.1,
                max_active=1,
                max_pending=1,
                cancel_grace_seconds=0.0,
            )
            engine.generate_reply = lambda **_kwargs: 'must-not-run'

            original_to_thread = asyncio.to_thread
            original_create_task = asyncio.create_task
            gate = asyncio.Event()
            captured = []

            async def queued_to_thread(func, *args, **kwargs):
                await gate.wait()
                return func(*args, **kwargs)

            def capture_create_task(coro, *args, **kwargs):
                task = original_create_task(coro, *args, **kwargs)
                captured.append(task)
                return task

            asyncio.to_thread = queued_to_thread
            asyncio.create_task = capture_create_task
            try:
                outer = asyncio.ensure_future(engine.generate_reply_async(
                    message='x', item_info={}, chat_id='chat', cookie_id='cookie',
                    user_id='buyer', item_id='item', skip_wait=True,
                ))
                for _ in range(50):
                    if captured:
                        break
                    await asyncio.sleep(0.005)
                self.assertEqual(len(captured), 1)
                self.assertEqual(engine.ai_turn_budget_snapshot()['active'], 1)

                captured[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await outer
                await asyncio.sleep(0)
                self.assertEqual(engine.ai_turn_budget_snapshot()['active'], 0)
                gate.set()
            finally:
                asyncio.to_thread = original_to_thread
                asyncio.create_task = original_create_task

        asyncio.run(scenario())

    def test_buyer_fact_write_waits_on_budgeted_db_lock_before_service_write(self):
        fake_db = types.SimpleNamespace(lock=threading.RLock())
        context_called = threading.Event()
        save_called = threading.Event()
        support_mod = types.ModuleType('support_handoff')

        class SupportService:
            def __init__(self, db):
                self.db = db

            def context(self, _key):
                context_called.set()
                return {}

            def save_context(self, *_args, **_kwargs):
                save_called.set()

        support_mod.SupportService = SupportService
        previous_support = sys.modules.get('support_handoff')
        previous_db = self.engine_mod.db_manager
        sys.modules['support_handoff'] = support_mod
        self.engine_mod.db_manager = fake_db

        blocker_ready = threading.Event()

        def hold_db_lock():
            with fake_db.lock:
                blocker_ready.set()
                time.sleep(0.12)

        blocker = threading.Thread(target=hold_db_lock)
        blocker.start()
        blocker_ready.wait(0.2)
        controller = AITurnBudgetController(total_seconds=0.05)
        lease = controller.new_lease()
        try:
            with self.assertRaises(AITurnAbort):
                with bind_ai_turn(lease):
                    self.engine_mod.AIReplyEngine._persist_buyer_facts(
                        'chat', 'cookie', 'item', 'buyer', 'default', {'quota_status': 'has'}
                    )
        finally:
            blocker.join(timeout=0.3)
            self.engine_mod.db_manager = previous_db
            if previous_support is None:
                sys.modules.pop('support_handoff', None)
            else:
                sys.modules['support_handoff'] = previous_support

        self.assertFalse(context_called.is_set())
        self.assertFalse(save_called.is_set())

    def test_engine_source_clamps_all_reply_path_http_timeouts(self):
        source = (ROOT / 'ai_reply_engine.py').read_text(encoding='utf-8')
        self.assertGreaterEqual(source.count('timeout_seconds=self._turn_timeout_seconds(30)'), 3)
        self.assertIn('timeout_seconds=self._turn_timeout_seconds(10)', source)
        self.assertIn("self._turn_lock(chat_lock, 'legacy_chat_lock')", source)
        self.assertIn("self._turn_lock(chat_lock, 'reply_chat_lock')", source)
        self.assertIn("self._turn_lock(db_manager.lock, 'conversation_session_db_lock')", source)
        self.assertIn("self._turn_lock(db_manager.lock, 'structured_fact_db_lock')", source)
        self.assertIn("budgeted_thread_lock(db_manager.lock, 'buyer_facts_db_lock')", source)
        self.assertIn("self._turn_checkpoint('conversation_write_commit')", source)
        self.assertIn('worker_slot.release_if_not_started()', source)
        self.assertIn('task.exception()', source)


if __name__ == '__main__':
    unittest.main()
