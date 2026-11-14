#!/usr/bin/env python3
"""从当前结算发布源恢复商品档案双向搬运，冻结最小前端差异。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import subprocess

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'outputs/item-knowledge-restore-20260915'
PRIOR = PROJECT / 'outputs/settlement-workspace-20260915/frontend/source'
FRONTEND = ROOT / 'candidate/frontend'
STATIC = ROOT / 'candidate/static'


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def copy(source: Path, target: Path) -> None:
    # 文件提供器上的文件逐字节复制，避免 fcopyfile 长时间阻塞。
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())


def run(name: str, args: list[str], timeout: int = 120) -> None:
    log = ROOT / (name + '.log')
    if log.exists():
        raise RuntimeError('已有执行记录，请先核对：' + str(log))
    with log.open('wb') as output:
        try:
            result = subprocess.run(args, cwd=FRONTEND, stdout=output, stderr=subprocess.STDOUT, timeout=timeout)
            code = result.returncode
        except subprocess.TimeoutExpired:
            code = 124
    save(ROOT / (name + '.json'), {'exit_code': code})
    print(json.dumps({'check': name, 'exit_code': code}), flush=True)
    if code:
        raise SystemExit(code)


def assemble() -> None:
    baseline = json.loads((ROOT / 'baseline.json').read_text())
    assert not FRONTEND.exists(), '候选已存在，请读取现有记录'
    for directory, dirs, files in os.walk(PRIOR, followlinks=False):
        dirs[:] = [name for name in dirs if name not in {'node_modules', '.git', '.vite'}]
        for name in files:
            source = Path(directory) / name
            if source.is_symlink():
                continue
            copy(source, FRONTEND / source.relative_to(PRIOR))
    (FRONTEND / 'node_modules').symlink_to(PROJECT / 'frontend/node_modules', target_is_directory=True)
    run('baseline-build', ['node', str(PROJECT / 'frontend/node_modules/vite/bin/vite.js'), 'build'])
    active = json.loads((STATIC / '.asset-generations.json').read_text())['generations'][0]
    expected_active = json.loads(baseline['static']['.asset-generations.json'])['generations'][0]
    checks = {'same_active_assets': set(active) == set(expected_active)}
    for name in ['index.html'] + active:
        checks[name] = sha(STATIC / name) == baseline['files'].get('static/' + name)
    save(ROOT / 'baseline-reproduction.json', checks)
    assert all(checks.values()), '当前发布源未逐字节复现线上构建'

    restored = ['components/ItemKnowledgeModal.tsx', 'components/ItemKnowledgeTransferModal.tsx']
    for name in restored:
        copy(PROJECT / 'frontend' / name, FRONTEND / name)
    # 只恢复商品档案 API 区段，保留基线中其他功能的当前状态。
    name = 'services/api/ai.ts'
    before = (FRONTEND / name).read_text()
    maintenance = (PROJECT / 'frontend' / name).read_text()
    begin = maintenance.index('export interface AIItemKnowledgeTargetRef {')
    end = maintenance.index('export const saveAIItemKnowledgeDraft', begin)
    old_begin = before.index('export const copyAIItemKnowledge')
    old_end = before.index('export const saveAIItemKnowledgeDraft', old_begin)
    (FRONTEND / name).write_text(before[:old_begin] + maintenance[begin:end] + before[old_end:])
    restored.append(name)
    for name in ['components/ItemKnowledgeModal.test.tsx', 'components/ItemKnowledgeTransferModal.test.tsx']:
        copy(PROJECT / 'frontend' / name, FRONTEND / name)
    changes = {}
    for name in restored:
        original = (PRIOR / name).read_text() if (PRIOR / name).exists() else ''
        current = (FRONTEND / name).read_text()
        changes[name] = {'before_sha256': sha(PRIOR / name) if (PRIOR / name).exists() else None,
                         'after_sha256': sha(FRONTEND / name)}
        target = ROOT / 'patches' / (name.replace('/', '--') + '.patch')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(''.join(difflib.unified_diff(original.splitlines(True), current.splitlines(True),
                                                     fromfile='before/' + name, tofile='after/' + name)))
    save(ROOT / 'source-delta.json', {'files': changes, 'scope': '商品档案双向搬运；其他前端源保持当前结算基线'})
    print(json.dumps({'status': 'ASSEMBLED', 'restored_files': restored}, ensure_ascii=False), flush=True)


def checks() -> None:
    run('frontend-tests', ['node', str(PROJECT / 'frontend/node_modules/vitest/vitest.mjs'), 'run',
                          'components/ItemKnowledgeModal.test.tsx', 'components/ItemKnowledgeTransferModal.test.tsx',
                          'components/ItemList.test.tsx', '--maxWorkers=1', '--reporter=json',
                          '--outputFile=' + str(ROOT / 'frontend-tests-result.json')])
    run('typecheck', ['node', str(PROJECT / 'frontend/node_modules/typescript/bin/tsc'), '--noEmit'])
    run('candidate-build', ['node', str(PROJECT / 'frontend/node_modules/vite/bin/vite.js'), 'build'])
    run('verify-build', ['node', 'scripts/verifyBuildOutput.mjs'])
    active = json.loads((STATIC / '.asset-generations.json').read_text())['generations'][0]
    text = '\n'.join((STATIC / name).read_text() for name in active if name.endswith('.js'))
    required = ['档案搬运', '从其他商品导入', '复制到其他商品', '导入后直接发布', '覆盖后直接发布', 'source_cookie_id', 'source_item_id']
    assert all(marker in text for marker in required), '活跃构建缺少双向搬运入口或请求字段'
    baseline = json.loads((ROOT / 'baseline.json').read_text())
    old = json.loads(baseline['static']['.asset-generations.json'])['generations']
    save(STATIC / '.asset-generations.json', {'generations': [active] + [entry for entry in old if entry != active]})
    save(ROOT / 'checks.json', {'status': 'PASS', 'recorded_utc': datetime.now(timezone.utc).isoformat(),
                               'active_assets': active, 'required_markers': required,
                               'tests': json.loads((ROOT / 'frontend-tests-result.json').read_text()).get('numPassedTests')})
    print('CANDIDATE_CHECKS=PASS', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['assemble', 'checks'])
    args = parser.parse_args()
    {'assemble': assemble, 'checks': checks}[args.mode]()
