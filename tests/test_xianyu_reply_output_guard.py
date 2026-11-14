import unittest
from unittest.mock import AsyncMock

from XianyuAutoAsync import XianyuLive


class CustomerReplyOutputGuardTests(unittest.TestCase):
    def test_all_customer_reply_sources_block_gpt_family_variants(self):
        samples = (
            "AI回复：请使用GPT",
            "Chat GPT 可以帮你处理",
            "Open-AI 服务说明",
        )
        for sample in samples:
            self.assertEqual(
                XianyuLive._sanitize_customer_reply(sample),
                XianyuLive.CUSTOMER_REPLY_FALLBACK,
            )

    def test_normal_reply_is_unchanged(self):
        reply = "您好，请稍等，我帮您核对一下。"
        self.assertEqual(XianyuLive._sanitize_customer_reply(reply), reply)

    def test_empty_reply_stays_empty(self):
        self.assertEqual(XianyuLive._sanitize_customer_reply(""), "")


class CustomerReplySendBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_msg_sanitizes_before_wire_encoding(self):
        live = object.__new__(XianyuLive)
        live.myid = "seller"
        live._ws_send_guarded = AsyncMock()
        await live.send_msg(object(), "chat", "buyer", "请联系 Chat-GPT")
        payload = live._ws_send_guarded.await_args.args[1]
        encoded = payload["body"][0]["content"]["custom"]["data"]
        import base64
        import json
        sent = json.loads(base64.b64decode(encoded))
        self.assertEqual(sent["text"]["text"], XianyuLive.CUSTOMER_REPLY_FALLBACK)


if __name__ == "__main__":
    unittest.main()
