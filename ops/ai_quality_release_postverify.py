#!/usr/bin/env python3
"""Read-only public asset, listener-log and rollout checks for this release."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import urllib.error
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'outputs/ai-conversation-quality-20260914/release-review/ai-quality-20260914T121845Z'
IMAGE = 'xianyu-ai-manager:ai-quality-20260914T121845Z'

REMOTE = r'''
import json,subprocess
container='app-a-cloud-app-a-1'
started=subprocess.check_output(['docker','inspect','--format','{{.State.StartedAt}}',container],text=True).strip()
logs=subprocess.run(['docker','logs','--since',started,container],capture_output=True,text=True,check=True)
lines=(logs.stdout+logs.stderr).splitlines()
result={'started_at':started,'log_line_count':len(lines),
 'heartbeat_log_lines':sum('心跳' in line for line in lines),
 'traceback_log_lines':sum('Traceback (most recent call last)' in line for line in lines),
 'error_log_lines':sum(' ERROR ' in line or 'ERROR:' in line or ' CRITICAL ' in line for line in lines)}
code=r"""
import hashlib,json,os,sqlite3
from pathlib import Path
from services.ai_conversation_state import quality_mode
current=sqlite3.connect('file:/app/data/xianyu_data.db?mode=ro',uri=True)
before=sqlite3.connect('file:/app/data/backups/pre-ai-quality-20260914T121845Z.sqlite3?mode=ro',uri=True)
sql='SELECT cookie_id,ai_enabled FROM ai_reply_settings ORDER BY cookie_id'
rows=current.execute(sql).fetchall()
assert rows==before.execute(sql).fetchall()
targets={v.strip() for v in os.environ.get('AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS','').split(',') if v.strip()}
order={v.strip() for v in os.environ.get('AI_REPLY_ORDER_CLOSURE_ACCOUNTS','').split(',') if v.strip()}
quota={v.strip() for v in os.environ.get('AI_REPLY_QUOTA_MEMORY_ACCOUNTS','').split(',') if v.strip()}
assert len(targets)==1 and targets==order==quota
assert all(quality_mode(c)=='shadow' if c in targets else quality_mode(c)=='off' for c,_ in rows)
print(json.dumps({'ai_configuration_count':len(rows),'ai_enabled_count':sum(bool(v) for _,v in rows),
 'account_ai_switches_unchanged':True,'quality_mode':'shadow','quality_target_count':len(targets),
 'quality_targets_equal_existing_whitelists':True,'other_accounts_quality_off':True,
 'origin_html_sha256':hashlib.sha256(Path('/app/static/index.html').read_bytes()).hexdigest()}))
"""
result.update(json.loads(subprocess.check_output(['docker','exec','-w','/app',container,'python3','-c',code],text=True)))
print(json.dumps(result))
'''


def fetch(url: str) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers={'User-Agent': 'XianyuReleaseVerification/1.0'})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        return exc.code, b''


def main() -> None:
    spec = json.loads((RUN / 'release.json').read_text())
    assert spec['candidate_image'] == IMAGE
    static = RUN / 'candidate/static'
    expected_html = (static / 'index.html').read_bytes()
    entries = re.findall(r'(?:src|href)="(/static/assets/[^"?]+)', expected_html.decode())
    generation = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    entries += ['/static/' + value for value in generation if Path(value).name.startswith('Keywords-')]
    public = {}
    for host in ('xianyu.cxywjx.top', 'xianyu-cloud.cxywjx.top'):
        code, html = fetch('https://' + host + '/')
        # Cloudflare injects its analytics beacon into otherwise unchanged HTML.
        # Permit only that observed script and whitespace between HTML tags;
        # text, attributes and application resource references must still match.
        normalized, beacon_count = re.subn(
            rb'<script\b(?=[^>]*\bsrc="https://static\.cloudflareinsights\.com/beacon\.min\.js/)[^>]*></script>',
            b'', html,
        )
        compact_html = lambda value: re.sub(rb'>\s+<', b'><', value).strip()
        assert code == 200 and beacon_count <= 1 and compact_html(normalized) == compact_html(expected_html), 'public HTML differs from release'
        assets = {}
        for relative in entries:
            status, body = fetch('https://' + host + relative)
            expected = (static / relative.removeprefix('/static/')).read_bytes()
            assert status == 200 and body == expected, 'public asset differs from release'
            assets[relative] = {'http_status': status, 'sha256': hashlib.sha256(body).hexdigest()}
        status, body = fetch('https://' + host + '/health/ready')
        ready = json.loads(body)
        assert status == 200 and ready.get('status') == 'ready'
        assert ready.get('migration_version') == '2026091403'
        auth_status, _ = fetch('https://' + host + '/ai-reply-feedback/candidates?cookie_id=release-auth-check')
        assert auth_status in (401, 403), 'feedback endpoint requires authentication'
        public[host] = {'ready_http_status': status, 'migration': ready['migration_version'],
                        'html_sha256': hashlib.sha256(html).hexdigest(),
                        'normalized_html_matches_candidate': True,
                        'normalized_html_sha256': hashlib.sha256(compact_html(normalized)).hexdigest(),
                        'cloudflare_analytics_scripts': beacon_count,
                        'assets': assets, 'unauthenticated_feedback_http_status': auth_status}
    ssh = ['ssh', '-F', '/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config',
           '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'app-suite-candidate']
    result = subprocess.run(ssh + [shlex.join(['sudo', '-n', 'python3', '-c', REMOTE])],
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, 'remote read-only verification failed'
    runtime = json.loads(result.stdout)
    assert runtime['origin_html_sha256'] == hashlib.sha256(expected_html).hexdigest()
    report = {'verified_at_utc': datetime.now(timezone.utc).isoformat(), 'image': IMAGE,
              'public': public, 'runtime': runtime, 'verification_only': True}
    target = RUN / 'public-and-listener-verification.json'
    with target.open('x') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')
    target.chmod(0o600)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
