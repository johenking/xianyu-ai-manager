#!/usr/bin/env python3
"""在当前发布源上叠加回复处理页签，验证构建来源并保留全部静态代际。"""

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
ROOT = PROJECT / 'outputs/ai-reply-repair-20260915'
UNIT = ROOT / 'frontend'
SOURCE = UNIT / 'source'
STATIC = UNIT / 'static'
ADDED = [
    'components/AIReplyProcessing.tsx', 'components/AIReplyProcessing.test.tsx',
    'components/KeywordsProcessing.test.tsx', 'services/api/replyProcessing.ts',
]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())


def run(name: str, command: list[str], timeout: int = 150) -> None:
    log, record = UNIT / (name + '.log'), UNIT / (name + '.json')
    if log.exists() or record.exists():
        raise RuntimeError('已有检查记录，请读取原结果：' + name)
    print('CHECK_START=' + name, flush=True)
    with log.open('xb') as output:
        try:
            process = subprocess.run(command, cwd=SOURCE, stdout=output, stderr=subprocess.STDOUT, timeout=timeout)
            code = process.returncode
        except subprocess.TimeoutExpired:
            code = 124
    save(record, {'exit_code': code, 'completed_utc': datetime.now(timezone.utc).isoformat()})
    print(json.dumps({'check': name, 'exit_code': code}), flush=True)
    if code:
        raise SystemExit(code)


def replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise RuntimeError('当前发布源接缝不唯一：' + old[:75])
    return text.replace(old, new, 1)


def restore_static_history() -> None:
    baseline = json.loads((ROOT / 'production-baseline.json').read_text())
    for name in baseline['hashes']:
        if name.startswith('static/assets/'):
            path = ROOT / 'production' / name
            target = UNIT / name
            if target.exists():
                if digest(target) != digest(path):
                    raise RuntimeError('同名旧资源被改变：' + name)
            else:
                copy(path, target)
    current = json.loads((STATIC / '.asset-generations.json').read_text())['generations'][0]
    previous = json.loads((ROOT / 'production/static/.asset-generations.json').read_text())['generations']
    save(STATIC / '.asset-generations.json', {'generations': [current] + [group for group in previous if group != current]})


def assemble() -> None:
    if SOURCE.exists():
        raise RuntimeError('本次构建源已存在，请继续原检查，不重新组装')
    baseline = json.loads((ROOT / 'production-baseline.json').read_text())
    previous = PROJECT / baseline['frontend_release_record']['frontend_source']
    for directory, folders, files in os.walk(previous, followlinks=False):
        folders[:] = [name for name in folders if name not in {'node_modules', '.git', '.vite'}]
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                copy(path, SOURCE / path.relative_to(previous))
    (SOURCE / 'node_modules').symlink_to(PROJECT / 'frontend/node_modules', target_is_directory=True)
    for name in baseline['hashes']:
        if name.startswith('static/'):
            copy(ROOT / 'production' / name, UNIT / name)
    run('baseline-build', ['node', str(PROJECT / 'frontend/node_modules/vite/bin/vite.js'), 'build'])
    active = json.loads((STATIC / '.asset-generations.json').read_text())['generations'][0]
    verified = {'active_asset_names': set(active) == set(baseline['active_assets'])}
    for name in ['index.html'] + active:
        verified[name] = digest(STATIC / name) == baseline['hashes'].get('static/' + name)
    save(UNIT / 'baseline-reproduction.json', verified)
    if not all(verified.values()):
        raise RuntimeError('当前完整发布源没有复现线上入口和资源')
    restore_static_history()

    overlay()


def overlay() -> None:
    """基线已在本机或独立构建目录复现后，才组装本次功能差异。"""
    baseline = json.loads((ROOT / 'production-baseline.json').read_text())
    previous = PROJECT / baseline['frontend_release_record']['frontend_source']
    if (UNIT / 'source-delta.json').exists():
        raise RuntimeError('功能差异已经组装，请继续原检查')
    for name in ADDED:
        copy(PROJECT / 'frontend' / name, SOURCE / name)
    app = SOURCE / 'App.tsx'
    app.write_text(replace_once(app.read_text(),
        "  const [activeTab, setActiveTab] = useState('dashboard');",
        "  const [activeTab, setActiveTab] = useState(() => new URLSearchParams(window.location.search).get('page') === 'accounts' ? 'accounts' : 'dashboard');"))
    name = 'services/api.ts'
    text = (SOURCE / name).read_text()
    assert "./api/replyProcessing" not in text
    (SOURCE / name).write_text(text.rstrip() + "\nexport * from './api/replyProcessing';\n")
    name = 'components/Keywords.tsx'
    text = (SOURCE / name).read_text()
    changes = [
        ("import { PANEL_CLASS } from './ui/dashboardParts';", "import { PANEL_CLASS } from './ui/dashboardParts';\nimport AIReplyProcessing from './AIReplyProcessing';"),
        ("type TabType = 'reply' | 'delivery' | 'default';", "type TabType = 'reply' | 'delivery' | 'default' | 'processing';"),
        ("  const [activeTab, setActiveTab] = useState<TabType>('reply');", "  const [activeTab, setActiveTab] = useState<TabType>('reply');\n  const [processingRefreshToken, setProcessingRefreshToken] = useState(0);"),
        ('icon: React.ReactNode; count: number', 'icon: React.ReactNode; count?: number'),
        ("    { key: 'reply', label: '关键词回复', icon: <MessageSquare className=\"h-4 w-4\" />, count: keywords.length },", "    { key: 'reply', label: '关键词回复', icon: <MessageSquare className=\"h-4 w-4\" />, count: keywords.length },\n    { key: 'processing', label: '回复处理', icon: <MessageSquare className=\"h-4 w-4\" /> },"),
        ('{activeTab === tab.key && (', '{activeTab === tab.key && tab.count !== undefined && ('),
        ("                  if (activeTab === 'reply') loadKeywords();", "                  if (activeTab === 'processing') setProcessingRefreshToken((value) => value + 1);\n                  else if (activeTab === 'reply') loadKeywords();"),
        ('              <button\n                onClick={handleAdd}', "              {activeTab !== 'processing' && (<button\n                onClick={handleAdd}"),
        ("{activeTab === 'reply' ? '添加关键词' : activeTab === 'delivery' ? '添加发货规则' : '编辑默认回复'}\n              </button>", "{activeTab === 'reply' ? '添加关键词' : activeTab === 'delivery' ? '添加发货规则' : '编辑默认回复'}\n              </button>)}"),
        ("        ) : activeTab === 'reply' ? (", "        ) : activeTab === 'processing' ? (\n          <AIReplyProcessing cookieId={selectedAccount} refreshToken={processingRefreshToken} />\n        ) : activeTab === 'reply' ? ("),
    ]
    for old, new in changes:
        text = replace_once(text, old, new)
    (SOURCE / name).write_text(text)
    delta = {}
    for name in ADDED + ['services/api.ts', 'components/Keywords.tsx', 'App.tsx']:
        before = (previous / name).read_text() if (previous / name).exists() else ''
        after = (SOURCE / name).read_text()
        patch = UNIT / 'patches' / (name.replace('/', '--') + '.patch')
        patch.parent.mkdir(parents=True, exist_ok=True)
        patch.write_text(''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), fromfile='before/' + name, tofile='after/' + name)))
        delta[name] = {'before_sha256': digest(previous / name) if (previous / name).exists() else None,
                       'after_sha256': digest(SOURCE / name)}
    save(UNIT / 'source-delta.json', delta)
    print(json.dumps({'status': 'ASSEMBLED', 'baseline_assets': len(baseline['active_assets']), 'delta_files': len(delta)}), flush=True)


def checks() -> None:
    tests = ['components/AIReplyProcessing.test.tsx', 'components/KeywordsProcessing.test.tsx',
             'components/Keywords.test.tsx', 'components/ItemKnowledgeModal.test.tsx',
             'components/ItemKnowledgeTransferModal.test.tsx', 'components/ItemList.test.tsx']
    run('frontend-tests', ['node', str(PROJECT / 'frontend/node_modules/vitest/vitest.mjs'), 'run',
                           *tests, '--maxWorkers=1', '--reporter=json', '--outputFile=' + str(UNIT / 'tests-result.json')])
    run('typecheck', ['node', str(PROJECT / 'frontend/node_modules/typescript/bin/tsc'), '--noEmit'])
    run('candidate-build', ['node', str(PROJECT / 'frontend/node_modules/vite/bin/vite.js'), 'build'])
    run('verify-build', ['node', 'scripts/verifyBuildOutput.mjs'])
    restore_static_history()
    active = json.loads((STATIC / '.asset-generations.json').read_text())['generations'][0]
    bundle = '\n'.join((STATIC / name).read_text() for name in active if name.endswith('.js'))
    required = ['回复处理情况', '回执待核对', '档案搬运', '从其他商品导入', '复制到其他商品', '导入后直接发布', '覆盖后直接发布']
    assert all(marker in bundle for marker in required), '当前功能入口缺失'
    forbidden = ['Skill Center', '本机助手', 'native_helper']
    assert not any(marker in bundle for marker in forbidden), '发布源混入已下线功能'
    source_hashes = {}
    for directory, folders, files in os.walk(SOURCE, followlinks=False):
        folders[:] = [name for name in folders if name not in {'node_modules', '.vite', '.git'}]
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                source_hashes[path.relative_to(SOURCE).as_posix()] = digest(path)
    save(UNIT / 'source-hashes.json', source_hashes)
    result = {'status': 'PASS', 'active_assets': active, 'required_markers': required,
              'tests': json.loads((UNIT / 'tests-result.json').read_text()).get('numPassedTests'),
              'source_files': len(source_hashes), 'source': str(SOURCE)}
    save(UNIT / 'checks.json', result)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['assemble', 'overlay', 'checks'])
    options = parser.parse_args()
    {'assemble': assemble, 'overlay': overlay, 'checks': checks}[options.mode]()
