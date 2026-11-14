# Handoff

## 当前生产：法国鱼登录失效强提醒已闭环（2026-10-01）

App-A 已于 2026-10-01 03:00:00 UTC 原子切换到 `xianyu-ai-manager:france-login-alert-20261001T025717Z`，镜像 ID `sha256:364d94da8fd5a52cd807e7b7267d87f68e6861f69eefcd2cf1cc5e020b7905e9`。该版本继承下方正确的合并仪表盘与 AI 长文本修复，只在法国鱼登录强提醒路径中增加 `webhook + provider=flashduty` 兼容；前端、数据库结构和其他账号逻辑不变。

法国鱼现已绑定启用的飞书自定义机器人和 Flashduty 标准告警；原 Bark 绑定保持禁用，邮件与 QQ 邮箱不参与。分派策略为立即通知、2 分钟未关闭且未认领时语音、再过 3 分钟仍未处理时有限语音一次。Flashduty 的“认领／处理中”只停止升级，不代表账号恢复；只有消息 Token、WebSocket 注册、初始同步、`getState` 与 `ackDiff` 全部通过后才发送飞书恢复和同一 `alert_key` 的 `Ok`。

2026-10-01 11:06:22（中国时间）完成不破坏真实登录态的合成 `Critical → Ok` 验收：飞书首报与恢复均 HTTP 200，Flashduty 打开与恢复成功，完整经过 2 分钟和总计约 5 分钟升级时间窗，最终事件 `closed`。平台只能证明升级规则执行，实际电话响铃／接通仍以手机通话记录为准。法国鱼当前会话 `success`，默认回复关闭、`reply_once=0`、AI 开启、关键词 5 条；不要从下方 9 月固定回复历史阶段推断当前配置。

完整机制与复用步骤见[账号登录失效强提醒](account-login-strong-alert.md)，发布证据见[通道绑定与全链路验收](../outputs/france-alert-channel-bind-20261001/verification-record.md)。回退目录为 `/opt/app-suite-cloud/releases/cutover-20260827/_rollback/france-login-alert-20261001T025717Z/`，回退不恢复整库，执行前需重新取得授权并核对新鲜状态。

## 继承基线：合并仪表盘＋仅 AI 长文本 JSON 修复（2026-09-27）

前一轮 AI 修复错误地从运行中的后端镜像派生，覆盖掉了单独持久化的最新前端，导致用户要求的整块运营概览退回分开布局。2026-09-27 05:17:12 UTC 当时已纠正到基线镜像 `xianyu-ai-manager:ai-json-fix-combined-dashboard-20260927T0408Z`，ID `sha256:2b64a57adbf753627660ffb83f94dc26f72e5ed6cf9b74d70e64a14c19c566bd`，严格以正确的 `dashboard-daily-seven-20260921-52a5` 完整镜像为基底，仅覆盖 `/app/ai_reply_engine.py`。该基线现由本页首节的 2026-10-01 强提醒镜像继承，不再是运行身份。

基底与候选各有987个 `/app` 文件，完整摘要比较只有 `ai_reply_engine.py` 一项变化；前端 `index.html`、资源代际清单、入口 `index-5_VQD1E7.js` 和全部其他后端文件均与合并仪表盘正式版本一致。两个公网首页 SHA-256 都为 `0e21b82864edb97a3a956019d39af7723536b0c962cc39fbccf877453e47e8c5`，恢复日期、营收、四指标、趋势和洞察处于同一运营概览卡片。

保留的唯一业务修复是：普通中文长概览不需要改成 JSON；系统原样保留概览，模型不再重复长文，输出预算由900增至2400，结构不完整只重试一次，最终错误不再暴露 `line / column / char`。活跃容器完整商品档案回归28/28通过，未调用真实模型或发送买家消息。

新容器 healthy、restart0；本机18091及两个正式域名 readiness 均为200，迁移仍为 `2026091602`。环境、挂载以及 cookies、AI设置、固定回复、平台、系统设置、商品档案和版本表前后摘要完全相同。完整证据见[纠正记录](../outputs/ai-json-fix-combined-dashboard-20260927/verification-record.md)，云端回滚位于 `/home/ubuntu/ai-json-fix-combined-dashboard-20260927T0408Z/rollback.sh`，目标是正确的纯合并仪表盘基线，不会回到错误的分开布局，也不恢复数据库。

## 当前前端基线：整体概览默认今天，每日订单图独立近七天（由上方现役镜像继承）

用户截图明确要求把顶部运营概览作为一个整体恢复，不能把日期控制、营收、四项指标、趋势和峰谷洞察拆成独立卡片。这覆盖前一版“概览与趋势独立排版”的展示设计，但不回退布局云端保存修复，也不改默认今天。

前端源发布 `dashboard-daily-seven-20260921-52a5` 于2026-09-21 19:32:32（东八区）完成，修复每日图误用顶部today范围的问题：每日图独立取今天往前六天共七天，今天固定第七列；小时分布、顶部默认今天、整块概览源码和结算云端填写均保留。该前端现在由上方 `ai-json-fix-combined-dashboard-20260927T0408Z` 原样继承；原发布时的运行容器 `dashboard-layout-today-20260921-52a5-r2` 与启动时间仅作历史证据，不再代表当前运行身份。完整133份冻结源、持久镜像、当前入口和静态回退统一见 `outputs/frontend-current-release.json`，证据见 `outputs/dashboard-daily-seven-20260921-52a5/verification-record.md`。123项前端回归、类型与构建通过，七日原始订单独立分桶与实际生产聚合逐日一致；真实管理员页面七列与API一致，顶部切昨天仍保留近七天。不要用旧源或旧发布脚本覆盖当前运行。

本次只修改2份仪表盘组件和1份回归测试，其他128份源保留最新结算云端草稿与400/422输入修正分支。114项前端测试、TypeScript和Vite构建通过；旧资源保留，673份运行代码/静态文件匹配预期。桌面保持概览左右分栏，手机上下排列但仍是一块；编辑器不再提供单独趋势模块，日期仍由用户手动切换。`daily_trend` 保留作接口兼容，其他用户布局不自动重置。

发布不生成或消耗库存、不操作订单、账单、收款、AI或账号设置。验收先使用合成接口，再检查真实管理员页面；生产布局测试后的自动恢复发现较新的并发排版，保护门禁拒绝覆盖，保留了更新后的布局。旧版本与完整失败/验证过程保留在本次证据及前序发布单元，最终Neat Freak结果见本次 `neat-closeout/closeout.md`。

## 首次上线记录：结算填写云端保存（2026-09-21）

用户明确要求完成并部署云端填写。`settlement-cloud-drafts-20260921T100633Z` 已于北京时间18:10:36完成一次 App-A 重建；镜像 ID `sha256:2a03cba864583fb03879326e8f43990d252651f1c3a0033bf80c6f4db33e834d`，入口 `index-UgaHO1XA.js`、结算分包 `SettlementCenter-DW9j8D3v.js`，healthy/restart0，迁移仍 `2026091602`。App-B所有运行实例、环境/挂载/端口/启动参数不变，部署前后结算表摘要一致；未代填或确认真实账单、未登记收款。

当前用户/账号/固定账期的未确认填写通过新 GET/PUT `/api/settlements/monthly/drafts` 接口存入现有 `user_settings` 命名空间，不改表结构。输入停顿后自动保存，页面和编辑弹窗展示同步状态；跨设备重新进入/刷新后读取云端。版本条件写入、原请求重试、身份切换保护、失败本地兜底、旧localStorage/sessionStorage迁移和显式冲突选择均保留。云端草稿不能当作正式累计基准，不能生成账单或收款；上期未确认显示已保存累计提示，确认后21→28→月底继续自动差分，月初基准0，付款不影响基准推进。结果不明的账单确认/合并收款仍沿用原本地安全重试机制，不把它们描述为云端草稿同步。

以现场 `dashboard-inventory-release-20260921` 镜像 `4f19ea...` 为基底：先把该冻结源中遗留的默认7days对齐到现网today，并逐字节复现线上 `0093505f...` HTML与 `index-5r_jNPVR.js`，再只改2份既有结算源/测试并新增4份结算文件；其余121份冻结源不变。后端仅替换 `settlement_api.py`、新增 `services/settlement_drafts.py`。470份原有镜像文件未变，旧静态资源全部保留；不得把此前过期的9月20日release pointer或未发布的仪表盘恢复候选当作当前来源。

冻结源TypeScript、33项前端与候选镜像28项后端回归通过；Ego实际构建页面在断网、无生产卷合成API上验证独立存储恢复、窄屏刷新、并发冲突与显式恢复，账单/收款新增0。两个公网各51个静态资源共102项SHA核验通过，电脑/手机UA同新入口、ready1602、新接口匿名401。上线样本2838行/心跳146行/Traceback与致命错误0；不把窄屏仿真当真机iPhone键盘验收。

首次上线使用的127份源、镜像和回退仅作历史；当前131份最终合并源统一由 `outputs/frontend-current-release.json` 与 `outputs/settlement-cloud-drafts-20260921/verification-record.md` 路由。回滚 `_rollback/settlement-cloud-drafts-20260921T100633Z/rollback.sh` 已通过只读检查，要求 `AUTHORIZE_ROLLBACK=1`，只退至本次前的9月21日镜像，不恢复旧库；生产数据库备份在持久卷 `/app/backups/settlement-cloud-drafts-20260921T100633Z`。本次未执行回滚，未重启服务器或其他应用。

## 历史：全白事故修复＋结算两项正式落地（2026-09-20）

2026-09-20 19:39 左右上线的结算 r2 把入口改为 `index-persist-r2.js`，但仪表盘等懒加载分包仍导入旧 `index-Bq9ZFHEH.js`，同一页面加载了两套 React 运行时，触发 React #321 / invalid hook call，随后根节点被清空，因此电脑和手机共同出现全白。后端、数据库和账号数据当时仍健康；本次不恢复旧数据，也不修改真实账单、收款、账号或 AI 配置。

12:22:18 UTC（北京时间20:22:18）已切换到 `settlement-coherent-fix-20260920T122042Z`，镜像 `xianyu-ai-manager:settlement-coherent-fix-20260920T122042Z`，固定ID `sha256:380cdf65ab388ca73b222f8db8028d0b0498e3e3e59e068a87049cb7a95f9002`。当前入口 `index-DQXHaZqP.js`、结算分包 `SettlementCenter-Dt1LZ0lN.js`，只存在一套运行时；容器running/healthy、restart0、OOM=false，迁移仍`2026091602`。双公网各43个非HTML资源逐一匹配候选SHA-256，浏览器实测账号页、结算中心与管理员“兑换码生成”均正常渲染，未再出现React或应用错误。

结算两项现已真正落地：①同一已验证用户、同一账期、同一账号的未完成累计擦亮填写与月结算确认恢复信息改用`localStorage`，兼容读取原`sessionStorage`，因此同一浏览器关闭标签页或浏览器后重新打开仍可恢复；清除网站数据或换设备不承诺同步。②合作人“收到钱了”金额取“合作人汇总未收”与“当前已确认账单未收”的较大值，避免汇总暂时为0时错误禁用按钮。结果不明的合并收款请求仍按原安全边界保存在`sessionStorage`，仅保证同一标签页刷新恢复。

候选以当天17:48的`main-console-entitlement-20260920`完整版本为基底，仅修改`MonthlyWorkspace.tsx`及其测试；21/21定向测试、类型、2418模块正式构建、39个JS语法与完整依赖图通过。完整121份构建源、补丁、浏览器/公网/数据库证据和回退见[本次验证记录](../outputs/settlement-coherent-fix-20260920/verification/verification-record.md)，当前来源统一由`outputs/frontend-current-release.json`路由。

部署过程需如实保留：回退入口预检最初写成`CHECK_ONLY=1 sudo ...`，环境变量未透传，切换前意外短暂重载了一次已知可用的17:48基线，随后再完成最终候选切换，因此实际发生两次短重载；两次均健康，最终实例以上述12:22:18 UTC启动时间为准。现已用`sudo env CHECK_ONLY=1 ...`复核回退入口通过。默认回退目标是17:48完整可用版本，不回到白屏r2，且不恢复数据库。

## 历史固定回复阶段：小小杂货铺＋法国鱼（2026-09-17）

本节记录 2026-09-17 的历史阶段：当时法国鱼曾改成与小小杂货铺相同的“无论收到什么都固定回复”模式，并使用新的法国鱼商品链接。`france-unified-reply-20260917T082424Z`于08:39 UTC原子上线：生产源码固定回复白名单由1个扩大为2个获准账号；法国鱼新增主固定回复、AI从开改为关、原5条文本关键词全部改为同一文案。该状态已被本页 2026-10-01 新鲜生产回读取代；当前法国鱼为默认回复关闭、AI开启、`reply_once=0`、关键词5条，不得重跑旧固定回复脚本恢复历史配置。

固定回复能力最初由`xianyu-ai-manager:france-unified-reply-20260917T082424Z`发布，随后曾由`settlement-coherent-fix-20260920T122042Z`继承。两者都属于历史发布链，不代表现役镜像或当前法国鱼配置；当前运行身份、健康、渠道和账号开关只以上方 2026-10-01 生产节及新鲜只读回读为准。

当时的配置独立回读确认法国鱼default=1／AI=0／once=0／无图片、5/5关键词逐字一致、数据库`quick_check=ok`且账号刷新状态`success`。候选镜像7项行为回归、配置事务6项合成SQLite回归、断网无生产挂载默认启动通过；双公网均ready1602，首页与入口JS哈希和运行容器一致。该段只保留历史证据，不可覆盖 2026-10-01 当前回读。

完整证据从[固定回复发布记录](../outputs/france-unified-reply-20260916/verification-record.md)进入，Neat Freak结果见同目录`neat-closeout/closeout.md`。精确配置备份为容器持久卷内0600文件；回退入口`_rollback/france-unified-reply-20260917T082424Z/rollback.sh`保留现库并要求显式追加重载授权，本轮未回退。

## 历史 AI 配置基准对齐（当前法国鱼已重新启用 AI，2026-09-16）

本节记录 9 月 16 日的历史配置对齐：当时仅修改生产数据库，不部署源码、不重载应用、不改自动发货；同一主账号下 6 个 AI 店铺曾按法国基准账号统一平台／模型、议价参数、10 条启用全局训练规则、5 条关键词和 22 条已发布 FAQ。法国鱼后来在 9 月 17 日转为固定回复并关闭 AI，但 2026-10-01 新鲜生产回读已确认其 AI 再次开启；其他账号和商品知识档案仍须按实时状态独立核对，不能从本历史段落推断。

当时同步后的只读回读确认数据库 `integrity_check=ok`、服务 ready 及迁移 `2026091602`；生产备份与失败事务回滚证据保留。该历史任务入口为[AI基准对齐 Neat Freak 记录](../outputs/ai-france-align-20260916/neat-closeout/closeout.md)，当前法国鱼状态只以前文强提醒发布与实时回读为准。

## 历史前端基线：截图三图删除版（已由2026-09-20版本继承）

用户最新要求删除「近7期营收趋势」「账号结算状态」「合作伙伴营收 Top 3」，其余不变。当前只保留原四指标；状态卡里的原「已填写N个账号 / 核对本期」移为指标下方靠右紧凑操作行，不恢复底部悬浮块。合作人在左、账号芯片在中、未收与收款在右的布局及原编辑/核对/确认/收款业务源和财务模型均未改。

10:11:38 UTC（北京时间18:11:38）发布 `settlement-dashboard-20260916T100956Z`，入口 SHA-256 `8463e1719eb4f06c8af591be9bc317895da6bc3fc3d68dd9368b8b7e4dd2514c`，持久镜像 ID `sha256:923f9f26ffdcc8307a5da36c16f3e159c1cbfb09472ed5144850bbad4b5b33d9`。该前端随后被多层派生镜像原样继承；当前 App-A 运行身份以前文 2026-10-01 强提醒镜像为准，迁移仍为 1602。上一 093107Z 只是该历史发布的基线／回退点，不再作为当前三图展示要求。

基于093107Z完整119份源，只改2份展示文件及2份回归测试，其余115份源一致；维护树33份其他任务差异未带入。97项组件回归、12项发布测试、类型和构建通过。Chromium/WebKit各38次真实后端请求在断网无生产挂载的合成账本通过，含870应收、600到账、余270和确认/收款响应丢失刷新重试。商品档案双向搬运及直接发布选项保留。未操作真实账单、收款、账号或AI设置。

两公网各41个活跃资源哈希匹配，ready1602、匿名401；随后22项现场复核通过，666项扩展代码/静态清单、119份云端源、原资源与独立回退保留，八张结算表摘要不变。发布后短样本836行日志、40行心跳、错误0、Traceback0，只代表采样窗口。真实iPhone系统键盘仍待验，不把视口模拟当真机验证。

当前完整来源从 `outputs/frontend-current-release.json` 路由；证据见[正式发布记录](../outputs/settlement-dashboard-trim-20260916/release-verification.md)与[Neat Freak收尾](../outputs/settlement-dashboard-trim-20260916/neat-closeout/closeout.md)。发布已完成，不重复approve/apply。失败测试与校验过程、完整源、包、旧资源和回退全部保留，未删除其他任务文件。

## 月内固定分段业务与原发布来源

月内1–7、8–14、15–21、22–28、29日至月底的结算已发布。日常填截至期末的当月擦亮累计→核对→确认，到账后“收到钱了”；首次缺基准显式补录，月初基准0，保留合作起点、历史账单、原分档与档案双向搬运。操作见[结算说明](settlement-center.md)，机制/API见[契约](settlement-api-contract.md)。

发布单元 `settlement-monthly-20260916T031758Z`，迁移1601，03:27:38 UTC启动。2026-09-16 03:57 UTC新只读检查仍为同一实例、487文件一致、自动restart0，配置/备份/回退依赖正常；03:58 UTC两公网各40个资源摘要及匿名401再次通过。历史62项前端、12项发布门禁及双浏览器实际API结果仍绑定原发布清单，没有在收尾中冒充重新运行。

该历史031758Z发布的114份前端源仍保留用于追溯；当前构建基线已由顶部账号卡片发布替代，统一读取 `outputs/frontend-current-release.json`。原业务与失败材料由[月内发布记录](../outputs/settlement-monthly-20260916/verification-record.md)与[该次收尾](../outputs/settlement-monthly-20260916/neat-closeout-20260916/closeout.md)管理。原部署收据不覆盖，读配置或账本的新变化时另记带时间的快照。

回退目录 `_rollback/settlement-monthly-20260916T031758Z` 与全部旧回退链保留。回退不恢复旧库；有任何monthly entry时禁止回旧七天写入逻辑。原请求刷新恢复限同一标签页会话，不保证关闭标签页/换设备。真实iPhone系统键盘待验；本次专用项目记忆自动身份/索引/全库校验调用被工具拦截，未记通过。结算收尾不发布下面的并行AI/发货候选，不改真实账单、收款或账号配置。

## 当前应用底层能力：自动发货与AI持久恢复已继承（2026-09-17）

`delivery-ai-reliability-20260916T041339Z`的持久恢复和发货能力仍由当前镜像继承；其原镜像`sha256:ad750c63b8472063f873386a91ec717fd2033877cfb4a3cafeb1602b16b9e6cb`与04:16启动实例已被9月17日固定回复单文件派生镜像替代。当前运行身份、启动时间和固定回复配置以前页首节为准，迁移仍为1602；本次没有改可靠性11文件、八张结算表、发货逻辑、前端资源或其他服务。

新入站与恢复任务同事务持久化；未提交任务在有效期和当前策略内可恢复，未知或部分发送不自动重发，跨1601回退保留旧会话发送标记。真实依赖129项、新旧库兼容、73张原表迁移保护及隔离PG/Redis/BullMQ链路通过；1次provider合成连通通过但非完整语义验收，调用预算30/30不可自动追加。

当前入口为[补齐与上线验收](../outputs/delivery-ai-reliability-20260916/completion-20260916/verification-record.md)与[可靠性说明](delivery-ai-reliability.md)，收尾见同单元`neat-closeout/closeout.md`。04:29自然样本9笔succeeded/1笔superseded，无unknown；所取日志7692行、心跳630、错误/Traceback/恢复错误0。登录状态仍6成功/3需人工，不代验；真实延迟分位数和完整语义质量仍待观察。旧六文件候选不再现役，旧额度/资格修复仍未放行，不能由本次上线推导其已生效。

## AI 回复复审候选与收尾

额度提问和回复恢复已进入复审修复，旧 `ai-reply-repair-20260915T171621Z` 不作为可发布候选。当前候选由 `outputs/ai-reply-repair-20260915/candidate-current.json` 指定；实际验证与发布状态只读取[复审收尾记录](../outputs/ai-reply-repair-20260915/review-fixes-20260916/closeout.md)。实现与运维约定见[额度提问与回复恢复](ai-reply-repair.md)。

新候选继承下方已发布的结算手机前端。不能覆盖回商品档案恢复时期的旧前端，也不能把历史259项测试或“第二轮模型结果待读”的旧交接文字当成当前验收。正式回放使用 `formal-report.json`，只有与当前镜像、源码和BUILD绑定的原始回执通过才可继续发布；未知调用只读取同一单元，不重复执行。

## 历史前端：结算手机优化已上线（2026-09-15 23:53 UTC）

用户明确授权发布和 Neat Freak 收尾。已发布 `settlement-mobile-20260915T235203Z`，入口 `index-DAT30v5h.js`，持久镜像 ID `sha256:522558352e8f85bebb2dc31b8a74f307838039dc7ea8c6bfe177116858f41012`。手机字段16px/44px、稳定输入焦点、同DOM纵向账号卡片与弹窗滚动优化已在线；桌面表格和商品档案双向搬运保留。当前源及摘要由 `outputs/frontend-current-release.json` 登记，验证见[发布入口](../outputs/settlement-mobile-20260915/verification-record.md)。

运行容器仍来自 `settlement-release-20260915T081847Z`，启动时间保持08:30:39、restart0；manifest指向新的手机前端镜像，这是原子静态发布的预期状态。352个镜像文件、发布前310个保留文件（含79个后端文件）、14项即时连续性、21项运行/回退核验通过；两公网各40个活跃资源哈希一致、ready1501。23:53:27～23:56:09 UTC发布后日志1064行，150行心跳，错误/Traceback均0。真实iPhone系统键盘和缩放手感仍待真机确认。

112份完整构建源已保存在本地成功发布单元与云端同名单元的 `frontend-source/`。回退目录 `_rollback/settlement-mobile-20260915T235203Z` 独立保存旧入口、代际清单、原manifest和冻结脚本，回退只切前端与镜像指针，保留现库和新旧资产。53项定向测试及双引擎证据与发布资源匹配；公网资源另经WebKit和隔离实际API复验通过。没有重启后台、修改真实账单/收款/账号配置或混入33份任务外维护源差异；Git未提交、未推送。收尾见[Neat Freak记录](../outputs/settlement-mobile-20260915/neat-closeout/closeout.md)。

## 历史业务基线：快速结算工作台（2026-09-15 08:30 UTC）

用户选定“A快速表格＋C合作人收款＋B最终核对”并要求修改后上线。本轮运行和manifest已切至 `xianyu-ai-manager:settlement-release-20260915T081847Z`，固定ID `sha256:8c4173f6bdfd45be3e79841eb2fec712d08dc5ee446fbcf4b1248ef29cae66b7`，启动时间 `2026-09-15T08:30:39.258877075Z`。只执行一次app-a加载、exit0，12项即时部署通过；08:52 UTC收尾时再次只读核对15项运行/回退检查通过，启动时间保持、healthy/ready、自动restart0，366个运行文件匹配。文档、项目记忆及任务缓存处置见[Neat Freak收尾记录](../outputs/settlement-workspace-20260915/neat-closeout-20260915/closeout.md)。

默认展示各账号最近已结束账期，费用行内填写并即时试算；保存所选草稿后在最终金额核对单集中确认。合作人一次实际转款可按旧账优先分配至其全部已确认历史账单，允许手调，后端整笔原子提交并支持同请求重试。原逐账号分档、退款口径、历史冻结、单账收款及撤销保留，CSV金额现为元。操作步骤见[结算使用说明](settlement-center.md)。

前端15项交互、后端8项合并收款专项及12项既有服务回归通过；基线40个入口/资源复现、正式TypeScript/build、云端实际17路由和新旧镜像兼容通过。实际浏览器连接断网候选的真实接口，验证550＋320＝870元，登记600后未收270元；提交成功后丢响应再重试仍只有2条收款，页面错误0，桌面/手机无整页溢出。本机iCloud的完整DB导入检查超时记录保留，最终DB/页面验收在隔离候选通过，未把超时写成成功。

两个正式域名主页200、ready1501、17结算接口及匿名401通过，每域名39个本代资源均200且哈希一致。没有新迁移，保留1501和六张结算表；生产副本72张原表内容保持。备份69,890,048字节、0600、quick_check正常。原3套模板、9个账号配置仍在，没有代确认真实账单或登记收款。

当前回退目录 `_rollback/settlement-release-20260915T081847Z` 和云端 `/home/ubuntu/settlement-release-20260915T081847Z` 均需保留，备份 `/app/backups/settlement-release-20260915T081847Z.sqlite3` 位于持久卷；回退仅切镜像，不还原旧库。完整证据见[工作台发布记录](../outputs/settlement-workspace-20260915/verification-record.md)。首版062208Z及其回退/失败/收尾证据仍在[首版记录](../outputs/settlement-release-20260915/verification-record.md)，不再代表当前页面和运行版本。

维护源真实根已搬到iCloud文稿下“文稿 - 橙·轩Mac/咸鱼监控台”，项目AGENTS与私有记忆保存现行路径。保留混合工作树，未commit/push/reset或删除旧材料；不要从旧Documents路径不存在推断丢失源码。登录与聊天的真人平台验收继续按各自任务证据处理，不能由结算健康状态推导全部账号恢复。

## 历史：七天结算中心发布前开发验证（2026-09-15）

用户明确要求执行并保持UI一致性。新增侧栏「结算中心」，每个账号使用监控台同期净营收，扣无关商品收入和对方自付擦亮费后按可配置档位累进分成；各账号先算、再按合作人汇总。支持固定七天账期、规则模板和下期生效、固定/自动/人工排除、草稿审阅确认、冻结历史、作废重建、分次收款及幂等重试。已确认应收与未确认预计金额分开展示。

维护源新增`services/settlement.py`、`settlement_api.py`及前端页面，原订单统计实现未改，既有路由保持；`schema_migrations.py`追加六张结算表的`2026091501`。结算19项、原后端28项及4 subtests、前端13项定向回归通过，类型检查、构建与实际浏览器合成数据操作通过。桌面1440/手机390无整页横向溢出，真实API账单保存、确认、120元部分收款与CSV导出已验证。

该开发阶段仅完成维护源与隔离验证，当时未发布云端。随后于06:26 UTC按[首版发布记录](../outputs/settlement-release-20260915/verification-record.md)完成上线，并被本页上方08:30 UTC快速工作台版本继承；不能把开发整树或早期静态构建当作已审核发布物。详见[使用说明](settlement-center.md)、[API契约](settlement-api-contract.md)与[开发验证记录](../outputs/settlement-center-20260915/verification-record.md)。下面生产及固定回复任务记录原样保留。

## 历史固定回复：小小杂货铺链接更新（2026-09-16）

2026-09-16 09:39:35 UTC，`unified-reply-link-20260916T093931001069Z` 已实际完成小小杂货铺链接替换并独立回读：仅修改主固定回复1处及原文相同的10条关键词回复。分享块采用用户提供的新内容；前缀、后缀、固定回复开启、AI关闭、reply_once=0、无图片以及确认收货／交易成功、自身消息、回执和重复事件排除均保持。该次未重启或部署源码；当前两个固定回复账号的运行态以前页首节为准。

09:46:26 UTC收尾只读复核13项通过，新文案摘要、六组受保护配置、两份运行源码、原容器及04:16:19启动时间保持；持久回退备份572字节、0600且身份与新旧内容一致。09:39:35～09:46:26自然日志7478行未截断，固定回复成功1次、未确认0次、错误和Traceback均0。事件未单独分类为待付款，不能把这一条成功回执扩展成待付款专项或长期稳定性验收。

六项合成SQLite定向回归、编译和Ruff检查重新通过；只读收尾不重复apply，不修改买家消息或真实账单。公网首次两次探针超时，补查状态与最终治理结果从[本次收尾](../outputs/unified-reply-link-20260916/neat-closeout/closeout.md)读取，不以内部healthy代替公网可用性。完整原始执行与回退入口见[链接修改记录](../outputs/unified-reply-link-20260916/verification-record.md)。

9月15日恢复开关及当日收尾仅作历史，保留[原恢复记录](../outputs/unified-reply-restore-20260915/verification-record.md)与[原收尾记录](../outputs/unified-reply-restore-20260915/neat-closeout-20260915/closeout.md)。旧`ops/restore_unified_reply_settings.py`锁定旧文案和旧运行源码，不能直接用于当前链接；不删除它或放宽其历史校验。指定店铺例外仍优先于历史全账号AI on，当前操作约束见[运维手册](operator-runbook.md)。

## 历史运行：聊天稳定性激活与法国账号灰度（2026-09-15 03:52 UTC）

用户在候选交付后回复OK，批准追加一次应用重载。本轮只执行一次app-a重建，运行及manifest为
`xianyu-ai-manager:chat-stability-20260915T030940Z`，固定ID `sha256:a15474723824096741ee8d14458afed13d45b8ac699d57d6f9019253fa17c797`。
启动时间 `2026-09-15T03:50:15.543585579Z`，healthy、自动restart0、11项后验通过；QR、静态、扩展
保留，迁移1403、账号策略、原AI配置、代理和其他服务一致。

当时备注含“法国”的账号已单独热启用chat_stability_rollout，实际匹配1/10；其余账号不扩围。该账号已于2026-09-17按用户决定关闭AI并转固定回复，因此本段只作历史，不可据此重新开启AI。首次
观察灰度账号新增1行received入站及1行succeeded回复记录。03:52双公网ready、三类静态资源哈希一致，
8账号连接及初始化完成，状态8 success／2 manual_reauth_required。启动期4行连接相关ERROR、0 Traceback；
中间临时failed态在最新回读已消失，未因此再次重载。

权威入口：[聊天稳定性生产激活](../outputs/chat-stability-activation-20260915/verification-record.md)。持久
回退目录 `_rollback/chat-stability-activate-20260915T034835Z`，disable-canary.sh只撤回独立开关，镜像回退
另需明确重载授权；数据库备份 `/app/backups/chat-stability-activate-20260915T034835Z.sqlite3` 完整性正常。
未执行生产回退、旧库恢复或主动测试消息。自然Token更新、真人验证恢复与风控／延迟改善仍待自然样本。
当时并行指定店铺固定回复恢复仍是独立任务；目前两个固定回复账号的现状以前页首节和运维手册为准，旧候选“未上线”状态是历史。

## 历史：指定店铺统一回复工具已备好、当时尚未执行（2026-09-15）

用户最新要求恢复既定固定回复店铺：买家消息及待付款等订单事件发送原商品链接全文，确认收货／交易成功仍排除，其他账号保持现状。本次单店铺要求优先于9月14日的全账号AI on配置。03:39 UTC线上实读该店铺default_replies.enabled=0、ai_enabled=1，原文案哈希和事件入口仍在；对应停发原因是固定直答开关关闭。不要据此关闭其他账号AI或重跑全账号切换。

恢复工具已保存为`ops/restore_unified_reply_settings.py`：只在单个事务中恢复目标enabled=1、ai_enabled=0，保存两个旧值、核对其他设置未变并提供定点回退；生产源码哈希漂移即停止，既有去重记录全部保留，无应用重载。临时SQLite验证7项通过（含原样回退和失败整事务撤销）、AST与Ruff通过。后续只读SSH调用被工具安全检查拦截，本轮没有生产写入、回退或真实消息发送；该工具尚未执行云端模式。必须以实际执行和回读结果确认恢复，不能把脚本准备完成写成已恢复。

## QR工具入口与专用校验（2026-09-15）

回退入口源码核验已补齐：`rollback.sh`实际指向`activate-reviewed.py`，其哈希与维护版完全一致；保留的旧`activate.py`与PREPARED执行版一致。原收尾探针固定比较旧文件，造成单项误报；原始FAIL/LIMITED收据保留。后续使用只读工具`ops/verify_qr_rollback_entry.py`，不执行回退入口。5项回归、Ruff和独立只读审查通过，云端只读结果为PASS，见[工具访问排障记录](../outputs/tool-access-diagnosis-20260915/README.md)与同目录`rollback-entry.json`。

用户补充目录授权后，04:26 UTC已从`/mirasim/skills/neat-freak/SKILL.md`完整读取4.0.0正文，原生真身为`/Users/mac/.mirasim/skills/neat-freak`；后续正文和专用工具均直接使用该目录，项目AGENTS已固定入口。旧`/codex/skills/neat-freak`跨根链接仍报越界，不再沿用。已运行专用身份、索引和记忆校验，并修正本项目一处相对时间表述；其他项目16条失效来源保持范围外。结果见[授权后专用校验](../outputs/tool-access-diagnosis-20260915/neat-validation-20260915/closeout.md)。平台安全状态拒绝的内部原因仍未知，追加线上只读请求两次被拦截且未执行；此次续接无重载、部署、回退或账号修改，不覆盖上方独立任务的生产状态。

## QR发布收尾核验（2026-09-15 03:41 UTC）

生产仍为下方已激活的QR full镜像，容器和02:29:38 UTC启动时间保持；281个运行文件哈希、10账号相关配置、挂载与迁移1403一致，双公网ready及入口/账号页资源匹配，最近10分钟错误/Traceback均0。当前会话聚合8 success/2 manual_reauth_required，仅为带时间状态，真人扫码仍单独待验收。本轮无应用重载、部署、回退或账号修改。

QR三目录253文件共6,510,682字节未发现可确认删除的缓存，发布/失败/回退证据全部保留，删除0项。项目记忆与文档原件已归档并更新，保留下面并行聊天稳定性候选的未上线状态。当前Neat Freak入口因符号链接越出授权目录不可读，本次按可访问规则限定收尾，未运行该技能专用校验。回退wrapper授权保护、备份完整性和镜像存在性通过；其实际入口源码与维护版的一致性补充读取被工具拦截，保留核验缺口，勿据保存的旧执行原件哈希不同误判生产异常。详见[QR发布收尾记录](../outputs/qr-login-closeout-20260915/closeout.md)。

## 待激活：聊天稳定性候选已完成验证（2026-09-15 03:12 UTC）

用户批准执行聊天稳定性计划。核心后端已实现账号发送队列、真实事件去重与持久发送保护、统一平台
ACK、同设备／代理的登录交接、旧结果版本保护、探测合并和续期任务／Cookie 原子提交。独立名单开关
默认关闭，现有 AI 设置不变。维护源 145 passed／28 subtests；最终生产基底镜像 86 项隔离回归、默认
ENTRYPOINT 实际启动、旧镜像读写合成库均通过，无新增迁移。

候选 `xianyu-ai-manager:chat-stability-20260915T030940Z`，ID `sha256:a15474723824096741ee8d14458afed13d45b8ac699d57d6f9019253fa17c797`。
03:12 UTC 生产仍为下方已激活的 QR full 镜像，启动时间仍 02:29:38 UTC，healthy／restart0，九项源码／
静态基线哈希与双公网 ready 通过。本轮没有生产重载、灰度配置写入或买家消息发送；唯一 QR 重载许可
已在另一个任务使用，不能继续把它用于本候选激活。

权威入口：[聊天稳定性交付记录](../outputs/chat-stability-20260915/verification-record.md)；配置与边界见
[聊天稳定性说明](chat-stability.md)。只有 `030940Z` 候选通过；`025409Z` 超时和 `030157Z` 缺生产依赖
的失败记录保留，勿直接使用。后续先取得追加应用重载许可并现场核对基底，再执行单账号灰度；真实
风控改善、消息接受率与人工验证恢复仍待验收。不能把候选验证通过记成已上线。

## 当前运行：QR后端已通过一次应用重载激活（2026-09-15 02:29 UTC）

用户明确允许“只重载一次闲鱼应用”。已执行且仅执行一次app-a重建，运行镜像和manifest均为`xianyu-ai-manager:qr-login-atomic-20260915T015834Z-full`，QR运行哈希`8a520d104c298196c99bad337afc61194403eb9ab5bd312a1148f4172aa430e5`。两项核心修复已生效，前端保持原子发布后的版本。云服务器及其他服务未重启；环境/网络/端口/挂载、10账号相关配置和迁移1403保持。新进程02:29:38 UTC启动，healthy/ready，额外自动重启0。

02:30 UTC两个公网ready及页面资源哈希通过，7个不同账号有WebSocket重连成功，28次正常心跳响应，窗口737行日志错误/Traceback均0。原3个manual_reauth_required记录保留真实状态。备份位于持久卷`/app/backups/qr-login-activate-20260915T022641Z.sqlite3`，回退目录`_rollback/qr-login-activate-20260915T022641Z`；任何再次重载须另行明确授权，本轮没有执行现网回退。详见[QR后端激活记录](../outputs/qr-login-activation-20260915/verification-record.md)。下一步是账号持有人刷新网页后生成新二维码并实扫验收，不能继续写“后端等待授权/未激活”。

## 历史：QR前端原子发布，后端当时尚未激活（2026-09-15 02:05 UTC）

已按“不重启服务器、不影响生产状态”的要求保持现有进程，只原子发布网页QR的`interrupted`提示。运行容器仍为`browser-pairing-resume-20260915T001515Z`并叠加新静态资源；部署manifest指向持久UI-only镜像`qr-login-atomic-20260915T015834Z-ui`，供未来重建使用。当前首页入口`index-lbeUypqZ.js`，账号页`AccountList-Byjeqh0f.js`。双公网ready及三类资源哈希通过，PID/启动时间/restart0/环境/数据卷/10账号配置/迁移1403保持，全部旧资产保留。

CookieConflict和提前success两处后端修复已经构建为`qr-login-atomic-20260915T015834Z-full`，无网络且无生产卷的临时容器42项测试通过，但**未在生产进程生效**。现有单worker无Python热加载入口；立即生效仍需一次应用重载及账号连接重连，云服务器无需重启。当前3个manual_reauth_required记录未被篡改成成功。不要只凭候选文件存在就宣称扫码核心修复已上线。

成功发布单元`qr-login-atomic-20260915T020435Z`；回退为云release下`_rollback/qr-login-atomic-20260915T020435Z/rollback.sh`，只回静态与manifest，不动数据库或重启。首次挂载列表顺序误报触发的回退已验证成功，证据保留。见[QR原子发布记录](../outputs/qr-login-atomic-20260915/verification-record.md)及`FRONTEND_DEPLOY.json`/`POSTCHECK.json`/`public-verification.json`。本轮未commit/push，未启动真实扫码验收；后端激活仍是下一步。

## 当前运行：扩展 1.2.4 人工验证同配对续跑（2026-09-15）

云生产 APP_A 当前镜像为 `xianyu-ai-manager:browser-pairing-resume-20260915T001515Z`，迁移仍为 `2026091403`。收尾复核容器 `running/healthy`、重启 0、`OOMKilled=false`，数据库与 CookieManager readiness 正常，两个公网域名均返回 HTTP 200 `ready`。生产 `reply_server.py`、`browser_extension_pairing.py` 与两份扩展 ZIP 哈希均匹配发布候选；扩展版本为 `1.2.4`。

手动扩展导入遇到闲鱼消息页 `human_verification_required` 时，配对现保持在非终态 `verification_required`，不再直接烧毁。扩展把配对束只放在 `chrome.storage.session`，自动打开或聚焦 `https://www.goofish.com/im`，并在标签页、Cookie 或一分钟兜底事件后使用同一配对重试。身份不匹配、无效 Cookie、非法访问和过期仍失败关闭。前端继续轮询同一配对并显示黄色人工验证提示；滑块期间不要重新创建配对。

门禁：后端定向两套各 `16 passed + 2 subtests`，扩展 `16 passed`，账号页 `55 passed`，TypeScript/Python 编译、Ruff、静态两代保留及隔离断网启动均通过。回退目录为 `/opt/app-suite-cloud/releases/cutover-20260827/_rollback/browser-pairing-resume-20260915T001515Z`，只切旧镜像，不用旧库覆盖新业务数据。发布证据见[人工验证续跑发布记录](../outputs/browser-pairing-resume-20260915/releases/browser-pairing-resume-20260915T001515Z/verification-record.md)，正式收尾见[Neat Freak release closeout](../outputs/browser-pairing-resume-20260915/neat-closeout-20260915/closeout.md)。仍待账号持有人用实际 `1.2.4` 完成一次消息页滑块，确认同一配对自动转成功并恢复监听；发布健康不替代该真人平台验收。

## 历史收尾：全部10账号 on，临时产物已清理（2026-09-14 14:40～14:45 UTC）

14:38 UTC只读核验10/10账号quality_mode为on、两组显式名单全覆盖，固定事件直答截断项为0；同一`ai-quality-20260914T121845Z`、9份任务源码匹配发布清单、迁移1403、完整性ok、running/healthy/restart0。最近10分钟626行心跳、错误/Traceback均0；14:40 UTC双公网复查200 ready。首次HTTPError记录保留，未确定原因，未据此重启生产。

14:45 UTC完成88项字节码缓存清理，并将7份过期组装目录的4046个非缓存文件完整压缩归档、逐文件核验后移除原目录。最终冻结/已发布候选、旧失败源码、HTML、账号/业务数据及云端有效回退依赖全部保留。历史组装脚本引用的旧目录需从归档恢复再使用，详见[全账号启用后收尾与恢复说明](../outputs/ai-conversation-quality-20260914/all-accounts-on/neat-closeout-20260914/closeout.md)。项目记忆按本次明确授权同步；Neat Freak入口访问受限，官方技能校验未运行，完整业务质量仍未整体结项。

## 当前运行：全部10账号新版回复链 on（2026-09-14 13:44 UTC核验）

用户最新明确要求全账号on。本轮13:43:25 UTC已将现有10账号全部纳入质量与订单闭环显式名单，质量模式及订单闭环为on，实际quality_mode回读10/10。镜像仍为`ai-quality-20260914T121845Z`，9份后端哈希、账号AI配置和平台模型配置不变，迁移1403、完整性ok、容器healthy/restart0。1项旧固定账号事件直答的enabled关闭，原文案/图片/once保留，以解除AI前的固定回复截断；其他默认回复未变。

独立检查双公网200 ready/1403；重建后检查窗口1173行日志、88行心跳、错误0、Traceback0。监听启用配置10份不等于已对10个账号完成真实平台会话验收。新账号不自动入名单，人工暂停及登录/商品归属检查继续有效。首次预检因磁盘单账号on而进程shadow在写前停止，核明后随本次全账号指令应用。

本次配置回退为`/opt/app-suite-cloud/releases/cutover-20260827/_rollback/all-quality-on-20260914T134304Z/restore.sh`，恢复之前实际运行模式/名单和固定直答开关，同镜像保留当前数据库。详情见[全账号启用记录](../outputs/ai-conversation-quality-20260914/all-accounts-on/verification-record.md)。用户先前单账号自行执行安排已由本轮授权替代，不再待其运行旧脚本。完整语义/成本/延迟、真实纠错、图片/CDN及历史影响审计仍未整体结项。

## 历史收尾快照（2026-09-14 13:06 UTC核验）

线上仍为`xianyu-ai-manager:ai-quality-20260914T121845Z`、迁移`2026091403`，running/healthy、重启0、SQLite完整性ok；13:03 UTC双公网均200 ready，9份任务后端源码与已发布清单一致。新质量名单唯一命中已开启AI的既定目标账号，实际仍为`shadow`，其他账号新质量模式off。10份账号AI配置均开启。

用户已明确授权该单账号切到on，随后接手自行执行；`enable-france-quality-on.sh`已作为会话附件交付并通过Bash及两层Python语法检查。13:06 UTC未见on模式或成功收据，本轮没有再次切换、重启或部署。后续先读实际运行模式及`_rollback/france-quality-on-<timestamp>/result.json`，不把授权、交付或脚本SUCCESS文案当成已执行。

当前最近10分钟日志有1条Token刷新失败（`token_refresh_loop`）、0个Traceback；根因与影响未在本轮确认，不能沿用部署初期的错误0。本地672个冻结候选文件保持一致；维护源`reply_server.py`后续浏览器导入改动保留，不混入已部署版本。工作树和历史证据均保留，未commit/push或清理。

详见[部署与交付收尾](../outputs/ai-conversation-quality-20260914/neat-closeout-20260914/closeout.md)。Neat Freak技能入口越出授权目录，未完成该技能官方校验；本轮按可访问规则同步证据、文档与私有记忆。任务0～7的完整语义质量、真实纠错、图片/CDN和历史影响审计仍开放。

## 部署时快照：AI会话质量代码已发布（2026-09-14 12:26 UTC核验）

用户要求“你先部署上线吧”后，12:20 UTC已切到`xianyu-ai-manager:ai-quality-20260914T121845Z`，生产迁移`2026091403`，容器running/healthy、重启计数0、SQLite完整性ok。新质量链为原定单账号`shadow`，不是直接接管买家回复；其他账号新质量模式off，10份既有账号AI开关与部署前一致。后台回复纠错代码和接口已发布，知识候选仍需审核。

最终候选672文件无漂移；无网络无生产卷的实际启动、11接口及旧镜像读取/写入升级库通过。生产副本迁移1401～1403后59张原表内容不变、外键违规0。双公网入口JS/CSS/Keywords分包均200且哈希匹配，反馈接口未认证401。12:20:09～12:26:40日志窗口454行心跳、ERROR/CRITICAL=0、Traceback=0。Cloudflare统计脚本导致首页原始字节不同，去除唯一该脚本并规范标签间空白后HTML匹配；应用代码资产仍逐字节检查。

回退镜像`card-receipt-exclude-20260913`；持久回退目录`/opt/app-suite-cloud/releases/cutover-20260827/_rollback/ai-quality-20260914T121845Z/`保存原配置、数据库备份与`rollback.sh`，回退只切镜像/本次开关，不覆盖现库。证据见[部署核验记录](../outputs/ai-conversation-quality-20260914/release-review/ai-quality-20260914T121845Z/verification-record.md)。完整语义质量、真实买家生效、3类真实纠错、完整图片/CDN及历史空名单审计仍开放；任务0～7未整体结项。

## 历史会话质量续接检查点（2026-09-14 10:31 UTC，发布前）

生产最后核实为`card-receipt-exclude-20260913`、迁移`2026091302`、running/healthy/restarts0、SQLite integrity ok，09:00 UTC配置10份且10份AI开启；旧订单/额度名单各同一目标，新quality名单空且off。09:58 UTC再核四个源码哈希仍与捕获生产基线一致。Mac双公网在09:00 UTC为200 ready。证据在`outputs/ai-conversation-quality-20260914/baseline-verified-20260914.json`及`release-review/release-readiness-20260914.json`，不能用下方旧镜像覆盖该基底。

维护源已有会话事件、代次、结构化多事实、实际发送前问、统一候选回复与普通回复纠错。续接重点回归164 passed/51 subtests，记录`continuation-final-targeted.xml`；本地40段81轮真实临时DB正式入口严格回放，结构/运行/断言均零错误，记录`integration-strict-40-continued.json`。该40段provider是stub，质量分保持not_evaluated；此前94差异仍PASS的判定已撤回。真实provider分支的5轮`round4-mainline`已承接余额0，真实40段最终语义复核与视觉另看末次报告。

迁移候选现到`2026091403`：1401会话、1402反馈、1403补早期开发库已记1402之后新增的pending-generation与冲突确认列。生产未升级。反馈候选保留脱敏前文、适用/排除条件，潜在重复/冲突显式人工确认并绑定草稿与实时集合hash；AI回答不自行发布。前端截至27项+tsc通过后另分支仍补阶段选择，最终资产必须重新冻结并带末次测试。

发布/全镜像回退、真实买家灰度、至少3类真实纠错后新问法验证、空白名单窗口影响审计仍须独立证据。原包40段123事件未正常下载到Mac，不能把本地40/81当原包；控制事件及8类视觉覆盖未整体验收。任务0～7未整体结项。同步边界见`continuation-owner-note.md`，评测方法见[会话质量评测](ai-quality-evaluation.md)。

## 历史生产快照（2026-09-13 17:32 核验，已被上方取代）

- 当前镜像 `xianyu-ai-manager:force-unified-reply-20260913-171706`，迁移 `2026091302`；容器 running/healthy，重启计数 0，SQLite integrity ok，双公网健康。
- 11 份 AI 配置中 10 份开启。订单闭环与额度记忆两个白名单各含同一指定账号；该账号 AI 开启，另有 9 个非灰度账号 AI 开启。关闭新功能不等于关闭 AI 自动回复；当前也不是所有 11 个账号都开启 AI。
- 所有账号共用新镜像；固定关键词和诊断提示存在未受灰度开关限制的变化，因此不宣称非灰度账号完全保持旧行为。
- 后续热修只观察到关键词入口增加 `force_default` 判断：默认回复开启且 AI 关闭时跳过内置固定指导。本地维护源尚缺这处热修，发布前必须保留生产差异。其他三个任务文件与本地哈希相同。
- 首次发布曾出现空白白名单，随后纠正；是否影响期间真实买家消息尚待审计。部署脚本的迁移演练缺少 stdin 传递，日志未出现实际演练 PASS，原“迁移演练通过”结论撤回。
- 当前仅完成部署和基础运行核验；40 组多轮质量评分、截图事实闭环、重复追问率与 P95 验收仍 pending。

证据：[本次收尾记录](../outputs/neat-ai-release-20260913/closeout.md)。上层热修回退点为 `ai-reply-state-france-20260913-1630`；再退至 9 列旧版存在 SQL 兼容风险，旧 `--check` 不代表业务回滚通过。保留全部镜像和数据，本次未执行回滚。

## 2026-09-13 AI 会话状态系统发布历史

从 `shop-handoff-static-20260913-ui6` 派生 `ai-reply-state-france-20260913-1630`，复制四个任务 Python 文件，静态资源未复制。会话表新增意图、诊断阶段、事实与有效期字段；实现范围和未完成项见架构文档。原始发布日志保留在 `outputs/ai-reply-state-france-20260913T1630/`，以其中更正说明为准。

## 2026-09-10 全账号规则统一与回复出口拦截发布

该次发布基线镜像为 `xianyu-ai-manager:reply-guard-rule-sync-20260910T114953-0800`，迁移号为 `2026090201`。生产 10 个账号已统一为同一套 10 条启用全局规则，共 100 条；多余 6 条全局规则停用保留，商品级规则不变。客户可见文本在 `XianyuLive.send_msg` 最终出口统一检测指定词族及大小写、空格、标点分隔变体，命中时只发送固定兜底文案：`您好，请直接说下需求，我来帮您处理。`；覆盖生成回复、FAQ、关键词、固定系统回复、转人工和重答。

验收：规则事务排练与回滚 `PASS`；10×10、规则集合一致、商品级规则保留、SQLite `integrity_check=ok`；定向回归 `31 passed / 4 subtests`；容器 `running/healthy`，双公网 readiness=`ready`，发布后窗口 `traceback=0`、`error=0`、`heartbeat=100`、`token_fail=0`、重启 `0`。完整证据：`outputs/reply-guard-rule-sync-20260910T114811+0800/evidence/verification-record.md`；组合回滚：`outputs/reply-guard-rule-sync-20260910T114811+0800/rollback/rollback-all.sh`。

## 2026-09-01 AI 图片 CDN 兼容修复发布

该次发布运行镜像为 `xianyu-ai-manager:ai-image-cdn-fix-20260901-1652`，基于并保留回退镜像 `xianyu-ai-manager:probe-backoff-20260831-1216`。`_prepare_image_parts` 移除应用层图片像素宽高上限；仍保留 4 MiB 响应体、HTTPS/CDN 白名单、Pillow 解码、JPEG/PNG/GIF/WebP 格式与最多 4 张图片门禁，并按解码后的实际格式确定 MIME，以兼容 CDN 返回 `application/octet-stream` 的有效图片。部署前数据库备份完整性为 `ok`。

发布后容器 `running/healthy`、迁移 `2026082901`、数据库完整性和容器源码哈希均通过；双公网 `/health/ready` 均为 `ready`，最近 5 分钟 `ERROR/CRITICAL=0`、`Traceback=0`、listener 心跳行 `336`。完整证据：`outputs/ai-image-cdn-fix-20260901T162530+0800/evidence/verification-record.md` 与 `evidence/post-deploy-verification.txt`。生产回退 wrapper：`outputs/ai-image-cdn-fix-20260901T162530+0800/rollback/production-rollback.sh --check` 已通过，显式 `--execute` 回到 `probe-backoff-20260831-1216`。真实买家图片 URL/envelope 尚未到位，provider 真实单图成功仍待真人消息观察。

## 2026-08-29 AI 回复图片降级发布（15:30）

云生产 APP_A 切到 `xianyu-ai-manager:ai-image-fallback-20260829-152854`（基底 `pingroup-fix-20260829-144558`，仅 COPY `ai_reply_engine.py`，本地=staging=容器 sha256 三方一致）。修复：买家图片消息在 `_prepare_image_parts` 六种安全校验（provider 兼容/CDN 白名单/响应类型/解码/像素/格式）任一失败时，不再放弃整条回复——两处调用点（订单感知主路径+legacy）捕获 ValueError 降级为无图：纯图片消息回固定引导「图片我这边看不了，麻烦文字描述下问题」并落 draft，混合消息走无图正常生成；warning 记录具体失败原因（固定文案）。校验零放宽，失败图片绝不进模型。门禁：全量 `pytest tests/` 1103 passed + 205 subtests（基线 1101+2）、2 条新测试反向验证、Ruff/py_compile 过。发布后：`DEPLOY_APP_A=PASS`、容器 healthy、拼团修复标记仍在（派生链未丢）、部署后 4 分钟日志无 traceback、心跳/API/邀请桥轮询正常。观察项：ValueError 归零（历史 ~20 次/天）+ 新 warning 的 reason 分布首次揭示实际失败原因。回滚 `outputs/ai-image-fallback-20260829T152854+0800/rollback/rollback.sh`。

## 2026-08-29 拼单发货修复发布（14:48）

云生产 APP_A 切到 `xianyu-ai-manager:pingroup-fix-20260829-144558`（基底=部署时刻运行镜像 `browser-ext-1.2.3-20260829-0745`，仅 COPY `order_sync_service.py` / `XianyuAutoAsync.py`，容器内 sha256 与维护源工作树一致）。修复：`classify_order_business_type` 认识拼团单（bizCode=="6000" 或含 "pinGroup" → ordinary，失败关闭语义未放宽），一处改动同时修热路径门禁 / send-message 门禁 / 30s 轮询 / 对账重发器四条链路；热路径 2/4/8s 退避重试扩展到 `order_business_type_unconfirmed`。门禁：全量 1101 passed + 205 subtests、3 条新测试反向验证、Ruff/py_compile 过。发布后：`DEPLOY_APP_A=PASS`、双公网域名 ready、迁移 `2026082502` 不变、启动切片零错误、心跳恢复、「跳过非普通业务类型」拦截日志归零。存量 ~10 笔按用户拍板随修复自动收敛（幂等不重码；已发过链接的等买家点击，本地已发×平台待发货走 600s 对账重发器，过期账号上的等重登）。退款单（尾号 005037）系统正确拒发，留用户人工处理。回滚 `outputs/pingroup-fix-20260829T144558+0800/rollback/rollback.sh`。

## 2026-08-29 发货链路提速 + 破自锁发布

云生产 APP_A 切到 `xianyu-ai-manager:ship-speedup-20260829-072150`（基线 `p0p2-observability-20260828-2120`，仅 COPY `XianyuAutoAsync.py` / `invite_bridge.py` / `invite_bridge_poller.py`，sha256 与维护源 HEAD `b0d6f4c` 一致）。同买家待发货 fan-out（≤5 / 15s 冷却 / 前 2 页）、仅 `order_not_observed` 的 2/4/8s 核验重试、每 600s 每账号 ≤5 笔对账补发货（只补免拼+虚拟发货，不重发码）；mark-fulfilled 本地已发时先回查平台再决定补发。门禁未放宽。按用户拍板未修存量卡单、未代点确认。公网 `/health/ready` = ready，迁移 `2026082502`。回滚 `outputs/ship-speedup-20260829T072150+0800/rollback/rollback.sh`。下一笔真实新单才是现网速度金丝雀。

并行会话把邀请服务发货聊天改成只发兑换码+使用地址（Web `invite-fulfillment-web:fulfillment-copy-20260829`，迁移 015），不在本仓库。

## 2026-08-26 运营概览营收趋势图恢复早上版本发布

依据用户反馈（早上版本观感优于晚间改版）把营收趋势图恢复到 2026-08-25 早上基线 `91bf92a`，其余晚间改版全部保留（hero 左列 flex 布局与 4 指标含客单价、商品成交榜合并、客单价分布、买家构成、账号贡献、BusinessInsights 静默跟刷不动）。恢复内容与 `91bf92a` 字节级一致：折线 linear→monotone（线宽 2.5、去 activeDot）、撤销 `ReferenceDot` 峰谷图上标注（连带 TrendMarkerLabel/anchorFor）、渐变 0.32、网格恢复虚线、柱 fillOpacity 0.28 圆角 [3,3]、图高 192→174px（Dashboard 的 Suspense 占位同步）；`getTrendHighlights` 移除 `peakAmount/lowAmount` 扩展，两个测试文件同步回退（峰谷标注用例删除、ResponsiveContainer mock 恢复简单版）。维护源提交 `b329c44` 已推送 `origin/main`。

纯前端静态发布、零停机、后端零动作零重启（PID `6309` 不变）：候选=生产基线 `fcd1182`（前端关键路径性能优化已在线）+ 仅本次恢复，代际链条核验维护源上一代==生产当前代；32 新资产 `rsync --ignore-existing` 增量落盘（assets 226→258、逐一 SHA-256 一致），`index.html` 与 `.asset-generations.json` cp+mv 原子替换（入口 `index-COZcVS0D.js`→`index-B3QLJzmi.js`）。门禁：tsc 零错误、定向 3 测试文件 33 passed（单 worker）、vite build + verify:build orphaned=0；全量 vitest 按共机重活禁令未跑。发布后本地/公网 readiness `ready`、迁移 `2026082502` 不变、单 `8091` listener、本地与公网 HTML 及入口 JS 哈希一致、`DashboardCharts-BDQ3GYMP.js` 公网 200、`rollback.sh --check=PASS`。证据位于 `outputs/trend-restore-20260826T014313+0800/`，回滚单元位于生产 `_rollback/trend-restore-20260826T014313+0800/`（纯静态回切、无需重启）。

## 2026-08-25 仪表盘图表区重组与账号贡献聚合发布

本轮把仪表盘优化发布到生产（20:52-20:59，晚于当日 L3 与 Toast 发布）：后端 `db_manager.py` 的 `get_order_analytics` 新增 account_stats 聚合（`6b2edbc`，按 `cookie_id` 分组、`COALESCE(NULLIF(c.remark,''), o.cookie_id)` 备注优先命名、金额降序 Top 20，沿用既有 from/where 子句继承用户隔离与净销售口径）；前端静态整代切换到维护源 HEAD `61437f7` 构建产物（入口 `index-CqWHdiEA.js` / `index-D3VyG5-z.css`）。仪表盘重组内容：商品销量排行与下单占比合并为「商品成交榜」（销售额/订单量切换）、新增客单价分布直方图（前端按订单实付分五档）、买家构成环形（复购/单次）、账号贡献 Top 6；地区分布下线（生产 30 天 7236 笔订单 `receiver_city` 全空）；HeroTrend 与 BusinessInsights 视觉中性化（图标统一灰、频次分布统一 ShareBars），BusinessInsights 在仪表盘摘要指纹变化时静默跟刷（15s 轮询数据不变则不发请求、失败保留旧内容）。整代构建同时带上并行会话当日完成的 UI 一致性批次 A（`08abe07`）与批次 B（`4117f14`，全站 ConfirmDialog 替代原生 confirm），均已过各自门禁。

部署为在线原子（未预卸载 LaunchAgent）：部署前归因确认生产 `db_manager.py` 与维护源 diff 精确等于 account_stats 单一 hunk、无生产热修被覆盖；新资产 `rsync --ignore-existing` 增量落盘（旧代资产保留），`index.html` 与 `db_manager.py` cp+mv 原子替换后一次受控 kickstart。门禁：后端 `1017 passed / 201 subtests`（≥ 基线，skipped=0）、Ruff 全绿、前端 tsc 零错误、vite build 通过、仪表盘相关 37 用例全过。生产核验：新 PID `69388`（20:55:58）、单 `8091` listener、本地/公网 readiness `ready`、迁移 `2026082502` 不变（本次无迁移无 DB 写入）、公网入口 SHA256 与本地一致、4 个账号 listener 心跳正常、日志无新增 ERROR（「缺少 cardList」为部署前既有的平台侧周期现象，频次未恶化）；account_stats 同构 SQL 在冷备副本返回多账号真实聚合行。证据与可执行回滚位于 `outputs/dashboard-refine-20260825T205258+0800/`（`rollback/rollback.sh --check=PASS`）。

同日 22:28 依据用户预览反馈完成运营概览跟进发布（`64c373b`，纯前端静态、零停机不重启）：hero 网格 `items-end`→`items-stretch`、左列 flex 上下撑满（营收数字顶对齐、指标行钉底消除左上空白），指标 3→4 列新增「客单价」，列宽 5:7→4.5:7.5；趋势折线 monotone→linear 去平滑波浪假象，`ReferenceDot` 图上直接标注营收最高点（黄）/最低点（灰）+ ¥金额（口径与峰谷条一致仅已结束时段，金额全 0 不标、全相等只标峰值，近边缘自动换锚点），图表高 174→192px；`getTrendHighlights` 扩展 `peakAmount/lowAmount`，测试 mock 改为透传宽高使 SVG 标注可断言（新增 5 用例）。部署=32 新资产增量落盘（assets 131→163）+ `index.html` 原子替换（入口 `index-CqWHdiEA.js`→`index-DoyWuvdx.js`），后端零动作、PID `69388` 不变；公网入口哈希与本地一致、新入口 JS 公网 200、`rollback.sh --check=PASS`。证据位于 `outputs/hero-refine-20260825T222457+0800/`。发布前 22:05 曾发生整机过载事故（多会话并行重活叠加本会话后台全量 vitest，load 峰值 199、swap 10.1G/11.2G 近耗尽，cloudflared 被饿死致公网站点全部超时）：杀测试进程 + 用户关闭虚拟机后 22:21 恢复（load 22、公网 200），后端全程未崩（PID/心跳不变）。经验固化：生产与开发共机，全量前端测试等高并发重活不得在本机后台运行，改动门禁以定向用例 + 构建为准。

## 2026-08-25 扫码免密自动续签（L3 登录五阶段）发布

本轮把扫码免密自动续签五阶段（`7055de7`）连同审查优化（`330ab1c`）发布到生产：扫码成功落持久浏览器档案 `browser_data/user_<unb>` 并在 DB 标记 L3 记忆（迁移 `2026082502` 为 `cookies` 加 `has_l3_memory/l3_memory_at` 两列）；续签失效时免密快速进入优先于账密路径；`supports_automatic_refresh` 与 `auto_refresh_supported` 接受 L3 记忆为合法条件；失败纳入既有分层错误；CDP 接管仅在配置 `XIANYU_CHROME_CDP_ENDPOINT` 时启用，连不上或身份不符一律失败关闭。审查优化堵住四个缺口：免密续签以进浏览器前 Cookie 为基线，`cookie2` 与 `_m_h5_tk` 均未换新判 `session_not_renewed`（可重试），杜绝断网时旧 Cookie 被当成续签成功；「快速进入」按钮先探测存在性，iframe 加载而按钮缺失判 `fast_entry_unavailable`（单向 manual + 一次性告警），点击超时才可重试；CDP 建档失败不再 `mark_profile_ready` 虚标 L3，`has_l3_memory` 如实回写；浏览器启动失败的 `profile_in_use` 分类收窄到 ProcessSingleton/SingletonLock。

发布替换 8 个后端文件、新增 `utils/xianyu_l3_memory.py` 与 `utils/xianyu_slider_stealth.py`（2026-08-19 的滑块隐身账密自愈 `10fe06a` 随本轮一并上线，结束 Bundle A 的显式排除状态），`global_config.yml` 的 `TOKEN_REFRESH_INTERVAL` 3600→1800；前端静态整代切换，产物由 git worktree 检出 `330ab1c` 干净构建，未混入并行工作树改动。门禁：后端全量 `1016 passed / 201 subtests`（含 5 个新增优化回归）、Ruff 全绿、前端 tsc 零错误、L3 定向三文件 57 passed；迁移在生产数据库在线副本演练 `2026082401→2026082502`，integrity ok、外键违规 0。生产核验：PID `17178`（18:41 kickstart）、单 `8091` listener、本地/公网 readiness `ready`、迁移 `2026082502`、两账号 listener 心跳正常、重启窗口 8 处瞬时 WS 连接 ERROR 自愈、无 Traceback。真人 canary 按用户指令调整为部署后首次真实观察（下次扫码建档 → 约 10 小时后首次免密续签），观察项见 `BLOCKED.md`。证据与可执行回滚位于 `outputs/l3-login-deploy-20260825T183702+0800/`（`rollback/rollback.sh` + `db-backup` + `static-original`）。

同日 19:09 并行会话完成商品管理/知识档案全局 Toast 反馈的纯静态发布（`874a29a`，零停机、不重启、无迁移）：公网入口前移至 `assets/index-DX2cSsFw.js` 与 `assets/index-BsM2xUcO.css`，PID 不变，L3 的 AccountList UI 保留；证据位于 `outputs/knowledge-toast-20260825T190639+0800/`。

## 2026-08-25 Bundle A：AI 订单作用域回复、订单业务分类与告警收窄发布

本轮把维护源积压的后端能力按 7 文件候选（`XianyuAutoAsync.py`、`ai_reply_engine.py`、`db_manager.py`、`reply_server.py`、`schema_migrations.py`、`order_sync_service.py`、`invite_bridge_poller.py`）发布到生产：AI 回复引擎新增订单作用域对话（迁移 `2026081801` 为 `ai_conversations` 补插 `order_id/source/delivery_state` 三列、3 个索引并把存量行标记 `legacy`）、shadow 双跑指标与模型调用预算；订单同步新增 `classify_order_business_type`，自动发货与邀请轮询对非 `ordinary` 订单失败关闭；2026-08-19 的告警策略收窄正式上线（普通客户聊天静默，失败/拦截/人工复核与会话终态告警保留）。

候选从生产原件派生并保留当日上午的生产热修：消息 Token 探测透传 listener `device_id`（根治 `device_id_or_appkey_is_not_equal` 401，热修后零复发）、AI 出站失败日志记录 `OutboundRequestError.code`、仪表盘状态校验统一 `DASHBOARD_ANALYTICS_STATUSES`。滑块隐身账密自愈重登按失败关闭原则显式排除：候选移除 `_recover_via_slider_password_login` 及调用点，`account_session_refresh.py` 保持生产旧语义，`utils/xianyu_slider_stealth.py` 不部署；该特性当时留在维护源等待真机金丝雀（同日晚间的 L3 发布已将其随 `10fe06a` 一并上线，见上一节）。热修已回写维护源（含 `utils/xianyu_session_probe.py` 显式 `device_id` 支持）并补 2 个回归测试。

门禁：维护源全量 `996 passed / 201 subtests`、Ruff 全绿；候选 `py_compile` 通过；隔离树（生产代码 + 候选 7 文件 + 维护源 tests）`985 passed / 11 failed`，11 个失败全部映射到有意排除的滑块特性，零意外失败。生产核验：新 PID `79093`（14:16:27）、单 `8091` listener、本地/公网 readiness `ready`、迁移 `2026081801` 已应用且 health 仍报 MAX 版本 `2026082401`、SQLite `integrity_check=ok`、外键违规 0、存量 37302 行 legacy 回填、新语义对话行已实时写入、4 个账号 listener 重连、`AI_SHADOW_METRIC` 指标流正常、日志无 Traceback。

证据、patch、候选/原件哈希与可执行回滚位于 `/Users/mac/Documents/咸鱼监控台/outputs/bundle-a-20260825T133612+0800/`（`rollback/rollback.sh --check=PASS expected=candidate`；数据库无需回滚，迁移为纯加列，灾备冷备 `data/backups/pre-schema-20260825-141628-815287`）。

## 2026-08-24 自动发货成熟标准版发布

本轮把自动发货收敛为商品配置、资源库、发货记录三页工作台。资源类型是固定资料、一次一密、图片和固定 HTTPS POST 的幂等 API v1；空资源不可创建，商品的 `off/resource/invite` 选择原子互斥，显式资源失效时失败关闭而不回落关键词或其他资源。一次一密沿用 `cards.data_content` 与既有预留，TXT/CSV/逐行补货会对当前库存和全部历史预留去重；API Token 由 `SystemSecretCipher` 加密，公开读取与记录只返回遮罩。

履约载荷先持久化再发送，API 同键最多四次且只重放同一键；未知/冲突结果进入 `manual_review`。发货记录可查看遮罩历史，原样重发复用 committed 原载荷，不扣库存、不调用供应方，并要求确认。绑定或履约历史存在时资源只能停用，不能硬删。迁移为 `2026082401`，新增 API 操作、不可变载荷和重发账本表。

本轮未改 `/Users/mac/Projects/wo-f`、邀请桥合同、付款核验、mid ACK、真实绑定、库存或订单。候选使用生产数据库副本且 8 个账号全部关闭；生产发布只替换四个后端文件和维护源生成的静态资源，静态资源先行、`index.html` 最后，随后一次受控 LaunchAgent reload。

生产证据：PID `13548 → 88845`；本地/公网 `/health/ready` 均为 `ready`、迁移 `2026082401`；`8091` 单 listener；SQLite `integrity_check=ok`、外键违规为零、新表结构完整；启动 listener 数与 reload 前一致，无新 Traceback/CRITICAL/HTTP 5xx，关键表指纹在切换前后保持。具体运行数据只保留在本地发布证据中。随后静态-only 触控命中区修正未 reload 后端；最终公网入口为 `assets/index-DgjfWuPd.js` 与 `assets/index-CrHg7Yfi.css`，与本地 SHA-256 一致。

完整命令、红→绿、候选/公网截图、最终原件冷备、patch、验证记录和回滚演练位于 `/Users/mac/Documents/咸鱼监控台/outputs/delivery-center-20260824T192237+0800/release-candidate-v4/`；可执行回滚为该目录的 `rollback.sh`。工作树既有未提交资产保持原样，未 commit/push/reset/clean。

## 2026-08-23 商品同步 listener 注册隔离发布

根因是 `XianyuLive.__init__` 曾无条件写入 `_instances[cookie_id]`：全量和分页商品同步创建的临时 HTTP 实例会覆盖 `cookie_manager.py` 创建的长期 WebSocket listener，随后邀请桥可能得到一个没有在线 WebSocket 的实例。构造器现保留 `register_instance=True` 默认值供长期 listener 使用；`POST /items/get-all-from-account` 与 `POST /items/get-by-page` 都显式传 `register_instance=False`，临时实例关闭自己的 HTTP session 而不改变注册表。

回归覆盖两个同步入口和“临时实例不能替换既有 listener”，定向结果为 `84 passed / 4 subtests`，当时完整后端为 `969 passed / 197 subtests`。生产候选从生产原件制作，只原子替换 `XianyuAutoAsync.py` 与 `reply_server.py` 并受控 reload 一次；本地/公网 readiness、单 `8091` listener、SQLite integrity、日志窗口和隔离回滚均通过。

后续 2026-08-24 Delivery Center 发布继续保留这一护栏。2026-08-25 的只读复核确认当前 PID `88845` 运行的生产源码仍有条件注册和两处 `False`，两份后端与最终 Delivery Center 候选逐字节一致；本地/公网均为 `ready`、迁移 `2026082401`、SQLite `integrity_check=ok`，启动后日志窗口没有 `listener_unavailable` 或 `Traceback`。原始证据位于 `outputs/listener-registry-fix-20260823T210631+0800/`，回滚单元位于 `/Users/mac/Library/Application Support/XianyuManager Rollbacks/listener-registry-fix-20260823T210631+0800/`。

## 2026-08-22 商品知识档案覆盖语义发布

AI 结构化草稿生成现在以本次概览、商品标题、价格和详情重建完整草稿；成功后整体替换旧 `draft_json`，失败时保留原草稿。档案复制固定覆盖目标草稿，不自动发布，也不改变目标 `published_json`、历史版本或独立训练规则。

生产候选定向回归 `25 passed`，后端全量 `967 passed / 197 subtests`，前端定向 `3 passed`；生产发布经后端先换位、受控 reload/readiness、再切换静态入口完成。最终证据为本地/公网 `ready`、迁移 `2026081601`、单 `8091` listener、18/18 稳定探针和新旧入口资源哈希一致；回滚脚本在隔离 fixture 中实跑恢复五个入口文件。

证据、补丁和回滚分别位于 `/Users/mac/Documents/咸鱼监控台/outputs/item-knowledge-overwrite-20260822T110235/deploy-live-20260822T121906+0800/verification.md`、`/Users/mac/Documents/咸鱼监控台/outputs/item-knowledge-overwrite-20260822T110235/patch.diff` 和 `/Users/mac/Library/Application Support/XianyuManager Rollbacks/item-knowledge-overwrite-20260822T121906+0800/rollback.sh`。后续 2026-08-24 交付中心发布已重载相关后端，但当前生产源码仍保留上述生成/复制语义。

## 2026-08-19 普通账号待发货回退与过期会话隔离发布

普通账号订单列表明确返回 `platform_permission_denied` 时，订单同步会进入受约束的 `pending_only` 回退，并逐项校验订单、商品、买家、金额、数量和待发货状态；`lead`、`unknown` 或任一关键字段不一致仍失败关闭。会话已进入人工重登状态时，订单同步和邀请轮询返回或记录 `skipped_reauth`，不继续触发平台请求。

该两文件候选已原子部署；生产 `order_sync_service.py` 与 `invite_bridge_poller.py` 的落盘时间早于当前 PID `88845` 的启动时间，当前进程已经加载。验证记录位于 `outputs/autodelivery-fallback-atomic-20260818T123246+0800/evidence/verification-record.md`。代码发布不替代逐账号线上观察和一笔低金额真实订单金丝雀，这两项继续列为外部门禁。

## Historical Seller Auto-Rate Backfill On 2026-08-18 (Read-Only Gate)

The production candidate added only `db_manager.py`'s opt-in `allow_historical=False` guard and the standalone `backfill_auto_rates.py` operator tool. The default command opens SQLite with `mode=ro`, scans each enabled account through the existing order-list client for 365 days (up to 100 pages/2000 orders), counts exact `RATE` actions, and never imports the rating submitter or writes a task. Normal scheduler callers retain the enable-time boundary.

The latest production read-only scan completed full, non-truncated coverage for two enabled accounts while one returned `session_expired`, so the aggregate remained `incomplete=true`, `applied=0`, and `apply_allowed=false`. No historical task was created and no platform review request was sent; the already-running scheduler's later ordinary work is independent of this read-only scan. Exact account and task counts remain only in the local evidence.

Deployment used atomic per-file replacement without LaunchAgent reload. PID `42728`, one `8091` listener, local/public readiness `ready`, migration `2026081601`, and public entry `assets/index-BPyBD1ot.js` were unchanged by this rollout. The observed later PID/static/order-file drift was external to the two-file change and was preserved. Full commands, literal output, hashes, and rollback are in `/Users/mac/Documents/咸鱼监控台/outputs/auto-rate-history-20260818T000412+0800/`; production originals are in `/Users/mac/Library/Application Support/XianyuManager Rollbacks/auto-rate-history-20260818T000412+0800/`.

The apply phase remains blocked until the expired account is restored and a fresh default scan reports complete coverage for all three accounts. After an explicit confirmation based on that report, `--apply` may schedule only currently rateable, untracked orders with the existing 5-15 minute delay; it never submits reviews directly. Buyer-to-seller rating and any successful or ambiguous platform review reversal remain outside this rollout.

## Invite Confirmation Latency Repair On 2026-08-17

The installed production now handles a verified paid invitation order without waiting behind account-wide order synchronization or the invitation poller's global discovery scan. Numeric platform order IDs try the single-order detail endpoint first and fall back to at most five order-list pages. After that payment check succeeds, the event invokes a target-only `scan_once(discover=False, trusted_order_ids={order_id})`; the internal send-message route still performs its independent payment verification and keeps the existing idempotency and message-ACK gate.

The pre-deploy same-account observation took `55.094s` from the payment-status event to confirmation-message ACK. After the controlled reload, the same boundary took `2.926s`. One complete production ledger recorded a single-attempt `send_confirmation` in `0.859s`, buyer confirmation, a distinct single-attempt `send_fulfillment_message` in `2.571s`, and single-attempt `mark_fulfilled` in `3.467s`, ending in local `fulfilled`. No target confirmation/fulfillment operation created after the deployment remained pending, ambiguous, failed, or in review at closeout.

Only `/Users/mac/Library/Application Support/XianyuManager/XianyuAutoAsync.py` and `invite_bridge_poller.py` were replaced, followed by one controlled LaunchAgent reload. Local and public readiness stayed `ready`, migration remained `2026081601`, and one process listened on `8091`; database content, static assets, configuration, keys, browser profiles, uploads, and the separate invitation-service deployment were preserved. The exact commands and literal outputs are in `outputs/invite-confirm-latency-20260817T203138+0800/verification-record.md`; the runnable rollback is `/Users/mac/Library/Application Support/XianyuManager Rollbacks/invite-confirm-latency-20260817T203138+0800/rollback.sh`.

## 2026-08-18 仪表盘实时发布

生产仪表盘现在区分单日时段视图和多日日视图。`GET /api/dashboard/summary` 对单日返回 `trend_granularity=hour` 与保存的东八区下单时间桶，对多日返回 `day` 与日桶。界面补齐缺失小时，在可见且在线时每 15 秒刷新；后台请求失败保留最后一次成功状态；数字用 `NumberFlow` 动画并遵守 reduced-motion 偏好。

付款事件会在普通履约路径继续前持久化可信金额、数量和下单时间。仪表盘净销售额保留 `refunding`，排除 `refunded`/`cancelled`，重新计入 `refund_cancelled`；订单明细在计数、金额或状态分布变化时刷新。生产候选从维护源前端和三个限定后端副本按文件发布；数据库、迁移、配置、密钥、浏览器 Profile、上传和无关脏改动均保留。

新鲜证据记录本地/公网 readiness 为 `ready`、迁移 `2026081601`、单个 `8091` listener、`today -> hour`、`7days -> day`、后端仪表盘回归 `147 passed + 25 subtests`、前端 `29` 个文件 `183` 个测试。验证记录、候选哈希、桌面/移动截图、补丁和可执行回滚均位于 `/Users/mac/Documents/咸鱼监控台/outputs/dashboard-realtime-20260818T000823+0800/`。

## 2026-08-18 今日经营脉搏 UI 重排

仪表盘默认范围改为“今天”，范围控件统一为今天、昨天、近 3 天、近 7 天、近 30 天和自定义，并提供 `aria-pressed` 与 44px 触控高度。今日图只展示东八区已发生到当前小时的数据，峰谷和涨跌排除未结束小时；跨日范围结束于今天时也排除未结束日期，数据不足显示 `--`。桌面保持 KPI/趋势左右结构，移动端重排后在 390x844 首屏露出浅色分析区。

动效沿用已有 NumberFlow 与 Recharts 650ms 过渡，数据指纹不变时不重播；`prefers-reduced-motion` 下关闭页面淡入、旋转、脉冲和图表过渡。前端全量为 `29` 个测试文件、`188 passed`，TypeScript、构建、静态代际、扩展校验和四个视口的 ego-browser 验收通过。

本次只把维护源生成的静态候选按资源优先、`index.html` 最后顺序发布，没有重载后端。生产 PID `51419`、单个 `8091` listener、readiness `ready`、迁移 `2026081601` 保持；本地和公网 HTML 均引用 `assets/index-D8NYx3ge.js` 与 `assets/index-DlLMEdhT.css`。候选、前端补丁、四视口截图、验证记录和可执行回滚位于 `/Users/mac/Documents/咸鱼监控台/outputs/dashboard-ui-20260818T132445+0800/`。

## Seller Auto-Rate And Frontend Source Correction On 2026-08-16

The installed production now exposes product-bound Auto Delivery and an account-level, default-off seller auto-rate switch. Auto-rating covers seller-to-buyer reviews only: it discovers orders created after enablement with the exact platform `RATE` action, delays each task by 5-15 minutes, generates one fact-conservative Chinese sentence with a fixed fallback, and submits serially. The merchant request uses `tradeIdList`; only `data.module.success` plus the target order in `successOrderIds` is accepted as success. Explicit rejection is `failed`; an inconclusive result or restart after the durable pre-POST marker is `needs_reconcile` and is not automatically replayed. Buyer-to-seller rating remains outside the active contract pending a real write-and-readback canary.

The frontend release identity is Auto Delivery present, Skill Center absent, and native-helper code plus user-facing “本机助手” wording absent. The maintained frontend under `/Users/mac/Documents/咸鱼监控台/frontend` is the only build source. The installed production checkout may contain task-specific changes and must not replace the maintained source or be copied wholesale back into it.

Final production evidence recorded `ready`, migration `2026081601`, three of three runtime sessions, one `8091` listener, and the same `index-DN0GYD_l.js` entry from local and public HTML. All account auto-rate switches and task counts were zero, so the deployment submitted no real review. The four invitation/fulfillment path files stayed byte-identical to the pre-deploy snapshot; the combined auto-rate and invitation/fulfillment regression passed 79 tests, and the production auto-rate module passed seven focused tests. One controlled backend reload loaded the corrected merchant schema; static publication itself stayed online.

The verified deployment diff, exact commands, literal outputs, manifest, reverse frontend patch, and runnable rollback are in `/Users/mac/Documents/咸鱼监控台/outputs/auto-rate-deploy-20260816/`. The full pre-deploy rollback snapshot remains at `/Users/mac/Library/Application Support/XianyuManager Rollbacks/auto-rate-20260816-165736-pre-deploy`.

## v1.10.1 Login Verification Hotfix Release On 2026-07-29

This hotfix keeps QR, SMS and password login in the same server-Chrome session
through slider, face, SMS and unknown interactive verification. Page or tab
replacement no longer ends monitoring. Browser shutdown still follows real
message-Token validation, identity matching and account persistence; a scanned
QR, page text, an ordinary Cookie or one Page closing is not success.

The web console now exposes owner-scoped, no-store browser frames plus bounded
gesture, wheel, text and safe-key actions. Remote ordinary users may start an
offscreen SMS login and complete it in this surface. Displaying the physical
server window remains restricted to an administrator on the loopback console.
Mobile-scan verification remains a scannable image. The Chrome extension is an
explicit advanced import option rather than the automatic risk-control path.

Local release gates completed on the candidate source: Ruff, the explicit
Python compilation list, Gitleaks preparation, the OpenAPI snapshot and
`git diff --check` passed. The complete backend suite passed 704 tests in
153.939 seconds. The frontend passed 24 files with 147 tests, TypeScript, npm
audit with zero vulnerabilities and two byte-identical production builds; the
extension passed 6 tests. The OpenAPI contract adds two owner-scoped interaction
methods and now contains 229 methods. No schema migration or dependency change
is part of this hotfix.

An isolated single-worker candidate on `127.0.0.1:8092` was exercised as an
ordinary web-console user at desktop and mobile widths. It opened the real
public Goofish SMS-login page in the authenticated live interaction surface and
exposed bounded text, pointer and safe-key controls. Cancellation returned in
0.330 seconds; a fresh process inspection found no candidate Chrome/Profile
residue and the candidate log contained no error or traceback. This rehearsal
also found and fixed a cross-thread Playwright cancellation path before the
complete backend suite was rerun.

No registered Goofish account credentials, SMS code, slider or face challenge
were submitted during this isolated rehearsal. Consequently, real account Token
validation, identity matching and persistence through a naturally triggered
platform risk-control chain remain an explicit post-release human canary, not a
claimed result.

Production release evidence:

- Application commit `8d6e78c66bfec3a631a99fbe02b376f6a8634d3d`
  was pushed directly to `main`. GitHub Actions run `30447116945` passed
  `secrets` in 9 seconds and the complete `test` job in 4 minutes 15 seconds.
- The mode-`0700` rollback unit
  `/Users/mac/Library/Application Support/XianyuManager Rollbacks/v1.10.1-pre-deploy-20260729-192456`
  retained the previous `v1.10.0` source, SQLite backup, local keys, browser
  Profile, static assets, uploads, extension, LaunchAgent and Git bundle. Its
  SQLite integrity check and all 2,338 SHA-256 entries passed after the service
  stopped. The path no longer existed during the 2026-08-25 audit, so those
  retained contents are not currently re-verifiable.
- Production fast-forwarded to the exact application commit and restarted as
  one worker with PID `40759`. Local and public readiness passed, migration
  `2026072703` remained unchanged, SQLite integrity was `ok`, and the runtime
  session count remained zero.
- Static publication retained two complete generations of 36 assets with zero
  orphan files. The new entry SHA-256 is
  `c78c80574ecf365e9c64cf8b8e0eb8f761586377da59afd3c36e1b98b09a947c`;
  the extension ZIP SHA-256 is
  `e344821ef36e4aecc7da6e0f9a8c0ce22ee31ed0fe934b30ff637ec96cd450ef`.
  All 76 checked files matched byte-for-byte on disk, localhost and the public
  HTTPS origin.
- A 67-second zero-retry window passed 10 local and 10 public readiness samples
  with a stable PID. One earlier public request exceeded an 8-second client
  timeout; five immediate probes and the complete replacement window all
  returned HTTP 200, with the slowest replacement request taking 3.195 seconds.
- An existing authenticated console session was used read-only to confirm that
  the public account modal advertises same-page QR verification and keeps the
  extension under advanced methods. No login session was started and no account
  state was changed. New production log output contained no traceback, error
  level, HTTP 5xx or detected sensitive value.

The remaining human canary is deliberately unchanged: a registered user must
complete a naturally triggered slider, face or SMS verification and confirm
that real Token validation, identity matching and account persistence occur
before the browser closes. This release does not claim that external platform
canary.

## v1.10.0 Production Release On 2026-07-29

PR `#45` squash-merged the order-sync, analytics and security hardening release
as `7a4f4726b3facea7a9e0a50e785a5275c97b4799`. Production runs that exact
application commit and annotated tag `v1.10.0` points to it. The production
schema is `2026072703`.

Release contract:

- The latest schema is `2026072703`: item metric rows and canary state are bound
  to their account owner, while `fulfillment_attempts` and
  `fulfillment_card_reservations` persist `prepared`, `sending`, `committed`,
  `released`, and `manual_review` outcomes across restarts. Possible external
  side effects after `sending` never permit automatic inventory release.
- Seller metric collection is default-off. A real adapter must be registered
  and each account must independently pass three live canaries before the
  four-hour serial scheduler starts. Synthetic tests do not verify a seller
  backend response path.
- A canary advances only when its batch inserts a new observation newer than
  the account's previous canary observation. Duplicate, reset or out-of-order
  snapshots cannot enable collection.
- Traffic deltas are assigned to the complete interval between consecutive
  snapshots. The API and dashboard expose approximate observation windows and
  duration metadata; they do not turn a four-hour sample into one-hour traffic.
- Order timing uses the saved platform order-time snapshot and its source. It is
  not described as a guaranteed payment, settlement, shipment, or completion
  timestamp.
- The recovered 20-item pre-release security ledger is closed in
  `docs/security-v1.10-closeout.md`; no replacement full scan was launched.

Local release gates completed on 2026-07-29:

- Ruff, the explicit Python compilation list, Gitleaks over the complete
  `origin/main...HEAD` delta, the OpenAPI snapshot and `git diff --check`
  passed. The complete backend suite passed 689 tests in 104.419 seconds with
  an integrity-checked isolated SQLite database.
- The frontend passed 23 files with 145 tests, TypeScript, npm audit with zero
  vulnerabilities and two production builds. Build verification retained 36
  assets with zero orphans and a 71.6% entry-size reduction. The locked Python
  dependency audit reported no vulnerability.
- The repository-outside candidate at
  `/Users/mac/Library/Application Support/XianyuManager Candidates/v1.10.0-20260729-135100`
  used an integrity-checked production database copy and copied all three
  local keys into a mode-`0700` directory. After migration, every candidate
  account was explicitly disabled before the acceptance start; no production
  account state was modified. The candidate path no longer existed during the
  2026-08-25 audit, so it remains historical evidence only.
- The acceptance start used one Uvicorn process on `127.0.0.1:8092`, migration
  `2026072703`, zero account listener tasks and zero runtime sessions. Local
  live/readiness, SQLite integrity, version `1.10.0`, root HTML, authenticated
  empty states and all four unauthenticated order/metric probes passed. The
  unauthenticated probes returned 401 and the metric adapter remained
  unavailable. The candidate was stopped and port 8092 was verified free.
- Full-page 1440-pixel desktop and 390-pixel mobile captures of the dashboard
  and order center are retained in the candidate `evidence` directory. The
  automated browser recorded no page error, console error or failed request.

The first candidate rehearsal was stopped immediately when two legacy accounts
without matching post-migration status rows defaulted to enabled. The candidate
copy was normalized only after migration and the acceptance restart then had
zero listeners. This is why candidate rehearsals must migrate first and disable
every copied account by joining the final `cookies` table, rather than assuming
that historical `cookie_status` rows are complete.

Production release evidence:

- PR run `30427347536` passed both `secrets` and `test` on the final branch
  head. The exact squash commit then passed both jobs again on main in run
  `30427623552` before deployment.
- The stopped-service, mode-`0700` rollback unit was
  `/Users/mac/Library/Application Support/XianyuManager Rollbacks/v1.10.0-pre-deploy-20260729-142216`.
  Its 2,323-entry SHA-256 manifest, Git bundle, SQLite integrity check, three
  local keys, prior tracked source, static and upload files, browser profiles,
  browser extension and LaunchAgent all verified before the production
  checkout moved. The path no longer existed during the 2026-08-25 audit, so
  its contents are not currently re-verifiable.
- The clean production checkout fast-forwarded from `8e9f056` to `7a4f472`.
  The production frontend build reported version `1.10.0`, retained 36 and 35
  assets across two generations with zero orphans, and npm reported zero known
  vulnerabilities.
- Launchd restored one listener with PID `19929`. Local and public live and
  readiness passed, the OpenAPI document reported version `1.10.0` with 227
  methods, SQLite integrity remained `ok`, and 13 local/public readiness pairs
  passed across the post-deploy observation window on migration `2026072703`.
- The two entry assets and HTML matched disk, local HTTP and public HTTPS
  byte-for-byte. Ten critical legacy table counts, all three keys, uploads and
  browser profiles had zero deployment drift. Unauthenticated order, refresh,
  item-performance, item-traffic, metric-status and metric-sync probes failed
  closed with HTTP 401 locally and publicly.
- The post-start slice covered 20 log files and 73,329 new bytes with zero
  Traceback, HTTP 5xx, error/critical entries, raw authorization or Cookie
  material, passwords, or verification URLs.

Real platform order-detail and seller-metric canaries remain external gates.
The unverified detail path and metric adapter therefore stay closed; synthetic
and production infrastructure checks are not recorded as live seller-backend
verification.

## v1.9.1 Login Risk-Control Relay Production Release On 2026-07-29

The login risk-control relay was deployed production-first from commit
`8e9f056d6c8937f4a8a97d80b93b2b84b8dc6a1d`. It keeps interactive slider,
face, and unknown verification inside a user-controlled Chrome window, retains
mobile QR verification as an image flow, and does not report success until a
real platform Token has been validated and the account identity has been
persisted. The browser-extension import protocol is version 2, owner-bound,
five-minute, and single-use; protocol version 1 remains loopback-only.

Deployment evidence:

- The release gate passed Ruff, Python compilation, 484 backend tests, 136
  frontend tests, 34 focused AccountList tests, 6 extension tests, TypeScript,
  npm audit with zero vulnerabilities, the 231-method OpenAPI snapshot,
  Gitleaks with zero findings, and `git diff --check`.
- Two isolated frontend and extension builds were byte-identical. Production
  serves entry `assets/index-D6rsP8-n.js`; the disk, local, and public HTML
  SHA-256 is `531b0f5f...`, the entry SHA-256 is `b0bf7c82...`, and the extension
  ZIP SHA-256 is `e344821e...`. Both retained asset generations contain 35
  references, with 69 unique files, zero missing files, and zero orphaned
  files; all 69 assets matched disk, local HTTP, and public HTTPS byte-for-byte.
- The mode-`0700` rollback unit is
  `v1.9.1-pre-deploy-20260729-001005` outside the repository. Its final
  2,129-entry SHA-256 manifest covers the integrity-checked SQLite backup,
  three local keys, browser profiles, uploads, prior source/static/extension,
  LaunchAgent, and verified old and candidate Git bundles.
- The production checkout fast-forwarded from `6975deb` to the release commit
  through the verified local bundle. The LaunchAgent restarted as the only
  worker with PID `67698`; local and public readiness each passed all 13 samples
  across 62 seconds with migration `2026072609`, zero active runtime sessions,
  and SQLite integrity `ok`. The deploy log slice contained no application
  error, traceback, HTTP 5xx, Cookie value, authorization value, pairing Token,
  verification URL, or password value.
- The live OpenAPI document reports version `1.9.1`, 231 methods, and
  `POST /qr-login/cancel/{session_id}`. Unauthenticated local and public cancel
  probes both returned 401. The current page, both asset generations, and the
  extension ZIP were verified through the public host after restart.

The operator explicitly waived the registered ordinary-user live canary before
GitHub publication. A roughly nine-minute observation window recorded zero
browser-extension pairing or import requests and no ordinary-user account
transition to `chrome_extension`; therefore real slider/face/mobile-scan relay,
live single-use Token replay, modal-hide polling, and the ordinary-user public
server-Chrome denial remain unobserved in production. Those behaviors are
covered by the release tests, including the expected `pairing_already_used`
replay failure, but test coverage is not recorded as live-account evidence.

## v1.9.0 Production Release On 2026-07-27

The operations cockpit and dashboard business-insights work was deployed from
commit `6975deb352de5b5be060b3e3f599885fd97a79a2`. It adds hourly order-time and
buyer-behavior analysis (behavioral and quantifiable only, no customer
profiling), order status and regional distribution charts, a product
hot-sellers board with period-over-period growth detection, and inline account
identification plus a settled-date range filter on the order list. Migration
`2026072609` repairs legacy order-snapshot source markers with a defensive,
DDL-free update.

Deployment evidence:

- Production `origin/main` fast-forwarded from `2e9b950` (`v1.8.3`) to
  `6975deb` via `git merge --ff-only`; PR #41 (order-data-completeness) and
  PR #42 (dashboard-business-insights) had already merged to `origin/main`
  through green CI (`secrets` + `test`). An annotated tag `v1.9.0` was created
  on the exact production SHA `6975deb`.
- Migration `2026072609` was rehearsed on a read-only copy of the production
  database before deployment: all three defensive `UPDATE` conditions matched
  zero rows and the content fingerprint was unchanged, confirming an idempotent
  no-op. On the live restart it applied cleanly; `/health/ready` reports
  migration `2026072609` and database integrity `ok`, and the startup created
  an automatic pre-schema backup.
- The frontend was rebuilt from the production worktree at `6975deb`. Local and
  public HTML both reference entry assets `index-BoejLjfT.js` /
  `index-BZ0fOHdb.css`; the entry JS served over the public host is
  byte-identical (SHA-256 `ebb2dee5…`) to the local file, and the build carried
  zero orphaned assets across two retained generations. The production OpenAPI
  method count is 230, matching the repository snapshot.
- The four new analytics endpoints (`/analytics/traffic`, `/analytics/buyers`,
  `/analytics/orders`, `/analytics/orders/valid`) all return `401` without
  authentication, confirming the fail-closed tenant guard. The single launchd
  worker restarted with a new PID and stayed stable across a 60-second,
  10-sample readiness observation with zero anomalies; the last 200 process log
  lines contained no error or traceback entries. The service interruption was
  limited to the restart itself.
- The pre-deploy rollback unit is the mode-`0700` snapshot
  `predeploy-dashboard-insights-20260727-135601` outside the repository under
  `/Users/mac/Library/Application Support/XianyuManager Rollbacks/`. It contains
  an integrity-checked SQLite backup, all three local keys, the prior static
  assets, browser profiles, the LaunchAgent, a source archive, and a verified
  Git bundle, with a 1,969-entry SHA-256 manifest.
- A shorter 60-second observation replaced the customary 15-minute/31-sample
  window; extend the window if a longer soak is required. Real end-user order
  and per-tenant acceptance on the live host remains for the operator to
  confirm through the authenticated UI.

## v1.8.3 Production Release On 2026-07-26

The Skill Center closeout was deployed from commit
`45dd8f1e2438f039d38ebfd0c025b467cb504e31`, authored on 2026-07-26. It rebuilds
the capability area as a single-row horizontal status track, merges the
standalone AI expert entry into per-account reply-strategy settings, demotes
runtime diagnostics to a bottom section, adds `runtime_mode` and
`operation_gates` to the capability API with a collection-level
`PUT /api/ai/reply-strategies`, restricts skill runtime evidence to persisted
playwright/mtop records, fixes the architecture method count (227) and OpenAPI
snapshot, and upgrades PostCSS. No schema migration was added; the production
migration remains `2026072301`.

Ledger reconciliation:

- This release ran in production before its ledger existed: the commit was
  deployed to the production worktree ahead of any push to `origin/main`, tag,
  CHANGELOG entry, or handoff record. On 2026-07-26 the ledger was reconciled:
  `origin/main` fast-forwarded from `b310a76` to `45dd8f1`, annotated tag
  `v1.8.3` was created on the exact production SHA, and this docs-only closeout
  records the drift as it happened. The `main` push CI run `30192564473` passed
  both `secrets` and `test` jobs.
- Deploy-time evidence (a dedicated pre-deploy snapshot name, the 15-minute
  observation window, and the byte-offset log scan) was not recorded when the
  release went live and is not reconstructed here. Live verification on
  2026-07-26 confirmed the production worktree at `45dd8f1`, local
  `/health/ready` reporting `ready` with migration `2026072301`, and production
  static serving entry assets `index-26oHvBgF.js` / `index-DvxrGUwO.css`.
- The Verification Baseline compilation list below and the operator runbook
  were synchronized with `.github/workflows/ci.yml`, which had gained
  `browser_extension_pairing.py`, two skill-monitor modules, and the two QR
  utility modules since the lists were last updated.

## v1.8.2 Production Release On 2026-07-24

The dual-QR login release was merged through PR `#35` at
`a860834a8d73694b7f6c383b7e6b27f96e3c9abb`. Live QR acceptance then exposed
one raw stable account identifier in an early database persistence log; PR
`#36` moved that redaction to the log source. The final application commit is
`29f523659c091526bd393bc3b797dce7fb4570ea`. The release-evidence merge is
`39eac9fbd129b700f0673cabd63cbc2850994070`; production fast-forwarded to it
without restarting the loaded application, and annotated tag `v1.8.2` resolves
to that merge. Any later docs-only closeout commit leaves the loaded application
payload and static assets byte-equivalent to `29f5236`.

GitHub and clean-worktree gates:

- PR `#35` CI run `30096458035` and its `main` push run `30096628378` passed
  both `secrets` and `test`. PR `#36` CI run `30099092672` and final `main`
  push run `30099265493` passed the same jobs. Both PRs used ordinary merge
  commits. No historical `v1.8.1` tag was created.
- The feature candidate passed Ruff, the explicit Python compilation list, 317
  backend tests with isolated SQLite and keys, TypeScript, 18 frontend files
  with 92 tests, 27 targeted account-panel tests, 6 extension tests, and
  `npm audit --audit-level=high` with zero vulnerabilities. The final log-source
  correction used a verified red-to-green regression and passed the same Ruff
  and compilation gates plus 318 backend tests in 25.021 seconds.
- Two builds from exact feature merge `a860834` were reproducible. The entry
  assets are `index-izG0227c.js` (245,344 bytes, SHA-256
  `1553754b77ba837f69e3dce3bd2263ee92d76d05fc89dbef8adbbb18ef1664dc`)
  and `index-Do2LTy2E.css` (76,129 bytes, SHA-256
  `3c2966b0f0b8dfa6d494834194cc053727f905bef621a8b8d6d98227edc0a85c`).
  Build verification retained two 32-asset generations with zero orphans and
  a 71.7% entry reduction. Extension verification passed; its ZIP SHA-256 is
  `373a1b9ebb424ce3276b71a3818def994d04c367066e93947c2e161ebf32f106`.

Production deployment and runtime evidence:

- Production is `/Users/mac/Library/Application Support/XianyuManager`, served
  by `com.cxywjx.xianyu-manager` with `WEB_CONCURRENCY=1`. It was advanced only
  with `git merge --ff-only`. Final process `14740` became ready in four seconds
  from commit `29f5236`; the migration remained `2026072301`.
- The mode-`0700` pre-deploy snapshot is outside the repository at
  `/Users/mac/Library/Application Support/XianyuManager Rollbacks/` under
  `v1.8.2-pre-deploy-20260724-212959`. Its 2,328-file SHA-256 manifest verifies
  an integrity-checked SQLite backup, all three local keys, the prior static
  site, 49 uploads, four stopped-service browser-profile directories, the
  LaunchAgent, source archive, verified Git bundle, and the prior atomic static
  directory. A second stopped-service post-QR/pre-final snapshot named
  `v1.8.2-post-qr-pre-final-20260724-220658` verifies 1,841 files and preserves
  the newly accepted login state before the final log-only restart.
- Local and public live/ready responses passed with identical migration and
  runtime state. Local and public `/` and `/login` HTML were byte-identical and
  referenced the new entry assets. Every current-generation asset (32/32) and
  the extension ZIP matched disk, local HTTP, and public HTTP byte-for-byte.
  OpenAPI contained 186 paths and 224 methods; all 12 QR, official-session,
  password, and compatibility login routes matched their expected methods. No
  public route or schema migration was added.
- SQLite integrity remained `ok`. Before the user-operated local-Chrome QR
  acceptance, account/user/item/order counts and all three local keys plus 49
  uploads matched the pre-deploy snapshot. The live QR created one new account
  row, produced no duplicate stable identity, promoted one canonical persistent
  profile, left no temporary or backup profile directory, installed one
  listener, reached a connected WebSocket, and closed its Chrome process.
- Browser acceptance covered 1440x900 and 390x844 production viewports plus
  isolated 360/390/430-pixel mobile checks. The account modal opened without a
  request, both QR entries remained visible with at least 44-pixel controls,
  the modal's full scroll range was reachable, and document width never exceeded
  viewport width. Web QR completed a real generation and repeated polling
  without Chrome; closing the modal stopped polling and left TTL cleanup to the
  service. Local Chrome QR completed with user scanning, real platform identity
  resolution, one persistence/listener handoff, and automatic window cleanup.
- A pre-final 31-sample observation over 15 minutes had zero failures: local and
  public readiness stayed healthy, PID and one-listener count were stable,
  migration stayed `2026072301`, and no application Chrome process reappeared.
  The final log-redacted process completed the same 31-sample/15-minute gate
  with zero health-sample failures. Its fresh log contained two error-level
  heartbeat-send timeouts during one WebSocket keepalive interruption. The
  listener then exited the stale socket, entered its normal reconnect path,
  re-established the connection in about 12 seconds, completed Token probing
  and registration, and resumed successful heartbeat responses. The same log
  had no traceback, raw account create/update identity, long numeric identity
  candidate, Cookie, Token, password, bearer value, QR content, or verification
  URL.

Acceptance boundary: unit/UI tests, isolated SQLite, CI, and candidate builds
are automated or mocked evidence. Web QR generation/polling, the local Chrome
QR scan, real identity/Profile persistence, WebSocket listener handoff, public
asset equality, and both production observation windows are live evidence. No
real password, Cookie, Token, account identifier, key, verification URL, database
content, or browser profile is recorded in this document.

## v1.8.0 Production Release On 2026-07-23

The audited application payload was merged through PRs `#30` and `#31` and
deployed from commit `f6fb00ecab788946627588e82e2c9a315d173560`. The final
docs-only release merge does not change application, frontend, extension,
migration, or dependency content. The authoritative final release SHA is the
commit resolved by both `origin/main` and the annotated `v1.8.0^{}` tag; this
document is part of that tagged commit.

GitHub and clean-worktree gates:

- PR `#30` merged the production synchronization through ordinary merge commit
  `dd5807c3d8078f4f04934376f0d10ddfe1a79d03`. Its PR CI run
  `30017648878` passed.
- PR `#31` fixed the `RemoteImage` source-change race and merged through
  ordinary merge commit `f6fb00ecab788946627588e82e2c9a315d173560`. Its PR CI
  run `30021408943` and subsequent `main` push CI run `30021629945` both
  passed all `secrets` and `test` jobs.
- The final code gates passed Ruff, the explicit Python compilation list, 302
  backend tests with an isolated `DB_PATH`, TypeScript, 18 frontend files with
  87 tests, 6 extension tests, and two production builds.
- `npm audit --audit-level=high` reported zero vulnerabilities. Build and
  extension verification passed; the build retained two generations of 32
  assets with zero orphans. OpenAPI contained 186 paths and 224 methods, all
  required login/session routes were present, and all three retired QR
  refresh/cooldown routes were absent.

Production deployment and rollback evidence:

- The stopped-service rollback snapshot is
  `backups/v1.8.0-final-pre-deploy-20260723-235008`. It contains 2,191
  hash-listed files plus the manifest, an integrity-checked SQLite backup, all
  three local encryption keys, four complete browser profiles, 49 uploads, the
  prior static site, the LaunchAgent plist, a source archive, and a verified Git
  bundle. The earlier alignment snapshot
  `backups/v1.8.0-pre-align-20260723-230353` and local rollback branch
  `codex/prod-pre-align-20260723` at
  `e76c24a74f40cfa51c8151d84f30265d305fb2e9` are retained.
- Production was advanced with `git merge --ff-only`; no reset or working-tree
  overwrite was used. The formal virtual environment then passed the same 302
  backend tests against an isolated database. The formal frontend passed 87
  tests, 6 extension tests, zero-high-severity audit, TypeScript, two builds,
  build verification, and extension verification.
- The LaunchAgent became ready in three seconds with working directory
  `/Users/mac/Library/Application Support/XianyuManager`,
  `WEB_CONCURRENCY=1`, one process listening on `8091`, and no listeners on
  `8092` or `8093`. Local and public readiness reported migration
  `2026072301`.
- Local and public `/`, `/login`, `/register`, `/forgot-password`, `/terms`,
  and `/privacy` returned 200 and matched the deployed HTML byte-for-byte. The
  referenced `index-pN18c_Tf.js`, `index-kJg_YYPB.css`, and extension ZIP all
  returned 200 locally and publicly and matched disk. The extension ZIP SHA-256
  is `373a1b9ebb424ce3276b71a3818def994d04c367066e93947c2e161ebf32f106`.
- Database integrity remained `ok`. Account/key/profile/upload counts remained
  `1/3/4/49`; item, order, knowledge-profile, AI-profile, monitor-task, and user
  counts remained `106/63/12/2/2/2`. The 49 upload files matched the rollback
  snapshot exactly, with aggregate content SHA-256
  `887cc8b078dfa1ee3860af1790401663008470d108e294789ad8057bd4988f63`.
- A byte-offset scan covered 128 new lines across the three production logs.
  Cookie assignments, raw `unb`, Tokens, bearer values, passwords, session
  secrets, QR content, verification URLs, known stored sensitive values,
  tracebacks, and error-level records each had zero matches. No real secret or
  account material was printed during acceptance.

## v1.8.0 Sync Candidate On 2026-07-23

The `codex/sync-production-20260723` branch starts from GitHub `main` at
`ecde9cf1a72d1d63c1971ad59be7357c7a30b22c` and imports the audited production
source snapshot without runtime data. The local-only snapshot branch and its
SHA-256 manifest exclude SQLite, all three local keys, Cookies, Tokens, `.env`,
logs, browser profiles, uploads, backups, generated static assets, archives,
PIDs, virtual environments, and agent metadata. GitHub CI, PR merge, production
source alignment, and the `v1.8.0` tag remain separate gates and are not implied
by the local results below.

Candidate gates completed before the release commit:

- Ruff and the explicit Python compilation list passed.
- All 302 backend tests passed with an isolated temporary `DB_PATH`.
- TypeScript passed; all 17 frontend files with 86 tests passed; all 6 extension
  tests passed; `npm audit --audit-level=high` reported zero vulnerabilities.
- Two production builds retained two generations of 32 assets with zero
  orphans; the 245,239-byte entry remained 71.7% below the baseline.
- OpenAPI contained 186 paths and 224 methods, all required login/session routes
  were present, and all three retired QR refresh/cooldown routes were absent.
- Gitleaks and `git diff --check` passed. The extension source and public ZIPs
  are now built reproducibly from ten allowlisted files; two consecutive builds
  produced the same SHA-256 and package verification passed.

These candidate results are retained as pre-release evidence. The GitHub,
rollback, deployment, local/public health, asset-equality, data-preservation, and
post-start log gates completed in the production release record above.

## Source State On 2026-07-17

The `codex/official-login-stability` branch starts from clean tag `v1.7.3` and replaces active custom QR, automatic-slider, and headless verification paths with one official Goofish browser service. New QR/password login uses the official parent page, existing accounts reuse `browser_data/user_<unb>`, verification stays human-operated, and listener replacement is bounded outside its account lock. Passwords, Cookies, email codes, reset grants, API keys, deployment tokens, databases, browser profiles, and live account data remain outside source control.

GitHub CI and the running service remain independent evidence: publishing or building this source does not prove a runtime was upgraded. Migration `2026071701` adds `cookies.browser_user_agent`; recheck the process path, health response, migration version, frontend entry bundle and referenced assets, account listeners, Cookie schedules, and Skill scheduler after every restart or deployment. Registration defaults closed on a new installation and must not be opened until the real SMTP receipt code and an end-to-end direct-registration acceptance test have both succeeded.

## Working Capabilities

- Multi-account official password, QR, and manual-Cookie binding with listener and auto-reply diagnostics.
- Stable Xianyu identity matching through `xianyu_unb`, so same-user re-login updates the existing account record.
- Persistent official browser profiles under `browser_data/user_<unb>`, with profile-only automatic renewal and no automatic saved-password submission.
- Unified official login APIs and state machine with owner isolation, read-only polling, expiry, cancellation, safe screenshots, and explicit local-browser display.
- One official refresh path that starts only from an explicit user action or one genuinely due schedule. Token and repeated connection failures enter passive `action_required`; active verification keeps one window for up to 15 minutes and closes after real Token validation plus Cookie/User-Agent/listener handoff.
- Product-scoped knowledge and training rules with draft/published separation, copy-to-draft, rule auditing, and guarded price replies.
- User-scoped AI provider profiles with encrypted keys, model discovery, and test-before-apply account switching.
- Recent-order discovery and reconciliation with completion, refund, cancellation, and login-required states.
- Skill Center manual and scheduled monitoring with a 15-minute minimum interval and persisted run state.
- Optional AI result filtering using an enabled account provider configuration.
- Webhook, WeChat, DingTalk, Feishu, Bark, and Telegram result delivery with `sent`, `partial`, and `failed` outcomes.
- Cross-run result deduplication by task and item URL, falling back to platform item ID.
- Expert prompts and real runtime, browser, AI, delivery, and account-listener diagnostics.
- One-transaction direct registration with capacity recheck, image CAPTCHA, purpose-bound email code, `v2` terms acceptance, and automatic login; successful email delivery keeps the completed CAPTCHA state, while explicit resend requires a fresh CAPTCHA.
- Username-or-email login and two-stage email password recovery: `POST /api/auth/password-reset/verify-code` issues a one-time grant held in frontend component memory, then `POST /api/auth/password-reset` consumes it and revokes all older sessions. The legacy reset payload remains temporarily compatible.
- Shared `BrandLockup` presentation across the main sidebar and public login, registration, password-recovery, terms, and privacy views, with the frontend version injected from `frontend/package.json` at build time.
- Administrator SMTP receipt confirmation, 1–1000 ordinary-user capacity, user enablement, and guarded registration switch controls.
- Ordinary-user personal item-sync settings with per-field global inheritance, plus user-owned AI provider access without administrator settings calls.
- One-request role-aware dashboard summaries, retryable error and empty states, deferred order details, and a separately loaded chart bundle.
- Purpose-isolated HMAC storage for authentication secrets and identifiers, persistent multi-dimensional rate limits, and trusted-proxy client-IP handling.

## Important Boundaries

- Training uses the current product draft; real buyer replies use only the published knowledge snapshot.
- Copying knowledge writes target drafts only, defaults to no overwrite, and never publishes automatically.
- Deleting an account removes account-linked data. Re-login or update the Cookie instead of deleting for session recovery.
- Scheduled Cookie refresh and Skill monitor schedules both default off. Cookie refresh allows 1 hour to 7 days; Skill monitoring allows 15 minutes or longer.
- Token and connection failures never launch Chrome, regardless of the schedule switch; manual start remains available and scheduled launch occurs once only when enabled and due.
- Goofish rejects headless Chromium. Official renewal uses a headed off-screen browser and becomes visible for human verification.
- Alibaba SMS, QR, face, and risk-control verification stays manual. A profile can renew without another scan only while its official session remains usable; logged-out profiles wait for the user in the same session.
- Skill Center notification delivery excludes QQ and email even though those channel types may exist elsewhere in the database.
- Capability readiness does not guarantee an external AI provider or notification endpoint will remain reachable.
- The scheduler depends on the intentional one-process, one-Uvicorn-worker runtime.
- Registration defaults off and cannot be enabled without a receipt-confirmed current SMTP fingerprint and remaining ordinary-user capacity.
- SMTP verification sends a six-digit code to the independent support mailbox and has no third-party fallback. Missing credentials, failed delivery, an unconfirmed code, database errors, or changed SMTP settings keep registration closed.
- CAPTCHA, email, and SMTP challenges expire after 10 minutes and stop after five attempts. Historical invite data is retained, while legacy invite APIs return HTTP 410.
- Password-reset grants are email-bound, expire after 10 minutes, and are single-use. The frontend keeps plaintext grant material only in component memory, and the backend stores only a purpose-isolated digest in the existing `auth_challenges` table.
- The system-secret key is independent from the AI-provider and Xianyu-account keys; all three local key files must be restored with SQLite when environment keys are absent.
- Authentication logs and runtime sessions must not expose Cookies, Tokens, verification URLs, the default administrator password, OTPs, reset grants, full email addresses, or passwords.

## Verification Baseline

Run before release or deployment:

```bash
source .venv/bin/activate
pip install -r requirements-dev.lock
ruff check .
python -m py_compile Start.py app_factory.py application_runtime.py api_routers.py auth_email_service.py auth_registration_service.py settings_service.py db_manager.py schema_migrations.py security_utils.py session_registry.py official_login_sessions.py repositories/auth_repository.py repositories/runtime_session_repository.py services/auth_service.py ai_provider_service.py ai_reply_engine.py account_session_refresh.py order_sync_service.py item_metric_service.py item_metric_scheduler.py backfill_order_snapshots.py browser_extension_pairing.py skill_monitor_scheduler.py skill_monitor_delivery_dispatcher.py skill_monitor_retention_janitor.py reply_server.py XianyuAutoAsync.py utils/browser_interaction.py utils/xianyu_official_login.py utils/xianyu_session_probe.py utils/qr_login.py utils/qr_verification_browser.py utils/outbound_http.py utils/outbound_smtp.py utils/verification_images.py
python -m unittest discover -s tests -v

cd frontend
npm audit --audit-level=high
npm run typecheck
npm test
npm run build
npm run build
npm run verify:build
```

Also run `git diff --check` and a secret scan over every tracked and prospective file. For deployment, back up SQLite, all three local encryption keys, browser profiles, and the previous static assets first.

The automated suite covers official login modes, profile promotion and reuse, non-password automatic renewal, verification timeout and cancellation, account data retention, listener cancellation timeouts and health responsiveness, Skill scheduler lifecycle and locking, success/failure rescheduling, AI filtering, supported-channel filtering, multi-channel notification outcomes, cross-run deduplication, registration transactions and races, challenge expiry and attempts, rate limits, trusted proxies, SMTP failure behavior, progressive reset grants, session revocation, public auth views, and administrator registration interactions. Real platform acceptance still requires operator-owned Xianyu, AI provider, notification, and SMTP accounts.

Deployment and live-account behavior were verified on 2026-07-17; release gates were rerun on 2026-07-18 after the final diagnostics wording cleanup:

- Release gates passed: Ruff, strict Python compilation, 274 backend tests, zero high-severity npm audit findings, TypeScript, 17 frontend files with 75 tests, two production builds, and build verification. The build contained 31 assets in each retained generation, zero orphans, and a 245,200-byte entry bundle. The final Gitleaks working-tree scan reported no findings.
- Authenticated synthetic `action_required` checks at 1440x900 and 390x844 had no horizontal overflow, console errors, duplicate start action, local-browser action, cancel action, or manual-completion action. Product-list/detail logs emitted bounded summaries, and structured account identifiers passed through the stable-identity masker.
- Deployment used a hash-verified mode-`0700` rollback snapshot outside the repository containing an integrity-checked SQLite backup, all three local keys, browser profiles, prior static assets, and prior live source. The single launchd worker became ready within three seconds; local and public readiness reported migration `2026071701`, and both HTML entries plus every referenced asset matched the deployed files.
- Startup normalized orphaned active refresh states to passive `action_required`. The first-account acceptance used exactly one start request and one same-window display request; state advanced `refreshing → verification_required → success` only after a real message Token passed. The browser closed after one Cookie/User-Agent/listener handoff. During the following 900 seconds, 60 local and 15 public health checks passed with no application browser, Chrome-for-Testing process, state drift, or repeated validation session.
- After final log hardening, a further 60-second observation produced 13 healthy local checks and no application browser. The 82 new log lines contained no raw stable account identifiers, Cookie values, verification URLs, full item payloads, error-level entries, or tracebacks. Both listeners remained enabled; the first account's explicitly restored schedule remained 360 minutes and the second account schedule remained disabled.
- The 2026-07-18 documentation and diagnostics reconciliation deployment used a fresh integrity-checked rollback snapshot outside the repository. Local and public HTML referenced `index-Mdv84IwF.js` and `index-OgVJmvqL.css`, and both responses matched the deployed files byte-for-byte. A final listener-bootstrap masking correction was then deployed with its regression test. During the final 60-second observation, 13 local and 5 public readiness checks passed with zero application-browser samples. Both listeners and their 360-minute-enabled/disabled schedule settings were preserved; both accounts remained in passive `action_required`. All 450 log lines from the final process contained no raw stable account identifier, Cookie value, verification URL, traceback, or error-level entry.

## Next Acceptance Steps

- Require the GitHub `secrets` and `test` jobs to pass for the exact release commit; local evidence above does not replace CI.
- Recheck the first account after its next genuinely due 360-minute schedule. Require one background official session at most, no early launch after Token or connection failures, and the same human-verification behavior if the platform asks again.
- Keep the second account Cookie schedule disabled unless the operator explicitly changes it.
- Complete password-reset acceptance with two old sessions: verify the email code before entering a new password, consume the in-memory grant, confirm both old sessions are rejected, confirm replay and the old password fail, and verify the new password through both username and email login.
- Keep Skill schedules default off and keep account-level scheduled Cookie refresh off unless an operator explicitly needs preventive renewal.
- Keep monitoring official page, SMTP, AI-provider, and notification changes; do not weaken human verification, rate limits, or secret-handling boundaries to improve automation rates.

## v1.10.3 Local Browser Login Deployment On 2026-08-01

The main current-device browser button now performs the bridge handshake, device
registration, session creation, and `XMC_START_LOGIN` in one flow. The extension
opens the official login URL in the user's existing browser profile, focuses and
reuses an active session tab when possible, and closes the official tab only after
the backend import and frontend confirmation succeed. Extension detection remains
diagnostic; web QR remains a separate fallback.

Temporary probe, cookie persistence, and listener handoff failures now persist as
retryable `failed` states with the original error code and login state retained.
The refresh loop converts stale retryable `action_required` rows back to `failed`
and continues on the next due probe; expiry, explicit human verification, and
identity mismatch remain manual handling states.

Local gates passed with 720 backend tests, 153 frontend tests, 11 extension
tests, type checking, Ruff, production build and build verification, extension
package verification, Python compilation, and `git diff --check`. The production
LaunchAgent is a single worker on port 8091; local and public readiness both
return HTTP 200 with migration `2026073101`. The deployed frontend entry and CSS
match local/public responses byte-for-byte, and both versioned extension ZIPs
return HTTP 200 with matching hashes.

The complete rollback unit was recorded outside the repository at
`/Users/mac/Library/Application Support/XianyuManager Rollbacks/client-browser-login-20260801-011335`.
It was recorded as containing the pre-deploy source archive, SQLite and runtime data snapshots,
browser profiles, prior static assets, patch/diff files, `verification.md`, and
`rollback.sh`. The rollback script passed syntax and `--check`; no live account
login was performed during deployment, so the remaining real-platform gate is a
manual user canary after the one-time extension installation. The path no
longer existed during the 2026-08-25 audit, so those contents are not currently
re-verifiable.

After deployment, the existing HTTP/2 Cloudflare tunnel briefly returned 502/530
while its edge connections cycled. A reversible LaunchAgent `kickstart` restored
the two connections; the following low-frequency local/public readiness sample
was 10/10 HTTP 200 with `ready` and migration `2026073101`. The application
process, database, static files, and rollback unit were unchanged by this tunnel
reload.

## v1.10.4 User-Machine Native Helper Candidate On 2026-08-02

The primary “本机 Chrome 登录” path now calls a loopback native helper on the
user's own macOS or Windows computer. The helper creates and owns one official
Chrome/Edge target, watches the resulting page and platform-domain Cookies, and
submits them directly to the existing one-time P-256 device-proof protocol. The
frontend never receives Cookie, password, verification-code, or Token material.
Extension import and web QR remain independent entries.

An existing remote-debugging browser keeps its prior pages and process. Without
one, the helper starts an application-managed Profile on the user's computer and
releases that browser after confirmation or cancellation. The server verifies a
real message Token, Cookie identity, `unb`, and User-Agent before persistence. A
temporary Token or persistence failure returns to `waiting_user` and retries with
a fresh challenge; replayed, expired, transport-confused, and identity-mismatched
submissions remain rejected.

Final local gates passed with Ruff, 746 backend tests, 24 frontend files with 153
tests, 11 extension tests, TypeScript, npm audit, production build, build/static
verification, extension-package verification, and `git diff --check`. Real Chrome
smokes covered both an application-managed Profile and an existing CDP endpoint.
The standard macOS `.app` started in about 1.76 seconds, listened only on
`127.0.0.1`, returned helper version `1.0.1`, and passed deep strict bundle
verification.

GitHub CI run `30729570218` and native package run `30729574347` passed for
`012db7495c0180a312b60055a09dea388397e40c`. The Windows runner produced a real
x64 PE executable; its ZIP SHA-256 is
`8c492863e1d74c86e34f38ba4f20fe6eab60ef38136468c7e81323765bc3d50a`.
The macOS CI ZIP SHA-256 is
`bf9952e3771e946101cfb7dc40d9fd5882dd14de67002717afe78e49cf450f1c`;
the downloaded app passed strict deep verification, started from the public ZIP,
listened only on loopback, and accepted the production console Origin with PNA
headers. macOS remains ad-hoc signed, and Windows remains unsigned.

The first production rollout passed every local gate but the public tunnel
returned HTTP/2 `530/1033`, so the complete application rollback ran immediately
and restored version `1.10.3`, migration `2026073101`, SQLite integrity, static
assets, and the single worker. The public failure persisted after rollback.
Tunnel prechecks showed QUIC available while TCP 7844 was blocked; the dedicated
LaunchAgent was switched from HTTP/2 to QUIC after a temporary connector proved
two registered edge connections and public HTTP 200. Its separate rollback script
is retained with the application rollback unit.

The second rollout deployed the exact `012db74` source tree, migration
`2026080101`, the 36-asset production generation, the versioned macOS and Windows
helper ZIPs, and extension `1.2.1`. The production checkout uses local merge
commit `a8caed4` only to preserve the pre-existing production candidate history;
its source tree has zero file differences from `origin/main@012db74`. Local and
public readiness, OpenAPI `1.10.4`, HTML entry `assets/index-B3_Qlwcs.js`, all
three public package hashes, SQLite integrity, one listener, repeated public
HTTP/2 samples, and both rollback checks passed. The complete record was
`/Users/mac/Library/Application Support/XianyuManager Rollbacks/native-helper-login-20260802-105146/verification.md`;
that path no longer existed during the 2026-08-25 audit, so the historical
record is not currently re-verifiable.

The remaining live-provider gate is a real ordinary-user login from that user's
computer: start the downloaded helper, let it open that user's Chrome, complete
the platform verification, verify Token and `unb`, confirm the persisted account
in the frontend, and confirm only the helper-owned tab closes.

## Native Helper 1.0.2 Persistence Release On 2026-08-03

Helper `1.0.2` closes the remaining install-once gap. The first packaged launch
installs the helper for the current user and registers a macOS LaunchAgent or
Windows current-user startup entry. Later console clicks can reach the loopback
service after login or reboot without an extension and without manually starting
the helper. Chrome remains the first choice and Edge the fallback; extension
import and web QR remain separate paths.

Local gates passed with 757 backend tests, 30 focused helper/package tests, 24
frontend files with 153 tests, 11 extension tests, Ruff, TypeScript, npm audit,
Actionlint, Gitleaks, production build and package verification. Native package
run `30774220706` executed install, startup registration, health, single-instance,
restart, status, and uninstall on both macOS and Windows runners. Final CI run
`30774536869` passed for `0d32354`; release-evidence CI run `30775493735`
passed for `0e290b4`.

The deployed macOS arm64 ZIP SHA-256 is
`c4e9b9be03816738859933ff68ae1f68e92c2b71838b065e7fcc69e55919e305`;
the Windows x64 ZIP SHA-256 is
`95a548fd739a37d015dea77a00910930d89f15c17952bb092eac8a7b5438e67e`.
Production functional merge `ed42def` first matched `origin/main@0d32354`.
Evidence-only merge `61a15a3` then synchronized the production source tree to
`origin/main@0e290b4` without restarting PID `82448`.
Local and public readiness passed five repeated samples, SQLite remained at
`2026080101` with integrity `ok`, one Uvicorn listener remained, and public HTML,
JS, OpenAPI, extension, and both helper downloads matched the deployed bytes.

Two early deployment attempts intentionally exercised the rollback gate after
release assertions were found to be wrong: one searched only the main chunk for
a lazy-loaded account link, and one used an incorrect session route name. Both
restored the prior source, static files, database, and readiness. The corrected
third attempt passed. The complete record and executable rollback are in
`/Users/mac/Library/Application Support/XianyuManager Rollbacks/native-helper-persistence-20260803-082948`.

A final browser-level loopback gate started the published macOS `1.0.2` helper
from an isolated state directory and loaded the production console Origin in
real headless Chrome. Page JavaScript fetched the helper health endpoint on
`127.0.0.1:17890` and received HTTP 200 with version `1.0.2`; the private-network
preflight returned 204 and an unexpected Origin returned 403. The temporary
listener, state directory, and test Keychain record were removed afterward.
This proves the browser transport and Origin/PNA boundary, not a real account
login.

The macOS package is still ad-hoc signed and the Windows package has no
Authenticode signature. The ordinary-user-machine live login canary remains
pending and must prove real platform verification, message Token and `unb`,
account persistence, frontend confirmation, and helper-owned tab closure.

## Cloudflare Tunnel 1033 Recurrence And Watchdog On 2026-08-07

The application origin remained healthy (`127.0.0.1:8091/health/ready` HTTP 200,
PID `82448`) while the user-level `cloudflared` process remained alive with
`readyConnections=0`. The public readiness endpoint returned HTTP 530 and the
connector log repeatedly recorded QUIC timeouts and exhausted edge addresses.
The current LaunchAgent still uses the existing local resolver argument; no DNS,
proxy, or origin configuration was changed. A controlled restart with the same
token and `--protocol auto` restored an edge connection and public HTTP 200.

The repository now includes `cloudflared_watchdog.py`, focused tests, and
`ops/launchd/com.cxywjx.cloudflared-watchdog.plist.template`. The watchdog only
reads `127.0.0.1:20241/ready`; after two consecutive zero-connection samples it
kickstarts `com.sub2api.cloudflared`, waits for a ready connection, and applies a
180-second cooldown. It never restarts the application worker or edits the local
proxy/DNS process. Production installation and its rollback are recorded in the
dated rollback unit for this incident after the live stability window completes.

## Lead-order guard on 2026-08-19

The production order guard now classifies platform records from positive markers:
`leadReservation`/`idleBizCode=7000` and lead components identify a lead order;
`idleBizCode=6` or the explicit `LOGISTICS_SEND` action identifies an ordinary
order. Automatic delivery and invitation staging accept only the ordinary class;
lead and unconfirmed records fail closed before card reservation, platform
confirmation, or buyer messaging.

The release was assembled from a production checkout snapshot and deployed only
the three task files (`XianyuAutoAsync.py`, `order_sync_service.py`, and
`invite_bridge_poller.py`) by same-directory atomic replacement. A single
controlled LaunchAgent reload loaded the new modules in PID `43286`; readiness
returned in two seconds, the local and public endpoints remained `ready`, and
the service stayed on one `8091` listener with migration `2026081601`.

The candidate isolation suite passed `150` tests with `46` subtests; the current
backend suite passed `963` tests with `197` subtests. The target lead order was
read-only checked before and after the cutover: it remained `pending_ship` and
`system_shipped=0`, with no fulfillment attempt or card reservation added. Full
hashes, patch replay, failure-recovery rehearsal, production backup, and the
executable rollback are recorded in
`outputs/lead-order-guard-20260819T204757+0800/evidence/verification-record.md`.

## 2026-08-26 前端关键路径性能优化发布

本轮完成订单与账号读取超时止损、订单图片直链优先与代理回退背压、页面按意图加载，以及账号状态自适应轮询。订单图片代理前后端均限制为 4 并发，并具备同订单 single-flight、失败负缓存和显式重试绕过；账号稳定态每 15 秒检查，刷新或验证活跃态保持 3 秒，页面隐藏时暂停并取消在途请求，任何批次未结束前不会叠加下一轮。

维护源提交为 `508b91a`、`f7afdbc`、`2f07bf1`、`946ba80`、`8a7dc8a`、`8e693dc`。低优先级单 worker 门禁为前端关键路径 5 文件 `80 passed`，后端图片契约 `15 passed / 3 subtests`，TypeScript、Vite build、构建产物校验、`py_compile` 与 Ruff 均通过。生产发布只增量写入新静态资产，原子替换 `static/index.html`、资产代际清单和 `reply_server.py`，随后执行一次受控服务重载；没有数据库写入或迁移。发布后本地与公网 readiness 均为 `ready`，迁移保持 `2026082502`，单个 `8091` listener，公网 HTML 与入口 JS 分别和生产本地文件哈希一致，OpenAPI 已暴露图片端点的 `retry` 参数，五个账号 listener 均恢复心跳，启动切片未出现 ERROR、Traceback 或 CRITICAL。回滚原件、候选、校验脚本及验证记录位于 `outputs/frontend-critical-20260826T005740+0800/` 与生产 `_rollback` 同名目录，`rollback.sh --check` 为 `PASS`。
