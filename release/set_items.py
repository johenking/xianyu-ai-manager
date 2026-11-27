#!/usr/bin/env python3
"""调整 CAD 谈单的商品名单（AI_REPLY_QUOTE_INTAKE_ITEMS），不换镜像。

在云 HOST 上以 root 运行：
  python3 set_items.py --rollback-dir <_rollback/发布编号> --items 商品1,商品2 [--copy-kb-from 商品编号]

顺序：确认配置与回滚包记录一致 → 在线备份数据库 → 给缺知识档案的新商品复制档案 → 改开关
→ 重载一次 → 核对。回滚包里记录的“本次写过的配置哈希”同步更新，rollback.sh 仍可一键回到上一版。
"""
from __future__ import annotations

import argparse
import fcntl
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from release import (CONTAINER, ENV_FILE, ENV_KEY, LOCK, MANIFEST, ROLLBACK_PATTERN, atomic, compose_once,
                     inspect, manifest_image, now, other_services, ready, require, run, save, sha_bytes)

COPY_KB = r'''
import sqlite3, sys, json
src_item, cookie, targets = sys.argv[1], sys.argv[2], sys.argv[3].split(',')
c = sqlite3.connect('/app/data/xianyu_data.db', timeout=30)
c.isolation_level = None
c.execute('BEGIN IMMEDIATE')
try:
    row = c.execute("SELECT published_json FROM ai_item_knowledge_profiles WHERE cookie_id=? AND item_id=? "
                    "AND published_json IS NOT NULL", (cookie, src_item)).fetchone()
    assert row and json.loads(row[0]), 'source_profile_missing'
    done = []
    for item in targets:
        assert c.execute('SELECT 1 FROM item_info WHERE cookie_id=? AND item_id=?', (cookie, item)).fetchone(), 'item_not_in_account:' + item
        if c.execute('SELECT 1 FROM ai_item_knowledge_profiles WHERE cookie_id=? AND item_id=?', (cookie, item)).fetchone():
            continue
        c.execute("INSERT INTO ai_item_knowledge_profiles (cookie_id,item_id,draft_json,source_detail_hash,draft_updated_at,"
                  "published_json,published_version,published_at) VALUES (?,?,?,'',CURRENT_TIMESTAMP,?,1,CURRENT_TIMESTAMP)",
                  (cookie, item, row[0], row[0]))
        c.execute("INSERT INTO ai_item_knowledge_versions (cookie_id,item_id,version,profile_json,source_detail_hash) "
                  "VALUES (?,?,1,?,'')", (cookie, item, row[0]))
        done.append(item)
    c.execute('COMMIT')
except Exception:
    c.execute('ROLLBACK')
    raise
print(json.dumps(done))
'''

BACKUP = r'''
import sqlite3, os, sys
p = os.environ.get('DB_PATH') or '/app/data/xianyu_data.db'
b = '/app/backups/' + sys.argv[1] + '.sqlite3'
assert not os.path.exists(b)
s = sqlite3.connect(p, timeout=30); d = sqlite3.connect(b); s.backup(d); d.close(); os.chmod(b, 0o600)
print(b, os.path.getsize(b), sqlite3.connect('file:' + b + '?mode=ro', uri=True).execute('PRAGMA quick_check').fetchone()[0])
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rollback-dir', required=True, type=Path)
    parser.add_argument('--items', required=True)
    parser.add_argument('--copy-kb-from', default='')
    args = parser.parse_args()
    items = [i.strip() for i in args.items.split(',') if i.strip()]
    require(items and all(re.fullmatch(r'\d{6,20}', i) for i in items), 'items_invalid')
    rdir = args.rollback_dir
    require(ROLLBACK_PATTERN.fullmatch(str(rdir)) is not None, 'rollback_dir_invalid')
    require(not (rdir / 'ROLLED_BACK.json').exists(), 'release_already_rolled_back')
    manifest = json.loads((rdir / 'release.json').read_text())
    prepared = json.loads((rdir / 'PREPARED.json').read_text())
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())

    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest_raw, env_raw = MANIFEST.read_bytes(), ENV_FILE.read_bytes()
        # 只在“本次发布写过的配置”之上改；有人手动改过就停下。
        require(sha_bytes(manifest_raw) == prepared['applied']['manifest_sha256'], 'manifest_drift')
        require(sha_bytes(env_raw) == prepared['applied']['env_sha256'], 'env_drift')
        require(manifest_image(manifest_raw) == manifest['image'], 'manifest_not_release_image')
        before = inspect(CONTAINER)
        baseline_others = other_services()
        lines = env_raw.decode().splitlines()
        require(sum(line.startswith(ENV_KEY + '=') for line in lines) == 1, 'env_key_count')
        old_value = next(line for line in lines if line.startswith(ENV_KEY + '='))[len(ENV_KEY) + 1:]
        new_value = ','.join(items)
        require(new_value != old_value, 'items_unchanged')

        # 1. 备份
        out = run(['docker', 'exec', '-i', CONTAINER, 'python3', '-', f'cad-items-{stamp}'],
                  data=BACKUP.encode(), timeout=180).decode().split()
        require(out[-1] == 'ok', 'backup_quick_check_failed')
        backup = {'path': out[0], 'bytes': int(out[1]), 'quick_check': out[2]}

        # 2. 新商品复制知识档案（已有档案的不动）
        copied = []
        if args.copy_kb_from:
            added = [i for i in items if i not in old_value.split(',')]
            cookie = run(['docker', 'exec', CONTAINER, 'python3', '-c',
                          "import sqlite3,sys;print(sqlite3.connect('file:/app/data/xianyu_data.db?mode=ro',uri=True)"
                          ".execute('SELECT cookie_id FROM item_info WHERE item_id=?',(sys.argv[1],)).fetchone()[0])",
                          args.copy_kb_from]).decode().strip()
            if added:
                copied = json.loads(run(['docker', 'exec', '-i', CONTAINER, 'python3', '-', args.copy_kb_from, cookie,
                                         ','.join(added)], data=COPY_KB.encode(), timeout=60).decode().strip())

        # 3. 改开关，并让回滚包认得新配置
        new_env = '\n'.join(f'{ENV_KEY}={new_value}' if line.startswith(ENV_KEY + '=') else line
                            for line in lines).encode() + (b'\n' if env_raw.endswith(b'\n') else b'')
        shutil.copy2(ENV_FILE, rdir / f'app-a.env.before-{stamp}')
        (rdir / f'app-a.env.before-{stamp}').chmod(0o600)
        amendment = {'recorded_utc': now(), 'from': old_value, 'to': new_value, 'backup': backup,
                     'kb_copied': copied, 'env_sha256_before': sha_bytes(env_raw), 'env_sha256_after': sha_bytes(new_env)}
        prepared['applied']['env_sha256'] = sha_bytes(new_env)
        prepared.setdefault('amendments', []).append(amendment)
        save(rdir / 'PREPARED.json', prepared)
        atomic(ENV_FILE, new_env, prepared['env_mode'])
        compose_once(rdir, manifest['image'], f'ITEMS_RELOAD-{stamp}.json')

    # 4. 核对
    after = inspect(CONTAINER)
    health = ready()
    checks = {
        'same_image': after['Image'] == before['Image'],
        'new_instance': after['Id'] != before['Id'],
        'env_value': f'{ENV_KEY}={new_value}' in (after['Config'].get('Env') or []),
        'healthy_ready': after['State'].get('Health', {}).get('Status') == 'healthy' and health.get('status') == 'ready',
        'restart_oom': after.get('RestartCount') == 0 and not after['State'].get('OOMKilled'),
        'other_services': other_services() == baseline_others,
    }
    result = {'status': 'PASS' if all(checks.values()) else 'FAIL', 'checks': checks, **amendment}
    save(rdir / f'ITEMS-{stamp}.json', result)
    print(json.dumps(result, ensure_ascii=False))
    require(all(checks.values()), 'post_change_failed:' + ','.join(k for k, v in checks.items() if not v))


if __name__ == '__main__':
    main()
