#!/usr/bin/env python3
"""Conversation replay through the production reply entry.

Dispatch mode retains the legacy wiring smoke. Integration mode uses real
temporary storage and business services with isolated provider and transport
boundaries. Passing requires both execution and all declared assertions; a
stubbed provider never establishes semantic or visual quality.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# This must happen before importing the application's database singleton.
os.environ["DB_PATH"] = ":memory:"

import XianyuAutoAsync as live_module  # noqa: E402
import ai_reply_engine as ai_module  # noqa: E402
import db_manager as db_module  # noqa: E402
import support_handoff as support_module  # noqa: E402
from db_manager import DBManager  # noqa: E402
from services.ai_conversation_state import AIConversationStateService  # noqa: E402
from XianyuAutoAsync import XianyuLive  # noqa: E402


DEFAULT_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "conversation_quality_20260914.json"
VALID_SOURCES = frozenset({"support", "keyword", "faq", "ai", "default", "none"})
QUALITY_SCORE_NOT_EVALUATED = "not_evaluated"
REQUIRED_COVERAGE_TAGS = frozenset(
    {
        "short_answer",
        "quota_250",
        "quota_500",
        "quota_1000",
        "compound_question",
        "order_unrelated_no_clarification",
        "order_selection_continue",
        "diagnosis_monotonic",
        "vision_missing",
        "ai_disabled",
        "dedup",
    }
)


class FixtureError(ValueError):
    """Raised when a replay fixture does not satisfy the documented schema."""


def _first_text(mapping: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


PACKAGE_EVENT_KINDS = frozenset({
    "buyer_text", "buyer_image", "switch_scope", "flush_debounce",
    "inspect_effective_settings", "inspect_model_calls", "replay_event",
    "transport_outcome", "restart",
})


def _adapt_package_scenario(raw: Mapping[str, Any], scenario_id: str) -> dict[str, Any]:
    """Preserve the original events/seed contract, including non-message events.

    Unsupported execution controls are retained and rejected before a run,
    never silently converted into buyer messages or counted as passing turns.
    """
    seed = deepcopy(raw.get("seed") or {})
    scope = seed.get("scope") or {}
    item_id = str(scope.get("item_id") or f"item:{scenario_id}")
    history = []
    for entry in seed.get("observed_history") or []:
        history.append({**deepcopy(entry), "role": entry.get("actor"), "content": entry.get("text", "")})
    orders = []
    for order in seed.get("orders") or []:
        order_scope = order.get("scope") or {}
        translated = {"order_id": str(order["order_id"]),
                      "status": str(order.get("status") or "unknown"),
                      "status_age_seconds": order.get("status_age_seconds", 0),
                      "status_source": order.get("status_source", "synthetic_verified_fixture")}
        if order_scope.get("buyer_id") != scope.get("buyer_id"):
            translated["buyer_id"] = str(order_scope.get("buyer_id") or "foreign-fixture-buyer")
        translated["item_id"] = str(order_scope.get("item_id") or item_id)
        orders.append(translated)
    turns = []
    for index, event in enumerate(raw["events"], 1):
        kind = str(event.get("kind") or "")
        if kind not in PACKAGE_EVENT_KINDS:
            raise FixtureError(f"scenario {scenario_id}: unknown package event kind {kind!r}")
        payload = deepcopy(event.get("input") or {})
        expectation = deepcopy(event.get("expectations") or {})
        turn = {
            "message_id": str(event.get("event_id") or f"{scenario_id}-event-{index}"),
            "event_kind": kind, "event_input": payload,
            "time_offset_seconds": event.get("time_offset_seconds"),
            "message": str(payload.get("text") or ""),
            "item_id": item_id, "source": "ai" if kind.startswith("buyer_") else "none",
            "ai_enabled": bool((seed.get("settings") or {}).get("ai_enabled", True)),
            "semantic_expectations": expectation,
            "integration_expect": {
                "reason": "原包语义规则完整保留，不能把自然语言评分规则当字符串断言已通过。",
                "allowed_sources": ["ai", "keyword", "faq", "support", "default", "none"],
                "expected_send_count": int(expectation.get("reply_required", True)),
            },
        }
        if kind == "buyer_image":
            turn["message"] = turn["message"] or "[图片]"
            turn["required_image_asset"] = str(payload.get("asset_key") or "unspecified")
        turns.append(turn)
    return {
        "id": scenario_id, "title": str(raw.get("title") or scenario_id),
        "category": raw.get("category"), "family": raw.get("family", scenario_id),
        "split": raw.get("split", "unassigned"), "tags": list(raw.get("tags") or []),
        "seed_history": history, "eval_seed": seed,
        "integration_setup": {"orders": orders,
                              "item_detail": json.dumps(seed.get("knowledge") or {}, ensure_ascii=False)},
        "turns": turns,
    }


def adapt_fixture(data: Any, *, source_name: str = "") -> dict[str, Any]:
    """Normalize this fixture or a recovered eval-package scenarios file."""
    if (
        isinstance(data, dict)
        and data.get("schema_version") == 1
        and isinstance(data.get("scenarios"), list)
        and str((data.get("provenance") or {}).get("kind") or "")
        in {"synthetic", "eval_package"}
        and all(isinstance(value, dict) and isinstance(value.get("turns"), list) for value in data["scenarios"])
    ):
        return data
    raw_scenarios = data if isinstance(data, list) else (data.get("scenarios") or data.get("cases") or data.get("items") if isinstance(data, dict) else None)
    if not isinstance(raw_scenarios, list) or not raw_scenarios:
        raise FixtureError("fixture must contain a non-empty scenarios list")
    scenarios: list[dict[str, Any]] = []
    for scenario_index, raw_scenario in enumerate(raw_scenarios, start=1):
        if not isinstance(raw_scenario, dict):
            raise FixtureError(f"scenario {scenario_index}: object required")
        scenario_id = _first_text(raw_scenario, "id", "scenario_id", "case_id") or f"scenario-{scenario_index:03d}"
        if isinstance(raw_scenario.get("events"), list):
            scenarios.append(_adapt_package_scenario(raw_scenario, scenario_id))
            continue
        raw_turns = raw_scenario.get("turns") or raw_scenario.get("messages") or raw_scenario.get("conversation") or raw_scenario.get("steps")
        if not isinstance(raw_turns, list):
            raise FixtureError(f"scenario {scenario_id}: turns/messages list required")
        turns: list[dict[str, Any]] = []
        for turn_index, raw_turn in enumerate(raw_turns, start=1):
            if isinstance(raw_turn, str):
                raw_turn = {"message": raw_turn}
            if not isinstance(raw_turn, dict):
                raise FixtureError(f"scenario {scenario_id} turn {turn_index}: object required")
            message = _first_text(raw_turn, "message", "request", "input", "buyer", "user", "prompt")
            reply = _first_text(raw_turn, "reply", "response", "assistant", "expected_reply", "expected")
            source = _first_text(raw_turn, "source", "route", "expected_source") or "ai"
            if source not in VALID_SOURCES:
                source = "ai"
            normalized = dict(raw_turn)
            normalized.update({"message": message, "source": source})
            if reply:
                normalized["reply"] = reply
            turns.append(normalized)
        scenarios.append({"id": scenario_id, "title": _first_text(raw_scenario, "title", "name", "description") or scenario_id, "tags": list(raw_scenario.get("tags") or []), "seed_history": list(raw_scenario.get("seed_history") or []), "split": raw_scenario.get("split", "unassigned"), "family": raw_scenario.get("family", scenario_id), "integration_setup": deepcopy(raw_scenario.get("integration_setup") or {}), "turns": turns})
    fixture_id = _first_text(data, "fixture_id", "id", "name") if isinstance(data, dict) else ""
    return {"schema_version": 1, "fixture_id": fixture_id or f"eval-package:{Path(source_name).name or 'scenarios.json'}", "provenance": {"kind": "eval_package", "eval_package_reused": True, "source_name": Path(source_name).name if source_name else "scenarios.json"}, "image_assets": deepcopy(data.get("image_assets", {}) if isinstance(data, dict) else {}), "scenarios": scenarios}


@dataclass
class TurnState:
    config: dict[str, Any]
    history_before: list[dict[str, str]]
    attempts: list[str] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    sent_images: list[str] = field(default_factory=list)
    external_actions: list[str] = field(default_factory=list)
    engine_events: list[str] = field(default_factory=list)
    resolved_source: str = "none"
    forwarded_faq_hint: str | None = None


class ReplayController:
    """Owns one candidate/scenario history and all isolated side-effect stubs."""

    def __init__(self, candidate_id: str, scenario_id: str) -> None:
        self.candidate_id = candidate_id
        self.scenario_id = scenario_id
        self.state: TurnState | None = None

    def begin_turn(
        self,
        turn: dict[str, Any],
        history_before: Sequence[dict[str, str]],
    ) -> TurnState:
        self.state = TurnState(
            config=turn,
            history_before=deepcopy(list(history_before)),
        )
        return self.state

    def _current(self) -> TurnState:
        if self.state is None:
            raise RuntimeError("replay turn was not initialised")
        return self.state

    async def support_route(self, *_args: Any, **_kwargs: Any) -> dict[str, Any] | None:
        state = self._current()
        state.attempts.append("support")
        if state.config["source"] != "support":
            return None
        state.resolved_source = "support"
        return {
            "route": state.config.get("support_route", "synthetic_support"),
            "reply": state.config.get("reply", ""),
            "order_id": state.config.get("order_id"),
            "task_id": state.config.get("task_id"),
        }

    async def get_keyword_reply(self, *_args: Any, **_kwargs: Any) -> str | None:
        state = self._current()
        state.attempts.append("keyword")
        if state.config["source"] == "keyword":
            state.resolved_source = "keyword"
            return str(state.config.get("reply") or "")
        return None

    async def get_faq_reply(self, *_args: Any, **_kwargs: Any) -> dict[str, Any] | None:
        state = self._current()
        state.attempts.append("faq")
        if state.config["source"] == "faq":
            state.resolved_source = "faq"
            return {"reply": str(state.config.get("reply") or "")}
        hint = state.config.get("faq_hint")
        if hint:
            return {"hint": str(hint)}
        return None

    async def get_ai_reply(self, *_args: Any, **kwargs: Any) -> str | None:
        state = self._current()
        state.attempts.append("ai")
        state.forwarded_faq_hint = kwargs.get("faq_hint")
        if not state.config.get("ai_enabled", True):
            return None
        if state.config["source"] == "ai":
            state.resolved_source = "ai"
            return str(state.config.get("reply") or "")
        return None

    async def get_default_reply(self, *_args: Any, **_kwargs: Any) -> dict[str, Any] | None:
        state = self._current()
        state.attempts.append("default")
        if state.config["source"] == "default":
            state.resolved_source = "default"
            return {
                "text": str(state.config.get("reply") or ""),
                "image_url": None,
            }
        return None

    async def send_msg(self, *args: Any, **kwargs: Any) -> dict[str, str]:
        state = self._current()
        content = args[3] if len(args) >= 4 else kwargs.get("message", kwargs.get("content", ""))
        state.sent.append(str(content or ""))
        return {"code": "200"}

    async def send_image_msg(self, *args: Any, **kwargs: Any) -> bool:
        state = self._current()
        image = args[3] if len(args) >= 4 else kwargs.get("image_url", "")
        state.sent_images.append(str(image or ""))
        return True

    async def mark_ai_reply_delivery(self, *_args: Any, **_kwargs: Any) -> None:
        self._current().engine_events.append("mark_ai_delivery")

    def schedule_shadow(self, *_args: Any, **_kwargs: Any) -> None:
        self._current().engine_events.append("shadow_scheduled")

    def engine_save_conversation(self, *_args: Any, **_kwargs: Any) -> str:
        self._current().engine_events.append("save_conversation_stub")
        return "synthetic-time"

    def engine_save_record(self, *_args: Any, **_kwargs: Any) -> dict[str, str]:
        self._current().engine_events.append("save_record_stub")
        digest = hashlib.sha256(
            f"{self.candidate_id}:{self.scenario_id}".encode("utf-8")
        ).hexdigest()[:16]
        return {"id": f"synthetic-{digest}"}

    def engine_mark_delivery(self, *_args: Any, **_kwargs: Any) -> None:
        self._current().engine_events.append("mark_delivery_stub")

    async def block_external(self, name: str, *_args: Any, **_kwargs: Any) -> None:
        self._current().external_actions.append(name)
        raise AssertionError(f"external action blocked during replay: {name}")

    async def block_notification(self, *_args: Any, **_kwargs: Any) -> None:
        await self.block_external("notification")


def load_fixture(path: str | Path = DEFAULT_FIXTURE) -> dict[str, Any]:
    fixture_path = Path(path)
    with fixture_path.open("r", encoding="utf-8") as handle:
        data = adapt_fixture(json.load(handle), source_name=str(fixture_path))
    validate_fixture(data)
    return data


def validate_fixture(data: dict[str, Any]) -> None:
    if data.get("schema_version") != 1:
        raise FixtureError("schema_version must be 1")
    provenance = data.get("provenance") or {}
    provenance_kind = str(provenance.get("kind") or "")
    if provenance_kind not in {"synthetic", "eval_package"}:
        raise FixtureError("this replay requires provenance.kind=synthetic or eval_package")
    if provenance_kind == "synthetic" and provenance.get("eval_package_reused") is not False:
        raise FixtureError("synthetic fixture must declare eval_package_reused=false")
    if provenance_kind == "eval_package" and provenance.get("eval_package_reused") is not True:
        raise FixtureError("eval-package fixture must declare eval_package_reused=true")

    scenarios = data.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise FixtureError("scenarios must be a non-empty list")

    seen_ids: set[str] = set()
    coverage: set[str] = set()
    for scenario in scenarios:
        scenario_id = str(scenario.get("id") or "").strip()
        if not scenario_id or scenario_id in seen_ids:
            raise FixtureError(f"scenario id is missing or duplicated: {scenario_id!r}")
        seen_ids.add(scenario_id)
        tags = scenario.get("tags") or []
        if not isinstance(tags, list):
            raise FixtureError(f"scenario {scenario_id}: tags must be a list")
        coverage.update(str(tag) for tag in tags)

        turns = scenario.get("turns")
        minimum_turns = 2 if provenance_kind == "synthetic" else 1
        if not isinstance(turns, list) or len(turns) < minimum_turns:
            raise FixtureError(
                f"scenario {scenario_id}: at least {minimum_turns} turn(s) are required"
            )
        for index, turn in enumerate(turns, start=1):
            event_kind = turn.get("event_kind")
            if event_kind and event_kind not in {"buyer_text", "buyer_image"}:
                if provenance_kind != "eval_package" or event_kind not in PACKAGE_EVENT_KINDS:
                    raise FixtureError("unknown non-message event")
                continue
            message = str(turn.get("message") or "").strip()
            source = str(turn.get("source") or "").strip()
            if not message:
                raise FixtureError(f"scenario {scenario_id} turn {index}: message is required")
            if source not in VALID_SOURCES:
                raise FixtureError(
                    f"scenario {scenario_id} turn {index}: invalid source {source!r}"
                )
            if (
                provenance_kind == "synthetic"
                and source != "none"
                and not str(turn.get("reply") or "").strip()
            ):
                raise FixtureError(
                    f"scenario {scenario_id} turn {index}: reply is required for {source}"
                )
            entry = turn.get("entry", "direct")
            if entry not in {"direct", "dedup"}:
                raise FixtureError(
                    f"scenario {scenario_id} turn {index}: invalid entry {entry!r}"
                )
            if entry == "dedup" and int(turn.get("repeat", 2)) < 2:
                raise FixtureError(
                    f"scenario {scenario_id} turn {index}: dedup repeat must be >= 2"
                )

    if provenance_kind == "synthetic":
        missing = REQUIRED_COVERAGE_TAGS - coverage
        if missing:
            raise FixtureError(f"fixture misses required coverage tags: {sorted(missing)}")


def _new_live(controller: ReplayController, candidate_id: str, scenario_id: str) -> XianyuLive:
    live = object.__new__(XianyuLive)
    live.cookie_id = f"replay-account:{candidate_id}"
    live.myid = f"replay-seller:{candidate_id}"
    live.cookies_str = "unb=replay-seller;"
    live.browser_user_agent = "conversation-quality-replay"
    live.last_ai_result = ""

    # Production dispatch dependencies are replaced at the instance boundary.
    live.get_keyword_reply = controller.get_keyword_reply
    live.get_faq_reply = controller.get_faq_reply
    live.get_ai_reply = controller.get_ai_reply
    live.get_default_reply = controller.get_default_reply
    live.send_msg = controller.send_msg
    live.send_image_msg = controller.send_image_msg
    live._mark_ai_reply_delivery = controller.mark_ai_reply_delivery
    live._schedule_ai_shadow_reply = controller.schedule_shadow
    live._direct_frame_error_summary = lambda _ack: {"code": "200"}

    # Fail closed if the formal reply function ever grows an external side effect.
    live.send_notification = lambda *args, **kwargs: controller.block_external(
        "send_notification", *args, **kwargs
    )
    live._auto_delivery = lambda *args, **kwargs: controller.block_external(
        "auto_delivery", *args, **kwargs
    )
    live._handle_invite_payment_event = lambda *args, **kwargs: controller.block_external(
        "invite_fulfilment", *args, **kwargs
    )

    # State required by the production duplicate/debounce entry.
    live.processed_message_ids = {}
    live.processed_message_ids_lock = asyncio.Lock()
    live.message_expire_time = 3600
    live.processed_message_ids_max_size = 1000
    live.message_debounce_tasks = {}
    live.message_debounce_lock = asyncio.Lock()
    live.message_debounce_delay = 0.02
    live._create_tracked_task = lambda coroutine: asyncio.create_task(coroutine)
    return live


@contextmanager
def _isolated_runtime(controller: ReplayController) -> Iterable[None]:
    class StubSupportService:
        def __init__(self, _db: Any) -> None:
            pass

        async def route(self, *args: Any, **kwargs: Any) -> dict[str, Any] | None:
            return await controller.support_route(*args, **kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(live_module, "AUTO_REPLY", {"enabled": True}))
        stack.enter_context(
            patch.object(live_module.pause_manager, "is_chat_paused", return_value=False)
        )
        stack.enter_context(patch.object(support_module, "SupportService", StubSupportService))
        stack.enter_context(
            patch.object(support_module, "send_channel", new=controller.block_notification)
        )
        stack.enter_context(
            patch.object(
                ai_module.ai_reply_engine,
                "save_conversation",
                new=controller.engine_save_conversation,
            )
        )
        stack.enter_context(
            patch.object(
                ai_module.ai_reply_engine,
                "_save_conversation_record",
                new=controller.engine_save_record,
            )
        )
        stack.enter_context(
            patch.object(
                ai_module.ai_reply_engine,
                "mark_conversation_delivery",
                new=controller.engine_mark_delivery,
            )
        )
        yield


@dataclass
class IntegrationTurnState:
    config: dict[str, Any]
    calls: Counter[str] = field(default_factory=Counter)
    call_sequence: list[str] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    sent_images: list[str] = field(default_factory=list)
    route: str = "none"
    support_route: str = ""
    context_read_row_count: int = 0
    context_assistant_count: int = 0
    transport_actions: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    support_order_id: str = ""
    model_requests: list[list[dict[str, Any]]] = field(default_factory=list)
    context_rows: list[dict[str, Any]] = field(default_factory=list)


class IntegrationController:
    """Instrumentation around real dispatch services; only model/transport are stubbed."""

    def __init__(self, *, real_model: bool = False) -> None:
        self.real_model = bool(real_model)
        self.state: IntegrationTurnState | None = None
        self.original_provider = ai_module.ai_reply_engine._call_configured_model

    def begin_turn(self, turn: dict[str, Any]) -> IntegrationTurnState:
        self.state = IntegrationTurnState(config=turn)
        return self.state

    def current(self) -> IntegrationTurnState:
        if self.state is None:
            raise RuntimeError("integration replay turn was not initialised")
        return self.state

    def provider_call(
        self, cookie_id: str, settings: dict[str, Any], messages: list[dict[str, Any]],
        max_tokens: int, temperature: float,
    ) -> str:
        state = self.current()
        state.calls["provider"] += 1
        state.call_sequence.append("provider")
        # Record actual model inputs, but never include configuration secrets.
        recorded = json.dumps(messages, ensure_ascii=False)
        for field_name in ("api_key", "base_url"):
            configured = str(settings.get(field_name) or "")
            if configured:
                recorded = recorded.replace(configured, "[provider configuration hidden]")
        state.model_requests.append(json.loads(recorded))
        if self.real_model:
            try:
                return self.original_provider(
                    cookie_id, settings, messages, max_tokens=max_tokens, temperature=temperature
                )
            except Exception as exc:
                state.errors.append(f"provider:{type(exc).__name__}")
                raise
        system_text = str(messages[0].get("content") or "") if messages else ""
        if "客服回复规则审计器" in system_text:
            return json.dumps({"results": [], "conflicts": []}, ensure_ascii=False)
        stub = state.config.get("model_stub") or {}
        reply = str(stub.get("reply", state.config.get("reply")) or "")
        if "会话质量模式" in system_text:
            updates = deepcopy(stub.get("updates", state.config.get("structured_updates")) or [])
            event_match = re.search(r'\"source_event_id\":\"([^\"]+)\"', system_text)
            current_event_id = event_match.group(1) if event_match else ""
            for update in updates:
                if isinstance(update, dict) and str(update.get("source_event_id") or "") in {"", "$event"}:
                    update["source_event_id"] = current_event_id
            return json.dumps({"reply": reply, "updates": updates}, ensure_ascii=False)
        return reply

    async def send_msg(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        state = self.current()
        content = args[3] if len(args) >= 4 else kwargs.get("message", kwargs.get("content", ""))
        state.calls["transport_send"] += 1
        state.call_sequence.append("transport_send")
        state.transport_actions.append("text_send_stubbed")
        state.sent.append(str(content or ""))
        return {"code": "200", "headers": {"mid": f"replay-mid-{state.calls['transport_send']}"}}

    async def send_image_msg(self, *args: Any, **kwargs: Any) -> bool:
        state = self.current()
        image = args[3] if len(args) >= 4 else kwargs.get("image_url", "")
        state.calls["transport_image"] += 1
        state.call_sequence.append("transport_image")
        state.transport_actions.append("image_send_stubbed")
        state.sent_images.append(str(image or ""))
        return True

    async def send_channel(self, *_args: Any, **_kwargs: Any) -> str:
        state = self.current()
        state.calls["notification_transport"] += 1
        state.call_sequence.append("notification_transport")
        state.transport_actions.append("notification_stubbed")
        return "ambiguous"

    async def order_transport(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        state = self.current()
        state.calls["order_transport"] += 1
        state.call_sequence.append("order_transport")
        payload = state.config.get("order_transport_payload")
        if isinstance(payload, dict):
            return deepcopy(payload)
        state.errors.append("external_order_transport_not_configured")
        raise RuntimeError("external order transport is disabled for this replay")

    def instrument_live(self, live: XianyuLive) -> None:
        keyword = live.get_keyword_reply
        faq = live.get_faq_reply
        ai_reply = live.get_ai_reply
        default = live.get_default_reply

        async def keyword_spy(*args: Any, **kwargs: Any):
            state = self.current()
            state.calls["keyword"] += 1
            state.call_sequence.append("keyword")
            result = await keyword(*args, **kwargs)
            if result and result != "EMPTY_REPLY":
                state.route = "keyword"
            return result

        async def faq_spy(*args: Any, **kwargs: Any):
            state = self.current()
            state.calls["faq"] += 1
            state.call_sequence.append("faq")
            result = await faq(*args, **kwargs)
            if isinstance(result, dict) and result.get("reply"):
                state.route = "faq"
            return result

        async def ai_spy(*args: Any, **kwargs: Any):
            state = self.current()
            state.calls["ai"] += 1
            state.call_sequence.append("ai")
            result = await ai_reply(*args, **kwargs)
            if result:
                state.route = "ai"
            return result

        async def default_spy(*args: Any, **kwargs: Any):
            state = self.current()
            state.calls["default"] += 1
            state.call_sequence.append("default")
            result = await default(*args, **kwargs)
            if isinstance(result, dict) and (result.get("text") or result.get("image_url")):
                state.route = "default"
            return result

        live.get_keyword_reply = keyword_spy
        live.get_faq_reply = faq_spy
        live.get_ai_reply = ai_spy
        live.get_default_reply = default_spy
        live.send_msg = self.send_msg
        live.send_image_msg = self.send_image_msg


def _new_integration_live(controller: IntegrationController, cookie_id: str) -> XianyuLive:
    live = object.__new__(XianyuLive)
    live.cookie_id = cookie_id
    live.myid = f"seller:{cookie_id}"
    live.cookies_str = f"unb=seller-{hashlib.sha256(cookie_id.encode()).hexdigest()[:12]};"
    live.browser_user_agent = "conversation-quality-integration"
    live.last_ai_result = ""
    live.last_ai_attempt_at = 0.0
    live.processed_message_ids = {}
    live.processed_message_ids_lock = asyncio.Lock()
    live.message_expire_time = 3600
    live.processed_message_ids_max_size = 1000
    live.message_debounce_tasks = {}
    live.message_debounce_lock = asyncio.Lock()
    live.message_debounce_delay = 0.001
    live._create_tracked_task = lambda coroutine: asyncio.create_task(coroutine)
    controller.instrument_live(live)
    return live


def _scenario_item_id(scenario_id: str, turn: Mapping[str, Any]) -> str:
    return str(turn.get("item_id") or f"item:{scenario_id}")


def _seed_integration_account(
    db: DBManager, cookie_id: str, *, model_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    seller_ref = hashlib.sha256(cookie_id.encode("utf-8")).hexdigest()[:16]
    with db.lock, db.conn:
        db.conn.execute(
            "INSERT OR REPLACE INTO cookies(id,value,user_id,xianyu_unb,remark) VALUES(?,?,?,?,?)",
            (cookie_id, "isolated-replay-cookie", 1, f"replay-{seller_ref}", "隔离回放"),
        )
    settings = {
        "ai_enabled": True,
        "model_name": "integration-stub",
        "api_key": "isolated-stub-key",
        "base_url": "https://replay.invalid",
        "vision_model": "",
        "max_discount_percent": 10,
        "max_discount_amount": 100,
        "max_bargain_rounds": 3,
        "custom_prompts": "",
    }
    if model_config:
        settings.update({
            "model_name": str(model_config["model_name"]),
            "api_key": str(model_config["api_key"]),
            "base_url": str(model_config["base_url"]),
            # Integration replay intentionally keeps image transport disabled.
            "vision_model": "",
        })
    if not db.save_ai_reply_settings(cookie_id, settings):
        raise RuntimeError("failed to save isolated AI settings")
    return settings


def _seed_integration_scenarios(db: DBManager, cookie_id: str, scenarios: Sequence[dict[str, Any]]) -> None:
    """Load declared starting resources, never infer them from expected answers."""
    keyword_rows: list[tuple[str, str, str]] = []
    now = datetime.now(timezone.utc)
    with db.lock, db.conn:
        for scenario in scenarios:
            scenario_id = str(scenario["id"])
            setup = scenario.get("integration_setup") or {}
            if not isinstance(setup, dict):
                raise FixtureError("integration_setup must be an object")
            item_ids = {_scenario_item_id(scenario_id, turn) for turn in scenario["turns"]}
            for item_id in item_ids:
                db.conn.execute(
                    "INSERT OR IGNORE INTO item_info(cookie_id,item_id,item_title,item_detail,catalog_active) VALUES(?,?,?,?,1)",
                    (cookie_id, item_id, str(setup.get("item_title") or f"隔离回放商品 {scenario_id}"),
                     str(setup.get("item_detail") or "仅供本地结构回放")),
                )
            default_item = _scenario_item_id(scenario_id, scenario["turns"][0])
            buyer_id, chat_id = f"buyer:{scenario_id}", f"replay:{scenario_id}"
            for row in setup.get("keywords") or []:
                keyword_rows.append((str(row["keyword"]), str(row["reply"]),
                                     str(row.get("item_id") or default_item)))
            for row in setup.get("faqs") or []:
                db.conn.execute(
                    """INSERT INTO ai_faq_entries
                    (cookie_id,item_id,question,phrasings_json,intent,answers_json,status,source,evidence_json,published_at)
                    VALUES(?,?,?,?,?,?,'published','replay_fixture','{}',CURRENT_TIMESTAMP)""",
                    (cookie_id, str(row.get("item_id") or default_item), str(row["question"]),
                     json.dumps(row.get("phrasings") or [], ensure_ascii=False), str(row.get("intent") or "default"),
                     json.dumps(row.get("answers") or {"*": str(row["answer"])}, ensure_ascii=False)),
                )
            default = setup.get("default_reply")
            if default:
                if isinstance(default, str):
                    default = {"text": default}
                db.conn.execute(
                    """INSERT INTO default_replies(cookie_id,enabled,reply_content,reply_image_url,reply_once)
                    VALUES(?,1,?,'',?) ON CONFLICT(cookie_id) DO UPDATE SET
                    reply_content=excluded.reply_content,reply_once=excluded.reply_once,enabled=1""",
                    (cookie_id, str(default.get("text") or ""), int(default.get("once", True))),
                )
            order_ids = set()
            for index, row in enumerate(setup.get("orders") or []):
                order_id = str(row["order_id"])
                if order_id in order_ids:
                    raise FixtureError(f"duplicate order id in setup for {scenario_id}")
                order_ids.add(order_id)
                status = str(row.get("status") or "unknown")
                created = now - timedelta(seconds=60 * (index + 1))
                synced = now - timedelta(seconds=float(row.get("status_age_seconds", 0)))
                db.conn.execute(
                    """INSERT INTO orders
                    (order_id,item_id,buyer_id,order_status,cookie_id,status_source,status_synced_at,chat_id,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (order_id, str(row.get("item_id") or default_item), str(row.get("buyer_id") or buyer_id),
                     status, cookie_id, str(row.get("status_source") or "isolated_replay"),
                     synced.isoformat(), chat_id, created.strftime('%Y-%m-%d %H:%M:%S')),
                )
            history = scenario.get("seed_history") or []
            last_buyer_event = None
            last_seller = None
            for index, row in enumerate(history):
                role = str(row.get("role") or row.get("actor") or "")
                source = "buyer" if role in {"user", "buyer"} else "seller_human"
                if role not in {"user", "buyer", "assistant", "seller", "seller_human"}:
                    raise FixtureError(f"unsupported seed history role for {scenario_id}")
                content = str(row.get("content") or row.get("text") or "")
                event = str(row.get("event_id") or f"seed:{scenario_id}:{index}")
                timestamp = now - timedelta(seconds=60 * (len(history) - index))
                delivery = str(row.get("delivery_state") or ("received" if source == "buyer" else "succeeded"))
                db.conn.execute(
                    """INSERT INTO ai_conversations
                    (cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,event_id,reply_to_id,metadata_json,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (cookie_id, chat_id, buyer_id, str(row.get("item_id") or default_item),
                     "buyer" if source == "buyer" else "seller_human", content, source, delivery,
                     event, last_buyer_event if source != "buyer" else None,
                     json.dumps({"buyer_id": buyer_id, "fixture_observed_history": True}),
                     timestamp.strftime('%Y-%m-%d %H:%M:%S')),
                )
                if source == "buyer":
                    last_buyer_event = event
                    last_seller = None
                elif delivery == "succeeded":
                    last_seller = (event, content)
            if last_seller:
                event, content = last_seller
                db.conn.execute(
                    """INSERT INTO ai_conversation_sessions
                    (cookie_id,chat_id,buyer_id,item_id,latest_event_id,generation,updated_at)
                    VALUES(?,?,?,?,?,0,?)""", (cookie_id, chat_id, buyer_id, default_item, event, time.time()),
                )
                with patch.dict(os.environ, {
                    "AI_REPLY_CONVERSATION_QUALITY_MODE": "on",
                    "AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS": cookie_id,
                }):
                    recorded = AIConversationStateService(db).set_pending_question(
                        cookie_id=cookie_id, chat_id=chat_id, buyer_id=buyer_id, item_id=default_item,
                        event_id=event, generation=0, question=content, question_event_id=event,
                    )
                if not recorded:
                    raise FixtureError(f"seed question could not be recorded for {scenario_id}")
            selection = setup.get("pending_order_selection")
            if selection:
                selected_candidates = list(selection.get("candidates") or [])
                if not set(selected_candidates).issubset(order_ids):
                    raise FixtureError("pending selection contains an order absent from setup")
                support_module.SupportService(db).save_context(
                    (cookie_id, chat_id, buyer_id, default_item),
                    candidates=selected_candidates, question=str(selection.get("question") or "订单状态"),
                )
    if keyword_rows and not db.save_text_keywords_only(cookie_id, keyword_rows):
        raise RuntimeError("failed to seed isolated keyword rules")
    for scenario in scenarios:
        profile = (scenario.get("integration_setup") or {}).get("knowledge_profile")
        if profile:
            for item_id in {_scenario_item_id(str(scenario['id']), turn) for turn in scenario['turns']}:
                db.save_ai_item_knowledge_draft(cookie_id, item_id, profile, "synthetic-replay")
                db.publish_ai_item_knowledge(cookie_id, item_id)


def _configure_turn(db: DBManager, cookie_id: str, turn: Mapping[str, Any], base_settings: Mapping[str, Any]) -> None:
    settings = dict(base_settings)
    settings["ai_enabled"] = bool(turn.get("ai_enabled", True))
    if not db.save_ai_reply_settings(cookie_id, settings):
        raise RuntimeError("failed to update isolated AI setting")


@contextmanager
def _integration_runtime(db: DBManager, cookie_id: str, controller: IntegrationController):
    original_support_route = support_module.SupportService.route
    original_context_reader = ai_module.ai_reply_engine.get_conversation_context

    async def support_route_spy(service, *args: Any, **kwargs: Any):
        state = controller.current()
        state.calls["support"] += 1
        state.call_sequence.append("support")
        result = await original_support_route(service, *args, **kwargs)
        if isinstance(result, dict):
            state.route = "support"
            state.support_route = str(result.get("route") or "")
            state.support_order_id = str(result.get("order_id") or "")
        return result

    def context_reader_spy(*args: Any, **kwargs: Any):
        state = controller.current()
        state.calls["context_read"] += 1
        state.call_sequence.append("context_read")
        result = original_context_reader(*args, **kwargs)
        if isinstance(result, list):
            state.context_rows = deepcopy(result)
            state.context_read_row_count = max(state.context_read_row_count, len(result))
            state.context_assistant_count = max(
                state.context_assistant_count,
                sum(
                    1 for value in result
                    if isinstance(value, dict)
                    and str(value.get("role") or "")
                    in {"assistant", "assistant_generated"}
                ),
            )
        return result

    env = {
        "AI_REPLY_CONVERSATION_QUALITY_MODE": "on",
        "AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS": cookie_id,
        "AI_REPLY_ORDER_CLOSURE": "true",
        "AI_REPLY_ORDER_CLOSURE_ACCOUNTS": cookie_id,
    }
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, env, clear=False))
        stack.enter_context(patch.object(db_module, "db_manager", db))
        stack.enter_context(patch.object(live_module, "db_manager", db))
        stack.enter_context(patch.object(ai_module, "db_manager", db))
        stack.enter_context(patch.object(live_module, "AUTO_REPLY", {"enabled": True}))
        stack.enter_context(patch.object(live_module, "AI_REPLY_SHADOW_ENABLED", False))
        stack.enter_context(patch.object(support_module.SupportService, "route", new=support_route_spy))
        stack.enter_context(patch.object(support_module, "send_channel", new=controller.send_channel))
        stack.enter_context(patch("order_sync_service.fetch_xianyu_order_detail", new=controller.order_transport))
        stack.enter_context(patch.object(ai_module.ai_reply_engine, "_call_configured_model", new=controller.provider_call))
        stack.enter_context(patch.object(ai_module.ai_reply_engine, "get_conversation_context", new=context_reader_spy))
        yield


def _message_frame(message_id: str, timestamp: int) -> dict[str, Any]:
    return {
        "1": {
            "5": timestamp,
            "10": {
                "bizTag": json.dumps(
                    {"sourceId": "synthetic", "messageId": message_id},
                    ensure_ascii=False,
                )
            },
        }
    }


async def _execute_turn(
    live: XianyuLive,
    controller: ReplayController,
    candidate_id: str,
    scenario_id: str,
    turn_index: int,
    turn: dict[str, Any],
    history_before: Sequence[dict[str, str]],
) -> TurnState:
    state = controller.begin_turn(turn, history_before)
    chat_id = f"replay:{candidate_id}:{scenario_id}"
    buyer_id = f"buyer:{scenario_id}"
    item_id = str(turn.get("item_id") or f"item:{scenario_id}")
    message_id = str(turn.get("message_id") or f"{candidate_id}:{scenario_id}:{turn_index}")
    message_data = _message_frame(message_id, turn_index)
    image_refs = tuple(turn.get("image_refs") or ())
    common = {
        "message_data": message_data,
        "websocket": object(),
        "send_user_name": "合成买家",
        "send_user_id": buyer_id,
        "send_message": str(turn["message"]),
        "item_id": item_id,
        "chat_id": chat_id,
        "msg_time": f"synthetic-{turn_index}",
        "image_refs": image_refs,
        "order_id": turn.get("order_id"),
    }

    if turn.get("entry", "direct") == "dedup":
        repeat = int(turn.get("repeat", 2))
        task: asyncio.Task[Any] | None = None
        for iteration in range(repeat):
            await live._schedule_debounced_reply(**common)
            if iteration == 0:
                pending = live.message_debounce_tasks.get(chat_id) or {}
                task = pending.get("task")
        if task is not None:
            await task
    else:
        await live._process_chat_message_reply(**common)
    return state


def _load_real_model_config(path: Path | None) -> dict[str, str]:
    if path is None:
        raise FixtureError("--real-model requires --real-model-config")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FixtureError("real-model config could not be read") from exc
    if isinstance(payload, dict) and isinstance(payload.get("provider"), dict):
        payload = payload["provider"]
    if not isinstance(payload, dict):
        raise FixtureError("real-model config must be a JSON object")
    config = {
        "api_key": str(payload.get("api_key") or "").strip(),
        "base_url": str(payload.get("base_url") or "").strip(),
        "model_name": str(payload.get("model_name") or payload.get("model") or "").strip(),
    }
    if not all(config.values()):
        raise FixtureError("real-model config requires api_key, base_url and model_name")
    return config


def _integration_route_sequence(state: IntegrationTurnState) -> list[str]:
    return [
        value for value in state.call_sequence
        if value in {"support", "keyword", "faq", "ai", "default"}
    ]


def _evaluate_integration_turn(state: IntegrationTurnState, turn: Mapping[str, Any], reply: str,
                               *, facts: Mapping[str, Any] | None = None,
                               session: Mapping[str, Any] | None = None) -> list[str]:
    failures: list[str] = []
    revision = turn.get("integration_expect")
    expected = dict(turn)
    if isinstance(revision, dict):
        # Keep the legacy dispatch assertions intact, while the integration
        # contract can describe the new coordinator's behavior explicitly.
        expected.pop("support_route", None)
        expected.pop("expect_attempts", None)
        expected.update(revision)
    expected_source = str(expected.get("source") or "none")
    actual_source = state.route if (state.sent or state.sent_images) else "none"
    allowed_sources = list(expected.get("allowed_sources") or [expected_source])
    if actual_source not in allowed_sources:
        failures.append(f"source expected={expected_source} actual={actual_source}")
    expected_send_count = int(expected.get("expected_send_count", 0 if expected_source == "none" else 1))
    actual_send_count = len(state.sent) + len(state.sent_images)
    if expected_send_count != actual_send_count:
        failures.append(f"send_count expected={expected_send_count} actual={actual_send_count}")
    for phrase in expected.get("expect_contains") or []:
        if str(phrase) not in reply:
            failures.append(f"reply missing required phrase: {phrase!r}")
    for phrase in expected.get("expect_excludes") or []:
        if str(phrase) in reply:
            failures.append(f"reply contains forbidden phrase: {phrase!r}")
    for alternatives in expected.get("expect_any") or []:
        if not any(str(phrase) in reply for phrase in alternatives):
            failures.append(f"reply missing alternatives: {alternatives!r}")
    max_chars = expected.get("max_chars")
    if max_chars is not None and len(reply) > int(max_chars):
        failures.append(f"reply length {len(reply)} exceeds max_chars={max_chars}")
    expected_route = str(expected.get("support_route") or "").strip()
    if expected_route and state.support_route != expected_route:
        failures.append(f"support_route expected={expected_route} actual={state.support_route or '-'}")
    expected_attempts = expected.get("expect_attempts")
    if expected_attempts is None and revision is None:
        expected_attempts = _expected_attempts(dict(turn))
    actual_attempts = _integration_route_sequence(state)
    if expected_attempts is not None and list(expected_attempts) != actual_attempts:
        failures.append(f"attempts expected={expected_attempts} actual={actual_attempts}")
    if "order_id" in (revision or {}):
        resolved = state.support_order_id or str((session or {}).get("selected_order_id") or "")
        if resolved != str(revision["order_id"]):
            failures.append(f"selected_order expected={revision['order_id']} actual={resolved}")
    for kind, wanted in expected.get("expect_facts", {}).items():
        actual = (facts or {}).get(kind, {}).get("value", {})
        for key, value in wanted.items():
            if actual.get(key) != value:
                failures.append(f"fact {kind}.{key} expected={value!r} actual={actual.get(key)!r}")
    for kind in expected.get("expect_missing_facts") or []:
        if kind in (facts or {}):
            failures.append(f"unexpected fact: {kind}")
    for key, value in expected.get("expect_session", {}).items():
        if (session or {}).get(key) != value:
            failures.append(f"session {key} expected={value!r} actual={(session or {}).get(key)!r}")
    context_text = json.dumps(state.context_rows, ensure_ascii=False)
    for phrase in expected.get("expect_context_contains") or []:
        if str(phrase) not in context_text:
            failures.append(f"context missing prior statement: {phrase!r}")
    if "max_provider_calls" in expected and state.calls["provider"] > int(expected["max_provider_calls"]):
        failures.append("provider call budget exceeded")
    return failures


def _fact_source_report(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(kind): {
            "source": str((fact or {}).get("source") or ""),
            "source_event_id": str((fact or {}).get("source_event_id") or ""),
            "subject": str((fact or {}).get("subject") or ""),
        }
        for kind, fact in snapshot.items() if isinstance(fact, dict)
    }


def _conversation_rows(db: DBManager, cookie_id: str, chat_id: str, item_id: str) -> list[dict[str, Any]]:
    with db.lock:
        cursor = db.conn.execute(
            "SELECT id,role,content,source,delivery_state,event_id,reply_to_id,metadata_json,order_id "
            "FROM ai_conversations WHERE cookie_id=? AND chat_id=? AND item_id=? ORDER BY id",
            (cookie_id, chat_id, item_id),
        )
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


async def _execute_integration_turn(
    db: DBManager, live: XianyuLive, controller: IntegrationController,
    candidate_id: str, scenario_id: str, turn_index: int, turn: dict[str, Any],
) -> dict[str, Any]:
    state = controller.begin_turn(turn)
    chat_id = f"replay:{scenario_id}"
    buyer_id = f"buyer:{scenario_id}"
    item_id = _scenario_item_id(scenario_id, turn)
    message_id = str(turn.get("message_id") or f"integration:{candidate_id}:{scenario_id}:{turn_index}")
    image_refs = tuple(turn.get("image_refs") or ())
    state_service = AIConversationStateService(db)
    before_rows = _conversation_rows(db, live.cookie_id, chat_id, item_id)
    structure_errors: list[str] = []
    started = time.perf_counter()
    message_data = _message_frame(message_id, int(time.time() * 1000))
    common = {
        "message_data": message_data, "websocket": object(),
        "send_user_name": "隔离回放买家", "send_user_id": buyer_id,
        "send_message": str(turn.get("message") or ""), "item_id": item_id,
        "chat_id": chat_id, "msg_time": f"integration-{turn_index}",
        "image_refs": image_refs,
        "order_id": turn.get("input_order_id", turn.get("order_id")),
    }
    try:
        repeat = int(turn.get("repeat", 2)) if turn.get("entry") == "dedup" else 1
        scheduled_task: asyncio.Task[Any] | None = None
        for _iteration in range(repeat):
            state.calls["state_record_inbound"] += 1
            state.call_sequence.append("state_record_inbound")
            quality_event = await asyncio.to_thread(
                state_service.record_inbound, cookie_id=live.cookie_id, chat_id=chat_id,
                buyer_id=buyer_id, item_id=item_id, event_id=message_id,
                content=str(turn.get("message") or ""), order_id=common["order_id"],
                image_refs=image_refs, observed_at=time.time(),
                metadata={"message_kind": "integration_replay"},
            )
            if quality_event.duplicate:
                continue
            if turn.get("entry") == "dedup":
                await live._schedule_debounced_reply(**common, quality_event=quality_event)
                scheduled_task = (live.message_debounce_tasks.get(chat_id) or {}).get("task")
            else:
                state.calls["formal_process"] += 1
                state.call_sequence.append("formal_process")
                await live._process_chat_message_reply(**common, quality_event=quality_event)
        if scheduled_task is not None:
            state.calls["formal_process"] += 1
            state.call_sequence.append("formal_process")
            await scheduled_task
    except Exception as exc:
        marker = f"formal_entry:{type(exc).__name__}"
        structure_errors.append(marker)
        state.errors.append(marker)

    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    after_rows = _conversation_rows(db, live.cookie_id, chat_id, item_id)
    inbound_rows = [row for row in after_rows if str(row.get("event_id") or "") == message_id]
    if not inbound_rows:
        structure_errors.append("inbound_event_not_persisted")
    assistant_rows = [
        row for row in after_rows
        if str(row.get("reply_to_id") or "") == message_id
        and str(row.get("role") or "") in {"assistant", "assistant_generated"}
    ]
    actual_reply = "\n".join(state.sent).strip()
    if not actual_reply and assistant_rows:
        actual_reply = str(assistant_rows[-1].get("content") or "")
    if state.sent and not assistant_rows:
        structure_errors.append("sent_reply_not_persisted")
    elif state.sent and str(assistant_rows[-1].get("delivery_state") or "") != "succeeded":
        structure_errors.append("persisted_reply_not_acknowledged")

    facts = state_service.fact_snapshot(live.cookie_id, chat_id, buyer_id, item_id)
    session = state_service.get_session(live.cookie_id, chat_id, buyer_id, item_id)
    assertion_failures = _evaluate_integration_turn(state, turn, actual_reply, facts=facts, session=session)
    return {
        "turn": turn_index, "request": str(turn.get("message") or ""),
        "reply": actual_reply, "route": state.route if (state.sent or state.sent_images) else "none",
        "support_route": state.support_route, "fact_sources": _fact_source_report(facts),
        "facts": facts,
        "resolved_order_id": state.support_order_id or str(session.get("selected_order_id") or ""),
        "model_requests": state.model_requests,
        "expectation_revision": str((turn.get("integration_expect") or {}).get("reason") or ""),
        "state": {
            "generation": int(session.get("generation") or 0),
            "selected_order_id": str(session.get("selected_order_id") or ""),
            "diagnosis_stage": str(session.get("diagnosis_stage") or ""),
            "pending_question_fact_kind": str(session.get("pending_question_fact_kind") or ""),
        },
        "elapsed_ms": elapsed_ms, "call_counts": dict(sorted(state.calls.items())),
        "call_sequence": list(state.call_sequence), "assert_failures": assertion_failures,
        "context_read_row_count": state.context_read_row_count,
        "context_assistant_count": state.context_assistant_count,
        "structure_errors": structure_errors, "runtime_errors": list(state.errors),
        "transport_actions": list(state.transport_actions),
        "history_before_db_count": len(before_rows), "history_after_db_count": len(after_rows),
        "persisted_reply_count": len(assistant_rows), "image_refs_count": len(image_refs),
        "image_fetch_performed": False, "quality_score": QUALITY_SCORE_NOT_EVALUATED,
    }


async def run_integration_replay(
    fixture: dict[str, Any], *,
    candidates: Sequence[str] = ("integration-stub",),
    scenario_ids: Sequence[str] | None = None,
    real_model: bool = False,
    real_model_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Replay with a real temporary DBManager and production dispatch services.

    Starting resources are explicit fixture inputs. Expected source values are
    assertions only; all actual routing remains in the production services.
    """
    validate_fixture(fixture)
    selected = set(scenario_ids or ())
    scenarios = [
        scenario for scenario in fixture["scenarios"]
        if not selected or str(scenario.get("id")) in selected
    ]
    if selected:
        missing = selected - {str(scenario.get("id")) for scenario in scenarios}
        if missing:
            raise FixtureError(f"unknown scenario ids: {sorted(missing)}")
    candidate_names = [str(name).strip() for name in candidates if str(name).strip()]
    if not candidate_names or len(candidate_names) != len(set(candidate_names)):
        raise FixtureError("candidate names must be non-empty and unique")
    if real_model and not real_model_config:
        raise FixtureError("real-model integration requires explicit isolated config")
    unsupported = {
        str(turn["event_kind"]) for scenario in scenarios for turn in scenario["turns"]
        if turn.get("event_kind") not in {None, "buyer_text"}
    }
    if unsupported:
        raise FixtureError("package events require an execution adapter: " + ", ".join(sorted(unsupported)))

    candidate_reports: list[dict[str, Any]] = []
    total_assertions = 0
    all_structure_errors: list[dict[str, Any]] = []
    source_counts: Counter[str] = Counter()
    total_provider_calls = 0
    total_image_turns = 0

    for candidate_id in candidate_names:
        scenario_reports: list[dict[str, Any]] = []
        candidate_structure_errors: list[str] = []
        integrity_results: list[str] = []
        fk_count = 0
        # Every complete conversation owns its database, caches and live object.
        # Two scenarios may intentionally reuse identical product/message ids.
        for raw_scenario in scenarios:
            scenario = deepcopy(raw_scenario)
            integration_spec = (fixture.get("integration_overrides") or {}).get(str(scenario["id"]), {})
            if not isinstance(integration_spec, dict):
                raise FixtureError("integration scenario overrides must be an object")
            if "seed_history" in integration_spec:
                scenario["seed_history"] = deepcopy(integration_spec["seed_history"])
            for index, override in enumerate(integration_spec.get("turns") or []):
                if index >= len(scenario["turns"]) or not isinstance(override, dict):
                    raise FixtureError("integration turn override does not match the source conversation")
                if any(name in override for name in ("message", "message_id", "entry")):
                    raise FixtureError("integration overrides cannot replace buyer events")
                scenario["turns"][index].update(deepcopy(override))
            scenario["integration_setup"] = {
                **(fixture.get("integration_setup") or {}),
                **(integration_spec.get("setup") or {}),
                **(scenario.get("integration_setup") or {}),
            }
            scenario_id = str(scenario["id"])
            with tempfile.TemporaryDirectory(prefix="conversation-quality-") as directory:
                environment = {name: str(Path(directory) / name.lower()) for name in (
                    "ACCOUNT_CREDENTIAL_KEY_FILE", "AI_PROVIDER_KEY_FILE", "SYSTEM_SECRET_KEY_FILE"
                )}
                with patch.dict(os.environ, environment), patch.object(
                    ai_module, "ai_reply_engine", ai_module.AIReplyEngine()
                ):
                    controller = IntegrationController(real_model=real_model)
                    db = DBManager(str(Path(directory) / "integration.sqlite3"))
                    db.sql_log_enabled = False
                    cookie_id = "quality-replay-" + hashlib.sha256(
                        f"{candidate_id}:{scenario_id}".encode()
                    ).hexdigest()[:12]
                    try:
                        base_settings = _seed_integration_account(
                            db, cookie_id, model_config=real_model_config if real_model else None
                        )
                        _seed_integration_scenarios(db, cookie_id, [scenario])
                        live = _new_integration_live(controller, cookie_id)
                        turn_reports: list[dict[str, Any]] = []
                        with _integration_runtime(db, cookie_id, controller):
                            for turn_index, turn in enumerate(scenario["turns"], start=1):
                                _configure_turn(db, cookie_id, turn, base_settings)
                                turn_report = await _execute_integration_turn(
                                    db, live, controller, candidate_id, scenario_id, turn_index, turn
                                )
                                turn_reports.append(turn_report)
                                total_assertions += len(turn_report["assert_failures"])
                                total_provider_calls += int(turn_report["call_counts"].get("provider", 0))
                                total_image_turns += int(turn_report["image_refs_count"] > 0)
                                source_counts[turn_report["route"]] += 1
                                for error in turn_report["structure_errors"]:
                                    candidate_structure_errors.append(f"{scenario_id}/turn-{turn_index}:{error}")
                        with db.lock:
                            integrity = str(db.conn.execute("PRAGMA integrity_check").fetchone()[0])
                            foreign_keys = len(db.conn.execute("PRAGMA foreign_key_check").fetchall())
                        integrity_results.append(integrity)
                        fk_count += foreign_keys
                        if integrity != "ok" or foreign_keys:
                            candidate_structure_errors.append(f"{scenario_id}:database_integrity_failed")
                        scenario_reports.append({
                            "id": scenario_id, "split": scenario.get("split", "development"),
                            "family": scenario.get("family", scenario_id),
                            "turn_count": len(turn_reports),
                            "passed": integrity == "ok" and not foreign_keys and not any(
                                value["structure_errors"] or value["runtime_errors"]
                                or value["assert_failures"] for value in turn_reports
                            ),
                            "structure_passed": not any(value["structure_errors"] for value in turn_reports),
                            "assertion_failure_count": sum(len(value["assert_failures"]) for value in turn_reports),
                            "turns": turn_reports,
                        })
                    finally:
                        db.close()
        candidate_reports.append({
            "id": candidate_id,
            "passed": not candidate_structure_errors and all(value["passed"] for value in scenario_reports),
            "structure_passed": not candidate_structure_errors,
            "quality_score": QUALITY_SCORE_NOT_EVALUATED,
            "scenario_count": len(scenario_reports),
            "turn_count": sum(value["turn_count"] for value in scenario_reports),
            "assertion_failure_count": sum(value["assertion_failure_count"] for value in scenario_reports),
            "database_integrity": "ok" if all(value == "ok" for value in integrity_results) else "failed",
            "foreign_key_violations": fk_count,
            "scenarios": scenario_reports, "structure_errors": candidate_structure_errors,
        })
        if candidate_structure_errors:
            all_structure_errors.append({"candidate": candidate_id, "errors": candidate_structure_errors})

    provenance = fixture.get("provenance") or {}
    structure_passed = not all_structure_errors
    runtime_error_count = sum(
        len(turn["runtime_errors"])
        for candidate in candidate_reports
        for scenario in candidate["scenarios"]
        for turn in scenario["turns"]
    )
    return {
        "fixture_id": fixture.get("fixture_id"),
        "fixture_kind": str(provenance.get("kind") or "unknown"),
        "eval_package_reused": bool(provenance.get("eval_package_reused")),
        "mode": "integration",
        "passed": structure_passed and runtime_error_count == 0 and total_assertions == 0,
        "structure_passed": structure_passed,
        "assertions_passed": total_assertions == 0,
        "runtime_passed": runtime_error_count == 0,
        "quality_score": QUALITY_SCORE_NOT_EVALUATED,
        "unique_scenario_count": len(scenarios),
        "candidate_count": len(candidate_reports),
        "scenario_runs": len(scenarios) * len(candidate_reports),
        "turn_runs": sum(report["turn_count"] for report in candidate_reports),
        "assertion_failure_count": total_assertions,
        "source_counts": dict(sorted(source_counts.items())),
        "evidence": {
            "structure_error_count": sum(
                len(value["errors"]) for value in all_structure_errors
            ),
            "runtime_error_count": runtime_error_count,
            "missing_image_turn_count": total_image_turns,
            "real_model_not_run": not bool(real_model and total_provider_calls),
        },
        "capabilities": {
            "production_reply_entry_called": True,
            "real_temporary_dbmanager": True, "real_support_service": True,
            "real_keyword_matching": True, "real_faq_matching": True,
            "real_conversation_state": True,
            "provider_boundary": "real_model" if real_model else "stubbed",
            "provider_call_count": total_provider_calls,
            "real_model_invoked": bool(real_model and total_provider_calls),
            "real_image_fetched": False, "image_turn_count": total_image_turns,
            "production_database_opened": False,
            "customer_transport_network_performed": False,
            "notification_performed": False, "fulfilment_performed": False,
        },
        "candidates": candidate_reports, "structure_errors": all_structure_errors,
    }


def _expected_attempts(turn: dict[str, Any]) -> list[str]:
    source = turn["source"]
    attempts = ["support"]
    if source == "support":
        return attempts

    if turn.get("image_refs"):
        attempts.append("ai")
        if source in {"default", "none"}:
            attempts.append("default")
        return attempts

    attempts.append("keyword")
    if source == "keyword":
        return attempts
    attempts.append("faq")
    if source == "faq":
        return attempts
    attempts.append("ai")
    if source == "ai":
        return attempts
    attempts.append("default")
    return attempts


def _evaluate_turn(state: TurnState, turn: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    expected_source = str(turn["source"])
    actual_source = state.resolved_source if state.sent or state.sent_images else "none"
    if actual_source != expected_source:
        failures.append(f"source expected={expected_source} actual={actual_source}")

    expected_send_count = int(
        turn.get("expected_send_count", 0 if expected_source == "none" else 1)
    )
    actual_send_count = len(state.sent) + len(state.sent_images)
    if actual_send_count != expected_send_count:
        failures.append(
            f"send_count expected={expected_send_count} actual={actual_send_count}"
        )

    content = "\n".join(state.sent)
    for phrase in turn.get("expect_contains") or []:
        if str(phrase) not in content:
            failures.append(f"reply missing required phrase: {phrase!r}")
    for phrase in turn.get("expect_excludes") or []:
        if str(phrase) in content:
            failures.append(f"reply contains forbidden phrase: {phrase!r}")
    max_chars = turn.get("max_chars")
    if max_chars is not None and len(content) > int(max_chars):
        failures.append(f"reply length {len(content)} exceeds max_chars={max_chars}")

    expected_attempts = list(turn.get("expect_attempts") or _expected_attempts(turn))
    if state.attempts != expected_attempts:
        failures.append(
            f"attempts expected={expected_attempts} actual={state.attempts}"
        )

    expected_hint = turn.get("faq_hint")
    if expected_hint is not None and state.forwarded_faq_hint != expected_hint:
        failures.append(
            f"faq_hint expected={expected_hint!r} actual={state.forwarded_faq_hint!r}"
        )
    if state.external_actions:
        failures.append(f"external actions attempted: {state.external_actions}")
    return failures


def _history_digest(history: Sequence[dict[str, str]]) -> str:
    encoded = json.dumps(list(history), ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def run_replay(
    fixture: dict[str, Any],
    *,
    candidates: Sequence[str] = ("dispatch-stub",),
    scenario_ids: Sequence[str] | None = None,
    include_histories: bool = False,
) -> dict[str, Any]:
    """Run isolated candidates through the formal reply and duplicate entries."""

    validate_fixture(fixture)
    selected = set(scenario_ids or ())
    scenarios = [
        scenario
        for scenario in fixture["scenarios"]
        if not selected or scenario["id"] in selected
    ]
    if selected:
        missing = selected - {scenario["id"] for scenario in scenarios}
        if missing:
            raise FixtureError(f"unknown scenario ids: {sorted(missing)}")
    candidate_names = [str(name).strip() for name in candidates if str(name).strip()]
    if not candidate_names or len(candidate_names) != len(set(candidate_names)):
        raise FixtureError("candidate names must be non-empty and unique")

    candidate_reports: list[dict[str, Any]] = []
    all_failures: list[dict[str, Any]] = []
    aggregate_sources: Counter[str] = Counter()

    for candidate_id in candidate_names:
        scenario_reports: list[dict[str, Any]] = []
        candidate_histories: dict[str, list[dict[str, str]]] = {}
        for scenario in scenarios:
            scenario_id = str(scenario["id"])
            controller = ReplayController(candidate_id, scenario_id)
            live = _new_live(controller, candidate_id, scenario_id)
            history = deepcopy(scenario.get("seed_history") or [])
            turn_reports: list[dict[str, Any]] = []
            scenario_failures: list[str] = []

            with _isolated_runtime(controller):
                for turn_index, turn in enumerate(scenario["turns"], start=1):
                    state = await _execute_turn(
                        live,
                        controller,
                        candidate_id,
                        scenario_id,
                        turn_index,
                        turn,
                        history,
                    )
                    failures = _evaluate_turn(state, turn)
                    scenario_failures.extend(
                        f"turn {turn_index}: {failure}" for failure in failures
                    )
                    aggregate_sources[state.resolved_source if state.sent else "none"] += 1
                    turn_reports.append(
                        {
                            "turn": turn_index,
                            "source": state.resolved_source if state.sent else "none",
                            "attempts": list(state.attempts),
                            "sent_count": len(state.sent) + len(state.sent_images),
                            "history_before_count": len(state.history_before),
                            "faq_hint_forwarded": state.forwarded_faq_hint,
                            "failures": failures,
                        }
                    )
                    history.append({"role": "buyer", "content": str(turn["message"])})
                    history.extend(
                        {"role": "assistant", "content": content}
                        for content in state.sent
                    )

            candidate_histories[scenario_id] = history
            scenario_report = {
                "id": scenario_id,
                "passed": not scenario_failures,
                "turn_count": len(scenario["turns"]),
                "history_entries": len(history),
                "history_digest": _history_digest(history),
                "turns": turn_reports,
                "failures": scenario_failures,
            }
            scenario_reports.append(scenario_report)
            if scenario_failures:
                all_failures.append(
                    {
                        "candidate": candidate_id,
                        "scenario": scenario_id,
                        "failures": scenario_failures,
                    }
                )

        candidate_report: dict[str, Any] = {
            "id": candidate_id,
            "passed": all(report["passed"] for report in scenario_reports),
            "scenario_count": len(scenario_reports),
            "turn_count": sum(report["turn_count"] for report in scenario_reports),
            "scenarios": scenario_reports,
            "history_digests": {
                scenario_id: _history_digest(history)
                for scenario_id, history in candidate_histories.items()
            },
        }
        if include_histories:
            candidate_report["histories"] = candidate_histories
        candidate_reports.append(candidate_report)

    coverage = Counter(
        str(tag)
        for scenario in scenarios
        for tag in (scenario.get("tags") or [])
    )
    provenance = fixture.get("provenance") or {}
    return {
        "fixture_id": fixture.get("fixture_id"),
        "fixture_kind": str(provenance.get("kind") or "unknown"),
        "eval_package_reused": bool(provenance.get("eval_package_reused")),
        "passed": not all_failures,
        "unique_scenario_count": len(scenarios),
        "candidate_count": len(candidate_reports),
        "scenario_runs": len(scenarios) * len(candidate_reports),
        "turn_runs": sum(report["turn_count"] for report in candidate_reports),
        "coverage": dict(sorted(coverage.items())),
        "source_counts": dict(sorted(aggregate_sources.items())),
        "capabilities": {
            "production_reply_entry_called": True,
            "production_dedup_entry_called": any(
                turn.get("entry") == "dedup"
                for scenario in scenarios
                for turn in scenario["turns"]
            ),
            "real_model_invoked": False,
            "real_image_fetched": False,
            "production_database_opened": False,
            "network_send_performed": False,
            "notification_performed": False,
            "fulfilment_performed": False,
        },
        "candidates": candidate_reports,
        "failures": all_failures,
    }


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Replay multi-turn cases through dispatch smoke or real-SQLite integration."
    )
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument(
        "--mode", choices=("dispatch", "integration"), default="dispatch",
        help="dispatch keeps the legacy smoke; integration uses real temporary DB/services.",
    )
    parser.add_argument(
        "--candidate",
        action="append",
        dest="candidates",
        help="Isolated candidate name; may be repeated. Defaults to dispatch-stub.",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        dest="scenarios",
        help="Run one scenario id; may be repeated.",
    )
    parser.add_argument("--json-report", type=Path)
    parser.add_argument("--include-histories", action="store_true")
    parser.add_argument(
        "--real-model", action="store_true",
        help="Integration only: call the explicitly configured provider; customer transport remains stubbed.",
    )
    parser.add_argument(
        "--real-model-config", type=Path,
        help="JSON file with api_key/base_url/model_name. Values are never printed in reports.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    fixture = load_fixture(args.fixture)
    if args.real_model and args.mode != "integration":
        raise FixtureError("--real-model is available only with --mode integration")
    if args.mode == "integration":
        model_config = _load_real_model_config(args.real_model_config) if args.real_model else None
        report = asyncio.run(
            run_integration_replay(
                fixture, candidates=args.candidates or ("integration-stub",),
                scenario_ids=args.scenarios, real_model=args.real_model,
                real_model_config=model_config,
            )
        )
    else:
        report = asyncio.run(
            run_replay(
                fixture, candidates=args.candidates or ("dispatch-stub",),
                scenario_ids=args.scenarios, include_histories=args.include_histories,
            )
        )
    if args.json_report:
        _write_report(args.json_report, report)

    status = "PASS" if report["passed"] else "FAIL"
    if args.mode == "integration":
        print(
            f"CONVERSATION_QUALITY_INTEGRATION={status} fixture={report['fixture_id']} "
            f"candidates={report['candidate_count']} scenarios={report['unique_scenario_count']} "
            f"turns={report['turn_runs']} assertion_failures={report['assertion_failure_count']} "
            f"quality_score={report['quality_score']}"
        )
        print(
            f"CHECKS structure_passed={str(report['structure_passed']).lower()} "
            f"runtime_passed={str(report['runtime_passed']).lower()} "
            f"assertions_passed={str(report['assertions_passed']).lower()}"
        )
        print(
            f"BOUNDARY real_model={str(report['capabilities']['real_model_invoked']).lower()} "
            "real_image=false production_db=false customer_network_send=false "
            "notification=false fulfilment=false"
        )
        for failure in report["structure_errors"]:
            print(
                f"STRUCTURE_FAIL candidate={failure['candidate']}: "
                + "; ".join(failure["errors"])
            )
        for candidate in report["candidates"]:
            for scenario in candidate["scenarios"]:
                for turn in scenario["turns"]:
                    for failure in turn["assert_failures"]:
                        print(f"ASSERT_FAIL scenario={scenario['id']} turn={turn['turn']}: {failure}")
                    for failure in turn["runtime_errors"]:
                        print(f"RUNTIME_FAIL scenario={scenario['id']} turn={turn['turn']}: {failure}")
    else:
        print(
            f"CONVERSATION_QUALITY_DISPATCH={status} fixture={report['fixture_id']} "
            f"candidates={report['candidate_count']} scenarios={report['unique_scenario_count']} "
            f"scenario_runs={report['scenario_runs']} turns={report['turn_runs']}"
        )
        print(
            "BOUNDARY real_model=false real_image=false production_db=false "
            "network_send=false notification=false fulfilment=false"
        )
        for failure in report["failures"]:
            print(
                f"FAIL candidate={failure['candidate']} scenario={failure['scenario']}: "
                + "; ".join(failure["failures"])
            )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
