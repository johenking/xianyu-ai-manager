"""Business regressions for the real state service, with isolated SQLite only.

No model answer is used as proof of platform payment, delivery or crediting.
The cases exercise public storage contracts, not the old fixture reply stubs.
"""

import json
import sqlite3
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services.ai_conversation_state import AIConversationStateService, migrate


class IndependentConversationStateReview(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict("os.environ", {
            "AI_REPLY_CONVERSATION_QUALITY_MODE": "on",
            "AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS": "review-shop-a,review-shop-b",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.executescript("""
            CREATE TABLE cookies(id TEXT PRIMARY KEY, user_id INTEGER);
            CREATE TABLE item_info(cookie_id TEXT, item_id TEXT);
            CREATE TABLE orders(order_id TEXT PRIMARY KEY, cookie_id TEXT, buyer_id TEXT, item_id TEXT);
            INSERT INTO cookies VALUES('review-shop-a', 1), ('review-shop-b', 2);
            INSERT INTO item_info VALUES('review-shop-a','review-item-a'), ('review-shop-b','review-item-b');
        """)
        migrate(self.connection.cursor())
        self.connection.commit()
        self.service = AIConversationStateService(SimpleNamespace(
            conn=self.connection, lock=threading.RLock(),
        ))
        self.scope = dict(cookie_id="review-shop-a", chat_id="review-chat-a",
                          buyer_id="review-buyer-a", item_id="review-item-a")
        self.events = {}

    def inbound(self, event_id, content, **overrides):
        event = self.service.record_inbound(
            **{**self.scope, **overrides}, event_id=event_id, content=content,
        )
        self.events[event_id] = event
        return event

    def facts(self):
        return self.service.fact_snapshot(**self.scope)

    def proposal(self, event_id, quote, *, kind="invite_reward", amount=500, subject="default"):
        return {"fact_kind": kind, "subject": subject, "source_event_id": event_id,
                "quote": quote, "value": {"status": "has", "amount": amount}}

    def apply(self, event_id, content, proposal, **kwargs):
        return self.service.apply_structured_updates(
            **self.scope, source_event_id=event_id, source_content=content, updates=[proposal],
            generation=self.events[event_id].generation,
            **kwargs,
        )

    def ask_invite_reward(self):
        event = self.inbound("review-intro", "请问怎么开始？")
        question = "邀请页面显示可获赠额度吗？"
        self.connection.execute("""
            INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,
                source,delivery_state,event_id,reply_to_id,metadata_json)
            VALUES(?,?,?,?,'assistant',?,'assistant_generated','succeeded',?,?,?)
        """, (*self.scope.values(), question, "review-question", event.event_id,
              json.dumps({"buyer_id": self.scope["buyer_id"]})))
        self.connection.commit()
        self.assertTrue(self.service.set_pending_question(
            **self.scope, event_id=event.event_id, generation=event.generation,
            question=question, question_event_id="review-question",
        ))

    def test_generic_quota_is_not_assumed_to_be_actual_balance(self):
        content = "我有500额度"
        self.inbound("review-generic", content)
        self.assertEqual(self.apply("review-generic", content,
                                    self.proposal("review-generic", content, kind="actual_balance")), 0)
        self.assertNotIn("actual_balance", self.facts(),
                         "Unqualified quota must not silently mean credited balance")

    def test_contextual_amount_can_be_grounded_in_the_delivered_question(self):
        self.ask_invite_reward()
        content = "刚刚那个页面写着500啦"
        self.inbound("review-contextual", content)
        proposed = self.proposal("review-contextual", content)
        proposed["question_event_id"] = "review-question"
        self.assertEqual(self.apply("review-contextual", content, proposed), 1)
        self.assertEqual(self.facts()["invite_reward"]["value"]["amount"], 500)
        self.assertNotIn("actual_balance", self.facts())

    def test_wrong_prior_question_reference_is_not_used_for_contextual_amount(self):
        self.ask_invite_reward()
        content = "刚刚那个页面写着500啦"
        self.inbound("review-wrong-reference", content)
        proposed = self.proposal("review-wrong-reference", content)
        proposed["question_event_id"] = "someone-elses-question"
        self.assertEqual(self.apply("review-wrong-reference", content, proposed), 0)

    def test_explicit_balance_does_not_fill_pending_invite_reward(self):
        self.ask_invite_reward()
        content = "实际余额是500"
        self.inbound("review-explicit-balance", content)
        proposed = self.proposal("review-explicit-balance", content)
        proposed["question_event_id"] = "review-question"
        self.assertEqual(self.apply("review-explicit-balance", content, proposed), 0)

    def test_location_detour_preserves_the_unanswered_typed_question(self):
        self.ask_invite_reward()
        detour = self.inbound("review-location-detour", "在哪个页面看？")
        self.assertTrue(self.service.set_pending_question(
            **self.scope, event_id=detour.event_id, generation=detour.generation,
            question="在桌面端头像菜单进入邀请页面查看。", question_event_id="review-location-answer",
        ))
        content = "有的"
        self.inbound("review-after-location", content)
        proposed = {"fact_kind": "invite_reward", "source_event_id": "review-after-location",
                    "question_event_id": "review-question", "quote": content, "value": {"status": "has"}}
        self.assertEqual(self.apply("review-after-location", content, proposed), 1)
        self.assertEqual(self.facts()["invite_reward"]["value"]["status"], "has")

    def test_previous_statement_does_not_change_the_final_question_dimension(self):
        event = self.inbound("review-final-question", "邀请页面有500额度")
        self.service.set_pending_question(
            **self.scope, event_id=event.event_id, generation=event.generation,
            question="已记下邀请页面的500额度，实际余额现在是多少？", question_event_id="review-final-question-out",
        )
        session = self.service.get_session(**self.scope)
        self.assertEqual(session["pending_question_fact_kind"], "actual_balance")

    def test_period_between_balance_location_and_numeric_question_keeps_referent(self):
        event = self.inbound('review-period-question', '在哪里看？')
        reply = '桌面端点头像→设置→使用和计费，那里看点数余额。现在显示多少？'
        self.service.set_pending_question(**self.scope, event_id=event.event_id, generation=event.generation,
                                          question=reply, question_event_id='review-period-out')
        self.assertEqual(self.service.get_session(**self.scope)['pending_question_fact_kind'], 'actual_balance')

    def test_semantic_information_request_requires_delivery_and_exact_reply_quote(self):
        event = self.inbound('review-request', '我已经操作完了')
        reply = '请查看实际点数余额，把显示的数值告诉我。'
        metadata = json.dumps({'next_request': {'fact_kind': 'actual_balance', 'quote': reply}})
        cursor = self.connection.execute(
            "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,source,"
            "delivery_state,event_id,reply_to_id,metadata_json) "
            "VALUES(?,?,?,?,'assistant',?,'assistant_generated','ambiguous',?,?,?)",
            (*self.scope.values(), reply, 'review-request-out', event.event_id, metadata),
        )
        self.connection.commit()
        arguments = {**self.scope, 'event_id': event.event_id, 'generation': event.generation,
                     'question': reply, 'question_event_id': 'review-request-out'}
        self.service.set_pending_question(**arguments)
        self.assertEqual(self.service.get_session(**self.scope)['pending_question_fact_kind'], '')
        self.connection.execute("UPDATE ai_conversations SET delivery_state='succeeded' WHERE id=?", (cursor.lastrowid,))
        self.connection.commit()
        self.service.set_pending_question(**arguments)
        self.assertEqual(self.service.get_session(**self.scope)['pending_question_fact_kind'], 'actual_balance')

    def test_next_request_not_present_in_sent_answer_is_ignored(self):
        event = self.inbound('review-unasked', '我已经操作完了')
        reply = '操作说明已发在聊天中。'
        self.connection.execute(
            "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,source,"
            "delivery_state,event_id,reply_to_id,metadata_json) "
            "VALUES(?,?,?,?,'assistant',?,'assistant_generated','succeeded',?,?,?)",
            (*self.scope.values(), reply, 'review-unasked-out', event.event_id,
             json.dumps({'next_request': {'fact_kind': 'actual_balance', 'quote': '请告诉我实际余额'}})),
        )
        self.connection.commit()
        self.service.set_pending_question(**self.scope, event_id=event.event_id, generation=event.generation,
                                          question=reply, question_event_id='review-unasked-out')
        self.assertEqual(self.service.get_session(**self.scope)['pending_question_fact_kind'], '')

    def test_first_quality_turn_recovers_a_recent_delivered_same_buyer_question(self):
        self.connection.execute(
            "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,event_id) "
            "VALUES(?,?,?,?,'assistant','邀请页面显示有赠送额度吗？','assistant_generated','succeeded','before-quality-question')",
            tuple(self.scope.values()),
        )
        self.connection.commit()
        event = self.inbound('first-quality-answer', '有')
        accepted = self.apply(event.event_id, '有', {
            'fact_kind': 'invite_reward', 'source_event_id': event.event_id,
            'quote': '有', 'value': {'status': 'has'},
        })
        self.assertEqual(accepted, 1)
        self.assertEqual(self.facts()['invite_reward']['value']['status'], 'has')

    def test_first_quality_turn_does_not_recover_an_unconfirmed_send(self):
        self.connection.execute(
            "INSERT INTO ai_conversations(cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,event_id) "
            "VALUES(?,?,?,?,'assistant','邀请页面显示有赠送额度吗？','assistant_generated','ambiguous','unconfirmed-question')",
            tuple(self.scope.values()),
        )
        self.connection.commit()
        self.inbound('first-ambiguous-answer', '有')
        self.assertEqual(self.service.get_session(**self.scope)['pending_question_fact_kind'], '')

    def test_switch_permission_question_does_not_erase_current_account_facts(self):
        content = "邀请页面显示送500额度"
        self.inbound("review-reward", content)
        self.assertEqual(self.apply("review-reward", content, self.proposal("review-reward", content)), 1)
        before = self.facts()
        self.assertIn("invite_reward", before)
        self.inbound("review-switch-question", "能换个账号吗？")
        self.assertEqual(self.facts(), before,
                         "Asking whether switching is permitted is not an actual subject change")

    def test_negated_amount_is_not_a_positive_reward_fact(self):
        content = "邀请页面没有500额度"
        self.inbound("review-negative", content)
        self.assertEqual(self.apply("review-negative", content, self.proposal("review-negative", content)), 0)
        reward = self.facts().get("invite_reward", {}).get("value", {})
        self.assertNotEqual(reward.get("status"), "has")

    def test_late_model_result_cannot_override_a_newer_correction(self):
        older = "邀请页面显示送500额度"
        newer = "刚才看错了，邀请页面显示送800额度"
        self.inbound("review-old", older)
        self.inbound("review-new", newer)
        self.assertEqual(self.apply("review-new", newer, self.proposal("review-new", newer, amount=800)), 1)
        self.assertEqual(self.apply("review-old", older, self.proposal("review-old", older)), 0,
                         "A cancelled model thread must not commit its older interpretation")

    def test_stale_subject_result_cannot_repopulate_the_new_account(self):
        content = "邀请页面显示送500额度"
        self.inbound("review-first-account", content)
        self.inbound("review-second-account", "我换了个账号，这个还没看")
        self.assertEqual(self.apply("review-first-account", content,
                                    self.proposal("review-first-account", content)), 0)
        self.assertNotIn("invite_reward", self.facts())

    def test_nonfinite_model_amount_is_rejected_without_exception(self):
        content = "邀请页面显示送500额度"
        self.inbound("review-nan", content)
        for amount in (float("nan"), float("inf")):
            with self.subTest(amount=repr(amount)):
                self.assertEqual(self.apply("review-nan", content,
                                            self.proposal("review-nan", content, amount=amount)), 0)

    def test_unknown_observation_is_not_rendered_as_confirmed_quota(self):
        prompt = self.service.prompt_block({"invite_reward": {
            "value": {"status": "observed"}, "source": "buyer_statement", "observed_at": 1,
        }})
        self.assertNotIn("邀请页面赠送额度：有", prompt)

    def test_unowned_product_is_not_recorded_in_this_account(self):
        try:
            self.inbound("review-foreign-item", "邀请页面显示500", item_id="review-item-b")
        except ValueError:
            pass
        count = self.connection.execute(
            "SELECT COUNT(*) FROM ai_conversations WHERE event_id='review-foreign-item'",
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_source_event_from_another_buyer_cannot_be_used(self):
        content = "邀请页面显示送500额度"
        self.inbound("review-other-buyer", content, buyer_id="review-buyer-b")
        self.assertEqual(self.apply("review-other-buyer", content,
                                    self.proposal("review-other-buyer", content)), 0)
        self.assertEqual(self.facts(), {})

    def test_generation_in_untrusted_metadata_cannot_replace_the_counter(self):
        event = self.inbound("review-metadata", "请问怎么操作", metadata={"generation": 99999})
        repeated = self.inbound("review-metadata", "请问怎么操作")
        self.assertEqual(repeated.generation, event.generation)

    def test_colloquial_process_completion_is_saved_without_requiring_the_word_process(self):
        content = "我按你说的都搞定啦，还是没到账"
        self.inbound("review-completed", content)
        update = {"fact_kind": "process_completed", "source_event_id": "review-completed",
                  "quote": "我按你说的都搞定啦", "value": {"completed": True}}
        self.assertEqual(self.apply("review-completed", content, update), 1)
        session = self.service.get_session(**self.scope)
        self.assertEqual(session["diagnosis_evidence"]["process_completed_event_id"], "review-completed")

    def test_image_observation_keeps_page_balance_and_limitations(self):
        content = "这个余额页面"
        self.inbound("review-image", content, image_refs=["https://example.invalid/synthetic.png"])
        update = {"fact_kind": "image_observed", "source_event_id": "review-image", "quote": "[图片]",
                  "value": {"image_count": 1, "observations": [{
                      "image_index": 0, "page": "usage_billing", "visible": "点数余额显示0",
                      "facts": {"actual_balance": {"status": "none", "amount": 0}},
                      "limitations": "本图不包含邀请页面，不能判断邀请奖励资格",
                  }]}}
        self.assertEqual(self.apply("review-image", content, update, source_image_count=1), 1)
        session = self.service.get_session(**self.scope)
        observations = session["diagnosis_evidence"].get("observations", [])
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0]["page"], "usage_billing")
        self.assertIn("邀请页面", observations[0]["limitations"])
        self.assertEqual(self.facts()["actual_balance"]["value"]["amount"], 0)
        self.assertNotIn("invite_reward", self.facts())

    def test_image_count_alone_is_not_a_completed_visual_diagnosis(self):
        content = "[图片]"
        self.inbound("review-count-only", content, image_refs=["https://example.invalid/synthetic.png"])
        update = {"fact_kind": "image_observed", "source_event_id": "review-count-only", "quote": "[图片]",
                  "value": {"image_count": 1}}
        self.apply("review-count-only", content, update, source_image_count=1)
        self.assertNotEqual(self.service.get_session(**self.scope)["diagnosis_stage"], "evidence_observed")

    def test_issue_still_persists_does_not_discard_already_observed_evidence_stage(self):
        event = self.inbound("review-stage", "流程完成了")
        self.service.advance_diagnosis(**self.scope, stage="evidence_observed",
                                       evidence={"process_completed_event_id": event.event_id},
                                       event_id=event.event_id, generation=event.generation)
        content = "还是没到账"
        self.inbound("review-stage-followup", content)
        update = {"fact_kind": "issue_persists", "source_event_id": "review-stage-followup",
                  "quote": content, "value": {"confirmed": True}}
        self.assertEqual(self.apply("review-stage-followup", content, update), 1)
        self.assertNotIn(self.service.get_session(**self.scope)["diagnosis_stage"],
                         {"await_process_completed", "await_screenshot"})


if __name__ == "__main__":
    unittest.main()
