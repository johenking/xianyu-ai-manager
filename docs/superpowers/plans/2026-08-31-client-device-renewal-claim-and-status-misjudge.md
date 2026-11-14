# 当前设备续期修复：claim 悬空事务（P0）+ 会话状态误判（P1）实现计划

> **面向 AI 代理的工作者：** 用 `.cursor/skills/executing-plans/SKILL.md` 逐任务实现，每个代码任务用 `.cursor/skills/test-driven-development/SKILL.md` 的红-绿节奏。
> **本机硬约束（项目记忆 2026-08-25 过载事故）：** 生产与开发共用这台 Mac 且公网走本机 cloudflared 隧道；后端可跑全量 `pytest -q tests --ignore=outputs`，开跑前先 `uptime`。本计划纯后端，不碰前端。
> **提交策略（重要）：** 共享工作树在分支 `fix/session-refresh-misjudge-and-proxy-coverage` 上带大量并行会话未提交改动，**本计划涉改的 `db_manager.py`、`reply_server.py` 当前均为 `M`（已有并行改动）**。因此：① 改动前先 `git diff -- <file>` 认清别人的改动落点，只在本计划指定的函数内动刀；② **commit 步骤暂缓**，交付物留工作树，由用户统一决定提交归属；③ 全量 pytest 出现的并行会话无关红只记录、不越界修。

**决策依据：**
- 2026-08-31 20:29 决策卡 q1=`planonly` → 先出计划、不动代码。
- 2026-08-31 20:40 决策卡 `renewal-fix-hardening-level-20260831` q1=**`b_harden`（档 B：连加固一起做）** → 授权进入实现，**范围升级为档 B**：
  - P0 不止「补一行提交」，而是把**清扫 + 选取 + 领取合并进同一个 `BEGIN IMMEDIATE`**，结构上不可能再悬空，顺带消除 `SELECT`→`BEGIN` 之间的抢占竞态。
  - P1 不靠 `error_code` 打补丁，而是让状态计算**直接查 `client_renewal_tasks` 的实时状态机**（单一事实来源），因此**不再需要**原步骤 2.2 里自建的 `expires_at` 到期分支。
  - 任务 5 部署仍需**单独放行**。

**目标：**
1. 修掉 P0 真故障：`DBManager.claim_next_client_renewal_task` 留下悬空隐式事务，导致插件领取**任何真实待领任务**都必炸 `sqlite3.OperationalError: cannot start a transaction within a transaction` → HTTP 500。当前设备续期自 2026-07-31 上线以来**一次都没成功过**。
2. 修掉 P1 UI 误报：`reply_server._current_session_refresh_status` 把「当前设备（插件）续期」误判为「服务端浏览器掉了」，在**同一个 HTTP 请求内**把刚写下的 `refreshing` 改写成 `action_required`，用户一按按钮卡片就变黄「需要手动开始一次验证，当前没有正在运行的官方浏览器」。
3. 补上让这两个洞漏网的测试缺口：现有测试要么把状态计算整体 Mock 掉，要么把 `db_manager` 整体 Mock 掉，真实 SQL 与真实状态流转从未被端到端跑过。

**架构：** 两处改动互相独立、可分别回滚。P0 在 DAL 层（收敛事务边界）；P1 在 API 状态计算层（给客户端设备续期开一条豁免 + 补它自己的到期路径）。均不触碰登录主链路、WS 监听、订单同步。

**技术栈：** Python 3.11 + sqlite3（`isolation_level` 默认，隐式事务）+ FastAPI + unittest（pytest 驱动）；生产部署 = 叠层小镜像（`FROM xianyu-ai-manager:probe-backoff-20260831-1216` + COPY 两个文件）。

---

## 背景事实（2026-08-31 20:2x 已只读核实，工作者不必重查）

### 事实 1 · 触发场景
账号 `2222616470727`（陈潇轩很专业）在 08-30 22:31 绑定插件设备 `device_A6gOCEsxQNyCuVALdunifecablypyUCJ`（`account_renewal_bindings` 未撤销），故「立即刷新 Cookie」走 `POST /api/accounts/{cookie_id}/session-refresh` → `create_client_renewal_task` → **当前设备续期**：服务端只下发任务，开浏览器的是用户本机 Chrome 插件。

### 事实 2 · P0 的精确成因
- `DBManager._connect` 用 `sqlite3.connect(db_path, check_same_thread=False)`，**默认 `isolation_level`** → DML 会隐式开启事务且不自动提交。
- `claim_next_client_renewal_task`（`db_manager.py` L4036-4068）：

```python
with self.lock:
    expired = self.conn.execute(
        "UPDATE client_renewal_tasks SET state='expired' ... AND state='pending' AND expires_at <= ?", ...)
    row = self.conn.execute("SELECT task_id ... state='pending' AND expires_at > ? ...").fetchone()
    if expired.rowcount:            # ← 只有清扫到东西才提交
        self.conn.commit()
if not row:
    return None
return self.claim_client_renewal_task(...)   # ← 内部 L3992 cursor.execute("BEGIN IMMEDIATE")
```

- **新任务场景恰好 `rowcount == 0`**（刚建的任务没有可清扫的过期任务）→ 不提交 → 隐式事务悬空 → 被调方 `BEGIN IMMEDIATE` 必抛 `OperationalError`。
- `self.lock` 是 `threading.RLock()`（L313），**不是死锁**；`claim_client_renewal_task` 是在 `with self.lock:` 块**之外**被调用的，也不是嵌套锁问题。纯粹是事务边界。

### 事实 3 · P0 的生产证据（云端只读取证）
- 堆栈（`/app/logs/xianyu_2026-08-31.log`）：`reply_server.py:2978 → db_manager.py:4063 claim_next_client_renewal_task → db_manager.py:3992 claim_client_renewal_task → cursor.execute("BEGIN IMMEDIATE")` → `sqlite3.OperationalError: cannot start a transaction within a transaction`。
- 今日 10 次 ERROR，正好覆盖两个任务的 pending 窗口，且**任务一过期反而 200**（此时 rowcount≥1 → 提交 → 事务干净 → 查无待领 → 返回 None）：

| 任务 | created / expires | pending 期间 claim | 过期后首次 claim |
|---|---|---|---|
| `755cdebdeb` | 19:39:10 / 19:44:10 | 19:39:47、19:40:46、19:42:15、19:42:57、19:43:46 全 **500** | **19:44:47 → 200** |
| `5cf27a6ed7` | 20:12:05 / 20:17:05 | 20:12:47、20:13:46、20:14:47、20:15:46、20:16:47 全 **500** | **20:17:47 → 200** |

- `client_renewal_tasks` 全表仅这 2 行，`claimed_at` 均为空、最终 `state='expired' error_code='task_expired'`。
- 08-27/28/29/30 日志各 0 次 → 不是今天的回归，而是**上线即带的潜伏缺陷**（`git log -S 'if expired.rowcount'` → commit `e07c5aa` 2026-07-31「当前设备浏览器承接登录与续期 v1.10.2」，函数引入即带），今天是这张表第一次真正有数据。

### 事实 4 · 爆炸半径已用 AST 扫描界定为「仅此一处」
用「函数内先 DML → 提交是条件式（位于 `If`/`Try` 分支内）→ 再调用含 `BEGIN` 的方法」规则扫描 `db_manager.py` 全部 31 个含 `BEGIN` 的方法：**全仓仅 1 处命中，就是 `claim_next_client_renewal_task`**。`import_backup` 的 `_upsert_imported_cookies`(L6526) 在 `BEGIN IMMEDIATE`(L6578) **之后**调用（L6615），不构成同类隐患。该扫描脚本在任务 3 里固化为一条守门测试。

### 事实 5 · P1 的精确成因
- `reply_server.refresh_account_session`（L8384-8395）写完 `state='refreshing' / error_code='client_device_renewal_pending'` 后，在 `return` 的 `'data'` 字段里调 `_current_session_refresh_status(cookie_id)`。
- `_current_session_refresh_status`（L8252-8266）的判据是 `state in {'refreshing','verification_required'} and not active_refresh_registry.is_active(cookie_id)`。`active_refresh_registry` 只登记**服务端** `OfficialLoginWorker`；客户端设备续期的浏览器在用户插件里，服务端本就没有 worker → 判据必然成立 → 改写为 `action_required / browser_session_missing`。
- **本地复现已跑通**（stub DB + 真函数）：一次请求内 `update_account_session_refresh` 被调用 2 次；接口返回 `status=client_device_pending / message=已发送到绑定的当前设备`，而 `data.state` 已是 `action_required`。
- 同一误判还有第二个入口：`db_manager.update_account_session_refresh`（L2904-2924）在写 `manual_reauth_required` 且该号有有效绑定设备时，会**自动改写**为 `refreshing / client_device_renewal_pending` 并建任务 → 下一次前端轮询 `session-status` 同样会被翻成 `action_required`。修 P1 必须一并覆盖这条自动路径。

### 事实 6 · 测试缺口（两个洞都因此漏网）
- `tests/test_session_refresh_endpoint.py`：**全部**用例都 `patch.object(reply_server, "_current_session_refresh_status", Mock(...))`，成功建任务的 happy path 从未端到端跑过 → P1 漏网。
- `tests/test_client_browser_routes.py::ClientRenewalRouteTests`：`database = Mock()`，`claim_next_client_renewal_task` 永远返回假值 → 真实 SQL 从未执行 → P0 漏网。
- 好消息：仓库已有成熟的「真 DBManager + 临时库」测试范式（`tests/test_official_password_login_backend.py`、`tests/test_item_metrics.py` 等：`tempfile.mkstemp` → `DBManager(path)`），P0 回归测试直接照抄。

### 事实 7 · 账号当下状态（无紧急止血压力）
20:12:51 用户改走插件直接导入并成功（`login_method` → `chrome_extension`，`cookie_revision` 298），20:12:58 `session_refresh=success`「消息 Token 已验证」，20:2x 四号全绿。该号 `cookie_refresh_enabled` 现为 0（截图时为 1），当前不会再自动触发这条路径。

---

## 任务 1 · P0：收敛 `claim_next_client_renewal_task` 的事务边界（TDD，纯本地）

**文件：** 修改 `db_manager.py`；新增 `tests/test_client_renewal_claim_transaction.py`

### 步骤 1.1 先读范式（不改）
读 `tests/test_official_password_login_backend.py` 的 `setUp`（`tempfile.mkstemp(suffix=".db")` → `DBManager(path)` → 直接 `with self.db.lock: self.db.conn.execute(...)` 塞夹具行），确认建 user / cookie / `client_browser_devices` / `account_renewal_bindings` 各需哪些必填列（注意 `cookies.cookie_refresh_enabled = 1` 与 `client_browser_devices.client_type = 'extension'` 是 `create_client_renewal_task` 的硬条件，见 `db_manager.py` L3906-3917）。

### 步骤 1.2 新增回归测试（先红）
新建 `tests/test_client_renewal_claim_transaction.py`，用**真 DBManager + 临时库**：

- `test_claims_fresh_task_when_there_is_nothing_to_sweep`
  夹具：绑定设备 + `create_client_renewal_task` 建一个未过期任务；**不存在**任何过期任务（即复刻线上 `rowcount == 0`）。
  断言：`claim_next_client_renewal_task` 返回非 None、`state == 'claimed'`、`task_id` 正确；**当前代码必抛 `OperationalError`（红）**。
- `test_claim_leaves_no_open_transaction`
  同上调用后断言 `self.db.conn.in_transaction is False`；对「无任何任务 → 返回 None」的分支同样断言。这条是防复发的关键守门。
- `test_sweeps_expired_and_still_claims_the_fresh_one`
  夹具：一条已过期 pending + 一条未过期 pending。断言过期那条落到 `state='expired' error_code='task_expired'`，同时**仍返回**未过期那条并置 `claimed`。
- `test_second_claim_of_same_task_is_rejected`
  连续调用两次。断言第二次抛 `ClientBrowserError(error_code='renewal_task_already_claimed')`（409），且 `conn.in_transaction is False`——确认修复没有把并发保护弄丢。

### 步骤 1.3 实现（转绿）— 档 B：合并为单事务
把 `claim_next_client_renewal_task` 改成**自己开一个 `BEGIN IMMEDIATE`，在同一事务内完成「清扫过期 → 选取待领 → 置为 claimed」**，成功 commit / 异常 rollback，不再依赖 `claim_client_renewal_task` 的第二个事务。

- 抽出私有助手 `_mark_renewal_task_claimed(cursor, task_id, row, claimed_at)`：在**调用方已开启的写事务内**执行置 `claimed` 的 UPDATE 并组装返回体，**不自行提交**。两个公开方法共用它，保证「置 claimed + 返回体形状」只有一处实现、不会漂移。
- `claim_client_renewal_task`（按 task_id 领取）**保留原有事务与 404/409/410 三条分支**，只把尾部换成调用该助手——它是公开 DAL 契约，`tests/test_client_browser_login.py` 直接测它 4 处（wrong_device 404 / 正常领取 / replay 409 / 过期 410），不可删。
- `claim_next` 的 SELECT 需同时过滤 `state='pending' AND expires_at > ? AND encrypted_payload_json != ''`。最后一条替代了原先由 `claim_client_renewal_task` 抛 409 承担的「payload 为空视为已领取」不变量；改为**跳过异常行继续找下一条**，比直接报错更合理（须在测试里锁死）。

**明确否决的写法**：在 `claim_client_renewal_task` 里检测 `conn.in_transaction` 就顺手 commit——那会把别的线程正在攒的写入一起提交掉。修在制造悬空事务的一方。

### 步骤 1.4 验证
`.venv/bin/python -m pytest tests/test_client_renewal_claim_transaction.py -q` 全绿；再跑 `tests/test_client_browser_routes.py tests/test_client_browser_login.py` 确认未回归。

---

## 任务 2 · P1：让客户端设备续期不再被「服务端没有浏览器」判据误杀（TDD，纯本地）

**文件：** 修改 `reply_server.py`；修改 `tests/test_session_refresh_endpoint.py`

### 步骤 2.1 新增测试（先红）
在 `tests/test_session_refresh_endpoint.py` 增一个**不 Mock `_current_session_refresh_status`** 的测试类，用能忠实读写的内存假 DB（`update` 写进 dict、`get` 读出同一 dict，即本次调查的本地复现脚本形状）：

- `test_client_device_pending_state_survives_status_recomputation`
  `create_client_renewal_task` 成功返回任务；`active_refresh_registry` 为空（真实注册表，不 patch）。
  断言：`result['data']['state'] == 'refreshing'`、`error_code == 'client_device_renewal_pending'`、`update_account_session_refresh` **恰好被调用 1 次**（当前代码是 2 次 → 红）。
- `test_status_follows_the_live_client_task_state`
  让 `get_active_client_renewal_task` 依次返回 `pending / claimed / action_required / validating`，断言返回态始终是 `refreshing`、message 随任务状态变化、且**全程没有任何一次 `update_account_session_refresh` 写库**（只读投影）。
- `test_unclaimed_client_device_task_falls_back_to_action_required`
  `get_active_client_renewal_task` 返回 `None` 且原 `error_code == 'client_device_renewal_pending'`。断言状态落到 `action_required`、`error_code == 'client_device_renewal_unclaimed'`，message 说明是「当前设备没有在有效期内领取」，而**不是**那句「没有正在运行的官方浏览器」。
- `test_server_browser_missing_still_reports_action_required`
  **护栏测试**：`state='verification_required'`、`error_code` 非 `client_device_renewal_pending`、注册表为空 → 仍必须翻成 `action_required / browser_session_missing`。这条保证豁免开得足够窄，不把 `tests/test_official_password_login_backend.py::...reports_action_required...` 的既有语义弄坏。

### 步骤 2.2 实现（转绿）— 档 B：以 `client_renewal_tasks` 为单一事实来源

1. `db_manager` 新增只读方法 `get_active_client_renewal_task(cookie_id)`：返回该账号最新一条**仍在进行中**的续期任务（`task_id / state / expires_at / updated_at`），否则 `None`。
   - 进行中 = `state IN ('pending','claimed','action_required','validating')`。
   - 时限：`expires_at + (CASE WHEN state='action_required' THEN ? ELSE 0 END) > now`。宽限常量 `CLIENT_RENEWAL_ACTION_GRACE_SECONDS = 14 * 60`，**与 `browser_extension/background.js` 的 `task.expiresAt + 14 * 60` 对齐**（该处需写注释指明来源，避免两边漂移）。
2. `reply_server._current_session_refresh_status`：在「服务端 worker 缺失」判据成立时，**先查这张表**。
   - 查到进行中任务 → 说明浏览器在用户本机、服务端本就没有 worker，**保持 `refreshing` 原样返回**，并按任务状态做**只读投影**（不写库，避免 954 次/天的轮询造成写放大）：`pending`→「等待绑定的当前设备领取续期任务」、`claimed`→「当前设备已领取，正在自动完成登录续期」、`action_required`→「请在当前设备打开的页面完成一次人工验证」、`validating`→「正在校验续期结果」；同时挂 `client_renewal_task_state` 字段供前端将来使用。
   - 查不到、且原状态是客户端设备续期留下的（`error_code == 'client_device_renewal_pending'`）→ 写 `state='action_required'`、`error_code='client_device_renewal_unclaimed'`、message「绑定的当前设备没有在有效期内领取续期任务，请重新发起」。
   - 其余情况 → **原 `browser_session_missing` 逻辑一字不动**。
3. 前端兼容性已核：`isRetryableSessionStatus` 只在 `state === 'failed'` 时生效，新增的 `action_required` 系 error_code **不会**走错分支；`refreshing` 已在展示白名单内（蓝条「正在刷新 Cookie」，无按钮）。**本任务不改前端。**

### 步骤 2.3 核对自动触发路径
确认 `db_manager.update_account_session_refresh` L2904-2924 自动改写出来的 `refreshing / client_device_renewal_pending` 走的是同一个 `error_code`，因而被步骤 2.2 的豁免一并覆盖（**只需读代码确认，不需要改**）。若发现 error_code 不一致，以常量对齐，不新增第二个豁免分支。

### 步骤 2.4 核对重启归一化
读 `application_runtime._normalize_orphaned_refresh_states()`（L48-80）：重启后把 `refreshing` 归一成 `action_required / browser_session_missing`「服务已重启，请手动开始一次验证」。对客户端设备续期而言，重启确实使内存态失效、任务多半也过期了，归一是**可接受**的——本计划**不改**它，只在文档里记明这一差异，避免下一位工作者误以为是漏网。

### 步骤 2.5 验证
`.venv/bin/python -m pytest tests/test_session_refresh_endpoint.py tests/test_official_password_login_backend.py tests/test_account_session_refresh.py -q` 全绿。

---

## 任务 3 · 防复发守门测试（纯本地，无生产改动）

**文件：** 新增 `tests/test_db_transaction_boundaries.py`

把本次界定爆炸半径用的 AST 扫描固化成一条测试：解析 `db_manager.py`，对每个方法检查「先 DML → 提交只出现在 `If`/`Try` 分支内 → 之后调用了含 `BEGIN` 的方法」的模式，断言命中数为 0。

- 该规则已用已知缺陷标定过：修复前恰好命中 1 处（`claim_next_client_renewal_task`），修复后应为 0 —— 先在修复前跑一次确认它会红，再跑修复后确认转绿，避免写出一条永远绿的空测试。
- 测试里附一行注释指明规则来源（2026-08-31 事故），并允许通过显式白名单集合豁免（初始为空），以免日后正当写法被误伤时无处可退。

---

## 执行结果（2026-08-31 20:47）

任务 1-4 全部完成，**停在任务 5 部署前等用户放行**。与计划的偏差有两处，都是就近合并、不影响范围：

- P0 回归测试没有新建 `tests/test_client_renewal_claim_transaction.py`，而是并入 `tests/test_client_browser_login.py::ClientRenewalDatabaseTests`——该类已有「真 DBManager + 临时库 + 已注册设备」的完整 setUp，且既有的 claim 契约测试就在隔壁，放一起更好维护。
- `CLIENT_RENEWAL_ACTION_GRACE_SECONDS` 落在 `client_browser_login.py`（`RENEWAL_TASK_TTL_SECONDS` 旁）而非 `db_manager.py`，与其他续期协议常量同处一室。

验证情况：

- P0 红测试精确复现生产报错 `cannot start a transaction within a transaction`；同批「有过期任务可扫」的用例修复前就是绿的，反证 bug 只在无过期任务时发作，与线上现象吻合。
- P1 端到端用例经 `git stash` 临时回退 `reply_server.py` 验证过确实会红。
- AST 规则已用真实代码标定：`git show HEAD:db_manager.py` 命中 `['claim_next_client_renewal_task']`，修复后 `[]`。
- `ruff` 全过；全量 `pytest -q tests` **1348 passed + 298 subtests，0 失败**；`ReadLints` 零报错。

---

## 任务 4 · 收口

`uptime` → `.venv/bin/ruff check db_manager.py reply_server.py tests/test_client_renewal_claim_transaction.py tests/test_session_refresh_endpoint.py tests/test_db_transaction_boundaries.py` → 全量 `.venv/bin/python -m pytest -q tests --ignore=outputs`（并行会话无关红只记录、不越界修）→ `ReadLints` 涉改文件零报错。

---

## 任务 5 · 部署 app-a（叠层镜像；**高风险写操作，需用户在此步单独放行**）

照 `pb-deploy.sh` 同款模板：`FROM xianyu-ai-manager:probe-backoff-20260831-1216` + COPY `db_manager.py`、`reply_server.py` → DB 快照 → 新镜像 tag `renewal-claim-fix-20260831-<HHMM>` → manifest 原子替换 → `compose --wait` 原子换容器 → 容器内门禁：
**注意**：本次生产改动是**三个**文件，`client_browser_login.py`（新增宽限常量）必须一并 COPY，漏掉会让 `db_manager` 导入即失败。

容器内门禁：

1. `py_compile` 三个文件；
2. 运行时断言 `db_manager` 源码中 `claim_next_client_renewal_task` 不再含 `if expired.rowcount:` 条件提交，且含 `BEGIN IMMEDIATE`；
3. 运行时断言 `hasattr(DBManager, 'get_active_client_renewal_task')` 且 `CLIENT_RENEWAL_ACTION_GRACE_SECONDS == 840`；
4. 把 `tests/test_db_transaction_boundaries.py` 的扫描函数在容器内跑一次，断言命中为空——这条门禁直接验的就是 P0 缺陷形状本身；
5. 既有回归 grep（`SESSION_BOUND_RESIDUE_COOKIE_NAMES`、探测退避常量）全过。

落 `rollback-app-a-renewal-claim-fix.sh`（回滚到 `probe-backoff-20260831-1216`）。部署后核验：healthy / restarts=0 / `/health` 200 / migration 版本不变 / Traceback=0 / 四账号 WS 心跳正常。

**部署后必须实测一次真实续期**（这是 P0 从未成功过的那条路径，只有真机能证伪）：对一个已绑定设备的账号点「刷新会话」→ 确认页面停在「正在刷新 Cookie」而不再弹「需要开始一次验证」→ 确认扩展成功 claim（服务端日志出现 `/api/client-browser/renewal/claim` 200，而不是只有 challenge）→ 确认任务最终落到 success。

**部署后端到端验收（需用户配合，约 2 分钟）：**
在 `2222616470727` 上（先把 `cookie_refresh_enabled` 临时置 1）点一次「立即刷新 Cookie」，观察：
- 卡片**不再**立刻变黄，应显示蓝条「正在刷新 Cookie」；
- 日志里 `POST /api/client-browser/renewal/claim` 返回 **200 而非 500**，`client_renewal_tasks` 出现 `claimed_at` 非空的一行；
- 本机 Chrome 自动开出一个后台标签页走账密续期。
三条任一不成立即回滚。**注意这一步会真实动到线上账号会话**，属需单独确认的高风险动作。

---

## 影响面与风险

- 生产文件改动集中在 `db_manager`（`claim_next_client_renewal_task` 重写为单事务、抽出 `_mark_renewal_task_claimed`、新增只读 `get_active_client_renewal_task`）与 `reply_server`（`_current_session_refresh_status` 的一个分支）。**无迁移、无接口签名变更、无前端、无 DB schema 变更。**
- **P0 是纯收紧**：合并事务后成功路径与今天的「本该发生但从未发生」的行为一致；失败一律 rollback，不可能再留悬空事务。`claim_client_renewal_task` 的公开契约（404/409/410）原样保留并继续被既有测试覆盖。
- **P1 走只读投影，不写库**：状态计算每次轮询多一次带索引查表（今日 954 次轮询，成本可忽略），但**不新增任何写入**，因此不会造成写放大，也不会与并发的状态写入互相覆盖。
- **P1 判据仍然开得很窄**：只有「服务端 worker 缺失 **且** 该账号确实有一条进行中的客户端续期任务」才豁免；其余一律走原 `browser_session_missing` 逻辑，并由护栏测试锁死，不会重演 2026-08-29「把活号打成人工重登」那类事故。
- 新增 error_code `client_device_renewal_unclaimed` 落在 `action_required` 上；已核 `frontend/components/AccountList.tsx` 的 `isRetryableSessionStatus` 只在 `state === 'failed'` 时生效，不会走错分支。
- `CLIENT_RENEWAL_ACTION_GRACE_SECONDS` 与 `browser_extension/background.js` 的 14 分钟宽限是**两处独立常量**，存在漂移风险；两边都要写注释互指，并在计划验收时确认数值一致。
- 部署为滚动换容器数秒 WS 重连（既有部署常态，不影响发货）；失败自动回滚 + 一键回滚脚本兜底。
- **不解决的事**：本计划只让「当前设备续期」这条路真正跑起来，**不涉及**寻艺/小梅的免密信任、固定出口 IP（见 `2026-08-31-fixed-egress-ip-rootfix.md`）等上游议题。
