#!/usr/bin/env python3
"""从已核验的线上原件和隔离前端组装结算发布包，不连接云端。"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import tarfile

PROJECT = Path(__file__).resolve().parents[1]
EVIDENCE = PROJECT / 'outputs/settlement-release-20260915'
FRONTEND_FILES = (
    'App.tsx', 'components/Sidebar.tsx', 'components/SettlementCenter.tsx',
    'services/api.ts', 'services/api/settlements.ts', 'types.ts', 'types/settlements.ts',
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def added_statements_only(before, after, count):
    original = [ast.dump(n) for n in ast.parse(before).body]
    new = [ast.dump(n) for n in ast.parse(after).body]
    remaining = iter(new)
    for node in original:
        assert any(node == candidate for candidate in remaining), '改动了原有顶层语句'
    assert len(new) - len(original) == count


def main():
    baseline = json.loads((EVIDENCE / 'baseline.json').read_text())
    verified = json.loads((PROJECT / 'outputs/settlement-center-20260915/final-validation.json').read_text())
    ui = json.loads((EVIDENCE / 'frontend/release-manifest.json').read_text())
    assert verified['status'] == 'PASS'
    proof = (EVIDENCE / 'frontend/baseline-reproduction.txt').read_text()
    assert 'baseline_core_mismatches=0' in proof and 'index_match=true' in proof
    assert ui['baseline_live_verified'] and ui['source_delta_exact_7']
    assert set(ui['actual_delta_files']) == set(FRONTEND_FILES)
    frontend = EVIDENCE / 'frontend/candidate-source'
    static = EVIDENCE / 'frontend/candidate-static'
    previous_static = PROJECT / 'outputs/qr-login-atomic-20260915/ui/static'
    previous_generation = json.loads((previous_static / '.asset-generations.json').read_text())['generations'][0]
    for name in ['index.html', *previous_generation]:
        assert sha(previous_static / name) == baseline['files']['static/' + name], '前端生产基线改变'
    original_frontend = EVIDENCE / 'frontend/baseline-source'
    original_app = (original_frontend / 'App.tsx').read_text()
    candidate_app = (frontend / 'App.tsx').read_text()
    for addition in ["  settlements: () => import('./components/SettlementCenter'),\n",
                     'const SettlementCenter = lazy(pageLoaders.settlements);\n',
                     "      case 'settlements': return <SettlementCenter />;\n"]:
        assert candidate_app.count(addition) == 1
        candidate_app = candidate_app.replace(addition, '', 1)
    assert candidate_app == original_app, 'App 包含结算接线以外的改动'
    for name in ['services/settlement.py', 'settlement_api.py']:
        assert sha(PROJECT / name) == verified['files'][name]['sha256'], f'已测后端文件改变: {name}'
    for name in ['components/SettlementCenter.tsx', 'services/api/settlements.ts', 'types/settlements.ts']:
        assert sha(frontend / name) == verified['files']['frontend/' + name]['sha256'], f'已测前端文件改变: {name}'
    assert sha(static / 'index.html') == ui['candidate_index_sha256']
    previous = PROJECT / 'outputs/qr-login-atomic-20260915/candidate/static/.asset-generations.json'
    assert sha(previous) == baseline['files']['static/.asset-generations.json']
    assert (PROJECT / 'ops/settlement_release_check.py').is_file(), '候选验收脚本尚未完成'

    unit = 'settlement-release-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    root = EVIDENCE / 'releases' / unit
    root.mkdir(parents=True, exist_ok=False)
    candidate = root / 'candidate'
    (candidate / 'services').mkdir(parents=True)
    (root / 'diffs').mkdir()
    (root / 'qa').mkdir()
    for name in ('reply_server.py', 'schema_migrations.py'):
        before = (EVIDENCE / 'original' / name).read_text()
        assert hashlib.sha256(before.encode()).hexdigest() == baseline['files'][name]
        if name == 'reply_server.py':
            anchor = 'include_domain_routers(app)'
            assert before.count(anchor) == 1 and 'install_settlement_routes' not in before
            after = before.replace(anchor,
                'from settlement_api import install as install_settlement_routes\n'
                'install_settlement_routes(orders_router, get_current_user, lambda: db_manager)\n' + anchor, 1)
        else:
            anchor = '\nclass MigrationRunner:'
            assert before.count(anchor) == 1 and '2026091501' not in before
            after = before.replace(anchor,
                "\nfrom services.settlement import migrate as _settlement_center_v1\n"
                "MIGRATIONS = (*MIGRATIONS, Migration('2026091501', 'settlement_center_v1', _settlement_center_v1))\n"
                + anchor, 1)
        compile(after, name, 'exec')
        added_statements_only(before, after, 2)
        (candidate / name).write_text(after)
        (root / 'diffs' / (name + '.diff')).write_text(''.join(difflib.unified_diff(
            before.splitlines(True), after.splitlines(True), fromfile='production/' + name, tofile='candidate/' + name)))
    for name in ('services/settlement.py', 'settlement_api.py'):
        shutil.copy2(PROJECT / name, candidate / name)
    for name in FRONTEND_FILES:
        target = candidate / 'frontend' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(frontend / name, target)

    new_generation = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    old_generations = json.loads(previous.read_text())['generations']
    for name in new_generation:
        assert name.startswith('assets/') and '..' not in Path(name).parts
        target = candidate / 'static' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(static / name, target)
    shutil.copy2(static / 'index.html', candidate / 'static/index.html')
    save(candidate / 'static/.asset-generations.json', {'generations': [new_generation] + [g for g in old_generations if g != new_generation]})
    # 旧资源直接继承基底，新入口和本代资源来自同一次构建。
    for name in new_generation:
        if 'static/' + name in baseline['files']:
            assert sha(candidate / 'static' / name) == baseline['files']['static/' + name], '同名静态资源内容冲突'
    shutil.copy2(PROJECT / 'ops/settlement_release.py', root / 'settlement_release.py')
    shutil.copy2(PROJECT / 'ops/qr_login_activate_once.py', root / 'support.py')
    shutil.copy2(PROJECT / 'ops/settlement_release_check.py', root / 'qa/settlement_release_check.py')
    (root / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n')
    task_files = {p.relative_to(candidate).as_posix(): sha(p) for p in sorted(candidate.rglob('*')) if p.is_file()}
    manifest = {
        'release_id': unit, 'image': 'xianyu-ai-manager:' + unit, 'baseline': baseline,
        'task_files': task_files, 'frontend_source': str(frontend), 'frontend_evidence': ui,
        'release_script_sha256': sha(root / 'settlement_release.py'),
        'support_sha256': sha(root / 'support.py'), 'qa_sha256': sha(root / 'qa/settlement_release_check.py'),
        'scope': '结算中心；保留既有账号配置、聊天、扫码、发货和扩展',
    }
    save(root / 'release.json', manifest)
    with tarfile.open(root / 'bundle.tgz', 'w:gz') as archive:
        for name in ('candidate', 'qa', 'release.json', 'Dockerfile', 'support.py', 'settlement_release.py'):
            archive.add(root / name, arcname=name)
    save(EVIDENCE / 'active-release.json', {'root': str(root), 'remote_root': '/home/ubuntu/' + unit, 'bundle_sha256': sha(root / 'bundle.tgz')})
    print(json.dumps({'status': 'ASSEMBLED', 'root': str(root), 'image': manifest['image'],
                      'task_files': len(task_files), 'bundle_bytes': (root / 'bundle.tgz').stat().st_size,
                      'production_written': False}, ensure_ascii=False))


if __name__ == '__main__':
    main()
