"""User's multi-turn support journey through real dispatch and real SQLite.

Model outputs are controlled protocol fixtures. Assertions check that the app
actually persists and reuses them; this is not a real-model quality score.
"""

import json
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
from services.ai_conversation_state import AIConversationStateService


class JourneyProvider(IntegrationController):
    def __init__(self):
        super().__init__(real_model=False)
        self.prompts = []

    def provider_call(self, cookie_id, settings, messages, max_tokens, temperature):
        state = self.current()
        state.calls['provider'] += 1
        state.call_sequence.append('provider')
        if '客服回复规则审计器' in str(messages[0].get('content')):
            return json.dumps({'results': [], 'conflicts': []})
        self.prompts.append((state.config['message_id'], json.dumps(messages, ensure_ascii=False)))
        updates = [{**value, 'source_event_id': state.config['message_id']}
                   for value in state.config.get('model_updates', [])]
        return json.dumps({'reply': state.config['reply'], 'updates': updates,
                           'next_request': state.config.get('model_next_request')}, ensure_ascii=False)


class CustomerJourneyReview(unittest.IsolatedAsyncioTestCase):
    async def test_fast_multi_order_conversation_preserves_reward_process_and_balance(self):
        turns = [
            {'message': '邀请页面有500额度', 'reply': '已记下邀请页面显示500。',
             'model_updates': [{'fact_kind': 'invite_reward', 'quote': '邀请页面有500额度',
                                'value': {'status': 'has', 'amount': 500}}]},
            {'message': '怎么买？', 'reply': '按商品说明下单后完成兑换流程。'},
            {'message': '我按你说的都搞定啦，怎么还没到账？',
             'reply': '请到设置的使用和计费页面查看点数余额，把显示的数值告诉我。',
             'model_next_request': {'fact_kind': 'actual_balance',
                                    'quote': '请到设置的使用和计费页面查看点数余额，把显示的数值告诉我。'},
             'model_updates': [{'fact_kind': 'process_completed', 'quote': '我按你说的都搞定啦',
                                'value': {'completed': True}}]},
            {'message': '在哪里看？', 'reply': '在桌面端头像菜单进入设置，再打开使用和计费。'},
            {'message': '0', 'reply': '余额为0不代表邀请页面没有奖励，接下来核对邀请接受状态。',
             'model_updates': [{'fact_kind': 'actual_balance', 'quote': '0',
                                'value': {'status': 'none', 'amount': 0}}]},
        ]
        scenario_id = 'review-customer-journey'
        for index, turn in enumerate(turns, 1):
            turn.update(source='ai', item_id='review-journey-item', message_id=f'review-journey-{index}')
        controller = JourneyProvider()
        with tempfile.TemporaryDirectory(prefix='customer-journey-review-') as directory:
            db = DBManager(str(Path(directory) / 'isolated.db'))
            try:
                cookie_id = 'review-journey-shop'
                _seed_integration_account(db, cookie_id)
                _seed_integration_scenarios(db, cookie_id, [{'id': scenario_id, 'turns': turns}])
                with db.lock, db.conn:
                    for order_id in ('2026091400011001', '2026091400011002'):
                        db.conn.execute(
                            "INSERT INTO orders(order_id,cookie_id,item_id,buyer_id,chat_id,order_status) "
                            "VALUES(?,?,?,?,?,'shipped')",
                            (order_id, cookie_id, 'review-journey-item', f'buyer:{scenario_id}', f'replay:{scenario_id}'),
                        )
                live = _new_integration_live(controller, cookie_id)
                with _integration_runtime(db, cookie_id, controller):
                    reports = [await _execute_integration_turn(
                        db, live, controller, 'journey', scenario_id, index, turn,
                    ) for index, turn in enumerate(turns, 1)]
                self.assertTrue(all(not report['structure_errors'] for report in reports), reports)
                self.assertTrue(all(report['call_counts'].get('provider', 0) > 0 for report in reports),
                                'Generic support questions must not stop at order selection')
                service = AIConversationStateService(db)
                scope = dict(cookie_id=cookie_id, chat_id=f'replay:{scenario_id}',
                             buyer_id=f'buyer:{scenario_id}', item_id='review-journey-item')
                facts = service.fact_snapshot(**scope)
                self.assertEqual(facts['invite_reward']['value']['amount'], 500)
                self.assertEqual(facts['actual_balance']['value']['amount'], 0)
                self.assertEqual(facts['actual_balance']['source_event_id'], 'review-journey-5')
                session = service.get_session(**scope)
                self.assertEqual(session['diagnosis_evidence']['process_completed_event_id'], 'review-journey-3')
                final_prompt = dict(controller.prompts)['review-journey-5']
                self.assertIn('邀请页面赠送额度', final_prompt)
                self.assertIn('500', final_prompt)
                self.assertIn('买家已经自述完成操作流程', final_prompt)
                self.assertNotIn('引导先拍下', final_prompt,
                                 'A generic diagnostic question must not receive the old presale stage script')
            finally:
                db.close()


if __name__ == '__main__':
    unittest.main()
