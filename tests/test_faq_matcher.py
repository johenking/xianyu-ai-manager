"""faq_matcher 纯函数边界测试（任务书 7 任务 3）：精确 / 相似 / 短消息 / 阈值边界 / 阶段选答 / 无答案降 hint / 归一化。

让步顺序「不误答（宁可不直答）」全部落在这里：任何一条放宽都必须让某个用例变红。
"""

import unittest

import faq_matcher
from faq_matcher import (
    DIRECT_THRESHOLD,
    HINT_THRESHOLD,
    bigram_dice,
    decide,
    match_faq,
    normalize_text,
    select_answer,
)

USAGE_ENTRY = {
    'id': 11,
    'question': '这个怎么用',
    'phrasings': ['这个怎么用啊', '请问这个怎么用', '怎么使用'],
    'intent': 'tech',
    'answers': {
        'presale': '拍下后系统自动发货，按聊天记录里的步骤操作即可',
        'shipped_in_use': '打开发货消息里的链接，按提示激活就能用',
        '*': '按聊天记录里的步骤操作就可以了',
    },
    'status': 'published',
}
SHIPPING_ENTRY = {
    'id': 12,
    'question': '什么时候发货',
    'phrasings': ['发货了吗', '多久发货'],
    'intent': 'shipping',
    'answers': {'paid_pending_ship': '已收到付款，系统会自动发货，稍等片刻'},
    'status': 'published',
}
ENTRIES = [USAGE_ENTRY, SHIPPING_ENTRY]


class NormalizeTests(unittest.TestCase):
    def test_normalization_strips_space_punctuation_and_case(self):
        self.assertEqual(normalize_text(' 这个 怎么用？！ '), '这个怎么用')
        self.assertEqual(normalize_text('How To USE, pls.'), 'howtousepls')
        self.assertEqual(normalize_text(None), '')
        self.assertEqual(normalize_text('。。。'), '')

    def test_exact_match_ignores_punctuation_and_whitespace(self):
        match = match_faq('请问 这个怎么用？？', ENTRIES)
        self.assertIsNotNone(match)
        self.assertEqual(match.mode, 'exact')
        self.assertEqual(match.score, 1.0)
        self.assertEqual(match.entry['id'], 11)


class SimilarityTests(unittest.TestCase):
    def test_bigram_dice_basics(self):
        self.assertEqual(bigram_dice('这个怎么用', '这个怎么用'), 1.0)
        self.assertEqual(bigram_dice('', '这个怎么用'), 0.0)
        self.assertEqual(bigram_dice('发货了吗', '这个怎么用'), 0.0)
        self.assertAlmostEqual(bigram_dice('这个怎么用', '这个怎么用啊'), 2 * 4 / (4 + 5))

    def test_similar_phrasing_matches_via_dice(self):
        match = match_faq('老板这个怎么用啊', ENTRIES)  # 与 phrasing「这个怎么用啊」高度相似但非精确
        self.assertIsNotNone(match)
        self.assertEqual(match.mode, 'similar')
        self.assertEqual(match.entry['id'], 11)
        self.assertGreaterEqual(match.score, DIRECT_THRESHOLD)

    def test_dissimilar_message_does_not_match(self):
        self.assertIsNone(match_faq('可以便宜一点吗', ENTRIES))
        self.assertIsNone(match_faq('今天天气不错', ENTRIES))

    def test_threshold_boundaries_direct_hint_none(self):
        entry = {'id': 1, 'question': 'abcdefghij', 'phrasings': [], 'answers': {'*': 'X'}}
        # 与 abcdefghij（9 个二元组）的 Dice：
        #   abcdefghix → 8 个重合 → 16/18 = 0.889 ≥ 0.75 直答
        #   abcdefghxy → 7 个重合 → 14/18 = 0.778 ≥ 0.75 直答（边界内）
        #   abcdefgxyz → 6 个重合 → 12/18 = 0.667 → 只 hint
        #   abcdexyzuv → 4 个重合 →  8/18 = 0.444 < 0.5 → 无
        self.assertEqual(decide('abcdefghix', [entry], None).reason, 'direct')
        self.assertEqual(decide('abcdefghxy', [entry], None).reason, 'direct')
        hint_only = decide('abcdefgxyz', [entry], None)
        self.assertEqual(hint_only.reason, 'hint')
        self.assertIsNone(hint_only.reply)
        self.assertIsNotNone(hint_only.hint)
        self.assertTrue(HINT_THRESHOLD <= hint_only.hint['score'] < DIRECT_THRESHOLD)
        self.assertEqual(decide('abcdexyzuv', [entry], None).reason, 'no_match')

    def test_lowering_threshold_is_the_only_way_to_answer_dissimilar_text(self):
        """「不相似不得直答」：默认阈值下不直答；把阈值改到 0.1 才会直答（反向验证钉子）。"""
        decision = decide('这个东西怎么弄', [USAGE_ENTRY], 'presale')
        self.assertNotEqual(decision.reason, 'direct')
        self.assertIsNone(decision.reply)
        loosened = decide('这个东西怎么弄', [USAGE_ENTRY], 'presale', direct_threshold=0.1, hint_threshold=0.1)
        self.assertEqual(loosened.reason, 'direct')


class ShortMessageTests(unittest.TestCase):
    def test_short_message_only_exact_match(self):
        entries = [{'id': 5, 'question': '在吗', 'phrasings': ['在么'], 'answers': {'*': '在的，请说'}}]
        self.assertEqual(match_faq('在吗？', entries).mode, 'exact')
        self.assertEqual(match_faq('在么', entries).mode, 'exact')
        # 「在不」与「在吗」二元组 Dice = 0，但即使相似也不许：短消息必须精确
        self.assertIsNone(match_faq('在不', entries))
        # 2 字消息对长问法不做相似度匹配
        self.assertIsNone(match_faq('怎用', ENTRIES))


class StageSelectionTests(unittest.TestCase):
    def test_stage_specific_answer_then_fallback(self):
        self.assertEqual(select_answer(USAGE_ENTRY, 'shipped_in_use'), ('打开发货消息里的链接，按提示激活就能用', 'shipped_in_use'))
        self.assertEqual(select_answer(USAGE_ENTRY, 'presale'), ('拍下后系统自动发货，按聊天记录里的步骤操作即可', 'presale'))
        self.assertEqual(select_answer(USAGE_ENTRY, 'completed'), ('按聊天记录里的步骤操作就可以了', '*'))
        self.assertEqual(select_answer(USAGE_ENTRY, None), ('按聊天记录里的步骤操作就可以了', '*'))

    def test_decide_uses_stage_to_pick_answer_version(self):
        shipped = decide('这个怎么用', ENTRIES, 'shipped_in_use')
        presale = decide('这个怎么用', ENTRIES, 'presale')
        self.assertEqual(shipped.reason, 'direct')
        self.assertEqual(shipped.reply, '打开发货消息里的链接，按提示激活就能用')
        self.assertEqual(presale.reply, '拍下后系统自动发货，按聊天记录里的步骤操作即可')
        self.assertEqual(shipped.hint['intent'], 'tech')
        self.assertEqual(shipped.hint['entry_id'], 11)

    def test_no_answer_for_stage_and_no_fallback_means_no_direct_reply(self):
        # SHIPPING_ENTRY 只有 paid_pending_ship 答案、没有 '*'：其它阶段精确匹配也不能直答，也不给 hint
        decision = decide('什么时候发货', ENTRIES, 'shipped_in_use')
        self.assertEqual(decision.reason, 'no_answer_for_stage')
        self.assertIsNone(decision.reply)
        self.assertIsNone(decision.hint)
        self.assertEqual(decision.match.entry['id'], 12)
        matched = decide('什么时候发货', ENTRIES, 'paid_pending_ship')
        self.assertEqual(matched.reply, '已收到付款，系统会自动发货，稍等片刻')

    def test_empty_entries_and_empty_message(self):
        self.assertEqual(decide('这个怎么用', [], 'presale').reason, 'no_match')
        self.assertIsNone(match_faq('', ENTRIES))
        self.assertIsNone(match_faq('！！！', ENTRIES))
        self.assertEqual(faq_matcher.SHORT_MESSAGE_MAX_CHARS, 2)


if __name__ == '__main__':
    unittest.main()
