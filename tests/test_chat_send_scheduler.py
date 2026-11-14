"""Offline tests for the bounded customer-chat send scheduler."""

import asyncio
import json
import time
import unittest
from unittest.mock import Mock

from services.chat_send_scheduler import (
    ChatSendScheduler,
    NotSent,
    SendPolicy,
    chat_stability_policy,
    get_chat_send_scheduler,
)


class _SettingsDB:
    def __init__(self, value=None, *, error=None):
        self.value = value
        self.error = error

    def get_system_setting(self, key):
        self.last_key = key
        if self.error is not None:
            raise self.error
        return self.value


class ChatStabilityPolicyTests(unittest.TestCase):
    def policy(self, payload, *, cookie_id="account-1", user_id=7):
        return chat_stability_policy(cookie_id, user_id, _SettingsDB(json.dumps(payload)))

    def test_explicit_exact_account_gets_conservative_defaults(self):
        policy = self.policy(
            {
                "mode": "on",
                "accounts": [{"user_id": 7, "account_id": "account-1"}],
            }
        )

        self.assertEqual(
            policy,
            SendPolicy(
                rate_per_second=1.0,
                burst=1,
                max_pending=64,
                max_wait_seconds=30.0,
            ),
        )

    def test_rollout_requires_both_user_and_account_to_match(self):
        payload = {
            "mode": "on",
            "accounts": [{"user_id": 7, "account_id": "account-1"}],
        }
        self.assertIsNone(self.policy(payload, cookie_id="account-2", user_id=7))
        self.assertIsNone(self.policy(payload, cookie_id="account-1", user_id=8))

    def test_missing_malformed_empty_and_wildcard_configs_fail_closed(self):
        self.assertIsNone(chat_stability_policy("account-1", 7, _SettingsDB(None)))
        self.assertIsNone(chat_stability_policy("account-1", 7, _SettingsDB({"mode": "on"})))
        self.assertIsNone(chat_stability_policy("account-1", 7, _SettingsDB(Mock())))
        self.assertIsNone(chat_stability_policy("account-1", 7, _SettingsDB("{")))
        self.assertIsNone(chat_stability_policy("", 7, _SettingsDB("{}")))
        self.assertIsNone(chat_stability_policy("account-1", "", _SettingsDB("{}")))
        self.assertIsNone(self.policy({"mode": "off", "accounts": []}))
        self.assertIsNone(self.policy({"mode": "on", "accounts": []}))
        self.assertIsNone(
            self.policy(
                {
                    "mode": "on",
                    "accounts": [{"user_id": "*", "account_id": "account-1"}],
                }
            )
        )
        self.assertIsNone(
            self.policy(
                {
                    "mode": "on",
                    "accounts": [{"user_id": 7, "account_id": "account-*"}],
                }
            )
        )
        self.assertIsNone(
            chat_stability_policy("account-1", 7, _SettingsDB(error=RuntimeError("fixture")))
        )

    def test_one_invalid_allowlist_entry_fails_the_whole_policy_closed(self):
        self.assertIsNone(
            self.policy(
                {
                    "mode": "on",
                    "accounts": [
                        {"user_id": 7, "account_id": "account-1"},
                        {"user_id": 8, "account_id": "*"},
                    ],
                }
            )
        )

    def test_bounded_overrides_are_accepted_and_out_of_range_values_disable_policy(self):
        policy = self.policy(
            {
                "mode": "on",
                "accounts": [{"user_id": "7", "account_id": "account-1"}],
                "rate_per_second": 2.5,
                "burst": 3,
                "max_pending": 12,
                "max_wait_seconds": 45,
            }
        )
        self.assertEqual(policy.rate_per_second, 2.5)
        self.assertEqual(policy.burst, 3)
        self.assertEqual(policy.max_pending, 12)
        self.assertEqual(policy.max_wait_seconds, 45.0)

        bad = {
            "mode": "on",
            "accounts": [{"user_id": 7, "account_id": "account-1"}],
            "rate_per_second": 50,
        }
        self.assertIsNone(self.policy(bad))


class ChatSendSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scheduler = ChatSendScheduler()
        self.policy = SendPolicy(
            rate_per_second=5.0,
            burst=8,
            max_pending=64,
            max_wait_seconds=3.0,
        )
        self.account = ("user-1", "account-1")

    async def asyncTearDown(self):
        await asyncio.wait_for(self.scheduler.wait_idle(), timeout=3)

    async def test_getter_reuses_one_scheduler_per_event_loop(self):
        self.assertIs(get_chat_send_scheduler(), get_chat_send_scheduler())

    async def test_same_chat_fifo_and_cross_chat_round_robin_fairness(self):
        order = []
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def first_send():
            order.append("A0")
            first_started.set()
            await release_first.wait()
            return "A0"

        async def valid():
            return True

        first = asyncio.create_task(
            self.scheduler.run(self.account, "chat-A", first_send, valid, self.policy)
        )
        await asyncio.wait_for(first_started.wait(), timeout=1)

        def queued_send(label):
            async def send():
                order.append(label)
                return label

            return send

        queued = [
            asyncio.create_task(
                self.scheduler.run(
                    self.account,
                    chat_id,
                    queued_send(label),
                    valid,
                    self.policy,
                )
            )
            for chat_id, label in [
                ("chat-A", "A1"),
                ("chat-A", "A2"),
                ("chat-B", "B1"),
                ("chat-B", "B2"),
            ]
        ]
        await asyncio.sleep(0)
        release_first.set()
        results = await asyncio.gather(first, *queued)

        self.assertEqual(results, ["A0", "A1", "A2", "B1", "B2"])
        self.assertEqual(order, ["A0", "A1", "B1", "A2", "B2"])

    async def test_rate_limit_applies_per_account_while_accounts_remain_isolated(self):
        slow_policy = SendPolicy(
            rate_per_second=5.0,
            burst=1,
            max_pending=8,
            max_wait_seconds=2.0,
        )
        starts = []

        async def valid():
            return True

        def sender(account_label, message_label):
            async def send():
                starts.append((account_label, message_label, time.monotonic()))
                return message_label

            return send

        a1 = asyncio.create_task(
            self.scheduler.run(self.account, "A", sender("one", "a1"), valid, slow_policy)
        )
        a2 = asyncio.create_task(
            self.scheduler.run(self.account, "B", sender("one", "a2"), valid, slow_policy)
        )
        other = ("user-2", "account-2")
        b1 = asyncio.create_task(
            self.scheduler.run(other, "C", sender("two", "b1"), valid, slow_policy)
        )
        await asyncio.gather(a1, a2, b1)

        account_one = [row for row in starts if row[0] == "one"]
        account_two = [row for row in starts if row[0] == "two"]
        self.assertGreaterEqual(account_one[1][2] - account_one[0][2], 0.16)
        self.assertLess(abs(account_two[0][2] - account_one[0][2]), 0.12)

    async def test_queue_capacity_is_bounded_per_account(self):
        first_started = asyncio.Event()
        release = asyncio.Event()
        one_pending = SendPolicy(
            rate_per_second=5,
            burst=8,
            max_pending=1,
            max_wait_seconds=2,
        )

        async def valid():
            return True

        async def blocker():
            first_started.set()
            await release.wait()
            return "first"

        first = asyncio.create_task(
            self.scheduler.run(self.account, "A", blocker, valid, one_pending)
        )
        await asyncio.wait_for(first_started.wait(), timeout=1)

        second = asyncio.create_task(
            self.scheduler.run(self.account, "A", lambda: "second", valid, one_pending)
        )
        await asyncio.sleep(0)
        with self.assertRaises(NotSent) as caught:
            await self.scheduler.run(self.account, "B", lambda: "third", valid, one_pending)
        self.assertEqual(caught.exception.reason, "queue_full")

        release.set()
        self.assertEqual(await first, "first")
        self.assertEqual(await second, "second")

    async def test_queue_timeout_proves_send_never_started(self):
        first_started = asyncio.Event()
        release = asyncio.Event()
        timed_policy = SendPolicy(
            rate_per_second=5,
            burst=8,
            max_pending=8,
            max_wait_seconds=0.05,
        )
        second_sends = 0

        async def valid():
            return True

        async def blocker():
            first_started.set()
            await release.wait()
            return "first"

        async def second_send():
            nonlocal second_sends
            second_sends += 1
            return "second"

        first = asyncio.create_task(
            self.scheduler.run(self.account, "A", blocker, valid, self.policy)
        )
        await asyncio.wait_for(first_started.wait(), timeout=1)

        with self.assertRaises(NotSent) as caught:
            await self.scheduler.run(self.account, "B", second_send, valid, timed_policy)
        self.assertEqual(caught.exception.reason, "queue_timeout")
        self.assertEqual(second_sends, 0)

        release.set()
        await first

    async def test_caller_cancel_before_start_never_calls_send(self):
        first_started = asyncio.Event()
        release = asyncio.Event()
        sends = 0

        async def valid():
            return True

        async def blocker():
            first_started.set()
            await release.wait()

        async def cancelled_send():
            nonlocal sends
            sends += 1

        first = asyncio.create_task(
            self.scheduler.run(self.account, "A", blocker, valid, self.policy)
        )
        await asyncio.wait_for(first_started.wait(), timeout=1)
        second = asyncio.create_task(
            self.scheduler.run(self.account, "B", cancelled_send, valid, self.policy)
        )
        await asyncio.sleep(0)
        second.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await second

        release.set()
        await first
        await self.scheduler.wait_idle(self.account)
        self.assertEqual(sends, 0)
        stats = self.scheduler.snapshot(self.account)
        self.assertEqual(stats["cancelled_before_start"], 1)
        self.assertEqual(stats["not_sent_reasons"]["caller_cancelled"], 1)

    async def test_caller_cancel_after_start_does_not_cancel_or_retry_send(self):
        send_started = asyncio.Event()
        release = asyncio.Event()
        sends = 0

        async def valid():
            return True

        async def send():
            nonlocal sends
            sends += 1
            send_started.set()
            await release.wait()
            return "done"

        call = asyncio.create_task(
            self.scheduler.run(self.account, "A", send, valid, self.policy)
        )
        await asyncio.wait_for(send_started.wait(), timeout=1)
        call.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await call

        self.assertEqual(sends, 1)
        release.set()
        await self.scheduler.wait_idle(self.account)
        self.assertEqual(sends, 1)
        stats = self.scheduler.snapshot(self.account)
        self.assertEqual(stats["cancelled_after_start"], 1)
        self.assertEqual(stats["completed"], 1)

    async def test_validate_runs_immediately_before_send_and_can_fail_closed(self):
        events = []

        async def reject():
            events.append("validate")
            return False

        async def send():
            events.append("send")

        with self.assertRaises(NotSent) as caught:
            await self.scheduler.run(self.account, "A", send, reject, self.policy)
        self.assertEqual(caught.exception.reason, "validation_failed")
        self.assertEqual(events, ["validate"])

        async def broken_validate():
            raise RuntimeError("private fixture detail")

        with self.assertRaises(NotSent) as caught:
            await self.scheduler.run(
                self.account,
                "A",
                send,
                broken_validate,
                self.policy,
            )
        self.assertEqual(caught.exception.reason, "validation_error")
        self.assertNotIn("private fixture detail", str(caught.exception))

        async def explicit_reason():
            raise NotSent("account_no_longer_eligible")

        with self.assertRaises(NotSent) as caught:
            await self.scheduler.run(
                self.account,
                "A",
                send,
                explicit_reason,
                self.policy,
            )
        self.assertEqual(caught.exception.reason, "account_no_longer_eligible")

    async def test_validation_is_bounded_by_send_deadline_and_cancelled_cleanly(self):
        validation_cancelled = asyncio.Event()
        sends = 0
        policy = SendPolicy(
            rate_per_second=5,
            burst=1,
            max_pending=8,
            max_wait_seconds=0.05,
        )

        async def slow_validate():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                validation_cancelled.set()
                raise

        async def send():
            nonlocal sends
            sends += 1

        with self.assertRaises(NotSent) as caught:
            await self.scheduler.run(
                self.account,
                "A",
                send,
                slow_validate,
                policy,
            )
        self.assertEqual(caught.exception.reason, "queue_timeout")
        await asyncio.wait_for(validation_cancelled.wait(), timeout=1)
        self.assertEqual(sends, 0)
        await self.scheduler.wait_idle(self.account)
        self.assertFalse(self.scheduler.snapshot(self.account)["worker_running"])

    async def test_started_send_exception_is_preserved_verbatim(self):
        error = ValueError("send failed after start")

        async def valid():
            return True

        async def send():
            raise error

        with self.assertRaises(ValueError) as caught:
            await self.scheduler.run(self.account, "A", send, valid, self.policy)
        self.assertIs(caught.exception, error)
        self.assertEqual(self.scheduler.snapshot(self.account)["send_errors"], 1)

    async def test_metrics_expose_counts_waits_and_idle_worker_cleanup(self):
        async def valid():
            return True

        result = await self.scheduler.run(
            self.account,
            "A",
            lambda: "ok",
            valid,
            self.policy,
        )
        self.assertEqual(result, "ok")
        await self.scheduler.wait_idle(self.account)

        stats = self.scheduler.snapshot(self.account)
        self.assertEqual(stats["queued"], 1)
        self.assertEqual(stats["started"], 1)
        self.assertEqual(stats["completed"], 1)
        self.assertEqual(stats["pending"], 0)
        self.assertFalse(stats["worker_running"])
        self.assertEqual(stats["queue_wait_observations"], 1)
        self.assertGreaterEqual(stats["queue_wait_seconds_last"], 0)


if __name__ == "__main__":
    unittest.main()
