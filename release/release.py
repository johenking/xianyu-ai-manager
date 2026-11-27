#!/usr/bin/env python3
"""CAD 谈单：多文件派生镜像、一次原子重载、可回退。

在云 HOST 上以 root 运行：
  python3 release.py build    --root <发布目录>
  python3 release.py apply    --root <发布目录>
  python3 release.py verify   --root <发布目录>
  python3 release.py rollback --root <发布目录> --authorize-additional-reload

发布目录里要有：release.json、candidate/<相对路径>…（只放本次改动的文件）。
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

RELEASE = Path("/opt/app-suite-cloud/releases/cutover-20260827")
CONTAINER = "app-a-cloud-app-a-1"
LOCK = RELEASE / ".ai-quality-release.lock"
EXPECTED_SCHEMA = "2026091602"
MANIFEST = RELEASE / "manifest.env"
ENV_FILE = RELEASE / "env" / "app-a.env"
ENV_KEY = "AI_REPLY_QUOTE_INTAKE_ITEMS"
ROOT_PATTERN = re.compile(r"^/home/ubuntu/cad-quote-intake-\d{8}T\d{6}Z$")
# 回滚只用落盘在发布目录 _rollback 下的自包含副本，不依赖上传目录
ROLLBACK_PATTERN = re.compile(r"^/opt/app-suite-cloud/releases/cutover-20260827/_rollback/cad-quote-intake-\d{8}T\d{6}Z$")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def run(args, *, data=None, env=None, timeout=60):
    result = subprocess.run(args, input=data, env=env, capture_output=True, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"command_failed:{args[0]}:{args[1] if len(args) > 1 else ''}:"
                           + result.stderr.decode(errors="replace")[-400:])
    return result.stdout


def atomic(path: Path, data: bytes, mode: int):
    tmp = path.with_name(path.name + ".tmp-cad")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def save(path: Path, value):
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2).encode(), 0o600)


def inspect(name):
    return json.loads(run(["docker", "inspect", name]))[0]


def compose():
    return ["docker", "compose", "-p", "app-a-cloud", "-f", str(RELEASE / "compose/app-a.cloud.yml")]


def environment(image):
    return dict(os.environ, APP_A_IMAGE=image, APP_A_ENV_FILE=str(ENV_FILE),
                APP_A_CONFIG_FILE=str(RELEASE / "env/global_config.yml"))


def manifest_image(raw: bytes) -> str:
    values = re.findall(rb"^APP_A_IMAGE=(.*)$", raw, re.M)
    require(len(values) == 1, "manifest_image_count_changed")
    return values[0].decode()


def container_hash(container, path):
    out = subprocess.run(["docker", "exec", container, "sha256sum", path], capture_output=True)
    return out.stdout.decode().split()[0] if out.returncode == 0 else None


def image_hash(image, path):
    out = subprocess.run(["docker", "run", "--rm", "--pull=never", "--network", "none",
                          "--entrypoint", "sha256sum", image, path], capture_output=True)
    return out.stdout.decode().split()[0] if out.returncode == 0 else None


def ready(container=CONTAINER):
    return json.loads(run([
        "docker", "exec", container, "python3", "-c",
        "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8).read().decode())",
    ], timeout=20))


def other_services():
    ids = run(["docker", "ps", "-aq"]).decode().split()
    containers = json.loads(run(["docker", "inspect", *ids])) if ids else []
    return {
        c["Name"]: {"id": c["Id"], "started_at": c["State"]["StartedAt"],
                    "restarts": c["RestartCount"], "status": c["State"]["Status"]}
        for c in containers if c["Name"] != "/" + CONTAINER and (
            c["Name"].startswith("/app-b-cloud-") or c["Name"] in {"/app-suite-cloudflared", "/qq-support-astrbot"}
        )
    }


def load(root: Path):
    require(ROOT_PATTERN.fullmatch(str(root)) is not None, "release_root_not_allowed")
    manifest = json.loads((root / "release.json").read_text())
    require(root.name == manifest["release_id"], "release_identity_mismatch")
    for rel, digest in manifest["files"].items():
        require(sha_bytes((root / "candidate" / rel).read_bytes()) == digest, "candidate_hash_mismatch:" + rel)
    require(re.fullmatch(r"\d{6,20}(,\d{6,20})*", manifest["env_value"]) is not None, "env_value_invalid")
    return manifest


def baseline(manifest):
    current = inspect(CONTAINER)
    require(current["Image"] == manifest["base_image_id"], "runtime_image_changed")
    require(manifest_image(MANIFEST.read_bytes()) == manifest["base_image"], "manifest_image_changed")
    for rel, digest in manifest["base_files"].items():
        require(container_hash(CONTAINER, "/app/" + rel) == digest, "runtime_base_file_changed:" + rel)
    for rel in manifest["new_files"]:
        require(container_hash(CONTAINER, "/app/" + rel) is None, "runtime_new_file_exists:" + rel)
    env_raw = ENV_FILE.read_bytes()
    require(not re.search(rb"^" + ENV_KEY.encode() + rb"=", env_raw, re.M), "env_key_already_present")
    health = ready()
    require(health.get("status") == "ready" and health.get("migration_version") == EXPECTED_SCHEMA, "baseline_not_ready")
    return {"container_id": current["Id"], "manifest_sha256": sha_bytes(MANIFEST.read_bytes()),
            "env_sha256": sha_bytes(env_raw), "other_services": other_services()}


def build(root: Path):
    manifest = load(root)
    require(not (root / "BUILD.json").exists(), "build_receipt_exists")
    before = baseline(manifest)
    lines = ["ARG BASE_IMAGE", "FROM ${BASE_IMAGE}"]
    lines += [f"COPY candidate/{rel} /app/{rel}" for rel in manifest["files"]]
    (root / "Dockerfile").write_text("\n".join(lines) + "\n")
    pinned = manifest["image"] + "-base"
    run(["docker", "tag", manifest["base_image_id"], pinned])
    # 只有 COPY 层，不需要网络
    run(["docker", "build", "--network", "none", "--build-arg", "BASE_IMAGE=" + pinned,
         "-t", manifest["image"], str(root)], timeout=600)
    candidate = inspect(manifest["image"])
    for rel, digest in manifest["files"].items():
        require(image_hash(manifest["image"], "/app/" + rel) == digest, "candidate_image_file_mismatch:" + rel)
    for rel in manifest["unchanged_check"]:
        require(image_hash(manifest["image"], "/app/" + rel) == container_hash(CONTAINER, "/app/" + rel),
                "unrelated_file_changed:" + rel)
    startup = isolated_startup(manifest, candidate["Id"])
    record = {"status": "PASS", "recorded_utc": now(), "image_id": candidate["Id"],
              "baseline": before, "startup": startup}
    save(root / "BUILD.json", record)
    return record


def isolated_startup(manifest, image_id):
    name = manifest["release_id"] + "-startup"
    require(subprocess.run(["docker", "inspect", name], capture_output=True).returncode != 0, "startup_container_exists")
    run(["docker", "run", "-d", "--pull=never", "--name", name, "--network", "none",
         "--cpus", "0.5", "--memory", "768m", "--pids-limit", "128",
         "-e", "DB_PATH=/tmp/cad-intake-startup.sqlite3", "-e", "SQL_LOG_ENABLED=false",
         "-e", "LOGURU_LEVEL=ERROR", "-e", "PYTHONDONTWRITEBYTECODE=1",
         "-e", f"{ENV_KEY}={manifest['env_value']}", image_id], timeout=30)
    try:
        state = inspect(name)
        require(not state.get("Mounts") and state["HostConfig"]["NetworkMode"] == "none", "startup_not_isolated")
        for _ in range(90):
            probe = subprocess.run([
                "docker", "exec", name, "python3", "-c",
                "import json,urllib.request;h=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=2));"
                f"assert h['status']=='ready' and h['migration_version']=='{EXPECTED_SCHEMA}';print(json.dumps(h))",
            ], capture_output=True, timeout=6)
            if probe.returncode == 0:
                imports = run(["docker", "exec", "-w", "/app", name, "python3", "-c",
                               "import services.cad_quote_intake, support_api, support_handoff, XianyuAutoAsync;print('ok')"],
                              timeout=60).decode().strip()
                page = run(["docker", "exec", name, "python3", "-c",
                            "import urllib.request;r=urllib.request.urlopen('http://127.0.0.1:8080/static/quote-tasks.html',timeout=5);"
                            "print(r.status, len(r.read()))"], timeout=20).decode().strip()
                return {"status": "PASS", "ready": json.loads(probe.stdout), "imports": imports, "page": page,
                        "network": "none", "mounts": 0}
            require(inspect(name)["State"]["Running"], "startup_container_stopped")
            time.sleep(1)
        raise RuntimeError("startup_not_ready")
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, timeout=30)


def backup_database(release_id):
    script = (
        "import sqlite3,os\n"
        "p=os.environ.get('DB_PATH') or '/app/data/xianyu_data.db'\n"
        "assert os.path.getsize(p)>0, p\n"
        f"b='/app/backups/{release_id}.sqlite3'\n"
        "assert not os.path.exists(b)\n"
        "s=sqlite3.connect(p,timeout=30);d=sqlite3.connect(b);s.backup(d);d.close();os.chmod(b,0o600)\n"
        "r=sqlite3.connect('file:'+b+'?mode=ro',uri=True).execute('PRAGMA quick_check').fetchone()[0]\n"
        "print(p, b, os.path.getsize(b), r)\n"
    )
    out = run(["docker", "exec", "-i", CONTAINER, "python3", "-"], data=script.encode(), timeout=180).decode().split()
    require(out[-1] == "ok", "backup_quick_check_failed")
    return {"source": out[0], "path": out[1], "bytes": int(out[2]), "quick_check": out[3]}


def rollback_wrapper(rollback_dir: Path):
    return ("#!/bin/sh\nset -eu\nexec python3 " + shlex.quote(str(rollback_dir / "release.py"))
            + " rollback --root " + shlex.quote(str(rollback_dir)) + " \"$@\"\n")


def compose_once(root: Path, image: str, name: str):
    command = compose() + ["up", "-d", "--no-deps", "--no-build", "--pull", "never",
                           "--wait", "--wait-timeout", "150", "app-a"]
    try:
        process = subprocess.run(command, env=environment(image), capture_output=True, timeout=200)
    except subprocess.TimeoutExpired as exc:
        save(root / name, {"status": "UNKNOWN", "recorded_utc": now(),
                           "instruction": "inspect current state; do not repeat compose automatically"})
        raise RuntimeError("compose_result_unknown") from exc
    atomic(root / (name + ".log"), process.stdout + process.stderr, 0o600)
    save(root / name, {"status": "PASS" if process.returncode == 0 else "FAIL",
                       "exit_code": process.returncode, "recorded_utc": now()})
    require(process.returncode == 0, "compose_reload_failed_no_retry")


def apply(root: Path):
    manifest = load(root)
    build_record = json.loads((root / "BUILD.json").read_text())
    require(build_record["status"] == "PASS", "build_not_pass")
    require(inspect(manifest["image"])["Id"] == build_record["image_id"], "candidate_tag_drift")
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = baseline(manifest)
        require(current["container_id"] == build_record["baseline"]["container_id"], "runtime_changed_after_build")
        rollback_dir = RELEASE / "_rollback" / manifest["release_id"]
        require(not rollback_dir.exists(), "rollback_directory_exists")
        backup = backup_database(manifest["release_id"])
        rollback_dir.mkdir(mode=0o700)
        for rel in ("release.py", "release.json", "BUILD.json", "Dockerfile"):
            shutil.copy2(root / rel, rollback_dir / rel)
            (rollback_dir / rel).chmod(0o600)
        (rollback_dir / "original-config").mkdir(mode=0o700)
        manifest_raw, env_raw = MANIFEST.read_bytes(), ENV_FILE.read_bytes()
        require(sha_bytes(manifest_raw) == current["manifest_sha256"] and sha_bytes(env_raw) == current["env_sha256"],
                "config_changed_during_prepare")
        new_env = env_raw if env_raw.endswith(b"\n") else env_raw + b"\n"
        new_env += f"{ENV_KEY}={manifest['env_value']}\n".encode()
        new_manifest = re.sub(rb"^APP_A_IMAGE=.*$", b"APP_A_IMAGE=" + manifest["image"].encode(), manifest_raw, flags=re.M)
        atomic(rollback_dir / "original-config" / "manifest.env", manifest_raw, 0o600)
        atomic(rollback_dir / "original-config" / "app-a.env", env_raw, 0o600)
        atomic(rollback_dir / "rollback.sh", rollback_wrapper(rollback_dir).encode(), 0o700)
        # 记下本次发布会写成的配置哈希：回滚只接受“原样”或“本次写过”的状态，其他一律视为漂移。
        prepared = {"status": "PASS", "recorded_utc": now(), "baseline": current, "backup": backup,
                    "rollback_dir": str(rollback_dir), "manifest_mode": MANIFEST.stat().st_mode & 0o777,
                    "env_mode": ENV_FILE.stat().st_mode & 0o777,
                    "applied": {"manifest_sha256": sha_bytes(new_manifest), "env_sha256": sha_bytes(new_env)}}
        save(root / "PREPARED.json", prepared)
        save(rollback_dir / "PREPARED.json", prepared)
        save(rollback_dir / "ATTEMPT.json", {"status": "RECORDED", "recorded_utc": now(),
                                             "instruction": "失败时执行本目录 rollback.sh --authorize-additional-reload"})
        atomic(ENV_FILE, new_env, prepared["env_mode"])
        atomic(MANIFEST, new_manifest, prepared["manifest_mode"])
        compose_once(root, manifest["image"], "RELOAD.json")
    return verify(root)


def verify(root: Path):
    manifest = load(root)
    build_record = json.loads((root / "BUILD.json").read_text())
    prepared = json.loads((root / "PREPARED.json").read_text())
    current = inspect(CONTAINER)
    health = ready()
    env = current["Config"].get("Env") or []
    others = other_services()
    checks = {
        "candidate_image": current["Image"] == build_record["image_id"],
        "new_instance": current["Id"] != prepared["baseline"]["container_id"],
        "healthy_ready": current["State"].get("Health", {}).get("Status") == "healthy" and health.get("status") == "ready",
        "schema_unchanged": health.get("migration_version") == EXPECTED_SCHEMA,
        "files": all(container_hash(CONTAINER, "/app/" + rel) == d for rel, d in manifest["files"].items()),
        "manifest": manifest_image(MANIFEST.read_bytes()) == manifest["image"],
        "env_value": f"{ENV_KEY}={manifest['env_value']}" in env,
        "restart_oom": current.get("RestartCount") == 0 and not current["State"].get("OOMKilled"),
        "other_services": others == prepared["baseline"]["other_services"],
        "rollback_bundle": Path(prepared["rollback_dir"], "rollback.sh").is_file(),
    }
    result = {"status": "PASS" if all(checks.values()) else "FAIL", "recorded_utc": now(), "checks": checks,
              "image_id": current["Image"], "started_at": current["State"]["StartedAt"], "ready": health}
    if not checks["other_services"]:
        before = prepared["baseline"]["other_services"]
        result["other_services_diff"] = sorted(k for k in set(before) | set(others) if before.get(k) != others.get(k))
    save(root / "DEPLOYED.json", result)
    require(all(checks.values()), "post_deploy_failed:" + ",".join(k for k, v in checks.items() if not v))
    return result


def rollback(root: Path, authorized: bool):
    require(authorized, "rollback_requires_authorize_additional_reload")
    require(ROLLBACK_PATTERN.fullmatch(str(root)) is not None, "rollback_root_must_be_rollback_dir")
    manifest = json.loads((root / "release.json").read_text())
    prepared = json.loads((root / "PREPARED.json").read_text())
    require(root.name == manifest["release_id"], "release_identity_mismatch")
    original_manifest = (root / "original-config" / "manifest.env").read_bytes()
    original_env = (root / "original-config" / "app-a.env").read_bytes()
    require(manifest_image(original_manifest) == manifest["base_image"], "rollback_manifest_invalid")
    require(sha_bytes(original_manifest) == prepared["baseline"]["manifest_sha256"], "rollback_manifest_hash_mismatch")
    require(sha_bytes(original_env) == prepared["baseline"]["env_sha256"], "rollback_env_hash_mismatch")
    require(not (root / "ROLLED_BACK.json").exists(), "already_rolled_back")
    applied = prepared["applied"]
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # 只接受本次发布写过的完整或中间状态；有人在此之后改过配置就停下，不覆盖。
        manifest_now, env_now = sha_bytes(MANIFEST.read_bytes()), sha_bytes(ENV_FILE.read_bytes())
        require(manifest_now in (prepared["baseline"]["manifest_sha256"], applied["manifest_sha256"]), "manifest_drift")
        require(env_now in (prepared["baseline"]["env_sha256"], applied["env_sha256"]), "env_drift")
        running = inspect(CONTAINER)
        untouched = (manifest_now == prepared["baseline"]["manifest_sha256"]
                     and env_now == prepared["baseline"]["env_sha256"]
                     and running["Image"] == manifest["base_image_id"]
                     and not any(i.startswith(ENV_KEY + "=") for i in running["Config"].get("Env") or []))
        if untouched:
            # 配置没写、容器也还是旧版：无需重载。
            result = {"status": "PASS", "recorded_utc": now(), "image_id": running["Image"], "reload": False,
                      "database_restored": False}
            save(root / "ROLLED_BACK.json", result)
            return result
        atomic(ENV_FILE, original_env, prepared["env_mode"])
        atomic(MANIFEST, original_manifest, prepared["manifest_mode"])
        compose_once(root, manifest["base_image"], "ROLLBACK_RELOAD.json")
        after = inspect(CONTAINER)
        require(after["Image"] == manifest["base_image_id"], "old_image_not_loaded")
        env = after["Config"].get("Env") or []
        require(not any(item.startswith(ENV_KEY + "=") for item in env), "env_key_still_loaded")
        result = {"status": "PASS", "recorded_utc": now(), "image_id": after["Image"], "ready": ready(),
                  "database_restored": False}
        save(root / "ROLLED_BACK.json", result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "apply", "verify", "rollback"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--authorize-additional-reload", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "rollback":
            result = rollback(args.root, args.authorize_additional_reload)
        else:
            result = {"build": build, "apply": apply, "verify": verify}[args.action](args.root)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    except Exception as exc:
        save(args.root / (args.action.upper() + "_FAIL.json"),
             {"status": "FAIL", "recorded_utc": now(), "error_type": type(exc).__name__, "error": str(exc)})
        raise


if __name__ == "__main__":
    main()
