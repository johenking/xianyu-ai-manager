#!/usr/bin/env python3
"""只读核对已发布回复修复的运行身份、自然回执和两个公网入口。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
UNIT = PROJECT / 'outputs/ai-reply-repair-20260915'

REMOTE = r"""
from collections import Counter
import importlib.util,json,subprocess,threading,time,urllib.error,urllib.request
from pathlib import Path
from types import SimpleNamespace
root=Path(ROOT)
spec=importlib.util.spec_from_file_location('verified_release',root/'release.py');r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
m,s,h=r.load(root);built=json.loads((root/'BUILD.json').read_text());deployed=json.loads((root/'DEPLOYED.json').read_text());prepared=json.loads((root/'PREPARED.json').read_text())
current=s.inspect('app-a-cloud-app-a-1');assert current['Image']==built['image_id'];assert current['State']['StartedAt']==deployed['started_at']
report=r.report(s)
checks={'same_image':current['Image']==built['image_id'],'same_process_start':current['State']['StartedAt']==deployed['started_at'],
 'healthy':current['State']['Health']['Status']=='healthy','restart_zero':current['RestartCount']==0,
 'ready':report['health']['status']=='ready','migration':report['schema']=='2026091502',
 'account_policies':report['policies']==prepared['report']['policies'],
 'runtime_files':r.inventory(s,h)==built['candidate_inventory'],
 'runtime_settings':h.runtime_signature(current)==prepared['runtime'],
 'other_services':h.other_services()==prepared['other_services'],
 'rollback_image':s.inspect(built['rollback_image'])['Id']==built['rollback_image_id']}
probe=r'''import json,os,sqlite3,threading,urllib.request,urllib.error
from pathlib import Path
from types import SimpleNamespace
from services.ai_reply_policy import repair_enabled
p=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve();db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=5);db.execute('PRAGMA query_only=ON');db.execute('BEGIN');adapter=SimpleNamespace(conn=db,lock=threading.RLock())
rows=db.execute('SELECT id FROM cookies').fetchall();enabled=sum(repair_enabled(row[0],adapter) for row in rows)
jobs=[{'state':row[0],'stage':row[1],'reason':row[2],'count':row[3]} for row in db.execute('SELECT state,stage,reason,COUNT(*) FROM ai_reply_jobs GROUP BY state,stage,reason')]
try:urllib.request.urlopen('http://127.0.0.1:8080/api/ai-replies/processing?cookie_id=anonymous-probe',timeout=5);status=200
except urllib.error.HTTPError as exc:status=exc.code
db.close();print(json.dumps({'enabled_accounts':enabled,'account_count':len(rows),'jobs':jobs,'anonymous_endpoint':status}))'''
business=json.loads(s.run(['docker','exec','-i','-w','/app','app-a-cloud-app-a-1','python3','-'],data=probe.encode()))
checks['single_account_rollout']=business['enabled_accounts']==1
checks['anonymous_denied']=business['anonymous_endpoint']==401
process=subprocess.run(['docker','logs','--since',deployed['started_at'],'--tail','12000','app-a-cloud-app-a-1'],capture_output=True,timeout=15)
assert process.returncode==0
lines=(process.stdout+process.stderr).decode(errors='replace').splitlines();levels=Counter()
for line in lines:
 for level in ['ERROR','CRITICAL','Traceback']:
  if level in line:levels[level]+=1
heartbeat=sum('心跳响应' in line and 'ERROR' not in line for line in lines)
out={'status':'PASS' if all(checks.values()) else 'FAIL','at':time.time(),'checks':checks,
 'runtime':{'image':current['Config']['Image'],'image_id':current['Image'],'started_at':current['State']['StartedAt'],'restarts':current['RestartCount']},
 'business':business,'session_states':report['account_states'],
 'logs':{'since':deployed['started_at'],'rows':len(lines),'limit':12000,'possibly_truncated':len(lines)>=12000,'level_counts':dict(levels),'normal_heartbeat_response_lines':heartbeat},
 'production_writes':False}
print(json.dumps(out))
"""


def normalize_html(text: str) -> str:
    text = re.sub(r'<script\b[^>]*\bsrc=["\']https://static\.cloudflareinsights\.com/beacon\.min\.js[^"\']*["\'][^>]*>.*?</script>', '', text, flags=re.S)
    return re.sub(r'>\s+<', '><', text).strip()


def fetch(url: str):
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (XianyuManager Release Verification)', 'Cache-Control': 'no-cache'})
    try:
        with urllib.request.urlopen(request, timeout=18) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b''
    except (OSError, TimeoutError):
        return 0, b''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', default='post-enable')
    args = parser.parse_args()
    assert re.fullmatch(r'[a-z0-9-]{1,50}', args.phase)
    current = json.loads((UNIT / 'candidate-current.json').read_text())
    root = Path(current['path'])
    assert (root / 'CANARY.json').exists(), '单账号尚未启用，不能伪造上线后观察'
    output = UNIT / ('verification-' + args.phase + '-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    output.mkdir(exist_ok=False)
    spec = importlib.util.spec_from_file_location('postverify_connection', PROJECT / 'ops/ai_reply_repair_prepare.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = subprocess.run(module.ssh_command() + ['sudo -n python3 -'], input=('ROOT=' + repr(current['remote']) + '\n' + REMOTE).encode(),
                            capture_output=True, timeout=75)
    assert result.returncode == 0, '线上只读核验未完成'
    live = json.loads(result.stdout)
    (output / 'live.json').write_text(json.dumps(live, ensure_ascii=False, indent=2) + '\n')
    static = root / 'candidate/static'
    assets = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    public = []
    for host in ['xianyu.cxywjx.top', 'xianyu-cloud.cxywjx.top']:
        base = 'https://' + host
        ready_status, ready_data = fetch(base + '/health/ready')
        try:
            ready = json.loads(ready_data)
        except (ValueError, TypeError):
            ready = {}
        status, page = fetch(base + '/')
        index_match = status == 200 and normalize_html(page.decode(errors='replace')) == normalize_html((static / 'index.html').read_text())
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda name: fetch(base + '/static/' + name), assets))
        comparisons = {name: {'http_status': code, 'matches': code == 200 and hashlib.sha256(data).hexdigest() == hashlib.sha256((static / name).read_bytes()).hexdigest()}
                       for name, (code, data) in zip(assets, results)}
        anonymous_status, _ = fetch(base + '/api/ai-replies/processing?cookie_id=anonymous-probe')
        checks = {'ready': ready_status == 200 and ready.get('status') == 'ready' and ready.get('migration_version') == '2026091502',
                  'index': index_match, 'assets': all(row['matches'] for row in comparisons.values()), 'anonymous_denied': anonymous_status == 401}
        public.append({'host': host, 'status': 'PASS' if all(checks.values()) else 'FAIL', 'checks': checks,
                       'readiness_http_status': ready_status, 'asset_count': len(assets), 'assets': comparisons,
                       'anonymous_http_status': anonymous_status})
    (output / 'public.json').write_text(json.dumps(public, ensure_ascii=False, indent=2) + '\n')
    status = live['status'] == 'PASS' and all(value['status'] == 'PASS' for value in public)
    record = {'status': 'PASS' if status else 'FAIL', 'path': str(output), 'phase': args.phase}
    (UNIT / 'postverify-current.json').write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps({'status': record['status'], 'path': str(output), 'live': live,
                      'public': [{k: v for k, v in value.items() if k != 'assets'} for value in public]}, ensure_ascii=False), flush=True)
    if not status:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
