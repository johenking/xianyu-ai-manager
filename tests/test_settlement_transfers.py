"""Atomic merged-payment coverage on an isolated SQLite/FastAPI stack."""

from __future__ import annotations

import sqlite3
import sys
import threading
import types
from typing import Any, Dict

from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient
import pytest


PREFIX = "/api/settlements"
PARTNER_KEY = "merge partner"


class _SyntheticDB:
    def __init__(self, path: str) -> None:
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.lock = threading.RLock()

    def close(self) -> None:
        self.conn.close()


def _load_settlement_modules(monkeypatch):
    # Transfer logic does not read live order sources.  Supplying the exact
    # production analytics tuple keeps this focused test independent from the
    # large order-sync import graph while preserving SettlementService semantics.
    if "services.settlement" not in sys.modules:
        order_sync_stub = types.ModuleType("order_sync_service")
        order_sync_stub.DASHBOARD_ANALYTICS_STATUSES = (
            "pending_ship",
            "shipped",
            "completed",
            "refunding",
            "refund_cancelled",
        )
        monkeypatch.setitem(sys.modules, "order_sync_service", order_sync_stub)
    from services.settlement import install_schema
    from settlement_api import install

    return install_schema, install


@pytest.fixture()
def stack(tmp_path, monkeypatch):
    install_schema, install = _load_settlement_modules(monkeypatch)
    db = _SyntheticDB(str(tmp_path / "transfer.sqlite3"))
    install_schema(db.conn.cursor())
    db.conn.commit()

    def auth(x_transfer_owner: str = Header(default="owner")) -> Dict[str, Any]:
        return {"user_id": 1 if x_transfer_owner == "owner" else 2, "is_admin": False}

    app = FastAPI()
    router = APIRouter()
    install(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)
    yield {"db": db, "client": client, "other_headers": {"x-transfer-owner": "other"}}
    client.close()
    db.close()


def _json(response, expected: int = 200) -> Dict[str, Any]:
    assert response.status_code == expected, response.text
    value = response.json()
    assert isinstance(value, dict)
    return value


def _error_code(response, expected: int) -> str:
    return str(_json(response, expected)["detail"]["code"])


def _seed_bill(
    stack: Dict[str, Any],
    *,
    owner_user_id: int = 1,
    account_id: str,
    owner_share_cents: int,
    partner_key: str = PARTNER_KEY,
    status: str = "confirmed",
) -> Dict[str, Any]:
    db = stack["db"]
    with db.lock, db.conn:
        bill_id = int(
            db.conn.execute(
                """
                INSERT INTO settlement_bills(
                    owner_user_id, account_id, account_name_snapshot,
                    partner_key, partner_name, period_start, period_end,
                    status, bill_revision, gross_revenue_cents,
                    settlement_base_cents, owner_share_cents, partner_share_cents,
                    source_revision, source_fingerprint
                ) VALUES (?, ?, ?, ?, ?, '2026-09-01', '2026-09-08', ?, 1, ?, ?, ?, ?, 'fixture', 'sha256:fixture')
                """,
                (
                    owner_user_id,
                    account_id,
                    account_id,
                    partner_key,
                    "Merge Partner",
                    status,
                    owner_share_cents,
                    owner_share_cents,
                    owner_share_cents,
                    owner_share_cents,
                ),
            ).lastrowid
        )
    headers = None if owner_user_id == 1 else stack["other_headers"]
    return _json(stack["client"].get(PREFIX + f"/periods/{bill_id}", headers=headers))["bill"]


def _payload(bill_a: Dict[str, Any], bill_b: Dict[str, Any], *, key: str = "wire-001") -> Dict[str, Any]:
    return {
        "partner_key": PARTNER_KEY,
        "idempotency_key": key,
        "amount_cents": 30000,
        "note": "single bank transfer",
        "allocations": [
            {
                "bill_id": bill_a["id"],
                "amount_cents": 20000,
                "expected_outstanding_cents": bill_a["outstanding_cents"],
            },
            {
                "bill_id": bill_b["id"],
                "amount_cents": 10000,
                "expected_outstanding_cents": bill_b["outstanding_cents"],
            },
        ],
    }


def _receipt_count(stack: Dict[str, Any]) -> int:
    return int(stack["db"].conn.execute("SELECT COUNT(*) FROM settlement_receipts").fetchone()[0])


def test_transfer_is_atomic_idempotent_and_payload_bound(stack):
    bill_a = _seed_bill(stack, account_id="a", owner_share_cents=40000)
    bill_b = _seed_bill(stack, account_id="b", owner_share_cents=32000)
    payload = _payload(bill_a, bill_b)

    first = _json(stack["client"].post(PREFIX + "/transfers", json=payload))
    assert first["replayed"] is False
    assert first["transfer"]["idempotency_key"] == payload["idempotency_key"]
    assert first["transfer"]["amount_cents"] == 30000
    assert [item["payment"]["outstanding_cents"] for item in first["transfer"]["receipts"]] == [20000, 22000]
    receipt_ids = [item["receipt"]["id"] for item in first["transfer"]["receipts"]]
    assert _receipt_count(stack) == 2

    replay = _json(stack["client"].post(PREFIX + "/transfers", json=payload))
    assert replay["replayed"] is True
    assert [item["receipt"]["id"] for item in replay["transfer"]["receipts"]] == receipt_ids
    assert _receipt_count(stack) == 2

    changed_note = {**payload, "note": "changed note"}
    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=changed_note), 409) == "idempotency_conflict"
    changed_distribution = {
        **payload,
        "amount_cents": 31000,
        "allocations": [
            {**payload["allocations"][0], "amount_cents": 21000},
            payload["allocations"][1],
        ],
    }
    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=changed_distribution), 409) == "idempotency_conflict"
    assert _receipt_count(stack) == 2


def test_second_allocation_snapshot_failure_writes_nothing(stack):
    bill_a = _seed_bill(stack, account_id="a", owner_share_cents=40000)
    bill_b = _seed_bill(stack, account_id="b", owner_share_cents=32000)
    payload = _payload(bill_a, bill_b, key="wire-second-fails")
    payload["allocations"][1]["expected_outstanding_cents"] -= 1

    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=payload), 409) == "outstanding_changed"
    assert _receipt_count(stack) == 0


def test_second_sql_insert_failure_rolls_back_first_insert(stack):
    bill_a = _seed_bill(stack, account_id="a", owner_share_cents=40000)
    bill_b = _seed_bill(stack, account_id="b", owner_share_cents=32000)
    payload = _payload(bill_a, bill_b, key="wire-sql-second-fails")
    with stack["db"].lock, stack["db"].conn:
        stack["db"].conn.execute(
            f"""
            CREATE TRIGGER fail_second_transfer_insert
            BEFORE INSERT ON settlement_receipts
            WHEN NEW.bill_id = {int(bill_b['id'])}
            BEGIN
                SELECT RAISE(ABORT, 'synthetic second insert failure');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="synthetic second insert failure"):
        stack["client"].post(PREFIX + "/transfers", json=payload)
    assert _receipt_count(stack) == 0


def test_cross_owner_and_draft_allocations_fail_closed(stack):
    bill_a = _seed_bill(stack, account_id="a", owner_share_cents=40000)
    other = _seed_bill(stack, owner_user_id=2, account_id="other", owner_share_cents=20000)
    cross_owner = {
        "partner_key": PARTNER_KEY,
        "idempotency_key": "wire-cross-owner",
        "amount_cents": 15000,
        "note": "cross owner",
        "allocations": [
            {"bill_id": bill_a["id"], "amount_cents": 10000, "expected_outstanding_cents": 40000},
            {"bill_id": other["id"], "amount_cents": 5000, "expected_outstanding_cents": 20000},
        ],
    }
    assert stack["client"].post(PREFIX + "/transfers", json=cross_owner).status_code == 404
    assert _receipt_count(stack) == 0

    draft = _seed_bill(stack, account_id="draft", owner_share_cents=20000, status="draft")
    with_draft = {
        **cross_owner,
        "idempotency_key": "wire-draft",
        "allocations": [
            cross_owner["allocations"][0],
            {"bill_id": draft["id"], "amount_cents": 5000, "expected_outstanding_cents": 0},
        ],
    }
    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=with_draft), 409) == "bill_not_confirmed"
    assert _receipt_count(stack) == 0

    other_partner = _seed_bill(
        stack,
        account_id="other-partner",
        owner_share_cents=20000,
        partner_key="different partner",
    )
    partner_mismatch = {
        **cross_owner,
        "idempotency_key": "wire-partner-mismatch",
        "allocations": [
            cross_owner["allocations"][0],
            {
                "bill_id": other_partner["id"],
                "amount_cents": 5000,
                "expected_outstanding_cents": 20000,
            },
        ],
    }
    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=partner_mismatch), 409) == "partner_mismatch"
    assert _receipt_count(stack) == 0


def test_overpayment_duplicate_bill_and_unbalanced_total_are_rejected(stack):
    bill = _seed_bill(stack, account_id="a", owner_share_cents=40000)
    overpayment = {
        "partner_key": PARTNER_KEY,
        "idempotency_key": "wire-overpay",
        "amount_cents": 40001,
        "note": "too much",
        "allocations": [
            {"bill_id": bill["id"], "amount_cents": 40001, "expected_outstanding_cents": 40000}
        ],
    }
    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=overpayment), 409) == "overpayment"

    duplicate = {
        **overpayment,
        "idempotency_key": "wire-duplicate",
        "amount_cents": 20000,
        "allocations": [
            {"bill_id": bill["id"], "amount_cents": 10000, "expected_outstanding_cents": 40000},
            {"bill_id": bill["id"], "amount_cents": 10000, "expected_outstanding_cents": 40000},
        ],
    }
    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=duplicate), 400) == "duplicate_bill"

    unbalanced = {
        **overpayment,
        "idempotency_key": "wire-unbalanced",
        "amount_cents": 10001,
        "allocations": [
            {"bill_id": bill["id"], "amount_cents": 10000, "expected_outstanding_cents": 40000}
        ],
    }
    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=unbalanced), 400) == "transfer_amount_mismatch"
    assert _receipt_count(stack) == 0


def test_voided_transfer_receipt_cannot_be_resurrected_by_retry(stack):
    bill = _seed_bill(stack, account_id="a", owner_share_cents=40000)
    payload = {
        "partner_key": PARTNER_KEY,
        "idempotency_key": "wire-voided",
        "amount_cents": 10000,
        "note": "void test",
        "allocations": [
            {"bill_id": bill["id"], "amount_cents": 10000, "expected_outstanding_cents": 40000}
        ],
    }
    first = _json(stack["client"].post(PREFIX + "/transfers", json=payload))
    receipt = first["transfer"]["receipts"][0]["receipt"]
    _json(
        stack["client"].post(
            PREFIX + f"/periods/{bill['id']}/receipts/{receipt['id']}/void",
            json={"reason": "bank transfer reversed"},
        )
    )

    assert _error_code(stack["client"].post(PREFIX + "/transfers", json=payload), 409) == "idempotency_conflict"
    rows = stack["db"].conn.execute(
        "SELECT id,status,amount_cents FROM settlement_receipts ORDER BY id"
    ).fetchall()
    assert rows == [(receipt["id"], "void", 10000)]
    frozen = _json(stack["client"].get(PREFIX + f"/periods/{bill['id']}"))["bill"]
    assert frozen["received_cents"] == 0
    assert frozen["outstanding_cents"] == 40000


def test_transfer_money_fields_reject_float_and_bool_at_api_boundary(stack):
    bill = _seed_bill(stack, account_id="a", owner_share_cents=40000)
    base = {
        "partner_key": PARTNER_KEY,
        "idempotency_key": "wire-strict-cents",
        "amount_cents": 10000,
        "note": "strict cents",
        "allocations": [
            {"bill_id": bill["id"], "amount_cents": 10000, "expected_outstanding_cents": 40000}
        ],
    }
    assert stack["client"].post(PREFIX + "/transfers", json={**base, "amount_cents": 10000.0}).status_code == 422
    bool_allocation = {
        **base,
        "idempotency_key": "wire-strict-bool",
        "allocations": [
            {"bill_id": bill["id"], "amount_cents": True, "expected_outstanding_cents": 40000}
        ],
    }
    assert stack["client"].post(PREFIX + "/transfers", json=bool_allocation).status_code == 422
    float_snapshot = {
        **base,
        "idempotency_key": "wire-strict-snapshot",
        "allocations": [
            {"bill_id": bill["id"], "amount_cents": 10000, "expected_outstanding_cents": 40000.0}
        ],
    }
    assert stack["client"].post(PREFIX + "/transfers", json=float_snapshot).status_code == 422
    assert _receipt_count(stack) == 0


def test_legacy_single_receipt_idempotency_semantics_are_unchanged(stack):
    bill = _seed_bill(stack, account_id="legacy", owner_share_cents=40000)
    url = PREFIX + f"/periods/{bill['id']}/receipts"
    first = _json(
        stack["client"].post(
            url,
            json={"idempotency_key": "legacy-receipt-key", "amount_cents": 10000, "note": "original"},
        )
    )
    replay = _json(
        stack["client"].post(
            url,
            json={"idempotency_key": "legacy-receipt-key", "amount_cents": 10000, "note": "changed"},
        )
    )
    assert replay["receipt"]["id"] == first["receipt"]["id"]
    assert replay["receipt"]["note"] == "original"
    assert replay["payment"]["received_cents"] == 10000
    assert replay["payment"]["outstanding_cents"] == 30000
    assert _receipt_count(stack) == 1
