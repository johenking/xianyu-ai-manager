#!/usr/bin/env python3
"""Read-only deployment follow-up: anonymous runtime counters and public assets."""
from __future__ import annotations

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

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / 'outputs/delivery-ai-reliability-20260916/completion-20260916'

REMOTE = r'''
import hashlib,json,subprocess
from pathlib import Path
root=Path(ROOT)
deployed=json.loads((root/'DEPLOYED.json').read_text())
assert deployed['status']=='PASS'
current=json.loads(subprocess.check_output(['docker','inspect','app-a-cloud-app-a-1']))[0]
assert current['Id']==deployed['container_id'] and current['Image']==deployed['image_id']
code=r"""
import hashlib,json,os,sqlite3,urllib.request
from pathlib import Path
db=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
states={n:dict(db.execute('SELECT state,COUNT(*) FROM '+n+' GROUP BY state').fetchall()) for n in ['reply_recovery_jobs','reply_recovery_segments']}
result={'schema':db.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0],
 'accounts':db.execute('SELECT COUNT(*) FROM cookies').fetchone()[0],
 'ai_enabled':db.execute('SELECT COUNT(*) FROM ai_reply_settings WHERE ai_enabled=1').fetchone()[0],
 'fixed_reply_enabled':db.execute('SELECT COUNT(*) FROM default_replies WHERE enabled=1').fetchone()[0],
 'session_states':dict(db.execute('SELECT state,COUNT(*) FROM account_session_refresh_status GROUP BY state').fetchall()),
 'recovery_states':states,
 'recovery_jobs_before_release':db.execute('SELECT COUNT(*) FROM reply_recovery_jobs WHERE created_at < ?', (RELEASE_TIME,)).fetchone()[0],
 'quick_check':db.execute('PRAGMA quick_check').fetchone()[0],
 'ready':json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=4))}
db.close();print(json.dumps(result))
"""
from datetime import datetime
started=current['State']['StartedAt']
release_time=datetime.fromisoformat(started.replace('Z','+00:00')).timestamp()
p=subprocess.run(['docker','exec','-i','-w','/app','app-a-cloud-app-a-1','python3','-'],
 input=('RELEASE_TIME='+repr(release_time)+'\n'+code).encode(),capture_output=True,timeout=45)
assert p.returncode==0,'runtime counters unavailable: '+p.stderr.decode(errors='replace')[-1200:]
report=json.loads(p.stdout)
logs=subprocess.run(['docker','logs','--since',started,'app-a-cloud-app-a-1'],capture_output=True,timeout=30)
assert logs.returncode==0
text=(logs.stdout+logs.stderr).decode(errors='replace');lines=text.splitlines()
report.update({'container_id':current['Id'],'image_id':current['Image'],'started_at':started,
 'restarts':current['RestartCount'],'oom_killed':current['State']['OOMKilled'],
 'log_window_start':started,'log_lines':len(lines),
 'heartbeat_lines':sum('心跳' in line for line in lines),
 'error_lines':sum(' | ERROR ' in line or ' | CRITICAL ' in line for line in lines),
 'traceback_lines':sum('Traceback (most recent call last)' in line for line in lines),
 'recovery_error_lines':sum('AI_REPLY_RECOVERY' in line and ('error' in line.lower() or 'failed' in line.lower()) for line in lines)})
print(json.dumps(report))
'''


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalized_public_index(data: bytes) -> tuple[bytes, int]:
    # CDN 只允许追加已知统计标签；原始摘要保留，任何其余内容差异仍失败。
    text, removed = re.subn(
        r'<script\b(?=[^>]*src="https://static\.cloudflareinsights\.com/beacon\.min\.js/[^\"]+")'
        r'(?=[^>]*data-cf-beacon=)[^>]*></script>\n?', '', data.decode(), count=1,
    )
    return text.encode(), removed


def fetch(url: str) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers={'Cache-Control': 'no-cache', 'User-Agent': 'ReliabilityReadOnlyVerification/1'})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def main() -> None:
    pointer = json.loads((UNIT / 'release-current.json').read_text())
    local_root = Path(pointer['root'])
    manifest = json.loads((local_root / 'release.json').read_text())
    spec = importlib.util.spec_from_file_location('live_verify_connection', ROOT / 'ops/settlement_workspace_prepare.py')
    connection = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(connection)
    result = subprocess.run(connection.ssh_command() + ['sudo -n python3 -'],
                            input=('ROOT=' + repr(pointer['remote_root']) + '\n' + REMOTE).encode(),
                            capture_output=True, timeout=90)
    if result.returncode:
        raise RuntimeError('read-only post-deployment probe failed: ' + result.stderr.decode(errors='replace')[-900:])
    runtime = json.loads(result.stdout)
    generations = json.loads((UNIT / 'production/static/.asset-generations.json').read_text())['generations']
    assets = list(generations[0])
    expected = manifest['baseline']['full_inventory']
    public = {}
    for domain in ('xianyu.cxywjx.top', 'xianyu-cloud.cxywjx.top'):
        status, index = fetch('https://' + domain + '/')
        ready_status, ready_data = fetch('https://' + domain + '/health/ready')
        unauthorized_status, _ = fetch('https://' + domain + '/api/settlements/bootstrap')
        def check_asset(name):
            code, data = fetch('https://' + domain + '/' + name)
            return name, {'status': code, 'sha256': sha(data), 'matches': code == 200 and sha(data) == expected['static/' + name]}
        with ThreadPoolExecutor(max_workers=4) as pool:
            checked = dict(pool.map(check_asset, assets))
        readiness = json.loads(ready_data)
        normalized_index, injected = normalized_public_index(index)
        public[domain] = {
            'index_status': status, 'index_sha256': sha(index),
            'normalized_index_sha256': sha(normalized_index),
            'cloudflare_analytics_injected': injected == 1,
            'index_matches': status == 200 and sha(normalized_index) == expected['static/index.html'],
            'readiness_status': ready_status, 'readiness': readiness,
            'anonymous_settlement_status': unauthorized_status,
            'assets': checked,
        }
    checks = {
        'healthy_schema': runtime['schema'] == '2026091602' and runtime['ready']['status'] == 'ready',
        'no_restart_or_oom': runtime['restarts'] == 0 and not runtime['oom_killed'],
        'no_historical_recovery_backfill': runtime['recovery_jobs_before_release'] == 0,
        'database_integrity': runtime['quick_check'] == 'ok',
        'both_public_entries': all(v['index_matches'] for v in public.values()),
        'both_public_ready': all(v['readiness_status'] == 200 and v['readiness']['migration_version'] == '2026091602' for v in public.values()),
        'all_public_assets_unchanged': all(a['matches'] for v in public.values() for a in v['assets'].values()),
        'anonymous_access_blocked': all(v['anonymous_settlement_status'] == 401 for v in public.values()),
    }
    receipt = {'status': 'PASS' if all(checks.values()) else 'FAIL',
               'recorded_utc': datetime.now(timezone.utc).isoformat(), 'checks': checks,
               'runtime': runtime, 'public': public,
               'scope': 'read-only health, compatibility, anonymous counters and public resource hashes; not buyer-latency benchmarking'}
    destination = UNIT / 'post-release'
    destination.mkdir(exist_ok=True)
    name = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.json'
    (destination / name).write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    (UNIT / 'LIVE_VERIFIED.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': receipt['status'], 'recorded_utc': receipt['recorded_utc'], 'runtime': runtime,
                      'domains': len(public), 'checked_public_assets': sum(len(v['assets']) for v in public.values()),
                      'failed_checks': [k for k, v in checks.items() if not v]}, ensure_ascii=False))
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
