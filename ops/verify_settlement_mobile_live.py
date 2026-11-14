#!/usr/bin/env python3
"""只读复核手机优化期间的线上静态入口和容器连续性，不读取业务数据。"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'outputs/settlement-mobile-20260915'


def main() -> int:
    before = json.loads((ROOT / 'baseline.json').read_text())
    target = ROOT / ('live-final-' + datetime.now(timezone.utc).strftime('%H%M%S') + '.json')
    spec = importlib.util.spec_from_file_location('mobile_connection', PROJECT / 'ops/settlement_workspace_prepare.py')
    connection = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(connection)
    code = '''import hashlib,json,re,subprocess
from pathlib import Path
def run(args):
 p=subprocess.run(args,capture_output=True,timeout=30)
 assert p.returncode==0,'remote_read_failed'
 return p.stdout
i=json.loads(run(['sudo','-n','docker','inspect','app-a-cloud-app-a-1']))[0]
env=Path('/opt/app-suite-cloud/releases/cutover-20260827/manifest.env').read_text()
image=re.findall(r'^APP_A_IMAGE=(.*)$',env,re.M)[0]
p=json.loads(run(['sudo','-n','docker','image','inspect',image]))[0]
inner="""import hashlib,json
from pathlib import Path
p=Path('/app/static')
text={n:(p/n).read_text() for n in ['index.html','.asset-generations.json']}
active=json.loads(text['.asset-generations.json'])['generations'][0]
assert all(n.startswith('assets/') and '..' not in Path(n).parts for n in active)
names=['index.html','.asset-generations.json']+active
print(json.dumps({'static':text,'hashes':{n:hashlib.sha256((p/n).read_bytes()).hexdigest() for n in names},'active_assets':active}))
"""
s=json.loads(run(['sudo','-n','docker','exec','app-a-cloud-app-a-1','python3','-c',inner]))
print(json.dumps({'runtime_image':i['Config']['Image'],'runtime_image_id':i['Image'],
 'container_id':i['Id'],'started_at':i['State']['StartedAt'],'restarts':i['RestartCount'],
 'health':i['State'].get('Health',{}).get('Status'),'persistent_image':image,
 'persistent_image_id':p['Id'],**s}))
'''
    result = subprocess.run(connection.ssh_command() + ['python3 -'], input=code.encode(), capture_output=True, timeout=80)
    if result.returncode:
        raise RuntimeError('只读线上核验失败：' + result.stderr.decode(errors='replace')[-400:])
    after = json.loads(result.stdout)
    checks = {name: before['live'][name] == after[name] for name in (
        'runtime_image', 'runtime_image_id', 'container_id', 'started_at', 'restarts',
        'persistent_image', 'persistent_image_id', 'hashes', 'active_assets',
    )}
    checks['healthy'] = after['health'] == 'healthy'
    checks['release_registry'] = json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text()) == before['registry']
    public = []
    for domain in ['https://xianyu.cxywjx.top', 'https://xianyu-cloud.cxywjx.top']:
        def fetch(path):
            request = urllib.request.Request(domain + path, headers={'User-Agent': 'Mozilla/5.0', 'Cache-Control': 'no-cache'})
            with urllib.request.urlopen(request, timeout=20) as response:
                assert response.status == 200
                return response.read()
        ready = json.loads(fetch('/health/ready'))
        html = fetch('/').decode()
        expected_ready = next(row for row in before['public'] if row['domain'] == domain)
        valid = ready['status'] == 'ready' and ready['migration_version'] == expected_ready['migration_version']
        for url in re.findall(r'(?:src|href)="([^"]+\.(?:js|css))"', after['static']['index.html']):
            valid = valid and url in html
            valid = valid and hashlib.sha256(fetch(url)).hexdigest() == after['hashes'][url.removeprefix('/static/')]
        public.append({'domain': domain, 'status': ready['status'], 'migration_version': ready['migration_version'], 'entry_hashes_match': valid})
        checks[domain] = valid
    report = {'status': 'PASS' if all(checks.values()) else 'DRIFT', 'recorded_utc': datetime.now(timezone.utc).isoformat(),
              'production_writes': False, 'checks': checks, 'public': public,
              'runtime': {name: after[name] for name in ('runtime_image', 'runtime_image_id', 'persistent_image',
                                                       'persistent_image_id', 'container_id', 'started_at', 'restarts', 'health')},
              'static_hashes': after['hashes']}
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'evidence': str(target), 'checks': len(checks)}, ensure_ascii=False), flush=True)
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
