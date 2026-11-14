#!/usr/bin/env python3
"""Run focused regressions with temporary state and direct network calls blocked."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


DEFAULT_TESTS = [
    "tests/test_chat_stability_sessions.py",
    "tests/test_session_probe_coordinator.py",
    "tests/test_chat_send_scheduler.py",
    "tests/test_chat_stability_dispatch.py",
    "tests/test_chat_stability_candidate.py",
    "tests/test_client_browser_routes.py",
    "tests/test_client_browser_login.py",
    "tests/test_browser_extension_import_context.py",
    "tests/test_cookie_manager_handoff.py",
    "tests/test_websocket_reliability.py",
    "tests/test_conversation_quality_dispatch.py",
    "tests/test_delivery_center_backend.py",
    "tests/test_delivery_api_v1.py",
]
SOURCES = [
    "reply_server.py", "cookie_manager.py", "XianyuAutoAsync.py", "db_manager.py",
    "services/chat_send_scheduler.py", "services/session_probe_coordinator.py",
    "ops/chat_stability_candidate.py", "ops/run_chat_stability_checks.py",
]
BOOTSTRAP = """
import socket,sys
def denied(*args, **kwargs):
    raise RuntimeError('network_disabled_for_chat_stability_tests')
socket.create_connection=denied
socket.socket.connect=denied
socket.socket.connect_ex=denied
import pytest
raise SystemExit(pytest.main(sys.argv[1:]))
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="*", default=DEFAULT_TESTS)
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    names = args.tests or DEFAULT_TESTS
    if any(not name.startswith("tests/") or ".." in Path(name).parts for name in names):
        raise SystemExit("tests must be repository test paths")
    evidence = project / "outputs/chat-stability-20260915" / datetime.now(timezone.utc).strftime("checks-%Y%m%dT%H%M%S%fZ")
    evidence.mkdir(parents=True, exist_ok=False)

    def hashes():
        return {name: hashlib.sha256((project/name).read_bytes()).hexdigest() for name in SOURCES + names}

    before = hashes()
    with tempfile.TemporaryDirectory(prefix="chat-stability-qa-") as temporary:
        env = dict(os.environ)
        env.update(
            DB_PATH=str(Path(temporary)/"bootstrap.db"),
            SYSTEM_SECRET_KEY_FILE=str(Path(temporary)/".system-key"),
            PYTHONPATH=str(project), PYTHONDONTWRITEBYTECODE="1", SQL_LOG_ENABLED="false",
        )
        result = subprocess.run(
            [str(project/".venv/bin/python"), "-c", BOOTSTRAP, "-q", "--tb=short", "--show-capture=no",
             "-p", "no:cacheprovider", f"--junitxml={evidence/'junit.xml'}", *[str(project/name) for name in names]],
            cwd=temporary, env=env, capture_output=True, text=True, timeout=180,
        )
    (evidence/"pytest.log").write_text(result.stdout + result.stderr)
    after = hashes()
    report = {
        "status": "PASS" if result.returncode == 0 and before == after else "FAIL",
        "exit_code": result.returncode, "sources_unchanged_during_test": before == after,
        "source_hashes_before": before, "source_hashes_after": after,
        "tests": names, "temporary_database": True, "direct_network_blocked": True,
        "production_mutated": False,
    }
    (evidence/"result.json").write_text(json.dumps(report, indent=2)+"\n")
    print(result.stdout[-8000:])
    print(json.dumps({"status": report["status"], "evidence": str(evidence.relative_to(project))}))
    return result.returncode or (0 if before == after else 1)


if __name__ == "__main__":
    raise SystemExit(main())
