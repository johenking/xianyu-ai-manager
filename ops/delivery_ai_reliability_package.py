#!/usr/bin/env python3
"""Assemble and offline-check a source overlay. This program cannot deploy it."""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "outputs/delivery-ai-reliability-20260916"
BASE = ROOT / "outputs/ai-reply-repair-20260915/production"
OVERLAY = (
    "XianyuAutoAsync.py", "ai_reply_engine.py", "invite_bridge.py", "invite_bridge_poller.py",
    "services/chat_reply_reliability.py", "services/ai_turn_budget.py",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def apply_exact_patch(patch: str, baselines: dict[str, bytes]) -> dict[str, bytes]:
    """Apply zero-fuzz unified hunks in memory; reject other files or contexts."""
    lines = patch.splitlines(keepends=True)
    index = 0
    result = {}
    while index < len(lines):
        assert lines[index].startswith("--- "), "unexpected patch header"
        old_name = lines[index][4:].strip()
        new_name = lines[index + 1][4:].strip()
        assert lines[index + 1].startswith("+++ b/")
        name = new_name[2:]
        assert name in {"ai_reply_engine.py", "services/ai_turn_budget.py"}
        assert name not in result, "duplicate patch file"
        assert old_name in {"/dev/null", "a/" + name}
        original = baselines.get(name, b"").decode().splitlines(keepends=True)
        output = []
        cursor = 0
        index += 2
        while index < len(lines) and not lines[index].startswith("--- "):
            match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[index])
            assert match, "invalid patch hunk"
            old_count = int(match.group(2) or 1)
            new_count = int(match.group(4) or 1)
            offset = int(match.group(1)) - 1 if old_count else int(match.group(1))
            assert cursor <= offset <= len(original)
            output.extend(original[cursor:offset])
            cursor = offset
            removed = added = 0
            index += 1
            while index < len(lines) and not lines[index].startswith(("@@ ", "--- ")):
                line = lines[index]
                assert line and line[0] in " +-", "unsupported patch line"
                if line[0] in " -":
                    assert cursor < len(original) and original[cursor] == line[1:], f"patch context mismatch: {name}:{cursor + 1}"
                    cursor += 1
                    removed += 1
                if line[0] in " +":
                    output.append(line[1:])
                    added += 1
                index += 1
            assert removed == old_count and added == new_count, "patch hunk count mismatch"
        output.extend(original[cursor:])
        result[name] = "".join(output).encode()
    assert set(result) == {"ai_reply_engine.py", "services/ai_turn_budget.py"}
    return result


def run() -> dict:
    baseline_manifest = json.loads((BASE.parent / "production-baseline.json").read_text())
    production_hashes = baseline_manifest["hashes"]
    baselines = {}
    for name in OVERLAY[:4]:
        baselines[name] = (BASE / name).read_bytes()
        assert digest(baselines[name]) == production_hashes[name], f"production baseline drift: {name}"
    listener_manifest = json.loads((UNIT / "candidate-main/listener-manifest.json").read_text())
    listener = (UNIT / "candidate-main/source/XianyuAutoAsync.py").read_bytes()
    assert digest(listener) == listener_manifest["source_hashes"]["XianyuAutoAsync.py"]
    engine_patch = (UNIT / "worker2/production-core.patch").read_bytes()
    engine_files = apply_exact_patch(engine_patch.decode(), baselines)
    assert engine_files["services/ai_turn_budget.py"] == (ROOT / "services/ai_turn_budget.py").read_bytes(), "engine patch is not the latest budget module"
    sources = {"XianyuAutoAsync.py": listener, **engine_files}
    bridge_receipt = json.loads((UNIT / "worker1/final-hashes.json").read_text())
    for name in ("invite_bridge.py", "invite_bridge_poller.py"):
        assert (UNIT / "worker1" / (name + ".before")).read_bytes() == baselines[name], "bridge maintenance started from a different baseline"
        sources[name] = (ROOT / name).read_bytes()
        assert digest(sources[name]) == bridge_receipt["final_source"][name], "bridge source is not the frozen reviewed version"
    sources["services/chat_reply_reliability.py"] = (ROOT / "services/chat_reply_reliability.py").read_bytes()
    assert digest(sources["services/chat_reply_reliability.py"]) == listener_manifest["source_hashes"]["services/chat_reply_reliability.py"]
    bridge_validation_root = Path((UNIT / "main/bridge-final-validation-path.txt").read_text().strip())
    assert bridge_validation_root.resolve().is_relative_to(Path("/Users/mac/Projects")), "unexpected bridge validation directory"
    for name in ("invite_bridge.py", "invite_bridge_poller.py"):
        assert (bridge_validation_root / name).read_bytes() == sources[name], "bridge offline check used different source bytes"
    bridge_test_name = "tests/test_delivery_reliability_20260916.py"
    bridge_test_bytes = (bridge_validation_root / bridge_test_name).read_bytes()
    assert bridge_test_bytes == (ROOT / bridge_test_name).read_bytes(), "bridge test changed since validation"
    assert digest(bridge_test_bytes) == bridge_receipt["test"][bridge_test_name]
    bridge_log = (UNIT / "main/test-bridge-final.log").read_text()
    bridge_count = re.search(r"(?m)^(\d+) passed in [\d.]+s$", bridge_log)
    assert bridge_count is not None and "FAILED" not in bridge_log and "ERROR" not in bridge_log, "bridge fault tests have not passed"
    assert set(sources) == set(OVERLAY)
    directory = UNIT / "candidate"
    if (directory / "manifest.json").exists():
        previous = (directory / "manifest.json").read_bytes()
        history = directory / "history" / digest(previous)[:16]
        history.mkdir(parents=True, exist_ok=True)
        (history / "manifest.json").write_bytes(previous)
        if (directory / "review-overlay.tar.gz").exists():
            (history / "review-overlay.tar.gz").write_bytes((directory / "review-overlay.tar.gz").read_bytes())
    source = directory / "source"
    for name, data in sources.items():
        compile(ast.parse(data), name, "exec")
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for name in ("services/__init__.py", "services/chat_send_scheduler.py"):
        data = (BASE / name).read_bytes()
        assert digest(data) == production_hashes[name]
        (source / name).write_bytes(data)
    tests = ["test_reply_reliability_20260916.py", "test_ai_turn_budget_20260916.py", "test_chat_send_scheduler.py"]
    (source / "tests").mkdir(exist_ok=True)
    for name in tests:
        (source / "tests" / name).write_bytes((ROOT / "tests" / name).read_bytes())
    evidence = directory / "checks"
    evidence.mkdir(exist_ok=True)
    results = {}
    for name in tests:
        command = [sys.executable, "-S", "-m", "unittest", "discover", "-s", "tests", "-p", name, "-v"]
        try:
            result = subprocess.run(command, cwd=source, capture_output=True, text=True, timeout=30)
            text = result.stdout + result.stderr
            exit_code = result.returncode
        except subprocess.TimeoutExpired:
            text, exit_code = "Offline test exceeded 30-second limit.\n", 124
        (evidence / (name + ".log")).write_text(text)
        count = re.search(r"Ran (\d+) tests?", text)
        results[name] = {"exit_code": exit_code, "tests": int(count.group(1)) if count else None, "log_sha256": digest(text.encode())}
    hashes = {name: digest(data) for name, data in sources.items()}
    assert all((source / name).read_bytes() == data for name, data in sources.items()), "candidate changed during checks"
    receipt = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "offline_checks_passed" if all(r["exit_code"] == 0 for r in results.values()) else "blocked_offline_check_failed",
        "python": sys.version,
        "overlay_hashes": hashes,
        "production_expected_hashes": {name: production_hashes[name] for name in OVERLAY[:4]},
        "source_patch_sha256": digest(engine_patch),
        "qa_hashes": {"tests/" + name: digest((source / "tests" / name).read_bytes()) for name in tests},
        "bridge_validation_receipt_sha256": digest((UNIT / "worker1/validation.txt").read_bytes()),
        "prime_bridge_fault_tests": {
            "tests": int(bridge_count.group(1)),
            "status": "passed_with_isolated_import_stubs",
            "test_sha256": digest(bridge_test_bytes),
            "log_sha256": digest(bridge_log.encode()),
            "source_hashes": {name: hashes[name] for name in ("invite_bridge.py", "invite_bridge_poller.py")},
        },
        "test_results": results,
        "deployed": False,
        "unverified": ["fresh_production_baseline", "full_application_container_startup", "real_provider", "natural_traffic_latency", "restart_recovery_of_AI_messages"],
        "excluded": ["frontend", "schema_migrations", "AI_model_or_prompt", "quota_eligibility_repair", "rollout_settings", "production_data", "wo-f_source"],
    }
    (directory / "manifest.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    # This archive is an audited overlay, not a self-contained Docker release.
    with tarfile.open(directory / "review-overlay.tar.gz", "w:gz") as archive:
        for name in OVERLAY:
            archive.add(source / name, arcname="source/" + name)
        archive.add(directory / "manifest.json", arcname="manifest.json")
    before_listener = (UNIT / "main/original/XianyuAutoAsync.py").read_text()
    after_listener = (ROOT / "XianyuAutoAsync.py").read_text()
    (UNIT / "main/maintenance-task.patch").write_text("".join(difflib.unified_diff(
        before_listener.splitlines(keepends=True), after_listener.splitlines(keepends=True),
        fromfile="before/XianyuAutoAsync.py", tofile="after/XianyuAutoAsync.py",
    )))
    originals = UNIT / "closeout/original"
    originals.mkdir(parents=True, exist_ok=True)
    for label, path in (
        ("handoff.md", ROOT / "docs/handoff.md"),
        ("PROGRESS.md", ROOT / "PROGRESS.md"),
        ("project-memory.md", Path("/Users/mac/.codex/memories/projects/咸鱼监控台--7fd8c108.md")),
    ):
        data = path.read_bytes()
        target = originals / (digest(data)[:16] + "-" + label)
        if not target.exists():
            target.write_bytes(data)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return receipt


if __name__ == "__main__":
    result = run()
    raise SystemExit(0 if result["status"] == "offline_checks_passed" else 1)
