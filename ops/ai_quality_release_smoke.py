#!/usr/bin/env python3
"""Offline smoke checks for an assembled AI-quality candidate image.

Expected runtime:

* ``DB_PATH=:memory:``
* Docker ``--network none``
* ``BASE_SUPPORT_PATH`` points at the captured running-base support_handoff.py
  mounted read-only from a review directory (never a production data volume).

The script does not start the FastAPI lifespan or any Xianyu listener.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import time


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def load_module(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    require(os.environ.get("DB_PATH") == ":memory:", "DB_PATH must be :memory:")

    from db_manager import DBManager
    from schema_migrations import get_schema_version

    db = DBManager(":memory:")
    try:
        require(get_schema_version(db.conn) == "2026091403", "candidate migrations did not reach 2026091403")
        columns = [row[1] for row in db.conn.execute("PRAGMA table_info(support_context)")]
        require(len(columns) == 14, f"support_context must have 14 columns, got {len(columns)}")

        tables = {
            row[0]
            for row in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        expected_feedback = {
            "ai_conversation_facts",
            "ai_conversation_sessions",
            "ai_reply_feedback",
            "ai_reply_feedback_candidates",
            "ai_reply_feedback_evaluations",
            "ai_reply_feedback_versions",
        }
        require(expected_feedback <= tables, f"missing candidate tables: {sorted(expected_feedback - tables)}")

        # Validate the exact captured running-base 14-column writer against the
        # upgraded schema.  This is the valid image rollback compatibility
        # target; the historical 9-value writer is deliberately not accepted.
        base_support_path = os.environ.get("BASE_SUPPORT_PATH", "")
        require(base_support_path and Path(base_support_path).is_file(), "BASE_SUPPORT_PATH is required")
        base_support = load_module(base_support_path, "captured_base_support_handoff")
        owner = db.conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()
        require(owner is not None, "DBManager did not create an initial user")
        db.conn.execute(
            "INSERT INTO cookies(id,value,user_id) VALUES(?,?,?)",
            ("release-smoke-account", "test-only", int(owner[0])),
        )
        db.conn.commit()
        base_service = base_support.SupportService(db)
        key = ("release-smoke-account", "release-smoke-chat", "release-smoke-buyer", "release-smoke-item")
        base_service.save_context(
            key,
            selected="release-smoke-order",
            candidates=("release-smoke-order",),
            question="订单进度",
            attempts=1,
            active_intent="order_status",
            process_stage="",
            buyer_facts={"actual_balance": {"amount": 250}},
            last_evidence={"source": "release-smoke"},
            expires_at=time.time() + 60,
        )
        row = db.conn.execute(
            "SELECT selected_order,candidates,question,attempts,active_intent,buyer_facts,last_evidence "
            "FROM support_context WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=?",
            key,
        ).fetchone()
        require(row is not None, "captured base support writer could not read its upgraded row")
        require(row[0] == "release-smoke-order" and int(row[3]) == 1, "base support row did not round-trip")
        require(json.loads(row[5])["actual_balance"]["amount"] == 250, "base support buyer facts did not round-trip")
        require(json.loads(row[6])["source"] == "release-smoke", "base support evidence did not round-trip")

        integrity = db.conn.execute("PRAGMA integrity_check").fetchone()[0]
        require(integrity == "ok", f"SQLite integrity failed: {integrity}")
        require(db.conn.execute("PRAGMA foreign_key_check").fetchall() == [], "foreign key violations after smoke writes")
    finally:
        db.close()

    # create_app imports reply_server and registers routes, but does not enter
    # the lifespan here, so no runtime/listeners are started.
    from app_factory import create_app

    app = create_app()
    paths = {getattr(route, "path", "") for route in app.routes}
    required_paths = {
        "/ai-reply-feedback",
        "/ai-reply-feedback/recent-replies",
        "/ai-reply-feedback/items/{feedback_id}",
        "/ai-reply-feedback/candidates",
        "/ai-reply-feedback/candidates/{candidate_id}",
        "/ai-reply-feedback/candidates/{candidate_id}/faq-draft",
        "/ai-reply-feedback/candidates/{candidate_id}/evaluations",
        "/ai-reply-feedback/candidates/{candidate_id}/review",
        "/ai-reply-feedback/candidates/{candidate_id}/publish",
        "/ai-reply-feedback/versions",
        "/ai-reply-feedback/versions/{version_id}/rollback",
    }
    require(required_paths <= paths, f"feedback routes missing: {sorted(required_paths - paths)}")

    print(
        json.dumps(
            {
                "status": "PASS",
                "schema": "2026091403",
                "support_context_columns": 14,
                "captured_base_support_read_write": True,
                "feedback_routes_registered": len(required_paths),
                "network_required": False,
                "lifespan_started": False,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
