#!/usr/bin/env python3
"""法国账号固定回复的单文件派生镜像、一次原子重载、配置切换与受限回退。"""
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
import subprocess
import tempfile
import time


RELEASE = Path("/opt/app-suite-cloud/releases/cutover-20260827")
CONTAINER = "app-a-cloud-app-a-1"
LOCK = RELEASE / ".ai-quality-release.lock"
EXPECTED_SCHEMA = "2026091602"
CONFIG_FILES = (
    "manifest.env",
    "env/app-a.env",
    "env/global_config.yml",
    "compose/app-a.cloud.yml",
)
DOCKERFILE = "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/XianyuAutoAsync.py /app/XianyuAutoAsync.py\n"
ROOT_PATTERN = re.compile(
    r"^/(?:home/ubuntu|opt/app-suite-cloud/releases/cutover-20260827/_rollback)/"
    r"france-unified-reply-\d{8}T\d{6}Z$"
)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def sha_bytes(value):
    return hashlib.sha256(value).hexdigest()


def sha(path):
    return sha_bytes(Path(path).read_bytes())


def atomic(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=path.name + ".pending-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def save(path, value, mode=0o600):
    atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode(), mode)


def run(args, *, data=None, env=None, timeout=60, cwd=None, log=None):
    try:
        result = subprocess.run(
            args,
            input=data,
            capture_output=True,
            env=env,
            timeout=timeout,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        if log:
            output = (exc.stdout or b"") + (exc.stderr or b"")
            atomic(log, output)
        raise RuntimeError(args[0] + "_timeout") from exc
    if log:
        atomic(log, result.stdout + result.stderr)
    require(result.returncode == 0, args[0] + "_exit_" + str(result.returncode))
    return result.stdout


def inspect(name):
    return json.loads(run(["docker", "inspect", name]))[0]


def canonical_hash(value):
    return sha_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode())


def runtime_signature(container):
    config = container["Config"]
    host = container["HostConfig"]
    return {
        "environment": canonical_hash(sorted(config.get("Env") or [])),
        "command": canonical_hash(
            [config.get(key) for key in ("Cmd", "Entrypoint", "User", "WorkingDir", "Healthcheck")]
        ),
        "mounts": canonical_hash(sorted(container.get("Mounts") or [], key=lambda item: item["Destination"])),
        "ports": canonical_hash(host.get("PortBindings")),
        "networks": canonical_hash(sorted(container["NetworkSettings"]["Networks"])),
        "restart": canonical_hash(host.get("RestartPolicy")),
    }


def other_services():
    ids = run(["docker", "ps", "-aq"]).decode().split()
    containers = json.loads(run(["docker", "inspect", *ids])) if ids else []
    return {
        item["Name"]: {
            "id": item["Id"],
            "started_at": item["State"]["StartedAt"],
            "restarts": item["RestartCount"],
            "status": item["State"]["Status"],
        }
        for item in containers
        if item["Name"] != "/" + CONTAINER
        and (
            item["Name"].startswith("/app-b-cloud-")
            or item["Name"] in {"/app-suite-cloudflared", "/qq-support-astrbot"}
        )
    }


def config_hashes():
    return {name: sha(RELEASE / name) for name in CONFIG_FILES}


def compose():
    return ["docker", "compose", "-p", "app-a-cloud", "-f", str(RELEASE / "compose/app-a.cloud.yml")]


def environment(image):
    return dict(
        os.environ,
        APP_A_IMAGE=image,
        APP_A_ENV_FILE=str(RELEASE / "env/app-a.env"),
        APP_A_CONFIG_FILE=str(RELEASE / "env/global_config.yml"),
    )


def manifest_image(raw):
    values = re.findall(rb"^APP_A_IMAGE=(.*)$", raw, re.M)
    require(len(values) == 1, "manifest_image_count_changed")
    return values[0].decode()


def replace_manifest_image(raw, image):
    require(manifest_image(raw), "manifest_image_missing")
    return re.sub(rb"^APP_A_IMAGE=.*$", b"APP_A_IMAGE=" + image.encode(), raw, flags=re.M)


def file_hash(container_or_image, path, *, image=False):
    if image:
        command = [
            "docker", "run", "--rm", "--pull=never", "--network", "none",
            "--entrypoint", "sha256sum", container_or_image, path,
        ]
    else:
        command = ["docker", "exec", container_or_image, "sha256sum", path]
    return run(command).decode().split()[0]


def ready(container=CONTAINER):
    output = run(
        [
            "docker", "exec", container, "python3", "-c",
            "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8).read().decode())",
        ],
        timeout=20,
    )
    return json.loads(output)


def run_config(root, mode, unit, container=CONTAINER):
    source = (root / "config.py").read_text()
    output = run(
        ["docker", "exec", "-i", "-w", "/app", container, "python3", "-", mode,
         "--container", "--unit", unit],
        data=source.encode(),
        timeout=75,
    )
    result = json.loads(output)
    expected = {
        "preflight": "PREFLIGHT",
        "apply": "APPLIED",
        "verify": "VERIFIED",
        "restore": "RESTORED",
    }[mode]
    require(result.get("status") == expected, "config_" + mode + "_failed")
    return result


def validate_root(root):
    require(ROOT_PATTERN.fullmatch(str(root)) is not None, "release_root_not_allowed")


def load_bundle(root):
    validate_root(root)
    manifest = json.loads((root / "release.json").read_text())
    require(root.name == manifest.get("release_id"), "release_identity_mismatch")
    require((root / "Dockerfile").read_text() == DOCKERFILE, "dockerfile_scope_changed")
    bundle = json.loads((root / "bundle.json").read_text())
    expected = {
        path: sha(root / path)
        for path in (
            "release.py",
            "config.py",
            "release.json",
            "Dockerfile",
            "candidate/XianyuAutoAsync.py",
            "qa/test_france_unified_reply.py",
        )
    }
    require(bundle == expected, "bundle_hash_mismatch")
    require(manifest.get("candidate_source_sha256") == expected["candidate/XianyuAutoAsync.py"],
            "candidate_source_binding_mismatch")
    require(manifest.get("config_source_sha256") == expected["config.py"],
            "config_source_binding_mismatch")
    return manifest


def baseline(root, manifest):
    current = inspect(CONTAINER)
    require(current["Image"] == manifest["runtime_image_id"], "runtime_image_changed")
    require(current["State"].get("Health", {}).get("Status") == "healthy", "runtime_unhealthy")
    require(current.get("RestartCount") == 0 and not current["State"].get("OOMKilled"), "runtime_restart_or_oom")
    raw = (RELEASE / "manifest.env").read_bytes()
    require(manifest_image(raw) == manifest["base_persistent_image"], "persistent_manifest_changed")
    persistent = inspect(manifest["base_persistent_image"])
    require(persistent["Id"] == manifest["base_persistent_image_id"], "persistent_image_id_changed")
    checks = {
        "runtime_source": file_hash(CONTAINER, "/app/XianyuAutoAsync.py") == manifest["base_source_sha256"],
        "persistent_source": file_hash(persistent["Id"], "/app/XianyuAutoAsync.py", image=True)
        == manifest["base_source_sha256"],
        "runtime_index": file_hash(CONTAINER, "/app/static/index.html") == manifest["index_sha256"],
        "persistent_index": file_hash(persistent["Id"], "/app/static/index.html", image=True)
        == manifest["index_sha256"],
        "runtime_assets": file_hash(CONTAINER, "/app/static/.asset-generations.json")
        == manifest["asset_manifest_sha256"],
        "persistent_assets": file_hash(persistent["Id"], "/app/static/.asset-generations.json", image=True)
        == manifest["asset_manifest_sha256"],
    }
    require(all(checks.values()), "baseline_file_hash_changed")
    health = ready()
    require(health.get("status") == "ready" and health.get("migration_version") == EXPECTED_SCHEMA,
            "baseline_readiness_changed")
    config = run_config(root, "preflight", manifest["config_unit"])
    return {
        "recorded_utc": now(),
        "container_id": current["Id"],
        "container_id_sha256": sha_bytes(current["Id"].encode()),
        "started_at": current["State"]["StartedAt"],
        "runtime_image_id": current["Image"],
        "runtime_signature": runtime_signature(current),
        "other_services": other_services(),
        "config_files": config_hashes(),
        "manifest_sha256": sha_bytes(raw),
        "persistent_image_id": persistent["Id"],
        "checks": checks,
        "ready": health,
        "account_preflight": config,
    }


def startup(root, manifest, image_id):
    name = manifest["release_id"] + "-startup"
    require(subprocess.run(["docker", "inspect", name], capture_output=True).returncode != 0,
            "startup_container_exists")
    run(
        [
            "docker", "run", "-d", "--pull=never", "--name", name, "--network", "none",
            "--cpus", "0.5", "--memory", "768m", "--pids-limit", "128",
            "-e", "DB_PATH=/tmp/france-unified-startup.sqlite3",
            "-e", "SQL_LOG_ENABLED=false", "-e", "LOGURU_LEVEL=ERROR",
            "-e", "PYTHONDONTWRITEBYTECODE=1", image_id,
        ],
        timeout=30,
    )
    try:
        state = inspect(name)
        require(not state.get("Mounts") and state["HostConfig"]["NetworkMode"] == "none",
                "startup_not_isolated")
        for _ in range(70):
            probe = subprocess.run(
                [
                    "docker", "exec", name, "python3", "-c",
                    "import json,urllib.request;h=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2));assert h['status']=='ready' and h['migration_version']=='2026091602';print(json.dumps(h))",
                ],
                capture_output=True,
                timeout=6,
            )
            if probe.returncode == 0:
                return {"status": "PASS", "ready": json.loads(probe.stdout), "network": "none", "mounts": 0}
            require(inspect(name)["State"]["Running"], "startup_container_stopped")
            time.sleep(1)
        raise RuntimeError("startup_not_ready")
    finally:
        try:
            run(["docker", "logs", name], timeout=30, log=root / "startup.log")
        finally:
            run(["docker", "rm", "-f", "-v", name], timeout=30)


def build(root):
    manifest = load_bundle(root)
    require(not (root / "BUILD.json").exists(), "build_receipt_exists")
    before = baseline(root, manifest)
    base = inspect(manifest["base_persistent_image_id"])
    pinned = manifest["image"] + "-base"
    run(["docker", "tag", base["Id"], pinned])
    run(
        [
            "docker", "build", "--network", "none", "--pull=false",
            "--build-arg", "BASE_IMAGE=" + pinned, "-t", manifest["image"], ".",
        ],
        cwd=root,
        timeout=300,
        log=root / "docker-build.log",
    )
    candidate = inspect(manifest["image"])
    require(candidate["Config"] == base["Config"], "candidate_image_config_changed")
    layers = base["RootFS"]["Layers"]
    require(candidate["RootFS"]["Layers"][: len(layers)] == layers, "candidate_not_derived_from_base")
    require(file_hash(candidate["Id"], "/app/XianyuAutoAsync.py", image=True)
            == manifest["candidate_source_sha256"], "candidate_source_hash_mismatch")
    require(file_hash(candidate["Id"], "/app/static/index.html", image=True)
            == manifest["index_sha256"], "candidate_index_changed")
    require(file_hash(candidate["Id"], "/app/static/.asset-generations.json", image=True)
            == manifest["asset_manifest_sha256"], "candidate_assets_changed")
    run(
        [
            "docker", "run", "--rm", "--pull=never", "--network", "none",
            "--entrypoint", "python3", candidate["Id"], "-m", "py_compile", "/app/XianyuAutoAsync.py",
        ],
        timeout=45,
        log=root / "pycompile.log",
    )
    test_output = run(
        [
            "docker", "run", "--rm", "--pull=never", "--network", "none",
            "--cpus", "0.5", "--memory", "768m", "--pids-limit", "128",
            "--mount", f"type=bind,source={root / 'qa'},target=/qa,readonly",
            "-e", "DB_PATH=/tmp/france-unified-test.sqlite3", "-e", "SQL_LOG_ENABLED=false",
            "-e", "LOGURU_LEVEL=ERROR", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "PYTHONPATH=/app", "--entrypoint", "python3", candidate["Id"],
            "/qa/test_france_unified_reply.py", "-v",
        ],
        timeout=180,
        log=root / "candidate-tests.log",
    )
    start = startup(root, manifest, candidate["Id"])
    after = baseline(root, manifest)
    require(after["container_id"] == before["container_id"], "production_changed_during_build")
    require(after["config_files"] == before["config_files"], "release_config_changed_during_build")
    record = {
        "status": "PASS",
        "recorded_utc": now(),
        "image": manifest["image"],
        "image_id": candidate["Id"],
        "base_image_id": base["Id"],
        "baseline": before,
        "test_bytes": len(test_output),
        "tests": 7,
        "startup": start,
        "production_unchanged": True,
    }
    save(root / "BUILD.json", record)
    return record


def compose_check(current, candidate, image):
    resolved = json.loads(run(compose() + ["config", "--format", "json"], env=environment(image)))
    require(set(resolved["services"]) == {"app-a"}, "compose_service_set_changed")
    service = resolved["services"]["app-a"]
    require(service["image"] == image, "compose_candidate_image_mismatch")
    require(candidate["Config"] == inspect(image)["Config"], "candidate_tag_changed")
    return canonical_hash(resolved)


def rollback_wrapper(root):
    return (
        "#!/bin/sh\nset -eu\nexec sudo -n python3 " + shlex.quote(str(root / "release.py"))
        + " rollback --root " + shlex.quote(str(root)) + " \"$@\"\n"
    )


def prepare(root):
    manifest = load_bundle(root)
    build_record = json.loads((root / "BUILD.json").read_text())
    require(build_record.get("status") == "PASS", "build_not_pass")
    require(inspect(manifest["image"])["Id"] == build_record["image_id"], "candidate_tag_drift")
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = baseline(root, manifest)
        require(current["container_id"] == build_record["baseline"]["container_id"],
                "runtime_changed_after_build")
        candidate = inspect(build_record["image_id"])
        compose_hash = compose_check(inspect(CONTAINER), candidate, manifest["image"])
        rollback = RELEASE / "_rollback" / manifest["release_id"]
        require(not rollback.exists(), "rollback_directory_exists")
        rollback.mkdir(mode=0o700)
        for relative in (
            "release.py", "config.py", "release.json", "bundle.json", "Dockerfile",
            "candidate/XianyuAutoAsync.py", "qa/test_france_unified_reply.py", "BUILD.json",
        ):
            target = rollback / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / relative, target)
            target.chmod(0o600)
        for relative in CONFIG_FILES:
            target = rollback / "original-config" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(RELEASE / relative, target)
            target.chmod(0o600)
        atomic(rollback / "rollback.sh", rollback_wrapper(rollback).encode(), 0o700)
        prepared = {
            "status": "PASS",
            "recorded_utc": now(),
            "baseline": current,
            "image_id": build_record["image_id"],
            "compose_hash": compose_hash,
            "rollback_dir": str(rollback),
            "manifest_mode": (RELEASE / "manifest.env").stat().st_mode & 0o777,
            "reloads_before": 0,
        }
        save(root / "PREPARED.json", prepared)
        save(rollback / "PREPARED.json", prepared)
        return prepared


def compose_once(root, image, name):
    command = compose() + [
        "up", "-d", "--no-deps", "--no-build", "--pull", "never",
        "--wait", "--wait-timeout", "150", "app-a",
    ]
    receipt = root / name
    try:
        process = subprocess.run(command, env=environment(image), capture_output=True, timeout=180)
    except subprocess.TimeoutExpired as exc:
        atomic(root / (name + ".log"), (exc.stdout or b"") + (exc.stderr or b""))
        save(receipt, {
            "status": "UNKNOWN", "recorded_utc": now(), "reload_commands": 1,
            "instruction": "inspect current state; do not repeat compose automatically",
        })
        raise RuntimeError("compose_result_unknown") from exc
    atomic(root / (name + ".log"), process.stdout + process.stderr)
    result = {
        "status": "PASS" if process.returncode == 0 else "FAIL",
        "exit_code": process.returncode,
        "recorded_utc": now(),
        "reload_commands": 1,
    }
    save(receipt, result)
    require(process.returncode == 0, "compose_reload_failed_no_retry")
    return result


def verify(root):
    manifest = load_bundle(root)
    build_record = json.loads((root / "BUILD.json").read_text())
    prepared = json.loads((root / "PREPARED.json").read_text())
    current = inspect(CONTAINER)
    health = ready()
    config = run_config(root, "verify", manifest["config_unit"])
    values = manifest_image((RELEASE / "manifest.env").read_bytes())
    checks = {
        "candidate_image": current["Image"] == build_record["image_id"] == prepared["image_id"],
        "new_instance": current["Id"] != prepared["baseline"]["container_id"],
        "healthy_ready": current["State"].get("Health", {}).get("Status") == "healthy"
        and health.get("status") == "ready",
        "schema_unchanged": health.get("migration_version") == EXPECTED_SCHEMA,
        "source": file_hash(CONTAINER, "/app/XianyuAutoAsync.py") == manifest["candidate_source_sha256"],
        "index": file_hash(CONTAINER, "/app/static/index.html") == manifest["index_sha256"],
        "assets": file_hash(CONTAINER, "/app/static/.asset-generations.json")
        == manifest["asset_manifest_sha256"],
        "manifest": values == manifest["image"],
        "runtime_configuration": runtime_signature(current) == prepared["baseline"]["runtime_signature"],
        "other_services": other_services() == prepared["baseline"]["other_services"],
        "non_manifest_config": all(
            config_hashes()[name] == prepared["baseline"]["config_files"][name]
            for name in CONFIG_FILES if name != "manifest.env"
        ),
        "restart_oom": current.get("RestartCount") == 0 and not current["State"].get("OOMKilled"),
        "fixed_reply_config": config.get("default_enabled") == 1
        and config.get("ai_enabled") == 0
        and config.get("keyword_replies_fixed") == 5,
        "rollback_bundle": Path(prepared["rollback_dir"], "rollback.sh").is_file(),
    }
    result = {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "recorded_utc": now(),
        "checks": checks,
        "container_id_sha256": sha_bytes(current["Id"].encode()),
        "image_id": current["Image"],
        "started_at": current["State"]["StartedAt"],
        "ready": health,
        "config": config,
        "reload_commands": 1,
        "database_restored": False,
    }
    save(root / "DEPLOYED.json", result)
    require(all(checks.values()), "post_deploy_failed:" + ",".join(key for key, value in checks.items() if not value))
    return result


def apply(root):
    manifest = load_bundle(root)
    build_record = json.loads((root / "BUILD.json").read_text())
    prepared = json.loads((root / "PREPARED.json").read_text())
    require(build_record.get("status") == prepared.get("status") == "PASS", "build_or_prepare_missing")
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = baseline(root, manifest)
        require(current["container_id"] == prepared["baseline"]["container_id"],
                "runtime_changed_after_prepare")
        require(current["config_files"] == prepared["baseline"]["config_files"],
                "release_config_changed_after_prepare")
        require(other_services() == prepared["baseline"]["other_services"],
                "other_services_changed_after_prepare")
        require(inspect(manifest["image"])["Id"] == prepared["image_id"], "candidate_tag_changed")
        raw = (RELEASE / "manifest.env").read_bytes()
        require(manifest_image(raw) == manifest["base_persistent_image"], "manifest_changed_after_prepare")
        marker = RELEASE / "_rollback" / (manifest["release_id"] + ".attempted")
        descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(str(root) + "\n")
        save(root / "ATTEMPT.json", {
            "status": "RECORDED", "recorded_utc": now(),
            "old_container_id_sha256": sha_bytes(current["container_id"].encode()),
            "candidate_image_id": prepared["image_id"], "reload_commands": 1,
        })
        atomic(RELEASE / "manifest.env", replace_manifest_image(raw, manifest["image"]), prepared["manifest_mode"])
        compose_once(root, manifest["image"], "RELOAD.json")
        reloaded = inspect(CONTAINER)
        require(reloaded["Image"] == prepared["image_id"], "candidate_not_loaded")
        require(file_hash(CONTAINER, "/app/XianyuAutoAsync.py") == manifest["candidate_source_sha256"],
                "candidate_source_not_loaded")
        config = run_config(root, "apply", manifest["config_unit"])
        save(root / "CONFIG_APPLIED.json", config)
    return verify(root)


def rollback(root, authorized):
    require(authorized, "rollback_requires_authorize_additional_reload")
    manifest = load_bundle(root)
    build_record = json.loads((root / "BUILD.json").read_text())
    prepared = json.loads((root / "PREPARED.json").read_text())
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = inspect(CONTAINER)
        require(current["Image"] == build_record["image_id"], "newer_runtime_refuses_rollback")
        require(runtime_signature(current) == prepared["baseline"]["runtime_signature"],
                "runtime_configuration_changed")
        require(other_services() == prepared["baseline"]["other_services"], "other_services_changed")
        config = run_config(root, "restore", manifest["config_unit"])
        save(root / "CONFIG_RESTORED.json", config)
        raw = (RELEASE / "manifest.env").read_bytes()
        require(manifest_image(raw) == manifest["image"], "manifest_pointer_changed")
        original = Path(prepared["rollback_dir"], "original-config/manifest.env").read_bytes()
        require(manifest_image(original) == manifest["base_persistent_image"], "rollback_manifest_invalid")
        atomic(RELEASE / "manifest.env", original, prepared["manifest_mode"])
        compose_once(root, manifest["base_persistent_image"], "ROLLBACK_RELOAD.json")
        after = inspect(CONTAINER)
        require(after["Image"] == manifest["base_persistent_image_id"], "old_image_not_loaded")
        require(file_hash(CONTAINER, "/app/XianyuAutoAsync.py") == manifest["base_source_sha256"],
                "old_source_not_restored")
        preflight = run_config(root, "preflight", manifest["config_unit"])
        result = {
            "status": "PASS", "recorded_utc": now(), "reload_commands": 1,
            "database_restored": False, "image_id": after["Image"], "config": preflight,
        }
        save(root / "ROLLED_BACK.json", result)
        return result


def failure(root, action, exc):
    try:
        save(root / (action.upper() + "_FAIL.json"), {
            "status": "FAIL", "phase": action, "recorded_utc": now(),
            "error_type": type(exc).__name__, "error": str(exc),
        })
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "prepare", "apply", "verify", "rollback"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--authorize-additional-reload", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "rollback":
            result = rollback(args.root, args.authorize_additional_reload)
        else:
            result = {"build": build, "prepare": prepare, "apply": apply, "verify": verify}[args.action](args.root)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    except Exception as exc:
        failure(args.root, args.action, exc)
        raise


if __name__ == "__main__":
    main()
