#!/usr/bin/env python3
"""Restore the explicitly requested shop's two reply switches without reloading.

Run on the Mac with --apply. --restore UNIT reverses only this change, provided
the account, message and current switches still match its private backup.
This program does not send messages, change models or recreate containers.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys

SSH_CONFIG = '/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config'
RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
TARGET_SHA = '1e8a3c3f27f2ac677587ca151584e485fafbf0fa99e4bd95e1d750ec5fb744bc'
CONTENT_SHA = '45424716a76e2e2ece2b6fca347fb5607018900ab52917a5768b5b5e8bbf5ebf'
# Rechecked against the active chat-stability release on 2026-09-15.
SOURCE_SHA = '7c4805639306196f8623e163a466ce4e5267c6fcbf6f2c426f607c8c5d9270d6'


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def private_json(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write('\n')
        output.flush()
        os.fsync(output.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def target(conn):
    rows = conn.execute('SELECT id,user_id,remark,xianyu_nick FROM cookies').fetchall()
    matches = [r for r in rows if sha(str(r[0]).encode()) == TARGET_SHA]
    require(len(matches) == 1, 'target_account_not_unique')
    cid, owner, remark, nick = matches[0]
    require(owner is not None and any('小小杂货铺' in str(x or '') for x in (remark, nick)),
            'target_owner_or_label_changed')
    default = conn.execute(
        'SELECT enabled,reply_content,reply_image_url,reply_once FROM default_replies WHERE cookie_id=?',
        (cid,),
    ).fetchone()
    ai = conn.execute('SELECT ai_enabled FROM ai_reply_settings WHERE cookie_id=?', (cid,)).fetchone()
    require(default is not None and ai is not None, 'target_settings_missing')
    require(sha(str(default[1] or '').encode()) == CONTENT_SHA, 'reply_content_changed')
    require(not default[2] and default[3] == 0, 'reply_image_or_once_changed')
    return {'cookie_id': cid, 'owner_id': owner, 'default_enabled': default[0],
            'ai_enabled': ai[0], 'content_sha256': CONTENT_SHA}


def unchanged_settings_hash(conn, cid):
    rows = {}
    for table, mutable in (('default_replies', 'enabled'), ('ai_reply_settings', 'ai_enabled'),
                           ('cookie_status', None), ('ai_provider_profiles', None)):
        cursor = conn.execute('SELECT * FROM ' + table + ' ORDER BY 1')
        columns = [description[0] for description in cursor.description]
        values = [list(row) for row in cursor.fetchall()]
        if mutable:
            for row in values:
                if row[columns.index('cookie_id')] == cid:
                    row[columns.index(mutable)] = '<only-authorized-switch>'
        rows[table] = values
    return sha(json.dumps(rows, sort_keys=True, ensure_ascii=False, default=str).encode())


def change(conn, mode, backup):
    """Make both changes together; unrelated columns and rows must be identical."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        before = target(conn)
        cid = before['cookie_id']
        original_hash = unchanged_settings_hash(conn, cid)
        current = (before['default_enabled'], before['ai_enabled'])
        if mode == 'apply':
            if current == (1, 0):
                conn.rollback()
                return {'status': 'ALREADY_SET', 'default_enabled': 1, 'ai_enabled': 0}
            require(current in ((0, 1), (0, 0)), 'switches_changed_since_diagnosis')
            enabled = conn.execute('SELECT enabled FROM cookie_status WHERE cookie_id=?', (cid,)).fetchone()
            require(enabled is None or enabled[0] == 1, 'target_listener_disabled')
            private_json(backup, before)
            wanted = (1, 0)
        else:
            saved = json.loads(backup.read_text())
            require(all(saved[k] == before[k] for k in ('cookie_id', 'owner_id', 'content_sha256')),
                    'rollback_account_or_content_changed')
            require(current == (1, 0), 'rollback_switches_changed_by_another_action')
            wanted = (saved['default_enabled'], saved['ai_enabled'])
            require(wanted in ((0, 1), (0, 0)), 'rollback_backup_invalid')
        one = conn.execute(
            'UPDATE default_replies SET enabled=? WHERE cookie_id=? AND enabled=?',
            (wanted[0], cid, current[0]),
        )
        two = conn.execute(
            'UPDATE ai_reply_settings SET ai_enabled=? WHERE cookie_id=? AND ai_enabled=?',
            (wanted[1], cid, current[1]),
        )
        require(one.rowcount == two.rowcount == 1, 'expected_two_rows_not_updated')
        require(unchanged_settings_hash(conn, cid) == original_hash, 'unrelated_settings_changed')
        after = target(conn)
        require((after['default_enabled'], after['ai_enabled']) == wanted, 'switch_readback_failed')
        conn.commit()
        return {'status': 'APPLIED' if mode == 'apply' else 'RESTORED',
                'default_enabled': wanted[0], 'ai_enabled': wanted[1],
                'switches_changed': sum(a != b for a, b in zip(current, wanted)),
                'other_settings_unchanged': True, 'reply_content_exact': True}
    except Exception:
        conn.rollback()
        raise


def container_change(mode, unit):
    require(sha(Path('/app/XianyuAutoAsync.py').read_bytes()) == SOURCE_SHA,
            'running_source_changed_recheck_required')
    path = Path(os.getenv('DB_PATH') or '/app/data/xianyu_data.db').resolve()
    require(path.is_file(), 'database_missing')
    backup = Path('/app/data/backups') / (unit + '.json')
    require(backup.parent.is_dir(), 'persistent_backup_directory_missing')
    conn = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=10)
    try:
        result = change(conn, mode, backup)
    finally:
        conn.close()
    readback = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        live = target(readback)
        require((live['default_enabled'], live['ai_enabled']) ==
                (result['default_enabled'], result['ai_enabled']), 'postcommit_readback_failed')
    finally:
        readback.close()
    result.update(backup=str(backup) if result['status'] != 'ALREADY_SET' else None,
                  verified_at_utc=datetime.now(timezone.utc).isoformat())
    print(json.dumps(result, ensure_ascii=False))


def run(args, data=None, timeout=40, *, stage='command'):
    response = subprocess.run(args, input=data, text=True, capture_output=True, timeout=timeout)
    if response.returncode:
        prefix = '未取得完整成功核验：'
        known = [line.split(prefix, 1)[1].split('。', 1)[0]
                 for line in response.stderr.splitlines() if line.startswith(prefix)]
        if known:
            reason = known[-1]
        elif 'SyntaxError:' in response.stderr:
            reason = 'python_syntax_error'
        else:
            reason = 'exit_' + str(response.returncode)
        raise RuntimeError(stage + ':' + reason)
    return response.stdout


def server_payload(source):
    """Compile the script separately so its future imports stay at the top."""
    return ('_SOURCE = ' + repr(source) + '\n'
            'exec(compile(_SOURCE, "<unified-reply-source>", "exec"))\n')


def server_change(mode, unit, source):
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = json.loads(run(['docker', 'inspect', CONTAINER], stage='inspect_before'))[0]
        require(before['State'].get('Health', {}).get('Status') == 'healthy', 'container_not_healthy')
        identity = before['Id']
        result = json.loads(run(['docker', 'exec', '-i', '-w', '/app', identity,
                                 'python3', '-', '--container', mode, '--unit', unit], source,
                                stage='container_settings'))
        after = json.loads(run(['docker', 'inspect', CONTAINER], stage='inspect_after'))[0]
        require((identity, before['State']['StartedAt'], before['RestartCount']) ==
                (after['Id'], after['State']['StartedAt'], after['RestartCount']), 'runtime_changed')
        require(after['State'].get('Health', {}).get('Status') == 'healthy', 'postcheck_health_failed')
        ready = json.loads(run(['docker', 'exec', identity, 'python3', '-c',
            "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8).read().decode())"],
            stage='readiness_probe'))
        require(ready.get('status') == 'ready', 'readiness_failed_after_change')
        result.update(unit=unit, container_unchanged=True, healthy=True, ready=True,
                      test_messages_sent=0, application_reloads=0)
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--apply', action='store_true')
    modes.add_argument('--restore', metavar='UNIT')
    modes.add_argument('--server', choices=('apply', 'restore'), help=argparse.SUPPRESS)
    modes.add_argument('--container', choices=('apply', 'restore'), help=argparse.SUPPRESS)
    parser.add_argument('--unit', help=argparse.SUPPRESS)
    args = parser.parse_args()
    mode = args.server or args.container or ('restore' if args.restore else 'apply')
    unit = args.unit or args.restore or ('unified-reply-restore-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    require(re.fullmatch(r'unified-reply-restore-\d{8}T\d{12}Z', unit), 'invalid_backup_unit')
    if args.container:
        container_change(mode, unit)
        return
    source = globals().get('_SOURCE') or Path(__file__).read_text()
    if args.server:
        server_change(mode, unit, source)
        return
    require(Path(SSH_CONFIG).is_file(), 'existing_ssh_configuration_missing')
    remote = shlex.join(['sudo', '-n', 'python3', '-', '--server', mode, '--unit', unit])
    payload = server_payload(source)
    compile(payload, '<ssh-stdin-payload>', 'exec')
    print('仅恢复小小杂货铺两个开关；正在核验并保存可回退记录。', flush=True)
    print('执行单元：' + unit, flush=True)
    output = run(['ssh', '-F', SSH_CONFIG, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                  'app-suite-candidate', remote], payload, timeout=70, stage='ssh')
    print(output, end='')
    print('SUCCESS：两个开关已回读确认；应用未重载。真实消息送达仍以平台回执为准。')
    if mode == 'apply' and json.loads(output).get('backup'):
        print('本次回退命令：python3 ' + shlex.quote(str(Path(__file__).resolve())) + ' --restore ' + unit)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        code = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print('未取得完整成功核验：' + code + '。请保留输出，不要盲目重复执行或恢复整库。', file=sys.stderr)
        raise SystemExit(1)
