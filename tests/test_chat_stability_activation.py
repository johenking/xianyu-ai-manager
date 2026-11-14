"""Deployment contract checks; no Docker, network or production database."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ops import chat_stability_activate_once as activation


class ActivationContractTests(unittest.TestCase):
    def test_support_environment_targets_candidate_without_changing_rollback_target(self):
        source = Path(activation.__file__).with_name('qr_login_activate_once.py').read_bytes()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'support.py').write_bytes(source)
            support = activation.support(root)
            self.assertEqual(support.environment()['APP_A_IMAGE'], activation.IMAGE)
            self.assertEqual(support.environment(activation.BASE_IMAGE)['APP_A_IMAGE'], activation.BASE_IMAGE)

    def test_manifest_change_preserves_unrelated_configuration_and_rejects_drift(self):
        before = b'# fixture\nAPP_A_IMAGE=old\nOTHER=keep\n'
        self.assertEqual(activation.desired_manifest(before, 'old', 'new'),
                         b'# fixture\nAPP_A_IMAGE=new\nOTHER=keep\n')
        for raw in (b'APP_A_IMAGE=other\n', b'APP_A_IMAGE=old\nAPP_A_IMAGE=old\n'):
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                activation.desired_manifest(raw, 'old', 'new')

    def test_existing_active_rollout_cannot_be_replaced(self):
        activation.require_initial_off(None)
        activation.require_initial_off('{"mode":"off","accounts":[]}')
        with self.assertRaises(RuntimeError):
            activation.require_initial_off('{"mode":"on","accounts":[]}')

    def test_canary_prefers_eligible_previous_account(self):
        other = {'ref': 'other', 'eligible': True, 'preferred': False}
        previous = {'ref': 'previous', 'eligible': True, 'preferred': True}
        self.assertEqual(activation.select_canary({'accounts': [other, previous]}), previous)
        with self.assertRaises(RuntimeError):
            activation.select_canary({'accounts': []})

    def test_unauthorized_apply_has_no_side_effects(self):
        with patch.object(activation, 'prepared') as prepare, self.assertRaises(RuntimeError):
            activation.apply(Path('/unused'), object(), False)
        prepare.assert_not_called()

    def test_failed_compose_is_not_retried_or_automatically_rolled_back(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '_rollback').mkdir()
            raw = ('APP_A_IMAGE=' + activation.BASE_IMAGE + '\nOTHER=fixture\n').encode()
            (root / 'manifest.env').write_bytes(raw)
            live = {'Id': 'old-container', 'State': {'StartedAt': 'fixture-time'}}
            prepared = {'container_id': 'old-container', 'started_at': 'fixture-time',
                        'runtime': {'ok': True}, 'live_inventory': {'file': 'hash'},
                        'policies': {'policy': 'hash'}, 'rollout_before': None,
                        'other_services': {'other': 'unchanged'}, 'compose_hash': 'compose',
                        'files': {'manifest.env': activation.sha(raw)}, 'manifest_mode': 0o600}
            report = {'policies': prepared['policies'], 'rollout_value': None}
            support = SimpleNamespace(
                runtime_signature=lambda _: prepared['runtime'],
                other_services=lambda: prepared['other_services'],
                files_fingerprint=lambda: prepared['files'], check_compose=lambda *_: 'compose',
                inspect=lambda _: {}, environment=lambda: {}, COMPOSE=['docker', 'compose'],
                save=lambda path, value: path.write_text(json.dumps(value)),
                atomic=lambda path, value, *_: path.write_bytes(value),
            )
            with (
                patch.object(activation, 'RELEASE', root),
                patch.object(activation, 'prepared', return_value=prepared),
                patch.object(activation, 'baseline', return_value=(live, prepared['live_inventory'], report)),
                patch.object(activation, 'verify') as verify,
                patch.object(activation.subprocess, 'run', return_value=SimpleNamespace(
                    returncode=1, stdout=b'fixture failure', stderr=b'')) as command,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(RuntimeError):
                    activation.apply(root, support, True)
                with self.assertRaises((RuntimeError, FileExistsError)):
                    activation.apply(root, support, True)
            self.assertEqual(command.call_count, 1)
            self.assertEqual(command.call_args.args[0][-1], 'app-a')
            self.assertIn('--no-deps', command.call_args.args[0])
            verify.assert_not_called()
            self.assertTrue((root / '_rollback/chat-stability-a15474723824.attempted').exists())

    def test_rollback_can_recover_stopped_candidate_without_full_health_verification(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'manifest.env').write_text('APP_A_IMAGE=' + activation.IMAGE + '\n')
            current = {'Image': activation.IMAGE_ID, 'State': {'Running': False}}
            p = {'runtime': {'safe': True}, 'files': {}, 'manifest_mode': 0o600,
                 'canary': {'ref': 'fixture'}, 'rollout_before': None}
            events = []

            def inspect(name):
                return {'Id': activation.BASE_ID} if name == activation.BASE_IMAGE else current

            def run(command, **_kwargs):
                events.append(command)
                if command[:2] == ['docker', 'compose']:
                    current['Image'] = activation.BASE_ID
                    return b''
                self.assertEqual(current['Image'], activation.BASE_ID)
                return b'{"status":"PASS","mode":"disable","enabled_accounts":0}'

            support = SimpleNamespace(
                inspect=inspect, runtime_signature=lambda _: p['runtime'], files_fingerprint=lambda: {},
                atomic=lambda path, value, *_: path.write_bytes(value), COMPOSE=['docker', 'compose'],
                run=run, environment=lambda image: {'APP_A_IMAGE': image},
                save=lambda path, value: path.write_text(json.dumps(value)),
            )
            with (
                patch.object(activation, 'RELEASE', root),
                patch.object(activation, 'prepared', return_value=p),
                patch.object(activation, 'verify', side_effect=AssertionError('must not require healthy candidate')),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                activation.rollback(root, support, True)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0][:2], ['docker', 'compose'])
            self.assertEqual(events[1][:2], ['docker', 'exec'])


class RolloutTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.path = Path(self.temporary.name) / 'fixture.db'
        self.db = sqlite3.connect(self.path)
        self.db.executescript('''
            CREATE TABLE users(id INTEGER PRIMARY KEY,is_active INTEGER,username TEXT);
            CREATE TABLE cookies(id TEXT PRIMARY KEY,user_id INTEGER);
            CREATE TABLE cookie_status(cookie_id TEXT PRIMARY KEY,enabled INTEGER);
            CREATE TABLE ai_reply_settings(cookie_id TEXT PRIMARY KEY,ai_enabled INTEGER);
            CREATE TABLE account_session_refresh_status(cookie_id TEXT PRIMARY KEY,state TEXT);
            CREATE TABLE system_settings(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE ai_conversations(id INTEGER PRIMARY KEY);
            INSERT INTO users VALUES(1,1,'admin');
            INSERT INTO cookies VALUES('fixture-a',1),('fixture-b',1);
            INSERT INTO cookie_status VALUES('fixture-a',1),('fixture-b',1);
            INSERT INTO ai_reply_settings VALUES('fixture-a',1),('fixture-b',1);
            INSERT INTO account_session_refresh_status VALUES('fixture-a','success'),('fixture-b','success');
            INSERT INTO system_settings VALUES('existing_fixture','unchanged');
        ''')
        self.db.commit()
        self.plan = {'canary': {'ref': hashlib.sha256(json.dumps(['1', 'fixture-a'], sort_keys=True).encode()).hexdigest()},
                     'rollout_before': None}

    def tearDown(self):
        self.db.close()
        self.temporary.cleanup()

    def execute(self, mode):
        output = io.StringIO()
        with patch.dict(os.environ, {'DB_PATH': str(self.path)}), contextlib.redirect_stdout(output):
            exec(compile(activation.rollout_code(mode, self.plan), 'rollout_fixture.py', 'exec'), {})
        return json.loads(output.getvalue())

    def test_enable_and_disable_only_change_the_independent_single_account_setting(self):
        result = self.execute('enable')
        self.assertEqual(result['enabled_accounts'], 1)
        value = json.loads(self.db.execute("SELECT value FROM system_settings WHERE key='chat_stability_rollout'").fetchone()[0])
        self.assertEqual(value['accounts'], [{'user_id': 1, 'account_id': 'fixture-a'}])
        self.assertEqual(self.db.execute('SELECT SUM(ai_enabled) FROM ai_reply_settings').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT SUM(enabled) FROM cookie_status').fetchone()[0], 2)
        self.assertEqual(self.execute('disable')['enabled_accounts'], 0)
        self.assertEqual(self.db.execute('SELECT * FROM system_settings').fetchall(), [('existing_fixture', 'unchanged')])

    def test_owner_change_does_not_enable_a_different_account(self):
        self.db.execute("UPDATE cookies SET user_id=2 WHERE id='fixture-a'")
        self.db.commit()
        with self.assertRaises(AssertionError):
            self.execute('enable')
        self.assertIsNone(self.db.execute("SELECT value FROM system_settings WHERE key='chat_stability_rollout'").fetchone())

    def test_existing_configuration_drift_is_rejected_without_overwrite(self):
        self.db.execute("INSERT INTO system_settings VALUES('chat_stability_rollout','foreign-change')")
        self.db.commit()
        with self.assertRaises(AssertionError):
            self.execute('enable')
        self.assertEqual(self.db.execute("SELECT value FROM system_settings WHERE key='chat_stability_rollout'").fetchone()[0], 'foreign-change')


if __name__ == '__main__':
    unittest.main()
