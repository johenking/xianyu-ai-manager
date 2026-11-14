#!/usr/bin/env python3
"""Read the QR rollback wrapper and verify its actual entry, without running it."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import shlex
import subprocess
from typing import Any

REPO = Path(__file__).resolve().parents[1]
ACTIVATION = REPO / "outputs/qr-login-activation-20260915"
ROLLBACK = PurePosixPath(
    "/opt/app-suite-cloud/releases/cutover-20260827/_rollback/"
    "qr-login-activate-20260915T022641Z"
)
REMOTE_ROOT = "/home/ubuntu/qr-login-activate-20260915T022641Z"
ENTRY_NAMES = ("activate.py", "activate-reviewed.py")
SSH = [
    "ssh", "-F",
    "/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config",
    "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "app-suite-candidate",
]

# The remote probe reads only these three explicit files. It does not import a
# deployment module, execute the wrapper, access a database or invoke Docker.
REMOTE_PROBE = r'''
from pathlib import Path
import hashlib,json,os
directory=Path("/opt/app-suite-cloud/releases/cutover-20260827/_rollback/qr-login-activate-20260915T022641Z")
result={"files":{}}
for name in ("rollback.sh","activate.py","activate-reviewed.py"):
    path=directory/name
    if path.resolve(strict=True)!=path:
        raise RuntimeError("Rollback audit refuses a redirected file")
    if not path.is_file() or path.stat().st_size>65536:
        raise RuntimeError("Unexpected rollback audit file")
    content=path.read_bytes()
    result["files"][name]={"sha256":hashlib.sha256(content).hexdigest(),"bytes":len(content)}
    if name=="rollback.sh":
        result["wrapper"]=content.decode("utf-8")
        result["wrapper_executable"]=os.access(path,os.X_OK)
print(json.dumps(result))
'''


def entry_from_wrapper(wrapper: str) -> PurePosixPath:
    """Accept the known forwarding wrapper as data, never as shell code."""
    lines = [s.strip() for s in wrapper.splitlines()
             if s.strip() and not s.lstrip().startswith("#")]
    if len(lines) != 2 or lines[0] != "set -eu":
        raise ValueError("Unexpected rollback wrapper structure")
    args = shlex.split(lines[1])
    if (len(args) != 7 or args[:2] != ["exec", "python3"]
            or args[3:] != ["rollback", "--root", REMOTE_ROOT, "$@"]
            or not lines[1].endswith(' "$@"')):
        raise ValueError("Rollback must forward arguments without granting a reload")
    entry = PurePosixPath(args[2])
    if (not entry.is_absolute() or ".." in entry.parts
            or entry.parent != ROLLBACK or entry.name not in ENTRY_NAMES):
        raise ValueError("Rollback entry is outside the reviewed file list")
    return entry


def assess(probe: dict[str, Any], maintained: str, executed: str) -> dict[str, Any]:
    entry = entry_from_wrapper(probe["wrapper"])
    files = probe["files"]
    active_hash = files[entry.name]["sha256"]
    checks = {
        "wrapper_executable": probe["wrapper_executable"] is True,
        "actual_entry_matches_maintenance": active_hash == maintained,
        "executed_original_preserved": files["activate.py"]["sha256"] == executed,
        "no_implicit_additional_reload": True,  # Enforced by entry_from_wrapper.
    }
    return {
        "recorded_utc": datetime.now(timezone.utc).isoformat(),
        "status": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "actual_entry": str(entry),
        "actual_entry_sha256": active_hash,
        "maintained_sha256": maintained,
        "executed_original_sha256": files["activate.py"]["sha256"],
        "historical_file_differs_from_maintenance": files["activate.py"]["sha256"] != maintained,
        "remote_files_read": [str(ROLLBACK / name) for name in files],
        "rollback_executed": False,
        "application_reload_executed": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="New local JSON report; existing files are not overwritten")
    args = parser.parse_args()
    if args.output and (args.output.exists() or not args.output.parent.is_dir()):
        parser.error("The report must be new and its parent directory must exist")
    maintained = hashlib.sha256((REPO / "ops/qr_login_activate_once.py").read_bytes()).hexdigest()
    prepared = json.loads((ACTIVATION / "PREPARED.json").read_text())
    command = SSH + [shlex.join(["sudo", "-n", "python3", "-"])]
    result = subprocess.run(command, input=REMOTE_PROBE.encode(), capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f"Read-only SSH probe failed (exit {result.returncode}); rollback was not run")
    report = assess(json.loads(result.stdout), maintained, prepared["script_sha256"])
    if args.output:
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
