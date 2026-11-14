"""仅使用合成SQLite验证链接替换及失败回滚，不连接生产或发送消息。"""
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    'update_link_under_test', Path(__file__).resolve().parents[1] / 'ops/update_unified_reply_link.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class LinkUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.backup = Path(self.temp.name) / 'before.json'
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.old = MODULE.PREFIX + '【闲鱼】https://m.tb.cn/example XX「旧商品」点击链接直接打开' + MODULE.SUFFIX
        self.addCleanup(patch.stopall)
        patch.object(MODULE, 'TARGET_SHA', MODULE.sha('synthetic-target')).start()
        patch.object(MODULE, 'OLD_SHA', MODULE.sha(self.old)).start()
        self.conn.executescript('''
        CREATE TABLE cookies(id TEXT,user_id INTEGER,remark TEXT,xianyu_nick TEXT);
        CREATE TABLE default_replies(cookie_id TEXT,enabled INTEGER,reply_content TEXT,
          reply_image_url TEXT,reply_once INTEGER,updated_at TEXT);
        CREATE TABLE keywords(cookie_id TEXT,keyword TEXT,reply TEXT,item_id TEXT,type TEXT,image_url TEXT);
        CREATE TABLE ai_reply_settings(cookie_id TEXT,ai_enabled INTEGER);
        CREATE TABLE cookie_status(cookie_id TEXT,enabled INTEGER);
        CREATE TABLE ai_provider_profiles(id INTEGER,model TEXT);
        CREATE TABLE system_settings(key TEXT,value TEXT);
        ''')
        for cid, label, content in [('synthetic-target', '小小杂货铺', self.old),
                                    ('synthetic-other', '其它店', '不应变化')]:
            self.conn.execute('INSERT INTO cookies VALUES(?,?,?,?)', (cid, 1, label, label))
            self.conn.execute('INSERT INTO default_replies VALUES(?,1,?,NULL,0,?)', (cid, content, 'unchanged'))
            self.conn.execute('INSERT INTO ai_reply_settings VALUES(?,0)', (cid,))
            self.conn.execute('INSERT INTO cookie_status VALUES(?,1)', (cid,))
            for i in range(10 if cid == 'synthetic-target' else 1):
                self.conn.execute('INSERT INTO keywords VALUES(?,?,?,NULL,?,NULL)', (cid, str(i), content, 'text'))
        self.conn.execute('INSERT INTO system_settings VALUES(?,?)', ('preserve', 'yes'))
        self.conn.commit()

    def test_apply_and_restore_only_eleven_content_cells(self):
        before = MODULE.protected_hash(self.conn, 'synthetic-target')
        result = MODULE.mutate(self.conn, 'apply', self.backup)
        self.assertEqual(result['status'], 'APPLIED')
        self.assertEqual(MODULE.state(self.conn, 'synthetic-target'), MODULE.NEW_TEXT)
        self.assertEqual(MODULE.protected_hash(self.conn, 'synthetic-target'), before)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        result = MODULE.mutate(self.conn, 'restore', self.backup)
        self.assertEqual(result['status'], 'RESTORED')
        self.assertEqual(MODULE.state(self.conn, 'synthetic-target'), self.old)

    def test_repeat_application_is_rejected(self):
        MODULE.mutate(self.conn, 'apply', self.backup)
        with self.assertRaisesRegex(RuntimeError, 'already_updated'):
            MODULE.mutate(self.conn, 'apply', Path(self.temp.name) / 'second.json')
        self.assertEqual(MODULE.state(self.conn, 'synthetic-target'), MODULE.NEW_TEXT)

    def test_content_drift_is_rejected(self):
        with patch.object(MODULE, 'OLD_SHA', 'invalid'):
            with self.assertRaisesRegex(RuntimeError, 'old_content_changed'):
                MODULE.mutate(self.conn, 'apply', self.backup)
        self.assertFalse(self.backup.exists())
        self.assertEqual(MODULE.state(self.conn, 'synthetic-target'), self.old)

    def test_keyword_scope_drift_is_rejected(self):
        self.conn.execute("DELETE FROM keywords WHERE cookie_id='synthetic-target' AND keyword='9'")
        self.conn.commit()
        with self.assertRaisesRegex(RuntimeError, 'keyword_scope_changed'):
            MODULE.mutate(self.conn, 'apply', self.backup)
        self.assertFalse(self.backup.exists())

    def test_ai_switch_is_not_silently_changed(self):
        self.conn.execute("UPDATE ai_reply_settings SET ai_enabled=1 WHERE cookie_id='synthetic-target'")
        self.conn.commit()
        with self.assertRaisesRegex(RuntimeError, 'existing_switches'):
            MODULE.mutate(self.conn, 'apply', self.backup)
        self.assertEqual(self.conn.execute("SELECT ai_enabled FROM ai_reply_settings WHERE cookie_id='synthetic-target'").fetchone()[0], 1)

    def test_unrelated_trigger_write_rolls_back_all_changes(self):
        self.conn.executescript('''CREATE TRIGGER forbidden_extra AFTER UPDATE ON default_replies
          BEGIN UPDATE system_settings SET value='changed'; END;''')
        with self.assertRaisesRegex(RuntimeError, 'unexpected_write_scope'):
            MODULE.mutate(self.conn, 'apply', self.backup)
        self.assertEqual(MODULE.state(self.conn, 'synthetic-target'), self.old)
        self.assertEqual(self.conn.execute('SELECT value FROM system_settings').fetchone()[0], 'yes')


if __name__ == '__main__':
    unittest.main()
