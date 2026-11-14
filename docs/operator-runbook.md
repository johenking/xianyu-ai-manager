# Operator Runbook

> **⚠️ 生产位置已变更（2026-08-27）**：唯一活跃生产不再是本机 Mac 的 8091 LaunchAgent，而是云 HOST `app-suite-candidate` 上的 Docker 容器 `app-a-cloud-app-a-1`（回环 18091→容器 8080，release `/opt/app-suite-cloud/releases/cutover-20260827`，公网 `xianyu.cxywjx.top` / `xianyu-cloud.cxywjx.top` 走 VM 上的 cloudflared 隧道 `app-suite-cloud`）。当前发布方式：以运行中镜像为基底构建派生镜像（仅 COPY 任务文件）→ 更新 `manifest.env` → `docker compose -p app-a-cloud up -d --wait app-a` → 核验容器 healthy、18091 与公网双域名 readiness、迁移号、账号 listener 心跳；回滚脚本放同一 release 目录。拓扑与 ssh 入口见 `自动化/cloud-deploy/PROGRESS.md` 顶部「当前生产」。本手册以下 Mac 8091/LaunchAgent 章节仅适用于已冻结的本机回滚副本。

## 账号登录失效强提醒

当前生产镜像为 `xianyu-ai-manager:france-login-alert-20261001T025717Z`，迁移保持 `2026091602`。法国鱼已启用飞书即时提醒与 Flashduty 0／2／5 分钟有限升级，原 Bark 绑定禁用，邮件与 QQ 邮箱不参与。完整检测、去重、恢复门禁、新账号接入和合成验收流程见[账号登录失效强提醒](account-login-strong-alert.md)，本次发布与 `Critical → Ok` 证据见[验证记录](../outputs/france-alert-channel-bind-20261001/verification-record.md)。

日常只读核查需确认：运行镜像和 manifest 一致、容器 healthy/restart0、双公网 ready、迁移号、目标 listener 心跳、目标事件是否 `closed`、两条专用渠道只绑定目标账号、邮件和 Bark 未进入强提醒。不要为了验收让真实账号退出；使用明确标注为合成测试的稳定 `alert_key`，测试结束必须发送 `Ok` 并确认飞书恢复消息。电话是否实际响铃只能由手机通话记录证明。

新增账号优先走配置化渠道绑定；不要复制法国鱼的 `alert_key`、状态键或渠道绑定。Webhook、Integration Key、飞书签名和原始账号标识不得写入 Git、普通日志、文档或项目记忆。临时凭据文件使用 `0600`，绑定和验证完成后删除。

## 结算中心运维与核对

当前结算来源只读取 `outputs/frontend-current-release.json`、[发布记录](../outputs/settlement-monthly-20260916/verification-record.md)和[Neat Freak收尾](../outputs/settlement-monthly-20260916/neat-closeout-20260916/closeout.md)。运行镜像、入口和迁移须按新鲜收据确认；不能再把旧七天工作台081847Z或纯手机静态235203Z视为当前发布。纯静态发布可能导致运行镜像与持久镜像不同，须逐项证明合法差异，不能宽泛忽略全清单漂移。

日常操作见[结算说明](settlement-center.md)：固定月内分段、填截至期末的当月累计、核对后确认，实际到账另记。保留原合作起点；缺首次基准必须明确补录，未结束期不可确认。真实账单和收款不是发布验收夹具。

只读运维不调用 `ops/settlement_monthly_release.py verify` 或旧发布驱动的 verify：这些入口会覆盖原部署收据且断言发布时配置，不适合日后配置已正常变化的例行核查。使用独立带时间的只读快照保存镜像/启动时间、健康、文件摘要、迁移、配置哈希、匿名鉴权和脱敏日志统计；不输出账号标识、Cookie、真实金额或买家消息。`runtime_sessions` 不是监听器计数，心跳行数也不是逐账号真人登录验收。

本次1601候选只从已核实的生产schema增加月结算迁移，未混入维护树并行未发布的1502。运维先核对预期迁移而非要求任何升级都保持版本号不变；生产副本演练、旧表不变性、源文件白名单和原子加载是不同门禁。不要重跑已成功的 build/prepare/apply 单元；结果不明时读取同一单元收据，不重复加载。

独立回退目录 `_rollback/settlement-monthly-20260916T031758Z` 内保存入口、冻结驱动、support、QA及发布/准备收据。备份 `/app/backups/settlement-monthly-20260916T031758Z.sqlite3` 位于持久卷，74289152字节、0600；实际完整性及依赖核验见收尾记录。云端成功单元 `/home/ubuntu/settlement-monthly-20260916T031758Z`、固定镜像、本地完整源码和旧回退链全部保留。

回退不恢复旧数据库。有任何monthly entry（包括账单已作废的历史记录）时，旧七天写入语义不再是安全回退目标；独立只读数据门禁会拒绝，应做兼容修复。即使先前快照为空，回退前仍须停止业务写入、重新核对、取得额外明确授权，不能以旧快照永久放行。旧版本能够读取升级库及写普通订单，不等于支持新月历记账。

维护源位于项目AGENTS标明的iCloud文稿根。冻结构建基于最新完整源及本任务白名单，不打包整份脏树；iCloud复制使用逐字节读写，依赖导入挂起则使用已验证的非iCloud隔离环境。`settlement_workspace_prepare.py` 和旧发布驱动保留为历史来源；其中SSH连接函数可在核实凭据路径后复用，但其旧baseline/apply命令不能直接用于当前发布。

## Local Start

```bash
cd /path/to/xianyu-ai-manager
source .venv/bin/activate
python Start.py
```

Open `http://127.0.0.1:8091`. If tmux manages the service, inspect it without restarting:

```bash
tmux capture-pane -t xianyu-butler -p -S -200
```

## Historical Mac Public Tunnel (frozen rollback only)

On this Mac, `https://xianyu.cxywjx.top` routes through the existing Cloudflare Tunnel to `http://127.0.0.1:8091`. Verify the process path before claiming a release is deployed:

```bash
curl -sS https://xianyu.cxywjx.top/health/live
curl -sS https://xianyu.cxywjx.top/health/ready
lsof -nP -iTCP:8091 -sTCP:LISTEN
ps -axo pid,ppid,command | rg 'cloudflared|Start.py|uvicorn|xianyu'
curl -sS https://xianyu.cxywjx.top/ | rg 'static/assets/index-'
```

Inspect the command line of the process listening on port `8091` to identify the live runtime directory; do not infer it from the current shell. Preserve `data/`, `logs/`, `browser_data/`, `.venv/`, and `static/uploads/` during local deployments. Cloudflare can keep old hashed assets alive with `cf-cache-status: HIT`; if the public HTML points at the new entry bundle and local `/static/assets/<old>.js` is 404, the stale asset response is cache, not the running server.

The maintained source and installed runtime are separate trees. Build frontend assets only from `/Users/mac/Library/Mobile Documents/com~apple~CloudDocs/Documents/文稿 - 橙·轩Mac/咸鱼监控台/frontend`; reject candidates unless Auto Delivery is present and Skill Center, native-helper code, and user-facing “本机助手” wording are absent. Deploy only task-related backend files and verified static assets. Preserve production dirty changes and runtime data, keep static publication online, and reload the backend once only when new Python code must be loaded.

### 历史指定账号固定回复例外与链接维护

本节保留 2026-09-17 固定回复阶段的运维与回退材料，不代表当前法国鱼配置。2026-10-01 新鲜生产回读确认法国鱼默认回复关闭、账号AI开启、`reply_once=0`、关键词5条；当前状态以前文登录强提醒发布和实时回读为准。旧“统一启用AI”、固定回复恢复或单账号质量脚本均不得原样重跑。小小杂货铺当前配置也必须单独回读，不能从本历史段落推断。

以下小小杂货铺链接脚本属于 2026-09-16 历史工具。当前配置需先独立回读；只有再次获得同一范围授权并确认目标仍是历史合同后，才可用于只改获准分享块、保留原前缀／后缀与账号开关并同步历史10条同文关键词：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 ops/update_unified_reply_link.py verify --unit unified-reply-link-20260916T093931001069Z
```

以下法国鱼脚本只用于离线复盘 2026-09-17 历史固定回复阶段；当前法国鱼已不是该配置，现网不得执行，也不得把其 verify 结果当作当前状态：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 ops/enable_france_unified_reply.py verify --unit france-unified-reply-20260917T082424000000Z
```

任一复核遇到身份、源码、文案、关键词数量、开关或受保护配置漂移必须停止。历史回退入口 `/opt/app-suite-cloud/releases/cutover-20260827/_rollback/france-unified-reply-20260917T082424Z/rollback.sh` 会恢复旧回复配置并切换旧镜像，不能与当前登录强提醒回退混用；若确需复盘或回退，必须先按当前生产重新评估影响并单独取得授权。

`ops/restore_unified_reply_settings.py`是9月15日旧文案开关恢复工具，保留为历史依赖；不得修改其摘要或用它绕过当前保护。配置通过、内部ready、公网ready、账号登录刷新和平台成功回执分别记录；程序或服务健康不能代替真实待付款／新入站事件送达。

### AI 会话状态与灰度运维

历史快照（2026-09-14 13:43 UTC）：当时用户要求全账号 on，10 账号质量模式及订单闭环显式名单生效，随后又经历指定固定回复等配置变化。当前任何 AI、固定回复或白名单操作都必须先读取实时账号配置，并以 [Handoff](handoff.md) 为当前入口；不得让本历史快照或前一节历史脚本覆盖现场。`ops/ai_quality_rollout_all.py` 当时使用已发布镜像，备份环境与数据库，仅更新两组模式／名单，并关闭 1 项会抢先固定直答的 enabled（原内容保留）。收据及回退说明见[全账号启用记录](../outputs/ai-conversation-quality-20260914/all-accounts-on/verification-record.md)。新增账号仍需加入名单；不写 `*` 或空名单代表全量，保留人工暂停和账号开关。

本次配置回退使用`/opt/app-suite-cloud/releases/cutover-20260827/_rollback/all-quality-on-20260914T134304Z/restore.sh`，只恢复此前实际运行的质量/订单开关与固定直答enabled，保留同镜像及现库。它与下方“回退至旧镜像”的发布回退不同，不应混用。实际配置已变为10账号后，旧单账号脚本会因范围检查停止，不应盲重跑。

2026-09-14 14:45 UTC本地清理已将7份过期组装目录归入`outputs/ai-conversation-quality-20260914/all-accounts-on/neat-closeout-20260914/superseded-assemblies.tar.gz`，4046个非缓存文件经逐成员哈希与权限校验，另清理88项可再生成字节码。`ai_quality_release_assemble.py`和`ai_quality_release_finalize.py`的部分历史默认参数仍引用这些旧目录：复现历史时先校验归档并解包至新建空目录、核对逐文件清单，再选择恢复副本；不得把旧默认参数用于发布当前生产。最终冻结候选和现用发布目录未清理。[清理、校验和恢复说明](../outputs/ai-conversation-quality-20260914/all-accounts-on/neat-closeout-20260914/closeout.md)包含精确归档范围。

`all-quality-on-20260914T134304Z/restore.sh`仍依赖同目录`rollout.py`/私有状态和前次部署回退目录的`cloud.py`；这些仍有效的回退文件及数据库/环境备份全部保留，不能只按日期判断无用。

以下单账号shadow描述为13:43 UTC之前的历史阶段：

2026-09-14 13:06 UTC复核仍为既定单账号shadow。用户已授权该账号on并接手自行执行，会话交付脚本为`enable-france-quality-on.sh`；收尾未代为再次执行。脚本成功收据位于云端`_rollback/france-quality-on-<timestamp>/result.json`，须连同实时模式核对。附件语法验证与SHA-256见[交付收尾记录](../outputs/ai-conversation-quality-20260914/neat-closeout-20260914/closeout.md)。脚本固定版本与单账号范围，核验不符应停止，不可自行扩大名单。

`ops/ai_quality_release_postverify.py`是12:26 UTC发布时的专用检查：它断言shadow，并以独占创建方式保存原收据。切换on后不得直接重跑它并据此判定故障，也不能覆盖旧收据；通用只读现状可用`ops/verify_conversation_quality_baseline.py`写入新的输出路径。容器切换与买家回答质量仍分别核验。

2026-09-14已部署代码使用 `AI_REPLY_CONVERSATION_QUALITY_MODE=off|shadow|on` 和 `AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS`（逗号分隔账号白名单）。缺省为 off，名单为空或当前账号不在名单内均视为 off；AI 总开关及账号 AI 开关仍优先。`shadow` 只生成丢弃的候选并记录脱敏运行指标，不写正式会话、事实或人工待办；`on` 才启用入站事件/代次、结构化事实和统一回复。不要把旧额度记忆/订单闭环白名单混当新模式已启用。

2026-09-14 12:20 UTC已发布镜像`ai-quality-20260914T121845Z`及迁移`2026091401`（会话事件）、`2026091402`（反馈）、`2026091403`（补开发早期库字段）。当前新质量模式为原定单账号shadow；生效on与扩大账号范围是另外的动作。部署前最终镜像启动、旧镜像读取/写入升级库和生产副本迁移均通过，详情见Handoff。`--mode integration` 的回放运行完成、合成provider返回预置答案、模型请求成功、语义评分和真实买家观察分别记录，不能把退出0或health ready当成回答合格。

本次回退入口为云端`/opt/app-suite-cloud/releases/cutover-20260827/_rollback/ai-quality-20260914T121845Z/rollback.sh`，回到`card-receipt-exclude-20260913`并还原本次质量开关；保留升级库及新增会话，不用旧数据库覆盖新数据。只在明确需要回退时运行。公网首页含Cloudflare统计脚本，核验时仅允许该脚本和标签间空白差异；应用JS/CSS/分包仍需原始字节哈希一致。

故障定位先核对本轮入站 event/generation、实际送达状态、pending question 的维度/事件、事实来源和当前主体，再看商品已发布知识；不要先换模型或反复添加固定话术。模型返回损坏 JSON 时应拒绝内部封装，不将 `updates` 等内部字段发送给买家。只在受控排查中查看受权限保护的会话内容，日志和部署证据不输出原买家消息或密钥。

当前运行快照统一见 [Handoff](handoff.md)。AI 自动回复总开关、账号 `ai_enabled`、订单闭环白名单及额度记忆白名单必须分别核对。两个新功能开关关闭不代表 AI 自动回复关闭；共享镜像中的未门控关键词/提示变更仍可能影响其他账号。

单账号发布前要求白名单非空且唯一命中；stdin 脚本使用 `docker exec -i`，显式检查输出标记。Shadow 必须禁止写正式会话、状态和待办。当前发布未完成完整 Shadow/40 组质量验收，勿以健康替代效果。

回滚需区分两个层次：上层热修回到 14 列兼容镜像；会话迁移之前的旧镜像使用无列名 9 值 INSERT，与 14 列表不兼容。后者在离线兼容验证完成前不得执行；保留现有数据库，不用旧备份覆盖新业务数据。旧回滚脚本还缺少文件漂移拦截，`--check` 仅为资源存在性检查。

### 全账号规则与回复出口拦截

2026-09-10 规则发布时的快照：当时全部 10 个账号各有且仅有 10 条启用全局规则，10 个账号的启用规则集合一致；历史多余全局规则只停用、不删除，商品级规则不计入该数量。该规则发布基线镜像为 `xianyu-ai-manager:reply-guard-rule-sync-20260910T114953-0800`，迁移号为 `2026090201`。

所有客户可见文本必须经过 `XianyuLive.send_msg` 最终出口检测。检测覆盖生成回复、FAQ、关键词、固定系统回复、转人工和重答；指定词族的大小写、空格、标点分隔变体命中后，丢弃原文并发送固定兜底文案 `您好，请直接说下需求，我来帮您处理。`。内部提示词、历史日志、商品级规则、FAQ 内容和非回复业务逻辑不因该拦截改变。

发布核验与回滚使用同一证据单元：

```bash
OUT="/Users/mac/Documents/咸鱼监控台/outputs/reply-guard-rule-sync-20260910T114811+0800"
sed -n '1,240p' "$OUT/evidence/verification-record.md"
ls -l "$OUT/rollback/rollback-all.sh"
```

回滚脚本会同时切换规则数据和应用镜像，默认只在明确批准后执行。回滚前先确认当前容器、规则快照和 readiness；回滚后重新核对 10 个账号规则计数、SQLite 完整性、单监听、双公网 readiness 与日志窗口，不删除停用历史规则。

The current production schema includes product delivery binding (`2026081302`), seller auto-rating (`2026081601`), the delivery center (`2026082401`), and account L3 browser-memory flags (`2026082502`). Migration version alone does not prove the service or public bundle was upgraded. Before calling any revision deployed, verify the listening process path, health response, HTML entry bundle and every referenced asset, public page version, account listeners, and default-off external-write switches. Keep dated rollout evidence in `docs/handoff.md` rather than treating this checklist as proof.

### Tunnel 1033 / Zero Connections

Cloudflare `1033` means the edge cannot find a healthy connector. Separate the
origin and tunnel checks before changing application code:

```bash
curl -sS http://127.0.0.1:8091/health/ready
curl -sS http://127.0.0.1:20241/ready
curl -sS -o /dev/null -w '%{http_code}\n' https://xianyu.cxywjx.top/health/ready
```

The user-level `com.sub2api.cloudflared` LaunchAgent uses `--protocol auto` so
cloudflared can fall back between QUIC and HTTP/2 when the network changes. The
separate `com.cxywjx.cloudflared-watchdog` LaunchAgent samples the loopback
readiness endpoint every 60 seconds. After two consecutive zero-connection
samples it kickstarts only the cloudflared job, with a 180-second cooldown; it
never restarts Uvicorn or touches the local DNS/proxy listener.

Keep the existing `--dns-resolver-addrs` setting only while its local resolver
is running and forwarding Cloudflare traffic. If it is absent or unhealthy,
fix that resolver or remove only the flag and its address, preserving the
token-file arguments. Verify outbound TCP/UDP port `7844`; inbound port
forwarding is not part of the Tunnel path.

When changing the LaunchAgent, back up the plist, wait for the old process to
exit after `launchctl bootout`, then run `launchctl bootstrap` and verify both
the loopback readiness JSON and the public HTTP status. Do not run a second
cloudflared instance through Homebrew services while this LaunchAgent is loaded.

## Backup Before Risky Changes

Back up the live SQLite database before migrations, account identity changes, authentication deployments, or bulk data operations:

```bash
mkdir -p data/backups
STAMP=$(date +%Y%m%d-%H%M%S)
sqlite3 data/xianyu_data.db ".backup 'data/backups/xianyu_data_${STAMP}.db'"
sqlite3 "data/backups/xianyu_data_${STAMP}.db" "PRAGMA integrity_check;"
shasum -a 256 "data/backups/xianyu_data_${STAMP}.db"
```

Back up `data/.ai_provider_key`, `data/.account_credential_key`, and `data/.system_secret_key` with the database when their environment keys are not supplied. The system-secret key protects SMTP authorization codes and derives authentication HMAC digests; losing it prevents existing encrypted SMTP settings and one-time authentication records from being reused. Before replacing authentication code or profiles, stop the service and copy all of `browser_data/`; a live Chromium profile is not a reliable filesystem backup. The login service may best-effort remove only `.login_*`, `.window_*`, and `user_*.backup-*` directories older than six hours. Do not delete canonical or unmatched `user_*` profiles, unknown legacy directories, or fresh temporary directories because their identity or rollback value may not yet be reconciled.

## Auto Delivery Delivery Center

Use the maintained frontend at `/Users/mac/Library/Mobile Documents/com~apple~CloudDocs/Documents/文稿 - 橙·轩Mac/咸鱼监控台/frontend` and the single-worker runtime. The workbench is deliberately three pages: 商品配置, 资源库, and 发货记录. Resource types are fixed资料 (paste a link, extraction code, and instructions), 一次一密 (one value per line or CSV `secret` column), 图片, and 幂等 API. Empty resources cannot be created; an item mode is an atomic `off/resource/invite` choice, and an explicitly unavailable resource fails closed rather than falling back to a keyword or another resource.

For a one-time-secret replenishment, open 资源库 → resource detail, choose 逐行粘贴 or CSV, inspect the precheck count and duplicate count, then confirm. The server trims blanks and deduplicates against both current stock and historical reservations. Check `available/reserved/used/review/bound` after import. A partial batch response changes only successful rows; failed rows remain selected for correction.

API resources use only the fixed v1 contract: HTTPS POST, an encrypted Token, a strict `{status, operation_id, items[]}` response for allocation, and a stable `Idempotency-Key`. The UI stores Token with `SystemSecretCipher`, shows only a short mask, and disables 验证连接 until unsaved URL/spec/Token changes are saved. Do not paste a provider secret into logs, screenshots, curl output, or a fulfillment record.

When investigating delivery, check the item mode, resource health, `fulfillment_attempts`, `fulfillment_api_operations`, and `fulfillment_delivery_payloads` in that order. `prepared` may release only before any possible side effect; `sending`, `pending`, or an unknown provider result stays in manual review. 发货记录 displays masked payload history. 原样重发 requires the confirmation prompt, reuses the committed payload, never calls the provider again, and records the platform `mid` ACK as `succeeded`, `failed`, or `ambiguous`; an ambiguous result is never retried automatically.

The migration is `2026082401`. Before a production release, make an online SQLite backup and verify it independently:

```bash
sqlite3 data/xianyu_data.db ".backup 'data/backups/xianyu_data_delivery-center.db'"
sqlite3 data/backups/xianyu_data_delivery-center.db "PRAGMA integrity_check;"
curl -fsS http://127.0.0.1:8091/health/ready
curl -fsS https://xianyu.cxywjx.top/health/ready
lsof -nP -iTCP:8091 -sTCP:LISTEN
```

Deploy only the four task backend files and the maintained `static/` generation. Copy hashed assets first and switch `static/index.html` last; atomically replace the four Python files in the runtime directory, then perform one controlled LaunchAgent reload. Immediately verify the migration, SQLite integrity, one `8091` listener, both readiness endpoints, account listener log state, stable delivery/order counts, and absence of new traceback/5xx output. Keep the dated candidate, patch, verification record, and rollback unit together.

## Verification

```bash
source .venv/bin/activate
pip install -r requirements-dev.lock
python -m py_compile Start.py app_factory.py application_runtime.py api_routers.py auth_email_service.py auth_registration_service.py settings_service.py db_manager.py schema_migrations.py security_utils.py session_registry.py official_login_sessions.py repositories/auth_repository.py repositories/runtime_session_repository.py services/auth_service.py ai_provider_service.py ai_reply_engine.py auto_rate_service.py backfill_auto_rates.py account_session_refresh.py order_sync_service.py item_metric_service.py item_metric_scheduler.py invite_bridge.py invite_bridge_poller.py backfill_order_snapshots.py browser_extension_pairing.py cloudflared_watchdog.py reply_server.py XianyuAutoAsync.py utils/browser_interaction.py utils/xianyu_official_login.py utils/xianyu_session_probe.py utils/qr_login.py utils/qr_verification_browser.py utils/xianyu_l3_memory.py utils/outbound_http.py utils/outbound_smtp.py utils/outbound_dns.py utils/xianyu_message.py utils/xianyu_slider_stealth.py utils/verification_images.py
python -m pytest -q tests
ruff check .

cd frontend
npm audit --audit-level=high
npm run typecheck
npm test
npm run build
npm run build
npm run verify:build
```

The frontend build writes to `static/`. It keeps the current and previous successful asset generations and disables source maps unless `VITE_BUILD_SOURCEMAP=true`. A production build alone does not restart the backend.

The displayed frontend version comes from `frontend/package.json` through the Vite `__APP_VERSION__` define. Check the package version before building, then verify the built login, registration, password-recovery, terms, and privacy views all show the expected shared brand and version; a source edit without a matching public entry bundle is not a deployment.

Read the current schema from `/health/ready`; the latest production verification is migration `2026091302`. Existing fulfillment attempts and card reservations remain durable: a `sending` attempt found after restart, or any partial/uncertain send, stays `manual_review`; do not return its reservations to available inventory or mark the order shipped. Only a `prepared` attempt with no possible external side effect can be released.

The item-metric scheduler must remain stopped unless at least one account has independently completed three fresh real canaries and a verified adapter is registered. A duplicate or non-increasing `observed_at`, a counter reset, or an out-of-order snapshot does not advance the canary. `metric_adapter_unavailable` is the expected fail-closed response before that external acceptance; it is not evidence that traffic collection ran. Scheduled collection is approximately every four hours, so traffic deltas are observation-window totals between consecutive snapshots. Do not interpret the compatibility `hourly` field as one-hour traffic; use `observation_windows` and its duration metadata.

Order synchronization uses the direct seller-order MTOP feed. A partial response, `sync_limit_reached`, `status_unconfirmed`, `platform_permission_denied`, or `requires_login` must not be reported as a completed refresh. Automatic delivery and invitation fulfillment require both a positively classified `ordinary` order and a current direct API `pending_ship` result; `lead` or `unknown` orders fail closed and the system must not fall back to DOM text.

### 邀请桥发布与核验

邀请桥代码随唯一的 `com.cxywjx.xianyu-manager` LaunchAgent 进程加载。修改 `invite_bridge.py`、`invite_bridge_poller.py` 或 `XianyuAutoAsync.py` 后，先运行受影响测试和 `py_compile`，再重启现有 LaunchAgent；不要另外启动第二个 `Start.py`。重启后至少验证：

```bash
curl -fsS http://127.0.0.1:8091/health/ready
lsof -nP -iTCP:8091 -sTCP:LISTEN
python -c "import json,urllib.request; data=json.load(urllib.request.urlopen('http://127.0.0.1:8091/openapi.json')); print('/internal/invite/send-message' in data['paths'])"
```

消息账本语义固定如下：

- `succeeded`：已收到该消息 `mid` 对应的明确成功响应，可以由邀请服务继续平台发货；
- `failed`：平台明确拒绝或消息写入前确定失败，可以安全失败；
- `ambiguous/needs_review`：写入后超时、断线或结果未知，不重发消息，也不执行平台发货；
- `submitted`：仅表示旧路径曾写入，不是当前送达证据。

确认链接延迟应分段核对：付款状态事件到首次实时核验、订单落库到邀请服务接收、`send_confirmation` 开始到平台 ACK。买家点击确认后的 `send_fulfillment_message` 是另一条幂等消息，不要误判为确认链接重复发送。若前两段重新出现十秒级等待，先检查数字订单详情是否回退、账号同步锁和批量扫描是否占用；不要通过删除付款复核、幂等或 ACK 门禁换取表面速度。

真实验收前先确认所有启用邀请商品对应的卖家账号 listener 在线，且订单轮询已恢复；`manual_reauth_required` 必须由用户完成人工认证，不能靠重启绕过。随后只允许一笔受控订单，依次核对确认链接、兑换码和地址消息可见、消息操作 `succeeded`、平台发货操作 `succeeded`、闲鱼订单已发货，以及邀请服务本地订单 `fulfilled`。任一步未知时停止继续下单并保留两个项目的操作账本现场。

Basic smoke tests:

```bash
curl -sS http://127.0.0.1:8091/health

curl -sS -X POST http://127.0.0.1:8091/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<password>"}'
```

After login, verify settings and operations with a bearer token:

```bash
curl -sS http://127.0.0.1:8091/api/settings/summary \
  -H "Authorization: Bearer $TOKEN"

curl -sS 'http://127.0.0.1:8091/api/dashboard/summary?range=7days' \
  -H "Authorization: Bearer $TOKEN"
```

### 仪表盘实时刷新验收

仪表盘发布后，用已登录汇总接口检查图表契约：

```bash
curl -fsS 'http://127.0.0.1:8091/api/dashboard/summary?range=today' \
  -H "Authorization: Bearer $TOKEN" | jq '{trend_granularity, hourly_count: (.current.hourly_stats | length)}'
curl -fsS 'http://127.0.0.1:8091/api/dashboard/summary?range=7days' \
  -H "Authorization: Bearer $TOKEN" | jq '{trend_granularity, daily_count: (.current.daily_stats | length)}'
```

期望结果是：单日为 `hour`，服务端 `hourly_stats` 允许稀疏；多日为 `day` 并返回 `daily_stats`。界面默认选择“今天”，补零后只画到东八区当前小时，未来小时不展示，未结束小时/日期不参与峰谷和涨跌；历史单日仍保留完整 24 小时。数据不足时洞察显示 `--`。做 15 秒刷新探针时保持一个浏览器页签可见且在线。新付款快照会更新金额、数量、下单时间和明细；`refunding` 保留金额，`refunded` 扣除金额，`refund_cancelled` 恢复金额。后台请求失败时保留最后一次成功汇总，页头显示刷新延迟，不清空生产数据。

### 看板排版、库存与发布收尾

操作和接口以[仪表盘说明](dashboard.md)为准。验收需分别确认首次默认今天、手动七日、运营概览整体（含日期/营收/四指标/趋势/洞察）不被拆分、模块保存与刷新读回、库存来源和断桥提示；不能用图表七个点推断全局默认七日，也不能用编辑器里的排序代替真实页面顺序。保存失败保留编辑；发现回传数组被重排时检查后端标准化函数，不只调整 CSS。

当前完整源、活跃入口与回退统一从 `outputs/frontend-current-release.json` 查起。现场同时核对入口哈希、运行与持久镜像；原子静态叠加允许两种镜像不同，但须有清单证明。后端生效仍需受控激活，不支持把替换磁盘文件当作进程内热更新。

收尾默认只读，复用此前真实布局往返验收记录，不为清理再次保存生产布局。保留现库、失败日志、原资源和当前回退依赖；绝不以执行回退脚本作为“检查”。只做脚本语法和依赖存在性检查，需要检查模式时先读清入口及环境透传规则。候选目录、工作树或旧备份未证明无独有内容前不删除。

## Environment Variables

| Variable | Purpose |
|---|---|
| `ADMIN_PASSWORD` | Initial admin password, used only when creating a new database. |
| `JWT_SECRET_KEY` | Signs backend session tokens; use an independent random value. |
| `AI_PROVIDER_ENCRYPTION_KEY` | Encrypts provider API keys. If absent, a local key file is generated under `data/`. |
| `ACCOUNT_CREDENTIAL_ENCRYPTION_KEY` | Encrypts stored Xianyu login passwords with an independent key. |
| `SYSTEM_SECRET_ENCRYPTION_KEY` | Encrypts SMTP authorization codes and derives purpose-isolated authentication digests. |
| `PORT` | Cloud web port override. |
| `API_PORT` | Alternative web port used by `entrypoint.sh` and `Start.py`. |
| `API_HOST` | Bind host, usually `0.0.0.0` in containers. |
| `DB_PATH` | SQLite path, default `data/xianyu_data.db`. |
| `TZ` | Runtime timezone, usually `Asia/Shanghai`. |
| `PLAYWRIGHT_BROWSERS_PATH` | Playwright browser cache path. |
| `DOCKER_ENV` | Enables Linux/container Playwright handling. |
| `VITE_BUILD_SOURCEMAP` | Set to `true` only when a production source map is explicitly required. |

Do not commit secrets. Put deployment tokens, model keys, SMTP credentials, and Xianyu Cookies in platform secret stores or the Web UI.

## Direct Registration Rollout

Registration is disabled on new installations and is forced disabled by migration `2026071103`. Keep it closed while configuring the system:

1. In “系统与 AI”, use the QQ preset or enter the SMTP server, port, sender address, authorization code, TLS/SSL mode, and an independent public support email. QQ uses `smtp.qq.com:465`, SSL on, STARTTLS off.
2. Start SMTP verification. This saves the candidate configuration as unverified and sends a six-digit code to the support email.
3. Read the code from that real mailbox and enter it in the settings page within 10 minutes. Connection or send success alone is not acceptance.
4. Confirm the ordinary-user limit. The default is 20; the administrator is excluded and disabled ordinary users still count.
5. Open registration only after the status card reports receipt-confirmed SMTP and remaining capacity.
6. Complete one real registration, automatic login, service-restart session restore, username-or-email login, password reset, and old-session rejection before leaving registration open.

Changing any SMTP field invalidates the verified fingerprint, consumes pending SMTP challenges, and closes registration. The final available slot also closes registration automatically; increasing the limit requires a manual reopen. SMTP errors never generate a usable authentication challenge, and there is no third-party mail fallback.

After a registration or password-reset email is sent successfully, the public UI must not fetch another CAPTCHA immediately. Once the cooldown ends, the user must explicitly request a resend, solve the newly fetched CAPTCHA, and submit it before a second email can be sent.

The default authentication limits are 30 image CAPTCHAs per IP per hour; one email send per email per 60 seconds, five per email per hour, and 20 per IP per hour; five attempts per 10-minute challenge; five failed logins per account or IP in 15 minutes followed by a 15-minute cooldown; and 10 registration failures per IP per hour. HTTP 429 responses include `retry_after`.

`CF-Connecting-IP`, `X-Forwarded-For`, and `X-Real-IP` are ignored unless the direct peer belongs to the comma-separated IP/CIDR list in the `auth_trusted_proxies` system setting. Configure only proxies you operate; leaving the setting empty is safer than trusting arbitrary forwarded headers. Database rate events contain HMAC digests rather than raw addresses, emails, or account identifiers.

## Container And Hugging Face Deployment

Docker defaults to port `8080`:

```bash
cp .env.example .env
docker compose up --build -d
```

For a Hugging Face Spaces export, add Docker frontmatter to that export's README:

```yaml
sdk: docker
app_port: 8080
```

Persist and protect the database, logs, uploads, all three local encryption keys, and `browser_data/`. Exclude `.venv/`, `frontend/node_modules/`, `data/`, `browser_data/`, `logs/`, `backups/`, `.env`, and database files from source uploads.

The account QR panel recommends “Web QR” and offers “Server Chrome” as a fallback; opening the panel starts neither. Web QR keeps `/qr-login/*` independent and ordinary generation/scanning does not launch a browser. The server-browser fallback requires an authenticated console session and is exposed by the UI only on loopback and the formal production hostname. Loopback sends `show_browser=true` and keeps the visible local-window flow; `xianyu.cxywjx.top` sends `show_browser=false`, displays the live cloud Chromium frame in the page, and reuses the existing click, drag, wheel, text, and key interaction endpoints. Unfamiliar hostnames continue through the extension. Switching modes or explicitly cancelling ends the matching session; hiding the panel does not stop polling.

The container entrypoint starts a background `Xvfb :99`, exports `DISPLAY`, then `exec python Start.py` so every headed login session receives a real `DISPLAY` while Python stays PID 1 (never use `xvfb-run` as PID 1: it deadlocks waiting for the X readiness signal and does not forward SIGTERM). Shared browser launch policy keeps the Chromium sandbox for non-root processes and disables it only when the application process is root; an unset `XIANYU_BROWSER_CHANNEL` means Playwright bundled Chromium on official login, L3 memory, and QR secondary verification. `profile_in_use` is reserved for `ProcessSingleton`/`SingletonLock`; sandbox, missing-display, and generic profile errors are `browser_error`.

When copying `browser_data/` between hosts, exclude `SingletonLock`, `SingletonCookie`, and `SingletonSocket`. To repair a migrated volume, stop only APP_A, confirm there is no Chrome/Chromium process, create a mode-0700 private archive of those lock entries, remove only the three lock names, and then recreate APP_A. Never remove Cookie, Preferences, profile directories, account data, volumes, configuration, or encryption keys. A rollback may restore archived locks only while APP_A is stopped and only if no new Singleton lock exists.

## AI And Knowledge Diagnostics

When a reply appears to ignore product facts:

1. Confirm the incoming conversation resolves to the expected `cookie_id` and `item_id`.
2. Open the product knowledge profile and distinguish draft from published state.
3. Remember that the training lab reads the draft, while production reads only the published snapshot.
4. Inspect the lab response's applied, excluded, and disabled rules.
5. Check `rule_audit` and `regenerated`; conflicting rules need manual cleanup.
6. Confirm the account's provider and model passed a generated-reply test.

For provider issues, refresh the profile model list and test the exact selected model. A failed test must not replace the account's active provider/model.

## Xianyu Session Troubleshooting

Symptoms include missing message Tokens, expired Cookies, passive `action_required`, active `verification_required`, or stable `manual_reauth_required`.

Recommended order:

1. Read `/api/accounts/{cookie_id}/session-status` and `/api/diagnostics/auto-reply/{cookie_id}`.
2. Confirm `cookies.xianyu_unb` and `cookies.login_method` are present. Only `password` plus a valid username and encrypted password supports automatic renewal; that path tries `browser_data/user_<unb>` first.
3. Keep the account listener running. In `action_required`, trigger `/session-refresh` exactly once; repeated Token or connection failures must not create a browser. In `manual_reauth_required`, the listener must remain in passive wait without WebSocket or Token-probe retries; use the returned `reauth_action` and do not keep calling refresh.
4. Use “网页二维码（推荐）” first. It creates no browser process. If the platform requests interactive verification, switch to the authenticated server-browser fallback where the UI exposes it, or to the extension on a remote device.
5. Keep `mobile_scan` verification as a scannable image. Slider, face, SMS, `interactive`, or unknown verification must move to the chosen browser path. Hiding the modal must not turn an unfinished login into success.
6. Check the account edit modal before enabling scheduled preventive refresh; it defaults to off, is disabled for non-password sources, and should use conservative intervals such as 24 hours or longer.
7. Use web QR, authenticated server-side Chrome, extension `1.2.4`, or a matching manual Cookie. For manual extension pairing, create one five-minute pairing and submit it once. If the console reports `verification_required`, complete the slider in the official message page opened by the extension and wait for the same pairing to continue; do not generate replacement pairings during that human step. Never update an existing record with a different Cookie `unb`; the API must return HTTP 409 `account_identity_mismatch`.

For a password-account manual-refresh acceptance check, keep the account's scheduled refresh disabled, click start once, and observe the same window through the full human step. It must remain open until the real message Token succeeds, the Cookie and actual browser User-Agent are saved, and one listener replacement finishes. Then observe processes and status for at least 15 minutes: there must be no later browser, validation popup, scheduled refresh, or immediate item-detail Playwright session. Active duplicate requests return the current status instead of queuing work.
8. Do not delete the account to re-login, because deletion removes account-linked configuration and knowledge.

For extension troubleshooting, poll `GET /api/browser-extension/pairings/{pairing_id}` rather than repeatedly calling the platform. `verification_required` is active until the original five-minute expiry. Confirm the installed manifest is `1.2.4`, the official message tab belongs to the same Chrome/Edge profile and Cookie Store, and the console keeps the original pairing text. Recreate the pairing only after `expired` or another terminal failure. A green homepage login is not sufficient evidence; success still requires a real message Token, matching `unb`, persistence, and listener handoff.

Cloud, overseas, or datacenter IPs can trigger Xianyu/Alibaba risk control. Local binding or a trusted domestic host is generally more reliable than a free ephemeral runtime.

Do not switch the server-browser or legacy renewal browser to `headless=True`: Goofish currently returns an illegal-access page to headless Chromium. Do not override its User-Agent or add web-security/anti-detection flags. Invalid/missing credentials, identity mismatch, verification/login timeout, or official-page structure mismatch must persist `manual_reauth_required`; `profile_in_use`, temporary browser/probe failures, and cancellation remain retryable. Password login still depends on the current official page structure; when that flow breaks, use web QR, the extension, or matching Cookie recovery without deleting the account.

API QR expiry is an explicit terminal result. After the first `expired` response, repeated polling must return `status='expired'` and “二维码已过期，请重新扫码” for at least five minutes before the session becomes `not_found`; associated verification screenshots must be removed on schedule. The old `/qr-login/refresh-cookies`, `/qr-login/reset-cooldown/{cookie_id}`, and `/qr-login/cooldown-status/{cookie_id}` routes are intentionally removed.

### Listener Registry Isolation

`XianyuLive._instances` must contain the long-lived instance created by `cookie_manager.py`. Full and paginated product sync use temporary HTTP clients with `register_instance=False`; clicking sync or changing pages must not replace the account's WebSocket listener. Lock this contract with:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q \
  tests/test_item_sync_ownership.py tests/test_user_dashboard_access.py
```

When investigating `listener_unavailable`, do not use `runtime_sessions.total`: that registry counts expiring login, training, and refresh operations, not account listeners. Confirm one Uvicorn process on `8091`, inspect the affected account's listener task/state, record the current log byte offset, perform only the intended full or paginated sync, and require no new `listener_unavailable` or `Traceback` in the appended window. A backend release must also retain local/public readiness and a single `8091` listener.

## Notification Policy

普通客户聊天和自动发货成功（含多数量成功）保持静默；付款拦截、发货失败、处理异常和人工复核继续告警。Cookie/会话失效、人工重登和明确运行故障沿用现有一次性去重告警；重复检测不重复发送。该策略已随 2026-08-25 Bundle A 部署，当前生产 `XianyuAutoAsync.py` 只保留兼容方法定义，没有普通聊天或成功发货调用点。SMTP、QQ 邮箱配置、数据库结构和通知 API 不因该策略改变。

## Seller Auto-Rate Troubleshooting

The scheduler runs inside the one Uvicorn worker, scans every 60 seconds, and submits at most one task per pass. Keep `WEB_CONCURRENCY=1`; multiple processes can race on the same SQLite task state.

1. Read the account details returned by `/cookies/details`; confirm the owner-scoped `auto_rate_enabled` value and pending/success/failed/needs-reconcile counters.
2. The switch defaults off. Enabling requires a ready account identity and schedules only orders created afterward with the exact platform `RATE` action.
3. Normal due time is 5-15 minutes after discovery. AI configuration is optional; unavailable or rejected output uses a fixed positive sentence.
4. `failed` means the platform explicitly rejected the order. `needs_reconcile` means the write may have happened or the response was inconclusive; inspect the platform order once and never replay it automatically.
5. A restart before the durable pre-POST marker can reschedule the task; a restart after that marker moves it to `needs_reconcile`.
6. The active contract is seller-to-buyer only. Keep buyer-to-seller automation out of production until a real write-and-readback canary proves the platform flow.

### Historical Backfill (Read-Only First)

`backfill_auto_rates.py` is an operator tool, not part of the scheduler. Run it from the installed runtime directory with the production virtualenv:

```bash
cd "/Users/mac/Library/Application Support/XianyuManager"
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python backfill_auto_rates.py
```

The default run opens SQLite with `mode=ro`, scans 365 days with a 100-page/2000-order cap, reports only account slots and aggregate counts, and never imports the review submitter. Any session expiry, partial coverage, truncation, or unparseable order time sets `incomplete=true` and blocks the entire apply phase. Do not treat a candidate count as a completed review.

Only after every enabled account reports `complete=true` and the operator has an explicit submission confirmation may the same command be rerun with `--apply`. That mode re-scans first, inserts only untracked rateable orders through the unique key, assigns a 5-15 minute delay, and still does not submit a review directly. Repeating `--apply` should add zero rows. Keep the generated manifest and use the dated rollback script for code rollback; never reverse an already successful or ambiguous platform review automatically.

## Order Sync Troubleshooting

Use `POST /api/orders/sync` with `{"days":90}` to discover missing recent orders and reconcile delivery, completion, and refund states. Treat a 409 response with `requires_login` as an account-session problem, not as a successful zero-result sync. After restoring the existing account session, run the sync again and inspect each order's platform status text, sync source, last sync time, and last sync error.

## Logs And Sessions

```bash
tmux capture-pane -t xianyu-butler -p -S -500
rg -n "session-refresh|scheduled_cookie_refresh|auto.?rate|needs_reconcile|verification_required|qr-login|password-login|风控|验证码|captcha|登录失败|error|ERROR" realtime.log logs -S
```

Protected log APIs include `/logs`, `/logs/stats`, `/risk-control-logs`, and `/admin/logs`. Logs must not contain full Cookies, tokens, provider keys, verification URLs, stable account identities, the default administrator password, email OTPs, password-reset grant IDs or tokens, full email addresses, or any password. API request records use request IDs and matched route templates such as `/api/accounts/{cookie_id}/session-status`; raw Uvicorn access logging stays disabled so dynamic path values are not emitted a second time. Expected WebSocket disconnects are warning-level retry events without tracebacks, while unexpected failures retain only the exception class and sanitized summary.

After a deployment that changes logging, record the current log byte offsets, request one protected dynamic account route with a synthetic or already-authorized session, and scan only the newly appended bytes. Require zero matches for the stable account identity, Cookie and Token values, passwords, QR content, verification URLs, and `Traceback`. Do not print the searched values or matching lines into release notes or chat.

Backend login tokens live in `auth_sessions` for up to 30 days. If the dashboard logs out unexpectedly, check browser `localStorage.auth_token`, call `/verify`, confirm the same `DB_PATH` is in use, and verify that the session row still exists.

### Password Reset Acceptance

1. Keep the same ordinary user logged in in window A and sign in again in private window B.
2. Confirm two unexpired sessions exist for that user without printing their Token values.
3. Open `/forgot-password`, solve CAPTCHA, and request the email code. Confirm the successful send does not fetch another CAPTCHA; after cooldown, confirm an explicit resend requires a newly fetched CAPTCHA.
4. Enter the six-digit code and confirm the UI completes `POST /api/auth/password-reset/verify-code` before displaying the new-password fields. Do not print or persist the returned grant; the public UI must keep it only in component memory.
5. Submit the new password and confirm `POST /api/auth/password-reset` consumes the grant. A second use of the same grant must fail.
6. Refresh A and B. Both old sessions must return to login, and the database must show zero sessions for that user before the first new login.
7. Confirm the old password fails. Confirm the new password works once with the username and once with the email.
8. Confirm other users and the administrator were not logged out. Never place passwords, verification codes, reset grants, or full email addresses in logs, screenshots, shell history, or chat.

For an ordinary-user dashboard that does not finish loading, verify `/verify` returns `is_admin: false` and call `/api/dashboard/summary` with that user's Token. The page must not request `/admin/stats`; a 403 or 500 from the summary should end in a visible retry state. Migration `2026071104` adds `idx_orders_cookie_created_at` and `idx_orders_status_created_at`; verify them with `PRAGMA index_list(orders)` when summary latency regresses.

When account-level `cookie_refresh_enabled` is false, Token, Session, and connection failures must not launch Chrome. The refresh status should be passive `action_required` with `browser_active=false`; only the account page's explicit start action may launch the official browser.
