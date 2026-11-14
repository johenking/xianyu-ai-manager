#!/usr/bin/env python3
"""只读核对两个公网入口、结算路由及本次发布的完整静态资源。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PROJECT = Path(__file__).resolve().parents[1]
DOMAINS = ('https://xianyu.cxywjx.top', 'https://xianyu-cloud.cxywjx.top')


def fetch(url):
    request = Request(url, headers={'Cache-Control': 'no-cache', 'User-Agent': 'SettlementReleaseVerification/1.0'})
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read()


def check_asset(domain, name, expected):
    try:
        status, data = fetch(domain + '/static/' + name)
        return {'path': name, 'status': status, 'sha256': hashlib.sha256(data).hexdigest(),
                'matches': status == 200 and hashlib.sha256(data).hexdigest() == expected}
    except Exception as error:
        return {'path': name, 'status': None, 'matches': False, 'error_type': type(error).__name__}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--retry-failed', action='store_true')
    args = parser.parse_args()
    state = json.loads((PROJECT / 'outputs/settlement-release-20260915/active-release.json').read_text())
    root = Path(state['root'])
    release = json.loads((root / 'release.json').read_text())
    static = root / 'candidate/static'
    generation = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    expected_index = hashlib.sha256((static / 'index.html').read_bytes()).hexdigest()
    expected = {name: hashlib.sha256((static / name).read_bytes()).hexdigest() for name in generation}
    previous = None
    if args.retry_failed:
        previous = json.loads((root / 'PUBLIC.json').read_text())
        assert previous['release_id'] == release['release_id']
        archived = root / 'PUBLIC-initial.json'
        if not archived.exists():
            archived.write_bytes((root / 'PUBLIC.json').read_bytes())
    report = {'recorded_utc': datetime.now(timezone.utc).isoformat(), 'release_id': release['release_id'], 'domains': {}}
    for domain in DOMAINS:
        entry = {}
        report['domains'][domain] = entry
        try:
            status, raw = fetch(domain + '/')
            entry['index_status'] = status
            entry['index_sha256'] = hashlib.sha256(raw).hexdigest()
            # Cloudflare 会在正文末尾注入自己的统计脚本；只移除这一项做精确比较。
            # 原始响应摘要和注入标志仍保留，其他任何HTML改动都不能通过。
            normalized, removed = re.subn(
                r'<script\b(?=[^>]*src="https://static\.cloudflareinsights\.com/beacon\.min\.js/[^\"]+")'
                r'(?=[^>]*data-cf-beacon=)[^>]*></script>\n?', '', raw.decode(), count=1)
            entry['cloudflare_analytics_injected'] = removed == 1
            entry['normalized_index_sha256'] = hashlib.sha256(normalized.encode()).hexdigest()
            entry['index_matches'] = status == 200 and entry['normalized_index_sha256'] == expected_index
            status, raw = fetch(domain + '/health/ready')
            health = json.loads(raw)
            entry['ready'] = status == 200 and health.get('status') == 'ready' and health.get('migration_version') == '2026091501'
            entry['migration_version'] = health.get('migration_version')
            status, raw = fetch(domain + '/openapi.json')
            methods = [(method.upper(), path) for path, details in json.loads(raw).get('paths', {}).items()
                       if path.startswith('/api/settlements') for method in details if method in {'get', 'post', 'put'}]
            entry['settlement_routes'] = len(methods)
            entry['route_check'] = status == 200 and len(methods) == 16
            auth_status, _ = fetch(domain + '/api/settlements/bootstrap')
            entry['unauthenticated_bootstrap_status'] = auth_status
            entry['authentication_enforced'] = auth_status in {401, 403}
            inherited = {row['path']: row for row in (previous or {}).get('domains', {}).get(domain, {}).get('assets', [])
                         if row.get('matches') and row.get('sha256') == expected.get(row['path'])}
            results = list(inherited.values())
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(check_asset, domain, name, digest) for name, digest in expected.items() if name not in inherited]
                for future in as_completed(futures):
                    results.append(future.result())
            entry['assets'] = sorted(results, key=lambda row: row['path'])
            entry['asset_count'] = len(results)
            entry['inherited_successful_asset_checks'] = len(inherited)
            entry['asset_failures'] = sum(not row['matches'] for row in results)
            entry['pass'] = all([entry['index_matches'], entry['ready'], entry['route_check'],
                                 entry['authentication_enforced'], entry['asset_failures'] == 0])
        except Exception as error:
            entry.update({'pass': False, 'error_type': type(error).__name__})
        print(json.dumps({'domain': domain, **{key: value for key, value in entry.items() if key != 'assets'}}), flush=True)
    report['status'] = 'PASS' if all(entry['pass'] for entry in report['domains'].values()) else 'FAIL'
    (root / 'PUBLIC.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
