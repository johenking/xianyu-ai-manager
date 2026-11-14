from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.ai_reply_recovery import (  # noqa: E402
    AIReplyRecoveryStore,
    RecoveryConflict,
    enqueue_txn,
    for_database,
    install_schema,
    migrate,
)


class _SharedDB:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.RLock()

    def close(self):
        self.conn.close()


class AIReplyRecoverySQLiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ai-reply-recovery-")
        self.db_path = Path(self.tmp.name) / "recovery.sqlite3"
        conn = sqlite3.connect(str(self.db_path))
        try:
            install_schema(conn)
            conn.commit()
        finally:
            conn.close()
        self.store = AIReplyRecoveryStore(db_path=self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def payload(suffix: str = "1") -> dict:
        return {
            "message": f"hello-{suffix}",
            "chat_id": f"chat-{suffix}",
            "buyer_id": f"buyer-{suffix}",
            "item_id": f"item-{suffix}",
            "image_refs": [
                {"url": f"https://img.alicdn.com/{suffix}.jpg", "cookie": "must-not-persist"},
                f"https://img.alicdn.com/{suffix}-2.jpg",
            ],
            "order_id": f"order-{suffix}",
            "order_scope": "exact",
            "msg_time": "2026-09-16T10:00:00+08:00",
            "api_key": "must-not-persist",
            "websocket": "must-not-persist",
        }

    def enqueue(self, suffix: str = "1", *, now: float = 100.0, max_attempts: int = 3) -> int:
        return self.store.enqueue(
            owner_id=7,
            cookie_id="cookie-a",
            event_id=f"event-{suffix}",
            generation=int(suffix) if suffix.isdigit() else 1,
            quality_event_id=f"quality-{suffix}",
            payload=self.payload(suffix),
            now=now,
            ttl_seconds=300,
            max_attempts=max_attempts,
        )

    def claim(self, suffix: str = "1", *, now: float = 100.0, owner_id: int = 7,
              generation: int | None = None, current_event_id: str | None = None,
              ai_enabled: bool = True, worker_id: str = "worker-a", lease_seconds: float = 10.0):
        expected_generation = int(suffix) if suffix.isdigit() else 1
        return self.store.claim_event(
            owner_id=owner_id,
            cookie_id="cookie-a",
            event_id=f"event-{suffix}",
            current_event_id=current_event_id or f"quality-{suffix}",
            current_generation=expected_generation if generation is None else generation,
            worker_id=worker_id,
            ai_enabled=ai_enabled,
            now=now,
            lease_seconds=lease_seconds,
        )

    def test_enqueue_persists_only_whitelist_payload_and_duplicate_identity_is_immutable(self):
        job_id = self.enqueue("1")
        duplicate_id = self.store.enqueue(
            owner_id=99,
            cookie_id="cookie-a",
            event_id="event-1",
            generation=999,
            quality_event_id="quality-replaced",
            payload={**self.payload("1"), "message": "different"},
            now=101,
        )
        self.assertEqual(job_id, duplicate_id)
        job = self.store.get_job(job_id)
        self.assertEqual(job["owner_user_id"], 7)
        self.assertEqual(job["generation"], 1)
        self.assertEqual(job["quality_event_id"], "quality-1")
        self.assertEqual(job["message"], "hello-1")
        self.assertEqual(job["image_refs"], (
            {"url": "https://img.alicdn.com/1.jpg"},
            {"url": "https://img.alicdn.com/1-2.jpg"},
        ))
        self.assertNotIn("api_key", job)
        self.assertNotIn("websocket", job)
        self.assertNotIn("must-not-persist", job["image_refs_json"])
        due = self.store.list_due(owner_id=7, cookie_id="cookie-a", now=100.5)
        self.assertEqual([value["id"] for value in due], [job_id])
        self.assertEqual(due[0]["message"], "hello-1")

    def test_enqueue_txn_rolls_back_with_callers_real_sqlite_transaction(self):
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            job_id = enqueue_txn(
                conn,
                owner_id=7,
                cookie_id="cookie-a",
                event_id="event-rollback",
                generation=1,
                quality_event_id="quality-rollback",
                payload=self.payload("rollback"),
                now=100,
            )
            self.assertGreater(job_id, 0)
            conn.rollback()
        finally:
            conn.close()
        self.assertIsNone(self.store.get_event("cookie-a", "event-rollback"))

    def test_migrate_does_not_commit_outer_transaction_and_pure_image_payload_is_valid(self):
        other_path = Path(self.tmp.name) / "migration-rollback.sqlite3"
        conn = sqlite3.connect(str(other_path), isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            migrate(conn, other_path)
            self.assertIsNotNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='reply_recovery_jobs'"
            ).fetchone())
            conn.rollback()
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='reply_recovery_jobs'"
            ).fetchone())
        finally:
            conn.close()

        image_job = self.store.enqueue(
            owner_id=7,
            cookie_id="cookie-image",
            event_id="event-image",
            generation=1,
            payload={
                "message": "",
                "chat_id": "chat-image",
                "buyer_id": "buyer-image",
                "item_id": "item-image",
                "image_refs": [{"url": "https://img.alicdn.com/pure.jpg", "authorization": "drop"}],
            },
            now=100,
        )
        stored = self.store.get_job(image_job)
        self.assertEqual(stored["message"], "")
        self.assertEqual(stored["image_refs"], ({"url": "https://img.alicdn.com/pure.jpg"},))

    def test_two_real_connections_concurrently_claim_exactly_once(self):
        self.enqueue("1")
        barrier = threading.Barrier(3)
        results = []
        errors = []

        def runner(name: str):
            try:
                local = AIReplyRecoveryStore(db_path=self.db_path)
                barrier.wait(timeout=1)
                result = local.claim_event(
                    owner_id=7,
                    cookie_id="cookie-a",
                    event_id="event-1",
                    current_event_id="quality-1",
                    current_generation=1,
                    worker_id=name,
                    ai_enabled=True,
                    now=100,
                    lease_seconds=10,
                )
                results.append((name, result))
            except BaseException as exc:  # surfaced after both claimers finish
                errors.append(exc)

        threads = [threading.Thread(target=runner, args=(name,)) for name in ("w1", "w2")]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=1)
        for thread in threads:
            thread.join(timeout=2)
        self.assertFalse(errors)
        claimed = [(name, result) for name, result in results if result is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(self.store.get_job(self.enqueue("1"))["attempts"], 1)

    def test_separate_process_recovers_expired_unfenced_lease(self):
        job_id = self.enqueue("1")
        first = self.claim("1", now=100, lease_seconds=1)
        self.assertEqual(first["id"], job_id)
        child = r'''
import json, sys
from services.ai_reply_recovery import AIReplyRecoveryStore
s=AIReplyRecoveryStore(db_path=sys.argv[1])
first=s.claim_event(owner_id=7,cookie_id='cookie-a',event_id='event-1',current_event_id='quality-1',current_generation=1,worker_id='child',ai_enabled=True,now=101.2,lease_seconds=1)
second=s.claim_event(owner_id=7,cookie_id='cookie-a',event_id='event-1',current_event_id='quality-1',current_generation=1,worker_id='child',ai_enabled=True,now=102.3,lease_seconds=1)
print(json.dumps({'first': first is not None, 'second': second is not None, 'attempts': (second or {}).get('attempts')}))
'''
        completed = subprocess.run(
            [sys.executable, "-S", "-c", child, str(self.db_path)],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            check=True,
        )
        evidence = json.loads(completed.stdout.strip())
        self.assertEqual(evidence, {"first": False, "second": True, "attempts": 2})
        self.assertEqual(self.store.get_job(job_id)["lease_owner"], "child")

    def test_crash_after_send_fence_becomes_unknown_and_never_reclaims(self):
        job_id = self.enqueue("1")
        lease = self.claim("1", now=100, lease_seconds=1)
        self.store.plan_segments(job_id, lease["lease_token"], ["part-a"], now=100)
        fenced = self.store.fence_segment(job_id, lease["lease_token"], 0, now=100.1)
        self.assertEqual(fenced["state"], "fenced")
        reopened = AIReplyRecoveryStore(db_path=self.db_path)
        claimed = reopened.claim_event(
            owner_id=7, cookie_id="cookie-a", event_id="event-1",
            current_event_id="quality-1", current_generation=1, worker_id="after-crash",
            ai_enabled=True, now=101.2, lease_seconds=1,
        )
        self.assertIsNone(claimed)
        self.assertEqual(reopened.get_job(job_id)["state"], "unknown")
        self.assertEqual(reopened.get_segments(job_id)[0]["state"], "unknown")

    def test_multi_segment_resume_never_resends_successful_segment(self):
        job_id = self.enqueue("1")
        lease = self.claim("1", now=100, lease_seconds=1)
        plan = self.store.plan_segments(job_id, lease["lease_token"], ["part-a", "part-b"], now=100)
        first = self.store.fence_next_segment(job_id, lease["lease_token"], now=100.1)
        self.assertEqual(first["segment_index"], 0)
        self.assertTrue(self.store.record_ack(
            job_id, first["id"], first["fence_token"], outcome="succeeded", now=100.2
        ))

        reopened = AIReplyRecoveryStore(db_path=self.db_path)
        self.assertIsNone(reopened.claim_event(
            owner_id=7, cookie_id="cookie-a", event_id="event-1",
            current_event_id="quality-1", current_generation=1, worker_id="recovery",
            ai_enabled=True, now=101.2, lease_seconds=1,
        ))
        lease2 = reopened.claim_event(
            owner_id=7, cookie_id="cookie-a", event_id="event-1",
            current_event_id="quality-1", current_generation=1, worker_id="recovery",
            ai_enabled=True, now=102.3, lease_seconds=1,
        )
        self.assertIsNotNone(lease2)
        same_plan = reopened.plan_segments(job_id, lease2["lease_token"], ["part-a", "part-b"], now=102.3)
        self.assertEqual(same_plan[0]["state"], "succeeded")
        second = reopened.fence_next_segment(job_id, lease2["lease_token"], now=102.4)
        self.assertEqual(second["segment_index"], 1)
        self.assertEqual(second["payload"], "part-b")
        self.assertEqual(reopened.get_segments(job_id)[0]["state"], "succeeded")
        self.assertNotEqual(plan[0]["payload_hash"], plan[1]["payload_hash"])

    def test_ack_success_rejected_and_unknown_are_conservative_terminals(self):
        # Success only completes after every sealed segment has a positive ACK.
        job_id = self.enqueue("1")
        lease = self.claim("1")
        self.store.plan_segments(job_id, lease["lease_token"], ["a", "b"], now=100)
        for expected_state in ("leased", "succeeded"):
            segment = self.store.fence_next_segment(job_id, lease["lease_token"], now=100.1)
            self.assertTrue(self.store.record_ack(
                job_id, segment["id"], segment["fence_token"], outcome="succeeded", now=100.2
            ))
            self.assertEqual(self.store.get_job(job_id)["state"], expected_state)

        for suffix, outcome, expected in (("2", "rejected", "failed"), ("3", "unknown", "unknown")):
            other_id = self.enqueue(suffix)
            other_lease = self.claim(suffix)
            self.store.plan_segments(other_id, other_lease["lease_token"], ["one"], now=100)
            segment = self.store.fence_next_segment(other_id, other_lease["lease_token"], now=100.1)
            self.assertTrue(self.store.record_ack(
                other_id, segment["id"], segment["fence_token"], outcome=outcome, now=100.2
            ))
            self.assertEqual(self.store.get_job(other_id)["state"], expected)
            self.assertIsNone(self.claim(suffix, now=101, worker_id="never"))

    def test_owner_generation_ai_disabled_and_ttl_fail_closed(self):
        self.enqueue("1")
        self.assertIsNone(self.claim("1", owner_id=8))
        self.assertEqual(self.store.get_event("cookie-a", "event-1")["reason"], "owner_changed")

        self.enqueue("2")
        self.assertIsNone(self.claim("2", generation=3))
        self.assertEqual(self.store.get_event("cookie-a", "event-2")["reason"], "newer_generation")

        self.enqueue("3")
        self.assertIsNone(self.claim("3", ai_enabled=False))
        self.assertEqual(self.store.get_event("cookie-a", "event-3")["state"], "disabled")

        self.enqueue("4", now=100)
        self.assertIsNone(self.claim("4", now=401))
        self.assertEqual(self.store.get_event("cookie-a", "event-4")["state"], "expired")

        self.enqueue("5")
        self.assertIsNone(self.claim("5", current_event_id="quality-newer"))
        self.assertEqual(self.store.get_event("cookie-a", "event-5")["reason"], "newer_generation")

    def test_retry_backoff_attempt_limit_and_login_defer_refunds_attempt(self):
        job_id = self.enqueue("1", max_attempts=2)
        lease = self.claim("1", now=100)
        self.assertEqual(lease["attempts"], 1)
        self.assertTrue(self.store.retry_unsubmitted(
            job_id, lease["lease_token"], reason="provider_busy", now=100.1, delay_seconds=2
        ))
        self.assertIsNone(self.claim("1", now=101))
        lease2 = self.claim("1", now=102.2)
        self.assertEqual(lease2["attempts"], 2)
        self.assertTrue(self.store.retry_unsubmitted(
            job_id, lease2["lease_token"], reason="provider_busy", now=102.3
        ))
        self.assertEqual(self.store.get_job(job_id)["state"], "failed")

        defer_id = self.enqueue("2")
        defer_lease = self.claim("2", now=100)
        self.assertEqual(defer_lease["attempts"], 1)
        self.assertTrue(self.store.defer(
            defer_id, defer_lease["lease_token"], reason="manual_reauth", now=100.1, delay_seconds=2
        ))
        deferred = self.store.get_job(defer_id)
        self.assertEqual(deferred["attempts"], 0)
        self.assertEqual(deferred["state"], "waiting")
        self.assertIsNone(self.claim("2", now=101))
        reclaimed = self.claim("2", now=102.2)
        self.assertEqual(reclaimed["attempts"], 1)

    def test_segment_plan_is_immutable_and_finish_job_cannot_fake_success(self):
        job_id = self.enqueue("1")
        lease = self.claim("1")
        plan = self.store.plan_segments(job_id, lease["lease_token"], ["a", "b"], now=100)
        plan_hash = self.store.get_job(job_id)["segment_plan_hash"]
        self.assertEqual(len(plan_hash), 64)
        with self.assertRaises(RecoveryConflict):
            self.store.plan_segments(job_id, lease["lease_token"], ["a", "CHANGED"], now=100.1)
        self.assertFalse(self.store.finish_job(
            job_id, lease["lease_token"], outcome="succeeded", now=100.2
        ))
        self.assertEqual(self.store.get_job(job_id)["segment_plan_hash"], plan_hash)
        self.assertEqual([value["payload"] for value in plan], ["a", "b"])

    def test_dynamic_append_is_idempotent_and_requires_explicit_finish(self):
        job_id = self.enqueue("1")
        lease = self.claim("1", now=100, lease_seconds=10)
        first = self.store.append_segment(job_id, lease["lease_token"], 0, "part-a", now=100.1)
        same = self.store.append_segment(job_id, lease["lease_token"], 0, "part-a", now=100.2)
        self.assertEqual(first["id"], same["id"])
        with self.assertRaises(RecoveryConflict):
            self.store.append_segment(job_id, lease["lease_token"], 0, "changed", now=100.3)
        with self.assertRaises(RecoveryConflict):
            self.store.append_segment(job_id, lease["lease_token"], 2, "gap", now=100.3)

        fenced = self.store.fence_segment(job_id, lease["lease_token"], 0, now=100.4)
        self.assertTrue(self.store.record_ack(
            job_id, fenced["id"], fenced["fence_token"], outcome="succeeded", now=100.5
        ))
        # Dynamic ACK success never auto-finishes: caller explicitly says there
        # are no more sequential sends in this turn.
        self.assertEqual(self.store.get_job(job_id)["state"], "leased")
        self.assertTrue(self.store.finish_job(
            job_id, lease["lease_token"], outcome="succeeded", reason="turn_complete", now=100.6
        ))
        self.assertEqual(self.store.get_job(job_id)["state"], "succeeded")

    def test_dynamic_partial_success_crash_or_retry_never_regenerates_whole_turn(self):
        job_id = self.enqueue("1")
        lease = self.claim("1", now=100, lease_seconds=1)
        segment = self.store.append_segment(job_id, lease["lease_token"], 0, "part-a", now=100.1)
        fenced = self.store.fence_segment(job_id, lease["lease_token"], segment["segment_index"], now=100.2)
        self.assertTrue(self.store.record_ack(
            job_id, fenced["id"], fenced["fence_token"], outcome="succeeded", now=100.3
        ))

        reopened = AIReplyRecoveryStore(db_path=self.db_path)
        claimed = reopened.claim_event(
            owner_id=7, cookie_id="cookie-a", event_id="event-1",
            current_event_id="quality-1", current_generation=1, worker_id="recovery",
            ai_enabled=True, now=101.2, lease_seconds=1,
        )
        self.assertIsNone(claimed)
        self.assertEqual(reopened.get_job(job_id)["state"], "unknown")
        self.assertEqual(reopened.get_job(job_id)["reason"], "dynamic_send_started_before_crash")

        other_id = self.enqueue("2")
        other_lease = self.claim("2", now=100, lease_seconds=10)
        other = self.store.append_segment(other_id, other_lease["lease_token"], 0, "part-a", now=100.1)
        other_fence = self.store.fence_segment(other_id, other_lease["lease_token"], 0, now=100.2)
        self.assertTrue(self.store.record_ack(
            other_id, other_fence["id"], other_fence["fence_token"], outcome="succeeded", now=100.3
        ))
        self.assertFalse(self.store.retry_unsubmitted(
            other_id, other_lease["lease_token"], reason="later_generation_failed", now=100.4
        ))
        self.assertEqual(self.store.get_job(other_id)["state"], "unknown")
        self.assertEqual(other["payload"], "part-a")

    def test_shared_db_constructor_uses_real_connection_and_rlock(self):
        shared = _SharedDB(self.db_path)
        try:
            self.assertIsNone(shared.conn.row_factory)
            store = for_database(shared)
            job_id = store.enqueue(
                owner_id=7, cookie_id="cookie-shared", event_id="event-shared", generation=1,
                quality_event_id="quality-shared", payload=self.payload("shared"), now=100,
            )
            due = store.list_due(owner_id=7, cookie_id="cookie-shared", now=100.1)
            self.assertEqual([value["id"] for value in due], [job_id])
            lease = store.claim_event(
                owner_id=7, cookie_id="cookie-shared", event_id="event-shared",
                current_event_id="quality-shared", current_generation=1, worker_id="shared-worker",
                ai_enabled=True, now=100.1,
            )
            self.assertEqual(lease["id"], job_id)
            raw_row = shared.conn.execute(
                "SELECT id,owner_user_id FROM reply_recovery_jobs WHERE id=?", (job_id,)
            ).fetchone()
            self.assertIsInstance(raw_row, tuple)
            self.assertIsNone(shared.conn.row_factory)
        finally:
            shared.close()


if __name__ == "__main__":
    unittest.main()
