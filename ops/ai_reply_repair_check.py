#!/usr/bin/env python3
"""断网、无生产挂载条件下验证回复修复、真实数据库迁移及旧镜像兼容。"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile


def configure(path):
    os.environ.update({
        'DB_PATH': str(path), 'SQL_LOG_ENABLED': 'false', 'LOGURU_LEVEL': 'ERROR',
        'ACCOUNT_CREDENTIAL_KEY_FILE': '/tmp/repair-qa-keys/account.key',
        'AI_PROVIDER_KEY_FILE': '/tmp/repair-qa-keys/ai.key',
        'SYSTEM_SECRET_KEY_FILE': '/tmp/repair-qa-keys/system.key',
        'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'PYTHONDONTWRITEBYTECODE': '1',
    })
    Path('/tmp/repair-qa-keys').mkdir(exist_ok=True)
    sys.path[:0] = ['/qa/deps', '/qa', '/app']


def candidate():
    configure('/tmp/repair-qa-application.sqlite3')
    import pytest
    class Results:
        def __init__(self):
            self.passed = 0
            self.failed = []
            self.skipped = []
        def pytest_runtest_logreport(self, report):
            if report.when == 'call' and report.passed:
                self.passed += 1
            if report.failed:
                self.failed.append(report.nodeid)
            if report.skipped:
                self.skipped.append(report.nodeid)
    tests = json.loads(Path('/qa/test-files.json').read_text())
    assert tests and all(name.startswith('tests/test_') and name.endswith('.py') for name in tests)
    recorder, output = Results(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        code = pytest.main(['-q', '-p', 'no:cacheprovider', '--disable-warnings', '--confcutdir=/app/tests',
                            *['/app/' + name for name in tests]], plugins=[recorder])
    # 把完整合成测试输出交给外层的任务日志保存，不向真实应用写测试数据。
    print(output.getvalue(), flush=True)
    assert int(code) == 0 and recorder.passed >= 20 and not recorder.skipped, '候选回归未完整通过'
    import subprocess
    smoke = subprocess.run([sys.executable, '/qa/formal_quota_replay_candidate.py', '--offline-smoke',
                            '--output', '/tmp/formal-contract-smoke/formal-report.json', '--max-calls', '17'],
                           capture_output=True, text=True, timeout=60)
    if smoke.returncode:
        print(smoke.stderr[-3500:], flush=True)
    assert smoke.returncode == 0, '正式回放器离线完整演练失败'
    smoke_report = json.loads(Path('/tmp/formal-contract-smoke/formal-report.json').read_text())
    assert smoke_report['provenance']['model_output'] == 'synthetic_offline_contract_smoke'
    assert smoke_report['formal_quota_passed'] is False and smoke_report['turn_count'] == 8
    return {'status': 'PASS', 'tests_passed': recorder.passed, 'tests_failed': recorder.failed,
            'tests_skipped': recorder.skipped, 'network': 'none', 'production_mounts': False,
            'formal_harness_offline_smoke': 'PASS', 'offline_provider_network_calls': 0}


def migration():
    path = Path('/migration/working.sqlite3')
    configure('/tmp/repair-migration-singleton.sqlite3')
    from schema_migrations import MIGRATIONS, MigrationRunner
    connection = sqlite3.connect(path)
    connection.execute('PRAGMA foreign_keys=ON')
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == '2026091501'
    tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    columns = {name: [r[1] for r in connection.execute('PRAGMA table_info("' + name.replace('"', '""') + '")')] for name in tables}
    def contents():
        output = {}
        for name in tables:
            if name == 'schema_migrations':
                continue
            quoted = '"' + name.replace('"', '""') + '"'
            selection = ','.join('"' + col.replace('"', '""') + '"' for col in columns[name])
            digest, count = hashlib.sha256(), 0
            for row in connection.execute('SELECT ' + selection + ' FROM ' + quoted):
                digest.update(json.dumps(row, ensure_ascii=False, default=str, separators=(',', ':')).encode() + b'\n')
                count += 1
            output[name] = {'rows': count, 'hash': digest.hexdigest()}
        return output
    before = contents()
    versions = connection.execute('SELECT * FROM schema_migrations ORDER BY version').fetchall()
    target = [value for value in MIGRATIONS if value.version == '2026091502']
    assert len(target) == 1
    runner = MigrationRunner(connection, str(path), migrations=target, backup_enabled=False)
    assert runner.run() == ['2026091502']
    assert contents() == before
    assert connection.execute("SELECT * FROM schema_migrations WHERE version<>'2026091502' ORDER BY version").fetchall() == versions
    assert runner.run() == []
    assert contents() == before
    new_tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")} - set(tables)
    assert new_tables == {'ai_reply_jobs'}
    assert connection.execute('SELECT COUNT(*) FROM ai_reply_jobs').fetchone()[0] == 0
    current_columns = {row[1] for row in connection.execute('PRAGMA table_info(ai_conversation_sessions)')}
    assert current_columns - set(columns['ai_conversation_sessions']) == {'pending_question_requested_field', 'pending_question_purpose'}
    assert connection.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    connection.close()
    return {'status': 'PASS', 'unchanged_old_tables': len(before), 'new_empty_tables': 1,
            'added_columns': 2, 'migration_applied': ['2026091502'], 'idempotent': True, 'foreign_key_errors': 0}


def compatibility(previous=False):
    path = Path('/compat/repair.sqlite3')
    configure('/tmp/repair-compat-singleton.sqlite3')
    from db_manager import DBManager
    db = DBManager(str(path))
    try:
        if not previous:
            admin = db.get_user_by_username('admin')
            assert admin
            assert db.save_cookie('repair-compat-account', 'unb=repair-compat; cookie2=synthetic-only', admin['id'])
            db.set_system_setting('repair_compat_marker', 'candidate')
            assert db.conn.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == '2026091502'
            assert db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='ai_reply_jobs'").fetchone()
        else:
            assert db.get_system_setting('repair_compat_marker') == 'candidate'
            assert db.conn.execute("SELECT COUNT(*) FROM cookies WHERE id='repair-compat-account'").fetchone()[0] == 1
            db.set_system_setting('repair_compat_marker', 'previous-roundtrip')
            assert db.get_system_setting('repair_compat_marker') == 'previous-roundtrip'
            assert db.conn.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == '2026091502'
            assert db.conn.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        return {'status': 'PASS', 'image_role': 'previous' if previous else 'candidate',
                'new_schema_preserved': True, 'old_code_read_write': previous, 'synthetic_only': True}
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['candidate', 'migration', 'candidate-compat', 'previous-compat'])
    options = parser.parse_args()
    result = {'candidate': candidate, 'migration': migration,
              'candidate-compat': lambda: compatibility(False),
              'previous-compat': lambda: compatibility(True)}[options.mode]()
    print(json.dumps(result, ensure_ascii=False), flush=True)
