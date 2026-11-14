# 官方扫码登录「已验证登录态被 cancel 丢弃」竞态修复 + 扫码即时反馈

> **面向 AI 代理的工作者：** 用 `.cursor/skills/executing-plans/SKILL.md` 逐任务实现本计划，每个任务用 `.cursor/skills/test-driven-development/SKILL.md` 的红-绿节奏。
> **本机硬约束（项目记忆 2026-08-25 过载事故）：** 生产在云 HOST 容器 `app-a-cloud-app-a-1`；本机可跑全量 `pytest -q tests/`（先 `uptime` 看负载），前端只跑定向 vitest + `tsc --noEmit` + `vite build`，不跑全量 vitest。
> **提交策略：** 共享工作树分支 `fix/session-refresh-misjudge-and-proxy-coverage` 带大量并行未提交改动（`reply_server.py`、`db_manager.py`、`XianyuAutoAsync.py`、frontend 等）。本计划涉改 `official_login_sessions.py`（干净）、`utils/xianyu_official_login.py`（干净）、`reply_server.py`（**脏**，只动 cancel 路由一处）、`frontend/services/api/accounts.ts` + `frontend/components/AccountList.tsx`（脏）。**commit 暂缓**，交付物留工作树；**任务 5 部署需用户单独放行**，发布物按「容器内生产版 + 仅本任务 hunk」的干净文件口径制作（08-30 起惯例）。
> **决策依据：** 2026-09-03 15:5x 用户决策卡 q3 = fix（「立项修：验证通过后不再被 cancel 丢弃 + 扫码即刻反馈」）。

**目标：** 消灭「手机已扫码、平台已完成登录、控制台却因用户关闭/重开弹窗把已验证登录态整个扔掉」的竞态（09-03 小梅重登 30 分钟内 5 次白扫），并让扫码后的 10–60 秒有明确的「已扫到，正在保存」反馈，用户不再误判重开。

**架构：** 三层同修。① 协调器状态机新增非可取消状态 `validating`（worker 检测到「已收到官方登录结果」即进入），把竞态窗口从「探测 + 线程切换全程」压到接近零；② 完成回调对**已取消但验证成功且为已有账号**的登录态照常保存（「已验证的登录态永不丢弃」），作为兜底；③ 前端把 `validating/persisting/restarting_listener` 渲染成独立的「已扫到，正在保存」态（隐藏二维码、禁用重扫/关闭即取消），cancel 撞上 409 `login_validating` 时改为继续轮询原会话。

**技术栈：** Python 3 + asyncio + unittest（pytest 驱动）；React/TypeScript + vitest；生产部署 = 叠层小镜像。

---

## 背景事实（2026-09-03 已核实，工作者不必重查）

- **现场（云端日志实取）：** 09-03 14:30:27–14:43 前端对小梅开了 ~13 次 `POST /api/official-login/sessions`，节奏 45–70s 一开一 `cancel`；**5 次 `闲鱼登录态交接失败: RuntimeError`（14:33:05 / 14:35:07 / 14:36:11 / 14:39:52 / 14:50:06）全部与 cancel 响应落在同一秒**（如 14:33:05.290 ERROR → .458 cancel 200；14:39:52.322 cancel → .430 ERROR）。14:59 才成功。平台侧这 5 次都真的完成了登录（每次下发了新 cookie2），被我们丢弃。
- **根因代码：** `official_login_sessions.py` `_complete_validated_session`（工作区 L322-323）`if record.state in TERMINAL_STATES: raise RuntimeError("官方登录会话已结束")`；worker 线程侧 `utils/xianyu_official_login.py` `_apply_validated_hook`（L1208-1230）捕获后只记 `type(exc).__name__`（所以日志只有 "RuntimeError"），返回 `failed/validated_handoff_failed`，**验证成功的 cookies 被整个丢弃**。
- **状态机：** `TERMINAL_STATES = {success, expired, failed, cancelled, interrupted}`；`CANCELLABLE_STATES = {preparing, waiting_user, verification_required}`；`persisting`/`restarting_listener` 已不可取消。`cancel()`（L533-557）置 `cancelled` 后 `worker.close_browser()`。`_expire()`（L168-180）只对 `CANCELLABLE_STATES` 生效。
- **竞态窗口：** worker `_monitor_login`（L917-937）检测到 `_official_login_result_received(page)` 时只 emit `waiting_user` +「已收到官方登录结果，正在确认会话 Cookie」→ `_successful_result` 做 mtop 探测（httpx、经账号代理，正常 0.3s，冷隧道最多 3×0.5s 退避，超时预算约 25s）→ `_apply_validated_hook` → `on_validated`（`run_coroutine_threadsafe`）→ `_complete_validated_session` 才置 `persisting`。**整个窗口 UI 状态仍是 `waiting_user`，二维码继续显示**。
- **前端：** `AccountList.tsx` `applyInteractiveOfficialStatus`（L1862-1878）把 `preparing/waiting_user/persisting/restarting_listener` 一律渲染成 `qrStatus='waiting'` 且保留 `qrCodeUrl`，只换文案；`startBrowserQRLogin`（L1975）开新会话前先 `cancelActiveOfficialSession()`；`closeAddModal`（L583-590）关弹窗即 cancel；`cancelActiveOfficialSession` 任何错误 → `return false` → 上层报「结束已有服务器 Chrome 会话失败，请重试」（L1977-1981）。`OfficialLoginState` 联合类型在 `frontend/services/api/accounts.ts` L242-252。账密/短信轮询 `startPasswordStatusPolling`（L2090-2097）同样以状态白名单判 processing。
- **cancel 路由：** `reply_server.py` L3797-3805，coordinator 返回 False → 404「登录会话不存在、已结束或不属于当前用户」。另一处 `official-window-login` 取消路由 L3874-3879 对 False 返回 200「登录会话已经结束」。
- **完成回调：** `reply_server._complete_official_login_session`（L3514-3599）按 `find_cookie_id_by_unb(user_id, result.unb)` 定位账号；`is_new_account = account_id not in existing_cookies`。它不依赖浏览器仍开着（cookies 已在 result 里）；`_promote_profile` 在 `login_with_qr` 里 `_run_profile` 返回之后执行，cancel 已关浏览器反而更利于目录搬迁。
- **测试脚手架：** `tests/test_official_login_session_coordinator.py`（`FakeRegistry`/`FakeWorker`/`SuccessfulQrService`/`BlockingQrService`/`ValidatedHandoffService`，10 个用例，含 `test_owner_isolation_show_browser_and_cancel`）；`tests/test_official_login_routes.py`；`frontend/components/AccountList.test.tsx`（`cancelOfficialLoginSession` 已 mock，L1014-1136 为官方登录取消相关用例）。
- **基线：** 全量 `pytest -q tests/` **1447 passed + 341 subtests**；vitest 37 文件 277；tsc 0。

---

## 任务 1 · 协调器新增非可取消状态 `validating`（后端）

**文件：** `official_login_sessions.py`、`utils/xianyu_official_login.py`、`tests/test_official_login_session_coordinator.py`

### 步骤 1.1 先红：cancel 在 validating 态必须失败且不动状态

在 `tests/test_official_login_session_coordinator.py` 新增服务桩 `ValidatingThenSuccessQrService`：`login_with_qr` 里先 `on_status(OfficialLoginResult(status="waiting_user", ...))`，再 `on_status(OfficialLoginResult(status="validating", message="已收到官方登录结果，正在确认会话 Cookie"))`，然后阻塞在一个 `threading.Event` 上直到测试放行，再走 `on_validated` + 返回 success。

新用例 `test_cancel_is_refused_once_login_result_is_being_validated`：
- start → 等状态到 `validating`（`wait_until_ready` 后轮询 `get_status`）；
- `await coordinator.cancel(session_id, owner)` **必须返回 False**，且 `get_status(...)["state"] == "validating"`，`worker.cancelled is False`；
- 放行事件 → `wait_for_terminal` → `state == "success"`，`ended_by == "validated_and_persisted"`，completion handler 恰调用 1 次。

新用例 `test_validating_state_still_expires_by_ttl`：用 `session_ttl_seconds=0.05` 的 coordinator + 永不放行的桩 → 终态 `expired`、`worker.cancelled is True`。

### 步骤 1.2 实现

`official_login_sessions.py`：
- 新常量 `VALIDATING_STATES = {"validating", "persisting", "restarting_listener"}`；`EXPIRABLE_STATES = CANCELLABLE_STATES | {"validating"}`；`_expire()` 的判定改用 `EXPIRABLE_STATES`（`persisting` 及之后仍不因 TTL 中断——已有语义）。
- `_apply_worker_status` 接受的状态集合加 `"validating"`（L337）。
- `cancel()` 语义不变（`CANCELLABLE_STATES` 之外返回 False）；**新增** `cancel_outcome(session_id, owner_user_id, *, ended_by) -> str`，返回 `"cancelled" | "not_found" | "validating" | "terminal"`，内部复用 `cancel()`；`cancel()` 保留给既有调用方与测试。

`utils/xianyu_official_login.py` `_monitor_login` L928-937：`official_result_observed` 分支 emit 的 `OfficialLoginResult.status` 从 `"waiting_user"` 改为 `"validating"`（message 不变，`requires_manual_action=False`）。`_emit_status` 与 `OfficialLoginResult` 不需要改。

### 步骤 1.3 绿 + 回归

`pytest -q tests/test_official_login_session_coordinator.py tests/test_xianyu_official_login.py tests/test_official_login_routes.py tests/test_official_login_architecture.py`。

---

## 任务 2 · 「已验证的登录态永不丢弃」兜底 + 交接失败日志带原因（后端）

**文件：** `official_login_sessions.py`、`utils/xianyu_official_login.py`、`tests/test_official_login_session_coordinator.py`、`tests/test_xianyu_official_login.py`

### 步骤 2.1 先红

新用例 `test_validated_login_of_known_account_is_persisted_even_after_cancel`：
- 用 `ValidatedHandoffService` 变体：`login_with_qr` 先 emit `waiting_user` 并阻塞，测试此时 `cancel()`（返回 True，状态 `cancelled`），再放行 → 桩调用 `on_validated(success_result)`；
- completion handler 桩记录调用并返回 `{"account_id": "acct-1", "is_new_account": False}`；
- 断言：`on_validated` 返回 True（未抛）、completion 调用 1 次、终态 `state == "success"`、`ended_by == "validated_after_cancel"`、registry 最终 status `success`。

新用例 `test_validated_login_of_unknown_account_after_cancel_is_dropped`：同上但 completion 桩会返回 `is_new_account=True`（协调器须在**调用 completion 之前**判定，故改为注入 `known_account_resolver`，见 2.2）→ `on_validated` 抛 `RuntimeError`，completion **0 次**，终态仍 `cancelled`。

`tests/test_xianyu_official_login.py` 新用例：`_apply_validated_hook` 的 callback 抛 `RuntimeError("官方登录会话已结束")` 时，日志文本包含 `RuntimeError: 官方登录会话已结束`（用 loguru sink 捕获），返回 `error_code == "validated_handoff_failed"`。

### 步骤 2.2 实现

`official_login_sessions.py`：
- 构造函数新增可注入 `known_account_resolver: Callable[[int, str], Optional[str]]`，默认 `lambda user_id, unb: db_manager.find_cookie_id_by_unb(user_id, unb)`（延迟调用，测试可注入）。
- `_complete_validated_session`：
  ```python
  if record.state in TERMINAL_STATES:
      if record.state == "cancelled" and result.succeeded and result.unb and \
              await asyncio.to_thread(self.known_account_resolver, record.owner_user_id, result.unb):
          logger.info("官方登录会话已被取消，但扫码已验证且为已有账号，按已验证登录态保存: session=%s", record.session_id)
          rescued = True
      else:
          raise RuntimeError("官方登录会话已结束")
  ```
  随后照常 `_set_state(record, "persisting", ...)` → completion；`rescued` 时在返回前 `_set_state(record, "success", "登录会话曾被取消，扫码已验证并保存", ended_by="validated_after_cancel")`（`_set_state` 对已终态记录再次调用是幂等的：`cleanup_task` 已存在则不重复创建）。
- `_run` L251/L264 的 `if record.state in TERMINAL_STATES: return` 保持——rescued 路径的状态已在回调内落好。

`utils/xianyu_official_login.py` `_apply_validated_hook` L1223：`logger.error(f"闲鱼登录态交接失败: {type(exc).__name__}: {sanitize_runtime_error(str(exc))[:80]}")`（`sanitize_runtime_error` 来自 `session_registry`，已在协调器使用；若该 utils 模块不便引入，改为内联去除 cookie 形态子串 `re.sub(r"(cookie2|_m_h5_tk|unb|sgcookie|token)=[^;\s]+", r"\1=***", ...)`）。

### 步骤 2.3 绿 + 回归

同任务 1 命令 + `tests/test_account_session_refresh.py`（交接文案未变，仅确认）。

---

## 任务 3 · cancel 路由区分「太晚了」（后端）

**文件：** `reply_server.py`（仅 L3797-3805 一个函数）、`tests/test_official_login_routes.py`

### 步骤 3.1 先红

新用例：coordinator 桩 `cancel_outcome` 返回 `"validating"` → 路由返回 **409**，body `{"detail": {"error_code": "login_validating", "message": "手机已扫码，正在保存登录态，请稍候"}}`；返回 `"not_found"` → 404（原文案）；`"terminal"` → 200 `{"success": True, "message": "登录会话已经结束"}`（与 official-window 取消路由口径一致）；`"cancelled"` → 200 原文案。

### 步骤 3.2 实现

`cancel_official_login_session` 改调 `official_login_coordinator.cancel_outcome(...)` 并按上表分派。**不动 `reply_server.py` 其它任何行**（文件带并行改动；发布用干净文件 + 仅此 hunk）。

---

## 任务 4 · 前端「已扫到，正在保存」态 + cancel 409 处理

**文件：** `frontend/services/api/accounts.ts`、`frontend/components/AccountList.tsx`、`frontend/components/AccountList.test.tsx`

### 步骤 4.1 先红（vitest，定向）

- `official qr login shows saving state and hides the qr image once the scan is being validated`：mock `getOfficialLoginSession` 依次返回 `waiting_user`（带 qr_image_url）→ `validating` → `persisting` → `success`；断言 `validating` 时文案含「已扫到，正在保存」、二维码 `<img>` 不在文档、「重新扫码」按钮 disabled；success 后走既有 `refreshAndConfirmAccount` 路径。
- `closing the add modal while validating does not cancel the official session`：`validating` 态点击关闭 → `cancelOfficialLoginSession` **未被调用**，弹窗关闭，且 `refreshAndConfirmAccount`/账号列表刷新在 success 到来时仍执行一次（轮询保留到终态；可用 `waitFor`）。
- `a 409 login_validating on cancel keeps polling the existing session instead of erroring`：`cancelOfficialLoginSession` mock reject `{status: 409, error_code: 'login_validating'}` → `startBrowserQRLogin` **不**创建新会话（`createOfficialLoginSession` 0 次）、文案切到「已扫到，正在保存」、继续轮询原 session。

### 步骤 4.2 实现

- `accounts.ts`：`OfficialLoginState` 加 `'validating'`；`cancelOfficialLoginSession` 保持返回 `post(...)`（错误对象需携带 status/error_code——按现有 `post` 封装的错误形态取值，若封装不透出 status，则解析 `error.message` 中的 `login_validating` 关键字，测试按同一口径 mock）。
- `AccountList.tsx`：
  - 新 `qrStatus` 值 `'saving'`（QRStatus 联合类型 L76 附近加），`applyInteractiveOfficialStatus`：`validating/persisting/restarting_listener` → `setQrStatus('saving')`、`setQrCodeUrl('')`、`setQrMessage(status.message || '已扫到，正在验证并保存登录态（约 10–30 秒），请不要关闭')`；`preparing/waiting_user` 维持原逻辑。密码/短信轮询白名单（L2090-2097）加 `'validating'`。
  - 渲染层：`qrStatus === 'saving'` 时显示 spinner + 文案，隐藏二维码与「重新扫码」（或 disabled），「返回扫码方式」`returnToQRChooser` 的 confirmDialog 文案改为「正在保存本次扫码的登录态，返回将丢失它。是否继续？」。
  - `closeAddModal`：若 `qrStatus === 'saving'` → 不调 `cancelActiveOfficialSession()`，改为只关弹窗、**保留** `officialPollingRef` 直到终态（终态到达时 `finishAddFlow()` 清理）。其余状态不变。
  - `cancelActiveOfficialSession`：捕获 409 `login_validating` → 不清 `activeOfficialSessionRef`，`setQrStatus('saving')`，重新 `startInteractiveOfficialPolling(sessionId, 'qr', flowGeneration)`，返回一个新的哨兵值 `'validating'`；`startBrowserQRLogin`/`startApiQRLogin`/切换方式处对该哨兵直接 `return`（不开新会话）。
- `ACTIVE_API_QR_STATES` 等只涉及 API 二维码路径的集合不动。

### 步骤 4.3 绿 + 门禁

`cd frontend && npx vitest run components/AccountList.test.tsx && npx tsc --noEmit && npm run build`（单文件 vitest，勿跑全量）。

---

## 任务 5 · 全量门禁（本地）

- `PYTHONPATH=. .venv/bin/pytest -q tests/` 期望 **1447 + 新增用例（任务 1 两条、任务 2 三条、任务 3 一条）全绿、skipped 0**；`ruff check official_login_sessions.py utils/xianyu_official_login.py reply_server.py tests/test_official_login_session_coordinator.py tests/test_xianyu_official_login.py tests/test_official_login_routes.py`；`git diff --check`。
- **反向验证**：把 `_complete_validated_session` 的 rescued 分支注释掉 → 恰 1 红（`..._persisted_even_after_cancel`）；把 `_monitor_login` 的 `validating` 改回 `waiting_user` → 恰 1 红（`test_cancel_is_refused_once_login_result_is_being_validated`）；还原后绿。
- 路由数不变（cancel 路由只是改返回码，无新增路径），`tests/test_application_architecture.py` 与 openapi 快照应不受影响；若 409 响应模型让 openapi 快照变动，按既有「登记常量同步」惯例在 BLOCKED.md 记录等裁决。

---

## 任务 6 · 部署（**需用户单独放行**）

- 发布物：`official_login_sessions.py`、`utils/xianyu_official_login.py`（两文件工作区干净，直接上）；`reply_server.py` = **容器内生产版 + 仅任务 3 hunk**（`docker cp` 提取 → `patch -F0` → `diff` 逐行核对 → py_compile）；static 整代 = 「工作区 −（并行前端在制品）」的干净构建法（08-30 ikdp/09-02 faq 系列惯例：先证明去掉本任务改动的构建与线上入口 JS 逐字节相同，再叠加本任务构建）。
- 派生镜像 `FROM <当时运行镜像>` + COPY 上述文件；容器内行为门禁：① `python -c` 装配协调器，模拟 `validating` 态 cancel 返回 False；② 反向：基底镜像同脚本 cancel 返回 True。
- 发布后：`/health/ready` + 迁移号不变（无迁移）、双公网 ready、入口 JS sha 一致、启动窗口 Traceback=0、账号心跳恢复；**真人金丝雀** = 下一次任一账号重扫：日志应出现 `validating` 状态、无「交接失败」，UI 在扫码后 1–2 秒内切到「已扫到，正在保存」。
- 回滚脚本照模板 `rollback-app-a-<tag>.sh --execute`；DB 无变更，只切镜像。

---

## 验收标准

1. 本地 pytest 全绿（基线 + 新增），vitest 定向 + tsc + build 绿，两项反向验证红→绿。
2. 语义锁死：`validating/persisting/restarting_listener` 不可被用户 cancel；已取消但验证成功的**已有账号**登录态被保存并置 `success/validated_after_cancel`；**新账号**在取消后仍被丢弃（不悄悄创建账号）；交接失败日志带异常文本。
3. 前端：扫码被检测到后二维码消失、出现「已扫到，正在保存」，关弹窗不取消保存中的会话；cancel 遇 409 不开新会话。
4. 部署后首个真人重扫零「交接失败」。

## 风险与边界

- `validating` 期间用户无法主动中止：探测预算最长约 25s + 冷隧道退避 1s，且仍受会话 TTL（900s）兜底，可接受。若探测判 `verification_required`（滑块），worker 会 emit `verification_required` 回到可取消态，不会卡死。
- rescued 分支只保存**已有账号**（按 owner+unb 反查），杜绝「用户取消后系统悄悄多出一个账号」。
- 不改 `_promote_profile`、不改 L3 建档验证（`_schedule_l3_memory_verification`）——那是另一份计划（`2026-09-03-l3-quick-entry-diagnosis.md`）。
- `reply_server.py` 与前端文件带并行在制品，发布必须走干净文件口径；本地测试在整棵工作树上跑即可。

## 回滚

- 代码：本计划改动全部在工作树未提交，`git checkout -- <文件>` 即回（`reply_server.py`/前端文件含并行改动，回滚时只还原本计划 hunk，勿整文件 checkout）。
- 生产：回滚脚本切回基底镜像；无 DB/迁移变更。
