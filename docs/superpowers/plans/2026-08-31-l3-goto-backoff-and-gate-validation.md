# L3 建档导航退避重试 + 已修 mtop 闸门验证（方案 C）实现计划

> **面向 AI 代理的工作者：** 用 `.cursor/skills/executing-plans/SKILL.md` 逐任务实现，每个代码任务用 `.cursor/skills/test-driven-development/SKILL.md` 的红-绿节奏。
> **本机硬约束（项目记忆 2026-08-25 过载事故）：** 生产与开发共用这台 Mac 且公网走本机 cloudflared 隧道；后端可跑全量 `pytest -q tests --ignore=outputs`，开跑前先 `uptime`。本计划纯后端，不碰前端。
> **提交策略：** 共享工作树在分支 `fix/session-refresh-misjudge-and-proxy-coverage` 上带大量并行会话未提交改动。本计划涉改文件 `utils/xianyu_l3_memory.py`、`tests/test_xianyu_l3_memory.py` 当前干净、无并行改动；**commit 步骤暂缓**，交付物留工作树，由用户统一决定提交归属。

**决策依据（2026-08-31 18:24 用户决策卡拍板 q1=c）：** 不追免密信任（服务端黑盒、寻艺/小梅建不成、小梅信任 ~2h 被收回）；改为 ① 修次级 bug（建档导航被冷隧道超时打断）+ ② 验证已修的 H4 残留剔除闸门。**本方案明确不解决「寻艺/小梅自动续」的用户终极目标**——那条路的唯一已验证解是账密续期（另议）。

**目标：**
1. 让 L3 建档/免密续签的浏览器页面导航（`_safe_goto`）在青果冷隧道首连超时时能退避重试，而不是一次超时就放弃、导致会话收不全（今日 18:07 寻艺「打开页面超时」、小梅「缺 cookie2」两次实测均栽在这）。
2. 用「确定的手段」把已上线但从未实弹跑过的 H4 残留剔除闸门验证到位：已有单测复核 + chen 档案隔离实弹尝试 + 诚实更新 `BLOCKED.md`。

**架构：** `_safe_goto`（`utils/xianyu_l3_memory.py` L682-690）现在是「单次 `goto(timeout=15000)`，异常仅 debug 记录后继续」。改为「最多 3 次尝试、每次重试前退避 0.5s，仍永不 raise、最终失败保持原「继续等待」语义」——与今晨 `xianyu_session_probe`/`browser_runtime.probe_proxy_egress` 的退避语义一致，形成第三处同款保护。

**技术栈：** Python 3 + Playwright(page.goto) + unittest（pytest 驱动）；生产部署 = 叠层小镜像（`FROM probe-backoff-20260831-1216` + COPY 一个 utils 文件）。

---

## 背景事实（写计划时已核实，工作者不必重查）

- `_safe_goto` 是 `@staticmethod`，签名 `(page, url) -> None`，`time` 模块顶部已导入（`_wait` 在用）。它被 `_run_browser_session` 调用 2~3 次（home、/bought、验证时再 reload home），每次超时都只 `logger.debug("L3 打开页面超时，继续等待")` 就往下走 → 页面没加载好，后续 `_collect_relevant_cookies` 收不到 cookie2 → 建档/续签失败。
- 冷隧道指纹与 probe 一致：首连被青果空闲掐断、重试即通。退避语义直接复用今晨 probe 的常量口径（3 次 / 0.5s）。
- 最坏新增耗时：仅在导航连续失败时，每个 goto 最多 +1.0s（两次退避）+ 额外两次 15s 超时等待；正常路径（首次即通）零新增。worst-case 需在计划里如实标注（见任务 1 注记）。
- **H4 残留剔除闸门已上线且有单测**：`XianyuAutoAsync._update_cookies_and_restart`（L2687-2830）换代剔除 `SESSION_BOUND_RESIDUE_COOKIE_NAMES`（L2767-2782）+ 交接门禁（L2804-2830, 2929-3056）随 `merge-residue-strip-20260830-1928` 上线，今晨 probe-backoff 层叠加后仍在线。单测在 `tests/test_l3_handover_guard.py`：`test_rotation_strips_stale_session_bound_residue`、`test_no_rotation_keeps_existing_merge_semantics`、`test_incoming_fresh_residue_value_is_preserved` —— 换代剔除逻辑本身已被确定性覆盖。
- **实弹缺口**：真实续签（真点「快速进入」换发新 cookie2 → merged jar 过 mtop 探测 + WS 交接门禁）从未在活号上跑通过一次，因为没有活的免密信任。chen 是唯一候选（l3mem=1、`.l3_ready` 08-29 19:55），但其信任大概率已死。
- 云端访问：`ssh -F '/Users/mac/Library/Application Support/AppSuiteCloudDesktopCandidate/ssh-config' app-suite-candidate` → 容器 `app-a-cloud-app-a-1`；DB 只读一律 `file:...?mode=ro`；隔离实验用独立 `docker exec` 进程 + `-e DISPLAY=:99`，不写库、不交接。

---

## 任务 1 · `_safe_goto` 退避重试（TDD，纯本地）

**文件：** 修改 `utils/xianyu_l3_memory.py`、`tests/test_xianyu_l3_memory.py`

### 步骤 1.1 先读测试基线（不改）
先读 `tests/test_xianyu_l3_memory.py` 里 page/mock 的既有写法（`test_seed_verification_*` 用的假 page/context），确定用什么假对象喂 `_safe_goto`，以及模块级 `time.sleep` 的 patch 路径 `utils.xianyu_l3_memory.time.sleep`。

### 步骤 1.2 新增三个测试（先红）
在 `tests/test_xianyu_l3_memory.py` 增（用一个带脚本化 `goto` 的假 page，`goto` 依次抛异常/成功）：
- `test_safe_goto_retries_then_succeeds`：`goto` 抛 2 次超时后第 3 次成功 → 断言 `goto` 调用 3 次、`time.sleep` 恰好 `[call(0.5), call(0.5)]`、`_safe_goto` 不抛异常。
- `test_safe_goto_gives_up_after_max_attempts`：`goto` 三次全抛 → 断言 `goto` 调用 3 次、`sleep` 两次、返回 None 不抛、走到最终 debug 分支。
- `test_safe_goto_first_try_no_sleep`：`goto` 首次即成功 → 断言 `goto` 1 次、`sleep` 0 次。
（三个都用 `with patch("utils.xianyu_l3_memory.time.sleep")` 防真睡。）

### 步骤 1.3 实现（转绿）
模块顶部（靠近其它 L3 常量）加：
```python
_L3_GOTO_ATTEMPTS = 3
_L3_GOTO_RETRY_BACKOFF_SECONDS = 0.5
_L3_GOTO_TIMEOUT_MS = 15000
```
把 `_safe_goto` 改为循环：
```python
@staticmethod
def _safe_goto(page: Any, url: str) -> None:
    goto = getattr(page, "goto", None)
    if not callable(goto):
        return
    for attempt in range(1, _L3_GOTO_ATTEMPTS + 1):
        try:
            goto(url, wait_until="domcontentloaded", timeout=_L3_GOTO_TIMEOUT_MS)
            return
        except Exception:
            if attempt >= _L3_GOTO_ATTEMPTS:
                logger.debug("L3 打开页面超时（已重试 {} 次），继续等待: {}", attempt - 1, url)
                return
            time.sleep(_L3_GOTO_RETRY_BACKOFF_SECONDS)
```
**注记（worst-case）：** 3 次 × 15s 超时 = 单个 goto 最坏 ~45s；一次建档 3 个 goto 全超时最坏 ~2.5 分钟。冷隧道正常是「首次失败→重试即通」，成功路径仅 +0.5s。若担心 worst-case，可把重试的 `timeout` 缩短（如重试用 8000ms）——留待步骤执行时按实测决定，不擅自扩大改动。

### 步骤 1.4 验证
`.venv/bin/python -m pytest tests/test_xianyu_l3_memory.py -q`（全绿）。

---

## 任务 2 · H4 残留剔除闸门验证（确定手段 + 隔离实弹尝试）

### 步骤 2.1 复核既有单测（确定性验证，无改动或补强）
`.venv/bin/python -m pytest tests/test_l3_handover_guard.py -q` 确认三个残留剔除用例 + 交接门禁用例全绿。若发现「merged jar 过 mtop 探测」这一段缺集成覆盖，补一个用 stub probe 的集成测试（喂「新 cookie2 + 旧 csg/siv20」→ 断言剔除后 jar 交给探测的形状正确）；若已覆盖则只记录、不硬加。

### 步骤 2.2 chen 档案隔离实弹尝试（只读姿势，判断信任是否还活着）
云端独立进程跑 `passwordless_refresh(chen_unb, chen_cookie, proxy=chen_proxy)`（**不写库、不交接、不 CAS**，同 Phase 1 安全姿势），看返回：
- `succeeded / quick_entry` 点通并换发新 cookie2 → chen 信任仍活 → 记录为「H4 上游可达」，可据此评估是否进一步做步骤 2.3 的真·闸门实弹。
- `fast_entry_unavailable` → chen 信任已死 → 如实记录「全系统无活信任，闸门 live 实弹暂不可得」。
- 前后核 chen 心跳无损。

### 步骤 2.3 （条件触发·高风险，需单独确认）真·闸门 live 实弹
**仅当** 步骤 2.2 显示 chen 信任仍活、**且用户单独点头**（rule #4 高风险写操作逐项确认）才做：经手动免密续签接口在活的 chen 监听上触发一次真实续签，让 merged jar 真正过 `_update_cookies_and_restart` 的 mtop 探测 + WS 交接门禁。有交接门禁兜底（失败保留旧会话不掉线）。这一步能给出 H4 的端到端实弹判决；不满足条件则跳过，不强做。

### 步骤 2.4 更新 BLOCKED.md（诚实收口）
把 L3 条目更新为准确现状：H4 合并污染根因已定位 + 已修 + 已上线 + 单测覆盖；仅「live 端到端实弹」因无活信任待条件满足；上游真障碍 = passport 服务端不发/短命免密信任（非代码可修）。

---

## 任务 3 · 收口

`uptime` → `.venv/bin/ruff check utils/xianyu_l3_memory.py tests/test_xianyu_l3_memory.py` → 全量 `.venv/bin/python -m pytest -q tests --ignore=outputs`（并行会话无关红只记录不越界修）→ `ReadLints` 两文件零报错。

---

## 任务 4 · 部署 app-a（叠层镜像，仅改一个文件）

照 `pb-deploy.sh` 同款模板：`FROM xianyu-ai-manager:probe-backoff-20260831-1216` + COPY `utils/xianyu_l3_memory.py`；DB 快照 → 新镜像 tag `l3-goto-backoff-20260831-<HHMM>` → manifest 原子替换 → compose --wait 原子换容器 → 容器内门禁（`_L3_GOTO_ATTEMPTS==3` 且 `_L3_GOTO_RETRY_BACKOFF_SECONDS==0.5` 运行时断言 + `py_compile` + 既有回归 grep 全过）→ 落 `rollback-app-a-l3-goto-backoff.sh`（回滚到 probe-backoff-20260831-1216）。部署后核验：healthy / restarts=0 / /health 200 / migration 不变 / Traceback=0 / 四账号 WS 心跳正常。
**这是本方案唯一的高风险写操作，需用户在计划确认时明确放行。**

---

## 影响面与风险

- 仅改 `utils/xianyu_l3_memory.py` 一个生产文件 + 其测试；无迁移、无接口变更、无前端、无 DB 写。
- 正常路径零新增开销；仅冷隧道导航失败时增加退避+重试耗时（worst-case 已在任务 1 标注，可按需缩短重试 timeout）。
- 任务 2.2 隔离实弹为只读安全姿势（Phase 1 已两度实证无损）；2.3 真·闸门实弹为高风险、条件触发、需单独确认。
- 部署为滚动换容器数秒 WS 重连（既有部署常态，不影响发货）；失败自动回滚 + 一键回滚脚本兜底。
