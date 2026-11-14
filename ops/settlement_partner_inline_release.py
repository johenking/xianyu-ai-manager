#!/usr/bin/env python3
"""合作人内嵌账号原子静态发布；冻结清单、当前镜像、全资源与独立回退。"""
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
TASK = PROJECT / 'outputs/settlement-partner-inline-20260916'
RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
DOMAINS = ['https://xianyu.cxywjx.top', 'https://xianyu-cloud.cxywjx.top']
RELEASE_PREFIX = 'settlement-partner-inline-'
EXPECTED_SCHEMA = '2026091602'
DOCKERFILE = 'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY static/ /app/static/\n'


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
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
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
for sub in ('utils','services','repositories','ops','frontend'):
 for directory,dirs,files in os.walk(r/sub):
  dirs[:]=[d for d in dirs if d not in {'__pycache__','.git','node_modules','.vite','dist'}]
  names.update(Path(directory)/n for n in files if n.endswith(('.py','.sh','.ts','.tsx','.js','.mjs','.json','.css','.html')))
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
    h = load(root / 'support.py', 'settlement_snapshot')
    h.run = run
    return h, manifest


BUSINESS_SNAPSHOT = r'''
import hashlib,json,os,sqlite3
from pathlib import Path
db=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=5)
db.execute('BEGIN')
tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%' ORDER BY name")]
def table_hash(name):
 rows=db.execute('SELECT * FROM "'+name.replace('"','""')+'"').fetchall()
 encoded=sorted(json.dumps(row,ensure_ascii=False,default=str) for row in rows)
 return {'rows':len(rows),'sha256':hashlib.sha256(json.dumps(encoded,ensure_ascii=False).encode()).hexdigest()}
out={name:table_hash(name) for name in tables}
db.close()
print(json.dumps(out))
'''


def snapshot(h):
    state = h.snapshot()
    state.update(json.loads(h.container_python(INVENTORY)))
    state['settlement_tables'] = json.loads(h.container_python(BUSINESS_SNAPSHOT))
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
    # 生产继续营业，账本可由用户正常写入；发布代码只读，不能把合法交易当作重启/回退理由。
    checks['settlement_tables_retained'] = before['settlement_tables'].keys() == after['settlement_tables'].keys()
    return checks


def assert_baseline(state, manifest):
    base = manifest['baseline']
    for name in ('image_id', 'container_id', 'started_at', 'persistent_image', 'persistent_image_id',
                 'index_sha256', 'asset_manifest_sha256', 'manifest_sha256', 'release_config_hashes',
                 'preserved_hashes', 'migration_version', 'policies'):
        require(state[name] == base[name], '发布基线已变化：' + name)
    require(state['status'] == 'ready' and state['health'] == 'healthy', '服务未就绪')
    require(state['migration_version'] == EXPECTED_SCHEMA, '纯前端不得改变迁移号')
    require(state['settlement_tables'].keys() == base['settlement_tables'].keys(), '结算表结构列表变化')


def inventory_hashes(raw):
    return {**raw['preserved_hashes'], **{
        'static/' + name: sha_bytes(text.encode()) for name, text in raw['static_original'].items()}}


def verify_image(image_id, hashes):
    code = INVENTORY
    raw = json.loads(run(['docker', 'run', '--rm', '-i', '--pull=never', '--network', 'none',
                          '--cpus', '0.5', '--memory', '384m', '--pids-limit', '64', '--entrypoint',
                          'python3', image_id, '-'], data=code.encode(), timeout=120))
    actual = inventory_hashes(raw)
    bad = [name for name in set(actual) | set(hashes) if actual.get(name) != hashes.get(name)]
    require(not bad, '镜像完整代码/资源清单不符：' + ','.join(sorted(bad)))
    return {'files_verified': len(actual), 'exact_inventory': True}


def verify_payload(root, manifest):
    require((root / 'Dockerfile').read_text() == DOCKERFILE, 'Dockerfile超出仅静态覆盖范围')
    require(root.name == manifest['release_id'] and re.fullmatch(r'settlement-partner-inline-\d{8}T\d{6}Z', root.name), '发布身份错误')
    require(manifest['image'] == 'xianyu-ai-manager:' + root.name, '发布镜像标记错误')
    for folder, key in [('static', 'files'), ('frontend-source', 'frontend_sources'), ('qa', 'qa_files')]:
        paths = list((root / folder).rglob('*'))
        require(not any(p.is_symlink() for p in paths), '候选禁止软链接')
        actual = {p.relative_to(root / folder).as_posix() for p in paths if p.is_file()}
        require(actual == set(manifest[key]), '候选含未登记或缺失文件：' + folder)
        for name, expected in manifest[key].items():
            require(not Path(name).is_absolute() and '..' not in Path(name).parts, '候选路径无效')
            if folder == 'static':
                require(name in {'index.html', '.asset-generations.json'} or re.fullmatch(r'assets/[A-Za-z0-9_.-]+', name), '静态路径无效')
            require(sha(root / folder / name) == expected, '候选字节已变化：' + name)
    require(sha(root / 'support.py') == manifest['support_sha256'], '辅助源码改变')
    require(sha(root / 'deploy.py') == manifest['deploy_sha256'], '发布源码改变')


def capture():
    destination = TASK / 'release-preparation/full-baseline.json'
    require(not destination.exists(), '完整基线已存在，先核对已有证据')
    connection = load(PROJECT / 'ops/settlement_workspace_prepare.py', 'cards_connection')
    code = 'import types,json,sys\nsys.dont_write_bytecode=True\n'
    code += 'h=types.ModuleType("snapshot_support");h.__file__="/tmp/cards-readonly-support.py"\n'
    code += 'exec(compile(' + repr((PROJECT / 'ops/qr_login_atomic_release.py').read_text()) + ',h.__file__,"exec"),h.__dict__)\n'
    code += 'd=types.ModuleType("cards_driver");d.__file__="/tmp/cards-readonly-driver.py"\n'
    code += 'exec(compile(' + repr(Path(__file__).read_text()) + ',d.__file__,"exec"),d.__dict__)\n'
    code += 'h.run=d.run\nprint(json.dumps(d.snapshot(h)))\n'
    result = json.loads(run(connection.ssh_command() + ['sudo -n python3 -'], data=code.encode(), timeout=120))
    registry = json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text())
    require(result['index_sha256'] == registry['index_sha256'] and result['asset_manifest_sha256'] == registry['asset_manifest_sha256'], '登记与实际前端不一致')
    require(result['persistent_image_id'] == registry['persistent_image_id'] and result['image_id'] == registry['runtime_image'], '登记与实际镜像不一致')
    require(result['status'] == 'ready' and result['health'] == 'healthy' and result['migration_version'] == EXPECTED_SCHEMA, '当前运行不可发布')
    save(destination, result)
    return {'status': 'PASS', 'captured_utc': result['recorded_utc'], 'preserved_files': len(result['preserved_hashes']), 'settlement_tables': len(result['settlement_tables'])}


def prepare():
    require(not (TASK / 'release-current.json').exists(), '已有发布单元，请核对原收据')
    baseline = json.loads((TASK / 'release-preparation/full-baseline.json').read_text())
    registry = json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text())
    require(registry == json.loads((TASK / 'release-preparation/registry-before.json').read_text()), '准备期间发布登记已变化')
    checks = json.loads((TASK / 'final-checks.json').read_text())
    candidate = TASK / 'candidate'
    sources = json.loads((candidate / 'frontend-source-hashes.json').read_text())
    require(checks['status'] == 'PASS' and sha(candidate / 'static/index.html') == checks['candidate_index_sha256'], '候选与验收版本不符')
    for name, expected in sources.items():
        require(sha(candidate / 'frontend-source' / name) == expected, '冻结完整源变化：' + name)
    for name, expected in checks['task_source_hashes'].items():
        require(sha(PROJECT / 'frontend' / name) == expected == sources[name], '维护任务源变化：' + name)
    prior_sources = json.loads((PROJECT / registry['source_hashes']).read_text())
    changed = {name for name in set(prior_sources) | set(sources) if prior_sources.get(name) != sources.get(name)}
    require(changed == set(checks['changed']), '候选混入其他任务源')
    fresh = json.loads((TASK / 'release-preparation/review.json').read_text())
    require(fresh['status'] == 'PASS' and fresh['source_hashes'] == sources and fresh['index_sha256'] == checks['candidate_index_sha256'], '尚未完成本次版本绑定审查')
    new_generation = json.loads((candidate / 'static/.asset-generations.json').read_text())['generations'][0]
    old_generations = json.loads(baseline['static_original']['.asset-generations.json'])['generations']
    unit = RELEASE_PREFIX + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    root = TASK / 'releases' / unit
    root.mkdir(parents=True, exist_ok=False)
    for folder, source, names in [('static', candidate / 'static', ['index.html', *new_generation]), ('frontend-source', candidate / 'frontend-source', sources)]:
        for name in names:
            target = root / folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((source / name).read_bytes())
    save(root / 'static/.asset-generations.json', {'generations': [new_generation] + [g for g in old_generations if g != new_generation]})
    (root / 'qa').mkdir()
    # 只复用已发布的隔离合成账本夹具；COPY范围不包括QA或前端源码。
    for name in ('monthly_check.py', 'settlement_release_check.py'):
        (root / 'qa' / name).write_bytes((TASK / 'release-preparation' / name).read_bytes())
    (root / 'support.py').write_bytes((PROJECT / 'ops/qr_login_atomic_release.py').read_bytes())
    (root / 'deploy.py').write_bytes(Path(__file__).read_bytes())
    (root / 'Dockerfile').write_text(DOCKERFILE)
    manifest = {'release_id': unit, 'image': 'xianyu-ai-manager:' + unit, 'remote_root': '/home/ubuntu/' + unit,
                'baseline': baseline, 'registry_before': registry, 'frontend_sources': sources,
                'source_delta': sorted(changed), 'files': {name: sha(root / 'static' / name) for name in ['index.html', '.asset-generations.json', *new_generation]},
                'qa_files': {name: sha(root / 'qa' / name) for name in ('monthly_check.py', 'settlement_release_check.py')},
                'deploy_sha256': sha(root / 'deploy.py'), 'support_sha256': sha(root / 'support.py'),
                'authorized_operation': 'frontend_atomic_release', 'expected_schema': EXPECTED_SCHEMA,
                'local_review_sha256': sha(TASK / 'release-preparation/review.json'), 'prepared_utc': now()}
    save(root / 'release.json', manifest)
    verify_payload(root, manifest)
    with tarfile.open(root / 'bundle.tgz', 'w:gz') as archive:
        for name in ('static', 'frontend-source', 'qa', 'support.py', 'deploy.py', 'Dockerfile', 'release.json'):
            archive.add(root / name, arcname=name)
    save(TASK / 'release-current.json', {'root': str(root), 'remote_root': manifest['remote_root'], 'bundle_sha256': sha(root / 'bundle.tgz')})
    return {'status': 'PREPARED', 'root': str(root), 'release_id': unit, 'static_files': len(manifest['files']), 'frontend_files': len(sources)}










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
  fd=os.open(p.parent,os.O_RDONLY|os.O_DIRECTORY)
  try: os.fsync(fd)
  finally: os.close(fd)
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
    reviewed = json.loads((root / 'REVIEWED.json').read_text())
    require(reviewed.get('status') == 'PASS' and reviewed.get('release_sha256') == sha(root / 'release.json')
            and reviewed.get('image_id') == build['image_id'], '当前发布单元尚未完成匹配版本审查')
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
        checks['exact_inventory'] = after['preserved_hashes'] == {
            **before['preserved_hashes'], **{'static/' + n: v for n, v in manifest['files'].items() if n.startswith('assets/')}}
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
    checks['exact_inventory'] = after['preserved_hashes'] == {
        **deployed['before']['preserved_hashes'], **{'static/' + n: v for n, v in manifest['files'].items() if n.startswith('assets/')}}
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
        save(root / 'UPLOAD.json', {'status': 'PASS', 'recorded_utc': now(), 'bundle_sha256': state['bundle_sha256']})
        return {'status': 'UPLOADED', 'remote_root': remote}
    if mode == 'approve':
        proof = json.loads((TASK / 'release-preparation/api-review.json').read_text())
        build = json.loads((root / 'BUILD.json').read_text())
        require(proof['status'] == 'PASS' and proof['image_id'] == build['image_id']
                and proof['release_sha256'] == sha(root / 'release.json'), '真实隔离API/发布驱动门禁未通过')
        raw = (json.dumps(proof, ensure_ascii=False, indent=2) + '\n').encode()
        code = 'import sys,json,hashlib,os;from pathlib import Path\np=Path(' + repr(remote) + ')\nraw=sys.stdin.buffer.read();v=json.loads(raw)\nassert v["release_sha256"]==hashlib.sha256((p/"release.json").read_bytes()).hexdigest()\nassert v["image_id"]==json.loads((p/"BUILD.json").read_text())["image_id"]\nf=(p/"REVIEWED.json").open("xb");f.write(raw);f.flush();os.fsync(f.fileno());f.close()\nprint("REVIEWED")'
        run(connection.ssh_command() + ['sudo -n python3 -c ' + shlex.quote(code)], data=raw, timeout=45)
        save(root / 'REVIEWED.json', proof)
        return {'status': 'REVIEWED', 'release_id': root.name}
    log = root / ('cloud-' + mode + '.log')
    require(not log.exists(), '已有该步骤执行记录，请读取收据而非重复执行')
    command = shlex.join(['sudo', '-n', 'python3', remote + '/deploy.py', 'remote-' + mode, '--root', remote])
    with log.open('xb') as output:
        result = subprocess.run(connection.ssh_command() + [command], stdout=output, stderr=subprocess.STDOUT, timeout=420)
    save(root / ('cloud-' + mode + '-exit.json'), {'exit_code': result.returncode})
    require(result.returncode == 0, '云端步骤失败：' + mode + '；读取本单元收据确认现场状态')
    value = json.loads(log.read_text())
    save(root / (mode.upper() + '.json'), value)
    return {'status': value['status'], 'mode': mode, 'release_id': root.name, 'evidence': str(root)}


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
        require(ready['status'] == 'ready' and ready['migration_version'] == EXPECTED_SCHEMA, '公网就绪/迁移变化')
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
                        'verified_assets': len(checked), 'anonymous_status': 401, 'entry_references_match': True,
                        'canonical_url_without_cache_buster': True})
    result = {'status': 'PASS', 'recorded_utc': now(), 'public': results}
    name = 'PUBLIC-' + datetime.now(timezone.utc).strftime('%H%M%S') + '.json'
    save(root / name, result)
    return {**result, 'evidence': str(root / name)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['capture', 'prepare', 'upload', 'build', 'approve', 'apply', 'verify', 'public',
                                         'remote-build', 'remote-apply', 'remote-verify', 'remote-rollback'])
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    if args.mode.startswith('remote-'):
        require(args.root is not None and re.fullmatch(r'(?:/home/ubuntu|/opt/app-suite-cloud/releases/cutover-20260827/_rollback)/settlement-partner-inline-\d{8}T\d{6}Z', str(args.root)), '发布目录无效')
        if args.mode in {'remote-apply', 'remote-rollback'}:
            with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = {'remote-apply': remote_apply, 'remote-rollback': remote_rollback}[args.mode](args.root)
        else:
            result = {'remote-build': remote_build, 'remote-verify': remote_verify}[args.mode](args.root)
    elif args.mode == 'capture':
        result = capture()
    elif args.mode == 'prepare':
        result = prepare()
    elif args.mode == 'public':
        result = public()
    else:
        result = cloud(args.mode)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()


