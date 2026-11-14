"""验证发布动作在超时、失败及重复请求时不会再次加载应用。"""

import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


SOURCE = Path(__file__).resolve().parents[1] / 'ops/ai_reply_repair_release.py'
if not SOURCE.exists():
    SOURCE = Path('/qa/ops/ai_reply_repair_release.py')
spec = importlib.util.spec_from_file_location('repair_release_under_test', SOURCE)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class RepairReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'repair-fixture'
        self.root.mkdir()
        self.production = self.root / 'production-fixture'
        (self.production / '_rollback').mkdir(parents=True)
        (self.production / 'manifest.env').write_text('APP_A_IMAGE=old-fixture\n')
        self.image_id = 'sha256:' + 'a' * 64
        self.old_id = 'sha256:' + 'b' * 64
        self.manifest = {'image': 'new-fixture', 'baseline': {'runtime': {'persistent_image': 'old-fixture'}},
                         'task_files': {'fix.py': 'source-hash'}, 'qa_files': {'formal.py': 'qa-hash'}}
        (self.root / 'release.json').write_text(json.dumps(self.manifest))
        self.built = {'status': 'PASS', 'image': 'new-fixture', 'image_id': self.image_id,
                      'candidate_inventory': {'fix.py': 'source-hash'},
                      'rollback_image': 'rollback-fixture', 'rollback_image_id': self.old_id}
        (self.root / 'BUILD.json').write_text(json.dumps(self.built))
        self.run_id = 'formal-20260916T000000Z-12345678'
        self.evidence = self.root / 'formal-live-evidence' / self.run_id
        self.evidence.mkdir(parents=True)
        self.report = {'runtime_passed': True, 'formal_quota_passed': True, 'formal_quota_checks': {
            key: True for key in ['presence_no_amount_reask', 'purchase_not_unconditionally_approved',
            'equivalence_creates_amount_task', 'equivalence_has_purpose', 'credit_presence_is_stored',
            'credit_presence_does_not_resolve_issue', 'credit_reply_does_not_claim_reward_arrived',
            'diagnostic_screenshot_remains_possible', 'periodic_reply_has_no_followup_request']}}
        (self.evidence / 'formal-report.json').write_text(json.dumps(self.report))
        (self.evidence / 'HOST_RESULT.json').write_text(json.dumps({'run_id': self.run_id, 'status': 'complete',
            'candidate_exit': 0, 'timed_out': False, 'formal_passed': True, 'actual_calls': 8}))
        (self.evidence / 'source-hashes.json').write_text(json.dumps({
            'release_manifest_sha256': release.sha((self.root / 'release.json').read_bytes()),
            'build_sha256': release.sha((self.root / 'BUILD.json').read_bytes()),
            'core': self.manifest['task_files'], 'qa': self.manifest['qa_files']}))
        (self.root / 'FORMAL_PASS.json').write_text(json.dumps({'run_id': self.run_id,
            'image_id': self.image_id, 'report_sha256': release.sha((self.evidence / 'formal-report.json').read_bytes())}))
        prepared = {'release_sha256': release.sha((self.root / 'release.json').read_bytes()),
                    'runtime': {'fixture': True}, 'other_services': {'other': 'unchanged'},
                    'compose_hash': 'fixture-compose', 'report': {'policies': {'scope': 'fixture'}, 'rollout_sha256': 'off'},
                    'manifest_mode': 0o600, 'release_files': {}}
        self.prepared = prepared
        (self.root / 'PREPARED.json').write_text(json.dumps(prepared))
        def save(path, value):
            path.write_text(json.dumps(value))
        def atomic(path, value, mode=0o600):
            path.write_bytes(value)
            path.chmod(mode)
        self.atomic = Mock(side_effect=atomic)
        self.support = SimpleNamespace(inspect=Mock(return_value={'Id': self.image_id}), now=lambda: 'fixture-time', atomic=self.atomic,
                                       save=save, environment=lambda image: {'APP_A_IMAGE': image}, COMPOSE=['docker', 'compose'])
        runtime = SimpleNamespace(runtime_signature=lambda _: prepared['runtime'],
                                  other_services=lambda: prepared['other_services'],
                                  files_fingerprint=lambda: {},
                                  check_compose=lambda *_: prepared['compose_hash'])
        self.runtime = runtime
        for context in [patch.object(release, 'RELEASE', self.production),
                        patch.object(release, 'load', return_value=(self.manifest, self.support, runtime)),
                        patch.object(release, 'before', return_value={}),
                        patch.object(release, 'inventory', return_value=self.built['candidate_inventory']),
                        patch.object(release, 'report', return_value=prepared['report'])]:
            context.start()
            self.addCleanup(context.stop)

    def test_timeout_is_recorded_without_a_second_reload(self):
        with patch.object(release.subprocess, 'run', side_effect=subprocess.TimeoutExpired('fixture', 180)) as run:
            with self.assertRaisesRegex(RuntimeError, '只.*核对'):
                release.apply(self.root)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(json.loads((self.root / 'RELOAD.json').read_text())['status'], 'unknown')
            self.assertTrue((self.production / '_rollback' / (self.root.name + '.attempted')).exists())
            with self.assertRaises(RuntimeError):
                release.apply(self.root)
            self.assertEqual(run.call_count, 1)

    def test_duplicate_attempt_cannot_change_manifest_or_start_compose(self):
        (self.production / '_rollback' / (self.root.name + '.attempted')).write_text('previous-attempt')
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaises(FileExistsError):
                release.apply(self.root)
            run.assert_not_called()
            self.atomic.assert_not_called()
        self.assertEqual((self.production / 'manifest.env').read_text(), 'APP_A_IMAGE=old-fixture\n')

    def test_failed_compose_does_not_retry_or_claim_verification_success(self):
        failed = subprocess.CompletedProcess(['fixture'], 1, b'', b'fixture failure')
        with patch.object(release.subprocess, 'run', return_value=failed) as run, patch.object(release, 'verify') as verify:
            with self.assertRaisesRegex(RuntimeError, '不自动重试'):
                release.apply(self.root)
            self.assertEqual(run.call_count, 1)
            verify.assert_not_called()
            self.assertEqual(json.loads((self.root / 'RELOAD.json').read_text())['exit_code'], 1)
            command = run.call_args.args[0]
            self.assertEqual(command[-1], 'app-a')
            self.assertIn('--no-deps', command)
            self.assertEqual(run.call_args.kwargs['env']['APP_A_IMAGE'], self.image_id)

    def test_changed_tag_is_rejected_before_marker_or_manifest(self):
        self.support.inspect.return_value = {'Id': self.old_id}
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, '标签已变化'):
                release.apply(self.root)
            run.assert_not_called()
        self.atomic.assert_not_called()
        self.assertFalse((self.root / 'ATTEMPT.json').exists())

    def test_missing_or_failed_formal_report_cannot_publish(self):
        (self.root / 'FORMAL_PASS.json').unlink()
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, '证据缺失'):
                release.apply(self.root)
            run.assert_not_called()
        self.atomic.assert_not_called()

    def test_formal_report_failure_is_not_hidden_by_pass_marker(self):
        self.report['formal_quota_checks']['presence_no_amount_reask'] = False
        path = self.evidence / 'formal-report.json'
        path.write_text(json.dumps(self.report))
        receipt = self.root / 'FORMAL_PASS.json'
        data = json.loads(receipt.read_text()); data['report_sha256'] = release.sha(path.read_bytes())
        receipt.write_text(json.dumps(data))
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, '行为检查未通过'):
                release.apply(self.root)
            run.assert_not_called()
        self.atomic.assert_not_called()

    def test_stale_build_binding_cannot_publish(self):
        source = self.evidence / 'source-hashes.json'
        data = json.loads(source.read_text()); data['build_sha256'] = 'stale'
        source.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, '不是当前候选'):
            release.apply(self.root)
        self.atomic.assert_not_called()

    def test_successful_apply_uses_immutable_id_for_manifest_and_compose(self):
        with patch.object(release.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'')) as run, \
                patch.object(release, 'verify'):
            release.apply(self.root)
            self.assertEqual(run.call_args.kwargs['env']['APP_A_IMAGE'], self.image_id)
        self.assertEqual((self.production / 'manifest.env').read_text(), 'APP_A_IMAGE=' + self.image_id + '\n')

    def test_stopped_candidate_can_restore_flag_and_load_old_image(self):
        (self.production / 'manifest.env').write_text('APP_A_IMAGE=' + self.image_id + '\n')
        current = {'Image': self.image_id, 'State': {'Running': False},
                   'Config': {'Env': ['DB_PATH=/app/data/xianyu_data.db'], 'WorkingDir': '/app'},
                   'Mounts': [{'Type': 'volume', 'Name': 'synthetic-data', 'Destination': '/app/data', 'RW': True}]}
        def inspect(name):
            return current if name == release.CONTAINER else {'Id': self.old_id}
        self.support.inspect.side_effect = inspect
        def execute(command, **_kwargs):
            self.assertNotEqual(command[:2], ['docker', 'exec'])
            if command[:2] == ['docker', 'compose']:
                current['Image'] = self.old_id
            return b'ROLLOUT_RESTORE_CHECKED'
        self.support.run = Mock(side_effect=execute)
        release.rollback(self.root, authorized=True)
        command = self.support.run.call_args_list[0].args[0]
        self.assertEqual(command[:2], ['docker', 'run'])
        self.assertIn('--read-only', command)
        self.assertEqual(command[command.index('--network') + 1], 'none')
        self.assertEqual(command[-2], self.old_id)
        self.assertEqual(self.support.run.call_count, 2)
        self.assertEqual((self.production / 'manifest.env').read_text(), 'APP_A_IMAGE=' + self.old_id + '\n')


class RollbackDatabaseTests(unittest.TestCase):
    def test_real_sqlite_restore_is_scoped_and_rejects_conflicts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); database = root / 'current.sqlite3'; backup = root / 'rollout.json'
            old, enabled = None, '{"mode":"on","accounts":[]}'
            db = sqlite3.connect(database)
            db.execute('CREATE TABLE system_settings(key TEXT PRIMARY KEY,value TEXT)')
            db.executemany('INSERT INTO system_settings VALUES(?,?)', [('other', 'unchanged'), ('ai_reply_repair_rollout', enabled)])
            db.commit()
            backup.write_text(json.dumps({'old': old, 'desired': enabled}))
            before = release.sha(json.dumps(old, sort_keys=True, default=str).encode())
            with patch.dict(os.environ, {'DB_PATH': str(database)}):
                exec(compile(release.RESTORE_ROLLOUT_SOURCE, 'restore', 'exec'), {'BACKUP': str(backup), 'BEFORE': before})
                self.assertEqual(db.execute('SELECT * FROM system_settings').fetchall(), [('other', 'unchanged')])
                db.execute("INSERT INTO system_settings VALUES('ai_reply_repair_rollout','new-user-setting')"); db.commit()
                with self.assertRaisesRegex(AssertionError, '其他操作'):
                    exec(compile(release.RESTORE_ROLLOUT_SOURCE, 'restore', 'exec'), {'BACKUP': str(backup), 'BEFORE': before})
                self.assertEqual(db.execute("SELECT value FROM system_settings WHERE key='ai_reply_repair_rollout'").fetchone()[0], 'new-user-setting')
            db.close()


if __name__ == '__main__':
    unittest.main()
