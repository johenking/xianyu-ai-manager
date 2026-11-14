# AI 会话质量隔离回放说明

本文档说明 2026-09-14 会话质量回放夹具、执行入口和历史结果边界。下方生产、shadow 和测试计数均按各节日期解释，不代表当前运行状态。现行额度提问、回复恢复候选及正式回放门禁见[额度提问与回复恢复](ai-reply-repair.md)。隔离回放不能替代真实模型、真实图片或真实平台订单的质量验收。

## 历史收尾核验（2026-09-14 13:06 UTC）

已部署镜像和9份任务源码与发布清单匹配，当前唯一目标仍为shadow。单账号on已获授权，用户已接手执行会话交付脚本；本轮仅检查脚本语法和运行现状，未新增模型调用、买家消息、功能测试或语义评分。旧测试及真实模型报告保持原样，不将脚本交付视为on验收。详见[部署与交付收尾](../outputs/ai-conversation-quality-20260914/neat-closeout-20260914/closeout.md)。

## 部署时状态（2026-09-14 12:26 UTC）

用户要求先上线后，最终候选已部署为`ai-quality-20260914T121845Z`，生产迁移1403，新质量链单账号shadow；完整语义质量与真实生效仍未验收。最终镜像启动、旧镜像读写升级库、生产副本迁移与公网资源核验见[部署记录](../outputs/ai-conversation-quality-20260914/release-review/ai-quality-20260914T121845Z/verification-record.md)。此前被拦截未运行的`tests/test_live_provider_evidence.py`本轮已实际运行，结果`2 passed in 0.71s`；仅验证错误证据保留，不是新增真实模型质量分。

## 历史真实模型证据续审（2026-09-14，测试当时待运行）

`ops/replay_quality_live_provider.py` 原来在真实模型路径逐轮覆盖 `assert_failures=[]`，现已改为保留原始差异，并在JSON/Markdown汇总与展示；`fixture_assertions_scored_as_quality=false`，语义质量仍单独待审。旧报告不重写，旧空差异不能当作断言全部通过。新增 `tests/test_live_provider_evidence.py` 两条真实临时DB/正式入口回归；启动命令被工具安全检查拦截，尚无运行结果，不能计入通过数。

本次完整阅读已有40段81轮实际输出，逐项审查见 [真实模型证据续审记录](../outputs/ai-conversation-quality-20260914/live-evidence-continuation-review.md)。该记录区分固定回复、真实模型、静默、资料/评分口径偏差与实际缺陷，并指出上层汇总哈希与逐轮JSON不一致；不能将旧报告直接绑定最后冻结候选。不是新增模型评测或最终上线验收。本次没有运行容器、调用provider或发布生产。

## 续接验证结论（2026-09-14 10:31 UTC）

本地合成40段/81轮已在严格判定下通过：`structure_passed=true`、`runtime_passed=true`、`assertions_passed=true`，断言差异0。报告为 `outputs/ai-conversation-quality-20260914/integration-strict-40-continued.json`。模型仍是边界桩，`quality_score=not_evaluated`。164项后端重点回归及51个子场景通过，记录为 `continuation-final-targeted.xml`；不是全仓测试或真实模型语义合格率。

先前报告中“94条断言差异但整体PASS”的判定已经撤回。现在任一断言、结构或运行异常都会使整体FAIL与CLI非零退出；结构执行通过单独保留，不能冒充整体验收。旧报告与中间6条差异报告仍保留以便复核。

另一个真实provider执行分支已用合成买家输入进行实际模型调用。`live-evaluation/round4-mainline/human-review.md` 保存5轮真实主线，最后“0”已绑定实际余额而邀请奖励500继续独立保留；较早轮次暴露的“已完成流程却要求先付款”和“位置插问丢掉余额待确认事项”都有原失败报告。40段真实模型扩展、视觉和最终候选验收另有报告，不能套用本页stub PASS。真实买家灰度和至少3类真实纠错后新问法验证仍是独立门槛。

## 材料来源

评测夹具位于：

```text
tests/fixtures/conversation_quality_20260914.json
```

原评测包后来已经在 ChatGPT Files 找回，但当前机器仍没有本地副本：

```text
outputs/ai-conversation-quality-20260914/eval-package.zip
```

原包在ChatGPT容器中已正常materialize；从容器向Mac的原生download_artifact被可信host校验拒绝，故Mac项目里尚无该ZIP。本任务没有重建原包或绕过下载。当前仓库夹具继续明确声明：

```json
{
  "kind": "synthetic",
  "eval_package_reused": false
}
```

40段场景均为合成，本地81轮与原包40段123事件是两份不同材料。`replay_conversation_quality.py`保留常见`turns/messages`适配，并新增原包实际`seed.observed_history`、`seed.orders`、`events[].input.text`、`event_id`、`family/split`和`expectations`适配。原包的重启、切换作用域、发送结果、重复事件等控制事件不会被伪装成普通买家消息；执行器尚未支持的控制事件和无图素材事件会明确拒绝运行。自然语言`must/must_not/state_expectations`作为语义审查原文保存，不因解析成功就判为满足。原包尚未完成整体回放。

## 覆盖范围

夹具包含 40 段多轮场景、81 个独立轮次，覆盖以下行为：

| 范围 | 主要断言 |
| --- | --- |
| 短回答承接 | 普通咨询中，买家已确认“有”即满足存在性要求，不追问可选金额；只有等值计算或差额核对才补必要数值 |
| 250 / 500 / 1000 | 分别等值 10 / 20 / 40 美元点数，不把三个档位串用，也不误说成商品售价 |
| 复合问题 | 同一条消息中的价格、有效期、叠加、流程和版本资格一次答全 |
| 普通问题放行 | 正在等待订单选择或诊断时，价格、资格、流程等普通问题不被强行拉回订单澄清 |
| 多订单选择 | 支持“第一个”“第二笔”“尾号 8888”等选择，并沿用已选订单继续回答 |
| 诊断单调推进 | 已确认、邮箱后台可见等新证据只推进阶段，不倒退要求买家重复操作 |
| 缺图处理 | 没有可读图片时不臆测；带图片标记时跳过文本关键词和 FAQ 路径 |
| AI 关闭 | 关键词、FAQ、默认回复和静默路径仍按正式优先级工作 |
| 去重 | 同一消息 ID 经过正式防抖去重入口两次，只产生一次发送 |

旧冒烟中10/20/40美元等措辞是当时卖家测试材料中的点数等值，不是商品售价，也不构成最新外部平台政策证明。真实评测使用已确认标准商品资料。续接集成用例18已纠正流程方向：买家兑换出邮箱后邀请该邮箱，再回兑换页确认已邀请；旧dispatch里的“再接受邀请”只留作历史冒烟输入，不作为知识来源。

## 两种执行模式

回放脚本位于：

```text
ops/replay_conversation_quality.py
```

### `dispatch`：保留的旧分发冒烟

默认模式保持原先的轻量 smoke。每一轮仍调用当前工作树中的正式入口：

```python
XianyuLive._process_chat_message_reply(...)
```

去重场景先调用：

```python
XianyuLive._schedule_debounced_reply(...)
```

再由正式防抖任务进入 `_process_chat_message_reply`。这个模式为了只验证分发顺序，会把 `SupportService`、关键词、FAQ、AI、默认回复和对话落库替换成夹具桩。因此它只能证明 dispatch wiring，不能证明真实数据库、状态机或业务服务已经工作。

### `integration`：真实 SQLite 正式入口回放

`--mode integration` 使用真实临时文件数据库和仓库正式服务：

- 每个完整场景创建独立的 `DBManager(<temp>/integration.sqlite3)`、AI引擎、缓存及live实例，并执行当前全部迁移；
- 使用真实 `AIConversationStateService.record_inbound` 写入买家事件和generation；事实来自provider提出的结构化更新，经来源/原话/主体/代次校验后写入；
- 使用真实 `SupportService.route`、关键词读取/匹配、已发布 FAQ 与 matcher、AI 上下文组装、默认回复；
- 使用真实 `_process_chat_message_reply`；去重轮次先走真实 `record_inbound` 去重，再走正式防抖入口；
- 正式回复会真实写进临时库并在 ACK 桩返回成功后更新为 `succeeded`，下一轮从同一临时库读取这些历史。

`fixture.source`现在只作为预期断言。起始知识、关键词、FAQ、默认回复和订单状态只读取显式`integration_setup`，不会从期望来源或未来回复推断。`seed_history`真实入库并被正式上下文查询读取；已确认送达的前问可为下一轮提供待回答维度。每段会话的实际新回复继续入库成为下一轮前文。

`integration_overrides`保留旧dispatch与当前集成合同的差异以及逐条更正理由，不能改买家消息或事件编号。序号/尾号用例通过`input_order_id=null`确保真正解析买家选择；`integration_expect.order_id`只做结果断言，不提前选单。状态、来源、当前问题、上下文和回答断言分别检查。

## Integration 隔离边界

脚本在导入应用数据库单例之前强制设置：

```text
DB_PATH=:memory:
```

应用模块导入时仍先固定 `DB_PATH=:memory:`，避免全局 singleton 打开默认数据库；integration 随后另外创建临时 SQLite 文件，生命周期结束即删除。只有两个外部边界会被替换：

- provider 模型调用：默认是确定性 stub；
- 买家消息发送、图片发送和通知transport：只记录调用并返回隔离ACK，不连接平台；订单详情外部请求也只能使用显式隔离响应，未配置即阻止，不访问真实平台。

关键词、FAQ、Support、状态、上下文和会话写入不打桩。临时 AI 配置的 `vision_model` 固定为空，因此带图轮次会真实进入现有“未配置视觉模型 → 降级无图”分支，在图片下载前结束；不会访问图片 CDN。邀请履约、发卡、退款、补发等动作没有从 integration harness 获得执行能力。

每轮JSON记录`request/reply/route/support_route`、完整typed facts及fact_sources、state、实际model_requests、解析出的订单、耗时、调用数、断言/结构/运行异常和DB历史计数。配置Key/URL不写入请求记录。模型stub只能验证结构和程序合同，因此`quality_score=not_evaluated`；这些耗时也不能当真实provider性能基线。

### 可选真实模型接缝

只有显式指定 integration 和一个独立配置文件时才允许 provider 真调用：

```bash
DB_PATH=:memory: .venv/bin/python ops/replay_conversation_quality.py \
  --mode integration \
  --real-model \
  --real-model-config /path/to/isolated-provider.json
```

配置文件必须显式提供`api_key/base_url/model_name`，不输出其值。该CLI接缝与另一个`replay_quality_live_provider.py`真实provider执行分支要分别记录；后者已产生真实模型报告，不应再笼统声称整个任务“从未调用真实模型”。本页严格40/81结果仍仅为stub运行。

## 运行命令

使用项目虚拟环境运行。系统 `python3` 未必安装项目依赖。

```bash
DB_PATH=:memory: .venv/bin/python -m pytest -q \
  tests/test_conversation_quality_dispatch.py
```

执行旧 dispatch 双候选冒烟：

```bash
DB_PATH=:memory: .venv/bin/python \
  ops/replay_conversation_quality.py \
  --candidate baseline-stub \
  --candidate candidate-stub
```

执行 40 段真实 SQLite integration 并输出机器可读报告：

```bash
DB_PATH=:memory: .venv/bin/python \
  ops/replay_conversation_quality.py \
  --mode integration \
  --json-report /tmp/conversation-quality-integration.json
```

只运行指定场景：

```bash
DB_PATH=:memory: .venv/bin/python \
  ops/replay_conversation_quality.py \
  --mode integration \
  --scenario 40-duplicate-entry-and-history
```

## 当前验证结果

### 独立状态回归（2026-09-14 补充）

`tests/test_conversation_quality_independent_review.py` 使用真实会话状态服务和隔离 SQLite，检查指代金额、否定、主体切换、迟到模型结果、元数据代次、商品归属及未知事实表述。最终审查时重跑结果为 `17 passed, 2 subtests passed`。这只证明这些状态合同在当前工作树通过，不替代真实模型/真实买家验收。

普通回复反馈模块已单独运行 `tests/test_ai_reply_feedback.py`，实际结果为 `15 passed, 2 warnings`；证据在同目录 `feedback-independent-validation.xml`。它验证问答关联、版本、审核发布与回退的程序合同，不代表真实买家知识纠错已完成或模型回答已获验收。

### Dispatch 冒烟

2026-09-14 在当前工作树执行结果：

```text
旧 dispatch 用例仍通过；它继续作为轻量 wiring smoke 保留。
CONVERSATION_QUALITY_DISPATCH=PASS fixture=conversation-quality-20260914-synthetic-v1 candidates=2 scenarios=40 scenario_runs=80 turns=162
BOUNDARY real_model=false real_image=false production_db=false network_send=false notification=false fulfilment=false
```

这里的 `PASS` 表示：

1. 40 段合成场景都通过正式回复分发入口；
2. 去重场景通过正式去重入口且只发送一次；
3. 夹具声明的来源、分发顺序、包含词、排除词、长度和发送次数断言全部成立；
4. 两个候选的场景历史互不串线；
5. 没有访问生产数据库、网络发送、通知渠道或履约服务。

### 早期 integration 记录（判定已更正，保留历史）

早期10项回放测试通过时，整体判定尚未把失败断言并入。其原始输出如下，现已由页首严格结果取代：

```text
CONVERSATION_QUALITY_INTEGRATION=PASS fixture=conversation-quality-20260914-synthetic-v1 candidates=1 scenarios=40 turns=81 assertions=94 quality_score=not_evaluated
BOUNDARY real_model=false real_image=false production_db=false customer_network_send=false notification=false fulfilment=false
actual routes: ai=51, support=13, faq=11, keyword=4, default=1, none=1
provider stub calls=51; image turns=2; structure errors=0; runtime provider/formal errors=0
```

此旧PASS不能作为验收结论。94条差异同时包含回放设计错误、旧预期失效与真实业务缺陷：原seed_history未读、从预期答案猜订单状态、注入选择答案、1000被误判订单、上下文“没到账”被挡、中文序号未解析等。修复程序及显式起始资源并逐条保留更正理由后，新报告为零差异，不是直接删掉原断言得到通过。

去重场景的第 1 轮真实 `record_inbound` 调用 2 次但正式处理和 transport 各只有 1 次；第 2 轮正式 AI 上下文读取到 3 条记录，其中含 1 条上一轮已落库的 assistant 回复。这是“实际回复落库并成为下一轮上下文”的结构证据。独立 fact-source 小组还验证：provider 边界只提出结构化候选，正式 `apply_structured_updates` 验证 event、原话、类型和数值后，报告中的来源为 `model_structured_buyer_statement`。

本地两轮带图场景验证“无视觉模型→无图降级”，不是实际看图。真实视觉分支即便用历史本地图片真实解码并传视觉模型，也要独立标明未测试CDN、原8类图像覆盖缺口及后续关联结果。真实订单刷新、人工通知与平台发送仍未由本回放验证。
