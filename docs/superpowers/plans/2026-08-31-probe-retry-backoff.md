# 探测冷隧道退避重试（两处）实现计划

> **面向 AI 代理的工作者：** 用 `.cursor/skills/executing-plans/SKILL.md` 逐任务实现本计划，每个任务用 `.cursor/skills/test-driven-development/SKILL.md` 的红-绿节奏。
> **本机硬约束（项目记忆 2026-08-25 过载事故）：** 生产与开发共用这台 Mac 且公网走本机 cloudflared 隧道；后端可跑全量 `pytest -q tests --ignore=outputs`，开跑前先 `uptime` 看负载。本计划纯后端，不碰前端。
> **提交策略：** 共享工作树在分支 `fix/session-refresh-misjudge-and-proxy-coverage` 上带大量并行会话未提交改动（reply_server.py / db_manager.py / frontend 等）。本计划四个涉改文件（`utils/xianyu_session_probe.py`、`utils/browser_runtime.py`、`tests/test_xianyu_session_probe.py`、`tests/test_browser_runtime.py`）当前全部干净、无并行改动，**commit 步骤暂缓执行**，交付物留工作树，由用户统一决定提交归属。

**目标：** 消灭「青果隧道空闲掐首连 + 重试无间隔」造成的探测失败（08-30 全天 116 次失败中 103 次 <1s 冷隧道指纹；代理号失败率 17%~65%，直连号 0%），把黄条压到接近 0。

**架构：** 两处同修，同一语义。① `utils/xianyu_session_probe.py`：传输层重试从「2 次背靠背」改为「最多 3 次、每次重试前退避 0.5s」（sync 用 `time.sleep`，async 用 `asyncio.sleep`）；超时仍不重试（保持既有语义，避免 25s 预算翻倍）。② `utils/browser_runtime.probe_proxy_egress`：从「单次尝试、任何异常立即返回」改为「传输类瞬时错误最多 3 次、退避 0.5s；超时与非传输异常仍单次立即返回」——修掉 L3 保活/手动免密续签被冷隧道误判 `proxy_unhealthy` 空跳一轮的坑（08-30 17:02 实际发生过）。

**技术栈：** Python 3 + httpx + unittest（pytest 驱动）；生产部署 = 叠层小镜像（`FROM 现役镜像` + COPY 两个 utils 文件）。

**决策依据（2026-08-31 00:41 用户决策卡拍板 q1a + q2a）：** 两处都补退避重试；代理策略维持共享隧道不动。生产手工验证：冷隧道首连失败后间隔 2s 重试，5 连全通（每次 0.38s）。

---

## 背景事实（写计划时已核实，工作者不必重查）

- httpx 异常层级：`TransportError` 下分 `TimeoutException`（ConnectTimeout/ReadTimeout…）、`NetworkError`（ConnectError/ReadError…）、`ProxyError`、`ProtocolError`（含 RemoteProtocolError）。现有 `_TRANSPORT_RETRYABLE_ERRORS = (NetworkError, ProxyError, RemoteProtocolError)` 不含超时——本计划保持不变，只加退避和次数。
- 冷隧道指纹：CONNECT 阶段 `ReadError`，0.15~0.31s 内失败；两次背靠背重试合计中位 0.15s = 同一瞬间双双被掐。
- `probe_message_session_sync/async`（L497-573）已有换新连接重试循环（每次 attempt 都新建 client），只缺退避。
- `probe_proxy_egress`（browser_runtime.py L186-229）零重试；调用方：L3 保活门禁、手动免密续签门禁、前端「测试代理」按钮。该函数契约 = 永不 raise，返回 dict。
- `browser_runtime.py` 顶部**没有** `import time`，httpx 是函数内延迟 import——退避常量放模块顶，重试异常元组放函数内（httpx 名字仅函数内可见）。
- 最坏新增耗时：仅在传输类错误连续出现时 +1.0s（两次退避）；正常路径零开销。与决策卡承诺一致（"单次探测最坏多花 1 秒"）。
- 既有测试基线：`tests/test_xianyu_session_probe.py` 的 `test_*_retries_transport_errors_at_most_once`（断言 2 个 client）在改 `_TRANSPORT_ATTEMPTS=3` 后必红，须同步改写；`tests/test_browser_runtime.py` 四个 egress 用例语义均不受破坏（SOCKS 前置返回 / 未配置前置返回 / 首连成功 / RuntimeError 非传输类不重试）。

---

## 任务 1 · 消息 Token 探测退避（sync + async）

**文件：** 修改 `utils/xianyu_session_probe.py`、`tests/test_xianyu_session_probe.py`

### 步骤 1.1 改写既有「最多重试一次」测试为「最多重试两次」，并新增退避断言（先红）

`tests/test_xianyu_session_probe.py` 顶部 import 增加：

```python
from unittest.mock import call, patch
```

把 `test_sync_probe_retries_transport_errors_at_most_once` 整个替换为：

```python
    def test_sync_probe_retries_transport_errors_at_most_twice(self):
        for errors in (
            (httpx.ReadError("synthetic drop"), httpx.ConnectError("synthetic refuse"),
             httpx.ReadError("synthetic drop again")),
            (httpx.ProxyError("synthetic proxy"), httpx.RemoteProtocolError("synthetic eof"),
             httpx.ProxyError("synthetic proxy again")),
        ):
            with self.subTest(first=type(errors[0]).__name__):
                factory = ScriptedClientFactory(
                    ScriptedSyncClient, [[errors[0]], [errors[1]], [errors[2]]]
                )

                with patch("utils.xianyu_session_probe.time.sleep") as fake_sleep:
                    result = probe_message_session_sync(
                        "unb=9988; cookie2=old; _m_h5_tk=stale-token_1000000000000",
                        "Mozilla/5.0 Synthetic Chrome/150.0.0.0 Safari/537.36",
                        client_factory=factory,
                    )

                self.assertEqual(result.status, PROBE_RETRYABLE_ERROR)
                self.assertEqual(result.error_code, "token_probe_exception")
                self.assertEqual(len(factory.clients), 3)
                self.assertEqual(fake_sleep.call_args_list, [call(0.5), call(0.5)])
```

`test_sync_probe_retries_a_dropped_connection_on_a_fresh_client` 保持脚本不变，但把 `probe_message_session_sync(...)` 调用包进 `with patch("utils.xianyu_session_probe.time.sleep") as fake_sleep:`，末尾追加断言 `self.assertEqual(fake_sleep.call_args_list, [call(0.5)])`（既证退避发生，又让测试不真睡）。

`test_sync_probe_does_not_retry_timeouts_or_unexpected_errors` 同样包 patch，末尾追加 `fake_sleep.assert_not_called()`。

### 步骤 1.2 async 侧同构改写（先红）

`test_async_probe_retries_transport_errors_at_most_once` 整个替换为：

```python
    async def test_async_probe_retries_transport_errors_at_most_twice(self):
        factory = ScriptedClientFactory(
            ScriptedAsyncClient,
            [[httpx.ReadError("synthetic drop")],
             [httpx.ConnectError("synthetic refuse")],
             [httpx.ReadError("synthetic drop again")]],
        )

        with patch("utils.xianyu_session_probe.asyncio.sleep") as fake_sleep:
            result = await probe_message_session_async(
                "unb=9988; cookie2=old; _m_h5_tk=stale-token_1000000000000",
                "Mozilla/5.0 Synthetic Chrome/150.0.0.0 Safari/537.36",
                client_factory=factory,
            )

        self.assertEqual(result.status, PROBE_RETRYABLE_ERROR)
        self.assertEqual(result.error_code, "token_probe_exception")
        self.assertEqual(len(factory.clients), 3)
        self.assertEqual(fake_sleep.call_args_list, [call(0.5), call(0.5)])
```

（`patch` 对 async 函数自动给 `AsyncMock`，await 不会真睡。）
`test_async_probe_retries_a_dropped_connection_on_a_fresh_client` 与 `test_async_probe_does_not_retry_timeouts` 照 sync 侧同样包 patch + 追加断言（前者 `[call(0.5)]`，后者 `assert_not_called`）。

### 步骤 1.3 跑测试确认红

```bash
cd /Users/mac/Documents/咸鱼监控台 && python -m pytest tests/test_xianyu_session_probe.py -q
```

预期：`at_most_twice` 两个用例失败（现实现只建 2 个 client、零 sleep），其余全绿。

### 步骤 1.4 实现（最少改动）

`utils/xianyu_session_probe.py`：

a) import 块（`from __future__ import annotations` 之后）加一行 `import asyncio`（放 `import os` 之前，保持字母序）。

b) 常量区（现 L67-74）改为：

```python
# 隧道代理空闲一段时间后会掐掉下一个 CONNECT，换新连接重试即通；但背靠背重试会与
# 首次尝试一起落进隧道刚被掐的同一瞬间（生产失败中位 0.15s = 两次合计），重试前必须
# 退避片刻。超时不在此列——它已经烧掉整个 timeout 预算，重试只会让探测翻倍卡住。
_TRANSPORT_RETRYABLE_ERRORS = (
    httpx.NetworkError,
    httpx.ProxyError,
    httpx.RemoteProtocolError,
)
_TRANSPORT_ATTEMPTS = 3
_TRANSPORT_RETRY_BACKOFF_SECONDS = 0.5
```

c) `probe_message_session_sync` 重试分支（现 L515-517）：

```python
        except _TRANSPORT_RETRYABLE_ERRORS:
            if attempt + 1 >= _TRANSPORT_ATTEMPTS:
                break
            time.sleep(_TRANSPORT_RETRY_BACKOFF_SECONDS)
```

d) `probe_message_session_async` 重试分支（现 L563-565）：

```python
        except _TRANSPORT_RETRYABLE_ERRORS:
            if attempt + 1 >= _TRANSPORT_ATTEMPTS:
                break
            await asyncio.sleep(_TRANSPORT_RETRY_BACKOFF_SECONDS)
```

其余（`except Exception: break`、超时不入重试列表、每次 attempt 新建 client）一律不动。

### 步骤 1.5 跑测试确认绿

```bash
python -m pytest tests/test_xianyu_session_probe.py -q
```

预期：全绿，0 failed。

---

## 任务 2 · 代理出口预检退避（probe_proxy_egress）

**文件：** 修改 `utils/browser_runtime.py`、`tests/test_browser_runtime.py`

### 步骤 2.1 新增测试（先红）

`tests/test_browser_runtime.py` 顶部 import 增加 `import httpx`，并在 `from unittest.mock import ...` 行补 `call`（现有 patch/MagicMock 保留）。类内追加三个用例：

```python
    def test_probe_egress_retries_cold_tunnel_drop_with_backoff(self):
        ok_client = MagicMock()
        ok_client.__enter__.return_value.get.return_value = MagicMock(text="当前 IP：203.0.113.7")
        with patch("httpx.Client", side_effect=[httpx.ReadError("synthetic idle tunnel drop"), ok_client]) as fake_client, \
             patch("utils.browser_runtime.time.sleep") as fake_sleep:
            result = probe_proxy_egress("http://u:p@h:9", ip_echo_url="https://echo.test")
        self.assertTrue(result["ok"])
        self.assertEqual(result["ip"], "203.0.113.7")
        self.assertEqual(fake_client.call_count, 2)
        self.assertEqual(fake_sleep.call_args_list, [call(0.5)])

    def test_probe_egress_gives_up_after_three_transport_attempts(self):
        with patch("httpx.Client", side_effect=httpx.ReadError("synthetic drop")) as fake_client, \
             patch("utils.browser_runtime.time.sleep") as fake_sleep:
            result = probe_proxy_egress("http://u:p@h:9", ip_echo_url="https://echo.test")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"], "ReadError")
        self.assertEqual(fake_client.call_count, 3)
        self.assertEqual(fake_sleep.call_count, 2)

    def test_probe_egress_does_not_retry_timeouts_or_unexpected_errors(self):
        for error in (httpx.ReadTimeout("synthetic timeout"), RuntimeError("boom")):
            with self.subTest(error=type(error).__name__):
                with patch("httpx.Client", side_effect=error) as fake_client, \
                     patch("utils.browser_runtime.time.sleep") as fake_sleep:
                    result = probe_proxy_egress("http://u:p@h:9", ip_echo_url="https://echo.test")
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "error")
                self.assertEqual(fake_client.call_count, 1)
                fake_sleep.assert_not_called()
```

### 步骤 2.2 跑测试确认红

```bash
python -m pytest tests/test_browser_runtime.py -q
```

预期：新增 3 个用例中前两个失败（现实现单次尝试）；`does_not_retry` 里 ReadTimeout 子用例失败原因是 patch 目标 `utils.browser_runtime.time` 不存在（AttributeError）——这也是「先红」的一部分，实现补上 `import time` 后即消。

### 步骤 2.3 实现

`utils/browser_runtime.py`：

a) 顶部 import 块 `import re` 之后加 `import time`。

b) 模块常量区（`_DEFAULT_IP_ECHO_URL` 之后）追加：

```python
# 与 xianyu_session_probe 同语义：隧道空闲后掐首个 CONNECT 属瞬时故障，退避后换新
# 连接重试即通；超时不重试，避免把 timeout 预算翻倍。
_EGRESS_PROBE_ATTEMPTS = 3
_EGRESS_RETRY_BACKOFF_SECONDS = 0.5
```

c) `probe_proxy_egress` 的 `try:` 起（现 L220-228）整段替换为：

```python
    transport_retryable = (httpx.NetworkError, httpx.ProxyError, httpx.RemoteProtocolError)
    last_error = ""
    for attempt in range(_EGRESS_PROBE_ATTEMPTS):
        try:
            with httpx.Client(timeout=timeout, proxy=proxy_url, follow_redirects=True) as client:
                response = client.get(echo)
            ip = _extract_ip(response.text)
            if ip:
                return {"ok": True, "ip": ip, "status": "ok", "error": ""}
            return {"ok": False, "ip": "", "status": "no_ip", "error": response.text.strip()[:200]}
        except transport_retryable as exc:
            last_error = type(exc).__name__
            if attempt + 1 < _EGRESS_PROBE_ATTEMPTS:
                time.sleep(_EGRESS_RETRY_BACKOFF_SECONDS)
        except Exception as exc:  # noqa: BLE001 - self-check must never raise into launch path
            return {"ok": False, "ip": "", "status": "error", "error": type(exc).__name__}
    return {"ok": False, "ip": "", "status": "error", "error": last_error}
```

（超时属 `TimeoutException`，不在 `transport_retryable` 内，落入 `except Exception` 单次立即返回——语义与消息探测一致；函数「永不 raise」契约不变。）

### 步骤 2.4 跑测试确认绿

```bash
python -m pytest tests/test_browser_runtime.py -q
```

预期：全绿（含既有 4 个 egress 用例）。

---

## 任务 3 · 全量回归 + lint 收口

```bash
uptime   # 负载正常再跑
python -m pytest -q tests --ignore=outputs
ruff check utils/xianyu_session_probe.py utils/browser_runtime.py tests/test_xianyu_session_probe.py tests/test_browser_runtime.py
```

预期：ruff 0 报错；pytest 中**本计划四文件相关用例必须全绿**。注意：工作树带并行会话未提交改动（reply_server / db_manager / l3 等），若全量出现**与本计划无关**的红，如实记录文件与用例名、不越界修复，以定向四文件绿为收口标准。

---

## 任务 4 · 生产部署 app-a（叠层镜像，需用户放行后执行）

沿用既有模式（模板 = 上一发 `incoming/no-false-l3-20260830/nfl-deploy.sh` 系列）：

1. SSH `ssh -F '/Users/mac/Library/Application Support/AppSuiteCloudDesktopCandidate/ssh-config' app-suite-candidate`；先核实现役镜像：读 `/opt/app-suite-cloud/releases/cutover-20260827/manifest.env` + `docker ps`（预期 `merge-residue-strip-20260830-1928`，以现场为准；若有变化以 manifest 为基线）。
2. staging 上传 `utils/xianyu_session_probe.py` + `utils/browser_runtime.py` 至 `/opt/app-suite-cloud/incoming/probe-backoff-20260831/`；Dockerfile：`FROM <现役镜像>` + `COPY xianyu_session_probe.py browser_runtime.py /app/utils/`。
3. 部署脚本 `pb-deploy.sh` 照模板全套：基线镜像 md5 卡位 → 部署前 DB 快照（`docker exec -i` sqlite3 `.backup`，牢记 -i 教训）→ build 新镜像 `xianyu-ai-manager:probe-backoff-20260831-HHMM` → manifest.env 备份+原子替换 → SingletonLock 归档 → `compose up --wait` 原子换容器 → 门禁 → 失败 trap 自动回滚。
4. 门禁（容器内实跑，正反双测）：`python -c` 断言 `xianyu_session_probe._TRANSPORT_ATTEMPTS == 3`、`_TRANSPORT_RETRY_BACKOFF_SECONDS == 0.5`、`browser_runtime._EGRESS_PROBE_ATTEMPTS == 3`；AST 确认 sync 分支含 `time.sleep`、async 分支含 `asyncio.sleep`、egress 函数含重试 for 循环；沿用上一发既有修复回归 grep 清单防丢。
5. 验证：容器 healthy、restarts=0、`/health` 200、迁移版本不变、启动后 Traceback=0、3 分钟内心跳正常；写回滚脚本 `rollback-app-a-probe-backoff.sh`（回退到部署前镜像）。
6. 部署后观察（当天晚些）：重跑失败分桶统计（probe_timing 脚本按账号统计 `<1s(冷隧道)` 桶），验收标准 = 代理号 <1s 冷隧道失败趋近 0、整体失败率从 17%~65% 显著下降；同时确认 L3 保活无 `proxy_unhealthy` 空跳。

**风险与回滚：** 只改两个纯函数文件，无迁移、无接口变更、无前端；滚动换容器期间 WebSocket 断开数秒属既有部署常态（重连自动恢复），不影响已建立的发货流程；任何门禁失败自动回滚 + 手动脚本兜底。

---

## 自检（writing-plans §自检）

- 规格覆盖：q1a 两处退避（任务 1、2）✓；TDD（各任务先红后绿）✓；构建部署 app-a（任务 4）✓；滚动重启不影响发货（任务 4 风险节）✓。
- 占位符扫描：无 TODO/待定；所有测试与实现均给出完整代码。
- 类型一致性：常量名 `_TRANSPORT_RETRY_BACKOFF_SECONDS` / `_EGRESS_PROBE_ATTEMPTS` / `_EGRESS_RETRY_BACKOFF_SECONDS` 在任务 1.4 / 2.3 定义、任务 4 门禁引用，一致。
