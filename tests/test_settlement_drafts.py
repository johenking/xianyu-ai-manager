"""Synthetic-only cloud draft contract tests; never import DBManager or use live data."""
from copy import deepcopy
from datetime import date
import json
import sqlite3
import threading

import pytest
from fastapi import APIRouter, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from services.settlement import SettlementConflictError, SettlementValidationError
from services.settlement_drafts import MonthlyDraftService
from settlement_api import install
from test_settlement_monthly import build_stack, add_order, monthly_preview


def data(value="300"):
    return dict(cumulative=value, baselineOverride="200", exclusionMode="none", manualAmount="", manualNote="", itemIds=[], orderIds=[])


@pytest.fixture
def stack():
    db, today, clock, legacy, monthly, rule = build_stack()
    db.conn.execute("CREATE TABLE user_settings(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, description TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id,key))")
    db.conn.commit()
    yield db, today, clock, legacy, monthly, MonthlyDraftService(db)
    db.close()


def save(service, *, owner=1, account="a", start="2026-09-15", cutoff="2026-09-21", revision=0, save_id="save-a", value="300", payload=None):
    return service.save(owner, account, period_start=start, cutoff_date=cutoff, expected_revision=revision, save_id=save_id, data=payload or data(value))


def ledger(db):
    return {table: db.conn.execute(f'SELECT * FROM {table}').fetchall() for table in ["settlement_bills", "settlement_receipts", "settlement_monthly_entries", "settlement_monthly_previews"]}


def test_save_survives_new_service_and_is_not_financial_write(stack):
    db, _, _, _, _, service = stack
    before = ledger(db)
    result = save(service)
    assert result["draft"]["revision"] == 1
    assert MonthlyDraftService(db).list(1, "2026-09-15")["items"][0]["data"]["cumulative"] == "300"
    assert ledger(db) == before


def test_saved_draft_is_not_an_automatic_baseline(stack):
    db, _, _, _, monthly, service = stack
    save(service)
    result = service.list(1, "2026-09-22")
    assert result["pending_previous"] == [{"account_id": "a", "cutoff_date": "2026-09-21", "cumulative": "300"}]
    baseline = monthly._baseline(db.conn.cursor(), 1, "a", monthly._period("2026-09-22"), None)
    assert baseline["baseline_cents"] is None
    assert baseline["needs_override"] is True


def test_period_and_account_keys_are_independent(stack):
    service = stack[-1]
    save(service)
    save(service, account="b", value="40", save_id="b")
    save(service, start="2026-09-22", cutoff="2026-09-28", value="450", save_id="next")
    assert len(service.list(1, "2026-09-15")["items"]) == 2
    assert service.list(1, "2026-09-22")["items"][0]["data"]["cumulative"] == "450"


def test_other_owner_read_and_write_are_isolated(stack):
    service = stack[-1]
    save(service)
    assert service.list(2, "2026-09-15")["items"] == []
    with pytest.raises(Exception) as error:
        save(service, owner=2)
    assert error.value.code == "account_not_owned"


def test_removed_or_transferred_account_is_not_readable_or_writable(stack):
    db, *_, service = stack
    save(service)
    db.conn.execute("UPDATE cookies SET user_id=2 WHERE id='a'"); db.conn.commit()
    assert service.list(1, "2026-09-15")["items"] == []
    assert service.list(2, "2026-09-15")["items"] == []
    with pytest.raises(Exception): save(service, revision=1)


def test_stale_device_cannot_overwrite_cloud(stack):
    service = stack[-1]
    save(service)
    with pytest.raises(SettlementConflictError) as error:
        save(service, value="999", save_id="stale")
    assert error.value.code == "draft_revision_conflict"
    assert service.list(1, "2026-09-15")["items"][0]["data"]["cumulative"] == "300"
    assert save(service, revision=1, value="350", save_id="new")["draft"]["revision"] == 2


def test_identical_request_replays_without_new_revision(stack):
    service = stack[-1]
    first = save(service)
    assert save(service) == {"draft": first["draft"], "replayed": True}
    with pytest.raises(SettlementConflictError) as error: save(service, value="400")
    assert error.value.code == "draft_idempotency_conflict"


def test_invalid_money_is_retained_but_not_confirmed(stack):
    db, *_, service = stack
    before = ledger(db)
    payload = data("not-a-number"); payload.update(manualNote="核对中", itemIds=["x", "x"])
    assert save(service, payload=payload)["draft"]["data"] == payload
    assert ledger(db) == before


@pytest.mark.parametrize("kwargs", [{"cutoff":"2026-09-20"}, {"start":"2026-09-16"}, {"revision":True}, {"revision":-1}, {"payload":{**data(), "manualNote":"x"*1001}}, {"payload":{**data(), "itemIds":["x"*181]}}])
def test_rejects_invalid_scope_revision_and_payload(stack, kwargs):
    with pytest.raises(SettlementValidationError): save(stack[-1], **kwargs)
    assert stack[0].conn.execute('SELECT count(*) FROM user_settings').fetchone()[0] == 0


def test_confirmed_21_baseline_flows_to_28_without_receipt(stack):
    db, today, clock, _, monthly, service = stack
    save(service)
    add_order(db, "order-a", 100000, when="2026-09-20 12:00:00")
    response = monthly_preview(monthly, cumulative=30000, baseline=20000)
    monthly.confirm(1, account_id="a", period_start="2026-09-15", cutoff_date="2026-09-21", polish_cumulative_cents=30000, baseline_override_cents=20000, exclusion=None, confirmation_token=response["confirmation_token"], idempotency_key="confirm-a")
    with pytest.raises(SettlementConflictError) as error: save(service, revision=1, value="301", save_id="late")
    assert error.value.code == "draft_period_locked"
    assert service.list(1, "2026-09-15")["items"] == []
    assert service.list(1, "2026-09-22")["pending_previous"] == []
    today.value = date(2026, 9, 29); clock.value += 1
    add_order(db, "order-b", 100000, when="2026-09-26 12:00:00")
    save(service, start="2026-09-22", cutoff="2026-09-28", value="450", save_id="next")
    preview = monthly_preview(monthly, start="2026-09-22", cutoff="2026-09-28", cumulative=45000, baseline=None)
    assert preview["preview"]["polish"]["baseline_cents"] == 30000
    assert preview["preview"]["polish"]["fee_cents"] == 15000
    assert db.conn.execute('SELECT count(*) FROM settlement_receipts').fetchone()[0] == 0
    assert monthly._baseline(db.conn.cursor(), 1, "a", monthly._period("2026-10-01"), None)["baseline_cents"] == 0


def test_two_concurrent_saves_have_one_winner(stack):
    service = stack[-1]
    results = []
    def work(value):
        try: results.append(save(service, value=value, save_id=value)["draft"]["revision"])
        except SettlementConflictError as error: results.append(error.code)
    threads = [threading.Thread(target=work, args=(v,)) for v in ("300", "400")]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert sorted(map(str, results)) == ["1", "draft_revision_conflict"]


def test_api_tenant_validation_cache_and_idempotency(stack):
    db = stack[0]; app = FastAPI(); router = APIRouter()
    def auth(x_test_user: str = Header(default="")):
        if not x_test_user: raise HTTPException(401)
        return {"user_id": int(x_test_user), "is_admin": True}
    install(router, auth, lambda: db); app.include_router(router)
    with TestClient(app) as client:
        url = '/api/settlements/monthly/drafts/a'
        payload = dict(period_start="2026-09-15", cutoff_date="2026-09-21", expected_revision=0, save_id="api", data=data())
        assert client.put(url, json=payload).status_code == 401
        assert client.put(url, json=payload, headers={"x-test-user":"2"}).status_code == 404
        response = client.put(url, json=payload, headers={"x-test-user":"1"})
        assert response.status_code == 200
        assert response.headers['cache-control'] == 'private, no-store'
        assert client.put(url, json=payload, headers={"x-test-user":"1"}).json()["replayed"] is True
        assert client.put(url, json={**payload, "owner_user_id":2}, headers={"x-test-user":"1"}).status_code == 422
        assert client.put(url, json={**payload, "expected_revision":True}, headers={"x-test-user":"1"}).status_code == 422
        response = client.get('/api/settlements/monthly/drafts?period_start=2026-09-15', headers={"x-test-user":"1"})
        assert response.status_code == 200 and len(response.json()['items']) == 1
        assert response.headers['cache-control'] == 'private, no-store'
