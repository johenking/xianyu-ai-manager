"""发布失败后的恢复只改变应改变的声明或应用，不覆盖数据库。"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import sqlite3

import pytest


@pytest.fixture
def release_case(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / 'ops/settlement_release.py'
    spec = importlib.util.spec_from_file_location('settlement_release_test_module', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    release = tmp_path / 'release'
    release.mkdir()
    root = tmp_path / 'unit'
    root.mkdir()
    (release / 'manifest.env').write_text('APP_A_IMAGE=fixture-new\nOTHER=keep\n')
    prepared = {'image_id': 'new-id', 'runtime': {'mounts': 'same'},
                'files': {name: 'unchanged' for name in module.CONFIG_FILES}, 'manifest_mode': 0o600}
    module.save(root / 'PREPARED.json', prepared)
    manifest = {'image': 'fixture-new', 'baseline': {'image': 'fixture-old', 'image_id': 'old-id'}}
    helper = SimpleNamespace(runtime_signature=lambda _: {'mounts': 'same'},
                             files_fingerprint=lambda: prepared['files'])
    monkeypatch.setattr(module, 'RELEASE', release)
    monkeypatch.setattr(module, 'load', lambda _: (manifest, helper))
    state = {'image': 'old-id', 'running': True}

    def inspect(name):
        return {'Image': state['image'], 'State': {'Running': state['running'], 'Health': {'Status': 'healthy'}}} if name == module.CONTAINER else {'Id': 'old-id'}

    def switch_image(*args, **kwargs):
        state['image'] = 'old-id'
        return b''

    commands = Mock(side_effect=switch_image)
    monkeypatch.setattr(module, 'inspect', inspect)
    monkeypatch.setattr(module, 'run', commands)
    return module, root, release, state, commands


def test_manifest_only_recovery_does_not_reload_running_baseline(release_case):
    module, root, release, _, commands = release_case
    module.rollback(root, True)
    assert (release / 'manifest.env').read_text() == 'APP_A_IMAGE=fixture-old\nOTHER=keep\n'
    commands.assert_not_called()
    record = module.json.loads((root / 'ROLLED_BACK.json').read_text())
    assert record['manifest_only'] and record['reload_commands'] == 0
    assert record['database_restored'] is False


def test_candidate_recovery_only_recreates_app_a(release_case):
    module, root, release, state, commands = release_case
    state['image'] = 'new-id'
    module.rollback(root, True)
    commands.assert_called_once()
    args = commands.call_args.args[0]
    assert args[-1] == 'app-a' and '--no-deps' in args and '--no-build' in args
    assert commands.call_args.kwargs['env']['APP_A_IMAGE'] == 'fixture-old'
    assert (release / 'manifest.env').read_text() == 'APP_A_IMAGE=fixture-old\nOTHER=keep\n'
    assert module.json.loads((root / 'ROLLED_BACK.json').read_text())['database_restored'] is False


def test_newer_deployment_cannot_be_overwritten(release_case):
    module, root, release, state, commands = release_case
    state['image'] = 'unrelated-newer-image'
    with pytest.raises(RuntimeError, match='newer deployment'):
        module.rollback(root, True)
    assert (release / 'manifest.env').read_text() == 'APP_A_IMAGE=fixture-new\nOTHER=keep\n'
    commands.assert_not_called()


def test_stopped_baseline_requires_starting_app_a(release_case):
    module, root, _, state, commands = release_case
    state['running'] = False
    module.rollback(root, True)
    commands.assert_called_once()
    assert commands.call_args.args[0][-1] == 'app-a'
    record = module.json.loads((root / 'ROLLED_BACK.json').read_text())
    assert record['reload_commands'] == 1 and record['database_restored'] is False


@pytest.mark.parametrize('base_schema', ['2026091403', '2026091501'])
def test_migration_rehearsal_preserves_existing_ledger(release_case, tmp_path, monkeypatch, capsys, base_schema):
    """首版可以加空表；再发布时必须完整保留既有账单及收款。"""
    module = release_case[0]
    from services.settlement import migrate

    database = tmp_path / 'synthetic.sqlite3'
    conn = sqlite3.connect(database)
    conn.execute('CREATE TABLE schema_migrations(version TEXT PRIMARY KEY)')
    conn.execute('INSERT INTO schema_migrations VALUES(?)', (base_schema,))
    conn.execute('CREATE TABLE legacy_orders(id INTEGER PRIMARY KEY, amount INTEGER)')
    conn.execute('INSERT INTO legacy_orders VALUES(1, 12345)')
    if base_schema == '2026091501':
        migrate(conn.cursor(), str(database))
        conn.execute("INSERT INTO settlement_bills(owner_user_id,account_id,period_start,period_end,source_revision,source_fingerprint,status,owner_share_cents,partner_share_cents) VALUES(1,'synthetic','2026-09-01','2026-09-08','r','f','confirmed',1000,2000)")
        conn.execute("INSERT INTO settlement_receipts(owner_user_id,bill_id,idempotency_key,amount_cents) VALUES(1,1,'synthetic-payment',300)")
    conn.commit()
    conn.close()
    monkeypatch.setenv('SETTLEMENT_BASE_SCHEMA', base_schema)
    code = module.MIGRATION_CHECK.replace("'/migration/working.sqlite3'", repr(str(database)))
    exec(compile(code, 'isolated-migration-rehearsal', 'exec'), {})
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert report['status'] == 'PASS'
    assert report['new_empty_tables'] == (6 if base_schema == '2026091403' else 0)
    with sqlite3.connect(database) as checked:
        assert checked.execute('SELECT amount FROM legacy_orders').fetchone()[0] == 12345
        assert checked.execute('SELECT COUNT(*) FROM settlement_bills').fetchone()[0] == (1 if base_schema == '2026091501' else 0)
        if base_schema == '2026091501':
            assert checked.execute('SELECT amount_cents FROM settlement_receipts').fetchone()[0] == 300
