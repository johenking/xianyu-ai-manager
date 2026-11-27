"""Fixed intra-month settlement periods layered on the existing settlement ledger.

The monthly service intentionally reuses ``SettlementService`` for tenant checks,
order-source snapshots, exclusions, tier math, bill payloads and transaction
ownership.  This module only adds the fixed calendar periods, cumulative polish
readings, baseline lineage and preview/confirm concurrency contract.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
import hashlib
import secrets
from typing import Any, Callable, Dict, List, Mapping, Optional

from services.settlement import (
    SettlementConflictError,
    SettlementSchemaError,
    SettlementService,
    SettlementValidationError,
    _MAX_MONEY_CENTS,
    _canonical_json,
    _normalize_text,
    _now_epoch,
    _parse_date,
)


_MONTHLY_START_DAYS = (1, 8, 15, 22, 29)
_PREVIEW_TTL_SECONDS = 24 * 60 * 60


def install_schema(cursor: Any, _db_path: str = "") -> None:
    """Install additive monthly-settlement tables using cursor.execute only."""

    statements = (
        """
        CREATE TABLE IF NOT EXISTS settlement_monthly_previews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT NOT NULL UNIQUE,
            owner_user_id INTEGER NOT NULL,
            account_id TEXT NOT NULL,
            period_start TEXT NOT NULL,
            period_end_exclusive TEXT NOT NULL,
            cutoff_date TEXT NOT NULL,
            polish_cumulative_cents INTEGER NOT NULL CHECK(polish_cumulative_cents >= 0),
            baseline_override_cents INTEGER,
            baseline_kind TEXT NOT NULL,
            baseline_cents INTEGER NOT NULL CHECK(baseline_cents >= 0),
            baseline_entry_id INTEGER,
            input_fingerprint TEXT NOT NULL,
            result_fingerprint TEXT NOT NULL,
            source_revision TEXT NOT NULL,
            source_fingerprint TEXT NOT NULL,
            request_json TEXT NOT NULL,
            preview_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            consumed_at REAL,
            consumed_entry_id INTEGER,
            FOREIGN KEY(baseline_entry_id) REFERENCES settlement_monthly_entries(id) ON DELETE RESTRICT,
            FOREIGN KEY(consumed_entry_id) REFERENCES settlement_monthly_entries(id) ON DELETE RESTRICT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_settlement_monthly_previews_owner_period "
        "ON settlement_monthly_previews(owner_user_id, account_id, period_start, expires_at)",
        """
        CREATE TABLE IF NOT EXISTS settlement_monthly_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            account_id TEXT NOT NULL,
            period_start TEXT NOT NULL,
            period_end_exclusive TEXT NOT NULL,
            cutoff_date TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version > 0),
            bill_id INTEGER NOT NULL,
            preview_id INTEGER NOT NULL,
            polish_cumulative_cents INTEGER NOT NULL CHECK(polish_cumulative_cents >= 0),
            polish_baseline_cents INTEGER NOT NULL CHECK(polish_baseline_cents >= 0),
            polish_fee_cents INTEGER NOT NULL CHECK(polish_fee_cents >= 0),
            baseline_kind TEXT NOT NULL CHECK(baseline_kind IN ('month_start_zero','prior_confirmed','manual_override')),
            baseline_entry_id INTEGER,
            input_fingerprint TEXT NOT NULL,
            result_fingerprint TEXT NOT NULL,
            confirmation_request_fingerprint TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            confirmed_at REAL NOT NULL,
            UNIQUE(owner_user_id, account_id, period_start, version),
            UNIQUE(owner_user_id, bill_id),
            UNIQUE(owner_user_id, preview_id),
            UNIQUE(owner_user_id, idempotency_key),
            FOREIGN KEY(bill_id) REFERENCES settlement_bills(id) ON DELETE RESTRICT,
            FOREIGN KEY(preview_id) REFERENCES settlement_monthly_previews(id) ON DELETE RESTRICT,
            FOREIGN KEY(baseline_entry_id) REFERENCES settlement_monthly_entries(id) ON DELETE RESTRICT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_settlement_monthly_entries_period "
        "ON settlement_monthly_entries(owner_user_id, account_id, period_start, version DESC)",
        "CREATE INDEX IF NOT EXISTS idx_settlement_monthly_entries_baseline "
        "ON settlement_monthly_entries(owner_user_id, baseline_entry_id)",
        """
        CREATE TRIGGER IF NOT EXISTS trg_settlement_monthly_baseline_void_guard
        BEFORE UPDATE OF status ON settlement_bills
        WHEN OLD.status <> 'void' AND NEW.status = 'void'
         AND EXISTS (
            SELECT 1
            FROM settlement_monthly_entries AS source
            JOIN settlement_monthly_entries AS downstream
              ON downstream.owner_user_id = source.owner_user_id
             AND downstream.baseline_entry_id = source.id
            JOIN settlement_bills AS downstream_bill
              ON downstream_bill.id = downstream.bill_id
             AND downstream_bill.owner_user_id = downstream.owner_user_id
            WHERE source.owner_user_id = OLD.owner_user_id
              AND source.bill_id = OLD.id
              AND downstream_bill.status = 'confirmed'
         )
        BEGIN
            SELECT RAISE(ABORT, 'monthly_baseline_in_use');
        END
        """,
    )
    # SQLite accepts a foreign-key reference to a table created later in the same
    # migration.  Keep the preview table first so a failed deployment never sees
    # an entry table without the token ledger that confirms it.
    for statement in statements:
        cursor.execute(statement)


def migrate(cursor: Any, db_path: str = "") -> None:
    install_schema(cursor, db_path)


def _strict_money(value: Any, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettlementValidationError(f"{field} 必须是整数分")
    if value < 0:
        raise SettlementValidationError(f"{field} 不能小于 0")
    if value > _MAX_MONEY_CENTS:
        raise SettlementValidationError(f"{field} 不能大于 {_MAX_MONEY_CENTS}")
    return int(value)


def _fingerprint(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _month_end(point: date) -> date:
    return date(point.year, point.month, calendar.monthrange(point.year, point.month)[1])


def _is_fixed_start(point: date) -> bool:
    return point.day in _MONTHLY_START_DAYS and point <= _month_end(point)


def _period_from_start(start: date) -> Dict[str, Any]:
    if not _is_fixed_start(start):
        raise SettlementValidationError(
            "period_start 必须是当月有效的 1、8、15、22 或 29 日",
            code="monthly_period_invalid",
        )
    month_end = _month_end(start)
    inclusive_end = min(start + timedelta(days=6), month_end)
    slot = _MONTHLY_START_DAYS.index(start.day) + 1
    return {
        "start": start,
        "inclusive_end": inclusive_end,
        "exclusive_end": inclusive_end + timedelta(days=1),
        "slot": slot,
        "month": f"{start.year:04d}-{start.month:02d}",
    }


def _period_for_day(point: date) -> Dict[str, Any]:
    if point.day <= 7:
        start_day = 1
    elif point.day <= 14:
        start_day = 8
    elif point.day <= 21:
        start_day = 15
    elif point.day <= 28:
        start_day = 22
    else:
        start_day = 29
    return _period_from_start(date(point.year, point.month, start_day))


def _period_before(start: date) -> Dict[str, Any]:
    return _period_for_day(start - timedelta(days=1))


def _period_after(start: date) -> Dict[str, Any]:
    period = _period_from_start(start)
    return _period_for_day(period["inclusive_end"] + timedelta(days=1))


class MonthlySettlementService:
    def __init__(
        self,
        db: Any,
        *,
        today_provider: Callable[[], date] = date.today,
        clock: Callable[[], float] = _now_epoch,
        token_factory: Callable[[], str] = lambda: secrets.token_urlsafe(32),
    ) -> None:
        self.db = db
        self.today_provider = today_provider
        self.clock = clock
        self.token_factory = token_factory
        self.base = SettlementService(db, today_provider=today_provider, clock=clock)

    def _ensure_schema(self, cursor: Any) -> None:
        names = {
            str(row[0])
            for row in cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('settlement_monthly_previews','settlement_monthly_entries')"
            ).fetchall()
        }
        if names != {"settlement_monthly_previews", "settlement_monthly_entries"}:
            raise SettlementSchemaError("月内结算数据库迁移尚未安装")

    @staticmethod
    def _row(cursor: Any, row: Any) -> Dict[str, Any]:
        return dict(zip([column[0] for column in cursor.description], row))

    def _period(self, period_start: str) -> Dict[str, Any]:
        start = _parse_date(period_start, field="period_start")
        return _period_from_start(start)

    def _period_payload(self, period: Mapping[str, Any]) -> Dict[str, Any]:
        today = self.today_provider()
        finished = period["inclusive_end"] < today
        return {
            "period_start": period["start"].isoformat(),
            "period_end": period["inclusive_end"].isoformat(),
            "cutoff_date": period["inclusive_end"].isoformat(),
            "slot": int(period["slot"]),
            "month": str(period["month"]),
            "is_finished": finished,
            "can_confirm": finished,
        }

    @staticmethod
    def _compact_period_payload(period: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "period_start": period["start"].isoformat(),
            "period_end": period["inclusive_end"].isoformat(),
            "slot": int(period["slot"]),
            "month": str(period["month"]),
        }

    def _default_period(self, cursor: Any, owner_user_id: int) -> Dict[str, Any]:
        today = self.today_provider()
        current = _period_for_day(today)
        latest_finished = _period_before(current["start"])
        rows = cursor.execute(
            "SELECT s.anchor_date FROM settlement_account_schedules AS s "
            "JOIN cookies AS c ON c.id = s.account_id "
            "WHERE s.owner_user_id = ? AND c.user_id = ? ORDER BY s.anchor_date",
            (int(owner_user_id), int(owner_user_id)),
        ).fetchall()
        anchors = []
        for row in rows:
            try:
                anchors.append(_parse_date(row[0], field="anchor_date"))
            except SettlementValidationError:
                continue
        if any(_is_fixed_start(anchor) and anchor <= latest_finished["start"] for anchor in anchors):
            return latest_finished

        # No configured account has an already-finished fixed period yet.  Show
        # the earliest fixed boundary at or after the current period that is
        # already present in the preserved schedules.  This is what keeps the
        # live 2026-09-15 anchors on 15–21 instead of inventing 8–14 history.
        future_or_current = [
            anchor for anchor in anchors
            if _is_fixed_start(anchor) and anchor >= current["start"]
        ]
        if future_or_current:
            return _period_from_start(min(future_or_current))
        return current

    def _active_monthly_entry(
        self,
        cursor: Any,
        owner_user_id: int,
        account_id: str,
        period_start: date,
    ) -> Optional[Dict[str, Any]]:
        cursor.execute(
            "SELECT me.* FROM settlement_monthly_entries AS me "
            "JOIN settlement_bills AS b ON b.id = me.bill_id AND b.owner_user_id = me.owner_user_id "
            "WHERE me.owner_user_id = ? AND me.account_id = ? AND me.period_start = ? "
            "AND b.status = 'confirmed' ORDER BY me.version DESC, me.id DESC LIMIT 1",
            (int(owner_user_id), str(account_id), period_start.isoformat()),
        )
        row = cursor.fetchone()
        return self._row(cursor, row) if row else None

    def _entry_by_id(self, cursor: Any, owner_user_id: int, entry_id: int) -> Dict[str, Any]:
        cursor.execute(
            "SELECT * FROM settlement_monthly_entries WHERE id = ? AND owner_user_id = ?",
            (int(entry_id), int(owner_user_id)),
        )
        row = cursor.fetchone()
        if not row:
            raise SettlementSchemaError("月内结算记录引用不存在")
        return self._row(cursor, row)

    def _legacy_rows(self, cursor: Any, owner_user_id: int, account_id: str) -> List[Dict[str, Any]]:
        cursor.execute(
            "SELECT b.id, b.period_start, b.period_end, b.status FROM settlement_bills AS b "
            "LEFT JOIN settlement_monthly_entries AS me "
            "ON me.owner_user_id = b.owner_user_id AND me.bill_id = b.id "
            "WHERE b.owner_user_id = ? AND b.account_id = ? AND b.status <> 'void' AND me.id IS NULL "
            "ORDER BY b.period_start, b.id",
            (int(owner_user_id), str(account_id)),
        )
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def _transition_status(
        self,
        cursor: Any,
        owner_user_id: int,
        account_id: str,
        period: Mapping[str, Any],
    ) -> Dict[str, Any]:
        schedule = self.base._schedule_row(cursor, owner_user_id, account_id)
        if not schedule:
            blocker = {"code": "account_unconfigured", "message": "请先设置账号结算起点"}
            return {"status": "blocked", "blocker": blocker}
        anchor = _parse_date(schedule["anchor_date"], field="anchor_date")
        start = period["start"]
        if start < anchor:
            blocker = {
                "code": "before_account_anchor",
                "message": f"该固定账期早于账号保留的结算起点 {anchor.isoformat()}",
            }
            return {"status": "blocked", "blocker": blocker}

        legacy = self._legacy_rows(cursor, owner_user_id, account_id)
        if any(str(row["status"]) != "confirmed" for row in legacy):
            blocker = {
                "code": "legacy_transition_conflict",
                "message": "账号仍有未确认的旧账单，请先核对旧账再切换月内固定账期",
            }
            return {"status": "blocked", "blocker": blocker}
        for row in legacy:
            old_start = _parse_date(row["period_start"], field="period_start")
            old_end = _parse_date(row["period_end"], field="period_end")
            if old_start < period["exclusive_end"] and old_end > start:
                blocker = {
                    "code": "legacy_transition_conflict",
                    "message": "旧账单与本固定账期重叠，不能静默截断或重复结算",
                }
                return {"status": "blocked", "blocker": blocker}

        boundary = anchor
        if legacy:
            boundary = max(_parse_date(row["period_end"], field="period_end") for row in legacy)
        if boundary > start or not _is_fixed_start(boundary):
            blocker = {
                "code": "legacy_transition_conflict",
                "message": "旧七天账期结束边界与月内固定账期不连续，需要先人工核对切换边界",
            }
            return {"status": "blocked", "blocker": blocker}

        cursor_start = boundary
        while cursor_start < start:
            if not self._active_monthly_entry(cursor, owner_user_id, account_id, cursor_start):
                blocker = {
                    "code": "monthly_period_gap",
                    "message": f"前一固定账期 {cursor_start.isoformat()} 尚未确认，不能跳期结算",
                }
                return {"status": "blocked", "blocker": blocker}
            cursor_start = _period_after(cursor_start)["start"]
        return {"status": "ready", "blocker": None}

    def _baseline(
        self,
        cursor: Any,
        owner_user_id: int,
        account_id: str,
        period: Mapping[str, Any],
        baseline_override_cents: Optional[int],
    ) -> Dict[str, Any]:
        override = (
            None
            if baseline_override_cents is None
            else _strict_money(baseline_override_cents, field="baseline_override_cents")
        )
        if period["start"].day == 1:
            if override is not None:
                raise SettlementValidationError(
                    "月初第一期基准固定为 0，不能提交手工基准",
                    code="baseline_override_not_allowed",
                )
            return {
                "baseline_status": "month_start_zero",
                "baseline_cents": 0,
                "baseline_entry_id": None,
                "baseline_period_start": None,
                "baseline_kind": "month_start_zero",
                "needs_override": False,
            }

        previous = _period_before(period["start"])
        prior = self._active_monthly_entry(cursor, owner_user_id, account_id, previous["start"])
        if prior:
            if override is not None:
                raise SettlementValidationError(
                    "已有可信上一期累计基准，不能覆盖为手工值",
                    code="baseline_override_not_allowed",
                )
            return {
                "baseline_status": "prior_confirmed",
                "baseline_cents": int(prior["polish_cumulative_cents"]),
                "baseline_entry_id": int(prior["id"]),
                "baseline_period_start": str(prior["period_start"]),
                "baseline_kind": "prior_confirmed",
                "needs_override": False,
            }
        if override is None:
            return {
                "baseline_status": "missing",
                "baseline_cents": None,
                "baseline_entry_id": None,
                "baseline_period_start": previous["start"].isoformat(),
                "baseline_kind": "",
                "needs_override": True,
            }
        return {
            "baseline_status": "manual_override",
            "baseline_cents": override,
            "baseline_entry_id": None,
            "baseline_period_start": previous["start"].isoformat(),
            "baseline_kind": "manual_override",
            "needs_override": False,
        }

    def _normalize_input(
        self,
        *,
        account_id: str,
        period_start: str,
        cutoff_date: str,
        polish_cumulative_cents: Any,
        baseline_override_cents: Optional[Any],
        exclusion: Optional[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        account = _normalize_text(account_id, maximum=180, required=True)
        period = self._period(period_start)
        cutoff = _parse_date(cutoff_date, field="cutoff_date")
        if cutoff != period["inclusive_end"]:
            raise SettlementValidationError(
                "cutoff_date 必须等于所选固定账期的结束日",
                code="cutoff_mismatch",
            )
        cumulative = _strict_money(polish_cumulative_cents, field="polish_cumulative_cents")
        override = (
            None
            if baseline_override_cents is None
            else _strict_money(baseline_override_cents, field="baseline_override_cents")
        )
        normalized_exclusion = self.base._normalize_exclusion(exclusion)
        return {
            "account_id": account,
            "period_start": period["start"].isoformat(),
            "cutoff_date": cutoff.isoformat(),
            "polish_cumulative_cents": cumulative,
            "baseline_override_cents": override,
            "exclusion": normalized_exclusion,
        }

    @staticmethod
    def _append_blocker(blockers: List[Dict[str, str]], code: str, message: str) -> None:
        if any(str(item.get("code")) == code for item in blockers):
            return
        blockers.append({"code": code, "message": message})

    def _compute_preview(
        self,
        cursor: Any,
        owner_user_id: int,
        normalized: Mapping[str, Any],
    ) -> Dict[str, Any]:
        self._ensure_schema(cursor)
        period = self._period(str(normalized["period_start"]))
        account = self.base._require_account(cursor, owner_user_id, str(normalized["account_id"]))
        transition = self._transition_status(cursor, owner_user_id, account["account_id"], period)
        baseline = self._baseline(
            cursor,
            owner_user_id,
            account["account_id"],
            period,
            normalized.get("baseline_override_cents"),
        )
        baseline_cents = baseline["baseline_cents"]
        polish_fee: Optional[int] = None
        if baseline_cents is not None:
            cumulative = int(normalized["polish_cumulative_cents"])
            if cumulative < int(baseline_cents):
                raise SettlementValidationError(
                    "本次月累计擦亮费不能小于上一基准",
                    code="polish_cumulative_decreased",
                )
            polish_fee = cumulative - int(baseline_cents)

        base_preview = self.base._preview_with_cursor(
            cursor,
            owner_user_id,
            account["account_id"],
            period_start=period["start"].isoformat(),
            explicit_period_end=period["exclusive_end"],
            exclusion=normalized["exclusion"],
            polish_fee_cents=int(polish_fee or 0),
            polish_fee_note="",
        )
        blockers = [dict(item) for item in base_preview.get("blockers", [])]
        if transition["blocker"]:
            self._append_blocker(
                blockers,
                str(transition["blocker"]["code"]),
                str(transition["blocker"]["message"]),
            )
        if baseline_cents is None:
            self._append_blocker(
                blockers,
                "baseline_missing",
                "缺少上一固定期的已确认累计擦亮费，请补录截至上一期末的当月累计值",
            )
        if period["inclusive_end"] >= self.today_provider():
            self._append_blocker(
                blockers,
                "period_in_progress",
                "该固定账期尚未结束，目前只能预览",
            )
        # A manually supplied opening baseline can be reconciled later only if
        # a backfilled previous fixed period closes at exactly that same
        # cumulative value.  Otherwise confirming the backfill would make the
        # already-confirmed next period charge too much or too little.
        next_period = _period_after(period["start"])
        downstream = self._active_monthly_entry(
            cursor, owner_user_id, account["account_id"], next_period["start"]
        )
        if downstream is not None and next_period["month"] == period["month"]:
            expected_next_baseline = int(downstream["polish_baseline_cents"])
            if int(normalized["polish_cumulative_cents"]) != expected_next_baseline:
                self._append_blocker(
                    blockers,
                    "baseline_reconciliation_conflict",
                    "本期累计与已确认下一期使用的起始累计不一致，需先核对基准链",
                )
        overlap_bill_id = self.base._period_overlap(
            cursor,
            owner_user_id,
            account["account_id"],
            period["start"].isoformat(),
            period["exclusive_end"].isoformat(),
        )
        if overlap_bill_id is not None:
            self._append_blocker(
                blockers,
                "period_overlap",
                "该账号固定账期已有未作废账单",
            )

        can_confirm = not blockers and polish_fee is not None
        public_base = self.base._public_preview(base_preview)
        public_base["period_start"] = period["start"].isoformat()
        public_base["period_end_exclusive"] = period["exclusive_end"].isoformat()
        public_base["polish"] = {
            "cumulative_cents": int(normalized["polish_cumulative_cents"]),
            "baseline_cents": baseline_cents,
            "fee_cents": polish_fee,
            "baseline_kind": baseline["baseline_kind"],
            "baseline_status": baseline["baseline_status"],
            "baseline_entry_id": baseline["baseline_entry_id"],
            "baseline_period_start": baseline["baseline_period_start"],
            "needs_override": bool(baseline["needs_override"]),
        }
        if polish_fee is None:
            public_base["polish_fee_cents"] = None
            public_base["settlement_base_cents"] = None
            public_base["owner_share_cents"] = None
            public_base["partner_share_cents"] = None
            public_base["owner_receivable_cents"] = None
            public_base["tier_breakdown"] = []
        public_base["can_confirm"] = can_confirm
        public_base["blockers"] = blockers
        public_base["warnings"] = [dict(item) for item in base_preview.get("warnings", [])]

        input_fp = _fingerprint(dict(normalized))
        result_material = {
            "input_fingerprint": input_fp,
            "period_start": period["start"].isoformat(),
            "period_end_exclusive": period["exclusive_end"].isoformat(),
            "baseline": {
                "kind": baseline["baseline_kind"],
                "cents": baseline_cents,
                "entry_id": baseline["baseline_entry_id"],
            },
            "source_revision": base_preview["source"]["source_revision"],
            "source_fingerprint": base_preview["source"]["source_fingerprint"],
            "config": base_preview["config"],
            "gross_revenue_cents": base_preview["gross_revenue_cents"],
            "exclusion_cents": base_preview["exclusion_cents"],
            "polish_fee_cents": polish_fee,
            "settlement_base_cents": public_base["settlement_base_cents"],
            "owner_share_cents": public_base["owner_share_cents"],
            "partner_share_cents": public_base["partner_share_cents"],
            "tier_breakdown": public_base["tier_breakdown"],
            "blockers": blockers,
            "warnings": public_base["warnings"],
        }
        result_fp = _fingerprint(result_material)
        public_base["input_fingerprint"] = input_fp
        public_base["result_fingerprint"] = result_fp
        return {
            "period": period,
            "period_payload": self._period_payload(period),
            "normalized_input": dict(normalized),
            "input_fingerprint": input_fp,
            "result_fingerprint": result_fp,
            "base_preview": base_preview,
            "preview": public_base,
            "baseline": baseline,
            "transition": transition,
            "can_confirm": can_confirm,
        }

    def workspace(self, owner_user_id: int, *, period_start: str = "") -> Dict[str, Any]:
        def operation(cursor: Any) -> Dict[str, Any]:
            self._ensure_schema(cursor)
            period = self._period(period_start) if period_start else self._default_period(cursor, owner_user_id)
            try:
                accounts = cursor.execute(
                    "SELECT id, COALESCE(NULLIF(TRIM(remark), ''), NULLIF(TRIM(xianyu_nick), ''), id) "
                    "FROM cookies WHERE user_id = ? ORDER BY id",
                    (int(owner_user_id),),
                ).fetchall()
            except Exception:
                accounts = cursor.execute(
                    "SELECT id, id FROM cookies WHERE user_id = ? ORDER BY id",
                    (int(owner_user_id),),
                ).fetchall()
            rows: List[Dict[str, Any]] = []
            for account_id_raw, account_name_raw in accounts:
                account_id = str(account_id_raw)
                transition = self._transition_status(cursor, owner_user_id, account_id, period)
                monthly_entry = self._active_monthly_entry(cursor, owner_user_id, account_id, period["start"])
                if monthly_entry:
                    baseline_kind = str(monthly_entry["baseline_kind"])
                    previous = _period_before(period["start"])
                    baseline = {
                        "baseline_status": baseline_kind,
                        "baseline_cents": int(monthly_entry["polish_baseline_cents"]),
                        "baseline_entry_id": (
                            int(monthly_entry["baseline_entry_id"])
                            if monthly_entry["baseline_entry_id"] is not None else None
                        ),
                        "baseline_period_start": (
                            previous["start"].isoformat() if period["start"].day != 1 else None
                        ),
                        "baseline_kind": baseline_kind,
                        "needs_override": False,
                    }
                else:
                    baseline = self._baseline(cursor, owner_user_id, account_id, period, None)
                bill = None
                if monthly_entry:
                    bill = self.base._bill_payload(
                        cursor, owner_user_id, int(monthly_entry["bill_id"]), include_receipts=False
                    )
                    bill["monthly"] = self._entry_payload(monthly_entry)

                blockers: List[Dict[str, str]] = []
                if transition["blocker"]:
                    blockers.append(dict(transition["blocker"]))
                if baseline["baseline_status"] == "missing":
                    self._append_blocker(
                        blockers,
                        "baseline_missing",
                        "缺少上一固定期的已确认累计擦亮费，需要补录上一期末累计值",
                    )
                if period["inclusive_end"] >= self.today_provider():
                    self._append_blocker(blockers, "period_in_progress", "该固定账期尚未结束，目前只能预览")

                preview_payload: Optional[Dict[str, Any]] = None
                try:
                    base_preview = self.base._preview_with_cursor(
                        cursor,
                        owner_user_id,
                        account_id,
                        period_start=period["start"].isoformat(),
                        explicit_period_end=period["exclusive_end"],
                        exclusion={"mode": "none"},
                        polish_fee_cents=0,
                        polish_fee_note="",
                    )
                    for item in base_preview.get("blockers", []):
                        self._append_blocker(blockers, str(item["code"]), str(item["message"]))
                    preview_payload = {
                        "partner": base_preview["partner"],
                        "partner_key": base_preview["partner_key"],
                        "gross_revenue_cents": int(base_preview["gross_revenue_cents"]),
                        "exclusion_cents": int(base_preview["exclusion_cents"]),
                        "pre_polish_base_cents": int(base_preview["gross_revenue_cents"])
                        - int(base_preview["exclusion_cents"]),
                        "source": base_preview["source"],
                        "config": base_preview["config"],
                        "selectable_items": base_preview["source"]["selectable_items"],
                        "selectable_orders": base_preview["source"]["selectable_orders"],
                        "blockers": [dict(item) for item in base_preview.get("blockers", [])],
                        "warnings": [dict(item) for item in base_preview.get("warnings", [])],
                    }
                except SettlementValidationError as exc:
                    self._append_blocker(blockers, str(exc.code), str(exc))

                rows.append(
                    {
                        "account": {
                            "account_id": account_id,
                            "account_name": str(account_name_raw or account_id),
                        },
                        "bill": bill,
                        "preview": preview_payload,
                        "polish": {
                            key: baseline[key]
                            for key in (
                                "baseline_status",
                                "baseline_cents",
                                "baseline_entry_id",
                                "baseline_period_start",
                                "needs_override",
                            )
                        },
                        "transition": transition,
                        "blockers": blockers,
                    }
                )
            return {
                "period": self._period_payload(period),
                "previous_period": self._compact_period_payload(_period_before(period["start"])),
                "next_period": self._compact_period_payload(_period_after(period["start"])),
                "rows": rows,
            }

        return self.base._read(operation)

    def preview(
        self,
        owner_user_id: int,
        *,
        account_id: str,
        period_start: str,
        cutoff_date: str,
        polish_cumulative_cents: int,
        baseline_override_cents: Optional[int],
        exclusion: Optional[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        normalized = self._normalize_input(
            account_id=account_id,
            period_start=period_start,
            cutoff_date=cutoff_date,
            polish_cumulative_cents=polish_cumulative_cents,
            baseline_override_cents=baseline_override_cents,
            exclusion=exclusion,
        )
        now = float(self.clock())

        def operation(cursor: Any) -> Dict[str, Any]:
            computed = self._compute_preview(cursor, owner_user_id, normalized)
            token: Optional[str] = None
            expires_at: Optional[float] = None
            if computed["can_confirm"]:
                expires_at = now + _PREVIEW_TTL_SECONDS
                for _attempt in range(3):
                    candidate = _normalize_text(self.token_factory(), maximum=200, required=True)
                    try:
                        cursor.execute(
                            """
                            INSERT INTO settlement_monthly_previews(
                                token, owner_user_id, account_id, period_start, period_end_exclusive,
                                cutoff_date, polish_cumulative_cents, baseline_override_cents,
                                baseline_kind, baseline_cents, baseline_entry_id,
                                input_fingerprint, result_fingerprint, source_revision, source_fingerprint,
                                request_json, preview_json, created_at, expires_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                candidate,
                                int(owner_user_id),
                                normalized["account_id"],
                                computed["period"]["start"].isoformat(),
                                computed["period"]["exclusive_end"].isoformat(),
                                normalized["cutoff_date"],
                                int(normalized["polish_cumulative_cents"]),
                                normalized["baseline_override_cents"],
                                computed["baseline"]["baseline_kind"],
                                int(computed["baseline"]["baseline_cents"]),
                                computed["baseline"]["baseline_entry_id"],
                                computed["input_fingerprint"],
                                computed["result_fingerprint"],
                                computed["base_preview"]["source"]["source_revision"],
                                computed["base_preview"]["source"]["source_fingerprint"],
                                _canonical_json(normalized),
                                _canonical_json(computed["preview"]),
                                now,
                                expires_at,
                            ),
                        )
                        token = candidate
                        break
                    except Exception as exc:
                        if "UNIQUE constraint failed: settlement_monthly_previews.token" not in str(exc):
                            raise
                if token is None:
                    raise SettlementConflictError("确认令牌生成冲突，请重新预览", code="preview_token_conflict")
            return {
                "period": computed["period_payload"],
                "preview": computed["preview"],
                "confirmation_token": token,
                "confirmation_expires_at": expires_at,
            }

        return self.base._write(operation)

    @staticmethod
    def _entry_payload(entry: Mapping[str, Any]) -> Dict[str, Any]:
        inclusive_end = _parse_date(entry["period_end_exclusive"], field="period_end_exclusive") - timedelta(days=1)
        return {
            "id": int(entry["id"]),
            "version": int(entry["version"]),
            "bill_id": int(entry["bill_id"]),
            "period_start": str(entry["period_start"]),
            "period_end": inclusive_end.isoformat(),
            "cutoff_date": str(entry["cutoff_date"]),
            "polish_cumulative_cents": int(entry["polish_cumulative_cents"]),
            "polish_baseline_cents": int(entry["polish_baseline_cents"]),
            "polish_fee_cents": int(entry["polish_fee_cents"]),
            "baseline_kind": str(entry["baseline_kind"]),
            "baseline_entry_id": int(entry["baseline_entry_id"]) if entry["baseline_entry_id"] is not None else None,
            "confirmed_at": entry["confirmed_at"],
        }

    def _confirm_existing_idempotency(
        self,
        cursor: Any,
        owner_user_id: int,
        idempotency_key: str,
        request_fingerprint: str,
    ) -> Optional[Dict[str, Any]]:
        cursor.execute(
            "SELECT * FROM settlement_monthly_entries WHERE owner_user_id = ? AND idempotency_key = ?",
            (int(owner_user_id), str(idempotency_key)),
        )
        row = cursor.fetchone()
        if not row:
            return None
        entry = self._row(cursor, row)
        if str(entry["confirmation_request_fingerprint"]) != request_fingerprint:
            raise SettlementConflictError("幂等键已被另一笔月内确认使用", code="idempotency_conflict")
        bill = self.base._bill_payload(cursor, owner_user_id, int(entry["bill_id"]), include_receipts=True)
        if str(bill["status"]) == "void":
            raise SettlementConflictError(
                "该幂等键对应的账单后来已作废，请重新预览后使用新的幂等键",
                code="idempotency_target_void",
            )
        bill["monthly"] = self._entry_payload(entry)
        return {"replayed": True, "monthly_entry": self._entry_payload(entry), "bill": bill}

    def confirm(
        self,
        owner_user_id: int,
        *,
        account_id: str,
        period_start: str,
        cutoff_date: str,
        polish_cumulative_cents: int,
        baseline_override_cents: Optional[int],
        exclusion: Optional[Mapping[str, Any]],
        confirmation_token: str,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        normalized = self._normalize_input(
            account_id=account_id,
            period_start=period_start,
            cutoff_date=cutoff_date,
            polish_cumulative_cents=polish_cumulative_cents,
            baseline_override_cents=baseline_override_cents,
            exclusion=exclusion,
        )
        token = _normalize_text(confirmation_token, maximum=200, required=True)
        idem = _normalize_text(idempotency_key, maximum=160, required=True)
        input_fp = _fingerprint(normalized)
        request_fp = _fingerprint({"input_fingerprint": input_fp, "confirmation_token": token})
        now = float(self.clock())

        def operation(cursor: Any) -> Dict[str, Any]:
            self._ensure_schema(cursor)
            replay = self._confirm_existing_idempotency(
                cursor, owner_user_id, idem, request_fp
            )
            if replay is not None:
                return replay

            cursor.execute(
                "SELECT * FROM settlement_monthly_previews WHERE owner_user_id = ? AND token = ?",
                (int(owner_user_id), token),
            )
            preview_row_raw = cursor.fetchone()
            if not preview_row_raw:
                raise SettlementConflictError("确认令牌不存在或不属于当前账号", code="preview_input_changed")
            preview_row = self._row(cursor, preview_row_raw)
            if preview_row["consumed_at"] is not None:
                raise SettlementConflictError("该确认令牌已经使用", code="preview_consumed")
            if float(preview_row["expires_at"]) < now:
                raise SettlementConflictError("确认令牌已过期，请重新预览", code="preview_expired")
            if str(preview_row["input_fingerprint"]) != input_fp:
                raise SettlementConflictError("确认输入与已查看的预览不同", code="preview_input_changed")

            current = self._compute_preview(cursor, owner_user_id, normalized)
            if (
                str(current["base_preview"]["source"]["source_revision"]) != str(preview_row["source_revision"])
                or str(current["base_preview"]["source"]["source_fingerprint"]) != str(preview_row["source_fingerprint"])
            ):
                raise SettlementConflictError("订单源数据已变化，请重新预览", code="source_changed")
            if (
                str(current["baseline"]["baseline_kind"]) != str(preview_row["baseline_kind"])
                or int(current["baseline"]["baseline_cents"] or 0) != int(preview_row["baseline_cents"])
                or current["baseline"]["baseline_entry_id"] != preview_row["baseline_entry_id"]
            ):
                raise SettlementConflictError("擦亮费累计基准已变化，请重新预览", code="baseline_changed")
            if str(current["result_fingerprint"]) != str(preview_row["result_fingerprint"]):
                raise SettlementConflictError("服务器结算结果已变化，请重新预览", code="preview_changed")
            if not current["can_confirm"]:
                first = current["preview"]["blockers"][0] if current["preview"]["blockers"] else {}
                raise SettlementConflictError(
                    str(first.get("message") or "当前预览不能确认"),
                    code=str(first.get("code") or "preview_changed"),
                )

            internal_preview = current["base_preview"]
            start = current["period"]["start"].isoformat()
            end = current["period"]["exclusive_end"].isoformat()
            if self.base._period_overlap(cursor, owner_user_id, normalized["account_id"], start, end):
                raise SettlementConflictError("该账号固定账期已有未作废账单", code="period_overlap")
            replacement = self.base._latest_void_replacement(
                cursor, owner_user_id, normalized["account_id"], start, end
            )
            values = self.base._persist_preview_values(internal_preview)
            columns = [
                "owner_user_id", "account_id", "period_start", "period_end", "status", "bill_revision",
                "replaces_bill_id", *values.keys(), "confirmed_at", "created_at", "updated_at",
            ]
            params = [
                int(owner_user_id), normalized["account_id"], start, end, "confirmed", 1,
                replacement, *values.values(), now, now, now,
            ]
            placeholders = ",".join("?" for _ in columns)
            cursor.execute(
                f"INSERT INTO settlement_bills({','.join(columns)}) VALUES ({placeholders})",
                params,
            )
            bill_id = int(cursor.lastrowid)
            version = int(
                cursor.execute(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM settlement_monthly_entries "
                    "WHERE owner_user_id = ? AND account_id = ? AND period_start = ?",
                    (int(owner_user_id), normalized["account_id"], start),
                ).fetchone()[0]
            )
            cursor.execute(
                """
                INSERT INTO settlement_monthly_entries(
                    owner_user_id, account_id, period_start, period_end_exclusive, cutoff_date,
                    version, bill_id, preview_id, polish_cumulative_cents, polish_baseline_cents,
                    polish_fee_cents, baseline_kind, baseline_entry_id, input_fingerprint,
                    result_fingerprint, confirmation_request_fingerprint, idempotency_key, confirmed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(owner_user_id),
                    normalized["account_id"],
                    start,
                    end,
                    normalized["cutoff_date"],
                    version,
                    bill_id,
                    int(preview_row["id"]),
                    int(normalized["polish_cumulative_cents"]),
                    int(current["baseline"]["baseline_cents"]),
                    int(current["preview"]["polish_fee_cents"]),
                    current["baseline"]["baseline_kind"],
                    current["baseline"]["baseline_entry_id"],
                    input_fp,
                    current["result_fingerprint"],
                    request_fp,
                    idem,
                    now,
                ),
            )
            entry_id = int(cursor.lastrowid)
            cursor.execute(
                "UPDATE settlement_monthly_previews SET consumed_at = ?, consumed_entry_id = ? "
                "WHERE id = ? AND consumed_at IS NULL",
                (now, entry_id, int(preview_row["id"])),
            )
            if cursor.rowcount != 1:
                raise SettlementConflictError("确认令牌已经被使用", code="preview_consumed")
            entry = self._entry_by_id(cursor, owner_user_id, entry_id)
            bill = self.base._bill_payload(cursor, owner_user_id, bill_id, include_receipts=True)
            bill["monthly"] = self._entry_payload(entry)
            return {"replayed": False, "monthly_entry": self._entry_payload(entry), "bill": bill}

        return self.base._write(operation)


__all__ = [
    "MonthlySettlementService",
    "install_schema",
    "migrate",
]
