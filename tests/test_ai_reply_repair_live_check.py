from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "ops" / "ai_reply_repair_live_check.py"
SPEC = importlib.util.spec_from_file_location("ai_reply_repair_live_check", MODULE_PATH)
assert SPEC and SPEC.loader
driver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(driver)


class BudgetReservationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.budget = self.root / "provider-call-budget.json"
        self.budget.write_text(
            json.dumps({
                "max_calls": 30,
                "calls": 13,
                "remaining": 17,
                "scope": "worker1-quota-synthetic",
            }),
            encoding="utf-8",
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_reservation_exhausts_legacy_visible_budget_then_finalizes_actual_calls(self):
        run_id = "formal-20260915T170000Z-1234abcd"
        reserved = driver._reserve_budget(run_id, "ai-reply-repair-20260915T170000Z", budget_path=self.budget)
        self.assertEqual(reserved["base_calls"], 13)
        self.assertEqual(reserved["reserved_calls"], 17)
        value = json.loads(self.budget.read_text(encoding="utf-8"))
        self.assertEqual((value["calls"], value["remaining"]), (30, 0))

        result = driver._finalize_budget(run_id, 8, budget_path=self.budget)
        self.assertEqual(result, {"calls": 21, "remaining": 9})
        value = json.loads(self.budget.read_text(encoding="utf-8"))
        self.assertNotIn("reservation", value)
        self.assertEqual(value["calls"], 21)

    def test_unknown_reservation_cannot_be_reserved_again(self):
        run_id = "formal-20260915T170000Z-1234abcd"
        driver._reserve_budget(run_id, "ai-reply-repair-20260915T170000Z", budget_path=self.budget)
        driver._mark_budget_unknown(run_id, error_type="SSHTimeout", budget_path=self.budget)
        with self.assertRaises(driver.DriverError):
            driver._reserve_budget(
                "formal-20260915T170001Z-deadbeef",
                "ai-reply-repair-20260915T170000Z",
                budget_path=self.budget,
            )
        view = driver._budget_view(self.budget)
        self.assertEqual(view["reservation"]["state"], "unknown")
        self.assertEqual(view["available_calls"], 0)

    def test_actual_calls_cannot_exceed_reservation(self):
        run_id = "formal-20260915T170000Z-1234abcd"
        driver._reserve_budget(run_id, "ai-reply-repair-20260915T170000Z", budget_path=self.budget)
        with self.assertRaises(driver.DriverError):
            driver._finalize_budget(run_id, 18, budget_path=self.budget)

    def test_unstarted_reservation_can_be_released_before_any_ssh(self):
        run_id = "formal-20260915T170000Z-1234abcd"
        driver._reserve_budget(run_id, "ai-reply-repair-20260915T170000Z", budget_path=self.budget)
        driver._cancel_unstarted_reservation(run_id, budget_path=self.budget)
        value = json.loads(self.budget.read_text(encoding="utf-8"))
        self.assertEqual((value["calls"], value["remaining"]), (13, 17))
        self.assertNotIn("reservation", value)

    def test_unknown_reservation_cannot_use_unstarted_release_path(self):
        run_id = "formal-20260915T170000Z-1234abcd"
        driver._reserve_budget(run_id, "ai-reply-repair-20260915T170000Z", budget_path=self.budget)
        driver._mark_budget_unknown(run_id, error_type="SSHTimeout", budget_path=self.budget)
        with self.assertRaises(driver.DriverError):
            driver._cancel_unstarted_reservation(run_id, budget_path=self.budget)


class BrokerContractTests(unittest.TestCase):
    def test_remote_sources_compile_and_use_one_in_session_provider_exec(self):
        compile(driver.HOST_BROKER_SOURCE, "host-broker", "exec")
        compile(driver.RECOVER_SOURCE, "recover-broker", "exec")
        self.assertIn('"docker", "run", "--rm", "-i"', driver.HOST_BROKER_SOURCE)
        self.assertIn('"--network", "none"', driver.HOST_BROKER_SOURCE)
        self.assertIn('"--cpus", ".75"', driver.HOST_BROKER_SOURCE)
        self.assertIn('"--memory", "768m"', driver.HOST_BROKER_SOURCE)
        self.assertIn('"docker", "exec", "-i", PROD_CONTAINER', driver.HOST_BROKER_SOURCE)
        self.assertNotIn("ssh", driver.HOST_BROKER_SOURCE.lower())

    def test_broker_persists_receipt_before_provider_exec_and_preserves_max_tokens(self):
        source = driver.HOST_BROKER_SOURCE
        receipt_write = source.index("atomic_json(receipt_path, receipt)")
        provider_exec = source.index('["docker", "exec", "-i", PROD_CONTAINER')
        self.assertLess(receipt_write, provider_exec)
        self.assertIn('"max_tokens": max_tokens', source)
        self.assertNotIn('"max_tokens": 1200', source)

    def test_recover_source_contains_no_provider_or_candidate_execution(self):
        lowered = driver.RECOVER_SOURCE.lower()
        self.assertNotIn("docker", lowered)
        self.assertNotIn("subprocess", lowered)
        self.assertNotIn("remote_helper_source", lowered)
        self.assertNotIn("formal_quota_replay_candidate", lowered)


class CurrentCandidateGateTests(unittest.TestCase):
    def test_current_candidate_sources_are_frozen_and_build_gate_is_consistent(self):
        source = driver._source_snapshot(require_build=False)
        self.assertEqual(set(source["core_hashes"]), set(driver.CORE_SOURCE_PATHS))
        self.assertEqual(set(source["qa_hashes"]), set(driver.QA_SOURCE_PATHS))
        if source["build_ready"]:
            ready = driver._source_snapshot(require_build=True)
            self.assertTrue(ready["build_ready"])
        else:
            with self.assertRaises(driver.DriverError):
                driver._source_snapshot(require_build=True)


if __name__ == "__main__":
    unittest.main()
