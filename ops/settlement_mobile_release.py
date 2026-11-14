#!/usr/bin/env python3
"""发布已冻结的结算手机前端；保留后台进程、旧静态资源与独立回退入口。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
TASK = PROJECT / 'outputs/settlement-mobile-20260915'
RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
DOMAINS = ['https://xianyu.cxywjx.top', 'https://xianyu-cloud.cxywjx.top']


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return sha_bytes(Path(path).read_bytes())


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, data, mode=0o644):
    path = Path(path)
    descriptor, name = tempfile.mkstemp(prefix=path.name + '.settlement-', dir=path.parent)
    pending = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        pending.chmod(mode)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def save(path, value):
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, '模块不可读取')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(args, *, data=None, timeout=60, cwd=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout, cwd=cwd)
    # 不把生产命令的原始输出或环境写入错误消息。
    require(result.returncode == 0, f'{args[0]} 执行失败，退出码 {result.returncode}')
    return result.stdout


INVENTORY = r'''
import hashlib,json,os
from pathlib import Path
r=Path('/app')
names=set(r.glob('*.py')) | set(r.glob('*.sh'))
for sub in ('utils','services','repositories'):
 for directory,dirs,files in os.walk(r/sub):
  dirs[:]=[d for d in dirs if d not in {'__pycache__','.git','node_modules'}]
  names.update(Path(directory)/n for n in files if n.endswith(('.py','.sh')))
for sub in ('static/assets','static/downloads'):
 names.update(p for p in (r/sub).rglob('*') if p.is_file() and not p.is_symlink())
names.update(p for p in (r/'static').iterdir() if p.is_file() and p.name not in {'index.html','.asset-generations.json'} and not p.is_symlink())
out={'preserved_hashes':{p.relative_to(r).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(names)}}
out['static_original']={n:(r/'static'/n).read_text() for n in ('index.html','.asset-generations.json')}
print(json.dumps(out))
'''


def support(root):
    manifest = json.loads((root / 'release.json').read_text())
    require(sha(root / 'support.py') == manifest['support_sha256'], '快照辅助脚本已变化')
    require(sha(root / 'deploy.py') == manifest['deploy_sha256'], '冻结发布脚本已变化')
    return load(root / 'support.py', 'settlement_snapshot'), manifest


def snapshot(h):
    state = h.snapshot()
    state.update(json.loads(h.container_python(INVENTORY)))
    env = (RELEASE / 'manifest.env').read_bytes()
    matches = re.findall(r'^APP_A_IMAGE=(.*)$', env.decode(), re.M)
    require(len(matches) == 1, '持久镜像指针不是唯一值')
    state['persistent_image'] = matches[0].strip().strip('\"\'')
    state['persistent_image_id'] = json.loads(run(['docker', 'image', 'inspect', state['persistent_image']]))[0]['Id']
    state['manifest_sha256'] = sha_bytes(env)
    state['release_config_hashes'] = {n: sha(RELEASE / n) for n in ('env/app-a.env', 'env/global_config.yml', 'compose/app-a.cloud.yml')}
    return state


def continuity(h, before, after):
    checks = h.check_continuity(before, after)
    checks['release_configs'] = before['release_config_hashes'] == after['release_config_hashes']
    checks['existing_files_retained'] = all(after['preserved_hashes'].get(n) == value for n, value in before['preserved_hashes'].items())
    return checks


def assert_baseline(state, manifest):
    base = manifest['baseline']
    for current, old in [('image_id', 'runtime_image_id'), ('container_id', 'container_id'), ('started_at', 'started_at'),
                         ('persistent_image', 'persistent_image'), ('persistent_image_id', 'persistent_image_id')]:
        require(state[current] == base[old], '发布基线已变化：' + current)
    require(state['index_sha256'] == base['hashes']['index.html'], '线上入口已变化')
    require(state['asset_manifest_sha256'] == base['hashes']['.asset-generations.json'], '线上代际清单已变化')
    require(state['status'] == 'ready' and state['health'] == 'healthy', '服务未就绪')


def verify_image(image_id, hashes):
    code = "import hashlib,json;from pathlib import Path\nexpected=" + repr(hashes) + "\nbad=[n for n,v in expected.items() if not (Path('/app')/n).is_file() or hashlib.sha256((Path('/app')/n).read_bytes()).hexdigest()!=v]\nassert not bad,bad\nprint(json.dumps({'files_verified':len(expected)}))"
    return json.loads(run(['docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.5', '--memory', '384m',
                           '--pids-limit', '64', '--entrypoint', 'python3', image_id, '-'], data=code.encode(), timeout=120))


def verify_payload(root, manifest):
    for name, expected in manifest['files'].items():
        require(name in {'index.html', '.asset-generations.json'} or re.fullmatch(r'assets/[A-Za-z0-9_.-]+', name), '静态路径无效')
        require(sha(root / 'static' / name) == expected, '候选静态资源已变化：' + name)
    for name, expected in manifest['frontend_sources'].items():
        require(not Path(name).is_absolute() and '..' not in Path(name).parts, '构建源路径无效')
        require(sha(root / 'frontend-source' / name) == expected, '冻结构建源已变化：' + name)


def prepare():
    require(not (TASK / 'release-current.json').exists(), '已有发布单元；先读取其收据')
    prepared = TASK / 'release-preparation'
    bundle = prepared / 'candidate.tar.gz'
    require(sha(bundle) == json.loads((prepared / 'bundle-sha256.json').read_text())['sha256'], '候选包摘要变化')
    manifest = json.loads((prepared / 'manifest.json').read_text())
    registry = json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text())
    require(registry == json.loads((TASK / 'baseline.json').read_text())['registry'], '本地发布登记已变化')
    static_hashes = {n: v for n, v in manifest['files'].items() if n != '.asset-generations.json'}
    for name in ('checks-3/result.json', 'chromium-ui-3-163808/result.json', 'webkit-ui-3-163751/result.json', 'knowledge-ui/result.json'):
        result = json.loads((TASK / name).read_text())
        require(result['status'] == 'PASS' and result['static_hashes'] == static_hashes, '验收与当前包不一致：' + name)
    for name, expected in manifest['frontend_sources'].items():
        require(sha(TASK / 'candidate/frontend' / name) == expected, '完整候选源漂移：' + name)
    for name, values in manifest['source_delta'].items():
        require(sha(PROJECT / 'frontend' / name) == values['after_sha256'], '维护源漂移：' + name)
    unit = 'settlement-mobile-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    root = TASK / 'releases' / unit
    root.mkdir(parents=True)
    # 从已验证文件清单逐个复制，避开 iCloud 的 fcopyfile 与混合工作树。
    for prefix, source, names in [('static', TASK / 'candidate/static', manifest['files']),
                                   ('frontend-source', TASK / 'candidate/frontend', manifest['frontend_sources'])]:
        for name in names:
            target = root / prefix / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((source / name).read_bytes())
    (root / 'support.py').write_bytes((PROJECT / 'ops/qr_login_atomic_release.py').read_bytes())
    (root / 'deploy.py').write_bytes(Path(__file__).read_bytes())
    pinned_base = 'xianyu-ai-manager:' + unit + '-base'
    (root / 'Dockerfile').write_text('ARG BASE_IMAGE=' + pinned_base + '\nFROM ${BASE_IMAGE}\nCOPY static/ /app/static/\n')
    manifest.update(release_id=unit, image='xianyu-ai-manager:' + unit, remote_root='/home/ubuntu/' + unit,
                    deploy_sha256=sha(root / 'deploy.py'), support_sha256=sha(root / 'support.py'),
                    registry_before=registry, authorized_operation='frontend_atomic_release', prepared_utc=now())
    save(root / 'release.json', manifest)
    verify_payload(root, manifest)
    with tarfile.open(root / 'bundle.tgz', 'w:gz') as archive:
        for name in ('static', 'frontend-source', 'support.py', 'deploy.py', 'Dockerfile', 'release.json'):
            archive.add(root / name, arcname=name)
    save(TASK / 'release-current.json', {'root': str(root), 'remote_root': manifest['remote_root'], 'bundle_sha256': sha(root / 'bundle.tgz')})
    return {'status': 'PREPARED', 'root': str(root), 'release_id': unit}


def remote_build(root):
    h, manifest = support(root)
    require(not (root / 'BUILD.json').exists(), '镜像构建已有成功收据')
    verify_payload(root, manifest)
    before = snapshot(h)
    assert_baseline(before, manifest)
    save(root / 'BEFORE_BUILD.json', before)
    for name, value in manifest['files'].items():
        if name.startswith('assets/') and 'static/' + name in before['preserved_hashes']:
            require(before['preserved_hashes']['static/' + name] == value, '现有不可变资源发生同名冲突：' + name)
    old_files = dict(before['preserved_hashes'])
    old_files.update({'static/index.html': before['index_sha256'], 'static/.asset-generations.json': before['asset_manifest_sha256']})
    # 实际持久镜像必须包含全部当前后端和旧资源，才能用作未来重建基底。
    verify_image(before['persistent_image_id'], old_files)
    # BuildKit 把裸 sha256:ID 当作远端仓库名；先为已核验本地镜像固定任务标签。
    pinned_base = 'xianyu-ai-manager:' + manifest['release_id'] + '-base'
    run(['docker', 'tag', before['persistent_image_id'], pinned_base])
    require(json.loads(run(['docker', 'image', 'inspect', pinned_base]))[0]['Id'] == before['persistent_image_id'], '固定基底标签不匹配')
    build = subprocess.run(['docker', 'build', '--network', 'none', '--pull=false', '--build-arg',
                            'BASE_IMAGE=' + pinned_base, '-t', manifest['image'], '.'], capture_output=True, timeout=180, cwd=root)
    (root / 'build.log').write_bytes(build.stdout + build.stderr)
    require(build.returncode == 0, 'Docker 构建失败；详见本单元 build.log')
    image = json.loads(run(['docker', 'image', 'inspect', manifest['image']]))[0]
    base_image = json.loads(run(['docker', 'image', 'inspect', before['persistent_image_id']]))[0]
    require(image['Config'] == base_image['Config'], '派生镜像运行默认配置变化')
    expected = {**before['preserved_hashes'], **{'static/' + n: v for n, v in manifest['files'].items()}}
    verified = verify_image(image['Id'], expected)
    after = snapshot(h)
    assert_baseline(after, manifest)
    require(all(continuity(h, before, after).values()), '构建期间运行基线变化')
    result = {'status': 'PASS', 'recorded_utc': now(), 'image': manifest['image'], 'image_id': image['Id'],
              'base_image_id': before['persistent_image_id'], 'verification': verified,
              'production_restarted': False, 'before': before}
    save(root / 'BUILD.json', result)
    return result


INSTALL = r'''
import hashlib,json,os,tempfile
from pathlib import Path
stage=Path(STAGE)
root=Path('/app/static')
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def replace(name):
 p=root/name
 fd,temp=tempfile.mkstemp(prefix=p.name+'.settlement-',dir=p.parent)
 try:
  with os.fdopen(fd,'wb') as f:
   f.write((stage/name).read_bytes());f.flush();os.fsync(f.fileno())
  os.chmod(temp,0o644);os.replace(temp,p)
 finally:
  Path(temp).unlink(missing_ok=True)
assert sha(root/'index.html') in OLD_INDEX,'entry_changed'
assert sha(root/'.asset-generations.json') in OLD_MANIFEST,'manifest_changed'
assert all(sha(stage/n)==v for n,v in HASHES.items()),'staged_hash_changed'
for n,v in sorted(HASHES.items()):
 if n.startswith('assets/'):
  dest=root/n
  assert not dest.exists() or sha(dest)==v,'immutable_collision'
for n in sorted(HASHES):
 if n.startswith('assets/') and not (root/n).exists(): replace(n)
assert sha(root/'index.html') in OLD_INDEX,'entry_changed_while_staging'
assert sha(root/'.asset-generations.json') in OLD_MANIFEST,'manifest_changed_while_staging'
replace('.asset-generations.json')
replace('index.html')
assert all(sha(root/n)==v for n,v in HASHES.items()),'installed_hash_mismatch'
print(json.dumps({'status':'PASS','files':len(HASHES)}))
'''


def install(h, stage, hashes, indices, generations):
    parameters = 'STAGE=' + repr(stage) + '\nHASHES=' + repr(hashes) + '\nOLD_INDEX=' + repr(indices) + '\nOLD_MANIFEST=' + repr(generations) + '\n'
    return json.loads(h.container_python(parameters + INSTALL))


def remote_rollback(root):
    h, manifest = support(root)
    backup = RELEASE / '_rollback' / manifest['release_id']
    before = json.loads((backup / 'BEFORE.json').read_text())
    current = snapshot(h)
    require(all(continuity(h, before, current).values()), '运行环境已变化，拒绝自动回退')
    old_env = (backup / 'manifest.env.before').read_bytes()
    new_env = re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + manifest['image'], old_env.decode(), flags=re.M).encode()
    require((RELEASE / 'manifest.env').read_bytes() in (old_env, new_env), '其他任务已修改发布配置')
    require(sha_bytes(old_env) == before['manifest_sha256'], '回退配置原件变化')
    stage = '/tmp/' + manifest['release_id'] + '-rollback'
    run(['docker', 'cp', str(backup / 'static'), CONTAINER + ':' + stage])
    old_hashes = {'index.html': before['index_sha256'], '.asset-generations.json': before['asset_manifest_sha256']}
    install(h, stage, old_hashes, [before['index_sha256'], manifest['files']['index.html']],
            [before['asset_manifest_sha256'], manifest['files']['.asset-generations.json']])
    atomic(RELEASE / 'manifest.env', old_env, before['manifest_mode'])
    after = snapshot(h)
    require(after['index_sha256'] == before['index_sha256'] and after['persistent_image_id'] == before['persistent_image_id'], '回退后验证失败')
    result = {'status': 'PASS', 'recorded_utc': now(), 'restarted': False, 'after': after}
    save(backup / 'ROLLBACK.json', result)
    return result


def remote_apply(root):
    h, manifest = support(root)
    require(not (root / 'ATTEMPT.json').exists(), '已有发布尝试；核对收据后处理，禁止重复执行')
    build = json.loads((root / 'BUILD.json').read_text())
    require(build['status'] == 'PASS', '镜像未通过验证')
    require(json.loads(run(['docker', 'image', 'inspect', manifest['image']]))[0]['Id'] == build['image_id'], '镜像标签漂移')
    verify_payload(root, manifest)
    before = snapshot(h)
    assert_baseline(before, manifest)
    require(all(continuity(h, build['before'], before).values()), '构建后基线发生变化')
    raw_env = (RELEASE / 'manifest.env').read_bytes()
    require(sha_bytes(raw_env) == before['manifest_sha256'], '捕获配置时发生变化')
    before['manifest_mode'] = (RELEASE / 'manifest.env').stat().st_mode & 0o777
    backup = RELEASE / '_rollback' / manifest['release_id']
    backup.mkdir(mode=0o700)
    (backup / 'static').mkdir()
    atomic(backup / 'manifest.env.before', raw_env, 0o600)
    for name in ('index.html', '.asset-generations.json'):
        (backup / 'static' / name).write_text(before['static_original'][name])
    save(backup / 'BEFORE.json', before)
    # 回退代码和辅助脚本随原件完整保存，回退不依赖任务暂存目录。
    for name in ('deploy.py', 'support.py', 'release.json'):
        (backup / name).write_bytes((root / name).read_bytes())
    wrapper = '#!/bin/sh\nset -eu\nexec sudo -n python3 ' + shlex.quote(str(backup / 'deploy.py')) + ' remote-rollback --root ' + shlex.quote(str(backup)) + '\n'
    (backup / 'rollback.sh').write_text(wrapper)
    (backup / 'rollback.sh').chmod(0o700)
    save(root / 'ATTEMPT.json', {'started_utc': now(), 'rollback_dir': str(backup)})
    stage = '/tmp/' + manifest['release_id']
    run(['docker', 'cp', str(root / 'static'), CONTAINER + ':' + stage])
    require((RELEASE / 'manifest.env').read_bytes() == raw_env, '暂存期间发布配置变化')
    try:
        install(h, stage, manifest['files'], [before['index_sha256']], [before['asset_manifest_sha256']])
        require((RELEASE / 'manifest.env').read_bytes() == raw_env, '入口切换期间发布配置变化')
        new_env = re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + manifest['image'], raw_env.decode(), flags=re.M).encode()
        atomic(RELEASE / 'manifest.env', new_env, before['manifest_mode'])
        after = snapshot(h)
        checks = continuity(h, before, after)
        require(all(checks.values()), '发布后运行连续性检查失败')
        require(after['status'] == 'ready' and after['health'] == 'healthy', '发布后服务未就绪')
        require(after['index_sha256'] == manifest['files']['index.html'] and after['asset_manifest_sha256'] == manifest['files']['.asset-generations.json'], '新入口未激活')
        require(after['persistent_image_id'] == build['image_id'], '持久镜像未切换')
        result = {'status': 'PASS', 'recorded_utc': now(), 'release_id': manifest['release_id'], 'rollback_dir': str(backup),
                  'continuity': checks, 'before': before, 'after': after, 'backend_restarted': False}
        save(root / 'DEPLOY.json', result)
        return result
    except Exception:
        result = remote_rollback(root)
        save(root / 'FAILED_ROLLED_BACK.json', result)
        raise


def remote_verify(root):
    h, manifest = support(root)
    deployed = json.loads((root / 'DEPLOY.json').read_text())
    build = json.loads((root / 'BUILD.json').read_text())
    after = snapshot(h)
    checks = continuity(h, deployed['before'], after)
    checks.update(healthy=after['status'] == 'ready' and after['health'] == 'healthy',
                  entry=after['index_sha256'] == manifest['files']['index.html'],
                  generations=after['asset_manifest_sha256'] == manifest['files']['.asset-generations.json'],
                  persistent_image=after['persistent_image_id'] == build['image_id'])
    expected = {'static/' + n: v for n, v in manifest['files'].items()}
    code = "import hashlib,json;from pathlib import Path\nx=" + repr(expected) + "\nprint(json.dumps(all(hashlib.sha256((Path('/app')/n).read_bytes()).hexdigest()==v for n,v in x.items())))"
    checks['active_files'] = json.loads(h.container_python(code))
    backup = Path(deployed['rollback_dir'])
    checks['rollback_sources'] = all(sha(backup / n) == sha(root / n) for n in ('deploy.py', 'support.py', 'release.json'))
    checks['rollback_originals'] = (sha(backup / 'static/index.html') == deployed['before']['index_sha256']
                                    and sha(backup / 'static/.asset-generations.json') == deployed['before']['asset_manifest_sha256']
                                    and sha(backup / 'manifest.env.before') == deployed['before']['manifest_sha256']
                                    and os.access(backup / 'rollback.sh', os.X_OK))
    require(all(checks.values()), '线上/回退核验失败：' + ','.join(k for k, v in checks.items() if not v))
    result = {'status': 'PASS', 'recorded_utc': now(), 'checks': checks, 'after': after, 'rollback_dir': str(backup)}
    save(root / 'VERIFY.json', result)
    return result


def cloud(mode):
    state = json.loads((TASK / 'release-current.json').read_text())
    root, remote = Path(state['root']), state['remote_root']
    connection = load(PROJECT / 'ops/settlement_workspace_prepare.py', 'release_connection')
    if mode == 'upload':
        raw = (root / 'bundle.tgz').read_bytes()
        require(sha_bytes(raw) == state['bundle_sha256'], '传输包摘要变化')
        code = "import sys,io,tarfile,hashlib;from pathlib import Path\nraw=sys.stdin.buffer.read()\nassert hashlib.sha256(raw).hexdigest()==" + repr(state['bundle_sha256']) + "\np=Path(" + repr(remote) + ")\np.mkdir(mode=0o700)\ntarfile.open(fileobj=io.BytesIO(raw),mode='r:gz').extractall(p,filter='data')\nprint('UPLOADED')"
        run(connection.ssh_command() + ['python3 -c ' + shlex.quote(code)], data=raw, timeout=90)
        return {'status': 'UPLOADED', 'remote_root': remote}
    log = root / ('cloud-' + mode + '.log')
    require(not log.exists(), '已有该步骤执行记录，请核对而非重复执行')
    command = shlex.join(['sudo', '-n', 'python3', remote + '/deploy.py', 'remote-' + mode, '--root', remote])
    with log.open('wb') as output:
        code = subprocess.run(connection.ssh_command() + [command], stdout=output, stderr=subprocess.STDOUT).returncode
    save(root / ('cloud-' + mode + '-exit.json'), {'exit_code': code})
    require(code == 0, '云端步骤失败：' + mode + '；请读取本单元日志')
    result = json.loads(log.read_text())
    save(root / (mode.upper() + '.json'), result)
    return {'status': result['status'], 'mode': mode, 'release_id': root.name, 'evidence': str(root)}


def public():
    state = json.loads((TASK / 'release-current.json').read_text())
    root = Path(state['root'])
    manifest = json.loads((root / 'release.json').read_text())
    results = []
    for domain in DOMAINS:
        def fetch(path):
            request = urllib.request.Request(domain + path, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(request, timeout=25) as response:
                require(response.status == 200, '公网状态不是200')
                return response.read()
        ready = json.loads(fetch('/health/ready'))
        require(ready['status'] == 'ready' and ready['migration_version'] == '2026091501', '公网就绪/迁移变化')
        html = fetch('/').decode()
        for url in re.findall(r'(?:src|href)="([^"]+\.(?:js|css))"', (root / 'static/index.html').read_text()):
            require(url in html, '公网引用不是新入口')
        names = [n for n in manifest['files'] if n.startswith('assets/')]
        def asset(name):
            raw = fetch('/static/' + name)
            require(sha_bytes(raw) == manifest['files'][name], '公网资源摘要变化：' + name)
            return name
        with ThreadPoolExecutor(max_workers=3) as pool:
            checked = list(pool.map(asset, names))
        try:
            fetch('/api/settlements/bootstrap')
            raise RuntimeError('匿名结算接口未拒绝')
        except urllib.error.HTTPError as error:
            require(error.code == 401, '匿名结算接口状态异常')
        results.append({'domain': domain, 'ready': ready['status'], 'migration': ready['migration_version'],
                        'verified_assets': len(checked), 'anonymous_status': 401})
    result = {'status': 'PASS', 'recorded_utc': now(), 'public': results}
    save(root / 'PUBLIC.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['prepare', 'upload', 'build', 'apply', 'verify', 'public', 'remote-build', 'remote-apply', 'remote-verify', 'remote-rollback'])
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    if args.mode.startswith('remote-'):
        require(args.root is not None and re.fullmatch(r'(?:/home/ubuntu|/opt/app-suite-cloud/releases/cutover-20260827/_rollback)/settlement-mobile-\d{8}T\d{6}Z', str(args.root)), '发布目录无效')
        if args.mode in {'remote-apply', 'remote-rollback'}:
            with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = {'remote-apply': remote_apply, 'remote-rollback': remote_rollback}[args.mode](args.root)
        else:
            result = {'remote-build': remote_build, 'remote-verify': remote_verify}[args.mode](args.root)
    elif args.mode == 'prepare':
        result = prepare()
    elif args.mode == 'public':
        result = public()
    else:
        result = cloud(args.mode)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
