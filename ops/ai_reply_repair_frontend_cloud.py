#!/usr/bin/env python3
"""独立云端前端构建目录；不启动应用、不写生产静态目录。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import tarfile

PROJECT = Path(__file__).resolve().parents[1]
UNIT = PROJECT / 'outputs/ai-reply-repair-20260915/frontend'


def save(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def connection():
    spec = importlib.util.spec_from_file_location('repair_front_connection', PROJECT / 'ops/ai_reply_repair_prepare.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ssh_command()


def pack(stage: str):
    target = UNIT / ('cloud-' + stage + '.tgz')
    if target.exists():
        raise RuntimeError('本阶段传输包已存在，请查看对应收据')
    with tarfile.open(target, 'w:gz') as archive:
        for directory, folders, files in os.walk(UNIT / 'source', followlinks=False):
            folders[:] = [v for v in folders if v not in {'node_modules', '.git', '.vite'}]
            for name in files:
                path = Path(directory) / name
                if path.is_file() and not path.is_symlink():
                    archive.add(path, arcname='source/' + path.relative_to(UNIT / 'source').as_posix(), recursive=False)
        if stage == 'baseline':
            for name in ['static', 'production-baseline.json']:
                path = UNIT.parent / ('production/static' if name == 'static' else name)
                archive.add(path, arcname=name)
        archive.add(Path(__file__), arcname='driver.py', recursive=False)
    return target


def local(stage: str, attempt: str = ''):
    label = stage + ('-' + attempt if attempt else '')
    path_file = UNIT / 'cloud-location.json'
    if stage == 'baseline':
        if path_file.exists():
            raise RuntimeError('独立构建目录已登记，不重复创建')
        remote = '/home/ubuntu/ai-reply-frontend-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        save(path_file, {'path': remote})
    else:
        remote = json.loads(path_file.read_text())['path']
    bundle = pack(label)
    extractor = (
        'import io,pathlib,sys,tarfile,subprocess;'
        f'root=pathlib.Path({remote!r});root.mkdir(mode=0o700,exist_ok={stage != "baseline"!r});'
        "archive=tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read()),mode='r:gz');"
        "members=archive.getmembers();assert all(m.isfile() or m.isdir() for m in members);"
        "assert all(not pathlib.PurePosixPath(m.name).is_absolute() and '..' not in pathlib.PurePosixPath(m.name).parts for m in members);"
        "archive.extractall(root,filter='data');"
        f"raise SystemExit(subprocess.call(['python3',str(root/'driver.py'),'remote-{stage}',str(root),'--attempt',{attempt!r}]))"
    )
    log = UNIT / ('cloud-' + label + '.log')
    with log.open('xb') as handle:
        try:
            response = subprocess.run(connection() + ['python3 -c ' + shlex.quote(extractor)], input=bundle.read_bytes(),
                                      stdout=handle, stderr=subprocess.STDOUT, timeout=420)
            code = response.returncode
        except subprocess.TimeoutExpired:
            code = 124
    save(UNIT / ('cloud-' + label + '.json'), {'exit_code': code, 'remote': remote})
    print(log.read_text()[-8000:], flush=True)
    if code:
        raise SystemExit(code)
    command = ['tar', '-czf', '-', 'checks']
    if stage == 'checks':
        command += ['static']
    download = subprocess.run(connection() + ['cd ' + shlex.quote(remote) + ' && ' + shlex.join(command)],
                              capture_output=True, timeout=60)
    if download.returncode:
        raise RuntimeError('构建结果读取失败，请从原目录继续读取')
    destination = UNIT / ('cloud-' + label + '-result')
    destination.mkdir(exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(download.stdout), mode='r:gz') as archive:
        archive.extractall(destination, filter='data')
    print(json.dumps({'stage': stage, 'status': 'PASS', 'result': str(destination)}), flush=True)


def remote(stage: str, root: Path, attempt: str = ''):
    checks = root / 'checks' / attempt if attempt else root / 'checks'
    checks.mkdir(exist_ok=True)
    source = root / 'source'
    env = dict(os.environ, NODE_OPTIONS='--max-old-space-size=640', npm_config_audit='false', npm_config_fund='false')

    def run(name, command, timeout=150):
        log = checks / (name + '.log')
        with log.open('xb') as handle:
            try:
                result = subprocess.run(['nice', '-n', '15', *command], cwd=source, env=env,
                                        stdout=handle, stderr=subprocess.STDOUT, timeout=timeout)
                code = result.returncode
            except subprocess.TimeoutExpired:
                code = 124
        save(checks / (name + '.json'), {'exit_code': code})
        print(json.dumps({'check': name, 'exit_code': code}), flush=True)
        if code:
            print(log.read_text()[-6000:], flush=True)
            raise SystemExit(code)

    if stage == 'baseline':
        run('dependencies', ['npm', 'ci', '--ignore-scripts', '--no-audit', '--no-fund'], 180)
        run('baseline-build', ['node', 'node_modules/vite/bin/vite.js', 'build'])
        baseline = json.loads((root / 'production-baseline.json').read_text())
        files = ['static/index.html'] + ['static/' + n for n in baseline['active_assets']]
        matches = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() == baseline['hashes'][name] for name in files}
        active = json.loads((root / 'static/.asset-generations.json').read_text())['generations'][0]
        matches['active_assets'] = set(active) == set(baseline['active_assets'])
        save(checks / 'baseline-reproduction.json', matches)
        if not all(matches.values()):
            raise RuntimeError('云端前端基线与现场资产不一致')
        print(json.dumps({'status': 'BASELINE_REPRODUCED', 'assets': len(active)}), flush=True)
    else:
        tests = ['components/AIReplyProcessing.test.tsx', 'components/KeywordsProcessing.test.tsx',
                 'components/Keywords.test.tsx', 'components/ItemKnowledgeModal.test.tsx',
                 'components/ItemKnowledgeTransferModal.test.tsx', 'components/ItemList.test.tsx']
        run('frontend-tests', ['node', 'node_modules/vitest/vitest.mjs', 'run', *tests, '--maxWorkers=1',
                               '--reporter=json', '--outputFile=' + str(checks / 'tests-result.json')])
        run('typecheck', ['node', 'node_modules/typescript/bin/tsc', '--noEmit'])
        run('candidate-build', ['node', 'node_modules/vite/bin/vite.js', 'build'])
        run('verify-build', ['node', 'scripts/verifyBuildOutput.mjs'])
        result = json.loads((checks / 'tests-result.json').read_text())
        save(checks / 'summary.json', {'status': 'PASS', 'tests_passed': result['numPassedTests']})
        print(json.dumps({'status': 'CHECKS_PASS', 'tests_passed': result['numPassedTests']}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['baseline', 'checks', 'remote-baseline', 'remote-checks'])
    parser.add_argument('path', nargs='?', type=Path)
    parser.add_argument('--attempt', default='')
    options = parser.parse_args()
    if options.mode.startswith('remote-'):
        remote(options.mode[7:], options.path.resolve(), options.attempt)
    else:
        local(options.mode, options.attempt)
