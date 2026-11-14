"""法国账号固定回复配置事务的合成SQLite回归。"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "france_config_under_test",
    Path(__file__).resolve().parents[1] / "ops/enable_france_unified_reply.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FranceConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.backup = Path(self.temp.name) / "backup.json"
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        patch.object(MODULE, "TARGET_SHA", MODULE.sha("synthetic-france")).start()
        self.addCleanup(patch.stopall)
        self.conn.executescript(
            """
            CREATE TABLE cookies(id TEXT PRIMARY KEY,user_id INTEGER,remark TEXT,xianyu_nick TEXT);
            CREATE TABLE default_replies(cookie_id TEXT PRIMARY KEY,enabled INTEGER,reply_content TEXT,
              reply_image_url TEXT,reply_once INTEGER,created_at TEXT DEFAULT CURRENT_TIMESTAMP,
              updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE keywords(cookie_id TEXT,keyword TEXT,reply TEXT,item_id TEXT,type TEXT,image_url TEXT);
            CREATE TABLE ai_reply_settings(cookie_id TEXT PRIMARY KEY,ai_enabled INTEGER,model_name TEXT);
            CREATE TABLE cookie_status(cookie_id TEXT,enabled INTEGER);
            CREATE TABLE system_settings(key TEXT,value TEXT);
            CREATE TABLE ai_provider_profiles(id INTEGER,name TEXT);
            CREATE TABLE item_replay(id INTEGER,item_id TEXT,cookie_id TEXT,reply_content TEXT);
            CREATE TABLE ai_faq_entries(id INTEGER,cookie_id TEXT,question TEXT,answer TEXT);
            CREATE TABLE ai_training_rules(id INTEGER,cookie_id TEXT,rule TEXT);
            """
        )
        self.conn.execute(
            "INSERT INTO cookies VALUES(?,?,?,?)",
            ("synthetic-france", 1, "法国鱼", "法国鱼"),
        )
        self.conn.execute(
            "INSERT INTO cookies VALUES(?,?,?,?)",
            ("other", 2, "其它店", "其它店"),
        )
        self.conn.execute(
            "INSERT INTO ai_reply_settings VALUES(?,?,?)",
            ("synthetic-france", 1, "model"),
        )
        self.conn.execute("INSERT INTO ai_reply_settings VALUES(?,?,?)", ("other", 1, "model"))
        for index in range(5):
            self.conn.execute(
                "INSERT INTO keywords VALUES(?,?,?,NULL,'text',NULL)",
                ("synthetic-france", f"词{index}", f"原回复{index}"),
            )
        self.conn.execute(
            "INSERT INTO default_replies VALUES(?,1,?,NULL,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
            ("other", "其它文案"),
        )
        self.conn.execute("INSERT INTO system_settings VALUES('preserve','yes')")
        self.conn.commit()

    def test_apply_and_restore_are_exact(self):
        before_hash = MODULE.protected_hash(self.conn, "synthetic-france")
        before = MODULE.read_state(self.conn, "synthetic-france")
        applied = MODULE.mutate(self.conn, "apply", self.backup)
        self.assertEqual(applied["status"], "APPLIED")
        MODULE.require_after(MODULE.read_state(self.conn, "synthetic-france"), before["keywords"])
        self.assertEqual(MODULE.protected_hash(self.conn, "synthetic-france"), before_hash)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        restored = MODULE.mutate(self.conn, "restore", self.backup)
        self.assertEqual(restored["status"], "RESTORED")
        self.assertEqual(MODULE.read_state(self.conn, "synthetic-france"), before)

    def test_other_account_is_unchanged(self):
        other_before = list(self.conn.execute("SELECT * FROM default_replies WHERE cookie_id='other'").fetchone())
        MODULE.mutate(self.conn, "apply", self.backup)
        self.assertEqual(
            list(self.conn.execute("SELECT * FROM default_replies WHERE cookie_id='other'").fetchone()),
            other_before,
        )

    def test_existing_default_reply_fails_closed(self):
        self.conn.execute(
            "INSERT INTO default_replies(cookie_id,enabled,reply_content,reply_once) VALUES(?,1,'旧文案',0)",
            ("synthetic-france",),
        )
        self.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "unexpected_existing_default"):
            MODULE.mutate(self.conn, "apply", self.backup)

    def test_keyword_scope_drift_fails_closed(self):
        self.conn.execute("UPDATE keywords SET item_id='item' WHERE rowid=(SELECT MIN(rowid) FROM keywords)")
        self.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "keyword_scope_before_changed"):
            MODULE.mutate(self.conn, "apply", self.backup)

    def test_ai_switch_drift_fails_closed(self):
        self.conn.execute("UPDATE ai_reply_settings SET ai_enabled=0 WHERE cookie_id='synthetic-france'")
        self.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "unexpected_ai_switch_before"):
            MODULE.mutate(self.conn, "apply", self.backup)

    def test_trigger_side_effect_rolls_back(self):
        self.conn.executescript(
            """
            CREATE TRIGGER forbidden_side_effect AFTER UPDATE ON ai_reply_settings
            BEGIN UPDATE system_settings SET value='changed' WHERE key='preserve'; END;
            """
        )
        with self.assertRaisesRegex(RuntimeError, "unexpected_apply_write_scope"):
            MODULE.mutate(self.conn, "apply", self.backup)
        self.assertEqual(self.conn.execute("SELECT value FROM system_settings").fetchone()[0], "yes")
        self.assertIsNone(
            self.conn.execute(
                "SELECT 1 FROM default_replies WHERE cookie_id='synthetic-france'"
            ).fetchone()
        )


if __name__ == "__main__":
    unittest.main()
