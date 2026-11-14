#!/usr/bin/env python3
"""月内结算发布：固定线上基底、隔离验收、一次应用加载和独立回退。

不会确认真实账单或登记收款。构建、准备、发布各阶段有独立收据；
调用中断后先读已有收据，禁止以重跑 apply 代替查询状态。
"""
from __future__ import annotations

import argparse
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
import time
import urllib.error
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
TASK = PROJECT / 'outputs/settlement-monthly-20260916'
RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
MIGRATION = '2026091601'
BACKEND = ('services/settlement.py', 'services/settlement_monthly.py', 'settlement_api.py', 'schema_migrations.py')
CONFIGS = ('manifest.env', 'env/app-a.env', 'env/global_config.yml', 'compose/app-a.cloud.yml')
DOMAINS = ('https://xianyu.cxywjx.top', 'https://xianyu-cloud.cxywjx.top')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    return sha(Path(path).read_bytes())


def now():
    return datetime.now(timezone.utc).isoformat()


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, '无法读取辅助模块')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(args, *, data=None, cwd=None, env=None, timeout=60, log=None):
    result = subprocess.run(args, input=data, capture_output=True, cwd=cwd, env=env, timeout=timeout)
    if log is not None:
        atomic(log, result.stdout + result.stderr, 0o600)
    require(result.returncode == 0, f'{args[0]} 退出码 {result.returncode}；请读取该阶段日志')
    return result.stdout


def atomic(path, data, mode=0o600):
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix=path.name + '.monthly-', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)


def save(path, value):
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def inspect(name):
    return json.loads(run(['docker', 'inspect', name]))[0]


def environment(image):
    return dict(os.environ, APP_A_IMAGE=image, APP_A_ENV_FILE=str(RELEASE / 'env/app-a.env'),
                APP_A_CONFIG_FILE=str(RELEASE / 'env/global_config.yml'))


def compose(image):
    return ['docker', 'compose', '-p', 'app-a-cloud', '-f', str(RELEASE / 'compose/app-a.cloud.yml')]


LEDGER_REPORT = r'''
import hashlib,json,os,sqlite3,urllib.request
from pathlib import Path
c=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
queries={
 'accounts':'SELECT id,user_id,auto_confirm,pause_duration,cookie_refresh_enabled,cookie_refresh_interval_minutes,proxy_enabled,proxy_server,proxy_username,proxy_password_encrypted FROM cookies ORDER BY id',
 'listeners':'SELECT cookie_id,enabled FROM cookie_status ORDER BY cookie_id',
 'ai_settings':'SELECT * FROM ai_reply_settings ORDER BY cookie_id',
 'default_replies':'SELECT * FROM default_replies ORDER BY cookie_id',
 'system_settings':'SELECT key,value FROM system_settings ORDER BY key',
 'model_profiles':'SELECT * FROM ai_provider_profiles ORDER BY id'}
def hashed(rows): return hashlib.sha256(json.dumps(rows,ensure_ascii=False,default=str).encode()).hexdigest()
policies={k:hashed(c.execute(q).fetchall()) for k,q in queries.items()}
names=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%' ORDER BY name")]
out={'policies':policies,'accounts':c.execute('SELECT COUNT(*) FROM cookies').fetchone()[0],
 'schema':c.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0],
 'versions':[r[0] for r in c.execute('SELECT version FROM schema_migrations ORDER BY version')],
 'settlement_counts':{n:c.execute('SELECT COUNT(*) FROM "'+n+'"').fetchone()[0] for n in names},
 'settlement_hashes':{n:hashed(c.execute('SELECT * FROM "'+n+'"').fetchall()) for n in names},
 'refresh_states':dict(c.execute('SELECT state,COUNT(*) FROM account_session_refresh_status GROUP BY state').fetchall())}
c.close()
out['health']=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=12))
print(json.dumps(out))
'''


def database_report():
    return json.loads(run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=LEDGER_REPORT.encode()))


def helpers(root):
    manifest = json.loads((root / 'release.json').read_text())
    require(root.name == manifest['release_id'], '发布单元身份不符')
    for name in ('deploy.py', 'support.py', 'qa/monthly_check.py', 'qa/settlement_release_check.py'):
        require(digest(root / name) == manifest['driver_hashes'][name], '冻结脚本发生变化：' + name)
    helper = load_module(root / 'support.py', 'monthly_release_support')
    helper.IMAGE = manifest['image']
    helper.environment = lambda image=manifest['image']: environment(image)
    return manifest, helper


def inventory(helper, image=None):
    command = (['docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.5', '--memory', '384m',
                '--pids-limit', '64', '--entrypoint', 'python3', image, '-'] if image else
               ['docker', 'exec', '-i', CONTAINER, 'python3', '-'])
    return json.loads(run(command, data=helper.INVENTORY.encode(), timeout=120))


def verify_payload(root, manifest):
    actual = {p.relative_to(root / 'candidate').as_posix() for p in (root / 'candidate').rglob('*') if p.is_file()}
    require(actual == set(manifest['task_files']), '候选包含未登记文件')
    require(not any(p.is_symlink() for p in (root / 'candidate').rglob('*')), '候选不能包含软链接')
    for name, value in manifest['task_files'].items():
        require(digest(root / 'candidate' / name) == value, '候选摘要变化：' + name)
    for name, value in manifest['frontend_sources'].items():
        require(digest(root / 'frontend-source' / name) == value, '完整前端源变化：' + name)
    require((root / 'Dockerfile').read_text() == 'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n', '镜像构建范围变化')


def check_before(manifest, helper):
    base = manifest['baseline']
    current = inspect(CONTAINER)
    require(current['Id'] == base['container_id'] and current['Image'] == base['image_id'], '生产容器已变化，停止旧候选')
    require(current['State'].get('Health', {}).get('Status') == 'healthy', '生产当前未就绪')
    require(helper.files_fingerprint() == base['release_files'], '生产发布配置变化')
    require(helper.runtime_signature(current) == base['runtime'], '生产运行配置变化')
    require(inventory(helper) == base['files'], '生产源或静态资源变化')
    require(inspect(base['persistent_image'])['Id'] == base['persistent_image_id'], '持久基底标签变化')
    return current


def isolated(root, image, mode, *, compatibility=None):
    command = ['docker', 'run', '--rm', '--network', 'none', '--cpus', '0.75', '--memory', '768m',
               '--pids-limit', '128', '--mount', f'type=bind,source={root}/qa,target=/qa,readonly',
               '-e', 'PYTHONPATH=/qa:/app', '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LOGURU_LEVEL=ERROR']
    if compatibility is not None:
        command += ['--mount', f'type=bind,source={compatibility},target=/compat']
    command += ['--entrypoint', 'python3', image, '/qa/monthly_check.py', mode]
    raw = run(command, timeout=180, log=root / (mode + '.log'))
    result = json.loads(raw.decode().strip().splitlines()[-1])
    require(result.get('status') == 'PASS', '隔离检查未通过：' + mode)
    return result


def startup(root, image, manifest):
    name = root.name + '-startup'
    require(subprocess.run(['docker', 'inspect', name], capture_output=True, timeout=10).returncode != 0, '启动验收容器已存在')
    run(['docker', 'run', '-d', '--name', name, '--network', 'none', '--cpus', '0.75', '--memory', '768m',
         '--pids-limit', '128', '-e', 'DB_PATH=/tmp/monthly-startup.sqlite3', '-e', 'SQL_LOG_ENABLED=false',
         '-e', 'LOGURU_LEVEL=ERROR', '-e', 'PYTHONDONTWRITEBYTECODE=1', image])
    code = "import json,urllib.request;h=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2));assert h['status']=='ready' and h['migration_version']==" + repr(MIGRATION) + ";o=json.load(urllib.request.urlopen('http://127.0.0.1:8080/openapi.json',timeout=2));n=sum(1 for p,m in o['paths'].items() if p.startswith('/api/settlements') for k in m if k in ['get','post','put']);assert n==" + str(manifest['settlement_routes']) + ";print(json.dumps({'ready':True,'routes':n,'migration':h['migration_version']}))"
    try:
        state = inspect(name)
        require(not state['Mounts'] and state['HostConfig']['NetworkMode'] == 'none', '启动验收未隔离')
        for _ in range(60):
            process = subprocess.run(['docker', 'exec', name, 'python3', '-c', code], capture_output=True, timeout=6)
            if process.returncode == 0:
                return {'status': 'PASS', **json.loads(process.stdout), 'network': 'none', 'production_mounts': False}
            require(inspect(name)['State']['Running'], '候选启动进程退出')
            time.sleep(1)
        raise RuntimeError('候选默认启动未就绪')
    finally:
        run(['docker', 'logs', name], log=root / 'startup.log')
        run(['docker', 'rm', '-f', '-v', name])


def remote_build(root):
    manifest, helper = helpers(root)
    require(not (root / 'BUILD.json').exists(), '已有构建收据，请读取')
    verify_payload(root, manifest)
    check_before(manifest, helper)
    baseline = manifest['baseline']
    base = inspect(baseline['persistent_image_id'])
    base_inventory = manifest.get('base_image_files', baseline['files'])
    require(inventory(helper, base['Id']) == base_inventory, '持久基底文件不匹配已核对的清单')
    pinned = manifest['image'] + '-base'
    run(['docker', 'tag', base['Id'], pinned])
    require(inspect(pinned)['Id'] == base['Id'], '固定基底标签失败')
    run(['docker', 'build', '--network', 'none', '--pull=false', '--build-arg', 'BASE_IMAGE=' + pinned,
         '-t', manifest['image'], '.'], cwd=root, timeout=240, log=root / 'docker-build.log')
    candidate = inspect(manifest['image'])
    require(candidate['Config'] == base['Config'], '镜像默认运行配置变化')
    require(candidate['RootFS']['Layers'][:len(base['RootFS']['Layers'])] == base['RootFS']['Layers'], '基底镜像继承不符')
    expected = {**base_inventory, **manifest['task_files']}
    actual = inventory(helper, candidate['Id'])
    require(actual == expected, '候选文件与限定清单不符')
    checks = isolated(root, candidate['Id'], 'candidate')
    start = startup(root, candidate['Id'], manifest)
    compatibility = root / 'synthetic-compatibility'
    compatibility.mkdir(mode=0o700)
    current_compat = isolated(root, candidate['Id'], 'candidate-compat', compatibility=compatibility)
    previous_compat = isolated(root, base['Id'], 'previous-compat', compatibility=compatibility)
    check_before(manifest, helper)
    result = {'status': 'PASS', 'recorded_utc': now(), 'image_id': candidate['Id'], 'base_image_id': base['Id'],
              'inventory': actual, 'checks': checks, 'startup': start, 'candidate_compat': current_compat,
              'previous_compat': previous_compat, 'production_unchanged': True}
    save(root / 'BUILD.json', result)
    return {'status': 'PASS', 'image_id': candidate['Id'], 'files': len(actual), 'checks': checks, 'startup': start}


MIGRATION_CHECK = r'''
import hashlib,json,os,sqlite3,tempfile
from pathlib import Path
d=Path('/migration/working.sqlite3'); tmp=Path(tempfile.mkdtemp(prefix='monthly-migration-'))
os.environ.update(ACCOUNT_CREDENTIAL_KEY_FILE=str(tmp/'account.key'),AI_PROVIDER_KEY_FILE=str(tmp/'provider.key'),SYSTEM_SECRET_KEY_FILE=str(tmp/'system.key'),SQL_LOG_ENABLED='false',LOGURU_LEVEL='ERROR',DB_PATH=str(d))
from schema_migrations import MIGRATIONS,MigrationRunner
c=sqlite3.connect(d);c.execute('PRAGMA foreign_keys=ON')
applied={r[0] for r in c.execute('SELECT version FROM schema_migrations')}
assert [m.version for m in MIGRATIONS if m.version not in applied]==['2026091601'],'不是单一结算迁移'
names=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_migrations' ORDER BY name")]
def hashes():
 out={}
 for n in names:
  q='"'+n.replace('"','""')+'"'; h=hashlib.sha256();count=0
  for row in c.execute('SELECT * FROM '+q): h.update(json.dumps(row,ensure_ascii=False,default=str,separators=(',',':')).encode()+b'\n');count+=1
  out[n]={'rows':count,'hash':h.hexdigest()}
 return out
before=hashes(); oldledger=c.execute('SELECT version,name,applied_at FROM schema_migrations ORDER BY version').fetchall()
r=MigrationRunner(c,str(d),backup_enabled=False).run();assert r==['2026091601'];assert hashes()==before
assert c.execute("SELECT version,name,applied_at FROM schema_migrations WHERE version!='2026091601' ORDER BY version").fetchall()==oldledger
assert MigrationRunner(c,str(d),backup_enabled=False).run()==[];assert hashes()==before
assert c.execute('PRAGMA quick_check').fetchone()[0]=='ok';assert c.execute('PRAGMA foreign_key_check').fetchall()==[]
tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%' ORDER BY name")]
new=[n for n in tables if n not in names];assert new;assert all(c.execute('SELECT COUNT(*) FROM "'+n+'"').fetchone()[0]==0 for n in new)
c.close();print(json.dumps({'status':'PASS','migration':r,'old_tables_unchanged':len(names),'new_empty_tables':new,'idempotent':True,'foreign_key_errors':0}))
'''


def remote_prepare(root):
    manifest, helper = helpers(root)
    build = json.loads((root / 'BUILD.json').read_text())
    require(build['status'] == 'PASS' and inspect(manifest['image'])['Id'] == build['image_id'], '构建状态或镜像变化')
    require(not (root / 'PREPARED.json').exists(), '已有准备收据，请读取')
    current = check_before(manifest, helper)
    resolved_hash = helper.check_compose(current, inspect(build['image_id']))
    report = database_report()
    require(report['schema'] == manifest['baseline']['database']['schema'], '生产迁移已变化')
    rollback_probe = rollback_monthly_guard(current, manifest['baseline']['persistent_image_id'])
    rollback = RELEASE / '_rollback' / root.name
    rollback.mkdir(mode=0o700)
    for name in CONFIGS:
        target = rollback / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((RELEASE / name).read_bytes())
        target.chmod(0o600)
    backup = '/app/backups/' + root.name + '.sqlite3'
    code = "import os,sqlite3,json;from pathlib import Path\np=Path(" + repr(backup) + ");assert not p.exists();s=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=10);d=sqlite3.connect(p);s.backup(d,pages=256,sleep=.01);assert d.execute('PRAGMA quick_check').fetchone()[0]=='ok';d.close();s.close();p.chmod(0o600);print(json.dumps({'quick_check':'ok','bytes':p.stat().st_size}))"
    backup_info = json.loads(run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=code.encode(), timeout=90))
    private = rollback / 'private-migration'
    private.mkdir(mode=0o700)
    run(['docker', 'cp', CONTAINER + ':' + backup, str(private / 'working.sqlite3')])
    (private / 'working.sqlite3').chmod(0o600)
    output = run(['docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.75', '--memory', '512m',
                  '--pids-limit', '96', '--mount', f'type=bind,source={private},target=/migration', '-e', 'PYTHONPATH=/app',
                  '-e', 'PYTHONDONTWRITEBYTECODE=1', '--entrypoint', 'python3', build['image_id'], '-'],
                 data=MIGRATION_CHECK.encode(), timeout=180, log=root / 'migration.log')
    migration = json.loads(output.decode().strip().splitlines()[-1])
    require(migration['status'] == 'PASS', '生产副本迁移演练未通过')
    current = check_before(manifest, helper)
    after = database_report()
    require(after['policies'] == report['policies'], '准备过程中账号设置变化')
    result = {'status': 'PASS', 'recorded_utc': now(), 'image_id': build['image_id'], 'before': after,
              'runtime': helper.runtime_signature(current), 'other_services': helper.other_services(),
              'files': helper.files_fingerprint(), 'compose_hash': resolved_hash, 'database_backup': backup,
              'backup_info': backup_info, 'migration': migration, 'rollback_dir': str(rollback),
              'rollback_guard_probe': rollback_probe,
              'manifest_mode': (RELEASE / 'manifest.env').stat().st_mode & 0o777,
              'release_hash': digest(root / 'release.json')}
    save(root / 'PREPARED.json', result)
    # 回退驱动及校验依赖独立保留，不依赖上传暂存目录。
    for name in ('deploy.py', 'support.py', 'release.json', 'BUILD.json', 'PREPARED.json',
                 'qa/monthly_check.py', 'qa/settlement_release_check.py'):
        target = rollback / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / name).read_bytes())
        target.chmod(0o600)
    script = '#!/bin/sh\nset -eu\nexec sudo -n python3 ' + shlex.quote(str(rollback / 'deploy.py')) + ' remote-rollback --root ' + shlex.quote(str(rollback)) + ' "$@"\n'
    atomic(rollback / 'rollback.sh', script.encode(), 0o700)
    return {'status': 'PASS', 'migration': migration, 'backup': backup_info, 'rollback_dir': str(rollback)}


def remote_apply(root):
    manifest, helper = helpers(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    reviewed = json.loads((root / 'REVIEWED.json').read_text())
    require(reviewed['status'] == 'PASS' and reviewed['release_hash'] == digest(root / 'release.json'), '缺少绑定当前候选的最终验收')
    require(prepared['status'] == 'PASS' and prepared['release_hash'] == digest(root / 'release.json'), '发布准备已变化')
    verify_payload(root, manifest)
    current = check_before(manifest, helper)
    require(inspect(manifest['image'])['Id'] == prepared['image_id'], '候选镜像标签变化')
    require(helper.check_compose(current, inspect(prepared['image_id'])) == prepared['compose_hash'], 'compose 变化')
    report = database_report()
    require(report['policies'] == prepared['before']['policies'], '账号设置变化')
    require(report['settlement_hashes'] == prepared['before']['settlement_hashes'], '准备后结算账本变化，请重新核对而非覆盖')
    require(helper.other_services() == prepared['other_services'], '其他服务变化')
    raw = (RELEASE / 'manifest.env').read_bytes()
    require(sha(raw) == prepared['files']['manifest.env'], '持久发布配置变化')
    marker = RELEASE / '_rollback' / (root.name + '.attempted')
    with marker.open('xb') as handle:
        os.chmod(marker, 0o600)
        handle.write((str(root) + '\n').encode())
        handle.flush()
        os.fsync(handle.fileno())
    save(root / 'ATTEMPT.json', {'at': now(), 'old_container': current['Id'], 'image_id': prepared['image_id'], 'reload_commands': 1})
    updated = re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + manifest['image'], raw.decode(), flags=re.M).encode()
    atomic(RELEASE / 'manifest.env', updated, prepared['manifest_mode'])
    command = compose(manifest['image']) + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150', 'app-a']
    process = subprocess.run(command, env=environment(manifest['image']), capture_output=True, timeout=180)
    atomic(root / 'compose.log', process.stdout + process.stderr)
    save(root / 'RELOAD.json', {'exit_code': process.returncode, 'reload_commands': 1, 'recorded_utc': now()})
    require(process.returncode == 0, '应用加载未通过；不自动追加加载，先检查现场')
    return remote_verify(root)


def remote_verify(root):
    manifest, helper = helpers(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    build = json.loads((root / 'BUILD.json').read_text())
    current = inspect(CONTAINER)
    report = database_report()
    baseline = manifest['baseline']
    rollback = Path(prepared['rollback_dir'])
    checks = {
        'candidate_active': current['Image'] == build['image_id'],
        'healthy': current['State'].get('Health', {}).get('Status') == 'healthy' and report['health']['status'] == 'ready',
        'migration': report['schema'] == MIGRATION and report['health']['migration_version'] == MIGRATION,
        'only_declared_migration': set(report['versions']) - set(prepared['before']['versions']) == {MIGRATION},
        'new_application': current['Id'] != baseline['container_id'],
        'no_automatic_restart': current['RestartCount'] == 0 and not current['State']['OOMKilled'],
        'runtime_configuration': helper.runtime_signature(current) == prepared['runtime'],
        'account_settings': report['policies'] == prepared['before']['policies'],
        'account_count': report['accounts'] == prepared['before']['accounts'],
        'old_ledger_preserved': all(report['settlement_hashes'].get(n) == v for n, v in prepared['before']['settlement_hashes'].items()),
        'other_services': helper.other_services() == prepared['other_services'],
        'runtime_files': inventory(helper) == build['inventory'],
        'manifest': re.findall(r'^APP_A_IMAGE=(.*)$', (RELEASE / 'manifest.env').read_text(), re.M) == [manifest['image']],
        'rollback_entry': os.access(rollback / 'rollback.sh', os.X_OK),
        'rollback_dependencies': all((rollback / n).is_file() and digest(rollback / n) == digest(root / n)
                                     for n in ('deploy.py', 'support.py', 'release.json', 'qa/monthly_check.py', 'qa/settlement_release_check.py')),
    }
    result = {'status': 'PASS' if all(checks.values()) else 'FAIL', 'checks': checks, 'recorded_utc': now(),
              'image': manifest['image'], 'image_id': current['Image'], 'started_at': current['State']['StartedAt'],
              'database': report, 'rollback_dir': str(rollback), 'database_restored': False}
    save(root / 'DEPLOYED.json', result)
    require(all(checks.values()), '发布后核验未通过：' + ','.join(n for n, v in checks.items() if not v))
    return result


def rollback_monthly_guard(current, image_id):
    """独立只读检查：已有月内业务账单时不允许退回旧七天写入语义。

    仅挂载承载数据库的那个卷，不依赖当前应用是否仍在运行，也不加载
    DBManager、迁移或账号凭据。不能安全读取时停止回退，不猜测为空。
    """
    values = dict(v.split('=', 1) for v in current['Config'].get('Env', []) if '=' in v)
    db_path = Path(values.get('DB_PATH', 'data/xianyu_data.db'))
    if not db_path.is_absolute():
        db_path = Path(current['Config'].get('WorkingDir') or '/app') / db_path
    mounts = [m for m in current['Mounts'] if db_path.is_relative_to(Path(m['Destination']))]
    require(bool(mounts), '回退预检未定位到持久数据库卷')
    mount = max(mounts, key=lambda m: len(m['Destination']))
    require(mount['Type'] in {'volume', 'bind'}, '回退预检不支持该数据卷类型')
    source = mount['Name'] if mount['Type'] == 'volume' else mount['Source']
    code = "import json,sqlite3;from pathlib import Path\nc=sqlite3.connect(Path(" + repr(str(db_path)) + ").as_uri()+'?mode=ro',uri=True,timeout=10)\ne=c.execute(\"SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='settlement_monthly_entries'\").fetchone()[0]\nn=c.execute('SELECT COUNT(*) FROM settlement_monthly_entries').fetchone()[0] if e else 0\nc.close();print(json.dumps({'monthly_entries':n,'read_only':True}))"
    raw = run(['docker', 'run', '--rm', '--network', 'none', '--cpus', '0.5', '--memory', '128m', '--pids-limit', '32',
               '--mount', f"type={mount['Type']},source={source},target={mount['Destination']},readonly",
               '--entrypoint', 'python3', image_id, '-c', code], timeout=30)
    result = json.loads(raw)
    require(result['read_only'] and result['monthly_entries'] == 0,
            '已有月内结算业务记录，禁止回旧七天写入语义；保留现库并采用兼容修复，不恢复旧数据库')
    return result


def remote_rollback(root, authorized=False):
    require(authorized, '回退额外加载须显式授权')
    manifest, helper = helpers(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    old = manifest['baseline']['persistent_image']
    old_id = manifest['baseline']['persistent_image_id']
    current = inspect(CONTAINER)
    require(current['Image'] in {prepared['image_id'], old_id, manifest['baseline']['image_id']}, '已有更新部署，拒绝回退')
    require(inspect(old)['Id'] == old_id, '回退镜像标签变化')
    require(helper.runtime_signature(current) == prepared['runtime'], '运行配置已变化，拒绝回退')
    require(all(helper.files_fingerprint()[n] == prepared['files'][n] for n in CONFIGS if n != 'manifest.env'), '配置已变化')
    ledger_guard = rollback_monthly_guard(current, old_id)
    raw = (RELEASE / 'manifest.env').read_bytes()
    require(re.findall(r'^APP_A_IMAGE=(.*)$', raw.decode(), re.M) in ([manifest['image']], [old]), '持久指针已变化')
    if re.findall(r'^APP_A_IMAGE=(.*)$', raw.decode(), re.M) != [old]:
        atomic(RELEASE / 'manifest.env', re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + old, raw.decode(), flags=re.M).encode(), prepared['manifest_mode'])
    unchanged_healthy = current['Image'] in {old_id, manifest['baseline']['image_id']} and current['State'].get('Health', {}).get('Status') == 'healthy'
    if not unchanged_healthy:
        run(compose(old) + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150', 'app-a'],
            env=environment(old), timeout=180, log=root / 'rollback-compose.log')
        require(inspect(CONTAINER)['Image'] == old_id, '旧镜像未加载')
    result = {'status': 'PASS', 'recorded_utc': now(), 'reload_commands': 0 if unchanged_healthy else 1,
              'database_restored': False, 'monthly_ledger_guard': ledger_guard}
    save(root / 'ROLLED_BACK.json', result)
    return result


def assemble():
    previous_pointer = TASK / 'release-current.json'
    if previous_pointer.exists():
        previous = json.loads(previous_pointer.read_text())
        previous_root = Path(previous['root'])
        failure = previous_root / 'cloud-build-exit.json'
        require(failure.is_file() and json.loads(failure.read_text())['exit_code'] != 0,
                '已有发布单元且不属于构建失败；先核对状态，不重复组装')
        require(not any((previous_root / n).exists() for n in ('BUILD.json', 'PREPARED.json', 'ATTEMPT.json', 'DEPLOYED.json')),
                '旧单元已有构建或发布收据，先核对状态')
        archive = previous_root / 'superseded-pointer.json'
        if archive.exists():
            require(archive.read_bytes() == previous_pointer.read_bytes(), '旧发布指针归档不一致')
        else:
            archive.write_bytes(previous_pointer.read_bytes())
    inputs = json.loads((TASK / 'preparation/candidate-inputs.json').read_text())
    baseline = json.loads((TASK / 'preparation/baseline.json').read_text())
    require(baseline['registry_matches_live'], '登记未匹配线上基线')
    reconciliation_path = TASK / 'preparation/base-image-reconciliation.json'
    reconciliation = json.loads(reconciliation_path.read_text()) if reconciliation_path.is_file() else None
    base_inventory = baseline['files']
    if reconciliation is not None:
        require(reconciliation['status'] == 'PASS' and reconciliation['persistent_image_id'] == baseline['persistent_image_id'],
                '基底对照未绑定已核验镜像')
        published = json.loads((PROJECT / baseline['registry']['source_hashes']).read_text())
        reviewed_names = {'frontend/components/ItemKnowledgeModal.tsx', 'frontend/components/ItemKnowledgeTransferModal.tsx', 'frontend/services/api/ai.ts'}
        base_inventory = reconciliation['base_image_files']
        changes = {name for name in set(base_inventory) | set(baseline['files']) if base_inventory.get(name) != baseline['files'].get(name)}
        require(changes == reviewed_names, '基底差异超出已核实的旧前端源副本')
        require(all(base_inventory[name] == published[name.removeprefix('frontend/')] for name in changes),
                '镜像中前端源副本不匹配已发布完整源')
    frontend = Path(inputs['frontend_source'])
    static = Path(inputs['static_dir'])
    for name, expected in inputs['frontend_hashes'].items():
        require(digest(frontend / name) == expected, '已验证前端源变化：' + name)
    checks = json.loads(Path(inputs['frontend_checks']).read_text())
    require(checks['status'] == 'PASS', '前端基础检查未通过')
    unit = 'settlement-monthly-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    root = TASK / 'releases' / unit
    root.mkdir(parents=True)
    candidate = root / 'candidate'
    for name in BACKEND:
        source = Path(inputs['backend_source']) / name
        require(digest(source) == inputs['backend_hashes'][name], '已验证后端源变化：' + name)
        target = candidate / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    for name in inputs['frontend_hashes']:
        target = root / 'frontend-source' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((frontend / name).read_bytes())
    generation = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    old = json.loads((TASK / 'preparation/production-original/static/.asset-generations.json').read_text())['generations']
    for name in ['index.html', *generation]:
        require(name == 'index.html' or re.fullmatch(r'assets/[A-Za-z0-9_.-]+', name), '静态路径无效')
        target = candidate / 'static' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((static / name).read_bytes())
    save(candidate / 'static/.asset-generations.json', {'generations': [generation] + [g for g in old if g != generation]})
    for target_name, source in [('deploy.py', Path(__file__)), ('support.py', PROJECT / 'ops/qr_login_activate_once.py'),
                                ('qa/settlement_release_check.py', PROJECT / 'ops/settlement_release_check.py'),
                                ('qa/monthly_check.py', PROJECT / 'ops/verify_settlement_monthly.py')]:
        target = root / target_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    (root / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n')
    files = {p.relative_to(candidate).as_posix(): digest(p) for p in sorted(candidate.rglob('*')) if p.is_file()}
    for name, value in files.items():
        if name.startswith('static/assets/') and name in baseline['files']:
            require(value == baseline['files'][name], '旧资产同名内容冲突')
    manifest = {'release_id': unit, 'image': 'xianyu-ai-manager:' + unit, 'baseline': baseline,
                'base_image_files': base_inventory, 'base_image_reconciliation': reconciliation,
                'task_files': files, 'frontend_sources': inputs['frontend_hashes'], 'settlement_routes': inputs['settlement_routes'],
                'driver_hashes': {n: digest(root / n) for n in ('deploy.py', 'support.py', 'qa/monthly_check.py', 'qa/settlement_release_check.py')},
                'scope': '固定月内账期、累计差额与简化结算；不改真实账单、收款、AI或发货配置'}
    save(root / 'release.json', manifest)
    verify_payload(root, manifest)
    with tarfile.open(root / 'bundle.tgz', 'w:gz') as archive:
        for name in ('candidate', 'frontend-source', 'qa', 'release.json', 'Dockerfile', 'support.py', 'deploy.py'):
            archive.add(root / name, arcname=name)
    save(TASK / 'release-current.json', {'root': str(root), 'remote_root': '/home/ubuntu/' + unit, 'bundle_sha256': digest(root / 'bundle.tgz')})
    return {'status': 'ASSEMBLED', 'root': str(root), 'task_files': len(files)}


def cloud(mode):
    state = json.loads((TASK / 'release-current.json').read_text())
    root, remote = Path(state['root']), state['remote_root']
    connection = load_module(PROJECT / 'ops/settlement_workspace_prepare.py', 'monthly_connection')
    if mode == 'upload':
        raw = (root / 'bundle.tgz').read_bytes()
        require(sha(raw) == state['bundle_sha256'], '发布包摘要变化')
        code = 'import sys,io,tarfile,hashlib;from pathlib import Path\nraw=sys.stdin.buffer.read();assert hashlib.sha256(raw).hexdigest()==' + repr(state['bundle_sha256']) + '\np=Path(' + repr(remote) + ');p.mkdir(mode=0o700)\ntarfile.open(fileobj=io.BytesIO(raw),mode="r:gz").extractall(p,filter="data")\nprint("UPLOADED")'
        run(connection.ssh_command() + ['python3 -c ' + shlex.quote(code)], data=raw, timeout=120)
        return {'status': 'UPLOADED', 'remote_root': remote}
    if mode == 'review':
        review = json.loads((TASK / 'final-review.json').read_text())
        require(review['status'] == 'PASS' and review['release_hash'] == digest(root / 'release.json'), '最终验收未绑定当前发布单元')
        raw = json.dumps(review, ensure_ascii=False).encode()
        code = "import sys,hashlib,json;from pathlib import Path\nr=sys.stdin.buffer.read();assert hashlib.sha256(r).hexdigest()==" + repr(sha(raw)) + "\np=Path(" + repr(remote) + ");v=json.loads(r);assert v['release_hash']==hashlib.sha256((p/'release.json').read_bytes()).hexdigest();f=(p/'REVIEWED.json').open('xb');f.write(r);f.close();print('REVIEWED')"
        run(connection.ssh_command() + ['python3 -c ' + shlex.quote(code)], data=raw)
        save(root / 'REVIEWED.json', review)
        return {'status': 'REVIEWED'}
    path = root / ('cloud-' + mode + '.log')
    require(not path.exists(), '该阶段已有执行日志；请先查询收据，不重复调用')
    command = shlex.join(['sudo', '-n', 'python3', remote + '/deploy.py', 'remote-' + mode, '--root', remote])
    with path.open('wb') as output:
        result = subprocess.run(connection.ssh_command() + [command], stdout=output, stderr=subprocess.STDOUT, timeout=900)
    save(root / ('cloud-' + mode + '-exit.json'), {'exit_code': result.returncode, 'recorded_utc': now()})
    require(result.returncode == 0, '云端阶段失败：' + mode + '；请读已有日志与远端收据')
    result = json.loads(path.read_text().strip().splitlines()[-1])
    save(root / (mode.upper() + '.json'), result)
    return {'status': result['status'], 'mode': mode, 'root': str(root)}


def public():
    state = json.loads((TASK / 'release-current.json').read_text())
    root = Path(state['root'])
    manifest = json.loads((root / 'release.json').read_text())
    results = []
    for domain in DOMAINS:
        def fetch(path):
            request = urllib.request.Request(domain + path, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(request, timeout=25) as response:
                require(response.status == 200, '公网请求非200')
                return response.read()
        health = json.loads(fetch('/health/ready'))
        require(health['status'] == 'ready' and health['migration_version'] == MIGRATION, '公网版本未就绪')
        html = fetch('/').decode()
        local = (root / 'candidate/static/index.html').read_text()
        for url in re.findall(r'(?:src|href)="([^"]+\.(?:js|css))"', local):
            require(url in html, '公网入口资源不是本代')
        checked = 0
        for name, expected in manifest['task_files'].items():
            if not name.startswith('static/assets/'):
                continue
            require(sha(fetch('/' + name)) == expected, '公网资产摘要不符：' + name)
            checked += 1
        for path in ('/api/settlements/bootstrap', '/api/settlements/monthly/workspace'):
            try:
                fetch(path)
                raise RuntimeError('匿名结算接口未拒绝')
            except urllib.error.HTTPError as error:
                require(error.code == 401, '匿名接口状态不是401')
        results.append({'domain': domain, 'status': 'ready', 'migration': MIGRATION, 'verified_assets': checked, 'anonymous_status': 401})
    result = {'status': 'PASS', 'recorded_utc': now(), 'domains': results}
    save(root / 'PUBLIC.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['assemble', 'upload', 'build', 'prepare', 'review', 'apply', 'verify', 'public',
                                        'remote-build', 'remote-prepare', 'remote-apply', 'remote-verify', 'remote-rollback'])
    parser.add_argument('--root', type=Path)
    parser.add_argument('--authorize-rollback', action='store_true')
    args = parser.parse_args()
    if args.mode.startswith('remote-'):
        require(args.root is not None and re.fullmatch(r'(?:/home/ubuntu|/opt/app-suite-cloud/releases/cutover-20260827/_rollback)/settlement-monthly-\d{8}T\d{6}Z', str(args.root)), '发布目录不符合限定范围')
        action = {'remote-build': remote_build, 'remote-prepare': remote_prepare, 'remote-apply': remote_apply,
                  'remote-verify': remote_verify, 'remote-rollback': lambda r: remote_rollback(r, args.authorize_rollback)}[args.mode]
        if args.mode in {'remote-prepare', 'remote-apply', 'remote-rollback'}:
            with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = action(args.root)
        else:
            result = action(args.root)
    elif args.mode == 'assemble':
        result = assemble()
    elif args.mode == 'public':
        result = public()
    else:
        result = cloud(args.mode)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
