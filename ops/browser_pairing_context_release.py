#!/usr/bin/env python3
"""Build and deploy the reviewed browser-pairing context hotfix.

The release is derived from the live APP_A image and replaces only
``/app/reply_server.py``.  Production credentials and application logs stay on
the server; local artifacts contain hashes and redacted deployment receipts.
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


RELEASE = Path("/opt/app-suite-cloud/releases/cutover-20260827")
CONTAINER = "app-a-cloud-app-a-1"
HOST = "app-suite-candidate"
SSH_CONFIG = Path(
    "/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config"
)
BASE_IMAGE = "xianyu-ai-manager:ai-quality-20260914T121845Z"
BASE_REPLY_SHA256 = "63bc50f728a1d3f53c93900c6fefc7dff8c6d7d89cdd166430fb9dbad2ba5329"
CANDIDATE_REPLY_SHA256 = (
    "02461352a8611cdfee82ad918ab811811e4432ec89a1198e5664d4ffd3fb7cd9"
)
EXPECTED_MIGRATION = "2026091403"
RUN_PATTERN = re.compile(r"browser-pairing-context-\d{8}T\d{6}Z")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(value: object, message: str) -> None:
    if not value:
        raise RuntimeError(message)


def save(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    path.chmod(0o600)


def run(
    argv: list[str],
    *,
    log: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 240,
) -> str:
    completed = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )
    if log is not None:
        log.write_text(completed.stdout + completed.stderr)
        log.chmod(0o600)
    if completed.returncode:
        detail = log.name if log is not None else "not_saved"
        raise RuntimeError(f"command failed; private log={detail}")
    return completed.stdout.strip()


def inspect_format(template: str) -> str:
    return run(["docker", "inspect", "--format", template, CONTAINER])


def env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if line and not line.lstrip().startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("\"'")
    return values


def atomic_env_update(path: Path, changes: dict[str, str]) -> None:
    lines = path.read_text().splitlines(keepends=True)
    keys = set(changes)
    lines = [line for line in lines if line.split("=", 1)[0].strip() not in keys]
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.extend(f"{key}={value}\n" for key, value in changes.items())
    temporary = path.with_name(path.name + ".browser-pairing-new")
    with temporary.open("x") as output:
        output.writelines(lines)
    temporary.chmod(path.stat().st_mode & 0o777)
    os.replace(temporary, path)


def container_env_hash() -> str:
    raw = inspect_format("{{json .Config.Env}}")
    values = sorted(json.loads(raw))
    return hashlib.sha256(("\n".join(values) + "\n").encode()).hexdigest()


def check_live_base(spec: dict[str, object]) -> None:
    require(inspect_format("{{.Config.Image}}") == spec["base_image"], "live image changed")
    require(inspect_format("{{.State.Status}}") == "running", "live container is not running")
    require(
        inspect_format("{{.State.Health.Status}}") == "healthy",
        "live container is not healthy",
    )
    require(
        env_values(RELEASE / "manifest.env").get("APP_A_IMAGE") == spec["base_image"],
        "manifest image differs from verified base",
    )
    actual = run(
        ["docker", "exec", CONTAINER, "sha256sum", "/app/reply_server.py"]
    ).split()[0]
    require(actual == spec["base_reply_sha256"], "live reply_server.py changed")


def compose(image: str, log: Path) -> None:
    environment = dict(
        os.environ,
        APP_A_IMAGE=image,
        APP_A_ENV_FILE=str(RELEASE / "env/app-a.env"),
        APP_A_CONFIG_FILE=str(RELEASE / "env/global_config.yml"),
    )
    run(
        [
            "docker",
            "compose",
            "-p",
            "app-a-cloud",
            "-f",
            str(RELEASE / "compose/app-a.cloud.yml"),
            "up",
            "-d",
            "--no-deps",
            "--wait",
            "--wait-timeout",
            "180",
            "app-a",
        ],
        env=environment,
        log=log,
        timeout=240,
    )


def public_ready() -> dict[str, str]:
    result: dict[str, str] = {}
    for host in ("xianyu.cxywjx.top", "xianyu-cloud.cxywjx.top"):
        request = urllib.request.Request(
            f"https://{host}/health/ready",
            headers={"User-Agent": "Mozilla/5.0 XianyuManagerRelease/1.0"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.load(response)
            require(response.status == 200, f"{host} readiness status changed")
            require(payload.get("status") == "ready", f"{host} is not ready")
            require(
                payload.get("migration_version") == EXPECTED_MIGRATION,
                f"{host} migration changed",
            )
            result[host] = "ready"
    return result


def isolated_startup(root: Path, image: str) -> dict[str, object]:
    name = root.name + "-startup"
    require(
        not run(["docker", "ps", "-aq", "--filter", f"name=^/{name}$"]),
        "stale isolated startup container exists",
    )
    run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "--cpus",
            "1",
            "--memory",
            "1g",
            "-e",
            "DB_PATH=/tmp/browser-pairing-startup.sqlite3",
            "-e",
            "SQL_LOG_ENABLED=false",
            "-e",
            "LOGURU_LEVEL=ERROR",
            image,
        ],
        log=root / "startup-create.log",
    )
    try:
        for _ in range(60):
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "python3",
                    "-c",
                    (
                        "import json,urllib.request;"
                        "p=json.load(urllib.request.urlopen("
                        "'http://127.0.0.1:8080/health/ready',timeout=2));"
                        "assert p.get('status')=='ready';"
                        f"assert p.get('migration_version')=='{EXPECTED_MIGRATION}';"
                        "print('READY')"
                    ),
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if probe.returncode == 0:
                return {
                    "ready": True,
                    "migration": EXPECTED_MIGRATION,
                    "network": "none",
                    "production_volumes_mounted": False,
                }
            require(
                run(["docker", "inspect", "--format", "{{.State.Status}}", name])
                == "running",
                "isolated startup container stopped",
            )
            time.sleep(2)
        raise RuntimeError("isolated startup readiness timed out")
    finally:
        run(["docker", "logs", name], log=root / "startup-private.log")
        run(["docker", "rm", "-f", name], log=root / "startup-cleanup.log")


def build_remote(root: Path, spec: dict[str, object]) -> None:
    require(not (root / "BUILD.json").exists(), "build already completed")
    check_live_base(spec)
    for relative, expected in spec["bundle_hashes"].items():
        require(digest(root / relative) == expected, "transferred bundle hash mismatch")
    run(
        [
            "docker",
            "build",
            "--network",
            "none",
            "--pull=false",
            "--build-arg",
            "BASE_IMAGE=" + str(spec["base_image"]),
            "-f",
            str(root / "candidate/Dockerfile"),
            "-t",
            str(spec["candidate_image"]),
            str(root / "candidate"),
        ],
        log=root / "build-private.log",
        timeout=300,
    )
    run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "python3",
            str(spec["candidate_image"]),
            "-m",
            "py_compile",
            "/app/reply_server.py",
        ],
        log=root / "compile.log",
    )
    smoke = run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--cpus",
            "1",
            "--memory",
            "1g",
            "--entrypoint",
            "python3",
            "-w",
            "/app",
            "-v",
            f"{root}:/review:ro",
            "-e",
            "PYTHONPATH=/app",
            "-e",
            "DB_PATH=:memory:",
            "-e",
            "SQL_LOG_ENABLED=false",
            "-e",
            "LOGURU_LEVEL=ERROR",
            str(spec["candidate_image"]),
            "/review/qa/smoke.py",
        ],
        log=root / "smoke-private.log",
        timeout=180,
    )
    startup = isolated_startup(root, str(spec["candidate_image"]))
    image_id = run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", str(spec["candidate_image"])]
    )
    result = {
        "status": "PASS",
        "candidate_image": spec["candidate_image"],
        "candidate_image_id": image_id,
        "candidate_reply_sha256": spec["candidate_reply_sha256"],
        "smoke": json.loads(smoke.splitlines()[-1]),
        "startup": startup,
        "production_changed": False,
    }
    save(root / "BUILD.json", result)
    print(json.dumps(result), flush=True)


def backup_database(root: Path) -> str:
    backup = f"/app/data/backups/pre-{root.name}.sqlite3"
    code = (
        "import os,pathlib,sqlite3;"
        f"p=pathlib.Path({backup!r});assert not p.exists();p.parent.mkdir(exist_ok=True);"
        "s=sqlite3.connect('file:/app/data/xianyu_data.db?mode=ro',uri=True);"
        "d=sqlite3.connect(str(p));s.backup(d);"
        "assert d.execute('PRAGMA integrity_check').fetchone()[0]=='ok';"
        "d.close();s.close();os.chmod(p,0o600);print('BACKUP_PASS')"
    )
    run(
        ["docker", "exec", CONTAINER, "python3", "-c", code],
        log=root / "backup.log",
        timeout=180,
    )
    return backup


def rollback_remote(root: Path, spec: dict[str, object]) -> None:
    current = inspect_format("{{.Config.Image}}")
    require(
        current in {spec["base_image"], spec["candidate_image"]},
        "a later release is running; rollback refused",
    )
    atomic_env_update(RELEASE / "manifest.env", {"APP_A_IMAGE": str(spec["base_image"])})
    compose(str(spec["base_image"]), root / "rollback-compose-private.log")
    require(
        inspect_format("{{.Config.Image}}") == spec["base_image"],
        "rollback image mismatch",
    )
    require(
        inspect_format("{{.State.Health.Status}}") == "healthy",
        "rollback health failed",
    )
    actual = run(
        ["docker", "exec", CONTAINER, "sha256sum", "/app/reply_server.py"]
    ).split()[0]
    require(actual == spec["base_reply_sha256"], "rollback source mismatch")
    save(
        root / "ROLLBACK.json",
        {
            "status": "PASS",
            "image": spec["base_image"],
            "database_restored": False,
        },
    )


def verify_runtime(
    root: Path,
    spec: dict[str, object],
    *,
    environment_hash_before: str,
) -> dict[str, object]:
    require(
        inspect_format("{{.Config.Image}}") == spec["candidate_image"],
        "deployed image mismatch",
    )
    require(inspect_format("{{.State.Status}}") == "running", "container stopped")
    require(
        inspect_format("{{.State.Health.Status}}") == "healthy",
        "deployed image unhealthy",
    )
    require(inspect_format("{{.State.OOMKilled}}") == "false", "container was OOM-killed")
    require(inspect_format("{{.RestartCount}}") == "0", "container restarted")
    actual_sha = run(
        ["docker", "exec", CONTAINER, "sha256sum", "/app/reply_server.py"]
    ).split()[0]
    require(actual_sha == spec["candidate_reply_sha256"], "deployed source mismatch")
    code = (
        "import json,pathlib,sqlite3,urllib.request;"
        "s=pathlib.Path('/app/reply_server.py').read_text();"
        "assert '_browser_import_probe_context' in s;"
        "assert '**probe_context' in s;"
        "assert '\"device_id\": probe_context[\"device_id\"]' in s;"
        "c=sqlite3.connect('file:/app/data/xianyu_data.db?mode=ro',uri=True);"
        "assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok';"
        f"assert c.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0]=='{EXPECTED_MIGRATION}';"
        "p=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=5));"
        "assert p.get('status')=='ready';"
        f"assert p.get('migration_version')=='{EXPECTED_MIGRATION}';"
        "print(json.dumps({'ready':True,'integrity':'ok','migration':p['migration_version'],"
        "'helper':True,'proxy_context':True,'device_handoff':True}))"
    )
    state = json.loads(
        run(
            ["docker", "exec", "-w", "/app", CONTAINER, "python3", "-c", code],
            log=root / "postverify-private.log",
        )
    )
    require(container_env_hash() == environment_hash_before, "container environment changed")
    public = public_ready()
    time.sleep(20)
    logs = run(["docker", "logs", CONTAINER], log=root / "startup-runtime-private.log")
    traceback_count = logs.count("Traceback")
    import_failure_count = sum(
        logs.count(marker)
        for marker in ("ModuleNotFoundError", "ImportError:", "SyntaxError:")
    )
    require(traceback_count == 0, "startup traceback detected")
    require(import_failure_count == 0, "startup import failure detected")
    heartbeat_count = logs.count("心跳")
    state.update(
        {
            "public_ready": public,
            "traceback_count": traceback_count,
            "import_failure_count": import_failure_count,
            "heartbeat_lines": heartbeat_count,
            "environment_unchanged": True,
        }
    )
    return state


def deploy_remote(root: Path, spec: dict[str, object]) -> None:
    require(not (root / "DEPLOY.json").exists(), "deployment already recorded")
    build = json.loads((root / "BUILD.json").read_text())
    require(build.get("status") == "PASS", "build checks incomplete")
    require(
        run(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                str(spec["candidate_image"]),
            ]
        )
        == build["candidate_image_id"],
        "candidate image changed after validation",
    )
    check_live_base(spec)
    environment_hash_before = container_env_hash()
    environment = dict(
        os.environ,
        APP_A_IMAGE=str(spec["candidate_image"]),
        APP_A_ENV_FILE=str(RELEASE / "env/app-a.env"),
        APP_A_CONFIG_FILE=str(RELEASE / "env/global_config.yml"),
    )
    run(
        [
            "docker",
            "compose",
            "-p",
            "app-a-cloud",
            "-f",
            str(RELEASE / "compose/app-a.cloud.yml"),
            "config",
            "--quiet",
        ],
        env=environment,
        log=root / "compose-preflight.log",
    )
    rollback_dir = RELEASE / "_rollback" / root.name
    rollback_dir.mkdir(mode=0o700, exist_ok=False)
    for source, name in (
        (RELEASE / "manifest.env", "manifest.env.before"),
        (root / "release.json", "release.json"),
        (root / "cloud.py", "cloud.py"),
    ):
        shutil.copy2(source, rollback_dir / name)
        (rollback_dir / name).chmod(0o600)
    run(
        ["docker", "cp", f"{CONTAINER}:/app/reply_server.py", str(rollback_dir / "reply_server.py.before")]
    )
    (rollback_dir / "reply_server.py.before").chmod(0o600)
    backup = backup_database(root)
    run(
        ["docker", "cp", f"{CONTAINER}:{backup}", str(rollback_dir / "database.before.sqlite3")],
        timeout=180,
    )
    (rollback_dir / "database.before.sqlite3").chmod(0o600)
    rollback_script = rollback_dir / "rollback.sh"
    rollback_script.write_text(
        "#!/bin/sh\nset -eu\nexec python3 "
        + shlex.quote(str(rollback_dir / "cloud.py"))
        + " --remote rollback --root "
        + shlex.quote(str(rollback_dir))
        + "\n"
    )
    rollback_script.chmod(0o700)
    check_live_base(spec)
    try:
        atomic_env_update(
            RELEASE / "manifest.env",
            {"APP_A_IMAGE": str(spec["candidate_image"])},
        )
        compose(str(spec["candidate_image"]), root / "deploy-compose-private.log")
        state = verify_runtime(
            root,
            spec,
            environment_hash_before=environment_hash_before,
        )
    except Exception:
        rollback_remote(rollback_dir, spec)
        save(
            root / "DEPLOY.json",
            {
                "status": "FAILED_ROLLED_BACK",
                "rollback_dir": str(rollback_dir),
            },
        )
        raise
    report = {
        "status": "PASS",
        "deployed_at_utc": datetime.now(timezone.utc).isoformat(),
        "image": spec["candidate_image"],
        "rollback_image": spec["base_image"],
        "candidate_reply_sha256": spec["candidate_reply_sha256"],
        "rollback_dir": str(rollback_dir),
        "database_backup": backup,
        "database_restored": False,
        "runtime": state,
    }
    save(root / "DEPLOY.json", report)
    save(rollback_dir / "DEPLOY.json", report)
    print(json.dumps(report), flush=True)


def ssh_base() -> list[str]:
    return [
        "ssh",
        "-F",
        str(SSH_CONFIG),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        HOST,
    ]


def local_build() -> Path:
    repo = Path(__file__).resolve().parents[1]
    candidate = repo / "outputs/browser-pairing-context-20260914/candidate/reply_server.py"
    original = repo / "outputs/browser-pairing-context-20260914/original/reply_server.production.py"
    require(digest(original) == BASE_REPLY_SHA256, "captured base source drifted")
    require(digest(candidate) == CANDIDATE_REPLY_SHA256, "reviewed candidate drifted")
    review = repo / "outputs/browser-pairing-context-20260915"
    review.mkdir(mode=0o700, exist_ok=True)
    name = "browser-pairing-context-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = review / name
    root.mkdir(mode=0o700)
    (root / "candidate").mkdir()
    (root / "qa").mkdir()
    shutil.copy2(candidate, root / "candidate/reply_server.py")
    (root / "candidate/Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY reply_server.py /app/reply_server.py\n"
    )
    (root / "qa/smoke.py").write_text(
        "import hashlib,inspect,json,pathlib,reply_server\n"
        f"expected={CANDIDATE_REPLY_SHA256!r}\n"
        "source=pathlib.Path('/app/reply_server.py').read_bytes()\n"
        "assert hashlib.sha256(source).hexdigest()==expected\n"
        "helper=inspect.getsource(reply_server._browser_import_probe_context)\n"
        "route=inspect.getsource(reply_server.import_browser_extension_cookies)\n"
        "assert 'get_account_proxy_config' in helper\n"
        "assert 'device_id' in helper\n"
        "assert '**probe_context' in route\n"
        "assert '\"device_id\": probe_context[\"device_id\"]' in route\n"
        "print(json.dumps({'status':'PASS','helper':True,'proxy_context':True,'device_handoff':True}))\n"
    )
    shutil.copy2(__file__, root / "cloud.py")
    image = "xianyu-ai-manager:" + name
    bundle_hashes = {
        str(path.relative_to(root)): digest(path)
        for path in (root / "candidate").rglob("*")
        if path.is_file()
    }
    bundle_hashes["qa/smoke.py"] = digest(root / "qa/smoke.py")
    spec: dict[str, object] = {
        "base_image": BASE_IMAGE,
        "base_reply_sha256": BASE_REPLY_SHA256,
        "candidate_image": image,
        "candidate_reply_sha256": CANDIDATE_REPLY_SHA256,
        "migration": EXPECTED_MIGRATION,
        "bundle_hashes": bundle_hashes,
    }
    save(root / "release.json", spec)
    archive = root / "bundle.tgz"
    with tarfile.open(archive, "w:gz") as output:
        for entry in ("candidate", "qa", "cloud.py", "release.json"):
            output.add(root / entry, arcname=entry)
    archive.chmod(0o600)
    remote = "/tmp/" + name
    ssh = ssh_base()
    run(ssh + [shlex.join(["mkdir", "-m", "700", remote])])
    run(
        [
            "scp",
            "-F",
            str(SSH_CONFIG),
            "-o",
            "BatchMode=yes",
            str(archive),
            f"{HOST}:{remote}/bundle.tgz",
        ],
        log=root / "transfer.log",
        timeout=120,
    )
    run(ssh + [shlex.join(["tar", "-xzf", remote + "/bundle.tgz", "-C", remote])])
    result = run(
        ssh
        + [
            shlex.join(
                [
                    "sudo",
                    "-n",
                    "python3",
                    remote + "/cloud.py",
                    "--remote",
                    "build",
                    "--root",
                    remote,
                ]
            )
        ],
        log=root / "build-remote.log",
        timeout=600,
    )
    build_receipt = json.loads(result.splitlines()[-1])
    require(build_receipt["status"] == "PASS", "remote build failed")
    save(root / "BUILD.json", build_receipt)
    print("DEPLOYMENT_RUN=" + str(root.relative_to(repo)), flush=True)
    return root


def local_deploy(run_path: str) -> None:
    repo = Path(__file__).resolve().parents[1]
    review = (repo / "outputs/browser-pairing-context-20260915").resolve()
    root = (repo / run_path).resolve()
    require(root.parent == review, "run directory is outside the release review root")
    require(RUN_PATTERN.fullmatch(root.name), "invalid run identity")
    require((root / "BUILD.json").exists(), "build receipt missing")
    remote = "/tmp/" + root.name
    result = run(
        ssh_base()
        + [
            shlex.join(
                [
                    "sudo",
                    "-n",
                    "python3",
                    remote + "/cloud.py",
                    "--remote",
                    "deploy",
                    "--root",
                    remote,
                ]
            )
        ],
        log=root / "deploy-remote.log",
        timeout=600,
    )
    deploy_receipt = json.loads(result.splitlines()[-1])
    require(deploy_receipt["status"] == "PASS", "remote deploy failed")
    save(root / "DEPLOY.json", deploy_receipt)
    print(json.dumps(deploy_receipt), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("build", "deploy"))
    parser.add_argument("--run")
    parser.add_argument("--remote", choices=("build", "deploy", "rollback"))
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.remote:
        root = args.root.resolve()
        require(RUN_PATTERN.fullmatch(root.name), "invalid remote release identity")
        spec = json.loads((root / "release.json").read_text())
        with (RELEASE / ".ai-quality-release.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            {
                "build": build_remote,
                "deploy": deploy_remote,
                "rollback": rollback_remote,
            }[args.remote](root, spec)
        return
    require(args.phase, "--phase is required")
    if args.phase == "build":
        local_build()
    else:
        require(args.run, "--run is required for deploy")
        local_deploy(args.run)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        detail = f": {exc}" if isinstance(exc, RuntimeError) else ""
        print(
            "BROWSER_PAIRING_RELEASE_FAILED=" + type(exc).__name__ + detail,
            file=sys.stderr,
        )
        sys.exit(1)
