#!/usr/bin/env python3
"""Read-only production baseline for the conversation-quality release.

No application modules are imported remotely. Only selected source hashes,
schema/configuration counts and readiness results leave the running container.
Credentials, allow-list values and conversation content are never printed.
"""

from __future__ import annotations

import argparse
import concurrent.futures
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import urllib.error
import urllib.request


REMOTE_PROBE = r'''
import hashlib,json,os,pathlib,sqlite3,urllib.request
sources = ('ai_reply_engine.py','XianyuAutoAsync.py','support_handoff.py','schema_migrations.py')
result = {'source_sha256': {p:hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in sources}}
db_path = pathlib.Path(os.environ.get('DB_PATH') or 'data/xianyu_data.db').resolve()
conn = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)
conn.execute('PRAGMA query_only=ON')
result['sqlite_integrity'] = conn.execute('PRAGMA integrity_check').fetchone()[0]
result['migration'] = conn.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0]
result['support_context_columns'] = len(conn.execute('PRAGMA table_info(support_context)').fetchall())
columns = {row[1] for row in conn.execute('PRAGMA table_info(ai_reply_settings)')}
if 'ai_enabled' in columns:
    result['ai_configuration_count'],result['ai_enabled_count'] = conn.execute('SELECT COUNT(*),COALESCE(SUM(ai_enabled),0) FROM ai_reply_settings').fetchone()
elif 'enabled' in columns:
    result['ai_configuration_count'],result['ai_enabled_count'] = conn.execute('SELECT COUNT(*),COALESCE(SUM(enabled),0) FROM ai_reply_settings').fetchone()
else:
    result['ai_configuration_count'] = None
    result['configuration_schema_unrecognised'] = True
def allowlist(name):
    return {v.strip() for v in os.environ.get(name,'').split(',') if v.strip()}
order = allowlist('AI_REPLY_ORDER_CLOSURE_ACCOUNTS')
quota = allowlist('AI_REPLY_QUOTA_MEMORY_ACCOUNTS')
quality = allowlist('AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS')
result['allowlists'] = {'order_count':len(order),'quota_count':len(quota),'same_existing_targets':order==quota,'quality_count':len(quality)}
mode = os.environ.get('AI_REPLY_CONVERSATION_QUALITY_MODE','off').strip().lower()
result['quality_mode'] = mode if mode in ('off','shadow','on') else 'invalid'
try:
    with urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8) as response:
        body=json.load(response)
        result['container_readiness']={'http_status':response.status,'status':body.get('status'),'ready':body.get('ready')}
except Exception as exc:
    result['container_readiness']={'error_type':type(exc).__name__}
conn.close()
print(json.dumps(result,sort_keys=True))
'''


def readiness(url: str) -> dict:
    request = urllib.request.Request(url, headers={'User-Agent': 'XianyuQualityVerification/1.0'})
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            body = json.load(response)
            return {'http_status': response.status, 'status': body.get('status'), 'ready': body.get('ready')}
    except urllib.error.HTTPError as exc:
        return {'http_status': exc.code, 'error_type': type(exc).__name__}
    except Exception as exc:
        return {'error_type': type(exc).__name__}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ssh-config', type=Path, required=True)
    parser.add_argument('--host', default='app-suite-candidate')
    parser.add_argument('--container', default='app-a-cloud-app-a-1')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    ssh = ['ssh', '-F', str(args.ssh_config), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', args.host]

    def remote(argv: list[str], timeout: int = 30) -> str:
        # argv is shell-quoted once for the SSH remote POSIX shell.
        result = subprocess.run([*ssh, shlex.join(argv)], capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            # Neither SSH stderr nor arbitrary container output enters the report.
            raise RuntimeError(f'remote command failed (exit {result.returncode})')
        return result.stdout

    result = {'observed_at_utc': datetime.now(timezone.utc).isoformat(), 'production_writes': False}
    try:
        raw = remote(['sudo', '-n', 'docker', 'inspect', '--format', '{{json .Config.Image}} {{json .State.Status}} {{json .State.Health.Status}} {{json .RestartCount}}', args.container])
        parts = shlex.split(raw)
        result['runtime'] = dict(zip(('image', 'state', 'health', 'restart_count'), parts))
        result.update(json.loads(remote(['sudo', '-n', 'docker', 'exec', args.container, 'python', '-c', REMOTE_PROBE])))
    except Exception as exc:
        result['remote_probe_error'] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
    urls = [f'https://{host}/health/ready' for host in ('xianyu.cxywjx.top', 'xianyu-cloud.cxywjx.top')]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        result['public_readiness_from_mac'] = dict(zip(urls, executor.map(readiness, urls)))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    args.output.chmod(0o600)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int('remote_probe_error' in result)


if __name__ == '__main__':
    raise SystemExit(main())
