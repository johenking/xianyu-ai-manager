"""FastAPI routes for the tenant-scoped AI reply feedback workflow.

Install from ``reply_server`` with the existing router and authentication
dependency::

    from ai_reply_feedback_api import install as install_reply_feedback_api
    install_reply_feedback_api(ai_router, get_current_user, lambda: db_manager)

The module does not import the production DB singleton, so importing it in an
isolated test cannot open the real database.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field

from services.ai_reply_feedback import (
    AIReplyFeedbackService,
    FeedbackConflictError,
    FeedbackNotFoundError,
    FeedbackSchemaError,
    FeedbackValidationError,
)


class _StrictModel(BaseModel):
    class Config:
        extra = "forbid"


class ReplyFeedbackCreate(_StrictModel):
    reply_id: int = Field(gt=0)
    verdict: str
    reason_category: str = ""
    correction_text: str = ""
    note: str = ""


class FAQDraftCreate(_StrictModel):
    question: str = ""
    phrasings: List[str] = Field(default_factory=list)
    intent: str = "default"
    answers: Dict[str, str] = Field(default_factory=dict)
    answer: str = ""
    target_faq_entry_id: Optional[int] = Field(default=None, gt=0)


class EvaluationCase(_StrictModel):
    case_id: str
    passed: bool
    note: str = ""


class EvaluationCreate(_StrictModel):
    suite_name: str
    dataset_version: str
    review_mode: str = "manual_review"
    cases: List[EvaluationCase] = Field(min_length=1, max_length=100)


class CandidateReview(_StrictModel):
    decision: str
    evaluation_id: Optional[int] = Field(default=None, gt=0)
    reason: str = ""
    confirm_conflicts: bool = False
    conflict_review_hash: str = Field(default="", max_length=128)


def _owner_id(user: Any) -> int:
    try:
        value = int(user["user_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="登录状态无效") from exc
    if value <= 0:
        raise HTTPException(status_code=401, detail="登录状态无效")
    return value


def _call(operation):
    try:
        return operation()
    except FeedbackNotFoundError as exc:
        # Missing and cross-tenant resources deliberately share the same status.
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FeedbackValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FeedbackConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except FeedbackSchemaError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def install(router: Any, auth: Any, get_db: Any) -> None:
    """Install feedback routes on an existing FastAPI router exactly once."""

    marker = "_ai_reply_feedback_api_installed"
    if getattr(router, marker, False):
        return
    setattr(router, marker, True)

    def service() -> AIReplyFeedbackService:
        return AIReplyFeedbackService(get_db())

    @router.post("/ai-reply-feedback")
    async def create_reply_feedback(
        payload: ReplyFeedbackCreate,
        user: Dict[str, Any] = Depends(auth),
    ):
        owner_user_id = _owner_id(user)
        return _call(
            lambda: service().submit_feedback(
                owner_user_id,
                payload.reply_id,
                payload.verdict,
                correction_text=payload.correction_text,
                note=payload.note,
                reason_category=payload.reason_category,
            )
        )

    @router.get("/ai-reply-feedback/recent-replies")
    async def list_recent_reply_feedback_targets(
        cookie_id: str = Query(..., min_length=1),
        limit: int = Query(default=30, ge=1, le=100),
        user: Dict[str, Any] = Depends(auth),
    ):
        return {
            "items": _call(
                lambda: service().list_recent_replies(
                    _owner_id(user),
                    cookie_id=cookie_id,
                    limit=limit,
                )
            )
        }

    @router.get("/ai-reply-feedback/items/{feedback_id}")
    async def get_reply_feedback(
        feedback_id: int,
        user: Dict[str, Any] = Depends(auth),
    ):
        return _call(
            lambda: service().get_feedback(_owner_id(user), int(feedback_id))
        )

    @router.get("/ai-reply-feedback/candidates")
    async def list_reply_feedback_candidates(
        cookie_id: str = Query(default=""),
        state: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=200),
        user: Dict[str, Any] = Depends(auth),
    ):
        return {
            "items": _call(
                lambda: service().list_candidates(
                    _owner_id(user),
                    cookie_id=cookie_id,
                    state=state,
                    limit=limit,
                )
            )
        }

    @router.get("/ai-reply-feedback/candidates/{candidate_id}")
    async def get_reply_feedback_candidate(
        candidate_id: int,
        user: Dict[str, Any] = Depends(auth),
    ):
        return _call(
            lambda: service().get_candidate(_owner_id(user), int(candidate_id))
        )

    @router.post("/ai-reply-feedback/candidates/{candidate_id}/faq-draft")
    async def create_reply_feedback_faq_draft(
        candidate_id: int,
        payload: FAQDraftCreate,
        user: Dict[str, Any] = Depends(auth),
    ):
        return _call(
            lambda: service().create_faq_draft(
                _owner_id(user),
                int(candidate_id),
                question=payload.question,
                phrasings=payload.phrasings,
                intent=payload.intent,
                answers=payload.answers,
                answer=payload.answer,
                target_faq_entry_id=payload.target_faq_entry_id,
            )
        )

    @router.post("/ai-reply-feedback/candidates/{candidate_id}/evaluations")
    async def record_reply_feedback_evaluation(
        candidate_id: int,
        payload: EvaluationCreate,
        user: Dict[str, Any] = Depends(auth),
    ):
        cases = [
            case.model_dump() if hasattr(case, "model_dump") else case.dict()
            for case in payload.cases
        ]
        return _call(
            lambda: service().record_evaluation(
                _owner_id(user),
                int(candidate_id),
                suite_name=payload.suite_name,
                dataset_version=payload.dataset_version,
                cases=cases,
                review_mode=payload.review_mode,
            )
        )

    @router.post("/ai-reply-feedback/candidates/{candidate_id}/review")
    async def review_reply_feedback_candidate(
        candidate_id: int,
        payload: CandidateReview,
        user: Dict[str, Any] = Depends(auth),
    ):
        return _call(
            lambda: service().review_candidate(
                _owner_id(user),
                int(candidate_id),
                decision=payload.decision,
                evaluation_id=payload.evaluation_id,
                reason=payload.reason,
                confirm_conflicts=payload.confirm_conflicts,
                conflict_review_hash=payload.conflict_review_hash,
            )
        )

    @router.post("/ai-reply-feedback/candidates/{candidate_id}/publish")
    async def publish_reply_feedback_candidate(
        candidate_id: int,
        user: Dict[str, Any] = Depends(auth),
    ):
        return _call(
            lambda: service().publish_candidate(_owner_id(user), int(candidate_id))
        )

    @router.get("/ai-reply-feedback/versions")
    async def list_reply_feedback_versions(
        cookie_id: str = Query(default=""),
        item_id: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=200),
        user: Dict[str, Any] = Depends(auth),
    ):
        return {
            "items": _call(
                lambda: service().list_versions(
                    _owner_id(user),
                    cookie_id=cookie_id,
                    item_id=item_id,
                    limit=limit,
                )
            )
        }

    @router.post("/ai-reply-feedback/versions/{version_id}/rollback")
    async def rollback_reply_feedback_version(
        version_id: int,
        user: Dict[str, Any] = Depends(auth),
    ):
        return _call(
            lambda: service().rollback_version(_owner_id(user), int(version_id))
        )
