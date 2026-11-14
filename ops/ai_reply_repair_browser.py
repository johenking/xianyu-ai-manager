#!/usr/bin/env python3
"""在无网络、无生产数据挂载的浏览器容器中验收最终静态构建。"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shlex
import subprocess
import tarfile

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'outputs/ai-reply-repair-20260915'

REMOTE = r'''
import hashlib,json,subprocess
from pathlib import Path
root=Path(ROOT);config=json.loads((root/'config.json').read_text())
static=Path(config['static']);out=root/'results';out.mkdir(mode=0o700)
for name,value in config['hashes'].items():
 assert hashlib.sha256((static/name).read_bytes()).hexdigest()==value,'静态构建已变化'
name=root.name
args=['docker','run','--rm','--name',name,'--label','reply-ui='+name,'--network','none','--cpus','.75','--memory','1g','--pids-limit','256','--shm-size','128m',
 '--mount','type=bind,source='+str(root)+',target=/qa,readonly',
 '--mount','type=bind,source='+str(static)+',target=/static,readonly',
 '--mount','type=bind,source='+str(out)+',target=/output',
 '-e','PYTHONDONTWRITEBYTECODE=1','--entrypoint','python3',config['image'],
 '/qa/verify_ai_reply_repair_ui.py','--static-dir','/static','--output','/output','--reply-only']
try:
 with (root/'browser.log').open('xb') as log:
  try:code=subprocess.run(args,stdout=log,stderr=subprocess.STDOUT,timeout=210).returncode
  except subprocess.TimeoutExpired:code=124
finally:
 value=subprocess.run(['docker','inspect',name],capture_output=True)
 if value.returncode==0:
  inspected=json.loads(value.stdout)[0];assert inspected['Config']['Labels'].get('reply-ui')==name
  subprocess.run(['docker','rm','-f','-v',name],check=True,capture_output=True)
(root/'receipt.json').write_text(json.dumps({'exit_code':code,'synthetic_only':True,'network':'none','production_mounts':False}))
print((root/'browser.log').read_text()[-10000:])
print(json.dumps({'exit_code':code,'result_files':[p.relative_to(root).as_posix() for p in out.rglob('*') if p.is_file()]}))
raise SystemExit(code)
'''


def main():
    spec = importlib.util.spec_from_file_location('browser_connection', PROJECT / 'ops/ai_reply_repair_prepare.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    identifier = 'reply-ui-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    local = ROOT / 'browser' / identifier
    local.mkdir(parents=True)
    front = json.loads((ROOT / 'frontend/cloud-location.json').read_text())['path']
    remote = front + '/' + identifier
    static = ROOT / 'frontend/cloud-checks-navigation-result/static'
    active = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    hashes = {name: hashlib.sha256((static / name).read_bytes()).hexdigest() for name in ['index.html'] + active}
    baseline = json.loads((ROOT / 'production-baseline.json').read_text())
    config = {'static': front + '/static', 'image': baseline['runtime']['image_id'], 'hashes': hashes}
    (local / 'config.json').write_text(json.dumps(config, indent=2) + '\n')
    with tarfile.open(local / 'bundle.tgz', 'w:gz') as archive:
        for name in ['verify_ai_reply_repair_ui.py', 'verify_item_knowledge_restore_ui.py']:
            archive.add(PROJECT / 'ops' / name, arcname=name, recursive=False)
        archive.add(local / 'config.json', arcname='config.json', recursive=False)
    extract = "import io,pathlib,sys,tarfile;root=pathlib.Path(" + repr(remote) + ");root.mkdir(mode=0o700);t=tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read()),mode='r:gz');assert all(m.isfile() and '/' not in m.name for m in t.getmembers());t.extractall(root,filter='data')"
    upload = subprocess.run(module.ssh_command() + ['python3 -c ' + shlex.quote(extract)], input=(local / 'bundle.tgz').read_bytes(), capture_output=True, timeout=30)
    assert upload.returncode == 0, '浏览器验收文件上传失败'
    with (local / 'remote.log').open('xb') as log:
        result = subprocess.run(module.ssh_command() + ['sudo -n python3 -'], input=('ROOT=' + repr(remote) + '\n' + REMOTE).encode(),
                                stdout=log, stderr=subprocess.STDOUT, timeout=250)
    (local / 'remote.json').write_text(json.dumps({'exit_code': result.returncode, 'remote': remote}) + '\n')
    print((local / 'remote.log').read_text()[-11000:], flush=True)
    download = subprocess.run(module.ssh_command() + ['sudo -n tar -C ' + shlex.quote(remote) + ' -czf - results receipt.json browser.log'], capture_output=True, timeout=45)
    assert download.returncode == 0, '浏览器结果读取失败'
    with tarfile.open(fileobj=io.BytesIO(download.stdout), mode='r:gz') as archive:
        archive.extractall(local, filter='data')
    (ROOT / 'browser-current.json').write_text(json.dumps({'path': str(local), 'exit_code': result.returncode}) + '\n')
    if result.returncode:
        raise SystemExit(result.returncode)
    print(json.dumps({'status': 'PASS', 'path': str(local)}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
