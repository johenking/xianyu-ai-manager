#!/usr/bin/env python3
"""Assemble and test a minimal production-derived candidate; never activate it."""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import tarfile
import time


SSH = ["ssh", "-F", "/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config",
       "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "app-suite-candidate"]
CONTAINER = "app-a-cloud-app-a-1"
BASE_IMAGE_TAG = "xianyu-ai-manager:qr-login-atomic-20260915T015834Z-full"
BASE_IMAGE_ID = "sha256:10501c239e5b16400e6cc7ed1eff803785bbf449892c18b6664b72356ea06452"
REPLY_FUNCTIONS = {
    "import_client_browser_login", "_browser_import_probe_context", "import_browser_extension_cookies",
    "complete_client_renewal_task", "_update_cookie_manager_after_official_login",
    "_persist_validated_account_login", "_chat_stability_login_snapshot",
    "_probe_chat_stability_login", "_save_login_against_snapshot",
}
XIANYU_FUNCTIONS = {"XianyuLive." + name for name in {
    "_execute_fulfillment_attempt", "_process_chat_message_reply", "_reply_account_event",
    "_schedule_debounced_reply", "handle_message", "refresh_token", "resend_fulfillment_payload",
    "send_image_msg", "send_msg", "token_refresh_loop", "_chat_not_sent_reason",
    "_chat_stability_policy", "_customer_send_status", "_dedup_message_id",
    "_dedup_record_blocks_message", "_mark_message_completed", "_processed_message_record",
    "_release_pending_message_id", "_run_chat_stability_send",
    "_schedule_debounced_reply_legacy", "_token_refresh_requires_reconnect",
    "_mark_quality_send_started_ambiguous", "_durable_quality_reply_blocks_duplicate",
}}
QA_MODULES = [
    "test_chat_stability_sessions", "test_session_probe_coordinator", "test_chat_send_scheduler",
    "test_chat_stability_dispatch", "test_client_browser_routes",
    "test_browser_extension_import_context", "test_cookie_manager_handoff",
]
QA_BOOTSTRAP = '''
import os,sys,tempfile,socket,json,unittest
from pathlib import Path
def denied(*args,**kwargs): raise RuntimeError("isolated_network_disabled")
socket.create_connection=denied
socket.socket.connect=denied
socket.socket.connect_ex=denied
state=tempfile.TemporaryDirectory(prefix="chat-candidate-")
os.chdir(state.name)
os.environ.update(DB_PATH=str(Path(state.name)/"qa.db"),SYSTEM_SECRET_KEY_FILE=str(Path(state.name)/".system-key"),SQL_LOG_ENABLED="false",PYTHONDONTWRITEBYTECODE="1")
suite=unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])
result=unittest.TextTestRunner(verbosity=2).run(suite)
if not result.wasSuccessful() or result.testsRun==0: raise SystemExit(1)
from fastapi.testclient import TestClient
from app_factory import create_app
with TestClient(create_app()) as client:
    response=client.get("/health/ready")
    assert response.status_code==200,response.text
    assert response.json()["migration_version"]=="2026091403"
print(json.dumps({"status":"PASS","tests_run":result.testsRun,"factory_ready":True,"network_disabled":True,"production_volumes":False}))
'''


def run(args, *, data=None, cwd=None, timeout=180):
    result = subprocess.run(args, input=data, cwd=cwd, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-8000:])
    return result.stdout


def digest(value):
    return hashlib.sha256(value).hexdigest()


def definitions(text):
    result, classes = {}, {}
    def visit(body, prefix=""):
        for node in body:
            if isinstance(node, ast.ClassDef):
                classes[prefix + node.name] = node
                visit(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                result[prefix + node.name] = node
    visit(ast.parse(text).body)
    return result, classes


def graft(base, source, names, *, new_classes=()):
    old, classes = definitions(base)
    new, source_classes = definitions(source)
    base_lines, source_lines = base.splitlines(keepends=True), source.splitlines(keepends=True)
    edits = []
    for name in sorted(names):
        node = new[name]
        start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
        replacement = "".join(source_lines[start:node.end_lineno])
        if name in old:
            target = old[name]
            offset = min([target.lineno] + [d.lineno for d in target.decorator_list]) - 1
            edits.append((offset, target.end_lineno, replacement))
        else:
            parent = name.rpartition(".")[0]
            entrypoints = [node.lineno - 1 for node in ast.parse(base).body
                           if isinstance(node, ast.If) and "__name__" in ast.dump(node.test)]
            offset = classes[parent].end_lineno if parent else min(entrypoints or [len(base_lines)])
            edits.append((offset, offset, "\n\n" + replacement))
    for name in new_classes:
        assert name not in classes and "." not in name, "only a new top-level class may be added"
        node = source_classes[name]
        start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
        replacement = "".join(source_lines[start:node.end_lineno])
        edits.append((classes["XianyuLive"].lineno - 1, classes["XianyuLive"].lineno - 1, replacement + "\n\n"))
    for start, end, value in sorted(edits, key=lambda edit: edit[0], reverse=True):
        base_lines[start:end] = [value]
    candidate = "".join(base_lines)
    compile(candidate, "candidate.py", "exec")
    actual, _ = definitions(candidate)
    for name, node in old.items():
        expected = new[name] if name in names else node
        assert ast.dump(actual[name]) == ast.dump(expected), f"unexpected function change: {name}"
    _, actual_classes = definitions(candidate)
    for name in new_classes:
        assert ast.dump(actual_classes[name]) == ast.dump(source_classes[name])
    return candidate


def verify_database_dependencies(database_source, reply_source):
    """Reject missing direct DAL calls before attempting a production-derived build."""
    database_nodes, _ = definitions(database_source)
    reply_nodes, _ = definitions(reply_source)
    available = {name.partition(".")[2] for name in database_nodes if name.startswith("DBManager.")}
    checks = [(node, "db_manager") for name, node in reply_nodes.items() if name in REPLY_FUNCTIONS]
    checks.append((database_nodes["DBManager.commit_validated_client_renewal"], "self"))
    for node, receiver in checks:
        for call in ast.walk(node):
            if (
                isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name) and call.func.value.id == receiver
                and call.func.attr not in available
            ):
                raise ValueError(f"candidate dependency missing: {node.name} -> {call.func.attr}")


def assemble(checks):
    project = Path(__file__).resolve().parents[1]
    evidence = project / "outputs/chat-stability-20260915"
    passed = json.loads(Path(checks).read_text())
    assert passed["status"] == "PASS" and passed["sources_unchanged_during_test"]
    for name, expected in passed["source_hashes_after"].items():
        assert digest((project/name).read_bytes()) == expected, f"changed after tests: {name}"
    baseline = json.loads((evidence/"baseline-current.json").read_text())
    production = {
        "XianyuAutoAsync.py": (project/"outputs/ai-conversation-quality-20260914/release-review/ai-quality-20260914T121845Z/candidate/backend/XianyuAutoAsync.py").read_text(),
        "reply_server.py": (project/"outputs/qr-login-atomic-20260915/original/reply_server.py").read_text(),
    }
    fetch = "from pathlib import Path;import json;print(json.dumps({n:Path('/app',n).read_text() for n in ['cookie_manager.py','db_manager.py']}))"
    command = shlex.join(["sudo", "-n", "docker", "exec", CONTAINER, "python3", "-c", fetch])
    production.update(json.loads(run(SSH + [command])))
    for name, source in production.items():
        if name in baseline["files"]:
            assert digest(source.encode()) == baseline["files"][name], f"production drift: {name}"
    release_id = datetime.now(timezone.utc).strftime("chat-stability-%Y%m%dT%H%M%SZ")
    root = evidence / "releases" / release_id
    root.mkdir(parents=True, exist_ok=False)
    (root/"candidate/services").mkdir(parents=True)
    (root/"qa").mkdir()
    (root/"diffs").mkdir()
    selections = {
        "reply_server.py": REPLY_FUNCTIONS,
        "cookie_manager.py": {"CookieManager.replace_cookie"},
        "db_manager.py": {"DBManager.commit_validated_client_renewal"},
    }
    for name, base in production.items():
        source = (project/name).read_text()
        if name == "XianyuAutoAsync.py":
            candidate = graft(
                base, source, XIANYU_FUNCTIONS, new_classes=("CustomerMessageOutcomeUnknown",),
            )
        else:
            candidate = graft(base, source, selections[name])
        compile(candidate, name, "exec")
        (root/"candidate"/name).write_text(candidate)
        (root/"diffs"/(name+".diff")).write_text("".join(difflib.unified_diff(
            base.splitlines(True), candidate.splitlines(True), fromfile="production/"+name, tofile="candidate/"+name,
        )))
    verify_database_dependencies(
        (root/"candidate/db_manager.py").read_text(), (root/"candidate/reply_server.py").read_text(),
    )
    for name in ("services/chat_send_scheduler.py", "services/session_probe_coordinator.py"):
        (root/"candidate"/name).write_bytes((project/name).read_bytes())
    for name in QA_MODULES:
        (root/"qa"/(name+".py")).write_bytes((project/"tests"/(name+".py")).read_bytes())
    (root/"qa/run.py").write_text(QA_BOOTSTRAP)
    (root/"qa/compat.py").write_text('''
import json,os,sys
os.environ.update(DB_PATH='/compat/fixture.db',SYSTEM_SECRET_KEY_FILE='/compat/.system-key',SQL_LOG_ENABLED='false')
from db_manager import DBManager
db=DBManager('/compat/fixture.db')
if sys.argv[1]=='candidate':
    owner=db.get_user_by_username('admin')['id']
    assert db.save_cookie('rollback-fixture','unb=rollback-fixture; cookie2=synthetic',owner)
    db.save_cookie_status('rollback-fixture',False)
    db.set_system_setting('chat_stability_rollout','{"mode":"off","accounts":[]}')
else:
    assert db.schema_version=='2026091403'
    assert db.get_cookie_details('rollback-fixture')['value']=='unb=rollback-fixture; cookie2=synthetic'
    assert not db.get_cookie_status('rollback-fixture')
    assert json.loads(db.get_system_setting('chat_stability_rollout'))['mode']=='off'
    db.set_system_setting('chat_stability_rollback_fixture','old-code-read-write-ok')
    assert db.get_system_setting('chat_stability_rollback_fixture')=='old-code-read-write-ok'
    assert db.conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
db.close()
print(json.dumps({'status':'PASS','mode':sys.argv[1],'synthetic_database':True}))
''')
    (root/"Dockerfile").write_text("ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n")
    (root/"candidate_tool.py").write_bytes(Path(__file__).read_bytes())
    manifest = {
        "release_id": release_id, "image": "xianyu-ai-manager:"+release_id,
        "base_image": BASE_IMAGE_TAG, "base_image_id": BASE_IMAGE_ID,
        "baseline": baseline, "production_sources": {name:digest(value.encode()) for name,value in production.items()},
        "files": {str(p.relative_to(root/"candidate")):digest(p.read_bytes()) for p in (root/"candidate").rglob("*.py")},
        "tests": QA_MODULES, "checks": str(Path(checks)),
        "activated": False, "rollout": "off", "migration": "2026091403",
    }
    (root/"release.json").write_text(json.dumps(manifest, indent=2)+"\n")
    with tarfile.open(root/"bundle.tgz", "w:gz") as archive:
        for name in ("candidate", "qa", "Dockerfile", "release.json", "candidate_tool.py"):
            archive.add(root/name, arcname=name)
    print(json.dumps({"candidate": str(root), "files": list(manifest["files"]), "activated": False}))


def remote_build(root):
    manifest = json.loads((root/"release.json").read_text())
    before = json.loads(run(["docker", "inspect", CONTAINER]))[0]
    expected = manifest["baseline"]
    assert before["Id"] == expected["container_id"] and before["State"]["Health"]["Status"] == "healthy"
    assert before["Image"] == expected["image_id"]
    base = json.loads(run(["docker", "image", "inspect", manifest["base_image"]]))[0]
    assert base["Id"] == manifest["base_image_id"], "base tag changed"
    names = list(expected["files"])
    verify = "from pathlib import Path;import json,hashlib;print(json.dumps({n:hashlib.sha256(Path('/app',n).read_bytes()).hexdigest() for n in "+repr(names)+"}))"
    live_hashes = json.loads(run(["docker", "exec", CONTAINER, "python3", "-c", verify]))
    for name, value in manifest["production_sources"].items():
        assert live_hashes[name] == value, f"live source changed: {name}"
    assert live_hashes == expected["files"], "live baseline changed"
    base_hashes = json.loads(run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "python3", base["Id"], "-c", verify]))
    assert base_hashes == live_hashes, "persistent base image differs from current runtime"
    pinned = "xianyu-ai-manager:"+manifest["release_id"]+"-base"
    run(["docker", "tag", base["Id"], pinned])
    build = run(["docker", "build", "--network", "none", "--pull=false", "--build-arg", "BASE_IMAGE="+pinned,
                 "-t", manifest["image"], "."], cwd=root)
    (root/"docker-build.log").write_bytes(build)
    candidate_expected = {**expected["files"], **manifest["files"]}
    candidate_verify = (
        "from pathlib import Path;import json,hashlib;print(json.dumps({n:hashlib.sha256(Path('/app',n).read_bytes()).hexdigest() for n in "
        + repr(list(candidate_expected)) + "}))"
    )
    actual_candidate_hashes = json.loads(run([
        "docker", "run", "--rm", "--network", "none", "--entrypoint", "python3",
        manifest["image"], "-c", candidate_verify,
    ]))
    assert actual_candidate_hashes == candidate_expected, "built image source mismatch"
    cid_file = root/"qa-container.cid"
    assert not cid_file.exists()
    try:
        tests = subprocess.run([
            "docker", "run", "--rm", "--cidfile", str(cid_file),
            "--label", "chat-stability.qa-release="+manifest["release_id"],
            "--network", "none", "--cpus", "0.5", "--memory", "512m", "--pids-limit", "96",
            "--mount", f"type=bind,source={root}/qa,target=/qa,readonly", "-e", "PYTHONPATH=/qa:/app",
            "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python3", manifest["image"],
            "/qa/run.py", *manifest["tests"],
        ], capture_output=True, timeout=180)
    except subprocess.TimeoutExpired as exc:
        (root/"candidate-tests.log").write_bytes((exc.stdout or b"")+(exc.stderr or b""))
        raise
    finally:
        if cid_file.exists():
            qa_id = cid_file.read_text().strip()
            assert len(qa_id) == 64 and all(c in "0123456789abcdef" for c in qa_id)
            inspect = subprocess.run(["docker", "inspect", qa_id], capture_output=True)
            if inspect.returncode == 0:
                owned = json.loads(inspect.stdout)[0]
                assert owned["Config"]["Image"] == manifest["image"]
                assert owned["Config"]["Labels"].get("chat-stability.qa-release") == manifest["release_id"]
                run(["docker", "rm", "-f", "-v", qa_id])
    (root/"candidate-tests.log").write_bytes(tests.stdout+tests.stderr)
    if tests.returncode:
        print((tests.stdout+tests.stderr).decode(errors="replace")[-12000:])
        raise RuntimeError("isolated candidate tests failed")
    result = json.loads(tests.stdout.decode().strip().splitlines()[-1])
    smoke_name = manifest["release_id"] + "-smoke"
    smoke_id = run([
        "docker", "run", "-d", "--name", smoke_name, "--network", "none", "--cpus", "0.5",
        "--memory", "512m", "--pids-limit", "96", "-e", "DB_PATH=/tmp/chat-stability-smoke.db",
        "-e", "SYSTEM_SECRET_KEY_FILE=/tmp/chat-stability-smoke.key", "-e", "PYTHONDONTWRITEBYTECODE=1",
        manifest["image"],
    ]).decode().strip()
    probe = (
        "import urllib.request,json;"
        "r=urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2);"
        "value=json.load(r);assert value['status']=='ready';"
        "assert value['migration_version']=='2026091403';print(json.dumps(value))"
    )
    try:
        smoke_ready = None
        for _ in range(30):
            attempt = subprocess.run(["docker", "exec", smoke_id, "python3", "-c", probe],
                                     capture_output=True, timeout=5)
            if attempt.returncode == 0:
                smoke_ready = json.loads(attempt.stdout)
                break
            running = json.loads(run(["docker", "inspect", smoke_id]))[0]["State"]["Running"]
            if not running:
                break
            time.sleep(1)
        (root/"default-startup.log").write_bytes(run(["docker", "logs", smoke_id]))
        assert smoke_ready is not None, "candidate default entrypoint did not become ready"
        result["startup_ready"] = True
        result["startup_used_image_defaults"] = True
    finally:
        run(["docker", "rm", "-f", "-v", smoke_id])
    compatibility = root/"synthetic-rollback"
    compatibility.mkdir(mode=0o700, exist_ok=False)
    for image, mode in ((manifest["image"], "candidate"), (base["Id"], "previous")):
        output = run([
            "docker", "run", "--rm", "--network", "none", "--cpus", "0.5", "--memory", "384m",
            "--mount", f"type=bind,source={root}/qa,target=/qa,readonly",
            "--mount", f"type=bind,source={compatibility},target=/compat",
            "-e", "PYTHONPATH=/app", "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python3",
            image, "/qa/compat.py", mode,
        ])
        (root/("rollback-"+mode+".log")).write_bytes(output)
        assert json.loads(output.decode().strip().splitlines()[-1])["status"] == "PASS"
    after = json.loads(run(["docker", "inspect", CONTAINER]))[0]
    assert (before["Id"], before["State"]["StartedAt"], before["RestartCount"]) == (after["Id"], after["State"]["StartedAt"], after["RestartCount"])
    assert after["State"]["Health"]["Status"] == "healthy"
    assert json.loads(run(["docker", "exec", CONTAINER, "python3", "-c", verify])) == live_hashes
    result.update(image=manifest["image"], image_id=json.loads(run(["docker", "image", "inspect", manifest["image"]]))[0]["Id"],
                  activated=False, rollout="off", live_started_at=after["State"]["StartedAt"],
                  task_hashes_match=True, rollback_synthetic_read_write="PASS", production_unchanged=True)
    (root/"BUILD.json").write_text(json.dumps(result, indent=2)+"\n")
    print(json.dumps(result))


def build_cloud(root):
    manifest = json.loads((root/"release.json").read_text())
    stage = "/home/ubuntu/" + manifest["release_id"]
    assert manifest["release_id"].startswith("chat-stability-") and "/" not in manifest["release_id"]
    extractor = (
        "import io,pathlib,sys,tarfile,subprocess;"
        f"root=pathlib.Path({stage!r});root.mkdir(mode=0o700,exist_ok=False);"
        "archive=tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read()),mode='r:gz');"
        "members=archive.getmembers();"
        "assert all(not pathlib.PurePosixPath(m.name).is_absolute() and '..' not in pathlib.PurePosixPath(m.name).parts and not m.issym() and not m.islnk() for m in members);"
        "archive.extractall(root);"
        "raise SystemExit(subprocess.call(['sudo','-n','python3',str(root/'candidate_tool.py'),'remote-build',str(root)]))"
    )
    result = subprocess.run(SSH + ["python3 -c "+shlex.quote(extractor)], input=(root/"bundle.tgz").read_bytes(),
                            capture_output=True, timeout=360)
    (root/"cloud-build.log").write_bytes(result.stdout+result.stderr)
    print(result.stdout.decode(errors="replace")[-12000:])
    if result.returncode:
        print(result.stderr.decode(errors="replace")[-4000:])
        raise SystemExit(result.returncode)
    receipt = json.loads(result.stdout.decode().strip().splitlines()[-1])
    receipt["remote_stage"] = stage
    (root/"BUILD.json").write_text(json.dumps(receipt, indent=2)+"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["assemble", "build-cloud", "remote-build"])
    parser.add_argument("path")
    args = parser.parse_args()
    if args.action == "assemble":
        assemble(args.path)
    elif args.action == "build-cloud":
        build_cloud(Path(args.path).resolve())
    else:
        remote_build(Path(args.path).resolve())


if __name__ == "__main__":
    main()
