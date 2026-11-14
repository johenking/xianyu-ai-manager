#!/usr/bin/env python3
"""Offline settlement release acceptance for candidate and previous images.

The script intentionally imports application modules only after an isolated
database, working directory and key paths have been selected.  It never starts
the application lifespan or a listener, and its only stdout is one JSON
summary suitable for the production release driver.
"""

from __future__ import annotations

import contextlib
from datetime import date, timedelta
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from typing import Any, Iterable
import warnings


PREFIX = "/api/settlements"
SCHEMA_VERSION = "2026091501"
COMPAT_DB_DEFAULT = Path("/compat/settlement_release_check.sqlite3")
ACCOUNT_A = "release-check-a"
ACCOUNT_B = "release-check-b"
COMPAT_ORDER = "release-check-previous-roundtrip"
SETTLEMENT_TABLES = (
    "settlement_account_config_versions",
    "settlement_account_schedules",
    "settlement_bills",
    "settlement_receipts",
    "settlement_rule_templates",
    "settlement_rule_versions",
)
TIERS = [
    {"up_to_cents": 100000, "owner_bps": 4000, "partner_bps": 6000},
    {"up_to_cents": None, "owner_bps": 3000, "partner_bps": 7000},
]
EXPECTED_ROUTES = {
    ("GET", PREFIX + "/bootstrap"),
    ("POST", PREFIX + "/rules"),
    ("PUT", PREFIX + "/rules/{rule_template_id}"),
    ("PUT", PREFIX + "/accounts/{account_id}/schedule"),
    ("PUT", PREFIX + "/accounts/{account_id}/assignment"),
    ("POST", PREFIX + "/accounts/{account_id}/periods/preview"),
    ("POST", PREFIX + "/periods"),
    ("GET", PREFIX + "/periods"),
    ("GET", PREFIX + "/partners/summary"),
    ("GET", PREFIX + "/periods/{bill_id}"),
    ("PUT", PREFIX + "/periods/{bill_id}"),
    ("POST", PREFIX + "/periods/{bill_id}/confirm"),
    ("POST", PREFIX + "/periods/{bill_id}/void"),
    ("GET", PREFIX + "/periods/{bill_id}/source-diff"),
    ("POST", PREFIX + "/transfers"),
    ("POST", PREFIX + "/periods/{bill_id}/receipts"),
    ("POST", PREFIX + "/periods/{bill_id}/receipts/{receipt_id}/void"),
}


class CheckFailure(RuntimeError):
    def __init__(self, code: str):
        self.code = str(code)
        super().__init__(self.code)


def require(condition: Any, code: str) -> None:
    if not condition:
        raise CheckFailure(code)


def _compat_db() -> Path:
    override = str(os.environ.get("SETTLEMENT_COMPAT_DB", "")).strip()
    return Path(override) if override else COMPAT_DB_DEFAULT


def _app_root() -> Path:
    candidates: list[Path] = []
    configured = str(os.environ.get("SETTLEMENT_QA_APP_ROOT", "")).strip()
    if configured:
        candidates.append(Path(configured))
    # In the release container this file is bind-mounted under /qa, so its
    # parent is not the application tree and /app wins.  In a repository
    # self-check, prefer the repository containing this script over any
    # unrelated host /app directory.
    candidates.extend((Path(__file__).resolve().parents[1], Path("/app")))
    for candidate in candidates:
        if (candidate / "db_manager.py").is_file():
            return candidate.resolve()
    raise CheckFailure("application_root_missing")


def _configure_environment(db_path: Path, scratch: Path) -> None:
    keys = scratch / "keys"
    keys.mkdir(mode=0o700, exist_ok=False)
    os.environ.update(
        {
            "DB_PATH": str(db_path),
            "SQL_LOG_ENABLED": "false",
            "LOGURU_LEVEL": "ERROR",
            "PYTHONDONTWRITEBYTECODE": "1",
            "ACCOUNT_CREDENTIAL_KEY_FILE": str(keys / "account.key"),
            "AI_PROVIDER_KEY_FILE": str(keys / "ai.key"),
            "SYSTEM_SECRET_KEY_FILE": str(keys / "system.key"),
        }
    )
    root = str(_app_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    os.chdir(scratch)


def _block_network() -> None:
    class OfflineSocket(socket.socket):
        def connect(self, *_args: Any, **_kwargs: Any) -> None:
            raise OSError("release check network disabled")

        def connect_ex(self, *_args: Any, **_kwargs: Any) -> int:
            raise OSError("release check network disabled")

    def blocked_connection(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("release check network disabled")

    socket.socket = OfflineSocket  # type: ignore[assignment]
    socket.create_connection = blocked_connection  # type: ignore[assignment]


def _quoted(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _settlement_state(connection: sqlite3.Connection) -> tuple[str, dict[str, int]]:
    names = tuple(
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'settlement_%' ORDER BY name"
        ).fetchall()
    )
    require(names == SETTLEMENT_TABLES, "settlement_table_inventory")
    digest = hashlib.sha256()
    counts: dict[str, int] = {}
    for name in names:
        schema_row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        require(schema_row and schema_row[0], "settlement_table_schema")
        rows = connection.execute(f"SELECT * FROM {_quoted(name)}").fetchall()
        counts[name] = len(rows)
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(str(schema_row[0]).encode("utf-8") + b"\0")
        encoded_rows = sorted(
            json.dumps(row, ensure_ascii=False, default=str, separators=(",", ":"))
            for row in rows
        )
        for encoded in encoded_rows:
            digest.update(encoded.encode("utf-8") + b"\n")
    return digest.hexdigest(), counts


def _integrity(connection: sqlite3.Connection) -> tuple[str, int]:
    quick = str(connection.execute("PRAGMA quick_check").fetchone()[0])
    foreign_keys = len(connection.execute("PRAGMA foreign_key_check").fetchall())
    require(quick == "ok", "quick_check")
    require(foreign_keys == 0, "foreign_key_check")
    return quick, foreign_keys


def _fixture_users_and_accounts(db: Any, *, include_b: bool) -> tuple[int, int]:
    with db.lock:
        owner_row = db.conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()
        if owner_row:
            owner = int(owner_row[0])
        else:
            owner = int(
                db.conn.execute(
                    "INSERT INTO users(username,email,password_hash) VALUES(?,?,?)",
                    ("release-check-owner", "release-check-owner@example.test", "fixture-only"),
                ).lastrowid
            )
        other = int(
            db.conn.execute(
                "INSERT INTO users(username,email,password_hash) VALUES(?,?,?)",
                ("release-check-other", "release-check-other@example.test", "fixture-only"),
            ).lastrowid
        )
        accounts: Iterable[tuple[str, int]] = ((ACCOUNT_A, owner), (ACCOUNT_B, owner)) if include_b else ((ACCOUNT_A, owner),)
        for account_id, user_id in accounts:
            db.conn.execute(
                "INSERT INTO cookies(id,value,user_id,remark) VALUES(?,?,?,?)",
                (account_id, "synthetic-fixture-only", user_id, account_id),
            )
        db.conn.commit()
    return owner, other


def _add_order(
    db: Any,
    order_id: str,
    cents: int,
    *,
    account_id: str,
    item_id: str,
    start: str,
) -> None:
    with db.lock:
        db.conn.execute(
            "INSERT INTO orders(order_id,cookie_id,item_id,item_title,buyer_id,amount,paid_amount_fen,order_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                order_id,
                account_id,
                item_id,
                "synthetic-item",
                "synthetic-buyer",
                f"{cents / 100:.2f}",
                cents,
                "completed",
                start + " 12:00:00",
            ),
        )
        db.conn.commit()


def _request(
    client: Any,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    expected: tuple[int, ...] = (200,),
    code: str,
) -> dict[str, Any]:
    response = client.request(method, path, json=payload, headers=headers)
    require(response.status_code in expected, code)
    try:
        value = response.json()
    except Exception as exc:
        raise CheckFailure(code + "_json") from exc
    require(isinstance(value, dict), code + "_shape")
    return value


def _configure_account(
    client: Any,
    account_id: str,
    start: str,
    rule_id: int,
    *,
    fixed_item_ids: list[str] | None = None,
) -> None:
    scheduled = _request(
        client,
        "PUT",
        PREFIX + f"/accounts/{account_id}/schedule",
        payload={"anchor_date": start, "expected_revision": 0},
        code="schedule",
    )
    revision = int(scheduled["account"]["schedule"]["revision"])
    _request(
        client,
        "PUT",
        PREFIX + f"/accounts/{account_id}/assignment",
        payload={
            "partner": "release-check-partner",
            "rule_template_id": rule_id,
            "fixed_exclusions": {"item_ids": fixed_item_ids or [], "order_ids": []},
            "expected_revision": revision,
        },
        code="assignment",
    )


def _preview_create_confirm(
    client: Any,
    account_id: str,
    start: str,
    *,
    exclusion: dict[str, Any],
    polish_fee_cents: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    payload = {
        "period_start": start,
        "exclusion": exclusion,
        "polish_fee_cents": polish_fee_cents,
        "polish_fee_note": "synthetic-release-check",
    }
    preview = _request(
        client,
        "POST",
        PREFIX + f"/accounts/{account_id}/periods/preview",
        payload=payload,
        code="preview",
    )["preview"]
    source = preview["source"]
    draft = _request(
        client,
        "POST",
        PREFIX + "/periods",
        payload={
            **payload,
            "account_id": account_id,
            "source_revision": source["source_revision"],
            "source_fingerprint": source["source_fingerprint"],
        },
        code="draft",
    )["bill"]
    confirmed = _request(
        client,
        "POST",
        PREFIX + f"/periods/{draft['id']}/confirm",
        payload={
            "bill_revision": draft["revision"],
            "source_revision": draft["source"]["source_revision"],
            "source_fingerprint": draft["source"]["source_fingerprint"],
        },
        code="confirm",
    )["bill"]
    return preview, confirmed


def _candidate_stack(db_path: Path, *, include_b: bool) -> tuple[Any, Any, Any, int, int, str, Any, Any, Any]:
    from fastapi import APIRouter, FastAPI, Header
    from fastapi.testclient import TestClient
    from db_manager import DBManager
    from schema_migrations import MIGRATIONS, MigrationRunner, get_schema_version
    from services.settlement import migrate as settlement_migrate
    from settlement_api import install

    db = DBManager(str(db_path))
    owner, other = _fixture_users_and_accounts(db, include_b=include_b)

    def auth(x_release_owner: str = Header(default="owner")) -> dict[str, Any]:
        user_id = owner if x_release_owner == "owner" else other
        return {"user_id": user_id, "is_admin": x_release_owner == "owner"}

    app = FastAPI()
    router = APIRouter()
    install(router, auth, lambda: db)
    app.include_router(router)
    actual_routes = {
        (method, route.path)
        # This maintenance FastAPI build represents an included router in
        # app.routes with an internal wrapper.  The installed APIRouter is the
        # authoritative route inventory; TestClient calls below additionally
        # prove that the included application dispatches those routes.
        for route in router.routes
        if str(getattr(route, "path", "")).startswith(PREFIX)
        for method in (getattr(route, "methods", None) or set())
        if method in {"GET", "POST", "PUT"}
    }
    require(actual_routes == EXPECTED_ROUTES, "route_inventory")
    start = (date.today() - timedelta(days=7)).isoformat()
    return db, TestClient(app), app, owner, other, start, MIGRATIONS, MigrationRunner, (get_schema_version, settlement_migrate)


def _create_rule(client: Any) -> int:
    rule = _request(
        client,
        "POST",
        PREFIX + "/rules",
        payload={"name": "release-check-40-30", "tiers": TIERS},
        code="rule_create",
    )["rule_template"]
    return int(rule["id"])


def _seed_account_a(db: Any, client: Any, start: str, rule_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    _configure_account(client, ACCOUNT_A, start, rule_id, fixed_item_ids=["unrelated-a"])
    _add_order(db, "release-a-business", 160000, account_id=ACCOUNT_A, item_id="business-a", start=start)
    _add_order(db, "release-a-unrelated", 20000, account_id=ACCOUNT_A, item_id="unrelated-a", start=start)
    preview, bill = _preview_create_confirm(
        client,
        ACCOUNT_A,
        start,
        exclusion={"mode": "auto", "item_ids": [], "order_ids": ["release-a-unrelated"]},
        polish_fee_cents=10000,
    )
    expected = (180000, 20000, 10000, 150000, 55000, 95000)
    actual = (
        preview["gross_revenue_cents"],
        preview["exclusion_cents"],
        preview["polish_fee_cents"],
        preview["settlement_base_cents"],
        preview["owner_share_cents"],
        preview["partner_share_cents"],
    )
    require(actual == expected, "account_a_math")
    require(
        (
            bill["gross_revenue_cents"],
            bill["exclusion_cents"],
            bill["polish_fee_cents"],
            bill["settlement_base_cents"],
            bill["owner_share_cents"],
            bill["partner_share_cents"],
        )
        == expected,
        "account_a_frozen_math",
    )
    return preview, bill


def run_candidate(db_path: Path) -> dict[str, Any]:
    db, client, _app, _owner, _other, start, migrations, MigrationRunner, migration_tools = _candidate_stack(
        db_path, include_b=True
    )
    get_schema_version, settlement_migrate = migration_tools
    try:
        rule_id = _create_rule(client)
        _preview_a, bill_a = _seed_account_a(db, client, start, rule_id)

        _configure_account(client, ACCOUNT_B, start, rule_id)
        _add_order(db, "release-b-business", 85000, account_id=ACCOUNT_B, item_id="business-b", start=start)
        _add_order(db, "release-b-unrelated", 5000, account_id=ACCOUNT_B, item_id="unrelated-b", start=start)
        preview_b, bill_b = _preview_create_confirm(
            client,
            ACCOUNT_B,
            start,
            exclusion={"mode": "auto", "item_ids": ["unrelated-b"], "order_ids": []},
            polish_fee_cents=5000,
        )
        require(
            (
                preview_b["gross_revenue_cents"],
                preview_b["exclusion_cents"],
                preview_b["polish_fee_cents"],
                preview_b["settlement_base_cents"],
                preview_b["owner_share_cents"],
                preview_b["partner_share_cents"],
            )
            == (90000, 5000, 5000, 80000, 32000, 48000),
            "account_b_math",
        )
        require(bill_b["owner_share_cents"] == 32000, "account_b_bill_math")

        summary = _request(client, "GET", PREFIX + "/partners/summary", code="partner_summary")["items"]
        require(len(summary) == 1, "partner_summary_shape")
        require(summary[0]["confirmed_owner_share_cents"] == 87000, "partner_total")
        require(summary[0]["outstanding_cents"] == 87000, "partner_outstanding_before_receipt")

        other_headers = {"x-release-owner": "other"}
        response = client.get(PREFIX + f"/periods/{bill_a['id']}", headers=other_headers)
        require(response.status_code == 404, "owner_isolation_read")
        response = client.post(
            PREFIX + f"/periods/{bill_a['id']}/receipts",
            headers=other_headers,
            json={"idempotency_key": "release-check-cross-owner", "amount_cents": 1, "note": "synthetic"},
        )
        require(response.status_code == 404, "owner_isolation_write")

        transfer_payload = {
            "partner_key": summary[0]["partner_key"],
            "idempotency_key": "release-check-merged-transfer",
            "amount_cents": 40000,
            "note": "synthetic merged receipt",
            "allocations": [
                {
                    "bill_id": bill_a["id"],
                    "amount_cents": 30000,
                    "expected_outstanding_cents": 55000,
                },
                {
                    "bill_id": bill_b["id"],
                    "amount_cents": 10000,
                    "expected_outstanding_cents": 32000,
                },
            ],
        }
        transfer = _request(
            client,
            "POST",
            PREFIX + "/transfers",
            payload=transfer_payload,
            code="merged_transfer",
        )
        require(transfer["replayed"] is False, "merged_transfer_not_replay")
        transfer_receipts = transfer["transfer"]["receipts"]
        require(len(transfer_receipts) == 2, "merged_transfer_receipt_count")
        require(transfer_receipts[0]["payment"]["received_cents"] == 30000, "merged_transfer_a_received")
        require(transfer_receipts[0]["payment"]["outstanding_cents"] == 25000, "merged_transfer_a_outstanding")
        require(transfer_receipts[1]["payment"]["received_cents"] == 10000, "merged_transfer_b_received")
        require(transfer_receipts[1]["payment"]["outstanding_cents"] == 22000, "merged_transfer_b_outstanding")
        receipt_ids = [entry["receipt"]["id"] for entry in transfer_receipts]
        transfer_replay = _request(
            client,
            "POST",
            PREFIX + "/transfers",
            payload=transfer_payload,
            code="merged_transfer_replay",
        )
        require(transfer_replay["replayed"] is True, "merged_transfer_replay_flag")
        require(
            [entry["receipt"]["id"] for entry in transfer_replay["transfer"]["receipts"]] == receipt_ids,
            "merged_transfer_idempotency",
        )
        summary = _request(client, "GET", PREFIX + "/partners/summary", code="partner_summary_after_receipt")["items"]
        require(summary[0]["confirmed_owner_share_cents"] == 87000, "partner_total_after_receipt")
        require(summary[0]["received_cents"] == 40000, "partner_received")
        require(summary[0]["outstanding_cents"] == 47000, "partner_outstanding")

        with db.lock:
            db.conn.execute(
                "UPDATE orders SET order_status='refunded', updated_at=CURRENT_TIMESTAMP WHERE order_id='release-a-business'"
            )
            db.conn.commit()
        diff = _request(
            client,
            "GET",
            PREFIX + f"/periods/{bill_a['id']}/source-diff",
            code="source_diff",
        )["diff"]
        require(diff["available"] is True and diff["changed"] is True, "source_diff_changed")
        frozen = _request(client, "GET", PREFIX + f"/periods/{bill_a['id']}", code="frozen_bill")["bill"]
        require(
            (
                frozen["gross_revenue_cents"],
                frozen["exclusion_cents"],
                frozen["polish_fee_cents"],
                frozen["settlement_base_cents"],
                frozen["owner_share_cents"],
                frozen["partner_share_cents"],
            )
            == (180000, 20000, 10000, 150000, 55000, 95000),
            "source_freeze",
        )

        require(get_schema_version(db.conn) == SCHEMA_VERSION, "schema_version")
        require(sum(1 for migration in migrations if migration.version == SCHEMA_VERSION) == 1, "migration_inventory")
        before_digest, _counts = _settlement_state(db.conn)
        for _ in range(2):
            db.conn.execute("BEGIN IMMEDIATE")
            settlement_migrate(db.conn.cursor(), str(db_path))
            db.conn.commit()
        after_digest, _counts = _settlement_state(db.conn)
        require(after_digest == before_digest, "settlement_migration_idempotence")
        rerun = MigrationRunner(db.conn, str(db_path), backup_enabled=False).run()
        require(rerun == [], "migration_runner_idempotence")
        require(get_schema_version(db.conn) == SCHEMA_VERSION, "schema_version_after_rerun")
        quick, foreign_keys = _integrity(db.conn)
        return {
            "status": "PASS",
            "mode": "candidate",
            "routes": len(EXPECTED_ROUTES),
            "owner_receivable_cents": 87000,
            "received_cents": 40000,
            "outstanding_cents": 47000,
            "merged_transfer": True,
            "transfer_replayed": True,
            "source_frozen": True,
            "owner_isolation": True,
            "schema_version": SCHEMA_VERSION,
            "migration_idempotent": True,
            "quick_check": quick,
            "foreign_key_errors": foreign_keys,
        }
    finally:
        client.close()
        db.close()


def run_candidate_compat(db_path: Path) -> dict[str, Any]:
    require(db_path.parent.is_dir(), "compat_directory_missing")
    require(not any(db_path.parent.iterdir()), "compat_directory_not_empty")
    require(not db_path.exists(), "compat_db_exists")
    db, client, _app, _owner, _other, start, _migrations, _runner, _tools = _candidate_stack(
        db_path, include_b=False
    )
    try:
        rule_id = _create_rule(client)
        _preview, bill = _seed_account_a(db, client, start, rule_id)
        require(bill["status"] == "confirmed" and bill["owner_share_cents"] == 55000, "compat_fixture_bill")
        require(
            db.conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == SCHEMA_VERSION,
            "compat_schema_version",
        )
        _digest, counts = _settlement_state(db.conn)
        require(counts["settlement_bills"] == 1, "compat_bill_count")
        quick, foreign_keys = _integrity(db.conn)
        db.conn.commit()
    finally:
        client.close()
        db.close()
    remaining = {entry.name for entry in db_path.parent.iterdir()}
    require(remaining == {db_path.name}, "compat_artifacts")
    return {
        "status": "PASS",
        "mode": "candidate-compat",
        "schema_version": SCHEMA_VERSION,
        "settlement_tables": len(SETTLEMENT_TABLES),
        "fixture_bills": 1,
        "fixture_owner_share_cents": 55000,
        "quick_check": quick,
        "foreign_key_errors": foreign_keys,
    }


def run_previous_compat(db_path: Path) -> dict[str, Any]:
    require(db_path.is_file(), "compat_db_missing")
    require({entry.name for entry in db_path.parent.iterdir()} == {db_path.name}, "compat_input_artifacts")
    before = sqlite3.connect(str(db_path))
    try:
        before.execute("PRAGMA foreign_keys=ON")
        require(before.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == SCHEMA_VERSION, "previous_schema")
        before_digest, before_counts = _settlement_state(before)
        require(before_counts["settlement_bills"] == 1, "previous_fixture_count")
        fixture = before.execute(
            "SELECT status,gross_revenue_cents,exclusion_cents,polish_fee_cents,settlement_base_cents,owner_share_cents "
            "FROM settlement_bills"
        ).fetchone()
        require(fixture == ("confirmed", 180000, 20000, 10000, 150000, 55000), "previous_fixture_values")
    finally:
        before.close()

    from db_manager import DBManager

    db = DBManager(str(db_path))
    try:
        inserted = db.insert_or_update_order(
            COMPAT_ORDER,
            item_id="previous-compatible-item",
            buyer_id="synthetic-buyer",
            amount="12.34",
            order_status="processing",
            cookie_id=ACCOUNT_A,
            created_at="2099-01-01 00:00:00",
        )
        require(inserted is True, "previous_order_insert")
        first = db.get_order_by_id(COMPAT_ORDER)
        require(first and first["amount"] == "12.34" and first["status"] == "processing", "previous_order_read")
        updated = db.insert_or_update_order(
            COMPAT_ORDER,
            amount="56.78",
            order_status="completed",
            cookie_id=ACCOUNT_A,
        )
        require(updated is True, "previous_order_update")
        second = db.get_order_by_id(COMPAT_ORDER)
        require(second and second["amount"] == "56.78" and second["status"] == "completed", "previous_order_reread")
        require(getattr(db, "schema_version", "") == SCHEMA_VERSION, "previous_dbmanager_schema")
        quick, foreign_keys = _integrity(db.conn)
    finally:
        db.close()

    after = sqlite3.connect(str(db_path))
    try:
        after.execute("PRAGMA foreign_keys=ON")
        after_digest, after_counts = _settlement_state(after)
        require(before_digest == after_digest, "previous_settlement_state_changed")
        require(before_counts == after_counts, "previous_settlement_counts_changed")
        require(after.execute("SELECT COUNT(*) FROM settlement_bills").fetchone()[0] == 1, "previous_bill_lost")
        require(after.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == SCHEMA_VERSION, "previous_schema_changed")
        _integrity(after)
    finally:
        after.close()
    require({entry.name for entry in db_path.parent.iterdir()} == {db_path.name}, "previous_compat_artifacts")
    return {
        "status": "PASS",
        "mode": "previous-compat",
        "schema_version": SCHEMA_VERSION,
        "settlement_tables": len(SETTLEMENT_TABLES),
        "fixture_bills": 1,
        "settlement_state_preserved": True,
        "legacy_order_roundtrip": True,
        "quick_check": quick,
        "foreign_key_errors": foreign_keys,
    }


def _run(mode: str, scratch: Path) -> dict[str, Any]:
    db_path = scratch / "candidate.sqlite3" if mode == "candidate" else _compat_db()
    _configure_environment(db_path, scratch)
    _block_network()
    if mode == "candidate":
        return run_candidate(db_path)
    if mode == "candidate-compat":
        return run_candidate_compat(db_path)
    if mode == "previous-compat":
        return run_previous_compat(db_path)
    raise CheckFailure("unsupported_mode")


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) == 2 else ""
    if mode not in {"candidate", "candidate-compat", "previous-compat"}:
        print(json.dumps({"status": "FAIL", "mode": mode or "invalid", "failed_check": "mode"}, sort_keys=True))
        return 2
    result: dict[str, Any]
    with tempfile.TemporaryDirectory(prefix="settlement-release-check-") as temporary:
        scratch = Path(temporary)
        captured_out = io.StringIO()
        captured_err = io.StringIO()
        try:
            with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err), warnings.catch_warnings():
                warnings.simplefilter("ignore")
                result = _run(mode, scratch)
        except CheckFailure as exc:
            result = {"status": "FAIL", "mode": mode, "failed_check": exc.code}
        except Exception:
            result = {"status": "FAIL", "mode": mode, "failed_check": "unexpected"}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0 if result.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
