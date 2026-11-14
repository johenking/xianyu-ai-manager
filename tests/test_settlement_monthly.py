from __future__ import annotations

from datetime import date
import json
import sqlite3
import threading

import pytest
from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient

from services.settlement import SettlementConflictError, SettlementService, install_schema
from services.settlement_monthly import (
    MonthlySettlementService,
    _period_from_start,
    install_schema as install_monthly_schema,
)
from settlement_api import install as install_settlement_api


TIERS = [
    {"up_to_cents": 100000, "owner_bps": 4000, "partner_bps": 6000},
    {"up_to_cents": None, "owner_bps": 3000, "partner_bps": 7000},
]


class MutableToday:
    def __init__(self, value: date):
        self.value = value

    def __call__(self) -> date:
        return self.value


class MutableClock:
    def __init__(self, value: float = 1_789_000_000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.lock = threading.RLock()
        self.conn.execute(
            "CREATE TABLE cookies(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, "
            "remark TEXT DEFAULT '', xianyu_nick TEXT DEFAULT '')"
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
        install_monthly_schema(self.conn.cursor())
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
            exclusive = date.fromordinal(date.fromisoformat(end_date).toordinal() + 1)
            clauses.append(f"{o_alias}.created_at < ?")
            params.append(f"{exclusive.isoformat()} 00:00:00")
        clauses.append(f"{c_alias}.user_id = ?")
        params.append(int(user_id))
        if include_statuses:
            placeholders = ",".join("?" for _ in include_statuses)
            clauses.append(f"{o_alias}.order_status IN ({placeholders})")
            params.extend(include_statuses)
        return "WHERE " + " AND ".join(clauses), params

    def close(self):
        self.conn.close()


def build_stack(*, anchor="2026-09-15", today=date(2026, 9, 22)):
    db = FakeDB()
    current_day = MutableToday(today)
    clock = MutableClock()
    legacy = SettlementService(db, today_provider=current_day, clock=clock)
    monthly = MonthlySettlementService(
        db,
        today_provider=current_day,
        clock=clock,
        token_factory=lambda: f"token-{clock.value}",
    )
    rule = legacy.create_rule(1, name="四六三七", tiers=TIERS)
    account = legacy.set_schedule(1, "a", anchor_date=anchor, expected_revision=0)
    legacy.set_assignment(
        1,
        "a",
        partner="伙伴甲",
        rule_template_id=rule["id"],
        fixed_exclusions={"item_ids": [], "order_ids": []},
        expected_revision=account["schedule"]["revision"],
    )
    return db, current_day, clock, legacy, monthly, rule


def add_order(db, order_id, cents, *, when, account="a", item="good"):
    db.conn.execute(
        "INSERT INTO orders(order_id,item_id,item_title,order_status,cookie_id,paid_amount_fen,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (order_id, item, item, "completed", account, cents, when, when),
    )
    db.conn.commit()


def monthly_preview(
    service: MonthlySettlementService,
    *,
    start="2026-09-15",
    cutoff="2026-09-21",
    cumulative=2500,
    baseline=1000,
    exclusion=None,
):
    return service.preview(
        1,
        account_id="a",
        period_start=start,
        cutoff_date=cutoff,
        polish_cumulative_cents=cumulative,
        baseline_override_cents=baseline,
        exclusion=exclusion or {"mode": "none"},
    )


def monthly_confirm(
    service: MonthlySettlementService,
    preview_value,
    *,
    idem,
    start="2026-09-15",
    cutoff="2026-09-21",
    cumulative=2500,
    baseline=1000,
    exclusion=None,
):
    return service.confirm(
        1,
        account_id="a",
        period_start=start,
        cutoff_date=cutoff,
        polish_cumulative_cents=cumulative,
        baseline_override_cents=baseline,
        exclusion=exclusion or {"mode": "none"},
        confirmation_token=preview_value["confirmation_token"],
        idempotency_key=idem,
    )


def row_for(workspace, account_id="a"):
    return next(row for row in workspace["rows"] if row["account"]["account_id"] == account_id)


def test_fixed_period_shapes_cover_short_month_end_without_prorating_calendar():
    assert _period_from_start(date(2026, 9, 29))["inclusive_end"] == date(2026, 9, 30)
    assert _period_from_start(date(2026, 10, 29))["inclusive_end"] == date(2026, 10, 31)
    assert _period_from_start(date(2027, 2, 22))["inclusive_end"] == date(2027, 2, 28)
    assert _period_from_start(date(2028, 2, 29))["inclusive_end"] == date(2028, 2, 29)


def test_live_anchor_defaults_to_current_15_21_and_requires_explicit_opening_baseline():
    db, _, _, _, monthly, _ = build_stack(today=date(2026, 9, 16))
    try:
        workspace = monthly.workspace(1)
        assert workspace["period"]["period_start"] == "2026-09-15"
        assert workspace["period"]["period_end"] == "2026-09-21"
        assert workspace["period"]["is_finished"] is False
        row = row_for(workspace)
        assert row["polish"]["baseline_status"] == "missing"
        assert row["polish"]["needs_override"] is True
        assert {item["code"] for item in row["blockers"]} >= {
            "baseline_missing",
            "period_in_progress",
        }

        without_baseline = monthly_preview(monthly, baseline=None)
        assert without_baseline["confirmation_token"] is None
        assert without_baseline["preview"]["polish_fee_cents"] is None
        assert "baseline_missing" in {item["code"] for item in without_baseline["preview"]["blockers"]}

        with_baseline = monthly_preview(monthly, baseline=1200, cumulative=2300)
        assert with_baseline["preview"]["polish_fee_cents"] == 1100
        assert with_baseline["confirmation_token"] is None
        assert "period_in_progress" in {item["code"] for item in with_baseline["preview"]["blockers"]}

        before_anchor = row_for(monthly.workspace(1, period_start="2026-09-08"))
        assert before_anchor["transition"]["blocker"]["code"] == "before_account_anchor"
    finally:
        db.close()


def test_confirm_persists_cumulative_delta_and_idempotency_then_protects_baseline_chain():
    db, current_day, clock, legacy, monthly, _ = build_stack(today=date(2026, 9, 22))
    try:
        add_order(db, "p1", 150000, when="2026-09-18 12:00:00")
        first_preview = monthly_preview(monthly, cumulative=2500, baseline=1000)
        assert first_preview["confirmation_token"]
        assert first_preview["preview"]["polish_fee_cents"] == 1500
        first = monthly_confirm(monthly, first_preview, idem="monthly-15")
        assert first["replayed"] is False
        assert first["bill"]["status"] == "confirmed"
        assert first["bill"]["polish_fee_cents"] == 1500
        assert first["monthly_entry"]["polish_cumulative_cents"] == 2500
        assert first["monthly_entry"]["polish_baseline_cents"] == 1000

        frozen_workspace = row_for(monthly.workspace(1, period_start="2026-09-15"))
        assert frozen_workspace["polish"]["baseline_status"] == "manual_override"
        assert frozen_workspace["polish"]["baseline_cents"] == 1000
        assert frozen_workspace["polish"]["needs_override"] is False
        assert "baseline_missing" not in {item["code"] for item in frozen_workspace["blockers"]}

        replay = monthly_confirm(monthly, first_preview, idem="monthly-15")
        assert replay["replayed"] is True
        assert replay["bill"]["id"] == first["bill"]["id"]
        assert db.conn.execute("SELECT COUNT(*) FROM settlement_bills").fetchone()[0] == 1
        assert db.conn.execute("SELECT COUNT(*) FROM settlement_monthly_entries").fetchone()[0] == 1

        with pytest.raises(SettlementConflictError) as changed_idempotency:
            monthly_confirm(
                monthly,
                first_preview,
                idem="monthly-15",
                cumulative=2501,
                baseline=1000,
            )
        assert changed_idempotency.value.code == "idempotency_conflict"

        old_preview = legacy.preview(
            1,
            "a",
            period_start="2026-09-22",
            exclusion={"mode": "none"},
            polish_fee_cents=0,
            polish_fee_note="",
        )
        with pytest.raises(SettlementConflictError) as old_client:
            legacy.create_draft(
                1,
                "a",
                period_start="2026-09-22",
                exclusion={"mode": "none"},
                polish_fee_cents=0,
                polish_fee_note="",
                source_revision=old_preview["source"]["source_revision"],
                source_fingerprint=old_preview["source"]["source_fingerprint"],
            )
        assert old_client.value.code == "monthly_managed_period"

        current_day.value = date(2026, 9, 29)
        clock.value += 10
        add_order(db, "p2", 50000, when="2026-09-25 12:00:00")
        second_preview = monthly_preview(
            monthly,
            start="2026-09-22",
            cutoff="2026-09-28",
            cumulative=4000,
            baseline=None,
        )
        assert second_preview["preview"]["polish"]["baseline_status"] == "prior_confirmed"
        assert second_preview["preview"]["polish"]["baseline_cents"] == 2500
        assert second_preview["preview"]["polish_fee_cents"] == 1500
        second = monthly_confirm(
            monthly,
            second_preview,
            idem="monthly-22",
            start="2026-09-22",
            cutoff="2026-09-28",
            cumulative=4000,
            baseline=None,
        )
        assert second["monthly_entry"]["baseline_entry_id"] == first["monthly_entry"]["id"]

        with pytest.raises(SettlementConflictError) as referenced:
            legacy.void_bill(
                1,
                first["bill"]["id"],
                bill_revision=first["bill"]["revision"],
                reason="不应作废",
            )
        assert referenced.value.code == "monthly_baseline_in_use"

        with pytest.raises(sqlite3.IntegrityError, match="monthly_baseline_in_use"):
            db.conn.execute(
                "UPDATE settlement_bills SET status='void' WHERE id=?",
                (first["bill"]["id"],),
            )
        db.conn.rollback()
        assert legacy.get_bill(1, first["bill"]["id"])["status"] == "confirmed"
    finally:
        db.close()


def test_preview_token_detects_input_and_source_changes_without_partial_bill_write():
    db, _, _, _, monthly, _ = build_stack(today=date(2026, 9, 22))
    try:
        add_order(db, "changing", 10000, when="2026-09-18 12:00:00")
        preview_value = monthly_preview(monthly, cumulative=2000, baseline=1000)
        with pytest.raises(SettlementConflictError) as input_changed:
            monthly_confirm(
                monthly,
                preview_value,
                idem="changed-input",
                cumulative=2001,
                baseline=1000,
            )
        assert input_changed.value.code == "preview_input_changed"

        db.conn.execute("UPDATE orders SET paid_amount_fen=11000 WHERE order_id='changing'")
        db.conn.commit()
        with pytest.raises(SettlementConflictError) as source_changed:
            monthly_confirm(
                monthly,
                preview_value,
                idem="changed-source",
                cumulative=2000,
                baseline=1000,
            )
        assert source_changed.value.code == "source_changed"
        assert db.conn.execute("SELECT COUNT(*) FROM settlement_bills").fetchone()[0] == 0
        assert db.conn.execute("SELECT COUNT(*) FROM settlement_monthly_entries").fetchone()[0] == 0
    finally:
        db.close()


def test_active_monthly_preview_blocks_legacy_draft_before_first_monthly_entry():
    db, _, _, legacy, monthly, _ = build_stack(today=date(2026, 9, 22))
    try:
        add_order(db, "race", 10000, when="2026-09-18 12:00:00")
        monthly_value = monthly_preview(monthly, cumulative=1000, baseline=1000)
        assert monthly_value["confirmation_token"]
        legacy_value = legacy.preview(
            1,
            "a",
            period_start="2026-09-15",
            exclusion={"mode": "none"},
            polish_fee_cents=0,
            polish_fee_note="",
        )
        with pytest.raises(SettlementConflictError) as guarded:
            legacy.create_draft(
                1,
                "a",
                period_start="2026-09-15",
                exclusion={"mode": "none"},
                polish_fee_cents=0,
                polish_fee_note="",
                source_revision=legacy_value["source"]["source_revision"],
                source_fingerprint=legacy_value["source"]["source_fingerprint"],
            )
        assert guarded.value.code == "monthly_preview_active"
        assert db.conn.execute("SELECT COUNT(*) FROM settlement_bills").fetchone()[0] == 0
    finally:
        db.close()


def test_baseline_change_after_preview_returns_409_semantics_and_writes_no_next_bill():
    db, current_day, clock, legacy, monthly, _ = build_stack(today=date(2026, 9, 22))
    try:
        first_preview = monthly_preview(monthly, cumulative=1000, baseline=1000)
        first = monthly_confirm(monthly, first_preview, idem="baseline-first", cumulative=1000, baseline=1000)
        current_day.value = date(2026, 9, 29)
        clock.value += 10
        second_preview = monthly_preview(
            monthly,
            start="2026-09-22",
            cutoff="2026-09-28",
            cumulative=1000,
            baseline=None,
        )
        assert second_preview["confirmation_token"]

        voided = legacy.void_bill(
            1,
            first["bill"]["id"],
            bill_revision=first["bill"]["revision"],
            reason="确认第二期前发现首期错误",
        )
        assert voided["status"] == "void"
        with pytest.raises(SettlementConflictError) as changed:
            monthly_confirm(
                monthly,
                second_preview,
                idem="baseline-second",
                start="2026-09-22",
                cutoff="2026-09-28",
                cumulative=1000,
                baseline=None,
            )
        assert changed.value.code == "baseline_changed"
        assert db.conn.execute("SELECT COUNT(*) FROM settlement_bills WHERE status='confirmed'").fetchone()[0] == 0
        assert db.conn.execute("SELECT COUNT(*) FROM settlement_monthly_entries").fetchone()[0] == 1
    finally:
        db.close()


def test_backfilled_previous_period_must_reconcile_with_manual_opening_baseline():
    db, _, clock, _, monthly, _ = build_stack(today=date(2026, 9, 22))
    try:
        opening_preview = monthly_preview(monthly, cumulative=1000, baseline=1000)
        opening = monthly_confirm(monthly, opening_preview, idem="opening", cumulative=1000, baseline=1000)
        assert opening["monthly_entry"]["baseline_kind"] == "manual_override"

        # Simulate a later historical-boundary correction/import.  Public schedule
        # editing remains locked after a bill; this direct fixture change exercises
        # the invariant that protects already-confirmed downstream polish math.
        db.conn.execute(
            "UPDATE settlement_account_schedules SET anchor_date='2026-09-08' WHERE owner_user_id=1 AND account_id='a'"
        )
        db.conn.execute(
            "UPDATE settlement_account_config_versions SET effective_period_start='2026-09-08' "
            "WHERE owner_user_id=1 AND account_id='a' AND effective_period_start='2026-09-15'"
        )
        db.conn.commit()
        add_order(db, "backfill-order", 10000, when="2026-09-10 12:00:00")
        clock.value += 10

        mismatch = monthly_preview(
            monthly,
            start="2026-09-08",
            cutoff="2026-09-14",
            cumulative=900,
            baseline=500,
        )
        assert mismatch["confirmation_token"] is None
        assert "baseline_reconciliation_conflict" in {
            item["code"] for item in mismatch["preview"]["blockers"]
        }

        clock.value += 10
        reconciled_preview = monthly_preview(
            monthly,
            start="2026-09-08",
            cutoff="2026-09-14",
            cumulative=1000,
            baseline=500,
        )
        assert reconciled_preview["confirmation_token"]
        reconciled = monthly_confirm(
            monthly,
            reconciled_preview,
            idem="backfill-08",
            start="2026-09-08",
            cutoff="2026-09-14",
            cumulative=1000,
            baseline=500,
        )
        assert reconciled["monthly_entry"]["polish_fee_cents"] == 500
        assert reconciled["monthly_entry"]["polish_fee_cents"] + opening["monthly_entry"]["polish_fee_cents"] == 500
        assert 1000 - 500 == 500
    finally:
        db.close()


def test_month_end_assignment_rule_and_exclusions_switch_at_october_first_and_short_period_keeps_tiers():
    db, current_day, clock, legacy, monthly, rule = build_stack(today=date(2026, 9, 22))
    try:
        first_preview = monthly_preview(monthly, cumulative=500, baseline=500)
        monthly_confirm(monthly, first_preview, idem="chain-15", cumulative=500, baseline=500)

        current_day.value = date(2026, 9, 29)
        clock.value += 10
        second_preview = monthly_preview(
            monthly,
            start="2026-09-22",
            cutoff="2026-09-28",
            cumulative=500,
            baseline=None,
        )
        monthly_confirm(
            monthly,
            second_preview,
            idem="chain-22",
            start="2026-09-22",
            cutoff="2026-09-28",
            cumulative=500,
            baseline=None,
        )

        current_day.value = date(2026, 9, 30)
        clock.value += 10
        account = legacy.get_account(1, "a")
        assert account["current_period"] == {"period_start": "2026-09-29", "period_end": "2026-10-01"}
        edited = legacy.set_assignment(
            1,
            "a",
            partner="伙伴十月",
            rule_template_id=rule["id"],
            fixed_exclusions={"item_ids": ["oct-excluded"], "order_ids": []},
            expected_revision=account["schedule"]["revision"],
        )
        assert edited["assignment"]["pending_assignment"]["effective_period_start"] == "2026-10-01"
        assert edited["assignment"]["pending_assignment"]["partner"] == "伙伴十月"

        updated_rule = legacy.update_rule(
            1,
            rule["id"],
            name="十月五五",
            tiers=[{"up_to_cents": None, "owner_bps": 5000, "partner_bps": 5000}],
            expected_revision=rule["revision"],
        )
        assert updated_rule["latest_version"] == 2
        config = legacy._read(
            lambda cursor: legacy._config_for_period(cursor, 1, "a", date(2026, 10, 1))
        )
        assert config["effective_period_start"] == "2026-10-01"
        assert config["partner_name"] == "伙伴十月"
        assert json.loads(config["fixed_exclusions_json"])["item_ids"] == ["oct-excluded"]
        assert int(config["rule_version_id"]) != int(
            legacy._read(lambda cursor: legacy._config_for_period(cursor, 1, "a", date(2026, 9, 29)))[
                "rule_version_id"
            ]
        )

        add_order(db, "short-month-end", 150000, when="2026-09-30 12:00:00")
        current_day.value = date(2026, 10, 1)
        clock.value += 10
        month_end_preview = monthly_preview(
            monthly,
            start="2026-09-29",
            cutoff="2026-09-30",
            cumulative=500,
            baseline=None,
        )
        assert month_end_preview["preview"]["gross_revenue_cents"] == 150000
        # The 2-day 29–30 period still uses the full 100000-cent first tier.
        assert month_end_preview["preview"]["owner_share_cents"] == 55000
        assert [row["amount_cents"] for row in month_end_preview["preview"]["tier_breakdown"]] == [100000, 50000]
        month_end = monthly_confirm(
            monthly,
            month_end_preview,
            idem="chain-29",
            start="2026-09-29",
            cutoff="2026-09-30",
            cumulative=500,
            baseline=None,
        )

        # The following month starts a new cumulative ledger at zero.  Its entry
        # must not become a baseline dependency of the previous month's 29-EOM
        # bill, so the old month-end bill can still be voided and rebuilt.
        current_day.value = date(2026, 10, 8)
        clock.value += 10
        october_preview = monthly_preview(
            monthly,
            start="2026-10-01",
            cutoff="2026-10-07",
            cumulative=0,
            baseline=None,
        )
        october = monthly_confirm(
            monthly,
            october_preview,
            idem="oct-01",
            start="2026-10-01",
            cutoff="2026-10-07",
            cumulative=0,
            baseline=None,
        )
        assert october["monthly_entry"]["baseline_kind"] == "month_start_zero"
        assert october["monthly_entry"]["baseline_entry_id"] is None

        voided = legacy.void_bill(
            1,
            month_end["bill"]["id"],
            bill_revision=month_end["bill"]["revision"],
            reason="月底核对后重建",
        )
        assert voided["status"] == "void"
        with pytest.raises(SettlementConflictError) as old_idem:
            monthly_confirm(
                monthly,
                month_end_preview,
                idem="chain-29",
                start="2026-09-29",
                cutoff="2026-09-30",
                cumulative=500,
                baseline=None,
            )
        assert old_idem.value.code == "idempotency_target_void"

        clock.value += 10
        rebuild_preview = monthly_preview(
            monthly,
            start="2026-09-29",
            cutoff="2026-09-30",
            cumulative=500,
            baseline=None,
        )
        assert rebuild_preview["confirmation_token"]
        rebuild = monthly_confirm(
            monthly,
            rebuild_preview,
            idem="chain-29-rebuild",
            start="2026-09-29",
            cutoff="2026-09-30",
            cumulative=500,
            baseline=None,
        )
        assert rebuild["monthly_entry"]["version"] == 2
        assert rebuild["bill"]["replaces_bill_id"] == month_end["bill"]["id"]
    finally:
        db.close()


def test_noncanonical_legacy_anchor_blocks_fixed_period_transition_instead_of_dropping_tail():
    db, _, _, _, monthly, _ = build_stack(anchor="2026-09-10", today=date(2026, 9, 22))
    try:
        value = monthly_preview(monthly, cumulative=2000, baseline=1000)
        assert value["confirmation_token"] is None
        assert "legacy_transition_conflict" in {item["code"] for item in value["preview"]["blockers"]}
    finally:
        db.close()


def test_monthly_api_routes_and_strict_integer_input():
    db, _, _, _, _, _ = build_stack(today=date(2026, 9, 16))
    app = FastAPI()
    router = APIRouter()

    def auth(x_owner: str = Header(default="1")):
        return {"user_id": int(x_owner)}

    install_settlement_api(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)
    try:
        workspace = client.get("/api/settlements/monthly/workspace", headers={"x-owner": "1"})
        assert workspace.status_code == 200
        assert workspace.json()["period"]["period_start"] == "2026-09-15"
        assert row_for(workspace.json())["preview"]["partner"] == "伙伴甲"

        invalid = client.post(
            "/api/settlements/monthly/preview",
            headers={"x-owner": "1"},
            json={
                "account_id": "a",
                "period_start": "2026-09-15",
                "cutoff_date": "2026-09-21",
                "polish_cumulative_cents": 2300.0,
                "baseline_override_cents": 1200,
                "exclusion": {"mode": "none"},
            },
        )
        assert invalid.status_code == 422

        preview_response = client.post(
            "/api/settlements/monthly/preview",
            headers={"x-owner": "1"},
            json={
                "account_id": "a",
                "period_start": "2026-09-15",
                "cutoff_date": "2026-09-21",
                "polish_cumulative_cents": 2300,
                "baseline_override_cents": 1200,
                "exclusion": {"mode": "none"},
            },
        )
        assert preview_response.status_code == 200
        assert preview_response.json()["preview"]["polish_fee_cents"] == 1100
        assert preview_response.json()["confirmation_token"] is None
    finally:
        client.close()
        db.close()


def test_legacy_history_get_and_list_include_frozen_monthly_metadata():
    db, _, _, _, _, _ = build_stack(anchor="2026-01-15", today=date(2026, 9, 16))
    add_order(db, "historical-monthly", 10000, when="2026-01-18 12:00:00")
    app = FastAPI()
    router = APIRouter()

    def auth(x_owner: str = Header(default="1")):
        return {"user_id": int(x_owner)}

    install_settlement_api(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)
    try:
        body = {
            "account_id": "a",
            "period_start": "2026-01-15",
            "cutoff_date": "2026-01-21",
            "polish_cumulative_cents": 1000,
            "baseline_override_cents": 1000,
            "exclusion": {"mode": "none"},
        }
        preview_response = client.post(
            "/api/settlements/monthly/preview",
            headers={"x-owner": "1"},
            json=body,
        )
        assert preview_response.status_code == 200
        token = preview_response.json()["confirmation_token"]
        assert token
        confirm_response = client.post(
            "/api/settlements/monthly/confirm",
            headers={"x-owner": "1"},
            json={**body, "confirmation_token": token, "idempotency_key": "history-monthly"},
        )
        assert confirm_response.status_code == 200
        confirmed = confirm_response.json()
        bill_id = confirmed["bill"]["id"]
        entry_id = confirmed["monthly_entry"]["id"]

        detail = client.get(f"/api/settlements/periods/{bill_id}", headers={"x-owner": "1"})
        assert detail.status_code == 200
        detail_bill = detail.json()["bill"]
        assert detail_bill["monthly"]["id"] == entry_id
        assert detail_bill["monthly"]["bill_id"] == bill_id
        assert detail_bill["monthly"]["period_end"] == "2026-01-21"
        assert detail_bill["monthly"]["polish_cumulative_cents"] == 1000
        assert detail_bill["monthly"]["polish_baseline_cents"] == 1000

        history = client.get(
            "/api/settlements/periods",
            headers={"x-owner": "1"},
            params={"account_id": "a"},
        )
        assert history.status_code == 200
        items = history.json()["items"]
        assert len(items) == 1
        assert items[0]["monthly"] == detail_bill["monthly"]
    finally:
        client.close()
        db.close()
