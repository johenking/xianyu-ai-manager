"""Independent settlement acceptance against the real application database.

The account/order tables and analytics functions are the existing DBManager
implementation. Only the authentication seam is replaced; no app lifespan,
listener, production database or platform request is used.
"""

from datetime import date, timedelta

from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient
import pytest


PREFIX = "/api/settlements"
TIERS = [
    {"up_to_cents": 100000, "owner_bps": 4000, "partner_bps": 6000},
    {"up_to_cents": None, "owner_bps": 3000, "partner_bps": 7000},
]


@pytest.fixture()
def stack(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bootstrap.sqlite3"))
    monkeypatch.setenv("SQL_LOG_ENABLED", "false")
    for name in ("ACCOUNT_CREDENTIAL_KEY_FILE", "AI_PROVIDER_KEY_FILE", "SYSTEM_SECRET_KEY_FILE"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))

    from db_manager import DBManager
    from settlement_api import install

    db = DBManager(str(tmp_path / "integration.sqlite3"))
    with db.lock, db.conn:
        owner = int(db.conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0])
        other = db.conn.execute(
            "INSERT INTO users(username,email,password_hash) VALUES(?,?,?)",
            ("integration-other", "other@example.test", "not-a-login-secret"),
        ).lastrowid
        for account, user in (("integration-a", owner), ("integration-b", owner), ("integration-other", other)):
            db.conn.execute(
                "INSERT INTO cookies(id,value,user_id,remark) VALUES(?,?,?,?)",
                (account, "test-fixture-only", user, account),
            )

    def auth(x_fixture_owner: str = Header(default="owner")):
        # The admin is still scoped to its own personal settlement ledger.
        return {"user_id": owner if x_fixture_owner == "owner" else other, "is_admin": x_fixture_owner == "owner"}

    app = FastAPI()
    router = APIRouter()
    install(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)
    start = (date.today() - timedelta(days=7)).isoformat()
    rule_response = client.post(PREFIX + "/rules", json={"name": "独立验收四六三七", "tiers": TIERS})
    assert rule_response.status_code in (200, 201), rule_response.text
    rule = rule_response.json()["rule_template"]

    def configure(account):
        schedule = client.put(PREFIX + f"/accounts/{account}/schedule", json={"anchor_date": start, "expected_revision": 0})
        assert schedule.status_code == 200, schedule.text
        revision = schedule.json()["account"]["schedule"]["revision"]
        assigned = client.put(PREFIX + f"/accounts/{account}/assignment", json={
            "partner": "同一合作人", "rule_template_id": rule["id"],
            "fixed_exclusions": {"item_ids": [], "order_ids": []}, "expected_revision": revision,
        })
        assert assigned.status_code == 200, assigned.text

    configure("integration-a")
    configure("integration-b")
    yield {"db": db, "client": client, "start": start, "owner": owner, "other": other, "rule": rule, "configure": configure}
    client.close()
    db.close()


def add_order(stack, name, cents, *, account="integration-a", status="completed", item="cooperative", when=None):
    db = stack["db"]
    with db.lock, db.conn:
        db.conn.execute(
            "INSERT INTO orders(order_id,cookie_id,item_id,item_title,buyer_id,amount,paid_amount_fen,order_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (name, account, item, "合作商品" if item == "cooperative" else "无关商品", "fixture-buyer",
             str(cents / 100) if cents is not None else "unparsed", cents, status,
             when or stack["start"] + " 12:00:00"),
        )


def preview(stack, account="integration-a", **inputs):
    payload = {"period_start": stack["start"], "exclusion": {"mode": "none"}, "polish_fee_cents": 0, **inputs}
    response = stack["client"].post(PREFIX + f"/accounts/{account}/periods/preview", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["preview"], payload


def draft(stack, account="integration-a", **inputs):
    value, payload = preview(stack, account, **inputs)
    response = stack["client"].post(PREFIX + "/periods", json={
        **payload, "account_id": account,
        "source_revision": value["source"]["source_revision"],
        "source_fingerprint": value["source"]["source_fingerprint"],
    })
    assert response.status_code in (200, 201), response.text
    return response.json()["bill"]


def confirm(stack, bill):
    response = stack["client"].post(PREFIX + f"/periods/{bill['id']}/confirm", json={
        "bill_revision": bill["revision"],
        "source_revision": bill["source"]["source_revision"],
        "source_fingerprint": bill["source"]["source_fingerprint"],
    })
    assert response.status_code == 200, response.text
    return response.json()["bill"]


def test_real_dashboard_and_settlement_use_identical_date_and_refund_semantics(stack):
    from order_sync_service import DASHBOARD_ANALYTICS_STATUSES

    for number, status in enumerate(DASHBOARD_ANALYTICS_STATUSES, 1):
        add_order(stack, f"included-{number}", number * 1000, status=status)
    add_order(stack, "already-refunded", 99999, status="refunded")
    add_order(stack, "not-paid", 99999, status="processing")
    add_order(stack, "cancelled", 99999, status="cancelled")
    add_order(stack, "other-owner", 99999, account="integration-other")
    end_exclusive = date.fromisoformat(stack["start"]) + timedelta(days=7)
    add_order(stack, "at-next-period-boundary", 99999, when=end_exclusive.isoformat() + " 00:00:00")
    add_order(stack, "at-start-boundary", 25, when=stack["start"] + " 00:00:00")
    report = stack["db"].get_order_analytics(
        start_date=stack["start"], end_date=(end_exclusive - timedelta(days=1)).isoformat(),
        user_id=stack["owner"], include_statuses=list(DASHBOARD_ANALYTICS_STATUSES),
    )
    value, _ = preview(stack)
    assert value["gross_revenue_cents"] == 15025
    assert value["gross_revenue_cents"] == round(report["revenue_stats"]["total_amount"] * 100)
    assert value["source"]["order_count"] == report["revenue_stats"]["total_orders"] == 6
    assert value["can_confirm"] is True


def test_two_accounts_remain_separate_before_partner_collection(stack):
    add_order(stack, "a-business", 160000)
    add_order(stack, "a-unrelated", 20000, item="unrelated")
    add_order(stack, "b-business", 85000, account="integration-b")
    add_order(stack, "b-unrelated", 5000, account="integration-b", item="unrelated")
    a = confirm(stack, draft(stack, polish_fee_cents=10000, exclusion={"mode": "auto", "item_ids": ["unrelated"]}))
    b = confirm(stack, draft(stack, "integration-b", polish_fee_cents=5000, exclusion={"mode": "auto", "item_ids": ["unrelated"]}))
    assert a["owner_share_cents"] == 55000
    assert b["owner_share_cents"] == 32000
    summary = stack["client"].get(PREFIX + "/partners/summary").json()["items"]
    assert len(summary) == 1
    assert summary[0]["confirmed_owner_share_cents"] == 87000
    assert summary[0]["outstanding_cents"] == 87000
    receipt = stack["client"].post(PREFIX + f"/periods/{a['id']}/receipts", json={
        "idempotency_key": "integration-first-transfer", "amount_cents": 30000, "note": "第一笔",
    })
    assert receipt.status_code in (200, 201), receipt.text
    assert receipt.json()["payment"]["outstanding_cents"] == 25000
    summary = stack["client"].get(PREFIX + "/partners/summary").json()["items"]
    assert summary[0]["outstanding_cents"] == 57000


def test_more_than_twenty_accounts_are_available_for_settlement(stack):
    db = stack["db"]
    with db.lock, db.conn:
        for index in range(25):
            db.conn.execute("INSERT INTO cookies(id,value,user_id,remark) VALUES(?,?,?,?)",
                            (f"extra-{index:02d}", "fixture-only", stack["owner"], f"小额账号{index}"))
    add_order(stack, "twenty-fifth-income", 15000, account="extra-24")
    stack["configure"]("extra-24")
    bootstrap = stack["client"].get(PREFIX + "/bootstrap").json()
    assert len(bootstrap["accounts"]) == 27
    value, _ = preview(stack, "extra-24")
    assert value["gross_revenue_cents"] == 15000
    assert value["owner_share_cents"] == 6000


def test_actual_delete_cookie_preserves_prior_financial_ledger(stack):
    add_order(stack, "receipt-before-deletion", 150000)
    bill = confirm(stack, draft(stack))
    url = PREFIX + f"/periods/{bill['id']}"
    assert stack["client"].post(url + "/receipts", json={
        "idempotency_key": "transfer-before-deletion", "amount_cents": 10000,
    }).status_code in (200, 201)
    assert stack["db"].delete_cookie("integration-a") is True
    stored = stack["client"].get(url)
    assert stored.status_code == 200, stored.text
    assert stored.json()["bill"]["owner_share_cents"] == 55000
    assert stored.json()["bill"]["received_cents"] == 10000
    diff = stack["client"].get(url + "/source-diff").json()["diff"]
    assert diff["available"] is False
    assert diff["changed"] is None
    assert stack["client"].get(url, headers={"x-fixture-owner": "other"}).status_code == 404


def test_source_refund_after_confirmation_is_visible_without_changing_bill(stack):
    add_order(stack, "late-refund", 150000)
    bill = confirm(stack, draft(stack))
    db = stack["db"]
    with db.lock, db.conn:
        db.conn.execute("UPDATE orders SET order_status='refunded' WHERE order_id='late-refund'")
    url = PREFIX + f"/periods/{bill['id']}"
    diff = stack["client"].get(url + "/source-diff").json()["diff"]
    assert diff["available"] is True and diff["changed"] is True
    assert diff["gross_revenue_delta_cents"] == -150000
    stored = stack["client"].get(url).json()["bill"]
    assert stored["owner_share_cents"] == bill["owner_share_cents"] == 55000
    assert stored["gross_revenue_cents"] == 150000


def test_missing_amount_and_duplicate_item_order_exclusions_are_honest(stack):
    add_order(stack, "exclude-once", 20000, item="unrelated")
    add_order(stack, "already-refunded-unrelated", 99999, item="unrelated", status="refunded")
    add_order(stack, "business", 100000)
    value, _ = preview(stack, exclusion={"mode": "auto", "item_ids": ["unrelated"], "order_ids": ["exclude-once"]})
    assert value["gross_revenue_cents"] == 120000
    assert value["exclusion_cents"] == 20000
    assert value["owner_share_cents"] == 40000
    add_order(stack, "missing-amount", None)
    blocked, _ = preview(stack)
    assert blocked["can_confirm"] is False
    assert any(item["code"] == "source_amount_missing" for item in blocked["blockers"])


def test_new_migration_is_additive_idempotent_and_keeps_old_order_reader(stack, tmp_path):
    from schema_migrations import MIGRATIONS, MigrationRunner, get_schema_version
    from services.settlement import migrate

    db = stack["db"]
    add_order(stack, "old-reader-order", 10000)
    before = db.conn.execute("SELECT order_id,paid_amount_fen,order_status FROM orders ORDER BY order_id").fetchall()
    with db.lock, db.conn:
        migrate(db.conn.cursor(), str(tmp_path / "never-production.db"))
    assert db.conn.execute("SELECT order_id,paid_amount_fen,order_status FROM orders ORDER BY order_id").fetchall() == before
    assert get_schema_version(db.conn) == "2026091502"
    assert [item.version for item in MIGRATIONS].count("2026091501") == 1
    assert MigrationRunner(db.conn, db.db_path, backup_enabled=False).run() == []
    assert db.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.conn.execute("PRAGMA foreign_key_check").fetchall() == []
