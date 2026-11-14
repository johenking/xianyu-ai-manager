#!/usr/bin/env python3
"""复审候选的新基线及前端验证；只写独立任务目录，不激活生产。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess

PROJECT = Path(__file__).resolve().parents[1]
TASK = PROJECT / 'outputs/ai-reply-repair-20260915'
REVIEW = TASK / 'review-fixes-20260916'
INPUTS = REVIEW / 'inputs'
VALIDATION = Path('/Users/mac/Projects/ai-reply-review-validation-20260916')
DEPS = Path('/Users/mac/Projects/settlement-mobile-validation-20260915/npm-workspace')


def module(name):
    spec = importlib.util.spec_from_file_location('review_' + name, PROJECT / 'ops' / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write('\n')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def capture():
    INPUTS.mkdir(parents=True, exist_ok=False)
    prepare = module('ai_reply_repair_prepare')
    runtime = module('qr_login_activate_once')
    prepare.UNIT = INPUTS
    # 同一 SSH 捕获完整运行文件摘要，配置只返回哈希。
    extra = (
        "value['review_inventory']={'files':json.loads(run(['docker','exec','-i',container,'python3','-'],"
        + repr(runtime.INVENTORY.encode()) + ")),'release_files':{n:hashlib.sha256((Path('/opt/app-suite-cloud/releases/cutover-20260827')/n).read_bytes()).hexdigest() for n in "
        + repr(['manifest.env', 'env/app-a.env', 'env/global_config.yml', 'compose/app-a.cloud.yml']) + '}}\n'
    )
    prepare.REMOTE_SOURCE = prepare.REMOTE_SOURCE.replace('print(json.dumps(value,ensure_ascii=False))', extra + 'print(json.dumps(value,ensure_ascii=False))')
    prepare.baseline()
    baseline = json.loads((INPUTS / 'production-baseline.json').read_text())
    save(INPUTS / 'production-inventory.json', baseline['review_inventory'])
    old_inventory = json.loads((TASK / 'production-inventory.json').read_text())['files']
    before = {k: v for k, v in old_inventory.items() if not k.startswith('static/')}
    after = {k: v for k, v in baseline['review_inventory']['files'].items() if not k.startswith('static/')}
    if before != after:
        save(INPUTS / 'backend-drift.json', {'changed_paths': sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))})
        raise RuntimeError('生产后端与已审查原件不同，需重新核验接缝')
    assembler = module('ai_reply_repair_candidate')
    assembler.tree_copy(TASK / 'original', INPUTS / 'original')
    assembler.copy(TASK / 'production-route-comparison.json', INPUTS / 'production-route-comparison.json')
    save(INPUTS / 'baseline-verified.json', {'status': 'PASS', 'backend_unchanged': True,
         'frontend_release': baseline['frontend_release_record']['release_id'], 'production_writes': False})


def frontend():
    baseline = json.loads((INPUTS / 'production-baseline.json').read_text())
    record = baseline['frontend_release_record']
    if record != json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text()):
        raise RuntimeError('前端登记已更新')
    previous = PROJECT / record['frontend_source']
    expected = json.loads((PROJECT / record['source_hashes']).read_text())
    if not all(sha(previous / name) == value for name, value in expected.items()):
        raise RuntimeError('最新完整构建源有漂移')
    if sha(previous / 'package-lock.json') != sha(DEPS / 'package-lock.json'):
        raise RuntimeError('复用依赖与锁文件不同')
    front = INPUTS / 'frontend'
    (front / 'source').mkdir(parents=True, exist_ok=False)
    VALIDATION.mkdir(parents=True, exist_ok=False)
    assembler = module('ai_reply_repair_candidate')
    assembler.tree_copy(previous, front / 'source')
    assembler.tree_copy(previous, VALIDATION / 'source')
    assembler.tree_copy(INPUTS / 'production/static', VALIDATION / 'static')
    (VALIDATION / 'source/node_modules').symlink_to(DEPS / 'node_modules', target_is_directory=True)
    output = front / 'cloud-checks-navigation-result'
    checks = output / 'checks/navigation'
    checks.mkdir(parents=True)

    def run(name, args):
        log = checks / (name + '.log')
        with log.open('xb') as handle:
            try:
                result = subprocess.run(args, cwd=VALIDATION / 'source', stdout=handle,
                    stderr=subprocess.STDOUT, timeout=180, env=dict(os.environ, NODE_OPTIONS='--max-old-space-size=768'))
                code = result.returncode
            except subprocess.TimeoutExpired:
                code = 124
        save(checks / (name + '.json'), {'exit_code': code})
        print(json.dumps({'check': name, 'exit_code': code}), flush=True)
        if code:
            print(log.read_text()[-3500:], flush=True)
            raise RuntimeError('前端检查失败：' + name)

    run('baseline-build', ['node', 'node_modules/vite/bin/vite.js', 'build'])
    names = ['static/index.html'] + ['static/' + name for name in baseline['active_assets']]
    reproduced = {name: sha(VALIDATION / name) == baseline['hashes'][name] for name in names}
    save(checks / 'baseline-reproduction.json', reproduced)
    if not all(reproduced.values()):
        raise RuntimeError('最新线上前端不能逐字节复现')
    overlay = module('ai_reply_repair_frontend')
    overlay.ROOT, overlay.UNIT, overlay.SOURCE = INPUTS, front, front / 'source'
    overlay.overlay()
    assembler.tree_copy(front / 'source', VALIDATION / 'source')
    tests = ['components/AIReplyProcessing.test.tsx', 'components/KeywordsProcessing.test.tsx',
             'components/Keywords.test.tsx', 'components/ItemKnowledgeModal.test.tsx',
             'components/ItemKnowledgeTransferModal.test.tsx', 'components/ItemList.test.tsx',
             'components/SettlementCenter.test.tsx', 'components/ui/SettlementModal.test.tsx']
    run('frontend-tests', ['node', 'node_modules/vitest/vitest.mjs', 'run', *tests,
                          '--maxWorkers=1', '--reporter=json', '--outputFile=' + str(checks / 'tests-result.json')])
    run('typecheck', ['node', 'node_modules/typescript/bin/tsc', '--noEmit'])
    run('candidate-build', ['node', 'node_modules/vite/bin/vite.js', 'build'])
    run('verify-build', ['node', 'scripts/verifyBuildOutput.mjs'])
    assembler.tree_copy(VALIDATION / 'static', output / 'static')
    result = json.loads((checks / 'tests-result.json').read_text())
    save(checks / 'summary.json', {'status': 'PASS', 'tests_passed': result['numPassedTests'],
         'source': str(front / 'source'), 'baseline_frontend': record['release_id']})
    print(json.dumps({'status': 'PASS', 'tests': result['numPassedTests'], 'inputs': str(INPUTS)}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['capture', 'frontend'])
    {'capture': capture, 'frontend': frontend}[parser.parse_args().mode]()
