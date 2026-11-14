#!/usr/bin/env python3
"""捕获回复修复发布基线；生产只读，只保存源码、静态资源及脱敏聚合。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess

PROJECT = Path(__file__).resolve().parents[1]
UNIT = PROJECT / 'outputs/ai-reply-repair-20260915'


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write('\n')


def ssh_command() -> list[str]:
    spec = importlib.util.spec_from_file_location('repair_connection', PROJECT / 'ops/settlement_workspace_prepare.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ssh_command()


CONTAINER_SOURCE = r'''
import collections,hashlib,json,sqlite3,time,urllib.request
from pathlib import Path
root=Path('/app')
paths=list(root.glob('*.py'))
for folder in ['services','utils','api']:
 p=root/folder
 if p.is_dir(): paths.extend(p.rglob('*.py'))
paths=[p for p in paths if not p.is_symlink() and '__pycache__' not in p.parts]
manifest=json.loads((root/'static/.asset-generations.json').read_text())
assets=list(dict.fromkeys(name for generation in manifest['generations'] for name in generation))
paths += [root/'static/index.html',root/'static/.asset-generations.json']
for name in assets:
 p=root/'static'/name
 assert p.resolve().is_relative_to(root/'static') and p.is_file(), '静态代际资源缺失'
 paths.append(p)
sources={p.relative_to(root).as_posix():p.read_text() for p in paths}
hashes={n:hashlib.sha256(v.encode()).hexdigest() for n,v in sources.items()}
db=sqlite3.connect('file:/app/data/xianyu_data.db?mode=ro',uri=True,timeout=3)
db.execute('PRAGMA query_only=ON')
deadline=time.monotonic()+10
db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
db.execute('BEGIN')
def fingerprint(table):
 rows=db.execute('SELECT * FROM '+table+' ORDER BY 1').fetchall()
 return hashlib.sha256(json.dumps(rows,sort_keys=True,default=str).encode()).hexdigest()
settings={name:fingerprint(name) for name in ['ai_reply_settings','default_replies','ai_provider_profiles','system_settings']}
states=dict(db.execute('SELECT state,COUNT(*) FROM account_session_refresh_status GROUP BY state'))
flags={'accounts':db.execute('SELECT COUNT(*) FROM cookies').fetchone()[0],
       'ai_enabled':db.execute('SELECT COUNT(*) FROM ai_reply_settings WHERE ai_enabled=1').fetchone()[0],
       'fixed_reply_enabled':db.execute('SELECT COUNT(*) FROM default_replies WHERE enabled=1').fetchone()[0]}
db.close()
with urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8) as response:
 ready=json.load(response)
print(json.dumps({'sources':sources,'hashes':hashes,'active_assets':manifest['generations'][0],
 'settings_sha256':settings,'session_states':states,'flags':flags,'ready':ready},ensure_ascii=False))
'''

REMOTE_SOURCE = r'''
import hashlib,json,re,subprocess
from pathlib import Path
from datetime import datetime,timezone
def run(args,data=None):
 p=subprocess.run(args,input=data,capture_output=True,timeout=35)
 assert p.returncode==0,'只读子命令失败'
 return p.stdout
container='app-a-cloud-app-a-1'
i=json.loads(run(['docker','inspect',container]))[0]
value=json.loads(run(['docker','exec','-i','-w','/app',container,'python3','-'],PAYLOAD.encode()))
manifest=(Path('/opt/app-suite-cloud/releases/cutover-20260827')/'manifest.env').read_text()
persistent=re.findall(r'^APP_A_IMAGE=(.*)$',manifest,re.M)
assert len(persistent)==1,'持久镜像登记不唯一'
image=json.loads(run(['docker','image','inspect',persistent[0]]))[0]
value['runtime']={'image':i['Config']['Image'],'image_id':i['Image'],'container_id':i['Id'],
 'started_at':i['State']['StartedAt'],'health':i['State'].get('Health',{}).get('Status'),
 'restarts':i['RestartCount'],'persistent_image':persistent[0],'persistent_image_id':image['Id'],
 'environment_sha256':hashlib.sha256(json.dumps(sorted(i['Config']['Env'])).encode()).hexdigest(),
 'mounts_sha256':hashlib.sha256(json.dumps(sorted(i['Mounts'],key=lambda m:m['Destination']),sort_keys=True).encode()).hexdigest()}
value['recorded_utc']=datetime.now(timezone.utc).isoformat()
print(json.dumps(value,ensure_ascii=False))
'''


def baseline() -> None:
    if (UNIT / 'production-baseline.json').exists():
        raise RuntimeError('已捕获基线，请读取原记录，不重复创建')
    current = json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text())
    print('正在捕获生产源码与静态基线', flush=True)
    try:
        result = subprocess.run(ssh_command() + ['sudo -n python3 -'],
                                input=('PAYLOAD=' + repr(CONTAINER_SOURCE) + '\n' + REMOTE_SOURCE).encode(),
                                capture_output=True, timeout=75)
    except subprocess.TimeoutExpired:
        save(UNIT / ('baseline-failure-' + datetime.now(timezone.utc).strftime('%H%M%S') + '.json'), {'error': 'ssh_timeout'})
        raise RuntimeError('只读生产基线读取超时') from None
    if result.returncode:
        save(UNIT / ('baseline-failure-' + datetime.now(timezone.utc).strftime('%H%M%S') + '.json'),
             {'error': 'ssh_read_failed', 'exit_code': result.returncode})
        raise RuntimeError('只读生产基线读取失败；未改动生产')
    value = json.loads(result.stdout)
    sources = value.pop('sources')
    if value['hashes']['static/index.html'] != current['index_sha256']:
        save(UNIT / 'frontend-drift.json', {'expected': current['index_sha256'], 'actual': value['hashes']['static/index.html']})
        raise RuntimeError('前端发布登记与现场不一致，需先核对新来源')
    for name, text in sources.items():
        path = UNIT / 'production' / name
        if not path.resolve().is_relative_to((UNIT / 'production').resolve()):
            raise RuntimeError('源码路径非法')
        data = text.encode()
        assert sha(data) == value['hashes'][name], '源码传输哈希不一致'
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            assert path.read_bytes() == data, '已有原件不匹配'
        else:
            path.write_bytes(data)
    value['frontend_release_record'] = current
    value['production_writes'] = False
    save(UNIT / 'production-baseline.json', value)
    print(json.dumps({'status': 'BASELINE_SAVED', 'runtime': value['runtime'],
                      'flags': value['flags'], 'session_states': value['session_states'],
                      'ready': value['ready'], 'files': len(value['hashes'])}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['baseline'])
    options = parser.parse_args()
    baseline()
