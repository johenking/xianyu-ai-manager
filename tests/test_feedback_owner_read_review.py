"""A saved feedback owner does not confer access after an account transfer."""

import os
os.environ['DB_PATH'] = ':memory:'

import pytest
from test_ai_reply_feedback import db, create_reviewed_candidate  # noqa: F401
from services.ai_reply_feedback import FeedbackNotFoundError


def test_transferred_account_hides_old_feedback_candidates_and_versions(db):
    service, candidate_id = create_reviewed_candidate(db)
    candidate = service.get_candidate(1, candidate_id)
    feedback_id = candidate['feedback_id']
    published = service.publish_candidate(1, candidate_id)
    assert service.list_candidates(1)
    assert service.list_versions(1)
    db.conn.execute("UPDATE cookies SET user_id=2 WHERE id='account-1'")
    db.conn.commit()
    assert service.list_candidates(1) == []
    assert service.list_versions(1) == []
    with pytest.raises(FeedbackNotFoundError):
        service.get_feedback(1, feedback_id)
    with pytest.raises(FeedbackNotFoundError):
        service.get_candidate(1, candidate_id)
    with pytest.raises(FeedbackNotFoundError):
        service.rollback_version(1, published['version']['id'])


def test_transferred_account_rejects_unpublished_draft_edits(db):
    service, candidate_id = create_reviewed_candidate(db)
    # This test checks the ownership guard before the workflow-state guard.
    db.conn.execute("UPDATE cookies SET user_id=2 WHERE id='account-1'")
    db.conn.commit()
    with pytest.raises(FeedbackNotFoundError):
        service.create_faq_draft(1, candidate_id, answers={'*': '不可越权写入'})
