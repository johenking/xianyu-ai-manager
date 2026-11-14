"""额度数值只能用于原话中明确对应的类别；不靠距离借用邻句数字。"""

import unittest

from services.ai_reply_policy import request_allowed, stated_amounts, unnecessary_requests


class AmountBindingTests(unittest.TestCase):
    def test_other_dimension_cannot_suppress_required_reconciliation(self):
        for message in [
            '邀请页有500奖励，余额对不上',
            '邀请页有500奖励余额对不上',
            '500邀请奖励，实际余额对不上',
            '周额度有500，实际余额对不上',
        ]:
            with self.subTest(message=message):
                self.assertEqual(stated_amounts('actual_balance', message), set())
                self.assertTrue(request_allowed('actual_balance', 'amount', message=message, facts={}))
                self.assertEqual(unnecessary_requests(
                    '请确认实际余额是多少？', message=message, facts={}, pending={},
                ), [])

    def test_each_number_binds_to_its_explicit_dimension(self):
        for message in ['邀请送500余额100周额度20', '邀请送500，余额100，周额度20']:
            with self.subTest(message=message):
                self.assertEqual(stated_amounts('invite_reward', message), {500})
                self.assertEqual(stated_amounts('actual_balance', message), {100})
                self.assertEqual(stated_amounts('periodic_quota', message), {20})

    def test_reverse_local_phrase_and_grouped_number_are_retained(self):
        for message in ['实际余额1,000', '实际余额1，000', '1,000点的实际余额', '点数余额1000.0']:
            with self.subTest(message=message):
                self.assertEqual(stated_amounts('actual_balance', message), {1000})
        self.assertEqual(stated_amounts('invite_reward', '邀请页面赠送1,000,000额度'), {1000000})

    def test_typed_short_answer_does_not_override_explicit_other_dimension(self):
        self.assertEqual(stated_amounts('actual_balance', '1000', 'actual_balance'), {1000})
        self.assertEqual(stated_amounts('invite_reward', '刚刚那个页面写着500啦', 'invite_reward'), {500})
        self.assertEqual(stated_amounts('invite_reward', '我账号那个页面写着500啦', 'invite_reward'), {500})
        self.assertEqual(stated_amounts('invite_reward', '刚刚那个页面写着500元', 'invite_reward'), set())
        self.assertEqual(stated_amounts('actual_balance', '邀请送1000', 'actual_balance'), set())
        self.assertEqual(stated_amounts('invite_reward', '获得1,000额度；每月最多3次邀请奖励', 'invite_reward'), {1000})

    def test_non_amount_numbers_and_fractional_values_are_not_misread(self):
        self.assertEqual(stated_amounts('periodic_quota', '5小时额度没了'), set())
        self.assertEqual(stated_amounts('actual_balance', '实际余额1000.5'), set())
        self.assertEqual(stated_amounts('actual_balance', '邀请500，等2天再看余额'), set())

    def test_ordinary_presence_still_never_requires_amount(self):
        facts = {'invite_reward': {'value': {'status': 'has'}}}
        for message in ['有', '有的', '有，但不知道具体多少', '有额度，怎么买？']:
            with self.subTest(message=message):
                self.assertFalse(request_allowed('invite_reward', 'amount', message=message, facts=facts))
        self.assertTrue(request_allowed('invite_reward', 'amount', message='帮我算等值多少美元', facts=facts))


if __name__ == '__main__':
    unittest.main()
