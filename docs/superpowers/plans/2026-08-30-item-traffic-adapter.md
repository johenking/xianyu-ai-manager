# 执行计划：商品流量采集器落地（曝光维度下线 + 浏览/想要维度启用）

> 日期：2026-08-30
> **进度（10:59 更新）**：阶段 A/B/C 已完成并上云——镜像
> `xianyu-ai-manager:item-traffic-20260830-1059`（当前运行），回滚
> `rollback-app-a-item-traffic.sh`；启动日志实证「商品指标定时采集保持关闭
> （没有通过金丝雀的账号）」，部署 ≠ 启用成立。**仅剩阶段 D 真人金丝雀待用户执行**
> （发布记录见 `会话-2026-08-30.md` 续22 与云 PROGRESS.md 顶部条目）。
> 来源调研：`会话-2026-08-30.md`
> 前置结论：「商品流量」面板不可用的唯一根因是 `register_item_metric_collector()`
> 在生产代码里从未被调用（仅 `tests/test_item_metrics.py` 注册 mock），
> `_collector` 恒为 `None` → `adapter_available=False` → 前端走空状态分支。
> 全链路（建表 / 服务 / 调度 / API / 聚合 / 前端）早已完备，缺的只有最底层那一个函数。

## 决策依据（市场调研）

| 指标 | 市场是否有成熟做法 | 取得路径 | 结论 |
| --- | --- | --- | --- |
| 曝光量 exposure | ❌ 无 | 仅闲鱼 App 内「我发布的-今日曝光」/「鱼小铺-数据中心」；开放平台 TOP API 无此字段；PC 网页版无此看板；需 App 逆向（jadx + Frida hook `mtopsdk.security.InnerSignImpl.getUnifiedSign` + RPC）。开源生态（FishOps / ai-goofish / ai-goofish-monitor / xianyu-radar / xianyu-monitor）零实现 | **下线** |
| 浏览量 browseCnt | ✅ 成熟 | `mtop.taobao.idle.pc.detail` 直接返回，PC H5 签名即可 | **启用** |
| 想要数 wantCnt | ✅ 成熟 | 同上 | **启用** |
| 收藏数 collectCnt | ✅ 成熟 | 同上（本期不入库，字段暂不新增） | 暂缓 |

## 目标

1. 摘掉全链路的曝光维度，UI 不再出现无法兑现的「曝光」列/柱/卡。
2. 实现并注册真实的 `item_metric_collector`，只写 `view_count` / `want_count`，
   `exposure_count` 恒 `NULL`。
3. 保持 `BLOCKED.md` 的铁律不动摇：**不生成、不推测、不合成**；金丝雀三连门禁不放宽。

## 现状锚点

| 位置 | 现状 |
| --- | --- |
| `item_metric_service.py` L27-33 | `register_item_metric_collector` / `item_metric_collector_available` 的全局 SPI 插槽，生产零调用 |
| `item_metric_service.py` L107-184 | `collect_item_metrics_once`：30s 超时、≤200 行有界、按账号 `asyncio.Lock` 串行、异常分类为 5 种 `error_code`、`canary=True` 时写金丝雀计数 |
| `item_metric_scheduler.py` L26-37 | `start()` 双门禁：`has_enabled_item_metric_collection()` + `item_metric_collector_available()` |
| `application_runtime.py` L121 / L130 | 已挂载 start/stop |
| `reply_server.py` L9598-9620 | `POST /analytics/items/metrics/sync`：手动金丝雀，成功且 `collection_enabled` 时拉起调度器 |
| `db_manager.py` L13714+ | `get_item_traffic_analytics`：LAG 窗口算相邻快照增量；有效窗口条件为三个 delta **任一非空** |
| `schema_migrations.py` L1085-1114 | `exposure_count` / `view_count` / `want_count` 均 `CHECK (x IS NULL OR x >= 0)`，**允许 NULL，无需迁移** |
| `XianyuAutoAsync.py` L4180 / L4205 | **已在生产调用 `mtop.taobao.idle.pc.detail`** |
| `XianyuAutoAsync.py` L9893 / L9925 | 已在生产调用 `mtop.idle.web.xyh.item.list`（在售列表，分页 + `nextPage`） |
| `XianyuAutoAsync.py` L332-338 | H5 Host 自动回退 `h5api.m.goofish.com → h5api.m.taobao.com` |
| `frontend/components/BusinessInsights.tsx` L296-297 | `hasItemTraffic` / `metricAdapterUnavailable` 派生态 |
| `frontend/components/BusinessInsights.tsx` L506 / L533 / L544 / L552 | 曝光 KPI 卡、曝光柱、表头「曝光」列、曝光单元格 |
| `frontend/types/catalog.ts` L352/365/377/386 | 四处 `exposure_delta` 类型声明 |

---

## 阶段 A：曝光维度下线（纯删减，无外部依赖，可独立交付）

1. `frontend/components/BusinessInsights.tsx`
   - 删 L506 曝光 KPI 卡；四格改三格（`sm:grid-cols-4` → `sm:grid-cols-3`，
     首格补 `sm:pl-0`、末格补 `sm:pr-0`）。
   - 删 L533 `<Bar dataKey="exposure_delta">`；保留浏览柱并补想要柱，
     浏览柱配色从 `#94A3B8` 提为 `#111827`（原曝光位），想要柱用 `#94A3B8`。
   - 删 L544 表头 `<th>曝光</th>`；删 L552 曝光 `<td>`；浏览列保持加粗主列。
   - L466 副文案「相邻卖家后台快照之间的累计增量」改为明确口径：
     `相邻快照之间的浏览与想要累计增量，定时采样约每 4 小时一次`。
   - L465 badge `卖家后台已验证快照` 改 `商品详情页已验证快照`（曝光走后台、浏览走详情页，口径要对齐）。
   - L494-495 空状态文案改：`真实商品流量采集尚未启用` /
     `商品详情适配器完成真实账号验收前，系统不会生成或推测流量数据`。
2. `frontend/types/catalog.ts`：四处 `exposure_delta: number` 改 `exposure_delta?: number | null`
   （**保留字段**，因后端聚合仍会返回该键，直接删会导致类型与响应不符）。
3. `frontend/components/BusinessInsights.test.tsx`、`Dashboard.test.tsx`：
   夹具里 `exposure_delta` 保留但断言改为不出现「曝光」文案；
   新增 `test_exposure_column_is_not_rendered`。
4. **不动** DB 列、不动 `get_item_traffic_analytics`、不动 API 契约 ——
   曝光列继续存在但恒为 NULL，保留未来 App 端能力落地时的回填余地。

## 阶段 B：真实采集器实现（新文件 `item_metric_collector_xianyu.py`）

1. 新建 `item_metric_collector_xianyu.py`，导出
   `async def collect(*, cookie_id: str, cookie_string: str) -> list[dict]`：
   - **步骤 1**：复用 `XianyuLive` 临时实例（**必须 `register_instance=False`**，
     AGENTS.md 硬约束，不得覆盖在线 listener）调 `get_item_list_info(page_number, page_size=20,
     save_to_db=False)` 分页拿在售 `itemId` 全集，按 `has_next_page` 翻页，
     **页数上限 10**（200 件，与 `ITEM_METRIC_MAX_ROWS` 对齐）。
   - **步骤 2**：对每个 `itemId` 调已有的 `mtop.taobao.idle.pc.detail`，
     解析 `data.itemDO.browseCnt` / `wantCnt`。
   - **步骤 3**：逐条产出
     `{"item_id", "view_count", "want_count", "observed_at", "source": "seller_backend_api"}`，
     **不产出 `exposure_count`**（留空 → 入库为 NULL）。
     `source` 必须取 `db_manager._prepare_item_metric_snapshot` 白名单
     `{"seller_backend_verified", "seller_backend_api"}` 之一，自造取值会被拒。
2. 硬性约束（对齐 `item_metric_service` 既有合同）：
   - 必须是真 `async def`（否则触发 `ItemMetricCollectorContractError`）。
   - 返回 `list`（有界，≤200，否则触发 `ItemMetricCollectorResultError`）。
   - 整体必须在 `ITEM_METRIC_ADAPTER_TIMEOUT_SECONDS = 30s` 内完成 →
     **详情请求并发上限 3**（`asyncio.Semaphore(3)`）+ 每请求 8s 超时 +
     请求间 `random.uniform(0.3, 0.8)` 抖动。若 30s 打不完，
     **返回已拿到的部分而非抛错**（部分成功优于全失败，但空列表仍按失败处理）。
   - 单个 itemId 详情失败只跳过该条并计数，不拖垮整批；
     `FAIL_SYS_TOKEN_EXPIRED` 走已有的就地重试一次逻辑。
   - 异常信息一律经 `sanitize_runtime_error` 脱敏，**禁止把 cookie / token 带进日志或返回**
     （已有测试 `test_...secret...` 守这条）。
3. 注册：`application_runtime.py` 在 `await item_metric_scheduler.start()` **之前**插入

   ```python
   from item_metric_collector_xianyu import collect as xianyu_item_metric_collect
   from item_metric_service import register_item_metric_collector
   register_item_metric_collector(xianyu_item_metric_collect)
   ```

   顺序不可颠倒——`scheduler.start()` 会检查 `item_metric_collector_available()`。

## 阶段 C：测试

在 `tests/test_item_metrics.py` 同级新建 `tests/test_item_metric_collector_xianyu.py`：

1. `test_collector_is_async_and_returns_bounded_rows` —— 合同校验。
2. `test_collector_omits_exposure_count` —— 断言产出行**不含** `exposure_count` 键，
   且入库后该列为 `NULL`。
3. `test_collector_skips_failed_detail_without_aborting_batch` —— 3 个 itemId 其中 1 个详情 500，
   断言仍返回 2 行。
4. `test_collector_caps_rows_at_two_hundred` —— 列表返回 300 件，断言产出 ≤200。
5. `test_collector_never_leaks_cookie_in_error` —— 详情抛含 `cookie2=xxx` 的异常，
   断言返回与日志均不含该串。
6. `test_collector_respects_thirty_second_budget` —— patch 时钟，断言超预算时返回部分结果。
7. `test_runtime_registers_collector_before_scheduler_start` —— 断言
   `application_runtime` 里注册先于 `start()`。

回归：`python -m pytest -q tests/test_item_metrics.py tests/test_item_metric_collector_xianyu.py`
+ `cd frontend && npm test -- BusinessInsights Dashboard`。

## 阶段 D：真人金丝雀（外部证据，不可由 CI 代替）

按 `BLOCKED.md` 铁律，以下三条必须用**真实账号**完成，缺一不可上线：

1. 单账号手动 `POST /analytics/items/metrics/sync` **连续成功 3 次**
   （门禁 `canary_success_count >= 3`），每次间隔 ≥1 小时以产生可比窗口。
2. 核对：取任一 itemId，把入库 `view_count` 与闲鱼商品详情页肉眼可见的「浏览」数字对齐，
   **数字必须完全一致**（不接受"量级差不多"）。
3. 观察一轮 4 小时定时采集，确认 `exposure_count` 全为 NULL、
   `view_delta` / `want_delta` 非负且无 `counter_reset` 误判。

## 验收口径

- 前端「商品流量」卡片不再出现任何「曝光」字样。
- `GET /analytics/items/metrics/status` 返回 `adapter_available: true`。
- 3 次金丝雀成功后 `enabled_accounts >= 1`，调度器日志出现「商品指标串行采集结束」。
- 至少 2 个相邻快照后，卡片渲染出真实浏览/想要增量柱与排行表。
- `exposure_count` / `exposure_delta` 在库中恒为 NULL。

## 风险与回滚

| 风险 | 处置 |
| --- | --- |
| 详情接口触发风控 `ILLEGAL_ACCESS` | 并发 3 + 抖动 + 4h 间隔已是保守配置；出现即 `register_item_metric_collector(None)` 一行回滚到当前状态 |
| 临时 `XianyuLive` 实例覆盖在线 listener | `register_instance=False` 为硬约束，测试 7 守门 |
| 200 件上限截断大卖家商品 | 本期接受；后续可按 `last_checked_at` 升序轮转窗口（参考 `BLOCKED.md` 里已有的同类轮转结论） |
| 浏览数是平台侧累计值且可能被平台重置 | 已有 `counter_reset` 列 + 聚合层 `counter_reset = 0` 过滤，无需新增逻辑 |

**回滚**：阶段 B/C 只需注释 `application_runtime.py` 的一行注册即可完全回到今天的状态，
数据保留、UI 自动回落到空状态分支。阶段 A 为纯前端删减，独立 revert。
