"""Cloud-only working copies, not bills, previews, baselines or receipts.

Reuse user_settings and SettlementService's tenant checks/BEGIN IMMEDIATE.
A per-account, per-period revision prevents lost updates between devices.
No import-time database access, schema migration or financial write.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from services.settlement import SettlementConflictError, SettlementSchemaError, SettlementValidationError
from services.settlement_monthly import MonthlySettlementService, _period_before

_PREFIX = "settlement_monthly_draft:v1:"
_FIELDS = {"cumulative", "baselineOverride", "exclusionMode", "manualAmount", "manualNote", "itemIds", "orderIds"}


def normalize_draft(value: Any) -> dict:
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise SettlementValidationError("填写内容格式不完整", code="draft_input_invalid")
    result = {}
    for key in ("cumulative", "baselineOverride", "manualAmount", "manualNote", "exclusionMode"):
        limit = 1000 if key == "manualNote" else 40
        if not isinstance(value[key], str) or len(value[key]) > limit:
            raise SettlementValidationError("填写内容长度或类型不正确", code="draft_input_invalid")
        result[key] = value[key]
    if result["exclusionMode"] not in ("none", "auto", "manual"):
        raise SettlementValidationError("排除方式不正确", code="draft_input_invalid")
    for key in ("itemIds", "orderIds"):
        values = value[key]
        if not isinstance(values, list) or len(values) > 1000 or any(
            not isinstance(item, str) or not item or len(item) > 180 for item in values
        ):
            raise SettlementValidationError("排除项格式不正确", code="draft_input_invalid")
        result[key] = list(values)
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 131072:
        raise SettlementValidationError("填写内容过大", code="draft_input_invalid")
    # Partial/invalid money strings are deliberately retained. Only monthly
    # preview/confirm may convert them to money and produce a financial effect.
    return result


class MonthlyDraftService:
    def __init__(self, db: Any):
        self.monthly = MonthlySettlementService(db)
        self.base = self.monthly.base

    @staticmethod
    def key(account_id: str, period_start: str) -> str:
        digest = hashlib.sha256(account_id.encode("utf-8")).hexdigest()
        return f"{_PREFIX}{period_start}:{digest}"

    @staticmethod
    def _ensure(cursor: Any) -> None:
        if not cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_settings'").fetchone():
            raise SettlementSchemaError("云端填写存储尚不可用")

    def _record(self, cursor: Any, owner: int, account: str, start: str) -> dict | None:
        row = cursor.execute("SELECT value FROM user_settings WHERE user_id=? AND key=?", (owner, self.key(account, start))).fetchone()
        if row is None:
            return None
        try:
            item = json.loads(row[0])
            if (item["version"] != 1 or item["owner_user_id"] != owner or item["account_id"] != account
                    or item["period_start"] != start or type(item["revision"]) is not int or item["revision"] < 1):
                raise ValueError("invalid scope")
            item["data"] = normalize_draft(item["data"])
            return item
        except (KeyError, TypeError, ValueError, SettlementValidationError) as exc:
            raise SettlementConflictError("云端填写记录异常，已停止覆盖，请联系管理员核查", code="draft_record_invalid") from exc

    @staticmethod
    def _locked(cursor: Any, owner: int, account: str, start: str) -> bool:
        return cursor.execute(
            "SELECT 1 FROM settlement_bills WHERE owner_user_id=? AND account_id=? AND period_start=? AND status<>'void' LIMIT 1",
            (owner, account, start),
        ).fetchone() is not None

    def list(self, owner: int, period_start: str) -> dict:
        period = self.monthly._period(period_start)
        start = period["start"].isoformat()
        previous = _period_before(period["start"])

        def operation(cursor: Any) -> dict:
            self._ensure(cursor)
            accounts = [str(row[0]) for row in cursor.execute("SELECT id FROM cookies WHERE user_id=?", (owner,)).fetchall()]
            items, pending_previous = [], []
            for account in accounts:
                record = self._record(cursor, owner, account, start)
                if record and not self._locked(cursor, owner, account, start):
                    items.append(record)
                if previous["month"] == period["month"] and not self.monthly._active_monthly_entry(cursor, owner, account, previous["start"]):
                    prior = self._record(cursor, owner, account, previous["start"].isoformat())
                    if prior and prior["data"]["cumulative"].strip():
                        pending_previous.append({"account_id": account, "cutoff_date": prior["cutoff_date"], "cumulative": prior["data"]["cumulative"]})
            return {"owner_user_id": owner, "period_start": start, "items": items, "pending_previous": pending_previous}

        return self.base._read(operation)

    def save(self, owner: int, account_id: str, *, period_start: str, cutoff_date: str,
             expected_revision: int, save_id: str, data: Mapping[str, Any]) -> dict:
        period = self.monthly._period(period_start)
        start = period["start"].isoformat()
        if cutoff_date != period["inclusive_end"].isoformat():
            raise SettlementValidationError("累计截止日与账期不一致", code="cutoff_mismatch")
        if type(expected_revision) is not int or not 0 <= expected_revision <= 9007199254740990:
            raise SettlementValidationError("填写版本不正确", code="draft_input_invalid")
        if not isinstance(save_id, str) or not 1 <= len(save_id) <= 160:
            raise SettlementValidationError("保存请求标识不正确", code="draft_input_invalid")
        normalized = normalize_draft(data)

        def operation(cursor: Any) -> dict:
            self._ensure(cursor)
            account = self.base._require_account(cursor, owner, account_id)["account_id"]
            if self._locked(cursor, owner, account, start):
                raise SettlementConflictError("该期已有正式账单，请刷新查看；不能用填写覆盖账单", code="draft_period_locked")
            old = self._record(cursor, owner, account, start)
            revision = old["revision"] if old else 0
            if old and old.get("save_id") == save_id:
                if old["data"] != normalized or old.get("previous_revision") != expected_revision:
                    raise SettlementConflictError("同一保存请求的内容发生变化", code="draft_idempotency_conflict")
                return {"draft": old, "replayed": True}
            if revision != expected_revision:
                raise SettlementConflictError("另一设备已更新填写内容，请选择云端记录或保留本机填写后重试", code="draft_revision_conflict")
            record = {"version": 1, "owner_user_id": owner, "account_id": account, "period_start": start,
                      "cutoff_date": cutoff_date, "revision": revision + 1, "previous_revision": revision,
                      "save_id": save_id, "updated_at": float(self.base.clock()), "data": normalized}
            payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            cursor.execute(
                'INSERT INTO user_settings(user_id,key,value,description) VALUES(?,?,?,?) '
                'ON CONFLICT(user_id,key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP',
                (owner, self.key(account, start), payload, "结算云端未确认填写（不是账单或收款）"),
            )
            return {"draft": record, "replayed": False}

        return self.base._write(operation)
