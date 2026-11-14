#!/usr/bin/env python3
"""Enable the reviewed reply chain for all current accounts, with scoped rollback.

The remote process retains private account identifiers on the server. Only
counts, checksums and mode results are returned. It never sends a test message.
"""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys


RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
IMAGE = 'xianyu-ai-manager:ai-quality-20260914T121845Z'
DEPLOYMENT = RELEASE / '_rollback/ai-quality-20260914T121845Z'
KEYS = ('AI_REPLY_CONVERSATION_QUALITY_MODE', 'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS',
        'AI_REPLY_ORDER_CLOSURE', 'AI_REPLY_ORDER_CLOSURE_ACCOUNTS')
SSH_CONFIG = '/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config'

PROBE = r'''
import ast,hashlib,json,os,sqlite3,urllib.request
from pathlib import Path
from services.ai_conversation_state import quality_mode
from config import AUTO_REPLY
p=Path(os.getenv('DB_PATH') or '/app/data/xianyu_data.db').resolve()
c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)
c.execute('PRAGMA query_only=ON')
rows=c.execute('SELECT c.id,a.ai_enabled,COALESCE(s.enabled,1) FROM cookies c LEFT JOIN ai_reply_settings a ON a.cookie_id=c.id LEFT JOIN cookie_status s ON s.cookie_id=c.id ORDER BY c.id').fetchall()
accounts=[str(r[0]) for r in rows]
tree=ast.parse(Path('/app/XianyuAutoAsync.py').read_text())
method=next(n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=='_reply_account_event')
fixed={n.value for n in ast.walk(method) if isinstance(n,ast.Constant) and isinstance(n.value,str) and len(n.value)==64 and all(x in '0123456789abcdef' for x in n.value)}
defaults=c.execute('SELECT cookie_id,enabled,reply_content,reply_image_url,reply_once FROM default_replies ORDER BY cookie_id').fetchall()
fixed_defaults=[{'cookie_id':r[0],'enabled':r[1],'content_hash':hashlib.sha256(json.dumps(list(r[2:]),ensure_ascii=False).encode()).hexdigest()} for r in defaults if str(r[0]) in accounts and hashlib.sha256(str(r[0]).encode()).hexdigest() in fixed and r[1] and r[2]]
def table_hash(name):
 columns=[r[1] for r in c.execute('PRAGMA table_info('+name+')') if r[1] not in ('updated_at',)]
 data=c.execute('SELECT '+','.join(columns)+' FROM '+name+' ORDER BY 1').fetchall()
 return hashlib.sha256(repr(data).encode()).hexdigest()
names=('XianyuAutoAsync.py','ai_reply_engine.py','schema_migrations.py','support_handoff.py','reply_server.py','services/ai_conversation_state.py','services/ai_conversation_reply.py','services/ai_reply_feedback.py','ai_reply_feedback_api.py')
result={'accounts':accounts,'settings_rows':rows,'fixed_defaults':fixed_defaults,
 'global_auto_reply_enabled':bool(AUTO_REPLY.get('enabled',True)),
 'quality_modes':[quality_mode(a) for a in accounts],
 'quality_env':{k:os.environ.get(k) for k in ('AI_REPLY_CONVERSATION_QUALITY_MODE','AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS','AI_REPLY_ORDER_CLOSURE','AI_REPLY_ORDER_CLOSURE_ACCOUNTS')},
 'account_settings_hash':table_hash('ai_reply_settings'),
 'provider_settings_hash':table_hash('ai_provider_profiles'),
 'default_rows_hash':hashlib.sha256(repr(defaults).encode()).hexdigest(),
 'default_content_hash':hashlib.sha256(repr([(r[0],*r[2:]) for r in defaults]).encode()).hexdigest(),
 'default_enabled':{str(r[0]):r[1] for r in defaults},
 'migration':c.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0],
 'integrity':c.execute('PRAGMA integrity_check').fetchone()[0],
 'source_hashes':{n:hashlib.sha256(Path('/app',n).read_bytes()).hexdigest() for n in names}}
ready=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8))
result['ready']=ready.get('status')=='ready'
c.close()
print(json.dumps(result,ensure_ascii=False))
'''

DEFAULT_CHANGE = r'''
import hashlib,json,os,sqlite3,sys
from pathlib import Path
changes=json.loads(sys.argv[1])
p=Path(os.getenv('DB_PATH') or '/app/data/xianyu_data.db').resolve()
c=sqlite3.connect(p.as_uri()+'?mode=rw',uri=True,timeout=15)
try:
 c.execute('BEGIN IMMEDIATE')
 for change in changes:
  row=c.execute('SELECT enabled,reply_content,reply_image_url,reply_once FROM default_replies WHERE cookie_id=?',(change['cookie_id'],)).fetchone()
  if row is None or row[0]!=change['from'] or hashlib.sha256(json.dumps(list(row[1:]),ensure_ascii=False).encode()).hexdigest()!=change['content_hash']:
   raise RuntimeError('default_reply_changed_concurrently')
  cur=c.execute('UPDATE default_replies SET enabled=? WHERE cookie_id=? AND enabled=?',(change['to'],change['cookie_id'],change['from']))
  if cur.rowcount!=1: raise RuntimeError('default_reply_update_failed')
 c.commit()
except Exception:
 c.rollback()
 raise
finally:
 c.close()
print('DEFAULT_SWITCH_UPDATE_OK')
'''


def store(path: Path, value: object) -> None:
    with path.open('x', encoding='utf-8') as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write('\n')
    path.chmod(0o600)


def helper():
    spec = importlib.util.spec_from_file_location('reviewed_cloud_helper', DEPLOYMENT / 'cloud.py')
    if spec is None or spec.loader is None:
        raise RuntimeError('deployment helper unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def probe(m) -> dict:
    raw = m.run(['docker', 'exec', '-w', '/app', CONTAINER, 'python3', '-c', PROBE], timeout=45)
    return json.loads(raw.splitlines()[-1])


def require_base(m, expected_id: str | None = None) -> str:
    m.require(m.inspect_format('{{.Config.Image}}') == IMAGE, 'running image changed')
    m.require(m.env_values(RELEASE / 'manifest.env').get('APP_A_IMAGE') == IMAGE,
              'manifest image changed')
    identity = m.inspect_format('{{.Image}}')
    m.require(identity == m.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', IMAGE]),
              'image tag differs from the running image')
    if expected_id:
        m.require(identity == expected_id, 'image identity changed')
    return identity


def change_defaults(m, changes: list[dict]) -> None:
    if changes:
        m.run(['docker', 'exec', '-w', '/app', CONTAINER, 'python3', '-c', DEFAULT_CHANGE,
               json.dumps(changes, ensure_ascii=False)], timeout=30)


def restore(m, root: Path, state: dict) -> None:
    require_base(m, state['image_id'])
    config_path = RELEASE / 'env/app-a.env'
    current = m.env_values(config_path)
    m.require(all(current.get(k) == state['desired'][k] for k in KEYS),
              'rollout settings changed; automatic restore stopped')
    changes = [dict(row, **{'from': 0, 'to': row['enabled']}) for row in state['before']['fixed_defaults']]
    change_defaults(m, changes)
    # Restore the previously running configuration, even when the disk already
    # contained a single-account mode change that had not reached the process.
    m.atomic_env_update(config_path, state['before']['quality_env'])
    m.compose(IMAGE, root / 'restore-compose.log')
    after = probe(m)
    m.require(after['quality_env'] == state['before']['quality_env'], 'restore modes mismatch')
    m.require(after['default_enabled'] == state['before']['default_enabled'], 'restore defaults mismatch')
    m.require(after['ready'] and m.inspect_format('{{.State.Health.Status}}') == 'healthy',
              'restore health unconfirmed')
    store(root / 'restore-result.json', {'status': 'RESTORED', 'verified_at_utc': datetime.now(timezone.utc).isoformat(),
                                       'image': IMAGE, 'database_restored': False})


def remote_apply(root: Path, expected_account_hash: str) -> None:
    m = helper()
    with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        image_id = require_base(m)
        m.require(m.inspect_format('{{.State.Health.Status}}') == 'healthy', 'container unhealthy')
        before = probe(m)
        accounts = before['accounts']
        m.require(bool(accounts) and all(a and ',' not in a and a != '*' for a in accounts), 'invalid accounts')
        m.require(hashlib.sha256(json.dumps(accounts).encode()).hexdigest() == expected_account_hash,
                  'account set changed since preflight')
        m.require(all(row[1] == 1 and row[2] == 1 for row in before['settings_rows']),
                  'an account AI/listener switch is not enabled')
        m.require(before['global_auto_reply_enabled'], 'global auto reply is disabled')
        release_spec = json.loads((DEPLOYMENT / 'release.json').read_text())
        m.require(before['source_hashes'] == release_spec['candidate_backend'], 'source changed from reviewed release')
        m.require(before['migration'] == '2026091403' and before['integrity'] == 'ok' and before['ready'],
                  'database or readiness preflight failed')
        config_path = RELEASE / 'env/app-a.env'
        original = config_path.read_bytes()
        config = m.env_values(config_path)
        disk_modes = {k: config.get(k) for k in KEYS}
        differing_keys = [k for k in KEYS if disk_modes[k] != before['quality_env'][k]]
        # The observed pending single-account on request is already superseded
        # by the user's explicit all-account on request. Other drift still stops.
        pending_on = (differing_keys == [KEYS[0]] and disk_modes[KEYS[0]] == 'on'
                      and before['quality_env'][KEYS[0]] == 'shadow')
        m.require(not differing_keys or pending_on, 'unreviewed disk and process setting difference')
        desired = dict(zip(KEYS, ('on', ','.join(accounts), 'on', ','.join(accounts))))
        m.require(not root.exists(), 'rollout record already exists; inspect before retrying')
        root.mkdir(mode=0o700)
        shutil.copy2(config_path, root / 'app-a.env.before')
        (root / 'app-a.env.before').chmod(0o600)
        state = {'image_id': image_id, 'before': before, 'config': config, 'desired': desired}
        store(root / 'private-state.json', state)
        shutil.copy2(__file__, root / 'rollout.py')
        rollback = '#!/bin/sh\nset -eu\nexec python3 ' + shlex.quote(str(root / 'rollout.py'))
        rollback += ' --remote restore --root ' + shlex.quote(str(root)) + '\n'
        (root / 'restore.sh').write_text(rollback)
        (root / 'restore.sh').chmod(0o700)
        backup_path = '/app/data/backups/pre-' + root.name + '.sqlite3'
        backup_code = (
            "import pathlib,sqlite3,os; p=pathlib.Path(" + repr(backup_path) + "); assert not p.exists(); "
            "p.parent.mkdir(exist_ok=True); s=sqlite3.connect('file:/app/data/xianyu_data.db?mode=ro',uri=True); "
            "d=sqlite3.connect(str(p)); s.backup(d); assert d.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; "
            "d.close(); s.close(); os.chmod(p,0o600); print('BACKUP_OK')"
        )
        m.run(['docker', 'exec', CONTAINER, 'python3', '-c', backup_code], log=root / 'backup.log')
        m.require(config_path.read_bytes() == original, 'configuration changed concurrently')
        latest = probe(m)
        m.require(latest['accounts'] == accounts and latest['default_rows_hash'] == before['default_rows_hash']
                  and latest['account_settings_hash'] == before['account_settings_hash'], 'account configuration changed')
        require_base(m, image_id)
        changes = [dict(row, **{'from': row['enabled'], 'to': 0}) for row in before['fixed_defaults']]
        default_changed = False
        environment_changed = False
        try:
            change_defaults(m, changes)
            default_changed = bool(changes)
            m.atomic_env_update(config_path, desired)
            environment_changed = True
            m.compose(IMAGE, root / 'compose-on.log')
            after = probe(m)
            m.require(after['accounts'] == accounts, 'account set changed during restart')
            m.require(after['settings_rows'] == before['settings_rows'] and after['global_auto_reply_enabled'],
                      'AI or listener enablement changed')
            m.require(after['quality_modes'] == ['on'] * len(accounts), 'not all accounts are on')
            m.require(after['quality_env'] == desired, 'runtime settings mismatch')
            m.require(after['account_settings_hash'] == before['account_settings_hash'], 'AI settings changed')
            m.require(after['provider_settings_hash'] == before['provider_settings_hash'], 'provider settings changed')
            m.require(after['default_content_hash'] == before['default_content_hash'], 'default reply content changed')
            expected_defaults = dict(before['default_enabled'])
            expected_defaults.update({r['cookie_id']: 0 for r in changes})
            m.require(after['default_enabled'] == expected_defaults and not after['fixed_defaults'], 'fixed reply still intercepts')
            m.require(after['source_hashes'] == before['source_hashes'], 'source changed')
            m.require(after['migration'] == '2026091403' and after['integrity'] == 'ok' and after['ready'], 'health check failed')
            m.require(m.env_values(config_path) == dict(config, **desired), 'unrelated environment settings changed')
            require_base(m, image_id)
            m.require(m.inspect_format('{{.State.Health.Status}}') == 'healthy', 'container unhealthy after restart')
        except Exception:
            try:
                if environment_changed:
                    restore(m, root, state)
                elif default_changed:
                    change_defaults(m, [dict(row, **{'from': 0, 'to': row['enabled']}) for row in before['fixed_defaults']])
                status = 'FAILED_RESTORED'
            except Exception:
                status = 'FAILED_RESTORE_UNCONFIRMED'
            store(root / 'failure.json', {'status': status, 'root': str(root)})
            raise RuntimeError(status + '; inspect ' + str(root)) from None
        report = {'status': 'PASS', 'verified_at_utc': datetime.now(timezone.utc).isoformat(),
                  'image': IMAGE, 'image_id': image_id, 'image_unchanged': True,
                  'account_count': len(accounts), 'quality_on_count': len(accounts),
                  'order_closure_on_count': len(accounts), 'account_ai_enabled_count': len(accounts),
                  'listener_enabled_count': sum(bool(r[2]) for r in after['settings_rows']),
                  'global_auto_reply_enabled': after['global_auto_reply_enabled'],
                  'before_quality_modes': {v: before['quality_modes'].count(v) for v in ('off', 'shadow', 'on')},
                  'pending_disk_on_reconciled': pending_on,
                  'fixed_default_reply_switches_disabled': len(changes), 'fixed_default_reply_content_preserved': True,
                  'account_ai_settings_unchanged': True, 'provider_settings_unchanged': True,
                  'backend_hashes_unchanged': True, 'ready': True, 'healthy': True,
                  'migration': after['migration'], 'integrity': after['integrity'],
                  'rollback_dir': str(root), 'database_backup': backup_path,
                  'database_restored': False, 'automatic_future_accounts': False,
                  'model_quality_evaluated_by_this_switch': False}
        store(root / 'result.json', report)
        print(json.dumps(report, ensure_ascii=False), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--remote', choices=('apply', 'restore'))
    parser.add_argument('--root', type=Path)
    parser.add_argument('--account-hash')
    args = parser.parse_args()
    os.umask(0o077)
    if args.remote:
        if args.root is None or args.root.parent != RELEASE / '_rollback' or not args.root.name.startswith('all-quality-on-'):
            raise RuntimeError('invalid rollout root')
        if args.remote == 'apply':
            remote_apply(args.root, args.account_hash)
        else:
            m = helper()
            with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                restore(m, args.root, json.loads((args.root / 'private-state.json').read_text()))
        return
    if not args.apply:
        parser.error('explicit --apply is required')
    repo = Path(__file__).resolve().parents[1]
    output = repo / 'outputs/ai-conversation-quality-20260914/all-accounts-on'
    preflight = json.loads((output / 'account-preflight.json').read_text())
    name = 'all-quality-on-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    # Each attempt retains its own evidence, including preflight-only failures.
    output = output / name
    output.mkdir(mode=0o700)
    remote = '/tmp/' + name + '.py'
    root = RELEASE / '_rollback' / name
    store(output / 'execution.json', {'root': str(root), 'script': remote, 'requested_all_accounts_on': True})
    transfer = subprocess.run(['scp', '-F', SSH_CONFIG, '-o', 'BatchMode=yes', str(Path(__file__).resolve()),
                               'app-suite-candidate:' + remote], capture_output=True, text=True, timeout=40)
    if transfer.returncode:
        raise RuntimeError('rollout script transfer failed; production unchanged')
    command = ['sudo', '-n', 'python3', remote, '--remote', 'apply', '--root', str(root),
               '--account-hash', preflight['account_set_hash']]
    print('ROLLOUT_STARTED=' + name, flush=True)
    run = subprocess.run(['ssh', '-F', SSH_CONFIG, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                          '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4',
                          'app-suite-candidate', shlex.join(command)], capture_output=True, text=True, timeout=420)
    (output / 'execute.log').write_text(run.stdout + run.stderr)
    (output / 'execute.log').chmod(0o600)
    if run.returncode:
        raise RuntimeError('remote rollout failed; inspect ' + str(root) + ' and execute.log')
    result = json.loads(run.stdout.splitlines()[-1])
    store(output / 'result.json', result)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print('ALL_ACCOUNT_ROLLOUT_FAILED=' + message, file=sys.stderr)
        sys.exit(1)
