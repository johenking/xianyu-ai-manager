"""Independent reply-boundary checks; keep all application databases in memory."""

import os
import unittest
from unittest.mock import patch

os.environ["DB_PATH"] = ":memory:"

from ai_reply_engine import AIReplyEngine
from test_ai_stage_playbook import StagePlaybookTestBase


class StructuredReplyBoundaryReview(unittest.TestCase):
    def test_truncated_internal_envelope_is_not_customer_text(self):
        raw = '{"reply":"请查看余额", "updates":[{"fact_kind":"actual_balance"'
        try:
            reply, updates = AIReplyEngine._decode_quality_output(raw)
        except ValueError:
            return
        self.assertNotEqual(reply, raw)
        self.assertNotIn('"updates"', reply)
        self.assertEqual(updates, [])

    def test_internal_object_without_reply_is_not_customer_text(self):
        raw = '{"updates":[{"fact_kind":"invite_reward"}]}'
        try:
            reply, updates = AIReplyEngine._decode_quality_output(raw)
        except ValueError:
            return
        self.assertNotEqual(reply, raw)
        self.assertNotIn('"fact_kind"', reply)
        self.assertEqual(updates, [])

    def test_wrong_updates_type_is_rejected_without_unexpected_type_error(self):
        raw = '{"reply":"请查看余额", "updates":123}'
        try:
            reply, updates = AIReplyEngine._decode_quality_output(raw)
        except ValueError:
            return
        self.assertEqual(reply, "请查看余额")
        self.assertEqual(updates, [])


class LegacyOffReplyReview(StagePlaybookTestBase):
    def test_disabled_new_quality_feature_keeps_legacy_generation_working(self):
        expected = "您好，有什么商品问题需要了解？"
        with (
            patch.dict(os.environ, {"AI_REPLY_CONVERSATION_QUALITY_MODE": "off"}),
            patch.object(self.engine, "order_aware_enabled", return_value=False),
            patch.object(self.engine, "_quota_memory_active", return_value=False),
            patch.object(self.engine, "_call_configured_model", return_value=expected) as model,
        ):
            reply = self.engine.generate_reply(
                "在吗", {"title": "合成商品", "price": "99", "desc": "合成测试商品"},
                "chat-1", "account-1", "buyer-1", "item-1", skip_wait=True,
            )
        self.assertEqual(reply, expected)
        model.assert_called_once()


if __name__ == "__main__":
    unittest.main()
