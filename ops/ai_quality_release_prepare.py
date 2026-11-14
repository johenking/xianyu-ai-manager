#!/usr/bin/env python3
"""Build a read-only hash manifest for the AI conversation-quality release.

This helper deliberately does not deploy, restart services, inspect secrets, or
touch the production database.  It records the exact maintenance-source files
that must be frozen before a release candidate is assembled from the captured
running production base.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


PRODUCTION_BASE_FILES = (
    "XianyuAutoAsync.py",
    "ai_reply_engine.py",
    "schema_migrations.py",
    "support_handoff.py",
)

BACKEND_RELEASE_FILES = (
    "XianyuAutoAsync.py",
    "ai_reply_engine.py",
    "schema_migrations.py",
    "support_handoff.py",
    "services/ai_conversation_state.py",
    "services/ai_conversation_reply.py",
    "services/ai_reply_feedback.py",
    "ai_reply_feedback_api.py",
    "reply_server.py",
)

FRONTEND_RELEASE_FILES = (
    "frontend/components/ReplyFeedback.tsx",
    "frontend/components/ReplyFeedbackReview.tsx",
    "frontend/components/Keywords.tsx",
    "frontend/components/FaqReview.tsx",
    "frontend/services/api/ai.ts",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_record(root: Path, relative: str) -> dict[str, object]:
    path = root / relative
    return {
        "path": relative,
        "exists": path.is_file(),
        "sha256": sha256(path) if path.is_file() else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument(
        "--captured-base",
        default="outputs/ai-conversation-quality-20260914/production-source",
    )
    args = parser.parse_args()

    root = Path(args.root).resolve()
    captured_base = (root / args.captured_base).resolve()
    payload = {
        "mode": "read_only_release_manifest",
        "production_writes": False,
        "requires_final_hash_freeze": True,
        "captured_production_base": [
            {
                "path": relative,
                "exists": (captured_base / relative).is_file(),
                "sha256": sha256(captured_base / relative)
                if (captured_base / relative).is_file()
                else None,
            }
            for relative in PRODUCTION_BASE_FILES
        ],
        "backend_release_files": [file_record(root, path) for path in BACKEND_RELEASE_FILES],
        "frontend_release_files": [file_record(root, path) for path in FRONTEND_RELEASE_FILES],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
