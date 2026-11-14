import os
import sqlite3
import threading
import time
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services.ai_conversation_reply import ConversationReplyCoordinator
from services.ai_conversation_state import AIConversationStateService, migrate, quality_mode


def _seed_owned_product(connection):
    connection.executescript("""
        CREATE TABLE cookies(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL);
        CREATE TABLE item_info(cookie_id TEXT NOT NULL, item_id TEXT NOT NULL);
        INSERT INTO cookies VALUES('shop-a',1);
        INSERT INTO item_info VALUES('shop-a','item-a');
    """)


def _service():
    connection = sqlite3.connect(":memory:")
    _seed_owned_product(connection)
    migrate(connection.cursor())
    connection.commit()
    return connection, AIConversationStateService(
        SimpleNamespace(conn=connection, lock=threading.RLock())
    )


def _quality_env():
    return patch.dict(
        os.environ,
        {
            "AI_REPLY_CONVERSATION_QUALITY_MODE": "on",
            "AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS": "shop-a",
        },
        clear=False,
    )


def test_empty_allowlist_is_off():
    with patch.dict(
        os.environ,
        {
            "AI_REPLY_CONVERSATION_QUALITY_MODE": "on",
            "AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS": "",
        },
        clear=False,
    ):
        assert quality_mode("shop-a") == "off"


def test_one_inbound_can_preserve_invite_and_zero_balance_as_separate_facts():
    connection, service = _service()
    try:
        with _quality_env():
            event = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-1",
                content="邀请会送500，余额0",
            )
            assert event.duplicate is False
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=event.event_id, generation=event.generation,
                source_content="邀请会送500，余额0",
                updates=[
                    {"fact_kind": "invite_reward", "subject": "default", "source_event_id": "evt-1",
                     "quote": "邀请会送500", "value": {"status": "has", "amount": 500}},
                    {"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-1",
                     "quote": "余额0", "value": {"status": "none", "amount": 0}},
                ],
            ) == 2
            snapshot = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")
        assert snapshot["invite_reward"]["value"]["amount"] == 500
        assert snapshot["invite_reward"]["value"]["status"] == "has"
        assert snapshot["actual_balance"]["value"]["amount"] == 0
        assert snapshot["actual_balance"]["value"]["status"] == "none"
        assert "periodic_quota" not in snapshot
    finally:
        connection.close()


def test_compound_fact_amounts_stay_isolated_without_punctuation():
    connection, service = _service()
    try:
        with _quality_env():
            event = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-tight",
                content="邀请送500余额0",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=event.event_id, generation=event.generation,
                source_content="邀请送500余额0",
                updates=[
                    {"fact_kind": "invite_reward", "subject": "default", "source_event_id": "evt-tight",
                     "quote": "邀请送500", "value": {"status": "has", "amount": 500}},
                    {"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-tight",
                     "quote": "余额0", "value": {"status": "none", "amount": 0}},
                ],
            ) == 2
            snapshot = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")
        assert snapshot["invite_reward"]["value"]["amount"] == 500
        assert snapshot["invite_reward"]["value"]["status"] == "has"
        assert snapshot["actual_balance"]["value"]["amount"] == 0
        assert snapshot["actual_balance"]["value"]["status"] == "none"
    finally:
        connection.close()


def test_file_backed_sqlite_migration_and_event_dedup_are_integral():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "conversation-quality.sqlite3"
        connection = sqlite3.connect(path)
        try:
            _seed_owned_product(connection)
            migrate(connection.cursor(), str(path))
            connection.commit()
            service = AIConversationStateService(
                SimpleNamespace(conn=connection, lock=threading.RLock())
            )
            with _quality_env():
                first = service.record_inbound(
                    cookie_id="shop-a",
                    chat_id="chat-a",
                    buyer_id="buyer-a",
                    item_id="item-a",
                    event_id="evt-file",
                    content="余额1234到账了",
                )
                duplicate = service.record_inbound(
                    cookie_id="shop-a",
                    chat_id="chat-a",
                    buyer_id="buyer-a",
                    item_id="item-a",
                    event_id="evt-file",
                    content="余额1234到账了",
                )
            assert first.duplicate is False
            assert duplicate.duplicate is True
            assert duplicate.conversation_id == first.conversation_id
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert connection.execute(
                "SELECT COUNT(*) FROM ai_conversations WHERE event_id='evt-file'"
            ).fetchone()[0] == 1
        finally:
            connection.close()


def test_questions_and_generic_quota_mentions_do_not_become_actual_balance():
    connection, service = _service()
    try:
        with _quality_env():
            question = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-q",
                content="没有500吗？",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=question.event_id, generation=question.generation,
                source_content="没有500吗？",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-q",
                          "quote": "没有500吗？", "value": {"status": "has", "amount": 500}}],
            ) == 0
            generic = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-generic",
                content="额度500",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=generic.event_id, generation=generic.generation,
                source_content="额度500",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-generic",
                          "quote": "额度500", "value": {"status": "has", "amount": 500}}],
            ) == 0
            snapshot = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")
        assert snapshot == {}
    finally:
        connection.close()


def test_short_answer_only_inherits_live_pending_question_in_same_scope():
    connection, service = _service()
    try:
        with _quality_env():
            first = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-1",
                content="怎么买",
            )
            assert service.set_pending_question(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id=first.event_id,
                generation=first.generation,
                question="你当前账号实际点数余额有吗？",
                question_event_id="reply-1",
                ttl_seconds=60,
            )
            second = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-2",
                content="有",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=second.event_id, generation=second.generation, source_content="有",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-2",
                          "quote": "有", "value": {"status": "has"}}],
            ) == 1
            own = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")

            other_event = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-b",
                item_id="item-a",
                event_id="evt-b",
                content="有",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-b", item_id="item-a",
                source_event_id=other_event.event_id, generation=other_event.generation, source_content="有",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-b",
                          "quote": "有", "value": {"status": "has"}}],
            ) == 0
            other = service.fact_snapshot("shop-a", "chat-a", "buyer-b", "item-a")
        assert own["actual_balance"]["value"]["status"] == "has"
        assert other == {}
    finally:
        connection.close()


def test_expired_pending_question_does_not_inherit_short_answer():
    connection, service = _service()
    try:
        with _quality_env():
            first = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-1",
                content="怎么买",
            )
            service.update_session(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id=first.event_id,
                generation=first.generation,
                pending_question="你有余额吗？",
                pending_question_event_id="reply-1",
                pending_question_fact_kind="actual_balance",
                pending_question_expires_at=time.time() - 1,
            )
            second = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-2",
                content="有",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=second.event_id, generation=second.generation, source_content="有",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-2",
                          "quote": "有", "value": {"status": "has"}}],
            ) == 0
            assert service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a") == {}
    finally:
        connection.close()


def test_unlinked_later_short_answer_does_not_reuse_a_question_generation():
    connection, service = _service()
    try:
        with _quality_env():
            first = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-1",
                content="怎么买",
            )
            service.set_pending_question(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id=first.event_id,
                generation=first.generation,
                question="你当前实际余额有吗？",
                question_event_id="reply-1",
                ttl_seconds=60,
            )
            unrelated = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-2",
                content="等我一下",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=unrelated.event_id, generation=unrelated.generation,
                source_content="等我一下", updates=[],
            ) == 0
            later = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-3",
                content="有",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=later.event_id, generation=later.generation, source_content="有",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-3",
                          "quote": "有", "value": {"status": "has"}}],
            ) == 0
            assert service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a") == {}
    finally:
        connection.close()


def test_process_confirmation_and_image_evidence_are_bound_to_live_pending_question():
    connection, service = _service()
    try:
        with _quality_env():
            first = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-1",
                content="没到账",
            )
            assert service.set_pending_question(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id=first.event_id,
                generation=first.generation,
                question="前面的操作流程完成了吗？",
                question_event_id="reply-process",
                ttl_seconds=60,
            )
            confirmed_event = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-2",
                content="完成了",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=confirmed_event.event_id, generation=confirmed_event.generation,
                source_content="完成了",
                updates=[
                    {"fact_kind": "process_completed", "subject": "default", "source_event_id": "evt-2",
                     "quote": "完成了", "value": {"status": "observed"}},
                    {"fact_kind": "issue_persists", "subject": "default", "source_event_id": "evt-2",
                     "quote": "完成了", "value": {"status": "observed"}},
                ],
            ) == 1
            confirmed = service.get_session("shop-a", "chat-a", "buyer-a", "item-a")
            assert confirmed["diagnosis_stage"] == "quota_check"

            persisted = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-persist", content="还是没到账",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=persisted.event_id, generation=persisted.generation,
                source_content="还是没到账",
                updates=[{"fact_kind": "issue_persists", "subject": "default", "source_event_id": "evt-persist",
                          "quote": "还是没到账", "value": {"status": "observed"}}],
            ) == 1
            assert service.get_session("shop-a", "chat-a", "buyer-a", "item-a")["diagnosis_stage"] == "quota_check"
            image_event = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-3",
                content="[图片]",
                image_refs=["https://example.invalid/evidence.png"],
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=image_event.event_id, generation=image_event.generation,
                source_content="[图片]", source_image_count=1,
                updates=[{"fact_kind": "image_observed", "subject": "default", "source_event_id": "evt-3",
                          "quote": "[图片]", "value": {"image_count": 1, "observations": [{
                              "image_index": 0, "page": "usage_billing", "visible": "余额0",
                              "facts": {"actual_balance": {"status": "none", "amount": 0}},
                              "limitations": "本图不包含邀请奖励页面",
                          }]}}],
            ) == 1
            observed = service.get_session("shop-a", "chat-a", "buyer-a", "item-a")
        assert observed["diagnosis_stage"] == "quota_check"
        assert observed["diagnosis_evidence"]["evidence_event_id"] == "evt-3"
        assert observed["diagnosis_evidence"]["image_count"] == 1
        assert observed["diagnosis_evidence"]["observations"][0]["page"] == "usage_billing"
    finally:
        connection.close()


def test_account_switch_clears_old_subject_workflow_and_facts():
    connection, service = _service()
    try:
        with _quality_env():
            first = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-1",
                content="余额500到账了",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=first.event_id, generation=first.generation,
                source_content="余额500到账了",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-1",
                          "quote": "余额500到账了", "value": {"status": "has", "amount": 500}}],
            ) == 1
            service.update_session(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id=first.event_id,
                generation=first.generation,
                pending_question="发截图看看？",
                selected_order_id="order-old",
            )
            service.advance_diagnosis(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                stage="await_screenshot",
                evidence={"screenshot": True},
                event_id=first.event_id,
                generation=first.generation,
            )
            changed = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-2",
                content="我换了一个账号",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=changed.event_id, generation=changed.generation,
                source_content="我换了一个账号",
                updates=[{"fact_kind": "account_changed", "subject": "default", "source_event_id": "evt-2",
                          "quote": "我换了一个账号", "value": {"status": "observed"}}],
            ) == 1
            session = service.get_session("shop-a", "chat-a", "buyer-a", "item-a")
            snapshot = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")
        assert snapshot == {}
        assert session["pending_question"] == ""
        assert session["selected_order_id"] == ""
        assert session["diagnosis_stage"] == ""
        assert session["diagnosis_evidence"] == {"account_change_event_id": "evt-2"}
        assert session["account_subject"].startswith("account:")
    finally:
        connection.close()


def test_model_updates_require_exact_event_quote_scope_and_value():
    connection, service = _service()
    try:
        with _quality_env():
            event = service.record_inbound(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                event_id="evt-1",
                content="邀请会送500，余额0",
            )
            accepted = service.apply_structured_updates(
                cookie_id="shop-a",
                chat_id="chat-a",
                buyer_id="buyer-a",
                item_id="item-a",
                source_event_id="evt-1",
                generation=event.generation,
                source_content="邀请会送500，余额0",
                updates=[
                    {
                        "fact_kind": "invite_reward",
                        "subject": "default",
                        "source_event_id": "evt-1",
                        "quote": "邀请会送500",
                        "value": {"status": "has", "amount": 500},
                    },
                    {
                        "fact_kind": "actual_balance",
                        "subject": "default",
                        "source_event_id": "evt-1",
                        "quote": "余额0",
                        "value": {"status": "none", "amount": 0},
                    },
                    {
                        "fact_kind": "periodic_quota",
                        "subject": "default",
                        "source_event_id": "evt-1",
                        "quote": "邀请会送500",
                        "value": {"status": "has", "amount": 500},
                    },
                    {
                        "fact_kind": "actual_balance",
                        "subject": "other-account",
                        "source_event_id": "evt-1",
                        "quote": "余额0",
                        "value": {"status": "none", "amount": 0},
                    },
                ],
            )
        assert accepted == 2
    finally:
        connection.close()


def test_negative_fact_never_persists_a_positive_balance_amount():
    connection, service = _service()
    try:
        with _quality_env():
            event = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-negative", content="余额500没到账",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=event.event_id, generation=event.generation,
                source_content="余额500没到账",
                updates=[{"fact_kind": "actual_balance", "subject": "default",
                          "source_event_id": "evt-negative", "quote": "余额500没到账",
                          "value": {"status": "none", "amount": 500}}],
            ) == 0
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=event.event_id, generation=event.generation,
                source_content="余额500没到账",
                updates=[{"fact_kind": "actual_balance", "subject": "default",
                          "source_event_id": "evt-negative", "quote": "余额500没到账",
                          "value": {"status": "none"}}],
            ) == 1
            value = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")["actual_balance"]["value"]
        assert value["status"] == "none"
        assert "amount" not in value
    finally:
        connection.close()


def test_image_numbers_must_be_visible_and_uncertain_image_is_not_none_balance():
    connection, service = _service()
    try:
        with _quality_env():
            uncertain = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-image-uncertain", content="[图片]",
                image_refs=["https://example.invalid/a.png"],
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=uncertain.event_id, generation=uncertain.generation,
                source_content="[图片]", source_image_count=1,
                updates=[{"fact_kind": "image_observed", "subject": "default",
                          "source_event_id": "evt-image-uncertain", "quote": "[图片]",
                          "value": {"image_count": 1, "observations": [{
                              "image_index": 0, "page": "usage_billing",
                              "visible": "页面未显示余额", "limitations": "余额数值无法确定",
                              "facts": {"actual_balance": {"status": "none"}},
                          }]}}],
            ) == 1
            assert "actual_balance" not in service.fact_snapshot(
                "shop-a", "chat-a", "buyer-a", "item-a"
            )

            visible = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-image-visible", content="[图片]",
                image_refs=["https://example.invalid/b.png"],
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=visible.event_id, generation=visible.generation,
                source_content="[图片]", source_image_count=1,
                updates=[{"fact_kind": "image_observed", "subject": "default",
                          "source_event_id": "evt-image-visible", "quote": "[图片]",
                          "value": {"image_count": 1, "observations": [{
                              "image_index": 0, "page": "usage_billing",
                              "visible": "点数余额500", "limitations": "",
                              "facts": {"actual_balance": {"status": "has", "amount": 500}},
                          }]}}],
            ) == 1
            value = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")["actual_balance"]["value"]
        assert value["status"] == "has"
        assert value["amount"] == 500
    finally:
        connection.close()


def test_old_generation_cannot_overwrite_newer_state():
    connection, service = _service()
    try:
        with _quality_env():
            old = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-old", content="余额500到账了",
            )
            service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-new", content="继续问一下",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=old.event_id, generation=old.generation,
                source_content="余额500到账了",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-old",
                          "quote": "余额500到账了", "value": {"status": "has", "amount": 500}}],
            ) == 0
            assert service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a") == {}
    finally:
        connection.close()


def test_inbound_metadata_cannot_override_protected_generation_fields():
    connection, service = _service()
    try:
        with _quality_env():
            event = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-meta", content="hello", image_refs=["https://example.invalid/a.png"],
                metadata={"generation": 999, "quality_mode": "off", "image_count": 999, "received_at": 0,
                          "safe_tag": "ok"},
            )
            row = connection.execute(
                "SELECT metadata_json FROM ai_conversations WHERE id=?", (event.conversation_id,)
            ).fetchone()
            payload = __import__("json").loads(row[0])
        assert event.generation == 1
        assert payload["generation"] == 1
        assert payload["quality_mode"] == "on"
        assert payload["image_count"] == 1
        assert payload["received_at"] > 0
        assert payload["safe_tag"] == "ok"
    finally:
        connection.close()


def test_image_presence_alone_does_not_claim_image_was_observed():
    connection, service = _service()
    try:
        with _quality_env():
            event = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-image", content="[图片]", image_refs=["https://example.invalid/a.png"],
            )
            session = service.get_session("shop-a", "chat-a", "buyer-a", "item-a")
            assert session["diagnosis_stage"] == ""
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=event.event_id, generation=event.generation, source_content="[图片]",
                source_image_count=0,
                updates=[{"fact_kind": "image_observed", "subject": "default", "source_event_id": "evt-image",
                          "quote": "[图片]", "value": {"image_count": 1}}],
            ) == 0
            assert service.get_session("shop-a", "chat-a", "buyer-a", "item-a")["diagnosis_stage"] == ""
    finally:
        connection.close()


def test_account_change_question_does_not_clear_existing_subject_state():
    connection, service = _service()
    try:
        with _quality_env():
            first = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-1", content="余额500到账了",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=first.event_id, generation=first.generation, source_content="余额500到账了",
                updates=[{"fact_kind": "actual_balance", "subject": "default", "source_event_id": "evt-1",
                          "quote": "余额500到账了", "value": {"status": "has", "amount": 500}}],
            ) == 1
            question = service.record_inbound(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                event_id="evt-q-switch", content="如果我换一个账号呢？",
            )
            assert service.apply_structured_updates(
                cookie_id="shop-a", chat_id="chat-a", buyer_id="buyer-a", item_id="item-a",
                source_event_id=question.event_id, generation=question.generation,
                source_content="如果我换一个账号呢？",
                updates=[{"fact_kind": "account_changed", "subject": "default",
                          "source_event_id": "evt-q-switch", "quote": "如果我换一个账号呢？",
                          "value": {"status": "observed"}}],
            ) == 0
            snapshot = service.fact_snapshot("shop-a", "chat-a", "buyer-a", "item-a")
            session = service.get_session("shop-a", "chat-a", "buyer-a", "item-a")
        assert snapshot["actual_balance"]["value"]["amount"] == 500
        assert session["account_subject"] == "default"
    finally:
        connection.close()


def test_faq_scope_and_compound_composition_decision():
    entries = [
        {"id": 1, "item_id": "", "question": "通用"},
        {"id": 2, "item_id": "item-a", "question": "A"},
        {"id": 3, "item_id": "item-b", "question": "B"},
    ]
    scoped = ConversationReplyCoordinator.scoped_faq_entries(entries, "item-a")
    assert [entry["id"] for entry in scoped] == [1, 2]

    direct = ConversationReplyCoordinator.candidates(
        "有效期多久？", None, {"reply": "永久有效", "question": "有效期多久？"}
    )
    compound = ConversationReplyCoordinator.candidates(
        "有效期多久？还能叠加吗？", None, {"reply": "永久有效", "question": "有效期多久？"}
    )
    with _quality_env():
        assert ConversationReplyCoordinator.should_model_compose(
            "shop-a", message="有效期多久？", ai_enabled=True, image_refs=None, candidates=direct
        ) is False
        assert ConversationReplyCoordinator.should_model_compose(
            "shop-a", message="有效期多久？还能叠加吗？", ai_enabled=True,
            image_refs=None, candidates=compound,
        ) is True
