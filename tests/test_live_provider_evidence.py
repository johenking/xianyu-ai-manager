"""Live-evaluation evidence must survive a completed formal reply round.

The provider is replaced here; dispatch, temporary SQLite and report writing
remain real. No SSH connection or customer-platform action is performed.
"""

import os

os.environ["DB_PATH"] = ":memory:"

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ops.replay_quality_live_provider import (
    _write_report,
    run_fixture_expansion,
    run_live_evaluation,
)


class WrongAnswerProvider:
    """Return a deliberate balance error to exercise the evidence boundary."""

    def __init__(self):
        self.calls = 0
        self.max_calls = 4
        self.latencies_ms = []

    def call(self, messages, *, max_tokens, temperature):
        self.calls += 1
        if self.calls > self.max_calls:
            raise AssertionError("unexpected extra provider call")
        self.latencies_ms.append(1.0)
        return SimpleNamespace(
            content=json.dumps({"reply": "实际余额已经到账500。", "updates": []}, ensure_ascii=False),
            remote_elapsed_ms=1.0,
            wall_elapsed_ms=1.0,
            image_part_count=0,
            used_vision_model=False,
            vision_model_configured=False,
        )


def evidence_scenario():
    return {
        "id": "live-evidence-negative",
        "turns": [{
            "message": "邀请页有500，实际余额0",
            "message_id": "evidence-negative-1",
            "item_id": "evidence-item",
            "source": "ai",
            "expect_excludes": ["实际余额已经到账500"],
        }],
    }


class LiveProviderEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_wrong_answer_survives_in_json_and_review_document(self):
        provider = WrongAnswerProvider()
        report = await run_live_evaluation(
            provider, scenarios=[evidence_scenario()], seed_representative_knowledge=False,
        )
        turn = report["scenarios"][0]["turns"][0]
        self.assertTrue(report["runtime_passed"], turn.get("runtime_errors"))
        self.assertEqual(turn["route"], "ai")
        self.assertGreater(provider.calls, 0)
        self.assertTrue(turn["assert_failures"])
        self.assertIn("实际余额已经到账500", json.dumps(turn["assert_failures"], ensure_ascii=False))
        self.assertEqual(report["assertion_failure_count"], len(turn["assert_failures"]))
        self.assertEqual(report["quality_score"], "human_review_required")
        self.assertFalse(report["fixture_assertions_scored_as_quality"])

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            _write_report(output, report)
            saved = json.loads((output / "live-provider-report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["scenarios"][0]["turns"][0]["assert_failures"], turn["assert_failures"])
            review = (output / "human-review.md").read_text(encoding="utf-8")
            self.assertIn("Fixture assertion differences (review required)", review)
            self.assertIn("not a semantic quality score", review)

    async def test_fixture_expansion_preserves_each_scenarios_failures(self):
        report = await run_fixture_expansion(WrongAnswerProvider(), scenarios=[evidence_scenario()])
        failures = report["scenarios"][0]["turns"][0]["assert_failures"]
        self.assertTrue(failures)
        self.assertEqual(report["assertion_failure_count"], len(failures))
        self.assertFalse(report["fixture_assertions_scored_as_quality"])
        self.assertEqual(report["quality_score"], "human_review_required")


if __name__ == "__main__":
    unittest.main()
