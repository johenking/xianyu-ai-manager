"""FastAPI routes for the tenant-scoped settlement center.

Install from ``reply_server`` with the existing router, auth dependency and DB
provider.  Importing this module never opens the production database.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StrictInt

from services.settlement import SettlementError, SettlementService
from services.settlement_monthly import MonthlySettlementService
from services.settlement_drafts import MonthlyDraftService


class _StrictModel(BaseModel):
    if hasattr(BaseModel, "model_config"):
        model_config = {"extra": "forbid"}
    else:  # Pydantic v1 compatibility for older maintenance environments.
        class Config:
            extra = "forbid"


class RuleTier(_StrictModel):
    up_to_cents: Optional[int] = Field(default=None, ge=1)
    owner_bps: int = Field(ge=0, le=10000)
    partner_bps: int = Field(ge=0, le=10000)


class RuleCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=100)
    tiers: List[RuleTier] = Field(min_length=1, max_length=20)


class RuleUpdate(RuleCreate):
    expected_revision: int = Field(gt=0)


class ScheduleUpdate(_StrictModel):
    anchor_date: str
    expected_revision: int = Field(default=0, ge=0)


class FixedExclusions(_StrictModel):
    item_ids: List[str] = Field(default_factory=list, max_length=1000)
    order_ids: List[str] = Field(default_factory=list, max_length=1000)


class AssignmentUpdate(_StrictModel):
    partner: str = Field(min_length=1, max_length=100)
    rule_template_id: int = Field(gt=0)
    fixed_exclusions: FixedExclusions = Field(default_factory=FixedExclusions)
    expected_revision: int = Field(gt=0)


class ExclusionInput(_StrictModel):
    mode: Literal["none", "auto", "manual"] = "none"
    item_ids: List[str] = Field(default_factory=list, max_length=1000)
    order_ids: List[str] = Field(default_factory=list, max_length=1000)
    manual_amount_cents: int = Field(default=0, ge=0)
    manual_note: str = Field(default="", max_length=1000)


class PeriodPreviewRequest(_StrictModel):
    period_start: Optional[str] = None
    exclusion: ExclusionInput = Field(default_factory=ExclusionInput)
    polish_fee_cents: int = Field(default=0, ge=0)
    polish_fee_note: str = Field(default="", max_length=1000)


class PeriodCreateRequest(PeriodPreviewRequest):
    account_id: str = Field(min_length=1, max_length=180)
    source_revision: str = Field(min_length=1, max_length=128)
    source_fingerprint: str = Field(min_length=1, max_length=128)


class PeriodUpdateRequest(_StrictModel):
    bill_revision: int = Field(gt=0)
    exclusion: ExclusionInput = Field(default_factory=ExclusionInput)
    polish_fee_cents: int = Field(default=0, ge=0)
    polish_fee_note: str = Field(default="", max_length=1000)
    source_revision: str = Field(min_length=1, max_length=128)
    source_fingerprint: str = Field(min_length=1, max_length=128)


class ConfirmRequest(_StrictModel):
    bill_revision: int = Field(gt=0)
    source_revision: str = Field(min_length=1, max_length=128)
    source_fingerprint: str = Field(min_length=1, max_length=128)


class VoidBillRequest(_StrictModel):
    bill_revision: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=1000)


class ReceiptCreateRequest(_StrictModel):
    idempotency_key: str = Field(min_length=1, max_length=160)
    amount_cents: int = Field(gt=0)
    note: str = Field(default="", max_length=1000)


class TransferAllocation(_StrictModel):
    bill_id: int = Field(gt=0)
    amount_cents: StrictInt = Field(gt=0, le=10**12)
    expected_outstanding_cents: StrictInt = Field(ge=0, le=10**12)


class TransferCreateRequest(_StrictModel):
    partner_key: str = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)
    amount_cents: StrictInt = Field(gt=0, le=10**12)
    note: str = Field(default="", max_length=1000)
    allocations: List[TransferAllocation] = Field(min_length=1, max_length=100)


class VoidReceiptRequest(_StrictModel):
    reason: str = Field(min_length=1, max_length=1000)


class MonthlyDraftInput(_StrictModel):
    cumulative: str = Field(default="", max_length=40)
    baselineOverride: str = Field(default="", max_length=40)
    exclusionMode: Literal["none", "auto", "manual"] = "none"
    manualAmount: str = Field(default="", max_length=40)
    manualNote: str = Field(default="", max_length=1000)
    itemIds: List[str] = Field(default_factory=list, max_length=1000)
    orderIds: List[str] = Field(default_factory=list, max_length=1000)


class MonthlyDraftSave(_StrictModel):
    period_start: str = Field(min_length=10, max_length=10)
    cutoff_date: str = Field(min_length=10, max_length=10)
    expected_revision: StrictInt = Field(ge=0, le=9007199254740990)
    save_id: str = Field(min_length=1, max_length=160)
    data: MonthlyDraftInput


class MonthlyPreviewRequest(_StrictModel):
    account_id: str = Field(min_length=1, max_length=180)
    period_start: str
    cutoff_date: str
    polish_cumulative_cents: StrictInt = Field(ge=0, le=10**12)
    baseline_override_cents: Optional[StrictInt] = Field(default=None, ge=0, le=10**12)
    exclusion: ExclusionInput = Field(default_factory=ExclusionInput)


class MonthlyConfirmRequest(MonthlyPreviewRequest):
    confirmation_token: str = Field(min_length=1, max_length=200)
    idempotency_key: str = Field(min_length=1, max_length=160)


def _dump(value: BaseModel) -> Dict[str, Any]:
    return value.model_dump() if hasattr(value, "model_dump") else value.dict()


def _owner_id(user: Any) -> int:
    try:
        value = int(user["user_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="登录状态无效") from exc
    if value <= 0:
        raise HTTPException(status_code=401, detail="登录状态无效")
    return value


def _call(operation: Any) -> Any:
    try:
        return operation()
    except SettlementError as exc:
        raise HTTPException(
            status_code=int(exc.status_code),
            detail={"code": str(exc.code), "message": str(exc)},
        ) from exc


def install(router: Any, auth: Any, get_db: Any) -> None:
    """Install settlement routes on an existing FastAPI router exactly once."""

    marker = "_settlement_api_installed"
    if getattr(router, marker, False):
        return
    setattr(router, marker, True)

    def service() -> SettlementService:
        return SettlementService(get_db())

    def monthly_service() -> MonthlySettlementService:
        return MonthlySettlementService(get_db())

    @router.get("/api/settlements/monthly/drafts")
    def monthly_drafts(response: Response, period_start: str = Query(min_length=10, max_length=10), user: Dict[str, Any] = Depends(auth)):
        response.headers['Cache-Control'] = 'private, no-store'
        result = _call(lambda: MonthlyDraftService(get_db()).list(_owner_id(user), period_start))
        return {"success": True, **result}

    @router.put("/api/settlements/monthly/drafts/{account_id}")
    def save_monthly_draft(account_id: str, payload: MonthlyDraftSave, response: Response, user: Dict[str, Any] = Depends(auth)):
        response.headers['Cache-Control'] = 'private, no-store'
        result = _call(lambda: MonthlyDraftService(get_db()).save(_owner_id(user), account_id, **_dump(payload)))
        return {"success": True, **result}

    @router.get("/api/settlements/bootstrap")
    def bootstrap(user: Dict[str, Any] = Depends(auth)):
        result = _call(lambda: service().bootstrap(_owner_id(user)))
        return {"success": True, **result}

    @router.post("/api/settlements/rules")
    def create_rule(payload: RuleCreate, user: Dict[str, Any] = Depends(auth)):
        tiers = [_dump(tier) for tier in payload.tiers]
        value = _call(
            lambda: service().create_rule(_owner_id(user), name=payload.name, tiers=tiers)
        )
        return {"success": True, "rule_template": value}

    @router.put("/api/settlements/rules/{rule_template_id}")
    def update_rule(
        rule_template_id: int,
        payload: RuleUpdate,
        user: Dict[str, Any] = Depends(auth),
    ):
        tiers = [_dump(tier) for tier in payload.tiers]
        value = _call(
            lambda: service().update_rule(
                _owner_id(user),
                rule_template_id,
                name=payload.name,
                tiers=tiers,
                expected_revision=payload.expected_revision,
            )
        )
        return {"success": True, "rule_template": value}

    @router.put("/api/settlements/accounts/{account_id}/schedule")
    def set_schedule(
        account_id: str,
        payload: ScheduleUpdate,
        user: Dict[str, Any] = Depends(auth),
    ):
        value = _call(
            lambda: service().set_schedule(
                _owner_id(user),
                account_id,
                anchor_date=payload.anchor_date,
                expected_revision=payload.expected_revision,
            )
        )
        return {"success": True, "account": value}

    @router.put("/api/settlements/accounts/{account_id}/assignment")
    def set_assignment(
        account_id: str,
        payload: AssignmentUpdate,
        user: Dict[str, Any] = Depends(auth),
    ):
        value = _call(
            lambda: service().set_assignment(
                _owner_id(user),
                account_id,
                partner=payload.partner,
                rule_template_id=payload.rule_template_id,
                fixed_exclusions=_dump(payload.fixed_exclusions),
                expected_revision=payload.expected_revision,
            )
        )
        return {"success": True, "account": value}

    @router.post("/api/settlements/accounts/{account_id}/periods/preview")
    def preview_period(
        account_id: str,
        payload: PeriodPreviewRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        value = _call(
            lambda: service().preview(
                _owner_id(user),
                account_id,
                period_start=payload.period_start,
                exclusion=_dump(payload.exclusion),
                polish_fee_cents=payload.polish_fee_cents,
                polish_fee_note=payload.polish_fee_note,
            )
        )
        return {"success": True, "preview": value}

    @router.get("/api/settlements/monthly/workspace")
    def monthly_workspace(
        period_start: str = Query(default=""),
        user: Dict[str, Any] = Depends(auth),
    ):
        result = _call(
            lambda: monthly_service().workspace(
                _owner_id(user),
                period_start=period_start,
            )
        )
        return {"success": True, **result}

    @router.post("/api/settlements/monthly/preview")
    def monthly_preview(
        payload: MonthlyPreviewRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        result = _call(
            lambda: monthly_service().preview(
                _owner_id(user),
                account_id=payload.account_id,
                period_start=payload.period_start,
                cutoff_date=payload.cutoff_date,
                polish_cumulative_cents=payload.polish_cumulative_cents,
                baseline_override_cents=payload.baseline_override_cents,
                exclusion=_dump(payload.exclusion),
            )
        )
        return {"success": True, **result}

    @router.post("/api/settlements/monthly/confirm")
    def monthly_confirm(
        payload: MonthlyConfirmRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        result = _call(
            lambda: monthly_service().confirm(
                _owner_id(user),
                account_id=payload.account_id,
                period_start=payload.period_start,
                cutoff_date=payload.cutoff_date,
                polish_cumulative_cents=payload.polish_cumulative_cents,
                baseline_override_cents=payload.baseline_override_cents,
                exclusion=_dump(payload.exclusion),
                confirmation_token=payload.confirmation_token,
                idempotency_key=payload.idempotency_key,
            )
        )
        return {"success": True, **result}

    @router.post("/api/settlements/periods")
    def create_period(payload: PeriodCreateRequest, user: Dict[str, Any] = Depends(auth)):
        value = _call(
            lambda: service().create_draft(
                _owner_id(user),
                payload.account_id,
                period_start=payload.period_start,
                exclusion=_dump(payload.exclusion),
                polish_fee_cents=payload.polish_fee_cents,
                polish_fee_note=payload.polish_fee_note,
                source_revision=payload.source_revision,
                source_fingerprint=payload.source_fingerprint,
            )
        )
        return {"success": True, "bill": value}

    @router.get("/api/settlements/periods")
    def list_periods(
        account_id: str = Query(default=""),
        partner_key: str = Query(default=""),
        status: str = Query(default=""),
        start_date: str = Query(default=""),
        end_date: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        user: Dict[str, Any] = Depends(auth),
    ):
        result = _call(
            lambda: service().list_bills(
                _owner_id(user),
                account_id=account_id,
                partner_key=partner_key,
                status=status,
                start_date=start_date,
                end_date=end_date,
                limit=limit,
                offset=offset,
            )
        )
        return {"success": True, **result}

    @router.get("/api/settlements/partners/summary")
    def partner_summary(user: Dict[str, Any] = Depends(auth)):
        items = _call(lambda: service().partner_summary(_owner_id(user)))
        return {"success": True, "items": items, "total": len(items)}

    @router.post("/api/settlements/transfers")
    def create_transfer(
        payload: TransferCreateRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        result = _call(
            lambda: service().create_transfer(
                _owner_id(user),
                partner_key=payload.partner_key,
                idempotency_key=payload.idempotency_key,
                amount_cents=payload.amount_cents,
                note=payload.note,
                allocations=[_dump(allocation) for allocation in payload.allocations],
            )
        )
        return {"success": True, **result}

    @router.get("/api/settlements/periods/{bill_id}")
    def get_period(bill_id: int, user: Dict[str, Any] = Depends(auth)):
        value = _call(lambda: service().get_bill(_owner_id(user), bill_id))
        return {"success": True, "bill": value}

    @router.put("/api/settlements/periods/{bill_id}")
    def update_period(
        bill_id: int,
        payload: PeriodUpdateRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        value = _call(
            lambda: service().update_draft(
                _owner_id(user),
                bill_id,
                bill_revision=payload.bill_revision,
                exclusion=_dump(payload.exclusion),
                polish_fee_cents=payload.polish_fee_cents,
                polish_fee_note=payload.polish_fee_note,
                source_revision=payload.source_revision,
                source_fingerprint=payload.source_fingerprint,
            )
        )
        return {"success": True, "bill": value}

    @router.post("/api/settlements/periods/{bill_id}/confirm")
    def confirm_period(
        bill_id: int,
        payload: ConfirmRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        value = _call(
            lambda: service().confirm_bill(
                _owner_id(user),
                bill_id,
                bill_revision=payload.bill_revision,
                source_revision=payload.source_revision,
                source_fingerprint=payload.source_fingerprint,
            )
        )
        return {"success": True, "bill": value}

    @router.post("/api/settlements/periods/{bill_id}/void")
    def void_period(
        bill_id: int,
        payload: VoidBillRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        value = _call(
            lambda: service().void_bill(
                _owner_id(user),
                bill_id,
                bill_revision=payload.bill_revision,
                reason=payload.reason,
            )
        )
        return {"success": True, "bill": value}

    @router.get("/api/settlements/periods/{bill_id}/source-diff")
    def source_diff(bill_id: int, user: Dict[str, Any] = Depends(auth)):
        value = _call(lambda: service().source_diff(_owner_id(user), bill_id))
        return {"success": True, "diff": value}

    @router.post("/api/settlements/periods/{bill_id}/receipts")
    def create_receipt(
        bill_id: int,
        payload: ReceiptCreateRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        result = _call(
            lambda: service().create_receipt(
                _owner_id(user),
                bill_id,
                idempotency_key=payload.idempotency_key,
                amount_cents=payload.amount_cents,
                note=payload.note,
            )
        )
        return {"success": True, **result}

    @router.post("/api/settlements/periods/{bill_id}/receipts/{receipt_id}/void")
    def void_receipt(
        bill_id: int,
        receipt_id: int,
        payload: VoidReceiptRequest,
        user: Dict[str, Any] = Depends(auth),
    ):
        result = _call(
            lambda: service().void_receipt(
                _owner_id(user),
                bill_id,
                receipt_id,
                reason=payload.reason,
            )
        )
        return {"success": True, **result}


__all__ = ["install"]
