#!/usr/bin/env python3
"""为快速结算工作台捕获线上基线、组装限定范围候选。"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import tarfile

PROJECT = Path(__file__).resolve().parents[1]
EVIDENCE = PROJECT / "outputs/settlement-workspace-20260915"
PREVIOUS = PROJECT / "outputs/settlement-release-20260915"
EXPECTED_BASE = "sha256:468ff1af82d31a46d7889c50842329f5e464bb4e82b50c13c04eb685b6c79cf3"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_bytes(source: Path, target: Path) -> None:
    # iCloud 文件不使用 macOS fcopyfile 快速复制，避免文件提供器阻塞。
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())


def save(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def constant(path: Path, name: str) -> str:
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError("缺少常量 " + name)


def ssh_command() -> list[str]:
    # 源码和部署目录一起迁至 iCloud，凭据只沿用原文件，不复制或输出内容。
    deploy = PROJECT.parent / "ChatGPT/自动化/cloud-deploy/ssh-ephemeral"
    key = deploy / "id_ed25519_20260826"
    hosts = deploy / "known_hosts"
    if not key.is_file() or not hosts.is_file():
        raise RuntimeError("搬迁后的 SSH 凭据路径不存在")
    return ["ssh", "-F", "/dev/null", "-i", str(key), "-o", 'UserKnownHostsFile="' + str(hosts) + '"',
            "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "ConnectTimeout=10", "ubuntu@122.51.91.121"]


def baseline() -> None:
    if (EVIDENCE / "baseline.json").exists():
        raise RuntimeError("基线已保存，请读取已有结果")
    inventory = constant(PROJECT / "ops/qr_login_activate_once.py", "INVENTORY")
    report = constant(PROJECT / "ops/settlement_release.py", "DATABASE_REPORT")
    code = '''import json,subprocess,hashlib,importlib.util
from pathlib import Path
from datetime import datetime,timezone
def run(args,data=None):
 p=subprocess.run(args,input=data,capture_output=True,timeout=40)
 assert p.returncode==0,'只读命令失败'
 return p.stdout
current=json.loads(run(['docker','inspect','app-a-cloud-app-a-1']))[0]
assert current['Image']==EXPECTED_BASE,'生产已变化，需要核对新基底'
support=Path('/home/ubuntu/settlement-release-20260915T062208Z/support.py')
assert hashlib.sha256(support.read_bytes()).hexdigest()==SUPPORT_HASH
spec=importlib.util.spec_from_file_location('support',support)
h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)
files=json.loads(run(['docker','exec','-i','app-a-cloud-app-a-1','python3','-'],INVENTORY.encode()))
report=json.loads(run(['docker','exec','-i','-w','/app','app-a-cloud-app-a-1','python3','-'],REPORT.encode()))
source_code="import json;from pathlib import Path;print(json.dumps({n:(Path('/app')/n).read_text() for n in ['services/settlement.py','settlement_api.py','schema_migrations.py']}))"
sources=json.loads(run(['docker','exec','app-a-cloud-app-a-1','python3','-c',source_code]))
value={'recorded_utc':datetime.now(timezone.utc).isoformat(),'image':current['Config']['Image'],
 'image_id':current['Image'],'container_id':current['Id'],'started_at':current['State']['StartedAt'],
 'health':current['State'].get('Health',{}).get('Status'),'restarts':current['RestartCount'],
 'ready':report['health'],'files':files,'release_files':h.files_fingerprint(),
 'runtime':h.runtime_signature(current),'other_services':h.other_services(),'database':report}
print(json.dumps({'baseline':value,'sources':sources}))
'''
    support_hash = sha(PROJECT / "ops/qr_login_activate_once.py")
    payload = "EXPECTED_BASE=" + repr(EXPECTED_BASE) + "\nSUPPORT_HASH=" + repr(support_hash) + "\nINVENTORY=" + repr(inventory) + "\nREPORT=" + repr(report) + "\n" + code
    result = subprocess.run(ssh_command() + ["sudo -n python3 -"], input=payload.encode(), capture_output=True, timeout=80)
    if result.returncode:
        raise RuntimeError("线上只读核验失败: " + result.stderr.decode(errors="replace")[-500:])
    value = json.loads(result.stdout)
    for name, source in value["sources"].items():
        target = EVIDENCE / "original" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
        assert sha(target) == value["baseline"]["files"][name]
    save(EVIDENCE / "baseline.json", value["baseline"])
    print(json.dumps({"status": "BASELINE_SAVED", "image": value["baseline"]["image"],
                      "healthy": value["baseline"]["health"], "schema": value["baseline"]["ready"]["migration_version"],
                      "runtime_files": len(value["baseline"]["files"]), "production_writes": False}), flush=True)


def assemble() -> None:
    base = json.loads((EVIDENCE / "baseline.json").read_text())
    frontend = EVIDENCE / "frontend/source"
    static = EVIDENCE / "frontend/static"
    prior_frontend = PREVIOUS / "frontend/candidate-source"
    prior_static = PREVIOUS / "releases/settlement-release-20260915T062208Z/candidate/static"
    prior_files = {p.relative_to(prior_frontend).as_posix(): sha(p) for p in prior_frontend.rglob('*')
                   if p.is_file() and 'node_modules' not in p.parts}
    source_files = {p.relative_to(frontend).as_posix(): sha(p) for p in frontend.rglob('*')
                    if p.is_file() and 'node_modules' not in p.parts}
    changed = {name for name in set(prior_files) | set(source_files) if prior_files.get(name) != source_files.get(name)}
    allowed = {"components/SettlementCenter.tsx", "services/api/settlements.ts", "types/settlements.ts"}
    assert changed and all(name in allowed or name.startswith('components/settlement/') for name in changed), sorted(changed)
    assert all(not name.endswith('.test.tsx') and not name.endswith('.test.ts') for name in changed)
    for name in ("services/settlement.py", "settlement_api.py"):
        assert sha(EVIDENCE / "original" / name) == base['files'][name]
    unit = 'settlement-release-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    root = EVIDENCE / 'releases' / unit
    root.mkdir(parents=True, exist_ok=False)
    candidate = root / 'candidate'
    for name in ("services/settlement.py", "settlement_api.py"):
        target = candidate / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_bytes(PROJECT / name, target)
    for name in changed:
        target = candidate / 'frontend' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_bytes(frontend / name, target)
    new_generation = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    old_generations = json.loads((prior_static / '.asset-generations.json').read_text())['generations']
    assert sha(prior_static / '.asset-generations.json') == base['files']['static/.asset-generations.json']
    for name in new_generation:
        assert name.startswith('assets/') and '..' not in Path(name).parts
        target = candidate / 'static' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_bytes(static / name, target)
        if 'static/' + name in base['files']:
            assert sha(target) == base['files']['static/' + name]
    copy_bytes(static / 'index.html', candidate / 'static/index.html')
    save(candidate / 'static/.asset-generations.json', {'generations': [new_generation] + [g for g in old_generations if g != new_generation]})
    (root / 'qa').mkdir()
    copy_bytes(PROJECT / 'ops/settlement_release.py', root / 'settlement_release.py')
    copy_bytes(PROJECT / 'ops/qr_login_activate_once.py', root / 'support.py')
    copy_bytes(PROJECT / 'ops/settlement_release_check.py', root / 'qa/settlement_release_check.py')
    (root / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n')
    task_files = {p.relative_to(candidate).as_posix(): sha(p) for p in sorted(candidate.rglob('*')) if p.is_file()}
    manifest = {'release_id': unit, 'image': 'xianyu-ai-manager:' + unit, 'baseline': base,
                'task_files': task_files, 'settlement_routes': 17,
                'release_script_sha256': sha(root / 'settlement_release.py'),
                'support_sha256': sha(root / 'support.py'), 'qa_sha256': sha(root / 'qa/settlement_release_check.py'),
                'frontend_source': str(frontend), 'frontend_delta': sorted(changed),
                'scope': '快速结算、合作人合并收款；保留六表和迁移1501'}
    save(root / 'release.json', manifest)
    with tarfile.open(root / 'bundle.tgz', 'w:gz') as archive:
        for name in ('candidate', 'qa', 'release.json', 'Dockerfile', 'support.py', 'settlement_release.py'):
            archive.add(root / name, arcname=name)
    save(EVIDENCE / 'active-release.json', {'root': str(root), 'remote_root': '/home/ubuntu/' + unit,
                                         'bundle_sha256': sha(root / 'bundle.tgz')})
    print(json.dumps({'status': 'ASSEMBLED', 'image': manifest['image'], 'task_files': len(task_files), 'frontend_files': len(changed)}))


def cloud(action: str) -> None:
    state = json.loads((EVIDENCE / 'active-release.json').read_text())
    root = Path(state['root'])
    remote = state['remote_root']
    if action == 'upload':
        bundle = root / 'bundle.tgz'
        assert sha(bundle) == state['bundle_sha256']
        code = 'import sys,tarfile,io,hashlib;from pathlib import Path;p=Path(' + repr(remote) + ');assert not p.exists();raw=sys.stdin.buffer.read();assert hashlib.sha256(raw).hexdigest()==' + repr(state['bundle_sha256']) + ';p.mkdir(mode=0o700);tarfile.open(fileobj=io.BytesIO(raw),mode="r:gz").extractall(p,filter="data");print("UPLOADED")'
        result = subprocess.run(ssh_command() + ['python3 -c ' + shlex.quote(code)], input=bundle.read_bytes(), capture_output=True, timeout=60)
        assert result.returncode == 0, result.stderr.decode(errors='replace')[-500:]
        print(result.stdout.decode())
        return
    command = 'sudo -n python3 ' + shlex.quote(remote + '/settlement_release.py') + ' ' + action + ' --root ' + shlex.quote(remote)
    log = root / ('cloud-' + action + '.log')
    if log.exists():
        raise RuntimeError('这一步已有日志，请先核对执行结果')
    with log.open('w') as output:
        process = subprocess.Popen(ssh_command() + [command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            output.write(line); output.flush(); print(line, end='', flush=True)
        code = process.wait()
    save(root / ('cloud-' + action + '-exit.json'), {'exit_code': code})
    if code:
        raise SystemExit(code)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['baseline', 'assemble', 'upload', 'build', 'prepare', 'apply'])
    args = parser.parse_args()
    if args.action == 'baseline': baseline()
    elif args.action == 'assemble': assemble()
    else: cloud(args.action)
