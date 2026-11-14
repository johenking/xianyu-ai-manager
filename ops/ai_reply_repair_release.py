#!/usr/bin/env python3
"""回复修复的独立候选、一次加载及单账号启用；每个阶段保留独立回执。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import time

RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
SETTING = 'ai_reply_repair_rollout'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(value, message):
    if not value:
        raise RuntimeError(message)


def pin_runtime(support, runtime, image_id):
    """Compose 实际加载内容寻址的镜像；标签只保留为人类检索入口。"""
    require(re.fullmatch(r'sha256:[0-9a-f]{64}', image_id), '镜像固定身份不合法')
    runtime.IMAGE = image_id
    runtime.environment = lambda image=image_id: support.environment(image)


def formal_gate(root, manifest, built):
    """上线前读取同候选的原始正式回放，不接受单独的人工 PASS 标记。"""
    try:
        receipt = json.loads((root / 'FORMAL_PASS.json').read_text())
        run_id = receipt['run_id']
        require(re.fullmatch(r'formal-\d{8}T\d{6}Z-[0-9a-f]{8}', run_id), '正式回放身份不合法')
        evidence = root / 'formal-live-evidence' / run_id
        sources = json.loads((evidence / 'source-hashes.json').read_text())
        host = json.loads((evidence / 'HOST_RESULT.json').read_text())
        report_path = evidence / 'formal-report.json'
        result = json.loads(report_path.read_text())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError('正式模型回放证据缺失或无效') from exc
    require(receipt.get('report_sha256') == sha(report_path.read_bytes()), '正式回放报告已变化')
    require(sources.get('release_manifest_sha256') == sha((root / 'release.json').read_bytes())
            and sources.get('build_sha256') == sha((root / 'BUILD.json').read_bytes()), '正式回放不是当前候选')
    require(receipt.get('image_id') == built['image_id'], '正式回放镜像不匹配')
    expected_core = {name: value for name, value in manifest['task_files'].items() if not name.startswith('static/')}
    require(sources.get('core') == expected_core, '正式回放源码不匹配')
    require(bool(sources.get('qa')) and all(manifest['qa_files'].get(k) == v for k, v in sources['qa'].items()),
            '正式回放验证代码不匹配')
    checks = result.get('formal_quota_checks')
    required = {'presence_no_amount_reask', 'purchase_not_unconditionally_approved',
                'equivalence_creates_amount_task', 'equivalence_has_purpose', 'credit_presence_is_stored',
                'credit_presence_does_not_resolve_issue', 'credit_reply_does_not_claim_reward_arrived',
                'diagnostic_screenshot_remains_possible', 'periodic_reply_has_no_followup_request'}
    require(isinstance(checks, dict) and required <= checks.keys() and all(v is True for v in checks.values()),
            '正式模型行为检查未通过')
    require(host.get('run_id') == run_id and host.get('status') == 'complete'
            and host.get('candidate_exit') == 0 and host.get('timed_out') is False
            and host.get('formal_passed') is True and int(host.get('actual_calls') or 0) > 0
            and result.get('runtime_passed') is True and result.get('formal_quota_passed') is True,
            '正式模型回放未完整通过')


RESTORE_ROLLOUT_SOURCE = r'''
import hashlib,json,os,sqlite3
from pathlib import Path
def hashed(value):return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()
backup=Path(BACKUP)
db=sqlite3.connect(Path(os.environ['DB_PATH']).as_uri()+'?mode=rw',uri=True,timeout=10)
with db:
 db.execute('BEGIN IMMEDIATE')
 row=db.execute("SELECT value FROM system_settings WHERE key='ai_reply_repair_rollout'").fetchone()
 current=row[0] if row else None
 if backup.exists():
  saved=json.loads(backup.read_text())
  assert set(saved)=={'old','desired'} and hashed(saved['old'])==BEFORE,'回退备份不匹配'
  assert current in (saved['old'],saved['desired']),'灰度配置已由其他操作修改'
  desired=saved['old']
 else:
  assert hashed(current)==BEFORE,'灰度备份缺失且当前值不是发布前状态'
  desired=current
 if desired is None:db.execute("DELETE FROM system_settings WHERE key='ai_reply_repair_rollout'")
 else:db.execute("UPDATE system_settings SET value=? WHERE key='ai_reply_repair_rollout'",(desired,))
 row=db.execute("SELECT value FROM system_settings WHERE key='ai_reply_repair_rollout'").fetchone()
 assert hashed(row[0] if row else None)==BEFORE,'灰度恢复回读失败'
db.close()
print('ROLLOUT_RESTORE_CHECKED')
'''


def restore_rollout(support, current, previous_id, root, prepared):
    """用旧镜像的独立 Python 进程修复配置，不要求故障应用容器还能运行。"""
    environment = dict(value.split('=', 1) for value in current['Config'].get('Env', []) if '=' in value)
    db_path = PurePosixPath(environment.get('DB_PATH', '/app/data/xianyu_data.db'))
    if not db_path.is_absolute():
        db_path = PurePosixPath(current['Config'].get('WorkingDir') or '/app') / db_path
    require('..' not in db_path.parts, '数据库路径不明确')
    backup = PurePosixPath('/app/data/backups') / (root.name + '-rollout.json')
    mounts = [m for m in current['Mounts'] if db_path.is_relative_to(m['Destination'])]
    require(bool(mounts), '数据库不在可核验的持久挂载内')
    mount = max(mounts, key=lambda m: len(m['Destination']))
    require(mount['RW'] and mount['Type'] in {'volume', 'bind'} and backup.is_relative_to(mount['Destination']),
            '数据库及回退配置挂载不匹配')
    source = mount['Name'] if mount['Type'] == 'volume' else mount['Source']
    require(not any(c in source + mount['Destination'] for c in ',\n'), '挂载路径包含不支持的分隔符')
    command = ['docker', 'run', '--rm', '-i', '--pull', 'never', '--network', 'none',
               '--read-only', '--no-healthcheck', '--cpus', '.25', '--memory', '128m', '--pids-limit', '32',
               '--mount', f'type={mount["Type"]},source={source},target={mount["Destination"]}',
               '-e', 'DB_PATH=' + str(db_path), '--entrypoint', 'python3', previous_id, '-']
    payload = ('BACKUP=' + repr(str(backup)) + '\nBEFORE=' + repr(prepared['report']['rollout_sha256'])
               + '\n' + RESTORE_ROLLOUT_SOURCE)
    support.run(command, data=payload.encode(), timeout=45)


def rehearse_rollout_restore(root, support, previous_id):
    """实际旧镜像只挂合成数据库，验证故障恢复命令的容器/SQLite接缝。"""
    directory = root / 'rollback-rehearsal'
    directory.mkdir(mode=0o700, exist_ok=False)
    (directory / 'backups').mkdir()
    database = directory / 'current.sqlite3'
    value = json.dumps({'mode': 'on', 'accounts': []})
    connection = sqlite3.connect(database)
    try:
        connection.execute('CREATE TABLE system_settings(key TEXT PRIMARY KEY,value TEXT)')
        connection.executemany('INSERT INTO system_settings VALUES(?,?)',
                               [('ai_reply_repair_rollout', value), ('unchanged', 'synthetic')])
        connection.commit()
        (directory / 'backups' / (root.name + '-rollout.json')).write_text(json.dumps({'old': None, 'desired': value}))
        current = {'State': {'Running': False}, 'Config': {'Env': ['DB_PATH=/app/data/current.sqlite3']},
                   'Mounts': [{'Type': 'bind', 'Source': str(directory), 'Destination': '/app/data', 'RW': True}]}
        restore_rollout(support, current, previous_id, root,
                        {'report': {'rollout_sha256': sha(json.dumps(None).encode())}})
        require(connection.execute('SELECT * FROM system_settings').fetchall() == [('unchanged', 'synthetic')],
                '独立回退配置恢复不符合预期')
    finally:
        connection.close()
    return {'status': 'PASS', 'production_mounts': False, 'network': 'none', 'candidate_running_required': False}


def load(root):
    require(re.fullmatch(r'/home/ubuntu/ai-reply-repair-\d{8}T\d{6}Z', str(root)), '发布目录不匹配')
    manifest = json.loads((root / 'release.json').read_text())
    require(root.name == manifest['release_id'], '发布身份不匹配')
    require(sha(Path(__file__).read_bytes()) == manifest['release_script_sha256'], '发布脚本已变化')
    helpers = []
    for name in ['support', 'runtime_support']:
        require(sha((root / (name + '.py')).read_bytes()) == manifest[name + '_sha256'], '冻结辅助脚本已变化')
        spec = importlib.util.spec_from_file_location('repair_' + name, root / (name + '.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        helpers.append(module)
    support, runtime = helpers
    runtime.IMAGE = manifest['image']
    runtime.environment = lambda image=manifest['image']: support.environment(image)
    return manifest, support, runtime


def inventory(support, runtime, image=None):
    args = ['docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '.75', '--memory', '384m',
            '--entrypoint', 'python3', image, '-'] if image else ['docker', 'exec', '-i', CONTAINER, 'python3', '-']
    return json.loads(support.run(args, data=runtime.INVENTORY.encode()))


def before(manifest, support, runtime):
    baseline = manifest['baseline']
    current = support.inspect(CONTAINER)
    require(current['Id'] == baseline['runtime']['container_id'] and current['Image'] == baseline['runtime']['image_id'], '生产实例已变化')
    require(current['State']['Health']['Status'] == 'healthy', '生产实例不健康')
    require(runtime.files_fingerprint() == manifest['inventory']['release_files'], '部署配置已变化')
    require(inventory(support, runtime) == manifest['inventory']['files'], '生产文件已变化')
    return current


DB_REPORT = r'''
import hashlib,json,os,sqlite3,time,urllib.request
from pathlib import Path
db=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
def hashed(value): return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()
queries={
 'accounts':'SELECT id,user_id,auto_confirm,pause_duration,cookie_refresh_enabled,cookie_refresh_interval_minutes,proxy_enabled,proxy_server,proxy_username,proxy_password_encrypted FROM cookies ORDER BY id',
 'listeners':'SELECT cookie_id,enabled FROM cookie_status ORDER BY cookie_id',
 'ai_settings':'SELECT * FROM ai_reply_settings ORDER BY cookie_id',
 'default_replies':'SELECT * FROM default_replies ORDER BY cookie_id',
 'system_settings':"SELECT key,value FROM system_settings WHERE key<>'ai_reply_repair_rollout' ORDER BY key",
 'model_profiles':'SELECT * FROM ai_provider_profiles ORDER BY id'}
quality={v.strip() for v in os.environ.get('AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS','').split(',') if v.strip()}
quality_on=os.environ.get('AI_REPLY_CONVERSATION_QUALITY_MODE','').lower()=='on'
rows=db.execute("SELECT c.id,c.user_id,c.remark,COALESCE(s.enabled,1),COALESCE(a.ai_enabled,0),COALESCE(r.state,''),u.is_active,COALESCE(d.enabled,0) FROM cookies c LEFT JOIN cookie_status s ON s.cookie_id=c.id LEFT JOIN ai_reply_settings a ON a.cookie_id=c.id LEFT JOIN account_session_refresh_status r ON r.cookie_id=c.id LEFT JOIN default_replies d ON d.cookie_id=c.id JOIN users u ON u.id=c.user_id ORDER BY c.id").fetchall()
roll=db.execute("SELECT value FROM system_settings WHERE key='ai_reply_repair_rollout'").fetchone();roll=roll[0] if roll else None
out={'policies':{k:hashed(db.execute(q).fetchall()) for k,q in queries.items()},
 'accounts':[{'ref':hashed([str(r[1]),str(r[0])]),'preferred':'法国' in str(r[2] or ''),'eligible':bool(r[3] and r[4] and r[5]=='success' and r[6] and not r[7] and quality_on and str(r[0]) in quality),'state':r[5]} for r in rows],
 'schema':db.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0],
 'rollout_sha256':hashed(roll),'rollout_off':roll is None or json.loads(roll)=={'mode':'off','accounts':[]},
 'account_states':dict(db.execute('SELECT state,COUNT(*) FROM account_session_refresh_status GROUP BY state')),
 'fixed_reply_enabled':db.execute('SELECT COUNT(*) FROM default_replies WHERE enabled=1').fetchone()[0],
 'ai_enabled':db.execute('SELECT COUNT(*) FROM ai_reply_settings WHERE ai_enabled=1').fetchone()[0],
 'settlement_tables':db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%'").fetchone()[0]}
if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_reply_jobs'").fetchone():
 out['jobs']=[{'state':r[0],'stage':r[1],'reason':r[2],'count':r[3]} for r in db.execute('SELECT state,stage,reason,COUNT(*) FROM ai_reply_jobs GROUP BY state,stage,reason')]
db.close();out['health']=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=10))
out['at']=time.time();print(json.dumps(out))
'''


def report(support):
    return json.loads(support.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=DB_REPORT.encode()))


def isolated(root, support, image, mode, extra=(), timeout=180):
    name = root.name + '-' + mode
    command = ['docker', 'run', '--rm', '--name', name, '--label', 'ai-reply-repair=' + root.name,
               '--network', 'none', '--cpus', '.75', '--memory', '768m', '--pids-limit', '128',
               '--mount', f'type=bind,source={root}/qa,target=/qa,readonly',
               '--mount', f'type=bind,source={root}/qa/tests,target=/app/tests,readonly',
               '-e', 'PYTHONPATH=/qa:/app', '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LOGURU_LEVEL=ERROR',
               *extra, '--entrypoint', 'python3', image, '/qa/check.py', mode]
    try:
        result = support.run(command, timeout=timeout, log=root / (mode + '.log'))
        return json.loads(result.decode().strip().splitlines()[-1])
    finally:
        check = subprocess.run(['docker', 'inspect', name], capture_output=True)
        if check.returncode == 0:
            current = json.loads(check.stdout)[0]
            require(current['Config'].get('Labels', {}).get('ai-reply-repair') == root.name, '隔离容器归属不符')
            support.run(['docker', 'rm', '-f', '-v', name])


def build(root):
    manifest, support, runtime = load(root)
    require(not (root / 'BUILD.json').exists(), '候选构建已经完成')
    before(manifest, support, runtime)
    base = support.inspect(manifest['baseline']['runtime']['image_id'])
    old_files = inventory(support, runtime, base['Id'])
    expected_live = manifest['inventory']['files']
    require({k: v for k, v in old_files.items() if not k.startswith('static/')} ==
            {k: v for k, v in expected_live.items() if not k.startswith('static/')}, '运行镜像后端与现场不符')
    # 当前持久前端镜像还包含不在运行容器中的 frontend 源码增量。
    # 专用回退镜像只叠加现场静态资源，以完整文件清单证明与当前运行态等值。
    rollback_static = {p.relative_to(root / 'rollback-static').as_posix(): sha(p.read_bytes())
                       for p in (root / 'rollback-static').rglob('*') if p.is_file()}
    require(rollback_static == manifest['rollback_static'], '回退静态快照已变化')
    require(not any(p.is_symlink() for p in (root / 'rollback-static').rglob('*')), '回退静态快照含符号链接')
    require((root / 'Dockerfile.rollback').read_text() == 'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY rollback-static/ /app/static/\n', '回退构建范围变化')
    actual_inputs = {p.relative_to(root / 'candidate').as_posix(): sha(p.read_bytes())
                     for p in (root / 'candidate').rglob('*') if p.is_file()}
    require(actual_inputs == manifest['task_files'], '候选文件未通过白名单核验')
    require(not any(p.is_symlink() for p in (root / 'candidate').rglob('*')), '候选含符号链接')
    for name, value in manifest['qa_files'].items():
        require(sha((root / 'qa' / name).read_bytes()) == value, '验收代码已变化')
    require((root / 'Dockerfile').read_text() == 'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n', '构建文件超出范围')
    pinned = manifest['image'] + '-base'
    support.run(['docker', 'tag', base['Id'], pinned])
    rollback_image = manifest['image'] + '-rollback'
    support.run(['docker', 'build', '--network', 'none', '--pull=false', '--build-arg', 'BASE_IMAGE=' + pinned,
                 '-f', 'Dockerfile.rollback', '-t', rollback_image, '.'], cwd=root, timeout=180, log=root / 'rollback-build.log')
    rollback_info = support.inspect(rollback_image)
    require(rollback_info['Config'] == base['Config'], '回退镜像运行配置变化')
    require(inventory(support, runtime, rollback_info['Id']) == expected_live, '专用回退镜像与现场不等值')
    print(json.dumps({'phase': 'build', 'image': manifest['image']}), flush=True)
    support.run(['docker', 'build', '--network', 'none', '--pull=false', '--build-arg', 'BASE_IMAGE=' + pinned,
                 '-t', manifest['image'], '.'], cwd=root, timeout=180, log=root / 'docker-build.log')
    image = support.inspect(manifest['image'])
    require(image['Config'] == base['Config'], '镜像运行配置变化')
    require(image['RootFS']['Layers'][:len(base['RootFS']['Layers'])] == base['RootFS']['Layers'], '镜像基底变化')
    actual = inventory(support, runtime, image['Id'])
    require(actual == {**expected_live, **manifest['task_files']}, '候选运行文件与已审查清单不一致')
    tests = isolated(root, support, image['Id'], 'candidate')
    compatibility = root / 'synthetic-compatibility'
    compatibility.mkdir(mode=0o700, exist_ok=False)
    mounted = ['--mount', f'type=bind,source={compatibility},target=/compat']
    compat_new = isolated(root, support, image['Id'], 'candidate-compat', mounted)
    compat_old = isolated(root, support, rollback_info['Id'], 'previous-compat', mounted)
    recovery = rehearse_rollout_restore(root, support, rollback_info['Id'])
    startup_name = root.name + '-startup'
    support.run(['docker', 'run', '-d', '--name', startup_name, '--network', 'none', '--cpus', '.75',
                 '--memory', '768m', '--pids-limit', '128', '-e', 'DB_PATH=/tmp/repair-startup.db',
                 '-e', 'SQL_LOG_ENABLED=false', '-e', 'LOGURU_LEVEL=ERROR', '-e', 'PYTHONDONTWRITEBYTECODE=1', image['Id']])
    ready = None
    try:
        require(not support.inspect(startup_name)['Mounts'], '启动验证意外挂载数据')
        for _ in range(40):
            code = "import json,urllib.request;r=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2));assert r['status']=='ready' and r['migration_version']=='2026091502';print(json.dumps(r))"
            result = subprocess.run(['docker', 'exec', startup_name, 'python3', '-c', code], capture_output=True, timeout=4)
            if result.returncode == 0:
                ready = json.loads(result.stdout)
                break
            require(support.inspect(startup_name)['State']['Running'], '候选启动中止')
            time.sleep(1)
        require(ready is not None, '候选未能按默认入口启动')
    finally:
        support.run(['docker', 'logs', startup_name], log=root / 'startup.log')
        support.run(['docker', 'rm', '-f', '-v', startup_name])
    before(manifest, support, runtime)
    record = {'status': 'PASS', 'image': manifest['image'], 'image_id': image['Id'], 'candidate_inventory': actual,
              'tests': tests, 'startup': ready, 'candidate_compat': compat_new, 'previous_compat': compat_old,
              'rollback_image': rollback_image, 'rollback_image_id': rollback_info['Id'],
              'rollback_recovery': recovery,
              'production_unchanged': True, 'at': support.now()}
    support.save(root / 'BUILD.json', record)
    print(json.dumps({k: v for k, v in record.items() if k != 'candidate_inventory'}), flush=True)


def prepare(root):
    manifest, support, runtime = load(root)
    require(not (root / 'PREPARED.json').exists(), '准备阶段已完成')
    built = json.loads((root / 'BUILD.json').read_text())
    require(built['status'] == 'PASS' and support.inspect(manifest['image'])['Id'] == built['image_id'], '候选已变化')
    pin_runtime(support, runtime, built['image_id'])
    current = before(manifest, support, runtime)
    composed = runtime.check_compose(current, support.inspect(manifest['image']))
    settings = report(support)
    require(settings['schema'] == '2026091501' and settings['rollout_off'], '迁移或灰度初始状态变化')
    eligible = [a for a in settings['accounts'] if a['eligible']]
    preferred = [a for a in eligible if a['preferred']]
    require(eligible and len(preferred) <= 1, '没有唯一可选的健康灰度账号')
    canary = (preferred or eligible)[0]['ref']
    rollback = RELEASE / '_rollback' / root.name
    rollback.mkdir(mode=0o700, exist_ok=False)
    for name in support.CONFIG_FILES:
        destination = rollback / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        support.atomic(destination, (RELEASE / name).read_bytes())
    backup = '/app/backups/' + root.name + '.sqlite3'
    code = "import sqlite3,os,json;from pathlib import Path\np=Path(" + repr(backup) + ");assert not p.exists();a=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=10);b=sqlite3.connect(p);a.backup(b,pages=256,sleep=.01);assert b.execute('PRAGMA quick_check').fetchone()[0]=='ok';b.close();a.close();p.chmod(0o600);print(json.dumps({'quick_check':'ok','bytes':p.stat().st_size}))"
    backup_info = json.loads(support.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=code.encode(), timeout=90))
    private = root / 'private-migration'
    private.mkdir(mode=0o700)
    support.run(['docker', 'cp', CONTAINER + ':' + backup, str(private / 'working.sqlite3')])
    (private / 'working.sqlite3').chmod(0o600)
    migration = isolated(root, support, built['image_id'], 'migration', ['--mount', f'type=bind,source={private},target=/migration'])
    before(manifest, support, runtime)
    after = report(support)
    require(after['policies'] == settings['policies'] and after['rollout_sha256'] == settings['rollout_sha256'], '准备期间设置已变化')
    record = {'status': 'PASS', 'at': support.now(), 'report': after, 'canary_ref': canary,
              'runtime': runtime.runtime_signature(current), 'other_services': runtime.other_services(),
              'release_files': runtime.files_fingerprint(), 'compose_hash': composed,
              'database_backup': backup, 'backup_info': backup_info, 'migration': migration,
              'rollback_dir': str(rollback), 'release_sha256': sha((root / 'release.json').read_bytes()),
              'manifest_mode': (RELEASE / 'manifest.env').stat().st_mode & 0o777}
    support.save(root / 'PREPARED.json', record)
    for name in ['release.py', 'support.py', 'runtime_support.py', 'release.json', 'BUILD.json', 'PREPARED.json']:
        support.atomic(rollback / name, (root / name).read_bytes())
    for name, mode in [('rollback.sh', 'rollback'), ('disable-canary.sh', 'disable')]:
        support.atomic(rollback / name, f'#!/bin/sh\nset -eu\nexec python3 {root}/release.py {mode} --root {root} "$@"\n'.encode(), 0o700)
    print(json.dumps({'status': 'PREPARED', 'migration': migration, 'backup': backup_info}), flush=True)


def verify(root):
    manifest, support, runtime = load(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    built = json.loads((root / 'BUILD.json').read_text())
    current, settings = support.inspect(CONTAINER), report(support)
    checks = {
        'image': current['Image'] == built['image_id'],
        'new_instance': current['Id'] != manifest['baseline']['runtime']['container_id'],
        'healthy_ready': current['State']['Health']['Status'] == 'healthy' and settings['health']['status'] == 'ready',
        'restart_zero': current['RestartCount'] == 0 and not current['State']['OOMKilled'],
        'schema_1502': settings['schema'] == '2026091502' and settings['health']['migration_version'] == '2026091502',
        'settlement_preserved': settings['settlement_tables'] == 6,
        'account_settings': settings['policies'] == prepared['report']['policies'],
        'account_count': len(settings['accounts']) == len(prepared['report']['accounts']),
        'runtime_settings': runtime.runtime_signature(current) == prepared['runtime'],
        'other_services': runtime.other_services() == prepared['other_services'],
        'runtime_files': inventory(support, runtime) == built['candidate_inventory'],
        'manifest': re.findall(r'^APP_A_IMAGE=(.*)$', (RELEASE / 'manifest.env').read_text(), re.M) == [built['image_id']],
    }
    result = {'status': 'PASS' if all(checks.values()) else 'FAIL', 'checks': checks, 'at': support.now(),
              'image': manifest['image'], 'image_id': current['Image'], 'started_at': current['State']['StartedAt'],
              'report': settings, 'database_restored': False}
    support.save(root / 'DEPLOYED.json', result)
    require(all(checks.values()), '上线后验收未全部通过，禁止重复加载')
    print(json.dumps(result), flush=True)
    return result


def apply(root):
    manifest, support, runtime = load(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    require(prepared['release_sha256'] == sha((root / 'release.json').read_bytes()), '发布清单已变化')
    built = json.loads((root / 'BUILD.json').read_text())
    require(built.get('status') == 'PASS' and built.get('image') == manifest['image'], '候选构建未通过')
    require(support.inspect(manifest['image'])['Id'] == built['image_id'], '已测试镜像标签已变化')
    require(inventory(support, runtime, built['image_id']) == built['candidate_inventory'], '已测试镜像内容不匹配')
    formal_gate(root, manifest, built)
    pin_runtime(support, runtime, built['image_id'])
    current = before(manifest, support, runtime)
    require(runtime.runtime_signature(current) == prepared['runtime'], '运行配置已变化')
    require(runtime.other_services() == prepared['other_services'], '其他服务已变化')
    require(runtime.check_compose(current, support.inspect(built['image_id'])) == prepared['compose_hash'], '部署解析已变化')
    settings = report(support)
    require(settings['policies'] == prepared['report']['policies'] and settings['rollout_sha256'] == prepared['report']['rollout_sha256'], '账号设置已变化')
    raw = (RELEASE / 'manifest.env').read_text()
    require(re.findall(r'^APP_A_IMAGE=(.*)$', raw, re.M) == [manifest['baseline']['runtime']['persistent_image']], '持久镜像已变化')
    marker = RELEASE / '_rollback' / (root.name + '.attempted')
    with marker.open('xb') as handle:
        handle.write((str(root) + '\n').encode());handle.flush();os.fsync(handle.fileno())
    support.save(root / 'ATTEMPT.json', {'at': support.now(), 'reload_commands': 1})
    support.atomic(RELEASE / 'manifest.env', re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + built['image_id'], raw, flags=re.M).encode(), prepared['manifest_mode'])
    print(json.dumps({'phase': 'activating', 'reload_commands': 1}), flush=True)
    try:
        output = subprocess.run(support.COMPOSE + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150', 'app-a'],
                                env=support.environment(built['image_id']), capture_output=True, timeout=180)
    except subprocess.TimeoutExpired as exc:
        support.atomic(root / 'compose.log', (exc.stdout or b'') + (exc.stderr or b''))
        support.save(root / 'RELOAD.json', {'status': 'unknown', 'reload_commands': 1})
        raise RuntimeError('加载结果未知，只能核对，不自动重试') from None
    support.atomic(root / 'compose.log', output.stdout + output.stderr)
    support.save(root / 'RELOAD.json', {'exit_code': output.returncode, 'reload_commands': 1})
    require(output.returncode == 0, '加载命令失败，只能核对，不自动重试')
    verify(root)


def rollout(root, enable):
    manifest, support, runtime = load(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    if enable:
        require(not (root / 'CANARY.json').exists(), '单账号灰度已经启用')
        verify(root)
    require(support.inspect(CONTAINER)['Image'] == json.loads((root / 'BUILD.json').read_text())['image_id'], '已有更新版本，拒绝旧配置操作')
    code = r'''
import hashlib,json,sqlite3,threading,time,os
from pathlib import Path
from types import SimpleNamespace
from services.ai_reply_policy import repair_enabled
db=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=rw',uri=True,timeout=10);db.execute('BEGIN IMMEDIATE')
def hashed(value):return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()
rows=db.execute("SELECT c.id,c.user_id,COALESCE(s.enabled,1),COALESCE(a.ai_enabled,0),COALESCE(r.state,''),u.is_active,COALESCE(d.enabled,0) FROM cookies c LEFT JOIN cookie_status s ON s.cookie_id=c.id LEFT JOIN ai_reply_settings a ON a.cookie_id=c.id LEFT JOIN account_session_refresh_status r ON r.cookie_id=c.id LEFT JOIN default_replies d ON d.cookie_id=c.id JOIN users u ON u.id=c.user_id").fetchall()
targets=[r for r in rows if hashed([str(r[1]),str(r[0])])==TARGET];assert len(targets)==1,'灰度账号身份变化';target=targets[0]
old=db.execute("SELECT value FROM system_settings WHERE key='ai_reply_repair_rollout'").fetchone();old=old[0] if old else None
desired=json.dumps({'mode':'on','accounts':[{'user_id':target[1],'account_id':target[0]}]},separators=(',',':'),sort_keys=True)
backup=Path(BACKUP)
if ENABLE:
 assert hashed(old)==BEFORE and target[2] and target[3] and target[4]=='success' and target[5] and not target[6],'灰度前置条件变化'
 assert not backup.exists();backup.write_text(json.dumps({'old':old,'desired':desired}));backup.chmod(0o600)
 db.execute("INSERT INTO system_settings(key,value) VALUES('ai_reply_repair_rollout',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(desired,))
else:
 saved=json.loads(backup.read_text());assert old in (saved['old'],saved['desired']),'灰度配置已被其他操作修改'
 if saved['old'] is None:db.execute("DELETE FROM system_settings WHERE key='ai_reply_repair_rollout'")
 else:db.execute("UPDATE system_settings SET value=? WHERE key='ai_reply_repair_rollout'",(saved['old'],))
adapter=SimpleNamespace(conn=db,lock=threading.RLock());count=sum(repair_enabled(r[0],adapter) for r in rows)
assert count==(1 if ENABLE else 0),'灰度作用域不匹配'
db.commit();db.close();print(json.dumps({'status':'PASS','enabled_accounts':count,'account_count':len(rows),'at':time.time()}))
'''
    payload = ('TARGET=' + repr(prepared['canary_ref']) + '\nBEFORE=' + repr(prepared['report']['rollout_sha256'])
               + '\nBACKUP=' + repr('/app/data/backups/' + root.name + '-rollout.json') + '\nENABLE=' + repr(enable) + '\n' + code)
    result = json.loads(support.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=payload.encode()))
    require(report(support)['policies'] == prepared['report']['policies'], '无关设置发生变化')
    support.save(root / ('CANARY.json' if enable else 'DISABLED.json'), result)
    print(json.dumps(result), flush=True)


def rollback(root, authorized):
    require(authorized, '回退需要明确授权')
    manifest, support, runtime = load(root)
    prepared = json.loads((root / 'PREPARED.json').read_text())
    current = support.inspect(CONTAINER)
    candidate = json.loads((root / 'BUILD.json').read_text())['image_id']
    built = json.loads((root / 'BUILD.json').read_text())
    previous_image, previous_id = built['rollback_image'], built['rollback_image_id']
    require(current['Image'] in {candidate, previous_id}, '已有其他版本，不能回退')
    require(support.inspect(previous_image)['Id'] == previous_id, '回退镜像已变化')
    require(runtime.runtime_signature(current) == prepared['runtime'], '运行配置变化，不能回退')
    require(all(runtime.files_fingerprint()[k] == v for k, v in prepared['release_files'].items() if k != 'manifest.env'), '部署配置已变化')
    raw = (RELEASE / 'manifest.env').read_text()
    require(re.findall(r'^APP_A_IMAGE=(.*)$', raw, re.M) in
            ([manifest['image']], [candidate], [previous_image], [previous_id]), '持久镜像已变化')
    restore_rollout(support, current, previous_id, root, prepared)
    support.atomic(RELEASE / 'manifest.env', re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + previous_id, raw, flags=re.M).encode(), prepared['manifest_mode'])
    if current['Image'] != previous_id:
        support.run(support.COMPOSE + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150', 'app-a'],
                    env=support.environment(previous_id), timeout=180, log=root / 'rollback.log')
    require(support.inspect(CONTAINER)['Image'] == previous_id, '旧镜像未恢复')
    support.save(root / 'ROLLED_BACK.json', {'status': 'PASS', 'database_restored': False, 'frontend_preserved': True})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['build', 'prepare', 'apply', 'verify', 'enable', 'disable', 'rollback'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--authorize-rollback', action='store_true')
    args = parser.parse_args()
    root = args.root.resolve()
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.mode in {'enable', 'disable'}:
            rollout(root, args.mode == 'enable')
        elif args.mode == 'rollback':
            rollback(root, args.authorize_rollback)
        else:
            {'build': build, 'prepare': prepare, 'apply': apply, 'verify': verify}[args.mode](root)
