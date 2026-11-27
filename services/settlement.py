"""Tenant-scoped seven-day settlement ledger.

The service owns no production singleton.  It accepts the existing DBManager-shaped
object (``conn`` + ``lock`` + ``_analytics_where``), so API tests can install it on
an isolated SQLite database.  All monetary values are integer cents and all split
rates are basis points.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, timedelta
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from order_sync_service import DASHBOARD_ANALYTICS_STATUSES


class SettlementError(RuntimeError):
    status_code = 400
    code = "settlement_error"

    def __init__(self, message: str, *, code: Optional[str] = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class SettlementValidationError(SettlementError):
    status_code = 400
    code = "validation_error"


class SettlementNotFoundError(SettlementError):
    status_code = 404
    code = "not_found"


class SettlementConflictError(SettlementError):
    status_code = 409
    code = "conflict"


class SettlementSchemaError(SettlementError):
    status_code = 503
    code = "schema_missing"


_SCHEMA_TABLES = (
    "settlement_rule_templates",
    "settlement_rule_versions",
    "settlement_account_schedules",
    "settlement_account_config_versions",
    "settlement_bills",
    "settlement_receipts",
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAX_TEXT = 200
_MAX_NOTE = 1000
_MAX_SELECTIONS = 1000
_MAX_MONEY_CENTS = 10**12
_MAX_TRANSFER_ALLOCATIONS = 100


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_load(raw: Any, fallback: Any) -> Any:
    try:
        return json.loads(str(raw or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback


def _now_epoch() -> float:
    return time.time()


def _normalize_text(value: Any, *, maximum: int = _MAX_TEXT, required: bool = False) -> str:
    text = " ".join(unicodedata.normalize("NFKC", str(value or "")).strip().split())
    if required and not text:
        raise SettlementValidationError("文本不能为空")
    if len(text) > maximum:
        raise SettlementValidationError(f"文本不能超过 {maximum} 个字符")
    return text


def _partner_key(value: Any) -> tuple[str, str]:
    display = _normalize_text(value, maximum=100, required=True)
    return display.casefold(), display


def _parse_date(value: Any, *, field: str) -> date:
    text = str(value or "").strip()
    if not _DATE_RE.fullmatch(text):
        raise SettlementValidationError(f"{field} 必须是 YYYY-MM-DD")
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SettlementValidationError(f"{field} 日期无效") from exc


def _integer(value: Any, *, field: str, minimum: Optional[int] = None,
             maximum: Optional[int] = None) -> int:
    if isinstance(value, bool):
        raise SettlementValidationError(f"{field} 必须是整数")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise SettlementValidationError(f"{field} 必须是整数") from exc
    if str(value).strip() not in {str(parsed), f"+{parsed}"} and not isinstance(value, int):
        # Reject silent conversion of decimals such as 1.5.
        try:
            if float(value) != parsed:
                raise SettlementValidationError(f"{field} 必须是整数")
        except (TypeError, ValueError):
            raise SettlementValidationError(f"{field} 必须是整数")
    if minimum is not None and parsed < minimum:
        raise SettlementValidationError(f"{field} 不能小于 {minimum}")
    if maximum is not None and parsed > maximum:
        raise SettlementValidationError(f"{field} 不能大于 {maximum}")
    return parsed


def _normalize_ids(values: Optional[Iterable[Any]], *, field: str) -> List[str]:
    result: List[str] = []
    seen = set()
    for raw in values or ():
        value = _normalize_text(raw, maximum=180)
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
        if len(result) > _MAX_SELECTIONS:
            raise SettlementValidationError(f"{field} 最多 {_MAX_SELECTIONS} 项")
    return result


def _validate_tiers(tiers: Sequence[Mapping[str, Any]]) -> List[Dict[str, Optional[int]]]:
    if not isinstance(tiers, Sequence) or isinstance(tiers, (str, bytes)) or not tiers:
        raise SettlementValidationError("至少需要一个分档", code="rule_invalid")
    if len(tiers) > 20:
        raise SettlementValidationError("分档最多 20 档", code="rule_invalid")
    normalized: List[Dict[str, Optional[int]]] = []
    previous = 0
    for index, raw in enumerate(tiers):
        if not isinstance(raw, Mapping):
            raise SettlementValidationError("分档格式无效", code="rule_invalid")
        up_raw = raw.get("up_to_cents")
        if up_raw is None:
            up_to = None
            if index != len(tiers) - 1:
                raise SettlementValidationError("只有最后一档可以没有上限", code="rule_invalid")
        else:
            up_to = _integer(
                up_raw,
                field="up_to_cents",
                minimum=1,
                maximum=_MAX_MONEY_CENTS,
            )
            if up_to <= previous:
                raise SettlementValidationError("分档上限必须严格递增", code="rule_invalid")
            previous = up_to
        owner_bps = _integer(raw.get("owner_bps"), field="owner_bps", minimum=0, maximum=10000)
        partner_bps = _integer(raw.get("partner_bps"), field="partner_bps", minimum=0, maximum=10000)
        if owner_bps + partner_bps != 10000:
            raise SettlementValidationError("每档双方比例之和必须为 10000", code="rule_invalid")
        normalized.append(
            {
                "up_to_cents": up_to,
                "owner_bps": owner_bps,
                "partner_bps": partner_bps,
            }
        )
    if normalized[-1]["up_to_cents"] is not None:
        raise SettlementValidationError("最后一档必须覆盖剩余金额", code="rule_invalid")
    return normalized


def _split_progressive(base_cents: int, tiers: Sequence[Mapping[str, Any]]) -> tuple[int, int, List[Dict[str, Any]]]:
    if base_cents < 0:
        raise SettlementValidationError("结算基数不能为负数")
    remaining = int(base_cents)
    lower = 0
    owner_total = 0
    partner_total = 0
    breakdown: List[Dict[str, Any]] = []
    for tier in tiers:
        upper = tier.get("up_to_cents")
        if upper is None:
            amount = remaining
        else:
            amount = min(remaining, max(0, int(upper) - lower))
        if amount <= 0 and remaining <= 0:
            break
        owner_bps = int(tier["owner_bps"])
        partner_bps = int(tier["partner_bps"])
        # Half-up to a cent for the owner; partner receives the exact complement,
        # so no cent is created or lost at .5 boundaries.
        owner_share = (amount * owner_bps + 5000) // 10000
        partner_share = amount - owner_share
        owner_total += owner_share
        partner_total += partner_share
        breakdown.append(
            {
                "from_cents": lower,
                "to_cents": upper,
                "amount_cents": amount,
                "owner_bps": owner_bps,
                "partner_bps": partner_bps,
                "owner_share_cents": owner_share,
                "partner_share_cents": partner_share,
            }
        )
        remaining -= amount
        if upper is not None:
            lower = int(upper)
        if remaining <= 0:
            break
    if remaining != 0:
        raise SettlementValidationError("规则未覆盖全部结算金额", code="rule_invalid")
    return owner_total, partner_total, breakdown


def install_schema(cursor: Any, _db_path: str = "") -> None:
    """Install additive settlement tables using cursor.execute only."""

    statements = (
        """
        CREATE TABLE IF NOT EXISTS settlement_rule_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
            created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            updated_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL))
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_settlement_rules_owner ON settlement_rule_templates(owner_user_id, active, id)",
        """
        CREATE TABLE IF NOT EXISTS settlement_rule_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            template_id INTEGER NOT NULL,
            owner_user_id INTEGER NOT NULL,
            version INTEGER NOT NULL CHECK(version > 0),
            name_snapshot TEXT NOT NULL,
            tiers_json TEXT NOT NULL,
            created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            UNIQUE(template_id, version),
            FOREIGN KEY(template_id) REFERENCES settlement_rule_templates(id) ON DELETE RESTRICT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_settlement_rule_versions_owner ON settlement_rule_versions(owner_user_id, template_id, version DESC)",
        """
        CREATE TABLE IF NOT EXISTS settlement_account_schedules (
            owner_user_id INTEGER NOT NULL,
            account_id TEXT NOT NULL,
            anchor_date TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
            account_name_snapshot TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            updated_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            PRIMARY KEY(owner_user_id, account_id)
        ) WITHOUT ROWID
        """,
        """
        CREATE TABLE IF NOT EXISTS settlement_account_config_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            account_id TEXT NOT NULL,
            effective_period_start TEXT NOT NULL,
            partner_key TEXT NOT NULL,
            partner_name TEXT NOT NULL,
            rule_template_id INTEGER NOT NULL,
            rule_version_id INTEGER NOT NULL,
            fixed_exclusions_json TEXT NOT NULL DEFAULT '{"item_ids":[],"order_ids":[]}',
            account_revision INTEGER NOT NULL CHECK(account_revision > 0),
            created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            UNIQUE(owner_user_id, account_id, effective_period_start),
            FOREIGN KEY(rule_template_id) REFERENCES settlement_rule_templates(id) ON DELETE RESTRICT,
            FOREIGN KEY(rule_version_id) REFERENCES settlement_rule_versions(id) ON DELETE RESTRICT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_settlement_config_lookup ON settlement_account_config_versions(owner_user_id, account_id, effective_period_start DESC)",
        """
        CREATE TABLE IF NOT EXISTS settlement_bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            account_id TEXT NOT NULL,
            account_name_snapshot TEXT NOT NULL DEFAULT '',
            partner_key TEXT NOT NULL DEFAULT '',
            partner_name TEXT NOT NULL DEFAULT '',
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','confirmed','void')),
            bill_revision INTEGER NOT NULL DEFAULT 1 CHECK(bill_revision > 0),
            replaces_bill_id INTEGER,
            config_version_id INTEGER,
            account_revision INTEGER NOT NULL DEFAULT 0,
            rule_template_id INTEGER,
            rule_version_id INTEGER,
            rule_name_snapshot TEXT NOT NULL DEFAULT '',
            rule_tiers_json TEXT NOT NULL DEFAULT '[]',
            exclusion_mode TEXT NOT NULL DEFAULT 'none' CHECK(exclusion_mode IN ('none','auto','manual')),
            exclusion_input_json TEXT NOT NULL DEFAULT '{}',
            gross_revenue_cents INTEGER NOT NULL DEFAULT 0,
            exclusion_cents INTEGER NOT NULL DEFAULT 0,
            polish_fee_cents INTEGER NOT NULL DEFAULT 0,
            polish_fee_note TEXT NOT NULL DEFAULT '',
            settlement_base_cents INTEGER NOT NULL DEFAULT 0,
            owner_share_cents INTEGER,
            partner_share_cents INTEGER,
            tier_breakdown_json TEXT NOT NULL DEFAULT '[]',
            source_order_count INTEGER NOT NULL DEFAULT 0,
            source_amount_known_count INTEGER NOT NULL DEFAULT 0,
            source_revision TEXT NOT NULL,
            source_fingerprint TEXT NOT NULL,
            source_snapshot_json TEXT NOT NULL DEFAULT '[]',
            blockers_json TEXT NOT NULL DEFAULT '[]',
            warnings_json TEXT NOT NULL DEFAULT '[]',
            confirmed_at REAL,
            voided_at REAL,
            void_reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            updated_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            FOREIGN KEY(replaces_bill_id) REFERENCES settlement_bills(id) ON DELETE RESTRICT,
            FOREIGN KEY(config_version_id) REFERENCES settlement_account_config_versions(id) ON DELETE RESTRICT,
            FOREIGN KEY(rule_template_id) REFERENCES settlement_rule_templates(id) ON DELETE RESTRICT,
            FOREIGN KEY(rule_version_id) REFERENCES settlement_rule_versions(id) ON DELETE RESTRICT
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_settlement_bill_active_period ON settlement_bills(owner_user_id, account_id, period_start) WHERE status <> 'void'",
        "CREATE INDEX IF NOT EXISTS idx_settlement_bills_owner_history ON settlement_bills(owner_user_id, period_start DESC, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_settlement_bills_partner ON settlement_bills(owner_user_id, partner_key, status, period_start DESC)",
        """
        CREATE TABLE IF NOT EXISTS settlement_receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            bill_id INTEGER NOT NULL,
            idempotency_key TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','void')),
            void_reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL DEFAULT (CAST(strftime('%s','now') AS REAL)),
            voided_at REAL,
            UNIQUE(owner_user_id, idempotency_key),
            FOREIGN KEY(bill_id) REFERENCES settlement_bills(id) ON DELETE RESTRICT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_settlement_receipts_bill ON settlement_receipts(owner_user_id, bill_id, status, id)",
    )
    for statement in statements:
        cursor.execute(statement)


def migrate(cursor: Any, db_path: str = "") -> None:
    install_schema(cursor, db_path)


class SettlementService:
    def __init__(
        self,
        db: Any,
        *,
        today_provider: Callable[[], date] = date.today,
        clock: Callable[[], float] = _now_epoch,
    ) -> None:
        self.db = db
        self.today_provider = today_provider
        self.clock = clock

    def _lock(self):
        lock = getattr(self.db, "lock", None)
        return lock if lock is not None else nullcontext()

    def _ensure_schema(self, cursor: Any) -> None:
        row = cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='settlement_bills'"
        ).fetchone()
        if not row:
            raise SettlementSchemaError("结算中心数据库迁移尚未安装")

    def _write(self, operation: Callable[[Any], Any]) -> Any:
        with self._lock():
            cursor = self.db.conn.cursor()
            self._ensure_schema(cursor)
            # Never adopt or rollback a transaction opened by another DBManager
            # path.  Settlement writes require a clean connection so their
            # BEGIN/commit/rollback boundary is wholly owned here.
            if bool(getattr(self.db.conn, "in_transaction", False)):
                raise SettlementConflictError(
                    "数据库连接存在未完成事务，请稍后重试",
                    code="transaction_conflict",
                )
            try:
                cursor.execute("BEGIN IMMEDIATE")
                result = operation(cursor)
                self.db.conn.commit()
                return result
            except Exception:
                self.db.conn.rollback()
                raise

    def _read(self, operation: Callable[[Any], Any]) -> Any:
        with self._lock():
            cursor = self.db.conn.cursor()
            self._ensure_schema(cursor)
            return operation(cursor)

    @staticmethod
    def _row(cursor: Any, row: Any) -> Dict[str, Any]:
        return dict(zip([col[0] for col in cursor.description], row))

    def _account_owned(self, cursor: Any, owner_user_id: int, account_id: str) -> Optional[Dict[str, Any]]:
        normalized = _normalize_text(account_id, maximum=180, required=True)
        try:
            cursor.execute(
                "SELECT id, COALESCE(NULLIF(TRIM(remark), ''), NULLIF(TRIM(xianyu_nick), ''), id) AS account_name "
                "FROM cookies WHERE id = ? AND user_id = ?",
                (normalized, int(owner_user_id)),
            )
        except sqlite3.OperationalError:
            cursor.execute(
                "SELECT id, id AS account_name FROM cookies WHERE id = ? AND user_id = ?",
                (normalized, int(owner_user_id)),
            )
        row = cursor.fetchone()
        if not row:
            return None
        return {"account_id": str(row[0]), "account_name": str(row[1] or row[0])}

    def _require_account(self, cursor: Any, owner_user_id: int, account_id: str) -> Dict[str, Any]:
        account = self._account_owned(cursor, owner_user_id, account_id)
        if not account:
            raise SettlementNotFoundError("账号不存在或无权访问", code="account_not_owned")
        return account

    @staticmethod
    def _period_for_anchor(anchor: date, point: date) -> tuple[date, date]:
        if point < anchor:
            start = anchor
        else:
            start = anchor + timedelta(days=((point - anchor).days // 7) * 7)
        return start, start + timedelta(days=7)

    @staticmethod
    def _fixed_month_period(point: date) -> tuple[date, date]:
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
        start = date(point.year, point.month, start_day)
        if start_day < 29:
            return start, start + timedelta(days=7)
        if point.month == 12:
            return start, date(point.year + 1, 1, 1)
        return start, date(point.year, point.month + 1, 1)

    @staticmethod
    def _monthly_tables_present(cursor: Any) -> bool:
        names = {
            str(row[0])
            for row in cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('settlement_monthly_previews','settlement_monthly_entries')"
            ).fetchall()
        }
        return names == {"settlement_monthly_previews", "settlement_monthly_entries"}

    def _monthly_managed_start(self, cursor: Any, owner_user_id: int,
                               account_id: str) -> Optional[date]:
        if not self._monthly_tables_present(cursor):
            return None
        row = cursor.execute(
            "SELECT MIN(period_start) FROM settlement_monthly_entries "
            "WHERE owner_user_id = ? AND account_id = ?",
            (int(owner_user_id), str(account_id)),
        ).fetchone()
        if not row or not row[0]:
            return None
        return _parse_date(row[0], field="period_start")

    def _account_period_for_changes(self, cursor: Any, owner_user_id: int,
                                    account_id: str, anchor: date,
                                    point: date) -> tuple[date, date]:
        if self._monthly_managed_start(cursor, owner_user_id, account_id) is not None:
            return self._fixed_month_period(point)
        return self._period_for_anchor(anchor, point)

    def _guard_legacy_monthly_write(self, cursor: Any, owner_user_id: int,
                                    account_id: str, start: date, end: date) -> None:
        if not self._monthly_tables_present(cursor):
            return
        managed_start = self._monthly_managed_start(cursor, owner_user_id, account_id)
        if managed_start is not None and start >= managed_start:
            raise SettlementConflictError(
                "该账号已切换到月内固定账期，请使用月内结算入口",
                code="monthly_managed_period",
            )
        active_preview = cursor.execute(
            "SELECT 1 FROM settlement_monthly_previews "
            "WHERE owner_user_id = ? AND account_id = ? AND consumed_at IS NULL AND expires_at >= ? "
            "AND period_start < ? AND period_end_exclusive > ? LIMIT 1",
            (int(owner_user_id), str(account_id), float(self.clock()), end.isoformat(), start.isoformat()),
        ).fetchone()
        if active_preview:
            raise SettlementConflictError(
                "该账期已有用户核对过的月内预览，请从月内结算入口继续",
                code="monthly_preview_active",
            )

    def _schedule_row(self, cursor: Any, owner_user_id: int, account_id: str) -> Optional[Dict[str, Any]]:
        cursor.execute(
            "SELECT owner_user_id, account_id, anchor_date, revision, account_name_snapshot, created_at, updated_at "
            "FROM settlement_account_schedules WHERE owner_user_id = ? AND account_id = ?",
            (int(owner_user_id), str(account_id)),
        )
        row = cursor.fetchone()
        return self._row(cursor, row) if row else None

    def _aligned_period(self, schedule: Mapping[str, Any], period_start: Optional[str]) -> tuple[date, date]:
        anchor = _parse_date(schedule["anchor_date"], field="anchor_date")
        if period_start:
            start = _parse_date(period_start, field="period_start")
            delta = (start - anchor).days
            if delta < 0 or delta % 7:
                raise SettlementValidationError("period_start 必须与账号的 7 天账期对齐")
            return start, start + timedelta(days=7)
        return self._period_for_anchor(anchor, self.today_provider())

    def _config_for_period(self, cursor: Any, owner_user_id: int, account_id: str,
                           period_start: date) -> Optional[Dict[str, Any]]:
        cursor.execute(
            "SELECT * FROM settlement_account_config_versions "
            "WHERE owner_user_id = ? AND account_id = ? AND effective_period_start <= ? "
            "ORDER BY effective_period_start DESC, id DESC LIMIT 1",
            (int(owner_user_id), str(account_id), period_start.isoformat()),
        )
        row = cursor.fetchone()
        return self._row(cursor, row) if row else None

    def _rule_version(self, cursor: Any, owner_user_id: int, rule_version_id: int) -> Dict[str, Any]:
        cursor.execute(
            "SELECT rv.id, rv.template_id, rv.version, rv.name_snapshot, rv.tiers_json, rv.created_at "
            "FROM settlement_rule_versions AS rv JOIN settlement_rule_templates AS rt ON rt.id = rv.template_id "
            "WHERE rv.id = ? AND rv.owner_user_id = ? AND rt.owner_user_id = ?",
            (int(rule_version_id), int(owner_user_id), int(owner_user_id)),
        )
        row = cursor.fetchone()
        if not row:
            raise SettlementNotFoundError("规则版本不存在")
        result = self._row(cursor, row)
        result["tiers"] = _json_load(result.pop("tiers_json"), [])
        return result

    def _latest_rule(self, cursor: Any, owner_user_id: int, template_id: int) -> Dict[str, Any]:
        cursor.execute(
            "SELECT id, name, revision FROM settlement_rule_templates "
            "WHERE id = ? AND owner_user_id = ? AND active = 1",
            (int(template_id), int(owner_user_id)),
        )
        template = cursor.fetchone()
        if not template:
            raise SettlementNotFoundError("规则模板不存在")
        template_data = self._row(cursor, template)
        cursor.execute(
            "SELECT id, template_id, version, name_snapshot, tiers_json, created_at "
            "FROM settlement_rule_versions WHERE template_id = ? AND owner_user_id = ? "
            "ORDER BY version DESC LIMIT 1",
            (int(template_id), int(owner_user_id)),
        )
        row = cursor.fetchone()
        if not row:
            raise SettlementSchemaError("规则模板缺少版本")
        version = self._row(cursor, row)
        version["tiers"] = _json_load(version.pop("tiers_json"), [])
        return {"template": template_data, "version": version}

    def _rule_template_payload(self, cursor: Any, owner_user_id: int, template_id: int) -> Dict[str, Any]:
        latest = self._latest_rule(cursor, owner_user_id, template_id)
        return {
            "id": int(latest["template"]["id"]),
            "name": str(latest["template"]["name"]),
            "revision": int(latest["template"]["revision"]),
            "latest_version": int(latest["version"]["version"]),
            "latest_tiers": latest["version"]["tiers"],
        }

    def create_rule(self, owner_user_id: int, *, name: str,
                    tiers: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        rule_name = _normalize_text(name, maximum=100, required=True)
        normalized_tiers = _validate_tiers(tiers)
        now = self.clock()

        def operation(cursor: Any):
            template_id = int(
                cursor.execute(
                    "INSERT INTO settlement_rule_templates(owner_user_id, name, revision, created_at, updated_at) "
                    "VALUES (?, ?, 1, ?, ?)",
                    (int(owner_user_id), rule_name, now, now),
                ).lastrowid
            )
            cursor.execute(
                "INSERT INTO settlement_rule_versions(template_id, owner_user_id, version, name_snapshot, tiers_json, created_at) "
                "VALUES (?, ?, 1, ?, ?, ?)",
                (template_id, int(owner_user_id), rule_name, _canonical_json(normalized_tiers), now),
            )
            return self._rule_template_payload(cursor, owner_user_id, template_id)

        return self._write(operation)

    def update_rule(self, owner_user_id: int, template_id: int, *, name: str,
                    tiers: Sequence[Mapping[str, Any]], expected_revision: int) -> Dict[str, Any]:
        rule_name = _normalize_text(name, maximum=100, required=True)
        normalized_tiers = _validate_tiers(tiers)
        expected = _integer(expected_revision, field="expected_revision", minimum=1)
        now = self.clock()

        def operation(cursor: Any):
            current = self._latest_rule(cursor, owner_user_id, template_id)
            if int(current["template"]["revision"]) != expected:
                raise SettlementConflictError("规则模板已被其他操作修改", code="revision_conflict")
            next_version = int(current["version"]["version"]) + 1
            cursor.execute(
                "INSERT INTO settlement_rule_versions(template_id, owner_user_id, version, name_snapshot, tiers_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (int(template_id), int(owner_user_id), next_version, rule_name,
                 _canonical_json(normalized_tiers), now),
            )
            new_version_id = int(cursor.lastrowid)
            cursor.execute(
                "UPDATE settlement_rule_templates SET name = ?, revision = revision + 1, updated_at = ? "
                "WHERE id = ? AND owner_user_id = ? AND revision = ?",
                (rule_name, now, int(template_id), int(owner_user_id), expected),
            )
            if cursor.rowcount != 1:
                raise SettlementConflictError("规则模板已被其他操作修改", code="revision_conflict")

            # Existing assignments adopt this new version only at each account's
            # next period boundary.  A separately scheduled assignment that already
            # switches to another template wins and is left untouched.
            schedules = cursor.execute(
                "SELECT account_id, anchor_date, revision FROM settlement_account_schedules "
                "WHERE owner_user_id = ?",
                (int(owner_user_id),),
            ).fetchall()
            for account_id, anchor_text, account_revision in schedules:
                if not self._account_owned(cursor, owner_user_id, str(account_id)):
                    continue
                anchor = _parse_date(anchor_text, field="anchor_date")
                current_start, next_start = self._account_period_for_changes(
                    cursor, owner_user_id, str(account_id), anchor, self.today_provider()
                )
                candidate = self._config_for_period(cursor, owner_user_id, str(account_id), next_start)
                if not candidate or int(candidate["rule_template_id"]) != int(template_id):
                    continue
                cursor.execute(
                    """
                    INSERT INTO settlement_account_config_versions(
                        owner_user_id, account_id, effective_period_start, partner_key, partner_name,
                        rule_template_id, rule_version_id, fixed_exclusions_json, account_revision, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(owner_user_id, account_id, effective_period_start) DO UPDATE SET
                        partner_key = excluded.partner_key,
                        partner_name = excluded.partner_name,
                        rule_template_id = excluded.rule_template_id,
                        rule_version_id = excluded.rule_version_id,
                        fixed_exclusions_json = excluded.fixed_exclusions_json,
                        account_revision = excluded.account_revision,
                        created_at = excluded.created_at
                    """,
                    (
                        int(owner_user_id), str(account_id), next_start.isoformat(),
                        candidate["partner_key"], candidate["partner_name"], int(template_id),
                        new_version_id, candidate["fixed_exclusions_json"], int(account_revision), now,
                    ),
                )
            return self._rule_template_payload(cursor, owner_user_id, template_id)

        return self._write(operation)

    def list_rules(self, owner_user_id: int) -> List[Dict[str, Any]]:
        def operation(cursor: Any):
            ids = [
                int(row[0])
                for row in cursor.execute(
                    "SELECT id FROM settlement_rule_templates WHERE owner_user_id = ? AND active = 1 ORDER BY id",
                    (int(owner_user_id),),
                ).fetchall()
            ]
            return [self._rule_template_payload(cursor, owner_user_id, rule_id) for rule_id in ids]

        return self._read(operation)

    def set_schedule(self, owner_user_id: int, account_id: str, *, anchor_date: str,
                     expected_revision: int = 0) -> Dict[str, Any]:
        anchor = _parse_date(anchor_date, field="anchor_date")
        expected = _integer(expected_revision, field="expected_revision", minimum=0)
        now = self.clock()

        def operation(cursor: Any):
            account = self._require_account(cursor, owner_user_id, account_id)
            existing = self._schedule_row(cursor, owner_user_id, account["account_id"])
            if not existing:
                if expected != 0:
                    raise SettlementConflictError("账号配置版本已变化", code="revision_conflict")
                cursor.execute(
                    "INSERT INTO settlement_account_schedules(owner_user_id, account_id, anchor_date, revision, account_name_snapshot, created_at, updated_at) "
                    "VALUES (?, ?, ?, 1, ?, ?, ?)",
                    (int(owner_user_id), account["account_id"], anchor.isoformat(), account["account_name"], now, now),
                )
            else:
                revision = int(existing["revision"])
                if expected != revision:
                    raise SettlementConflictError("账号配置版本已变化", code="revision_conflict")
                if str(existing["anchor_date"]) == anchor.isoformat():
                    cursor.execute(
                        "UPDATE settlement_account_schedules SET account_name_snapshot = ?, updated_at = ? "
                        "WHERE owner_user_id = ? AND account_id = ?",
                        (account["account_name"], now, int(owner_user_id), account["account_id"]),
                    )
                    return self._account_payload(cursor, owner_user_id, account)
                any_bill = cursor.execute(
                    "SELECT 1 FROM settlement_bills WHERE owner_user_id = ? AND account_id = ? LIMIT 1",
                    (int(owner_user_id), account["account_id"]),
                ).fetchone()
                if any_bill:
                    raise SettlementConflictError("已有账单后不能修改账期起点", code="schedule_locked")
                latest_config = cursor.execute(
                    "SELECT partner_key, partner_name, rule_template_id, rule_version_id, fixed_exclusions_json "
                    "FROM settlement_account_config_versions WHERE owner_user_id = ? AND account_id = ? "
                    "ORDER BY effective_period_start DESC, id DESC LIMIT 1",
                    (int(owner_user_id), account["account_id"]),
                ).fetchone()
                next_revision = revision + 1
                cursor.execute(
                    "UPDATE settlement_account_schedules SET anchor_date = ?, revision = ?, account_name_snapshot = ?, updated_at = ? "
                    "WHERE owner_user_id = ? AND account_id = ? AND revision = ?",
                    (anchor.isoformat(), next_revision, account["account_name"], now,
                     int(owner_user_id), account["account_id"], revision),
                )
                cursor.execute(
                    "DELETE FROM settlement_account_config_versions WHERE owner_user_id = ? AND account_id = ?",
                    (int(owner_user_id), account["account_id"]),
                )
                if latest_config:
                    cursor.execute(
                        "INSERT INTO settlement_account_config_versions(owner_user_id, account_id, effective_period_start, partner_key, partner_name, rule_template_id, rule_version_id, fixed_exclusions_json, account_revision, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (int(owner_user_id), account["account_id"], anchor.isoformat(),
                         latest_config[0], latest_config[1], int(latest_config[2]), int(latest_config[3]),
                         latest_config[4], next_revision, now),
                    )
            return self._account_payload(cursor, owner_user_id, account)

        return self._write(operation)

    def set_assignment(self, owner_user_id: int, account_id: str, *, partner: str,
                       rule_template_id: int, fixed_exclusions: Optional[Mapping[str, Any]],
                       expected_revision: int) -> Dict[str, Any]:
        partner_key, partner_name = _partner_key(partner)
        template_id = _integer(rule_template_id, field="rule_template_id", minimum=1)
        expected = _integer(expected_revision, field="expected_revision", minimum=1)
        exclusions = fixed_exclusions or {}
        fixed = {
            "item_ids": _normalize_ids(exclusions.get("item_ids") if isinstance(exclusions, Mapping) else (), field="item_ids"),
            "order_ids": _normalize_ids(exclusions.get("order_ids") if isinstance(exclusions, Mapping) else (), field="order_ids"),
        }
        now = self.clock()

        def operation(cursor: Any):
            account = self._require_account(cursor, owner_user_id, account_id)
            schedule = self._schedule_row(cursor, owner_user_id, account["account_id"])
            if not schedule:
                raise SettlementValidationError("请先设置账期起点", code="account_unconfigured")
            if int(schedule["revision"]) != expected:
                raise SettlementConflictError("账号配置版本已变化", code="revision_conflict")
            latest_rule = self._latest_rule(cursor, owner_user_id, template_id)
            anchor = _parse_date(schedule["anchor_date"], field="anchor_date")
            current_start, next_start = self._account_period_for_changes(
                cursor, owner_user_id, account["account_id"], anchor, self.today_provider()
            )
            has_config = cursor.execute(
                "SELECT 1 FROM settlement_account_config_versions WHERE owner_user_id = ? AND account_id = ? LIMIT 1",
                (int(owner_user_id), account["account_id"]),
            ).fetchone()
            # First assignment must cover the entire schedule from the chosen
            # anchor.  This lets a newly configured account immediately settle a
            # just-finished first period when its anchor was set seven days ago.
            # Later edits are intentionally deferred to the next period.
            effective = next_start if has_config else anchor
            new_revision = int(schedule["revision"]) + 1
            cursor.execute(
                """
                INSERT INTO settlement_account_config_versions(
                    owner_user_id, account_id, effective_period_start, partner_key, partner_name,
                    rule_template_id, rule_version_id, fixed_exclusions_json, account_revision, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_user_id, account_id, effective_period_start) DO UPDATE SET
                    partner_key = excluded.partner_key,
                    partner_name = excluded.partner_name,
                    rule_template_id = excluded.rule_template_id,
                    rule_version_id = excluded.rule_version_id,
                    fixed_exclusions_json = excluded.fixed_exclusions_json,
                    account_revision = excluded.account_revision,
                    created_at = excluded.created_at
                """,
                (int(owner_user_id), account["account_id"], effective.isoformat(), partner_key, partner_name,
                 template_id, int(latest_rule["version"]["id"]), _canonical_json(fixed), new_revision, now),
            )
            cursor.execute(
                "UPDATE settlement_account_schedules SET revision = ?, account_name_snapshot = ?, updated_at = ? "
                "WHERE owner_user_id = ? AND account_id = ? AND revision = ?",
                (new_revision, account["account_name"], now, int(owner_user_id), account["account_id"], expected),
            )
            if cursor.rowcount != 1:
                raise SettlementConflictError("账号配置版本已变化", code="revision_conflict")
            return self._account_payload(cursor, owner_user_id, account)

        return self._write(operation)

    def _config_rule_payload(self, cursor: Any, owner_user_id: int,
                             config: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
        if not config:
            return None
        rule = self._rule_version(cursor, owner_user_id, int(config["rule_version_id"]))
        return {
            "version": int(rule["version"]),
            "name": str(rule["name_snapshot"]),
            "tiers": rule["tiers"],
        }

    def _account_payload(self, cursor: Any, owner_user_id: int, account: Mapping[str, Any]) -> Dict[str, Any]:
        account_id = str(account["account_id"])
        schedule = self._schedule_row(cursor, owner_user_id, account_id)
        if not schedule:
            return {
                "account_id": account_id,
                "account_name": str(account.get("account_name") or account_id),
                "schedule": None,
                "assignment": None,
                "current_period": None,
                "configured": False,
            }
        anchor = _parse_date(schedule["anchor_date"], field="anchor_date")
        current_start, current_end = self._account_period_for_changes(
            cursor, owner_user_id, account_id, anchor, self.today_provider()
        )
        next_start = current_end
        current_config = self._config_for_period(cursor, owner_user_id, account_id, current_start)
        next_config = self._config_for_period(cursor, owner_user_id, account_id, next_start)
        assignment = None
        if current_config:
            current_rule = self._config_rule_payload(cursor, owner_user_id, current_config)
            pending = bool(next_config and int(next_config["id"]) != int(current_config["id"]))
            rule_changes = bool(
                pending
                and next_config
                and int(next_config["rule_version_id"]) != int(current_config["rule_version_id"])
            )
            next_rule = (
                self._config_rule_payload(cursor, owner_user_id, next_config)
                if rule_changes else None
            )
            assignment = {
                "partner": str(current_config["partner_name"]),
                "partner_key": str(current_config["partner_key"]),
                "rule_template_id": int(current_config["rule_template_id"]),
                "fixed_exclusions": _json_load(current_config["fixed_exclusions_json"], {"item_ids": [], "order_ids": []}),
                "effective_period_start": str(current_config["effective_period_start"]),
                "current_rule": current_rule,
                "next_rule": (
                    {**(next_rule or {}), "effective_period_start": next_start.isoformat()}
                    if next_rule else None
                ),
                "pending_assignment": (
                    {
                        "partner": str(next_config["partner_name"]),
                        "partner_key": str(next_config["partner_key"]),
                        "rule_template_id": int(next_config["rule_template_id"]),
                        "fixed_exclusions": _json_load(next_config["fixed_exclusions_json"], {"item_ids": [], "order_ids": []}),
                        "effective_period_start": next_start.isoformat(),
                    }
                    if pending else None
                ),
            }
        return {
            "account_id": account_id,
            "account_name": str(account.get("account_name") or schedule["account_name_snapshot"] or account_id),
            "schedule": {"anchor_date": str(schedule["anchor_date"]), "revision": int(schedule["revision"])},
            "assignment": assignment,
            "current_period": {"period_start": current_start.isoformat(), "period_end": current_end.isoformat()},
            "configured": bool(current_config),
        }

    def get_account(self, owner_user_id: int, account_id: str) -> Dict[str, Any]:
        return self._read(lambda cursor: self._account_payload(
            cursor, owner_user_id, self._require_account(cursor, owner_user_id, account_id)
        ))

    def _source_rows(self, cursor: Any, owner_user_id: int, account_id: str,
                     start: date, end: date) -> List[Dict[str, Any]]:
        analytics_where = getattr(self.db, "_analytics_where", None)
        if not callable(analytics_where):
            raise SettlementSchemaError("数据库缺少经营统计口径")
        inclusive_end = end - timedelta(days=1)
        where_clause, params = analytics_where(
            o_alias="o",
            c_alias="c",
            start_date=start.isoformat(),
            end_date=inclusive_end.isoformat(),
            user_id=int(owner_user_id),
            include_statuses=list(DASHBOARD_ANALYTICS_STATUSES),
        )
        sql = (
            "SELECT o.order_id, COALESCE(o.item_id, ''), COALESCE(o.item_title, ''), "
            "o.order_status, o.paid_amount_fen, COALESCE(o.created_at, ''), COALESCE(o.updated_at, '') "
            "FROM orders AS o JOIN cookies AS c ON c.id = o.cookie_id "
            f"{where_clause} AND o.cookie_id = ? ORDER BY o.order_id ASC"
        )
        rows = cursor.execute(sql, [*params, str(account_id)]).fetchall()
        result: List[Dict[str, Any]] = []
        for row in rows:
            raw_amount = row[4]
            amount_issue = ""
            amount_raw = None
            if raw_amount is None:
                amount_cents = None
                amount_issue = "missing"
            elif isinstance(raw_amount, bool) or not isinstance(raw_amount, int):
                amount_cents = None
                amount_issue = "non_integer"
                amount_raw = str(raw_amount)[:100]
            elif raw_amount < 0:
                amount_cents = None
                amount_issue = "negative"
                amount_raw = str(raw_amount)
            else:
                amount_cents = int(raw_amount)
            result.append(
                {
                    "order_id": str(row[0]),
                    "item_id": str(row[1] or ""),
                    "item_title": str(row[2] or ""),
                    "order_status": str(row[3] or ""),
                    "paid_amount_cents": amount_cents,
                    "source_amount_issue": amount_issue,
                    "source_amount_raw": amount_raw,
                    "created_at": str(row[5] or ""),
                    "updated_at": str(row[6] or ""),
                }
            )
        return result

    @staticmethod
    def _source_tokens(rows: Sequence[Mapping[str, Any]]) -> tuple[str, str]:
        compact = [
            [
                row["order_id"], row["order_status"], row["paid_amount_cents"],
                row.get("source_amount_issue", ""), row.get("source_amount_raw"),
                row["updated_at"],
            ]
            for row in rows
        ]
        revision_payload = {
            "count": len(rows),
            "known": sum(1 for row in rows if row["paid_amount_cents"] is not None),
            "sum": sum(int(row["paid_amount_cents"] or 0) for row in rows),
            "max_updated_at": max((str(row["updated_at"]) for row in rows), default=""),
            "compact": compact,
        }
        revision = hashlib.sha256(_canonical_json(revision_payload).encode("utf-8")).hexdigest()[:24]
        fingerprint_rows = [
            [
                row["order_id"], row["item_id"], row["order_status"],
                row["paid_amount_cents"], row.get("source_amount_issue", ""),
                row.get("source_amount_raw"), row["created_at"], row["updated_at"],
            ]
            for row in rows
        ]
        fingerprint = "sha256:" + hashlib.sha256(
            _canonical_json(fingerprint_rows).encode("utf-8")
        ).hexdigest()
        return revision, fingerprint

    @staticmethod
    def _selectable_source(rows: Sequence[Mapping[str, Any]]) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        orders = [
            {
                "order_id": row["order_id"],
                "item_id": row["item_id"],
                "item_title": row["item_title"] or row["item_id"],
                "amount_cents": row["paid_amount_cents"],
            }
            for row in rows
        ]
        by_item: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            item_id = str(row["item_id"] or "")
            if not item_id:
                continue
            entry = by_item.setdefault(
                item_id,
                {
                    "item_id": item_id,
                    "item_title": row["item_title"] or item_id,
                    "order_count": 0,
                    "known_sum": 0,
                    "has_missing_amount": False,
                },
            )
            entry["order_count"] += 1
            if row["paid_amount_cents"] is None:
                entry["has_missing_amount"] = True
            else:
                entry["known_sum"] += int(row["paid_amount_cents"])
            if not entry["item_title"] and row["item_title"]:
                entry["item_title"] = row["item_title"]
        items = [
            {
                "item_id": value["item_id"],
                "item_title": value["item_title"],
                "order_count": value["order_count"],
                "amount_cents": None if value["has_missing_amount"] else value["known_sum"],
                "has_missing_amount": value["has_missing_amount"],
            }
            for value in by_item.values()
        ]
        items.sort(key=lambda item: (item["item_title"], item["item_id"]))
        return items, orders

    @staticmethod
    def _normalize_exclusion(exclusion: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        raw = exclusion or {}
        mode = str(raw.get("mode") or "none").strip().lower()
        if mode not in {"none", "auto", "manual"}:
            raise SettlementValidationError("exclusion.mode 无效")
        item_ids = _normalize_ids(raw.get("item_ids") if isinstance(raw, Mapping) else (), field="item_ids")
        order_ids = _normalize_ids(raw.get("order_ids") if isinstance(raw, Mapping) else (), field="order_ids")
        manual_raw = raw.get("manual_amount_cents", 0) if isinstance(raw, Mapping) else 0
        manual_amount = _integer(manual_raw or 0, field="manual_amount_cents", minimum=0, maximum=_MAX_MONEY_CENTS)
        manual_note = _normalize_text(
            raw.get("manual_note") if isinstance(raw, Mapping) else "",
            maximum=_MAX_NOTE,
        )
        if mode == "manual":
            if item_ids or order_ids:
                raise SettlementValidationError("手工排除金额与自动商品/订单选择不能同时使用")
            if manual_amount > 0 and not manual_note:
                raise SettlementValidationError("手工排除金额大于 0 时必须填写备注")
        else:
            if manual_amount or manual_note:
                raise SettlementValidationError("自动/无额外排除模式不能提交手工排除金额")
            if mode == "none" and (item_ids or order_ids):
                raise SettlementValidationError("none 模式不能提交商品/订单选择")
        return {
            "mode": mode,
            "item_ids": item_ids,
            "order_ids": order_ids,
            "manual_amount_cents": manual_amount,
            "manual_note": manual_note,
        }

    def _preview_with_cursor(
        self,
        cursor: Any,
        owner_user_id: int,
        account_id: str,
        *,
        period_start: Optional[str],
        exclusion: Optional[Mapping[str, Any]],
        polish_fee_cents: int,
        polish_fee_note: str,
        explicit_period_end: Optional[date] = None,
    ) -> Dict[str, Any]:
        account = self._require_account(cursor, owner_user_id, account_id)
        schedule = self._schedule_row(cursor, owner_user_id, account["account_id"])
        if not schedule:
            raise SettlementValidationError("请先设置账期起点", code="account_unconfigured")
        if explicit_period_end is None:
            start, end = self._aligned_period(schedule, period_start)
        else:
            if not period_start:
                raise SettlementValidationError("explicit period 必须提供 period_start")
            start = _parse_date(period_start, field="period_start")
            end = explicit_period_end
            if not isinstance(end, date) or end <= start:
                raise SettlementValidationError("explicit period 结束日期无效")
        config = self._config_for_period(cursor, owner_user_id, account["account_id"], start)
        rows = self._source_rows(cursor, owner_user_id, account["account_id"], start, end)
        source_revision, source_fingerprint = self._source_tokens(rows)
        selectable_items, selectable_orders = self._selectable_source(rows)
        normalized_exclusion = self._normalize_exclusion(exclusion)
        polish_fee = _integer(
            polish_fee_cents or 0,
            field="polish_fee_cents",
            minimum=0,
            maximum=_MAX_MONEY_CENTS,
        )
        polish_note = _normalize_text(polish_fee_note, maximum=_MAX_NOTE)
        blockers: List[Dict[str, str]] = []
        warnings: List[Dict[str, str]] = []
        if not config:
            blockers.append({"code": "account_unconfigured", "message": "该账期缺少合作人或分档规则配置"})
        missing_count = sum(1 for row in rows if row.get("source_amount_issue") == "missing")
        invalid_count = sum(
            1 for row in rows
            if row.get("source_amount_issue") in {"non_integer", "negative"}
        )
        if missing_count:
            blockers.append(
                {"code": "source_amount_missing", "message": f"同期有 {missing_count} 笔有效订单缺少可确认金额"}
            )
        if invalid_count:
            blockers.append(
                {"code": "source_amount_invalid", "message": f"同期有 {invalid_count} 笔有效订单金额不是非负整数分，请先核对源数据"}
            )
        gross = sum(int(row["paid_amount_cents"] or 0) for row in rows)

        fixed = {"item_ids": [], "order_ids": []}
        if config:
            parsed_fixed = _json_load(config["fixed_exclusions_json"], fixed)
            if isinstance(parsed_fixed, Mapping):
                fixed = {
                    "item_ids": _normalize_ids(parsed_fixed.get("item_ids"), field="fixed item_ids"),
                    "order_ids": _normalize_ids(parsed_fixed.get("order_ids"), field="fixed order_ids"),
                }
        mode = normalized_exclusion["mode"]
        matched_order_ids: List[str] = []
        if mode == "manual":
            exclusion_cents = int(normalized_exclusion["manual_amount_cents"])
        else:
            selected_items = set(fixed["item_ids"])
            selected_orders = set(fixed["order_ids"])
            if mode == "auto":
                selected_items.update(normalized_exclusion["item_ids"])
                selected_orders.update(normalized_exclusion["order_ids"])
            exclusion_rows = [
                row for row in rows
                if row["order_id"] in selected_orders or (row["item_id"] and row["item_id"] in selected_items)
            ]
            matched_order_ids = [str(row["order_id"]) for row in exclusion_rows]
            exclusion_cents = sum(int(row["paid_amount_cents"] or 0) for row in exclusion_rows)
            known_item_ids = {str(row["item_id"]) for row in rows if row["item_id"]}
            known_order_ids = {str(row["order_id"]) for row in rows}
            unmatched = sorted((selected_items - known_item_ids) | (selected_orders - known_order_ids))
            if unmatched:
                warnings.append(
                    {"code": "unmatched_exclusions", "message": f"有 {len(unmatched)} 个固定/所选排除项未命中本账期订单"}
                )
        base = gross - exclusion_cents - polish_fee
        if base < 0:
            blockers.append(
                {"code": "deductions_exceed_revenue", "message": "无关商品扣除与擦亮费合计超过同期营收，请核对"}
            )

        partner_key = str(config["partner_key"]) if config else ""
        partner_name = str(config["partner_name"]) if config else ""
        rule = self._rule_version(cursor, owner_user_id, int(config["rule_version_id"])) if config else None
        owner_share: Optional[int] = None
        partner_share: Optional[int] = None
        tier_breakdown: List[Dict[str, Any]] = []
        if not blockers and rule is not None:
            owner_share, partner_share, tier_breakdown = _split_progressive(base, rule["tiers"])
        source_snapshot = [
            {
                "order_id": row["order_id"],
                "item_id": row["item_id"],
                "item_title": row["item_title"],
                "order_status": row["order_status"],
                "paid_amount_cents": row["paid_amount_cents"],
                "source_amount_issue": row.get("source_amount_issue", ""),
                "source_amount_raw": row.get("source_amount_raw"),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]
        exclusion_input = {
            **normalized_exclusion,
            "fixed_item_ids": fixed["item_ids"],
            "fixed_order_ids": fixed["order_ids"],
            "matched_order_ids": matched_order_ids,
        }
        return {
            "account_id": account["account_id"],
            "account_name": account["account_name"],
            "partner": partner_name,
            "partner_key": partner_key,
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "gross_revenue_cents": gross,
            "exclusion_cents": exclusion_cents,
            "polish_fee_cents": polish_fee,
            "polish_fee_note": polish_note,
            "settlement_base_cents": base,
            "owner_share_cents": owner_share,
            "partner_share_cents": partner_share,
            "owner_receivable_cents": owner_share,
            "tier_breakdown": tier_breakdown,
            "source": {
                "order_count": len(rows),
                "amount_known_count": sum(1 for row in rows if row["paid_amount_cents"] is not None),
                "source_revision": source_revision,
                "source_fingerprint": source_fingerprint,
                "selectable_items": selectable_items,
                "selectable_orders": selectable_orders,
            },
            "config": {
                "config_version_id": int(config["id"]) if config else None,
                "account_revision": int(config["account_revision"]) if config else int(schedule["revision"]),
                "rule_template_id": int(config["rule_template_id"]) if config else None,
                "rule_version_id": int(config["rule_version_id"]) if config else None,
                "rule_version": int(rule["version"]) if rule else None,
                "rule_name": str(rule["name_snapshot"]) if rule else "",
                "rule_tiers": rule["tiers"] if rule else [],
            },
            "exclusion": {"input": exclusion_input, "amount_cents": exclusion_cents},
            "can_confirm": not blockers,
            "blockers": blockers,
            "warnings": warnings,
            "_source_snapshot": source_snapshot,
        }

    @staticmethod
    def _public_preview(preview: Mapping[str, Any]) -> Dict[str, Any]:
        return {key: value for key, value in preview.items() if not key.startswith("_")}

    def preview(self, owner_user_id: int, account_id: str, *, period_start: Optional[str] = None,
                exclusion: Optional[Mapping[str, Any]] = None, polish_fee_cents: int = 0,
                polish_fee_note: str = "") -> Dict[str, Any]:
        return self._read(
            lambda cursor: self._public_preview(
                self._preview_with_cursor(
                    cursor, owner_user_id, account_id, period_start=period_start,
                    exclusion=exclusion, polish_fee_cents=polish_fee_cents,
                    polish_fee_note=polish_fee_note,
                )
            )
        )

    def _assert_source_tokens(self, preview: Mapping[str, Any], source_revision: str,
                              source_fingerprint: str) -> None:
        source = preview["source"]
        if (
            str(source_revision or "") != str(source["source_revision"])
            or str(source_fingerprint or "") != str(source["source_fingerprint"])
        ):
            raise SettlementConflictError("订单源数据已变化，请重新预览", code="source_changed")

    @staticmethod
    def _period_overlap(cursor: Any, owner_user_id: int, account_id: str, start: str,
                        end: str, *, exclude_bill_id: Optional[int] = None) -> Optional[int]:
        sql = (
            "SELECT id FROM settlement_bills WHERE owner_user_id = ? AND account_id = ? "
            "AND status <> 'void' AND period_start < ? AND period_end > ?"
        )
        params: List[Any] = [int(owner_user_id), str(account_id), str(end), str(start)]
        if exclude_bill_id is not None:
            sql += " AND id <> ?"
            params.append(int(exclude_bill_id))
        sql += " ORDER BY id DESC LIMIT 1"
        row = cursor.execute(sql, params).fetchone()
        return int(row[0]) if row else None

    @staticmethod
    def _latest_void_replacement(cursor: Any, owner_user_id: int, account_id: str,
                                 start: str, end: str) -> Optional[int]:
        row = cursor.execute(
            "SELECT id FROM settlement_bills WHERE owner_user_id = ? AND account_id = ? "
            "AND status = 'void' AND period_start < ? AND period_end > ? ORDER BY id DESC LIMIT 1",
            (int(owner_user_id), str(account_id), str(end), str(start)),
        ).fetchone()
        return int(row[0]) if row else None

    def _persist_preview_values(self, preview: Mapping[str, Any]) -> Dict[str, Any]:
        config = preview["config"]
        return {
            "account_name_snapshot": preview["account_name"],
            "partner_key": preview["partner_key"],
            "partner_name": preview["partner"],
            "config_version_id": config["config_version_id"],
            "account_revision": config["account_revision"],
            "rule_template_id": config["rule_template_id"],
            "rule_version_id": config["rule_version_id"],
            "rule_name_snapshot": config["rule_name"],
            "rule_tiers_json": _canonical_json(config["rule_tiers"]),
            "exclusion_mode": preview["exclusion"]["input"]["mode"],
            "exclusion_input_json": _canonical_json(preview["exclusion"]["input"]),
            "gross_revenue_cents": preview["gross_revenue_cents"],
            "exclusion_cents": preview["exclusion_cents"],
            "polish_fee_cents": preview["polish_fee_cents"],
            "polish_fee_note": preview["polish_fee_note"],
            "settlement_base_cents": preview["settlement_base_cents"],
            "owner_share_cents": preview["owner_share_cents"],
            "partner_share_cents": preview["partner_share_cents"],
            "tier_breakdown_json": _canonical_json(preview["tier_breakdown"]),
            "source_order_count": preview["source"]["order_count"],
            "source_amount_known_count": preview["source"]["amount_known_count"],
            "source_revision": preview["source"]["source_revision"],
            "source_fingerprint": preview["source"]["source_fingerprint"],
            "source_snapshot_json": _canonical_json(preview["_source_snapshot"]),
            "blockers_json": _canonical_json(preview["blockers"]),
            "warnings_json": _canonical_json(preview["warnings"]),
        }

    def create_draft(self, owner_user_id: int, account_id: str, *, period_start: Optional[str],
                     exclusion: Optional[Mapping[str, Any]], polish_fee_cents: int,
                     polish_fee_note: str, source_revision: str,
                     source_fingerprint: str) -> Dict[str, Any]:
        now = self.clock()

        def operation(cursor: Any):
            preview = self._preview_with_cursor(
                cursor, owner_user_id, account_id, period_start=period_start,
                exclusion=exclusion, polish_fee_cents=polish_fee_cents,
                polish_fee_note=polish_fee_note,
            )
            self._assert_source_tokens(preview, source_revision, source_fingerprint)
            start = preview["period_start"]
            end = preview["period_end"]
            self._guard_legacy_monthly_write(
                cursor,
                owner_user_id,
                preview["account_id"],
                _parse_date(start, field="period_start"),
                _parse_date(end, field="period_end"),
            )
            if self._period_overlap(cursor, owner_user_id, preview["account_id"], start, end):
                raise SettlementConflictError("该账号账期已有未作废账单", code="period_overlap")
            replacement = self._latest_void_replacement(
                cursor, owner_user_id, preview["account_id"], start, end
            )
            values = self._persist_preview_values(preview)
            columns = [
                "owner_user_id", "account_id", "period_start", "period_end", "status", "bill_revision",
                "replaces_bill_id", *values.keys(), "created_at", "updated_at",
            ]
            params = [
                int(owner_user_id), preview["account_id"], start, end, "draft", 1,
                replacement, *values.values(), now, now,
            ]
            placeholders = ",".join("?" for _ in columns)
            cursor.execute(
                f"INSERT INTO settlement_bills({','.join(columns)}) VALUES ({placeholders})",
                params,
            )
            return self._bill_payload(cursor, owner_user_id, int(cursor.lastrowid), include_receipts=True)

        return self._write(operation)

    def update_draft(self, owner_user_id: int, bill_id: int, *, bill_revision: int,
                     exclusion: Optional[Mapping[str, Any]], polish_fee_cents: int,
                     polish_fee_note: str, source_revision: str,
                     source_fingerprint: str) -> Dict[str, Any]:
        expected = _integer(bill_revision, field="bill_revision", minimum=1)
        now = self.clock()

        def operation(cursor: Any):
            bill = self._bill_row(cursor, owner_user_id, bill_id)
            if bill["status"] != "draft":
                raise SettlementConflictError("只有草稿可以编辑", code="bill_not_draft")
            self._guard_legacy_monthly_write(
                cursor,
                owner_user_id,
                str(bill["account_id"]),
                _parse_date(bill["period_start"], field="period_start"),
                _parse_date(bill["period_end"], field="period_end"),
            )
            if int(bill["bill_revision"]) != expected:
                raise SettlementConflictError("账单已被其他操作修改", code="revision_conflict")
            preview = self._preview_with_cursor(
                cursor, owner_user_id, bill["account_id"], period_start=bill["period_start"],
                exclusion=exclusion, polish_fee_cents=polish_fee_cents,
                polish_fee_note=polish_fee_note,
            )
            self._assert_source_tokens(preview, source_revision, source_fingerprint)
            values = self._persist_preview_values(preview)
            assignments = [f"{column} = ?" for column in values]
            cursor.execute(
                f"UPDATE settlement_bills SET {', '.join(assignments)}, bill_revision = bill_revision + 1, updated_at = ? "
                "WHERE id = ? AND owner_user_id = ? AND status = 'draft' AND bill_revision = ?",
                [*values.values(), now, int(bill_id), int(owner_user_id), expected],
            )
            if cursor.rowcount != 1:
                raise SettlementConflictError("账单已被其他操作修改", code="revision_conflict")
            return self._bill_payload(cursor, owner_user_id, bill_id, include_receipts=True)

        return self._write(operation)

    def _bill_row(self, cursor: Any, owner_user_id: int, bill_id: int) -> Dict[str, Any]:
        cursor.execute(
            "SELECT * FROM settlement_bills WHERE id = ? AND owner_user_id = ?",
            (int(bill_id), int(owner_user_id)),
        )
        row = cursor.fetchone()
        if not row:
            raise SettlementNotFoundError("账单不存在")
        return self._row(cursor, row)

    def _payment_summary(self, cursor: Any, bill: Mapping[str, Any]) -> Dict[str, int]:
        received = int(
            cursor.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM settlement_receipts "
                "WHERE owner_user_id = ? AND bill_id = ? AND status = 'active'",
                (int(bill["owner_user_id"]), int(bill["id"])),
            ).fetchone()[0]
            or 0
        )
        receivable = int(bill["owner_share_cents"] or 0)
        outstanding = receivable - received if bill["status"] == "confirmed" else 0
        return {
            "receivable_cents": receivable,
            "received_cents": received,
            "outstanding_cents": outstanding,
        }

    def _receipt_payload(self, row: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "id": int(row["id"]),
            "bill_id": int(row["bill_id"]),
            "idempotency_key": str(row["idempotency_key"]),
            "amount_cents": int(row["amount_cents"]),
            "note": str(row["note"] or ""),
            "status": str(row["status"]),
            "void_reason": str(row["void_reason"] or ""),
            "created_at": row["created_at"],
            "voided_at": row["voided_at"],
        }

    def _bill_payload(self, cursor: Any, owner_user_id: int, bill_id: int,
                      *, include_receipts: bool = False) -> Dict[str, Any]:
        bill = self._bill_row(cursor, owner_user_id, bill_id)
        payment = self._payment_summary(cursor, bill)
        payload = {
            "id": int(bill["id"]),
            "account_id": str(bill["account_id"]),
            "account_name": str(bill["account_name_snapshot"] or bill["account_id"]),
            "partner": str(bill["partner_name"] or ""),
            "partner_key": str(bill["partner_key"] or ""),
            "period_start": str(bill["period_start"]),
            "period_end": str(bill["period_end"]),
            "status": str(bill["status"]),
            "revision": int(bill["bill_revision"]),
            "replaces_bill_id": int(bill["replaces_bill_id"]) if bill["replaces_bill_id"] is not None else None,
            "gross_revenue_cents": int(bill["gross_revenue_cents"]),
            "exclusion_cents": int(bill["exclusion_cents"]),
            "polish_fee_cents": int(bill["polish_fee_cents"]),
            "polish_fee_note": str(bill["polish_fee_note"] or ""),
            "settlement_base_cents": int(bill["settlement_base_cents"]),
            "owner_share_cents": int(bill["owner_share_cents"]) if bill["owner_share_cents"] is not None else None,
            "partner_share_cents": int(bill["partner_share_cents"]) if bill["partner_share_cents"] is not None else None,
            "owner_receivable_cents": int(bill["owner_share_cents"]) if bill["owner_share_cents"] is not None else None,
            "tier_breakdown": _json_load(bill["tier_breakdown_json"], []),
            "rule": {
                "template_id": int(bill["rule_template_id"]) if bill["rule_template_id"] is not None else None,
                "version_id": int(bill["rule_version_id"]) if bill["rule_version_id"] is not None else None,
                "name": str(bill["rule_name_snapshot"] or ""),
                "tiers": _json_load(bill["rule_tiers_json"], []),
            },
            "exclusion": {
                "mode": str(bill["exclusion_mode"]),
                "amount_cents": int(bill["exclusion_cents"]),
                "input": _json_load(bill["exclusion_input_json"], {}),
            },
            "source": {
                "order_count": int(bill["source_order_count"]),
                "amount_known_count": int(bill["source_amount_known_count"]),
                "source_revision": str(bill["source_revision"]),
                "source_fingerprint": str(bill["source_fingerprint"]),
            },
            "blockers": _json_load(bill["blockers_json"], []),
            "warnings": _json_load(bill["warnings_json"], []),
            "can_confirm": not _json_load(bill["blockers_json"], []),
            "confirmed_at": bill["confirmed_at"],
            "voided_at": bill["voided_at"],
            "void_reason": str(bill["void_reason"] or ""),
            "created_at": bill["created_at"],
            "updated_at": bill["updated_at"],
            **payment,
        }
        if self._monthly_tables_present(cursor):
            cursor.execute(
                "SELECT id, version, bill_id, period_start, period_end_exclusive, cutoff_date, "
                "polish_cumulative_cents, polish_baseline_cents, polish_fee_cents, baseline_kind, "
                "baseline_entry_id, confirmed_at FROM settlement_monthly_entries "
                "WHERE owner_user_id = ? AND bill_id = ? LIMIT 1",
                (int(owner_user_id), int(bill_id)),
            )
            monthly_row = cursor.fetchone()
            if monthly_row:
                monthly = self._row(cursor, monthly_row)
                inclusive_end = _parse_date(
                    monthly["period_end_exclusive"], field="period_end_exclusive"
                ) - timedelta(days=1)
                payload["monthly"] = {
                    "id": int(monthly["id"]),
                    "version": int(monthly["version"]),
                    "bill_id": int(monthly["bill_id"]),
                    "period_start": str(monthly["period_start"]),
                    "period_end": inclusive_end.isoformat(),
                    "cutoff_date": str(monthly["cutoff_date"]),
                    "polish_cumulative_cents": int(monthly["polish_cumulative_cents"]),
                    "polish_baseline_cents": int(monthly["polish_baseline_cents"]),
                    "polish_fee_cents": int(monthly["polish_fee_cents"]),
                    "baseline_kind": str(monthly["baseline_kind"]),
                    "baseline_entry_id": (
                        int(monthly["baseline_entry_id"])
                        if monthly["baseline_entry_id"] is not None else None
                    ),
                    "confirmed_at": monthly["confirmed_at"],
                }
        if include_receipts:
            cursor.execute(
                "SELECT * FROM settlement_receipts WHERE owner_user_id = ? AND bill_id = ? ORDER BY id ASC",
                (int(owner_user_id), int(bill_id)),
            )
            payload["receipts"] = [self._receipt_payload(self._row(cursor, row)) for row in cursor.fetchall()]
            payload["source_snapshot"] = _json_load(bill["source_snapshot_json"], [])
        return payload

    def confirm_bill(self, owner_user_id: int, bill_id: int, *, bill_revision: int,
                     source_revision: str, source_fingerprint: str) -> Dict[str, Any]:
        expected = _integer(bill_revision, field="bill_revision", minimum=1)
        now = self.clock()

        def operation(cursor: Any):
            bill = self._bill_row(cursor, owner_user_id, bill_id)
            if bill["status"] == "confirmed":
                if (
                    str(source_revision) == str(bill["source_revision"])
                    and str(source_fingerprint) == str(bill["source_fingerprint"])
                ):
                    return self._bill_payload(cursor, owner_user_id, bill_id, include_receipts=True)
                raise SettlementConflictError("账单已确认", code="bill_not_draft")
            if bill["status"] != "draft":
                raise SettlementConflictError("只有草稿可以确认", code="bill_not_draft")
            self._guard_legacy_monthly_write(
                cursor,
                owner_user_id,
                str(bill["account_id"]),
                _parse_date(bill["period_start"], field="period_start"),
                _parse_date(bill["period_end"], field="period_end"),
            )
            if int(bill["bill_revision"]) != expected:
                raise SettlementConflictError("账单已被其他操作修改", code="revision_conflict")
            blockers = _json_load(bill["blockers_json"], [])
            if blockers:
                code = str((blockers[0] or {}).get("code") or "account_unconfigured")
                raise SettlementConflictError("账单仍有待核对项，不能确认", code=code)
            if bill["owner_share_cents"] is None or bill["partner_share_cents"] is None:
                raise SettlementConflictError("账单缺少可确认分成金额", code="account_unconfigured")
            if (
                str(source_revision or "") != str(bill["source_revision"])
                or str(source_fingerprint or "") != str(bill["source_fingerprint"])
            ):
                raise SettlementConflictError("客户端源数据版本已过期", code="source_changed")
            # A historical bill remains readable after deletion/reassignment, but
            # an unconfirmed draft may only be confirmed while the source account
            # still belongs to this owner.  This also closes the zero-order case
            # where the empty source hash would otherwise remain unchanged.
            self._require_account(cursor, owner_user_id, str(bill["account_id"]))
            current_rows = self._source_rows(
                cursor, owner_user_id, bill["account_id"],
                _parse_date(bill["period_start"], field="period_start"),
                _parse_date(bill["period_end"], field="period_end"),
            )
            current_revision, current_fingerprint = self._source_tokens(current_rows)
            if (
                current_revision != str(bill["source_revision"])
                or current_fingerprint != str(bill["source_fingerprint"])
            ):
                raise SettlementConflictError("订单源数据已变化，请重新预览并更新草稿", code="source_changed")
            cursor.execute(
                "UPDATE settlement_bills SET status = 'confirmed', bill_revision = bill_revision + 1, confirmed_at = ?, updated_at = ? "
                "WHERE id = ? AND owner_user_id = ? AND status = 'draft' AND bill_revision = ?",
                (now, now, int(bill_id), int(owner_user_id), expected),
            )
            if cursor.rowcount != 1:
                raise SettlementConflictError("账单已被其他操作修改", code="revision_conflict")
            return self._bill_payload(cursor, owner_user_id, bill_id, include_receipts=True)

        return self._write(operation)

    def void_bill(self, owner_user_id: int, bill_id: int, *, bill_revision: int,
                  reason: str) -> Dict[str, Any]:
        expected = _integer(bill_revision, field="bill_revision", minimum=1)
        void_reason = _normalize_text(reason, maximum=_MAX_NOTE, required=True)
        now = self.clock()

        def operation(cursor: Any):
            bill = self._bill_row(cursor, owner_user_id, bill_id)
            if bill["status"] == "void":
                return self._bill_payload(cursor, owner_user_id, bill_id, include_receipts=True)
            if int(bill["bill_revision"]) != expected:
                raise SettlementConflictError("账单已被其他操作修改", code="revision_conflict")
            active_receipt = cursor.execute(
                "SELECT 1 FROM settlement_receipts WHERE owner_user_id = ? AND bill_id = ? AND status = 'active' LIMIT 1",
                (int(owner_user_id), int(bill_id)),
            ).fetchone()
            if active_receipt:
                raise SettlementConflictError("请先撤销该账单的活动收款记录", code="receipt_exists")
            if self._monthly_tables_present(cursor):
                referenced = cursor.execute(
                    "SELECT 1 FROM settlement_monthly_entries AS source "
                    "JOIN settlement_monthly_entries AS downstream "
                    "ON downstream.owner_user_id = source.owner_user_id AND downstream.baseline_entry_id = source.id "
                    "JOIN settlement_bills AS downstream_bill ON downstream_bill.id = downstream.bill_id "
                    "AND downstream_bill.owner_user_id = downstream.owner_user_id "
                    "WHERE source.owner_user_id = ? AND source.bill_id = ? "
                    "AND downstream_bill.status = 'confirmed' LIMIT 1",
                    (int(owner_user_id), int(bill_id)),
                ).fetchone()
                if referenced:
                    raise SettlementConflictError(
                        "该账单累计值已被后续月内账期作为基准引用，不能作废",
                        code="monthly_baseline_in_use",
                    )
            cursor.execute(
                "UPDATE settlement_bills SET status = 'void', bill_revision = bill_revision + 1, void_reason = ?, voided_at = ?, updated_at = ? "
                "WHERE id = ? AND owner_user_id = ? AND status <> 'void' AND bill_revision = ?",
                (void_reason, now, now, int(bill_id), int(owner_user_id), expected),
            )
            if cursor.rowcount != 1:
                raise SettlementConflictError("账单已被其他操作修改", code="revision_conflict")
            return self._bill_payload(cursor, owner_user_id, bill_id, include_receipts=True)

        return self._write(operation)

    def get_bill(self, owner_user_id: int, bill_id: int) -> Dict[str, Any]:
        return self._read(lambda cursor: self._bill_payload(
            cursor, owner_user_id, bill_id, include_receipts=True
        ))

    def list_bills(self, owner_user_id: int, *, account_id: str = "", partner_key: str = "",
                   status: str = "", start_date: str = "", end_date: str = "",
                   limit: int = 100, offset: int = 0) -> Dict[str, Any]:
        limit_value = _integer(limit, field="limit", minimum=1, maximum=200)
        offset_value = _integer(offset, field="offset", minimum=0, maximum=1_000_000)
        clauses = ["owner_user_id = ?"]
        params: List[Any] = [int(owner_user_id)]
        if account_id:
            clauses.append("account_id = ?")
            params.append(_normalize_text(account_id, maximum=180, required=True))
        if partner_key:
            clauses.append("partner_key = ?")
            params.append(_partner_key(partner_key)[0])
        if status:
            normalized_status = str(status).strip().lower()
            if normalized_status not in {"draft", "confirmed", "void"}:
                raise SettlementValidationError("status 无效")
            clauses.append("status = ?")
            params.append(normalized_status)
        if start_date:
            clauses.append("period_start >= ?")
            params.append(_parse_date(start_date, field="start_date").isoformat())
        if end_date:
            end = _parse_date(end_date, field="end_date")
            clauses.append("period_start <= ?")
            params.append(end.isoformat())
        where = " AND ".join(clauses)

        def operation(cursor: Any):
            total = int(cursor.execute(
                f"SELECT COUNT(*) FROM settlement_bills WHERE {where}", params
            ).fetchone()[0])
            ids = [
                int(row[0])
                for row in cursor.execute(
                    f"SELECT id FROM settlement_bills WHERE {where} ORDER BY period_start DESC, id DESC LIMIT ? OFFSET ?",
                    [*params, limit_value, offset_value],
                ).fetchall()
            ]
            return {
                "items": [self._bill_payload(cursor, owner_user_id, bill_id) for bill_id in ids],
                "total": total,
                "limit": limit_value,
                "offset": offset_value,
            }

        return self._read(operation)

    def partner_summary(self, owner_user_id: int) -> List[Dict[str, Any]]:
        def operation(cursor: Any):
            cursor.execute(
                "SELECT * FROM settlement_bills WHERE owner_user_id = ? AND status = 'confirmed' ORDER BY id",
                (int(owner_user_id),),
            )
            bill_columns = [column[0] for column in cursor.description]
            bill_rows = cursor.fetchall()
            groups: Dict[str, Dict[str, Any]] = {}
            for row in bill_rows:
                bill = dict(zip(bill_columns, row))
                key = str(bill["partner_key"] or "")
                if not key:
                    continue
                group = groups.setdefault(
                    key,
                    {
                        "partner_key": key,
                        "partner": str(bill["partner_name"] or key),
                        "account_ids": set(),
                        "bill_count": 0,
                        "confirmed_owner_share_cents": 0,
                        "confirmed_partner_share_cents": 0,
                        "received_cents": 0,
                        "outstanding_cents": 0,
                    },
                )
                group["account_ids"].add(str(bill["account_id"]))
                group["bill_count"] += 1
                group["confirmed_owner_share_cents"] += int(bill["owner_share_cents"] or 0)
                group["confirmed_partner_share_cents"] += int(bill["partner_share_cents"] or 0)
                payment = self._payment_summary(cursor, bill)
                group["received_cents"] += payment["received_cents"]
                group["outstanding_cents"] += payment["outstanding_cents"]
            result = []
            for value in groups.values():
                accounts = value.pop("account_ids")
                value["account_count"] = len(accounts)
                result.append(value)
            result.sort(key=lambda item: (item["partner"].casefold(), item["partner_key"]))
            return result

        return self._read(operation)

    def bootstrap(self, owner_user_id: int) -> Dict[str, Any]:
        def operation(cursor: Any):
            try:
                rows = cursor.execute(
                    "SELECT id, COALESCE(NULLIF(TRIM(remark), ''), NULLIF(TRIM(xianyu_nick), ''), id) "
                    "FROM cookies WHERE user_id = ? ORDER BY id",
                    (int(owner_user_id),),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = cursor.execute(
                    "SELECT id, id FROM cookies WHERE user_id = ? ORDER BY id",
                    (int(owner_user_id),),
                ).fetchall()
            accounts = [
                self._account_payload(
                    cursor,
                    owner_user_id,
                    {"account_id": str(row[0]), "account_name": str(row[1] or row[0])},
                )
                for row in rows
            ]
            rule_ids = [
                int(row[0])
                for row in cursor.execute(
                    "SELECT id FROM settlement_rule_templates WHERE owner_user_id = ? AND active = 1 ORDER BY id",
                    (int(owner_user_id),),
                ).fetchall()
            ]
            rules = [self._rule_template_payload(cursor, owner_user_id, rule_id) for rule_id in rule_ids]
            partners = {item["partner_key"]: item for item in self._partner_summary_with_cursor(cursor, owner_user_id)}
            # Include configured partners even before their first confirmed bill.
            for account in accounts:
                assignment = account.get("assignment") or {}
                key = str(assignment.get("partner_key") or "")
                if not key:
                    continue
                partners.setdefault(
                    key,
                    {
                        "partner_key": key,
                        "partner": assignment.get("partner") or key,
                        "account_count": 0,
                        "bill_count": 0,
                        "confirmed_owner_share_cents": 0,
                        "confirmed_partner_share_cents": 0,
                        "received_cents": 0,
                        "outstanding_cents": 0,
                    },
                )
            account_counts: Dict[str, set[str]] = {key: set() for key in partners}
            for account in accounts:
                assignment = account.get("assignment") or {}
                key = str(assignment.get("partner_key") or "")
                if key in account_counts:
                    account_counts[key].add(str(account["account_id"]))
            for key, account_ids in account_counts.items():
                partners[key]["account_count"] = max(int(partners[key].get("account_count") or 0), len(account_ids))
            counts = {"draft": 0, "confirmed": 0, "void": 0}
            for status, count in cursor.execute(
                "SELECT status, COUNT(*) FROM settlement_bills WHERE owner_user_id = ? GROUP BY status",
                (int(owner_user_id),),
            ).fetchall():
                counts[str(status)] = int(count)
            return {
                "accounts": accounts,
                "rule_templates": rules,
                "partners": sorted(partners.values(), key=lambda item: (str(item["partner"]).casefold(), item["partner_key"])),
                "bill_counts": counts,
            }

        return self._read(operation)

    def _partner_summary_with_cursor(self, cursor: Any, owner_user_id: int) -> List[Dict[str, Any]]:
        cursor.execute(
            "SELECT * FROM settlement_bills WHERE owner_user_id = ? AND status = 'confirmed' ORDER BY id",
            (int(owner_user_id),),
        )
        bill_columns = [column[0] for column in cursor.description]
        bill_rows = cursor.fetchall()
        groups: Dict[str, Dict[str, Any]] = {}
        for raw in bill_rows:
            bill = dict(zip(bill_columns, raw))
            key = str(bill["partner_key"] or "")
            if not key:
                continue
            group = groups.setdefault(
                key,
                {
                    "partner_key": key,
                    "partner": str(bill["partner_name"] or key),
                    "account_ids": set(),
                    "bill_count": 0,
                    "confirmed_owner_share_cents": 0,
                    "confirmed_partner_share_cents": 0,
                    "received_cents": 0,
                    "outstanding_cents": 0,
                },
            )
            group["account_ids"].add(str(bill["account_id"]))
            group["bill_count"] += 1
            group["confirmed_owner_share_cents"] += int(bill["owner_share_cents"] or 0)
            group["confirmed_partner_share_cents"] += int(bill["partner_share_cents"] or 0)
            payment = self._payment_summary(cursor, bill)
            group["received_cents"] += payment["received_cents"]
            group["outstanding_cents"] += payment["outstanding_cents"]
        result = []
        for value in groups.values():
            accounts = value.pop("account_ids")
            value["account_count"] = len(accounts)
            result.append(value)
        return result

    def source_diff(self, owner_user_id: int, bill_id: int) -> Dict[str, Any]:
        def operation(cursor: Any):
            bill = self._bill_row(cursor, owner_user_id, bill_id)
            if not self._account_owned(cursor, owner_user_id, bill["account_id"]):
                return {"available": False, "reason": "account_no_longer_owned", "changed": None}
            start = _parse_date(bill["period_start"], field="period_start")
            end = _parse_date(bill["period_end"], field="period_end")
            current_rows = self._source_rows(cursor, owner_user_id, bill["account_id"], start, end)
            current_revision, current_fingerprint = self._source_tokens(current_rows)
            old_rows = _json_load(bill["source_snapshot_json"], [])
            old_by_id = {str(row.get("order_id")): row for row in old_rows if isinstance(row, Mapping)}
            new_by_id = {str(row["order_id"]): row for row in current_rows}
            added = sorted(set(new_by_id) - set(old_by_id))
            removed = sorted(set(old_by_id) - set(new_by_id))
            changed_ids = sorted(
                order_id
                for order_id in set(old_by_id) & set(new_by_id)
                if _canonical_json(old_by_id[order_id]) != _canonical_json(new_by_id[order_id])
            )
            current_gross = sum(int(row["paid_amount_cents"] or 0) for row in current_rows)
            return {
                "available": True,
                "changed": bool(
                    current_revision != str(bill["source_revision"])
                    or current_fingerprint != str(bill["source_fingerprint"])
                ),
                "old_source_revision": str(bill["source_revision"]),
                "new_source_revision": current_revision,
                "old_source_fingerprint": str(bill["source_fingerprint"]),
                "new_source_fingerprint": current_fingerprint,
                "old_gross_revenue_cents": int(bill["gross_revenue_cents"]),
                "new_gross_revenue_cents": current_gross,
                "gross_revenue_delta_cents": current_gross - int(bill["gross_revenue_cents"]),
                "current_amount_known_count": sum(1 for row in current_rows if row["paid_amount_cents"] is not None),
                "current_order_count": len(current_rows),
                "added_order_ids": added,
                "removed_order_ids": removed,
                "changed_order_ids": changed_ids,
            }

        return self._read(operation)

    def create_receipt(self, owner_user_id: int, bill_id: int, *, idempotency_key: str,
                       amount_cents: int, note: str = "") -> Dict[str, Any]:
        key = _normalize_text(idempotency_key, maximum=160, required=True)
        amount = _integer(amount_cents, field="amount_cents", minimum=1, maximum=_MAX_MONEY_CENTS)
        normalized_note = _normalize_text(note, maximum=_MAX_NOTE)
        now = self.clock()

        def operation(cursor: Any):
            bill = self._bill_row(cursor, owner_user_id, bill_id)
            if bill["status"] != "confirmed":
                raise SettlementConflictError("只有已确认账单可以记录收款", code="bill_not_confirmed")
            cursor.execute(
                "SELECT * FROM settlement_receipts WHERE owner_user_id = ? AND idempotency_key = ?",
                (int(owner_user_id), key),
            )
            existing_row = cursor.fetchone()
            if existing_row:
                existing = self._row(cursor, existing_row)
                if int(existing["bill_id"]) != int(bill_id) or int(existing["amount_cents"]) != amount:
                    raise SettlementConflictError("幂等键已被另一笔收款使用", code="idempotency_conflict")
                return {
                    "receipt": self._receipt_payload(existing),
                    "payment": self._payment_summary(cursor, bill),
                }
            payment = self._payment_summary(cursor, bill)
            if payment["received_cents"] + amount > payment["receivable_cents"]:
                raise SettlementConflictError("收款累计不能超过本方应收", code="overpayment")
            receipt = self._insert_receipt_row(
                cursor,
                owner_user_id=int(owner_user_id),
                bill_id=int(bill_id),
                idempotency_key=key,
                amount_cents=amount,
                note=normalized_note,
                created_at=now,
            )
            return {
                "receipt": self._receipt_payload(receipt),
                "payment": self._payment_summary(cursor, bill),
            }

        return self._write(operation)

    def _insert_receipt_row(
        self,
        cursor: Any,
        *,
        owner_user_id: int,
        bill_id: int,
        idempotency_key: str,
        amount_cents: int,
        note: str,
        created_at: float,
    ) -> Dict[str, Any]:
        receipt_id = int(
            cursor.execute(
                "INSERT INTO settlement_receipts(owner_user_id, bill_id, idempotency_key, amount_cents, note, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'active', ?)",
                (
                    int(owner_user_id),
                    int(bill_id),
                    str(idempotency_key),
                    int(amount_cents),
                    str(note),
                    float(created_at),
                ),
            ).lastrowid
        )
        cursor.execute("SELECT * FROM settlement_receipts WHERE id = ?", (receipt_id,))
        row = cursor.fetchone()
        if not row:
            raise SettlementSchemaError("收款记录写入后无法读取")
        return self._row(cursor, row)

    @staticmethod
    def _normalize_transfer_allocations(
        allocations: Sequence[Mapping[str, Any]],
    ) -> List[Dict[str, int]]:
        if (
            not isinstance(allocations, Sequence)
            or isinstance(allocations, (str, bytes))
            or not allocations
        ):
            raise SettlementValidationError("合并收款至少需要 1 个账单分配", code="transfer_allocations_invalid")
        if len(allocations) > _MAX_TRANSFER_ALLOCATIONS:
            raise SettlementValidationError(
                f"合并收款最多 {_MAX_TRANSFER_ALLOCATIONS} 个账单分配",
                code="transfer_allocations_invalid",
            )
        result: List[Dict[str, int]] = []
        seen_bill_ids: set[int] = set()
        for raw in allocations:
            if not isinstance(raw, Mapping):
                raise SettlementValidationError("账单分配格式无效", code="transfer_allocations_invalid")
            bill_id = _integer(raw.get("bill_id"), field="bill_id", minimum=1)
            if bill_id in seen_bill_ids:
                raise SettlementValidationError("同一账单不能重复分配", code="duplicate_bill")
            seen_bill_ids.add(bill_id)
            result.append(
                {
                    "bill_id": bill_id,
                    "amount_cents": _integer(
                        raw.get("amount_cents"),
                        field="allocation.amount_cents",
                        minimum=1,
                        maximum=_MAX_MONEY_CENTS,
                    ),
                    "expected_outstanding_cents": _integer(
                        raw.get("expected_outstanding_cents"),
                        field="expected_outstanding_cents",
                        minimum=0,
                        maximum=_MAX_MONEY_CENTS,
                    ),
                }
            )
        return result

    @staticmethod
    def _transfer_receipt_keys(
        user_idempotency_key: str,
        canonical_payload: Mapping[str, Any],
        allocations: Sequence[Mapping[str, int]],
    ) -> tuple[str, Dict[int, str]]:
        user_key_hash = hashlib.sha256(user_idempotency_key.encode("utf-8")).hexdigest()
        payload_hash = hashlib.sha256(
            _canonical_json(canonical_payload).encode("utf-8")
        ).hexdigest()[:32]
        prefix = f"transfer:{user_key_hash}:"
        batch_prefix = f"{prefix}{payload_hash}:"
        return prefix, {
            int(allocation["bill_id"]): f"{batch_prefix}{int(allocation['bill_id'])}"
            for allocation in allocations
        }

    def create_transfer(
        self,
        owner_user_id: int,
        *,
        partner_key: str,
        idempotency_key: str,
        amount_cents: int,
        note: str = "",
        allocations: Sequence[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        normalized_partner_key = _partner_key(partner_key)[0]
        user_key = _normalize_text(idempotency_key, maximum=160, required=True)
        total_amount = _integer(
            amount_cents,
            field="amount_cents",
            minimum=1,
            maximum=_MAX_MONEY_CENTS,
        )
        normalized_note = _normalize_text(note, maximum=_MAX_NOTE)
        normalized_allocations = self._normalize_transfer_allocations(allocations)
        if sum(item["amount_cents"] for item in normalized_allocations) != total_amount:
            raise SettlementValidationError(
                "分配金额合计必须等于本次合并收款总额",
                code="transfer_amount_mismatch",
            )
        canonical_allocations = sorted(
            normalized_allocations,
            key=lambda item: item["bill_id"],
        )
        canonical_payload = {
            "partner_key": normalized_partner_key,
            "amount_cents": total_amount,
            "note": normalized_note,
            "allocations": canonical_allocations,
        }
        transfer_prefix, receipt_keys = self._transfer_receipt_keys(
            user_key,
            canonical_payload,
            canonical_allocations,
        )
        now = self.clock()

        def transfer_payload(
            cursor: Any,
            receipt_rows: Mapping[int, Mapping[str, Any]],
            *,
            replayed: bool,
        ) -> Dict[str, Any]:
            receipts = []
            for allocation in normalized_allocations:
                bill_id = int(allocation["bill_id"])
                bill = self._bill_row(cursor, owner_user_id, bill_id)
                row = receipt_rows[bill_id]
                receipts.append(
                    {
                        "receipt": self._receipt_payload(row),
                        "payment": self._payment_summary(cursor, bill),
                    }
                )
            return {
                "replayed": replayed,
                "transfer": {
                    "idempotency_key": user_key,
                    "partner_key": normalized_partner_key,
                    "amount_cents": total_amount,
                    "note": normalized_note,
                    "receipts": receipts,
                },
            }

        def operation(cursor: Any):
            cursor.execute(
                "SELECT * FROM settlement_receipts "
                "WHERE owner_user_id = ? AND idempotency_key LIKE ? ORDER BY id ASC",
                (int(owner_user_id), transfer_prefix + "%"),
            )
            existing_rows = [self._row(cursor, row) for row in cursor.fetchall()]
            if existing_rows:
                expected_keys = set(receipt_keys.values())
                actual_keys = {str(row["idempotency_key"]) for row in existing_rows}
                if actual_keys != expected_keys or len(existing_rows) != len(receipt_keys):
                    raise SettlementConflictError(
                        "幂等键已被另一笔合并收款使用",
                        code="idempotency_conflict",
                    )
                expected_by_key = {
                    receipt_keys[int(item["bill_id"])]: item
                    for item in canonical_allocations
                }
                rows_by_bill: Dict[int, Dict[str, Any]] = {}
                for row in existing_rows:
                    key = str(row["idempotency_key"])
                    expected_allocation = expected_by_key.get(key)
                    if (
                        expected_allocation is None
                        or int(row["bill_id"]) != int(expected_allocation["bill_id"])
                        or int(row["amount_cents"]) != int(expected_allocation["amount_cents"])
                        or str(row["note"] or "") != normalized_note
                        or str(row["status"]) != "active"
                    ):
                        raise SettlementConflictError(
                            "合并收款幂等记录已变化，不能自动恢复或重记",
                            code="idempotency_conflict",
                        )
                    bill = self._bill_row(cursor, owner_user_id, int(row["bill_id"]))
                    if (
                        bill["status"] != "confirmed"
                        or str(bill["partner_key"] or "") != normalized_partner_key
                    ):
                        raise SettlementConflictError(
                            "合并收款对应账单状态已变化",
                            code="idempotency_conflict",
                        )
                    rows_by_bill[int(row["bill_id"])] = row
                return transfer_payload(cursor, rows_by_bill, replayed=True)

            for allocation in normalized_allocations:
                bill_id = int(allocation["bill_id"])
                bill = self._bill_row(cursor, owner_user_id, bill_id)
                if bill["status"] != "confirmed":
                    raise SettlementConflictError(
                        "只有已确认账单可以记录合并收款",
                        code="bill_not_confirmed",
                    )
                if str(bill["partner_key"] or "") != normalized_partner_key:
                    raise SettlementConflictError(
                        "合并收款只能分配到同一合作人的账单",
                        code="partner_mismatch",
                    )
                payment = self._payment_summary(cursor, bill)
                if payment["outstanding_cents"] != int(allocation["expected_outstanding_cents"]):
                    raise SettlementConflictError(
                        "账单待收金额已变化，请刷新后重新分配",
                        code="outstanding_changed",
                    )
                if int(allocation["amount_cents"]) > payment["outstanding_cents"]:
                    raise SettlementConflictError(
                        "收款累计不能超过本方应收",
                        code="overpayment",
                    )
            receipt_rows: Dict[int, Dict[str, Any]] = {}
            for allocation in normalized_allocations:
                bill_id = int(allocation["bill_id"])
                receipt_rows[bill_id] = self._insert_receipt_row(
                    cursor,
                    owner_user_id=int(owner_user_id),
                    bill_id=bill_id,
                    idempotency_key=receipt_keys[bill_id],
                    amount_cents=int(allocation["amount_cents"]),
                    note=normalized_note,
                    created_at=now,
                )
            return transfer_payload(cursor, receipt_rows, replayed=False)

        return self._write(operation)

    def void_receipt(self, owner_user_id: int, bill_id: int, receipt_id: int, *, reason: str) -> Dict[str, Any]:
        void_reason = _normalize_text(reason, maximum=_MAX_NOTE, required=True)
        now = self.clock()

        def operation(cursor: Any):
            bill = self._bill_row(cursor, owner_user_id, bill_id)
            cursor.execute(
                "SELECT * FROM settlement_receipts WHERE id = ? AND owner_user_id = ? AND bill_id = ?",
                (int(receipt_id), int(owner_user_id), int(bill_id)),
            )
            row = cursor.fetchone()
            if not row:
                raise SettlementNotFoundError("收款记录不存在")
            receipt = self._row(cursor, row)
            if receipt["status"] != "void":
                cursor.execute(
                    "UPDATE settlement_receipts SET status = 'void', void_reason = ?, voided_at = ? "
                    "WHERE id = ? AND owner_user_id = ? AND bill_id = ? AND status = 'active'",
                    (void_reason, now, int(receipt_id), int(owner_user_id), int(bill_id)),
                )
                cursor.execute("SELECT * FROM settlement_receipts WHERE id = ?", (int(receipt_id),))
                receipt = self._row(cursor, cursor.fetchone())
            return {
                "receipt": self._receipt_payload(receipt),
                "payment": self._payment_summary(cursor, bill),
            }

        return self._write(operation)


__all__ = [
    "SettlementService",
    "SettlementError",
    "SettlementValidationError",
    "SettlementNotFoundError",
    "SettlementConflictError",
    "SettlementSchemaError",
    "install_schema",
    "migrate",
]
