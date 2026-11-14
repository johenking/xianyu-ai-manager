#!/usr/bin/env python3
"""只读核验线上基线并准备结算手机优化候选；不提供生产发布入口。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import difflib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'outputs/settlement-mobile-20260915'
NODE = shutil.which('node') or '/opt/homebrew/bin/node'
TASK_FILES = [
    'components/SettlementCenter.tsx', 'components/SettlementCenter.test.tsx',
    'components/settlement.css', 'components/ui/SettlementModal.tsx',
    'components/ui/SettlementModal.css', 'components/ui/SettlementModal.test.tsx',
]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_workspace(kind: str) -> tuple[Path, Path]:
    record = ROOT / 'validation-path.json'
    if not record.exists():
        return ROOT / kind / 'frontend', PROJECT / 'frontend/node_modules'
    local = Path(json.loads(record.read_text())['path'])
    source = ROOT / kind / 'frontend'
    destination = local / kind / 'frontend'
    for path in source.rglob('*'):
        if path.is_file() and 'node_modules' not in path.parts:
            copy(path, destination / path.relative_to(source))
    link = destination / 'node_modules'
    if not link.exists():
        link.symlink_to(local / 'node_modules', target_is_directory=True)
    return destination, local / 'node_modules'


def capture_build(kind: str, frontend: Path) -> None:
    source = frontend.parent / 'static'
    target = ROOT / kind / 'static'
    if source == target:
        return
    for path in source.rglob('*'):
        if path.is_file():
            copy(path, target / path.relative_to(source))


def run(root: Path, name: str, args: list[str], cwd: Path, timeout: int = 180) -> None:
    log = root / (name + '.log')
    if log.exists():
        raise RuntimeError('已有执行记录，请读取原结果：' + str(log))
    with log.open('wb') as output:
        try:
            env = {**os.environ, 'PATH': '/opt/homebrew/bin:' + os.environ.get('PATH', '')}
            code = subprocess.run(args, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            code = 124
        except OSError as error:
            output.write((type(error).__name__ + ': ' + str(error)).encode())
            code = 127
    save(root / (name + '.json'), {'exit_code': code})
    print(json.dumps({'check': name, 'exit_code': code}), flush=True)
    if code:
        raise SystemExit(code)


def baseline() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    if (ROOT / 'baseline.json').exists():
        raise RuntimeError('本次基线已存在，不重复执行')
    registry = json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text())
    source = PROJECT / registry['frontend_source']
    hashes = json.loads((PROJECT / registry['source_hashes']).read_text())
    for name, expected in hashes.items():
        assert sha(source / name) == expected, '最新完整构建源漂移：' + name
    print('SOURCE_HASHES=PASS ' + str(len(hashes)), flush=True)
    # 远端仅读取容器身份、静态字节摘要、当前持久镜像，不读取凭据或业务数据。
    code = '''import hashlib,json,re,subprocess
from pathlib import Path
def run(args):
 p=subprocess.run(args,capture_output=True,timeout=30)
 assert p.returncode==0,'remote_read_failed'
 return p.stdout
i=json.loads(run(['sudo','-n','docker','inspect','app-a-cloud-app-a-1']))[0]
env=Path('/opt/app-suite-cloud/releases/cutover-20260827/manifest.env').read_text()
image=re.findall(r'^APP_A_IMAGE=(.*)$',env,re.M)[0]
p=json.loads(run(['sudo','-n','docker','image','inspect',image]))[0]
inner="""import hashlib,json
from pathlib import Path
p=Path('/app/static')
text={n:(p/n).read_text() for n in ['index.html','.asset-generations.json']}
active=json.loads(text['.asset-generations.json'])['generations'][0]
assert all(n.startswith('assets/') and '..' not in Path(n).parts for n in active)
names=['index.html','.asset-generations.json']+active
print(json.dumps({'static':text,'hashes':{n:hashlib.sha256((p/n).read_bytes()).hexdigest() for n in names},'active_assets':active}))
"""
s=json.loads(run(['sudo','-n','docker','exec','app-a-cloud-app-a-1','python3','-c',inner]))
print(json.dumps({'runtime_image':i['Config']['Image'],'runtime_image_id':i['Image'],
 'container_id':i['Id'],'started_at':i['State']['StartedAt'],'restarts':i['RestartCount'],
 'health':i['State'].get('Health',{}).get('Status'),'persistent_image':image,
 'persistent_image_id':p['Id'],**s}))
'''
    connection = load(PROJECT / 'ops/settlement_workspace_prepare.py', 'mobile_connection')
    result = subprocess.run(connection.ssh_command() + ['python3 -'], input=code.encode(), capture_output=True, timeout=80)
    if result.returncode:
        raise RuntimeError('只读线上核验失败：' + result.stderr.decode(errors='replace')[-400:])
    live = json.loads(result.stdout)
    save(ROOT / 'live-read.json', live)
    assert live['hashes']['index.html'] == registry['index_sha256'], '活跃入口与最新登记不一致'
    assert live['hashes']['.asset-generations.json'] == registry['asset_manifest_sha256'], '代际清单与登记不一致'
    assert live['health'] == 'healthy'
    public = []
    for domain in ['https://xianyu.cxywjx.top', 'https://xianyu-cloud.cxywjx.top']:
        def fetch(path):
            request = urllib.request.Request(domain + path, headers={'User-Agent': 'Mozilla/5.0', 'Cache-Control': 'no-cache'})
            with urllib.request.urlopen(request, timeout=20) as response:
                assert response.status == 200
                return response.read()
        ready = json.loads(fetch('/health/ready'))
        assert ready['status'] == 'ready'
        html = fetch('/').decode()
        for url in re.findall(r'(?:src|href)="([^"]+\.(?:js|css))"', live['static']['index.html']):
            assert url in html
            assert hashlib.sha256(fetch(url)).hexdigest() == live['hashes'][url.removeprefix('/static/')]
        public.append({'domain': domain, 'status': ready['status'], 'migration_version': ready['migration_version']})
    for name in hashes:
        copy(source / name, ROOT / 'baseline/frontend' / name)
    (ROOT / 'baseline/frontend/node_modules').symlink_to(PROJECT / 'frontend/node_modules', target_is_directory=True)
    for name in TASK_FILES:
        path = PROJECT / 'frontend' / name
        if path.is_file():
            copy(path, ROOT / 'maintenance-original' / name)
    save(ROOT / 'baseline.json', {'status': 'PASS', 'recorded_utc': datetime.now(timezone.utc).isoformat(),
                                 'registry': registry, 'source_hashes': hashes, 'live': live, 'public': public})
    print(json.dumps({'status': 'BASELINE_PASS', 'source_files': len(hashes), 'public': public}, ensure_ascii=False), flush=True)


def reproduce() -> None:
    base = json.loads((ROOT / 'baseline.json').read_text())
    frontend, deps = build_workspace('baseline')
    run(ROOT, 'baseline-build-' + datetime.now(timezone.utc).strftime('%H%M%S'), [NODE, str(deps / 'vite/bin/vite.js'), 'build'], frontend)
    capture_build('baseline', frontend)
    static = ROOT / 'baseline/static'
    active = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    checks = {'same_active_assets': set(active) == set(base['live']['active_assets'])}
    checks.update({name: sha(static / name) == base['live']['hashes'][name] for name in ['index.html'] + active})
    save(ROOT / 'baseline-reproduction.json', checks)
    assert all(checks.values()), '未逐字节复现当前线上版本'
    print('BASELINE_REPRODUCTION=PASS', flush=True)


def assemble() -> None:
    base = json.loads((ROOT / 'baseline.json').read_text())
    target = ROOT / 'candidate/frontend'
    target.mkdir(parents=True, exist_ok=False)
    for name in base['source_hashes']:
        copy(ROOT / 'baseline/frontend' / name, target / name)
    (target / 'node_modules').symlink_to(PROJECT / 'frontend/node_modules', target_is_directory=True)
    sync()


def sync() -> None:
    target = ROOT / 'candidate/frontend'
    assert target.is_dir()
    changes = {}
    for name in TASK_FILES:
        source = PROJECT / 'frontend' / name
        assert source.is_file(), name
        copy(source, target / name)
        original = ROOT / 'baseline/frontend' / name
        before = original.read_text() if original.is_file() else ''
        after = source.read_text()
        changes[name] = {'before_sha256': sha(original) if original.is_file() else None, 'after_sha256': sha(source)}
        patch = ROOT / 'patches' / (name.replace('/', '--') + '.patch')
        patch.parent.mkdir(parents=True, exist_ok=True)
        patch.write_text(''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), fromfile='before/' + name, tofile='after/' + name)))
    save(ROOT / 'source-delta.json', changes)
    print('CANDIDATE_SYNCED', flush=True)


def checks(label: str) -> None:
    root = ROOT / label
    root.mkdir(parents=True, exist_ok=False)
    frontend, bins = build_workspace('candidate')
    tests = ['components/SettlementCenter.test.tsx', 'components/ui/SettlementModal.test.tsx',
             'components/ItemKnowledgeModal.test.tsx', 'components/ItemKnowledgeTransferModal.test.tsx',
             'components/ItemList.test.tsx', 'App.test.tsx', 'components/Sidebar.test.tsx']
    run(root, 'tests', [NODE, str(bins / 'vitest/vitest.mjs'), 'run', *tests, '--maxWorkers=1', '--reporter=json', '--outputFile=' + str(root / 'tests-result.json')], frontend)
    run(root, 'typecheck', [NODE, str(bins / 'typescript/bin/tsc'), '--noEmit'], frontend)
    run(root, 'build', [NODE, str(bins / 'vite/bin/vite.js'), 'build'], frontend)
    run(root, 'verify-build', [NODE, 'scripts/verifyBuildOutput.mjs'], frontend)
    capture_build('candidate', frontend)
    active = json.loads((ROOT / 'candidate/static/.asset-generations.json').read_text())['generations'][0]
    text = '\n'.join((ROOT / 'candidate/static' / name).read_text() for name in active if name.endswith('.js'))
    required = json.loads((ROOT / 'baseline.json').read_text())['registry']['required_features']
    assert all(marker in text for marker in required), '档案双向搬运入口缺失'
    save(root / 'result.json', {'status': 'PASS', 'tests': json.loads((root / 'tests-result.json').read_text())['numPassedTests'],
                               'active_assets': active, 'static_hashes': {name: sha(ROOT / 'candidate/static' / name) for name in ['index.html'] + active},
                               'task_sources': {name: sha(frontend / name) for name in TASK_FILES}})


def pack() -> None:
    target = ROOT / 'release-preparation'
    base = json.loads((ROOT / 'baseline.json').read_text())
    frontend = ROOT / 'candidate/frontend'
    static = ROOT / 'candidate/static'
    active = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    current = {name: sha(static / name) for name in ['index.html'] + active}
    matching = []
    browsers = set()
    for file in ROOT.glob('*/result.json'):
        result = json.loads(file.read_text())
        if result.get('status') == 'PASS' and result.get('static_hashes') == current:
            matching.append(str(file.relative_to(ROOT)))
            if result.get('browser'):
                browsers.add(result['browser'])
    assert browsers >= {'chromium', 'webkit'}, '最终构建尚未通过两种浏览器验收'
    knowledge = json.loads((ROOT / 'knowledge-ui/result.json').read_text())
    assert knowledge['status'] == 'PASS' and knowledge['static_hashes'] == current, '最终构建尚未通过档案双向搬运页面回归'
    passed_checks = [name for name in matching if name.startswith('checks')]
    assert passed_checks, '最终构建尚未通过定向测试和构建门禁'
    for name, expected in json.loads((ROOT / passed_checks[-1]).read_text())['task_sources'].items():
        assert sha(frontend / name) == expected == sha(PROJECT / 'frontend' / name), '候选或维护源在验收后变化：' + name
    assert json.loads((ROOT / 'source-audit.json').read_text())['status'] == 'PASS'
    target.mkdir(exist_ok=False)
    old = json.loads(base['live']['static']['.asset-generations.json'])['generations']
    save(static / '.asset-generations.json', {'generations': [active] + [g for g in old if g != active]})
    sources = {p.relative_to(frontend).as_posix(): sha(p) for p in frontend.rglob('*') if p.is_file() and 'node_modules' not in p.parts}
    save(ROOT / 'frontend-source-hashes.json', sources)
    hashes = {name: sha(static / name) for name in ['index.html', '.asset-generations.json'] + active}
    rollback = target / 'rollback-original'
    rollback.mkdir()
    for name in ['index.html', '.asset-generations.json']:
        (rollback / name).write_text(base['live']['static'][name])
        assert sha(rollback / name) == base['live']['hashes'][name]
    save(rollback / 'manifest-pointer.json', {
        'APP_A_IMAGE': base['live']['persistent_image'],
        'image_id': base['live']['persistent_image_id'],
        'index_sha256': base['live']['hashes']['index.html'],
        'asset_manifest_sha256': base['live']['hashes']['.asset-generations.json'],
        'rollback_executed': False,
    })
    save(target / 'manifest.json', {'status': 'PREPARED_NOT_DEPLOYED', 'baseline': base['live'], 'files': hashes,
                                  'frontend_sources': sources, 'source_delta': json.loads((ROOT / 'source-delta.json').read_text()),
                                  'verification_results': matching,
                                  'activation_requires_fresh_baseline': True, 'restart_required': False})
    (target / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY static/ /app/static/\n')
    with tarfile.open(target / 'candidate.tar.gz', 'w:gz') as archive:
        for name in hashes:
            archive.add(static / name, arcname='static/' + name)
        for name in sources:
            archive.add(frontend / name, arcname='frontend-source/' + name)
        archive.add(target / 'manifest.json', arcname='manifest.json')
        archive.add(target / 'Dockerfile', arcname='Dockerfile')
        archive.add(rollback, arcname='rollback-original')
    verified = 0
    with tarfile.open(target / 'candidate.tar.gz', 'r:gz') as archive:
        for name, expected in {**{'static/' + n: h for n, h in hashes.items()},
                               **{'frontend-source/' + n: h for n, h in sources.items()}}.items():
            assert hashlib.sha256(archive.extractfile(name).read()).hexdigest() == expected, name
            verified += 1
    save(target / 'archive-verification.json', {'status': 'PASS', 'verified_files': verified})
    save(target / 'bundle-sha256.json', {'sha256': sha(target / 'candidate.tar.gz')})
    print('PREPARED_NOT_DEPLOYED', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['baseline', 'reproduce', 'assemble', 'sync', 'checks', 'pack'])
    parser.add_argument('--label', default='checks-1')
    args = parser.parse_args()
    if args.mode == 'checks':
        checks(args.label)
    else:
        globals()[args.mode]()
