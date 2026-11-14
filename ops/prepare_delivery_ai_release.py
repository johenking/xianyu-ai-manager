#!/usr/bin/env python3
"""Prepare one immutable backend release unit and invoke an explicit phase.

Assembly/upload does not activate production. Activation is a separate `apply`
phase whose reviewed driver enforces source, database, evidence and reload gates.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / 'outputs/delivery-ai-reliability-20260916/completion-20260916'
HELPERS = ROOT / 'outputs/ai-reply-repair-20260915/releases/ai-reply-repair-20260916T010158Z'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def connection():
    spec = importlib.util.spec_from_file_location('reliability_ssh', ROOT / 'ops/settlement_workspace_prepare.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module.ssh_command()


def inventory(path):
    result = {}
    for file in sorted(path.rglob('*')):
        if file.is_symlink():
            raise RuntimeError('symlink in release payload')
        if file.is_file():
            result[file.relative_to(path).as_posix()] = sha(file.read_bytes())
    return result


def assemble():
    subprocess.run([sys.executable, '-S', str(ROOT/'ops/assemble_delivery_ai_completion.py')], check=True)
    hashes = json.loads((UNIT/'source-hashes.json').read_text())
    tests = ['test_ai_reply_recovery.py','test_ai_reply_recovery_runtime.py','test_ai_recovery_full_integration.py',
             'test_reply_reliability_20260916.py','test_ai_turn_budget_20260916.py','test_chat_send_scheduler.py',
             'test_chat_stability_dispatch.py','test_delivery_reliability_20260916.py']
    for name in tests:
        shutil.copyfile(ROOT/'tests'/name,UNIT/'qa/tests'/name)
    release_id = 'delivery-ai-reliability-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    release = UNIT/'releases'/release_id
    release.mkdir(parents=True, exist_ok=False)
    shutil.copytree(UNIT/'source', release/'candidate')
    shutil.copytree(UNIT/'qa', release/'qa', ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.copyfile(ROOT/'ops/delivery_ai_reliability_release.py',release/'release.py')
    for name in ('support.py','runtime_support.py'):
        shutil.copyfile(HELPERS/name, release/name)
    (release/'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n')
    actual=inventory(release/'candidate')
    if actual != hashes:
        raise RuntimeError('candidate changed during release assembly')
    manifest={
        'release_id':release_id,'image':'xianyu-ai-manager:'+release_id,
        'baseline':json.loads((UNIT/'production-baseline.json').read_text()),
        'task_files':hashes,'qa_files':inventory(release/'qa'),
        'expected_schema':'2026091602','prior_schema':'2026091601',
        'release_script_sha256':sha((release/'release.py').read_bytes()),
        'support_sha256':sha((release/'support.py').read_bytes()),
        'runtime_support_sha256':sha((release/'runtime_support.py').read_bytes()),
    }
    (release/'release.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    with tarfile.open(release/'bundle.tar.gz','w:gz') as archive:
        for name in ('candidate','qa','release.py','release.json','support.py','runtime_support.py','Dockerfile'):
            archive.add(release/name,arcname=name)
    pointer={'root':str(release),'remote_root':'/home/ubuntu/'+release_id,
             'bundle_sha256':sha((release/'bundle.tar.gz').read_bytes())}
    (UNIT/'release-current.json').write_text(json.dumps(pointer,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'status':'ASSEMBLED','root':str(release),'files':len(hashes),'qa_files':len(manifest['qa_files']),
                      'bundle_sha256':pointer['bundle_sha256']},ensure_ascii=False))


def upload():
    pointer=json.loads((UNIT/'release-current.json').read_text());root=Path(pointer['root'])
    data=(root/'bundle.tar.gz').read_bytes()
    if sha(data)!=pointer['bundle_sha256']:
        raise RuntimeError('bundle hash changed')
    script = '''import hashlib,io,os,sys,tarfile
from pathlib import Path
blob=sys.stdin.buffer.read()
assert hashlib.sha256(blob).hexdigest()==EXPECTED
root=Path(DESTINATION)
assert not root.exists(),'remote release directory already exists'
with tarfile.open(fileobj=io.BytesIO(blob),mode='r:gz') as archive:
 members=archive.getmembers()
 for member in members:
  path=Path(member.name)
  assert not path.is_absolute() and '..' not in path.parts and (member.isdir() or member.isfile())
  assert path.parts[0] in {'candidate','qa','release.py','release.json','support.py','runtime_support.py','Dockerfile'}
 root.mkdir(mode=0o700)
 archive.extractall(root,members=members,filter='data')
print('UPLOAD_VERIFIED')
'''
    script='EXPECTED='+repr(pointer['bundle_sha256'])+'\nDESTINATION='+repr(pointer['remote_root'])+'\n'+script
    result=subprocess.run(connection()+['sudo -n python3 -c '+shlex.quote(script)],input=data,capture_output=True,timeout=100)
    (root/'upload.log').write_bytes(result.stdout+result.stderr)
    if result.returncode:
        raise RuntimeError('release upload failed: '+result.stderr.decode(errors='replace')[-800:])
    print(result.stdout.decode().strip())


def fetch_receipts(pointer):
    names=['BUILD.json','PREPARED.json','DEPLOYED.json','RELOAD.json','ATTEMPT.json','UNKNOWN.json',
           'BUILD_FAIL.json','PREPARE_FAIL.json','APPLY_FAIL.json','VERIFY_FAIL.json','PRE_RELEASE_PASS.json',
           'ROLLED_BACK.json','ROLLBACK_RELOAD.json']
    script='''import json
from pathlib import Path
root=Path(ROOT)
print(json.dumps({name:(root/name).read_text() for name in NAMES if (root/name).is_file()}))
'''
    payload='ROOT='+repr(pointer['remote_root'])+'\nNAMES='+repr(names)+'\n'+script
    result=subprocess.run(connection()+['sudo -n python3 -'],input=payload.encode(),capture_output=True,timeout=40)
    if result.returncode:
        raise RuntimeError('receipt fetch failed; inspect same release before repeat')
    for name,text in json.loads(result.stdout).items():
        (Path(pointer['root'])/name).write_text(text)


def phase(action):
    pointer=json.loads((UNIT/'release-current.json').read_text());remote=pointer['remote_root']
    command='sudo -n python3 '+shlex.quote(remote+'/release.py')+' '+action+' --root '+shlex.quote(remote)
    if action=='fetch':
        fetch_receipts(pointer);print('RECEIPTS_FETCHED');return
    timeout=650 if action=='build' else 420
    try:
        result=subprocess.run(connection()+[command],capture_output=True,timeout=timeout)
        (Path(pointer['root'])/(action+'-host.log')).write_bytes(result.stdout+result.stderr)
    except subprocess.TimeoutExpired as exc:
        (Path(pointer['root'])/(action+'-host-unknown.log')).write_bytes((exc.stdout or b'')+(exc.stderr or b''))
        raise RuntimeError('remote phase result unknown; fetch/inspect same release, never repeat activation') from exc
    fetch_receipts(pointer)
    if result.returncode:
        print((result.stdout+result.stderr).decode(errors='replace')[-11000:])
        raise SystemExit(result.returncode)
    values=result.stdout.decode().strip().splitlines()
    if values:
        receipt=json.loads(values[-1])
        print(json.dumps({'phase':action,'status':receipt.get('status'),'image_id':receipt.get('image_id'),
                          'recorded_utc':receipt.get('recorded_utc'),'root':remote},ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['assemble','upload','build','prepare','apply','verify','fetch'])
    args=parser.parse_args()
    {'assemble':assemble,'upload':upload}.get(args.action,lambda:phase(args.action))()
