"""固定回复账号白名单的定点回归；只使用合成账号与内存替身。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch


_TEMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DB_PATH", str(Path(_TEMP.name) / "unified-reply.sqlite3"))
os.environ.setdefault("SQL_LOG_ENABLED", "false")

import db_manager as db_module  # noqa: E402
import XianyuAutoAsync as live_module  # noqa: E402


SMALL_SHOP_HASH = "1e8a3c3f27f2ac677587ca151584e485fafbf0fa99e4bd95e1d750ec5fb744bc"
FRANCE_HASH = "239981e1aff3c75aa03e7be784648d4c5a8bfb15873005a3f54acf05e893aeb8"
REAL_SHA256 = hashlib.sha256


class _Digest:
    def __init__(self, value: str):
        self.value = value

    def hexdigest(self) -> str:
        return self.value


class _Context:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


class _Cursor:
    def __init__(self, rowcount: int):
        self.rowcount = rowcount


class _Connection(_Context):
    def __init__(self, fresh: bool):
        self.fresh = fresh
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        return _Cursor(1 if self.fresh else 0)


class _Manager:
    def __init__(self, *, enabled: bool = True, fresh: bool = True):
        self.lock = _Context()
        self.conn = _Connection(fresh)
        self.enabled = enabled

    def get_default_reply(self, cookie_id):
        return {
            "enabled": self.enabled,
            "reply_content": "固定回复",
            "reply_once": False,
            "reply_image_url": "",
        }


class UnifiedReplyAccountTests(unittest.IsolatedAsyncioTestCase):
    def make_live(self):
        live = object.__new__(live_module.XianyuLive)
        live.cookie_id = "synthetic-account"
        live.myid = "999"
        live.send_msg = AsyncMock(return_value={"code": "200"})
        live._extract_message_id = lambda message: "event-1"
        return live

    @staticmethod
    def message(text="买家消息"):
        return {
            "1": {
                "2": "456@goofish",
                "10": {"senderUserId": "123", "reminderContent": text},
            },
            "3": {},
        }

    @staticmethod
    def digest_for(account_hash):
        def fake(value):
            if value == b"synthetic-account":
                return _Digest(account_hash)
            return REAL_SHA256(value)

        return fake

    async def run_account(self, account_hash, *, enabled=True, fresh=True, message=None):
        live = self.make_live()
        manager = _Manager(enabled=enabled, fresh=fresh)
        with (
            patch.object(db_module, "db_manager", manager),
            patch.object(live_module.hashlib, "sha256", side_effect=self.digest_for(account_hash)),
        ):
            result = await live._reply_account_event(
                message or self.message(), object(), None,
            )
        return result, live, manager

    def test_allowlist_is_exactly_two_user_approved_accounts(self):
        self.assertEqual(
            live_module.XianyuLive._UNIFIED_EVENT_REPLY_ACCOUNT_HASHES,
            frozenset({SMALL_SHOP_HASH, FRANCE_HASH}),
        )

    async def test_france_account_sends_fixed_reply(self):
        result, live, manager = await self.run_account(FRANCE_HASH)
        self.assertTrue(result)
        live.send_msg.assert_awaited_once()
        self.assertEqual(live.send_msg.await_args.args[3], "固定回复")
        self.assertEqual(len(manager.conn.calls), 1)

    async def test_existing_small_shop_still_sends_fixed_reply(self):
        result, live, _ = await self.run_account(SMALL_SHOP_HASH)
        self.assertTrue(result)
        live.send_msg.assert_awaited_once()

    async def test_other_account_is_not_intercepted(self):
        result, live, manager = await self.run_account("0" * 64)
        self.assertFalse(result)
        live.send_msg.assert_not_awaited()
        self.assertEqual(manager.conn.calls, [])

    async def test_confirmed_transaction_remains_excluded(self):
        result, live, manager = await self.run_account(
            FRANCE_HASH,
            message=self.message("[买家确认收货，交易成功]"),
        )
        self.assertFalse(result)
        live.send_msg.assert_not_awaited()
        self.assertEqual(manager.conn.calls, [])

    async def test_duplicate_event_is_not_sent_again(self):
        result, live, manager = await self.run_account(FRANCE_HASH, fresh=False)
        self.assertTrue(result)
        live.send_msg.assert_not_awaited()
        self.assertEqual(len(manager.conn.calls), 1)

    async def test_disabled_default_reply_is_not_used(self):
        result, live, manager = await self.run_account(FRANCE_HASH, enabled=False)
        self.assertFalse(result)
        live.send_msg.assert_not_awaited()
        self.assertEqual(manager.conn.calls, [])


if __name__ == "__main__":
    unittest.main()
