#!/usr/bin/env python3
"""离线结算 UI 夹具 JSON-RPC；仅用于断网候选容器的合成数据库。"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from typing import Any


QA_PATH = Path("/qa/settlement_release_check.py")
SETTLEMENT_PREFIX = "/api/settlements"
ALLOWED_METHODS = {"GET", "POST", "PUT"}


def _emit(value: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _load_helper() -> Any:
    spec = importlib.util.spec_from_file_location("settlement_ui_fixture_helper", QA_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("qa_helper_unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _request(client: Any, message: dict[str, Any]) -> dict[str, Any]:
    method = str(message.get("method") or "").upper()
    path = str(message.get("path") or "")
    if method not in ALLOWED_METHODS:
        return {"error_type": "method_not_allowed"}
    if not path.startswith(SETTLEMENT_PREFIX):
        return {"error_type": "path_not_allowed"}
    body = message.get("body")
    if body is not None and not isinstance(body, (dict, list)):
        return {"error_type": "body_invalid"}
    response = client.request(method, path, json=body)
    return {"status": int(response.status_code), "body": response.text}


def _query(db: Any, message: dict[str, Any]) -> dict[str, Any]:
    sql = str(message.get("sql") or "")
    if not sql.lstrip().upper().startswith("SELECT"):
        return {"error_type": "query_not_allowed"}
    with db.lock:
        cursor = db.conn.execute(sql)
        rows = cursor.fetchall()
    return {"rows": [list(row) for row in rows]}


def main() -> int:
    temporary = tempfile.TemporaryDirectory(prefix="settlement-ui-fixture-")
    scratch = Path(temporary.name)
    db = None
    client = None
    try:
        captured_out = io.StringIO()
        captured_err = io.StringIO()
        with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
            helper = _load_helper()
            db_path = scratch / "fixture.sqlite3"
            helper._configure_environment(db_path, scratch)
            helper._block_network()
            stack = helper._candidate_stack(db_path, include_b=True)
            db, client = stack[0], stack[1]
            owner, start = int(stack[3]), str(stack[5])

            with db.lock:
                db.conn.execute(
                    "UPDATE cookies SET remark = ? WHERE id = ?",
                    ("示例账号 A", helper.ACCOUNT_A),
                )
                db.conn.execute(
                    "UPDATE cookies SET remark = ? WHERE id = ?",
                    ("示例账号 B", helper.ACCOUNT_B),
                )
                db.conn.commit()

            rule_id = helper._create_rule(client)
            helper._configure_account(client, helper.ACCOUNT_A, start, rule_id)
            helper._configure_account(client, helper.ACCOUNT_B, start, rule_id)
            helper._add_order(
                db,
                "fixture-a-business",
                160000,
                account_id=helper.ACCOUNT_A,
                item_id="business-a",
                start=start,
            )
            helper._add_order(
                db,
                "fixture-a-unrelated",
                20000,
                account_id=helper.ACCOUNT_A,
                item_id="unrelated-a",
                start=start,
            )
            helper._add_order(
                db,
                "fixture-b-business",
                85000,
                account_id=helper.ACCOUNT_B,
                item_id="business-b",
                start=start,
            )
            helper._add_order(
                db,
                "fixture-b-unrelated",
                5000,
                account_id=helper.ACCOUNT_B,
                item_id="unrelated-b",
                start=start,
            )

        _emit({"ready": True, "owner": owner, "start": start})
        for raw_line in sys.stdin:
            try:
                message = json.loads(raw_line)
                if not isinstance(message, dict):
                    _emit({"error_type": "request_invalid"})
                    continue
                action = str(message.get("action") or "")
                if action == "close":
                    _emit({"closed": True})
                    return 0
                with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
                    if action == "request":
                        result = _request(client, message)
                    elif action == "query":
                        result = _query(db, message)
                    else:
                        result = {"error_type": "action_invalid"}
                _emit(result)
            except json.JSONDecodeError:
                _emit({"error_type": "json_invalid"})
            except Exception:
                _emit({"error_type": "request_failed"})
        return 0
    except Exception:
        _emit({"error_type": "startup_failed"})
        return 1
    finally:
        try:
            if client is not None:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    client.close()
        except Exception:
            pass
        try:
            if db is not None:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    db.close()
        except Exception:
            pass
        temporary.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
