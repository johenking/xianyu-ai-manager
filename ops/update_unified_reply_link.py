#!/usr/bin/env python3
"""只更新指定店铺的分享链接；保留其它文案/配置，备份、事务核验、独立回读。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

TARGET_SHA = '1e8a3c3f27f2ac677587ca151584e485fafbf0fa99e4bd95e1d750ec5fb744bc'
OLD_SHA = '45424716a76e2e2ece2b6fca347fb5607018900ab52917a5768b5b5e8bbf5ebf'
NEW_SHARE = '【闲鱼】https://m.tb.cn/h.8I19a6q?tk=CW7tTjXLEh6 CZ225 「chen的闲鱼号，快来关注TA吧～」\n点击链接直接打开'
PREFIX = '到这个商品询问：'
SUFFIX = '哦，原支付方式失效。'
NEW_TEXT = PREFIX + NEW_SHARE + SUFFIX
SOURCES = {
    'XianyuAutoAsync.py': 'a26e030a4b9e48b090ccaf718b01b187ed4f72b568791d334286a5e7213427c0',
    'db_manager.py': '3ba4e0dc0441369c082b679102f3541a1e8f55c8e91a53683e4ead4415401ab0',
}
CONTAINER = 'app-a-cloud-app-a-1'
RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def sha(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def private_json(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def identify(conn):
    matches = [r for r in conn.execute('SELECT id,user_id,remark,xianyu_nick FROM cookies')
               if sha(r[0]) == TARGET_SHA]
    require(len(matches) == 1, 'target_not_unique')
    cid, owner, remark, nick = matches[0]
    require(owner is not None and any('小小杂货铺' in str(v or '') for v in (remark, nick)),
            'target_identity_changed')
    return cid, owner


def protected_hash(conn, cid):
    snapshot = {}
    for table in ('default_replies', 'keywords', 'ai_reply_settings', 'cookie_status',
                  'ai_provider_profiles', 'system_settings'):
        cursor = conn.execute('SELECT * FROM ' + table)
        columns = [d[0] for d in cursor.description]
        rows = [dict(zip(columns, r)) for r in cursor]
        mutable = {'default_replies': 'reply_content', 'keywords': 'reply'}.get(table)
        if mutable:
            for row in rows:
                if row['cookie_id'] == cid:
                    row[mutable] = '<authorized-link-only>'
        snapshot[table] = sorted(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str)
                                 for r in rows)
    return sha(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))


def state(conn, cid):
    default = conn.execute('SELECT enabled,reply_content,reply_image_url,reply_once '
                           'FROM default_replies WHERE cookie_id=?', (cid,)).fetchone()
    ai = conn.execute('SELECT ai_enabled FROM ai_reply_settings WHERE cookie_id=?', (cid,)).fetchone()
    require(default is not None and ai is not None, 'settings_missing')
    require((default[0], ai[0], default[3]) == (1, 0, 0) and not default[2],
            'existing_switches_or_image_changed')
    keywords = conn.execute('SELECT reply,type,image_url FROM keywords WHERE cookie_id=?', (cid,)).fetchall()
    require(len(keywords) == 10 and all(r[0] == default[1] and r[1] == 'text' and not r[2]
                                      for r in keywords), 'keyword_scope_changed')
    return default[1]


def replacement(original):
    require(sha(original) == OLD_SHA, 'old_content_changed')
    start = original.find('【闲鱼】')
    end = original.find('点击链接直接打开') + len('点击链接直接打开')
    require(original[:start] == PREFIX and original[end:] == SUFFIX,
            'unrelated_copy_mismatch')
    result = original[:start] + NEW_SHARE + original[end:]
    require(result == NEW_TEXT, 'replacement_mismatch')
    return result


def mutate(conn, mode, backup):
    conn.execute('BEGIN IMMEDIATE')
    try:
        cid, owner = identify(conn)
        original = state(conn, cid)
        before_hash = protected_hash(conn, cid)
        if mode == 'apply':
            require(original != NEW_TEXT, 'already_updated_do_not_repeat')
            wanted = replacement(original)
            private_json(backup, {'cookie_id': cid, 'owner_id': owner, 'before': original,
                                 'after': wanted, 'protected_hash': before_hash})
        else:
            saved = json.loads(backup.read_text())
            require((saved['cookie_id'], saved['owner_id'], saved['after']) == (cid, owner, original),
                    'restore_scope_or_content_changed')
            require(before_hash == saved['protected_hash'], 'restore_configuration_drift')
            require(replacement(saved['before']) == original, 'restore_backup_invalid')
            wanted = saved['before']
        changes_before = conn.total_changes
        one = conn.execute('UPDATE default_replies SET reply_content=? WHERE cookie_id=? AND reply_content=?',
                           (wanted, cid, original)).rowcount
        ten = conn.execute('UPDATE keywords SET reply=? WHERE cookie_id=? AND reply=?',
                           (wanted, cid, original)).rowcount
        require((one, ten, conn.total_changes - changes_before) == (1, 10, 11), 'unexpected_write_scope')
        require(state(conn, cid) == wanted and protected_hash(conn, cid) == before_hash,
                'transaction_readback_failed')
        conn.commit()
        return {'status': 'APPLIED' if mode == 'apply' else 'RESTORED', 'fixed_replies_updated': one,
                'keyword_replies_updated': ten, 'content_sha256': sha(wanted),
                'protected_settings_sha256': before_hash, 'other_copy_unchanged': True,
                'other_settings_unchanged': True}
    except Exception:
        conn.rollback()
        raise


def container_action(mode, unit):
    for name, expected in SOURCES.items():
        require(sha(Path('/app', name).read_text()) == expected, 'production_source_changed')
    path = Path(os.getenv('DB_PATH') or '/app/data/xianyu_data.db').resolve()
    require(path.is_file(), 'database_missing')
    backup = Path('/app/data/backups') / (unit + '.json')
    if mode in ('apply', 'restore'):
        conn = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=10)
        try:
            result = mutate(conn, mode, backup)
        finally:
            conn.close()
    else:
        result = {'status': 'VERIFIED'}
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        conn.execute('BEGIN')
        cid, _ = identify(conn)
        current = state(conn, cid)
        expected = OLD_SHA if mode == 'restore' else sha(NEW_TEXT)
        require(sha(current) == expected, 'independent_readback_failed')
        if 'protected_settings_sha256' in result:
            require(protected_hash(conn, cid) == result['protected_settings_sha256'],
                    'postcommit_configuration_drift')
        result.update(content_sha256=sha(current), default_enabled=1, ai_enabled=0,
                      reply_once=0, independent_readback=True, keyword_replies_verified=10)
    finally:
        conn.rollback()
        conn.close()
    for name, expected in SOURCES.items():
        require(sha(Path('/app', name).read_text()) == expected, 'postcheck_source_changed')
    if mode in ('apply', 'restore'):
        require(backup.is_file() and backup.stat().st_mode & 0o777 == 0o600, 'backup_not_private')
        result['backup'] = str(backup)
    print(json.dumps(result, ensure_ascii=False))


def run(args, data=None):
    response = subprocess.run(args, input=data, text=True, capture_output=True, timeout=60)
    if response.returncode:
        codes = [line for line in response.stderr.splitlines() if line.startswith('LINK_UPDATE_ERROR:')]
        raise RuntimeError(codes[-1] if codes else 'command_exit_' + str(response.returncode))
    return response.stdout


def server_action(mode, unit, source):
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = json.loads(run(['docker', 'inspect', CONTAINER]))[0]
        require(before['State'].get('Health', {}).get('Status') == 'healthy', 'container_not_healthy')
        result = json.loads(run(['docker', 'exec', '-i', '-w', '/app', before['Id'],
                                 'python3', '-', mode, '--container', '--unit', unit], source))
        after = json.loads(run(['docker', 'inspect', CONTAINER]))[0]
        require((before['Id'], before['State']['StartedAt'], before['RestartCount']) ==
                (after['Id'], after['State']['StartedAt'], after['RestartCount']), 'container_changed')
        require(after['State'].get('Health', {}).get('Status') == 'healthy', 'postcheck_unhealthy')
        ready = json.loads(run(['docker', 'exec', before['Id'], 'python3', '-c',
            "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8).read().decode())"]))
        require(ready.get('status') == 'ready', 'readiness_failed')
        result.update(unit=unit, container_unchanged=True, source_unchanged=True,
                      healthy=True, ready=True, application_reloads=0, test_messages_sent=0,
                      verified_at_utc=datetime.now(timezone.utc).isoformat())
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('apply', 'verify', 'restore'))
    parser.add_argument('--unit')
    parser.add_argument('--container', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--server', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    unit = args.unit or ('unified-reply-link-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    require(re.fullmatch(r'unified-reply-link-\d{8}T\d{12}Z', unit), 'invalid_unit')
    require(args.mode != 'restore' or args.unit is not None, 'restore_requires_original_unit')
    if args.container:
        container_action(args.mode, unit)
        return
    source = globals().get('_SOURCE') or Path(__file__).read_text()
    if args.server:
        server_action(args.mode, unit, source)
        return
    sys.dont_write_bytecode = True
    project = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('link_transport', project / 'ops/settlement_workspace_prepare.py')
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    payload = '_SOURCE=' + repr(source) + '\nexec(compile(_SOURCE,"<link-update>","exec"))\n'
    command = 'sudo -n python3 - ' + args.mode + ' --server --unit ' + unit
    action = args.mode + '-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    destination = project / 'outputs/unified-reply-link-20260916' / unit / action
    destination.mkdir(parents=True, exist_ok=False)
    private_json(destination / 'attempt.json', {'unit': unit, 'mode': args.mode, 'source_sha256': sha(source)})
    result = json.loads(run(transport.ssh_command() + [command], payload))
    private_json(destination / 'result.json', result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('LINK_UPDATE_ERROR:' + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__),
              file=sys.stderr)
        raise SystemExit(1)
