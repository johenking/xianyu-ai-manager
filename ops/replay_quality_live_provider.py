#!/usr/bin/env python3
"""Real-provider acceptance replay with synthetic buyers and isolated storage.

The local current checkout owns prompt construction, dispatch, order policy and
conversation state.  The production container is used only as a secret-holding
provider bridge; it opens the production database read-only and never receives
real buyer/account/order data from this evaluator.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import statistics
import sys
import tempfile
from contextlib import nullcontext
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Sequence
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Must precede application imports; only temporary DBManager instances are used locally.
os.environ["DB_PATH"] = ":memory:"

import ai_reply_engine as ai_module  # noqa: E402
from db_manager import DBManager  # noqa: E402
from ops.replay_conversation_quality import (  # noqa: E402
    IntegrationController,
    _execute_integration_turn,
    _configure_turn,
    _integration_runtime,
    _new_integration_live,
    _seed_integration_account,
    _seed_integration_scenarios,
    load_fixture,
)
from services.ai_conversation_state import AIConversationStateService  # noqa: E402
from tools.ai_quality_eval.live_provider import LiveProviderError, SSHLiveProvider  # noqa: E402
from tools.ai_quality_eval.scenarios import (  # noqa: E402
    CONFIRMED_INVITE_KNOWLEDGE,
    INVITE_PRODUCT_FAMILY,
    knowledge_for_item,
    real_vision_scenarios,
    representative_scenarios,
)


DEFAULT_SSH_CONFIG = Path("/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config")
DEFAULT_OUTPUT_DIR = REPO_ROOT / "outputs" / "ai-conversation-quality-20260914" / "live-evaluation"
STANDARD_PROFILE_PATH = REPO_ROOT / "outputs" / "knowledge-dist-20260903T1411+0800" / "data" / "standard_profile.json"
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "conversation_quality_20260914.json"
HISTORICAL_PROVIDER_CALLS_BEFORE_TASK = 103
TASK_PROVIDER_CALL_LIMIT = 120
DEFAULT_BUDGET_LEDGER = DEFAULT_OUTPUT_DIR / "provider-call-budget.json"
AUTHORIZED_REAL_IMAGE_ASSETS = {
    "https://img.alicdn.com/live-evaluation/img1.jpg": REPO_ROOT / "outputs" / "faq-curated-20260902T2330+0800" / "vision-test" / "img1.jpg",
    "https://img.alicdn.com/live-evaluation/img2.jpg": REPO_ROOT / "outputs" / "faq-curated-20260902T2330+0800" / "vision-test" / "img2.jpg",
    "https://img.alicdn.com/live-evaluation/img3.jpg": REPO_ROOT / "outputs" / "faq-curated-20260902T2330+0800" / "vision-test" / "img3.jpg",
}

FIXTURE_QUALITY_ISSUES = [
    {
        "scenario_id": "fixture-integration-setup",
        "issue": "earlier evaluation knowledge omitted confirmed flow/stacking facts, then incorrectly restricted rewards to three example values; latest user scope accepts other reasonable values too",
        "correction_source": "outputs/knowledge-dist-20260903T1411+0800/data/standard_profile.json + user-confirmed non-free/non-team eligibility wording",
    },
    {
        "scenario_id": "11-compound-250-price-validity",
        "issue": "baseline provider answered that invite credits could not stack because the original evaluation knowledge omitted the confirmed stacking rule",
        "correction_source": "outputs/knowledge-dist-20260903T1411+0800/data/standard_profile.json",
    },
    {
        "scenario_id": "18-order-unrelated-process",
        "issue": "declared FAQ says the buyer accepts an invitation; confirmed business flow says the buyer invites the redeemed email",
        "correction_source": "outputs/knowledge-dist-20260903T1411+0800/data/standard_profile.json",
    },
    {
        "scenario_id": "27-diagnosis-pending-confirm-advance",
        "issue": "baseline provider treated pending as waiting for the buyer to accept an invitation; confirmed flow says to verify redemption-page '确认已邀请'",
        "correction_source": "outputs/knowledge-dist-20260903T1411+0800/data/standard_profile.json",
    },
    {
        "scenario_id": "39-ai-disabled-default-and-silence",
        "issue": "previous live adapter forced ai_enabled=true on every turn, so the baseline did not exercise the declared AI-disabled path",
        "correction_source": "turn.ai_enabled in the existing fixture",
    },
]


PROCESS_FAQ_CORRECTIONS = {
    "整个流程怎么走": (
        "拍下后自动发货；打开发货链接勾选三个确认框领取卡密。"
        "用卡密换出邮箱，在 Codex 邀请好友里邀请该邮箱，发送后回兑换页点确认已邀请。"
    ),
    "接受后做什么": (
        "买家是发送邀请的一方：在 Codex 邀请兑换出的邮箱后，回兑换页点确认已邀请；"
        "奖励到账后到设置→使用和计费→点数余额查看。"
    ),
}


def _snapshot_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep prompt evidence without copying JPEG bytes into reports."""

    result: list[dict[str, Any]] = []
    for message in messages:
        copied = dict(message)
        content = copied.get("content")
        if isinstance(content, list):
            safe_parts: list[dict[str, Any]] = []
            for part in content:
                value = dict(part) if isinstance(part, dict) else {"type": "invalid"}
                image = value.get("image_url")
                url = image.get("url") if isinstance(image, dict) else None
                if isinstance(url, str) and url.startswith("data:image/jpeg;base64,"):
                    encoded = url.split(",", 1)[1]
                    value["image_url"] = {
                        "url": "data:image/jpeg;base64,[omitted]",
                        "encoded_chars": len(encoded),
                    }
                safe_parts.append(value)
            copied["content"] = safe_parts
        result.append(copied)
    return result


class LiveController(IntegrationController):
    def __init__(self, provider: SSHLiveProvider) -> None:
        super().__init__(real_model=False)
        self.provider = provider
        self.structured_updates: dict[str, list[dict[str, Any]]] = {}
        self.structured_next_requests: dict[str, dict[str, Any] | None] = {}
        self.provider_latencies: dict[str, list[dict[str, Any]]] = {}
        self.prompt_snapshots: dict[str, list[dict[str, Any]]] = {}
        self.provider_errors: dict[str, list[str]] = {}

    def provider_call(self, cookie_id, settings, messages, max_tokens, temperature):
        state = self.current()
        state.calls["provider"] += 1
        state.call_sequence.append("provider")
        event_id = str(state.config.get("message_id") or "")
        self.prompt_snapshots.setdefault(event_id, []).append(
            {"messages": _snapshot_messages(messages)}
        )
        try:
            result = self.provider.call(messages, max_tokens=max_tokens, temperature=temperature)
        except LiveProviderError as exc:
            marker = f"provider:{type(exc).__name__}:{str(exc)[:240]}"
            self.provider_errors.setdefault(event_id, []).append(marker)
            state.errors.append(marker)
            raise
        self.provider_latencies.setdefault(event_id, []).append(
            {
                "remote_elapsed_ms": result.remote_elapsed_ms,
                "wall_elapsed_ms": result.wall_elapsed_ms,
                "image_part_count": result.image_part_count,
                "used_vision_model": result.used_vision_model,
                "vision_model_configured": result.vision_model_configured,
            }
        )
        system_text = str(messages[0].get("content") or "") if messages else ""
        if "会话质量模式" in system_text:
            try:
                decoded_reply, updates = ai_module.ai_reply_engine._decode_quality_output(result.content)
                next_request = ai_module.ai_reply_engine._decode_quality_next_request(
                    result.content, decoded_reply
                )
            except Exception:
                updates = []
                next_request = None
            self.structured_updates[event_id] = deepcopy(updates)
            self.structured_next_requests[event_id] = deepcopy(next_request)
        return result.content


def _fixture(scenarios: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "fixture_id": "live-provider-synthetic-buyers-20260914",
        "provenance": {
            "kind": "synthetic",
            "real_model": True,
            "note": "Synthetic buyer inputs; replies come from the configured verified provider.",
        },
        "scenarios": deepcopy(list(scenarios)),
    }


def _expanded_scenarios(fixture: Mapping[str, Any], limit: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    common_setup = fixture.get("integration_setup") or {}
    overrides = fixture.get("integration_overrides") or {}
    for raw in list(fixture.get("scenarios") or [])[:limit]:
        scenario = deepcopy(raw)
        scenario_id = str(scenario.get("id") or "")
        spec = overrides.get(scenario_id) or {}
        if "seed_history" in spec:
            scenario["seed_history"] = deepcopy(spec["seed_history"])
        for index, override in enumerate(spec.get("turns") or []):
            if index >= len(scenario.get("turns") or []) or not isinstance(override, dict):
                raise SystemExit(f"invalid integration turn override for {scenario_id}")
            if any(name in override for name in ("message", "message_id", "entry")):
                raise SystemExit(f"integration override replaces buyer input for {scenario_id}")
            scenario["turns"][index].update(deepcopy(override))
        for index, turn in enumerate(scenario.get("turns") or [], start=1):
            turn.setdefault("message_id", f"live-fixture:{scenario_id}:{index}")
        scenario["integration_setup"] = {
            **deepcopy(common_setup),
            **deepcopy(spec.get("setup") or {}),
            **deepcopy(scenario.get("integration_setup") or {}),
        }
        scenario["integration_setup"]["item_detail"] = (
            "隔离评测邀请额度商品。只适用于自己付费开的个人账号，免费版和 Business/Team 团队版不适用。"
            "邀请页需确认实际显示的奖励；250/500/1000仅为常见示例，其他合理数字也可提供，不能限定三档。"
            "这三个示例分别等值10/20/40美元点数，但这些是额度价值等值，"
            "不是商品售价。邀请奖励永久有效、可以叠加，并与周期/周额度和实际点数余额保持独立。"
        )
        scenario["integration_setup"]["knowledge_profile"] = deepcopy(CONFIRMED_INVITE_KNOWLEDGE)
        faqs = scenario["integration_setup"].get("faqs")
        if isinstance(faqs, list):
            corrected_faqs: list[dict[str, Any]] = []
            for raw_faq in faqs:
                faq = deepcopy(raw_faq)
                question = str(faq.get("question") or "") if isinstance(faq, dict) else ""
                if isinstance(faq, dict) and question in PROCESS_FAQ_CORRECTIONS:
                    faq["answer"] = PROCESS_FAQ_CORRECTIONS[question]
                corrected_faqs.append(faq)
            scenario["integration_setup"]["faqs"] = corrected_faqs
        scenario["evaluation_metadata"] = {
            **deepcopy(scenario.get("evaluation_metadata") or {}),
            "product_family": INVITE_PRODUCT_FAMILY,
            "knowledge_source": str(STANDARD_PROFILE_PATH.relative_to(REPO_ROOT)),
            "sale_price_known": False,
        }
        result.append(scenario)
    return result


def _seed_confirmed_knowledge(db: DBManager, cookie_id: str, scenarios: Sequence[dict[str, Any]]) -> None:
    item_ids = {
        str(turn.get("item_id") or f"item:{scenario['id']}")
        for scenario in scenarios
        for turn in scenario.get("turns", [])
    }
    for item_id in sorted(item_ids):
        with db.lock, db.conn:
            db.conn.execute(
                "UPDATE item_info SET item_title=?, item_detail=?, catalog_active=1 WHERE cookie_id=? AND item_id=?",
                (
                    "合成邀请额度商品" if item_id != "live-eval-other-item" else "合成隔离商品",
                    "仅用于真实模型隔离验收；业务事实以已发布知识档案为准。",
                    cookie_id,
                    item_id,
                ),
            )
        db.save_ai_item_knowledge_draft(cookie_id, item_id, knowledge_for_item(item_id), "live-eval-confirmed")
        db.publish_ai_item_knowledge(cookie_id, item_id)


def _seed_two_synthetic_orders(db: DBManager, cookie_id: str, scenario_id: str, item_id: str) -> None:
    with db.lock, db.conn:
        for index, order_id in enumerate(("2026091499000001", "2026091499000002"), start=1):
            db.conn.execute(
                "INSERT OR REPLACE INTO orders(order_id,cookie_id,item_id,buyer_id,chat_id,order_status,status_source) "
                "VALUES(?,?,?,?,?,'shipped','live_eval_synthetic')",
                (order_id, cookie_id, item_id, f"buyer:{scenario_id}", f"replay:{scenario_id}"),
            )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_hashes() -> dict[str, str]:
    sources = (
        REPO_ROOT / "ai_reply_engine.py",
        REPO_ROOT / "services" / "ai_conversation_state.py",
        REPO_ROOT / "ops" / "replay_conversation_quality.py",
        REPO_ROOT / "ops" / "replay_quality_live_provider.py",
        REPO_ROOT / "tools" / "ai_quality_eval" / "live_provider.py",
        REPO_ROOT / "tools" / "ai_quality_eval" / "scenarios.py",
        FIXTURE_PATH,
        STANDARD_PROFILE_PATH,
    )
    return {
        str(path.relative_to(REPO_ROOT)): _sha256_file(path)
        for path in sources
    }


def _seed_history_metadata(
    db: DBManager,
    cookie_id: str,
    scenarios: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Leave declared history as rows only so current core performs restoration."""

    result: dict[str, Any] = {}
    state_service = AIConversationStateService(db)
    for scenario in scenarios:
        history = list(scenario.get("seed_history") or [])
        if not history:
            continue
        scenario_id = str(scenario["id"])
        first_turn = (scenario.get("turns") or [{}])[0]
        item_id = str(first_turn.get("item_id") or f"item:{scenario_id}")
        scope = {
            "cookie_id": cookie_id,
            "chat_id": f"replay:{scenario_id}",
            "buyer_id": f"buyer:{scenario_id}",
            "item_id": item_id,
        }
        event_ids = [
            str(row.get("event_id") or f"seed:{scenario_id}:{index}")
            for index, row in enumerate(history)
        ]
        before_session = state_service.get_session(**scope)
        with db.lock, db.conn:
            placeholders = ",".join("?" for _ in event_ids)
            rows = db.conn.execute(
                "SELECT role,content,source,delivery_state,event_id,reply_to_id,metadata_json "
                f"FROM ai_conversations WHERE cookie_id=? AND chat_id=? AND item_id=? AND event_id IN ({placeholders}) "
                "ORDER BY id",
                (cookie_id, scope["chat_id"], item_id, *event_ids),
            ).fetchall()
            facts_before = int(db.conn.execute(
                "SELECT COUNT(*) FROM ai_conversation_facts WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=?",
                tuple(scope.values()),
            ).fetchone()[0])
            removed = db.conn.execute(
                "DELETE FROM ai_conversation_sessions WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=? "
                "AND generation=0 AND latest_event_id IN (" + placeholders + ")",
                (*scope.values(), *event_ids),
            ).rowcount
        after_session = state_service.get_session(**scope)
        result[scenario_id] = {
            "declared_history_count": len(history),
            "persisted_history_count": len(rows),
            "persisted_rows": [
                {
                    "role": str(row[0] or ""),
                    "content": str(row[1] or ""),
                    "source": str(row[2] or ""),
                    "delivery_state": str(row[3] or ""),
                    "event_id": str(row[4] or ""),
                    "reply_to_id": str(row[5] or ""),
                    "metadata": json.loads(str(row[6] or "{}")),
                }
                for row in rows
            ],
            "facts_before_first_inbound": facts_before,
            "session_before_adapter_cleanup": deepcopy(before_session),
            "adapter_removed_generation_zero_session": int(removed or 0),
            "session_before_first_inbound": deepcopy(after_session),
            "expected_restore_owner": "current_core_record_inbound",
        }
    return result


def _local_image_prepare_factory(validation: dict[str, Any]):
    """Replace only CDN download with three already-authorized local JPEGs."""

    def _prepare(_settings: dict, image_refs) -> list[dict[str, Any]]:
        # This function is patched onto the singleton instance, so it is not a
        # descriptor-bound method. Keep the exact two-argument call shape used
        # by generate_reply and capture the singleton explicitly here.
        engine = ai_module.ai_reply_engine
        if not image_refs:
            return []
        from PIL import Image

        parts: list[dict[str, Any]] = []
        for reference in list(image_refs)[: engine.AI_IMAGE_MAX_COUNT]:
            url = getattr(reference, "url", None)
            if not url and isinstance(reference, dict):
                url = reference.get("url")
            url = str(url or "")
            path = AUTHORIZED_REAL_IMAGE_ASSETS.get(url)
            if path is None or not engine._is_allowed_inbound_image_url(url):
                raise ValueError("evaluation image is not an authorized allowed-CDN fixture")
            raw = path.read_bytes()
            if not raw or len(raw) > engine.AI_IMAGE_MAX_BYTES:
                raise ValueError("authorized evaluation image exceeds production byte limit")
            try:
                with Image.open(BytesIO(raw)) as image:
                    image.load()
                    image_format = str(image.format or "").upper()
                    width, height = image.size
            except Exception as exc:
                raise ValueError("authorized evaluation image could not be decoded") from exc
            if image_format != "JPEG" or width <= 0 or height <= 0:
                raise ValueError("authorized evaluation image is not a valid JPEG")
            encoded = base64.b64encode(raw).decode("ascii")
            parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
            })
            validation[url] = {
                "asset": str(path.relative_to(REPO_ROOT)),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "format": image_format,
                "width": int(width),
                "height": int(height),
                "local_pillow_decode_verified": True,
                "cdn_fetch_performed": False,
                "cdn_fetch_verified": False,
            }
        return parts

    return _prepare


def _state_snapshot(service: AIConversationStateService, scope: Mapping[str, str]) -> dict[str, Any]:
    facts = service.fact_snapshot(**scope)
    session = service.get_session(**scope)
    return {
        "facts": deepcopy(facts),
        "session": {
            "generation": int(session.get("generation") or 0),
            "selected_order_id": str(session.get("selected_order_id") or ""),
            "diagnosis_stage": str(session.get("diagnosis_stage") or ""),
            "pending_question": str(session.get("pending_question") or ""),
            "pending_question_event_id": str(session.get("pending_question_event_id") or ""),
            "pending_question_fact_kind": str(session.get("pending_question_fact_kind") or ""),
            "pending_question_generation": int(session.get("pending_question_generation") or 0),
            "diagnosis_evidence": deepcopy(session.get("diagnosis_evidence") or {}),
        },
    }


async def run_live_evaluation(
    provider: SSHLiveProvider,
    *,
    scenarios: Sequence[dict[str, Any]],
    seed_representative_knowledge: bool = True,
    use_authorized_local_images: bool = False,
) -> dict[str, Any]:
    controller = LiveController(provider)
    scenario_reports: list[dict[str, Any]] = []
    image_validation: dict[str, Any] = {}
    seed_history_report: dict[str, Any] = {}
    integrity = "not_checked"
    with tempfile.TemporaryDirectory(prefix="live-provider-quality-") as directory:
        db = DBManager(str(Path(directory) / "isolated.sqlite3"))
        db.sql_log_enabled = False
        cookie_id = "live-quality-synthetic-shop"
        try:
            base_settings = _seed_integration_account(db, cookie_id)
            _seed_integration_scenarios(db, cookie_id, scenarios)
            seed_history_report = _seed_history_metadata(db, cookie_id, scenarios)
            if seed_representative_knowledge:
                _seed_confirmed_knowledge(db, cookie_id, scenarios)
            live = _new_integration_live(controller, cookie_id)
            state_service = AIConversationStateService(db)
            image_runtime = (
                patch.object(
                    ai_module.ai_reply_engine,
                    "_prepare_image_parts",
                    new=_local_image_prepare_factory(image_validation),
                )
                if use_authorized_local_images
                else nullcontext()
            )
            with _integration_runtime(db, cookie_id, controller), image_runtime:
                for scenario in scenarios:
                    scenario_id = str(scenario["id"])
                    if scenario_id == "live-multi-order-general-question":
                        _seed_two_synthetic_orders(db, cookie_id, scenario_id, "live-eval-invite-item")
                    turns: list[dict[str, Any]] = []
                    for index, turn in enumerate(scenario["turns"], start=1):
                        _configure_turn(db, cookie_id, turn, base_settings)
                        effective_settings = db.get_ai_reply_settings(cookie_id)
                        report = await _execute_integration_turn(
                            db, live, controller, "live-provider", scenario_id, index, turn
                        )
                        item_id = str(turn.get("item_id") or f"item:{scenario_id}")
                        scope = {
                            "cookie_id": cookie_id,
                            "chat_id": f"replay:{scenario_id}",
                            "buyer_id": f"buyer:{scenario_id}",
                            "item_id": item_id,
                        }
                        event_id = str(turn.get("message_id") or "")
                        report["real_structured_updates"] = deepcopy(
                            controller.structured_updates.get(event_id, [])
                        )
                        report["real_next_request"] = deepcopy(
                            controller.structured_next_requests.get(event_id)
                        )
                        report["persisted_state"] = _state_snapshot(state_service, scope)
                        report["provider_latencies"] = deepcopy(
                            controller.provider_latencies.get(event_id, [])
                        )
                        report["provider_errors"] = deepcopy(
                            controller.provider_errors.get(event_id, [])
                        )
                        report["prompt_snapshots"] = deepcopy(
                            controller.prompt_snapshots.get(event_id, [])
                        )
                        report["effective_ai_enabled"] = bool(effective_settings.get("ai_enabled"))
                        observations = (
                            report["persisted_state"]
                            .get("session", {})
                            .get("diagnosis_evidence", {})
                            .get("observations", [])
                        )
                        report["real_image_observations"] = [
                            deepcopy(value)
                            for value in observations
                            if isinstance(value, dict)
                            and str(value.get("source_event_id") or "") == event_id
                        ]
                        if use_authorized_local_images and int(report.get("image_refs_count") or 0) > 0:
                            report["vision_transport_verified"] = any(
                                bool(value.get("used_vision_model"))
                                and int(value.get("image_part_count") or 0) > 0
                                for value in report["provider_latencies"]
                            )
                            if not report["vision_transport_verified"]:
                                report["runtime_errors"].append("vision_provider_call_missing")
                            report["vision_state_observation_persisted"] = bool(
                                report["real_image_observations"]
                            )
                        else:
                            report["vision_transport_verified"] = None
                            report["vision_state_observation_persisted"] = None
                        # Fixture wording is not semantic ground truth, but its
                        # assertion differences are still evidence. Preserve the
                        # original state/route/content failures for review; do
                        # not erase them merely because this is a live run.
                        report["fixture_assertions_scored_as_quality"] = False
                        turns.append(report)
                    scenario_reports.append(
                        {
                            "id": scenario_id,
                            "title": str(scenario.get("title") or scenario_id),
                            "evaluation_metadata": deepcopy(scenario.get("evaluation_metadata") or {}),
                            "seed_history_metadata": deepcopy(seed_history_report.get(scenario_id) or {}),
                            "turn_count": len(turns),
                            "runtime_passed": all(
                                not turn["structure_errors"] and not turn["runtime_errors"] for turn in turns
                            ),
                            "vision_chain_complete": (
                                all(
                                    turn.get("vision_transport_verified") is True
                                    and turn.get("vision_state_observation_persisted") is True
                                    for turn in turns
                                    if int(turn.get("image_refs_count") or 0) > 0
                                )
                                if any(int(turn.get("image_refs_count") or 0) > 0 for turn in turns)
                                else None
                            ),
                            "turns": turns,
                        }
                    )
            with db.lock:
                integrity = str(db.conn.execute("PRAGMA integrity_check").fetchone()[0])
        finally:
            db.close()

    turn_count = sum(value["turn_count"] for value in scenario_reports)
    runtime_passed = all(value["runtime_passed"] for value in scenario_reports)
    latencies = list(provider.latencies_ms)
    return {
        "schema_version": 1,
        "provenance": {
            "buyer_data": "synthetic",
            "model_output": "real_configured_verified_provider",
            "production_business_data": "not_used",
            "real_image_bytes": "authorized_historical_local_assets" if image_validation else "not_used",
        },
        "runtime_passed": runtime_passed,
        "quality_score": "human_review_required",
        "fixture_assertions_scored_as_quality": False,
        "assertion_failure_count": sum(
            len(turn.get("assert_failures") or [])
            for scenario in scenario_reports
            for turn in scenario["turns"]
        ),
        "scenario_count": len(scenario_reports),
        "turn_count": turn_count,
        "provider_call_count": provider.calls,
        "provider_wall_latency_ms": {
            "min": min(latencies) if latencies else 0,
            "median": statistics.median(latencies) if latencies else 0,
            "max": max(latencies) if latencies else 0,
        },
        "boundaries": {
            "local_current_candidate_dispatch": True,
            "local_temporary_database": True,
            "production_database_opened_read_only_for_provider_config": True,
            "production_database_initialized_or_migrated": False,
            "customer_transport_network_performed": False,
            "notification_performed": False,
            "fulfilment_performed": False,
            "real_images_tested": bool(image_validation),
            "image_cdn_fetch_performed": False,
            "image_cdn_fetch_verified": False,
            "real_image_visual_acceptance": "human_review_required" if image_validation else "not_applicable",
            "provider_concurrency": 1,
            "provider_max_calls": provider.max_calls,
        },
        "knowledge": {
            "kind": "explicit_synthetic_confirmed_knowledge",
            "product_family": INVITE_PRODUCT_FAMILY,
            "confirmed_profile_source": str(STANDARD_PROFILE_PATH.relative_to(REPO_ROOT)),
            "merchant_price_invented": False,
            "platform_policy_invented": False,
            "quota_dimensions_kept_independent": True,
        },
        "source_hashes": _source_hashes(),
        "image_validation": image_validation,
        "sqlite_integrity_check": integrity,
        "scenarios": scenario_reports,
    }


async def run_fixture_expansion(
    provider: SSHLiveProvider,
    *,
    scenarios: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Run every fixture conversation in its own DB/caches/live instance."""
    combined: list[dict[str, Any]] = []
    runtime_passed = True
    integrity_results: list[str] = []
    for scenario in scenarios:
        partial = await run_live_evaluation(
            provider,
            scenarios=[scenario],
            seed_representative_knowledge=False,
        )
        combined.extend(partial.get("scenarios") or [])
        runtime_passed = runtime_passed and bool(partial.get("runtime_passed"))
        integrity_results.append(str(partial.get("sqlite_integrity_check") or "not_checked"))
    latencies = list(provider.latencies_ms)
    return {
        "schema_version": 1,
        "provenance": {
            "buyer_data": "synthetic",
            "model_output": "real_configured_verified_provider",
            "production_business_data": "not_used",
        },
        "runtime_passed": runtime_passed,
        "quality_score": "human_review_required",
        "fixture_assertions_scored_as_quality": False,
        "assertion_failure_count": sum(
            len(turn.get("assert_failures") or [])
            for scenario in combined
            for turn in scenario["turns"]
        ),
        "scenario_count": len(combined),
        "turn_count": sum(int(value.get("turn_count") or 0) for value in combined),
        "provider_call_count": provider.calls,
        "provider_wall_latency_ms": {
            "min": min(latencies) if latencies else 0,
            "median": statistics.median(latencies) if latencies else 0,
            "max": max(latencies) if latencies else 0,
        },
        "boundaries": {
            "local_current_candidate_dispatch": True,
            "local_temporary_database": True,
            "one_temporary_database_per_scenario": True,
            "production_database_opened_read_only_for_provider_config": True,
            "production_database_initialized_or_migrated": False,
            "customer_transport_network_performed": False,
            "notification_performed": False,
            "fulfilment_performed": False,
            "real_images_tested": False,
            "image_cdn_fetch_performed": False,
            "image_cdn_fetch_verified": False,
            "provider_concurrency": 1,
            "provider_max_calls": provider.max_calls,
        },
        "knowledge": {
            "kind": "explicit_fixture_product_family_confirmed_knowledge",
            "product_family": INVITE_PRODUCT_FAMILY,
            "confirmed_profile_source": str(STANDARD_PROFILE_PATH.relative_to(REPO_ROOT)),
            "merchant_price_invented": False,
            "quota_dimensions_kept_independent": True,
        },
        "source_hashes": _source_hashes(),
        "sqlite_integrity_checks": integrity_results,
        "scenarios": combined,
    }


def _write_report(output_dir: Path, report: Mapping[str, Any], *, failure: str = "") -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "live-provider-report.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    json_path.chmod(0o600)
    image_tested = bool((report.get("boundaries") or {}).get("real_images_tested"))
    image_line = (
        "- Images: authorized historical JPEG bytes were Pillow-decoded locally and sent as image parts to the configured vision model; CDN fetching was intentionally replaced in the evaluator and remains unverified. Visual acceptance still requires human review."
        if image_tested
        else "- Images: no real image was supplied in this run; image semantics were not visually accepted."
    )
    lines = [
        "# Live provider conversation evaluation",
        "",
        "- Buyer inputs: synthetic only.",
        "- Model replies: real configured verified provider when `provider_call_count > 0`.",
        "- Runtime: local current candidate, real temporary SQLite, formal reply entry.",
        "- Production data: provider configuration is read through SQLite read-only mode; no production business rows are copied to the report.",
        "- Customer sends / notifications / fulfilment: isolated and not performed.",
        image_line,
        "- Semantic quality: requires human review; model self-scoring is not used.",
        "",
    ]
    if failure:
        lines.extend([f"Provider failure: `{failure}`", ""])
    lines.extend(
        [
            f"Scenarios: {report.get('scenario_count', 0)}",
            f"Turns: {report.get('turn_count', 0)}",
            f"Provider calls: {report.get('provider_call_count', 0)}",
            f"Runtime passed: {report.get('runtime_passed', False)}",
            "Fixture assertion differences retained: "
            f"{report.get('assertion_failure_count', 'not_recorded')} "
            "(not a semantic quality score)",
            "",
            "## Review record (human signoff required)",
            "",
        ]
    )
    budget = report.get("provider_call_budget") or {}
    if budget:
        lines.extend([
            "## Provider call budget",
            "",
            "- " + json.dumps(budget, ensure_ascii=False),
            "",
        ])
    hashes = report.get("source_hashes") or {}
    if hashes:
        lines.extend(["## Source hashes", ""])
        for name, value in hashes.items():
            lines.append(f"- `{name}`: `{value}`")
        lines.append("")
    issues = report.get("fixture_quality_issues") or []
    if issues:
        lines.extend(["## Fixture quality issues", ""])
        for issue in issues:
            lines.append(
                f"- {issue.get('scenario_id', '')}: {issue.get('issue', '')} "
                f"(corrected from {issue.get('correction_source', '')})"
            )
        lines.append("")
    for scenario in report.get("scenarios", []):
        lines.append(f"### {scenario['id']} — {scenario.get('title', '')}")
        lines.append("")
        if scenario.get("evaluation_metadata"):
            lines.append(
                "- Evaluation metadata: "
                + json.dumps(scenario.get("evaluation_metadata"), ensure_ascii=False)
            )
        if scenario.get("seed_history_metadata"):
            lines.append(
                "- Seed history metadata: "
                + json.dumps(scenario.get("seed_history_metadata"), ensure_ascii=False)
            )
        for turn in scenario.get("turns", []):
            lines.append(f"- Buyer: {turn.get('request', '')}")
            lines.append(f"  Reply: {turn.get('reply', '')}")
            if turn.get("assert_failures"):
                lines.append(
                    "  Fixture assertion differences (review required): "
                    + json.dumps(turn["assert_failures"], ensure_ascii=False)
                )
            lines.append(
                f"  Route: {turn.get('route', 'none')}; ai_enabled={turn.get('effective_ai_enabled')}; "
                f"elapsed_ms={turn.get('elapsed_ms', 0)}; calls="
                + json.dumps(turn.get("call_counts", {}), ensure_ascii=False)
            )
            lines.append(
                "  Provider latency/payload: "
                + json.dumps(turn.get("provider_latencies", []), ensure_ascii=False)
            )
            if turn.get("provider_errors"):
                lines.append(
                    "  Provider errors: " + json.dumps(turn.get("provider_errors"), ensure_ascii=False)
                )
            lines.append(
                "  Updates: " + json.dumps(turn.get("real_structured_updates", []), ensure_ascii=False)
            )
            lines.append(
                "  Next request: " + json.dumps(turn.get("real_next_request"), ensure_ascii=False)
            )
            lines.append(
                "  State: " + json.dumps(turn.get("persisted_state", {}), ensure_ascii=False)
            )
            if turn.get("real_image_observations"):
                lines.append(
                    "  Real image observations persisted in state: "
                    + json.dumps(turn.get("real_image_observations"), ensure_ascii=False)
                )
        lines.append("")
    md_path = output_dir / "human-review.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    md_path.chmod(0o600)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run isolated synthetic conversations through the site's real provider.")
    parser.add_argument("--ssh-config", type=Path, default=DEFAULT_SSH_CONFIG)
    parser.add_argument("--host", default="app-suite-candidate")
    parser.add_argument("--container", default="app-a-cloud-app-a-1")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--max-calls", type=int, default=120)
    parser.add_argument("--probe-only", action="store_true")
    parser.add_argument("--mainline-turns", type=int, default=0)
    parser.add_argument("--scenario", action="append", default=[], help="Run only the named scenario; repeatable.")
    parser.add_argument("--real-vision", action="store_true", help="Run the three authorized historical JPEG scenarios.")
    parser.add_argument(
        "--fixture-expansion",
        type=int,
        default=0,
        help="Run the first N scenarios from the existing 40-scenario synthetic fixture (1-40).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.max_calls < 1 or args.max_calls > 120:
        raise SystemExit("--max-calls must be between 1 and 120")
    provider = SSHLiveProvider(
        ssh_config=args.ssh_config,
        host=args.host,
        container=args.container,
        max_calls=args.max_calls,
    )
    scenarios = representative_scenarios()
    seed_representative_knowledge = True
    use_authorized_local_images = False
    output_dir = args.output_dir
    if args.real_vision and args.fixture_expansion:
        raise SystemExit("--real-vision cannot be combined with --fixture-expansion")
    if args.real_vision:
        scenarios = real_vision_scenarios()
        use_authorized_local_images = True
        if output_dir == DEFAULT_OUTPUT_DIR:
            output_dir = output_dir / "vision-real-3x2"
    elif args.fixture_expansion:
        if args.fixture_expansion < 1 or args.fixture_expansion > 40:
            raise SystemExit("--fixture-expansion must be between 1 and 40")
        fixture = load_fixture(FIXTURE_PATH)
        scenarios = _expanded_scenarios(fixture, args.fixture_expansion)
        missing_setup = [
            str(scenario.get("id") or "")
            for scenario in scenarios
            if not isinstance(scenario.get("integration_setup"), dict)
            or not scenario.get("integration_setup")
        ]
        if missing_setup:
            raise SystemExit(
                "fixture expansion requires explicit integration_setup; missing for: "
                + ", ".join(missing_setup[:8])
                + (" ..." if len(missing_setup) > 8 else "")
            )
        seed_representative_knowledge = False
        # There is no real image corpus in this acceptance run. Keep the text
        # scenarios while removing synthetic image URLs so no image fetch occurs.
        for scenario in scenarios:
            for turn in scenario.get("turns", []):
                turn.pop("image_refs", None)
        if output_dir == DEFAULT_OUTPUT_DIR:
            output_dir = output_dir / "fixture-expansion"
    elif args.mainline_turns:
        if args.mainline_turns < 1 or args.mainline_turns > 5:
            raise SystemExit("--mainline-turns must be between 1 and 5")
        scenarios = [{**scenarios[0], "turns": scenarios[0]["turns"][: args.mainline_turns]}]
    elif args.probe_only:
        scenarios = [{**scenarios[0], "turns": scenarios[0]["turns"][:1]}]
    if args.scenario:
        selected = set(args.scenario)
        by_id = {str(scenario.get("id") or ""): scenario for scenario in scenarios}
        missing = sorted(selected - set(by_id))
        if missing:
            raise SystemExit("unknown scenario ids: " + ", ".join(missing))
        scenarios = [scenario for scenario in scenarios if str(scenario.get("id") or "") in selected]
    try:
        if args.fixture_expansion:
            report = asyncio.run(run_fixture_expansion(provider, scenarios=scenarios))
        else:
            report = asyncio.run(
                run_live_evaluation(
                    provider,
                    scenarios=scenarios,
                    seed_representative_knowledge=seed_representative_knowledge,
                    use_authorized_local_images=use_authorized_local_images,
                )
            )
    except LiveProviderError as exc:
        report = {
            "schema_version": 1,
            "provenance": {"buyer_data": "synthetic", "model_output": "provider_failed"},
            "runtime_passed": False,
            "quality_score": "not_evaluated",
            "scenario_count": 0,
            "turn_count": 0,
            "provider_call_count": provider.calls,
            "scenarios": [],
        }
        _write_report(output_dir, report, failure=str(exc))
        print(f"LIVE_PROVIDER_EVAL=FAIL error={type(exc).__name__}: {exc}")
        return 2
    if args.fixture_expansion:
        report["evaluation_set"] = "existing_synthetic_fixture_expansion"
        report["legacy_expectations_scored"] = False
        report["images_omitted_due_to_missing_real_corpus"] = True
        report["fixture_quality_issues"] = deepcopy(FIXTURE_QUALITY_ISSUES)
    elif args.real_vision:
        report["evaluation_set"] = "authorized_historical_real_image_3x2"
        report["legacy_expectations_scored"] = False
        report["fixture_quality_issues"] = deepcopy(FIXTURE_QUALITY_ISSUES)
    else:
        report["evaluation_set"] = "representative_live_acceptance"
    _write_report(output_dir, report)
    status = "PASS" if report["runtime_passed"] else "FAIL"
    print(
        f"LIVE_PROVIDER_EVAL={status} scenarios={report['scenario_count']} turns={report['turn_count']} "
        f"provider_calls={report['provider_call_count']} quality_score={report['quality_score']} "
        f"images_tested={bool((report.get('boundaries') or {}).get('real_images_tested'))}"
    )
    return 0 if report["runtime_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
