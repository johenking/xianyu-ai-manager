#!/usr/bin/env python3
"""Stage the QR fix and atomically publish its UI without restarting APP_A.

The backend candidate is deliberately NOT activated by this tool. The running
single-worker application has no supported in-process Python reload mechanism.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import urllib.request

CONTAINER = 'app-a-cloud-app-a-1'
RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
BASE_IMAGE = 'xianyu-ai-manager:browser-pairing-resume-20260915T001515Z'
LOCAL_ROOT = Path('outputs/qr-login-atomic-20260915')
SSH = ['ssh', '-F', '/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config',
       '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'app-suite-candidate']


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(args, *, data=None, timeout=60, cwd=None):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout, cwd=cwd)
    require(result.returncode == 0,
            f'command failed: {args[0]} exit={result.returncode}: '
            f'{result.stderr.decode(errors="replace")[-1200:]}')
    return result.stdout


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def container_python(code):
    return run(['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'],
               data=code.encode())


SNAPSHOT_CODE = r'''
import hashlib, json, os, sqlite3, urllib.request
from pathlib import Path
def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
with urllib.request.urlopen('http://127.0.0.1:8080/health/ready', timeout=12) as r:
    health=json.load(r)
db_path=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()
db=sqlite3.connect(db_path.as_uri()+'?mode=ro',uri=True,timeout=5)
queries={
    'account_policy': 'SELECT id,user_id,auto_confirm,pause_duration,cookie_refresh_enabled,cookie_refresh_interval_minutes,login_method,proxy_enabled FROM cookies ORDER BY id',
    'listener_enabled': 'SELECT cookie_id,enabled FROM cookie_status ORDER BY cookie_id',
    'ai_enabled': 'SELECT cookie_id,ai_enabled,provider_profile_id,model_name FROM ai_reply_settings ORDER BY cookie_id',
}
policies={k: hashlib.sha256(json.dumps(db.execute(q).fetchall(),ensure_ascii=False).encode()).hexdigest() for k,q in queries.items()}
states=db.execute('SELECT state,COUNT(*) FROM account_session_refresh_status GROUP BY state').fetchall()
out={
    'status':health['status'], 'services':health['services'],
    'migration_version':health['migration_version'],
    'accounts':db.execute('SELECT COUNT(*) FROM cookies').fetchone()[0],
    'policies':policies, 'refresh_state_counts':dict(states),
    'backend_sha256':sha('/app/utils/qr_login.py'),
    'index_sha256':sha('/app/static/index.html'),
    'asset_manifest_sha256':sha('/app/static/.asset-generations.json'),
    'python_start_ticks':Path('/proc/1/stat').read_text().split()[21],
}
db.close()
print(json.dumps(out))
'''


def snapshot():
    inspect = json.loads(run(['docker', 'inspect', CONTAINER]))[0]
    info = {
        'recorded_utc': datetime.now(timezone.utc).isoformat(),
        'container_id': inspect['Id'], 'image': inspect['Config']['Image'],
        'image_id': inspect['Image'], 'started_at': inspect['State']['StartedAt'],
        'pid': inspect['State']['Pid'], 'restarts': inspect['RestartCount'],
        'health': inspect['State'].get('Health', {}).get('Status'),
        'oom_killed': inspect['State']['OOMKilled'],
        'container_config_sha256': hashlib.sha256(json.dumps(inspect['Config'], sort_keys=True).encode()).hexdigest(),
        'mounts_sha256': hashlib.sha256(json.dumps(
            sorted(inspect['Mounts'], key=lambda item: item['Destination']),
            sort_keys=True).encode()).hexdigest(),
    }
    info.update(json.loads(container_python(SNAPSHOT_CODE)))
    # Never persist or print raw application logs, account identifiers or Cookie values.
    logs = subprocess.run(['docker', 'logs', '--since', '10m', CONTAINER],
                          capture_output=True, timeout=30)
    require(logs.returncode == 0, 'log read failed')
    lines = (logs.stdout + logs.stderr).decode(errors='replace').splitlines()
    info['last_10m_log_counts'] = {
        'lines': len(lines), 'heartbeat_lines': sum('心跳' in s for s in lines),
        'qr_cookie_conflicts': sum('监控二维码状态异常: CookieConflict' in s for s in lines),
        'tracebacks': sum('Traceback (most recent call last)' in s for s in lines),
        'errors': sum(' | ERROR ' in s or ' | CRITICAL ' in s for s in lines),
    }
    return info


def check_continuity(before, after):
    names = ('container_id', 'image_id', 'started_at', 'pid', 'restarts',
             'container_config_sha256', 'mounts_sha256', 'python_start_ticks',
             'backend_sha256', 'migration_version', 'accounts', 'policies')
    return {name: before[name] == after[name] for name in names}


def local_pack():
    root = LOCAL_ROOT.resolve()
    tests = json.loads((root/'candidate-frontend-tests.json').read_text())
    require(tests.get('success') and tests.get('numPassedTests') == 4, 'UI regression gate failed')
    require(json.loads((root/'baseline-reproduction.json').read_text())['baseline_build_reproduces_live_index'], 'UI baseline gate failed')
    candidate = root/'candidate'
    static = candidate/'static'
    static.mkdir(exist_ok=True)
    current = json.loads((root/'ui/static/.asset-generations.json').read_text())['generations'][0]
    old_manifest = json.loads((root/'original/static/.asset-generations.json').read_text())
    # Keep every previous live generation; existing open tabs retain their assets.
    generations = [current] + [g for g in old_manifest['generations'] if g != current]
    for name in current:
        target = static/name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root/'ui/static'/name, target)
    shutil.copy2(root/'ui/static/index.html', static/'index.html')
    save(static/'.asset-generations.json', {'generations': generations})
    for name in ('components/AccountList.tsx', 'services/api/accounts.ts'):
        target = candidate/'frontend'/name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root/'ui/frontend'/name, target)
    qa = root/'qa'
    qa.mkdir(exist_ok=True)
    for name in ('test_qr_login_handoff_regressions.py', 'test_qr_login_validation.py', 'test_xianyu_l3_memory.py'):
        shutil.copy2(Path('tests')/name, qa/name)
    release_id = 'qr-login-atomic-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    manifest = {
        'release_id': release_id, 'base_image': BASE_IMAGE,
        'ui_image': 'xianyu-ai-manager:' + release_id + '-ui',
        'backend_candidate_image': 'xianyu-ai-manager:' + release_id + '-full',
        'base_hashes': json.loads((root/'captured-hashes.json').read_text()),
        'candidate_hashes': {p.relative_to(candidate).as_posix(): digest(p)
                             for p in sorted(candidate.rglob('*')) if p.is_file()},
        'active_assets': current, 'backend_activation': 'not_authorized_without_listener_interruption',
    }
    save(root/'release.json', manifest)
    (root/'Dockerfile.ui').write_text(
        'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/static/ /app/static/\n')
    (root/'Dockerfile.full').write_text(
        'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/utils/qr_login.py /app/utils/qr_login.py\n')
    shutil.copy2(__file__, root/'deploy.py')
    with tarfile.open(root/'bundle.tgz', 'w:gz') as tar:
        for name in ('candidate', 'qa', 'release.json', 'Dockerfile.ui', 'Dockerfile.full', 'deploy.py'):
            tar.add(root/name, arcname=name)
    print(json.dumps({'packed': release_id, 'bytes': (root/'bundle.tgz').stat().st_size}))


def remote_build(root):
    manifest = json.loads((root/'release.json').read_text())
    before = snapshot()
    require(before['image'] == BASE_IMAGE and before['health'] == 'healthy', 'live baseline drift')
    require(before['backend_sha256'] == manifest['base_hashes']['utils/qr_login.py'], 'live QR source drift')
    require(before['index_sha256'] == manifest['base_hashes']['static/index.html'], 'live UI drift')
    save(root/'before-build.json', before)
    pinned_base = 'xianyu-ai-manager:'+manifest['release_id']+'-base'
    run(['docker', 'tag', before['image_id'], pinned_base])
    pinned_id = json.loads(run(['docker', 'image', 'inspect', pinned_base]))[0]['Id']
    require(pinned_id == before['image_id'], 'local pinned base mismatch')
    for suffix, base, tag in (('ui', pinned_base, manifest['ui_image']),
                              ('full', manifest['ui_image'], manifest['backend_candidate_image'])):
        output = run(['docker', 'build', '--network', 'none', '--pull=false',
                      '--build-arg', 'BASE_IMAGE='+base, '-f', 'Dockerfile.'+suffix,
                      '-t', tag, '.'], timeout=180, cwd=root)
        (root/('build-'+suffix+'.log')).write_bytes(output)
    result = subprocess.run([
        'docker', 'run', '--rm', '--network', 'none', '--cpus', '0.5', '--memory', '384m',
        '--pids-limit', '64', '--mount', f'type=bind,source={root}/qa,target=/qa,readonly',
        '-e', 'DB_PATH=:memory:', '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'SQL_LOG_ENABLED=false',
        '-e', 'PYTHONPATH=/qa:/app', '-w', '/app', manifest['backend_candidate_image'],
        'python3', '-m', 'unittest', '-q', 'test_qr_login_handoff_regressions',
        'test_qr_login_validation', 'test_xianyu_l3_memory',
    ], capture_output=True, timeout=90)
    (root/'backend-tests.log').write_bytes(result.stdout+result.stderr)
    require(result.returncode == 0, 'isolated candidate tests failed; see backend-tests.log')
    summary = {'status': 'PASS', 'ui_image': manifest['ui_image'],
               'backend_candidate_image': manifest['backend_candidate_image'],
               'test_summary': [s for s in result.stderr.decode(errors='replace').splitlines()
                                if s.startswith('Ran ') or s == 'OK'],
               'production_restarted': False, 'backend_activated': False}
    save(root/'BUILD.json', summary)
    print(json.dumps(summary))


def atomic_file(path, data, mode=0o644):
    path = Path(path)
    temp = path.with_name(path.name+'.qr-pending')
    with temp.open('xb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temp, mode)
    os.replace(temp, path)


def remote_front(root):
    manifest = json.loads((root/'release.json').read_text())
    require(json.loads((root/'BUILD.json').read_text())['status'] == 'PASS', 'build gate missing')
    before = snapshot()
    require(before['image'] == BASE_IMAGE and before['health'] == 'healthy', 'live baseline drift')
    require(before['backend_sha256'] == manifest['base_hashes']['utils/qr_login.py'], 'QR source drift')
    require(before['index_sha256'] == manifest['base_hashes']['static/index.html'], 'UI source drift')
    require(before['asset_manifest_sha256'] == manifest['base_hashes']['static/.asset-generations.json'], 'asset manifest drift')
    rollback = RELEASE/'_rollback'/manifest['release_id']
    rollback.mkdir(mode=0o700)
    raw_env = (RELEASE/'manifest.env').read_bytes()
    env_text = raw_env.decode()
    matches = re.findall(r'^APP_A_IMAGE=(.*)$', env_text, flags=re.M)
    require(len(matches) == 1 and matches[0].strip().strip('"\'') == BASE_IMAGE, 'deployment manifest drift')
    (rollback/'manifest.env.before').write_bytes(raw_env)
    os.chmod(rollback/'manifest.env.before', 0o600)
    before['manifest_mode'] = (RELEASE/'manifest.env').stat().st_mode & 0o777
    live_files = ['static/index.html', 'static/.asset-generations.json']
    for name in live_files:
        target = rollback/name
        target.parent.mkdir(parents=True, exist_ok=True)
        run(['docker', 'cp', f'{CONTAINER}:/app/{name}', str(target)])
    save(rollback/'before.json', before)
    remote_stage = '/tmp/'+manifest['release_id']
    run(['docker', 'cp', str(root/'candidate'), f'{CONTAINER}:{remote_stage}'])
    require((RELEASE/'manifest.env').read_bytes() == raw_env, 'manifest changed while staging')
    # All assets are immutable and written before the final single index switch.
    code = '''
import hashlib,json,os
from pathlib import Path
stage=Path(STAGE)
hashes=HASHES
expected_index=EXPECTED_INDEX
expected_manifest=EXPECTED_MANIFEST
def check_index():
    if hashlib.sha256(Path('/app/static/index.html').read_bytes()).hexdigest()!=expected_index:
        raise RuntimeError('live entry changed while staging')
    if hashlib.sha256(Path('/app/static/.asset-generations.json').read_bytes()).hexdigest()!=expected_manifest:
        raise RuntimeError('live asset manifest changed while staging')
def install(name):
    dest=Path('/app')/name
    pending=dest.with_name(dest.name+'.qr-pending')
    with pending.open('xb') as handle:
        handle.write((stage/name).read_bytes())
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(pending,0o644)
    os.replace(pending,dest)
for name,expected in hashes.items():
    if hashlib.sha256((stage/name).read_bytes()).hexdigest()!=expected:
        raise RuntimeError('staged file hash mismatch')
check_index()
for name in sorted(hashes):
    if name.startswith('static/assets/'):
        dest=Path('/app')/name
        if dest.exists():
            if hashlib.sha256(dest.read_bytes()).hexdigest()!=hashes[name]:
                raise RuntimeError('immutable asset collision')
        else:
            install(name)
check_index()
for name in ['static/.asset-generations.json']:
    install(name)
install('static/index.html')
print(json.dumps({'frontend_switched':True,'backend_activated':False}))
'''.replace('STAGE', repr(remote_stage)).replace('HASHES', repr(manifest['candidate_hashes'])).replace('EXPECTED_INDEX', repr(before['index_sha256'])).replace('EXPECTED_MANIFEST', repr(before['asset_manifest_sha256']))
    try:
        container_python(code)
        require((RELEASE/'manifest.env').read_bytes() == raw_env, 'manifest changed during UI switch')
        new_env = re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE='+manifest['ui_image'], env_text, flags=re.M)
        atomic_file(RELEASE/'manifest.env', new_env.encode(), (RELEASE/'manifest.env').stat().st_mode & 0o777)
        after = snapshot()
        continuity = check_continuity(before, after)
        save(root/'POSTCHECK.json', {'before':before,'after':after,'continuity':continuity})
        require(all(continuity.values()), 'production continuity check failed')
        require(after['status'] == 'ready' and after['health'] == 'healthy', 'readiness failed')
        require(after['index_sha256'] == manifest['candidate_hashes']['static/index.html'], 'UI not active')
        verify_code = "import hashlib,json; from pathlib import Path\nchecks=" + repr({
            k:v for k,v in manifest['candidate_hashes'].items() if k.startswith('static/')}) + "\nprint(json.dumps({k:hashlib.sha256((Path('/app')/k).read_bytes()).hexdigest()==v for k,v in checks.items()}))"
        require(all(json.loads(container_python(verify_code)).values()), 'live asset hash mismatch')
        record = {'status':'PASS','frontend_active':True,'backend_active':False,'deployer_sha256':digest(__file__),
                  'continuity':continuity,'after':after,'rollback_dir':str(rollback),
                  'manifest_image_for_next_recreate':manifest['ui_image'],
                  'backend_candidate_image':manifest['backend_candidate_image']}
        save(root/'FRONTEND_DEPLOY.json',record)
        save(rollback/'release.json',manifest)
        shutil.copy2(__file__,rollback/'deploy.py')
        script = '#!/bin/sh\nset -eu\nexec sudo -n python3 '+shlex.quote(str(rollback/'deploy.py'))+' remote-rollback --root '+shlex.quote(str(root))+'\n'
        (rollback/'rollback.sh').write_text(script)
        os.chmod(rollback/'rollback.sh',0o700)
        print(json.dumps(record))
    except Exception:
        remote_rollback(root)
        raise


def remote_rollback(root):
    manifest=json.loads((root/'release.json').read_text())
    rollback=RELEASE/'_rollback'/manifest['release_id']
    current=snapshot()
    before=json.loads((rollback/'before.json').read_text())
    require(current['container_id']==before['container_id'], 'container changed; refusing rollback')
    require(current['index_sha256'] in {before['index_sha256'],manifest['candidate_hashes']['static/index.html']}, 'newer UI; refusing rollback')
    require(current['asset_manifest_sha256'] in {before['asset_manifest_sha256'],manifest['candidate_hashes']['static/.asset-generations.json']}, 'newer asset manifest; refusing rollback')
    old_env=(rollback/'manifest.env.before').read_bytes()
    ui_env=re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE='+manifest['ui_image'],old_env.decode(),flags=re.M).encode()
    require((RELEASE/'manifest.env').read_bytes() in {old_env,ui_env}, 'manifest changed; refusing rollback')
    for name in ('static/.asset-generations.json','static/index.html'):
        pending='/app/'+name+'.qr-rollback'
        run(['docker','cp',str(rollback/name),f'{CONTAINER}:{pending}'])
        container_python('import os\nos.replace('+repr(pending)+','+repr('/app/'+name)+')')
    atomic_file(RELEASE/'manifest.env',old_env,before['manifest_mode'])
    save(root/'ROLLBACK.json',{'status':'PASS','restarted':False,'after':snapshot()})


def local_transfer():
    root=LOCAL_ROOT.resolve()
    manifest=json.loads((root/'release.json').read_text())
    remote='/home/ubuntu/'+manifest['release_id']
    run(SSH+[shlex.join(['mkdir','-m','700',remote])])
    run(SSH+['cat > '+shlex.quote(remote+'/bundle.tgz')],data=(root/'bundle.tgz').read_bytes(),timeout=60)
    run(SSH+[shlex.join(['tar','-xzf',remote+'/bundle.tgz','-C',remote])])
    (root/'remote-root.txt').write_text(remote+'\n')
    print(json.dumps({'staged':remote}))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['pack','transfer','remote-build','remote-front','remote-rollback','remote-snapshot'])
    parser.add_argument('--root',type=Path)
    args=parser.parse_args()
    if args.mode=='pack': local_pack()
    elif args.mode=='transfer': local_transfer()
    elif args.mode=='remote-snapshot': print(json.dumps(snapshot()))
    else:
        require(args.root is not None,'--root required')
        require(re.fullmatch(r'/home/ubuntu/qr-login-atomic-\d{8}T\d{6}Z',str(args.root)) is not None,'invalid release root')
        {'remote-build':remote_build,'remote-front':remote_front,'remote-rollback':remote_rollback}[args.mode](args.root)


if __name__=='__main__':
    main()
