# 结算中心 API 契约（旧接口兼容 + 月内固定账期）

前缀统一为 `/api/settlements`。所有接口都使用现有登录态；`owner_user_id` 永远取当前登录用户（管理员也一样），客户端不能指定。金额一律为整数分（`*_cents`），比例一律为万分比（`*_bps`）。当前日常工作台按月内固定分段，使用第8节的 `/monthly` workspace/preview/confirm，以及下文“云端未确认填写”的 drafts 接口；旧17个接口继续兼容历史、配置及收款。底层 `bill.period_end` 仍是 `[period_start, period_end)` 右开边界，而 monthly 页面日期对象及 `cutoff_date` 是包含式最后一天。旧七天锚点推演仅用于未切换的兼容流程，不再作为新工作台账期。订单时间与经营驾驶舱一致，按 `orders.created_at` 和 `DASHBOARD_ANALYTICS_STATUSES` 统计。

## 核心语义

### 云端未确认填写（2026-09-21，已部署）

- `GET /api/settlements/monthly/drafts?period_start=YYYY-MM-DD`：返回`{success,owner_user_id,period_start,items,pending_previous}`，仅列当前用户仍持有的账号和未产生非void账单的该期填写。`pending_previous`只提示同月上一期已保存但未确认的累计，绝不作为正式基准。
- `PUT /api/settlements/monthly/drafts/{account_id}`：请求`{period_start,cutoff_date,expected_revision,save_id,data}`。`data`为`{cumulative,baselineOverride,exclusionMode,manualAmount,manualNote,itemIds,orderIds}`，金额暂存字符串，可保留中间输入，正式金额校验仍由preview/confirm负责。成功返回`{success,draft,replayed}`，draft包含账号、账期、截止日、revision、previous_revision、save_id、updated_at与data。
- 存储复用`user_settings`，键为`settlement_monthly_draft:v1:<period_start>:<sha256(account_id)>`，owner永远取验证登录态；无新增迁移。GET/PUT响应`Cache-Control: private, no-store`。PUT在既有`BEGIN IMMEDIATE`中查当前账号归属、账单锁定和revision，再单条upsert；不写任何账单、monthly entry、preview或receipt。
- 版本不符409`draft_revision_conflict`；该期已有非void账单409`draft_period_locked`；最新同save_id且同请求返回原revision，内容改变409`draft_idempotency_conflict`；记录结构异常409`draft_record_invalid`，拒绝静默覆盖。比最新保存更早的未知结果重试发生版本冲突时，先读取最新记录/人工选择，不能强行覆盖。
- 文本金额字段最长40字符，备注1000字符，itemIds/orderIds各最多1000项且每项1—180字符，总规范JSON最多131072字节；日期需匹配固定月历。账户转属后原owner不再从草稿API读取该账号，新的owner也不会读取原owner草稿。
- 明确400/422校验拒绝视为未写入：修正输入后创建新保存请求；超时、断网或未知结果继续重试原请求，不盲目另写一份。
- 前端输入停顿600ms自动同步并串行保存；新设备以云端为准，已确认的本地缓存不压过新云端值。旧local/session填写只有无云端或用户明确选择时才上传。失败/结果不明先保留原save_id与请求，重试相同请求；切换身份停止旧请求后续写入，迟到401不能清除另一新登录身份。保存成功不等于确认账单或收款。


### 正式结算与收款

- 每个闲鱼账号独立计算分档，再按合作人汇总；不同账号的收入不会合并后再跨档。
- 规则档位的 `up_to_cents` 是累计上限，最后一档必须为 `null`。每档 `owner_bps + partner_bps = 10000`。每档先对 owner 份额按半入舍入取整到分，partner 份额取“该档金额 - owner 份额”，保证每一分钱都有归属。
- 结算基数：`gross_revenue_cents - exclusion_cents - polish_fee_cents`。不把负数静默裁成 0；扣除超过同期营收时返回 blocker，禁止确认。
- `gross_revenue_cents` 直接复用监控台净销售额口径：退款处理中仍计入，平台已确认退款完成后不计入。
- 自动排除模式按 `order_id` 去重：固定排除 + 本期所选 `item_ids/order_ids` 取并集，同一订单只扣一次。手工汇总模式与自动选择互斥，且 `manual_amount_cents > 0` 时必须提供 `manual_note`；手工模式不会再叠加固定排除。
- `polish_fee_cents` 是本账号、本账期对方自付擦亮费的汇总，只在结算基数中扣一次，可带备注。
- 只要同期任一有效订单 `paid_amount_fen IS NULL`、不是非负整数分（例如异常 REAL/负数），或账号/规则缺配置，预览会返回 blocker，`can_confirm=false`；不能把缺失或异常金额静默转成可结算金额。
- 旧草稿与确认接口绑定 `source_revision`（轻量聚合版本令牌）和 `source_fingerprint`（逐订单快照哈希）。确认前重新计算；任一令牌变化均 409，要求重新预览/保存。
- 已确认账单冻结金额、规则版本、合作人、扣除和源快照；模板修改或同 owner 下的后续订单变化只会出现在 `source-diff`，不会改旧账。账号已经删除/转属时 `source-diff` 明确返回 unavailable，绝不读取新 owner 的当前数据。
- 模板或账号分配已有配置后再次修改，默认从该账号“下一账期”生效；账号第一次分配合作人/规则时从用户选定的 `anchor_date` 生效，因此锚点设在过去时也可以立即结算已经结束的第一期。未采用月内账期时按原七天锚点兼容推演；已采用月内账期的账号从下一个固定月历起点生效，已有账单后仍禁止随意改锚点。
- 收款台账对应当前 owner 应收的 `owner_share_cents`。欠款只属于原账单，不参与下一账期分档。

## 公共错误

业务错误统一为 `{"detail":{"code":"...","message":"..."}}`。`400` 输入/业务校验，`404` 资源不存在或跨 owner（不区分），`409` revision、源数据或状态冲突，`503` 结算表尚未迁移。关键 code：`account_not_owned`、`account_unconfigured`、`rule_invalid`、`revision_conflict`、`transaction_conflict`、`source_changed`、`period_overlap`、`source_amount_missing`、`source_amount_invalid`、`deductions_exceed_revenue`、`bill_not_draft`、`bill_not_confirmed`、`overpayment`、`idempotency_conflict`。

成功响应统一有 `success:true`。单资源读写使用明确名词包装（`account` / `rule_template` / `preview` / `bill` / `receipt` / `transfer` / `diff`）；列表统一为 `{"success":true,"items":[],"total":N,...分页字段}`，非分页汇总列表也使用 `items`。前端不需要解析裸数组。

## 1. 初始化

`GET /bootstrap`

返回当前 owner 的账号、规则模板、合作人汇总和账单摘要：

```json
{
  "success": true,
  "accounts": [{
    "account_id": "cookie-id",
    "account_name": "备注或闲鱼昵称或账号ID",
    "schedule": {"anchor_date": "2026-09-15", "revision": 3},
    "assignment": {
      "partner": "小王", "partner_key": "小王", "rule_template_id": 1,
      "fixed_exclusions": {"item_ids": ["item-x"], "order_ids": []},
      "effective_period_start": "2026-09-15",
      "current_rule":{"version":1,"name":"默认四六/三七","tiers":[]},
      "next_rule":{"version":2,"name":"默认四六/三七","tiers":[],"effective_period_start":"2026-09-22"}
    },
    "current_period": {"period_start": "2026-09-15", "period_end": "2026-09-22"},
    "configured": true
  }],
  "rule_templates": [{"id":1,"name":"默认四六/三七","revision":2,"latest_version":2,"latest_tiers":[]}],
  "partners": [{"partner_key":"小王","partner":"小王","account_count":2,"confirmed_owner_share_cents":34800,"received_cents":0,"outstanding_cents":34800}],
  "bill_counts": {"draft": 0, "confirmed": 2, "void": 0}
}
```

已删除/已转属账号不会出现在 `accounts`，但其原 owner 历史账单仍可从历史接口读取。

## 2. 账期与账号分配

`PUT /accounts/{account_id}/schedule`

```json
{"anchor_date":"2026-09-15","expected_revision":0}
```

首次 `expected_revision=0`；返回 `{"success":true,"account":{...}}`，其中包含最新 `schedule/assignment/current_period`。已有任何历史账单后改锚点返回 409。

`PUT /accounts/{account_id}/assignment`

```json
{
  "partner":"小王",
  "rule_template_id":1,
  "fixed_exclusions":{"item_ids":["item-x"],"order_ids":["order-y"]},
  "expected_revision":1
}
```

返回 `{"success":true,"account":{...}}`，其中包含 `assignment`、新的账号 `revision` 和 `effective_period_start`。合作人文本会 NFKC、去首尾空白并折叠空格生成 `partner_key`；展示仍保留规范化后的原文本。`assignment.current_rule` 与 `assignment.next_rule` 必须分开返回，避免“下一期新规则”在界面上被误当成当前规则。

## 3. 分档规则模板

`POST /rules`

```json
{
  "name":"默认四六/三七",
  "tiers":[
    {"up_to_cents":100000,"owner_bps":4000,"partner_bps":6000},
    {"up_to_cents":null,"owner_bps":3000,"partner_bps":7000}
  ]
}
```

`PUT /rules/{rule_template_id}`

```json
{"name":"默认四六/三七","tiers":[...],"expected_revision":1}
```

模板编辑生成新规则版本；已使用该模板的账号从各自下一账期使用新版本，当前账期和历史账单不回写。创建/更新响应统一为 `{"success":true,"rule_template":{...}}`，含 `id`、`name`、`revision`、`latest_version`、`latest_tiers`。

## 4. 预览、草稿、确认与作废

`POST /accounts/{account_id}/periods/preview`

```json
{
  "period_start":"2026-09-15",
  "exclusion":{"mode":"auto","item_ids":["item-a"],"order_ids":["order-b"]},
  "polish_fee_cents":1200,
  "polish_fee_note":"本期两次擦亮"
}
```

`period_start` 可省略，服务端取当前账期。手工排除示例：

```json
{"exclusion":{"mode":"manual","manual_amount_cents":3500,"manual_note":"线下核对无关商品合计"},"polish_fee_cents":0}
```

预览返回：

```json
{
  "success":true,
  "preview":{
    "account_id":"cookie-id","account_name":"A店","partner":"小王","partner_key":"小王",
    "period_start":"2026-09-15","period_end":"2026-09-22",
    "gross_revenue_cents":132000,"exclusion_cents":5000,"polish_fee_cents":2000,"settlement_base_cents":125000,
    "owner_share_cents":47500,"partner_share_cents":77500,"owner_receivable_cents":47500,
    "tier_breakdown":[
      {"from_cents":0,"to_cents":100000,"amount_cents":100000,"owner_bps":4000,"partner_bps":6000,"owner_share_cents":40000,"partner_share_cents":60000},
      {"from_cents":100000,"to_cents":null,"amount_cents":25000,"owner_bps":3000,"partner_bps":7000,"owner_share_cents":7500,"partner_share_cents":17500}
    ],
    "source":{
      "order_count":9,"amount_known_count":9,"source_revision":"opaque","source_fingerprint":"sha256:...",
      "selectable_items":[{"item_id":"item-a","item_title":"商品A","order_count":2,"amount_cents":5200,"has_missing_amount":false}],
      "selectable_orders":[{"order_id":"order-b","item_id":"item-a","item_title":"商品A","amount_cents":3200}]
    },
    "config":{"account_revision":3,"rule_template_id":1,"rule_version":2},
    "can_confirm":true,"blockers":[],"warnings":[]
  }
}
```

`selectable_items/selectable_orders` 只下发排除勾选所需的最小字段；不得包含 buyer_id、昵称、地址、手机号等买家信息。`amount_cents` 在源金额缺失时为 `null`，同时相应 `has_missing_amount=true` / blocker 生效。

`POST /periods` 保存新草稿。请求与 preview 相同，但增加 `account_id`、`source_revision`、`source_fingerprint`；服务端会重算后保存完整快照。同 owner+account 只有**非 void** 账单参与重复/重叠检查。若该账期之前存在已作废账单，新草稿自动写入 `replaces_bill_id=<最近一张同账期 void bill>`；旧账仍完整保留，避免录错后出现无法重新结算的死路。

`PUT /periods/{bill_id}` 更新草稿。请求为 `bill_revision`、`exclusion`、`polish_fee_cents`、`polish_fee_note`、`source_revision`、`source_fingerprint`；账号与账期沿用草稿自身，不允许在更新时改主键语义。只允许 `draft`。账单响应中的版本字段统一叫 `revision`；写请求为了表达“期望的账单版本”统一使用 `bill_revision`。

`POST /periods/{bill_id}/confirm`

```json
{"bill_revision":2,"source_revision":"opaque","source_fingerprint":"sha256:..."}
```

确认时按草稿中保存的账号配置/规则版本/扣除输入重新读取同期源订单。源数据变化、任何 blocker、账单 revision 不一致都返回 409；成功后金额和快照永久冻结。

`POST /periods/{bill_id}/void`

```json
{"bill_revision":3,"reason":"录入错误"}
```

草稿或已确认账单均可作废；已确认账单若存在未撤销收款，必须先撤销对应收款。作废保留原快照和金额用于审计，并释放该账期的活动占位；后续重建账单通过 `replaces_bill_id` 关联最近的 void 记录。响应为 `{"success":true,"bill":{...}}`。

## 5. 历史、合作人汇总与源差额

`GET /periods?account_id=&partner_key=&status=&start_date=&end_date=&limit=100&offset=0`

响应为 `{"success":true,"items":[...],"total":N,"limit":100,"offset":0}`。只返回当前 owner 的账单，按 `period_start DESC, id DESC`。每条至少含 `revision`、账号/合作人快照、账期、状态、三段金额、`source`、规则快照摘要、`received_cents`、`outstanding_cents`、`replaces_bill_id`。

`GET /periods/{bill_id}` 返回 `{"success":true,"bill":{...}}`，其中包含完整冻结快照、tier breakdown、扣除输入、收款记录。

`GET /partners/summary` 返回 `{"success":true,"items":[...],"total":N}`，按 `partner_key` 聚合当前 owner 的**已确认且未作废**账单：账号数、账单数、`confirmed_owner_share_cents`、`confirmed_partner_share_cents`、`received_cents`、`outstanding_cents`。聚合发生在“每账号已独立算完”之后。

`GET /periods/{bill_id}/source-diff`

账号仍属于原 owner 时，返回 `{"success":true,"diff":{"available":true,...}}`，把当前同账期订单源与账单快照比较且不修改账单：含 `changed`、旧/新 `source_revision/source_fingerprint`、`gross_revenue_delta_cents`、新增/移除/变化的 `order_ids`。确认账单发生后续退款时可在这里看到差额，但历史应收不自动改动。

账号已删除或已转属时不得尝试读取同 `account_id` 的当前订单，返回：

```json
{"success":true,"diff":{"available":false,"reason":"account_no_longer_owned","changed":null}}
```

此时只能查看账单自身冻结的旧快照，不把“当前新 owner 的数据”当成原账差额，也不把不可用误报为全部订单被移除。

## 6. 分次收款与撤销

`POST /periods/{bill_id}/receipts`

```json
{"idempotency_key":"bank-20260922-001","amount_cents":20000,"note":"微信第一笔"}
```

仅 `confirmed` 账单可收款。`idempotency_key` 在 owner 内唯一；同 key + 同账单/金额重试返回原记录，不重复入账；同 key 但账单或金额不同返回 409，旧单账接口的备注不参与重复判定。活动收款累计不能超过 `owner_share_cents`，否则 `overpayment`。响应为 `{"success":true,"receipt":{...},"payment":{"receivable_cents":...,"received_cents":...,"outstanding_cents":...}}`。

`POST /periods/{bill_id}/receipts/{receipt_id}/void`

```json
{"reason":"金额录错"}
```

撤销后原记录保留并标记 `void`，再次撤销幂等返回当前状态。账单的 `received_cents/outstanding_cents` 只统计活动收款。响应 wrapper 与新增收款一致。

## 7. 合作人合并转款

`POST /transfers`

```json
{
  "partner_key": "小王",
  "idempotency_key": "synthetic-transfer-001",
  "amount_cents": 60000,
  "note": "本周合并转款",
  "allocations": [
    {"bill_id": 1, "amount_cents": 55000, "expected_outstanding_cents": 55000},
    {"bill_id": 2, "amount_cents": 5000, "expected_outstanding_cents": 32000}
  ]
}
```

所有金额和账单ID要求严格整数；金额不接受小数或布尔值，单项及总额上限为 `10**12` 分。每笔允许 1 至 100 个不重复的账单分配，正数分配之和必须等于实际转款。全部账单必须属于当前 owner、已确认且冻结的 `partner_key` 相同；即使账号后来变更合作人，也按原账单合作人判断。

服务端在一个 `BEGIN IMMEDIATE` 事务中核对全部账单的 `expected_outstanding_cents` 和超收限制，再逐笔插入既有 `settlement_receipts`。任一分配失败或写入中途异常，整笔回滚；不会留下部分入账。余额变化返回 `409 outstanding_changed`，同一账单重复分配返回 `400 duplicate_bill`，合计不匹配返回 `400 transfer_amount_mismatch`，不同合作人返回 `409 partner_mismatch`；跨 owner 返回404。

响应为 `{"success":true,"replayed":false,"transfer":{"idempotency_key":"...","partner_key":"...","amount_cents":60000,"note":"...","receipts":[{"receipt":{...},"payment":{...}}]}}`。示例两张账单原应收870元，记录600元后累计未收270元；金额依然分别归属每张账号账单。

客户端首次提交后应保留原请求和幂等键。响应丢失时原样重试返回 `replayed:true`，不重复收款。相同 key 改总额、合作人、备注、分配或预期余额会返回 `409 idempotency_conflict`；仅改变分配顺序不影响相同请求的判定。已经撤销的关联收款也返回冲突，不会复活原记录。

该能力复用1501的六张结算表，没有新增迁移。合并分配通过收款幂等键保存批次和规范请求摘要；历史单账收款和撤销接口保持原契约。UI 遇明确业务拒绝可让用户重新核对，网络或未知结果则重试同一笔；界面刷新失败不能被当成登记失败。

## 状态字段

- bill: `draft | confirmed | void`
- receipt: `active | void`
- exclusion.mode: `auto | manual | none`
- `can_confirm=false` 时前端必须展示 `blockers[].message`，不得提供确认成功态。


## 8. 月内固定账期新增接口

本任务在现有 `/api/settlements` 下新增 `/monthly` 命名空间。旧 17 路由保持原请求/返回兼容。金额继续只用整数分；账号归属继续从登录用户取得，客户端不能传 `owner_user_id`。

### 固定账期与日期字段

- 月内账期固定为 `1–7`、`8–14`、`15–21`、`22–28`、`29–月末`。平年 2 月没有第五期；闰年 2 月 29 日有单日第五期。
- monthly API 的 `period.period_end` 与请求 `cutoff_date` 都是**包含式自然日**，例如 `2026-09-08` 对应 `period_end=2026-09-14`。底层 `settlement_bills.period_end` 继续保持旧契约的右开边界 `2026-09-15`，不改历史字段含义。
- 账期在 `period_end < server_today` 后才算结束；结束前允许预览，`can_confirm=false`，确认返回 409。
- 未传 `GET workspace` 的 `period_start` 时，服务端先找“至少一个已配置账号在其保留的旧 `anchor_date` 之后可进入”的最近已结束固定期；如果所有账号都还没有任何可结算的结束期，则返回最早可进入的当前/后续固定期作为进行中预览。现场 9 个 schedule 的 anchor 都是 `2026-09-15` 且尚无账单，因此 2026-09-16 默认 workspace 必须显示 `15–21`，不能退回 `8–14`。显式 `period_start` 必须是当月有效的 1/8/15/22/29，否则 400 `monthly_period_invalid`。

### 擦亮费累计语义

- 请求提交的是闲鱼当月**累计**擦亮费 `polish_cumulative_cents`，正式账单继续把本期差额写入旧字段 `settlement_bills.polish_fee_cents`。
- 账号确实从当月 `1–7` 开始时，第一期基准固定为 0；其余期只自动使用同 owner、同账号、**紧邻上一固定期**且账单仍为 `confirmed` 的 monthly entry 的期末累计值。已有账号的历史 `anchor_date` 原样保留且作为切换下界：例如现场账号从 `2026-09-15` 才开始，首次 `15–21` 没有可信 `8–14` monthly entry，必须显式补 `baseline_override_cents=截至 9 月 14 日的当月累计擦亮费`，不能因为“这是新功能第一期”而推 0。
- 自动基准缺失时 `baseline_status=missing`，绝不推 0。此时允许请求显式传一次 `baseline_override_cents`；若可信上一期已存在则禁止 override（400 `baseline_override_not_allowed`）。累计小于基准返回 400 `polish_cumulative_decreased`。
- 每次正式确认都把累计值、基准值、基准来源、引用的上一 entry、差额、版本写入新表；累计值不是备注或前端临时状态。

### GET `/api/settlements/monthly/workspace?period_start=YYYY-MM-DD`

Query：`period_start` 可省略。

成功响应：

```json
{
  "success": true,
  "period": {
    "period_start": "2026-09-08",
    "period_end": "2026-09-14",
    "cutoff_date": "2026-09-14",
    "slot": 2,
    "month": "2026-09",
    "is_finished": true,
    "can_confirm": true
  },
  "previous_period": {"period_start":"2026-09-01","period_end":"2026-09-07","slot":1,"month":"2026-09"},
  "next_period": {"period_start":"2026-09-15","period_end":"2026-09-21","slot":3,"month":"2026-09"},
  "rows": [{
    "account": {"account_id":"cookie-id","account_name":"A店"},
    "bill": null,
    "preview": {
      "partner": "小王",
      "partner_key": "小王",
      "gross_revenue_cents": 132000,
      "exclusion_cents": 5000,
      "pre_polish_base_cents": 127000,
      "source": {},
      "config": {},
      "selectable_items": [],
      "selectable_orders": [],
      "blockers": [],
      "warnings": []
    },
    "polish": {
      "baseline_status": "prior_confirmed",
      "baseline_cents": 1200,
      "baseline_entry_id": 10,
      "baseline_period_start": "2026-09-01",
      "needs_override": false
    },
    "transition": {"status":"ready","blocker":null},
    "blockers": []
  }]
}
```

`bill` 存在时是旧账单公开 payload，并增加 `monthly`：`id/version/bill_id/period_start/period_end/cutoff_date/polish_cumulative_cents/polish_baseline_cents/polish_fee_cents/baseline_kind/baseline_entry_id/confirmed_at`。这里统一使用 `monthly.id` 表示 monthly entry id，与 confirm 响应的 `monthly_entry.id` 一致，不另造 `entry_id` 别名。旧 `GET /periods/{bill_id}` 与 `GET /periods` 也按同一规则附加 `bill.monthly`，因此历史核对不会丢累计/基准说明；没有 monthly entry 的旧账单 payload 完全不变。`preview` 只提供当前订单、固定排除与配置的核对信息；擦亮累计未输入前不伪造最终分成。

旧 anchor 和旧七天账单都不会被迁移或改写。固定期早于账号保留的 anchor 时 row 返回 `before_account_anchor`；若旧 anchor/活动账单与固定月账期边界无法无缺口地衔接（例如 anchor 本身不是 1/8/15/22/29，或旧活动账单跨过固定边界），row 返回显式 `legacy_transition_conflict` blocker，不静默跳过尾段；若切换边界到目标期之间存在未确认的 monthly 固定期，则返回 `monthly_period_gap`，不能跳期。现场 `anchor=2026-09-15` 属于固定边界，所以可直接从 `15–21` 进入，首次只需补截至 14 日的累计擦亮基准。

`workspace.preview.partner/partner_key` 必须来自**所选账期实际生效的配置快照**，用于历史账期合作人分组；前端不得用 bootstrap 的“当前合作人”替代。若该固定期已经确认，`polish` 直接展示该 monthly entry 冻结保存的 `baseline_kind/baseline_cents/baseline_entry_id`，包括首次 `manual_override`，不再按实时缺基准逻辑提示补录。

### POST `/api/settlements/monthly/preview`

请求：

```json
{
  "account_id": "cookie-id",
  "period_start": "2026-09-08",
  "cutoff_date": "2026-09-14",
  "polish_cumulative_cents": 2300,
  "baseline_override_cents": null,
  "exclusion": {"mode":"none","item_ids":[],"order_ids":[],"manual_amount_cents":0,"manual_note":""}
}
```

字段：

- `account_id`：1–180 字符。
- `period_start`、`cutoff_date`：必填 ISO 日期。cutoff 必须等于该固定期包含式结束日，否则 400 `cutoff_mismatch`。
- `polish_cumulative_cents`：必填 `StrictInt`，`0..10^12`。
- `baseline_override_cents`：可选 `StrictInt`，仅自动基准缺失时接受。
- `exclusion`：完全复用旧 `ExclusionInput`（`none|auto|manual`）。

成功响应：

```json
{
  "success": true,
  "period": {"period_start":"2026-09-08","period_end":"2026-09-14","cutoff_date":"2026-09-14","slot":2,"month":"2026-09","is_finished":true,"can_confirm":true},
  "preview": {
    "account_id":"cookie-id",
    "account_name":"A店",
    "partner":"小王",
    "polish": {
      "cumulative_cents":2300,
      "baseline_cents":1200,
      "fee_cents":1100,
      "baseline_kind":"prior_confirmed",
      "baseline_entry_id":10,
      "baseline_period_start":"2026-09-01"
    },
    "gross_revenue_cents":132000,
    "exclusion_cents":5000,
    "polish_fee_cents":1100,
    "settlement_base_cents":125900,
    "owner_share_cents":47770,
    "partner_share_cents":78130,
    "source": {},
    "config": {},
    "can_confirm":true,
    "blockers":[],
    "warnings":[],
    "input_fingerprint":"sha256:...",
    "result_fingerprint":"sha256:..."
  },
  "confirmation_token":"opaque-random-token",
  "confirmation_expires_at":1789.0
}
```

未结束账期、缺基准、旧历史冲突、缺配置、源订单金额异常等仍返回 200 预览，但 `can_confirm=false` 且 `confirmation_token=null`，具体原因放在 `blockers[]`。只有可确认预览才把 opaque token 与输入/结果指纹持久保存；token 默认 24 小时有效。

### POST `/api/settlements/monthly/confirm`

必须原样带回 preview 的业务输入，再增加 token 和幂等键：

```json
{
  "account_id": "cookie-id",
  "period_start": "2026-09-08",
  "cutoff_date": "2026-09-14",
  "polish_cumulative_cents": 2300,
  "baseline_override_cents": null,
  "exclusion": {"mode":"none","item_ids":[],"order_ids":[],"manual_amount_cents":0,"manual_note":""},
  "confirmation_token":"opaque-random-token",
  "idempotency_key":"monthly-20260908-a-001"
}
```

成功：

```json
{
  "success": true,
  "replayed": false,
  "monthly_entry": {
    "id": 11,
    "version": 1,
    "period_start":"2026-09-08",
    "period_end":"2026-09-14",
    "cutoff_date":"2026-09-14",
    "polish_cumulative_cents":2300,
    "polish_baseline_cents":1200,
    "polish_fee_cents":1100,
    "baseline_kind":"prior_confirmed",
    "baseline_entry_id":10
  },
  "bill": {}
}
```

确认在同一个 `BEGIN IMMEDIATE` 内重新读取账号归属、紧邻基准、配置和订单源，重新计算服务器结果并与 token 持久保存的 `input_fingerprint/result_fingerprint` 比较。订单变化返回 409 `source_changed`；基准/上一期状态变化返回 409 `baseline_changed`；客户端业务输入和 token 不匹配返回 409 `preview_input_changed`。任何一种都不会用新结果静默确认。

成功事务一次性插入 `status=confirmed` 的旧 `settlement_bills`、monthly entry，并消费 preview token。若事务中途失败全部回滚。相同 owner + `idempotency_key` + 相同确认请求重试返回原账单并 `replayed=true`；相同 key 改任何业务输入/token 返回 409 `idempotency_conflict`。

若幂等键对应的原账单后来已经作废，相同请求不再返回成功重放，而返回 409 `idempotency_target_void`，要求重新预览并使用新的幂等键，避免 UI 把已作废账误显示成“仍确认成功”。

### 新持久化表 / migration `2026091601`

迁移入口为 `services.settlement_monthly.migrate(cursor, db_path)`，已登记并于2026-09-16发布 `2026091601`。生产候选从原schema仅追加此迁移，未带入维护树中未发布的1502。

1. `settlement_monthly_previews`：opaque token、owner/account/period、规范输入、累计/基准及来源、订单 token、输入/结果指纹、完整预览 JSON、过期时间、消费记录。
2. `settlement_monthly_entries`：每次正式 monthly 确认一行；保存 bill 引用、period version、累计、基准、差额、基准 entry 引用、preview 引用、输入/结果/确认请求指纹及 owner 内幂等键。账单被允许作废后历史 entry 不删除；同固定期重建使用 `version+1`。
3. migration 同时新增 `trg_settlement_monthly_baseline_void_guard`：若后续仍为 `confirmed` 的 monthly entry 已引用某前期 entry 作为 baseline，任何直接把该前期 bill 改成 `void` 的 SQL 都会被 SQLite `ABORT monthly_baseline_in_use` 拒绝。该触发器仅保护这一作废操作，不能据此推导旧镜像的全部写语义安全；存在任何monthly entry时禁止直接回退旧七天写入逻辑。

### 旧路由保护与作废链

- 一旦账号已经产生 monthly entry，从该账号首个 monthly `period_start` 起，旧 `/periods` 草稿写入口拒绝新建，返回 409 `monthly_managed_period`，避免旧客户端直接填写 `polish_fee_cents` 绕过累计差额。
- 已发放且未过期的 monthly confirmation token 对该期形成短期写保护；旧草稿新建/编辑/确认不能抢在 monthly 确认前绕过服务器指纹。
- monthly 账单仍通过旧历史/收款接口读取与登记实际收款。作废 monthly 账单时，如果后续活动 monthly entry 的 `baseline_entry_id` 已引用它，返回 409 `monthly_baseline_in_use`；没有下游引用且没有活动收款时沿用旧作废规则。重建必须走 monthly 流程，历史 entry 保留并递增版本。
- 同月追溯补上一固定期时，如果下一期已经用 `manual_override` 确认，则补录期末累计必须**恰好等于**下一期冻结的起始累计，否则 preview blocker=`baseline_reconciliation_conflict`；匹配才可补账。跨月不做这个比较：每月 1 日基准独立重置为 0，因此下月 `1–7` 不引用上月 `29–月末`，上月末仍可按正常规则作废/重建。
- 账号产生首个 monthly entry 后，旧 `update_rule/set_assignment/_account_payload` 的“当前/下一期”切到固定月历边界。比如 9 月 30 日修改模板、合作人或固定排除，下一生效点是 `2026-10-01`，不会继续按旧 anchor+7 推到 10 月 6 日/8 日。

### 409 / 400 新错误码

- 400：`monthly_period_invalid`、`cutoff_mismatch`、`baseline_override_not_allowed`、`polish_cumulative_decreased`。
- preview blocker：`baseline_missing`、`monthly_period_gap`、`baseline_reconciliation_conflict`、`period_in_progress`、`legacy_transition_conflict`、`before_account_anchor`、`period_overlap` 以及旧 preview blocker。
- 409：`baseline_changed`、`source_changed`、`preview_input_changed`、`preview_changed`、`preview_expired`、`preview_consumed`、`preview_token_conflict`、`idempotency_conflict`、`idempotency_target_void`、`monthly_managed_period`、`monthly_preview_active`、`monthly_baseline_in_use`、`period_overlap`。若 token 生成后的服务器状态变成某个 blocker，确认也以对应 blocker code 409。
- 503：monthly migration 未安装时 `schema_missing`。

确认令牌只代表用户看过的那次服务器计算，不代表资金到账；实际收款继续使用既有 receipts/transfers 接口，由用户到账后登记。

主工作台在确认账单或收款POST之前，以已验证登录用户为作用域保存原请求和幂等键；响应不明后刷新仍可恢复原请求。全款到账使余额归零时保留独立恢复入口。月结算未完成填写自2026-09-21起使用下述云端drafts接口，浏览器仅作为离线兜底；已经同步的填写可跨设备读取。结果不明的月结算确认请求仍沿用按用户隔离的localStorage原请求保护，并未新增跨设备确认请求恢复。合并收款的结果不明请求继续使用按用户、合作人隔离的 `sessionStorage`，只覆盖同一标签页会话内刷新。服务器账单与幂等记录独立于前端存储。
