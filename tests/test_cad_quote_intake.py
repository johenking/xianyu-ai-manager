import asyncio
import base64
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

import ai_reply_engine as engine_module
import db_manager as database_module
import XianyuAutoAsync as listener
from services.ai_conversation_state import AIConversationStateService
from services.ai_reply_recovery_runtime import runtime_for
from services.ai_turn_budget import AITurnUnavailable, current_ai_turn
from services.chat_send_scheduler import NotSent
from support_api import install as install_support_api
from support_handoff import SupportService
from utils.xianyu_message import ImageReference

KEY = ("cad-shop", "10001", "20001", "cad-item")
PACKAGE = {
    "materials": "清晰平面图", "scope": "客厅", "deliverables": "一张平面图",
    "format_version": "DWG（2018）+PDF", "deadline": "周五下午",
    "annotation": "基础尺寸", "discipline": "建筑室内", "flags": ["急单"],
    "buyer_summary": "按图绘制客厅",
}
CONFIRM = (
    "我复述下需求：\n1. 底图：清晰平面图\n2. 范围：客厅\n3. 内容：一张平面图\n"
    "4. 格式：DWG（2018）+PDF\n5. 截止：周五下午\n没问题回个“对”，我交给店主看图报价～"
)
QUOTE = "收到～我这边看下图，稍后给你准确报价"
FAILURE = "收到～我看一下，稍等哈"
GUARD = "收到，我看一下哈"
HUMAN = "好的，我这就来看，稍等哈"


def model_reply(reply="能发张清晰平面图吗？", stage="collecting", package=None):
    return json.dumps({"reply": reply, "stage": stage, "package": package or {}}, ensure_ascii=False)


@pytest.fixture
def shop(monkeypatch, tmp_path):
    db = database_module.DBManager(str(tmp_path / "cad.db"))
    monkeypatch.setattr(database_module, "db_manager", db)
    monkeypatch.setattr(engine_module, "db_manager", db)
    monkeypatch.setattr(listener, "db_manager", db)
    with db.conn:
        db.conn.execute("INSERT INTO users(id,username,email,password_hash) VALUES(2,'other','other@example.test','unused')")
        db.conn.executemany(
            "INSERT INTO cookies(id,value,user_id,remark,xianyu_nick) VALUES(?,'fixture',?,?,?)",
            [(KEY[0], 1, "代画店", "昵称"), ("own-other", 1, "", "另一账号"), ("other", 2, "别家", "")],
        )
        db.conn.executemany(
            "INSERT INTO item_info(cookie_id,item_id,item_title,item_detail) VALUES(?,?,?,?)",
            [(KEY[0], KEY[3], "二维代画", "提供平面图"), ("other", KEY[3], "别家商品", "")],
        )
    db.save_ai_reply_settings(KEY[0], {"ai_enabled": True, "model_name": "cad-test-model"})
    engine = engine_module.ai_reply_engine
    model = Mock(return_value=model_reply())
    monkeypatch.setattr(engine, "_call_configured_model", model)
    notify = AsyncMock()
    monkeypatch.setenv("AI_REPLY_QUOTE_INTAKE_ITEMS", f" unrelated , {KEY[3]}, ")
    monkeypatch.delenv("AI_REPLY_CONVERSATION_QUALITY_MODE", raising=False)
    transport = AsyncMock(return_value={"code": 200, "headers": {"mid": "outbound"}})
    live = object.__new__(listener.XianyuLive)
    live.cookie_id, live.user_id, live.myid = KEY[0], 1, "seller"
    live.ws = SimpleNamespace(closed=False)
    live.last_ai_result = ""
    live._request_lwp_response = transport
    live._chat_stability_policy = lambda: None
    live.get_keyword_reply = AsyncMock(side_effect=AssertionError("CAD 消息不应进入关键词链路"))
    monkeypatch.setitem(listener.AUTO_REPLY, "enabled", True)
    try:
        yield SimpleNamespace(
            db=db, support=SupportService(db), engine=engine, model=model,
            notify=notify, live=live, transport=transport,
        )
    finally:
        db.conn.close()


def state(shop):
    return shop.support.context(KEY).get("buyer_facts", {}).get("cad_intake", {})


def route(shop, message, images=(), key=KEY):
    from services.cad_quote_intake import route as intake
    shop.support.notify = shop.notify
    result = asyncio.run(intake(shop.support, shop.live, shop.engine, key[2], key[3], key[1], message, images))
    # 旧单元用例绕过发送层，模拟已成功送达的复述；未送达用例直接调用 intake。
    if result["reply"] and result["reply"] == state(shop).get("recap"):
        shop.engine.save_conversation(key[1], key[0], key[2], key[3], "assistant", result["reply"],
                                      delivery_state="succeeded")
    return result


def pending(shop):
    return shop.support.query("SELECT * FROM support_tasks WHERE state<>'closed' ORDER BY created_at")


def receive(shop, message, event=None, *, cad_inbound=True, images=(), event_id=""):
    return asyncio.run(shop.live._process_chat_message_reply(
        {}, shop.live.ws, "买家", KEY[2], message, KEY[3], KEY[1], "现在", image_refs=images, quality_event=event,
        cad_inbound=cad_inbound, cad_event_id=event_id,
    ))


@pytest.mark.parametrize("setting,ai_enabled", [(None, True), ("", True), ("not-cad-item", True), (KEY[3], False)])
def test_off_scope_uses_existing_support_route(shop, monkeypatch, setting, ai_enabled):
    if setting is None:
        monkeypatch.delenv("AI_REPLY_QUOTE_INTAKE_ITEMS")
    else:
        monkeypatch.setenv("AI_REPLY_QUOTE_INTAKE_ITEMS", setting)
    shop.db.save_ai_reply_settings(KEY[0], {"ai_enabled": ai_enabled})
    existing = AsyncMock(return_value={"reply": "现有客服回复", "route": "existing", "order_id": ""})
    monkeypatch.setattr(SupportService, "route", existing)
    receive(shop, "问个问题", cad_inbound=False)
    existing.assert_awaited_once()
    shop.transport.assert_awaited_once()
    assert not state(shop)
    shop.model.assert_not_called()


@pytest.mark.parametrize(("text", "stage", "violation"), [
    ("这个毕业设计我来画", "collecting", "敏感词"),
    ("发到ｖＸ", "collecting", "站外联系方式"),
    ("记一下 01234", "collecting", "站外联系方式"),
    ("访问 HTTPS://example.test", "collecting", "站外联系方式"),
    ("收你 20 元", "collecting", "金额"),
    ("￥ 20", "collecting", "金额"),
    ("报价：20", "collecting", "金额"),
    ("1小时出图", "collecting", "交期承诺"),
    ("两天内交", "collecting", "交期承诺"),
    ("半小时搞定", "collecting", "交期承诺"),
    ("图" * 121, "collecting", "长度"),
    ("图" * 121, "declined", "长度"),
    ("图" * 221, "confirming", "长度"),
])
def test_reply_guard(text, stage, violation):
    from services.cad_quote_intake import check_reply
    assert violation in check_reply(text, stage)


@pytest.mark.parametrize("text,stage", [
    ("可以先发张图，并圈出要画的部分吗？", "collecting"),
    ("看图后给你准确报价", "collecting"),
    ("图" * 220, "confirming"), (QUOTE, "confirming"),
    (HUMAN, "human"), (GUARD, "collecting"), (FAILURE, "collecting"),
])
def test_guard_allows_questions_and_fixed_replies(text, stage):
    from services.cad_quote_intake import check_reply
    assert check_reply(text, stage) == []


def test_collect_confirm_handoff_then_stay_silent(shop):
    shop.support.save_context(KEY, buyer_facts={"other_fact": {"keep": True}})
    shop.model.side_effect = [model_reply(package={"materials": "模糊旧图", "flags": ["成套图"]}),
                              "说明：```json\n" + model_reply(CONFIRM, "confirming", PACKAGE) + "\n``` 完"]
    assert route(shop, "我有底图")["route"] == "cad_intake"
    assert state(shop)["state"] == "collecting"
    assert route(shop, "画客厅")["reply"] == CONFIRM
    assert state(shop)["state"] == "confirming"
    assert route(shop, "对的呀！") == {"reply": QUOTE, "route": "cad_intake", "order_id": ""}
    task, = pending(shop)
    assert task["reason"] == "quote_ready"
    assert task["order_id"] == "" and task["question"] == "按图绘制客厅"
    assert json.loads(task["evidence"])["package"]["flags"] == ["成套图", "急单"]
    shop.notify.assert_awaited_once_with(shop.live, task["id"])
    assert state(shop)["state"] == "handed_off"
    assert shop.support.context(KEY)["buyer_facts"]["other_fact"] == {"keep": True}
    assert 604790 < shop.support.context(KEY)["expires_at"] - time.time() <= 604800
    assert route(shop, "什么时候好") == {"reply": "", "route": "cad_intake_silent", "order_id": ""}
    assert shop.model.call_count == 2 and pending(shop) == [task]


@pytest.mark.parametrize("message", ["对，但要改厨房", "可以，另外再加一张", "对吗？", "对？", "对啊 不对"])
def test_confirmation_with_qualification_keeps_collecting(shop, message):
    shop.model.side_effect = [model_reply(CONFIRM, "confirming", PACKAGE),
                              model_reply(package={"scope": "厨房", "deliverables": ""})]
    route(shop, "画客厅")
    assert route(shop, message)["reply"] == "能发张清晰平面图吗？"
    assert pending(shop) == []
    assert state(shop)["package"]["scope"] == "厨房"
    assert state(shop)["package"]["deliverables"] == "一张平面图"


@pytest.mark.parametrize("order_status,should_reply", [
    ("pending_ship", False), ("completed", False), ("processing", True), ("cancelled", True),
])
def test_paid_order_silences_only_matching_buyer_item(shop, order_status, should_reply):
    with shop.db.conn:
        shop.db.conn.executemany(
            "INSERT INTO orders(order_id,cookie_id,buyer_id,item_id,order_status) VALUES(?,?,?,?,?)",
            [("matching", KEY[0], KEY[2], KEY[3], order_status),
             ("different-buyer", KEY[0], "another", KEY[3], "pending_ship"),
             ("different-item", KEY[0], KEY[2], "another", "pending_ship"),
             ("different-shop", "other", KEY[2], KEY[3], "pending_ship")],
        )
    assert bool(route(shop, "有图")["reply"]) == should_reply
    assert shop.model.call_count == int(should_reply)


def test_existing_support_task_takes_over(shop):
    shop.support.create(*KEY, "", "buyer_requested", "需要人工", {})
    assert route(shop, "还要绘图")["route"] == "cad_intake_silent"
    shop.model.assert_not_called()


def test_scope_conflict_does_not_modify_someone_elses_task(shop):
    task_id = shop.support.create(KEY[0], KEY[1], "another", KEY[3], "", "buyer_requested", "别人的问题", {})
    before = shop.support.task(task_id, 1)
    shop.model.return_value = model_reply("", "human", PACKAGE)
    assert route(shop, "找人工")["route"] == "cad_intake_silent"
    assert shop.support.task(task_id, 1) == before
    assert not state(shop)
    shop.notify.assert_not_awaited()


def test_close_restarts_intake_without_old_package_images_or_history(shop, monkeypatch):
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", Mock(return_value=[]))
    shop.model.return_value = model_reply(CONFIRM, "confirming", PACKAGE)
    receive(shop, "上次订单的参考资料", images=[ImageReference("https://img.alicdn.com/old.png")])
    assert route(shop, "对")["reply"] == QUOTE
    task, = pending(shop)
    shop.support.update_task(task["id"], 1, "closed", "已人工接手")
    assert not shop.support.query("SELECT 1 FROM ai_faq_entries WHERE source='human_handoff'")
    shop.model.return_value = model_reply(package={"scope": "卧室"})
    assert route(shop, "新需求")["route"] == "cad_intake"
    assert state(shop)["state"] == "collecting"
    assert state(shop)["package"]["scope"] == "卧室" and state(shop)["package"]["materials"] == ""
    assert state(shop)["images"] == []
    assert "上次订单的参考资料" not in str(shop.model.call_args.args[2])
    assert not pending(shop)


def test_parse_failure_keeps_package_and_escalates_on_second_failure(shop):
    shop.model.side_effect = [model_reply(package=PACKAGE), '{"reply":"缺状态"}', ValueError("provider error")]
    route(shop, "有底图")
    assert route(shop, "补充")["reply"] == FAILURE
    assert state(shop)["fail_count"] == 1
    assert state(shop)["package"] == PACKAGE
    assert not pending(shop)
    assert route(shop, "再补充")["reply"] == FAILURE
    task, = pending(shop)
    assert task["reason"] == "intake_guard"
    assert json.loads(task["evidence"])["package"] == PACKAGE
    assert state(shop)["state"] == "handed_off"


def test_success_resets_failure_count_and_incomplete_confirm_cannot_handoff(shop):
    shop.model.side_effect = ["不是 JSON", model_reply(CONFIRM, "confirming", {"scope": "客厅"}), model_reply()]
    route(shop, "第一条")
    route(shop, "第二条")
    assert state(shop)["fail_count"] == 0 and state(shop)["state"] == "collecting"
    route(shop, "对")
    assert not pending(shop)
    assert shop.model.call_count == 3


@pytest.mark.parametrize("rewritten,answer", [("请发张图", "请发张图"), ("收费20元", GUARD)])
def test_guard_requests_one_rewrite_sharing_turn_budget(shop, rewritten, answer):
    calls = []
    def generate(cookie, settings, messages, max_tokens, temperature):
        calls.append((messages, current_ai_turn()))
        assert (cookie, settings["model_name"], max_tokens, temperature) == (KEY[0], "cad-test-model", 700, 0.3)
        return model_reply("这张图30元" if len(calls) == 1 else rewritten, package=PACKAGE)
    shop.model.side_effect = generate
    assert route(shop, "这图怎么画")["reply"] == answer
    assert len(calls) == 2 and calls[0][1] is not None and calls[0][1] is calls[1][1]
    assert "金额" in str(calls[1][0])
    assert [task["reason"] for task in pending(shop)] == (["intake_guard"] if answer == GUARD else [])


@pytest.mark.parametrize("error", [AITurnUnavailable("queue_full"), NotSent("queue_timeout")])
def test_unavailable_model_leaves_state_untouched(shop, error):
    shop.model.side_effect = error
    with pytest.raises(type(error)) as caught:
        route(shop, "画图")
    assert caught.value is error
    assert not state(shop) and not pending(shop)


def test_budget_rejection_enters_existing_unsent_recovery(shop):
    shop.model.side_effect = AITurnUnavailable("queue_full")
    with pytest.raises(NotSent, match="ai_generation_queue_full"):
        receive(shop, "画图")
    shop.transport.assert_not_awaited()


def test_images_accumulate_and_use_existing_vision_path(shop, monkeypatch):
    refs = [ImageReference(f"https://img.alicdn.com/{n}.png") for n in range(14)]
    invalid = ImageReference("https://example.test/non-cdn.png")
    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64,fixture"}}
    prepare = Mock(return_value=[part])
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", prepare)
    route(shop, "给你图", [invalid, refs[0], refs[0], *refs[1:6]])
    assert [ref["url"] for ref in prepare.call_args.args[1]] == [ref.url for ref in refs[:6]]
    assert part in shop.model.call_args.args[2][-1]["content"]
    shop.model.return_value = model_reply(CONFIRM, "confirming", PACKAGE)
    route(shop, "还有这些", [refs[5], *refs[6:]])
    route(shop, "对")
    task, = pending(shop)
    evidence = json.loads(task["evidence"])
    assert evidence["images"] == [ref.url for ref in refs[:12]]
    assert evidence["brief"].split("附图（12 张）：\n")[1].split("\n---")[0].splitlines() == evidence["images"]
    assert "【CAD 需求包】商品：二维代画｜标记：急单" in evidence["brief"]


def test_model_uses_latest_twenty_buyer_scoped_messages_and_only_published_knowledge(shop):
    for n in range(22):
        shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], KEY[3], "buyer", f"历史条目{n:02d}",
                                      source="buyer", delivery_state="received")
    shop.engine.save_conversation(KEY[1], KEY[0], "another", KEY[3], "buyer", "不要串到另一买家",
                                  source="buyer", delivery_state="received")
    with shop.db.conn:
        shop.db.conn.execute(
            "INSERT INTO ai_item_knowledge_profiles(cookie_id,item_id,published_json,draft_json) VALUES(?,?,?,?)",
            (KEY[0], KEY[3], json.dumps({"overview": {"text": "已发布说明"}}),
             json.dumps({"overview": {"text": "未发布草稿"}})),
        )
    route(shop, "本轮消息")
    messages = json.dumps(shop.model.call_args.args[2], ensure_ascii=False)
    for expected in ("二维代画", "提供平面图", "已发布说明", "历史条目02", "历史条目21", "本轮消息"):
        assert expected in messages
    for excluded in ("未发布草稿", "历史条目00", "历史条目01", "不要串到另一买家"):
        assert excluded not in messages


def test_human_request_and_decline_are_distinct(shop):
    shop.model.side_effect = [model_reply("这类图暂时做不了哈。", "declined"),
                              model_reply(), model_reply("", "human", PACKAGE)]
    assert route(shop, "三维模型")["reply"] == "这类图暂时做不了哈。"
    assert state(shop)["state"] == "declined"
    assert route(shop, "那画平面图")["reply"] == "能发张清晰平面图吗？"
    assert state(shop)["state"] == "collecting"
    assert route(shop, "找人工")["reply"] == HUMAN
    task, = pending(shop)
    assert task["reason"] == "buyer_requested"
    shop.notify.assert_awaited_once_with(shop.live, task["id"])


@pytest.mark.parametrize("reason,expected", [
    ("quote_ready", "需求已收齐，待报价"), ("intake_guard", "AI谈单需人工接手"),
    ("buyer_requested", "买家要求人工"),
])
def test_push_is_private_and_legacy_body_is_unchanged(shop, monkeypatch, reason, expected):
    monkeypatch.setenv("SUPPORT_DASHBOARD_URL", "https://dashboard.example.test/")
    channel = shop.db.create_notification_channel("test", "feishu", "{}", 1)
    now = time.time()
    with shop.db.conn:
        shop.db.conn.execute("INSERT INTO message_notifications(cookie_id,channel_id,ai_handoff_enabled) VALUES(?,?,1)", (KEY[0], channel))
        shop.db.conn.execute(
            "INSERT INTO support_receipts(id,channel_id,state,created_at,updated_at,confirmed_at) VALUES('test',?,'accepted',?,?,?)",
            (channel, now, now, now),
        )
    transport = AsyncMock(return_value=True)
    shop.live._send_feishu_notification = transport
    task_id = shop.support.create(*KEY, "", reason, "买家原句", {"package": {"scope": "内部需求内容"}})
    asyncio.run(shop.support.notify(shop.live, task_id))
    _, body = transport.call_args.args
    if reason == "buyer_requested":
        assert body == (f"店铺：代画店\n需要人工处理：{expected}\n订单尾号：待确认\n待办：{task_id}"
                        f"\n请在账号管理的通知与待办中处理。\nhttps://dashboard.example.test/#support={task_id}")
    else:
        assert body == (f"店铺：代画店\n需要人工处理：{expected}\n待办：{task_id}"
                        f"\nhttps://dashboard.example.test/static/quote-tasks.html#{task_id}")


def test_quote_tasks_api_scopes_filters_paginates_and_closes(shop):
    app = FastAPI()
    def auth(authorization: str = Header(default="")):
        users = {"Bearer token-a": 1, "Bearer token-b": 2}
        if authorization not in users:
            raise HTTPException(401)
        return {"user_id": users[authorization]}
    install_support_api(app, auth, lambda: shop.db)
    client = TestClient(app)
    a, b = {"Authorization": "Bearer token-a"}, {"Authorization": "Bearer token-b"}
    evidence = {"kind": "cad_quote_intake", "package": PACKAGE,
                "images": ["https://img.alicdn.com/a.png"], "brief": "真实需求包"}
    with shop.db.conn:
        shop.db.conn.executemany(
            "INSERT INTO support_tasks(id,cookie_id,chat_id,buyer_id,item_id,reason,question,evidence,state,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,'pending',?,?)",
            [(f"mine-{i}", KEY[0], f"chat-{i}", KEY[2], KEY[3], "quote_ready", "", json.dumps(evidence), i, i)
             for i in range(51)],
        )
    own_other = shop.support.create("own-other", "chat-other", KEY[2], KEY[3], "", "buyer_requested", "", evidence)
    external = shop.support.create("other", KEY[1], KEY[2], KEY[3], "", "quote_ready", "", evidence)
    shop.support.create(*KEY, "", "buyer_requested", "", {"package": PACKAGE})
    malformed = shop.support.create(KEY[0], "bad", KEY[2], KEY[3], "", "quote_ready", "", evidence)
    with shop.db.conn:
        shop.db.conn.execute("UPDATE support_tasks SET evidence='not JSON' WHERE id=?", (malformed,))
    assert client.get("/support/quote-tasks").status_code == 401
    rows = client.get("/support/quote-tasks", headers=a).json()
    assert len(rows) == 50
    assert [row["id"] for row in rows] == [own_other] + [f"mine-{i}" for i in range(50, 1, -1)]
    assert rows[0]["account_name"] == "另一账号"
    assert rows[1] == {
        "id": "mine-50", "reason": "quote_ready", "reason_label": "需求已收齐，待报价", "state": "pending",
        "created_at": 50, "account_name": "代画店", "item_title": "二维代画",
        "package": PACKAGE, "images": evidence["images"], "brief": evidence["brief"],
    }
    assert client.get("/support/quote-tasks", headers=b).json()[0]["id"] == external
    close = {"action": "close", "resolution": "已人工接手"}
    assert client.post(f"/support/tasks/{external}", headers=a, json=close).status_code == 404
    assert client.post(f"/support/tasks/{own_other}", headers=a, json=close).json()["state"] == "closed"
    assert client.get("/support/quote-tasks", headers=a).json()[0]["id"] == "mine-50"


@pytest.mark.parametrize("quality", [False, True], ids=["normal", "durable"])
def test_listener_sends_once_and_records_delivery_in_each_mode(shop, monkeypatch, quality):
    monkeypatch.setattr(SupportService, "notify", shop.notify)
    existing = AsyncMock(side_effect=AssertionError("CAD 消息不应进入订单闭环"))
    monkeypatch.setattr(SupportService, "route", existing)
    shop.model.return_value = model_reply(CONFIRM, "confirming", PACKAGE)
    if quality:
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    def inbound(event_id, content):
        return AIConversationStateService(shop.db).record_inbound(
            cookie_id=KEY[0], chat_id=KEY[1], buyer_id=KEY[2], item_id=KEY[3], event_id=event_id,
            content=content, metadata={"message_kind": "customer_chat", "cad_item_id_from_binding": True},
        ) if quality else None
    event = inbound("event-1", "帮我看下图")
    receive(shop, "帮我看下图", event, event_id="event-1")
    assert state(shop)["state"] == "confirming"
    confirm = inbound("event-2", "对")
    if quality:
        # 模拟旧链路同代次还留着待答事实，CAD 的确认仍优先。
        with shop.db.conn:
            shop.db.conn.execute(
                "UPDATE ai_conversation_sessions SET pending_question_fact_kind='quota',pending_question_generation=?",
                (confirm.generation,),
            )
    receive(shop, "对", confirm, event_id="event-2")
    if quality:
        receive(shop, "对", confirm)  # 真正的持久入口重放同一事件。
        assert runtime_for(shop.db).store.get_event(KEY[0], "event-2")["state"] == "succeeded"
    receive(shop, "然后呢", inbound("event-3", "然后呢"))
    assert shop.transport.await_count == 2
    sent = [json.loads(base64.b64decode(call.kwargs["body"][0]["content"]["custom"]["data"]))["text"]["text"]
            for call in shop.transport.await_args_list]
    assert sent == [CONFIRM, QUOTE]
    assert [task["reason"] for task in pending(shop)] == ["quote_ready"]
    shop.notify.assert_awaited_once()
    shop.model.assert_called_once()
    records = shop.support.query(
        "SELECT role,content,delivery_state,reply_to_id FROM ai_conversations WHERE cookie_id=? ORDER BY id", (KEY[0],),
    )
    assert [row["content"] for row in records if row["role"] in ("buyer", "user")][:2] == ["帮我看下图", "对"]
    assert [(row["content"], row["delivery_state"], row["reply_to_id"]) for row in records if row["role"] == "assistant"] == [
        (CONFIRM, "succeeded", "event-1"),
        (QUOTE, "succeeded", "event-2"),
    ]


def test_newer_quality_message_prevents_stale_model_from_opening_task(shop, monkeypatch):
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    session = AIConversationStateService(shop.db)
    def record(eid, content):
        return session.record_inbound(cookie_id=KEY[0], chat_id=KEY[1], buyer_id=KEY[2], item_id=KEY[3],
                                      event_id=eid, content=content,
                                      metadata={"message_kind": "customer_chat", "cad_item_id_from_binding": True})
    first = record("older", "找人工")
    def model(*args, **kwargs):
        record("newer", "先不用了")
        return model_reply("", "human", PACKAGE)
    shop.model.side_effect = model
    monkeypatch.setattr(SupportService, "notify", shop.notify)
    receive(shop, "找人工", first)
    assert not pending(shop) and not state(shop)
    shop.notify.assert_not_awaited()
    shop.transport.assert_not_awaited()
    shop.model.assert_called_once()


@pytest.mark.parametrize("text,violation", [
    ("报价约 30", "金额"),
    ("明天下午交图", "交期承诺"),
    ("1个小时后就可以出图", "交期承诺"),
])
def test_guard_catches_colloquial_offer_and_deadline(text, violation):
    from services.cad_quote_intake import check_reply
    assert violation in check_reply(text, "collecting")


def test_multiple_affirmatives_with_punctuation_confirm(shop):
    shop.model.return_value = model_reply(CONFIRM, "confirming", PACKAGE)
    route(shop, "画客厅")
    assert route(shop, "嗯，没问题！")["reply"] == QUOTE
    shop.model.assert_called_once()


def test_unexpected_vision_transport_failure_counts_as_parse_failure(shop, monkeypatch):
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", Mock(side_effect=TimeoutError("image read timed out")))
    assert route(shop, "看图", [ImageReference("https://img.alicdn.com/test.png")])["reply"] == FAILURE
    assert state(shop)["fail_count"] == 1
    shop.model.assert_not_called()


@pytest.mark.parametrize("text,violation", [
    ("这张我收五十，标注另算", "金额"),
    ("优惠三十", "金额"),
    ("打八五折", "金额"),
    ("二毛", "金额"),
    *[(f"去{word}发我原图", "站外联系方式") for word in (
        "小红书", "抖音", "淘宝", "拼多多", "支付宝", "转账", "邮箱", "邮件", "绿泡泡", "v信", "私下交易",
    )],
    ("今晚八点前发你 DWG", "交期承诺"),
    ("后天之前我就直接交给你", "交期承诺"),
    ("8点给你", "交期承诺"),
    ("2小时后画好", "交期承诺"),
    ("这单我接了", "接单承诺"),
    ("我接了", "接单承诺"),
    ("接下了", "接单承诺"),
    ("包在我身上", "接单承诺"),
])
def test_guard_blocks_review_examples(text, violation):
    from services.cad_quote_intake import check_reply
    assert violation in check_reply(text, "collecting")


@pytest.mark.parametrize("text,violations", [
    ("这单我来接，费用一百五，周五发图", {"接单承诺", "金额", "交期承诺"}),
    *[(f"{word}大约是 三百", {"金额"}) for word in (
        "费用", "价格", "价钱", "收费", "报价", "要价", "收你", "算你", "只要", "一共", "总共",
    )],
    ("要价：￥１５０", {"金额"}),
    *[(text, {"金额"}) for text in ("一共一百五", "总共150", "只要120.5", "算你两百")],
    *[(word, {"接单承诺"}) for word in (
        "我来接", "我接", "能接", "可以接", "这单我来", "给你做了", "帮你画了",
    )],
    *[(text, {"交期承诺"}) for text in (
        "周天给你", "星期四下午出图", "下周一早上交", "月底前我会画好",
        "25号晚上做好", "二十日完成", "周日一定搞定",
    )],
])
def test_guard_detects_each_colloquial_commitment(text, violations):
    from services.cad_quote_intake import check_reply
    assert set(check_reply(text, "collecting")) == violations


@pytest.mark.parametrize("text,stage", [
    ("5. 截止：后天晚上8点前", "confirming"),
    ("共2张：吊顶图1张、地面铺装图1张", "confirming"),
    ("可以画的，发图我看下", "collecting"),
    ("原图可以在这里发，截止时间是哪天？", "collecting"),
    ("今晚方便的话，先发图我看下。", "collecting"),
    ("价格得看图才能报准", "collecting"),
    ("看图后给你准确报价", "collecting"),
    ("费用按图的复杂程度核算", "collecting"),
    ("月底是你希望的截止时间吗？", "collecting"),
    ("一共两张图对吧？", "collecting"),
    ("只要一张立面图就行吗？", "collecting"),
    ("总共12张图，我先看下", "collecting"),
    ("我接着问下，层高多少？", "collecting"),
    (CONFIRM, "confirming"),
])
def test_guard_allows_descriptions_without_commitments(text, stage):
    from services.cad_quote_intake import check_reply
    assert check_reply(text, stage) == []


@pytest.fixture
def inbox(shop, monkeypatch):
    """真实消息入口、防抖及会话记录；只替换外部模型和传输。"""
    live = shop.live
    monkeypatch.setattr("cookie_manager.manager", None)
    monkeypatch.setattr(SupportService, "notify", shop.notify)
    live.order_status_handler = None
    live._safe_str = str
    live.processed_message_ids = {}
    live.processed_message_ids_lock = asyncio.Lock()
    live.processed_message_ids_max_size = 100
    live.message_expire_time = 3600
    live.message_debounce_tasks = {}
    live.message_debounce_lock = asyncio.Lock()
    live.message_debounce_delay = 0.05
    tasks = []
    sequence = 0

    def track(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    live._create_tracked_task = track

    async def push(text, *, binding=KEY[3], guessed=None, images=(), event_id=None):
        nonlocal sequence
        sequence += 1
        content = ({"contentType": 2, "image": {"pics": [{"url": url} for url in images]}} if images
                   else {"contentType": 1, "text": {"text": text}})
        detail = {"senderNick": "买家", "senderUserId": KEY[2], "reminderContent": text}
        if binding:
            detail["reminderUrl"] = f"fleamarket://message_chat?itemId={binding}"
        detail["bizTag"] = json.dumps({"messageId": event_id or f"cad-event-{sequence}"})
        message = {"1": {"2": f"{KEY[1]}@goofish", "5": int(time.time() * 1000) + sequence, "10": detail,
                         "6": {"3": {"5": json.dumps(content, ensure_ascii=False)}}}}
        if guessed:
            message["3"] = {"extension": {"itemId": guessed}}
        frame = {"body": {"syncPushPackage": {"data": [
            {"data": base64.b64encode(json.dumps(message, ensure_ascii=False).encode()).decode()},
        ]}}}
        await live.handle_message(frame, live.ws, acknowledge=False)

    async def drain():
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                raise result

    return SimpleNamespace(push=push, drain=drain)


def transported_texts(shop):
    return [json.loads(base64.b64decode(call.kwargs["body"][0]["content"]["custom"]["data"]))["text"]["text"]
            for call in shop.transport.await_args_list]


@pytest.mark.parametrize("quality", [False, True], ids=["normal", "durable"])
def test_guessed_item_uses_existing_flow(shop, inbox, monkeypatch, quality):
    if quality:
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    previous = AsyncMock(return_value={"reply": "原客服答复", "route": "legacy", "order_id": ""})
    monkeypatch.setattr(SupportService, "route", previous)
    async def run():
        await inbox.push("帮我看看", binding=None, guessed=KEY[3])
        await inbox.drain()
    asyncio.run(run())
    assert transported_texts(shop) == ["原客服答复"]
    shop.model.assert_not_called()
    assert not state(shop)


def test_platform_binding_to_item_owned_by_another_account_stays_in_existing_flow(shop, inbox, monkeypatch):
    shop.live.cookie_id = "own-other"
    shop.db.save_ai_reply_settings("own-other", {"ai_enabled": True})
    previous = AsyncMock(return_value={"reply": "原客服答复", "route": "legacy", "order_id": ""})
    monkeypatch.setattr(SupportService, "route", previous)
    async def run():
        await inbox.push("帮我看看")
        await inbox.drain()
    asyncio.run(run())
    assert transported_texts(shop) == ["原客服答复"]
    shop.model.assert_not_called()


@pytest.mark.parametrize("listed", [True, False], ids=["cad", "default"])
def test_default_reply_is_only_skipped_for_cad_binding(shop, inbox, listed):
    import hashlib
    shop.live._UNIFIED_EVENT_REPLY_ACCOUNT_HASHES = {hashlib.sha256(KEY[0].encode()).hexdigest()}
    shop.db.save_default_reply(KEY[0], True, "账号默认答复")
    async def run():
        await inbox.push("帮我看看", binding=KEY[3] if listed else "not-listed")
        await inbox.drain()
    asyncio.run(run())
    assert transported_texts(shop) == (["能发张清晰平面图吗？"] if listed else ["账号默认答复"])
    assert shop.model.call_count == int(listed)


@pytest.mark.parametrize("message", [
    "[提醒不要直接转账]", "[我已拍下，待付款]", "[买家已付款]",
    "［对方已确认收货］", "[系统已关闭订单]",
])
def test_inbound_bracket_event_is_silent(shop, inbox, message):
    async def run():
        await inbox.push(message)
        await inbox.drain()
    asyncio.run(run())
    assert not state(shop)
    shop.model.assert_not_called()
    shop.transport.assert_not_awaited()


@pytest.mark.parametrize("message", [
    "[只画客厅立面图两张]", "[按照片原比例描图]", "[其他平台系统提示]", "请参考[买家已付款]",
])
def test_inbound_bracket_buyer_text_reaches_cad(shop, inbox, message):
    async def run():
        await inbox.push(message)
        await inbox.drain()
    asyncio.run(run())
    assert transported_texts(shop) == ["能发张清晰平面图吗？"]
    assert json.loads(shop.model.call_args.args[2][-1]["content"])["买家本条消息"] == message


@pytest.mark.parametrize("mode", ["normal", "scheduled", "durable"])
def test_changed_scope_and_yes_in_same_batch_need_new_recap(shop, inbox, monkeypatch, mode):
    if mode == "durable":
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    if mode == "scheduled":
        from services.chat_send_scheduler import SendPolicy
        shop.live._chat_stability_policy = lambda: SendPolicy()
    shop.model.side_effect = [
        model_reply(CONFIRM, "confirming", PACKAGE),
        model_reply("改画厨房，麻烦重新确认。", "confirming", {"scope": "厨房"}),
    ]

    async def run():
        await inbox.push("画客厅")
        await inbox.drain()
        assert transported_texts(shop) == [CONFIRM]
        await inbox.push("刚才说错了，改画厨房")
        await inbox.push("对")
        await inbox.drain()
        assert pending(shop) == []
        revised = CONFIRM.replace("2. 范围：客厅", "2. 范围：厨房")
        assert transported_texts(shop) == [CONFIRM, revised]
        assert json.loads(shop.model.call_args.args[2][-1]["content"])["买家本条消息"] == "刚才说错了，改画厨房\n对"
        await inbox.push("对")
        await inbox.drain()
        assert transported_texts(shop) == [CONFIRM, revised, QUOTE]
        task, = pending(shop)
        assert json.loads(task["evidence"])["package"]["scope"] == "厨房"

    asyncio.run(run())


def test_normal_batch_keeps_latest_ten_prior_texts_in_order_and_truncated(shop, inbox):
    async def run():
        for n in range(12):
            await inbox.push(f"{n:02d}" + "图" * 210)
        await inbox.push("本轮最后一条")
        await inbox.drain()

    asyncio.run(run())
    prompt = json.loads(shop.model.call_args.args[2][-1]["content"])
    assert prompt["买家本条消息"].splitlines() == [
        *(f"{n:02d}" + "图" * 198 for n in range(2, 12)), "本轮最后一条",
    ]


def test_durable_batch_uses_delivered_server_recap_and_only_scoped_buyer_text(shop, inbox, monkeypatch):
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    shop.model.side_effect = [model_reply(CONFIRM, "confirming", PACKAGE), model_reply("我再核对一下范围")]
    change = "范围改成厨房"

    async def run():
        await inbox.push("画客厅")
        await inbox.drain()
        await inbox.push(change)
        shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], KEY[3], "assistant", CONFIRM,
                                      delivery_state="succeeded", reply_to_id="unmarked-reply")
        shop.engine.save_conversation(KEY[1], KEY[0], "different-buyer", KEY[3], "user", "其他买家",
                                      source="buyer", delivery_state="received")
        shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], "different-item", "user", "其他商品",
                                      source="buyer", delivery_state="received")
        await inbox.push("对")
        await inbox.drain()

    asyncio.run(run())
    assert not pending(shop)
    assert transported_texts(shop) == [CONFIRM, "我再核对一下范围"]
    assert json.loads(shop.model.call_args.args[2][-1]["content"])["买家本条消息"] == f"{change}\n对"


@pytest.mark.parametrize("quality", [False, True], ids=["normal", "durable"])
def test_new_image_with_yes_requires_model_review(shop, inbox, monkeypatch, quality):
    if quality:
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", Mock(return_value=[]))
    shop.model.side_effect = [model_reply(CONFIRM, "confirming", PACKAGE), model_reply("我再核对一下新图")]
    new_image = "https://img.alicdn.com/new.png"

    async def run():
        await inbox.push("画客厅")
        await inbox.drain()
        await inbox.push("[图片]", images=(new_image,))
        await inbox.push("对")
        await inbox.drain()

    asyncio.run(run())
    assert not pending(shop)
    assert transported_texts(shop) == [CONFIRM, "我再核对一下新图"]
    assert state(shop)["images"] == [new_image]


@pytest.mark.parametrize("quality", [False, True], ids=["normal", "durable"])
def test_first_image_survives_model_queue_full_and_later_confirmation(shop, inbox, monkeypatch, quality):
    if quality:
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", Mock(return_value=[]))
    image = "https://img.alicdn.com/first.png"
    shop.model.side_effect = [AITurnUnavailable("queue_full"), model_reply(CONFIRM, "confirming", PACKAGE)]

    async def run():
        await inbox.push("[图片]", images=(image,))
        await inbox.drain()
        assert transported_texts(shop) == []
        assert state(shop)["images"] == [image]
        assert state(shop)["state"] == "collecting"
        assert state(shop)["package"]["materials"] == ""
        assert state(shop)["fail_count"] == 0
        await asyncio.sleep(shop.live.message_debounce_delay * 2)
        await inbox.push("按底图画客厅")
        await inbox.drain()
        await inbox.push("对")
        await inbox.drain()

    asyncio.run(run())
    assert transported_texts(shop) == [CONFIRM, QUOTE]
    task, = pending(shop)
    assert json.loads(task["evidence"])["images"] == [image]


@pytest.mark.parametrize("muted", [False, True])
def test_unsent_new_image_preserves_stage_and_package_and_blocks_stale_confirmation(shop, monkeypatch, muted):
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", Mock(return_value=[]))
    shop.model.return_value = model_reply(CONFIRM, "confirming", PACKAGE)
    route(shop, "画客厅")
    before = state(shop)
    image = "https://img.alicdn.com/new.png"
    error = NotSent("queue_timeout")

    def reject(*args, **kwargs):
        if muted:
            with shop.db.lock, shop.db.conn:
                shop.db.conn.execute(
                    "INSERT INTO orders(order_id,cookie_id,buyer_id,item_id,order_status) VALUES('paid',?,?,?,'pending_ship')",
                    (KEY[0], KEY[2], KEY[3]),
                )
        raise error

    shop.model.side_effect = reject
    with pytest.raises(NotSent) as caught:
        route(shop, "[图片]", [ImageReference(image)])
    assert caught.value is error
    if muted:
        assert state(shop) == before
    else:
        after = state(shop)
        assert after["images"] == [image]
        for field in ("state", "package", "fail_count", "since", "recap"):
            assert after[field] == before[field]
        shop.model.side_effect = None
        shop.model.return_value = model_reply("我再核对一下新图")
        assert route(shop, "对")["reply"] == "我再核对一下新图"
    assert not pending(shop)


def test_confirming_model_question_is_replaced_by_server_recap(shop, inbox):
    question = "能先补一张尺寸图吗？"
    shop.model.return_value = model_reply(question, "confirming", PACKAGE)

    async def run():
        await inbox.push("画客厅")
        await inbox.drain()
        assert transported_texts(shop) == [CONFIRM]
        assert state(shop)["recap"] == CONFIRM
        assert not shop.support.query("SELECT 1 FROM ai_conversations WHERE role='assistant' AND content=?", (question,))
        await inbox.push("可以")
        await inbox.drain()

    asyncio.run(run())
    assert transported_texts(shop) == [CONFIRM, QUOTE]
    assert [task["reason"] for task in pending(shop)] == ["quote_ready"]
    shop.model.assert_called_once()


def test_server_recap_collapses_whitespace_truncates_and_keeps_pending_deadline(shop):
    package = {**PACKAGE, "materials": "清晰\n  平面图", "deliverables": "平面图" * 10, "deadline": "待确认"}
    shop.model.return_value = model_reply("我复述一下", "confirming", package)
    expected = (
        "我复述下需求：\n1. 底图：清晰 平面图\n2. 范围：客厅\n"
        "3. 内容：平面图平面图平面图平面图平面图平面图平面图平面图平面图平…\n"
        "4. 格式：DWG（2018）+PDF\n5. 截止：待确认\n没问题回个“对”，我交给店主看图报价～"
    )
    assert route(shop, "画客厅")["reply"] == state(shop)["recap"] == expected


def test_server_recap_deadline_line_is_buyer_requirement_not_commitment(shop):
    shop.model.return_value = model_reply("我复述一下", "confirming", {**PACKAGE, "deadline": "周五前交图"})
    reply = route(shop, "画客厅")["reply"]
    assert reply == state(shop)["recap"] and "5. 截止：周五前交图" in reply
    assert shop.model.call_count == 1
    assert not pending(shop)


def test_server_recap_fields_go_through_guard(shop):
    shop.model.return_value = model_reply("我复述一下", "confirming", {**PACKAGE, "deadline": "周五，费用一百五"})
    assert route(shop, "画客厅")["reply"] == GUARD
    assert shop.model.call_count == 2
    assert not state(shop)["recap"]
    assert [task["reason"] for task in pending(shop)] == ["intake_guard"]


def test_identical_old_delivered_recap_does_not_confirm_new_unsent_version(shop):
    from services.cad_quote_intake import route as intake
    shop.support.notify = shop.notify
    shop.model.side_effect = [
        model_reply(CONFIRM, "confirming", PACKAGE),
        model_reply(CONFIRM, "confirming", {"annotation": "新增细节标注"}),
        model_reply("请再确认下最新需求"),
    ]

    async def run():
        async def turn(message, event_id):
            return await intake(shop.support, shop.live, shop.engine, KEY[2], KEY[3], KEY[1], message, event_id=event_id)
        assert (await turn("画客厅", "first"))["reply"] == CONFIRM
        shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], KEY[3], "assistant", CONFIRM,
                                      delivery_state="succeeded", reply_to_id="first")
        assert (await turn("新增细节标注", "second"))["reply"] == CONFIRM
        assert (await turn("可以", "third"))["reply"] == "请再确认下最新需求"

    asyncio.run(run())
    assert not pending(shop)


@pytest.mark.parametrize("mode", ["ordinary", "scheduled", "durable"])
def test_image_burst_keeps_both_attachments_but_model_only_sees_latest(shop, inbox, monkeypatch, mode):
    from services.chat_send_scheduler import SendPolicy
    if mode == "durable":
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
        monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    if mode == "scheduled":
        shop.live._chat_stability_policy = lambda: SendPolicy()
    prepare = Mock(return_value=[])
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", prepare)
    shop.model.return_value = model_reply(CONFIRM, "confirming", PACKAGE)
    first, second = "https://img.alicdn.com/first.png", "https://img.alicdn.com/second.png"

    async def run():
        await inbox.push("[图片]", images=(first,))
        if mode == "durable":
            # 模拟持久入站跨过按墙上时间推算的防抖窗，但仍是同一需求。
            with shop.db.conn:
                shop.db.conn.execute("UPDATE reply_recovery_jobs SET created_at=created_at-10")
        await inbox.push("[图片]", images=(second,))
        await inbox.drain()
        await inbox.push("对")
        await inbox.drain()

    asyncio.run(run())
    assert transported_texts(shop) == [CONFIRM, QUOTE]
    task, = pending(shop)
    evidence = json.loads(task["evidence"])
    assert evidence["images"] == [first, second]
    assert f"附图（2 张）：\n{first}\n{second}\n" in evidence["brief"]
    assert prepare.call_count == 1
    assert [ref["url"] for ref in prepare.call_args.args[1]] == [second]


@pytest.mark.parametrize("scheduled", [False, True], ids=["direct", "scheduler"])
@pytest.mark.parametrize("blocked", ["pause", "ai_off", "paid", "pending_task"])
def test_cad_rechecks_gates_before_actual_send(shop, inbox, monkeypatch, scheduled, blocked):
    from services.chat_send_scheduler import SendPolicy
    paused = False
    monkeypatch.setattr(listener.pause_manager, "is_chat_paused", lambda *_: paused)

    def block():
        nonlocal paused
        if blocked == "pause":
            paused = True
        elif blocked == "ai_off":
            shop.db.save_ai_reply_settings(KEY[0], {"ai_enabled": False})
        elif blocked == "paid":
            with shop.db.conn:
                shop.db.conn.execute(
                    "INSERT INTO orders(order_id,cookie_id,buyer_id,item_id,order_status) VALUES('paid',?,?,?,'pending_ship')",
                    (KEY[0], KEY[2], KEY[3]),
                )
        else:
            shop.support.create(*KEY, "", "buyer_requested", "店主接手", {})

    if scheduled:
        shop.live._chat_stability_policy = lambda: SendPolicy()
        schedule = shop.live._run_chat_stability_send

        async def after_enqueue(**kwargs):
            # 在调度器完成常规验证后、真正调用发送闭包前模拟变化。
            send = kwargs["send_callable"]
            async def at_send():
                block()
                return await send()
            return await schedule(**{**kwargs, "send_callable": at_send})

        shop.live._run_chat_stability_send = after_enqueue
    else:
        # 生成和 assistant 草稿均已完成；尚未碰到传输层。
        save = shop.engine._save_conversation_record
        def after_draft(*args, **kwargs):
            draft = save(*args, **kwargs)
            if args[4] == "assistant":
                block()
            return draft
        monkeypatch.setattr(shop.engine, "_save_conversation_record", after_draft)

    async def run():
        await inbox.push("帮我看看")
        await inbox.drain()
    asyncio.run(run())
    shop.model.assert_called_once()
    shop.transport.assert_not_awaited()
    assert not shop.support.query("SELECT 1 FROM ai_conversations WHERE role='assistant' AND delivery_state='succeeded'")


@pytest.mark.parametrize("last_state,last_text,confirmed", [
    ("failed", CONFIRM, False), ("ambiguous", CONFIRM, False),
    ("succeeded", "这是另一条回复", False), ("succeeded", CONFIRM, True),
])
def test_accepts_confirmation_only_after_latest_matching_recap_was_delivered(shop, last_state, last_text, confirmed):
    from services.cad_quote_intake import route as intake
    shop.model.side_effect = [model_reply(CONFIRM, "confirming", PACKAGE), model_reply("我再核对下范围")]
    shop.support.notify = shop.notify
    async def run():
        reply = await intake(shop.support, shop.live, shop.engine, KEY[2], KEY[3], KEY[1], "画客厅")
        assert reply["reply"] == CONFIRM
        recap = state(shop).get("recap")
        shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], KEY[3], "assistant", CONFIRM, delivery_state="succeeded")
        shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], KEY[3], "assistant", last_text, delivery_state=last_state)
        result = await intake(shop.support, shop.live, shop.engine, KEY[2], KEY[3], KEY[1], "对")
        assert result["reply"] == (QUOTE if confirmed else "我再核对下范围")
        assert recap == CONFIRM
    asyncio.run(run())
    assert len(pending(shop)) == int(confirmed)


@pytest.mark.parametrize("delivery", ["failed", "ambiguous", "succeeded"])
@pytest.mark.parametrize("path", ["quote_ready", "buyer_requested", "intake_guard"])
def test_same_event_handoff_replays_only_when_known_unsent(shop, delivery, path):
    from services.cad_quote_intake import route as intake
    shop.support.notify = shop.notify

    async def run():
        async def turn(text, event_id=""):
            return await intake(shop.support, shop.live, shop.engine, KEY[2], KEY[3], KEY[1], text, event_id=event_id)
        if path == "quote_ready":
            shop.model.return_value = model_reply(CONFIRM, "confirming", PACKAGE)
            await turn("画客厅")
            shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], KEY[3], "assistant", CONFIRM,
                                          delivery_state="succeeded")
            message, expected = "对", QUOTE
        elif path == "buyer_requested":
            shop.model.return_value = model_reply("", "human", PACKAGE)
            message, expected = "找人工", HUMAN
        else:
            shop.model.return_value = "不是 JSON"
            await turn("有没空")
            message, expected = "还在吗", FAILURE
        first = await turn(message, "one-event")
        assert first["reply"] == expected
        shop.engine.save_conversation(KEY[1], KEY[0], KEY[2], KEY[3], "assistant", expected,
                                      delivery_state=delivery, reply_to_id="one-event")
        replay = await turn(message, "one-event")
        assert replay["reply"] == (expected if delivery == "failed" else "")
    asyncio.run(run())
    task, = pending(shop)
    assert task["reason"] == path
    assert json.loads(task["evidence"])["event_id"] == "one-event"
    shop.notify.assert_awaited_once()


def test_durable_new_request_keeps_new_burst_but_not_previous_request_images(shop, inbox, monkeypatch):
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    monkeypatch.setattr(shop.engine, "_prepare_image_parts", Mock(return_value=[]))
    old, first, second = (f"https://img.alicdn.com/{name}.png" for name in ("old", "new-1", "new-2"))
    shop.model.return_value = model_reply("", "human", PACKAGE)

    async def run():
        await inbox.push("[图片]", images=(old,))
        await inbox.drain()
        task, = pending(shop)
        assert json.loads(task["evidence"])["images"] == [old]
        previous_since = state(shop)["since"]
        closed = shop.support.update_task(task["id"], 1, "closed", "已人工接手")
        await inbox.push("[图片]", images=(first,))
        await inbox.push("[图片]", images=(second,))
        await inbox.drain()
        new, = pending(shop)
        assert new["id"] != task["id"]
        assert previous_since < closed["updated_at"] <= state(shop)["since"]
        assert json.loads(new["evidence"])["images"] == [first, second]

    asyncio.run(run())


def test_durable_known_unsent_handoff_recovers_without_second_task(shop, inbox, monkeypatch):
    from services.chat_send_scheduler import SendPolicy
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_MODE", "on")
    monkeypatch.setenv("AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS", KEY[0])
    shop.live._chat_stability_policy = lambda: SendPolicy()
    shop.model.return_value = model_reply("", "human", PACKAGE)
    schedule = shop.live._run_chat_stability_send
    shop.live._run_chat_stability_send = AsyncMock(side_effect=NotSent("connection_changed"))
    runtime = runtime_for(shop.db)

    async def run():
        await inbox.push("找人工", event_id="retry-me")
        await inbox.drain()
        job = runtime.store.get_event(KEY[0], "retry-me")
        assert job["state"] == "waiting"
        task, = pending(shop)
        shop.transport.assert_not_awaited()
        with shop.db.conn:
            shop.db.conn.execute("UPDATE reply_recovery_jobs SET next_attempt_at=0 WHERE id=?", (job["id"],))
        shop.live._run_chat_stability_send = schedule
        await runtime.execute(shop.live, runtime.store.get_job(job["id"]))
        assert runtime.store.get_job(job["id"])["state"] == "succeeded"
        assert pending(shop) == [task]

    asyncio.run(run())
    assert transported_texts(shop) == [HUMAN]
    shop.notify.assert_awaited_once()
    shop.model.assert_called_once()


def test_normal_send_records_uncertainty_before_transport_starts(shop, inbox):
    shop.model.return_value = model_reply("", "human", PACKAGE)

    state_at_transport = []

    async def at_transport(*args, **kwargs):
        state_at_transport.extend(shop.support.query(
            "SELECT delivery_state FROM ai_conversations WHERE role='assistant' AND reply_to_id='normal-unknown'"
        ))
        return {"headers": {"mid": "outbound"}}  # 无明确回执，保持结果不明。

    # 监听器会捕获传输层异常；在外面断言进入发送闭包时的记录。
    checked = AsyncMock(side_effect=at_transport)
    shop.live._request_lwp_response = checked

    async def run():
        await inbox.push("找人工", event_id="normal-unknown")
        await inbox.drain()

    asyncio.run(run())
    checked.assert_awaited_once()
    assert state_at_transport == [{"delivery_state": "ambiguous"}]
    assert shop.support.query(
        "SELECT delivery_state FROM ai_conversations WHERE role='assistant' AND reply_to_id='normal-unknown'"
    ) == [{"delivery_state": "ambiguous"}]
