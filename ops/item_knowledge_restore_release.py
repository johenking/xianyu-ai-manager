#!/usr/bin/env python3
"""复用已验证的原子静态发布流程，恢复商品档案入口且不重启监听。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
LOCAL = PROJECT / 'outputs/item-knowledge-restore-20260915'


def require(value, message):
    if not value:
        raise RuntimeError(message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def helper(root):
    manifest = json.loads((root / 'release.json').read_text())
    require(sha(root / 'support.py') == manifest['support_sha256'], '静态发布辅助脚本已变化')
    require(sha(root / 'deploy.py') == manifest['deploy_sha256'], '发布脚本已变化')
    h = load_module(root / 'support.py', 'static_support')
    h.BASE_IMAGE = manifest['base_image']
    # 回退入口复制本包装脚本；旧辅助脚本的二维码专属 CLI 不参与此次发布。
    h.__file__ = str(root / 'deploy.py')
    original_snapshot = h.snapshot
    original_continuity = h.check_continuity
    backend = manifest['backend_hashes']

    def snapshot():
        value = original_snapshot()
        code = 'import hashlib,json;from pathlib import Path\nnames=' + repr(list(backend)) + '\nprint(json.dumps({n:hashlib.sha256((Path("/app")/n).read_bytes()).hexdigest() for n in names}))'
        value['runtime_backend_hashes'] = json.loads(h.container_python(code))
        return value

    def continuity(before, after):
        return {**original_continuity(before, after),
                'all_backend_sources': before['runtime_backend_hashes'] == after['runtime_backend_hashes'] == backend}

    h.snapshot = snapshot
    h.check_continuity = continuity
    return h, manifest


def pack():
    root = LOCAL
    require(not (root / 'release.json').exists(), '已有发布单元，请读取而非重复打包')
    checks = json.loads((root / 'checks.json').read_text())
    require(checks['status'] == 'PASS', '前端验收尚未通过')
    baseline = json.loads((root / 'baseline.json').read_text())
    unit = 'item-knowledge-restore-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    payload = root / 'payload'
    names = ['static/index.html', 'static/.asset-generations.json']
    names += ['static/' + name for name in checks['active_assets']]
    names += ['frontend/' + name for name in json.loads((root / 'source-delta.json').read_text())['files']]
    for name in names:
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / 'candidate' / name).read_bytes())
    (root / 'support.py').write_bytes((PROJECT / 'ops/qr_login_atomic_release.py').read_bytes())
    (root / 'deploy.py').write_bytes(Path(__file__).read_bytes())
    (root / 'qa').mkdir(exist_ok=True)
    (root / 'qa/test_item_knowledge_transfer.py').write_bytes((PROJECT / 'tests/test_item_knowledge_transfer.py').read_bytes())
    image = 'xianyu-ai-manager:' + unit
    manifest = {'release_id': unit, 'base_image': baseline['runtime']['image'],
                'base_image_id': baseline['runtime']['image_id'], 'base_container_id': baseline['runtime']['container_id'],
                'ui_image': image, 'backend_candidate_image': image,
                'base_hashes': baseline['files'],
                'backend_hashes': {k: v for k, v in baseline['files'].items() if k.endswith('.py') and not k.startswith('static/')},
                'candidate_hashes': {name: sha(payload / name) for name in names},
                'active_assets': checks['active_assets'], 'support_sha256': sha(root / 'support.py'),
                'deploy_sha256': sha(root / 'deploy.py'), 'qa_sha256': sha(root / 'qa/test_item_knowledge_transfer.py'),
                'frontend_source': str(root / 'candidate/frontend'),
                'frontend_delta': json.loads((root / 'source-delta.json').read_text())['files'],
                'backend_changed': False, 'restart_required': False}
    save(root / 'release.json', manifest)
    (root / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n')
    with tarfile.open(root / 'bundle.tgz', 'w:gz') as archive:
        archive.add(payload, arcname='candidate')
        for name in ['release.json', 'Dockerfile', 'support.py', 'deploy.py', 'qa']:
            archive.add(root / name, arcname=name)
        # 同步冻结完整构建源，下一次发布从该源复现，不回到历史源目录。
        for path in sorted((root / 'candidate/frontend').rglob('*')):
            if path.is_file() and 'node_modules' not in path.parts:
                archive.add(path, arcname='frontend-source/' + path.relative_to(root / 'candidate/frontend').as_posix())
    save(root / 'active-release.json', {'remote_root': '/home/ubuntu/' + unit, 'bundle_sha256': sha(root / 'bundle.tgz')})
    print(json.dumps({'status': 'PACKED', 'image': image, 'files': len(names)}, ensure_ascii=False), flush=True)


def remote_build(root):
    h, manifest = helper(root)
    before = h.snapshot()
    require(before['image_id'] == manifest['base_image_id'] and before['container_id'] == manifest['base_container_id'], '运行基底已变化')
    require(before['runtime_backend_hashes'] == manifest['backend_hashes'], '后端源码已变化')
    require(before['index_sha256'] == manifest['base_hashes']['static/index.html'], '前端基底已变化')
    require(before['health'] == 'healthy', '运行服务不健康')
    require(not (root / 'BUILD.json').exists(), '构建已有成功收据')
    for name, expected in manifest['candidate_hashes'].items():
        require(sha(root / 'candidate' / name) == expected, '候选字节与清单不符')
    require(sha(root / 'qa/test_item_knowledge_transfer.py') == manifest['qa_sha256'], '回归测试已变化')
    pinned = 'xianyu-ai-manager:' + manifest['release_id'] + '-base'
    h.run(['docker', 'tag', before['image_id'], pinned])
    output = h.run(['docker', 'build', '--network', 'none', '--pull=false', '--build-arg', 'BASE_IMAGE=' + pinned,
                    '-t', manifest['ui_image'], '.'], timeout=180, cwd=root)
    (root / 'build.log').write_bytes(output)
    expected = {**manifest['backend_hashes'], **manifest['candidate_hashes']}
    code = 'import hashlib,json;from pathlib import Path\nexpected=' + repr(expected) + '\nchecks={n:hashlib.sha256((Path("/app")/n).read_bytes()).hexdigest()==v for n,v in expected.items()}\nassert all(checks.values()),checks\nprint(json.dumps({"hashes_verified":len(checks)}))'
    result = h.run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python3', manifest['ui_image'], '-c', code])
    run = subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--cpus', '1', '--memory', '768m', '--pids-limit', '128',
                          '--mount', 'type=bind,source=' + str(root / 'qa') + ',target=/qa,readonly',
                          '-e', 'DB_PATH=:memory:', '-e', 'SQL_LOG_ENABLED=false', '-e', 'PYTHONDONTWRITEBYTECODE=1',
                          '-e', 'PYTHONPATH=/qa:/app', '--entrypoint', 'python3', '-w', '/app', manifest['ui_image'],
                          '-m', 'unittest', '-q', 'test_item_knowledge_transfer'], capture_output=True, timeout=150)
    (root / 'backend-tests.log').write_bytes(run.stdout + run.stderr)
    require(run.returncode == 0, '隔离后端搬运回归失败；请读取日志')
    record = {'status': 'PASS', 'image': manifest['ui_image'], 'image_id': json.loads(h.run(['docker', 'image', 'inspect', manifest['ui_image']]))[0]['Id'],
              'hashes': json.loads(result), 'tests': [line for line in run.stderr.decode(errors='replace').splitlines() if line.startswith('Ran ') or line == 'OK']}
    save(root / 'BUILD.json', record)
    print(json.dumps(record, ensure_ascii=False), flush=True)


def remote_front(root):
    h, manifest = helper(root)
    build = json.loads((root / 'BUILD.json').read_text())
    require(json.loads(h.run(['docker', 'image', 'inspect', manifest['ui_image']]))[0]['Id'] == build['image_id'], '候选镜像标签已变化')
    current = h.snapshot()
    require(current['container_id'] == manifest['base_container_id'] and current['image_id'] == manifest['base_image_id'], '容器已变化')
    require(current['runtime_backend_hashes'] == manifest['backend_hashes'], '后端已变化')
    require(not (root / 'ATTEMPT.json').exists(), '已经尝试发布，请核对原收据')
    save(root / 'ATTEMPT.json', {'started_utc': datetime.now(timezone.utc).isoformat()})
    h.remote_front(root)


def remote_verify(root):
    h, manifest = helper(root)
    deployed = json.loads((root / 'FRONTEND_DEPLOY.json').read_text())
    after = h.snapshot()
    require(all(h.check_continuity(deployed['after'], after).values()), '运行或后端连续性发生变化')
    require(after['index_sha256'] == manifest['candidate_hashes']['static/index.html'], '活跃入口不匹配')
    require(after['asset_manifest_sha256'] == manifest['candidate_hashes']['static/.asset-generations.json'], '代际清单不匹配')
    env = (h.RELEASE / 'manifest.env').read_text()
    require(re.findall(r'^APP_A_IMAGE=(.*)$', env, re.M) == [manifest['ui_image']], '持久发布镜像不匹配')
    rollback = Path(deployed['rollback_dir'])
    require((rollback / 'rollback.sh').is_file() and (rollback / 'deploy.py').is_file(), '回退入口缺失')
    require(sha(rollback / 'deploy.py') == manifest['deploy_sha256'], '回退脚本与候选不一致')
    pages = []
    for domain in ['https://xianyu.cxywjx.top', 'https://xianyu-cloud.cxywjx.top']:
        def fetch(path):
            request = urllib.request.Request(domain + path, headers={'User-Agent': 'Mozilla/5.0', 'Cache-Control': 'no-cache'})
            with urllib.request.urlopen(request, timeout=20) as response:
                require(response.status == 200, '公网请求未成功')
                return response.read()
        html = fetch('/').decode()
        expected_html = (root / 'candidate/static/index.html').read_text()
        for name in re.findall(r'(?:src|href)="([^"]+\.(?:js|css))"', expected_html):
            require(name in html, '公网页面仍引用旧入口')
        ready = json.loads(fetch('/health/ready'))
        require(ready['status'] == 'ready' and ready['migration_version'] == after['migration_version'], '公网就绪状态变化')
        def asset(name):
            raw = fetch('/static/' + name)
            require(hashlib.sha256(raw).hexdigest() == manifest['candidate_hashes']['static/' + name], '公网资源哈希不匹配：' + name)
            return name
        with ThreadPoolExecutor(max_workers=3) as pool:
            verified = list(pool.map(asset, manifest['active_assets']))
        pages.append({'domain': domain, 'ready': ready['status'], 'migration': ready['migration_version'], 'verified_assets': len(verified)})
    record = {'status': 'PASS', 'recorded_utc': datetime.now(timezone.utc).isoformat(), 'public': pages,
              'container_started_at': after['started_at'], 'restarts': after['restarts'],
              'runtime_image': after['image'], 'persistent_image': manifest['ui_image'],
              'backend_files_unchanged': len(manifest['backend_hashes']), 'rollback_dir': str(rollback)}
    save(root / 'FINAL.json', record)
    print(json.dumps(record, ensure_ascii=False), flush=True)


def local_cloud(mode):
    root = LOCAL
    state = json.loads((root / 'active-release.json').read_text())
    remote = state['remote_root']
    ssh = load_module(PROJECT / 'ops/settlement_workspace_prepare.py', 'connection').ssh_command()
    if mode == 'upload':
        raw = (root / 'bundle.tgz').read_bytes()
        require(hashlib.sha256(raw).hexdigest() == state['bundle_sha256'], '本地打包文件已变化')
        code = 'import sys,hashlib,io,tarfile;from pathlib import Path\nraw=sys.stdin.buffer.read()\nassert hashlib.sha256(raw).hexdigest()==' + repr(state['bundle_sha256']) + '\np=Path(' + repr(remote) + ')\np.mkdir(mode=0o700)\ntarfile.open(fileobj=io.BytesIO(raw),mode="r:gz").extractall(p,filter="data")\nprint("UPLOADED")'
        result = subprocess.run(ssh + ['python3 -c ' + shlex.quote(code)], input=raw, capture_output=True, timeout=60)
        require(result.returncode == 0, '传输失败：' + result.stderr.decode(errors='replace')[-800:])
        print(result.stdout.decode(), flush=True)
        return
    if mode == 'front':
        ui = json.loads((root / 'ui/result.json').read_text())
        require(ui.get('status') == 'PASS', '真实构建页面验收未通过')
    log = root / ('cloud-' + mode + '.log')
    require(not log.exists(), '这一步已有记录，请先核对执行结果')
    command = shlex.join(['sudo', '-n', 'python3', remote + '/deploy.py', 'remote-' + mode, '--root', remote])
    with log.open('w') as output:
        process = subprocess.Popen(ssh + [command], stdout=output, stderr=subprocess.STDOUT)
        code = process.wait()
    save(root / ('cloud-' + mode + '-exit.json'), {'exit_code': code})
    print(log.read_text()[-12000:], flush=True)
    if code:
        raise SystemExit(code)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['pack', 'upload', 'build', 'front', 'verify', 'remote-build', 'remote-front', 'remote-verify', 'remote-rollback'])
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    if args.mode == 'pack':
        pack()
    elif args.mode.startswith('remote-'):
        require(args.root is not None and re.fullmatch(r'/home/ubuntu/item-knowledge-restore-\d{8}T\d{6}Z', str(args.root)), '无效发布单元')
        if args.mode == 'remote-rollback':
            helper(args.root)[0].remote_rollback(args.root)
        else:
            {'remote-build': remote_build, 'remote-front': remote_front, 'remote-verify': remote_verify}[args.mode](args.root)
    else:
        local_cloud(args.mode)
