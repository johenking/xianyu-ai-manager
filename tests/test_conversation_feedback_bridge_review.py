"""Exercise feedback using replies produced by the actual dispatcher.

The isolated integration adapter supplies a temporary DBManager and stubs only
external provider/transport; it does not manufacture the persisted reply row.
"""

import os
import tempfile
from pathlib import Path
import unittest

os.environ["DB_PATH"] = ":memory:"

from db_manager import DBManager
from ops.replay_conversation_quality import (
    IntegrationController,
    _execute_integration_turn,
    _integration_runtime,
    _new_integration_live,
    _seed_integration_account,
    _seed_integration_scenarios,
)
from services.ai_reply_feedback import AIReplyFeedbackService


class RealDispatchFeedbackBridgeReview(unittest.IsolatedAsyncioTestCase):
    async def test_delivered_keyword_reply_keeps_buyer_question_for_feedback(self):
        scenario_id = "independent-keyword-feedback"
        turn = {
            "message": "查阅入口说明", "source": "keyword",
            "reply": "请打开商品说明中的查看入口。", "item_id": "review-bridge-item",
        }
        controller = IntegrationController(real_model=False)
        with tempfile.TemporaryDirectory(prefix="reply-feedback-bridge-") as directory:
            db = DBManager(str(Path(directory) / "isolated.db"))
            try:
                cookie_id = "review-bridge-account"
                _seed_integration_account(db, cookie_id)
                _seed_integration_scenarios(db, cookie_id, [{
                    "id": scenario_id, "turns": [turn],
                    "integration_setup": {"keywords": [{
                        "keyword": "查阅入口说明", "reply": "请打开商品说明中的查看入口。",
                        "item_id": "review-bridge-item",
                    }]},
                }])
                live = _new_integration_live(controller, cookie_id)
                with _integration_runtime(db, cookie_id, controller):
                    result = await _execute_integration_turn(
                        db, live, controller, "review-bridge", scenario_id, 1, turn,
                    )
                self.assertEqual(result["structure_errors"], [])
                self.assertEqual(result["route"], "keyword")
                row = db.conn.execute(
                    "SELECT id FROM ai_conversations WHERE cookie_id=? AND role='assistant' "
                    "AND source='keyword' AND delivery_state='succeeded' ORDER BY id DESC LIMIT 1",
                    (cookie_id,),
                ).fetchone()
                self.assertIsNotNone(row, "A real delivered keyword reply must have a feedback target")
                owner_id = db.conn.execute("SELECT user_id FROM cookies WHERE id=?", (cookie_id,)).fetchone()[0]
                service = AIReplyFeedbackService(db)
                feedback = service.submit_feedback(owner_id, row[0], "helpful")
                self.assertGreater(feedback["feedback"]["question_id"], 0)
                self.assertEqual(feedback["feedback"]["question_link_type"], "explicit")
                listed = service.list_recent_replies(owner_id, cookie_id=cookie_id)
                self.assertEqual(listed[0]["question_text"], turn["message"])
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
