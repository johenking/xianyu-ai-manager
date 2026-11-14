#!/usr/bin/env python3
"""Build a local, backend-only reliability overlay from verified production bytes.

No network, provider, deployment, business database or runtime configuration is
accessed. Old unpublished quota/eligibility and frontend changes are excluded.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "outputs/delivery-ai-reliability-20260916"
BASE = ROOT / "outputs/ai-reply-repair-20260915/production"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def methods(text: str) -> dict[str, ast.AST]:
    cls = next(n for n in ast.parse(text).body if isinstance(n, ast.ClassDef) and n.name == "XianyuLive")
    return {n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def start(node: ast.AST) -> int:
    return min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])]) - 1


def segment(text: str, node: ast.AST) -> str:
    return "".join(text.splitlines(keepends=True)[start(node):node.end_lineno])


def patch_reply(production: str) -> str:
    node = methods(production)["_process_chat_message_reply"]
    lines = production.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []
    for current in ast.walk(node):
        if isinstance(current, ast.Await) and isinstance(current.value, ast.Call):
            call = current.value
            func = call.func
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "self" and func.attr in {"send_msg", "send_image_msg"}:
                old = lines[current.lineno - 1]
                needle = f"await self.{func.attr}("
                assert old.count(needle) == 1
                edits.append((current.lineno - 1, current.lineno, old.replace(needle, f"await self._send_reply_with_recovery(self.{func.attr},", 1)))
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "self" and func.attr == "get_ai_reply":
                old = lines[current.lineno - 1]
                assert old.count("await self.get_ai_reply(") == 1
                edits.append((current.lineno - 1, current.lineno, old.replace("await self.get_ai_reply(", "await self._get_ai_reply_with_availability(generation_failures,", 1)))
        if isinstance(current, ast.Assign):
            targets = {t.id for t in current.targets if isinstance(t, ast.Name)}
            indent = " " * current.col_offset
            if targets == {"not_sent_reason"} and isinstance(current.value, ast.IfExp):
                assert isinstance(current.value.body, ast.Call)
                assert isinstance(current.value.body.func, ast.Attribute) and current.value.body.func.attr == "_chat_not_sent_reason"
                edits.append((current.lineno - 1, current.end_lineno, indent + "not_sent_reason = self._chat_not_sent_reason(e)\n"))
            if targets == {"send_ack"} and isinstance(current.value, ast.Constant) and current.value.value is None:
                edits.append((current.end_lineno, current.end_lineno, indent + "positive_delivery_confirmed = False\n" + indent + "reply_segment_submitted = False\n" + indent + "generation_failures = []\n"))
            if targets == {"default_reply_result"} and isinstance(current.value, ast.Await):
                guard = (
                    indent + "if generation_failures:\n"
                    + indent + "    has_fallback = isinstance(default_reply_result, dict) and (\n"
                    + indent + "        bool(default_reply_result.get('image_url'))\n"
                    + indent + "        or bool(str(default_reply_result.get('text') or '').strip())\n"
                    + indent + "    )\n"
                    + indent + "    if not has_fallback:\n"
                    + indent + "        raise generation_failures[-1]\n"
                )
                edits.append((current.end_lineno, current.end_lineno, guard))
            if targets == {"image_ack"} and isinstance(current.value, ast.Await):
                edits.append((current.end_lineno, current.end_lineno, indent + "reply_segment_submitted = True\n"))
            if targets in ({"send_outcome"}, {"image_outcome"}) and not isinstance(current.value, ast.Constant):
                name = next(iter(targets))
                edits.append((current.end_lineno, current.end_lineno, indent + f"positive_delivery_confirmed = positive_delivery_confirmed or {name} == 'succeeded'\n"))
    outer = node.body[-1]
    assert isinstance(outer, ast.Try)
    handler = outer.handlers[-1]
    assert handler.name == "e"
    first = handler.body[0]
    original_if = lines[first.lineno - 1]
    assert original_if.strip() == 'if reply_source == "AI" and reply:'
    indent = " " * first.col_offset
    guard = (
        indent + "# Only a proven pre-write failure can release this inbound event.\n"
        + indent + "not_sent_reason = self._chat_not_sent_reason(e)\n"
        + indent + "if not_sent_reason:\n"
        + indent + "    if reply_segment_submitted:\n"
        + indent + "        raise CustomerMessageOutcomeUnknown('partial_reply_already_submitted') from e\n"
        + indent + "    if reply_source == 'AI':\n"
        + indent + "        self.last_ai_result = f'not_sent:{not_sent_reason}'\n"
        + indent + "    raise\n"
    )
    edits.append((first.lineno - 1, first.lineno, guard + original_if.replace(' and reply:', ' and reply and not positive_delivery_confirmed:')))
    for begin, end, replacement in sorted(edits, reverse=True):
        lines[begin:end] = [replacement]
    changed = "".join(lines)
    function = methods(changed)["_process_chat_message_reply"]
    body = segment(changed, function)
    body = body.replace(
        "if self._chat_stability_policy() is not None:\n",
        "if quality_active or self._chat_stability_policy() is not None or not_sent_reason:\n",
    )
    for name in ("image_outcome", "send_outcome"):
        body = body.replace(
            f"if stability_policy is not None and {name} != 'succeeded':",
            f"if (quality_active or stability_policy is not None) and {name} != 'succeeded':",
        )
    return body


def patch_getter(production: str) -> str:
    node = methods(production)["get_ai_reply"]
    outer = node.body[-1]
    assert isinstance(outer, ast.Try)
    handler = outer.handlers[-1]
    assert handler.name == "e"
    first = handler.body[0]
    indent = " " * first.col_offset
    guard = (
        indent + "from services.ai_turn_budget import AITurnUnavailable\n"
        + indent + "if isinstance(e, AITurnUnavailable):\n"
        + indent + "    self.last_ai_result = f'generation_unavailable:{e.reason}'\n"
        + indent + "    raise\n"
    )
    lines = production.splitlines(keepends=True)
    body = lines[start(node):node.end_lineno]
    body[first.lineno - 1 - start(node):first.lineno - 1 - start(node)] = [guard]
    return "".join(body)


def build(output: Path) -> dict:
    production_bytes = (BASE / "XianyuAutoAsync.py").read_bytes()
    hashes = json.loads((BASE.parent / "production-baseline.json").read_text())["hashes"]
    assert sha(production_bytes) == hashes["XianyuAutoAsync.py"], "production snapshot changed"
    production = production_bytes.decode()
    original = (UNIT / "main/original/XianyuAutoAsync.py").read_text()
    maintenance = (ROOT / "XianyuAutoAsync.py").read_text()
    before, prior, current = methods(production), methods(original), methods(maintenance)
    replacements = {}
    for name in ("_auto_delivery", "_schedule_debounced_reply_legacy"):
        assert ast.dump(before[name], include_attributes=False) == ast.dump(prior[name], include_attributes=False), f"unpublished changes inside {name}; cannot transplant"
        replacements[name] = segment(maintenance, current[name])
    replacements["_process_chat_message_reply"] = patch_reply(production)
    replacements["get_ai_reply"] = patch_getter(production)
    lines = production.splitlines(keepends=True)
    for name in sorted(replacements, key=lambda value: start(before[value]), reverse=True):
        lines[start(before[name]):before[name].end_lineno] = [replacements[name]]
    candidate = "".join(lines)
    marker = "    async def _process_chat_message_reply("
    assert candidate.count(marker) == 1
    helpers = {"_send_reply_with_recovery", "_get_ai_reply_with_availability"}
    candidate = candidate.replace(marker, "\n".join(segment(maintenance, current[name]) for name in sorted(helpers)) + "\n" + marker, 1)
    compiled = ast.parse(candidate)
    compile(compiled, "XianyuAutoAsync.py", "exec")
    candidate_methods = methods(candidate)
    allowed = set(replacements) | helpers
    assert set(candidate_methods) - set(before) == helpers
    unchanged = []
    for name, old in before.items():
        if name not in allowed:
            assert ast.dump(old, include_attributes=False) == ast.dump(candidate_methods[name], include_attributes=False), f"out-of-scope method changed: {name}"
            unchanged.append(name)
    source = output / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "services").mkdir(exist_ok=True)
    (source / "XianyuAutoAsync.py").write_text(candidate)
    helper = (ROOT / "services/chat_reply_reliability.py").read_bytes()
    (source / "services/chat_reply_reliability.py").write_bytes(helper)
    patch = "".join(difflib.unified_diff(production.splitlines(keepends=True), candidate.splitlines(keepends=True), fromfile="a/XianyuAutoAsync.py", tofile="b/XianyuAutoAsync.py"))
    (output / "listener-production.patch").write_text(patch)
    result = {
        "status": "local_source_candidate_only",
        "production_input_sha256": sha(production_bytes),
        "source_hashes": {"XianyuAutoAsync.py": sha(candidate.encode()), "services/chat_reply_reliability.py": sha(helper)},
        "allowed_listener_methods": sorted(allowed),
        "unchanged_listener_methods": len(unchanged),
        "tests_passed": False,
        "deployed": False,
        "excluded": ["quota", "eligibility", "ai_reply_repair_rollout", "schema", "frontend", "account_settings"],
    }
    (output / "listener-manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=UNIT / "candidate-main")
    args = parser.parse_args()
    assert args.output.resolve().is_relative_to(UNIT.resolve()), "output must stay in this task directory"
    print(json.dumps(build(args.output), ensure_ascii=False, indent=2))
