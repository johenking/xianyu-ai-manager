#!/usr/bin/env python3
"""在云端临时内部网络核对真实 wo-f 队列，不连接生产库或真实买家。"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / 'outputs/delivery-ai-reliability-20260916/completion-20260916'

REMOTE = r'''
import hashlib,json,os,subprocess,time
from pathlib import Path
def run(args,timeout=40):
 p=subprocess.run(args,capture_output=True,timeout=timeout)
 if p.returncode: raise RuntimeError('isolated command failed: '+p.stderr.decode(errors='replace')[-900:])
 return p.stdout
def inspect(name):return json.loads(run(['docker','inspect',name]))[0]
current=inspect('app-b-cloud-worker-1')
assert current['Image']==EXPECTED_WORKER,'wo-f worker image changed'
worker=EXPECTED_WORKER
pg=json.loads(run(['docker','image','inspect','postgres:17-alpine']))[0]['Id']
redis=json.loads(run(['docker','image','inspect','redis:7-alpine']))[0]['Id']
root=Path('/home/ubuntu')/RUN
assert not root.exists();root.mkdir(mode=0o700)
script=root/'verify_wof_bridge_retry.mjs';script.write_text(VERIFIER);script.chmod(0o644)
assert hashlib.sha256(script.read_bytes()).hexdigest()==SCRIPT_HASH
net=RUN+'-net';pgname=RUN+'-pg';redname=RUN+'-redis';check=RUN+'-check';migrate=RUN+'-migrate'
labels=['--label','reliability-qa='+RUN]
def remove_owned(name):
 p=subprocess.run(['docker','inspect',name],capture_output=True)
 if p.returncode:return
 i=json.loads(p.stdout)[0];assert i['Config'].get('Labels',{}).get('reliability-qa')==RUN
 run(['docker','rm','-f','-v',name])
result={}
try:
 run(['docker','network','create','--internal','--label','reliability-qa='+RUN,net])
 run(['docker','run','-d','--pull=never','--name',pgname,*labels,'--network',net,'--network-alias','pg',
      '--cpus','.25','--memory','256m','--pids-limit','64','--tmpfs','/var/lib/postgresql/data',
      '-e','POSTGRES_USER=invite','-e','POSTGRES_PASSWORD=isolated-fixture-password','-e','POSTGRES_DB=invite',pg])
 run(['docker','run','-d','--pull=never','--name',redname,*labels,'--network',net,'--network-alias','redis',
      '--cpus','.1','--memory','64m','--pids-limit','32','--tmpfs','/data',redis,'redis-server','--save','','--appendonly','no'])
 for _ in range(30):
  p=subprocess.run(['docker','exec',pgname,'pg_isready','-U','invite','-d','invite'],capture_output=True)
  if p.returncode==0:break
  time.sleep(1)
 run(['docker','exec',pgname,'pg_isready','-U','invite','-d','invite'])
 assert run(['docker','exec',redname,'redis-cli','ping']).strip()==b'PONG'
 environment=['-e','NODE_ENV=test','-e','DATABASE_URL=postgres://invite:isolated-fixture-password@pg:5432/invite',
              '-e','REDIS_URL=redis://redis:6379','-e','WO_F_RUNTIME_ROOT=/app',
              '-e','TOKEN_PEPPER=isolated-fixture-pepper','-e','ADMIN_JWT_SECRET=isolated-fixture-jwt-secret']
 common=['docker','run','--rm','--pull=never',*labels,'--network',net,'--cpus','.5','--memory','512m','--pids-limit','128',*environment]
 migration=run([*common,'--name',migrate,'--entrypoint','node',worker,'dist/packages/core/src/migrate.js'],timeout=90)
 (root/'migration.log').write_bytes(migration)
 p=subprocess.run([*common,'--name',check,'--mount',f'type=bind,source={script},target=/evidence/check.mjs,readonly',
                   '--entrypoint','node',worker,'/evidence/check.mjs'],capture_output=True,timeout=150)
 (root/'verification.log').write_bytes(p.stdout+p.stderr)
 assert p.returncode==0,'wo-f isolation failed: '+(p.stdout+p.stderr).decode(errors='replace')[-1800:]
 report=json.loads(p.stdout.decode().strip().splitlines()[-1])
 assert report['status']=='PASS'
 assert inspect('app-b-cloud-worker-1')['Id']==current['Id'],'wo-f production identity changed during check'
 result={'status':'PASS','worker_image_id':worker,'script_sha256':SCRIPT_HASH,'report':report,
         'production_changed':False,'production_mounts':False,'external_network':False,'remote_root':str(root)}
finally:
 for name in [check,migrate,pgname,redname]:remove_owned(name)
 n=subprocess.run(['docker','network','inspect',net],capture_output=True)
 if n.returncode==0:
  meta=json.loads(n.stdout)[0];assert meta.get('Labels',{}).get('reliability-qa')==RUN and not meta['Containers']
  run(['docker','network','rm',net])
if result:
 result['temporary_containers_removed']=True
 (root/'RESULT.json').write_text(json.dumps(result,indent=2))
 print(json.dumps(result))
'''


def main() -> None:
    inventory = json.loads((UNIT / 'cloud-runtime-inventory.json').read_text())
    worker = next(row for row in inventory['containers'] if row['name'] == '/app-b-cloud-worker-1')
    verifier = (UNIT / 'worker1/verify_wof_bridge_retry.mjs').read_text()
    actual_outbox = (UNIT / 'wof-runtime-source/dist/packages/core/src/outbox.js').read_text()
    assert 'export async function dispatchOutboxBatch(' in actual_outbox
    assert verifier.count('dispatchConfirmationOutboxBatch') == 3
    verifier = verifier.replace('dispatchConfirmationOutboxBatch', 'dispatchOutboxBatch')
    adapted = UNIT / 'qa/verify_wof_bridge_retry.mjs'
    adapted.parent.mkdir(parents=True, exist_ok=True)
    adapted.write_text(verifier)
    script_hash = hashlib.sha256(verifier.encode()).hexdigest()
    run_id = 'reliability-wof-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    spec = importlib.util.spec_from_file_location('connection', ROOT / 'ops/settlement_workspace_prepare.py')
    connection = importlib.util.module_from_spec(spec); spec.loader.exec_module(connection)
    payload = ('EXPECTED_WORKER=' + repr(worker['image_id']) + '\nRUN=' + repr(run_id)
               + '\nSCRIPT_HASH=' + repr(script_hash) + '\nVERIFIER=' + repr(verifier) + '\n' + REMOTE)
    result = subprocess.run(connection.ssh_command() + ['sudo -n python3 -'],
                            input=payload.encode(), capture_output=True, timeout=270)
    output = UNIT / ('wof-' + run_id + '.log')
    output.write_bytes(result.stdout + result.stderr)
    if result.returncode:
        print((result.stdout + result.stderr).decode(errors='replace')[-2500:])
        raise SystemExit(result.returncode)
    receipt = json.loads(result.stdout)
    (UNIT / 'WOF.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == '__main__':
    main()
