# 开发任务书：CAD 代画商品的 AI 谈单（收需求，不报价）

> 这是最初交给 GPT 的第一版实现任务书，只作历史参考。之后两轮审查修复改过其中多条规定（例如复述改由服务端生成、门禁规则、确认条件、测试基线）。当前行为以 `docs/cad-quote-intake.md` 和代码为准，不要按本文实现或验收。

本仓库是闲鱼监控台线上 `/app` 后端源码的基线（Python 3.11，FastAPI，SQLite，单 worker）。只在本目录内改代码，不联网，不部署，不提交 git（改动留在工作区，由 Claude 审核后提交）。

## 要做成什么

店主在闲鱼上架了 CAD 代画商品，买家主要是大学生。对这类商品，AI 只做两件事：

1. 把买家的制图需求问清楚，整理成“需求包”；
2. 买家确认需求后转给店主报价，AI 不再接话。

AI 不报价、不接单、不承诺交期。报价、成交、交付由店主人工完成。

## 硬约束

- 只对环境变量 `AI_REPLY_QUOTE_INTAKE_ITEMS`（逗号分隔的 item_id）里的商品生效，并且该账号 AI 开关打开（`ai_reply_engine.is_ai_enabled(cookie_id)`）。变量为空或未设置时，任何代码路径的行为与现在完全一致。
- 不改数据库结构、不加迁移。状态存进现有 `support_context.buyer_facts`（JSON）里的 `cad_intake` 键；待办复用现有 `support_tasks`。
- 不改 React 前端；后台页面只新增一个独立静态页 `static/quote-tasks.html`。
- 推送（飞书/Bark/邮件等）里不出现买家原文和需求包内容，沿用 `SupportService.notify` 的做法，只带店铺名、原因、待办号和链接。
- 最小改动：新逻辑放进新模块 `services/cad_quote_intake.py`，对现有文件只做接入所需的小改。代码注释用中文。
- 不修改现有测试的断言。

## 接入点

`XianyuAutoAsync.py` 的 `_process_chat_message_reply` 里有：

```python
support_result = None if pending_fact_answer else await support.route(
    self, ai_reply_engine, send_user_id, item_id, chat_id, send_message, order_id,
)
if support_result is not None:
    ...（发送、写会话记录、质量模式 generation 校验，最后 return）
```

商品命中开关时，改为调用谈单模块，返回同样形状的字典，交给下面这段现有发送逻辑原样处理：

- 有回复：`{'reply': '...', 'route': 'cad_intake', 'order_id': ''}`
- 不接话：`{'reply': '', 'route': 'cad_intake_silent', 'order_id': ''}`（现有逻辑遇到空回复会直接 return，不发送）

谈单分支不受 `pending_fact_answer` 影响，也不再走关键词、FAQ、议价剧本和订单闭环。质量模式（`durable_reply_entry` 会重入 `_process_chat_message_reply`）和普通模式都经过这里，确认两种模式下都只发一次、记录正确。

## 谈单状态（存在 `buyer_facts['cad_intake']`）

```json
{
  "state": "collecting | confirming | handed_off | declined",
  "package": {
    "materials": "", "scope": "", "deliverables": "", "format_version": "",
    "deadline": "", "annotation": "", "discipline": "", "flags": [], "buyer_summary": ""
  },
  "images": [],
  "fail_count": 0,
  "updated_at": 0
}
```

用 `SupportService.context(key)` 读、`SupportService.save_context(key, buyer_facts=..., expires_at=...)` 写，key 是 `(cookie_id, chat_id, buyer_id, item_id)`；写时保留 `buyer_facts` 里其他键，`expires_at` 设为 7 天后。

## 每条买家消息的处理顺序

1. **不接话的情况**（返回 `cad_intake_silent`）：
   - 这个会话（同 cookie_id + chat_id，且 buyer、item 相同）有未关闭的 support 待办；
   - 这个买家在这个商品上已有付款后的订单（`orders` 表里同 cookie_id、buyer_id、item_id，状态不是待付款或已关闭）。成交后的沟通由店主处理。
2. 上次状态是 `handed_off` 但待办已被店主关闭：重置为全新的 `collecting`（新需求），继续往下。
3. **图片**：本条消息带的图片链接，用 `ai_reply_engine._is_allowed_inbound_image_url` 过滤，去重后追加进 `images`，最多保留 12 张。
4. **确认**：上次状态是 `confirming`，且本条是纯肯定回复（例如“对 / 对的 / 是的 / 没问题 / 可以 / 好的 / 嗯 / ok / 没错 / 确认 / 就这样 / 行”，可带语气词和标点，不含“不、改、但、另外、还有、再、加”等），并且 `materials`、`scope`、`deliverables` 都不为空：
   - 不调用模型；建待办 `reason='quote_ready'`；回复固定话术“收到～我这边看下图，稍后给你准确报价”；状态改为 `handed_off`。
5. 其余情况**调用模型**（见下文），得到 `reply`、`stage`、`package`：
   - 合并 package：模型给的非空字段覆盖旧值，空字段保留旧值；`flags` 取并集。
   - `stage=confirming` 但三个必填字段有空的：按 `collecting` 处理。
   - `stage=human`（买家要人工、投诉、情绪激动）：建待办 `reason='buyer_requested'`，回复“好的，我这就来看，稍等哈”，状态 `handed_off`。
   - `stage=declined`：发送模型的婉拒回复，状态 `declined`（不是终态，买家改需求后可以继续收）。
   - 其他：发送模型回复，状态取 `collecting` 或 `confirming`。
6. **发送前检查**（见下文）不通过：带着违规项让模型重写一次；仍不通过就建待办 `reason='intake_guard'`，回复固定话术“收到，我看一下哈”，状态 `handed_off`。
7. **模型输出解析失败**：回复固定话术“收到～我看一下，稍等哈”，package 不动，`fail_count+1`；`fail_count` 达到 2 时建待办 `reason='intake_guard'`，状态 `handed_off`。解析成功时 `fail_count` 清零。
8. **模型调用异常**：`AITurnUnavailable`、`NotSent` 这类现有“未发送/预算”语义的异常原样抛出，保持现有恢复机制；其他异常按第 7 条的解析失败处理。

固定话术也要能通过发送前检查。

## 调用模型

- 复用账号已配置的服务商和模型，走现有调用路径与预算语义（参考 `get_ai_reply` → `generate_reply` 用到的 `_call_configured_model`、`_prepare_image_parts`、turn budget、`asyncio.to_thread` 的写法）。本条带图时按现有看图逻辑把图片交给模型。
- 上下文：本会话最近 20 条消息（`get_conversation_context` 或等价函数），当前 package 的 JSON，商品标题和详情，该商品已发布的知识档案文本（`_format_item_knowledge`）。
- `max_tokens` 约 700，`temperature` 0.3。
- 输出必须是 JSON；解析时容忍 ```json 代码块和前后多余文字（参考 `parse_item_knowledge_draft` 的 raw_decode 做法），缺 `reply` 或 `stage` 视为解析失败。

系统提示词（原样使用，可以在末尾拼接知识档案和当前需求包）：

```
你是闲鱼店铺的 CAD 代画客服，只负责把买家的制图需求问清楚，整理成需求包交给店主报价。你不报价、不接单、不承诺交期。

服务范围：二维 CAD 制图——照图描绘、改已有图、按平面图出吊顶/铺装/立面等配套图、机械零件图。不做：三维建模和效果图、天正专有对象、广联达、PCB、真实施工与结构计算、工程量。

需求包字段：
- materials 底图资料：买家给了什么（照片/截图/旧图纸文件/文字说明），清晰度如何
- scope 绘制范围：要画图中哪些部分
- deliverables 内容与张数：A 照图1:1描 / B 改已有图 / C 按平面图出配套图（写明哪些）/ D 零件图；共几张，每张含哪些视图
- format_version 交付格式与CAD版本：dwg/dxf/pdf、对方CAD年份、是否要天正；买家没提就写“DWG（2018）+PDF，非天正（推定）”
- deadline 截止时间：日期+几点；没说就写“待确认”
- annotation 标注、文字、图框、比例：没说就写“按原图，基础尺寸标注（推定）”
- discipline 专业方向：建筑室内/景观/机械/电气，看图判断
- flags 标记（数组）：成套图5张以上、需要方案设计、明显压价或像中介、急单（24小时内）
- buyer_summary 买家诉求摘要：用你自己的话，不抄买家原话里的敏感词

做法：
- 先要图：还没有图时，请买家发清晰的图纸照片或截图，最好在图上圈出要画的部分。
- 每次最多问2个缺项，尽量给选项，比如“A 照图描 B 改图 C 出吊顶/铺装图”。
- materials、scope、deliverables 都有了以后，用一条消息按编号复述需求（不超过150字），请买家回“对”确认，此时 stage 为 confirming。
- 买家问价格：说“看图后给你准确报价”，然后继续收需求。
- 买家问怎么交付：成交后先发带水印的预览图给你确认，确认后再交源文件。
- 命中以下情况礼貌说明做不了，stage 为 declined：正在考试或限时测验；没有尺寸的潦草手绘；必须用天正对象、广联达或PCB；要求录屏冒充手画；真实施工、安全计算或工程量。
- 买家要找人工、投诉或情绪激动：stage 为 human。

说话规矩：
- 口语、简短，一条回复不超过120字，不用 markdown。
- 绝不出现：任何具体金额；“作业、毕设、毕业设计、课设、代写、代做、代考、考试、论文”（买家说了也不复述）；微信、QQ、手机号、网盘等站外联系方式；“纯手画、施工级、包过、保证”；具体完成时长的承诺。

只输出 JSON，不要任何其他文字：
{"reply":"发给买家的话","stage":"collecting|confirming|declined|human","package":{"materials":"","scope":"","deliverables":"","format_version":"","deadline":"","annotation":"","discipline":"","flags":[],"buyer_summary":""}}
package 写全部字段：保留已知内容，只更新本轮新得到的信息。
```

## 发送前检查（纯函数，单独测试）

`check_reply(text, stage) -> list[str]`，返回违规项列表，空列表表示通过：

- 敏感词：作业、毕设、毕业设计、课设、课程设计、代写、代做、代考、考试、论文、纯手画、施工级、包过、保证通过、高分。
- 站外联系方式：微信、威信、薇信、vx、wx、QQ、扣扣、企鹅号、手机号、电话、网盘、百度云、云盘、加我（不区分大小写）；连续 5 位以上数字；`http://` 或 `https://` 链接。
- 金额：数字紧挨着 元/块/¥/￥/rmb，或“价格/报价/收费”后紧跟数字。
- 交期承诺：如“1小时出图”“两天内交”“半小时搞定”这类“数字或中文数字 + 小时/分钟/天 + 出图/交/完成/做完/搞定”。
- 长度：`collecting`/`declined` 超过 120 字，`confirming` 超过 180 字。

## 待办与推送

- `support_handoff.py` 的 `REASONS` 增加：`'quote_ready': '需求已收齐，待报价'`、`'intake_guard': 'AI谈单需人工接手'`。
- 建待办用 `SupportService.create`，`order=''`，`question` 写一行需求摘要（会被 `compact`），`evidence` 写 `{'kind': 'cad_quote_intake', 'package': ..., 'images': [...], 'brief': <给GPT的需求包文本>}`。`create` 抛 `PermissionError`（同一 chat 已有别人的待办）时不建待办，返回不接话，记日志。
- 建完照现有方式 `await support.notify(live, task_id)`，异常只记日志。
- `notify` 的推送正文：原因是 `quote_ready` 或 `intake_guard` 时，链接改为 `{base}/static/quote-tasks.html#{task_id}`；其他原因保持原样。正文里依旧不带买家原文和需求包。

## 给 GPT 的需求包文本（`render_brief`，纯函数）

```
【CAD 需求包】商品：<商品标题>｜标记：<flags 用顿号连接，没有写“无”>
1. 资料：<materials>｜范围：<scope>
2. 内容与张数：<deliverables>
3. 标注：<annotation>
4. 格式与版本：<format_version>
5. 截止：<deadline>
6. 专业：<discipline>｜买家诉求：<buyer_summary>
附图（<N> 张）：
<每行一个图片链接>
---
请结合附图：
① 给出国内 CAD 代画的行情参考价区间，供我定价；
② 写一段直接给 Codex 的执行提示词：调用已安装的 cad-skills，必要时用 CAD-MCP；规则二维图优先用 ezdxf 程序化生成；必须输出真正可编辑的 DWG/DXF，看不清的尺寸不准编造；交付前自检中文字体、白线、标注重叠和能否重新打开。
```

空字段显示“待确认”。

## 后台页面 `static/quote-tasks.html` 与接口

新接口（加在 `support_api.py`，与现有 support 路由同一前缀和鉴权）：

- `GET /support/quote-tasks`：当前登录用户名下所有账号里，`reason in ('quote_ready','intake_guard','buyer_requested')` 且 `evidence.kind == 'cad_quote_intake'` 的未关闭待办，按创建时间倒序，最多 50 条。每条返回：待办 id、reason、原因中文名、状态、创建时间、账号显示名（备注或昵称）、商品标题、解析后的 package、images、brief。只能看到自己账号的数据（多租户隔离，写测试）。
- 关闭待办复用现有 `POST /support/tasks/{task_id}`（`action` 为 close，`resolution` 写“已人工接手”）。

页面：

- 单文件，CSS/JS 内联，不引外部资源；中文；手机优先（店主从手机推送点进来），同时适配桌面；跟随系统深浅色。
- 从 `localStorage.auth_token` 取登录令牌，请求方式与前端 `services/request.ts` 一致（Bearer 头、相同的接口前缀，请先在仓库里确认现有 support 接口实际挂在哪个路径）；没有令牌或 401 时显示“请先登录监控台”和回首页链接。
- 地址栏 `#<待办id>` 时，自动滚到并高亮这条。
- 每条待办显示：原因、商品标题、账号、时间、需求包各字段、标记、买家图片缩略图（点开看原图）；按钮“复制给 GPT”（复制 brief，按下后按钮文字变“已复制”2 秒）；按钮“已接手，关闭待办”（二次确认后再关，关完从列表淡出）。
- 列表为空时显示“暂时没有待报价的需求”。
- 视觉：中性色为主、一个强调色；间距取 4 的倍数；不嵌套卡片、不堆说明文字；正文色 #181818 / #6A6A6A，深色模式对应调整；动效只用 opacity/transform，尊重 prefers-reduced-motion。

## 测试（先写测试再实现）

新建 `tests/test_cad_quote_intake.py`，至少覆盖：

1. 环境变量未设置或不含该商品：不进入谈单分支，现有 `support.route` 照常调用。
2. `check_reply`：每类违规各有命中用例；一句正常的追问能通过；三条固定话术都能通过。
3. 完整流程：收集 → 模型返回 confirming → 买家回“对” → 只建一个 `quote_ready` 待办、回复固定话术、调用 notify；之后买家再发消息 → 不接话。
4. 有未关闭待办时不接话；已付款订单时不接话；待付款订单不影响。
5. 店主关闭待办后买家再来消息：状态重置为 collecting，重新收需求。
6. 解析失败：固定话术、package 不变；连续两次 → `intake_guard` 待办。
7. 检查不通过：重写一次；两次都不通过 → `intake_guard` 待办 + 固定话术。
8. 图片累积：去重、最多 12 张、出现在 evidence 和 brief 里。
9. `stage=human` → `buyer_requested` 待办。
10. `quote_ready` 的推送正文不含买家原文和需求包内容，链接指向 quote-tasks 页面；其他原因的推送正文不变。
11. `/support/quote-tasks` 只返回本人账号的待办。
12. 质量模式与普通模式下，谈单回复都只发送一次。

模型调用在测试里用替身，不联网。

## 怎么跑测试

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_cad_quote_intake.py
.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_ai_product_scoping.py tests/test_ai_stage_playbook.py tests/test_cookie_manager_handoff.py tests/test_xianyu_image_vision.py tests/test_settings_and_reply_strategies.py tests/test_item_knowledge_status.py
```

第二组在本地基线上已有 5 个失败，与本任务无关，不要去修：

- test_ai_product_scoping.py::AIProductScopingTests::test_copy_route_always_uses_replacement_mode
- test_ai_stage_playbook.py::TrustedContextTests::test_ambiguous_clarifies_twice_then_escalates
- test_cookie_manager_handoff.py::CookieManagerHandoffTests::test_runtime_reconcile_restarts_changed_listener_and_starts_new_one
- test_cookie_manager_handoff.py::CookieManagerHandoffTests::test_runtime_reconcile_stops_listener_removed_from_database
- test_xianyu_image_vision.py::AIImageRequestTests::test_cdn_image_is_verified_and_embedded

完成标准：新测试全部通过；第二组除上述 5 个外没有新增失败；`python -m py_compile` 通过所有改动的 .py 文件。

## 交付

完成后在最后的回复里列出：改了哪些文件、每个文件改了什么、测试结果原文、你没把握或偏离任务书的地方。
