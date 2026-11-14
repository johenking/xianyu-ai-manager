#!/usr/bin/env python3
"""回复修复候选的有界正式模型回放。

prepare 与 check 仅执行本地核对；只有 run 可以预留调用预算并建立一次 SSH。
SSH 结果未知时保留全部预留预算，recover 仅读取已有证据，不重新调用模型。
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.ai_quality_eval.live_provider import REMOTE_HELPER_SOURCE


UNIT = ROOT / "outputs" / "ai-reply-repair-20260915"
RELEASES = UNIT / "releases"
CANDIDATE_POINTER = UNIT / "candidate-current.json"
FORMAL_ROOT = UNIT / "formal-live"
BUDGET_PATH = UNIT / "live-provider-worker1" / "provider-call-budget.json"
BUDGET_LOCK_PATH = BUDGET_PATH.with_suffix(BUDGET_PATH.suffix + ".lock")

SSH_CONFIG_SOURCE = Path(
    "/Users/mac/Library/Mobile Documents/com~apple~CloudDocs/Documents/文稿 - 橙·轩Mac/"
    "ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config"
)
MOVED_AUTOMATION_ROOT = Path(
    "/Users/mac/Library/Mobile Documents/com~apple~CloudDocs/Documents/文稿 - 橙·轩Mac/"
    "ChatGPT/自动化"
)
SSH_HOST = "app-suite-candidate"
PRODUCTION_CONTAINER = "app-a-cloud-app-a-1"

MAX_PROVIDER_CALLS = 30
MAX_RESERVATION = 17
SSH_TIMEOUT_SECONDS = 430
# Leave bounded cleanup time inside the user's 420-second end-to-end host window.
HOST_RUN_SECONDS = 405
PROVIDER_TIMEOUT_SECONDS = 45

REQUEST_PREFIX = "@@QUOTA_PROVIDER_REQUEST@@"
RESPONSE_PREFIX = "@@QUOTA_PROVIDER_RESPONSE@@"
HOST_RESULT_PREFIX = "@@QUOTA_HOST_RESULT@@"
RECOVER_RESULT_PREFIX = "@@QUOTA_RECOVER_RESULT@@"

# The eight candidate business sources whose exact bytes define this repair.
CORE_SOURCE_PATHS = (
    "XianyuAutoAsync.py",
    "ai_reply_delivery_api.py",
    "reply_server.py",
    "schema_migrations.py",
    "ai_reply_engine.py",
    "services/ai_reply_policy.py",
    "services/ai_conversation_state.py",
    "services/ai_reply_delivery.py",
)

QA_SOURCE_PATHS = (
    "formal_quota_replay_candidate.py",
    "ops/replay_quality_live_provider.py",
    "ops/replay_conversation_quality.py",
    "tools/ai_quality_eval/__init__.py",
    "tools/ai_quality_eval/live_provider.py",
)

RELEASE_ID_RE = re.compile(r"ai-reply-repair-\d{8}T\d{6}Z")
RUN_ID_RE = re.compile(r"formal-\d{8}T\d{6}Z-[0-9a-f]{8}")


class DriverError(RuntimeError):
    pass


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return _sha_bytes(path.read_bytes())


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DriverError(f"invalid json file: {path.name}") from exc
    if not isinstance(value, dict):
        raise DriverError(f"json object required: {path.name}")
    return value


def _atomic_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + ".pending-" + secrets.token_hex(4))
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(pending, path)
        os.chmod(path, mode)
    finally:
        if fd >= 0:
            os.close(fd)
        if pending.exists():
            pending.unlink()


def _atomic_json(path: Path, value: dict[str, Any], mode: int = 0o600) -> None:
    _atomic_bytes(
        path,
        (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        mode,
    )


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _source_snapshot(*, require_build: bool) -> dict[str, Any]:
    pointer = _read_json(CANDIDATE_POINTER)
    release_id = str(pointer.get("release_id") or "")
    if not RELEASE_ID_RE.fullmatch(release_id):
        raise DriverError("candidate release id is invalid")

    local_release = Path(str(pointer.get("path") or "")).resolve()
    expected_local = (RELEASES / release_id).resolve()
    if local_release != expected_local or not _inside(local_release, RELEASES):
        raise DriverError("candidate local path does not match release id")
    remote_release = str(pointer.get("remote") or "")
    if remote_release != f"/home/ubuntu/{release_id}":
        raise DriverError("candidate remote path does not match release id")

    manifest_path = local_release / "release.json"
    manifest = _read_json(manifest_path)
    if manifest.get("release_id") != release_id:
        raise DriverError("release manifest identity mismatch")
    image = str(manifest.get("image") or "")
    if image != f"xianyu-ai-manager:{release_id}":
        raise DriverError("candidate image tag does not match release id")

    task_files = manifest.get("task_files")
    qa_files = manifest.get("qa_files")
    if not isinstance(task_files, dict) or not isinstance(qa_files, dict):
        raise DriverError("release hash manifests are missing")

    core_hashes: dict[str, str] = {}
    for relative in CORE_SOURCE_PATHS:
        expected = str(task_files.get(relative) or "")
        source = local_release / "candidate" / relative
        if not expected or not source.is_file():
            raise DriverError(f"candidate core source missing: {relative}")
        actual = _sha_file(source)
        if actual != expected:
            raise DriverError(f"candidate core source drift: {relative}")
        core_hashes[relative] = actual

    qa_hashes: dict[str, str] = {}
    for relative in QA_SOURCE_PATHS:
        expected = str(qa_files.get(relative) or "")
        source = local_release / "qa" / relative
        if not expected or not source.is_file():
            raise DriverError(f"candidate qa source missing: {relative}")
        actual = _sha_file(source)
        if actual != expected:
            raise DriverError(f"candidate qa source drift: {relative}")
        qa_hashes[relative] = actual

    unit_helper = UNIT / "formal_quota_replay_candidate.py"
    if not unit_helper.is_file() or _sha_file(unit_helper) != qa_hashes["formal_quota_replay_candidate.py"]:
        raise DriverError("unit formal replay helper differs from frozen release helper")

    live_provider_path = ROOT / "tools" / "ai_quality_eval" / "live_provider.py"
    if _sha_file(live_provider_path) != qa_hashes["tools/ai_quality_eval/live_provider.py"]:
        raise DriverError("reviewed live provider helper differs from frozen release helper")

    build_path = local_release / "BUILD.json"
    build: dict[str, Any] | None = None
    build_ready = False
    build_sha256 = ""
    if build_path.is_file():
        build = _read_json(build_path)
        build_sha256 = _sha_file(build_path)
        build_ready = bool(
            build.get("status") == "PASS"
            and str(build.get("image") or "") == image
            and str(build.get("image_id") or "").startswith("sha256:")
        )
        inventory = build.get("candidate_inventory")
        if build_ready and isinstance(inventory, dict):
            for relative, expected in core_hashes.items():
                if str(inventory.get(relative) or "") != expected:
                    raise DriverError(f"BUILD candidate inventory core drift: {relative}")
        elif build_ready:
            raise DriverError("BUILD candidate inventory is missing")
    if require_build and not build_ready:
        raise DriverError("candidate BUILD is not PASS")

    return {
        "release_id": release_id,
        "local_release": str(local_release),
        "remote_release": remote_release,
        "image": image,
        "manifest_sha256": _sha_file(manifest_path),
        "build_ready": build_ready,
        "build_sha256": build_sha256,
        "build_image_id": str((build or {}).get("image_id") or ""),
        "core_hashes": core_hashes,
        "qa_hashes": qa_hashes,
        "provider_helper_source_sha256": _sha_bytes(REMOTE_HELPER_SOURCE.encode("utf-8")),
    }


def _budget_view(path: Path = BUDGET_PATH) -> dict[str, Any]:
    value = _read_json(path)
    maximum = int(value.get("max_calls") or 0)
    calls = int(value.get("calls") or 0)
    if maximum != MAX_PROVIDER_CALLS or calls < 0 or calls > maximum:
        raise DriverError("provider budget ledger is invalid")
    reservation = value.get("reservation")
    if reservation is not None and not isinstance(reservation, dict):
        raise DriverError("provider budget reservation is invalid")
    committed = calls
    if reservation:
        committed = int(reservation.get("base_calls") or 0)
        reserved = int(reservation.get("reserved_calls") or 0)
        if not (0 <= committed <= maximum and 1 <= reserved <= maximum - committed):
            raise DriverError("provider budget reservation bounds are invalid")
        if calls != maximum or int(value.get("remaining") or 0) != 0:
            raise DriverError("active reservation must exhaust visible legacy budget")
    else:
        expected_remaining = maximum - calls
        if int(value.get("remaining") or expected_remaining) != expected_remaining:
            raise DriverError("provider budget remaining count is inconsistent")
    return {
        **value,
        "committed_calls": committed,
        "available_calls": 0 if reservation else maximum - calls,
    }


@contextmanager
def _budget_lock(path: Path = BUDGET_LOCK_PATH) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def _reserve_budget(run_id: str, release_id: str, *, budget_path: Path = BUDGET_PATH) -> dict[str, Any]:
    if not RUN_ID_RE.fullmatch(run_id):
        raise DriverError("run id is invalid")
    lock_path = budget_path.with_suffix(budget_path.suffix + ".lock")
    with _budget_lock(lock_path):
        current = _budget_view(budget_path)
        if current.get("reservation"):
            raise DriverError("provider budget already has an active reservation; recover it instead")
        base_calls = int(current["calls"])
        available = min(MAX_RESERVATION, MAX_PROVIDER_CALLS - base_calls)
        if available <= 0:
            raise DriverError("provider call budget exhausted")
        reservation = {
            "run_id": run_id,
            "release_id": release_id,
            "base_calls": base_calls,
            "reserved_calls": available,
            "state": "reserved",
            "reserved_at": _iso_now(),
        }
        updated = {
            **{k: v for k, v in current.items() if k not in {"committed_calls", "available_calls"}},
            # Exhaust the old visible counters as well; legacy callers then fail closed.
            "calls": MAX_PROVIDER_CALLS,
            "remaining": 0,
            "reservation": reservation,
        }
        _atomic_json(budget_path, updated)
        return reservation


def _mark_budget_unknown(
    run_id: str,
    *,
    error_type: str,
    budget_path: Path = BUDGET_PATH,
) -> None:
    lock_path = budget_path.with_suffix(budget_path.suffix + ".lock")
    with _budget_lock(lock_path):
        current = _budget_view(budget_path)
        reservation = current.get("reservation") or {}
        if reservation.get("run_id") != run_id:
            raise DriverError("budget reservation does not belong to this run")
        reservation = {
            **reservation,
            "state": "unknown",
            "unknown_at": _iso_now(),
            "error_type": str(error_type or "UnknownRemoteOutcome")[:80],
        }
        updated = {
            **{k: v for k, v in current.items() if k not in {"committed_calls", "available_calls"}},
            "reservation": reservation,
            "calls": MAX_PROVIDER_CALLS,
            "remaining": 0,
        }
        _atomic_json(budget_path, updated)


def _cancel_unstarted_reservation(
    run_id: str,
    *,
    budget_path: Path = BUDGET_PATH,
) -> None:
    """Release a reservation only when the caller proves SSH was never invoked."""

    lock_path = budget_path.with_suffix(budget_path.suffix + ".lock")
    with _budget_lock(lock_path):
        current = _budget_view(budget_path)
        reservation = current.get("reservation") or {}
        if reservation.get("run_id") != run_id or reservation.get("state") != "reserved":
            raise DriverError("unstarted reservation is not safely releasable")
        base_calls = int(reservation.get("base_calls") or 0)
        updated = {
            **{
                k: v
                for k, v in current.items()
                if k not in {"committed_calls", "available_calls", "reservation"}
            },
            "calls": base_calls,
            "remaining": MAX_PROVIDER_CALLS - base_calls,
        }
        _atomic_json(budget_path, updated)


def _finalize_budget(
    run_id: str,
    actual_calls: int,
    *,
    budget_path: Path = BUDGET_PATH,
) -> dict[str, int]:
    lock_path = budget_path.with_suffix(budget_path.suffix + ".lock")
    with _budget_lock(lock_path):
        current = _budget_view(budget_path)
        reservation = current.get("reservation") or {}
        if reservation.get("run_id") != run_id:
            raise DriverError("budget reservation does not belong to this run")
        base_calls = int(reservation.get("base_calls") or 0)
        reserved = int(reservation.get("reserved_calls") or 0)
        actual = int(actual_calls)
        if actual < 0 or actual > reserved:
            raise DriverError("remote call count exceeds reserved provider budget")
        total = base_calls + actual
        updated = {
            **{
                k: v
                for k, v in current.items()
                if k not in {"committed_calls", "available_calls", "reservation"}
            },
            "calls": total,
            "remaining": MAX_PROVIDER_CALLS - total,
            "last_formal_run": {
                "run_id": run_id,
                "actual_calls": actual,
                "finished_at": _iso_now(),
            },
        }
        _atomic_json(budget_path, updated)
        return {"calls": total, "remaining": MAX_PROVIDER_CALLS - total}


def _relocated_ssh_config(run_dir: Path) -> Path:
    text = SSH_CONFIG_SOURCE.read_text(encoding="utf-8")
    text = text.replace("/Users/mac/Documents/ChatGPT/自动化", str(MOVED_AUTOMATION_ROOT))
    rewritten: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("IdentityFile ", "UserKnownHostsFile ")):
            key, value = stripped.split(None, 1)
            line = f'  {key} "{value}"'
        rewritten.append(line)
    path = run_dir / "ssh-config"
    if path.exists():
        raise DriverError("run SSH config already exists")
    _atomic_bytes(path, ("\n".join(rewritten) + "\n").encode("utf-8"), 0o600)
    return path


def _safe_run_dir(value: Path) -> Path:
    path = value.resolve()
    if not _inside(path, FORMAL_ROOT) or not path.is_dir() or not RUN_ID_RE.fullmatch(path.name):
        raise DriverError("run directory is outside formal evidence root")
    return path


def _prepare() -> tuple[Path, dict[str, Any]]:
    source = _source_snapshot(require_build=False)
    budget = _budget_view()
    if budget.get("reservation"):
        raise DriverError("provider budget is already reserved; recover the existing run first")
    run_id = f"formal-{_utc_stamp()}-{secrets.token_hex(4)}"
    run_dir = FORMAL_ROOT / source["release_id"] / run_id
    run_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
    prepared = {
        "schema_version": 1,
        "run_id": run_id,
        "prepared_at": _iso_now(),
        "release_id": source["release_id"],
        "local_release": source["local_release"],
        "remote_release": source["remote_release"],
        "image": source["image"],
        "manifest_sha256": source["manifest_sha256"],
        "build_ready_at_prepare": source["build_ready"],
        "build_sha256_at_prepare": source["build_sha256"],
        "core_hashes": source["core_hashes"],
        "qa_hashes": source["qa_hashes"],
        "provider_helper_source_sha256": source["provider_helper_source_sha256"],
        "budget_committed_calls": int(budget["calls"]),
        "budget_available_calls": int(budget["available_calls"]),
        "provider_calls_reserved": 0,
        "network_performed": False,
        "model_calls_performed": False,
    }
    _atomic_json(run_dir / "PREPARED.json", prepared)
    return run_dir, prepared


def _validate_prepared(run_dir: Path, source: dict[str, Any]) -> dict[str, Any]:
    prepared = _read_json(run_dir / "PREPARED.json")
    if prepared.get("run_id") != run_dir.name:
        raise DriverError("prepared run identity mismatch")
    if prepared.get("release_id") != source["release_id"]:
        raise DriverError("candidate-current changed after prepare")
    for key in ("manifest_sha256", "provider_helper_source_sha256"):
        if prepared.get(key) != source[key]:
            raise DriverError(f"prepared source guard changed: {key}")
    if prepared.get("core_hashes") != source["core_hashes"]:
        raise DriverError("prepared core hashes changed")
    if prepared.get("qa_hashes") != source["qa_hashes"]:
        raise DriverError("prepared qa hashes changed")
    return prepared


def _check(run_dir: Path | None = None) -> dict[str, Any]:
    source = _source_snapshot(require_build=False)
    budget = _budget_view()
    if run_dir is not None:
        _validate_prepared(_safe_run_dir(run_dir), source)
    reservation = budget.get("reservation") or {}
    return {
        "ready": bool(source["build_ready"] and not reservation and budget["available_calls"] > 0),
        "build_ready": bool(source["build_ready"]),
        "release_id": source["release_id"],
        "budget_committed_calls": int(budget["committed_calls"]),
        "budget_available_calls": int(budget["available_calls"]),
        "reservation_state": str(reservation.get("state") or ""),
        "candidate_path": source["local_release"],
    }


# Executed on the cloud host by the one SSH session opened from `run`.
HOST_BROKER_SOURCE = r'''
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

REQUEST_PREFIX = "@@QUOTA_PROVIDER_REQUEST@@"
RESPONSE_PREFIX = "@@QUOTA_PROVIDER_RESPONSE@@"
RESULT_PREFIX = "@@QUOTA_HOST_RESULT@@"
PROD_CONTAINER = "app-a-cloud-app-a-1"

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def atomic_json(path, value):
    path = Path(path)
    pending = path.with_name(path.name + ".pending")
    if pending.exists():
        pending.unlink()
    with pending.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(pending, 0o600)
    os.replace(pending, path)

def error_type_from_helper(result, returncode):
    if returncode != 0:
        return "ProviderHelperExit"
    lines = (result or "").strip().splitlines()
    if not lines:
        return "ProviderHelperEmpty"
    try:
        payload = json.loads(lines[-1])
    except Exception:
        return "ProviderHelperInvalidJSON"
    if payload.get("ok") is True:
        return ""
    return str(payload.get("error_type") or "ProviderError")[:80]

def stderr_summary(path):
    path = Path(path)
    if not path.exists():
        return {"lines": 0, "sha256": hashlib.sha256(b"").hexdigest()}
    raw = path.read_bytes()
    summary = {"lines": len(raw.splitlines()), "sha256": hashlib.sha256(raw).hexdigest()}
    lines = raw.decode('utf-8', errors='replace').splitlines()
    types = [re.match(r'^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception))(?::|$)', line) for line in lines]
    summary['exception_types'] = [match.group(1) for match in types if match][-4:]
    summary['frames'] = [{'file': Path(match.group(1)).name, 'line': int(match.group(2))}
                        for line in lines if (match := re.search(r'File "([^"]+)", line (\d+)', line))][-8:]
    path.unlink()
    return summary

def package_files(root):
    values = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file() and not path.name.endswith(".stderr.raw"):
            rel = path.relative_to(root).as_posix()
            values[rel] = base64.b64encode(path.read_bytes()).decode("ascii")
    return values

cfg = json.load(sys.stdin)
run_id = str(cfg["run_id"])
release_id = str(cfg["release_id"])
if not re.fullmatch(r"formal-\d{8}T\d{6}Z-[0-9a-f]{8}", run_id):
    raise SystemExit("invalid run id")
if not re.fullmatch(r"ai-reply-repair-\d{8}T\d{6}Z", release_id):
    raise SystemExit("invalid release id")
release = Path(str(cfg["remote_release"]))
if str(release) != "/home/ubuntu/" + release_id:
    raise SystemExit("invalid release path")
evidence = release / "formal-live-evidence" / run_id
evidence.mkdir(parents=True, mode=0o700, exist_ok=False)

host_result = {
    "status": "error",
    "run_id": run_id,
    "actual_calls": 0,
    "candidate_exit": None,
    "timed_out": False,
    "formal_result_present": False,
    "formal_passed": False,
}
candidate = None
actual_calls = 0
timer = None
stderr_raw = evidence / "candidate.stderr.raw"
stderr_handle = None
candidate_name = "ai-reply-formal-" + run_id.removeprefix("formal-").lower()
phase = "source_validation"

try:
    if sha(release / 'release.json') != cfg['manifest_sha256'] or sha(release / 'BUILD.json') != cfg['build_sha256']:
        raise RuntimeError('release_evidence_changed')
    qa_hashes = dict(cfg["qa_hashes"])
    for relative, expected in qa_hashes.items():
        path = release / "qa" / relative
        if not path.is_file() or sha(path) != str(expected):
            raise RuntimeError("qa source hash mismatch: " + relative)
    helper_source = str(cfg["helper_source"])
    if hashlib.sha256(helper_source.encode()).hexdigest() != str(cfg["helper_source_sha256"]):
        raise RuntimeError("provider helper source hash mismatch")

    phase = "image_inspect"
    inspected = subprocess.run(
        ["docker", "image", "inspect", str(cfg["image"])], capture_output=True, text=True, timeout=20,
    )
    if inspected.returncode != 0:
        raise RuntimeError("candidate image unavailable")
    image_info = json.loads(inspected.stdout)[0]
    if str(image_info.get("Id") or "") != str(cfg["build_image_id"]):
        raise RuntimeError("candidate image identity differs from BUILD")

    atomic_json(evidence / "source-hashes.json", {
        "core": cfg["core_hashes"],
        "qa": qa_hashes,
        "provider_helper_source_sha256": cfg["helper_source_sha256"],
        "release_manifest_sha256": cfg["manifest_sha256"],
        "build_sha256": cfg["build_sha256"],
    })

    max_calls = int(cfg["max_calls"])
    if not 1 <= max_calls <= 17:
        raise RuntimeError("invalid reserved provider call count")
    max_seconds = int(cfg.get("host_run_seconds") or 420)
    provider_timeout = int(cfg.get("provider_timeout_seconds") or 45)
    if max_seconds > 420 or provider_timeout > 45:
        raise RuntimeError("timeout bounds exceed contract")

    phase = "candidate_start"
    command = [
        "docker", "run", "--rm", "-i", "--name", candidate_name,
        "--network", "none", "--cpus", ".75", "--memory", "768m", "--pids-limit", "128",
        "--mount", "type=bind,source=" + str(release / "qa") + ",target=/qa,readonly",
        "--mount", "type=bind,source=" + str(evidence) + ",target=/evidence",
        "-e", "PYTHONPATH=/qa:/app", "-e", "LOGURU_LEVEL=ERROR",
        "-e", "DB_PATH=/tmp/ai-reply-formal.sqlite3", "-e", "SQL_LOG_ENABLED=false",
        "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python3", str(cfg["build_image_id"]),
        "-u", "/qa/formal_quota_replay_candidate.py", "--output", "/evidence/formal-report.json",
        "--max-calls", str(max_calls),
    ]
    stdout_path = evidence / "candidate.stdout.log"
    stdout_handle = stdout_path.open("x", encoding="utf-8")
    os.chmod(stdout_path, 0o600)
    stderr_handle = stderr_raw.open("xb")
    os.chmod(stderr_raw, 0o600)
    candidate = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=stderr_handle,
        text=True,
        bufsize=1,
    )

    timed_out = threading.Event()
    def expire_candidate():
        timed_out.set()
        subprocess.run(["docker", "rm", "-f", candidate_name], capture_output=True, timeout=15)
    timer = threading.Timer(max_seconds, expire_candidate)
    timer.daemon = True
    timer.start()

    formal_marker = None
    deadline = time.monotonic() + max_seconds
    assert candidate.stdout is not None and candidate.stdin is not None
    phase = "candidate_replay"
    for line in candidate.stdout:
        stdout_handle.write(line)
        stdout_handle.flush()
        if line.startswith("@@QUOTA_FORMAL_RESULT@@"):
            try:
                formal_marker = json.loads(line[len("@@QUOTA_FORMAL_RESULT@@"):])
            except Exception:
                formal_marker = None
            continue
        if not line.startswith(REQUEST_PREFIX):
            continue
        try:
            request = json.loads(line[len(REQUEST_PREFIX):])
            request_id = str(request["id"])
            messages = request["messages"]
            max_tokens = int(request["max_tokens"])
            temperature = float(request["temperature"])
            if not isinstance(messages, list) or not request_id:
                raise ValueError("bad provider request")
        except Exception:
            response = {"id": "", "ok": False, "error": "InvalidCandidateProviderRequest"}
            candidate.stdin.write(RESPONSE_PREFIX + json.dumps(response, ensure_ascii=False) + "\n")
            candidate.stdin.flush()
            continue

        if actual_calls >= max_calls:
            response = {"id": request_id, "ok": False, "error": "ReservedProviderBudgetExceeded"}
            candidate.stdin.write(RESPONSE_PREFIX + json.dumps(response, ensure_ascii=False) + "\n")
            candidate.stdin.flush()
            continue

        actual_calls += 1
        receipt_path = evidence / ("provider-call-%03d.json" % actual_calls)
        receipt = {
            "sequence": actual_calls,
            "request_id": request_id,
            "state": "started",
            "started_at": time.time(),
            "max_tokens": max_tokens,
            "model_field_present": bool(request.get("model")),
        }
        # The durable started receipt is written before docker exec. If the broker dies
        # after this point the slot remains conservatively consumed.
        atomic_json(receipt_path, receipt)
        provider_payload = json.dumps({
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }, ensure_ascii=False)
        started = time.perf_counter()
        response = {"id": request_id, "ok": False, "error": "ProviderError"}
        error_type = ""
        try:
            remaining = max(1.0, deadline - time.monotonic())
            helper_timeout = min(float(provider_timeout), remaining)
            helper = subprocess.run(
                ["docker", "exec", "-i", PROD_CONTAINER, "python3", "-c", helper_source],
                input=provider_payload,
                text=True,
                capture_output=True,
                timeout=helper_timeout,
            )
            lines = (helper.stdout or "").strip().splitlines()
            payload = json.loads(lines[-1]) if lines else {}
            error_type = error_type_from_helper(helper.stdout, helper.returncode)
            if not error_type and payload.get("ok") is True:
                response = {
                    "id": request_id,
                    "ok": True,
                    "content": str(payload.get("content") or ""),
                    "remote_elapsed_ms": float(payload.get("elapsed_ms") or 0.0),
                    "vision_model_configured": bool(payload.get("vision_model_configured")),
                }
            else:
                response = {"id": request_id, "ok": False, "error": error_type or "ProviderError"}
        except subprocess.TimeoutExpired:
            error_type = "ProviderTimeout"
            response = {"id": request_id, "ok": False, "error": error_type}
        except Exception as exc:
            error_type = type(exc).__name__
            response = {"id": request_id, "ok": False, "error": error_type[:80]}
        receipt.update({
            "state": "succeeded" if response.get("ok") is True else "failed",
            "finished_at": time.time(),
            "wall_elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            "error_type": "" if response.get("ok") is True else str(response.get("error") or "ProviderError")[:80],
        })
        atomic_json(receipt_path, receipt)
        candidate.stdin.write(RESPONSE_PREFIX + json.dumps(response, ensure_ascii=False) + "\n")
        candidate.stdin.flush()

    try:
        candidate_exit = candidate.wait(timeout=10)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", candidate_name], capture_output=True, timeout=15)
        candidate_exit = candidate.wait(timeout=10)
    if timer:
        timer.cancel()
    stdout_handle.close()
    if stderr_handle:
        stderr_handle.close()
        stderr_handle = None
    atomic_json(evidence / "candidate-stderr-summary.json", stderr_summary(stderr_raw))

    formal_path = evidence / "formal-report.json"
    formal_report = json.loads(formal_path.read_text(encoding="utf-8")) if formal_path.is_file() else None
    host_result.update({
        "status": "complete",
        "actual_calls": actual_calls,
        "candidate_exit": int(candidate_exit),
        "timed_out": bool(timed_out.is_set()),
        "formal_result_present": bool(formal_report),
        "formal_passed": bool((formal_report or {}).get("formal_quota_passed")),
        "formal_marker": formal_marker,
    })
except Exception as exc:
    host_result.update({
        "status": "error",
        "actual_calls": actual_calls,
        "error_type": type(exc).__name__,
        "failure_phase": phase,
    })
finally:
    if timer:
        timer.cancel()
    if candidate is not None and candidate.poll() is None:
        subprocess.run(["docker", "rm", "-f", candidate_name], capture_output=True, timeout=15)
        try:
            candidate.wait(timeout=10)
        except Exception:
            pass
    if stderr_handle:
        stderr_handle.close()
    if stderr_raw.exists():
        try:
            atomic_json(evidence / "candidate-stderr-summary.json", stderr_summary(stderr_raw))
        except Exception:
            pass
    atomic_json(evidence / "HOST_RESULT.json", host_result)
    if (host_result.get('status') == 'complete' and host_result.get('candidate_exit') == 0
            and host_result.get('formal_passed') is True and not host_result.get('timed_out')):
        # 绑定原始报告，发布脚本还会逐项读取源哈希与机器检查，不只相信该入口。
        atomic_json(release / 'FORMAL_PASS.json', {
            'run_id': run_id, 'image_id': cfg['build_image_id'],
            'report_sha256': sha(evidence / 'formal-report.json'),
        })
    result = {"host_result": host_result, "files": package_files(evidence)}
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False), flush=True)
'''


RECOVER_SOURCE = r'''
import base64
import json
from pathlib import Path
import re
import sys

PREFIX = "@@QUOTA_RECOVER_RESULT@@"
cfg = json.load(sys.stdin)
release_id = str(cfg["release_id"])
run_id = str(cfg["run_id"])
if not re.fullmatch(r"ai-reply-repair-\d{8}T\d{6}Z", release_id):
    raise SystemExit("invalid release id")
if not re.fullmatch(r"formal-\d{8}T\d{6}Z-[0-9a-f]{8}", run_id):
    raise SystemExit("invalid run id")
release = Path(str(cfg["remote_release"]))
if str(release) != "/home/ubuntu/" + release_id:
    raise SystemExit("invalid release path")
evidence = release / "formal-live-evidence" / run_id
if not evidence.is_dir():
    print(PREFIX + json.dumps({"status": "missing", "receipt_count": 0, "files": {}}), flush=True)
    raise SystemExit(0)
receipts = sorted(evidence.glob("provider-call-*.json"))
host_path = evidence / "HOST_RESULT.json"
host = None
if host_path.is_file():
    try:
        host = json.loads(host_path.read_text(encoding="utf-8"))
    except Exception:
        host = None
files = {}
for path in sorted(evidence.rglob("*")):
    if path.is_file() and not path.name.endswith(".stderr.raw"):
        files[path.relative_to(evidence).as_posix()] = base64.b64encode(path.read_bytes()).decode("ascii")
status = "complete" if isinstance(host, dict) and host.get("status") in {"complete", "error"} else "incomplete"
print(PREFIX + json.dumps({
    "status": status,
    "receipt_count": len(receipts),
    "host_result": host,
    "files": files,
}, ensure_ascii=False), flush=True)
'''


def _parse_prefixed_json(stdout: str, prefix: str) -> dict[str, Any] | None:
    for line in reversed((stdout or "").splitlines()):
        if not line.startswith(prefix):
            continue
        try:
            value = json.loads(line[len(prefix):])
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None
    return None


def _save_packaged_files(run_dir: Path, package: dict[str, Any], *, recovered: bool = False) -> Path:
    files = package.get("files")
    if not isinstance(files, dict):
        raise DriverError("remote evidence package has no files")
    base = run_dir / "evidence"
    if recovered and base.exists():
        base = run_dir / ("evidence-recovered-" + _utc_stamp() + "-" + secrets.token_hex(2))
    base.mkdir(mode=0o700, exist_ok=False)
    for relative, encoded in files.items():
        relative_path = Path(str(relative))
        if relative_path.is_absolute() or ".." in relative_path.parts:
            raise DriverError("remote evidence contains unsafe path")
        try:
            data = base64.b64decode(str(encoded), validate=True)
        except Exception as exc:
            raise DriverError("remote evidence contains invalid base64") from exc
        target = base / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise DriverError("remote evidence would overwrite an existing file")
        _atomic_bytes(target, data, 0o600)
    return base


def _ssh_command(ssh_config: Path, source: str) -> list[str]:
    return [
        "ssh",
        "-F",
        str(ssh_config),
        SSH_HOST,
        "sudo -n python3 -u -c " + shlex.quote(source),
    ]


def _run(run_dir: Path) -> int:
    run_dir = _safe_run_dir(run_dir)
    source = _source_snapshot(require_build=True)
    _validate_prepared(run_dir, source)
    if (run_dir / "RUN_REQUEST.json").exists():
        raise DriverError("this prepared run already has a run attempt; use recover if needed")

    ssh_config = _relocated_ssh_config(run_dir)
    reservation = _reserve_budget(run_dir.name, source["release_id"])
    max_calls = int(reservation["reserved_calls"])
    remote_evidence = f"{source['remote_release']}/formal-live-evidence/{run_dir.name}"
    request = {
        "schema_version": 1,
        "run_id": run_dir.name,
        "release_id": source["release_id"],
        "remote_release": source["remote_release"],
        "remote_evidence": remote_evidence,
        "image": source["image"],
        "build_image_id": source["build_image_id"],
        "build_sha256": source["build_sha256"],
        "manifest_sha256": source["manifest_sha256"],
        "core_hashes": source["core_hashes"],
        "qa_hashes": source["qa_hashes"],
        "helper_source": REMOTE_HELPER_SOURCE,
        "helper_source_sha256": source["provider_helper_source_sha256"],
        "max_calls": max_calls,
        "host_run_seconds": HOST_RUN_SECONDS,
        "provider_timeout_seconds": PROVIDER_TIMEOUT_SECONDS,
    }
    # The local request record intentionally stores only hashes and bounded metadata.
    try:
        _atomic_json(run_dir / "RUN_REQUEST.json", {
            k: v
            for k, v in request.items()
            if k not in {"helper_source", "build_image_id"}
        })
    except Exception:
        _cancel_unstarted_reservation(run_dir.name)
        raise

    try:
        process = subprocess.run(
            _ssh_command(ssh_config, HOST_BROKER_SOURCE),
            input=json.dumps(request, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=SSH_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _mark_budget_unknown(run_dir.name, error_type="SSHTimeout")
        _atomic_json(run_dir / "SSH_UNKNOWN.json", {
            "state": "unknown",
            "error_type": "SSHTimeout",
            "at": _iso_now(),
        })
        print(f"FORMAL_LIVE_RUN status=UNKNOWN reserved={max_calls} path={run_dir}")
        return 3
    except Exception as exc:
        _mark_budget_unknown(run_dir.name, error_type=type(exc).__name__)
        _atomic_json(run_dir / "SSH_UNKNOWN.json", {
            "state": "unknown",
            "error_type": type(exc).__name__,
            "at": _iso_now(),
        })
        print(f"FORMAL_LIVE_RUN status=UNKNOWN reserved={max_calls} path={run_dir}")
        return 3

    package = _parse_prefixed_json(process.stdout, HOST_RESULT_PREFIX)
    if package is None:
        _mark_budget_unknown(run_dir.name, error_type="SSHResultMissing")
        _atomic_json(run_dir / "SSH_UNKNOWN.json", {
            "state": "unknown",
            "error_type": "SSHResultMissing",
            "ssh_exit": int(process.returncode),
            "at": _iso_now(),
        })
        print(f"FORMAL_LIVE_RUN status=UNKNOWN reserved={max_calls} path={run_dir}")
        return 3

    host_result = package.get("host_result")
    if not isinstance(host_result, dict):
        _mark_budget_unknown(run_dir.name, error_type="HostResultInvalid")
        print(f"FORMAL_LIVE_RUN status=UNKNOWN reserved={max_calls} path={run_dir}")
        return 3
    actual_calls = int(host_result.get("actual_calls") or 0)
    evidence_dir = _save_packaged_files(run_dir, package)
    budget = _finalize_budget(run_dir.name, actual_calls)
    record = {
        "status": str(host_result.get("status") or "error"),
        "candidate_exit": host_result.get("candidate_exit"),
        "actual_calls": actual_calls,
        "provider_calls_total": budget["calls"],
        "provider_calls_remaining": budget["remaining"],
        "formal_result_present": bool(host_result.get("formal_result_present")),
        "formal_passed": bool(host_result.get("formal_passed")),
        "timed_out": bool(host_result.get("timed_out")),
        "evidence_path": str(evidence_dir),
        "finished_at": _iso_now(),
    }
    _atomic_json(run_dir / "RUN_RESULT.json", record)
    status = "PASS" if record["status"] == "complete" and record["formal_passed"] else "REVIEW"
    print(
        f"FORMAL_LIVE_RUN status={status} actual_calls={actual_calls} "
        f"total_calls={budget['calls']} path={evidence_dir}"
    )
    return 0 if status == "PASS" else 1


def _recover(run_dir: Path) -> int:
    run_dir = _safe_run_dir(run_dir)
    source = _source_snapshot(require_build=False)
    prepared = _validate_prepared(run_dir, source)
    budget = _budget_view()
    reservation = budget.get("reservation") or {}
    if reservation.get("run_id") != run_dir.name:
        raise DriverError("this run has no active unknown provider reservation")
    if str(reservation.get("state") or "") not in {"unknown", "reserved"}:
        raise DriverError("provider reservation is not recoverable")
    ssh_config = run_dir / "ssh-config"
    if not ssh_config.is_file():
        ssh_config = _relocated_ssh_config(run_dir)
    request = {
        "run_id": run_dir.name,
        "release_id": prepared["release_id"],
        "remote_release": prepared["remote_release"],
    }
    try:
        process = subprocess.run(
            _ssh_command(ssh_config, RECOVER_SOURCE),
            input=json.dumps(request),
            text=True,
            capture_output=True,
            timeout=90,
            check=False,
        )
    except Exception as exc:
        print(f"FORMAL_LIVE_RECOVER status=UNKNOWN error_type={type(exc).__name__} path={run_dir}")
        return 3
    package = _parse_prefixed_json(process.stdout, RECOVER_RESULT_PREFIX)
    if package is None:
        print(f"FORMAL_LIVE_RECOVER status=UNKNOWN error_type=ResultMissing path={run_dir}")
        return 3
    status = str(package.get("status") or "")
    recovered_dir = _save_packaged_files(run_dir, package, recovered=True) if package.get("files") else None
    if status != "complete":
        _atomic_json(run_dir / ("RECOVER_" + _utc_stamp() + "-" + secrets.token_hex(2) + ".json"), {
            "status": status or "unknown",
            "receipt_count": int(package.get("receipt_count") or 0),
            "reservation_kept": True,
            "at": _iso_now(),
            "evidence_path": str(recovered_dir) if recovered_dir else None,
        })
        print(
            f"FORMAL_LIVE_RECOVER status={status.upper() or 'UNKNOWN'} "
            f"receipts={int(package.get('receipt_count') or 0)} path={run_dir}"
        )
        return 3
    host_result = package.get("host_result") or {}
    actual_calls = int(host_result.get("actual_calls") or package.get("receipt_count") or 0)
    finalized = _finalize_budget(run_dir.name, actual_calls)
    record = {
        "status": "complete",
        "actual_calls": actual_calls,
        "provider_calls_total": finalized["calls"],
        "provider_calls_remaining": finalized["remaining"],
        "formal_passed": bool(host_result.get("formal_passed")),
        "evidence_path": str(recovered_dir) if recovered_dir else None,
        "recovered_at": _iso_now(),
    }
    _atomic_json(
        run_dir / ("RECOVERED_" + _utc_stamp() + "-" + secrets.token_hex(2) + ".json"),
        record,
    )
    print(
        f"FORMAL_LIVE_RECOVER status=COMPLETE actual_calls={actual_calls} "
        f"total_calls={finalized['calls']} path={recovered_dir or run_dir}"
    )
    return 0


def _print_check(result: dict[str, Any]) -> None:
    print(
        "FORMAL_LIVE_CHECK "
        f"ready={1 if result['ready'] else 0} "
        f"build={1 if result['build_ready'] else 0} "
        f"budget_calls={result['budget_committed_calls']} "
        f"budget_remaining={result['budget_available_calls']} "
        f"reservation={result['reservation_state'] or 'none'} "
        f"release={result['release_id']} path={result['candidate_path']}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare")
    check = sub.add_parser("check")
    check.add_argument("--run-dir", type=Path)
    run = sub.add_parser("run")
    run.add_argument("--run-dir", type=Path, required=True)
    recover = sub.add_parser("recover")
    recover.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            run_dir, prepared = _prepare()
            print(
                f"FORMAL_LIVE_PREPARED build={1 if prepared['build_ready_at_prepare'] else 0} "
                f"budget_remaining={prepared['budget_available_calls']} path={run_dir}"
            )
            return 0
        if args.command == "check":
            result = _check(args.run_dir)
            _print_check(result)
            return 0 if result["ready"] else 2
        if args.command == "run":
            return _run(args.run_dir)
        if args.command == "recover":
            return _recover(args.run_dir)
    except DriverError as exc:
        print(f"FORMAL_LIVE_{args.command.upper()} status=BLOCKED error={str(exc)}", file=sys.stderr)
        return 2
    raise AssertionError("unreachable")


if __name__ == "__main__":
    raise SystemExit(main())
