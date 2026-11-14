from __future__ import annotations

from datetime import date
import sqlite3
import threading

import pytest
from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient

from services.settlement import (
    SettlementConflictError,
    SettlementNotFoundError,
    SettlementService,
    SettlementValidationError,
    install_schema,
)
from settlement_api import install as install_settlement_api


TIERS = [
    {"up_to_cents": 100000, "owner_bps": 4000, "partner_bps": 6000},
    {"up_to_cents": None, "owner_bps": 3000, "partner_bps": 7000},
]


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.lock = threading.RLock()
        self.conn.execute(
            "CREATE TABLE cookies(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, remark TEXT DEFAULT '', xianyu_nick TEXT DEFAULT '')"
        )
        self.conn.execute(
            """
            CREATE TABLE orders(
                order_id TEXT PRIMARY KEY,
                item_id TEXT,
                item_title TEXT DEFAULT '',
                order_status TEXT NOT NULL,
                cookie_id TEXT NOT NULL,
                paid_amount_fen INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT DEFAULT ''
            )
            """
        )
        install_schema(self.conn.cursor())
        self.conn.executemany(
            "INSERT INTO cookies(id,user_id,remark) VALUES(?,?,?)",
            [("a", 1, "A店"), ("b", 1, "B店"), ("other", 2, "别人的店")],
        )
        self.conn.commit()

    def _analytics_where(
        self,
        o_alias="o",
        c_alias="c",
        start_date=None,
        end_date=None,
        user_id=None,
        include_statuses=None,
    ):
        clauses = []
        params = []
        if start_date:
            clauses.append(f"{o_alias}.created_at >= ?")
            params.append(f"{start_date} 00:00:00")
        if end_date:
            end = date.fromisoformat(end_date).toordinal() + 1
            clauses.append(f"{o_alias}.created_at < ?")
            params.append(f"{date.fromordinal(end).isoformat()} 00:00:00")
        clauses.append(f"{c_alias}.user_id = ?")
        params.append(int(user_id))
        if include_statuses:
            placeholders = ",".join("?" for _ in include_statuses)
            clauses.append(f"{o_alias}.order_status IN ({placeholders})")
            params.extend(include_statuses)
        return "WHERE " + " AND ".join(clauses), params

    def close(self):
        self.conn.close()


@pytest.fixture()
def stack():
    db = FakeDB()
    service = SettlementService(db, today_provider=lambda: date(2026, 9, 15), clock=lambda: 1_789_000_000.0)
    rule = service.create_rule(1, name="四六三七", tiers=TIERS)
    account = service.set_schedule(1, "a", anchor_date="2026-09-08", expected_revision=0)
    service.set_assignment(
        1,
        "a",
        partner="伙伴甲",
        rule_template_id=rule["id"],
        fixed_exclusions={"item_ids": [], "order_ids": []},
        expected_revision=account["schedule"]["revision"],
    )
    yield db, service, rule
    db.close()


def add_order(db, order_id, cents, *, account="a", status="completed", item="good", when="2026-09-08 12:00:00"):
    db.conn.execute(
        "INSERT INTO orders(order_id,item_id,item_title,order_status,cookie_id,paid_amount_fen,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (order_id, item, item, status, account, cents, when, when),
    )
    db.conn.commit()


def preview(service, *, account="a", start="2026-09-08", exclusion=None, polish=0):
    return service.preview(
        1,
        account,
        period_start=start,
        exclusion=exclusion or {"mode": "none"},
        polish_fee_cents=polish,
        polish_fee_note="",
    )


def draft_from_preview(service, value, *, account="a", exclusion=None, polish=0):
    return service.create_draft(
        1,
        account,
        period_start=value["period_start"],
        exclusion=exclusion or {"mode": "none"},
        polish_fee_cents=polish,
        polish_fee_note="",
        source_revision=value["source"]["source_revision"],
        source_fingerprint=value["source"]["source_fingerprint"],
    )


def confirm(service, bill):
    return service.confirm_bill(
        1,
        bill["id"],
        bill_revision=bill["revision"],
        source_revision=bill["source"]["source_revision"],
        source_fingerprint=bill["source"]["source_fingerprint"],
    )


def test_first_assignment_covers_anchor_period_and_half_up_is_exact(stack):
    db, service, _ = stack
    add_order(db, "first-period", 150000)
    value = preview(service)
    assert value["partner"] == "伙伴甲"
    assert value["gross_revenue_cents"] == 150000
    assert value["owner_share_cents"] == 55000
    assert value["partner_share_cents"] == 95000

    half = service.create_rule(
        1,
        name="五五",
        tiers=[{"up_to_cents": None, "owner_bps": 5000, "partner_bps": 5000}],
    )
    account = service.set_schedule(1, "b", anchor_date="2026-09-08", expected_revision=0)
    service.set_assignment(
        1,
        "b",
        partner="伙伴乙",
        rule_template_id=half["id"],
        fixed_exclusions={},
        expected_revision=account["schedule"]["revision"],
    )
    add_order(db, "one-cent", 1, account="b")
    one_cent = preview(service, account="b")
    assert one_cent["owner_share_cents"] == 1
    assert one_cent["partner_share_cents"] == 0


def test_void_releases_period_and_rebuild_links_to_void_bill(stack):
    db, service, _ = stack
    add_order(db, "void-me", 10000)
    value = preview(service)
    bill = draft_from_preview(service, value)
    voided = service.void_bill(1, bill["id"], bill_revision=bill["revision"], reason="录错")
    assert voided["status"] == "void"

    value_again = preview(service)
    replacement = draft_from_preview(service, value_again)
    assert replacement["status"] == "draft"
    assert replacement["replaces_bill_id"] == bill["id"]
    assert service.get_bill(1, bill["id"])["status"] == "void"


def test_receipt_idempotency_conflict_overpayment_and_void(stack):
    db, service, _ = stack
    add_order(db, "paid", 150000)
    bill = confirm(service, draft_from_preview(service, preview(service)))
    first = service.create_receipt(1, bill["id"], idempotency_key="transfer-1", amount_cents=30000)
    replay = service.create_receipt(1, bill["id"], idempotency_key="transfer-1", amount_cents=30000)
    assert replay["receipt"]["id"] == first["receipt"]["id"]
    assert replay["payment"]["received_cents"] == 30000

    with pytest.raises(SettlementConflictError) as conflict:
        service.create_receipt(1, bill["id"], idempotency_key="transfer-1", amount_cents=29999)
    assert conflict.value.code == "idempotency_conflict"
    with pytest.raises(SettlementConflictError) as overpay:
        service.create_receipt(1, bill["id"], idempotency_key="transfer-2", amount_cents=25001)
    assert overpay.value.code == "overpayment"

    voided = service.void_receipt(1, bill["id"], first["receipt"]["id"], reason="录错")
    assert voided["receipt"]["status"] == "void"
    assert voided["payment"]["received_cents"] == 0
    assert voided["payment"]["outstanding_cents"] == 55000


def test_source_change_blocks_confirmation_and_deleted_empty_account_cannot_confirm(stack):
    db, service, _ = stack
    add_order(db, "changes", 10000)
    bill = draft_from_preview(service, preview(service))
    db.conn.execute("UPDATE orders SET order_status='refunded' WHERE order_id='changes'")
    db.conn.commit()
    with pytest.raises(SettlementConflictError) as changed:
        confirm(service, bill)
    assert changed.value.code == "source_changed"

    account = service.set_schedule(1, "b", anchor_date="2026-09-08", expected_revision=0)
    service.set_assignment(
        1,
        "b",
        partner="伙伴乙",
        rule_template_id=stack[2]["id"],
        fixed_exclusions={},
        expected_revision=account["schedule"]["revision"],
    )
    empty_bill = draft_from_preview(service, preview(service, account="b"), account="b")
    db.conn.execute("DELETE FROM cookies WHERE id='b'")
    db.conn.commit()
    with pytest.raises(SettlementNotFoundError) as gone:
        confirm(service, empty_bill)
    assert gone.value.code == "account_not_owned"


def test_assignment_edit_waits_until_next_period(stack):
    _, service, rule = stack
    account = service.get_account(1, "a")
    edited = service.set_assignment(
        1,
        "a",
        partner="伙伴新",
        rule_template_id=rule["id"],
        fixed_exclusions={},
        expected_revision=account["schedule"]["revision"],
    )
    assert edited["assignment"]["partner"] == "伙伴甲"
    assert edited["assignment"]["pending_assignment"]["partner"] == "伙伴新"
    assert preview(service, start="2026-09-08")["partner"] == "伙伴甲"
    assert preview(service, start="2026-09-22")["partner"] == "伙伴新"


def test_invalid_source_amounts_block_and_transaction_guard_preserves_existing_transaction(stack):
    db, service, _ = stack
    add_order(db, "fraction", 1.5)
    add_order(db, "negative", -50)
    value = preview(service)
    assert value["can_confirm"] is False
    assert value["source"]["amount_known_count"] == 0
    assert any(item["code"] == "source_amount_invalid" for item in value["blockers"])

    db.conn.execute("INSERT INTO cookies(id,user_id,remark) VALUES('pending',1,'pending')")
    assert db.conn.in_transaction is True
    with pytest.raises(SettlementConflictError) as transaction:
        service.create_rule(
            1,
            name="不应写入",
            tiers=[{"up_to_cents": None, "owner_bps": 5000, "partner_bps": 5000}],
        )
    assert transaction.value.code == "transaction_conflict"
    assert db.conn.in_transaction is True
    assert db.conn.execute("SELECT COUNT(*) FROM cookies WHERE id='pending'").fetchone()[0] == 1
    db.conn.rollback()


def test_rule_update_keeps_past_and_current_versions_but_changes_each_accounts_next_period(stack):
    db, service, rule = stack
    account_b = service.set_schedule(1, "b", anchor_date="2026-09-10", expected_revision=0)
    service.set_assignment(
        1,
        "b",
        partner="伙伴乙",
        rule_template_id=rule["id"],
        fixed_exclusions={},
        expected_revision=account_b["schedule"]["revision"],
    )

    for order_id, account, when in (
        ("a-past", "a", "2026-09-08 12:00:00"),
        ("a-current", "a", "2026-09-15 12:00:00"),
        ("a-next", "a", "2026-09-22 12:00:00"),
        ("b-current", "b", "2026-09-10 12:00:00"),
        ("b-next", "b", "2026-09-17 12:00:00"),
    ):
        add_order(db, order_id, 100000, account=account, when=when)

    updated = service.update_rule(
        1,
        rule["id"],
        name="五五",
        tiers=[{"up_to_cents": None, "owner_bps": 5000, "partner_bps": 5000}],
        expected_revision=rule["revision"],
    )
    assert updated["latest_version"] == 2

    a_past = preview(service, start="2026-09-08")
    a_current = preview(service, start="2026-09-15")
    a_next = preview(service, start="2026-09-22")
    b_current = preview(service, account="b", start="2026-09-10")
    b_next = preview(service, account="b", start="2026-09-17")

    assert a_past["config"]["rule_version"] == 1
    assert a_current["config"]["rule_version"] == 1
    assert a_past["owner_share_cents"] == 40000
    assert a_current["owner_share_cents"] == 40000
    assert a_next["config"]["rule_version"] == 2
    assert a_next["owner_share_cents"] == 50000

    assert b_current["config"]["rule_version"] == 1
    assert b_current["owner_share_cents"] == 40000
    assert b_next["config"]["rule_version"] == 2
    assert b_next["owner_share_cents"] == 50000


def test_fixed_auto_exclusions_apply_once_and_manual_mode_is_exclusive(stack):
    db, service, rule = stack
    account_b = service.set_schedule(1, "b", anchor_date="2026-09-08", expected_revision=0)
    service.set_assignment(
        1,
        "b",
        partner="伙伴乙",
        rule_template_id=rule["id"],
        fixed_exclusions={"item_ids": ["fixed-item"], "order_ids": ["fixed-order"]},
        expected_revision=account_b["schedule"]["revision"],
    )
    add_order(db, "fixed-order", 20000, account="b", item="fixed-item")
    add_order(db, "selected-order", 30000, account="b", item="selected-item")
    add_order(db, "keep-order", 50000, account="b", item="keep-item")

    fixed_only = preview(service, account="b", exclusion={"mode": "none"})
    assert fixed_only["gross_revenue_cents"] == 100000
    assert fixed_only["exclusion_cents"] == 20000

    automatic = preview(
        service,
        account="b",
        exclusion={
            "mode": "auto",
            "item_ids": ["fixed-item", "selected-item"],
            "order_ids": ["fixed-order", "selected-order"],
        },
    )
    assert automatic["exclusion_cents"] == 50000
    assert automatic["exclusion"]["input"]["matched_order_ids"] == [
        "fixed-order",
        "selected-order",
    ]

    manual = preview(
        service,
        account="b",
        exclusion={"mode": "manual", "manual_amount_cents": 7000, "manual_note": "人工核对"},
    )
    assert manual["exclusion_cents"] == 7000
    assert manual["settlement_base_cents"] == 93000

    with pytest.raises(SettlementValidationError):
        preview(
            service,
            account="b",
            exclusion={
                "mode": "manual",
                "item_ids": ["selected-item"],
                "manual_amount_cents": 7000,
                "manual_note": "不能混用",
            },
        )


def test_duplicate_bill_cross_owner_rule_and_write_api_are_rejected(stack):
    db, service, rule = stack
    value = preview(service)
    first = draft_from_preview(service, value)
    with pytest.raises(SettlementConflictError) as duplicate:
        draft_from_preview(service, value)
    assert duplicate.value.code == "period_overlap"

    app = FastAPI()
    router = APIRouter()

    def auth(x_owner: str = Header(default="1")):
        return {"user_id": int(x_owner)}

    install_settlement_api(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)
    try:
        duplicate_api = client.post(
            "/api/settlements/periods",
            headers={"x-owner": "1"},
            json={
                "account_id": "a",
                "period_start": value["period_start"],
                "exclusion": {"mode": "none"},
                "polish_fee_cents": 0,
                "polish_fee_note": "",
                "source_revision": value["source"]["source_revision"],
                "source_fingerprint": value["source"]["source_fingerprint"],
            },
        )
        assert duplicate_api.status_code == 409
        assert duplicate_api.json()["detail"]["code"] == "period_overlap"

        other_schedule = client.put(
            "/api/settlements/accounts/other/schedule",
            headers={"x-owner": "2"},
            json={"anchor_date": "2026-09-08", "expected_revision": 0},
        )
        assert other_schedule.status_code == 200
        other_revision = other_schedule.json()["account"]["schedule"]["revision"]
        cross_rule = client.put(
            "/api/settlements/accounts/other/assignment",
            headers={"x-owner": "2"},
            json={
                "partner": "跨租户",
                "rule_template_id": rule["id"],
                "fixed_exclusions": {"item_ids": [], "order_ids": []},
                "expected_revision": other_revision,
            },
        )
        assert cross_rule.status_code == 404
        assert cross_rule.json()["detail"]["code"] == "not_found"

        forbidden_bill_write = client.post(
            f"/api/settlements/periods/{first['id']}/void",
            headers={"x-owner": "2"},
            json={"bill_revision": first["revision"], "reason": "越权"},
        )
        assert forbidden_bill_write.status_code == 404
    finally:
        client.close()


@pytest.mark.parametrize(
    ("amount_cents", "owner_share", "partner_share", "tier_amounts"),
    [
        (99999, 40000, 59999, [99999]),
        (100000, 40000, 60000, [100000]),
        (100001, 40000, 60001, [100000, 1]),
    ],
)
def test_progressive_tier_boundaries_around_one_thousand(
    stack, amount_cents, owner_share, partner_share, tier_amounts
):
    db, service, _ = stack
    db.conn.execute("DELETE FROM orders")
    db.conn.commit()
    add_order(db, f"boundary-{amount_cents}", amount_cents)
    value = preview(service)
    assert value["gross_revenue_cents"] == amount_cents
    assert value["owner_share_cents"] == owner_share
    assert value["partner_share_cents"] == partner_share
    assert [row["amount_cents"] for row in value["tier_breakdown"]] == tier_amounts
