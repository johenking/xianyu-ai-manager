#!/usr/bin/env python3
"""Activate the frozen chat candidate once, then enable one account separately.

No command retries or automatic image rollback. Only the independently approved
apply/rollback modes may recreate app-a; verify and preflight remain read-only.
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
import shutil
import subprocess

RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CANDIDATE_STAGE = Path('/home/ubuntu/chat-stability-20260915T030940Z')
IMAGE = 'xianyu-ai-manager:chat-stability-20260915T030940Z'
IMAGE_ID = 'sha256:a15474723824096741ee8d14458afed13d45b8ac699d57d6f9019253fa17c797'
BASE_IMAGE = 'xianyu-ai-manager:qr-login-atomic-20260915T015834Z-full'
BASE_ID = 'sha256:10501c239e5b16400e6cc7ed1eff803785bbf449892c18b6664b72356ea06452'
SUPPORT_SHA = '3309fd9351665f4ca995b59626225582505297d52d8e551d15ebd3b3c6709812'
RELEASE_SHA = '2965ae3a973fbd2c8b9a47d5446fc2b164926fc21f88c03549cc866d57c30128'
CONTAINER = 'app-a-cloud-app-a-1'
SETTING = 'chat_stability_rollout'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def support(root):
    source = root / 'support.py'
    require(sha(source.read_bytes()) == SUPPORT_SHA, 'release support changed')
    spec = importlib.util.spec_from_file_location('chat_activation_support', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Reuse only inventory, config comparison, atomic I/O and read-only helpers.
    module.IMAGE, module.IMAGE_ID = IMAGE, IMAGE_ID
    inherited_environment = module.environment

    def candidate_environment(image=IMAGE):
        return inherited_environment(image)

    module.environment = candidate_environment
    return module


def metadata(root):
    raw = (root / 'release.json').read_bytes()
    require(sha(raw) == RELEASE_SHA, 'frozen release metadata changed')
    manifest = json.loads(raw)
    build = json.loads((CANDIDATE_STAGE / 'BUILD.json').read_text())
    require(build.get('status') == 'PASS' and build.get('tests_run') == 86,
            'candidate regression receipt missing')
    require(build.get('image_id') == IMAGE_ID and build.get('image') == IMAGE,
            'candidate identity differs from tested image')
    require(build.get('startup_used_image_defaults') and build.get('startup_ready')
            and build.get('rollback_synthetic_read_write') == 'PASS',
            'startup or rollback compatibility gate missing')
    require(manifest['base_image_id'] == BASE_ID and manifest['image'] == IMAGE,
            'unexpected candidate baseline')
    return manifest


def desired_manifest(raw, previous, following):
    text = raw.decode()
    require(re.findall(r'^APP_A_IMAGE=(.*)$', text, re.M) == [previous],
            'deployment manifest image drift')
    return re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + following, text, flags=re.M).encode()


DB_REPORT = r'''
import hashlib,json,os,sqlite3
from pathlib import Path
p=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()
db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=5)
db.execute('BEGIN')
def hashed(value): return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
def reference(owner,account): return hashed([str(owner),str(account)])
rows=db.execute("SELECT c.id,c.user_id,c.remark,COALESCE(s.enabled,1),COALESCE(a.ai_enabled,0),COALESCE(r.state,''),u.is_active,u.username FROM cookies c LEFT JOIN cookie_status s ON s.cookie_id=c.id LEFT JOIN ai_reply_settings a ON a.cookie_id=c.id LEFT JOIN account_session_refresh_status r ON r.cookie_id=c.id JOIN users u ON u.id=c.user_id ORDER BY c.id").fetchall()
quality_accounts={v.strip() for v in os.environ.get('AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS','').split(',') if v.strip()}
quality_on=os.environ.get('AI_REPLY_CONVERSATION_QUALITY_MODE','').strip().lower()=='on'
accounts=[{'ref':reference(r[1],r[0]),'preferred':'法国' in str(r[2] or ''),'eligible':bool(r[3] and r[4] and r[5]=='success' and r[6] and str(r[7]).lower()=='admin' and quality_on and str(r[0]) in quality_accounts),'state':r[5]} for r in rows]
roll=db.execute('SELECT value FROM system_settings WHERE key=?',('chat_stability_rollout',)).fetchone()
fields=[r[1] for r in db.execute('PRAGMA table_info(cookies)')]
policy_fields=[n for n in fields if n in {'id','user_id','auto_confirm','pause_duration','cookie_refresh_enabled','cookie_refresh_interval_minutes','login_method','show_browser'} or n.startswith('proxy_') and not any(s in n for s in ('tested','validated','updated','checked','error','latency'))]
quoted=','.join('"'+n+'"' for n in policy_fields)
policies={'cookie_policy':hashed(db.execute('SELECT '+quoted+' FROM cookies ORDER BY id').fetchall()),'ai_settings':hashed(db.execute('SELECT * FROM ai_reply_settings ORDER BY cookie_id').fetchall()),'listener_switches':hashed(db.execute('SELECT * FROM cookie_status ORDER BY cookie_id').fetchall()),'other_settings':hashed(db.execute('SELECT * FROM system_settings WHERE key<>? ORDER BY key',('chat_stability_rollout',)).fetchall())}
maximum=db.execute('SELECT COALESCE(MAX(id),0) FROM ai_conversations').fetchone()[0]
print(json.dumps({'accounts':accounts,'rollout_value':roll[0] if roll else None,'policies':policies,'conversation_watermark':maximum}))
db.close()
'''


def db_report(s):
    return json.loads(s.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'],
                            data=DB_REPORT.encode()))


def select_canary(report):
    eligible = [item for item in report['accounts'] if item['eligible']]
    preferred = [item for item in eligible if item['preferred']]
    require(bool(eligible), 'no healthy enabled account qualifies for the agreed canary')
    require(len(preferred) <= 1, 'preferred canary is ambiguous')
    return (preferred or eligible)[0]


def require_initial_off(value):
    if value is None:
        return
    parsed = json.loads(value)
    require(isinstance(parsed, dict) and parsed.get('mode') == 'off'
            and parsed.get('accounts', []) == [], 'existing rollout must not be overwritten')


def baseline(root, s):
    manifest = metadata(root)
    live = s.inspect(CONTAINER)
    require(live['Image'] == BASE_ID and live['State']['Health']['Status'] == 'healthy',
            'live baseline changed or unhealthy')
    require(s.inspect(IMAGE)['Id'] == IMAGE_ID and s.inspect(BASE_IMAGE)['Id'] == BASE_ID,
            'image tag changed')
    inventory = s.live_inventory()
    require(all(inventory.get(k) == v for k, v in manifest['baseline']['files'].items()),
            'production source differs from frozen baseline')
    desired_manifest((RELEASE / 'manifest.env').read_bytes(), BASE_IMAGE, IMAGE)
    report = db_report(s)
    require_initial_off(report['rollout_value'])
    return live, inventory, report


def preflight(root, s):
    live, inventory, report = baseline(root, s)
    canary = select_canary(report)
    candidate = s.inspect(IMAGE)
    compose_hash = s.check_compose(live, candidate)
    record = {'recorded_utc': now(), 'status': 'PASS', 'image': live['Config']['Image'],
              'candidate': IMAGE, 'candidate_id': IMAGE_ID, 'production_reloads': 0,
              'runtime': s.runtime_signature(live), 'compose_hash': compose_hash,
              'canary': canary, 'account_count': len(report['accounts'])}
    s.save(root / 'PREFLIGHT.json', record)
    print(json.dumps(record), flush=True)


def prepare(root, s):
    require(not (root / 'PREPARED.json').exists(), 'prepare already completed')
    live, inventory, report = baseline(root, s)
    canary = select_canary(report)
    candidate, base = s.inspect(IMAGE), s.inspect(BASE_IMAGE)
    require(candidate['Config'] == base['Config'], 'candidate image config changed')
    layers = base['RootFS']['Layers']
    require(candidate['RootFS']['Layers'][:len(layers)] == layers, 'candidate ancestry mismatch')
    compose_hash = s.check_compose(live, candidate)
    candidate_inventory = json.loads(s.run([
        'docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.5', '--memory', '256m',
        '--entrypoint', 'python3', IMAGE, '-'], data=s.INVENTORY.encode()))
    manifest = metadata(root)
    expected = dict(inventory, **manifest['files'])
    require(candidate_inventory == expected, 'candidate contains unreviewed runtime changes')
    original_files = s.files_fingerprint()
    original_services = s.other_services()
    rollback = RELEASE / '_rollback' / root.name
    rollback.mkdir(mode=0o700, exist_ok=False)
    for relative in original_files:
        target = rollback / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        s.atomic(target, (RELEASE / relative).read_bytes())
    for name in ('activate.py', 'support.py', 'release.json'):
        shutil.copy2(root / name, rollback / name)
    backup = '/app/backups/' + root.name + '.sqlite3'
    backup_code = (
        "import os,sqlite3,json\nfrom pathlib import Path\n"
        "source=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()\n"
        f"target=Path({backup!r});assert not target.exists()\n"
        "a=sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=10)\n"
        "b=sqlite3.connect(str(target));a.backup(b,pages=256,sleep=0.01)\n"
        "assert b.execute('PRAGMA quick_check').fetchone()[0]=='ok'\n"
        "b.close();a.close();target.chmod(0o600);print(json.dumps({'integrity':'ok'}))\n"
    )
    backup_result = json.loads(s.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'],
                                    data=backup_code.encode(), timeout=90))
    current, current_inventory, current_report = baseline(root, s)
    require(current['Id'] == live['Id'] and current_inventory == inventory
            and current_report['policies'] == report['policies']
            and current_report['rollout_value'] == report['rollout_value'], 'prepare baseline drift')
    require(s.files_fingerprint() == original_files and s.other_services() == original_services,
            'configuration changed during prepare')
    record = {'status': 'PASS', 'recorded_utc': now(), 'script_sha': sha(Path(__file__).read_bytes()),
              'container_id': current['Id'], 'started_at': current['State']['StartedAt'],
              'runtime': s.runtime_signature(current), 'files': original_files,
              'compose_hash': compose_hash, 'live_inventory': inventory,
              'candidate_inventory': candidate_inventory, 'policies': report['policies'],
              'rollout_before': report['rollout_value'], 'canary': canary,
              'account_count': len(report['accounts']), 'other_services': original_services,
              'rollback_dir': str(rollback), 'database_backup': backup,
              'manifest_mode': (RELEASE / 'manifest.env').stat().st_mode & 0o777}
    s.save(root / 'PREPARED.json', record)
    s.save(rollback / 'PREPARED.json', record)
    for filename, mode in [('rollback.sh', 'rollback'), ('disable-canary.sh', 'disable')]:
        script = ('#!/bin/sh\nset -eu\nexec python3 ' + shlex.quote(str(rollback / 'activate.py'))
                  + ' ' + mode + ' --root ' + shlex.quote(str(rollback)) + ' "$@"\n')
        s.atomic(rollback / filename, script.encode(), 0o700)
    print(json.dumps({'status': 'PREPARED', 'candidate': IMAGE, 'canary': canary,
                      'backup': backup_result, 'runtime_file_count': len(manifest['files']),
                      'production_reloads': 0}), flush=True)


def prepared(root):
    record = json.loads((root / 'PREPARED.json').read_text())
    require(record['script_sha'] == sha(Path(__file__).read_bytes()), 'script changed after prepare')
    return record


def apply(root, s, authorized):
    require(authorized, 'this apply requires the user-approved single application reload')
    p = prepared(root)
    live, inventory, report = baseline(root, s)
    require(live['Id'] == p['container_id'] and live['State']['StartedAt'] == p['started_at'],
            'application changed since prepare')
    require(s.runtime_signature(live) == p['runtime'] and inventory == p['live_inventory'],
            'runtime drift')
    require(report['policies'] == p['policies'] and report['rollout_value'] == p['rollout_before'],
            'account policy drift')
    require(s.other_services() == p['other_services'] and s.files_fingerprint() == p['files'],
            'other services or configuration drift')
    require(s.check_compose(live, s.inspect(IMAGE)) == p['compose_hash'], 'compose drift')
    raw = (RELEASE / 'manifest.env').read_bytes()
    updated = desired_manifest(raw, BASE_IMAGE, IMAGE)
    require(sha(raw) == p['files']['manifest.env'], 'manifest changed before activation')
    marker = RELEASE / '_rollback/chat-stability-a15474723824.attempted'
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as output:
        output.write(str(root) + '\n'); output.flush(); os.fsync(output.fileno())
    directory = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    s.save(root / 'ATTEMPT.json', {'at': now(), 'candidate': IMAGE, 'reload_limit': 1})
    s.atomic(RELEASE / 'manifest.env', updated, p['manifest_mode'])
    print(json.dumps({'phase': 'activating', 'production_reload_limit': 1}), flush=True)
    command = s.COMPOSE + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never',
                           '--wait', '--wait-timeout', '150', 'app-a']
    try:
        result = subprocess.run(command, env=s.environment(), capture_output=True, timeout=180)
    except subprocess.TimeoutExpired as exc:
        s.atomic(root / 'compose.log', (exc.stdout or b'') + (exc.stderr or b''))
        s.save(root / 'RELOAD.json', {'status': 'unknown', 'reload_commands': 1, 'at': now()})
        raise RuntimeError('compose timed out; inspect only, no retry') from None
    s.atomic(root / 'compose.log', result.stdout + result.stderr)
    s.save(root / 'RELOAD.json', {'exit_code': result.returncode, 'reload_commands': 1, 'at': now()})
    require(result.returncode == 0, 'reload command failed; inspect only, no automatic rollback')
    verify(root, s)


def verify(root, s):
    p = prepared(root)
    live = s.inspect(CONTAINER)
    snap = s.helper().snapshot()
    report = db_report(s)
    checks = {
        'candidate_active': live['Image'] == IMAGE_ID,
        'new_application_instance': live['Id'] != p['container_id'],
        'healthy_ready': snap['health'] == 'healthy' and snap['status'] == 'ready',
        'no_automatic_restart': live['RestartCount'] == 0 and not live['State']['OOMKilled'],
        'runtime_configuration_preserved': s.runtime_signature(live) == p['runtime'],
        'runtime_files_match_candidate': s.live_inventory() == p['candidate_inventory'],
        'account_policies_preserved': report['policies'] == p['policies'],
        'account_count_preserved': len(report['accounts']) == p['account_count'],
        'migration_preserved': snap['migration_version'] == '2026091403',
        'other_services_preserved': s.other_services() == p['other_services'],
        'manifest_matches': re.findall(r'^APP_A_IMAGE=(.*)$', (RELEASE/'manifest.env').read_text(), re.M) == [IMAGE],
    }
    result = {'status': 'PASS' if all(checks.values()) else 'FAIL', 'recorded_utc': now(),
              'checks': checks, 'image': IMAGE, 'image_id': live['Image'], 'container_id': live['Id'],
              'started_at': live['State']['StartedAt'], 'account_states': snap['refresh_state_counts'],
              'rollout_present': report['rollout_value'] is not None}
    s.save(root / 'ACTIVATED.json', result)
    print(json.dumps(result), flush=True)
    require(all(checks.values()), 'post-deployment check failed; no second reload attempted')
    return report


def rollout_code(mode, p):
    # Private account IDs stay inside the container; only the selected hash is exchanged.
    return r'''
import hashlib,json,os,sqlite3,time
from pathlib import Path
mode=MODE
prepared=PREPARED
path=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()
db=sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=10)
db.execute('BEGIN IMMEDIATE')
def reference(owner,account): return hashlib.sha256(json.dumps([str(owner),str(account)],sort_keys=True).encode()).hexdigest()
rows=db.execute("SELECT c.id,c.user_id,COALESCE(s.enabled,1),COALESCE(a.ai_enabled,0),COALESCE(r.state,''),u.is_active,u.username FROM cookies c LEFT JOIN cookie_status s ON s.cookie_id=c.id LEFT JOIN ai_reply_settings a ON a.cookie_id=c.id LEFT JOIN account_session_refresh_status r ON r.cookie_id=c.id JOIN users u ON u.id=c.user_id ORDER BY c.id").fetchall()
target=[r for r in rows if reference(r[1],r[0])==prepared['canary']['ref']]
assert len(target)==1,'canary identity changed'
t=target[0]
desired=json.dumps({'mode':'on','accounts':[{'user_id':t[1],'account_id':t[0]}],'rate_per_second':1,'burst':1,'max_pending':64,'max_wait_seconds':30},sort_keys=True,separators=(',',':'))
old=db.execute("SELECT value FROM system_settings WHERE key='chat_stability_rollout'").fetchone()
old=old[0] if old else None
if mode=='enable':
    assert t[2] and t[3] and t[4]=='success' and t[5] and str(t[6]).lower()=='admin','canary is no longer eligible'
    assert old==prepared['rollout_before'],'rollout setting drift'
    db.execute("INSERT INTO system_settings(key,value) VALUES('chat_stability_rollout',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(desired,))
else:
    assert old==desired or old==prepared['rollout_before'],'rollout changed outside this task'
    if prepared['rollout_before'] is None:
        db.execute("DELETE FROM system_settings WHERE key='chat_stability_rollout'")
    else:
        db.execute("UPDATE system_settings SET value=? WHERE key='chat_stability_rollout'",(prepared['rollout_before'],))
class ReadOnlyAdapter:
    def get_system_setting(self,key):
        row=db.execute('SELECT value FROM system_settings WHERE key=?',(key,)).fetchone()
        return row[0] if row else None
if mode=='enable':
    from services.chat_send_scheduler import chat_stability_policy
    enabled=[r for r in rows if chat_stability_policy(r[0],r[1],ReadOnlyAdapter()) is not None]
else:
    current=ReadOnlyAdapter().get_system_setting('chat_stability_rollout')
    assert current==prepared['rollout_before'],'restore mismatch'
    enabled=[]
assert len(enabled)==(1 if mode=='enable' else 0),'rollout scope mismatch'
if enabled: assert enabled[0][:2]==t[:2]
watermark=db.execute('SELECT COALESCE(MAX(id),0) FROM ai_conversations').fetchone()[0]
db.commit();db.close()
print(json.dumps({'status':'PASS','mode':mode,'enabled_accounts':len(enabled),'account_count':len(rows),'target_ref':prepared['canary']['ref'],'conversation_watermark':watermark,'recorded_epoch':time.time()}))
'''.replace('MODE', repr(mode)).replace('PREPARED', repr({
        'canary': p['canary'], 'rollout_before': p['rollout_before']}))


def enable(root, s):
    require(not (root / 'CANARY.json').exists(), 'canary enable already completed')
    p = prepared(root)
    report = verify(root, s)
    require(any(a['ref'] == p['canary']['ref'] and a['eligible'] for a in report['accounts']),
            'chosen canary is no longer eligible')
    result = json.loads(s.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'],
                             data=rollout_code('enable', p).encode()))
    s.save(root / 'CANARY.json', result)
    s.save(Path(p['rollback_dir']) / 'CANARY.json', result)
    require(db_report(s)['policies'] == p['policies'], 'unrelated policy changed during canary enable')
    print(json.dumps(result), flush=True)


def disable(root, s):
    p = prepared(root)
    require(s.inspect(CONTAINER)['Image'] == IMAGE_ID, 'newer image active; refuse stale config rollback')
    result = json.loads(s.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'],
                             data=rollout_code('disable', p).encode()))
    s.save(root / 'DISABLED.json', result)
    print(json.dumps(result), flush=True)


def rollback(root, s, authorized):
    require(authorized, 'an additional image rollback reload needs separate authorization')
    p = prepared(root)
    current = s.inspect(CONTAINER)
    require(current['Image'] == IMAGE_ID, 'newer image active; refuse stale image rollback')
    require(s.runtime_signature(current) == p['runtime'], 'runtime configuration drift')
    require(s.inspect(BASE_IMAGE)['Id'] == BASE_ID, 'rollback image tag drift')
    fingerprint = s.files_fingerprint()
    require(all(fingerprint[k] == v for k, v in p['files'].items() if k != 'manifest.env'),
            'deployment config changed')
    raw = (RELEASE / 'manifest.env').read_bytes()
    s.atomic(RELEASE / 'manifest.env', desired_manifest(raw, IMAGE, BASE_IMAGE), p['manifest_mode'])
    s.run(s.COMPOSE + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait',
                      '--wait-timeout', '150', 'app-a'], env=s.environment(BASE_IMAGE), timeout=180)
    require(s.inspect(CONTAINER)['Image'] == BASE_ID, 'rollback did not activate prior image')
    # Old code ignores the new setting. Restore it only after the old container
    # is runnable; recovering a failed candidate must not require it to be healthy.
    restored = json.loads(s.run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'],
                               data=rollout_code('disable', p).encode()))
    s.save(root / 'ROLLED_BACK.json', {'status': 'PASS', 'setting': restored, 'database_restored': False})
    print(json.dumps({'rollback': 'PASS', 'database_restored': False}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['preflight', 'prepare', 'apply', 'verify', 'enable', 'disable', 'rollback'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--authorize-single-reload', action='store_true')
    parser.add_argument('--authorize-additional-reload', action='store_true')
    args = parser.parse_args()
    root = args.root.resolve()
    require(re.fullmatch(r'(/home/ubuntu|/opt/app-suite-cloud/releases/cutover-20260827/_rollback)/chat-stability-activate-\d{8}T\d{6}Z', str(root)), 'unexpected activation directory')
    s = support(root)
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.mode == 'apply':
            apply(root, s, args.authorize_single_reload)
        elif args.mode == 'rollback':
            rollback(root, s, args.authorize_additional_reload)
        else:
            {'preflight': preflight, 'prepare': prepare, 'verify': verify,
             'enable': enable, 'disable': disable}[args.mode](root, s)


if __name__ == '__main__':
    main()
