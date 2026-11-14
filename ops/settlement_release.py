#!/usr/bin/env python3
"""基于线上原件发布结算中心，每一步独立执行并保存结果。

构建在隔离容器运行；准备阶段只写备份和验收材料。上线只切换
APP_A_IMAGE 并重建 app-a，保留业务配置；回退仅切镜像，不恢复旧库。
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
import shutil
import subprocess
import time

RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
COMPOSE = ['docker', 'compose', '-p', 'app-a-cloud', '-f', str(RELEASE / 'compose/app-a.cloud.yml')]
CONFIG_FILES = ['manifest.env', 'env/app-a.env', 'env/global_config.yml', 'compose/app-a.cloud.yml']


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(args, *, data=None, env=None, timeout=60, cwd=None, log=None):
    result = subprocess.run(args, input=data, capture_output=True, env=env, timeout=timeout, cwd=cwd)
    if log is not None:
        log.write_bytes(result.stdout + result.stderr)
        log.chmod(0o600)
    require(result.returncode == 0, f'{args[0]} failed: exit={result.returncode}; see saved log')
    return result.stdout


def inspect(name):
    return json.loads(run(['docker', 'inspect', name]))[0]


def atomic(path, data, mode=0o600):
    temporary = path.with_name(path.name + '.pending')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, value):
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode())


def now():
    return datetime.now(timezone.utc).isoformat()


def environment(image):
    return dict(os.environ, APP_A_IMAGE=image,
                APP_A_ENV_FILE=str(RELEASE / 'env/app-a.env'),
                APP_A_CONFIG_FILE=str(RELEASE / 'env/global_config.yml'))


def load(root):
    require(re.fullmatch(r'/home/ubuntu/settlement-release-\d{8}T\d{6}Z', str(root)), 'unexpected release path')
    manifest = json.loads((root / 'release.json').read_text())
    require(root.name == manifest['release_id'], 'release identity mismatch')
    require(sha(Path(__file__).read_bytes()) == manifest['release_script_sha256'], 'release script changed')
    require(sha((root / 'support.py').read_bytes()) == manifest['support_sha256'], 'support script changed')
    spec = importlib.util.spec_from_file_location('settlement_release_support', root / 'support.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.IMAGE = manifest['image']
    helper.environment = lambda image=manifest['image']: environment(image)
    return manifest, helper


DATABASE_REPORT = r'''
import hashlib,json,os,sqlite3,urllib.request
from pathlib import Path
db=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
queries={
 'accounts':'SELECT id,user_id,auto_confirm,pause_duration,cookie_refresh_enabled,cookie_refresh_interval_minutes,proxy_enabled,proxy_server,proxy_username,proxy_password_encrypted FROM cookies ORDER BY id',
 'listeners':'SELECT cookie_id,enabled FROM cookie_status ORDER BY cookie_id',
 'ai_settings':'SELECT * FROM ai_reply_settings ORDER BY cookie_id',
 'default_replies':'SELECT * FROM default_replies ORDER BY cookie_id',
 'system_settings':'SELECT key,value FROM system_settings ORDER BY key',
 'model_profiles':'SELECT * FROM ai_provider_profiles ORDER BY id'
}
policies={k:hashlib.sha256(json.dumps(db.execute(q).fetchall(),ensure_ascii=False,default=str).encode()).hexdigest() for k,q in queries.items()}
tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%' ORDER BY name")]
out={'policies':policies,'accounts':db.execute('SELECT COUNT(*) FROM cookies').fetchone()[0],
 'schema':db.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0],
 'settlement_counts':{t:db.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in tables},
 'refresh_states':dict(db.execute('SELECT state,COUNT(*) FROM account_session_refresh_status GROUP BY state').fetchall())}
db.close()
out['health']=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=12))
print(json.dumps(out))
'''


def database_report():
    return json.loads(run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=DATABASE_REPORT.encode()))


def inventory(helper, image=None):
    command = (['docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.5', '--memory', '384m',
                '--entrypoint', 'python3', image, '-'] if image else
               ['docker', 'exec', '-i', CONTAINER, 'python3', '-'])
    return json.loads(run(command, data=helper.INVENTORY.encode()))


def check_before(manifest, helper):
    baseline = manifest['baseline']
    current = inspect(CONTAINER)
    require(current['Id'] == baseline['container_id'] and current['Image'] == baseline['image_id'], 'production image changed')
    require(current['State']['Health']['Status'] == 'healthy', 'production is not healthy')
    require(helper.files_fingerprint() == baseline['release_files'], 'production deployment files changed')
    require(inventory(helper) == baseline['files'], 'production runtime files changed')
    return current


def isolated_check(root, image, mode, *, compatibility=None):
    command = ['docker', 'run', '--rm', '--network', 'none', '--cpus', '0.75', '--memory', '768m', '--pids-limit', '128',
               '--mount', f'type=bind,source={root}/qa,target=/qa,readonly',
               '-e', 'PYTHONPATH=/app', '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LOGURU_LEVEL=ERROR']
    if compatibility:
        command += ['--mount', f'type=bind,source={compatibility},target=/compat']
    command += ['--entrypoint', 'python3', image, '/qa/settlement_release_check.py', mode]
    output = run(command, timeout=120, log=root / (mode + '.log'))
    return json.loads(output.decode().strip().splitlines()[-1])


def startup(root, image):
    name = root.name + '-startup'
    route_count = int(json.loads((root / 'release.json').read_text()).get('settlement_routes', 16))
    require(route_count in (16, 17), 'unexpected settlement route count')
    run(['docker', 'run', '-d', '--name', name, '--network', 'none', '--cpus', '0.75', '--memory', '768m',
         '--pids-limit', '128', '-e', 'DB_PATH=/tmp/settlement-startup.db', '-e', 'SQL_LOG_ENABLED=false',
         '-e', 'LOGURU_LEVEL=ERROR', '-e', 'PYTHONDONTWRITEBYTECODE=1', image])
    try:
        current = inspect(name)
        require(not current['Mounts'] and current['HostConfig']['NetworkMode'] == 'none', 'startup isolation failed')
        code = "import json,urllib.request;p=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2));assert p['status']=='ready' and p['migration_version']=='2026091501';s=json.load(urllib.request.urlopen('http://127.0.0.1:8080/openapi.json',timeout=3));n=sum(1 for path,methods in s['paths'].items() if path.startswith('/api/settlements') for m in methods if m in ('get','post','put'));assert n==" + str(route_count) + ";print(json.dumps({'ready':p,'settlement_routes':n}))"
        for _ in range(40):
            result = subprocess.run(['docker', 'exec', name, 'python3', '-c', code], capture_output=True, timeout=5)
            if result.returncode == 0:
                return {'status': 'PASS', 'ready': True, 'settlement_routes': route_count, 'network': 'none', 'production_mounts': False}
            require(inspect(name)['State']['Running'], 'candidate startup stopped')
            time.sleep(1)
        raise RuntimeError('candidate did not become ready')
    finally:
        run(['docker', 'logs', name], log=root / 'startup.log')
        run(['docker', 'rm', '-f', '-v', name])


def build(root):
    manifest, helper = load(root)
    require(not (root / 'BUILD.json').exists(), 'build already recorded')
    check_before(manifest, helper)
    base = inspect(manifest['baseline']['image_id'])
    require(inventory(helper, base['Id']) == manifest['baseline']['files'], 'base image differs from running files')
    actual_inputs = {p.relative_to(root / 'candidate').as_posix()
                     for p in (root / 'candidate').rglob('*') if p.is_file()}
    require(actual_inputs == set(manifest['task_files']), 'undeclared candidate input files')
    require(not any(p.is_symlink() for p in (root / 'candidate').rglob('*')), 'candidate contains symlinks')
    require((root / 'Dockerfile').read_text() == 'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n', 'Dockerfile scope changed')
    for name, expected in manifest['task_files'].items():
        require(sha((root / 'candidate' / name).read_bytes()) == expected, f'candidate input changed: {name}')
    require(sha((root / 'qa/settlement_release_check.py').read_bytes()) == manifest['qa_sha256'], 'QA source changed')
    pinned = manifest['image'] + '-base'
    run(['docker', 'tag', base['Id'], pinned])
    require(inspect(pinned)['Id'] == base['Id'], 'base pin failed')
    print(json.dumps({'phase': 'building', 'image': manifest['image']}), flush=True)
    run(['docker', 'build', '--network', 'none', '--pull=false', '--build-arg', 'BASE_IMAGE=' + pinned,
         '-t', manifest['image'], '.'], cwd=root, timeout=180, log=root / 'docker-build.log')
    candidate = inspect(manifest['image'])
    require(candidate['Config'] == base['Config'], 'candidate changes image configuration')
    require(candidate['RootFS']['Layers'][:len(base['RootFS']['Layers'])] == base['RootFS']['Layers'], 'base ancestry changed')
    expected = {**manifest['baseline']['files'], **manifest['task_files']}
    actual = inventory(helper, candidate['Id'])
    require(actual == expected, 'built runtime does not match the reviewed file inventory')
    checks = isolated_check(root, candidate['Id'], 'candidate')
    startup_result = startup(root, candidate['Id'])
    compatibility = root / 'synthetic-compatibility'
    compatibility.mkdir(mode=0o700, exist_ok=False)
    candidate_compat = isolated_check(root, candidate['Id'], 'candidate-compat', compatibility=compatibility)
    previous_compat = isolated_check(root, base['Id'], 'previous-compat', compatibility=compatibility)
    check_before(manifest, helper)
    record = {'status': 'PASS', 'image': manifest['image'], 'image_id': candidate['Id'], 'candidate_inventory': actual,
              'checks': checks, 'startup': startup_result, 'candidate_compat': candidate_compat,
              'previous_compat': previous_compat, 'production_unchanged': True, 'recorded_utc': now()}
    save(root / 'BUILD.json', record)
    print(json.dumps({k: v for k, v in record.items() if k != 'candidate_inventory'}), flush=True)


MIGRATION_CHECK = r'''
import hashlib,json,sqlite3,os
os.environ['SQL_LOG_ENABLED']='false'
from services.settlement import migrate
db=sqlite3.connect('/migration/working.sqlite3')
db.execute('PRAGMA foreign_keys=ON')
names=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
base_schema=os.environ.get('SETTLEMENT_BASE_SCHEMA','2026091403')
assert base_schema in {'2026091403','2026091501'}
assert db.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0]==base_schema
def contents():
 out={}
 for name in names:
  quoted='"'+name.replace('"','""')+'"'
  h=hashlib.sha256();n=0
  for row in db.execute('SELECT * FROM '+quoted):
   h.update(json.dumps(row,ensure_ascii=False,default=str,separators=(',',':')).encode()+b'\n');n+=1
  out[name]={'rows':n,'hash':h.hexdigest()}
 return out
before=contents()
db.execute('BEGIN IMMEDIATE');migrate(db.cursor(),'/migration/working.sqlite3');db.commit()
assert contents()==before
db.execute('BEGIN IMMEDIATE');migrate(db.cursor(),'/migration/working.sqlite3');db.commit()
assert contents()==before
tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%'")]
assert len(tables)==6
new_tables=set(tables)-set(names)
assert len(new_tables)==(6 if base_schema=='2026091403' else 0)
assert all(db.execute('SELECT COUNT(*) FROM '+t).fetchone()[0]==0 for t in new_tables)
assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
db.close()
print(json.dumps({'status':'PASS','unchanged_old_tables':len(names),'new_empty_tables':len(new_tables),'existing_settlement_tables_preserved':len(tables)-len(new_tables),'idempotent':True,'foreign_key_errors':0}))
'''


def prepare(root):
    manifest, helper = load(root)
    require(not (root / 'PREPARED.json').exists(), 'prepare already recorded')
    built = json.loads((root / 'BUILD.json').read_text())
    require(built['status'] == 'PASS' and inspect(manifest['image'])['Id'] == built['image_id'], 'candidate drift')
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = check_before(manifest, helper)
        compose_hash = helper.check_compose(current, inspect(manifest['image']))
        before = database_report()
        base_schema = manifest['baseline']['ready']['migration_version']
        require(base_schema in {'2026091403', '2026091501'} and before['schema'] == base_schema, 'unexpected production migration state')
        require(len(before['settlement_counts']) == (6 if base_schema == '2026091501' else 0), 'unexpected settlement table inventory')
        rollback = RELEASE / '_rollback' / root.name
        rollback.mkdir(mode=0o700, exist_ok=False)
        for name in CONFIG_FILES:
            target = rollback / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((RELEASE / name).read_bytes())
            target.chmod(0o600)
        backup = '/app/backups/' + root.name + '.sqlite3'
        code = "import os,sqlite3,json\nfrom pathlib import Path\nd=Path("+repr(backup)+")\nassert not d.exists()\ns=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()\na=sqlite3.connect(s.as_uri()+'?mode=ro',uri=True,timeout=10)\nb=sqlite3.connect(d)\na.backup(b,pages=256,sleep=.01)\nassert b.execute('PRAGMA quick_check').fetchone()[0]=='ok'\nb.close();a.close();d.chmod(0o600)\nprint(json.dumps({'backup_integrity':'ok','bytes':d.stat().st_size}))"
        backup_info = json.loads(run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=code.encode(), timeout=90))
        private = root / 'private-migration'
        private.mkdir(mode=0o700)
        run(['docker', 'cp', CONTAINER + ':' + backup, str(private / 'working.sqlite3')], timeout=60)
        (private / 'working.sqlite3').chmod(0o600)
        output = run(['docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.75', '--memory', '512m',
                      '--mount', f'type=bind,source={private},target=/migration', '-e', 'PYTHONPATH=/app',
                      '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'SETTLEMENT_BASE_SCHEMA=' + base_schema,
                      '--entrypoint', 'python3', built['image_id'], '-'],
                     data=MIGRATION_CHECK.encode(), timeout=120, log=root / 'migration-check.log')
        migration = json.loads(output.decode().strip().splitlines()[-1])
        after = database_report()
        require(after['policies'] == before['policies'] and after['accounts'] == before['accounts'], 'settings changed during prepare')
        check_before(manifest, helper)
        record = {'status': 'PASS', 'recorded_utc': now(), 'before': after, 'runtime': helper.runtime_signature(current),
                  'other_services': helper.other_services(), 'files': helper.files_fingerprint(), 'compose_hash': compose_hash,
                  'database_backup': backup, 'backup_info': backup_info, 'migration_copy': migration,
                  'rollback_dir': str(rollback), 'manifest_mode': (RELEASE / 'manifest.env').stat().st_mode & 0o777,
                  'image_id': built['image_id'], 'release_sha256': sha((root / 'release.json').read_bytes())}
        save(root / 'PREPARED.json', record)
        for name in ('settlement_release.py', 'support.py', 'release.json', 'BUILD.json', 'PREPARED.json'):
            shutil.copy2(root / name, rollback / name)
            (rollback / name).chmod(0o600)
        # 保存的快捷入口不预填后续回退授权。
        (rollback / 'rollback.sh').write_text('#!/bin/sh\nset -eu\nexec python3 '+str(root/'settlement_release.py')+' rollback --root '+str(root)+' "$@"\n')
        (rollback / 'rollback.sh').chmod(0o700)
    print(json.dumps({'status': 'PREPARED', 'migration': migration, 'backup': backup_info, 'rollback_dir': str(rollback)}), flush=True)


def apply(root):
    manifest, helper = load(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    require(prepared['release_sha256'] == sha((root / 'release.json').read_bytes()), 'release metadata changed')
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = check_before(manifest, helper)
        require(inspect(manifest['image'])['Id'] == prepared['image_id'], 'candidate tag drift')
        require(helper.check_compose(current, inspect(manifest['image'])) == prepared['compose_hash'], 'compose drift')
        require(helper.runtime_signature(current) == prepared['runtime'], 'runtime configuration changed')
        report = database_report()
        require(report['policies'] == prepared['before']['policies'], 'account settings changed')
        require(helper.other_services() == prepared['other_services'], 'other services changed')
        raw = (RELEASE / 'manifest.env').read_bytes()
        require(re.findall(r'^APP_A_IMAGE=(.*)$', raw.decode(), re.M) == [manifest['baseline']['image']], 'manifest image drift')
        updated = re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + manifest['image'], raw.decode(), flags=re.M).encode()
        marker = RELEASE / '_rollback' / (root.name + '.attempted')
        with marker.open('xb') as handle:
            os.chmod(marker, 0o600)
            handle.write((str(root) + '\n').encode()); handle.flush(); os.fsync(handle.fileno())
        save(root / 'ATTEMPT.json', {'at': now(), 'old_container': current['Id'], 'image': manifest['image'], 'reload_commands': 1})
        atomic(RELEASE / 'manifest.env', updated, prepared['manifest_mode'])
        print(json.dumps({'phase': 'activating', 'image': manifest['image'], 'reload_commands': 1}), flush=True)
        result = subprocess.run(COMPOSE + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150', 'app-a'],
                                env=environment(manifest['image']), capture_output=True, timeout=180)
        atomic(root / 'compose.log', result.stdout + result.stderr)
        save(root / 'RELOAD.json', {'exit_code': result.returncode, 'reload_commands': 1, 'finished_utc': now()})
        require(result.returncode == 0, 'app reload failed; inspect before taking another action')
        verify(root)


def verify(root):
    manifest, helper = load(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    built = json.loads((root / 'BUILD.json').read_text())
    current = inspect(CONTAINER)
    report = database_report()
    checks = {
        'candidate_image': current['Image'] == built['image_id'],
        'healthy': current['State']['Health']['Status'] == 'healthy' and report['health']['status'] == 'ready',
        'new_application_instance': current['Id'] != manifest['baseline']['container_id'],
        'no_automatic_restart': current['RestartCount'] == 0 and not current['State']['OOMKilled'],
        'migration_1501': report['schema'] == '2026091501' and report['health']['migration_version'] == '2026091501',
        'six_settlement_tables': len(report['settlement_counts']) == 6,
        'account_settings_preserved': report['policies'] == prepared['before']['policies'],
        'accounts_preserved': report['accounts'] == prepared['before']['accounts'],
        'runtime_configuration_preserved': helper.runtime_signature(current) == prepared['runtime'],
        'other_services_preserved': helper.other_services() == prepared['other_services'],
        'runtime_matches_candidate': inventory(helper) == built['candidate_inventory'],
        'manifest_matches': re.findall(r'^APP_A_IMAGE=(.*)$', (RELEASE / 'manifest.env').read_text(), re.M) == [manifest['image']],
    }
    record = {'status': 'PASS' if all(checks.values()) else 'FAIL', 'checks': checks, 'recorded_utc': now(),
              'image': manifest['image'], 'image_id': current['Image'], 'started_at': current['State']['StartedAt'],
              'after': report, 'database_restored': False, 'rollback_dir': prepared['rollback_dir']}
    save(root / 'DEPLOYED.json', record)
    print(json.dumps(record), flush=True)
    require(all(checks.values()), 'post-deployment verification failed')


def rollback(root, authorized):
    require(authorized, 'rollback requires explicit operator authorization')
    manifest, helper = load(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = inspect(CONTAINER)
        require(current['Image'] in {prepared['image_id'], manifest['baseline']['image_id']}, 'newer deployment exists; refusing rollback')
        require(inspect(manifest['baseline']['image'])['Id'] == manifest['baseline']['image_id'], 'rollback image drift')
        require(helper.runtime_signature(current) == prepared['runtime'], 'runtime configuration changed; refusing rollback')
        require(all(helper.files_fingerprint()[n] == prepared['files'][n] for n in CONFIG_FILES if n != 'manifest.env'), 'configuration changed')
        raw = (RELEASE / 'manifest.env').read_bytes()
        image_values = re.findall(r'^APP_A_IMAGE=(.*)$', raw.decode(), re.M)
        require(image_values in ([manifest['image']], [manifest['baseline']['image']]), 'manifest drift')
        if image_values != [manifest['baseline']['image']]:
            atomic(RELEASE / 'manifest.env', re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + manifest['baseline']['image'], raw.decode(), flags=re.M).encode(), prepared['manifest_mode'])
        # compose 尚未替换旧容器时，只修复声明，避免额外重建健康旧应用。
        if (current['Image'] == manifest['baseline']['image_id']
                and current.get('State', {}).get('Running')
                and current.get('State', {}).get('Health', {}).get('Status') == 'healthy'):
            save(root / 'ROLLED_BACK.json', {'status': 'PASS', 'at': now(), 'manifest_only': True,
                                            'reload_commands': 0, 'database_restored': False})
            return
        run(COMPOSE + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150', 'app-a'],
            env=environment(manifest['baseline']['image']), timeout=180, log=root / 'rollback-compose.log')
        require(inspect(CONTAINER)['Image'] == manifest['baseline']['image_id'], 'rollback did not load previous image')
        save(root / 'ROLLED_BACK.json', {'status': 'PASS', 'at': now(), 'reload_commands': 1, 'database_restored': False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['build', 'prepare', 'apply', 'verify', 'rollback'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--authorize-rollback', action='store_true')
    args = parser.parse_args()
    if args.action == 'rollback':
        rollback(args.root, args.authorize_rollback)
    else:
        {'build': build, 'prepare': prepare, 'apply': apply, 'verify': verify}[args.action](args.root)


if __name__ == '__main__':
    main()
