#!/usr/bin/env python3
"""只读复核已发布版本；保留原始部署回执，不重新加载应用。"""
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
import hashlib,importlib.util,json,sys,urllib.request
from pathlib import Path
sys.dont_write_bytecode=True
root=Path(REMOTE_ROOT)
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
for name,expected in EXPECTED.items():
    assert sha(root/name)==expected,'frozen receipt/source changed: '+name
spec=importlib.util.spec_from_file_location('readonly_release_review',root/'release.py')
driver=importlib.util.module_from_spec(spec);spec.loader.exec_module(driver)
captured={}
def capture_only(path,value,mode=0o600):
    assert path==root/'DEPLOYED.json','unexpected write request'
    captured['verification']=value
driver.save=capture_only
original=sha(root/'DEPLOYED.json')
error=None
try:
    driver.verify(root)
except Exception as exc:
    error={'type':type(exc).__name__,'message':str(exc)[:350]}
assert sha(root/'DEPLOYED.json')==original,'original receipt changed'
manifest,support,runtime=driver.load_bundle(root)
prepared=json.loads((root/'PREPARED.json').read_text())
baseline=json.loads((root/'DEPLOYED.json').read_text())
verification=captured.get('verification')
assert verification is not None,'no readonly verification result'
backup_code=r"""
import json,os,sqlite3
from pathlib import Path
path=Path(BACKUP)
assert path.is_file()
db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
check=db.execute('PRAGMA quick_check').fetchone()[0];db.close()
print(json.dumps({'exists':True,'bytes':path.stat().st_size,'mode':oct(path.stat().st_mode&0o777),'quick_check':check}))
"""
backup=json.loads(support.run(['docker','exec','-i','-w','/app',driver.CONTAINER,'python3','-'],
    data=('BACKUP='+repr(prepared['database_backup'])+'\n'+backup_code).encode(),timeout=45))
loopback=json.load(urllib.request.urlopen('http://127.0.0.1:18091/health/ready',timeout=5))
checks={
    'same_successful_instance':verification['container_id']==baseline['container_id'] and verification['started_at']==baseline['started_at'],
    'original_deploy_receipt_preserved':sha(root/'DEPLOYED.json')==original,
    'backup_intact':backup['bytes']==prepared['backup_info']['bytes'] and backup['mode']=='0o600' and backup['quick_check']=='ok',
    'loopback_ready':loopback.get('status')=='ready' and loopback.get('migration_version')=='2026091602',
    'live_release_checks':verification['status']=='PASS',
}
print(json.dumps({'status':'PASS' if all(checks.values()) else 'FAIL','checks':checks,
    'verification':verification,'backup':backup,'loopback':loopback,'error':error,
    'production_mutations':0,'reload_commands':0,'original_deployed_sha256':original}))
'''


def main() -> None:
    pointer = json.loads((UNIT / 'release-current.json').read_text())
    release = Path(pointer['root'])
    names = ('release.py', 'support.py', 'runtime_support.py', 'release.json',
             'BUILD.json', 'PREPARED.json', 'DEPLOYED.json', 'ATTEMPT.json', 'RELOAD.json')
    expected = {name: hashlib.sha256((release / name).read_bytes()).hexdigest() for name in names}
    spec = importlib.util.spec_from_file_location('closeout_connection', ROOT / 'ops/settlement_workspace_prepare.py')
    connection = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(connection)
    payload = 'REMOTE_ROOT=' + repr(pointer['remote_root']) + '\nEXPECTED=' + repr(expected) + '\n' + REMOTE
    result = subprocess.run(connection.ssh_command() + ['sudo -n python3 -'],
                            input=payload.encode(), capture_output=True, timeout=150)
    directory = UNIT / 'post-release'
    directory.mkdir(exist_ok=True)
    name = 'closeout-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    if result.returncode:
        failure = {'status': 'FAIL', 'exit_code': result.returncode,
                   'error_type': 'read_only_probe_failed', 'stderr_sha256': hashlib.sha256(result.stderr).hexdigest()}
        (directory / (name + '.json')).write_text(json.dumps(failure, indent=2) + '\n')
        raise RuntimeError('只读收尾探针未成功：' + result.stderr.decode(errors='replace')[-900:])
    receipt = json.loads(result.stdout)
    receipt['recorded_utc'] = datetime.now(timezone.utc).isoformat()
    receipt['frozen_files_sha256'] = expected
    (directory / (name + '.json')).write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    (UNIT / 'CLOSEOUT_LIVE.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': receipt['status'], 'recorded_utc': receipt['recorded_utc'],
                      'checks': receipt['checks'], 'live_checks': receipt['verification']['checks'],
                      'backup': receipt['backup'], 'reload_commands': 0}, ensure_ascii=False))
    if receipt['status'] != 'PASS':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
