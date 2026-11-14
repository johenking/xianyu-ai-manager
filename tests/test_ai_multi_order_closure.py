import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import ai_reply_engine as ai_module
from ai_reply_engine import AIReplyEngine
from db_manager import DBManager
from XianyuAutoAsync import XianyuLive


class AIMultiOrderClosureTests(unittest.TestCase):
    def _turn(self, message, shadow=False):
        captured = {}

        def model(**kwargs):
            captured.update(kwargs)
            return {'reply': '已查到订单状态。', 'regenerated': False}

        with ExitStack() as stack:
            for method, value in [('order_aware_enabled', True), ('order_closure_enabled', True),
                                  ('is_ai_enabled', True)]:
                stack.enter_context(patch.object(self.engine, method, return_value=value))
            stack.enter_context(patch.object(self.engine, 'generate_rule_checked_reply', side_effect=model))
            reply = self.engine.generate_reply(
                message, {'title': '商品', 'price': 1, 'desc': '商品说明'},
                'chat-1', 'account-1', 'buyer-1', 'item-1', skip_wait=True, shadow=shadow,
            )
        return reply, captured

    def setUp(self):
        handle, self.path = tempfile.mkstemp(suffix='.db')
        os.close(handle)
        self.db = DBManager(self.path)
        admin = self.db.get_user_by_username('admin')
        self.db.save_cookie('account-1', 'unb=account-1; cookie2=fixture', admin['id'])
        self.previous = ai_module.db_manager
        ai_module.db_manager = self.db
        self.engine = AIReplyEngine()

    def tearDown(self):
        ai_module.db_manager = self.previous
        self.db.conn.close()
        os.unlink(self.path)

    def _orders(self):
        with self.db.lock:
            for order_id in ('1111111111111234', '2222222222225678'):
                self.db.conn.execute(
                    "INSERT INTO orders (order_id, cookie_id, item_id, buyer_id, chat_id, order_status) "
                    "VALUES (?, 'account-1', 'item-1', 'buyer-1', 'chat-1', 'pending_ship')",
                    (order_id,),
                )
            self.db.conn.commit()

    def test_order_reference_accepts_unique_tail_and_rejects_collision(self):
        candidates = ['1111111111111234', '2222222222225678']
        self.assertEqual(
            self.engine._resolve_order_reference('尾号1234', candidates),
            candidates[0],
        )
        self.assertEqual(
            self.engine._resolve_order_reference('第2个', candidates),
            candidates[1],
        )
        self.assertIsNone(
            self.engine._resolve_order_reference('尾号1111', ['1111111111111111', '2222111111111111'])
        )

    def test_recent_confirmed_order_is_reused_until_buyer_switches(self):
        self._orders()
        self.engine.save_conversation(
            'chat-1', 'account-1', 'buyer-1', 'item-1', 'buyer', '第1个',
            order_id='1111111111111234', order_scope='exact', source='buyer',
            delivery_state='received',
        )
        candidates = ['1111111111111234', '2222222222225678']
        self.assertEqual(
            self.engine._recover_recent_confirmed_order(
                'chat-1', 'account-1', 'item-1', 'buyer-1', candidates, '发货了吗',
            ),
            '1111111111111234',
        )
        self.assertIsNone(
            self.engine._recover_recent_confirmed_order(
                'chat-1', 'account-1', 'item-1', 'buyer-1', candidates, '另一个订单发货了吗',
            )
        )

    def test_order_query_with_unconfirmed_snapshot_hands_off_after_refresh_failure(self):
        self._orders()
        with self.db.lock:
            self.db.conn.execute(
                "UPDATE orders SET status_synced_at = '2000-01-01 00:00:00' "
                "WHERE order_id = '1111111111111234'"
            )
            self.db.conn.commit()
        self.engine.save_conversation(
            'chat-1', 'account-1', 'buyer-1', 'item-1', 'buyer', '第1个',
            order_id='1111111111111234', order_scope='exact', source='buyer',
            delivery_state='received',
        )
        with (
            patch.object(self.engine, 'order_aware_enabled', return_value=True),
            patch.object(self.engine, 'order_closure_enabled', return_value=True),
            patch.object(self.engine, 'is_ai_enabled', return_value=True),
            patch.object(self.engine, '_refresh_order_status', return_value=False) as refresh,
        ):
            reply = self.engine.generate_reply(
                '发货了吗', {'title': 'item', 'price': 1, 'desc': 'desc'},
                'chat-1', 'account-1', 'buyer-1', 'item-1', skip_wait=True,
            )
        self.assertIn('核实', reply)
        refresh.assert_called_once_with('1111111111111234', 'account-1', 'item-1', 'buyer-1')

    def test_order_tools_are_scoped_and_structured(self):
        self._orders()
        found = self.engine.search_orders(
            'chat-1', 'account-1', 'item-1', 'buyer-1', query='尾号1234',
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['order_tail'], '1234')
        status = self.engine.get_order_status(
            '1111111111111234', 'account-1', 'item-1', 'buyer-1', refresh=False,
        )
        self.assertEqual(status['status'], 'pending_ship')
        self.assertEqual(
            self.engine.handoff_to_human('status_refresh_failed', '1111111111111234')['action'],
            'handoff_to_human',
        )

    def test_displayed_sequence_matches_selected_order(self):
        self._orders()
        self.db.conn.execute("UPDATE orders SET ordered_at_utc=100 WHERE order_id='1111111111111234'")
        self.db.conn.execute("UPDATE orders SET ordered_at_utc=200 WHERE order_id='2222222222225678'")
        self.db.conn.execute("UPDATE orders SET status_synced_at=CURRENT_TIMESTAMP")
        self.db.conn.commit()
        reply, _ = self._turn('发货了吗')
        import re
        displayed = re.search(r'1\. 尾号(\d+)', reply).group(1)
        self._turn('第1个')
        chosen = self.db.conn.execute(
            "SELECT order_id FROM ai_conversations WHERE role='user' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        self.assertTrue(chosen.endswith(displayed), (chosen, displayed))

    def test_reset_survives_next_followup(self):
        self._orders()
        self.db.conn.execute("UPDATE orders SET status_synced_at=CURRENT_TIMESTAMP")
        self.db.conn.commit()
        self._turn('尾号1234')
        self._turn('另一个订单')
        reply, captured = self._turn('发货了吗')
        self.assertIn('多个订单', reply)
        self.assertEqual(captured, {})

    def test_shadow_does_not_refresh_production_snapshot(self):
        self._orders()
        self.db.conn.execute("DELETE FROM orders WHERE order_id='2222222222225678'")
        self.db.conn.execute("UPDATE orders SET status_synced_at='2000-01-01 00:00:00'")
        self.db.conn.commit()
        before = self.db.conn.total_changes
        with patch.object(self.engine, '_refresh_order_status', return_value=False) as refresh:
            self._turn('发货了吗', shadow=True)
        refresh.assert_not_called()
        self.assertEqual(before, self.db.conn.total_changes)

    def test_explicit_off_overrides_canary_accounts(self):
        with patch.dict(os.environ, {'AI_REPLY_ORDER_CLOSURE': 'off',
                                     'AI_REPLY_ORDER_CLOSURE_ACCOUNTS': 'account-1'}):
            self.assertFalse(self.engine.order_closure_enabled('account-1'))

    def test_quota_fact_understands_short_confirmation_and_amount(self):
        facts = self.engine._extract_buyer_facts([
            {'role': 'assistant', 'content': '你有没有额度？'},
            {'role': 'buyer', 'content': '有，我有500额度'},
        ], '这个怎么用')
        self.assertEqual(facts['quota_status'], 'has')
        self.assertEqual(facts['quota_amount'], '500')

    def test_quota_fact_understands_short_negative_confirmation(self):
        facts = self.engine._extract_buyer_facts([
            {'role': 'assistant', 'content': '你有没有额度？'},
            {'role': 'buyer', 'content': '没有'},
        ], '怎么办')
        self.assertEqual(facts['quota_status'], 'none')

    def test_canonical_quota_keyword_replies_are_precise(self):
        location = XianyuLive._canonical_support_keyword_reply('额度在哪里看')
        eligibility = XianyuLive._canonical_support_keyword_reply('团队版可以用吗')
        self.assertIn('左下角点头像', location)
        self.assertIn('使用和计费', location)
        self.assertEqual(eligibility, '只要不是团队版、企业版或免费版，付费个人订阅即可。')

    def test_buyer_facts_persist_in_support_context(self):
        facts = {'quota_status': 'has', 'quota_amount': '500', 'source': 'buyer_statement'}
        self.engine._persist_buyer_facts('chat-1', 'account-1', 'item-1', 'buyer-1', 'availability', facts)
        self.assertEqual(
            self.engine._load_persisted_buyer_facts('chat-1', 'account-1', 'item-1', 'buyer-1'),
            facts,
        )


if __name__ == '__main__':
    unittest.main()
