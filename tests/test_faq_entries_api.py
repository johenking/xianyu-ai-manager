"""FAQ 直答条目：迁移 / DAL / 审核接口 / 分发接入（任务书 7 任务 1、2、3、4）。

覆盖：旧库经新代码打开自动升到 2026090201 且原表无损；幂等导入（UNIQUE 冲突跳过）；越权 403；
空答案不许发布；reject 后不在 get_published；有已发布条目 → 分发段直答、无 → 行为不变；
0.5–0.75 区间 faq_hint 透传给 get_ai_reply → generate_reply_async。
"""

import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

import cookie_manager
import db_manager as db_manager_module
import reply_server
from db_manager import DBManager
from schema_migrations import MIGRATIONS, get_schema_version
from XianyuAutoAsync import XianyuLive

CANDIDATES = {
    "generated_at": "2026-09-02T19:35:00",
    "source_window_days": 30,
    "entries": [
        {
            "cookie_id": "fish-a", "item_id": "", "question": "这个怎么用",
            "phrasings": ["这个怎么用啊", "请问这个怎么用"], "intent": "tech",
            "answers": {"presale": "拍下后系统自动发货，按聊天记录里的步骤操作即可", "shipped_in_use": "打开发货消息里的链接激活即可", "*": "按聊天记录里的步骤操作就可以了"},
            "evidence": {"question_count": 12, "answer_count": 3, "chat_count": 9}, "status": "draft", "source": "mined",
        },
        {
            "cookie_id": "fish-a", "item_id": "", "question": "还有额度吗",
            "phrasings": ["还有吗", "现在可以拍吗"], "intent": "availability",
            "answers": {}, "evidence": {"question_count": 5, "answer_count": 0, "chat_count": 5}, "status": "draft", "source": "mined",
        },
        {
            "cookie_id": "fish-b", "item_id": "", "question": "什么时候发货",
            "phrasings": ["发货了吗"], "intent": "shipping",
            "answers": {"*": "已收到付款，系统会自动发货"},
            "evidence": {"question_count": 7, "answer_count": 2, "chat_count": 6}, "status": "draft", "source": "mined",
        },
    ],
}


class MigrationUpgradeTests(unittest.TestCase):
    def test_database_without_faq_upgrades_to_current_schema_and_keeps_existing_tables(self):
        handle, db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        try:
            db = DBManager(db_path)
            admin = db.get_user_by_username("admin")
            self.assertTrue(db.save_cookie("account-1", "unb=account-1; cookie2=fixture", admin["id"]))
            db.save_ai_training_rules("account-1", "", [{"scope": "global", "text": "全店规则：不许乱承诺"}])
            with db.lock:
                # Keep existing business rows while removing FAQ and its later
                # dependants. A new migration must not make the fixture silently
                # retain a newer ledger entry than the schema being simulated.
                for table_name in ('ai_reply_feedback_versions', 'ai_reply_feedback_evaluations',
                                   'ai_reply_feedback_candidates', 'ai_reply_feedback',
                                   'ai_conversation_facts', 'ai_conversation_sessions'):
                    db.conn.execute(f'DROP TABLE IF EXISTS {table_name}')
                db.conn.execute("DROP TABLE ai_faq_entries")
                db.conn.execute("DELETE FROM schema_migrations WHERE version > '2026090101'")
                db.conn.execute("DROP TABLE IF EXISTS support_receipts")
                db.conn.execute("DROP TABLE IF EXISTS support_tasks")
                db.conn.execute("DROP TABLE IF EXISTS support_context")
                db.conn.commit()
            self.assertEqual(get_schema_version(db.conn), "2026090101")
            db.conn.close()

            reopened = DBManager(db_path)
            try:
                self.assertEqual(reopened.schema_version, MIGRATIONS[-1].version)
                self.assertIn(('2026090201', 'ai_faq_entries_v1'),
                              {(migration.version, migration.name) for migration in MIGRATIONS})
                with reopened.lock:
                    table = reopened.conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name='ai_faq_entries'"
                    ).fetchone()
                    index = reopened.conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_ai_faq_entries_lookup'"
                    ).fetchone()
                    rules = reopened.conn.execute(
                        "SELECT rule_text FROM ai_training_rules WHERE cookie_id='account-1'"
                    ).fetchall()
                    integrity = reopened.conn.execute("PRAGMA integrity_check").fetchone()[0]
                self.assertIsNotNone(table)
                self.assertIn("UNIQUE(cookie_id, item_id, question)", table[0])
                self.assertIn("CHECK(status IN ('draft', 'published', 'rejected'))", table[0])
                self.assertIsNotNone(index)
                self.assertEqual(rules, [("全店规则：不许乱承诺",)])
                self.assertEqual(integrity, "ok")
                self.assertEqual(reopened.get_cookie_details("account-1")["id"], "account-1")
                for table_name in ('ai_conversation_sessions', 'ai_conversation_facts',
                                   'ai_reply_feedback', 'ai_reply_feedback_versions'):
                    self.assertIsNotNone(reopened.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table_name,),
                    ).fetchone())
            finally:
                reopened.conn.close()
        finally:
            os.unlink(db_path)


class _FaqApiBase(unittest.TestCase):
    """两用户各一账号 + 临时库 + TestClient（复用越权矩阵测试的搭法）。"""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.previous_key_file = os.environ.get("SYSTEM_SECRET_KEY_FILE")
        os.environ["SYSTEM_SECRET_KEY_FILE"] = str(self.root / ".system-key")
        self.db = DBManager(str(self.root / "faq.db"))
        for username in ("agent-a", "agent-b"):
            self.assertTrue(self.db.create_user(username, f"{username}@example.test", "Strong-pass-2026!"))
        self.user_a = self.db.get_user_by_username("agent-a")
        self.user_b = self.db.get_user_by_username("agent-b")
        self.original_reply_db = reply_server.db_manager
        self.original_singleton_db = db_manager_module.db_manager
        reply_server.db_manager = self.db
        db_manager_module.db_manager = self.db
        self.original_manager = cookie_manager.manager
        cookie_manager.manager = MagicMock()
        cookie_manager.manager.cookies = {"fish-a": "unb=111001", "fish-b": "unb=222002"}
        reply_server.SESSION_TOKENS.clear()
        self.client = TestClient(reply_server.app, raise_server_exceptions=False)
        with self.db.lock:
            self.db.conn.executemany(
                "INSERT INTO cookies (id, value, user_id, xianyu_unb) VALUES (?, ?, ?, ?)",
                (
                    ("fish-a", "unb=111001; cookie2=session-a", self.user_a["id"], "111001"),
                    ("fish-b", "unb=222002; cookie2=session-b", self.user_b["id"], "222002"),
                ),
            )
            self.db.conn.executemany(
                "INSERT INTO cookie_status (cookie_id, enabled) VALUES (?, 1)", (("fish-a",), ("fish-b",)),
            )
            self.db.conn.commit()

    def tearDown(self):
        self.client.close()
        reply_server.SESSION_TOKENS.clear()
        reply_server.db_manager = self.original_reply_db
        db_manager_module.db_manager = self.original_singleton_db
        cookie_manager.manager = self.original_manager
        self.db.close()
        if self.previous_key_file is None:
            os.environ.pop("SYSTEM_SECRET_KEY_FILE", None)
        else:
            os.environ["SYSTEM_SECRET_KEY_FILE"] = self.previous_key_file
        self.tempdir.cleanup()

    def headers_for(self, user):
        token, _ = reply_server.create_login_session(user)
        return {"Authorization": f"Bearer {token}"}

    def import_for_a(self):
        return self.client.post("/ai-faq/fish-a/import", headers=self.headers_for(self.user_a), json=CANDIDATES)

    def entries_for_a(self, status=""):
        response = self.client.get(f"/ai-faq/fish-a?status={status}", headers=self.headers_for(self.user_a))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["entries"]


class FaqEntriesApiTests(_FaqApiBase):
    def test_cross_tenant_access_is_forbidden_on_every_route(self):
        headers_b = self.headers_for(self.user_b)
        cases = (
            ("GET", "/ai-faq/fish-a", None),
            ("POST", "/ai-faq/fish-a/import", CANDIDATES),
            ("PUT", "/ai-faq/fish-a/1", {"intent": "tech"}),
            ("POST", "/ai-faq/fish-a/1/publish", None),
            ("POST", "/ai-faq/fish-a/1/reject", None),
        )
        for method, path, body in cases:
            with self.subTest(route=f"{method} {path}"):
                response = self.client.request(method, path, headers=headers_b, json=body)
                self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self.client.get("/ai-faq/fish-a").status_code, 401)
        self.assertEqual(self.db.list_ai_faq_entries("fish-a"), [])

    def test_import_is_idempotent_only_own_account_and_always_draft(self):
        first = self.import_for_a()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["imported"], 2)
        self.assertEqual(first.json()["other_account"], 1)
        second = self.import_for_a()
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["imported"], 0)
        self.assertEqual(second.json()["skipped"], 2)
        entries = self.entries_for_a()
        self.assertEqual(len(entries), 2)
        self.assertEqual({entry["status"] for entry in entries}, {"draft"})
        self.assertEqual({entry["cookie_id"] for entry in entries}, {"fish-a"})
        usage = next(entry for entry in entries if entry["question"] == "这个怎么用")
        self.assertEqual(usage["phrasings"], ["这个怎么用啊", "请问这个怎么用"])
        self.assertEqual(usage["answers"]["*"], "按聊天记录里的步骤操作就可以了")
        self.assertEqual(usage["evidence"]["question_count"], 12)
        self.assertEqual(self.db.list_ai_faq_entries("fish-b"), [])
        with self.db.lock:
            count = self.db.conn.execute("SELECT COUNT(*) FROM ai_faq_entries").fetchone()[0]
        self.assertEqual(count, 2)
        empty = self.client.post("/ai-faq/fish-a/import", headers=self.headers_for(self.user_a), json={"entries": []})
        self.assertEqual(empty.status_code, 400)

    def test_empty_answers_cannot_be_published(self):
        self.import_for_a()
        needs_answer = next(entry for entry in self.entries_for_a() if entry["question"] == "还有额度吗")
        response = self.client.post(f"/ai-faq/fish-a/{needs_answer['id']}/publish", headers=self.headers_for(self.user_a))
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.db.get_published_ai_faq_entries("fish-a"), [])
        # 补上答案后才能发布
        update = self.client.put(
            f"/ai-faq/fish-a/{needs_answer['id']}", headers=self.headers_for(self.user_a),
            json={"answers": {"*": "有额度的，直接拍下就行"}},
        )
        self.assertEqual(update.status_code, 200, update.text)
        published = self.client.post(f"/ai-faq/fish-a/{needs_answer['id']}/publish", headers=self.headers_for(self.user_a))
        self.assertEqual(published.status_code, 200, published.text)
        entries = self.db.get_published_ai_faq_entries("fish-a")
        self.assertEqual([entry["id"] for entry in entries], [needs_answer["id"]])
        self.assertIsNotNone(entries[0]["published_at"])

    def test_update_edits_fields_and_rejects_empty_question(self):
        self.import_for_a()
        usage = next(entry for entry in self.entries_for_a() if entry["question"] == "这个怎么用")
        response = self.client.put(
            f"/ai-faq/fish-a/{usage['id']}", headers=self.headers_for(self.user_a),
            json={"question": "这个如何使用", "phrasings": ["怎么用", "怎么用", " 如何用 "], "intent": "TECH"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        edited = next(entry for entry in self.entries_for_a() if entry["id"] == usage["id"])
        self.assertEqual(edited["question"], "这个如何使用")
        self.assertEqual(edited["phrasings"], ["怎么用", "如何用"])
        self.assertEqual(edited["intent"], "tech")
        self.assertEqual(edited["answers"], usage["answers"])  # 未传的字段不变
        bad = self.client.put(f"/ai-faq/fish-a/{usage['id']}", headers=self.headers_for(self.user_a), json={"question": "  "})
        self.assertEqual(bad.status_code, 400)
        nothing = self.client.put(f"/ai-faq/fish-a/{usage['id']}", headers=self.headers_for(self.user_a), json={})
        self.assertEqual(nothing.status_code, 400)
        missing = self.client.put("/ai-faq/fish-a/999999", headers=self.headers_for(self.user_a), json={"intent": "tech"})
        self.assertEqual(missing.status_code, 404)

    def test_rejected_entry_is_not_published_and_list_filters_by_status(self):
        self.import_for_a()
        entries = self.entries_for_a()
        usage = next(entry for entry in entries if entry["question"] == "这个怎么用")
        needs = next(entry for entry in entries if entry["question"] == "还有额度吗")
        self.assertEqual(self.client.post(f"/ai-faq/fish-a/{usage['id']}/publish", headers=self.headers_for(self.user_a)).status_code, 200)
        self.assertEqual(self.client.post(f"/ai-faq/fish-a/{needs['id']}/reject", headers=self.headers_for(self.user_a)).status_code, 200)
        self.assertEqual([entry["id"] for entry in self.db.get_published_ai_faq_entries("fish-a")], [usage["id"]])
        self.assertEqual([entry["id"] for entry in self.entries_for_a("rejected")], [needs["id"]])
        self.assertEqual([entry["id"] for entry in self.entries_for_a("published")], [usage["id"]])
        self.assertEqual(self.entries_for_a("draft"), [])
        # 已发布再拒绝 → 退出 get_published
        self.assertEqual(self.client.post(f"/ai-faq/fish-a/{usage['id']}/reject", headers=self.headers_for(self.user_a)).status_code, 200)
        self.assertEqual(self.db.get_published_ai_faq_entries("fish-a"), [])
        bad_status = self.client.get("/ai-faq/fish-a?status=whatever", headers=self.headers_for(self.user_a))
        self.assertEqual(bad_status.status_code, 400)

    def test_hit_counter_increments(self):
        self.import_for_a()
        usage = next(entry for entry in self.entries_for_a() if entry["question"] == "这个怎么用")
        self.assertTrue(self.db.increment_ai_faq_hit("fish-a", usage["id"]))
        self.assertTrue(self.db.increment_ai_faq_hit("fish-a", usage["id"]))
        self.assertFalse(self.db.increment_ai_faq_hit("fish-b", usage["id"]))  # 别人的账号不能加
        refreshed = next(entry for entry in self.entries_for_a() if entry["id"] == usage["id"])
        self.assertEqual(refreshed["hit_count"], 2)


class FaqUniqueConstraintTests(unittest.TestCase):
    def test_unique_index_is_what_makes_import_idempotent(self):
        handle, db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        try:
            db = DBManager(db_path)
            admin = db.get_user_by_username("admin")
            self.assertTrue(db.save_cookie("fish-a", "unb=fish-a; cookie2=fixture", admin["id"]))
            entries = [entry for entry in CANDIDATES["entries"] if entry["cookie_id"] == "fish-a"]
            self.assertEqual(db.import_ai_faq_entries("fish-a", entries)["imported"], 2)
            self.assertEqual(db.import_ai_faq_entries("fish-a", entries), {"imported": 0, "skipped": 2, "invalid": 0, "other_account": 0})
            with db.lock:
                total = db.conn.execute("SELECT COUNT(*) FROM ai_faq_entries").fetchone()[0]
                ddl = db.conn.execute("SELECT sql FROM sqlite_master WHERE name='ai_faq_entries'").fetchone()[0]
            self.assertEqual(total, 2)
            self.assertIn("UNIQUE(cookie_id, item_id, question)", ddl)
            db.conn.close()
        finally:
            os.unlink(db_path)


def _live(cookie_id="fish-a"):
    live = object.__new__(XianyuLive)
    live.cookie_id = cookie_id
    live.myid = "seller-1"
    return live


class FaqDispatchTests(unittest.IsolatedAsyncioTestCase):
    """分发段：有已发布条目 → 直答 + 命中计数；无 → 返回 None 且既有链路照旧。"""

    PUBLISHED = [
        {
            "id": 1, "cookie_id": "fish-a", "item_id": "", "question": "这个怎么用",
            "phrasings": ["这个怎么用啊"], "intent": "tech",
            "answers": {"presale": "拍下后系统自动发货，按步骤操作即可", "*": "按聊天记录里的步骤操作就可以了"},
            "status": "published",
        },
    ]

    async def test_no_published_entries_returns_none_without_touching_matcher(self):
        live = _live()
        with (
            patch("db_manager.db_manager.get_published_ai_faq_entries", return_value=[]) as fetch,
            patch("faq_matcher.decide") as decide,
        ):
            self.assertIsNone(await live.get_faq_reply("buyer-1", "这个怎么用", "item-1", "chat-1"))
        fetch.assert_called_once_with("fish-a")
        decide.assert_not_called()

    async def test_published_entry_direct_reply_uses_stage_and_increments_hit(self):
        live = _live()
        with (
            patch("db_manager.db_manager.get_published_ai_faq_entries", return_value=list(self.PUBLISHED)),
            patch("db_manager.db_manager.increment_ai_faq_hit", return_value=True) as hit,
            patch.object(XianyuLive, "_resolve_faq_trade_stage", AsyncMock(return_value="presale")),
        ):
            result = await live.get_faq_reply("buyer-1", "请问这个怎么用啊？", "item-1", "chat-1")
        self.assertEqual(result["reply"], "拍下后系统自动发货，按步骤操作即可")
        self.assertEqual(result["reason"], "direct")
        hit.assert_called_once_with("fish-a", 1)

    async def test_similar_but_not_close_enough_gives_hint_not_reply(self):
        live = _live()
        with (
            patch("db_manager.db_manager.get_published_ai_faq_entries", return_value=list(self.PUBLISHED)),
            patch("db_manager.db_manager.increment_ai_faq_hit") as hit,
            patch.object(XianyuLive, "_resolve_faq_trade_stage", AsyncMock(return_value=None)),
        ):
            # 「这个到底怎么用啊」(7 个二元组) 与「这个怎么用啊」(5 个) 重合 4 → Dice = 8/12 ≈ 0.667：0.5–0.75 区间 → 只 hint
            result = await live.get_faq_reply("buyer-1", "这个到底怎么用啊", "item-1", "chat-1")
        self.assertIsNone(result["reply"])
        self.assertEqual(result["reason"], "hint")
        self.assertEqual(result["hint"]["answer"], "按聊天记录里的步骤操作就可以了")
        self.assertEqual(result["hint"]["intent"], "tech")
        hit.assert_not_called()

    async def test_published_cache_is_reused_within_ttl(self):
        live = _live()
        with (
            patch("db_manager.db_manager.get_published_ai_faq_entries", return_value=list(self.PUBLISHED)) as fetch,
            patch("db_manager.db_manager.increment_ai_faq_hit", return_value=True),
            patch.object(XianyuLive, "_resolve_faq_trade_stage", AsyncMock(return_value=None)),
        ):
            await live.get_faq_reply("buyer-1", "这个怎么用", "item-1", "chat-1")
            await live.get_faq_reply("buyer-1", "这个怎么用", "item-1", "chat-1")
        self.assertEqual(fetch.call_count, 1)

    async def test_get_ai_reply_passes_faq_hint_only_when_given(self):
        live = _live()
        engine = MagicMock()
        engine.is_ai_enabled.return_value = True
        engine.generate_reply_async = AsyncMock(return_value="好的")
        hint = {"question": "这个怎么用", "answer": "按步骤操作", "intent": "tech", "score": 0.7}
        with (
            patch("ai_reply_engine.ai_reply_engine", engine),
            patch("db_manager.db_manager.get_item_info", return_value=None),
        ):
            self.assertEqual(await live.get_ai_reply("buyer", "buyer-1", "这个到底怎么用啊", "item-1", "chat-1", faq_hint=hint), "好的")
            with_hint_kwargs = engine.generate_reply_async.call_args.kwargs
            self.assertEqual(await live.get_ai_reply("buyer", "buyer-1", "这个到底怎么用啊", "item-1", "chat-1"), "好的")
            without_hint_kwargs = engine.generate_reply_async.call_args.kwargs
        self.assertEqual(with_hint_kwargs["faq_hint"], hint)
        self.assertNotIn("faq_hint", without_hint_kwargs)  # 未命中区间时请求形状与今天完全相同

    async def test_stage_resolution_failure_falls_back_to_wildcard_answer(self):
        live = _live()
        engine = MagicMock()
        engine.resolve_order_scope.side_effect = RuntimeError("boom")
        with (
            patch("db_manager.db_manager.get_published_ai_faq_entries", return_value=list(self.PUBLISHED)),
            patch("db_manager.db_manager.increment_ai_faq_hit", return_value=True),
            patch("ai_reply_engine.ai_reply_engine", engine),
        ):
            result = await live.get_faq_reply("buyer-1", "这个怎么用", "item-1", "chat-1")
        self.assertEqual(result["reply"], "按聊天记录里的步骤操作就可以了")


class FaqDispatchOrderTests(unittest.TestCase):
    """分发段源码级契约：顺序 关键词 → FAQ → AI → 默认；来源映射含 'FAQ': 'keyword'；带图消息跳过 FAQ。"""

    def test_dispatch_order_and_source_mapping(self):
        source = Path(__file__).resolve().parent.parent / "XianyuAutoAsync.py"
        text = source.read_text(encoding="utf-8")
        keyword_at = text.index("await self.get_keyword_reply(")
        faq_at = text.index("await self.get_faq_reply(")
        ai_at = text.index("await self.get_ai_reply(", faq_at)
        default_at = text.index("await self.get_default_reply(", ai_at)
        self.assertTrue(keyword_at < faq_at < ai_at < default_at)
        self.assertIn("'FAQ': 'keyword',", text)
        self.assertIn("faq_result = None if image_refs else await self.get_faq_reply(", text)
        self.assertIn("reply_source = 'FAQ'", text)


if __name__ == "__main__":
    unittest.main()
