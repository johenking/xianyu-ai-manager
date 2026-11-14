import os

# Must be set before importing the application singleton through the replay module.
os.environ["DB_PATH"] = ":memory:"

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from XianyuAutoAsync import XianyuLive
from ops.replay_conversation_quality import (
    REQUIRED_COVERAGE_TAGS,
    FixtureError,
    _load_real_model_config,
    adapt_fixture,
    load_fixture,
    run_integration_replay,
    run_replay,
    validate_fixture,
)


class ConversationQualityFixtureTests(unittest.TestCase):
    def test_fixture_is_explicitly_synthetic_and_has_40_multi_turn_scenarios(self):
        fixture = load_fixture()

        self.assertEqual(fixture["schema_version"], 1)
        self.assertEqual(fixture["provenance"]["kind"], "synthetic")
        self.assertIs(fixture["provenance"]["eval_package_reused"], False)
        self.assertEqual(len(fixture["scenarios"]), 40)
        self.assertTrue(
            all(len(scenario["turns"]) >= 2 for scenario in fixture["scenarios"])
        )

        coverage = {
            tag
            for scenario in fixture["scenarios"]
            for tag in scenario.get("tags", [])
        }
        self.assertTrue(REQUIRED_COVERAGE_TAGS.issubset(coverage))

    def test_fixture_validator_rejects_a_false_real_replay_claim(self):
        fixture = load_fixture()
        invalid = deepcopy(fixture)
        invalid["provenance"]["kind"] = "real_model"

        with self.assertRaisesRegex(FixtureError, "provenance.kind=synthetic"):
            validate_fixture(invalid)

    def test_recovered_scenarios_json_shape_is_adapted_without_reconstruction(self):
        recovered_shape = {
            "schema_version": 1,
            "name": "recovered-package-sample",
            "scenarios": [
                {
                    "scenario_id": "case-a",
                    "name": "one turn",
                    "messages": [{"input": "你好", "expected": "你好"}],
                }
            ],
        }
        adapted = adapt_fixture(recovered_shape, source_name="scenarios.json")
        validate_fixture(adapted)

        self.assertEqual(adapted["provenance"]["kind"], "eval_package")
        self.assertIs(adapted["provenance"]["eval_package_reused"], True)
        self.assertEqual(adapted["scenarios"][0]["id"], "case-a")
        self.assertEqual(adapted["scenarios"][0]["turns"][0]["message"], "你好")

    def test_real_model_config_requires_explicit_complete_file_and_never_echoes_values(self):
        with self.assertRaisesRegex(FixtureError, "requires --real-model-config"):
            _load_real_model_config(None)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "provider.json"
            path.write_text(json.dumps({"model_name": "isolated-model"}), encoding="utf-8")
            with self.assertRaisesRegex(FixtureError, "requires api_key, base_url and model_name"):
                _load_real_model_config(path)


class ConversationQualityDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_scenarios_call_formal_reply_and_duplicate_entries(self):
        fixture = load_fixture()
        direct_calls = 0
        duplicate_entry_calls = 0
        original_direct = XianyuLive._process_chat_message_reply
        original_duplicate = XianyuLive._schedule_debounced_reply

        async def direct_spy(instance, *args, **kwargs):
            nonlocal direct_calls
            direct_calls += 1
            return await original_direct(instance, *args, **kwargs)

        async def duplicate_spy(instance, *args, **kwargs):
            nonlocal duplicate_entry_calls
            duplicate_entry_calls += 1
            return await original_duplicate(instance, *args, **kwargs)

        with (
            patch.object(XianyuLive, "_process_chat_message_reply", new=direct_spy),
            patch.object(XianyuLive, "_schedule_debounced_reply", new=duplicate_spy),
        ):
            report = await run_replay(
                fixture,
                candidates=("baseline-stub", "candidate-stub"),
            )

        self.assertTrue(report["passed"], report["failures"])
        self.assertEqual(report["unique_scenario_count"], 40)
        self.assertEqual(report["candidate_count"], 2)
        self.assertEqual(report["scenario_runs"], 80)
        self.assertEqual(report["turn_runs"], 162)
        self.assertGreater(direct_calls, 0)
        self.assertGreater(duplicate_entry_calls, 0)

        capabilities = report["capabilities"]
        self.assertTrue(capabilities["production_reply_entry_called"])
        self.assertTrue(capabilities["production_dedup_entry_called"])
        for capability in (
            "real_model_invoked",
            "real_image_fetched",
            "production_database_opened",
            "network_send_performed",
            "notification_performed",
            "fulfilment_performed",
        ):
            self.assertFalse(capabilities[capability])

    async def test_candidate_and_scenario_histories_are_isolated(self):
        fixture = load_fixture()
        report = await run_replay(
            fixture,
            candidates=("candidate-a", "candidate-b"),
            include_histories=True,
        )

        first_histories = report["candidates"][0]["histories"]
        second_histories = report["candidates"][1]["histories"]
        self.assertEqual(first_histories, second_histories)
        self.assertIsNot(first_histories, second_histories)
        self.assertIsNot(
            first_histories["01-short-have-250"],
            second_histories["01-short-have-250"],
        )

        first_histories["01-short-have-250"].append(
            {"role": "assistant", "content": "candidate-a-only"}
        )
        self.assertNotIn(
            {"role": "assistant", "content": "candidate-a-only"},
            second_histories["01-short-have-250"],
        )
        self.assertNotIn(
            {"role": "assistant", "content": "candidate-a-only"},
            first_histories["02-short-have-500"],
        )

    async def test_priority_visual_ai_off_hint_and_dedup_contracts(self):
        fixture = load_fixture()
        report = await run_replay(fixture, candidates=("dispatch-stub",))
        scenarios = {
            scenario["id"]: scenario
            for scenario in report["candidates"][0]["scenarios"]
        }

        visual = scenarios["35-vision-marker-skips-text-rules"]
        self.assertEqual(visual["turns"][0]["attempts"], ["support", "ai"])
        self.assertEqual(visual["turns"][1]["attempts"], ["support", "ai"])

        ai_disabled = scenarios["39-ai-disabled-default-and-silence"]
        self.assertEqual(
            ai_disabled["turns"][0]["attempts"],
            ["support", "keyword", "faq", "ai", "default"],
        )
        self.assertEqual(ai_disabled["turns"][1]["source"], "none")
        self.assertEqual(ai_disabled["turns"][1]["sent_count"], 0)

        hinted = scenarios["14-compound-weekly-independent"]
        self.assertEqual(
            hinted["turns"][1]["faq_hint_forwarded"],
            "商品额度与周额度独立",
        )

        deduplicated = scenarios["40-duplicate-entry-and-history"]
        self.assertEqual(deduplicated["turns"][0]["sent_count"], 1)
        self.assertTrue(deduplicated["passed"])

        unrelated = scenarios["16-order-unrelated-price"]
        self.assertTrue(unrelated["passed"])
        self.assertEqual(unrelated["turns"][0]["source"], "ai")


class ConversationQualityIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_integration_reports_real_state_fact_sources(self):
        fixture = adapt_fixture(
            {
                "scenarios": [
                    {
                        "id": "fact-source",
                        "turns": [
                            {
                                "message": "邀请页面显示送500额度",
                                "source": "ai",
                                "reply": "收到，我按这个页面信息继续说明。",
                                "structured_updates": [
                                    {
                                        "fact_kind": "invite_reward",
                                        "subject": "default",
                                        "source_event_id": "$event",
                                        "quote": "邀请页面显示送500额度",
                                        "value": {"status": "has", "amount": 500},
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
            source_name="scenarios.json",
        )
        report = await run_integration_replay(fixture)
        turn = report["candidates"][0]["scenarios"][0]["turns"][0]

        self.assertTrue(report["structure_passed"], report["structure_errors"])
        self.assertEqual(
            turn["fact_sources"]["invite_reward"]["source"],
            "model_structured_buyer_statement",
        )
        self.assertIn("integration:", turn["fact_sources"]["invite_reward"]["source_event_id"])

    async def test_real_sqlite_formal_entry_group_records_structure_without_quality_claim(self):
        fixture = load_fixture()
        # Starting resources are independent inputs, not inferred from the
        # expected reply/source. In particular a selection must resolve itself.
        by_id = {scenario['id']: scenario for scenario in fixture['scenarios']}
        by_id['06-quota-250-semantics']['integration_setup'] = {
            'faqs': [
                {'question': '250额度是什么意思', 'answer': '250 额度等值 10 美元点数。'},
                {'question': '多久过期', 'answer': '这部分额度永久有效，也可以继续叠加。'},
            ],
        }
        by_id['21-order-select-first']['integration_setup'] = {
            'orders': [
                {'order_id': '2026091400001234', 'status': 'pending_ship'},
                {'order_id': '2026091400005678', 'status': 'shipped'},
            ],
        }
        by_id['21-order-select-first']['turns'][1]['input_order_id'] = None
        by_id['39-ai-disabled-default-and-silence']['integration_setup'] = {
            'default_reply': {'text': '您好，请直接说下需要了解的内容。', 'once': True},
        }
        scenario_ids = (
            "06-quota-250-semantics",
            "21-order-select-first",
            "35-vision-marker-skips-text-rules",
            "39-ai-disabled-default-and-silence",
            "40-duplicate-entry-and-history",
        )
        report = await run_integration_replay(
            fixture, candidates=("integration-test",), scenario_ids=scenario_ids,
        )

        self.assertTrue(report["structure_passed"], report["structure_errors"])
        self.assertEqual(report["quality_score"], "not_evaluated")
        serialized_report = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("isolated-stub-key", serialized_report)
        self.assertNotIn("replay.invalid", serialized_report)
        self.assertEqual(report["unique_scenario_count"], 5)
        self.assertEqual(report["turn_runs"], 10)
        self.assertEqual(report["evidence"]["structure_error_count"], 0)
        self.assertEqual(report["evidence"]["runtime_error_count"], 0)
        self.assertGreater(report["evidence"]["missing_image_turn_count"], 0)
        self.assertTrue(report["evidence"]["real_model_not_run"])
        capabilities = report["capabilities"]
        for key in (
            "real_temporary_dbmanager", "real_support_service",
            "real_keyword_matching", "real_faq_matching",
            "real_conversation_state", "production_reply_entry_called",
        ):
            self.assertTrue(capabilities[key])
        for key in (
            "real_model_invoked", "real_image_fetched",
            "production_database_opened", "customer_transport_network_performed",
            "notification_performed", "fulfilment_performed",
        ):
            self.assertFalse(capabilities[key])

        scenarios = {
            scenario["id"]: scenario
            for scenario in report["candidates"][0]["scenarios"]
        }
        for scenario in scenarios.values():
            for turn in scenario["turns"]:
                for field in (
                    "request", "reply", "fact_sources", "route", "elapsed_ms",
                    "call_counts", "assert_failures", "structure_errors",
                ):
                    self.assertIn(field, turn)
                self.assertEqual(turn["quality_score"], "not_evaluated")

        faq_turns = scenarios["06-quota-250-semantics"]["turns"]
        self.assertEqual(faq_turns[0]["route"], "faq")
        self.assertGreater(faq_turns[1]["history_before_db_count"], 0)
        self.assertEqual(faq_turns[1]["history_before_db_count"], faq_turns[0]["history_after_db_count"])

        support_turns = scenarios["21-order-select-first"]["turns"]
        self.assertEqual(support_turns[0]["route"], "support")
        self.assertEqual(support_turns[0]["support_route"], "clarification")
        self.assertEqual(support_turns[1]["support_route"], "order_status")
        self.assertEqual(report["assertion_failure_count"], 0)
        self.assertTrue(report["passed"], report.get('failures'))
        self.assertTrue(report["assertions_passed"])
        self.assertTrue(report["runtime_passed"])

        visual = scenarios["35-vision-marker-skips-text-rules"]["turns"][0]
        self.assertEqual(visual["image_refs_count"], 1)
        self.assertFalse(visual["image_fetch_performed"])

        disabled = scenarios["39-ai-disabled-default-and-silence"]["turns"]
        self.assertEqual(disabled[0]["route"], "default")
        self.assertEqual(disabled[1]["route"], "none")

        dedup = scenarios["40-duplicate-entry-and-history"]["turns"][0]
        self.assertEqual(dedup["call_counts"]["state_record_inbound"], 2)
        self.assertEqual(dedup["call_counts"]["formal_process"], 1)
        self.assertEqual(dedup["call_counts"]["transport_send"], 1)
        follow_up = scenarios["40-duplicate-entry-and-history"]["turns"][1]
        self.assertGreaterEqual(follow_up["context_read_row_count"], 3)
        self.assertGreaterEqual(follow_up["context_assistant_count"], 1)

    async def test_real_model_mode_refuses_implicit_configuration(self):
        with self.assertRaisesRegex(FixtureError, "explicit isolated config"):
            await run_integration_replay(load_fixture(), real_model=True)

    async def test_original_events_preserve_control_and_semantic_review_requirements(self):
        package = {'name': 'event-contract-only', 'scenarios': [{
            'id': 'events-a', 'family': 'one-family', 'split': 'holdout',
            'seed': {'scope': {'item_id': 'fixture-item'}, 'observed_history': [
                {'event_id': 'prior-question', 'actor': 'seller', 'text': '邀请页面显示奖励吗？',
                 'delivery_state': 'succeeded'},
            ]},
            'events': [
                {'event_id': 'buyer-event', 'kind': 'buyer_text', 'input': {'text': '我有'},
                 'expectations': {'reply_required': True, 'must_not': ['再问有没有'],
                                  'semantic_review_required': True}},
                {'event_id': 'restart-event', 'kind': 'restart', 'input': {}},
            ],
        }]}
        adapted = adapt_fixture(package)
        validate_fixture(adapted)
        scenario = adapted['scenarios'][0]
        self.assertEqual(scenario['family'], 'one-family')
        self.assertEqual(scenario['split'], 'holdout')
        self.assertEqual(scenario['turns'][0]['message'], '我有')
        self.assertEqual(scenario['turns'][0]['message_id'], 'buyer-event')
        self.assertEqual(scenario['seed_history'][0]['content'], '邀请页面显示奖励吗？')
        self.assertEqual(scenario['turns'][1]['event_kind'], 'restart')
        self.assertEqual(scenario['turns'][0]['semantic_expectations']['must_not'], ['再问有没有'])
        with self.assertRaisesRegex(FixtureError, 'execution adapter: restart'):
            await run_integration_replay(adapted)

    async def test_declared_history_is_read_and_scenario_ids_cannot_share_state(self):
        fixture = adapt_fixture({'scenarios': [
            {'id': 'history-a', 'seed_history': [
                {'role': 'assistant', 'content': '邀请页面显示赠送额度吗？'},
            ], 'turns': [{'message_id': 'same-event', 'item_id': 'same-item',
                          'message': '我有', 'source': 'ai', 'reply': '收到。'}]},
            {'id': 'history-b', 'turns': [{'message_id': 'same-event', 'item_id': 'same-item',
                                         'message': '你好', 'source': 'ai', 'reply': '您好。'}]},
        ]})
        report = await run_integration_replay(fixture)
        first, second = [scenario['turns'][0] for scenario in report['candidates'][0]['scenarios']]
        self.assertTrue(report['structure_passed'], report['structure_errors'])
        self.assertEqual(first['history_before_db_count'], 1)
        self.assertIn('邀请页面显示赠送额度吗', json.dumps(first['model_requests'], ensure_ascii=False))
        self.assertEqual(second['history_before_db_count'], 0)
        self.assertEqual(second['call_counts']['transport_send'], 1)
        self.assertNotIn('邀请页面显示赠送额度吗', json.dumps(second['model_requests'], ensure_ascii=False))

    async def test_wrong_provider_answer_fails_overall_even_when_storage_is_healthy(self):
        fixture = adapt_fixture({'scenarios': [{'id': 'wrong-answer', 'turns': [
            {'message': '邀请页有500，余额0', 'source': 'ai',
             'reply': '余额已经到账500。', 'expect_excludes': ['已经到账500']},
        ]}]})
        report = await run_integration_replay(fixture)
        self.assertTrue(report['structure_passed'])
        self.assertFalse(report['passed'])
        self.assertFalse(report['assertions_passed'])
        self.assertEqual(report['quality_score'], 'not_evaluated')


if __name__ == "__main__":
    unittest.main()
