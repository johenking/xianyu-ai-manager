"""Synthetic full feedback/retrieval/publication cycles through the real dispatcher.

Manual review records here are test fixtures, not real merchant evaluations.
Only transport and model responses are controlled; storage, eligibility,
versions, published FAQ matching and rollback use application code.
"""

import os
from pathlib import Path
import tempfile
import unittest

os.environ['DB_PATH'] = ':memory:'

from db_manager import DBManager
from ops.replay_conversation_quality import (
    IntegrationController, _execute_integration_turn, _integration_runtime,
    _new_integration_live, _seed_integration_account, _seed_integration_scenarios,
)
from services.ai_reply_feedback import AIReplyFeedbackService


class FeedbackLearningJourneyReview(unittest.IsolatedAsyncioTestCase):
    async def run_learning_cycle(self, label, question, changed_wording, correction):
        controller = IntegrationController(real_model=False)
        with tempfile.TemporaryDirectory(prefix='learning-cycle-review-') as directory:
            db = DBManager(str(Path(directory) / 'isolated.db'))
            try:
                cookie, item = 'learning-review-shop', 'learning-review-product'
                scenario_id = 'learning-review-' + label
                wrong = '这项商品说明我还没有答准确。'
                turns = [
                    {'message': question, 'reply': wrong, 'source': 'ai', 'item_id': item},
                    {'message': changed_wording, 'reply': wrong, 'source': 'ai', 'item_id': item},
                ]
                _seed_integration_account(db, cookie)
                _seed_integration_scenarios(db, cookie, [{'id': scenario_id, 'turns': turns}])
                owner = db.conn.execute('SELECT user_id FROM cookies WHERE id=?', (cookie,)).fetchone()[0]
                live = _new_integration_live(controller, cookie)
                service = AIReplyFeedbackService(db)
                with _integration_runtime(db, cookie, controller):
                    first = await _execute_integration_turn(db, live, controller, 'learning', scenario_id, 1, turns[0])
                    self.assertEqual(first['reply'], wrong)
                    reply_id = db.conn.execute(
                        "SELECT id FROM ai_conversations WHERE cookie_id=? AND role='assistant' "
                        "AND delivery_state='succeeded' ORDER BY id DESC LIMIT 1", (cookie,),
                    ).fetchone()[0]
                    feedback = service.submit_feedback(owner, reply_id, 'incorrect', correction_text=correction)
                    candidate_id = feedback['candidate']['id']
                    self.assertEqual(db.get_published_ai_faq_entries(cookie), [])
                    service.create_faq_draft(owner, candidate_id, question=question,
                                             phrasings=[changed_wording], answers={'presale': correction})
                    # The unpublished candidate must not fix a runtime answer
                    # before explicit approval/publication.
                    before_publish = await _execute_integration_turn(
                        db, live, controller, 'learning', scenario_id, 2, turns[1],
                    )
                    self.assertEqual(before_publish['reply'], wrong)
                    evaluation = service.record_evaluation(
                        owner, candidate_id, suite_name='synthetic-manual-review-fixture',
                        dataset_version='program-contract-only',
                        cases=[{'case_id': label, 'passed': True,
                                'note': '合成协议夹具评分，不是真实商家审核或模型质量证据'}],
                    )
                    candidate = service.get_candidate(owner, candidate_id)
                    service.review_candidate(owner, candidate_id, decision='approve',
                                             evaluation_id=evaluation['id'],
                                             confirm_conflicts=bool(candidate['review_confirmation_required']),
                                             conflict_review_hash=candidate['conflict_review_hash'])
                    publication = service.publish_candidate(owner, candidate_id)
                    # Simulate the documented cache TTL elapsing; do not bypass
                    # the real FAQ storage/matcher by returning the correction.
                    live._faq_published_cache['expires_at'] = 0
                    after_publish = await _execute_integration_turn(
                        db, live, controller, 'learning', scenario_id, 3, turns[1],
                    )
                    self.assertEqual(after_publish['reply'], correction)
                    self.assertEqual(after_publish['route'], 'faq')
                    self.assertEqual(after_publish['call_counts'].get('provider', 0), 0)
                    hit_count = db.conn.execute('SELECT hit_count FROM ai_faq_entries WHERE id=?',
                                                (publication['faq_entry_id'],)).fetchone()[0]
                    self.assertGreater(hit_count, 0)
                    service.rollback_version(owner, publication['version']['id'])
                    self.assertEqual(db.conn.execute('SELECT hit_count FROM ai_faq_entries WHERE id=?',
                                                      (publication['faq_entry_id'],)).fetchone()[0], hit_count)
                    live._faq_published_cache['expires_at'] = 0
                    after_rollback = await _execute_integration_turn(
                        db, live, controller, 'learning', scenario_id, 4, turns[1],
                    )
                    self.assertEqual(after_rollback['reply'], wrong)
                    self.assertEqual(db.get_published_ai_faq_entries(cookie), [])
            finally:
                db.close()

    async def test_version_eligibility_feedback_changes_the_next_matching_answer(self):
        await self.run_learning_cycle('eligibility', '团队版能用吗', '团队版本支持不支持',
                                      '团队版不支持；自己付费且不是免费版或团队版才适用。')

    async def test_validity_feedback_changes_the_next_matching_answer(self):
        await self.run_learning_cycle('validity', '有效期多久', '这份产品什么时候过期',
                                      '按本测试商品已确认说明，所提供内容没有到期日。')

    async def test_repeat_purchase_feedback_changes_the_next_matching_answer(self):
        await self.run_learning_cycle('stacking', '重复购买会覆盖原来的内容吗', '再次购买是否清掉旧内容',
                                      '按本测试商品已确认说明，可以累加，不会清空已有内容。')
