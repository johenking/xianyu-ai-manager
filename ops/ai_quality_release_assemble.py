#!/usr/bin/env python3
"""Assemble an auditable AI-quality release candidate from the live source base.

This tool is intentionally release-review only.  It never edits maintenance
source files and never talks to production.  Inputs are the already captured
production files plus one frozen maintenance snapshot.  The output lives under
``outputs/ai-conversation-quality-20260914/release-review``.

The risky shared files are assembled conservatively:

* ``XianyuAutoAsync.py`` starts from the captured production file and replaces
  only the explicitly reviewed quality methods.  The production
  ``_reply_account_event`` method is asserted byte-identical to the frozen copy
  and is deliberately kept from production.
* ``support_handoff.py`` starts from production and replaces only the reviewed
  support/conversation methods plus the small routing-constant block.
* ``reply_server.py`` starts from the live production copy and receives only
  the two feedback-route install lines.
* ``ai_reply_engine.py`` and ``schema_migrations.py`` may use the frozen file
  only because their task-start ``original`` files are byte-identical to the
  captured production versions; this is asserted before copying.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import shutil
from typing import Iterable


ROOT = Path(__file__).resolve().parents[1]
QUALITY_ROOT = ROOT / "outputs/ai-conversation-quality-20260914"
REVIEW_ROOT = QUALITY_ROOT / "release-review"
PROD = QUALITY_ROOT / "production-source"
ORIGINAL = QUALITY_ROOT / "original"
PROD_EXTRA = REVIEW_ROOT / "production-base-extra"

XIANYU_METHODS = (
    "get_keyword_reply",
    "_mark_ai_reply_delivery",
    "_schedule_ai_shadow_reply",
    "get_faq_reply",
    "get_ai_reply",
    "_schedule_debounced_reply",
    "_process_chat_message_reply",
    "handle_message",
)

SUPPORT_METHODS = (
    "active",
    "create",
    "update_task",
    "context",
    "save_context",
    "route",
)

SUPPORT_FUNCTIONS = (
    "generic_product_question",
)

NEW_BACKEND_FILES = (
    "services/ai_conversation_state.py",
    "services/ai_conversation_reply.py",
    "services/ai_reply_feedback.py",
    "ai_reply_feedback_api.py",
)

FRONTEND_REVIEW_FILES = (
    "frontend/components/ReplyFeedback.tsx",
    "frontend/components/ReplyFeedbackReview.tsx",
    "frontend/components/Keywords.tsx",
    "frontend/components/FaqReview.tsx",
    "frontend/services/api/ai.ts",
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _class_method_span(text: str, class_name: str, method_name: str) -> tuple[int, int]:
    tree = ast.parse(text)
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != class_name:
            continue
        for child in node.body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == method_name:
                return child.lineno, child.end_lineno or child.lineno
    raise ValueError(f"missing {class_name}.{method_name}")


def _function_span(text: str, function_name: str) -> tuple[int, int]:
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function_name:
            return node.lineno, node.end_lineno or node.lineno
    raise ValueError(f"missing function {function_name}")


def _slice_lines(text: str, start: int, end: int) -> str:
    lines = text.splitlines(keepends=True)
    return "".join(lines[start - 1 : end])


def _replace_class_methods(base: str, source: str, class_name: str, names: Iterable[str]) -> str:
    replacements: list[tuple[int, int, str]] = []
    for name in names:
        base_start, base_end = _class_method_span(base, class_name, name)
        src_start, src_end = _class_method_span(source, class_name, name)
        replacements.append((base_start, base_end, _slice_lines(source, src_start, src_end)))
    lines = base.splitlines(keepends=True)
    for start, end, replacement in sorted(replacements, reverse=True):
        lines[start - 1 : end] = [replacement]
    return "".join(lines)


def _replace_functions(base: str, source: str, names: Iterable[str]) -> str:
    replacements: list[tuple[int, int, str]] = []
    for name in names:
        base_start, base_end = _function_span(base, name)
        src_start, src_end = _function_span(source, name)
        replacements.append((base_start, base_end, _slice_lines(source, src_start, src_end)))
    lines = base.splitlines(keepends=True)
    for start, end, replacement in sorted(replacements, reverse=True):
        lines[start - 1 : end] = [replacement]
    return "".join(lines)


def _method_hash(text: str, class_name: str, method_name: str) -> str:
    start, end = _class_method_span(text, class_name, method_name)
    return hashlib.sha256(_slice_lines(text, start, end).encode()).hexdigest()


def _insert_xianyu_imports(text: str) -> str:
    if "from services.ai_conversation_reply import ConversationReplyCoordinator" in text:
        return text
    anchor = "from utils.xianyu_message import (\n"
    start = text.index(anchor)
    end = text.index("\n)\n", start) + len("\n)\n")
    block = (
        "from services.ai_conversation_reply import ConversationReplyCoordinator\n"
        "from services.ai_conversation_state import (\n"
        "    AIConversationStateService,\n"
        "    quality_mode as conversation_quality_mode,\n"
        ")\n"
    )
    return text[:end] + block + text[end:]


def _replace_support_constants(base: str, source: str) -> str:
    start_anchor = "ORDER_QUERY = re.compile("
    end_anchor = "\n\ndef compact(text):"
    base_start = base.index(start_anchor)
    base_end = base.index(end_anchor, base_start)
    src_start = source.index(start_anchor)
    src_end = source.index(end_anchor, src_start)
    return base[:base_start] + source[src_start:src_end] + base[base_end:]


def _insert_feedback_routes(base: str) -> str:
    install_line = "install_reply_feedback_routes(ai_router, get_current_user, lambda: db_manager)"
    direct_install_line = "install_reply_feedback_routes(app, get_current_user, lambda: db_manager)"
    if direct_install_line in base:
        return base
    anchor = "include_domain_routers(app)"
    if base.count(anchor) != 1:
        raise ValueError("reply_server include_domain_routers anchor changed")
    # FastAPI copies APIRouter routes when include_router() runs.  The running
    # compatibility app can have the shared ai_router included before this
    # bottom-of-file install seam is reached, so mutating ai_router here is too
    # late: the router contains the feedback endpoints but app.routes does not.
    # Install directly on FastAPI ``app``.  The install helper only requires
    # the normal ``get``/``post`` decorator surface, which FastAPI provides.
    # This keeps the release delta scoped to feedback routes and avoids
    # re-including every existing ai_router route (which would duplicate them).
    block = (
        "from ai_reply_feedback_api import install as install_reply_feedback_routes\n"
        "install_reply_feedback_routes(app, get_current_user, lambda: db_manager)\n"
    )
    return base.replace(anchor, block + anchor, 1)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--freeze", default="frozen-20260914T100427Z")
    parser.add_argument("--candidate", default="candidate-20260914T100427Z")
    args = parser.parse_args()

    freeze = REVIEW_ROOT / args.freeze
    out = REVIEW_ROOT / args.candidate
    if out.exists():
        raise SystemExit(f"candidate already exists: {out}")
    backend = out / "backend"
    frontend = out / "frontend-review-files"

    # Engine/schema are safe whole-file task candidates only because task-start
    # originals equal the captured production files byte-for-byte.
    equality = {}
    for name in ("ai_reply_engine.py", "schema_migrations.py"):
        equality[name] = {
            "production": sha256(PROD / name),
            "original": sha256(ORIGINAL / name),
        }
        if equality[name]["production"] != equality[name]["original"]:
            raise SystemExit(f"{name}: original no longer equals captured production base")
        _copy(freeze / name, backend / name)

    # Xianyu: keep every production-only hotfix and replace only quality methods.
    prod_xianyu = (PROD / "XianyuAutoAsync.py").read_text()
    frozen_xianyu = (freeze / "XianyuAutoAsync.py").read_text()
    prod_account_event = _method_hash(prod_xianyu, "XianyuLive", "_reply_account_event")
    frozen_account_event = _method_hash(frozen_xianyu, "XianyuLive", "_reply_account_event")
    if prod_account_event != frozen_account_event:
        raise SystemExit("_reply_account_event drifted; refusing to replace the production hotfix")
    xianyu = _replace_class_methods(prod_xianyu, frozen_xianyu, "XianyuLive", XIANYU_METHODS)
    xianyu = _insert_xianyu_imports(xianyu)
    _write(backend / "XianyuAutoAsync.py", xianyu)

    # Support: use current quality routing/state methods but keep every other
    # production function.  The constants are part of the reviewed route fix.
    prod_support = (PROD / "support_handoff.py").read_text()
    frozen_support = (freeze / "support_handoff.py").read_text()
    support = _replace_support_constants(prod_support, frozen_support)
    support = _replace_functions(support, frozen_support, SUPPORT_FUNCTIONS)
    support = _replace_class_methods(support, frozen_support, "SupportService", SUPPORT_METHODS)
    _write(backend / "support_handoff.py", support)

    # New task modules did not exist in the running image.
    for rel in NEW_BACKEND_FILES:
        _copy(freeze / rel, backend / rel)

    # reply_server comes from a fresh live read and gets exactly two route lines.
    prod_reply_server = (PROD_EXTRA / "reply_server.py").read_text()
    reply_server = _insert_feedback_routes(prod_reply_server)
    _write(backend / "reply_server.py", reply_server)

    # Preserve the task frontend source inputs for review.  Static is assembled
    # by a separate release-review step after baseline reproduction succeeds.
    for rel in FRONTEND_REVIEW_FILES:
        _copy(freeze / rel, frontend / Path(rel).relative_to("frontend"))

    hashes = {}
    for path in sorted(p for p in out.rglob("*") if p.is_file()):
        hashes[str(path.relative_to(out))] = sha256(path)
    manifest = {
        "freeze": args.freeze,
        "candidate": args.candidate,
        "production_writes": False,
        "production_original_equality": equality,
        "xianyu_method_allowlist": list(XIANYU_METHODS),
        "production_reply_account_event_sha256": prod_account_event,
        "frozen_reply_account_event_sha256": frozen_account_event,
        "support_method_allowlist": list(SUPPORT_METHODS),
        "support_function_allowlist": list(SUPPORT_FUNCTIONS),
        "new_backend_files": list(NEW_BACKEND_FILES),
        "reply_server_change": "install ai_reply_feedback_api directly on FastAPI app before the existing domain-router include call",
        "frontend_review_files": list(FRONTEND_REVIEW_FILES),
        "files": hashes,
    }
    _write(out / "ASSEMBLY.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(out)
    for rel, digest in hashes.items():
        print(digest, rel)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
