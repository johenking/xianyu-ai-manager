"""原子静态发布的隔离回归；所有Docker/SSH均为测试替身。"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('cards_release_test', ROOT / 'ops/settlement_partner_inline_release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class CardsReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='cards-release-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.live = self.root / 'live'
        self.stage = self.root / 'stage'
        for root in (self.live, self.stage):
            (root / 'assets').mkdir(parents=True)
        (self.live / 'index.html').write_text('old-index')
        (self.live / '.asset-generations.json').write_text('old-generations')
        (self.live / 'assets/old.js').write_text('old-asset')
        (self.stage / 'index.html').write_text('new-index')
        (self.stage / '.asset-generations.json').write_text('new-generations')
        (self.stage / 'assets/new.js').write_text('new-asset')
        self.hashes = {n: release.sha(self.stage / n) for n in ('index.html', '.asset-generations.json', 'assets/new.js')}
        self.old_index = release.sha(self.live / 'index.html')
        self.old_generations = release.sha(self.live / '.asset-generations.json')

    def install(self, hashes=None, indices=None, generations=None):
        code = release.INSTALL.replace("Path('/app/static')", 'Path(' + repr(str(self.live)) + ')')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exec(compile(code, 'isolated-install', 'exec'), {'STAGE': str(self.stage), 'HASHES': hashes or self.hashes,
                'OLD_INDEX': indices or [self.old_index], 'OLD_MANIFEST': generations or [self.old_generations]})
        return json.loads(output.getvalue())

    def test_assets_and_generation_commit_before_entry(self):
        original_replace = release.os.replace
        order = []
        def record(source, destination):
            order.append(Path(destination).relative_to(self.live).as_posix())
            original_replace(source, destination)
        with patch.object(release.os, 'replace', side_effect=record):
            self.assertEqual(self.install()['status'], 'PASS')
        self.assertEqual(order, ['assets/new.js', '.asset-generations.json', 'index.html'])
        self.assertEqual((self.live / 'assets/old.js').read_text(), 'old-asset')

    def test_existing_identical_asset_is_not_rewritten(self):
        (self.live / 'assets/new.js').write_text('new-asset')
        original = (self.live / 'assets/new.js').stat().st_mtime_ns
        self.install()
        self.assertEqual((self.live / 'assets/new.js').stat().st_mtime_ns, original)

    def test_immutable_collision_stops_before_switch(self):
        (self.live / 'assets/new.js').write_text('other-content')
        with self.assertRaisesRegex(AssertionError, 'immutable_collision'):
            self.install()
        self.assertEqual(release.sha(self.live / 'index.html'), self.old_index)
        self.assertEqual(release.sha(self.live / '.asset-generations.json'), self.old_generations)

    def test_payload_corruption_stops_before_assets(self):
        (self.stage / 'assets/new.js').write_text('corrupt')
        with self.assertRaisesRegex(AssertionError, 'staged_hash_changed'):
            self.install()
        self.assertFalse((self.live / 'assets/new.js').exists())

    def test_newer_entry_cannot_be_overwritten(self):
        (self.live / 'index.html').write_text('newer-independent-release')
        with self.assertRaisesRegex(AssertionError, 'entry_changed'):
            self.install()
        self.assertFalse((self.live / 'assets/new.js').exists())

    def test_atomic_failure_preserves_original(self):
        path = self.root / 'manifest.env'
        path.write_bytes(b'original')
        with patch.object(release.os, 'replace', side_effect=OSError('synthetic failure')):
            with self.assertRaises(OSError):
                release.atomic(path, b'candidate')
        self.assertEqual(path.read_bytes(), b'original')
        self.assertFalse(list(self.root.glob('manifest.env.settlement-*')))

    def test_static_rollback_preserves_new_assets_and_never_restores_data(self):
        self.install()
        (self.stage / 'index.html').write_text('old-index')
        (self.stage / '.asset-generations.json').write_text('old-generations')
        self.install({n: release.sha(self.stage / n) for n in ('index.html', '.asset-generations.json')},
                     [self.old_index, self.hashes['index.html']], [self.old_generations, self.hashes['.asset-generations.json']])
        self.assertEqual(release.sha(self.live / 'index.html'), self.old_index)
        self.assertTrue((self.live / 'assets/new.js').exists())
        self.assertTrue((self.live / 'assets/old.js').exists())

    def test_image_verification_rejects_undeclared_source(self):
        raw = {'preserved_hashes': {'unexpected.py': 'unapproved'}, 'static_original': {'index.html': 'index', '.asset-generations.json': 'generation'}}
        expected = release.inventory_hashes(raw)
        del expected['unexpected.py']
        with patch.object(release, 'run', return_value=json.dumps(raw).encode()):
            with self.assertRaisesRegex(RuntimeError, 'unexpected.py'):
                release.verify_image('synthetic-image', expected)

    def test_readonly_snapshot_supports_without_rowid_tables(self):
        database = self.root / 'synthetic.sqlite3'
        with sqlite3.connect(database) as db:
            db.execute('CREATE TABLE settlement_test(k TEXT PRIMARY KEY,v INTEGER) WITHOUT ROWID')
            db.execute("INSERT INTO settlement_test VALUES('synthetic', 123)")
        original = release.sha(database)
        output = io.StringIO()
        with patch.dict(release.os.environ, {'DB_PATH': str(database)}), contextlib.redirect_stdout(output):
            exec(compile(release.BUSINESS_SNAPSHOT, 'readonly-test', 'exec'), {})
        self.assertEqual(json.loads(output.getvalue())['settlement_test']['rows'], 1)
        self.assertEqual(release.sha(database), original)

    def fixture_apply(self):
        unit = self.root / 'settlement-partner-inline-20260916T000000Z'
        unit.mkdir()
        (unit / 'static').mkdir()
        release_dir = self.root / 'release'
        (release_dir / '_rollback').mkdir(parents=True)
        original = b'APP_A_IMAGE=old-image\nUNRELATED=unchanged\n'
        (release_dir / 'manifest.env').write_bytes(original)
        for n in ('support.py', 'deploy.py', 'release.json'):
            (unit / n).write_text('{}')
        before = {'preserved_hashes': {'backend.py': 'original'}, 'release_config_hashes': {}, 'settlement_tables': {},
                  'index_sha256': self.old_index, 'asset_manifest_sha256': self.old_generations,
                  'manifest_sha256': release.sha_bytes(original), 'static_original': {'index.html': 'old-index', '.asset-generations.json': 'old-generations'}}
        after = {**before, 'preserved_hashes': {**before['preserved_hashes'], 'static/assets/new.js': self.hashes['assets/new.js']},
                 'status': 'ready', 'health': 'healthy', 'index_sha256': self.hashes['index.html'], 'asset_manifest_sha256': self.hashes['.asset-generations.json'], 'persistent_image_id': 'new-id'}
        manifest = {'release_id': unit.name, 'image': 'new-image', 'files': self.hashes}
        (unit / 'BUILD.json').write_text(json.dumps({'status': 'PASS', 'image_id': 'new-id', 'before': before}))
        (unit / 'REVIEWED.json').write_text(json.dumps({'status': 'PASS', 'image_id': 'new-id', 'release_sha256': release.sha(unit / 'release.json')}))
        h = SimpleNamespace(check_continuity=lambda *_: {'process': True})
        for name, value in [('RELEASE', release_dir), ('support', Mock(return_value=(h, manifest))),
                            ('snapshot', Mock(side_effect=[before, after])), ('assert_baseline', Mock()),
                            ('verify_payload', Mock()), ('install', Mock(return_value={'status': 'PASS'})),
                            ('run', Mock(return_value=b'[{"Id":"new-id"}]'))]:
            p = patch.object(release, name, value); p.start(); self.addCleanup(p.stop)
        return unit, release_dir

    def test_apply_once_preserves_manifest_and_never_restarts(self):
        unit, directory = self.fixture_apply()
        result = release.remote_apply(unit)
        self.assertEqual(result['status'], 'PASS')
        self.assertFalse(result['backend_restarted'])
        self.assertEqual((directory / 'manifest.env').read_bytes(), b'APP_A_IMAGE=new-image\nUNRELATED=unchanged\n')
        self.assertTrue((directory / '_rollback' / unit.name / 'rollback.sh').is_file())
        commands = [call.args[0] for call in release.run.call_args_list]
        self.assertFalse(any('compose' in c or 'restart' in c for c in commands))
        with self.assertRaisesRegex(RuntimeError, '已有发布尝试'):
            release.remote_apply(unit)
        self.assertEqual(release.install.call_count, 1)

    def test_stale_review_stops_without_docker_or_attempt(self):
        unit, _directory = self.fixture_apply()
        (unit / 'REVIEWED.json').write_text(json.dumps({'status': 'PASS', 'image_id': 'new-id', 'release_sha256': 'wrong-version'}))
        with self.assertRaisesRegex(RuntimeError, '匹配版本审查'):
            release.remote_apply(unit)
        release.run.assert_not_called()
        self.assertFalse((unit / 'ATTEMPT.json').exists())

    def test_image_tag_drift_stops_before_writing(self):
        unit, directory = self.fixture_apply()
        original = (directory / 'manifest.env').read_bytes()
        release.run.return_value = b'[{"Id":"other-id"}]'
        with self.assertRaisesRegex(RuntimeError, '标签漂移'):
            release.remote_apply(unit)
        self.assertEqual((directory / 'manifest.env').read_bytes(), original)
        self.assertFalse((unit / 'ATTEMPT.json').exists())


if __name__ == '__main__':
    unittest.main()
