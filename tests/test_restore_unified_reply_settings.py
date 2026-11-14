"""Regression checks for the real SSH payload and the two-switch transaction."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'ops/restore_unified_reply_settings.py'
SPEC = importlib.util.spec_from_file_location('restore_unified_reply_settings', SCRIPT)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class UnifiedReplyRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='unified-settings-test-')
        self.addCleanup(self.temporary.cleanup)
        self.backup = Path(self.temporary.name) / 'before.json'
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE cookies(id TEXT PRIMARY KEY,user_id INTEGER,remark TEXT,xianyu_nick TEXT);
            CREATE TABLE default_replies(cookie_id TEXT PRIMARY KEY,enabled INTEGER,
                reply_content TEXT,reply_image_url TEXT,reply_once INTEGER);
            CREATE TABLE ai_reply_settings(cookie_id TEXT PRIMARY KEY,ai_enabled INTEGER,model_name TEXT);
            CREATE TABLE cookie_status(cookie_id TEXT PRIMARY KEY,enabled INTEGER);
            CREATE TABLE ai_provider_profiles(id INTEGER PRIMARY KEY,config TEXT);
            INSERT INTO cookies VALUES('synthetic-shop',1,'小小杂货铺','');
            INSERT INTO cookies VALUES('unrelated-shop',2,'other','');
            INSERT INTO default_replies VALUES('synthetic-shop',0,'synthetic reply','',0);
            INSERT INTO default_replies VALUES('unrelated-shop',0,'other reply','',1);
            INSERT INTO ai_reply_settings VALUES('synthetic-shop',1,'unchanged-model');
            INSERT INTO ai_reply_settings VALUES('unrelated-shop',1,'other-model');
            INSERT INTO cookie_status VALUES('synthetic-shop',1);
            INSERT INTO cookie_status VALUES('unrelated-shop',1);
            INSERT INTO ai_provider_profiles VALUES(1,'synthetic configuration');
        ''')
        for name, value in (
            ('TARGET_SHA', module.sha(b'synthetic-shop')),
            ('CONTENT_SHA', module.sha(b'synthetic reply')),
        ):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def switches(self):
        row = module.target(self.db)
        return row['default_enabled'], row['ai_enabled']

    def test_actual_ssh_payload_executes_cli_without_network(self):
        source = SCRIPT.read_text()
        payload = module.server_payload(source)
        # Exercise Python's real stdin parser, not only the script file parser.
        result = subprocess.run([sys.executable, '-', '--help'], input=payload,
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--apply', result.stdout)

    def test_payload_preserves_source_for_container_hop(self):
        source = SCRIPT.read_text()
        namespace = {'__name__': 'payload_import_test'}
        exec(compile(module.server_payload(source), '<ssh>', 'exec'), namespace)
        self.assertEqual(namespace['_SOURCE'], source)
        compile(namespace['_SOURCE'], '<container-stdin>', 'exec')

    def test_apply_and_rollback_restore_original_switches(self):
        original = module.unchanged_settings_hash(self.db, 'synthetic-shop')
        result = module.change(self.db, 'apply', self.backup)
        self.assertEqual(self.switches(), (1, 0))
        self.assertEqual(result['switches_changed'], 2)
        self.assertEqual(module.unchanged_settings_hash(self.db, 'synthetic-shop'), original)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        module.change(self.db, 'restore', self.backup)
        self.assertEqual(self.switches(), (0, 1))

    def test_observed_ai_off_stays_off_in_apply_and_rollback(self):
        self.db.execute("UPDATE ai_reply_settings SET ai_enabled=0 WHERE cookie_id='synthetic-shop'")
        self.db.commit()
        result = module.change(self.db, 'apply', self.backup)
        self.assertEqual(result['switches_changed'], 1)
        self.assertEqual(self.switches(), (1, 0))
        self.assertEqual(json.loads(self.backup.read_text())['ai_enabled'], 0)
        module.change(self.db, 'restore', self.backup)
        self.assertEqual(self.switches(), (0, 0))

    def test_second_apply_is_noop_and_creates_no_fake_rollback(self):
        module.change(self.db, 'apply', self.backup)
        second_backup = self.backup.with_name('second.json')
        result = module.change(self.db, 'apply', second_backup)
        self.assertEqual(result['status'], 'ALREADY_SET')
        self.assertFalse(second_backup.exists())

    def test_second_update_failure_rolls_back_first_switch(self):
        self.db.execute('''CREATE TRIGGER fail_ai BEFORE UPDATE ON ai_reply_settings
                           BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            module.change(self.db, 'apply', self.backup)
        self.assertEqual(self.switches(), (0, 1))
        self.assertFalse(self.db.in_transaction)

    def test_content_drift_stops_before_backup_or_update(self):
        self.db.execute("UPDATE default_replies SET reply_content='changed' WHERE cookie_id='synthetic-shop'")
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, 'reply_content_changed'):
            module.change(self.db, 'apply', self.backup)
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.db.execute("SELECT enabled FROM default_replies WHERE cookie_id='synthetic-shop'").fetchone()[0], 0)

    def test_error_reports_stage_without_echoing_stderr_secrets(self):
        response = subprocess.CompletedProcess([], 1, '', 'secret value\nSyntaxError: bad source\n')
        with patch.object(module.subprocess, 'run', return_value=response):
            with self.assertRaisesRegex(RuntimeError, '^ssh:python_syntax_error$'):
                module.run(['synthetic'], stage='ssh')


if __name__ == '__main__':
    unittest.main()
