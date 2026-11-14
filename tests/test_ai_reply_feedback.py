import os

os.environ["DB_PATH"] = ":memory:"

import json
import sqlite3
import threading
from typing import Optional

import pytest
from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient

from ai_reply_feedback_api import install as install_feedback_api
from services.ai_reply_feedback import (
    AIReplyFeedbackService,
    FeedbackConflictError,
    FeedbackNotFoundError,
    FeedbackValidationError,
    install_schema,
)


BASE_SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL
);

CREATE TABLE cookies (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id)
);

CREATE TABLE item_info (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cookie_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    UNIQUE(cookie_id, item_id),
    FOREIGN KEY(cookie_id) REFERENCES cookies(id)
);

CREATE TABLE ai_conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cookie_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    order_id TEXT,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    intent TEXT,
    bargain_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL,
    delivery_state TEXT NOT NULL,
    event_id TEXT,
    reply_to_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    FOREIGN KEY(cookie_id) REFERENCES cookies(id)
);

CREATE TABLE orders (
    order_id TEXT PRIMARY KEY,
    item_id TEXT,
    buyer_id TEXT,
    cookie_id TEXT,
    order_status TEXT DEFAULT 'unknown'
);

CREATE TABLE ai_item_knowledge_profiles (
    cookie_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    published_version INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(cookie_id, item_id)
);

CREATE TABLE ai_faq_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cookie_id TEXT NOT NULL,
    item_id TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    phrasings_json TEXT NOT NULL DEFAULT '[]',
    intent TEXT NOT NULL DEFAULT 'default',
    answers_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK(status IN ('draft', 'published', 'rejected')),
    source TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at TEXT,
    UNIQUE(cookie_id, item_id, question),
    FOREIGN KEY(cookie_id) REFERENCES cookies(id)
);
"""


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.lock = threading.RLock()


@pytest.fixture()
def db():
    value = FakeDB()
    value.conn.executescript(BASE_SCHEMA)
    value.conn.executemany(
        "INSERT INTO users(id, username) VALUES (?, ?)",
        [(1, "owner-one"), (2, "owner-two")],
    )
    value.conn.executemany(
        "INSERT INTO cookies(id, user_id) VALUES (?, ?)",
        [("account-1", 1), ("account-2", 2)],
    )
    value.conn.executemany(
        "INSERT INTO item_info(cookie_id, item_id) VALUES (?, ?)",
        [("account-1", "item-1"), ("account-2", "item-2")],
    )
    value.conn.executemany(
        """
        INSERT INTO ai_item_knowledge_profiles(cookie_id, item_id, published_version)
        VALUES (?, ?, ?)
        """,
        [("account-1", "item-1", 7), ("account-2", "item-2", 3)],
    )
    install_schema(value.conn)
    yield value
    value.conn.close()


def add_exchange(
    db: FakeDB,
    *,
    cookie_id: str = "account-1",
    chat_id: str = "chat-1",
    buyer_id: str = "buyer-1",
    item_id: str = "item-1",
    order_id: Optional[str] = None,
    question: str = "这个版本可以用吗",
    reply: str = "旧错误答案",
    delivery_state: str = "succeeded",
    source: str = "assistant_generated",
    explicit_link: bool = True,
    add_decoy_question: bool = False,
    knowledge_version: Optional[int] = 7,
    platform_event_key: Optional[str] = None,
    reply_selected_order_id: Optional[str] = None,
):
    base_time = float(
        db.conn.execute("SELECT COALESCE(MAX(created_at), 0) + 10 FROM ai_conversations").fetchone()[0]
    )
    inbound_event = platform_event_key or f"buyer-event-{int(base_time)}"
    question_cursor = db.conn.execute(
        """
        INSERT INTO ai_conversations (
            cookie_id, chat_id, user_id, item_id, order_id, role, content,
            source, delivery_state, event_id, created_at
        ) VALUES (?, ?, ?, ?, ?, 'user', ?, 'buyer', 'received', ?, ?)
        """,
        (cookie_id, chat_id, buyer_id, item_id, order_id, question, inbound_event, base_time),
    )
    question_id = int(question_cursor.lastrowid)
    decoy_id = None
    if add_decoy_question:
        decoy_cursor = db.conn.execute(
            """
            INSERT INTO ai_conversations (
                cookie_id, chat_id, user_id, item_id, order_id, role, content,
                source, delivery_state, created_at
            ) VALUES (?, ?, ?, ?, ?, 'user', '无关的后续问题', 'buyer', 'received', ?)
            """,
            (cookie_id, chat_id, buyer_id, item_id, order_id, base_time + 1),
        )
        decoy_id = int(decoy_cursor.lastrowid)
    reply_cursor = db.conn.execute(
        """
        INSERT INTO ai_conversations (
            cookie_id, chat_id, user_id, item_id, order_id, role, content,
            source, delivery_state, event_id, reply_to_id, metadata_json, created_at
        ) VALUES (?, ?, ?, ?, ?, 'assistant', ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            cookie_id,
            chat_id,
            buyer_id,
            item_id,
            order_id,
            reply,
            source,
            delivery_state,
            f"send-event-{question_id}",
            inbound_event if explicit_link else None,
            json.dumps({
                "send_confirmed": delivery_state == "succeeded",
                **({"knowledge_version": knowledge_version} if knowledge_version is not None else {}),
                **({"selected_order_id": reply_selected_order_id} if reply_selected_order_id else {}),
            }),
            base_time + 2,
        ),
    )
    db.conn.commit()
    return question_id, int(reply_cursor.lastrowid), decoy_id


def create_candidate(db: FakeDB):
    question_id, reply_id, _ = add_exchange(db)
    service = AIReplyFeedbackService(db)
    submitted = service.submit_feedback(
        1,
        reply_id,
        "incorrect",
        correction_text="正确答案需要人工确认",
    )
    return service, question_id, reply_id, int(submitted["candidate"]["id"])


def create_reviewed_candidate(db: FakeDB, *, target_faq_entry_id: Optional[int] = None):
    service, _, _, candidate_id = create_candidate(db)
    service.create_faq_draft(
        1,
        candidate_id,
        question="这个版本可以用吗",
        phrasings=["这个能用吗"],
        answers={"*": "只要不是团队版且不是免费版就可以使用"},
        target_faq_entry_id=target_faq_entry_id,
    )
    evaluation = service.record_evaluation(
        1,
        candidate_id,
        suite_name="manual-regression",
        dataset_version="redacted-v1",
        cases=[{"case_id": "case-1", "passed": True, "note": "人工核对通过"}],
    )
    review_state = service.get_candidate(1, candidate_id)
    service.review_candidate(
        1,
        candidate_id,
        decision="approve",
        evaluation_id=evaluation["id"],
        confirm_conflicts=bool(review_state["review_confirmation_required"]),
        conflict_review_hash=review_state["conflict_review_hash"],
    )
    return service, candidate_id


def test_feedback_binds_delivered_reply_explicit_question_product_and_knowledge_version(db):
    question_id, reply_id, decoy_id = add_exchange(db, add_decoy_question=True)
    result = AIReplyFeedbackService(db).submit_feedback(1, reply_id, "helpful")

    assert result["created"] is True
    assert result["candidate"]["candidate_kind"] == "excellent_example"
    assert result["candidate"]["state"] == "proposed"
    assert result["candidate"]["draft_evidence"]["basis"]["ai_answer_is_not_proof"] is True
    assert result["feedback"]["question_id"] == question_id
    assert result["feedback"]["question_id"] != decoy_id
    assert result["feedback"]["item_id"] == "item-1"
    assert result["feedback"]["item_knowledge_version"] == 7

    stored = db.conn.execute(
        """
        SELECT question_link_type, reply_event_hash, reply_metadata_hash
        FROM ai_reply_feedback WHERE reply_id = ?
        """,
        (reply_id,),
    ).fetchone()
    assert stored[0] == "explicit"
    assert stored[1]
    assert stored[2]


def test_draft_ambiguous_cross_tenant_and_invalid_explicit_link_are_rejected(db):
    service = AIReplyFeedbackService(db)
    _, draft_reply, _ = add_exchange(db, delivery_state="draft")
    with pytest.raises(FeedbackValidationError, match="确认送达"):
        service.submit_feedback(1, draft_reply, "helpful")

    _, ambiguous_reply, _ = add_exchange(
        db,
        chat_id="chat-ambiguous",
        delivery_state="ambiguous",
    )
    with pytest.raises(FeedbackValidationError, match="确认送达"):
        service.submit_feedback(1, ambiguous_reply, "helpful")

    _, tenant_two_reply, _ = add_exchange(
        db,
        cookie_id="account-2",
        chat_id="chat-2",
        buyer_id="buyer-2",
        item_id="item-2",
    )
    with pytest.raises(FeedbackNotFoundError):
        service.submit_feedback(1, tenant_two_reply, "helpful")

    _, invalid_link_reply, _ = add_exchange(db, chat_id="chat-invalid-link")
    db.conn.execute(
        "UPDATE ai_conversations SET reply_to_id = 999999 WHERE id = ?",
        (invalid_link_reply,),
    )
    db.conn.commit()
    with pytest.raises(FeedbackValidationError, match="真实买家提问"):
        service.submit_feedback(1, invalid_link_reply, "helpful")


def test_incorrect_feedback_creates_candidate_without_learning_old_answer(db):
    service, question_id, reply_id, candidate_id = create_candidate(db)

    assert db.conn.execute("SELECT COUNT(*) FROM ai_faq_entries").fetchone()[0] == 0
    candidate = service.get_candidate(1, candidate_id)
    assert candidate["state"] == "draft"
    assert candidate["question_id"] == question_id
    assert candidate["source_reply_id"] == reply_id
    assert candidate["suggested_correction"] == "正确答案需要人工确认"

    stored_text = " ".join(
        str(value or "")
        for value in db.conn.execute(
            """
            SELECT f.correction_text, f.note, c.question_text, c.suggested_correction,
                   c.draft_answers_json, c.draft_evidence_json
            FROM ai_reply_feedback f
            JOIN ai_reply_feedback_candidates c ON c.feedback_id = f.id
            WHERE c.id = ?
            """,
            (candidate_id,),
        ).fetchone()
    )
    assert "旧错误答案" not in stored_text


def test_human_authored_faq_draft_stays_offline_and_rejects_old_wrong_answer(db):
    service, _, _, candidate_id = create_candidate(db)

    with pytest.raises(FeedbackValidationError, match="不能照搬"):
        service.create_faq_draft(
            1,
            candidate_id,
            answers={"*": "旧错误答案"},
        )

    candidate = service.create_faq_draft(
        1,
        candidate_id,
        phrasings=["这个能不能用"],
        answers={"*": "只要不是团队版且不是免费版就可以使用"},
    )
    assert candidate["state"] == "draft"
    assert candidate["faq_entry_id"] is None
    assert candidate["draft_evidence"]["human_authored"] is True
    assert db.conn.execute("SELECT COUNT(*) FROM ai_faq_entries").fetchone()[0] == 0


def test_publish_requires_matching_passing_evaluation_and_explicit_human_review(db):
    service, _, _, candidate_id = create_candidate(db)
    candidate = service.create_faq_draft(
        1,
        candidate_id,
        answers={"*": "只要不是团队版且不是免费版就可以使用"},
    )

    with pytest.raises(FeedbackConflictError, match="人工审核"):
        service.publish_candidate(1, candidate_id)

    failed = service.record_evaluation(
        1,
        candidate_id,
        suite_name="manual-regression",
        dataset_version="redacted-v1",
        cases=[
            {
                "case_id": "case-failed",
                "passed": False,
                "note": "仍会重复追问",
                "raw_buyer_message": "该字段不能落库",
            }
        ],
    )
    assert failed["passed"] is False
    assert "raw_buyer_message" not in json.dumps(failed["evidence"], ensure_ascii=False)
    with pytest.raises(FeedbackValidationError, match="未全部通过"):
        service.review_candidate(
            1,
            candidate_id,
            decision="approve",
            evaluation_id=failed["id"],
        )

    passed = service.record_evaluation(
        1,
        candidate_id,
        suite_name="manual-regression",
        dataset_version="redacted-v2",
        cases=[
            {"case_id": "short-answer", "passed": True, "note": "不重复追问"},
            {"case_id": "quota-known", "passed": True, "note": "保留已知额度"},
        ],
    )
    approved = service.review_candidate(
        1,
        candidate_id,
        decision="approve",
        evaluation_id=passed["id"],
    )
    assert approved["state"] == "approved"

    published = service.publish_candidate(1, candidate_id)
    assert published["version"]["action"] == "publish"
    assert published["version"]["can_rollback"] is True
    assert db.conn.execute(
        "SELECT status FROM ai_faq_entries WHERE id = ?",
        (published["faq_entry_id"],),
    ).fetchone()[0] == "published"


def test_existing_published_faq_remains_live_until_publish_and_can_rollback(db):
    cursor = db.conn.execute(
        """
        INSERT INTO ai_faq_entries (
            cookie_id, item_id, question, phrasings_json, intent,
            answers_json, status, source, evidence_json, published_at
        ) VALUES ('account-1', 'item-1', '这个版本可以用吗', '[]', 'default',
                  ?, 'published', 'manual', '{}', CURRENT_TIMESTAMP)
        """,
        (json.dumps({"*": "旧的已审核答案"}, ensure_ascii=False),),
    )
    faq_entry_id = int(cursor.lastrowid)
    db.conn.commit()

    service, candidate_id = create_reviewed_candidate(
        db,
        target_faq_entry_id=faq_entry_id,
    )
    reviewed = service.get_candidate(1, candidate_id)
    target_conflicts = [
        row for row in reviewed["reviewable_conflicts"] if row.get("is_update_target")
    ]
    assert len(target_conflicts) == 1
    assert target_conflicts[0]["relation"] == "duplicate"
    assert target_conflicts[0]["semantic_status"] == "not_adjudicated"
    before_publish = json.loads(
        db.conn.execute(
            "SELECT answers_json FROM ai_faq_entries WHERE id = ?",
            (faq_entry_id,),
        ).fetchone()[0]
    )
    assert before_publish["*"] == "旧的已审核答案"

    published = service.publish_candidate(1, candidate_id)
    after_publish = json.loads(
        db.conn.execute(
            "SELECT answers_json FROM ai_faq_entries WHERE id = ?",
            (faq_entry_id,),
        ).fetchone()[0]
    )
    assert after_publish["*"] == "只要不是团队版且不是免费版就可以使用"

    rollback = service.rollback_version(1, published["version"]["id"])
    assert rollback["version"]["action"] == "rollback"
    assert rollback["version"]["can_rollback"] is False
    restored = db.conn.execute(
        "SELECT status, answers_json FROM ai_faq_entries WHERE id = ?",
        (faq_entry_id,),
    ).fetchone()
    assert restored[0] == "published"
    assert json.loads(restored[1])["*"] == "旧的已审核答案"
    assert service.get_candidate(1, candidate_id)["state"] == "rolled_back"
    with pytest.raises(FeedbackConflictError, match="当前生效"):
        service.rollback_version(1, published["version"]["id"])


def test_candidate_and_version_api_paths_do_not_leak_across_tenants(db):
    service, candidate_id = create_reviewed_candidate(db)
    published = service.publish_candidate(1, candidate_id)
    version_id = int(published["version"]["id"])

    with pytest.raises(FeedbackNotFoundError):
        service.get_candidate(2, candidate_id)
    with pytest.raises(FeedbackNotFoundError):
        service.rollback_version(2, version_id)

    app = FastAPI()
    router = APIRouter()

    async def auth(x_user_id: int = Header(...)):
        return {"user_id": x_user_id}

    install_feedback_api(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)

    hidden_candidate = client.get(
        f"/ai-reply-feedback/candidates/{candidate_id}",
        headers={"x-user-id": "2"},
    )
    assert hidden_candidate.status_code == 404

    hidden_version = client.post(
        f"/ai-reply-feedback/versions/{version_id}/rollback",
        headers={"x-user-id": "2"},
    )
    assert hidden_version.status_code == 404

    tenant_two_queue = client.get(
        "/ai-reply-feedback/candidates",
        headers={"x-user-id": "2"},
    )
    assert tenant_two_queue.status_code == 200
    assert tenant_two_queue.json() == {"items": []}

    owner_candidate = client.get(
        f"/ai-reply-feedback/candidates/{candidate_id}",
        headers={"x-user-id": "1"},
    )
    assert owner_candidate.status_code == 200
    assert owner_candidate.json()["state"] == "published"


def test_text_event_key_and_historical_knowledge_version_are_preserved(db):
    _, reply_id, _ = add_exchange(
        db,
        chat_id="chat-text-event",
        platform_event_key="2098428137555415043",
        knowledge_version=7,
    )
    db.conn.execute(
        "UPDATE ai_item_knowledge_profiles SET published_version = 99 "
        "WHERE cookie_id='account-1' AND item_id='item-1'"
    )
    db.conn.commit()

    result = AIReplyFeedbackService(db).submit_feedback(1, reply_id, "helpful")
    assert result["feedback"]["question_link_type"] == "explicit"
    assert result["feedback"]["item_knowledge_version"] == 7

    _, missing_version_reply, _ = add_exchange(
        db,
        chat_id="chat-no-version",
        knowledge_version=None,
    )
    missing = AIReplyFeedbackService(db).submit_feedback(1, missing_version_reply, "helpful")
    assert missing["feedback"]["item_knowledge_version"] == 0


def test_selected_order_can_bind_to_unscoped_question_after_independent_validation(db):
    db.conn.execute(
        "INSERT INTO orders(order_id,item_id,buyer_id,cookie_id) VALUES ('order-1','item-1','buyer-1','account-1')"
    )
    question_id, reply_id, _ = add_exchange(
        db,
        chat_id="chat-selected-order",
        order_id=None,
        reply_selected_order_id="order-1",
    )
    result = AIReplyFeedbackService(db).submit_feedback(1, reply_id, "helpful")
    assert result["feedback"]["question_id"] == question_id
    assert result["feedback"]["order_id"] == "order-1"

    db.conn.execute(
        "UPDATE orders SET buyer_id='someone-else' WHERE order_id='order-1'"
    )
    _, bad_reply, _ = add_exchange(
        db,
        chat_id="chat-selected-order-bad",
        order_id=None,
        reply_selected_order_id="order-1",
    )
    db.conn.commit()
    with pytest.raises(FeedbackValidationError, match="不匹配"):
        AIReplyFeedbackService(db).submit_feedback(1, bad_reply, "helpful")


def test_null_and_empty_order_are_equivalent_for_preceding_question(db):
    question_id, reply_id, _ = add_exchange(
        db,
        chat_id="chat-empty-order",
        explicit_link=False,
        order_id=None,
    )
    db.conn.execute("UPDATE ai_conversations SET order_id='' WHERE id=?", (question_id,))
    db.conn.execute("UPDATE ai_conversations SET order_id=NULL WHERE id=?", (reply_id,))
    db.conn.commit()
    result = AIReplyFeedbackService(db).submit_feedback(1, reply_id, "helpful")
    assert result["feedback"]["question_id"] == question_id


def test_short_or_case_specific_question_stays_pending_without_unconditional_faq(db):
    _, reply_id, _ = add_exchange(db, chat_id="chat-short", question="有吗")
    service = AIReplyFeedbackService(db)
    result = service.submit_feedback(
        1,
        reply_id,
        "incorrect",
        correction_text="这个商品当前支持标准版本。",
        reason_category="omission",
    )
    candidate = result["candidate"]
    assert candidate["state"] == "proposed"
    assert candidate["generic_knowledge_eligible"] is False
    assert candidate["draft_answers"] == {}
    assert "ambiguous_short_question" in candidate["draft_evidence"]["exclusions"]
    with pytest.raises(FeedbackValidationError, match="适用条件"):
        service.create_faq_draft(1, candidate["id"], answers={"*": "支持标准版本"})


def test_editing_draft_invalidates_previous_manual_review_evidence(db):
    service, _, _, candidate_id = create_candidate(db)
    evaluation = service.record_evaluation(
        1,
        candidate_id,
        suite_name="manual-regression",
        dataset_version="v1",
        review_mode="manual_review",
        cases=[{"case_id": "before-edit", "passed": True, "note": "人工核对"}],
    )
    assert evaluation["review_mode"] == "manual_review"
    service.create_faq_draft(
        1,
        candidate_id,
        answers={"*": "修改后的人工答案"},
    )
    with pytest.raises(FeedbackConflictError, match="当前草稿版本"):
        service.review_candidate(
            1,
            candidate_id,
            decision="approve",
            evaluation_id=evaluation["id"],
        )


def test_publish_and_rollback_recheck_live_cookie_ownership_and_preserve_hit_count(db):
    service, candidate_id = create_reviewed_candidate(db)
    db.conn.execute("UPDATE cookies SET user_id=2 WHERE id='account-1'")
    db.conn.commit()
    with pytest.raises(FeedbackNotFoundError, match="不属于"):
        service.publish_candidate(1, candidate_id)

    db.conn.execute("UPDATE cookies SET user_id=1 WHERE id='account-1'")
    db.conn.commit()
    published = service.publish_candidate(1, candidate_id)
    faq_id = published["faq_entry_id"]
    db.conn.execute("UPDATE ai_faq_entries SET hit_count=23 WHERE id=?", (faq_id,))
    db.conn.commit()
    rollback = service.rollback_version(1, published["version"]["id"])
    assert rollback["faq"]["hit_count"] == 23

    db.conn.execute("DELETE FROM ai_faq_entries WHERE id=?", (faq_id,))
    db.conn.commit()
    service2, candidate2 = create_reviewed_candidate(db)
    published2 = service2.publish_candidate(1, candidate2)
    db.conn.execute("UPDATE cookies SET user_id=2 WHERE id='account-1'")
    db.conn.commit()
    with pytest.raises(FeedbackNotFoundError, match="不属于"):
        service2.rollback_version(1, published2["version"]["id"])


def test_api_recent_replies_auth_and_manual_review_mode_are_explicit(db):
    _, reply_id, _ = add_exchange(db, chat_id="chat-api-recent")
    app = FastAPI()
    router = APIRouter()

    async def auth(x_user_id: int = Header(...)):
        return {"user_id": x_user_id}

    install_feedback_api(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)

    other = client.get(
        "/ai-reply-feedback/recent-replies?cookie_id=account-1",
        headers={"x-user-id": "2"},
    )
    assert other.status_code == 200
    assert other.json() == {"items": []}

    owner = client.get(
        "/ai-reply-feedback/recent-replies?cookie_id=account-1",
        headers={"x-user-id": "1"},
    )
    assert owner.status_code == 200
    assert owner.json()["items"][0]["id"] == reply_id

    feedback = client.post(
        "/ai-reply-feedback",
        headers={"x-user-id": "1"},
        json={
            "reply_id": reply_id,
            "verdict": "incorrect",
            "reason_category": "factual_error",
            "correction_text": "人工确认后的正确答案",
        },
    )
    assert feedback.status_code == 200
    candidate_id = feedback.json()["candidate"]["id"]
    invalid_mode = client.post(
        f"/ai-reply-feedback/candidates/{candidate_id}/evaluations",
        headers={"x-user-id": "1"},
        json={
            "suite_name": "ui-review",
            "dataset_version": "v1",
            "review_mode": "model_replay",
            "cases": [{"case_id": "c1", "passed": True}],
        },
    )
    assert invalid_mode.status_code == 400


def test_metadata_knowledge_version_skips_missing_primary_field(db):
    _, reply_id, _ = add_exchange(
        db,
        chat_id="chat-version-fallback",
        knowledge_version=None,
    )
    db.conn.execute(
        "UPDATE ai_conversations SET metadata_json=? WHERE id=?",
        (json.dumps({"knowledge_version": None, "item_knowledge_version": 12}), reply_id),
    )
    db.conn.commit()

    result = AIReplyFeedbackService(db).submit_feedback(1, reply_id, "helpful")
    assert result["feedback"]["item_knowledge_version"] == 12


def test_feedback_evidence_includes_only_redacted_prior_same_buyer_item_context(db):
    db.conn.execute(
        """
        INSERT INTO ai_conversations(
            cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,metadata_json,created_at
        ) VALUES ('account-1','chat-history','buyer-1','item-1','user',?,
                  'buyer','received','{}',1)
        """,
        ("我的余额500，邮箱 private@example.com，订单号123456789012345",),
    )
    db.conn.execute(
        """
        INSERT INTO ai_conversations(
            cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,metadata_json,created_at
        ) VALUES ('account-1','chat-history','seller-1','item-1','assistant','请继续说明问题',
                  'assistant_generated','succeeded',?,2)
        """,
        (json.dumps({"buyer_id": "buyer-1"}),),
    )
    db.conn.execute(
        """
        INSERT INTO ai_conversations(
            cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,metadata_json,created_at
        ) VALUES ('account-1','chat-history','buyer-other','item-1','user','别的买家私聊',
                  'buyer','received','{}',3)
        """
    )
    db.conn.execute(
        """
        INSERT INTO ai_conversations(
            cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,metadata_json,created_at
        ) VALUES ('account-1','chat-history-old','buyer-1','item-1','user','跨会话同买家前文',
                  'buyer','received','{}',4)
        """
    )
    for recipient, metadata, content in (
        ('buyer-other', {'buyer_id': 'buyer-other'}, '同聊天另一个买家的客服回复'),
        ('buyer-1', {'buyer_id': 'buyer-other'}, '明确接收人冲突的客服回复'),
        ('seller-1', {}, '没有买家归属证据的旧客服回复'),
    ):
        db.conn.execute('''INSERT INTO ai_conversations
            (cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,metadata_json,created_at)
            VALUES('account-1','chat-history',?,'item-1','assistant',?,
                   'assistant_generated','succeeded',?,5)''',
            (recipient, content, json.dumps(metadata)))
    _, reply_id, _ = add_exchange(
        db,
        chat_id="chat-history",
        buyer_id="buyer-1",
        question="这个版本可以用吗",
    )
    db.conn.execute(
        """
        INSERT INTO ai_conversations(
            cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,metadata_json,created_at
        ) VALUES ('account-1','chat-history','buyer-1','item-1','user','回复之后的新消息',
                  'buyer','received','{}',999)
        """
    )
    db.conn.commit()

    result = AIReplyFeedbackService(db).submit_feedback(
        1,
        reply_id,
        "incorrect",
        correction_text="标准个人版本可以使用",
    )
    history = result["candidate"]["draft_evidence"]["context"]["history"]
    serialized = json.dumps(history, ensure_ascii=False)
    assert "请继续说明问题" in serialized
    assert "跨会话同买家前文" in serialized
    assert "别的买家私聊" not in serialized
    assert '同聊天另一个买家的客服回复' not in serialized
    assert '明确接收人冲突的客服回复' not in serialized
    assert '没有买家归属证据的旧客服回复' not in serialized
    assert "回复之后的新消息" not in serialized
    assert "private@example.com" not in serialized
    assert "123456789012345" not in serialized
    assert "余额500" not in serialized
    assert "[邮箱]" in serialized
    assert "[编号]" in serialized
    assert "[私人数值]" in serialized
    assert all(int(row["record_id"]) < reply_id for row in history)


def test_editing_draft_preserves_original_exclusions_and_applicability(db):
    _, reply_id, _ = add_exchange(db, chat_id="chat-preserve", question="有吗")
    service = AIReplyFeedbackService(db)
    submitted = service.submit_feedback(
        1,
        reply_id,
        "incorrect",
        correction_text="标准个人版本可以使用",
    )
    candidate_id = int(submitted["candidate"]["id"])
    edited = service.create_faq_draft(
        1,
        candidate_id,
        question="标准个人版本可以使用吗",
        answers={"presale": "标准个人版本可以使用"},
    )

    assert edited["generic_knowledge_eligible"] is False
    assert "ambiguous_short_question" in edited["draft_evidence"]["exclusions"]
    assert edited["draft_evidence"]["applicability"] == submitted["candidate"]["draft_evidence"]["applicability"]


def test_conflict_records_cover_faq_and_candidate_without_semantic_claim(db):
    db.conn.execute(
        """
        INSERT INTO ai_faq_entries(
            cookie_id,item_id,question,answers_json,status,source,evidence_json
        ) VALUES ('account-1','item-1','这个能用吗',?,'published','manual','{}')
        """,
        (json.dumps({"*": "已有人工答案"}, ensure_ascii=False),),
    )
    _, first_reply, _ = add_exchange(
        db,
        chat_id="chat-conflict-first",
        question="标准版可以用吗",
    )
    service = AIReplyFeedbackService(db)
    service.submit_feedback(
        1,
        first_reply,
        "incorrect",
        correction_text="标准版可以使用",
    )
    _, second_reply, _ = add_exchange(
        db,
        chat_id="chat-conflict-second",
        question="这个版本可以用吗",
    )
    second = service.submit_feedback(
        1,
        second_reply,
        "incorrect",
        correction_text="这个版本需要人工确认后使用",
    )
    conflicts = second["candidate"]["draft_evidence"]["conflicts"]

    assert {row["source_type"] for row in conflicts} == {"faq", "candidate"}
    assert all(row["relation"] in {"duplicate", "potential_conflict"} for row in conflicts)
    assert all(row["semantic_status"] == "not_adjudicated" for row in conflicts)
    assert all(row["manual_confirmation_required"] is True for row in conflicts)


def test_conflict_confirmation_is_bound_to_current_draft_and_live_conflict_set(db):
    db.conn.execute(
        """
        INSERT INTO ai_faq_entries(
            cookie_id,item_id,question,answers_json,status,source,evidence_json
        ) VALUES ('account-1','item-1','这个能用吗',?,'published','manual','{}')
        """,
        (json.dumps({"*": "已有人工答案"}, ensure_ascii=False),),
    )
    _, reply_id, _ = add_exchange(
        db,
        chat_id="chat-confirm-hash",
        question="这个版本可以用吗",
    )
    service = AIReplyFeedbackService(db)
    submitted = service.submit_feedback(
        1,
        reply_id,
        "incorrect",
        correction_text="标准版可以使用",
    )
    candidate_id = int(submitted["candidate"]["id"])
    first = service.create_faq_draft(
        1,
        candidate_id,
        answers={"*": "标准版可以使用"},
    )
    old_review_hash = first["conflict_review_hash"]
    second = service.create_faq_draft(
        1,
        candidate_id,
        answers={"*": "标准版与专业版可以使用"},
    )
    assert second["conflict_review_hash"] != old_review_hash
    evaluation = service.record_evaluation(
        1,
        candidate_id,
        suite_name="conflict-review",
        dataset_version="v2",
        cases=[{"case_id": "c1", "passed": True, "note": "人工核对"}],
    )
    with pytest.raises(FeedbackValidationError, match="显式人工确认"):
        service.review_candidate(
            1,
            candidate_id,
            decision="approve",
            evaluation_id=evaluation["id"],
        )
    with pytest.raises(FeedbackConflictError, match="冲突审查内容已变化"):
        service.review_candidate(
            1,
            candidate_id,
            decision="approve",
            evaluation_id=evaluation["id"],
            confirm_conflicts=True,
            conflict_review_hash=old_review_hash,
        )
    approved = service.review_candidate(
        1,
        candidate_id,
        decision="approve",
        evaluation_id=evaluation["id"],
        confirm_conflicts=True,
        conflict_review_hash=second["conflict_review_hash"],
    )
    assert approved["state"] == "approved"
    assert approved["conflicts_confirmed"] is True

    _, new_reply, _ = add_exchange(
        db,
        chat_id="chat-new-live-conflict",
        question="这个版本能不能用",
    )
    service.submit_feedback(
        1,
        new_reply,
        "incorrect",
        correction_text="需要人工确认版本范围",
    )
    with pytest.raises(FeedbackConflictError, match="重新人工确认"):
        service.publish_candidate(1, candidate_id)
    refreshed = service.get_candidate(1, candidate_id)
    assert refreshed["conflicts_confirmed"] is False
    reconfirmed = service.review_candidate(
        1,
        candidate_id,
        decision="approve",
        confirm_conflicts=True,
        conflict_review_hash=refreshed["conflict_review_hash"],
    )
    assert reconfirmed["conflicts_confirmed"] is True
    published = service.publish_candidate(1, candidate_id)
    assert published["version"]["action"] == "publish"
    published_evidence = json.loads(
        db.conn.execute(
            "SELECT evidence_json FROM ai_faq_entries WHERE id=?",
            (published["faq_entry_id"],),
        ).fetchone()[0]
    )
    assert published_evidence["conflict_review"]["confirmed"] is True
    assert published_evidence["conflict_review"]["semantic_status"] == "not_adjudicated"
    assert published_evidence["conflict_review"]["review_hash"] == refreshed["conflict_review_hash"]
    assert published_evidence["conflicts"]


def test_conflict_review_api_accepts_explicit_confirmation_fields(db):
    db.conn.execute(
        """
        INSERT INTO ai_faq_entries(
            cookie_id,item_id,question,answers_json,status,source,evidence_json
        ) VALUES ('account-1','item-1','这个能用吗',?,'published','manual','{}')
        """,
        (json.dumps({"*": "已有答案"}, ensure_ascii=False),),
    )
    _, reply_id, _ = add_exchange(
        db,
        chat_id="chat-api-conflict",
        question="这个版本可以用吗",
    )
    service = AIReplyFeedbackService(db)
    submitted = service.submit_feedback(
        1,
        reply_id,
        "incorrect",
        correction_text="标准版可以使用",
    )
    candidate_id = int(submitted["candidate"]["id"])
    evaluation = service.record_evaluation(
        1,
        candidate_id,
        suite_name="api-review",
        dataset_version="v1",
        cases=[{"case_id": "c1", "passed": True}],
    )

    app = FastAPI()
    router = APIRouter()

    async def auth(x_user_id: int = Header(...)):
        return {"user_id": x_user_id}

    install_feedback_api(router, auth, lambda: db)
    app.include_router(router)
    client = TestClient(app)
    detail = client.get(
        f"/ai-reply-feedback/candidates/{candidate_id}",
        headers={"x-user-id": "1"},
    )
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["review_confirmation_required"] is True
    assert payload["has_reviewable_conflicts"] is True
    assert payload["conflicts_confirmed"] is False
    assert payload["conflict_review_hash"]

    approved = client.post(
        f"/ai-reply-feedback/candidates/{candidate_id}/review",
        headers={"x-user-id": "1"},
        json={
            "decision": "approve",
            "evaluation_id": evaluation["id"],
            "confirm_conflicts": True,
            "conflict_review_hash": payload["conflict_review_hash"],
        },
    )
    assert approved.status_code == 200
    assert approved.json()["conflicts_confirmed"] is True


@pytest.mark.parametrize(
    ("question", "correction", "order_id", "expected_exclusion"),
    [
        ("我的余额500正常吗", "这是买家当前私有余额", None, "case_specific_state"),
        ("邮箱 private@example.com 可以吗", "请使用自己的邮箱", None, "case_specific_state"),
        ("什么时候发货", "请按商品说明等待处理", "order-private", "order_scoped_case"),
    ],
)
def test_private_balance_email_and_order_cases_are_not_generic_knowledge(
    db, question, correction, order_id, expected_exclusion
):
    if order_id:
        db.conn.execute(
            "INSERT INTO orders(order_id,item_id,buyer_id,cookie_id) VALUES (?,?,?,?)",
            (order_id, "item-1", "buyer-1", "account-1"),
        )
    _, reply_id, _ = add_exchange(
        db,
        chat_id=f"chat-private-{expected_exclusion}-{order_id or 'none'}",
        question=question,
        order_id=order_id,
    )
    result = AIReplyFeedbackService(db).submit_feedback(
        1,
        reply_id,
        "incorrect",
        correction_text=correction,
    )
    candidate = result["candidate"]
    assert candidate["generic_knowledge_eligible"] is False
    assert expected_exclusion in candidate["draft_evidence"]["exclusions"]
    service = AIReplyFeedbackService(db)
    candidate_id = candidate['id']
    draft = service.create_faq_draft(
        1, candidate_id, question='售后核对时如何处理', answers={'presale': correction},
    )
    assert draft['generic_knowledge_eligible'] is False
    assert draft['knowledge_publication_allowed'] is False
    assert not draft['publish_ready']
    evaluation = service.record_evaluation(
        1, candidate_id, suite_name='private-case-regression', dataset_version='synthetic-v1',
        cases=[{'case_id': 'review-only-case', 'passed': True}],
    )
    with pytest.raises(FeedbackValidationError, match='个案证据'):
        service.review_candidate(1, candidate_id, decision='approve', evaluation_id=evaluation['id'])
    # Old versions may already have approved the invalid stage-scoped draft.
    # Publication must recheck independently of the earlier review result.
    db.conn.execute('''UPDATE ai_reply_feedback_candidates SET state='approved',
        reviewed_by_user_id=1, approved_evaluation_id=? WHERE id=?''',
        (evaluation['id'], candidate_id))
    db.conn.commit()
    with pytest.raises(FeedbackValidationError, match='个案证据'):
        service.publish_candidate(1, candidate_id)
    assert db.conn.execute("SELECT COUNT(*) FROM ai_faq_entries WHERE source='reply_feedback'").fetchone()[0] == 0


def test_reusable_stage_answer_remains_publishable(db):
    _, reply_id, _ = add_exchange(db, chat_id='stage-general', question='付费标准版本可以使用吗')
    service = AIReplyFeedbackService(db)
    submitted = service.submit_feedback(1, reply_id, 'incorrect', correction_text='付费标准版本可以使用')
    candidate_id = submitted['candidate']['id']
    draft = service.create_faq_draft(1, candidate_id, answers={'presale': '付费标准版本可以使用'})
    assert draft['knowledge_publication_allowed'] is True
    evaluation = service.record_evaluation(
        1, candidate_id, suite_name='stage-general', dataset_version='synthetic-v1',
        cases=[{'case_id': 'general-stage', 'passed': True}],
    )
    service.review_candidate(1, candidate_id, decision='approve', evaluation_id=evaluation['id'])
    published = service.publish_candidate(1, candidate_id)
    answers = db.conn.execute('SELECT answers_json FROM ai_faq_entries WHERE id=?',
                              (published['faq_entry_id'],)).fetchone()[0]
    assert json.loads(answers) == {'presale': '付费标准版本可以使用'}


def test_private_proposed_case_can_be_rejected_without_publishing_or_losing_evidence(db):
    _, reply_id, _ = add_exchange(db, chat_id='private-case-review', question='我的余额500正常吗')
    service = AIReplyFeedbackService(db)
    submitted = service.submit_feedback(1, reply_id, 'incorrect', correction_text='请核对当前页面和账号')
    candidate_id = submitted['candidate']['id']
    assert submitted['candidate']['state'] == 'proposed'
    rejected = service.review_candidate(1, candidate_id, decision='reject', reason='不采纳为通用知识')
    assert rejected['state'] == 'rejected'
    assert rejected['draft_evidence']['context'] == submitted['candidate']['draft_evidence']['context']
    assert service.get_feedback(1, submitted['feedback']['id'])['id'] == submitted['feedback']['id']
    assert db.conn.execute("SELECT COUNT(*) FROM ai_faq_entries WHERE source='reply_feedback'").fetchone()[0] == 0


@pytest.mark.parametrize(('question', 'answer'), [
    ('商品额度可以叠加吗', '该商品的额度可以叠加'),
    ('在哪里查看点数余额', '在设置里的使用和计费页面查看点数余额'),
    ('适用什么账号', '自己付费开的账号，不是免费版，也不是团队版'),
    ('余额为0时怎么排查', '如果余额为0，请检查邀请页面的奖励信息，不代表邀请奖励为0'),
])
def test_general_product_knowledge_is_not_rejected_for_business_vocabulary(db, question, answer):
    _, reply_id, _ = add_exchange(db, chat_id='general-product-knowledge', question=question)
    service = AIReplyFeedbackService(db)
    submitted = service.submit_feedback(1, reply_id, 'incorrect', correction_text=answer)
    candidate_id = submitted['candidate']['id']
    assert submitted['candidate']['generic_knowledge_eligible'] is True
    draft = service.create_faq_draft(1, candidate_id, answers={'*': answer})
    assert draft['knowledge_publication_allowed'] is True
    assert draft['draft_answers']['*'] == answer
    evaluation = service.record_evaluation(
        1, candidate_id, suite_name='product-rule-regression', dataset_version='synthetic-v1',
        cases=[{'case_id': 'reusable-knowledge', 'passed': True}],
    )
    service.review_candidate(1, candidate_id, decision='approve', evaluation_id=evaluation['id'])
    published = service.publish_candidate(1, candidate_id)
    assert published['version']['action'] == 'publish'


def test_real_dbmanager_end_to_end_feedback_contracts(tmp_path):
    """Exercise the same contracts through the repository's real DBManager/schema."""

    from db_manager import DBManager

    db_path = tmp_path / "reply-feedback-real.db"
    real_db = DBManager(str(db_path))
    try:
        owner_one = int(
            real_db.conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
        )
        owner_two = owner_one + 1000
        real_db.conn.execute(
            """
            INSERT INTO users(id, username, email, password_hash)
            VALUES (?, 'feedback-owner-two', 'feedback-owner-two@example.invalid', 'test-only')
            """,
            (owner_two,),
        )
        real_db.conn.execute(
            "INSERT INTO cookies(id, value, user_id) VALUES ('feedback-real', 'test-cookie', ?)",
            (owner_one,),
        )
        real_db.conn.execute(
            "INSERT INTO item_info(cookie_id, item_id, item_title) VALUES ('feedback-real', 'item-real', '测试商品')"
        )
        real_db.conn.execute(
            """
            INSERT INTO orders(order_id, item_id, buyer_id, cookie_id, order_status)
            VALUES ('order-real', 'item-real', 'buyer-real', 'feedback-real', 'pending_ship')
            """
        )
        real_db.conn.execute(
            """
            INSERT INTO ai_item_knowledge_profiles(cookie_id, item_id, published_version)
            VALUES ('feedback-real', 'item-real', 99)
            ON CONFLICT(cookie_id, item_id) DO UPDATE SET published_version=99
            """
        )

        # Numeric-looking platform key stays TEXT. The buyer row has NULL order,
        # while the reply captured a selected order and historical knowledge v7.
        question = real_db.conn.execute(
            """
            INSERT INTO ai_conversations(
                cookie_id, chat_id, user_id, item_id, order_id, role, content,
                source, delivery_state, event_id, created_at
            ) VALUES ('feedback-real','chat-real','buyer-real','item-real',NULL,
                      'user','这个订单支持吗','buyer','received','2098428137555415043',1)
            """
        )
        question_id = int(question.lastrowid)
        reply = real_db.conn.execute(
            """
            INSERT INTO ai_conversations(
                cookie_id, chat_id, user_id, item_id, order_id, role, content,
                source, delivery_state, event_id, reply_to_id, metadata_json, created_at
            ) VALUES ('feedback-real','chat-real','buyer-real','item-real','',
                      'assistant','支持','assistant_generated','succeeded','reply-real-1',
                      '2098428137555415043',?,2)
            """,
            (json.dumps({"knowledge_version": 7, "selected_order_id": "order-real"}),),
        )
        reply_id = int(reply.lastrowid)
        real_db.conn.commit()

        service = AIReplyFeedbackService(real_db)
        helpful = service.submit_feedback(owner_one, reply_id, "helpful")
        assert helpful["feedback"]["question_id"] == question_id
        assert helpful["feedback"]["order_id"] == "order-real"
        assert helpful["feedback"]["item_knowledge_version"] == 7
        assert helpful["candidate"]["candidate_kind"] == "excellent_example"

        # A second real-schema correction exercises stale manual review,
        # live ownership checks, publish, and hit-count-preserving rollback.
        q2 = real_db.conn.execute(
            """
            INSERT INTO ai_conversations(
                cookie_id, chat_id, user_id, item_id, order_id, role, content,
                source, delivery_state, event_id, created_at
            ) VALUES ('feedback-real','chat-real-2','buyer-real','item-real','',
                      'user','这个版本可以用吗','buyer','received','buyer-real-2',3)
            """
        )
        r2 = real_db.conn.execute(
            """
            INSERT INTO ai_conversations(
                cookie_id, chat_id, user_id, item_id, order_id, role, content,
                source, delivery_state, event_id, reply_to_id, metadata_json, created_at
            ) VALUES ('feedback-real','chat-real-2','buyer-real','item-real',NULL,
                      'assistant','旧错误答案','assistant_generated','succeeded','reply-real-2',
                      'buyer-real-2',?,4)
            """,
            (json.dumps({"knowledge_version": 7}),),
        )
        real_db.conn.commit()
        corrected = service.submit_feedback(
            owner_one,
            int(r2.lastrowid),
            "incorrect",
            correction_text="标准版可以使用",
            reason_category="factual_error",
        )
        candidate_id = int(corrected["candidate"]["id"])
        stale = service.record_evaluation(
            owner_one,
            candidate_id,
            suite_name="real-db-manual-review",
            dataset_version="v1",
            review_mode="manual_review",
            cases=[{"case_id": "before-edit", "passed": True, "note": "人工核对"}],
        )
        service.create_faq_draft(
            owner_one,
            candidate_id,
            answers={"*": "标准版和专业版可以使用"},
        )
        with pytest.raises(FeedbackConflictError, match="当前草稿版本"):
            service.review_candidate(
                owner_one,
                candidate_id,
                decision="approve",
                evaluation_id=stale["id"],
            )
        fresh = service.record_evaluation(
            owner_one,
            candidate_id,
            suite_name="real-db-manual-review",
            dataset_version="v2",
            review_mode="manual_review",
            cases=[{"case_id": "after-edit", "passed": True, "note": "人工复核通过"}],
        )
        service.review_candidate(
            owner_one,
            candidate_id,
            decision="approve",
            evaluation_id=fresh["id"],
        )

        real_db.conn.execute(
            "UPDATE cookies SET user_id=? WHERE id='feedback-real'",
            (owner_two,),
        )
        real_db.conn.commit()
        with pytest.raises(FeedbackNotFoundError, match="不属于"):
            service.publish_candidate(owner_one, candidate_id)

        real_db.conn.execute(
            "UPDATE cookies SET user_id=? WHERE id='feedback-real'",
            (owner_one,),
        )
        real_db.conn.commit()
        published = service.publish_candidate(owner_one, candidate_id)
        faq_id = int(published["faq_entry_id"])
        real_db.conn.execute("UPDATE ai_faq_entries SET hit_count=23 WHERE id=?", (faq_id,))
        real_db.conn.execute(
            "UPDATE cookies SET user_id=? WHERE id='feedback-real'",
            (owner_two,),
        )
        real_db.conn.commit()
        with pytest.raises(FeedbackNotFoundError, match="不属于"):
            service.rollback_version(owner_one, int(published["version"]["id"]))

        real_db.conn.execute(
            "UPDATE cookies SET user_id=? WHERE id='feedback-real'",
            (owner_one,),
        )
        real_db.conn.commit()
        rolled_back = service.rollback_version(owner_one, int(published["version"]["id"]))
        assert rolled_back["faq"]["hit_count"] == 23
    finally:
        real_db.conn.close()
