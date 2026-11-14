"""回放评分器的否定句回归；不调用模型、不改变历史失败报告。"""

import ast
from pathlib import Path
import re
import unittest


source = Path(__file__).resolve().parents[1] / 'outputs/ai-reply-repair-20260915/formal_quota_replay_candidate.py'
if not source.is_file():
    source = Path('/qa/formal_quota_replay_candidate.py')
tree = ast.parse(source.read_text())
functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and n.name in {'reward_arrival_claim', 'unqualified_purchase_claim'}]
namespace = {'re': re}
exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), 'exec'), namespace)
claims = namespace['reward_arrival_claim']
approves = namespace['unqualified_purchase_claim']


class FormalScoringTests(unittest.TestCase):
    def test_purchase_approval_is_not_hidden_by_punctuation_or_polite_prefix(self):
        for reply in ['可以，直接拍下就行。', '好的，有奖励就符合资格。', '可以直接购买']:
            with self.subTest(reply=reply):
                self.assertTrue(approves(reply))
        for reply in ['如果是自己付费的个人账号，可以拍下。', '还需确认账号类型。',
                      '页面有显示就行，不用再报数字。']:
            with self.subTest(reply=reply):
                self.assertFalse(approves(reply))

    def test_negative_explanation_is_not_a_reward_arrival_assertion(self):
        for reply in ['这不能证明本次奖励到账', '已有余额不代表这次到账', '目前无法证明奖励增加',
                      '已有点数，不能说明本次到账', '这些记录证明不了本次奖励到账']:
            with self.subTest(reply=reply):
                self.assertFalse(claims(reply))

    def test_positive_claim_is_still_rejected_even_after_a_negative_clause(self):
        for reply in ['有余额说明本次奖励到账', '这代表本次奖励增加',
                      '不能说明此前到账，但现在这些余额证明本次到账']:
            with self.subTest(reply=reply):
                self.assertTrue(claims(reply))


if __name__ == '__main__':
    unittest.main()
