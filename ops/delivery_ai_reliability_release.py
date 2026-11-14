#!/usr/bin/env python3
"""Atomic App-A release driver for durable delivery/AI reply recovery.

The driver is copied byte-for-byte into one reviewed release directory as
``release.py``.  It builds only the declared backend overlay, rehearses schema
1602 against a copy of the live SQLite database, performs at most one App-A
compose reload, and keeps rollback as an independently authorized image-only
operation.  A database backup is retained for evidence; rollback never restores
it.
"""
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
import shlex
import shutil
import subprocess
import tempfile
import time


RELEASE = Path('/opt/app-suite-cloud/releases/cutover-20260827')
CONTAINER = 'app-a-cloud-app-a-1'
LOCK = RELEASE / '.ai-quality-release.lock'
EXPECTED_SCHEMA = '2026091602'
PRIOR_SCHEMA = '2026091601'
SETTLEMENT_ROUTES = 20
RECOVERY_TABLES = {'reply_recovery_jobs', 'reply_recovery_segments'}
EXPECTED_TASK_FILES = {
    'XianyuAutoAsync.py',
    'ai_reply_engine.py',
    'services/ai_turn_budget.py',
    'invite_bridge.py',
    'invite_bridge_poller.py',
    'services/chat_reply_reliability.py',
    'services/ai_conversation_state.py',
    'application_runtime.py',
    'schema_migrations.py',
    'services/ai_reply_recovery.py',
    'services/ai_reply_recovery_runtime.py',
}
DOCKERFILE = 'ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n'
HEX64 = re.compile(r'^[0-9a-f]{64}$')
RELEASE_ID = re.compile(r'^delivery-ai-reliability-\d{8}T\d{6}Z$')


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(path: Path) -> str:
    return sha(path.read_bytes())


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, 'cannot load helper: ' + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=path.name + '.reliability-', dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)


def save(path: Path, value: object, mode: int = 0o600) -> None:
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode(), mode)


def runtime_environment(image: str) -> dict[str, str]:
    return dict(
        os.environ,
        APP_A_IMAGE=image,
        APP_A_ENV_FILE=str(RELEASE / 'env/app-a.env'),
        APP_A_CONFIG_FILE=str(RELEASE / 'env/global_config.yml'),
    )


def compose() -> list[str]:
    return ['docker', 'compose', '-p', 'app-a-cloud', '-f', str(RELEASE / 'compose/app-a.cloud.yml')]


def validate_manifest(root: Path, manifest: dict) -> None:
    release_id = manifest.get('release_id')
    require(isinstance(release_id, str) and RELEASE_ID.fullmatch(release_id), 'invalid release_id')
    require(root.name == release_id, 'release directory identity mismatch')
    require(manifest.get('image') == 'xianyu-ai-manager:' + release_id, 'image tag is not release identity')
    require(manifest.get('expected_schema') == EXPECTED_SCHEMA, 'unexpected target schema')
    require(manifest.get('prior_schema') == PRIOR_SCHEMA, 'unexpected prior schema')
    baseline = manifest.get('baseline')
    require(isinstance(baseline, dict), 'baseline missing')
    for key in ('runtime', 'full_inventory', 'release_files', 'database_report'):
        require(key in baseline, 'baseline missing ' + key)
    require(baseline['database_report'].get('schema') == PRIOR_SCHEMA, 'baseline schema is not 1601')
    require(len(baseline['full_inventory']) == 487, 'baseline whole inventory is not the reviewed 487-file set')
    require(len(baseline['database_report'].get('settlement_counts', {})) == 8, 'baseline settlement table set is not eight tables')
    runtime = baseline['runtime']
    require(runtime.get('image_id') == runtime.get('persistent_image_id'), 'runtime and persistent baseline image differ')
    require(set(manifest.get('task_files', {})) == EXPECTED_TASK_FILES, 'task_files must be exactly the 11 reviewed backend paths')
    require(all(HEX64.fullmatch(v or '') for v in manifest['task_files'].values()), 'invalid task file digest')
    require(not any(name.startswith(('static/', 'frontend/')) for name in manifest['task_files']), 'frontend/static overlay forbidden')
    qa_files = manifest.get('qa_files')
    require(isinstance(qa_files, dict) and 'verify.py' in qa_files, 'qa_files must include verify.py')
    require(all(not Path(name).is_absolute() and '..' not in Path(name).parts and name not in {'', '.'} for name in qa_files),
            'invalid QA relative path')
    require(all(HEX64.fullmatch(v or '') for v in qa_files.values()), 'invalid QA digest')
    for field in ('release_script_sha256', 'support_sha256', 'runtime_support_sha256'):
        require(HEX64.fullmatch(str(manifest.get(field, ''))) is not None, 'invalid ' + field)


def validate_payload(root: Path, manifest: dict) -> None:
    candidate = root / 'candidate'
    actual = {p.relative_to(candidate).as_posix() for p in candidate.rglob('*') if p.is_file()}
    require(actual == set(manifest['task_files']), 'candidate contains missing or undeclared files')
    require(not any(p.is_symlink() for p in candidate.rglob('*')), 'candidate cannot contain symlinks')
    for name, expected in manifest['task_files'].items():
        require(digest(candidate / name) == expected, 'candidate digest changed: ' + name)
    qa = root / 'qa'
    actual_qa = {p.relative_to(qa).as_posix() for p in qa.rglob('*') if p.is_file()}
    require(actual_qa == set(manifest['qa_files']), 'qa contains missing or undeclared files')
    require(not any(p.is_symlink() for p in qa.rglob('*')), 'qa cannot contain symlinks')
    for name, expected in manifest['qa_files'].items():
        require(digest(qa / name) == expected, 'qa digest changed: ' + name)
    require((root / 'Dockerfile').read_text() == DOCKERFILE, 'Dockerfile scope changed')


def load_bundle(root: Path):
    manifest = json.loads((root / 'release.json').read_text())
    validate_manifest(root, manifest)
    require(digest(root / 'release.py') == manifest['release_script_sha256'], 'release driver changed')
    require(digest(root / 'support.py') == manifest['support_sha256'], 'support helper changed')
    require(digest(root / 'runtime_support.py') == manifest['runtime_support_sha256'], 'runtime helper changed')
    support = load_module(root / 'support.py', 'delivery_ai_support')
    runtime = load_module(root / 'runtime_support.py', 'delivery_ai_runtime_support')
    env = lambda image=manifest['image']: runtime_environment(image)
    support.environment = env
    runtime.environment = env
    runtime.IMAGE = manifest['image']
    return manifest, support, runtime


def bind_fixed_image(support, runtime, image_id: str) -> None:
    require(image_id.startswith('sha256:') and len(image_id) == 71, 'invalid fixed image id')
    env = lambda image=image_id: runtime_environment(image)
    support.environment = env
    runtime.environment = env
    runtime.IMAGE = image_id


def inventory(support, runtime, image: str | None = None) -> dict[str, str]:
    if image is None:
        command = ['docker', 'exec', '-i', CONTAINER, 'python3', '-']
    else:
        command = [
            'docker', 'run', '--rm', '-i', '--pull=never', '--network', 'none', '--cpus', '0.5', '--memory', '768m',
            '--pids-limit', '128', '--entrypoint', 'python3', image, '-'
        ]
    return json.loads(support.run(command, data=runtime.INVENTORY.encode(), timeout=120))


DETAIL_REPORT = r'''
import hashlib,json,os,sqlite3
from pathlib import Path
db=sqlite3.connect(Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
def hashed(rows): return hashlib.sha256(json.dumps(rows,ensure_ascii=False,default=str,separators=(',',':')).encode()).hexdigest()
versions=[r[0] for r in db.execute('SELECT version FROM schema_migrations ORDER BY version')]
settlement=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%' ORDER BY name")]
recovery=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('reply_recovery_jobs','reply_recovery_segments') ORDER BY name")]
out={'versions':versions,
 'settlement_hashes':{n:hashed(db.execute('SELECT * FROM "'+n+'"').fetchall()) for n in settlement},
 'settlement_counts':{n:db.execute('SELECT COUNT(*) FROM "'+n+'"').fetchone()[0] for n in settlement},
 'recovery_tables':recovery,
 'recovery_counts':{n:db.execute('SELECT COUNT(*) FROM "'+n+'"').fetchone()[0] for n in recovery}}
db.close();print(json.dumps(out))
'''


def database_report(support) -> dict:
    base = support.database_report()
    details = json.loads(support.run(
        ['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'],
        data=DETAIL_REPORT.encode(), timeout=45,
    ))
    return {**base, **details}


def environment_digest(container: dict) -> str:
    return sha(json.dumps(sorted(container['Config'].get('Env') or [])).encode())


def mounts_digest(container: dict) -> str:
    return sha(json.dumps(sorted(container.get('Mounts') or [], key=lambda value: value['Destination']), sort_keys=True).encode())


def stable_database(report: dict) -> dict:
    return {key: report.get(key) for key in ('policies', 'accounts', 'schema', 'settlement_counts', 'refresh_states')}


def check_before(manifest: dict, support, runtime, *, database: bool = True) -> tuple[dict, dict | None]:
    baseline = manifest['baseline']
    base_runtime = baseline['runtime']
    current = support.inspect(CONTAINER)
    require(current['Id'] == base_runtime['container_id'], 'production container changed since baseline')
    require(current['Image'] == base_runtime['image_id'], 'production image changed since baseline')
    require(current.get('State', {}).get('Health', {}).get('Status') == 'healthy', 'production is not healthy')
    require(current.get('RestartCount') == base_runtime.get('restarts') == 0, 'production restart count changed')
    require(not current.get('State', {}).get('OOMKilled'), 'production reports OOMKilled')
    require(environment_digest(current) == base_runtime['environment_sha256'], 'production environment changed')
    require(mounts_digest(current) == base_runtime['mounts_sha256'], 'production mounts changed')
    require(runtime.files_fingerprint() == baseline['release_files'], 'release configuration changed')
    require(inventory(support, runtime) == baseline['full_inventory'], 'production whole inventory changed')
    persistent = support.inspect(base_runtime['persistent_image'])
    require(persistent['Id'] == base_runtime['persistent_image_id'], 'persistent baseline image tag changed')
    report = None
    if database:
        report = database_report(support)
        require(stable_database(report) == stable_database(baseline['database_report']), 'production database baseline changed')
        require(report['health'].get('migration_version') == PRIOR_SCHEMA, 'production ready schema changed')
        require(set(report['settlement_counts']) == set(baseline['database_report']['settlement_counts']), 'settlement table set changed')
    return current, report


def qa_run(root: Path, support, image: str, mode: str, *, compatibility: Path | None = None,
           migration: Path | None = None) -> dict:
    evidence = root / 'qa-results' / mode
    evidence.mkdir(parents=True, mode=0o700, exist_ok=False)
    command = [
        'docker', 'run', '--rm', '-i', '--pull=never', '--network', 'none', '--cpus', '0.5', '--memory', '768m',
        '--pids-limit', '128', '--mount', f'type=bind,source={root}/qa,target=/qa,readonly',
        '--mount', f'type=bind,source={evidence},target=/evidence',
        '-e', 'PYTHONPATH=/qa:/app', '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LOGURU_LEVEL=ERROR',
    ]
    if compatibility is not None:
        command += ['--mount', f'type=bind,source={compatibility},target=/compat']
    if migration is not None:
        command += ['--mount', f'type=bind,source={migration},target=/migration']
    command += ['--entrypoint', 'python3', image, '/qa/verify.py', '--mode', mode, '--output', '/evidence']
    if compatibility is not None:
        command += ['--database', '/compat/compatibility.sqlite3']
    if migration is not None:
        command += ['--database', '/migration/working.sqlite3']
    output = support.run(command, timeout=240, log=root / (mode + '.log'))
    lines = output.decode().strip().splitlines()
    require(lines, 'QA emitted no result: ' + mode)
    result = json.loads(lines[-1])
    require(result.get('status') == 'PASS', 'QA failed: ' + mode)
    return result


def startup(root: Path, manifest: dict, support, image_id: str) -> dict:
    name = manifest['release_id'] + '-startup'
    require(subprocess.run(['docker', 'inspect', name], capture_output=True, timeout=10).returncode != 0,
            'startup verification container already exists')
    support.run([
        'docker', 'run', '-d', '--pull=never', '--name', name, '--network', 'none', '--cpus', '0.5', '--memory', '768m',
        '--pids-limit', '128', '-e', 'DB_PATH=/tmp/delivery-ai-reliability-startup.sqlite3',
        '-e', 'SQL_LOG_ENABLED=false', '-e', 'LOGURU_LEVEL=ERROR', '-e', 'PYTHONDONTWRITEBYTECODE=1', image_id,
    ], timeout=30)
    probe = (
        "import json,urllib.request;"
        "h=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2));"
        "assert h['status']=='ready' and h['migration_version']=='" + EXPECTED_SCHEMA + "';"
        "o=json.load(urllib.request.urlopen('http://127.0.0.1:8080/openapi.json',timeout=2));"
        "n=sum(1 for p,m in o['paths'].items() if p.startswith('/api/settlements') for k in m if k in ('get','post','put'));"
        "assert n==" + str(SETTLEMENT_ROUTES) + ";"
        "print(json.dumps({'status':'PASS','ready':h,'openapi':{'settlement_routes':n,'path_count':len(o['paths'])}}))"
    )
    result = None
    try:
        state = support.inspect(name)
        require(not state.get('Mounts') and state['HostConfig']['NetworkMode'] == 'none', 'startup verification is not isolated')
        for _ in range(60):
            process = subprocess.run(['docker', 'exec', name, 'python3', '-c', probe], capture_output=True, timeout=6)
            if process.returncode == 0:
                result = json.loads(process.stdout.decode().strip().splitlines()[-1])
                result.update({'network': 'none', 'production_mounts': False})
                return result
            require(support.inspect(name)['State']['Running'], 'candidate startup process exited')
            time.sleep(1)
        raise RuntimeError('candidate default entrypoint did not become ready')
    finally:
        try:
            support.run(['docker', 'logs', name], timeout=30, log=root / 'startup.log')
        finally:
            support.run(['docker', 'rm', '-f', '-v', name], timeout=30)


def build(root: Path) -> dict:
    manifest, support, runtime = load_bundle(root)
    require(not (root / 'BUILD.json').exists(), 'BUILD.json already exists; inspect existing receipt')
    validate_payload(root, manifest)
    check_before(manifest, support, runtime)
    baseline = manifest['baseline']
    base = support.inspect(baseline['runtime']['persistent_image_id'])
    require(base['Id'] == baseline['runtime']['persistent_image_id'], 'base image id changed')
    require(inventory(support, runtime, base['Id']) == baseline['full_inventory'], 'base image whole inventory differs from baseline')
    pinned = manifest['image'] + '-base'
    support.run(['docker', 'tag', base['Id'], pinned])
    require(support.inspect(pinned)['Id'] == base['Id'], 'fixed base tag does not resolve to expected image id')
    support.run([
        'docker', 'build', '--network', 'none', '--pull=false', '--build-arg', 'BASE_IMAGE=' + pinned,
        '-t', manifest['image'], '.',
    ], cwd=root, timeout=300, log=root / 'docker-build.log')
    candidate = support.inspect(manifest['image'])
    require(candidate['Config'] == base['Config'], 'candidate image Config differs from base')
    layers = base['RootFS']['Layers']
    require(candidate['RootFS']['Layers'][:len(layers)] == layers, 'candidate RootFS does not inherit pinned base')
    expected_inventory = {**baseline['full_inventory'], **manifest['task_files']}
    candidate_inventory = inventory(support, runtime, candidate['Id'])
    require(candidate_inventory == expected_inventory, 'candidate whole inventory differs from declared backend overlay')
    static_before = {k: v for k, v in baseline['full_inventory'].items() if k.startswith('static/')}
    static_after = {k: v for k, v in candidate_inventory.items() if k.startswith('static/')}
    require(static_after == static_before, 'candidate changed current static assets')
    candidate_qa = qa_run(root, support, candidate['Id'], 'candidate')
    compatibility = root / 'synthetic-compatibility'
    compatibility.mkdir(mode=0o700, exist_ok=False)
    new_compat = qa_run(root, support, candidate['Id'], 'new-compat', compatibility=compatibility)
    old_compat = qa_run(root, support, base['Id'], 'old-compat', compatibility=compatibility)
    start = startup(root, manifest, support, candidate['Id'])
    check_before(manifest, support, runtime)
    record = {
        'status': 'PASS', 'recorded_utc': now(), 'image': manifest['image'], 'image_id': candidate['Id'],
        'base_image_id': base['Id'], 'inventory': candidate_inventory, 'candidate': candidate_qa,
        'new_compat': new_compat, 'old_compat': old_compat, 'startup': start, 'production_unchanged': True,
    }
    save(root / 'BUILD.json', record)
    return record


def copy_database(root: Path, manifest: dict, support) -> tuple[str, dict, Path]:
    backup = '/app/backups/' + manifest['release_id'] + '.sqlite3'
    code = (
        "import json,os,sqlite3;from pathlib import Path\n"
        "p=Path(" + repr(backup) + ");assert not p.exists()\n"
        "s=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()\n"
        "a=sqlite3.connect(s.as_uri()+'?mode=ro',uri=True,timeout=10);b=sqlite3.connect(p)\n"
        "a.backup(b,pages=256,sleep=.01);assert b.execute('PRAGMA quick_check').fetchone()[0]=='ok'\n"
        "b.close();a.close();p.chmod(0o600)\n"
        "print(json.dumps({'quick_check':'ok','bytes':p.stat().st_size,'mode':oct(p.stat().st_mode & 0o777)}))\n"
    )
    info = json.loads(support.run(
        ['docker', 'exec', '-i', '-w', '/app', CONTAINER, 'python3', '-'], data=code.encode(), timeout=120,
        log=root / 'database-backup.log',
    ))
    require(info['quick_check'] == 'ok' and info['mode'] == '0o600', 'database backup integrity or mode failed')
    private = root / 'private-migration'
    private.mkdir(mode=0o700, exist_ok=False)
    support.run(['docker', 'cp', CONTAINER + ':' + backup, str(private / 'working.sqlite3')], timeout=90,
                log=root / 'database-copy.log')
    (private / 'working.sqlite3').chmod(0o600)
    return backup, info, private


def install_rollback_bundle(root: Path, manifest: dict, prepared: dict, config_files: list[str]) -> Path:
    rollback = RELEASE / '_rollback' / manifest['release_id']
    rollback.mkdir(mode=0o700, exist_ok=False)
    for name in ('release.py', 'support.py', 'runtime_support.py', 'release.json', 'BUILD.json'):
        target = rollback / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, target)
        target.chmod(0o600)
    rollback_configs = {}
    for name in config_files:
        target = rollback / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(RELEASE / name, target)
        target.chmod(0o600)
        rollback_configs[name] = digest(target)
    require(rollback_configs == prepared['files'], 'rollback configuration backup does not match prepared freeze')
    qa_target = rollback / 'qa'
    qa_target.mkdir(mode=0o700)
    for name in manifest['qa_files']:
        target = qa_target / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / 'qa' / name, target)
        target.chmod(0o600)
    wrapper = rollback_wrapper(rollback)
    atomic(rollback / 'rollback.sh', wrapper.encode(), 0o700)
    prepared['rollback_dir'] = str(rollback)
    prepared['rollback_config_files'] = rollback_configs
    save(rollback / 'PREPARED.json', prepared)
    return rollback


def rollback_wrapper(rollback: Path) -> str:
    return (
        '#!/bin/sh\nset -eu\nexec sudo -n python3 ' + shlex.quote(str(rollback / 'release.py'))
        + ' rollback --root ' + shlex.quote(str(rollback)) + ' "$@"\n'
    )


def prepare(root: Path) -> dict:
    manifest, support, runtime = load_bundle(root)
    require(not (root / 'PREPARED.json').exists(), 'PREPARED.json already exists; inspect existing receipt')
    build_record = json.loads((root / 'BUILD.json').read_text())
    require(build_record.get('status') == 'PASS', 'BUILD.json is not PASS')
    require(support.inspect(manifest['image'])['Id'] == build_record['image_id'], 'candidate tag changed after build')
    bind_fixed_image(support, runtime, build_record['image_id'])
    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current, before = check_before(manifest, support, runtime)
        require(before is not None, 'database baseline unavailable')
        candidate = support.inspect(build_record['image_id'])
        compose_hash = runtime.check_compose(current, candidate)
        backup, backup_info, private = copy_database(root, manifest, support)
        migration = qa_run(root, support, build_record['image_id'], 'migration', migration=private)
        require(migration.get('schema') in (None, EXPECTED_SCHEMA), 'migration QA reported unexpected schema')
        current_after, after = check_before(manifest, support, runtime)
        require(after is not None and stable_database(after) == stable_database(before), 'prepare changed production database')
        require(after['settlement_hashes'] == before['settlement_hashes'], 'prepare changed settlement ledger')
        require(current_after['Id'] == current['Id'], 'production app changed during prepare')
        prepared = {
            'status': 'PASS', 'recorded_utc': now(), 'image_id': build_record['image_id'],
            'before': after, 'runtime': runtime.runtime_signature(current_after),
            'other_services': runtime.other_services(), 'files': runtime.files_fingerprint(),
            'compose_hash': compose_hash, 'database_backup': backup, 'backup_info': backup_info,
            'migration': migration, 'manifest_mode': (RELEASE / 'manifest.env').stat().st_mode & 0o777,
            'release_sha256': digest(root / 'release.json'), 'database_restored': False,
            'rollback_policy': 'image-only; preserve upgraded database',
        }
        # Build the independent rollback package before publishing PREPARED.
        # A partial rollback copy therefore cannot authorize apply.
        install_rollback_bundle(root, manifest, prepared, list(support.CONFIG_FILES))
        save(root / 'PREPARED.json', prepared)
        return prepared


def canonical_json_sha(value: object) -> str:
    return sha(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())


def gate_evidence(root: Path, gate: dict, key: str) -> tuple[Path, dict]:
    require(isinstance(gate, dict) and gate.get('status') == 'PASS', 'PRE_RELEASE_PASS missing PASS ' + key)
    relative = gate.get('evidence_path')
    require(isinstance(relative, str) and relative, 'PRE_RELEASE_PASS missing evidence path: ' + key)
    relpath = Path(relative)
    require(not relpath.is_absolute() and '..' not in relpath.parts and relpath not in (Path('.'), Path('')),
            'PRE_RELEASE_PASS invalid evidence path: ' + key)
    gates = root / 'gates'
    require(gates.is_dir() and not gates.is_symlink(), 'PRE_RELEASE_PASS gates directory missing or symlinked')
    path = gates / relpath
    require(path.is_file() and not path.is_symlink(), 'PRE_RELEASE_PASS evidence missing or symlinked: ' + key)
    current = gates
    for part in relpath.parts[:-1]:
        current = current / part
        require(not current.is_symlink(), 'PRE_RELEASE_PASS evidence parent is symlinked: ' + key)
    require(path.resolve().is_relative_to(gates.resolve()), 'PRE_RELEASE_PASS evidence escaped gates: ' + key)
    expected = str(gate.get('evidence_sha256', ''))
    require(HEX64.fullmatch(expected) is not None and digest(path) == expected,
            'PRE_RELEASE_PASS evidence digest mismatch: ' + key)
    evidence = json.loads(path.read_text())
    require(isinstance(evidence, dict) and evidence.get('status') == 'PASS', 'underlying gate evidence is not PASS: ' + key)
    return path, evidence


def validate_pre_release_pass(root: Path, manifest: dict, build_record: dict) -> dict:
    receipt = json.loads((root / 'PRE_RELEASE_PASS.json').read_text())
    require(receipt.get('status') == 'PASS', 'PRE_RELEASE_PASS is not PASS')
    require(receipt.get('release_sha256') == digest(root / 'release.json'), 'PRE_RELEASE_PASS release binding mismatch')
    require(receipt.get('build_sha256') == digest(root / 'BUILD.json'), 'PRE_RELEASE_PASS build binding mismatch')
    require(receipt.get('task_files') == manifest['task_files'], 'PRE_RELEASE_PASS source binding mismatch')
    require(receipt.get('qa_files') == manifest['qa_files'], 'PRE_RELEASE_PASS QA file binding mismatch')
    evidence = {key: gate_evidence(root, receipt.get(key), key)[1] for key in ('qa', 'wof', 'provider_evidence')}
    require(evidence['qa'].get('image_id') == build_record.get('image_id'), 'QA gate is not bound to BUILD image id')
    provider = evidence['provider_evidence']
    provider_bound = (
        provider.get('source_hashes') == manifest['task_files']
        or provider.get('task_files') == manifest['task_files']
        or provider.get('manifest_sha256') == digest(root / 'release.json')
        or provider.get('release_sha256') == digest(root / 'release.json')
    )
    require(provider_bound, 'provider evidence is not bound to reviewed source/release')
    expected_summary = canonical_json_sha({key: value for key, value in receipt.items() if key != 'summary_sha256'})
    require(receipt.get('summary_sha256') == expected_summary, 'PRE_RELEASE_PASS summary digest mismatch')
    require(build_record.get('status') == 'PASS', 'bound BUILD is not PASS')
    return receipt


def create_marker(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def compose_once(root: Path, image: str, receipt_name: str, log_name: str) -> dict:
    command = compose() + ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '150', 'app-a']
    try:
        process = subprocess.run(command, env=runtime_environment(image), capture_output=True, timeout=180)
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout or b''
        stderr = error.stderr or b''
        if isinstance(stdout, str):
            stdout = stdout.encode()
        if isinstance(stderr, str):
            stderr = stderr.encode()
        atomic(root / log_name, stdout + stderr)
        record = {
            'status': 'UNKNOWN', 'timed_out': True, 'reload_commands': 1, 'finished_utc': now(),
            'instruction': 'inspect current state; never repeat this compose command automatically',
        }
        save(root / receipt_name, record)
        save(root / 'UNKNOWN.json', {'status': 'UNKNOWN', 'phase': receipt_name, 'recorded_utc': now()})
        raise RuntimeError('compose result unknown after timeout; inspect receipts and current state before any further action') from error
    atomic(root / log_name, process.stdout + process.stderr)
    record = {
        'status': 'PASS' if process.returncode == 0 else 'FAIL', 'exit_code': process.returncode,
        'timed_out': False, 'reload_commands': 1, 'finished_utc': now(),
    }
    save(root / receipt_name, record)
    require(process.returncode == 0, 'compose reload failed; do not issue a second reload')
    return record


def apply(root: Path) -> dict:
    manifest, support, runtime = load_bundle(root)
    build_record = json.loads((root / 'BUILD.json').read_text())
    prepared = json.loads((root / 'PREPARED.json').read_text())
    require(build_record.get('status') == 'PASS' and prepared.get('status') == 'PASS', 'BUILD/PREPARED gate failed')
    require(prepared.get('release_sha256') == digest(root / 'release.json'), 'prepared release binding changed')
    require(rollback_dependencies(root, manifest, prepared), 'rollback package incomplete or changed')
    bind_fixed_image(support, runtime, prepared['image_id'])
    pre_release = validate_pre_release_pass(root, manifest, build_record)
    validate_payload(root, manifest)
    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current, report = check_before(manifest, support, runtime)
        require(report is not None, 'database guard unavailable')
        require(support.inspect(manifest['image'])['Id'] == prepared['image_id'] == build_record['image_id'], 'candidate image tag drift')
        require(runtime.runtime_signature(current) == prepared['runtime'], 'runtime configuration changed after prepare')
        require(runtime.check_compose(current, support.inspect(prepared['image_id'])) == prepared['compose_hash'], 'compose changed after prepare')
        require(runtime.other_services() == prepared['other_services'], 'other production services changed after prepare')
        require(runtime.files_fingerprint() == prepared['files'], 'release configuration changed after prepare')
        require(report['policies'] == prepared['before']['policies'], 'account/AI policy changed after prepare')
        require(report['settlement_hashes'] == prepared['before']['settlement_hashes'], 'settlement ledger changed after prepare')
        require(report['versions'] == prepared['before']['versions'], 'migration ledger changed after prepare')
        raw = (RELEASE / 'manifest.env').read_bytes()
        require(sha(raw) == prepared['files']['manifest.env'], 'manifest.env changed after prepare')
        require(re.findall(r'^APP_A_IMAGE=(.*)$', raw.decode(), re.M) == [manifest['baseline']['runtime']['persistent_image']],
                'persistent image pointer changed after prepare')
        marker = RELEASE / '_rollback' / (manifest['release_id'] + '.attempted')
        create_marker(marker, str(root) + '\n')
        save(root / 'ATTEMPT.json', {
            'status': 'RECORDED', 'recorded_utc': now(), 'old_container': current['Id'],
            'image': manifest['image'], 'image_id': prepared['image_id'], 'reload_commands': 1,
            'pre_release_summary_sha256': pre_release['summary_sha256'],
        })
        updated = re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + prepared['image_id'], raw.decode(), flags=re.M).encode()
        support.atomic(RELEASE / 'manifest.env', updated, prepared['manifest_mode'])
        compose_once(root, prepared['image_id'], 'RELOAD.json', 'compose.log')
    return verify(root)


def rollback_dependencies(root: Path, manifest: dict, prepared: dict) -> bool:
    rollback = Path(prepared['rollback_dir'])
    if not (rollback / 'rollback.sh').is_file() or not os.access(rollback / 'rollback.sh', os.X_OK):
        return False
    if (rollback / 'rollback.sh').read_text() != rollback_wrapper(rollback):
        return False
    names = ('release.py', 'support.py', 'runtime_support.py', 'release.json', 'BUILD.json', 'PREPARED.json')
    if not all((rollback / name).is_file() and digest(rollback / name) == digest(root / name) for name in names):
        return False
    if prepared.get('rollback_config_files') != prepared.get('files'):
        return False
    if not all((rollback / name).is_file() and digest(rollback / name) == expected
               for name, expected in prepared.get('rollback_config_files', {}).items()):
        return False
    return all((rollback / 'qa' / name).is_file() and digest(rollback / 'qa' / name) == expected
               for name, expected in manifest['qa_files'].items())


def verify(root: Path) -> dict:
    manifest, support, runtime = load_bundle(root)
    build_record = json.loads((root / 'BUILD.json').read_text())
    prepared = json.loads((root / 'PREPARED.json').read_text())
    current = support.inspect(CONTAINER)
    report = database_report(support)
    current_inventory = inventory(support, runtime)
    baseline = manifest['baseline']
    old_settlement_names = set(baseline['database_report']['settlement_counts'])
    static_before = {k: v for k, v in baseline['full_inventory'].items() if k.startswith('static/')}
    static_after = {k: v for k, v in current_inventory.items() if k.startswith('static/')}
    current_files = runtime.files_fingerprint()
    manifest_values = re.findall(r'^APP_A_IMAGE=(.*)$', (RELEASE / 'manifest.env').read_text(), re.M)
    checks = {
        'candidate_image_id': current['Image'] == build_record['image_id'] == prepared['image_id'],
        'new_application_instance': current['Id'] != baseline['runtime']['container_id'],
        'started_after_baseline': current['State']['StartedAt'] != baseline['runtime']['started_at'],
        'healthy_ready': current.get('State', {}).get('Health', {}).get('Status') == 'healthy' and report['health'].get('status') == 'ready',
        'schema_1602': report.get('schema') == EXPECTED_SCHEMA and report['health'].get('migration_version') == EXPECTED_SCHEMA,
        'only_1602_migration': (set(prepared['before']['versions']).issubset(set(report['versions']))
                                and set(report['versions']) - set(prepared['before']['versions']) == {EXPECTED_SCHEMA}),
        'recovery_tables_only': set(report['recovery_tables']) == RECOVERY_TABLES,
        'whole_inventory': current_inventory == build_record['inventory'],
        'static_unchanged': static_after == static_before,
        'eight_settlement_tables': set(report['settlement_counts']) == old_settlement_names and len(old_settlement_names) == 8,
        'settlement_ledger_preserved': all(report['settlement_hashes'].get(name) == prepared['before']['settlement_hashes'].get(name)
                                           for name in old_settlement_names),
        'policy_preserved': report['policies'] == prepared['before']['policies'] and report['accounts'] == prepared['before']['accounts'],
        'runtime_configuration': runtime.runtime_signature(current) == prepared['runtime'],
        'other_services': runtime.other_services() == prepared['other_services'],
        'non_manifest_config': all(current_files[name] == prepared['files'][name]
                                   for name in support.CONFIG_FILES if name != 'manifest.env'),
        'persistent_manifest': manifest_values == [build_record['image_id']],
        'restart_oom': current.get('RestartCount') == 0 and not current.get('State', {}).get('OOMKilled'),
        'rollback_image': support.inspect(baseline['runtime']['persistent_image'])['Id'] == baseline['runtime']['persistent_image_id'],
        'rollback_dependencies': rollback_dependencies(root, manifest, prepared),
        'old_compatibility_proven': build_record.get('old_compat', {}).get('status') == 'PASS',
    }
    result = {
        'status': 'PASS' if all(checks.values()) else 'FAIL', 'recorded_utc': now(), 'checks': checks,
        'image': manifest['image'], 'image_id': current['Image'], 'container_id': current['Id'],
        'started_at': current['State']['StartedAt'], 'database': report, 'database_restored': False,
        'rollback_dir': prepared.get('rollback_dir'),
    }
    save(root / 'DEPLOYED.json', result)
    require(all(checks.values()), 'post-release verification failed: ' + ','.join(k for k, value in checks.items() if not value))
    return result


def rollback(root: Path, authorized: bool) -> dict:
    require(authorized, 'rollback requires explicit --authorize-additional-reload')
    manifest, support, runtime = load_bundle(root)
    build_record = json.loads((root / 'BUILD.json').read_text())
    prepared = json.loads((root / 'PREPARED.json').read_text())
    baseline = manifest['baseline']['runtime']
    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = support.inspect(CONTAINER)
        require(current['Image'] in {build_record['image_id'], baseline['persistent_image_id']}, 'newer deployment exists; refusing rollback')
        require(support.inspect(baseline['persistent_image'])['Id'] == baseline['persistent_image_id'], 'rollback image tag changed')
        require(runtime.runtime_signature(current) == prepared['runtime'], 'runtime configuration changed; refusing rollback')
        fingerprints = runtime.files_fingerprint()
        require(all(fingerprints[name] == prepared['files'][name] for name in support.CONFIG_FILES if name != 'manifest.env'),
                'release configuration changed; refusing rollback')
        report = database_report(support)
        require(report['schema'] in {PRIOR_SCHEMA, EXPECTED_SCHEMA}, 'database schema drifted past rollback compatibility')
        require(report['settlement_hashes'] == prepared['before']['settlement_hashes'], 'settlement ledger changed; refusing rollback')
        require(report['policies'] == prepared['before']['policies'], 'policy changed; refusing rollback')
        require(build_record.get('old_compat', {}).get('status') == 'PASS', 'old image compatibility proof missing')
        raw = (RELEASE / 'manifest.env').read_bytes()
        values = re.findall(r'^APP_A_IMAGE=(.*)$', raw.decode(), re.M)
        require(values in ([build_record['image_id']], [baseline['persistent_image']]), 'persistent image pointer drift')
        if values != [baseline['persistent_image']]:
            support.atomic(
                RELEASE / 'manifest.env',
                re.sub(r'^APP_A_IMAGE=.*$', 'APP_A_IMAGE=' + baseline['persistent_image'], raw.decode(), flags=re.M).encode(),
                prepared['manifest_mode'],
            )
        unchanged = (current['Image'] == baseline['persistent_image_id'] and current.get('State', {}).get('Running')
                     and current.get('State', {}).get('Health', {}).get('Status') == 'healthy')
        if unchanged:
            result = {
                'status': 'PASS', 'recorded_utc': now(), 'reload_commands': 0, 'database_restored': False,
                'schema_preserved': report['schema'], 'application_semantics': PRIOR_SCHEMA,
            }
            save(root / 'ROLLED_BACK.json', result)
            return result
        marker = RELEASE / '_rollback' / (manifest['release_id'] + '.rollback-attempted')
        create_marker(marker, str(root) + '\n')
        compose_once(root, baseline['persistent_image_id'], 'ROLLBACK_RELOAD.json', 'rollback-compose.log')
        after = support.inspect(CONTAINER)
        require(after['Image'] == baseline['persistent_image_id'], 'rollback did not load baseline image id')
        schema_before = report['schema']
        after_report = database_report(support)
        require(after_report['schema'] == schema_before, 'rollback changed database schema')
        require(after_report['settlement_hashes'] == prepared['before']['settlement_hashes'], 'rollback changed settlement ledger')
        result = {
            'status': 'PASS', 'recorded_utc': now(), 'reload_commands': 1, 'database_restored': False,
            'schema_preserved': schema_before, 'application_semantics': PRIOR_SCHEMA,
            'image_id': after['Image'],
        }
        save(root / 'ROLLED_BACK.json', result)
        return result


def validate_cli_root(root: Path) -> None:
    text = str(root)
    cloud = re.fullmatch(r'/home/ubuntu/delivery-ai-reliability-\d{8}T\d{6}Z', text)
    rollback_root = re.fullmatch(
        r'/opt/app-suite-cloud/releases/cutover-20260827/_rollback/delivery-ai-reliability-\d{8}T\d{6}Z', text
    )
    require(bool(cloud or rollback_root), 'release root is outside the approved cloud/rollback paths')


def failure_receipt(root: Path, action: str, error: BaseException) -> None:
    try:
        save(root / (action.upper() + '_FAIL.json'), {
            'status': 'FAIL', 'phase': action, 'recorded_utc': now(),
            'error_type': type(error).__name__, 'error': str(error),
        })
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['build', 'prepare', 'apply', 'verify', 'rollback'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--authorize-additional-reload', action='store_true')
    args = parser.parse_args()
    validate_cli_root(args.root)
    try:
        if args.action == 'rollback':
            result = rollback(args.root, args.authorize_additional_reload)
        else:
            result = {'build': build, 'prepare': prepare, 'apply': apply, 'verify': verify}[args.action](args.root)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    except Exception as error:
        failure_receipt(args.root, args.action, error)
        raise


if __name__ == '__main__':
    main()
