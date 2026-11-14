#!/usr/bin/env python3
"""Activate the verified QR backend with one authorized APP_A recreation.

Prepare and verify never reload production. Apply records a durable attempt
before issuing its sole compose command; failures do not trigger another reload.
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
import time

RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
PRIOR = Path('/home/ubuntu/qr-login-atomic-20260915T020435Z')
CONTAINER = 'app-a-cloud-app-a-1'
IMAGE = 'xianyu-ai-manager:qr-login-atomic-20260915T015834Z-full'
IMAGE_ID = 'sha256:10501c239e5b16400e6cc7ed1eff803785bbf449892c18b6664b72356ea06452'
UI_IMAGE = 'xianyu-ai-manager:qr-login-atomic-20260915T015834Z-ui'
UI_ID = 'sha256:32d19c17e9b2d084ff91893e3a0d86990717a90a989afd2cf3154e84bb24e87f'
OLD_ID = 'sha256:26e3a754bf523b5490a3a9d1e00ecd077ed71ac5864183440b07f67b7aaee6d3'
QR_HASH = '8a520d104c298196c99bad337afc61194403eb9ab5bd312a1148f4172aa430e5'
HELPER_HASH = 'e16d76b8589b081b4959961581b83e9069790176deb333fd8eca90a83e6f4d12'
COMPOSE = ['docker', 'compose', '-p', 'app-a-cloud', '-f', str(RELEASE/'compose/app-a.cloud.yml')]


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def hashed(value):
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def run(args, *, data=None, env=None, timeout=45):
    result = subprocess.run(args, input=data, capture_output=True, env=env, timeout=timeout)
    require(result.returncode == 0, f'{args[0]} failed (exit {result.returncode})')
    return result.stdout


def atomic(path, data, mode=0o600):
    pending = path.with_name(path.name+'.pending')
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(pending, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, value):
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2)+'\n').encode())


def helper():
    file = PRIOR/'deploy.py'
    require(sha(file.read_bytes()) == HELPER_HASH, 'prior snapshot helper changed')
    spec = importlib.util.spec_from_file_location('qr_atomic_release', file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inspect(name):
    return json.loads(run(['docker', 'inspect', name]))[0]


def environment(image=IMAGE):
    return dict(os.environ, APP_A_IMAGE=image,
                APP_A_ENV_FILE=str(RELEASE/'env/app-a.env'),
                APP_A_CONFIG_FILE=str(RELEASE/'env/global_config.yml'))


def runtime_signature(container):
    cfg = container['Config']
    host = container['HostConfig']
    return {
        'environment': hashed(sorted(cfg.get('Env') or [])),
        'command': hashed([cfg.get(k) for k in ('Cmd', 'Entrypoint', 'User', 'WorkingDir', 'Healthcheck')]),
        'mounts': hashed(sorted(container['Mounts'], key=lambda value: value['Destination'])),
        'ports': hashed(host['PortBindings']),
        'networks': hashed(sorted(container['NetworkSettings']['Networks'])),
        'restart': hashed(host['RestartPolicy']),
    }


def other_services():
    ids = run(['docker', 'ps', '-aq']).decode().split()
    containers = json.loads(run(['docker', 'inspect', *ids])) if ids else []
    return {c['Name']: {'id': c['Id'], 'started_at': c['State']['StartedAt'],
                       'restarts': c['RestartCount'], 'status': c['State']['Status']}
            for c in containers if c['Name'] != '/'+CONTAINER
            and (c['Name'].startswith('/app-b-cloud-') or c['Name'] in ['/app-suite-cloudflared', '/qq-support-astrbot'])}


def files_fingerprint():
    return {p: sha((RELEASE/p).read_bytes()) for p in
            ('manifest.env', 'env/app-a.env', 'env/global_config.yml', 'compose/app-a.cloud.yml')}


INVENTORY = r'''
import hashlib,json,os
from pathlib import Path
root=Path('/app'); names=set(root.glob('*.py')) | {root/'entrypoint.sh'}
for sub in ['utils','services','repositories','ops','frontend']:
    for directory, dirs, files in os.walk(root/sub):
        dirs[:]=[d for d in dirs if d not in {'node_modules','.git','__pycache__','.vite','dist'}]
        for f in files:
            p=Path(directory)/f
            if p.suffix in {'.py','.ts','.tsx','.js','.mjs','.json'}: names.add(p)
manifest=json.loads((root/'static/.asset-generations.json').read_text())
names|={root/'static/index.html',root/'static/.asset-generations.json'}
names|={root/'static'/p for g in manifest['generations'] for p in g}
names|=set((root/'static/downloads').glob('*.zip'))
print(json.dumps({p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(names)}))
'''


def live_inventory():
    return json.loads(run(['docker', 'exec', '-i', CONTAINER, 'python3', '-'], data=INVENTORY.encode()))


def check_compose(current, candidate):
    resolved = json.loads(run(COMPOSE+['config', '--format', 'json'], env=environment()))
    require(set(resolved['services']) == {'app-a'}, 'unexpected compose services')
    service = resolved['services']['app-a']
    require(service['image'] == IMAGE, 'wrong compose image')
    cfg = candidate['Config']
    env = dict(v.split('=', 1) for v in cfg.get('Env', []))
    for key, value in service.get('environment', {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    require(env == dict(v.split('=', 1) for v in current['Config']['Env']), 'runtime environment drift')
    for key, field in [('command', 'Cmd'), ('entrypoint', 'Entrypoint'), ('user', 'User'), ('working_dir', 'WorkingDir')]:
        value = service.get(key)
        if value is None:
            value = cfg.get(field)
        # Images may omit optional string fields; container inspect materializes
        # the same unset value as an empty string. Explicit values stay exact.
        if field in {'User', 'WorkingDir'} and value is None:
            value = ''
        require(value == current['Config'].get(field), f'runtime {key} drift')
    target_mounts = sorted((v['type'], resolved['volumes'][v['source']]['name'] if v['type']=='volume' else v['source'],
                            v['target'], not v.get('read_only', False)) for v in service['volumes'])
    live_mounts = sorted((v['Type'], v.get('Name') if v['Type']=='volume' else v['Source'], v['Destination'], v['RW']) for v in current['Mounts'])
    require(target_mounts == live_mounts, 'volume configuration drift')
    networks = sorted(resolved['networks'][n]['name'] for n in service['networks'])
    require(networks == sorted(current['NetworkSettings']['Networks']), 'network configuration drift')
    ports = {str(p['target'])+'/'+p.get('protocol','tcp'):[{'HostIp':p.get('host_ip',''), 'HostPort':str(p['published'])}] for p in service.get('ports', [])}
    require(ports == current['HostConfig']['PortBindings'], 'port configuration drift')
    require(service.get('restart') == current['HostConfig']['RestartPolicy']['Name'], 'restart policy drift')
    return hashed(resolved)


def startup(root):
    name = root.name+'-smoke'
    run(['docker', 'run', '-d', '--name', name, '--network', 'none', '--cpus', '0.5', '--memory', '768m',
         '--pids-limit', '96', '-e', 'DB_PATH=/tmp/qr-activation-smoke.sqlite3', '-e', 'SQL_LOG_ENABLED=false',
         '-e', 'LOGURU_LEVEL=ERROR', '-e', 'PYTHONDONTWRITEBYTECODE=1', IMAGE], timeout=30)
    try:
        require(inspect(name)['HostConfig']['NetworkMode'] == 'none', 'smoke network changed')
        require(not inspect(name)['Mounts'], 'smoke has mounted data')
        for _ in range(30):
            result = subprocess.run(['docker', 'exec', name, 'python3', '-c',
                "import json,urllib.request;p=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2));assert p['status']=='ready' and p['migration_version']=='2026091403'"], capture_output=True, timeout=5)
            if result.returncode == 0:
                return {'ready': True, 'network': 'none', 'production_mounts': False}
            require(inspect(name)['State']['Running'], 'isolated application stopped')
            time.sleep(1)
        raise RuntimeError('isolated startup did not become ready')
    finally:
        run(['docker', 'rm', '-f', name], timeout=30)


def baseline():
    h = helper()
    current = inspect(CONTAINER)
    require(current['Image'] == OLD_ID, 'live image has changed; do not apply stale candidate')
    require(current['State']['Health']['Status'] == 'healthy', 'live container unhealthy')
    require(inspect(IMAGE)['Id'] == IMAGE_ID and inspect(UI_IMAGE)['Id'] == UI_ID, 'candidate image tag drift')
    manifest = json.loads((PRIOR/'release.json').read_text())
    snap = h.snapshot()
    require(snap['backend_sha256'] == manifest['base_hashes']['utils/qr_login.py'], 'live QR source changed')
    require(snap['index_sha256'] == manifest['candidate_hashes']['static/index.html'], 'live frontend changed')
    require(snap['asset_manifest_sha256'] == manifest['candidate_hashes']['static/.asset-generations.json'], 'live static manifest changed')
    values = re.findall(r'^APP_A_IMAGE=(.*)$', (RELEASE/'manifest.env').read_text(), re.M)
    require(values == [UI_IMAGE], 'deployment manifest no longer references staged UI image')
    return current, snap


def prepare(root):
    require(not (root/'PREPARED.json').exists(), 'prepare already completed')
    current, snap = baseline()
    candidate = inspect(IMAGE)
    compose_hash = check_compose(current, candidate)
    original_image = inspect(OLD_ID)
    old_layers = original_image['RootFS']['Layers']
    require(candidate['RootFS']['Layers'][:len(old_layers)] == old_layers, 'candidate not derived from running image')
    require(candidate['Config'] == inspect(UI_IMAGE)['Config'], 'candidate changes runtime image configuration')
    live = live_inventory()
    cand = json.loads(run(['docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.5', '--memory', '256m',
                           '--entrypoint', 'python3', IMAGE, '-'], data=INVENTORY.encode()))
    differences = sorted(k for k in set(live)|set(cand) if live.get(k)!=cand.get(k))
    require(differences == ['utils/qr_login.py'] and cand['utils/qr_login.py']==QR_HASH, 'candidate changes files beyond QR fix')
    smoke = startup(root)
    current2, snap2 = baseline()
    require(runtime_signature(current2)==runtime_signature(current), 'runtime changed during prepare')
    rollback = RELEASE/'_rollback'/root.name
    rollback.mkdir(mode=0o700)
    for path in ['manifest.env', 'env/app-a.env', 'env/global_config.yml', 'compose/app-a.cloud.yml']:
        target = rollback/path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((RELEASE/path).read_bytes())
        target.chmod(0o600)
    shutil.copy2(__file__, rollback/'activate.py')
    rollback_code = '#!/bin/sh\nset -eu\nexec python3 '+shlex.quote(str(rollback/'activate.py'))+' rollback --root '+shlex.quote(str(root))+' "$@"\n'
    (rollback/'rollback.sh').write_text(rollback_code)
    (rollback/'rollback.sh').chmod(0o700)
    backup = '/app/backups/'+root.name+'.sqlite3'
    backup_code = "import os,sqlite3,json\nfrom pathlib import Path\ns=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()\na=sqlite3.connect(s.as_uri()+'?mode=ro',uri=True,timeout=10)\nb=sqlite3.connect("+repr(backup)+")\na.backup(b,pages=256,sleep=0.01)\nassert b.execute('PRAGMA quick_check').fetchone()[0]=='ok'\nb.close();a.close();os.chmod("+repr(backup)+",0o600)\nprint(json.dumps({'backup_integrity':'ok'}))\n"
    run(['docker','exec','-i','-w','/app',CONTAINER,'python3','-'],data=backup_code.encode(),timeout=90)
    record = {'status':'PASS','recorded_utc':datetime.now(timezone.utc).isoformat(),'before':snap2,
              'runtime':runtime_signature(current2),'files':files_fingerprint(),'compose_hash':compose_hash,
              'live_inventory':live,'candidate_inventory':cand,'differences':differences,
              'startup':smoke,'other_services':other_services(),'rollback_dir':str(rollback),'database_backup':backup,
              'manifest_mode':(RELEASE/'manifest.env').stat().st_mode & 0o777,
              'image':IMAGE,'image_id':IMAGE_ID,'script_sha256':sha(Path(__file__).read_bytes())}
    save(root/'PREPARED.json',record)
    print(json.dumps({'status':'PREPARED','only_changed_runtime_file':differences,'isolated_startup':smoke,'backup_integrity':'ok'}),flush=True)


def apply(root):
    prepared=json.loads((root/'PREPARED.json').read_text())
    require(sha(Path(__file__).read_bytes())==prepared['script_sha256'], 'activation script changed after prepare')
    lock_path=RELEASE/'.ai-quality-release.lock'
    with lock_path.open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        current,snap=baseline()
        require(snap['container_id']==prepared['before']['container_id'], 'container changed')
        require(runtime_signature(current)==prepared['runtime'] and snap['policies']==prepared['before']['policies'], 'runtime or account policy drift')
        require(files_fingerprint()==prepared['files'], 'deployment configuration drift')
        require(check_compose(current,inspect(IMAGE))==prepared['compose_hash'], 'compose drift')
        require(live_inventory()==prepared['live_inventory'], 'runtime files changed after prepare')
        require(other_services()==prepared['other_services'], 'other service state changed before activation')
        raw=(RELEASE/'manifest.env').read_bytes()
        require(sha(raw)==prepared['files']['manifest.env'],'manifest changed before activation')
        new=re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE='+IMAGE,raw.decode(),flags=re.M).encode()
        marker=RELEASE/'_rollback/qr-login-activation-10501c239e5b.attempted'
        fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as handle:
            handle.write(str(root)+'\n');handle.flush();os.fsync(handle.fileno())
        fd=os.open(marker.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
        attempt={'at':datetime.now(timezone.utc).isoformat(),'old_container':current['Id'],'image':IMAGE,'reload_commands':1}
        save(root/'ATTEMPT.json',attempt)
        atomic(RELEASE/'manifest.env',new,prepared['manifest_mode'])
        print(json.dumps({'phase':'activating','production_reload_limit':1}),flush=True)
        command=COMPOSE+['up','-d','--no-deps','--no-build','--pull','never','--wait','--wait-timeout','150','app-a']
        result=subprocess.run(command,env=environment(),capture_output=True,timeout=180)
        # Compose only emits service lifecycle lines; retain these for one-reload evidence.
        atomic(root/'compose.log',result.stdout+result.stderr)
        save(root/'RELOAD.json',{'exit_code':result.returncode,'reload_commands':1,'finished_utc':datetime.now(timezone.utc).isoformat()})
        require(result.returncode==0,'application reload failed; no second reload was attempted')
    verify(root)


def verify(root):
    prepared=json.loads((root/'PREPARED.json').read_text())
    after=helper().snapshot();current=inspect(CONTAINER)
    checks={
        'candidate_image_active':current['Image']==IMAGE_ID,
        'backend_fix_active':after['backend_sha256']==QR_HASH,
        'new_application_instance':current['Id']!=prepared['before']['container_id'],
        'runtime_config_preserved':runtime_signature(current)==prepared['runtime'],
        'account_policies_preserved':after['policies']==prepared['before']['policies'],
        'account_count_preserved':after['accounts']==prepared['before']['accounts'],
        'migration_preserved':after['migration_version']==prepared['before']['migration_version'],
        'other_services_preserved':other_services()==prepared['other_services'],
        'runtime_files_match_candidate':live_inventory()==prepared['candidate_inventory'],
        'healthy':after['health']=='healthy' and after['status']=='ready',
        'no_automatic_restart':after['restarts']==0 and not after['oom_killed'],
        'manifest_matches':re.findall(r'^APP_A_IMAGE=(.*)$',(RELEASE/'manifest.env').read_text(),re.M)==[IMAGE],
    }
    record={'status':'PASS' if all(checks.values()) else 'FAIL','checks':checks,'after':after,
            'reload_commands':json.loads((root/'RELOAD.json').read_text())['reload_commands'],
            'rollback_dir':prepared['rollback_dir'],'database_restored':False}
    save(root/'ACTIVATED.json',record)
    print(json.dumps(record),flush=True)
    require(all(checks.values()),'post-reload verification failed; no second reload was attempted')


def rollback(root, authorized):
    require(authorized, 'a further application reload requires separate authorization')
    prepared=json.loads((root/'PREPARED.json').read_text())
    require(inspect(CONTAINER)['Image']==IMAGE_ID,'newer image running; refusing rollback')
    require(inspect(UI_IMAGE)['Id']==UI_ID,'rollback image changed')
    require(runtime_signature(inspect(CONTAINER))==prepared['runtime'],'runtime config drift; refusing rollback')
    require(live_inventory()==prepared['candidate_inventory'],'runtime source drift; refusing rollback')
    fingerprints=files_fingerprint()
    require(all(fingerprints[k]==v for k,v in prepared['files'].items() if k!='manifest.env'),'deployment config drift; refusing rollback')
    raw=(RELEASE/'manifest.env').read_bytes()
    require(re.findall(r'^APP_A_IMAGE=(.*)$',raw.decode(),re.M)==[IMAGE],'manifest drift; refusing rollback')
    atomic(RELEASE/'manifest.env',re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE='+UI_IMAGE,raw.decode(),flags=re.M).encode(),prepared['manifest_mode'])
    run(COMPOSE+['up','-d','--no-deps','--no-build','--pull','never','--wait','--wait-timeout','150','app-a'],env=environment(UI_IMAGE),timeout=180)
    require(inspect(CONTAINER)['Image']==UI_ID,'rollback image failed')
    print(json.dumps({'rollback':'PASS','database_restored':False}))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['prepare','apply','verify','rollback'])
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--authorize-additional-reload',action='store_true')
    args=parser.parse_args()
    require(re.fullmatch(r'/home/ubuntu/qr-login-activate-\d{8}T\d{6}Z',str(args.root)), 'unexpected activation directory')
    if args.mode=='rollback':
        with (RELEASE/'.ai-quality-release.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            rollback(args.root,args.authorize_additional_reload)
    else:{'prepare':prepare,'apply':apply,'verify':verify}[args.mode](args.root)


if __name__=='__main__':
    main()
