#!/usr/bin/env python3
"""从已证明同源的前端和线上后端原件组装月内结算候选，不触碰生产。"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

PROJECT = Path(__file__).resolve().parents[1]
TASK = PROJECT / 'outputs/settlement-monthly-20260916'
FRONTEND_ALLOWED = {
    'components/SettlementCenter.tsx', 'components/SettlementCenter.test.tsx', 'components/settlement.css',
    'services/api/settlements.ts', 'types/settlements.ts',
}
MIGRATION_ADDITION = "def _settlement_monthly_v1(cursor: sqlite3.Cursor, db_path: str) -> None:\n    # 只追加月累计读数与确认依据，不改写历史账单、收款或账号配置。\n    from services.settlement_monthly import migrate\n\n    migrate(cursor, db_path)\n\nMIGRATIONS = (*MIGRATIONS, Migration('2026091601', 'settlement_monthly_v1', _settlement_monthly_v1))\n\n\n"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def main():
    paths = json.loads((TASK / 'preparation/validation-path.json').read_text())
    base = json.loads((TASK / 'preparation/baseline.json').read_text())
    assert json.loads((TASK / 'preparation/baseline-reproduction.json').read_text())['exact_source_reproduction']
    assert json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text()) == base['registry'], '发布登记已变化'
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    unit = TASK / 'preparation' / ('freeze-' + stamp)
    unit.mkdir()
    workspace = Path(paths['workspace'])
    front = workspace / ('frontend-' + stamp)
    front.mkdir()
    baseline_source = PROJECT / base['registry']['frontend_source']
    original_hashes = json.loads((PROJECT / base['registry']['source_hashes']).read_text())
    allowed = set(FRONTEND_ALLOWED)
    allowed |= {p.relative_to(PROJECT / 'frontend').as_posix()
                for p in (PROJECT / 'frontend/components/settlement').rglob('*') if p.is_file() and p.suffix in {'.tsx', '.ts', '.css'}}
    for name in set(original_hashes) | allowed:
        source = PROJECT / 'frontend' / name if name in allowed else baseline_source / name
        assert source.is_file(), '前端输入不存在：' + name
        if name not in allowed:
            assert sha(source) == original_hashes[name], '非任务前端基线变化：' + name
        target = front / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    dependencies = Path(paths['frontend']) / 'node_modules'
    (front / 'node_modules').symlink_to(dependencies.resolve(), target_is_directory=True)
    front_hashes = {n: sha(front / n) for n in set(original_hashes) | allowed}
    delta = sorted(n for n in front_hashes if front_hashes[n] != original_hashes.get(n))
    assert set(delta) <= allowed and delta, '前端改动超范围或没有改动'
    backend = unit / 'backend'
    for name in ('services/settlement.py', 'settlement_api.py'):
        assert sha(TASK / 'preparation/original' / name) == sha(TASK / 'preparation/production-original' / name), '维护源原件不是线上基线'
    for name in ('services/settlement.py', 'settlement_api.py', 'services/settlement_monthly.py'):
        target = backend / name
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = (PROJECT / name).read_bytes()
        compile(raw, name, 'exec')
        target.write_bytes(raw)
    before = (TASK / 'preparation/production-original/schema_migrations.py').read_text()
    assert '2026091601' not in before and '2026091502' not in before, '线上基线含非本任务迁移，需重新核对'
    assert before.count('class MigrationRunner:') == 1
    after = before.replace('class MigrationRunner:', MIGRATION_ADDITION + 'class MigrationRunner:', 1)
    original_nodes = [ast.dump(n) for n in ast.parse(before).body]
    candidate_nodes = [ast.dump(n) for n in ast.parse(after).body]
    additions = [ast.dump(n) for n in ast.parse(MIGRATION_ADDITION).body]
    retained = [n for n in candidate_nodes if n not in additions]
    assert retained == original_nodes and len(candidate_nodes) == len(original_nodes) + 2, '迁移文件不是纯追加'
    assert MIGRATION_ADDITION.strip() in (PROJECT / 'schema_migrations.py').read_text(), '维护源未登记本次迁移'
    (backend / 'schema_migrations.py').write_text(after)
    backend_hashes = {n: sha(backend / n) for n in ('services/settlement.py', 'services/settlement_monthly.py', 'settlement_api.py', 'schema_migrations.py')}
    result = {'status': 'FAIL', 'frontend_source': str(front), 'frontend_hashes': front_hashes, 'frontend_delta': delta,
              'backend_source': str(backend), 'backend_hashes': backend_hashes, 'commands': []}
    save(unit / 'inputs.json', result)

    tests = ['components/SettlementCenter.test.tsx', 'components/ui/SettlementModal.test.tsx',
             'components/ItemKnowledgeModal.test.tsx', 'components/ItemKnowledgeTransferModal.test.tsx',
             'components/ItemList.test.tsx', 'App.test.tsx', 'components/Sidebar.test.tsx']
    tests += sorted(n for n in allowed if '.test.' in n and n not in tests)
    static = workspace / ('static-' + stamp)
    # 原构建检查器使用相对路径；只替换路径解析，保留所有原断言。
    checker = (front / 'scripts/verifyBuildOutput.mjs').read_text()
    old_path = "const staticRoot = path.resolve(scriptDir, '../../static');"
    assert checker.count(old_path) == 1
    checker = checker.replace(old_path, 'const staticRoot = ' + json.dumps(str(static)) + ';')
    check_path = unit / 'verifyBuildOutput.mjs'
    check_path.write_text(checker)
    commands = [
        ('types', [str(front / 'node_modules/.bin/tsc'), '--noEmit']),
        ('components', [str(front / 'node_modules/.bin/vitest'), 'run', '--maxWorkers=1', '--no-file-parallelism', *tests]),
        ('build', [str(front / 'node_modules/.bin/vite'), 'build', '--outDir', str(static)]),
        ('build-integrity', ['node', str(check_path)]),
    ]
    try:
        for label, command in commands:
            start = time.monotonic()
            process = subprocess.run(command, cwd=front, capture_output=True, text=True, timeout=180,
                                     env=dict(os.environ, VITE_BUILD_SOURCEMAP='false'))
            (unit / (label + '.log')).write_text(process.stdout + process.stderr)
            result['commands'].append({'check': label, 'exit_code': process.returncode, 'seconds': round(time.monotonic() - start, 2)})
            save(unit / 'result.json', result)
            assert process.returncode == 0, label + ' 检查未通过'
        assert {n: sha(front / n) for n in front_hashes} == front_hashes, '检查期间前端源变化'
        assert all(sha(PROJECT / 'frontend' / n) == front_hashes[n] for n in allowed), '检查期间维护源变化'
        assert all(sha(PROJECT / n) == backend_hashes[n] for n in backend_hashes if n != 'schema_migrations.py'), '检查期间后端源变化'
        assets = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
        result.update(status='PASS', static_dir=str(static), static_hashes={n: sha(static / n) for n in ['index.html', *assets]}, settlement_routes=20)
        save(unit / 'result.json', result)
        save(TASK / 'preparation/candidate-inputs.json', {**result, 'frontend_checks': str(unit / 'result.json')})
    except Exception as error:
        result['error'] = str(error)
        save(unit / 'result.json', result)
        print(json.dumps({'status': 'FAIL', 'check': str(error), 'evidence': str(unit)}, ensure_ascii=False))
        return 1
    print(json.dumps({'status': 'PASS', 'evidence': str(unit), 'frontend_changed': delta, 'frontend_files': len(front_hashes)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
