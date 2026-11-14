"""FAQ 跨账号搬运与批量（任务书 9 任务 1）。

覆盖：源越权 403；任一目标越权整单 403 且库无变化；复制幂等（UNIQUE 冲突跳过不覆盖）且复制品 draft/hit_count=0/source=copied/evidence 带上；
publish=True 遇空答案 400 一条不写；publish=True 全有答案 → 目标直接 published 并进入 get_published；import-from 方向与其校验；
批量发布跳过空答案计数；批量补通用答案后可发布；批量 reject/draft；非法 action 与缺 value 400。
"""

import unittest

from tests.test_faq_entries_api import CANDIDATES, _FaqApiBase


class _FaqTransferBase(_FaqApiBase):
    """在两用户两账号的基础上，给用户 A 再加一个账号 fish-a2 作为同主跨账号目标。"""

    def setUp(self):
        super().setUp()
        import cookie_manager

        cookie_manager.manager.cookies["fish-a2"] = "unb=111002"
        with self.db.lock:
            self.db.conn.execute(
                "INSERT INTO cookies (id, value, user_id, xianyu_unb) VALUES (?, ?, ?, ?)",
                ("fish-a2", "unb=111002; cookie2=session-a2", self.user_a["id"], "111002"),
            )
            self.db.conn.execute("INSERT INTO cookie_status (cookie_id, enabled) VALUES (?, 1)", ("fish-a2",))
            self.db.conn.commit()
        self.assertEqual(self.import_for_a().status_code, 200)
        entries = {entry["question"]: entry for entry in self.db.list_ai_faq_entries("fish-a")}
        self.usage_id = entries["这个怎么用"]["id"]
        self.needs_answer_id = entries["还有额度吗"]["id"]

    def copy(self, user, source, payload):
        return self.client.post(f"/ai-faq/{source}/copy", headers=self.headers_for(user), json=payload)

    def import_from(self, user, target, payload):
        return self.client.post(f"/ai-faq/{target}/import-from", headers=self.headers_for(user), json=payload)

    def batch(self, user, cookie_id, payload):
        return self.client.post(f"/ai-faq/{cookie_id}/batch", headers=self.headers_for(user), json=payload)

    def count(self, cookie_id, status=""):
        return len(self.db.list_ai_faq_entries(cookie_id, status))


class FaqTransferAccessTests(_FaqTransferBase):
    def test_source_account_of_other_user_is_forbidden(self):
        response = self.copy(self.user_b, "fish-a", {"entry_ids": [self.usage_id], "target_cookie_ids": ["fish-b"]})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.count("fish-b"), 0)

    def test_one_forbidden_target_rejects_the_whole_request_and_writes_nothing(self):
        response = self.copy(self.user_a, "fish-a", {
            "entry_ids": [self.usage_id], "target_cookie_ids": ["fish-a2", "fish-b"],
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.count("fish-a2"), 0, "越权目标混在里面时合法目标也不能写")
        self.assertEqual(self.count("fish-b"), 0)

    def test_import_from_requires_access_to_source_and_refuses_self(self):
        forbidden = self.import_from(self.user_a, "fish-a2", {"source_cookie_id": "fish-b", "entry_ids": [1]})
        self.assertEqual(forbidden.status_code, 403)
        same = self.import_from(self.user_a, "fish-a", {"source_cookie_id": "fish-a", "entry_ids": [self.usage_id]})
        self.assertEqual(same.status_code, 400)
        self.assertEqual(self.count("fish-a2"), 0)
        other_target = self.import_from(self.user_b, "fish-a2", {"source_cookie_id": "fish-a", "entry_ids": [self.usage_id]})
        self.assertEqual(other_target.status_code, 403)

    def test_unauthenticated_requests_are_rejected(self):
        self.assertEqual(self.client.post("/ai-faq/fish-a/copy", json={"entry_ids": [1], "target_cookie_ids": ["fish-a2"]}).status_code, 401)
        self.assertEqual(self.client.post("/ai-faq/fish-a/batch", json={"entry_ids": [1], "action": "publish"}).status_code, 401)


class FaqCopyTests(_FaqTransferBase):
    def test_copy_is_idempotent_and_keeps_targets_as_fresh_drafts(self):
        first = self.copy(self.user_a, "fish-a", {
            "entry_ids": [self.usage_id, self.needs_answer_id], "target_cookie_ids": ["fish-a2"],
        })
        self.assertEqual(first.status_code, 200, first.text)
        body = first.json()
        self.assertEqual((body["copied"], body["skipped"], body["published"], body["source_missing"]), (2, 0, 0, 0))
        self.assertEqual(body["targets"], {"fish-a2": {"copied": 2, "skipped": 0}})
        self.assertIn("已复制为草稿 2 条", body["message"])

        copies = {entry["question"]: entry for entry in self.db.list_ai_faq_entries("fish-a2")}
        usage_copy = copies["这个怎么用"]
        source = [e for e in self.db.list_ai_faq_entries("fish-a") if e["id"] == self.usage_id][0]
        self.assertEqual(usage_copy["status"], "draft")
        self.assertEqual(usage_copy["hit_count"], 0)
        self.assertEqual(usage_copy["source"], "copied")
        self.assertEqual(usage_copy["answers"], source["answers"])
        self.assertEqual(usage_copy["phrasings"], source["phrasings"])
        self.assertEqual(usage_copy["evidence"], source["evidence"])
        self.assertIsNone(usage_copy["published_at"])
        self.assertEqual(self.count("fish-a"), 2, "源账号条目不动")

        # 目标先改了自己那份答案，再复制一次：UNIQUE 冲突跳过、不覆盖
        self.assertTrue(self.db.update_ai_faq_entry("fish-a2", usage_copy["id"], answers={"*": "目标账号自己审过的答案"}))
        second = self.copy(self.user_a, "fish-a", {
            "entry_ids": [self.usage_id, self.needs_answer_id], "target_cookie_ids": ["fish-a2"],
        })
        self.assertEqual(second.status_code, 200)
        self.assertEqual((second.json()["copied"], second.json()["skipped"]), (0, 2))
        self.assertIn("目标已有同题条目 2 条未覆盖", second.json()["message"])
        kept = [e for e in self.db.list_ai_faq_entries("fish-a2") if e["id"] == usage_copy["id"]][0]
        self.assertEqual(kept["answers"], {"*": "目标账号自己审过的答案"})
        self.assertEqual(self.count("fish-a2"), 2)

    def test_copy_with_publish_refuses_entirely_when_any_answer_is_empty(self):
        response = self.copy(self.user_a, "fish-a", {
            "entry_ids": [self.usage_id, self.needs_answer_id], "target_cookie_ids": ["fish-a2"], "publish": True,
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("答案为空", response.json()["detail"])
        self.assertEqual(self.count("fish-a2"), 0, "整单失败关闭：有答案的那条也不能写")

    def test_copy_with_publish_publishes_targets_immediately(self):
        response = self.copy(self.user_a, "fish-a", {
            "entry_ids": [self.usage_id], "target_cookie_ids": ["fish-a2"], "publish": True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["copied"], response.json()["published"]), (1, 1))
        self.assertIn("已复制并发布 1 条", response.json()["message"])
        published = self.db.get_published_ai_faq_entries("fish-a2")
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0]["question"], "这个怎么用")
        self.assertIsNotNone(published[0]["published_at"])
        self.assertEqual(published[0]["hit_count"], 0)
        self.assertEqual(self.db.get_published_ai_faq_entries("fish-a"), [], "源账号不受影响")

    def test_copy_validates_inputs_and_reports_missing_sources(self):
        self.assertEqual(self.copy(self.user_a, "fish-a", {"entry_ids": [], "target_cookie_ids": ["fish-a2"]}).status_code, 400)
        self.assertEqual(self.copy(self.user_a, "fish-a", {"entry_ids": [self.usage_id], "target_cookie_ids": ["fish-a"]}).status_code, 400)
        response = self.copy(self.user_a, "fish-a", {"entry_ids": [self.usage_id, 999999], "target_cookie_ids": ["fish-a2", "fish-a2"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["copied"], response.json()["source_missing"]), (1, 1))
        self.assertEqual(self.count("fish-a2"), 1, "重复目标只算一次")

    def test_import_from_copies_in_the_other_direction(self):
        response = self.import_from(self.user_a, "fish-a2", {
            "source_cookie_id": "fish-a", "entry_ids": [self.usage_id, self.needs_answer_id],
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["copied"], response.json()["skipped"]), (2, 0))
        self.assertIn("已导入为草稿 2 条", response.json()["message"])
        self.assertEqual(self.count("fish-a2", "draft"), 2)
        self.assertEqual(self.count("fish-a"), 2)
        published = self.import_from(self.user_a, "fish-a2", {
            "source_cookie_id": "fish-a", "entry_ids": [self.needs_answer_id], "publish": True,
        })
        self.assertEqual(published.status_code, 400, "空答案导入并发布同样整单拒绝")


class FaqBatchTests(_FaqTransferBase):
    def test_batch_publish_skips_empty_answers_and_reports_counts(self):
        response = self.batch(self.user_a, "fish-a", {
            "entry_ids": [self.usage_id, self.needs_answer_id, 999999], "action": "publish",
        })
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["updated"], body["skipped_empty_answers"], body["not_found"]), (1, 1, 1))
        self.assertEqual(body["message"], "已发布 1 条，答案为空跳过 1 条，1 条不存在")
        published = self.db.get_published_ai_faq_entries("fish-a")
        self.assertEqual([entry["id"] for entry in published], [self.usage_id])
        self.assertIsNotNone(published[0]["published_at"])
        needs = [e for e in self.db.list_ai_faq_entries("fish-a") if e["id"] == self.needs_answer_id][0]
        self.assertEqual(needs["status"], "draft")

    def test_batch_set_answer_star_makes_entries_publishable(self):
        response = self.batch(self.user_a, "fish-a", {
            "entry_ids": [self.needs_answer_id], "action": "set_answer_star", "value": "  目前还有额度，可以直接拍  ",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["updated"], 1)
        needs = [e for e in self.db.list_ai_faq_entries("fish-a") if e["id"] == self.needs_answer_id][0]
        self.assertEqual(needs["answers"], {"*": "目前还有额度，可以直接拍"})
        self.assertEqual(needs["status"], "draft", "补答案不改状态")
        publish = self.batch(self.user_a, "fish-a", {"entry_ids": [self.needs_answer_id], "action": "publish"})
        self.assertEqual((publish.json()["updated"], publish.json()["skipped_empty_answers"]), (1, 0))
        # 通用答案只加/改 '*'，其它阶段答案保留
        usage = self.batch(self.user_a, "fish-a", {"entry_ids": [self.usage_id], "action": "set_answer_star", "value": "新通用"})
        self.assertEqual(usage.status_code, 200)
        usage_entry = [e for e in self.db.list_ai_faq_entries("fish-a") if e["id"] == self.usage_id][0]
        self.assertEqual(usage_entry["answers"]["*"], "新通用")
        self.assertEqual(usage_entry["answers"]["presale"], CANDIDATES["entries"][0]["answers"]["presale"])

    def test_batch_set_intent_normalizes_value(self):
        response = self.batch(self.user_a, "fish-a", {
            "entry_ids": [self.usage_id, self.needs_answer_id], "action": "set_intent", "value": " Shipping ",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["updated"], 2)
        self.assertEqual({e["intent"] for e in self.db.list_ai_faq_entries("fish-a")}, {"shipping"})

    def test_batch_reject_then_draft_round_trip(self):
        self.assertEqual(self.batch(self.user_a, "fish-a", {"entry_ids": [self.usage_id], "action": "publish"}).json()["updated"], 1)
        self.assertEqual(len(self.db.get_published_ai_faq_entries("fish-a")), 1)
        rejected = self.batch(self.user_a, "fish-a", {"entry_ids": [self.usage_id, self.needs_answer_id], "action": "reject"})
        self.assertEqual(rejected.json()["updated"], 2)
        self.assertEqual(self.db.get_published_ai_faq_entries("fish-a"), [])
        self.assertEqual(self.count("fish-a", "rejected"), 2)
        back = self.batch(self.user_a, "fish-a", {"entry_ids": [self.usage_id, self.needs_answer_id], "action": "draft"})
        self.assertEqual(back.json()["updated"], 2)
        self.assertEqual(self.count("fish-a", "draft"), 2)
        self.assertEqual(self.db.get_published_ai_faq_entries("fish-a"), [])

    def test_batch_rejects_invalid_action_missing_value_and_other_users_account(self):
        self.assertEqual(self.batch(self.user_a, "fish-a", {"entry_ids": [self.usage_id], "action": "delete"}).status_code, 400)
        self.assertEqual(self.batch(self.user_a, "fish-a", {"entry_ids": [self.usage_id], "action": "set_answer_star", "value": "  "}).status_code, 400)
        self.assertEqual(self.batch(self.user_a, "fish-a", {"entry_ids": [self.usage_id], "action": "set_intent"}).status_code, 400)
        self.assertEqual(self.batch(self.user_a, "fish-a", {"entry_ids": [], "action": "publish"}).status_code, 400)
        self.assertEqual(self.batch(self.user_b, "fish-a", {"entry_ids": [self.usage_id], "action": "publish"}).status_code, 403)
        self.assertEqual(self.db.get_published_ai_faq_entries("fish-a"), [])


if __name__ == "__main__":
    unittest.main()
