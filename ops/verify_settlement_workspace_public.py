#!/usr/bin/env python3
"""只读核验快速结算发布的公网入口、认证与本代资源。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

PROJECT = Path(__file__).resolve().parents[1]
EVIDENCE = PROJECT / 'outputs/settlement-workspace-20260915'


def main():
    state = json.loads((EVIDENCE / 'active-release.json').read_text())
    root = Path(state['root'])
    spec = importlib.util.spec_from_file_location('settlement_public_fetch', PROJECT / 'ops/verify_settlement_release_public.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    static = root / 'candidate/static'
    generation = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    expected = {name: hashlib.sha256((static / name).read_bytes()).hexdigest() for name in generation}
    index_hash = hashlib.sha256((static / 'index.html').read_bytes()).hexdigest()
    previous = None
    if '--retry-failed' in sys.argv and (root / 'PUBLIC.json').exists():
        previous = json.loads((root / 'PUBLIC.json').read_text())
        assert previous['release_id'] == root.name
    report = {'recorded_utc': datetime.now(timezone.utc).isoformat(), 'release_id': root.name, 'domains': {}}
    for domain in helper.DOMAINS:
        value = {}
        report['domains'][domain] = value
        try:
            status, raw = helper.fetch(domain + '/')
            normalized, count = re.subn(
                r'<script\b(?=[^>]*src="https://static\.cloudflareinsights\.com/beacon\.min\.js/[^\"]+")'
                r'(?=[^>]*data-cf-beacon=)[^>]*></script>\n?', '', raw.decode(), count=1,
            )
            value.update(index_status=status, cloudflare_analytics_injected=count == 1,
                         index_matches=status == 200 and hashlib.sha256(normalized.encode()).hexdigest() == index_hash)
            status, raw = helper.fetch(domain + '/health/ready')
            health = json.loads(raw)
            value['ready'] = status == 200 and health.get('status') == 'ready' and health.get('migration_version') == '2026091501'
            status, raw = helper.fetch(domain + '/openapi.json')
            paths = json.loads(raw)['paths']
            routes = {(method, path) for path, methods in paths.items() if path.startswith('/api/settlements')
                      for method in methods if method in {'get', 'put', 'post'}}
            value['settlement_routes'] = len(routes)
            value['transfer_present'] = ('post', '/api/settlements/transfers') in routes
            value['routes_match'] = status == 200 and len(routes) == 17 and value['transfer_present']
            auth_status, _ = helper.fetch(domain + '/api/settlements/bootstrap')
            value['authentication_enforced'] = auth_status == 401
            inherited = {entry['path']: entry for entry in (previous or {}).get('domains', {}).get(domain, {}).get('assets', [])
                         if entry.get('matches') and entry.get('sha256') == expected.get(entry['path'])}
            with ThreadPoolExecutor(max_workers=2) as pool:
                rows = list(pool.map(lambda item: helper.check_asset(domain, item[0], item[1]),
                                     [(name, digest) for name, digest in expected.items() if name not in inherited]))
            rows.extend(inherited.values())
            value['assets'] = sorted(rows, key=lambda entry: entry['path'])
            value['asset_count'] = len(rows)
            value['asset_failures'] = sum(not entry['matches'] for entry in rows)
            value['pass'] = all(value[key] for key in ('index_matches', 'ready', 'routes_match', 'authentication_enforced')) and value['asset_failures'] == 0
        except Exception as error:
            value.update(pass_=False, error_type=type(error).__name__)
            value['pass'] = False
        print(json.dumps({'domain': domain, **{key: item for key, item in value.items() if key != 'assets'}}), flush=True)
    report['status'] = 'PASS' if all(value['pass'] for value in report['domains'].values()) else 'FAIL'
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    raw = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    (root / ('PUBLIC-' + stamp + '.json')).write_text(raw)
    (root / 'PUBLIC.json').write_text(raw)
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
