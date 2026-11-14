#!/usr/bin/env python3
"""Deploy the reviewed AI-quality candidate, retaining a tested image rollback.

Local build creates an immutable transfer bundle. Remote build uses only a
network-disabled container and synthetic databases. Deploy is a separate,
explicit phase; it backs up production before changing app-a's image.
Application output stays in private remote logs. No credentials are printed.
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
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.request


RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
BASE_IMAGE = 'xianyu-ai-manager:card-receipt-exclude-20260913'
QUALITY_KEYS = ('AI_REPLY_CONVERSATION_QUALITY_MODE', 'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS')


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(value: object, message: str) -> None:
    if not value:
        raise RuntimeError(message)


def save(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    path.chmod(0o600)


def run(argv: list[str], *, log: Path | None = None, env: dict | None = None,
        timeout: int = 240) -> str:
    completed = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=timeout)
    if log:
        log.write_text(completed.stdout + completed.stderr)
        log.chmod(0o600)
    if completed.returncode:
        # Exception text excludes command arguments, stdout and stderr.
        raise RuntimeError('command failed; private log=' + (log.name if log else 'not_saved'))
    return completed.stdout.strip()


def inspect_format(template: str) -> str:
    return run(['docker', 'inspect', '--format', template, CONTAINER])


def env_values(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        if line and not line.lstrip().startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip().strip('\"\'')
    return values


def atomic_env_update(path: Path, changes: dict[str, str | None]) -> None:
    lines = path.read_text().splitlines(keepends=True)
    lines = [line for line in lines if line.split('=', 1)[0].strip() not in changes]
    if lines and not lines[-1].endswith('\n'):
        lines[-1] += '\n'
    lines.extend(key + '=' + value + '\n' for key, value in changes.items() if value is not None)
    temp = path.with_name(path.name + '.ai-quality-new')
    with temp.open('x') as output:
        output.writelines(lines)
    temp.chmod(path.stat().st_mode & 0o777)
    os.replace(temp, path)


def check_live_base(spec: dict) -> None:
    require(inspect_format('{{.Config.Image}}') == spec['base_image'], 'production image changed')
    require(inspect_format('{{.State.Health.Status}}') == 'healthy', 'production is not healthy')
    require(env_values(RELEASE / 'manifest.env').get('APP_A_IMAGE') == spec['base_image'],
            'manifest image differs from the verified base')
    code = ('import hashlib,json,pathlib; names=' + repr(list(spec['base_hashes'])) +
            '; print(json.dumps({p:hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in names}))')
    actual = json.loads(run(['docker', 'exec', '-w', '/app', CONTAINER, 'python3', '-c', code]))
    require(actual == spec['base_hashes'], 'production source changed since capture')


def isolated(root: Path, image: str, script: str, *, name: str,
             database: str = ':memory:', extra: dict | None = None) -> str:
    argv = ['docker', 'run', '--rm', '--network', 'none', '--cpus', '1', '--memory', '1g',
            '--entrypoint', 'python3', '-w', '/app', '-v', str(root) + ':/review',
            '-e', 'PYTHONPATH=/app', '-e', 'DB_PATH=' + database,
            '-e', 'SQL_LOG_ENABLED=false', '-e', 'LOGURU_LEVEL=ERROR',
            '-e', QUALITY_KEYS[0] + '=off', '-e', QUALITY_KEYS[1] + '=',
            '-e', 'BASE_SUPPORT_PATH=/review/qa/base_support.py']
    for key, value in (extra or {}).items():
        argv += ['-e', key + '=' + value]
    return run(argv + [image, script], log=root / (name + '.log'))


def startup(root: Path, image: str) -> dict:
    name = root.name + '-startup'
    require(not run(['docker', 'ps', '-aq', '--filter', 'name=^/' + name + '$']),
            'an earlier startup container exists; inspect it before retrying')
    run(['docker', 'run', '-d', '--name', name, '--network', 'none', '--cpus', '1', '--memory', '1g',
         '-e', 'DB_PATH=/tmp/quality-startup.sqlite3', '-e', 'SQL_LOG_ENABLED=false',
         '-e', QUALITY_KEYS[0] + '=off', '-e', QUALITY_KEYS[1] + '=', image],
        log=root / 'startup-create.log')
    try:
        for _ in range(45):
            probe = subprocess.run(['docker', 'exec', name, 'python3', '-c',
                'import json,urllib.request; p=json.load(urllib.request.urlopen("http://127.0.0.1:8080/health/ready",timeout=2));'
                'assert p.get("status")=="ready"; assert p.get("migration_version")=="2026091403"; print("READY")'],
                capture_output=True, text=True, timeout=5)
            if probe.returncode == 0:
                return {'ready': True, 'migration': '2026091403', 'network': 'none',
                        'production_volumes_mounted': False}
            state = run(['docker', 'inspect', '--format', '{{.State.Status}}', name])
            require(state == 'running', 'isolated startup container stopped')
            time.sleep(2)
        raise RuntimeError('isolated startup readiness timed out')
    finally:
        run(['docker', 'logs', name], log=root / 'startup-private.log')
        run(['docker', 'rm', '-f', name], log=root / 'startup-cleanup.log')


def build_remote(root: Path, spec: dict) -> None:
    require(not (root / 'BUILD.json').exists(), 'build already completed; do not repeat')
    check_live_base(spec)
    for relative, expected in spec['bundle_hashes'].items():
        require(digest(root / relative) == expected, 'transferred file hash mismatch')
    run(['docker', 'build', '--network', 'none', '--pull=false',
         '--build-arg', 'BASE_IMAGE=' + spec['base_image'], '-f', str(root / 'candidate/Dockerfile.smoke'),
         '-t', spec['candidate_image'], str(root / 'candidate')], log=root / 'build.log')
    compile_code = ('import pathlib,py_compile; files=' + repr(list(spec['candidate_backend'])) +
                    '; [py_compile.compile("/app/"+p,doraise=True) for p in files]; print("COMPILE_PASS")')
    run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python3',
         spec['candidate_image'], '-c', compile_code], log=root / 'compile.log')
    smoke = isolated(root, spec['candidate_image'], '/review/qa/smoke.py', name='smoke')
    isolated(root, spec['candidate_image'], '/review/qa/rehearsal.py', name='candidate-rehearsal',
             database='/review/data/rehearsal.sqlite3', extra={'QUALITY_REHEARSAL_PHASE': 'candidate'})
    rollback = isolated(root, spec['base_image'], '/review/qa/rehearsal.py', name='rollback-rehearsal',
             database='/review/data/rehearsal.sqlite3', extra={'QUALITY_REHEARSAL_PHASE': 'rollback'})
    started = startup(root, spec['candidate_image'])
    result = {'status': 'PASS', 'candidate_image': spec['candidate_image'],
              'candidate_image_id': run(['docker', 'image', 'inspect', '--format', '{{.Id}}', spec['candidate_image']]),
              'smoke': json.loads(smoke.splitlines()[-1]), 'rollback': json.loads(rollback.splitlines()[-1]),
              'startup': started, 'production_changed': False}
    save(root / 'BUILD.json', result)
    print(json.dumps(result), flush=True)


SNAPSHOT_MIGRATION = r'''
import hashlib,json,sqlite3
from schema_migrations import MigrationRunner
p='/review/data/snapshot.sqlite3'
c=sqlite3.connect(p)
tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name<>'schema_migrations'")]
q=lambda s:'"'+s.replace('"','""')+'"'
columns={t:[r[1] for r in c.execute('PRAGMA table_info('+q(t)+')')] for t in tables}
def contents(t):
    h=hashlib.sha256()
    fields=','.join(q(v) for v in columns[t])
    for row in c.execute('SELECT '+fields+' FROM '+q(t)+' ORDER BY '+fields):
        h.update(repr(tuple(row)).encode());h.update(b'\n')
    return h.hexdigest()
before={t:contents(t) for t in tables}
fk_before=c.execute('PRAGMA foreign_key_check').fetchall()
runner=MigrationRunner(c,p,backup_enabled=False)
pending=[m.version for m in runner.migrations if m.version not in runner._applied_versions()]
assert pending==['2026091401','2026091402','2026091403']
assert runner.run()==pending
assert runner.run()==[]
assert all(contents(t)==before[t] for t in tables)
assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
assert c.execute('PRAGMA foreign_key_check').fetchall()==fk_before
print(json.dumps({'snapshot_migration':'PASS','versions':pending,'existing_tables_unchanged':len(tables),'foreign_key_violation_count':len(fk_before),'integrity':'ok'}))
c.close()
'''


def compose(image: str, log: Path) -> None:
    environment = dict(os.environ, APP_A_IMAGE=image,
        APP_A_ENV_FILE=str(RELEASE / 'env/app-a.env'),
        APP_A_CONFIG_FILE=str(RELEASE / 'env/global_config.yml'))
    run(['docker', 'compose', '-p', 'app-a-cloud', '-f', str(RELEASE / 'compose/app-a.cloud.yml'),
         'up', '-d', '--no-deps', '--wait', '--wait-timeout', '180', 'app-a'], env=environment, log=log)


def rollback_remote(root: Path, spec: dict) -> None:
    original = env_values(root / 'app-a.env.before')
    current = inspect_format('{{.Config.Image}}')
    require(current in (spec['base_image'], spec['candidate_image']), 'a different release is running')
    atomic_env_update(RELEASE / 'env/app-a.env', {k: original.get(k) for k in QUALITY_KEYS})
    atomic_env_update(RELEASE / 'manifest.env', {'APP_A_IMAGE': spec['base_image']})
    compose(spec['base_image'], root / 'rollback-compose.log')
    require(inspect_format('{{.Config.Image}}') == spec['base_image'], 'rollback image mismatch')
    require(inspect_format('{{.State.Health.Status}}') == 'healthy', 'rollback health failed')
    save(root / 'ROLLBACK.json', {'status': 'PASS', 'image': spec['base_image'], 'database_restored': False})


def deploy_remote(root: Path, spec: dict) -> None:
    build = json.loads((root / 'BUILD.json').read_text())
    require(build['status'] == 'PASS', 'build checks incomplete')
    require(run(['docker', 'image', 'inspect', '--format', '{{.Id}}', spec['candidate_image']])
            == build['candidate_image_id'], 'candidate image changed after validation')
    require(not (root / 'DEPLOY.json').exists(), 'deployment already recorded')
    check_live_base(spec)
    environment = dict(os.environ, APP_A_IMAGE=spec['candidate_image'],
        APP_A_ENV_FILE=str(RELEASE / 'env/app-a.env'),
        APP_A_CONFIG_FILE=str(RELEASE / 'env/global_config.yml'))
    run(['docker', 'compose', '-p', 'app-a-cloud', '-f', str(RELEASE / 'compose/app-a.cloud.yml'),
         'config', '--quiet'], env=environment, log=root / 'compose-preflight.log')
    rollback_dir = RELEASE / '_rollback' / root.name
    rollback_dir.mkdir(mode=0o700, exist_ok=False)
    for source, name in ((RELEASE / 'manifest.env', 'manifest.env.before'),
                         (RELEASE / 'env/app-a.env', 'app-a.env.before'),
                         (root / 'release.json', 'release.json'), (root / 'cloud.py', 'cloud.py')):
        shutil.copy2(source, rollback_dir / name)
        (rollback_dir / name).chmod(0o600)
    config = env_values(RELEASE / 'env/app-a.env')
    targets = {v.strip() for v in config.get('AI_REPLY_ORDER_CLOSURE_ACCOUNTS', '').split(',') if v.strip()}
    quota = {v.strip() for v in config.get('AI_REPLY_QUOTA_MEMORY_ACCOUNTS', '').split(',') if v.strip()}
    require(len(targets) == 1 and targets == quota and '*' not in targets, 'existing target whitelist is not unique')
    # Resolve the existing target on the server; never return its identifier.
    verify_target = ('import sqlite3; c=sqlite3.connect("file:/app/data/xianyu_data.db?mode=ro",uri=True); '
        'a=' + repr(next(iter(targets))) + '; r=c.execute("SELECT a.ai_enabled FROM ai_reply_settings a JOIN cookies c ON c.id=a.cookie_id WHERE c.id=?",(a,)).fetchone(); assert r and r[0]==1; print("TARGET_OK")')
    run(['docker', 'exec', CONTAINER, 'python3', '-c', verify_target], log=root / 'target-check.log')
    backup = '/app/data/backups/pre-' + root.name + '.sqlite3'
    code = ('import pathlib,sqlite3,os; p=pathlib.Path(' + repr(backup) + '); assert not p.exists(); '
            'p.parent.mkdir(exist_ok=True); s=sqlite3.connect("file:/app/data/xianyu_data.db?mode=ro",uri=True); '
            'd=sqlite3.connect(str(p)); s.backup(d); assert d.execute("PRAGMA integrity_check").fetchone()[0]=="ok"; '
            'd.close();s.close();os.chmod(p,0o600);print("BACKUP_PASS")')
    run(['docker', 'exec', CONTAINER, 'python3', '-c', code], log=root / 'backup.log')
    run(['docker', 'cp', CONTAINER + ':' + backup, str(rollback_dir / 'database.before.sqlite3')])
    shutil.copy2(rollback_dir / 'database.before.sqlite3', root / 'data/snapshot.sqlite3')
    (root / 'data/snapshot.sqlite3').chmod(0o600)
    (root / 'qa/snapshot.py').write_text(SNAPSHOT_MIGRATION)
    snapshot = isolated(root, spec['candidate_image'], '/review/qa/snapshot.py', name='snapshot-migration')
    (rollback_dir / 'rollback.sh').write_text('#!/bin/sh\nset -eu\nexec python3 ' +
        shlex.quote(str(rollback_dir / 'cloud.py')) + ' --remote rollback --root ' + shlex.quote(str(rollback_dir)) + '\n')
    (rollback_dir / 'rollback.sh').chmod(0o700)
    # Recheck immediately before the two atomic configuration changes.
    check_live_base(spec)
    try:
        atomic_env_update(RELEASE / 'env/app-a.env', {QUALITY_KEYS[0]: 'shadow',
                                                   QUALITY_KEYS[1]: next(iter(targets))})
        atomic_env_update(RELEASE / 'manifest.env', {'APP_A_IMAGE': spec['candidate_image']})
        compose(spec['candidate_image'], root / 'deploy-compose.log')
        require(inspect_format('{{.Config.Image}}') == spec['candidate_image'], 'deployed image mismatch')
        require(inspect_format('{{.State.Health.Status}}') == 'healthy', 'deployed image unhealthy')
        verify = ('import hashlib,json,pathlib,sqlite3,urllib.request; '
            'c=sqlite3.connect("file:/app/data/xianyu_data.db?mode=ro",uri=True); '
            'assert c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]=="2026091403"; '
            'assert c.execute("PRAGMA integrity_check").fetchone()[0]=="ok"; '
            'p=json.load(urllib.request.urlopen("http://127.0.0.1:8080/health/ready",timeout=5)); '
            'assert p.get("status")=="ready"; expected=' + repr(spec['candidate_backend']) + '; '
            'assert all(hashlib.sha256(pathlib.Path("/app/"+n).read_bytes()).hexdigest()==h for n,h in expected.items()); '
            'import os; from services.ai_conversation_state import quality_mode; '
            't=os.environ.get("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS","").split(","); assert len(t)==1 and t[0]; '
            'assert quality_mode(t[0])=="shadow" and quality_mode("not-in-rollout")=="off"; '
            'print(json.dumps({"ready":True,"migration":"2026091403","integrity":"ok","backend_hashes_match":True,"quality_mode":"shadow","quality_targets":1}))')
        state = json.loads(run(['docker', 'exec', '-w', '/app', CONTAINER, 'python3', '-c', verify], log=root / 'postverify.log'))
    except Exception:
        rollback_remote(rollback_dir, spec)
        save(root / 'DEPLOY.json', {'status': 'FAILED_ROLLED_BACK', 'rollback_dir': str(rollback_dir)})
        raise
    report = {'status': 'PASS', 'deployed_at_utc': datetime.now(timezone.utc).isoformat(),
              'image': spec['candidate_image'], 'rollback_image': spec['base_image'],
              'rollback_dir': str(rollback_dir), 'backup_persistent': True,
              'snapshot_migration': json.loads(snapshot.splitlines()[-1]), 'runtime': state}
    save(root / 'DEPLOY.json', report)
    save(rollback_dir / 'DEPLOY.json', report)
    print(json.dumps(report), flush=True)


def local(args: argparse.Namespace) -> None:
    repo = Path(__file__).resolve().parents[1]
    review = repo / 'outputs/ai-conversation-quality-20260914/release-review'
    ssh = ['ssh', '-F', '/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config',
           '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'app-suite-candidate']
    if args.phase == 'build':
        frozen = review / 'frozen-final-20260914T110926Z'
        final = json.loads((frozen / 'FINALIZE.json').read_text())
        candidate = repo / final['candidate']
        require(all(digest(repo / p) == h for p, h in final['source_sha256'].items()), 'maintenance source drift')
        require(all(digest(candidate / p) == h for p, h in final['candidate_file_sha256'].items()), 'candidate drift')
        name = 'ai-quality-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        root = review / name
        root.mkdir(mode=0o700)
        shutil.copytree(candidate, root / 'candidate')
        (root / 'qa').mkdir()
        (root / 'data').mkdir()
        shutil.copy2(__file__, root / 'cloud.py')
        for source, target in (('ops/ai_quality_release_smoke.py', 'smoke.py'),
                               ('ops/ai_quality_image_rehearsal.py', 'rehearsal.py'),
                               ('outputs/ai-conversation-quality-20260914/production-source/support_handoff.py', 'base_support.py')):
            shutil.copy2(repo / source, root / 'qa' / target)
        base = json.loads((review / 'deployment-request-baseline-20260914T1206.json').read_text())
        base_hashes = dict(base['source_sha256'])
        base_hashes['reply_server.py'] = digest(review / 'production-base-extra/reply_server.py')
        spec = {'base_image': BASE_IMAGE, 'base_hashes': base_hashes,
                'candidate_image': 'xianyu-ai-manager:' + name,
                'candidate_backend': {str(p.relative_to(candidate / 'backend')): digest(p)
                                      for p in (candidate / 'backend').rglob('*.py')},
                'bundle_hashes': {str(p.relative_to(root)): digest(p)
                                 for p in root.rglob('*') if p.is_file()}}
        save(root / 'release.json', spec)
        archive = root / 'bundle.tgz'
        with tarfile.open(archive, 'w:gz') as tar:
            for entry in ('candidate', 'qa', 'data', 'cloud.py', 'release.json'):
                tar.add(root / entry, arcname=entry)
        archive.chmod(0o600)
        remote = '/tmp/' + name
        run(ssh + [shlex.join(['mkdir', '-m', '700', remote])])
        transfer = ['scp', '-F', ssh[2], '-o', 'BatchMode=yes', str(archive), 'app-suite-candidate:' + remote + '/bundle.tgz']
        run(transfer, log=root / 'transfer.log')
        run(ssh + [shlex.join(['tar', '-xzf', remote + '/bundle.tgz', '-C', remote])])
        print('DEPLOYMENT_RUN=' + str(root.relative_to(repo)), flush=True)
    else:
        require(args.run, '--run is required for deployment')
        root = (repo / args.run).resolve()
        require(root.parent == review.resolve() and re.fullmatch(r'ai-quality-\d{8}T\d{6}Z', root.name), 'invalid run directory')
        remote = '/tmp/' + root.name
    result = run(ssh + [shlex.join(['sudo', '-n', 'python3', remote + '/cloud.py',
                                  '--remote', args.phase, '--root', remote])],
                 log=root / (args.phase + '-remote.log'), timeout=600)
    print(result, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('build', 'deploy'))
    parser.add_argument('--run')
    parser.add_argument('--remote', choices=('build', 'deploy', 'rollback'))
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.remote:
        root = args.root.resolve()
        require(re.fullmatch(r'ai-quality-\d{8}T\d{6}Z', root.name), 'invalid release identity')
        spec = json.loads((root / 'release.json').read_text())
        # One deployment writer; does not lock or interrupt the live service.
        with (RELEASE / '.ai-quality-release.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            {'build': build_remote, 'deploy': deploy_remote, 'rollback': rollback_remote}[args.remote](root, spec)
    else:
        require(args.phase, '--phase is required')
        local(args)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        detail = (': ' + str(exc)) if isinstance(exc, RuntimeError) else ''
        print('AI_QUALITY_RELEASE_FAILED=' + type(exc).__name__ + detail, file=sys.stderr)
        sys.exit(1)
