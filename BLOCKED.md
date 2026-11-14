# 外部门禁

## 法国鱼登录强提醒：平台闭环完成，运营商语音实收待手机证据（2026-10-01）

代码、生产发布、飞书、Flashduty、0／2／5 分钟有限升级与 `Critical → Ok` 合成闭环均已完成；当前事件 `closed`，法国鱼会话 `success`，没有应用侧发布阻塞。平台能够证明故障进入两个语音升级时间窗，但不能证明运营商让手机实际响铃、未被系统拦截或已接通；最终实收仍需查看目标手机通话记录。没有该记录时只能写“升级链路已执行”，不能写“电话已送达”。证据见 `outputs/france-alert-channel-bind-20261001/verification-record.md` 与 `neat-closeout-live-verification.json`。

后续把同一能力扩展到其他账号前，仍需把账号启用范围从法国鱼专属身份配置改为通用配置驱动；在此之前新增账号仍可能需要一轮受控代码发布。微信仅为可选补充，没有明确凭据时不创建占位渠道。

## 发货与AI持久恢复：上线后的外部观察边界（2026-09-16）

代码/持久队列、真实依赖验证和原子部署已完成，不再列作待发布。04:29 UTC只读取样仍有3个账号需要持有人重新登录；有效期内未提交任务可恢复，过期、旧代次、策略关闭或未知/部分发送不会无条件补发。自然流量9笔成功不是全场景语义或P95保证；未放行的额度/资格修复保持独立，正式模型调用预算30/30。证据见`outputs/delivery-ai-reliability-20260916/completion-20260916/verification-record.md`；不清理旧卡单、不代买家确认、不重发未知消息。

## 历史固定回复阶段：自然事件证据未补齐，当前法国鱼配置已变化（2026-09-17）

小小杂货铺的链接替换曾于 9 月 16 日执行并独立回读；其当前配置仍需现场单独确认。法国鱼在 9 月 17 日曾加入固定回复白名单并关闭 AI，但 2026-10-01 新鲜生产回读已确认其默认回复关闭、AI 开启、`reply_once=0`、关键词 5 条，因此旧固定回复状态与脚本只属于历史，不能作为当前开放项或恢复目标。

历史上未闭合的是固定回复的真实平台事件分类：小小杂货铺仍缺待付款事件单独分类证据，法国鱼当时也没有首笔新入站／订单提醒自然样本。该缺口只约束历史固定回复效果，不应覆盖当前法国鱼登录强提醒和 AI 配置；程序测试、健康探针或登录刷新 `success` 仍不能补作真实买家消息送达证据。历史来源见 `outputs/france-unified-reply-20260916/verification-record.md` 及其 Neat Freak 收尾。

## 网页扫码核心修复：已激活，真人扫码待验收（2026-09-15）

- 用户明确允许一次应用重载，02:29 UTC已仅重建app-a一次，运行/manifest均为`qr-login-atomic-20260915T015834Z-full`，QR哈希与修复候选相同。前端此前已原子上线。不存在继续等待后端激活授权的门禁。
- 双公网ready、前端资源哈希、7账号WebSocket重连及正常心跳响应通过；环境/数据卷/10账号相关配置/迁移1403及其他服务保持。3个原需人工登录的账号状态保持；新进程启动是本次授权重载的预期结果。没有第二次重载或现网回退。
- 剩余为账号持有人刷新网页、重新生成二维码并完成真实扫码验收。旧扫码会话不继续使用。代码测试和部署不能代替手机扫码，官方验证要求仍保留。详见`outputs/qr-login-activation-20260915/verification-record.md`。
- 03:41 UTC收尾核验同一QR full进程、运行文件/配置/迁移与双公网正常；会话聚合现为8 success/2 manual_reauth_required，未据此代验真人扫码。Neat Freak当前入口不可读；回退wrapper无默认二次授权、备份和镜像均在位，但实际入口源码的追加读取被工具拦截，仍待只读核对。无新增重载或生产修改，详见`outputs/qr-login-closeout-20260915/closeout.md`。

## 浏览器扩展 1.2.4：人工验收仍待完成

- 扩展1.2.4及配对续跑随 `browser-pairing-resume-20260915T001515Z` 发布，已由当前QR full镜像继承，迁移仍为 `2026091403`。仍需账号持有人在实际 Chrome/Edge Profile 中安装或重新加载扩展 `1.2.4`，创建一次配对，在扩展自动打开的闲鱼官方消息页完成人工滑块，并确认**同一配对**从 `verification_required` 自动转为成功、账号监听恢复。发布脚本不能代做官方滑块。
- 滑块为何针对该账号/访问出现尚无足够证据归因到单一指纹、出口或浏览器因素；已确认的是旧流程会把配对提前判死，新流程现在能保留并续跑。不要把一次通过或失败外推成浏览器品牌结论。

## AI 会话质量：2026-09-14 历史开放项（未被后续证据关闭的条目仍有效）

- 9月14日14:38～14:40 UTC的收尾复核确认当时10账号仍全部on、同镜像/1403/healthy、双公网200；回退依赖保留。无用缓存已清理，7份旧组装目录已完整归档后移除；“被封”所指未明确，没有据此删除账号或业务数据。该次会话因技能入口授权限制只完成限定校验；本次2026-09-15收尾已从共享技能真身读取 Neat Freak 4.0.0 并按正式 release closeout 执行。旧收尾结果与归档恢复见`outputs/ai-conversation-quality-20260914/all-accounts-on/neat-closeout-20260914/closeout.md`；语义、真实纠错、图片和历史影响验收仍开放。
- 13:43 UTC已按用户最新授权完成现有全部10账号quality=on及订单闭环全名单，独立回读/公网健康通过，单账号on不再是待执行项。1项旧固定直答开关关闭并保留原内容，镜像/9份任务源码/模型平台配置不变。本次配置回退见`all-accounts-on/verification-record.md`。仍待验收的是最终语义、成本/延迟、真实买家效果、3类真实纠错、完整图片/CDN和历史影响；以下单账号shadow为带时间的历史快照。
- 用户要求先部署后，12:20 UTC已发布`ai-quality-20260914T121845Z`，生产迁移1403、原定单账号shadow，后台回复纠错上线。最终镜像隔离启动、旧镜像在升级库读写、生产副本迁移/59表内容不变及公网/监听检查通过；完整质量验收没有因此通过。证据`outputs/ai-conversation-quality-20260914/release-review/ai-quality-20260914T121845Z/verification-record.md`。
- 回退目标为`card-receipt-exclude-20260913`，完整账号事件与其他生产热修已保留；更早9值无列名写入仍不兼容，不使用旧历史镜像作为本次回退目标。
- 本地40段81轮真实临时DB正式入口stub回放已零结构错误、零运行错误、零断言差异；它不是原包40段123事件，不是真实模型质量分。原包向Mac下载被trusted-host校验拒绝，未重建或绕过；原控制事件和8类图像整体回放尚缺。
- 真实provider五轮主线已能从邀请奖励500、流程完成、位置插问继续承接实际余额0；真实40段最终语义评分、完整视觉与P95/成本门槛仍须末次证据。不能以请求成功/健康探针宣布达到质量目标。
- 普通回复反馈服务/API/UI已部署；私人个案不能借阶段选择发布，潜在冲突确认和1403补字段迁移已在最终候选内。至少3类真实买家纠错→发布→新问法验证未完成，不能拿合成测试补作真实案例。
- 13:06 UTC现场新质量链仍为单账号shadow。用户已授权单账号on并接手自行执行，切换脚本已交付且语法通过，但尚未见实际on或成功收据；不是等待授权。本轮没有再次切换或扩大范围，10份账号AI配置仍开启。执行与效果分别核验，见`outputs/ai-conversation-quality-20260914/neat-closeout-20260914/closeout.md`。
- 13:06 UTC最近10分钟日志有1条`token_refresh_loop` Token刷新失败，0个Traceback；根因和影响未确认。Neat Freak技能及官方记忆校验因技能入口越出授权目录未执行，已完成的文档/证据限定校验单独记录。
- 空白名单历史窗口的真实买家影响仍未审计；原9月13日缺stdin传递的“迁移演练通过”已撤回。新隔离程序演练不能反向证明那次部署无影响。


- 2026-08-29 15:5x 代理多租户任务 0 基线偏差（非阻塞，已调整口径继续）：全量 `pytest tests/` = 12 failed + 1101 passed（任务书基线 1103 全绿录于 15:20）。12 个失败全部位于并行登录会话的在制品地界（test_xianyu_official_refresh_integration ×10、test_client_browser_login ×1、test_delivery_center_backend 迁移断言 ×1——对应其未提交的 proxy 改动），与多租户六任务地界零交集，不代修不触碰。本任务完成口径调整为：并行地界失败数 ≤12（快照 /tmp/tenant-task0-baseline.log）、其余测试全绿、新增测试全绿。
- 2026-08-29 拼单修复已上云（pingroup-fix-20260829-144558），但三项外部证据待真实事件：①下一笔真实拼团新单的「秒级发链接→买家点确认→自动免拼+真发货」墙钟金丝雀（用户重开两人小刀入口后才会产生）；②存量收敛完成度——已发过链接的等买家点击、过期账号上的等用户扫码重登、漂移单看对账重发器轮次；③退款单（尾号 005037）用户人工拍板（同意退款或撤销后补发货），系统按 refunding 正确拒发不代办。
- 2026-08-29 AI 图片降级已上云（ai-image-fallback-20260829-152854），观察项待真实买家图片消息：①「AI回复生成失败 … ValueError」应归零（历史 ~20 次/天）；②新 warning `入站图片处理失败，降级为无图回复: reason=…` 的 reason 分布将首次揭示实际失败原因（若集中在 CDN 白名单，需另评估是否补域名——那是新决策不自动执行）；③纯图片消息买家应收到固定引导话术。
- 2026-08-29 发货提速已上云，但现网墙钟金丝雀仍待下一笔真实新单；pytest 与 `/health/ready` 不能代替付款→发货耗时。存量卡单（活跃号遗留、历史号、代点未打开链接）按用户拍板不动（拼团存量除外，见上条）。
- Delivery Center 的候选和生产门禁已完成，但真实供应方调用、真实商品绑定及低风险真实订单仍需逐项金丝雀；隔离候选、合成响应和 UI 验收不替代外部结果。
- 买家评价卖家已有待评价订单发现路径，仍缺真实“写入评价 + 回读状态”闭环；在单订单成功证据前不进入生产自动化，也不与卖家评价买家任务共用状态。
- 邀请履约已闭合付款事件、确认链接 ACK、买家确认、发货消息 ACK、平台发货和本地 `fulfilled`；外部邀请接受、邀请方余额和奖励到账是独立业务证据，不能由消息 ACK 或平台已发货推导。
- 真实订单详情字段和卖家后台曝光/浏览指标仍需账号级真人平台金丝雀；合成响应、DOM 推测、UI 展示和 CI 均不替代平台证据。
- 历史自动好评回补的最后一次只读扫描仍有账号会话过期，覆盖不完整时全局 `--apply` 门禁保持关闭；先恢复对应账号并完成一次无写入重扫。
- 普通账号 `pending_only` 待发货回退和 `skipped_reauth` 已部署并由当前进程加载；逐账号线上观察与一笔低金额真实订单金丝雀仍待完成。
- 扫码免密自动续签（L3）首次真实完整闭环仍未发生，但卡点已换（08-30 定案）：08-30 14:18 小梅实测证明「快速进入」换发新会话**可以成功**（信任在档案里），历史卡点是新会话 WS 注册 401 did/token 错配——已由 `l3-handover-guard-20260830-1649`（did 连续性 + 交接门禁）根治上云。剩余证据=下次任一 L3 号真实续签走通「换发→门禁演练→交接→新会话持续心跳」全链（日志关键词 `交接门禁`/`handover_preflight`/`L3 主动保活成功`）；代码测试与门禁演练不替代真机续签证据。**17:04 实弹已把卡点推进一步**：门禁真火拦截成功（旧会话完好），但换发的 merged jar 过不了 mtop 探测（`session_expired`）——「快速进入换发的 cookie2 对 mtop 无效/未激活/收集不全」是当前唯一挡在闭环前的技术根因，尚未深挖。四处虚标源已由 `no-false-l3-20260830-1736` 修复上云（今后按钮亮=实测能免密），但**存量标记未回溯清洗**：chen `has_l3_memory=1` 仍是 08-29 乐观放行的遗留，要清需对它跑一次真实验证；小梅的 1 有两次真实换发背书，是可信的。CDP 接管冒烟需本机 Chrome 开 `--remote-debugging-port` 且配置 `XIANYU_CHROME_CDP_ENDPOINT` 后另行执行。
- 闲鱼登录、风控、消息、订单和评价接口会漂移。出现会话过期、人工验证或结果不明确时保持失败关闭，完成人工恢复或对账后再继续外部写入。
- 2026-09-01 DeepSeek 入站图片视觉计划（本轮只读）：当前没有可复用的真实闲鱼图片 envelope、实际 CDN host/redirect 形态或真实 provider 响应样本；P0 只能用合成图片验证结构，P1 需单账号单图、脱敏记录并核对 URL、Content-Type、实际格式、尺寸、耗时和 token。现有生产与业务代码保持基线，proposed patch 仅留在本地快照，未进入发布链。

- 2026-09-01 ai-image-cdn-fix（候选）图片真实 URL/envelope 仍缺失；云端当前 warning 只证明响应未通过图片门禁，具体 status/Content-Type 需候选上线后单图取证；当前候选未发布，生产原状保留。
- 2026-09-01 ai-image-cdn-fix 已部署：非 200 响应的脱敏诊断、`application/octet-stream` 有效图片兼容、应用层像素宽高限制移除均有定向证据；本地 `12 passed, 2 subtests passed`，云端容器 `running/healthy`、迁移 `2026082901` 不变、双公网 readiness=ready、数据库完整性=ok、`ERROR/CRITICAL=0`、`Traceback=0`。剩余外部门禁仍是没有真实买家图片 URL/envelope，因此尚无真实 CDN 单图处理和 provider 成功证据；部署和回滚材料位于 `outputs/ai-image-cdn-fix-20260901T162530+0800/`，生产回退镜像保留为 `probe-backoff-20260831-1216`。

## 2026-09-01 vision-routing 任务书 · 待领导裁决

**【已解除 · 2026-09-01 18:3x 领导授权后同步完成】** 领导指示「执行完毕之后执行第二个任务书」，据此按推荐项授权改动。两处已同步为 `2026090101`，断言形式未变（仍是 `assertEqual` 精确相等），未删测试、未加 skip、未放宽任何条件。改后 `PYTHONPATH=. .venv/bin/pytest -q tests/` → **1371 passed, 306 subtests passed**，全绿。两个文件已补进候选目录 `original/`、`modified/`、`patch/` 与 `rollback.sh` 的还原清单。以下为原始阻塞记录，保留备查。

---

**【原阻塞记录】迁移 `2026090101` 撞上两处「最新迁移号」硬断言，而这两个测试文件不在本任务书的界限白名单内。**

任务 1 要求新增迁移 `2026090101`。加完之后，下面两条断言必然变红——它们把「当前最新迁移号」写死成了上一版：

- `tests/test_client_browser_login.py:174` → `self.assertEqual(MIGRATIONS[-1].version, "2026082901")`
- `tests/test_delivery_center_backend.py:131` → `self.assertEqual(self.db.schema_version, "2026082901")`

实际输出均为 `AssertionError: '2026090101' != '2026082901'`。

这不是「改坏了」，而是「任何一次加迁移都必须同步这两个常量」。但任务书 §界限 的白名单只有 `ai_reply_engine.py`、`db_manager.py`、`schema_migrations.py`、`reply_server.py`、三个前端文件、`tests/test_xianyu_image_vision.py` 与新增测试文件；上述两个测试文件不在其中，按「『只允许』『不许』违反算失败」的口径，**未获授权前不动它们**，故记录在此待裁决。

建议改法（把 `2026082901` 换成 `2026090101`，断言强度不变、仍是精确相等）：
```python
# tests/test_client_browser_login.py:174
self.assertEqual(MIGRATIONS[-1].version, "2026090101")
# tests/test_delivery_center_backend.py:131
self.assertEqual(self.db.schema_version, "2026090101")
```

在授权前，本任务的完成口径为：`tests/` 全量 = 1369 passed + 306 subtests passed，失败恰为上述 2 条且均为「最新迁移号常量待同步」，其余全绿。

**【非阻塞·既有问题】仓库根目录跑 `pytest -q`（不带 `tests/`）会在收集阶段崩掉 41 个 error**，原因是 `outputs/**` 下历史候选目录里存在同名测试模块（例如 `outputs/ai-image-cdn-fix-20260901T162530+0800/evidence/patch-fixture/tests/test_xianyu_image_vision.py`），pytest 报 `import file mismatch`。与本轮改动无关，改法（给 pytest 配 `testpaths`／`norecursedirs`，或给候选目录加 `conftest.py` 屏蔽）属改 CI 配置，本任务书明令不改，记录待裁决。正确跑法是 `pytest -q tests/`。

**【非阻塞·按任务书要求记录】`_prepare_image_parts` 对 gemini/dashscope 直接抛异常**：任务书点名「不许顺手修」，本轮未动。Gemini 原生支持视觉，这条降级意味着 Gemini 平台的图片能力被代码层面一刀切掉，属独立议题，待后续单独排期。

## 2026-09-02 cdn-420 任务书 4 · 待领导裁决（界限外缺陷）

**【阻塞·必须扩界才能达成目标】`utils/outbound_http.py:424` 把响应体读截断了。**

任务 1 探测时用生产同款 `request_public_http_sync` 在生产容器内下载样本图（只读 GET）：

```
[Accept+浏览器UA]         status=200 content_type=image/jpeg content_length=297688 body_bytes=2050 truncated=True pillow=FAIL OSError: image file is truncated
[Accept+浏览器UA+Referer] status=200 content_type=image/webp content_length=118704 body_bytes=587  truncated=True pillow=FAIL OSError: could not create decoder object
```

根因：`body = await response.content.read(response_limit + 1)`。aiohttp `StreamReader.read(n)` 的语义是「返回当前缓冲区里 ≤ n 的字节，至少 1 字节」，**不等到读满 n**；小 JSON 一个 chunk 就到所以从没暴露，100KB 以上的图片必然只拿到第一个 chunk。后果：①任务 2 只改 UA 头后，图片会从 420 变成 `inbound image could not be decoded`（生产日志里已有 8 例正是这个来源），依然进不了模型；②`max_response_bytes` 上限对多 chunk 响应形同虚设；③`request_public_http` 还被 DeepSeek/Gemini/DashScope 模型调用、平台验证、`XianyuAutoAsync` 多处复用，大 JSON 响应也可能间歇截断。

任务书 4 §界限 写明 `utils/outbound_http.py` 只读（当时判断「sanitize 已放行 Referer/UA 无需改」，没料到读取侧有缺陷），按「界限外发现问题写 BLOCKED.md、不许自己补」记录待裁决。

建议改法（不放宽任何校验，反而让字节上限真正生效）：
```python
# utils/outbound_http.py:424 附近
chunks: list[bytes] = []
total = 0
async for chunk in response.content.iter_chunked(64 * 1024):
    total += len(chunk)
    if total > response_limit:
        raise OutboundRequestError("response_too_large", "outbound endpoint response is too large")
    chunks.append(chunk)
body = b"".join(chunks)
```
配套测试：`tests/test_outbound_http.py` 现有假流 `read(limit)` 一次吐完，需新增「分多 chunk 到达」的假流用例断言拿到完整 body，以及「累计超限」用例断言仍抛 `response_too_large`。

授权前，任务书 4 的完成口径：任务 1 探测表齐全（判读=UA 头部问题）；任务 2 请求头改动 + 新用例 + 反向验证已完成（`32 passed, 8 subtests`）；**不建议单独部署任务 2**——那只会把 420 换成解码失败。

**【已裁决 · 2026-09-02 15:26】** 领导决策卡选「扩界，一起修读截断」+「过门禁就直接上」。`utils/outbound_http.py` 读截断已修（`_read_bounded_body`）、`tests/test_outbound_http.py` 加 2 用例，全量 `pytest -q tests/` 1380 passed + 309 subtests，随 `xianyu-ai-manager:cdn-420-20260902-1538` 于 15:36 上线，运行容器内真实样本 `LIVE_IMAGE_PIPELINE_GATE=PASS`（118704 B 完整、Pillow 解码 OK）。上面这条阻塞关闭。

**【待灰度取证】「真实买家图片经生产链路进入视觉模型并返回文字」本地与发布门禁都证明不了**：所有平台 `vision_model` 仍为空串，`_prepare_image_parts` 在「没配视觉模型」这一道就降级、不会走到下载。需领导在后台给灰度平台填 `deepseek-v4-flash-vision-exp`，之后灰度号日志应出现 `调用AI兼容API: model=deepseek-v4-flash-vision-exp image_part_count>=1` 且无 `入站图片处理失败` warning。

## 2026-09-02 提示词 v2 任务书 5（prompt-v2）· 交付时阻塞项

**无。**（五个任务全部完成：全量 1401+322 skipped 0；镜像 `prompt-v2-20260902-1905` 已于 19:04 上云、开关 off、迁移 2026090101 不变、ZERO_CHANGE_GATE 与容器内实测证明线上 prompt 逐字不变；生产对拍 60 组 / 5 阶段 / 失败 0，报告在本机 `/tmp/prompt-replay/reply_compare.md`。）

**【待领导动作 · 非阻塞】转正与否是领导的活**：看完对拍报告后，后台系统设置 `ai_reply_prompt_v2=on`（或容器 env `AI_REPLY_PROMPT_V2=on`）即生效、无需重启；回退改回 off。`shadow` 值只让旁路候选走 v2、正式回复仍是 v1（生产 `AI_REPLY_SHADOW_ENABLED` 默认开，设成 shadow 会让每条买家消息多一次模型调用，只建议短时取证用）。

**【观察项 · 非阻塞】** 对拍中「存在多笔订单待确认」6 行有 5 行候选是固定追问订单号句（既有 escalate 行为，非 v2 新增）；v2 候选长度中位 14 字、最长 28 字，60 字上限没被用满——若领导觉得仍太短，可只调 `PROMPT_V2_LENGTH_RULE`/`PROMPT_V2_MAX_TOKENS` 两个常量，不影响 v1。

## 2026-09-02 FAQ 候选挖掘 任务书 6（faq-mining）· 交付时阻塞项

**无。**（三个任务全部完成：导出 31,370 行 / seller_human 2,891；配对 292 对、数字脱敏反向验证红→绿；候选 550 条 / 带答案 172 / 每条 ≥3 证据 / 覆盖 85.9%；合成测试 11 passed；仓库只新增 `tools/faq_mining/`。）

**【记录 · 非阻塞】两处按「有更好的路就走」处理，已写进 PROGRESS.md 任务 2/3：**
1. 配对默认 `nearest`（一条人工答案只配它之前最近的一条问句）而非任务书字面的「窗口内全部待答问句」：精度优先；代价是配对数 292 略低于任务书猜的 ≥300（差 8），未为凑数放宽任何门槛；`--pairing all`（1,229 对）保留为参数。
2. bge-small-zh-v1.5 权重从 ModelScope 同名仓库拉取（hf-mirror 把权重 302 到本机不可达的 `us.aws.cdn.hf.co`），并用 hf-mirror LFS 指针 sha256 核对与 HF 原件逐字节一致；模型与任务书一致、全程本机推理。

**【口径 · 非阻塞】** 「JSON 中 6 位以上数字为 0」与接缝要求的数字 `cookie_id` 原值冲突，按「cookie_id 只出现在 cookie_id 字段、其余位置 0」执行并由脚本自检；如领导要求 JSON 里也掩码账号 id，任务书 7 的导入就得改为按掩码反查账号，需另拍板。

## 2026-09-02 FAQ 直答后端 任务书 7（faq-kb）· 待领导裁决

**【阻塞 · 完成条件「pytest 全绿」撞上两处路由登记常量，二者不在任务书 7 的 tests/ 白名单】**

任务书 7 新增 5 条 `/ai-faq/...` 路由后，全量 `pytest -q tests/` = **1426 passed + 2 failed**（skipped 0），两条失败都是「每次新增路由必须同步」的登记常量，与本书代码无关：

- `tests/test_application_architecture.py:22` → `self.assertEqual(len(signatures), 251)` 实际 `256 != 251`
- `tests/test_openapi_contract.py::test_path_and_method_contract_matches_snapshot` → `tests/snapshots/openapi_methods.json` 缺 5 条路径

任务书 7 §界限 写明 `tests/` 现有文件只许改 `test_client_browser_login.py:174`、`test_delivery_center_backend.py:131` 两处迁移号字面，上述两个文件不在其中，按「『只允许』违反算失败」口径未动，记此待裁决（与 09-01 任务书 1 的迁移号硬断言同类；08-30 item-ui-transfer 发布时同样同步过 250→251）。

建议改法（登记常量同步，断言强度不变）：
```python
# tests/test_application_architecture.py:22
self.assertEqual(len(signatures), 256)
```
```json
// tests/snapshots/openapi_methods.json：按字典序插在 "/admin/users/{user_id}" 与 "/ai-item-knowledge/{cookie_id}/{item_id}" 之间
"/ai-faq/{cookie_id}": ["GET"],
"/ai-faq/{cookie_id}/import": ["POST"],
"/ai-faq/{cookie_id}/{entry_id}": ["PUT"],
"/ai-faq/{cookie_id}/{entry_id}/publish": ["POST"],
"/ai-faq/{cookie_id}/{entry_id}/reject": ["POST"]
```

授权前任务书 7 的完成口径：1426 passed + 2 条上述失败，其余全绿（含新增 27 条）；ruff 绿；界限自查通过。**任务书 8 的前置是「任务书 7 交付且 pytest 全绿」，在裁决前按其规矩停在任务 0 之前。**

**【已裁决 · 2026-09-02 20:11】** 领导决策卡选「授权同步两文件」：`tests/test_application_architecture.py:22` 251→256、`tests/snapshots/openapi_methods.json` 补 5 条 /ai-faq 路径，断言形式未变。改后 `pytest -q tests/` **1428 passed + 327 subtests，skipped 0**，全绿。上面这条阻塞关闭；任务书 8 前置满足。任务书 7 交付时其余阻塞：**无。**

## 2026-09-02 FAQ 直答发布 任务书 8（faq-release）· 交付时阻塞项

**无。**（任务 0–3 全部完成：审核页 `FaqReview.tsx` 7 用例 + 反向验证红→绿、vitest 36 文件 268、tsc 0；三文件「生产版 + 仅任务 7 diff」逐行相等、py_compile 过；镜像 `faq-kb-20260902-2100` 于 21:08 上云，**迁移 2026090101 → 2026090201**，迁移演练/回滚安全/FAQ 行为门禁/路由门禁全 PASS；DEPLOY_APP_A=PASS、双公网 ready+2026090201、入口 JS 与 index sha 一致、Traceback=0；550 条候选按 6 账号导入全部 draft、published 0；回滚脚本 `--check` PASS；证据 `outputs/faq-kb-20260902T210000+0800/`。）

**【待领导动作 · 非阻塞】发布条目是领导的活**：后台「关键词管理 → AI 问答直答」标签按账号逐条审核：改问法/其它问法/各阶段答案/意图 → 发布（空答案的条目发布按钮禁用，需先补答案）；发布后运行时 60 秒内生效（每账号缓存 60 秒），分发顺序 关键词 → FAQ 直答（相似度 ≥0.75）→ AI（0.5–0.75 只给提示词 v2 的 faq_hint，v2 仍 off 时不消费）→ 默认。550 条里 172 条带人工答案可直接发布，378 条「高频无答案」要先填答案。

**【记录 · 非阻塞】**
1. 任务 3 导入走「容器内 `docker exec` 调 `db_manager.import_ai_faq_entries`」而非 HTTP `/ai-faq/{cookie_id}/import`：执行者手上没有、也不该持有管理员登录令牌；任务书明文允许该路径。导入进程与服务进程并存约 0.1 秒（每账号一个事务），服务全程 healthy、无 ERROR。
2. 构建阶段路由门禁首跑以 `reply_server.app.routes` 数路由得 `[]`——该口径只见 16 条顶层路由，域路由须看 `app.openapi()["paths"]`（与 `tests/test_application_architecture.py` 口径一致）；改口径后续跑 `remote-build2.sh`，候选镜像 ID `4ee6c912…` 未变。生产树 + 任务 7 的 openapi 签名数 = 256，与工作区断言完全一致。
3. 派生镜像 static 只 COPY `index.html` + `.asset-generations.json` + `assets/`（与今天前三次发布同口径，不带 favicon.svg）。
4. 回滚只切镜像不改 schema：`ai_faq_entries` 表与账本行 2026090201 保留，旧代码（prompt-v2-1905）忽略未知版本、pending=[]（发布前用 BASE 镜像打开已升级库实证）；回滚后 `/health/ready` 仍显示 2026090201 属预期。

## 2026-09-02 FAQ 搬运与批量 任务书 9（faq-transfer）· 交付时阻塞项

**无。**（任务 0–3 全部完成：后端 3 DAL + 3 路由 + 14 用例、前端 FaqTransferModal + FaqReview 批量工具栏 + 9 用例，四项反向验证红→绿；镜像 `faq-transfer-20260902-2205` 于 22:07:51 上云，无迁移、ready 2026090201 不变、FAQ 表 550 draft 不变、双公网 ready、入口 JS/index sha 一致、Traceback=0；回滚脚本 `--check` PASS；证据 `outputs/faq-transfer-20260902T220500+0800/`。）

**【如实记录 · 非阻塞】发布首跑 22:06:29 自动回滚一次**：候选容器 Recreate→Healthy、ready/迁移号核验都过，卡在部署脚本自身 bug——「FAQ 表状态分布」前置快照写在容器内 `/tmp`，容器重建后消失，切换后核验 `FileNotFoundError` → `on_error` 按设计自动回滚到 faq-kb-2100（healthy）。非代码缺陷、生产无数据变化；代价是多一次 Recreate（两次重建约 1 分钟监听中断）。改为宿主机变量传递后 22:07:51 重跑 PASS。教训已写 PROGRESS.md：跨容器重建传状态只能放宿主机或宿主机变量。

**【待领导动作 · 非阻塞】** 搬运与批量按钮已在「关键词管理 → AI 问答直答」上线：勾选条目 → 批量发布 / 批量拒绝 / 批量补通用答案 / 复制到其他账号…（可勾「复制后直接发布」）/ 从其他账号导入…。所有动作按规矩留给领导点，生产未复制、未发布任何条目。

## 2026-09-03 v2 提示词「先看图→再判阶段→再答」根治上云（look-judge-answer，无任务书）· 交付时阻塞项

**无。**（任务 ①–④ 全部完成：`ai_reply_engine.py` 4 hunk + 5 用例，全量 1447+341；候选镜像三道行为门禁 PASS；`look-judge-answer-20260903-1257` 于 13:07:17 上云，无迁移、ready 2026090201 不变、双公网 ready；识图实验只读完成；金丝雀 t+32 ai_fail 0 / Traceback 0。证据 `outputs/look-judge-answer-20260903T1257+0800/`。）

**【已裁决 13:4x】第 10 条全店规则（id 139–146）去留**：实验 保留 28/28 对；只靠提示词步骤 28 次 = 21 对 + 4 软答（「请先确认…再拍」）+ 3 真错（陈潇轩「无额度图 + 能拍吗」先说「可以拍」再说没额度）。执行者建议保留作双保险 → **领导拍板：保留启用，生产不动。**

**【已确认 13:4x】寻艺服务 AI 回复处于关闭**：`ai_reply_settings.ai_enabled=0`，`updated_at` = 09-03 12:16:33（后台改动，早于本次发布 50 分钟，非代码所致；该账号最后一次 AI 成功 12:06）。当前寻艺服务买家只走关键词/FAQ 直答 → **领导确认：有意关闭，不用管。**

**【如实记录 · 非阻塞】** 识图样本仍只有领导给的 3 张截图（浅色 500 / 深色 1000 / 深色无额度），温度 0.7 非确定；其它形态（裁切 / 英文界面 / 已邀请 3 次 / 非邀请界面）未测。复用 `vision-test/remote-vision-rerun.sh`（只读、不改库）可对新样本回归。

## 2026-09-03 标准商品知识档案分发 任务书 10（knowledge-dist）· 交付时阻塞项

**无。**（任务 0–3 全部完成：dry-run 166/166 → 领导拍板跳过 4 个草稿分叉商品、授权 14 条冲突定点修正 → 生产 apply 162 商品 / 8 账号事务 APPLY=PASS、核验全 True、3 商品 prompt 装配 PASS、ROLLBACK_CHECK=PASS、金丝雀 t+30 ai_fail 0 / Traceback 0。证据 `outputs/knowledge-dist-20260903T1411+0800/`。）

**【已按领导拍板处理 · 非阻塞】** ① 陈潇轩很专业 4 个商品（id 尾 9992 / 5321 / 4248 / 4549）草稿 ≠ 已发布且草稿含坏条目（`text` 为列表字面量）与 pricing「¥3.20」——本次跳过未动，档案仍是旧内容（…4549 无发布版）；如需纳入标准档案，先在后台把草稿清理/发布后再单跑一次（合并器幂等）。② 14 条冲突条目已定点修正（备份可回滚）。

**【如实记录 · 非阻塞 · 登录线】** 金丝雀窗口内小梅很专业 `account_05dfa88831`「Token刷新失败，将在10分钟后重试」持续出现（昨日 6 次、今日 20 次分布全天，既有现象）+ 「闲鱼登录态交接失败: RuntimeError」14:39 起 5 次（今日新现，交接门禁范畴）；与本书数据写入无因果，该账号今日 AI 成功回复 488 次未受影响。建议登录线接手时看该账号会话是否临近过期 / 交接门禁拦截原因。

**【如实记录 · 非阻塞】** 标准 FAQ「一个号能邀请几次」答案含时间性表述「这个月已经刷新过，可以再邀请 3 次」——逐字取自精编 FAQ（三层同源），如需改口径应先改 `faq_curated_codex.json` 单一源再同步三层。
