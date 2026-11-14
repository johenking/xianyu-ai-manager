#!/usr/bin/env python3
"""Run settlement regressions using disposable data and no external network.

Only test source paths are accepted. The production app lifespan is never
started by this runner. Source hashes and the complete test log are retained
under outputs/settlement-center-20260915 for a reproducible local handoff.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


PROJECT = Path(__file__).resolve().parents[1]
SOURCES = (
    "services/settlement.py",
    "settlement_api.py",
    "schema_migrations.py",
    "reply_server.py",
    "db_manager.py",
    "ops/verify_settlement_center.py",
)
BOOTSTRAP = """
import socket, sys
def blocked(*args, **kwargs):
    raise RuntimeError('External network is disabled for settlement verification')
socket.create_connection = blocked
socket.socket.connect = blocked
socket.socket.connect_ex = blocked
import pytest
raise SystemExit(pytest.main(sys.argv[1:]))
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="*", help="Repository paths, optionally followed by ::test_name")
    args = parser.parse_args()
    tests = args.tests or [str(path.relative_to(PROJECT)) for path in sorted((PROJECT / "tests").glob("test_settlement*.py"))]
    if not tests:
        parser.error("No settlement tests were found")
    for name in tests:
        path = Path(name.split("::", 1)[0])
        if not name.startswith("tests/") or ".." in path.parts or path.suffix != ".py" or not (PROJECT / path).is_file():
            parser.error("Only existing repository test files are accepted")

    stamp = datetime.now(timezone.utc).strftime("checks-%Y%m%dT%H%M%S%fZ")
    evidence = PROJECT / "outputs" / "settlement-center-20260915" / stamp
    evidence.mkdir(parents=True, exist_ok=False)
    inputs = sorted(set(SOURCES) | {name.split("::", 1)[0] for name in tests})

    def hashes() -> dict[str, str]:
        return {name: hashlib.sha256((PROJECT / name).read_bytes()).hexdigest() for name in inputs}

    before = hashes()
    timed_out = False
    with tempfile.TemporaryDirectory(prefix="settlement-verification-") as temporary:
        working = Path(temporary)
        env = dict(os.environ)
        env.update(
            DB_PATH=str(working / "bootstrap.sqlite3"),
            ACCOUNT_CREDENTIAL_KEY_FILE=str(working / ".account-key"),
            AI_PROVIDER_KEY_FILE=str(working / ".provider-key"),
            SYSTEM_SECRET_KEY_FILE=str(working / ".system-key"),
            PYTHONPATH=str(PROJECT),
            PYTHONDONTWRITEBYTECODE="1",
            SQL_LOG_ENABLED="false",
        )
        # Existing architecture tests inspect these three code files by name.
        # These references contain source code only; test-created data stays in
        # the temporary working directory and never resolves to the real DB.
        for name in ("Start.py", "reply_server.py", "XianyuAutoAsync.py"):
            (working / name).symlink_to(PROJECT / name)
        command = [
            str(PROJECT / ".venv/bin/python"), "-c", BOOTSTRAP,
            "-q", "--tb=short", "--show-capture=no", "-p", "no:cacheprovider",
            f"--junitxml={evidence / 'junit.xml'}",
            *[str(PROJECT / name) for name in tests],
        ]
        try:
            result = subprocess.run(command, cwd=working, env=env, capture_output=True, text=True, timeout=180)
            exit_code = result.returncode
            output = result.stdout + result.stderr
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = 124
            def as_text(value: str | bytes | None) -> str:
                return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or "")
            output = as_text(exc.stdout) + as_text(exc.stderr) + "\nVerification timed out.\n"

    (evidence / "pytest.log").write_text(output, encoding="utf-8")
    after = hashes()
    report = {
        "status": "PASS" if exit_code == 0 and before == after else "FAIL",
        "exit_code": exit_code,
        "timed_out": timed_out,
        "tests": tests,
        "source_hashes_before": before,
        "source_hashes_after": after,
        "sources_unchanged_during_test": before == after,
        "disposable_database_and_keys": True,
        "external_network_blocked": True,
        "production_mutated": False,
    }
    (evidence / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(output[-10000:])
    print(json.dumps({"status": report["status"], "evidence": str(evidence.relative_to(PROJECT))}, ensure_ascii=False))
    return exit_code or (0 if before == after else 1)


if __name__ == "__main__":
    raise SystemExit(main())
