"""发布驱动的副作用门禁回归；不执行 Docker、SSH 或生产写入。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('monthly_release_under_test', ROOT / 'ops/settlement_monthly_release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class MonthlyReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='monthly-release-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def fixture(self):
        unit = self.root / 'candidate'
        unit.mkdir()
        live = self.root / 'live'
        (live / '_rollback').mkdir(parents=True)
        original = b'APP_A_IMAGE=old-image\nUNCHANGED=kept\n'
        (live / 'manifest.env').write_bytes(original)
        (unit / 'release.json').write_text('{}')
        reviewed_hash = release.digest(unit / 'release.json')
        before = {'policies': {'settings': 'same'}, 'settlement_hashes': {'bills': 'same'}}
        prepared = {'status': 'PASS', 'release_hash': reviewed_hash, 'image_id': 'new-id', 'compose_hash': 'same',
                    'before': before, 'other_services': {}, 'files': {'manifest.env': release.sha(original)}, 'manifest_mode': 0o600}
        (unit / 'PREPARED.json').write_text(json.dumps(prepared))
        (unit / 'REVIEWED.json').write_text(json.dumps({'status': 'PASS', 'release_hash': reviewed_hash}))
        helper = SimpleNamespace(check_compose=Mock(return_value='same'), other_services=Mock(return_value={}))
        manifest = {'image': 'new-image'}
        for target, value in [('RELEASE', live), ('helpers', Mock(return_value=(manifest, helper))),
                              ('verify_payload', Mock()), ('check_before', Mock(return_value={'Id': 'old-id'})),
                              ('inspect', Mock(return_value={'Id': 'new-id'})), ('database_report', Mock(return_value=before)),
                              ('remote_verify', Mock(return_value={'status': 'PASS'}))]:
            p = patch.object(release, target, value)
            p.start()
            self.addCleanup(p.stop)
        return unit, live, helper, before

    def test_apply_issues_one_scoped_reload_and_preserves_other_manifest_lines(self):
        unit, live, _helper, _before = self.fixture()
        completed = SimpleNamespace(returncode=0, stdout=b'', stderr=b'')
        with patch.object(release.subprocess, 'run', return_value=completed) as run:
            self.assertEqual(release.remote_apply(unit)['status'], 'PASS')
            self.assertEqual(run.call_count, 1)
            command = run.call_args.args[0]
            self.assertEqual(command[-1], 'app-a')
            self.assertIn('--no-deps', command)
            self.assertIn('--no-build', command)
            self.assertNotIn('restart', command)
        self.assertEqual((live / 'manifest.env').read_text(), 'APP_A_IMAGE=new-image\nUNCHANGED=kept\n')
        self.assertTrue((live / '_rollback/candidate.attempted').is_file())
        self.assertEqual(json.loads((unit / 'RELOAD.json').read_text())['reload_commands'], 1)

    def test_repeated_apply_cannot_run_compose_twice(self):
        unit, _live, _helper, _before = self.fixture()
        with patch.object(release.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=b'', stderr=b'')) as run:
            release.remote_apply(unit)
            with self.assertRaises((RuntimeError, FileExistsError)):
                release.remote_apply(unit)
            self.assertEqual(run.call_count, 1)

    def test_reload_timeout_keeps_attempt_and_does_not_auto_reload(self):
        unit, live, _helper, _before = self.fixture()
        with patch.object(release.subprocess, 'run', side_effect=subprocess.TimeoutExpired('compose', 180)) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                release.remote_apply(unit)
            self.assertTrue((unit / 'ATTEMPT.json').is_file())
            self.assertTrue((live / '_rollback/candidate.attempted').is_file())
            with self.assertRaises(RuntimeError):
                release.remote_apply(unit)
            self.assertEqual(run.call_count, 1)

    def test_missing_or_stale_review_stops_before_any_write(self):
        unit, live, _helper, _before = self.fixture()
        before = (live / 'manifest.env').read_bytes()
        (unit / 'REVIEWED.json').write_text(json.dumps({'status': 'PASS', 'release_hash': 'stale'}))
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaises(RuntimeError):
                release.remote_apply(unit)
            run.assert_not_called()
        self.assertEqual((live / 'manifest.env').read_bytes(), before)
        self.assertFalse((unit / 'ATTEMPT.json').exists())

    def test_ledger_drift_stops_before_reload(self):
        unit, live, _helper, _before = self.fixture()
        before = (live / 'manifest.env').read_bytes()
        release.database_report.return_value = {'policies': {'settings': 'same'}, 'settlement_hashes': {'bills': 'changed'}}
        with patch.object(release.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, '结算账本变化'):
                release.remote_apply(unit)
            run.assert_not_called()
        self.assertEqual((live / 'manifest.env').read_bytes(), before)

    def test_unapproved_rollback_does_not_inspect_or_write(self):
        with patch.object(release, 'helpers') as helpers:
            with self.assertRaisesRegex(RuntimeError, '显式授权'):
                release.remote_rollback(self.root)
            helpers.assert_not_called()

    def test_atomic_failure_preserves_original(self):
        destination = self.root / 'original'
        destination.write_bytes(b'old')
        with patch.object(release.os, 'replace', side_effect=OSError('synthetic failure')):
            with self.assertRaises(OSError):
                release.atomic(destination, b'new')
        self.assertEqual(destination.read_bytes(), b'old')
        self.assertEqual([p.name for p in self.root.iterdir()], ['original'])

    def test_payload_rejects_undeclared_file(self):
        candidate = self.root / 'candidate'
        candidate.mkdir()
        (candidate / 'extra.txt').write_text('undeclared')
        with self.assertRaisesRegex(RuntimeError, '未登记'):
            release.verify_payload(self.root, {'task_files': {}, 'frontend_sources': {}})

    def test_payload_rejects_changed_frozen_source(self):
        candidate = self.root / 'candidate'
        candidate.mkdir()
        (candidate / 'module.py').write_text('value=2')
        with self.assertRaisesRegex(RuntimeError, '摘要变化'):
            release.verify_payload(self.root, {'task_files': {'module.py': release.sha(b'value=1')}, 'frontend_sources': {}})

    def test_payload_rejects_symlink(self):
        candidate = self.root / 'candidate'
        candidate.mkdir()
        original = self.root / 'original'
        original.write_text('synthetic')
        (candidate / 'linked.py').symlink_to(original)
        with self.assertRaisesRegex(RuntimeError, '软链接'):
            release.verify_payload(self.root, {'task_files': {'linked.py': release.digest(original)}, 'frontend_sources': {}})

    def test_rollback_refuses_old_calendar_after_monthly_entry_exists(self):
        current = {'Config': {'Env': ['DB_PATH=data/book.db'], 'WorkingDir': '/app'},
                   'Mounts': [{'Type': 'volume', 'Destination': '/app/data', 'Name': 'synthetic-data'}]}
        with patch.object(release, 'run', return_value=b'{"monthly_entries":1,"read_only":true}') as run:
            with self.assertRaisesRegex(RuntimeError, '禁止回旧七天'):
                release.rollback_monthly_guard(current, 'fixed-old-id')
            command = run.call_args.args[0]
            self.assertIn('type=volume,source=synthetic-data,target=/app/data,readonly', command)
            self.assertIn('none', command)

    def test_rollback_guard_can_inspect_a_stopped_application_independently(self):
        current = {'State': {'Running': False}, 'Config': {'Env': ['DB_PATH=/app/data/book.db'], 'WorkingDir': '/app'},
                   'Mounts': [{'Type': 'bind', 'Destination': '/app/data', 'Source': '/synthetic/data'}]}
        with patch.object(release, 'run', return_value=b'{"monthly_entries":0,"read_only":true}') as run:
            self.assertEqual(release.rollback_monthly_guard(current, 'old-id')['monthly_entries'], 0)
            self.assertEqual(run.call_args.args[0][:3], ['docker', 'run', '--rm'])


if __name__ == '__main__':
    unittest.main()
