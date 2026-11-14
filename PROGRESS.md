> 当前生产快照与开放项统一以 docs/handoff.md、BLOCKED.md 为准；下方为历史执行记录。

## 2026-10-01 法国鱼登录失效强提醒全链路已闭环

03:00:00 UTC 原子切换 App-A 到 `xianyu-ai-manager:france-login-alert-20261001T025717Z`，只在法国鱼登录强提醒路径增加数据库原生 `webhook + provider=flashduty` 兼容；前端、迁移、其他账号和回复逻辑保持。法国鱼已启用飞书与 Flashduty 两条专用绑定，Bark 继续禁用，邮件与 QQ 邮箱不参与；分派为立即提醒、2 分钟语音、再过 3 分钟有限语音，认领不等于恢复。

中国时间 11:06:22～11:11:43 完成不破坏真实登录态的合成 `Critical → Ok` 验收：飞书首报／恢复均 HTTP 200，Flashduty 打开／恢复成功，跨过两个升级时间窗后事件最终 `closed`。Neat Freak 新鲜回读确认容器 healthy/restart0、迁移1602、数据库 quick_check=ok、双公网 ready、法国鱼会话 success、默认回复关闭／AI开启／5条关键词保持。平台升级已验证，实际电话响铃／接通仍以手机通话记录为外部证据。入口见 `docs/account-login-strong-alert.md` 与 `outputs/france-alert-channel-bind-20261001/verification-record.md`。

## 2026-09-27 合并仪表盘已恢复，仅保留 AI 长文本格式修复

前一轮候选错误地从运行后端镜像派生，丢失了单独持久化的最新合并仪表盘。05:17:12 UTC 已纠正为 `xianyu-ai-manager:ai-json-fix-combined-dashboard-20260927T0408Z`：以正式登记的 `dashboard-daily-seven-20260921-52a5` 为完整基底，只覆盖 `ai_reply_engine.py`。987份 `/app` 文件完整比较只有该文件变化；公网首页和入口恢复为合并版的 `0e21b828...` / `index-5_VQD1E7.js`。

AI 修复保持：长中文概览作为普通文本原样保存，模型不重复概览，token预算2400，截断时单次重试，最终不展示 JSON 行列错误。活跃容器28/28商品档案回归通过，无真实模型调用和买家消息。容器healthy/restart0，双公网与18091 ready200，迁移1602，环境/挂载和八组配置/档案摘要前后完全一致。证据见 `outputs/ai-json-fix-combined-dashboard-20260927/verification-record.md`；回滚目标是正确的纯合并仪表盘基线，不回错误分开版、不恢复数据库。

## 2026-09-16 自动发货与AI持久恢复：已上线并复核

04:16 UTC发布`delivery-ai-reliability-20260916T041339Z`，一次App-A加载、迁移1602，仅11后端源；月内结算前端、八表与账号策略保持。真实依赖129项、旧镜像兼容、生产副本73表保护、隔离PG/Redis/BullMQ重试与1次provider连通检查通过。旧65项六文件开发候选已被取代。

04:28全491文件/运行/回退依赖及74,870,784字节备份复核PASS，04:29双公网80资源通过。新恢复账本9成功/1被新消息替代，日志无错误；3账号仍需人工登录，P95和完整语义质量未据此关闭。只读续接没有重复部署。当前证据统一见`outputs/delivery-ai-reliability-20260916/completion-20260916/verification-record.md`及同目录`neat-closeout/closeout.md`；没有提交、推送或清理其他用户资产。

## 2026-09-15 指定店铺统一回复恢复与收尾（04:09 UTC）

03:59:32 UTC已恢复固定回复开关，AI保持现场原值关闭，原文和排除规则保留。04:09:55只读复核保持(1,0)，恢复后自然日志2次统一回复成功、0次未确认；待付款类别尚未单独验收。容器身份／启动时间和五组配置哈希保持，healthy／ready、迁移1403、双公网200。窗口1条后台ERROR、0 Traceback，来源补查被拦截，未扩大处置。

本轮编译／Ruff／Git差异检查通过，脚本与测试未改；五份文档／私有记忆改前原件已归档。只清理1个18194字节的可再生缓存，回退备份和业务数据保留。用户要求的固定回复店铺例外已写回交接和项目记忆。Neat Freak入口链接越界，专用校验未运行，本次为限定收尾。证据：`outputs/unified-reply-restore-20260915/neat-closeout-20260915/closeout.md`。

## 2026-09-15 QR发布收尾核验（03:41 UTC）

QR full镜像及02:29:38启动时间保持，281个运行文件、账号配置和迁移1403匹配，双公网与资源哈希通过，最近10分钟错误/Traceback0；备份quick_check=ok。当前状态聚合8 success/2人工态，不代替真人扫码验收。本轮无生产写入或重载。QR三目录253文件、6,510,682字节未发现可确认删除缓存，材料全保留。运维脚本AST/Ruff通过，文档/私有项目记忆已归档更新；Neat Freak入口不可读、回退实际入口源码补充读取被拦截，两项限制如实登记。证据：`outputs/qr-login-closeout-20260915/closeout.md`。

## 2026-09-15 QR后端修复已通过唯一一次应用重载生效

用户明确允许一次应用重载后，02:29:35～02:29:44 UTC仅执行一次app-a重建，运行与manifest切到`qr-login-atomic-20260915T015834Z-full`。候选与当前运行逐文件核对仅QR后端不同，隔离无网无卷启动ready，数据库备份quick_check通过。运行QR哈希匹配候选；前端、启动配置、数据卷、10账号相关配置、迁移1403和其他服务保持。02:30双公网及静态哈希通过，7账号WebSocket重连成功、28次正常心跳响应，窗口错误/Traceback0。没有第二次重载、现网回退或真人扫码代验；原3个人工登录态保持。证据`outputs/qr-login-activation-20260915/verification-record.md`及同目录收据。后端“未激活/待授权”已成为历史。

## 历史：2026-09-15 QR前端零重启发布，核心后端当时待激活

02:05 UTC已完成前端`interrupted`提示的原子发布；完整后端候选`qr-login-atomic-20260915T015834Z-full`42项隔离测试通过但未激活。运行容器仍为`browser-pairing-resume-20260915T001515Z`加静态覆盖，未来重建manifest指向UI-only的`qr-login-atomic-20260915T015834Z-ui`。保留全部旧资源，最终入口`index-lbeUypqZ.js`；双公网ready及JS/CSS/账号页哈希匹配。容器与Python PID/启动时间、账号配置、数据卷和迁移1403均保持，没有重启服务器或应用。

首次前端连续性检查因Docker挂载列表顺序变化误报，自动回退成功；用同组挂载全排列哈希确认内容不变，改为规范化排序后检查，未放宽门禁。最终单元`qr-login-atomic-20260915T020435Z`全部12项连续性检查通过，前端回退脚本在对应云`_rollback`目录。当前架构无Python热加载入口，核心扫码修复即时生效仍须允许一次应用重载及连接重连。证据：`outputs/qr-login-atomic-20260915/verification-record.md`。

## 2026-09-15 浏览器扩展 1.2.4 人工验证续跑上线

云生产已切到 `xianyu-ai-manager:browser-pairing-resume-20260915T001515Z`，迁移保持 `2026091403`。手动扩展配对遇到消息页人工验证时进入非终态 `verification_required`，扩展以 `chrome.storage.session` 暂存同一配对，打开或聚焦官方消息页，并在标签页/Cookie/定时事件后自动重试；终态错误仍失败关闭。监控台持续轮询并展示人工验证入口。

门禁：后端定向两套各16 passed+2 subtests、扩展16 passed、账号页55 passed、tsc/py_compile/Ruff/静态构建通过；候选以断网且不挂生产卷方式启动 ready。发布后容器 healthy/restart0、双公网 ready/1403、任务文件与两份扩展 ZIP 哈希匹配，回退脚本与数据库备份在位。唯一外部门禁是账号持有人安装或重新加载 `1.2.4`，创建一个配对并在官方消息页完成真实滑块，确认同一配对自动成功。发布证据：`outputs/browser-pairing-resume-20260915/releases/browser-pairing-resume-20260915T001515Z/verification-record.md`；正式收尾：`outputs/browser-pairing-resume-20260915/neat-closeout-20260915/closeout.md`。

## 2026-09-14 全账号启用后记忆与临时产物收尾（14:45 UTC）

现场复核10账号quality=on、订单闭环全名单、同镜像/1403/healthy，9份任务源码匹配，回退链依赖齐全。公网14:40 UTC复查200，首次HTTPError保留不推测原因。只读窗口626行心跳、错误/Traceback0；未重启或再次发布。

清理88项Python字节码和空传输日志；7份过期组装目录先将4046个非缓存文件完整归档、逐文件核验哈希与权限后移除。独有旧源码及历史脚本引用通过归档保留，最终冻结/发布候选、旧失败证据和有效回退未删。私有项目记忆写回并保留完整改前快照。证据及恢复说明：`outputs/ai-conversation-quality-20260914/all-accounts-on/neat-closeout-20260914/closeout.md`。Neat Freak官方入口受访问限制，本次为限定范围收尾；完整语义等未验收项保持开放。

## 2026-09-14 全10账号新版AI回复正式启用（13:43 UTC）

用户明确要求全部账号on，执行单元`all-quality-on-20260914T134304Z`实际PASS；10个现有账号质量和订单闭环名单全覆盖，quality_mode逐个on。使用同一已发布AI镜像、同9份源码、同模型配置和1403数据库；关闭1项会在AI前返回的固定直答开关，保留原文和其余默认配置。备份及选择性回退已保存，未覆盖数据库或混入并行浏览器导入代码。

独立公网/运行复核通过；最近重建窗口88条心跳、错误及Traceback0，真实买家语义质量仍待验收。新增`ops/ai_quality_rollout_all.py`，合成数据库验证开关恢复和并发冲突事务回滚，语法/Ruff通过。原磁盘单账号on、容器shadow差异已记录并随全账号指令应用。HTML解释报告和依据见`outputs/ai-conversation-quality-20260914/all-accounts-on/verification-record.md`。

## 2026-09-14 部署与交付收尾（13:06 UTC现场核验）

生产`ai-quality-20260914T121845Z`/1403仍健康，9份任务源码匹配发布清单，双公网ready。用户已授权单账号on并接手执行，切换脚本已交付且语法通过；现场仍为单账号shadow，未见成功收据，本轮仅只读生产。最近10分钟有1条Token刷新失败、0个Traceback，尚未确认根因。672个冻结候选文件无漂移，维护源后续浏览器导入改动完整保留。

当前状态、执行归属、脚本证据及未验收项同步到交接与私有记忆，文档原件和完整旧记忆保留。Neat Freak入口因授权目录限制不可读取，官方验证未执行，不将限定范围收尾校验冒充技能全套通过。详见`outputs/ai-conversation-quality-20260914/neat-closeout-20260914/closeout.md`。无新部署、全账号扩围、知识发布、交易写入或Git提交。

## 2026-09-14 AI会话质量代码部署（12:20 UTC）

按用户“你先部署上线吧”执行：最终冻结候选派生镜像`ai-quality-20260914T121845Z`已切入云app-a，迁移1302→1403，后台回复纠错已发布，新质量链仅原定单账号shadow。原10份AI开关逐行保留。最终镜像实际隔离启动、11接口、14列读写、旧镜像在升级库读写均通过；生产副本迁移保持59张原表内容不变。持久数据库备份、原镜像和回退脚本已保存，未还原/覆盖现库。

12:26 UTC核验：容器healthy/restart0、完整性ok、双公网ready200/1403，新入口JS/CSS/Keywords分包字节匹配，反馈未认证401；发布后454行心跳、错误与Traceback为0。2条评测证据回归本轮实际通过，既有31条前端测试/构建结果对应冻结源未漂移。完整语义质量与真实生效仍单独待验，不宣称0～7全部完成。证据`outputs/ai-conversation-quality-20260914/release-review/ai-quality-20260914T121845Z/verification-record.md`。

## 2026-09-14 AI会话质量续接（10:31 UTC检查点，未发布）

完成状态误清空、裸数值误选单、未到账指代拦截及中文候选选择修复；回放改为独立临时数据库、显式起始资源和真实前文，整体判定必须同时满足结构/运行/断言。40段81轮stub回放现为严格零差异；164项重点后端回归/51子场景通过。反馈服务增加源前文、私人事实保护、实时潜在冲突及人工确认hash；前端27项与tsc通过后仍在补明确适用阶段，候选最终资产以末次冻结为准。新增1403用于升级已记旧1402的开发库，生产仍1302。

真实模型评测与程序回归分开记录，五轮主线已产生独立实际provider报告并承接余额0；真实40段最终评分、视觉完整覆盖、整镜像兼容回退、灰度及3类真实纠错闭环未全部验收。来源`outputs/ai-conversation-quality-20260914/continuation-final-targeted.xml`、`integration-strict-40-continued.json`、`live-evaluation/`。保留全部旧失败基线，不宣称本轮任务0～7已完成。

# 商品档案批量「覆盖并发布 / 导入并发布」（2026-08-30 · 已上云，当前运行 ikdp-20260830-1928）

- 需求：档案搬运两个方向原来只写目标草稿，用户仍要逐账号逐商品手点「发布」；本次让分发/导入都可勾选「直接发布」，批量覆盖后逐目标版本 +1 立即生效（AI 正式回复只消费 published——ai_reply_engine L879，发布即换脑）。用户拍板：源商品不动（q1a）、两个方向都加（q2b）。
- 后端（db_manager.py / reply_server.py）：版本递增三件套抽成 `_publish_knowledge_profile_locked`（单品发布与批量共用一条写路径防漂移）；`copy_ai_item_knowledge_draft_to_targets` / `import_ai_item_knowledge_draft` 加 `publish=False` 参数——publish 时源档案 `_knowledge_has_pending` **整单失败关闭**（有待确认AI内容一个目标都不写），复制成功的每个目标在同一事务内发布；Copy/Import 请求模型加 `publish` 字段，message 双态（已覆盖并发布 N / 已导入并发布）；响应加 `published_count`/`published_version`。越权边界零放宽（跨账号仍逐 cookie `_ensure_ai_cookie_access`）。
- 前端（TransferModal / KnowledgeModal / ai.ts）：双方向「覆盖后直接发布」「导入后直接发布」复选框；当前档案 pendingCount>0 时分发侧复选框禁用并说明；发布模式确认弹窗合并覆盖提醒+「AI 立即按新档案回复买家」；按钮/顶部提示/toast 全双态；父组件透传 pendingCount、onImported 改用后端响应 message。
- 门禁：新增后端 8 用例（DAL 6 + 路由 2）+ 前端 vitest 3 用例，红→绿；publish 参数外溢修正 4 处既有断言；全量 pytest **1328 passed + 285 subtests**、ruff clean、tsc 零错误、定向 vitest 14/14、build 过。
- 部署：派生镜像基底 `no-false-l3-20260830-1736`，COPY db_manager.py + reply_server.py（工作树版=容器版+本任务 7 块，逐行 diff 核对后整文件上车）+ static 整代三件套（入口 `index-C7AE_Hw6.js`）；一跑 PASS（19:19）+ AST 行为门禁 `ikdp_publish_gate_ok`；容器 healthy、双公网 ready、迁移 2026082901 不变、公网 JS 哈希与本地一致、Traceback=0、心跳 52 次/3min；DB 快照 `pre-ikdp-20260830-191913.db`；回滚 `rollback-app-a-ikdp.sh`（回 no-false-l3）。
- 遗留：工作树改动未 commit（登录线并行在制品同树，等统一提交归属）；金丝雀=用户下次分发勾「覆盖后直接发布」后，目标商品 AI 应立即按新档案回复。

# has_l3_memory 只在实测通过时才标 1（2026-08-30 · 已上云，基底已被 ikdp-20260830-1928 叠加）

- 病因（08-30 下午定案）：全量日志 08-27~30 grep「建档验证通过|免密续签成功|L3 主动保活成功」**零命中**，面板上的青色「免密续签」按钮却大面积亮着——四条写入路径在没有实测结论时都乐观标 1：① `reply_server._complete_official_login_session` 官方登录无条件写 1；② `xianyu_l3_memory._validated_fresh_cookies` 验证结论 `None` 时乐观放行；③ CDP 导入根本不验证（走 ② 的口子）；④ `qr_login._run_verification_browser` 在 `promote_profile` 之后硬写 `session.has_l3_memory = True`（晋升会整体替换 `browser_data/user_<unb>`，建档阶段的结论已不适用）。后果是「按钮亮着但从未验证」，账号真过期时才发现免不了密。
- 修复（4 个后端文件，+128/-13）：口径统一为**只有就地验证真点到「快速进入」或真实续签换到了新会话才允许标 1**。`_validated_fresh_cookies` 收紧为 `quick_entry_verified is not True and not unverified_ready` → 不写 `.l3_ready`、`has_l3_memory=False`、`error_code=quick_entry_unverified`；新增 `unverified_ready` 只豁免 `passwordless_refresh`（未换新已在上游拦掉，走到这里＝服务端真轮换过会话，是最强证据；不豁免会连带打断保活与被动恢复）。`import_from_cdp` 改判 `status=="success"` 即返回，不再把「建档成功但没验证」误报成建档失败。`reply_server` 落库改**三态**（None 不动 / False 如实清零 / True 才置位），扫码状态端点改传 `l3_quick_entry_verified`。官方登录改写 0 + `_schedule_l3_memory_verification()` 排一次后台就地验证（**这步必需**：保活与被动恢复都以 l3mem 为闸门，只写 0 不补验证等于把官方登录号永久钉死在 0）；`cookie_manager` 新增 `verify_l3_memory`/`schedule_l3_memory_verification`，复用监听实例既有 `_reseed_l3_memory`（重建+就地验证+如实标记+换发会话过交接门禁）。
- 门禁：新文件 `tests/test_l3_memory_honest_marking.py` 13 例（建档三态 / 续签豁免 / CDP 如实 / 二次验证晋升不虚标 / 落库三态 / 官方登录写 0 且排验证 / CookieManager 验证入口），红→绿；既有 5 例修订（原先编码了乐观语义）；全量 **1317 passed + 285 subtests**、ruff clean。部署脚本含 AST 行为门禁 8 项（本地正反双测：旧版 HEAD 判 `missing kwonly arg unverified_ready` 证明门禁真在测）+ 四文件基线 md5 断言 + guard 防丢断言。
- 部署：layered-patch 基底 `l3-handover-guard-20260830-1649`，一跑 PASS（17:36，21 秒）；容器 healthy、ready 200、迁移 2026082901 不变、Traceback=0、5 账号监听 75 秒内全部重连心跳；DB 快照 `pre-no-false-l3-20260830-173636.db`；回滚脚本 `rollback-app-a-no-false-l3.sh`。
- 遗留：**不回溯清洗存量**——小梅 `l3mem=1` 是真的（两次真实换发会话背书），chen `l3mem=1` 属存量虚标（08-29 扫码验证结论 None 乐观放行），要清需对它跑一次真实验证；另 `probe_proxy_egress` 仍无传输层重试，青果隧道冷启动会让保活/手动续签偶发空跳一轮（可重试无伤害，待拍板）。

# L3 免密续签交接门禁 + device_id 连续性（2026-08-30 · 已上云，基底已被 no-false-l3-20260830-1736 叠加）

- 病因（08-30 下午实证，小梅 14:18 事故）：免密续签真的能换发新会话（系统史上首次，证明档案里有 passport 免密信任），但新会话 WS `/reg` 注册 401 `device_id_or_appkey_is_not_equal` 把健康监听冲掉线。根因三件套：`generate_device_id` 纯随机（每次实例化必换）+ 交接 runtime_state 原样继承旧 `current_token`（token 与 did 服务端配对）+ init 因 token 未过期跳过重签 → 「旧 token + 新 did」错配必 401。小梅已用 13:08 快照恢复（14:29 复原，掉线 11 分钟）。
- 修复（仅 `XianyuAutoAsync.py`，+211 行）：A) **did 连续性**——runtime_state 增设 `device_id`，构造函数经 `_resolve_device_id` 优先沿用，token/did 成对旅行；B) **交接门禁**——`_update_cookies_and_restart` 增参 `preflight_ws`（默认 False，死会话恢复路径行为不变），L3 两个换发点（`_execute_l3_keepalive`/`_reseed_l3_memory`）显式开启：merge 后 CAS 前用候选 jar 真实换 Token（`_preflight_candidate_session`，guard_did 隔离）→ unb 复核 → 真实 /reg 注册演练（`_preflight_ws_registration`，15s 预算读到结论即关）→ 全过才交接；任一步失败不 CAS、不动旧监听、写 `failed(handover_preflight_*)` 可重试不冻结。
- 门禁：新文件 `tests/test_l3_handover_guard.py` 16 例（含小梅 401 事故复现——断言旧监听不被替换），红→绿；全量 1304 passed + 285 subtests、ruff clean。部署脚本含 AST 行为门禁（本地正反双测：旧版 HEAD 判失败证明门禁真在测）+ 基线 md5 断言（防并行换代覆盖）。
- 部署：layered-patch 基底 `l3-manual-refresh-fix-20260830-1310`，一跑 PASS（16:49）；容器 healthy、ready 200、迁移 2026082901 不变、Traceback=0、5 账号监听 19 秒内全部重连；DB 快照 `pre-l3-handover-guard-20260830-164942.db`；回滚脚本 `rollback-app-a-l3-handover-guard.sh`。
- 遗留：**首次真实免密续签完整闭环待自然发生**（下次任一 L3 号续签，日志关键词 `交接门禁`/`handover_preflight`；did 错配已根治，有望首次走通）；三处虚标源（官方登录无条件写 l3mem=1 / 建档验证 None 乐观放行 / CDP 导入不验证）用户未选修，按钮亮≠真能免密的错觉仍在。

# 会话探测抗隧道冷启动（2026-08-30 · 已上云，当前运行 probe-coldstart-retry-20260830-1042）

- 病因（08-30 上午实证）：青果单通道隧道空闲后会掐掉下一个 CONNECT——纯 CONNECT 6 连测「首次 ReadError 0.2s、后 5 次全通 0.47s」，而 `probe_message_session_*` 对首个 POST 无传输层重试，探测时隙最早的账号波波吃冷隧道第一枪（寻艺自 01:24 连败 9h，令牌续不上；chen 间歇中招；小梅骑暖隧道全过）。属 RETRYABLE、会话保留，业务未受损。
- 修复（fix `489a5f0` / main `dca59dc`，用户拍板只修探测不扩 QR 登录）：`utils/xianyu_session_probe.py` 新增 `_TRANSPORT_RETRYABLE_ERRORS`(NetworkError/ProxyError/RemoteProtocolError) + `_TRANSPORT_ATTEMPTS=2`；sync/async 外层改两次尝试循环，**每次新建 client**（换连接才有意义），命中传输层异常重试一次。**超时不重试**（已烧满 25s 预算，重试会翻倍）；其它异常与二次失败照旧落 `token_probe_exception`，对外错误码与语义零变化。内层「令牌过期就地重签」未动。
- 门禁：新增 6 用例（sync/async 各：冷连接换新 client 重试成功 / 传输层最多重试一次 / 超时与非传输异常不重试），红灯 5 failed → 绿灯；后端 tests 目录 **1271 passed + 285 subtests**、ruff clean。（`pytest` 不带路径会因 `outputs/` 归档快照同名 test 模块产生 35 个 collection error，属既有噪音，门禁跑 `pytest tests`。）
- 部署：layered-patch 基底 `login-proxy-delivery-fallback-20260830-0054`，仅 COPY 1 个后端文件；staging 与本地 sha256 一致；含**行为门禁**（容器内注入 ReadError 证明部署态代码确实换新连接重试、注入 ReadTimeout 证明不重试）。一跑 PASS，容器 healthy、18091 /health 200、迁移 2026082901 不变、Traceback=0、心跳恢复、app-b 零涉及；回滚脚本 `rollback-app-a-probe-coldstart-retry.sh`；部署前 DB 快照留存。
- 遗留：L3 保活试点号寻艺 `l3mem=0`，保活循环遇无记忆直接跳过＝试点空转；用户已拍板走「寻艺扫码重登建 L3 记忆」，**待用户手机扫码**（扫码登录已走住宅代理）。

# 登录代理全覆盖+发货双兜底（2026-08-30 · 已上云，当前运行 login-proxy-delivery-fallback-20260830-0054）

- A 扫码登录按账号注入住宅代理（fix `0de658b`）：`QRLoginSession` 增 per-session proxy/proxy_config；`generate_qr_code(proxy=)` 归一化，4 处 httpx 与验证浏览器改读 session 级代理；`reply_server.generate_qr_code` 可带 cid（归属校验→按号取代理注入），无 cid 保持零参兼容；前端重登带 cid、新增账号不带。死号扫码重登自此走住宅 IP。
- B 令牌过期就地重试（`8092e19`）：confirm/freeshipping 从 SESSION_INVALID_MARKERS 拆出 TOKEN_EXPIRED_MARKERS；撞令牌过期且响应已合并新令牌（fresh!=attempt）且本单未重试过 → 就地重试一次；对外 category 仍 session_invalid（上游零改动）。
- C 对账兜底扩面（`c6a9091`）：`invite_bridge._has_succeeded_fulfillment_message`（宁漏勿误）+ `_note_ship_drift` 覆盖「码已发×平台发货失败」单入 `_ship_drift` 对账队列（不重发码）；对账器零改动（发货前二次复核 fail-closed）。
- 门禁：后端 1256 passed + 280 subtests / ruff clean；前端 vitest 243 / tsc clean。部署：layered-patch 基底 `site-overview-collapse-20260829-2244`，首跑被 post_lock_count 假阳性回滚（Chromium 运行态锁属正常，该检查已改 informational），二跑 `-0054` PASS；回滚脚本就绪；app-b 零涉及。origin/main=`0ed67ae` 与云端一致。
- 遗留（08-30 上午定位）：青果单通道隧道**空闲首连被掐**（CONNECT 阶段 httpx.ReadError，重试即通）→ 寻艺探测自 01:24 连败 9h（RETRYABLE 会话保留、业务未受损）；修复方向=探测传输层异常就地重试一次，待拍板。另：L3 保活试点号寻艺 l3mem=0 保活实际空转，需扫码重登建记忆或换试点号。详见 `会话-2026-08-30.md`。

# 仪表盘全站经营折叠优化（2026-08-29 · 已上云，当前运行 site-overview-collapse-20260829-2244）

- 需求（用户 22:11 拍板 + 22:27 决策卡）：全站经营与运营概览（订单数/客单价）、订单/商品页（账号贡献）重复 → **默认折叠、纯标题一行**；分代理明细**停用代理直接隐藏**。
- 实现（main `698f73f`）：`SiteOverview.tsx` 默认折叠+localStorage 记展开偏好；折叠零接口请求、首次展开才拉全站合计/分代理明细；明细渲染前过滤 `is_active=false` 并移除恒定「状态」列；标题行 button + aria-expanded。权限语义与后端接口未动。`SiteOverview.test.tsx` 重写 5 例；全量 vitest 34 文件 241 例通过、tsc 0 错。
- 发布：`site-overview-collapse-20260829-2244` = 登录线 `session-refresh-fix-20260829-2220`（22:20 上线）+ static 整代（入口 `index-C3tlQHZg.js`，顺带补齐登录线任务 8 按钮文案前端）；回滚脚本 `rollback-app-a-site-overview-collapse.sh`；迁移 2026082901 不变、双公网 ready 200、Traceback=0、4 账号监听恢复。详见云 PROGRESS 顶部条目。

# 代理主站共享两连发（2026-08-29 · 已上云）

- 需求拍板（用户原话口径）：代理是“我的代理，消耗我的无所谓”——AI 平台与卡密自动发货全部同步主站；决策卡答复=AI 共享立即提交+部署、卡密发货完全同步主站。
- AI 平台站级共享（commit `1fb114f`）：db 层 `get_site_default_ai_provider_profile` + 双读路径（`get_ai_reply_settings` / `get_ai_reply_settings_for_user`）回退；顺序=账号绑定平台 > 账号自有 Key > 管理员站级默认已验证配置 > 系统全局 Key；回退时 `provider_profile_id` 恒 None、`api_key_source='site'`，前端 AccountList 显示「主站共享配置」，明文 Key 不下发、admin 未验证配置不外借；模型经 `resolve_ai_model_and_base_url` 与站级平台对齐。新测试 `test_ai_providers.py` +5。
- 卡密发货主站回退（commit `d7d5641`）：`XianyuAutoAsync._match_rules_with_site_fallback`（普通与多规格两分支同语义）——代理无自有命中规则时回退 admin 规则并消耗主站卡密；自有规则永远优先、商品显式发货方式（resource/off/invite）不回退、admin 自身不重复查询、发货计数落真实命中的主站规则行；db 层 `get_site_admin_user_id`，租户隔离 SQL 未动（fail-closed 保持）。新测试 `test_delivery_site_fallback.py` 8 条。
- 发布链（当日三连）：`multitenant-loginbase-20260829-2000` → `ai-site-share-20260829-2113` → `delivery-site-share-20260829-2132`（当前运行）；迁移 `2026082901` 三次不变；每次均容器 healthy、双公网 ready 200、Traceback=0、监听 9 任务恢复；回滚脚本三份就绪（见云 PROGRESS 顶部条目）。
- 注册现状：注册开+强制邀请码已上线（SMTP 经用户真实收件码验证后手动开启）；管理员已自行生成 1 个未使用邀请码（30 天有效）；普通用户 4 个全为历史停用态，尚无真实代理注册。

# 代理多租户（2026-08-29 · 六任务全部完成，已上云 multitenant-loginbase-20260829-2000）

- 目标：分销代理经邀请码注册进监控台，只管自己的闲鱼账号（销量/商品/AI/自助扫码重登），互不可见；admin 独享全站汇总+分代理明细+账号总览；禁用代理即账号下线。开发+测试完成即止，不部署不 push（等领导确认）。
- 顺序：任务 0 基线 → 1 邀请码注册 → 2 全站汇总+admin 明细 → 3 admin 账号总览 → 4 告警按归属路由+自助重登走查 → 5 禁用处置 → 6 越权渗透固化。
- 最大风险：与并行登录会话共享 4 文件（reply_server/db_manager/schema_migrations/XianyuAutoAsync）——只加不改其未提交 diff，git add 永远点名文件；其在制品已致 12 个测试红（见 BLOCKED 首条），完成口径按快照调整。
- 任务 0 完成（15:5x）：基线快照 12 failed + 1101 passed（归因并行在制品）；Ruff 全绿；并行在制品 12 文件清单已录（git status 快照 /tmp/tenant-task0-gitstatus.txt）；迁移号 2026082901 已被并行占用，本任务用 2026082902。
- 现状底账：registration_invites 表已在迁移存在（列全）、register_user 有 invite_code 参数但无校验实现、registration-config 硬编码 invite_required=False、前端有 invite_required 类型无输入框、cookies.user_id 归属/仪表盘按用户隔离/扫码会话归属校验均已在。
- 任务 1 完成（16:2x）：邀请码注册复活（v1.7.0 移除的功能）——auth_registration_service.py 服务层（创建/列表/吊销/开关，HMAC digest 存储明文只回一次，事务内唯一消费）+ 三个 410 路由复活 + PUT /api/admin/registration/invite-required + 前端注册输入框与管理区块。开关默认关=存量语义零破坏。新测试 8（test_registration_invites.py）+ 端到端改写；反向验证 7 红 1 绿（绿者恰为 legacy 用例）。
- 任务 2 完成（16:3x）：GET /api/dashboard/global-summary（任何登录用户见全站合计，无分用户泄漏）+ GET /api/admin/dashboard/agents（admin 独享分代理明细）；db_manager 两聚合方法（口径与 dashboard-summary 一致）；前端 SiteOverview 组件。新测试后端 2 + 前端 3。
- 任务 3 完成（16:4x）：GET /api/admin/accounts/overview（cookies JOIN users 单 SQL，掉线判定/归属/登录方式，绝不出 cookie value）；前端 AdminAccountsPanel 挂 Settings 管理区。新测试后端 1 + 前端 2。
- 任务 4 完成（16:5x）：走查结论=告警归属路由/绑定双校验/自助重登链路均已就位无需改产品代码；补回归锁 4 测试（test_account_ownership_routing.py）。
- 任务 5 完成（17:1x）：禁用处置——get_inactive_user_ids + cookie_manager 加载/启用护栏（停用属主账号标 disabled、enable 被拒）+ update_registration_user 启停后 reconcile_from_db 同步运行态（listener 下线/恢复），失败 503。新测试 4（handoff 2 + hardening 1 + registration 1），62 passed。
- 任务 6 完成（17:4x，18:1x 收全量门禁）：tests/test_privilege_escalation.py（7 用例 + 69 subtests）——纵向 41 条 admin 路由普通用户全 403 + 未认证 401 + admin 正控制；横向 24 条 cookie-scoped 路由跨租户全 403 + QR 会话 403/404 + 自有资源正控制。反向验证非空洞（关守卫即变红）。全量 `pytest tests/` 最终 2 failed + 1183 passed + 276 subtests——2 失败均为并行登录会话在制品地界（迁移号断言 2026082901≠2026082502），其余全绿含全部新增；test_application_architecture 路由数断言已随新增 6 路由更新 244→250。
- 部署清单备忘（等领导确认后）：生产开邀请码需管理页开关或 `registration_invite_required=1`；无新迁移（registration_invites 表 v1.6 起已在，迁移号 2026082902 未用上）。→ 已执行：2026-08-29 20:02 与登录地基合并上云（镜像 `multitenant-loginbase-20260829-2000`，迁移 2026082901——登录地基的 cookies 代理列所致）；注册开+强制邀请码同晚由用户验证 SMTP 后开启。

# 发货链路提速 + 平台状态自锁修复（2026-08-29 开工回执）

- 目标：①同买家多单即时发现（fan-out）＋付款核验 order_not_observed 短退避重试（2/4/8s），消除 30 秒兜底轮询造成的 p90 61-96 秒尾巴；②mark-fulfilled 幂等护栏回查平台真实状态破自锁；③对账重发器自动补「本地已发×平台待发货」并告警（默认 600s 一轮、每账号 ≤5 笔）。
- 顺序：任务 0 基线核验 → 3a 破自锁（invite_bridge.py）→ 1 定向发现 + 3b 对账重发器（invite_bridge_poller.py）→ 2 核验重试（XianyuAutoAsync.py）→ 3c 测试补齐 → 全量回归。
- 基线：三文件（test_invite_bridge / test_invite_bridge_delivery_fallback / test_delivery_payment_verification）75 passed + 2 subtests 已亲测；全量基线 N=1083 passed + 205 subtests（tmux 全量跑完，exit 0，614.61s）。
- 最大风险：mark-fulfilled 契约变更（本地已发不再直接返回成功）会改变既有用例 test_mark_fulfilled_already_shipped_without_platform_call 的断言前提——该用例断言的正是本次修复的缺陷行为，按新契约重写并加平台回查失败 fail-closed 用例兜底；其余门禁（ordinary+pending_ship、fail-closed）一律不放宽。
- 范围铁律：只改 XianyuAutoAsync.py / invite_bridge_poller.py / invite_bridge.py / order_sync_service.py(只读 helper) / delivery_stage_metrics.py(常量) / tests/；不部署、不动生产数据、不修存量卡单。

## 实现进展（2026-08-29）

- 3a 破自锁（invite_bridge.py）：mark-fulfilled 在本地已发时不再直接返回 succeeded——先 `_fetch_platform_order_status` 回查平台详情（fail-closed：查询失败一律 needs_review 不盲发）；平台已推进才算成功，平台仍待发货则走 `_execute_platform_ship`（免拼成团 + 虚拟发货，平台侧幂等）补发货。共享发货逻辑抽为模块级 helper 供对账重发器复用。
- 任务 1 定向发现（invite_bridge_poller.py `scan_buyer_orders` + XianyuAutoAsync.py 热路径钩子）：热路径完成一笔可信投递后，用一次 NOT_SHIP 待发货页定向查同买家其余待发货单（候选上限 5、同买家冷却 15s、复用 get_order_sync_lock），逐笔走与热路径一致的 `_verify_paid_order_for_delivery` fail-closed 门禁 + stage_order + scan_trusted_order；查不到静默交还 30 秒兜底轮询。
- 任务 2 核验重试（XianyuAutoAsync.py）：仅 error_code=order_not_observed（平台列表/详情暂未返回该订单）时按 2/4/8s 短退避重试，其余失败（requires_login/lead/身份不符等）保持立即放弃；`invite_delivery_latency` 埋点新增 buyer_fanout_ms / buyer_fanout_sent。
- 3b 对账重发器（invite_bridge_poller.py）：平台发现顺带登记「本地已发×平台 pending_ship」漂移单（零额外列表请求）+ logger.warning 告警；每 600s（env XIANYU_SHIP_RECONCILE_INTERVAL_SECONDS）一轮，逐笔回查平台详情双确认后补免拼+虚拟发货，每轮每账号 ≤5 笔，查询失败保留候选下轮再试（fail-closed）。
- 3c 测试：旧缺陷用例 test_mark_fulfilled_already_shipped_without_platform_call 按新契约重写为 3 条（平台已推进直接成功 / 平台待发货补发货 / 回查失败 fail-closed）；任务 1 新增 4 条、任务 2 新增 3 条、3b 新增 4 条（含反向验证：制造本地已发×平台待发样本，证明重发器补发货并告警，见 test_ship_reconciler_repairs_local_shipped_platform_pending_drift）。
- 验收结果（均亲测）：三文件 88 passed + 2 subtests（基线 75，重写 1、新增 14）；全量 `pytest tests/ -q` = 1096 passed + 205 subtests，exit 0（基线 1083，1096 = 1083 − 1 重写 + 14 新增），skipped 无新增。反向验证输出：`test_ship_reconciler_repairs_local_shipped_platform_pending_drift PASSED`——样本为本地 shipped/system_shipped=1 + 平台发现 pending_ship，重发器回查双确认后补免拼+虚拟发货一次（is_bargain/buyer 透传正确）、本地收敛 shipped、漂移队列清空，且捕获到「平台状态漂移」与「对账补发货成功」两条 WARNING 告警。
- 未动文件说明：order_sync_service.py / delivery_stage_metrics.py 在白名单内但本次无需改动（回查复用既有 fetch_xianyu_order_detail + parse_order_detail_payload，埋点复用既有阶段常量）。

## 发货提速（已上云 · 2026-08-29）

- 生产镜像 `xianyu-ai-manager:ship-speedup-20260829-072150`（覆盖 `XianyuAutoAsync.py` / `invite_bridge.py` / `invite_bridge_poller.py`，sha256 与维护源 HEAD `b0d6f4c` 一致）。基线 `p0p2-observability-20260828-2120`。
- 风控闸保持失败关闭：同买家 fan-out 15s 冷却、单次最多 5 笔、待发货只扫前 2 页；核验重试仅 `order_not_observed` 的 2/4/8s；对账默认 600s 一轮、每账号 ≤5 笔，只补免拼+虚拟发货，不重发码。
- 按用户拍板未修存量卡单（活跃号 10 笔、历史号遗留、代点未打开链接的 2 笔）。
- 健康检查：云端 18091 与公网 `xianyu.cxywjx.top` `/health/ready` = ready，迁移仍 `2026082502`。
- 回滚：`outputs/ship-speedup-20260829T072150+0800/rollback/rollback.sh --check|--execute`。证据：`outputs/ship-speedup-20260829T072150+0800/evidence/verification-record.md`。
- 下一笔真实新单才是现网速度金丝雀；代码门禁不能代替墙钟。

## 拼单发货修复（已上云 · 2026-08-29 14:48）

- 根因（当日调查实证）：拼团/两人小刀订单平台编码 `idleBizCode="6000"`、`xGlobalBizCode="idleShop|pinGroup|c2c"`，而 08-25 bundle-a 的 `classify_order_business_type` 只认 bizCode=="6" 或 LOGISTICS_SEND 按钮 → 拼团单判 unknown → 热路径拒发（order_business_type_unconfirmed 不重试）+ 30s 轮询永久跳过；仅买家再发一条消息触发二次核验才自愈。08-27 上云起生效，非 08-28/29 两笔提交引入。生产影响：1 笔卡 10h 已被申请退款、1 笔被买家取消、平台仍挂 ~10 笔拼团待发货存量。
- 改动 1（order_sync_service.py）：新增 `ORDINARY_BIZ_CODES = {"6","6000"}` 与 `ORDINARY_BIZ_CODE_KEYWORDS = ("pingroup",)`，分类循环命中即 ordinary；lead 分支与「lead∧ordinary→unknown」失败关闭语义一字未改。一处改动同时修热路径门禁、send-message 门禁、30s 轮询、对账重发器四条链路。
- 改动 2（XianyuAutoAsync.py）：`INVITE_VERIFY_RETRYABLE_ERROR_CODES = {order_not_observed, order_business_type_unconfirmed}`，2/4/8s 退避循环按集合判可重试；确定性失败仍首查即弃，重试上限/请求预算不变。
- 测试：新增 3 条（拼团分类三形态+冲突仍 unknown / 热路径 unconfirmed→重试→投递 / 真实 normalize_order_record 归一化拼团平台行→轮询 stage+发事件），均反向验证（stash 源码后变红）。定向 226 passed + 53 subtests；全量 **1101 passed + 205 subtests, exit 0**（HEAD 基线 1098 + 3，对账吻合）；Ruff/py_compile 过。
- 用户拍板（14:16 决策卡）：现在改码+补测试，部署等确认；存量 ~10 笔随修复自动收敛（不加豁免，幂等不重码）。14:44 用户确认部署。
- 发布（14:48）：镜像 `xianyu-ai-manager:pingroup-fix-20260829-144558`（基底=部署时刻运行镜像 `browser-ext-1.2.3-20260829-0745`，仅 COPY 两文件）。`DEPLOY_APP_A=PASS`；容器内两文件 sha256 与维护源工作树一致；本地 18091 + 公网双域名 `/health/ready`=ready；迁移 `2026082502` 不变；`rollback.sh --check`=PASS；启动切片 Traceback/ERROR=0；心跳恢复（295 次/3 分钟）。
- 生效证据：修复前每轮必打的「邀请桥订单跳过非普通业务类型」发布后 **0 次**。当前轮询跳过均为正当理由：2 笔 refunding（含用户要人工处理的退款单）、1 笔 cancelled、5 账号 skipped_reauth（登录过期，既有状态）。
- 存量收敛路径（多路）：①从没收到链接的存量单→轮询 stage+补链接；②已发过链接的→幂等跳过等买家点（日志见「已有下游消息操作」×4 笔）；③本地已发×平台待发货漂移→对账重发器 600s 首轮补免拼+真发货；④挂在过期账号上的→等用户扫码重登。
- 退款单（尾号 005037，ref_8e58c959c5）系统正确拒发（status=refunding），留用户人工处理。
- 证据：`outputs/pingroup-fix-20260829T144558+0800/evidence/verification-record.md`；回滚 `outputs/pingroup-fix-20260829T144558+0800/rollback/rollback.sh --check|--execute`（回 browser-ext-1.2.3）。

## AI 回复图片降级修复（已上云 · 2026-08-29 15:30）

- 根因（当日调查实证）：买家发图片消息时 `generate_reply` 先经 `_prepare_image_parts` 下载+六种安全校验（provider 兼容/CDN 白名单/响应类型/解码/像素上限/格式），任一失败抛 ValueError → 外层 except 只记 error_type 不记原因 → 整条回复放弃 → 买家收不到任何回复。08-27 上云起 ~20 次/天（18/27/18），与发货链路无关。
- 修复（ai_reply_engine.py 单文件）：两处调用点（订单感知主路径+legacy）捕获 ValueError 降级——warning 记具体失败原因（固定文案无敏感数据）+ image_parts 置空；纯图片消息由既有非文本引导接管（回「图片我这边看不了，麻烦文字描述下问题」并落 draft），混合消息走无图正常生成。六种校验零放宽，失败图片绝不进模型。
- 测试：新增 2 条（主路径纯图降级引导+不触模型+draft 落库 / legacy 降级无图生成），反向验证 stash 后恰好 2 红。全量 `pytest tests/` **1103 passed + 205 subtests**（基线 1101+2 对账吻合）；Ruff/py_compile 过。注意全量口径必须 `pytest tests/`，裸 `pytest` 会误采集 outputs/ 快照测试报 35 collection errors。
- 发布（15:30）：镜像 `xianyu-ai-manager:ai-image-fallback-20260829-152854`（基底 pingroup-fix-144558，仅 COPY 1 文件）。`DEPLOY_APP_A=PASS`；双哈希一致（本地=staging=容器 `bcdeabfb…`）；拼团修复标记仍在（派生链未丢）；`rollback.sh --check`=PASS（回 pingroup-fix）；部署后 4 分钟日志无 traceback，心跳/API/邀请桥轮询正常。
- 观察项：ValueError 应归零；新 warning `入站图片处理失败，降级为无图回复: reason=…` 将首次揭示线上实际失败原因是六种中哪一种（旧日志不记原因无法定位）。
- 证据：`outputs/ai-image-fallback-20260829T152854+0800/evidence/verification-record.md`；回滚 `outputs/ai-image-fallback-20260829T152854+0800/rollback/rollback.sh --check|--execute`。

# 扫码账号免密自动续签（五阶段）：已发布上线

- 目标：扫码账号留下持久浏览器记忆（L3），cookie 失效后免密自动续签，不必再绑密码。
- 顺序：0 基线 → 1 扫码落 profile/DB 标记 → 2 免密续签优先于账密 → 3 放开门槛 → 4 分层错误 → 5 CDP 接管。全部完成并于 2026-08-25 18:42 部署生产（用户明确指令将「部署前真人 canary」调整为「部署后首次真实观察」）。
- 发布内容：五阶段 `7055de7` + 审查优化 `330ab1c`（免密续签防假成功 session_not_renewed、快速进入按钮缺失判 fast_entry_unavailable、CDP 建档失败不虚标 L3、启动失败分类收窄）。
- 最大风险不变：闲鱼 passport「快速进入」和 CfT 指纹会漂移；代码测试不是真机证据，首次真实免密续签（约 10h 后 L2 过期时）才是真机验证。

# 当前生产状态

- 最终复核时间：2026-08-29 15:35。唯一活跃生产是云 HOST `app-suite-candidate` 容器 `app-a-cloud-app-a-1`，镜像 `xianyu-ai-manager:ai-image-fallback-20260829-152854`。容器 healthy，迁移 `2026082502`。Mac LaunchAgent / `8091` 已冻结，不得再据其推导线上状态。
- 镜像链（新→旧）：AI 图片降级（本镜像）→ 拼单修复 `pingroup-fix-20260829-144558` → 浏览器扩展导入修复 `browser-ext-1.2.3-20260829-0745` → 发货提速+破自锁+对账 `ship-speedup-20260829-072150` → P0/P2 埋点 `p0p2-observability-20260828-2120` → 小刀两段式、白屏固化、404 no-store、Bundle A / L3 / Toast / 仪表盘等。
- listener 注册隔离仍有效；`runtime_sessions` 只记录带 TTL 的临时操作，不代表 listener 数量。
- 维护源是 `/Users/mac/Documents/咸鱼监控台`；Mac `/Users/mac/Library/Application Support/XianyuManager` 是冻结回滚备份。两棵树不得整树互相覆盖。工作树中的 `.cursor/` 与未提交 `browser_extension/*` 继续保留，不清理、不覆盖。

## 部署后观察（替代真人 canary）

- 下次任一扫码账号登录成功 → 应写入 `browser_data/user_<unb>` 并置 `has_l3_memory=1`（账号列表出现 L3 标识、`auto_refresh_supported=true`）。
- 约 10 小时后 L2 过期 → 观察 `account_session_refresh`：`浏览器记忆免密续签成功`=目标；`session_not_renewed`=网络类可重试；`fast_entry_unavailable`=单向 manual + 一次性告警邮件（需重新扫码）。
- CDP 接管（任务 5）代码级失败关闭测试全过；本机真实 Chrome 冒烟需开 `--remote-debugging-port` 后另行执行，未配置 `XIANYU_CHROME_CDP_ENDPOINT` 时该路径不启用。

## 证据路由

- 发货提速云端发布（08-29）：`outputs/ship-speedup-20260829T072150+0800/`（evidence/verification-record.md；回滚 `rollback/rollback.sh`）。
- 营收趋势图恢复早上版本发布（08-26 01:43）：`outputs/trend-restore-20260826T014313+0800/`（verification-record.md、post-deploy-verify.txt；回滚在生产 `_rollback/trend-restore-20260826T014313+0800/`）。
- 前端关键路径性能优化发布（08-26 00:57）：`outputs/frontend-critical-20260826T005740+0800/`（verification-record.md、source-head.txt；回滚在生产 `_rollback/` 同名目录）。
- 运营概览精修发布（22:28，含过载事故记录）：`outputs/hero-refine-20260825T222457+0800/`（evidence/verification-record.md、original/、rollback/rollback.sh + static-original）。
- 仪表盘图表区重组发布（20:59）：`outputs/dashboard-refine-20260825T205258+0800/`。
- L3 发布：`outputs/l3-login-deploy-20260825T183702+0800/`（evidence/verification-record.md、original/、candidate/、rollback/rollback.sh + db-backup + static-original）。
- Toast 静态发布：`outputs/knowledge-toast-20260825T190639+0800/`（并行会话，纯前端）。
- 上一发布：`outputs/bundle-a-20260825T133612+0800/`（evidence/verification-record.md、patch、rollback）。
- 当前发布、历史发布与回滚：`docs/handoff.md`。
- 尚未闭合的外部门禁：`BLOCKED.md`。

## 2026-09-01 DeepSeek 入站图片 CDN 诊断任务（本轮）

- 任务 0 已复核：工作树存在并行未提交资产，图片视觉定向基线 `PYTHONPATH=. .venv/bin/pytest -q tests/test_xianyu_image_vision.py` 为 `8 passed`。
- 云端只读复核：`app-a-cloud-app-a-1` 镜像为 `xianyu-ai-manager:probe-backoff-20260831-1216`，状态 `running/healthy`，`/health/ready=ready`，迁移 `2026082901`。
- 已知现象：云端 2026-09-01 16:06:40、16:09:17 出现 `inbound image response is not an image`，固定话术为本地降级分支返回。
- 目标顺序：先补状态码/Content-Type/响应字节数/host 的脱敏诊断，再依据真实响应做最小兼容修复，保留所有图片安全门禁。
- 当前最大风险：没有真实买家图片 URL/envelope，暂时只能完成合成回归；真实单图进入 provider 仍是外部门禁。
- 本任务默认只生成候选和证据，不改变生产镜像；发布需另行明确授权。

- 任务 1/2 候选改动（ai-image-cdn-fix-20260901T162530+0800）：非 200 响应记录 host/status/Content-Type/bytes；Content-Type 改为提示字段，Pillow 实际格式决定可接受类型；按用户决定移除应用层像素宽高上限，保留 4MiB 响应上限与 Pillow 解码保护。
- 候选回归：`PYTHONPATH=. .venv/bin/pytest -q tests/test_xianyu_image_vision.py` = `12 passed, 2 subtests passed`；Ruff、py_compile、git diff --check 均通过。
- 真实样本门禁仍未闭合：当前没有可用的真实买家图片 URL/envelope，候选未上云；生产仍保持原镜像。
- 候选证据已收口：`outputs/ai-image-cdn-fix-20260901T162530+0800/` 已生成 modified、patch、verification-record 与 rollback 四个角色；patch 隔离应用比对通过，rollback 隔离执行后恢复原始哈希通过，修改候选哈希仍保留。
- 现网复核：`app-a-cloud-app-a-1` 仍为 `xianyu-ai-manager:probe-backoff-20260831-1216`、`running/healthy`，`/health/ready=ready`、迁移 `2026082901`；本候选没有部署。

# AI 图片 CDN 兼容修复（2026-09-01 · 已部署，当前运行 ai-image-cdn-fix-20260901-1652）

- 用户拍板：部署图片处理修复，保留稳定版本回退，不影响生产数据和无关服务；不设应用层图片像素宽高上限。实际保留 4 MiB 响应体保护、HTTPS/CDN 白名单、Pillow 解码、JPEG/PNG/GIF/WebP 格式和最多 4 张图片门禁；有效图片以 Pillow 实际格式决定 MIME，不再因 CDN 返回 `application/octet-stream` 被误判为非图片。
- 候选与基线：候选镜像 `xianyu-ai-manager:ai-image-cdn-fix-20260901-1652`（ID `sha256:dcaf12cabec9535e7e556623bc6bada15b58b7b63292917e1db372fedfb1ca16`），基底/回退镜像 `xianyu-ai-manager:probe-backoff-20260831-1216`；容器内 `/app/ai_reply_engine.py` SHA-256=`194a5682b7710a93ac9e3a007b1a37ecb16b9b23155021f2cd862132bfe2b788`。
- 数据保护：部署前在线数据库备份 `/app/backups/pre-ai-image-cdn-fix-20260901T1652.db`，完整性 `ok`，SHA-256=`ef253a5643f5fb3d1e8fc9a76e007e718f377030618301934a3dbd8947489f4a`；仅重建 APP_A，未改迁移、持久卷、配置、账号资料或 APP_B。
- 发布：云 HOST `app-suite-candidate` 的 `app-a-cloud-app-a-1` 已 Recreate→Healthy，`DEPLOY_APP_A=PASS`，迁移 `2026082901` 保持不变；发布脚本与远端回滚脚本位于本轮 `outputs/ai-image-cdn-fix-20260901T162530+0800/` 及云端 `_deploy/_rollback` 目录。
- 部署后核验：容器 `running/healthy`、重启 `0`、OOM `false`；容器 readiness `ready`、数据库 `PRAGMA integrity_check=ok`；本轮日志 `ERROR/CRITICAL=0`、`Traceback=0`，5 分钟 listener 心跳行 `336`；`https://xianyu.cxywjx.top/health/ready` 与 `https://xianyu-cloud.cxywjx.top/health/ready` 均 `ready`、迁移 `2026082901`。完整输出：`outputs/ai-image-cdn-fix-20260901T162530+0800/evidence/post-deploy-verification.txt`。
- 回滚：本地生产 wrapper `outputs/ai-image-cdn-fix-20260901T162530+0800/rollback/production-rollback.sh` 的 `--check` 已通过；显式执行 `--execute` 时回到 `probe-backoff-20260831-1216`，并由远端脚本再次检查健康和 readiness。候选隔离回滚 `rollback.sh --check/--execute/--check-original` 已通过。
- 外部门禁：仍没有可复用的真实买家图片 URL/envelope，因此尚未把本次本地合成成功当作真实 CDN/provider 成功；下一步仅需在真实单图到达后观察脱敏 status、Content-Type、实际格式、字节数、耗时和 provider 返回。

# AI 图片任务 0 与最终门禁原样输出（2026-09-01）

- 任务 0 及最终门禁命令实际输出已保存并原样追加如下；工作树既有并行未提交资产保持不动。

```text
当前：Ruff 已定位为项目虚拟环境版本 0.15.20；重跑完整门禁并记录最终退出码。

$ git status --short --branch
## fix/session-refresh-misjudge-and-proxy-coverage
 M BLOCKED.md
 M PROGRESS.md
 M XianyuAutoAsync.py
 M ai_reply_engine.py
 M application_runtime.py
 M client_browser_login.py
 M cookie_manager.py
 M db_manager.py
 M docs/handoff.md
 M frontend/components/BusinessInsights.test.tsx
 M frontend/components/BusinessInsights.tsx
 M frontend/components/ItemKnowledgeModal.test.tsx
 M frontend/components/ItemKnowledgeModal.tsx
 M frontend/components/ItemKnowledgeTransferModal.test.tsx
 M frontend/components/ItemKnowledgeTransferModal.tsx
 M frontend/services/api/ai.ts
 M frontend/types/catalog.ts
 M reply_server.py
 M tests/test_ai_product_scoping.py
 M tests/test_browser_runtime.py
 M tests/test_client_browser_login.py
 M tests/test_item_knowledge_transfer.py
 M tests/test_session_refresh_endpoint.py
 M tests/test_xianyu_image_vision.py
 M tests/test_xianyu_l3_memory.py
 M tests/test_xianyu_session_probe.py
 M utils/browser_runtime.py
 M utils/qr_login.py
 M utils/xianyu_l3_memory.py
 M utils/xianyu_session_probe.py
?? .cursor/
?? docs/research/item-ui-demos/
?? docs/superpowers/plans/2026-08-30-item-knowledge-distribute-publish.md
?? docs/superpowers/plans/2026-08-30-item-traffic-adapter.md
?? docs/superpowers/plans/2026-08-31-client-device-renewal-claim-and-status-misjudge.md
?? docs/superpowers/plans/2026-08-31-fixed-egress-ip-rootfix.md
?? docs/superpowers/plans/2026-08-31-l3-goto-backoff-and-gate-validation.md
?? docs/superpowers/plans/2026-08-31-probe-retry-backoff.md
?? item_metric_collector_xianyu.py
?? l3-verify-exp.py
?? tests/test_db_transaction_boundaries.py
?? tests/test_item_metric_collector_xianyu.py
?? tests/test_l3_handover_guard.py
?? tests/test_l3_memory_honest_marking.py
?? "\344\274\232\350\257\235-2026-08-29.md"
?? "\344\274\232\350\257\235-2026-08-30.md"
?? "\344\274\232\350\257\235-2026-08-31.md"

$ PYTHONPATH=. .venv/bin/pytest -q tests/test_xianyu_image_vision.py
............                                                           [100%]
12 passed, 2 subtests passed in 0.49s

$ .venv/bin/ruff check ai_reply_engine.py utils/xianyu_message.py tests/test_xianyu_image_vision.py
All checks passed!

$ python3 -m py_compile ai_reply_engine.py utils/xianyu_message.py

$ git diff --check

FINAL_GATES=PASS
EXIT_STATUS=0
```

- 部署前云端只读基线实际输出：

```text
image=xianyu-ai-manager:probe-backoff-20260831-1216 status=running health=healthy
ready=ready migration=2026082901
```

- 部署后完整输出：`outputs/ai-image-cdn-fix-20260901T162530+0800/evidence/post-deploy-verification.txt`；生产候选部署与回退核验均以该文件和 `verification-record.md` 为准。

# AI 图片候选红绿反向验证（2026-09-01）

- 同一行为探针分别加载改前与候选文件，实际输出如下；未触碰云端业务：

```text
RED_BASELINE:
octet_stream_valid_png: error=ValueError: inbound image response is not an image
large_dimensions_5001x5000: error=ValueError: inbound image could not be decoded
pixel_cap_attribute_present=True

GREEN_CANDIDATE:
octet_stream_valid_png: parts=1 mime=image/png
large_dimensions_5001x5000: parts=1 mime=image/png
pixel_cap_attribute_present=False

REVERSE_VALIDATION=PASS
EXIT_STATUS=0
```

- 原始完整输出：`outputs/ai-image-cdn-fix-20260901T162530+0800/evidence/reverse-validation.txt`。

# AI 视觉模型路由（vision-routing）任务书 · 2026-09-01

## 任务 0：基线核对

```text
$ git status --short --branch
## fix/session-refresh-misjudge-and-proxy-coverage
 M BLOCKED.md
 M PROGRESS.md
 M XianyuAutoAsync.py
 M ai_reply_engine.py
 M application_runtime.py
 M client_browser_login.py
 M cookie_manager.py
 M db_manager.py
 M docs/handoff.md
 M frontend/components/BusinessInsights.test.tsx
 M frontend/components/BusinessInsights.tsx
 M frontend/components/ItemKnowledgeModal.test.tsx
 M frontend/components/ItemKnowledgeModal.tsx
 M frontend/components/ItemKnowledgeTransferModal.test.tsx
 M frontend/components/ItemKnowledgeTransferModal.tsx
 M frontend/services/api/ai.ts
 M frontend/types/catalog.ts
 M reply_server.py
 M tests/test_ai_product_scoping.py
 M tests/test_browser_runtime.py
 M tests/test_client_browser_login.py
 M tests/test_item_knowledge_transfer.py
 M tests/test_session_refresh_endpoint.py
 M tests/test_xianyu_image_vision.py
 M tests/test_xianyu_l3_memory.py
 M tests/test_xianyu_session_probe.py
 M utils/browser_runtime.py
 M utils/qr_login.py
 M utils/xianyu_l3_memory.py
 M utils/xianyu_session_probe.py
(未跟踪文件略，含本轮新增的两份任务书与会话上下文)

$ PYTHONPATH=. .venv/bin/pytest -q tests/test_xianyu_image_vision.py
............                                                           [100%]
12 passed, 2 subtests passed in 0.70s

$ .venv/bin/ruff check ai_reply_engine.py db_manager.py
All checks passed!

TASK0_BASELINE=MATCH
EXIT_STATUS=0
```

三条基线与任务书写的数字完全一致（12 passed / 2 subtests、ruff 全绿、分支名相符），无差异需要进 BLOCKED.md。

## 任务 0：理解确认

1. 目标：让带图请求发给视觉模型，纯文本请求保持原模型不变；模型名来自 provider profile 新增的 `vision_model` 列，留空即该平台无视觉。
2. 顺序：任务 1 先落库（迁移 + settings 透出），任务 2 才能读到 `settings['vision_model']` 做路由。
3. 最大风险：`_serialize_ai_provider_profile` 按位置取 `row[0..15]`，`vision_model` 必须追加到三处 SELECT 的末尾读 `row[16]`；插中间会让 `default_model` 之后所有字段静默错位，不报错但全部读错。
4. 次要风险：`get_ai_reply_settings` 有 6 个 return 分支，漏补任何一个都会在该分支上 `KeyError`。
5. 不碰：`AI_DEFAULT_MODEL` 常量值、生产数据库、部署；`_prepare_image_parts` 对 gemini/dashscope 抛异常的问题只记 BLOCKED.md 不顺手修。

## 任务 1：vision_model 落库 — 完成

- `schema_migrations.py`：新增 `_ai_provider_vision_model_v1` 与 `Migration("2026090101", ...)`，用现成的 `_add_column` 幂等加 `vision_model TEXT NOT NULL DEFAULT ''`；表不存在直接 return。
- `db_manager.py`：建表 SQL 在 `updated_at` 之后加该列（与 ALTER 的追加位置一致）；三处 SELECT（`list_ai_provider_profiles` / `get_ai_provider_profile` / `get_site_default_ai_provider_profile`）一律**追加到末尾**，`_serialize_ai_provider_profile` 读 `row[16]` 并留注释说明原因；INSERT 与 UPDATE 落该列，写入只做 `strip()`，**不套用 `default_model` 的预设回填**。
- `get_ai_reply_settings` 6 个 return 分支（profile 绑定 / 账号行+站级 / 账号行+系统 / 无账号行+站级 / 无账号行+系统 / except 兜底）全部带出 `vision_model`，无 profile 的给空串；`get_ai_reply_settings_for_user` 在基础 settings 里打底 `''`，profile 与站级两个分支各自覆盖。

## 任务 2：按模态路由 — 完成

- 新增 `AIReplyEngine._count_image_parts(messages)`：只数 messages 里真实的 `type == 'image_url'` 内容块，不接受调用方标志位。
- `_call_openai_api` 在 `try` 之前判定模态：有图 → `body['model']` 换成 `vision_model`；`vision_model` 为空 → 抛 `ValueError`，请求根本不发出。其余参数一字未改，deepseek 的 `thinking={"type":"disabled"}` 注入原样保留。
- `_prepare_image_parts` 在 gemini/dashscope 检查之后加同一道门禁：`vision_model` 为空直接抛 `ValueError`，一次 CDN 请求都不发。
- 日志改为 `model=<模型名> image_part_count=<数量>`，不含 URL / Cookie / Token / Base64。

## 任务 3：验证、候选与回滚 — 完成

候选目录：`outputs/ai-vision-routing-20260901T182830+0800/`，含 `original/`（改前文件 + `SHA256SUMS.txt`）、`modified/`、`patch/`、`evidence/verification-record.md`、`rollback/rollback.sh`。

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_ai_vision_routing.py
19 passed, 6 subtests passed in 2.45s
EXIT_CODE=0

$ PYTHONPATH=. .venv/bin/pytest -q tests/test_xianyu_image_vision.py
12 passed, 2 subtests passed in 0.74s
EXIT_CODE=0

$ PYTHONPATH=. .venv/bin/pytest -q tests/test_ai_providers.py
31 passed, 3 subtests passed in 2.80s
EXIT_CODE=0

$ .venv/bin/ruff check ai_reply_engine.py db_manager.py schema_migrations.py tests/test_ai_vision_routing.py tests/test_xianyu_image_vision.py
All checks passed!
EXIT_CODE=0

$ .venv/bin/python -m py_compile ai_reply_engine.py db_manager.py schema_migrations.py
EXIT_CODE=0

$ git diff --check
EXIT_CODE=0

$ PYTHONPATH=. .venv/bin/pytest -q tests/
2 failed, 1369 passed, 1 warning, 306 subtests passed in 191.18s
EXIT_CODE=1
```

全量的 2 个失败是同一个待裁决项（两处「最新迁移号」硬断言写死为 `2026082901`，文件在界限白名单外），已记 `BLOCKED.md`，未获授权不动。

### 反向验证红→绿

```text
RED-B 撤掉生产侧模态路由与门禁：
  6 failed, 13 passed, 6 subtests passed    EXIT_CODE=1
  还原后（SHA-256 一致）：19 passed, 6 subtests passed    EXIT_CODE=0

RED-C SELECT 里把 vision_model 插到中间 + 抽掉一个 return 分支的该键：
  7 failed, 13 passed, 5 subtests passed    EXIT_CODE=1
  其中 test_other_profile_fields_are_not_shifted_by_the_new_column 变红，
  证明「位置取列静默错位」这个不报错的 bug 被守住了。
  还原后（SHA-256 一致）：62 passed, 11 subtests passed    EXIT_CODE=0

original/ 真伪校验（工作区开工前带并行改动，git HEAD 不等于改前，故逆向重建）：
  original 覆盖后跑原定向测试：12 passed, 2 subtests passed   ← 还原干净
  original 覆盖后跑新增测试：  21 failed, 4 passed            ← 新测试确实测新行为
```

### 回滚演练

`rollback.sh --check` 与真实回滚均成功，回滚后 `pytest -q tests/test_xianyu_image_vision.py` 仍 `12 passed`；演练后已从 `modified/` 恢复，5 个文件 SHA-256 逐条对账通过，**候选文件当前仍为修改态**。

迁移 `2026090101` 只做加列，回滚代码后该列成为无人读取的惰性列，不需要也不应该 `DROP COLUMN`。

## 任务书 1 收尾：迁移号硬断言同步（领导授权）

`tests/test_client_browser_login.py:174` 与 `tests/test_delivery_center_backend.py:131` 把「最新迁移号」写死为 `2026082901`，新增迁移必然撞红。这两个文件在任务书界限白名单外，先停手记 `BLOCKED.md`；领导授权后同步为 `2026090101`（断言形式未变，仍是精确相等，未删测试、未加 skip、未放宽条件）。

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/
1371 passed, 1 warning, 306 subtests passed in 223.20s (0:03:43)
EXIT_CODE=0
```

两个文件已补进候选 `original/`（逆向还原为 `2026082901`）、`modified/`、`patch/` 与 `rollback.sh` 还原清单；扩充后重演回滚 → 回滚后 `40 passed, 13 subtests passed`，恢复后 7 个文件 `shasum -c` 全部 OK、仍为修改态。**任务书 1 完全闭合。**

# AI 视觉模型后台表单（vision-ui）任务书 2 · 2026-09-01

## 任务 0：基线核对

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_ai_providers.py
31 passed, 3 subtests passed in 1.65s
EXIT_CODE=0

$ cd frontend && npx vitest run components/AIProviderManager.test.tsx
Test Files  1 passed (1)
      Tests  2 passed (2)
EXIT_CODE=0

$ cd frontend && npm run typecheck
（无输出无错误）
EXIT_CODE=0

$ 前置检查：ai_provider_profiles 是否已有 vision_model 列
columns: [... 'created_at', 'updated_at', 'vision_model']
HAS_VISION_MODEL= True
schema_version= 2026090101
EXIT_CODE=0
```

三条基线与任务书数字一致，前置迁移 `2026090101` 已落，无差异需进 BLOCKED.md。

## 任务 0：理解确认

1. 目标：让后台「AI 平台配置库」能填 `vision_model`，灰度不必再手写 SQL 改线上库。
2. 顺序：任务 1 先在后端放行字段（Pydantic 白名单），任务 2 的前端表单才有意义。
3. 最大风险：`_normalize_provider_payload` 里 `default_model` 空值会回退预设默认模型；`vision_model` 若照抄，每个 deepseek 预设平台一保存就自动拿到视觉模型名 = 绕过灰度全量开视觉，且不报错。
4. 次要风险：Pydantic 模型不加字段则 `payload.dict()` 静默丢值，表单显示保存成功、刷新就没了。
5. 不碰：`db_manager.py`／`schema_migrations.py`／`ai_reply_engine.py` 一律只读；不部署、不碰生产库。

## 任务 1：后端放行字段 — 完成

- `AIProviderProfileCreate` 加 `vision_model: str = Field(default="", max_length=AI_MODEL_NAME_MAX_LENGTH)`；`AIProviderProfileUpdate` 加 `vision_model: Optional[str] = Field(default=None, ...)`，用 `None` 默认值配合 `payload.dict(exclude_none=True)` 实现「不传即保持原值」。
- `_normalize_provider_payload` 显式写 `'vision_model': str(data.get('vision_model') or '').strip()`，并注明**故意不套用** `default_model` 那套 `or preset_data[...]` 回退。
- `_provider_public_payload` 是 `{**profile}` 展开，确认无需改动。

## 任务 2：前端表单 — 完成

- `frontend/types/settings.ts` 的 `AIProviderProfile` 加**必填** `vision_model: string`；`ai.ts` 的 create / update 入参类型各加该字段。
- `AIProviderManager.tsx`：`ProviderForm`／`emptyForm`／`edit`／`save` 的 update 与 create 两个分支都传 `form.vision_model.trim()`；「默认模型」下方新增输入框（占位「留空＝该平台不支持图片」+ 一行说明含灰度做法）；列表行摘要加「视觉：<模型名>／未开」。
- `choosePreset` **未**覆盖该字段、`save` 的必填校验**未**复制给它，均加注释说明原因。
- typecheck 按预期在 `AIProviderManager.test.tsx:72` 报夹具类型错（`TS2741`），**按正确做法补夹具字段，没有把类型改成可选 `?`**。

## 任务 3：验证、候选与回滚 — 完成

候选目录：`outputs/ai-vision-ui-20260901T184934+0800/`。

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_ai_providers.py
37 passed, 6 subtests passed in 1.94s                        EXIT_CODE=0

$ .venv/bin/ruff check reply_server.py tests/test_ai_providers.py
All checks passed!                                            EXIT_CODE=0

$ .venv/bin/python -m py_compile reply_server.py              EXIT_CODE=0
$ git diff --check                                            EXIT_CODE=0

$ (cd frontend) npx vitest run components/AIProviderManager.test.tsx
Test Files 1 passed (1) / Tests 7 passed (7)                  EXIT_CODE=0

$ (cd frontend) npm run typecheck                             EXIT_CODE=0

$ (cd frontend) npm test
Test Files 35 passed (35) / Tests 261 passed (261)            EXIT_CODE=0

$ PYTHONPATH=. .venv/bin/pytest -q tests/
1377 passed, 11 warnings, 309 subtests passed in 168.08s      EXIT_CODE=0
```

### 反向验证红→绿（三轮）

```text
RED-D 让 vision_model 也走预设回退：
  3 failed, 36 passed, 4 subtests passed    EXIT_CODE=1
  （deepseek / openai 两个 subTest + 清空用例变红；custom 预设本身 default_model 为空故不变红）
  还原后（SHA-256 一致）：37 passed, 6 subtests passed    EXIT_CODE=0

RED-E 撤掉 Pydantic 两个模型上的 vision_model 字段：
  5 failed, 32 passed, 6 subtests passed    EXIT_CODE=1
  （证明「白名单不加字段 → payload.dict() 静默丢值」被守住）
  还原后（SHA-256 一致）：37 passed, 6 subtests passed    EXIT_CODE=0

RED-F 让 choosePreset 覆盖 vision_model：
  Tests 1 failed | 6 passed (7)             EXIT_CODE=1
  还原后（SHA-256 一致）：Tests 7 passed (7)    EXIT_CODE=0

original/ 真伪校验（逆向重建，每处替换断言恰好命中 1 次且还原后不得残留 vision_model）：
  pytest -q tests/test_ai_providers.py       → 31 passed, 3 subtests passed
  vitest run AIProviderManager.test.tsx      → Tests 2 passed (2)
  npm run typecheck                          → 无错误
  三条精确复现任务 0 的基线数字
```

### 回滚演练

`rollback.sh --check` 与真实回滚均成功；回滚后 `31 passed, 3 subtests` / `Tests 2 passed` / typecheck 无错误，仓库仍可用。演练后已从 `modified/` 恢复，6 个文件 `shasum -c` 全部 OK、仍为修改态。

本候选无数据库迁移，回滚不涉及 schema；`vision_model` 列由 `ai-vision-routing` 候选引入，保持原样。回滚本候选后后端仍能工作，只是没有后台表单可填。

# AI 视觉模型路由 · 生产发布（ai-vision）· 2026-09-02

领导拍板（09-01 19:44/19:46 决策卡）：授权上生产 + 克隆一份平台配置做灰度。09-02 14:09 接力会话按「在断点处继续执行」完成发布。完整核验记录：`outputs/ai-vision-deploy-20260902T142800+0800/evidence/verification-record.md`。

## 发布物

- 镜像 `xianyu-ai-manager:ai-vision-20260902-1428` = 运行中 `ai-image-cdn-fix-20260901-1652` + COPY `ai_reply_engine.py` / `db_manager.py` / `schema_migrations.py` / `reply_server.py` + static 三件套（入口 `index-BvPmkNia.js`，65 assets，保留上代 `index-C7AE_Hw6.js`）。
- **迁移 `2026082901 → 2026090101`**（`ai_provider_profiles.vision_model TEXT NOT NULL DEFAULT ''`）。所有现存平台配置 vision_model 均为空串 → 线上行为零变化，开视觉是后台人工动作。
- 隔离并行改动：`db_manager.py` / `reply_server.py` 工作区混有客户端设备续期等未提交改动，发布物 = 生产版 + 仅 vision hunks（18+3 全部命中，prod→clean 改动行与 vision diff 逐行相等，并行标记零泄漏）；static 先用「工作区 − vision 4 文件」逐字节复现生产 `index.html`（sha `ada2bb98…`）证明基线，再叠加 vision 构建。

## 门禁与核验（全部实跑，退出码 0）

```text
隔离树（生产 /app 源码 + clean 4 文件 + 工作区 tests）
  pytest test_ai_vision_routing test_xianyu_image_vision test_ai_providers test_delivery_center_backend
  → 81 passed, 18 subtests passed
回滚安全（旧代码跑已升到 2026090101 的库）→ ROLLBACK_SAFETY=PASS
镜像内 py_compile / 6 文件 sha256 / PARALLEL_ABSENT=OK / MIGRATIONS[-1]=2026090101
迁移演练（生产库在线快照副本 → 候选镜像）→ MIGRATION_REHEARSAL=PASS（16→17 列，fk 0）
DB 备份 /app/backups/pre-ai-vision-20260902T143548.db（44,666,880 B，integrity ok，sha256 0b42ad0e…）
compose Recreate→Healthy（14:35:53）；ready migration=2026090101；DB integrity ok / 17 列 / fk 0
容器内 5 文件 sha256 5/5 匹配；入口 JS 200；启动窗口 Traceback=0 ERROR=0 心跳 42
公网双域名 ready + 2026090101；/ 与入口 JS sha256 与本地构建一致 → PUBLIC_VERIFICATION=PASS
部署后 4 分钟：Traceback=0 ERROR=0 心跳 201；ROLLBACK_CHECK=PASS
DEPLOY_APP_A=PASS image=xianyu-ai-manager:ai-vision-20260902-1428
```

回滚：VM `_rollback/ai-vision-20260902T142800+0800/rollback-app-a-ai-vision.sh --execute`（本地 wrapper `outputs/ai-vision-deploy-20260902T142800+0800/rollback/production-rollback.sh`）；回滚后 vision_model 列保留、迁移号仍显示 2026090101 属预期。

## 上线后取证（只读日志）

- 上线 44 秒后（14:36:37）首条真实买家图片按新门禁降级：`reason=configured provider has no vision model for image parts`（一次 CDN 请求都没发）。
- 09-01 17:00 → 09-02 14:35 窗口：`calls_with_images=0`，`fallbacks=88` —— 部署前从未有图片进入模型请求，「零变化」成立。
- **根因 B 有数据了**：cdn-fix 的脱敏诊断 80/80 全为 `host=img.alicdn.com status=420 content_type=application/json bytes≈300`（另 8 例 `could not be decoded`）。服务端直连 `img.alicdn.com` 一律被 420 拒绝；当前下载只带 `Accept: image/*`、无 Referer、httpx 默认 UA。**vision_model 填了也过不了下载步**，待领导拍板下一任务。
- `ai_reply_settings` 有 6 个账号 `model_name=deepseek-v4-flash-vision-exp`（用户此前手工兜底，profile 7/10/11 各 2 个）。

# CDN 420 探测与请求头修复（任务书 4 · cdn-420）· 2026-09-02

## 任务 0：基线核对

```text
$ git status --short --branch
## fix/session-refresh-misjudge-and-proxy-coverage
 M BLOCKED.md / M PROGRESS.md / ...（共 60 行，含 09-01 视觉线与登录线在制品，与任务书前提一致）

$ PYTHONPATH=. .venv/bin/pytest -q tests/test_xianyu_image_vision.py tests/test_ai_vision_routing.py
31 passed, 8 subtests passed in 1.84s                          EXIT_CODE=0

$ .venv/bin/ruff check ai_reply_engine.py
All checks passed!                                             EXIT_CODE=0

$ shasum -a 256 ai_reply_engine.py
9dabaaf0d7edd61e70c804d329819f383faaaa1f18e40dbab8a0226e369141ff（== 生产镜像 ai-vision-20260902-1428 容器内该文件）
```

三条与任务书记录完全一致，无差异需进 BLOCKED.md。探测①要复刻的现状 UA：`Python/3.11 aiohttp/3.14.1`（requirements.lock 锁定 aiohttp==3.14.1，镜像按同一锁文件安装）。

## 任务 0：理解确认

1. 目标：查清 `img.alicdn.com` 对生产出口回 420 的真因，只在证实是请求头问题时才改 `ai_reply_engine.py:1604` 的下载头。
2. 顺序：任务 0 基线 → 等领导给 cURL 样本文件 → 任务 1 在 VM 容器内 6 组探测 + Mac 对照 → 按判读表决定进任务 2 或写 BLOCKED → 任务 2 改头 + 新用例 + 反向验证 → 任务 3 全量门禁、候选、回滚演练。
3. 最大风险：探测结论误判——若 420 是 IP 级或签名/Cookie 绑定，加头无效且会误导后续；判读表已写死三种分叉，不凭一组结果下结论。
4. 安全红线：不带 Cookie/Authorization 下载；样本 cURL 含领导登录 Cookie，只从本机文件读、任何输出不回显；六道校验与 CDN 白名单逐字不动。
5. 阻塞点：样本文件目前不存在（`~/Downloads/xy-image-curl.txt` 未找到），任务 1 等样本；任务 0 与探测脚本准备不依赖样本，先做。

## 任务 1：探测（只读）— 完成（15:07–15:20）

样本：领导 15:07 改为「用 ego-browser 自取」。goofish 网页聊天（已登录账号 = 日志 `account_3e39b6a9a5`）逐会话扫 `<img>`：可见 `<img>` 是 2×2 占位 png，真图在 `ant-image` 里，形态 **`img.alicdn.com/imgextra/i1/<uid>/O1CN…_!!<uid>-0-xy_chat.jpg`，无 query、无签名/时效参数**；CDP 抓到浏览器请求头 = Referer goofish + Chrome UA + sec-ch-ua*，**img 域无 Cookie**，浏览器 200 image/webp。样本文件 `outputs/cdn-420-probe-sample/`（0600）。

```text
7 组变体（VM 容器内 aiohttp 3.14.1 直连 / Mac 对照）      status  content-type      cache
VM ① 现状复刻 Accept + Python/3.11 aiohttp/3.14.1           420     application/json  MISS   body={"rgv587_flag":"sm","url":"https://g.alicdn.com/sd/punish/wait_h5.html?...action=wait..."}
VM ② ① + Referer https://www.goofish.com/                   420     application/json  MISS
VM ③ ① 但浏览器 UA                                          200     image/jpeg        MISS
VM ④ Accept + Referer + 浏览器 UA                           200     image/webp        MISS
VM ⑤/⑥ 浏览器全部头（无 cookie 可加）                       200     image/jpeg        HIT
Mac ① / ④                                                   200/200 image/webp        HIT
```

判读：**头部问题，UA 是决定因素**（②=420 说明 Referer 单独无效；③=200 说明 UA 单独即可；Cookie 不需要；URL 无签名故无「去 query」组）。云出口 + 非浏览器 UA 在缓存 MISS 时被阿里 WAF 打 420 惩罚页 → 进任务 2。证据 `outputs/cdn-420-20260902T151811+0800/probe/`（URL 只在 spec.json/url.txt）。

**界限外发现（已写 BLOCKED.md）**：生产同款 `request_public_http_sync` 在容器内下载同图 → `200 content_length=118704 body_bytes=587` / `297688 → 2050`，Pillow 解码失败。根因 `utils/outbound_http.py:424` `read(response_limit + 1)` 只返回缓冲区里的第一个 chunk。**只改 UA 头会把 420 换成 could-not-be-decoded**，需领导裁决扩界。

## 任务 2：只改请求头 — 完成（15:2x，代码在工作区，未部署）

- `ai_reply_engine.py`：新增常量 `AI_IMAGE_FETCH_USER_AGENT`（探测证实的 Chrome UA）、`AI_IMAGE_FETCH_REFERER = 'https://www.goofish.com/'`；1604 请求头改为 `Accept + Referer + User-Agent`。相对生产文件（`9dabaaf0…`）diff 恰为 2 个 hunk、其余逐字不动。
- `tests/test_xianyu_image_vision.py` 新增 `test_cdn_download_sends_browser_identity_headers_only`：断言 `request_mock.call_args.kwargs['headers']` 恰为三键、UA 以 Mozilla/5.0 开头且含 Chrome/、不含 aiohttp、无 cookie/authorization。

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_xianyu_image_vision.py tests/test_ai_vision_routing.py
32 passed, 8 subtests passed in 1.83s                          EXIT_CODE=0   （基线 31/8）
$ .venv/bin/ruff check ai_reply_engine.py tests/test_xianyu_image_vision.py   All checks passed!   EXIT_CODE=0
$ git diff --check                                                                                  EXIT_CODE=0

RED-G 把请求头改回只带 Accept：
  FAILED tests/test_xianyu_image_vision.py::AIImageRequestTests::test_cdn_download_sends_browser_identity_headers_only
  1 failed, 12 passed, 2 subtests passed                        EXIT_CODE=1
  还原后（sha 一致）：32 passed, 8 subtests passed               EXIT_CODE=0
```

验收 ②（185 用例非 CDN URL 下载前拒绝）、③（非 200 走 1614 降级、日志无 URL）随定向测试全绿。**任务 3（全量门禁/候选/回滚）暂停：单独部署任务 2 无意义，等领导对 BLOCKED 的扩界裁决。**

## 任务 2b（领导 15:26 授权扩界）：修 utils/outbound_http.py 读截断 — 完成

- `utils/outbound_http.py`：新增 `_read_bounded_body(content, limit)`（`iter_chunked(64KiB)` 累读到 EOF，累计超限抛 `response_too_large`），`request_public_http` 读体处改为调用它；相对 HEAD（= 生产 `00ba61eb…`）2 hunk / 26 行。
- `tests/test_outbound_http.py`：`_FakeContent` 改为模拟多 chunk 到达（`read()` 只回第一个 chunk、`iter_chunked()` 逐块吐）；新增 `test_multi_chunk_body_is_read_to_completion`、`test_body_limit_is_enforced_across_chunks`。

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_outbound_http.py tests/test_xianyu_image_vision.py tests/test_ai_vision_routing.py tests/test_ai_providers.py tests/test_outbound_integrations.py
93 passed, 10 warnings, 30 subtests passed in 4.37s              EXIT_CODE=0
$ .venv/bin/ruff check utils/outbound_http.py tests/test_outbound_http.py ai_reply_engine.py tests/test_xianyu_image_vision.py
All checks passed!                                                EXIT_CODE=0

RED-H 读体改回 read(response_limit + 1)：
  FAILED test_body_limit_is_enforced_across_chunks / FAILED test_multi_chunk_body_is_read_to_completion
  2 failed, 10 passed, 10 subtests passed                         EXIT_CODE=1
  还原后（sha 一致）：12 passed, 10 subtests passed                EXIT_CODE=0
```

## 任务 3：验证、候选与发布 — 完成（15:33–15:38）

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/
1380 passed, 11 warnings, 309 subtests passed in 180.59s          EXIT_CODE=0   （基线 1377 + 3，skipped=0）
$ git diff --check                                                EXIT_CODE=0
```

候选 `outputs/cdn-420-20260902T151811+0800/`（original/ = 生产版两文件、modified/、patch/ 三份、probe/、deployment/、evidence/、rollback/production-rollback.sh）。

**发布（领导 15:26 授权「过门禁直接上」）**：镜像 `xianyu-ai-manager:cdn-420-20260902-1538` = `ai-vision-20260902-1428` + COPY `ai_reply_engine.py` + `utils/outbound_http.py`，无迁移。镜像内 py_compile/sha256 OK；**行为门禁**（候选镜像临时容器、生产出口、真实样本、只读 GET）：`request_public_http_sync` body_bytes=118704==content_length、`_prepare_image_parts` 返回 1 个 data URI、Pillow WEBP (1080, 1440) → `IMAGE_PIPELINE_GATE=PASS`。DB 备份 `/app/backups/pre-cdn-420-20260902T153625.db`（integrity ok）。15:36:30 Recreate→Healthy，`DEPLOY_APP_A=PASS`；ready migration=2026090101 不变、DB integrity ok、容器内两文件 sha256 2/2、**运行容器内 `LIVE_IMAGE_PIPELINE_GATE=PASS`（118704 B，WEBP 1080×1440）**、启动窗口 Traceback=0 ERROR=0 心跳 57、回环 18091 ready、双公网 ready+2026090101、`ROLLBACK_CHECK=PASS`。回滚：`_rollback/cdn-420-20260902T153800+0800/rollback-app-a-cdn-420.sh --execute`（回 ai-vision-20260902-1428）。

**任务书 4 完成条件核对**：①探测表 7 组齐全且从 VM 容器发起 ✅；新用例证明请求头恰为探测证实集合 ✅。②全量 1380 ≥ 1377、skipped=0 ✅；ruff 绿 ✅；`AI_IMAGE_CDN_DOMAINS`/六道校验/日志脱敏逐字未动（patch 仅 2 hunk）✅；无 Cookie/Authorization 外送 ✅。③BLOCKED.md 已记「真实买家图片进入视觉模型」待灰度取证 ✅。

# 提示词 v2 · 买家问题优先（任务书 5 · prompt-v2）· 2026-09-02

## 任务 0：基线核对（17:4x）

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/
1380 passed, 11 warnings, 309 subtests passed in 205.85s (0:03:25)     EXIT_CODE=0   skipped=0（与任务书基线一致）

$ .venv/bin/ruff check ai_reply_engine.py
All checks passed!                                                     EXIT_CODE=0

$ shasum -a 256 ai_reply_engine.py ops/compare_reply_pipelines.py | cut -c1-16
1ed432972f0b28f3  ai_reply_engine.py        （== 任务书记录 == 生产容器 cdn-420-1538 内版本）
9e73707f395de4f1  ops/compare_reply_pipelines.py

$ git status --short --branch
## fix/session-refresh-misjudge-and-proxy-coverage
 M BLOCKED.md / M PROGRESS.md / M XianyuAutoAsync.py / M ai_reply_engine.py / ...（66 行，含视觉线+cdn-420+登录线在制品，与任务书前提一致；?? .cursor/）
```

三条全部与任务书一致，无差异需进 BLOCKED.md。

## 任务 0：理解确认

1. 目标：把「先念阶段台词」改成「先答买家问题、订单状态只选答案版本」，全部躲在开关 `ai_reply_prompt_v2`（env `AI_REPLY_PROMPT_V2` 优先）后；发布后开关 off，线上 prompt 逐字不变。
2. 顺序：任务 1 开关+v2 装配+faq_hint（含 off 逐字相同的固化常量测试）→ 任务 2 系统事件+意图词表（v2 only）→ 任务 3 shadow 由开关驱动 + 对拍脚本 → 任务 4 全量门禁 + 两文件派生镜像发布 → 任务 5 容器内 `AI_REPLY_PROMPT_V2=shadow` 对拍 ≥40 组拉回本机。
3. 最大风险：v1 路径被无意改动——对策是改前先用 `_call_configured_model` 打桩捕获 v1 的 system/user prompt 全文固化为测试常量，任何 v1 字节变化都会红。
4. 第二风险：`tests/` 现有断言——`test_ai_stage_playbook` 要 `_stage_directive('ordered_unpaid')` 含「不要催促付款」「是否遇到问题」、system prompt 含「阶段应对要求」「已付款待发货」；v1 逐字不动天然满足，v2 剧本也保留这三处字面。
5. 接缝：`generate_reply`/`generate_reply_async` 新增可选参数 `faq_hint: Optional[dict] = None`，默认 None 时对 v1 零影响；B 线（任务书 7 任务 4）以后传入。
6. 界限自查：只改 `ai_reply_engine.py`、`ops/compare_reply_pipelines.py`，新建 `tests/test_ai_prompt_v2.py`；不碰 `_prepare_image_parts`/`generate_rule_checked_reply`/`STAGE_STATUS_MAP`/`resolve_order_scope`。
7. 发布口径：基底=当前运行镜像 `cdn-420-20260902-1538`，只 COPY 两文件，无迁移，ready 迁移号 2026090101 不变。

## 任务 1：开关与 v2 装配 — 完成（17:5x 代码；18:5x 接力复核）

改动（`ai_reply_engine.py`，相对生产 `1ed43297…` 共 22 hunk，`/tmp/prompt-v2/engine-vs-prod.diff`）：
- 常量 `PROMPT_V2_ENV='AI_REPLY_PROMPT_V2'` / `PROMPT_V2_SETTING_KEY='ai_reply_prompt_v2'` / 取值 off·shadow·on（另接受 1/true/0/false）/ `PROMPT_V2_MAX_TOKENS=200` / `PROMPT_V2_LENGTH_RULE`「每句≤15字，总字数≤60字。先直接回答买家刚发来的问题。」
- `prompt_v2_mode()`：env 优先 → 系统设置 → 默认 off；`_prompt_v2_active(shadow)`：on 恒 v2，shadow 仅旁路候选走 v2。
- `STAGE_PLAYBOOKS_V2`：每阶段全部写成「- 若买家问 X → …」条件句（保留「不要催促付款」「是否遇到问题」字面）；`_stage_directive_v2` 抬头改为「阶段应对要求（先直接回答买家问的事；订单状态只用于选择答案版本，买家没问不主动复述订单状态；不得虚构阶段外事实）」。
- `_build_user_prompt_v2`：顺序＝`买家刚发来的问题` → 参考答案（仅 faq_hint 有值）→ 对话历史 → `订单状态（仅作回答条件…）` → 议价设置。
- `default_prompts_v2`：v1 各意图提示词只把「每句≤10字，总字数≤40字。」换成 v2 字数规则；新增 `availability`。`_resolve_system_prompt`/`build_product_system_prompt`/`build_product_reply_context` 新增 `prompt_version=1` 默认参数（既有调用零影响）。
- `generate_reply`/`generate_reply_async` 新增 `faq_hint: Optional[dict]=None`（B 线接缝）；只在 v2 生效时消费：intent 取其 intent（须在 v2 词表内），问题后插「参考答案（人工确认过；与订单事实冲突以订单事实为准）」；v1 路径完全忽略。
- v1 路径：system/user prompt 装配代码一字未动，`max_tokens` 仍 100。

```text
$ .venv/bin/ruff check ai_reply_engine.py ops/compare_reply_pipelines.py tests/test_ai_prompt_v2.py
All checks passed!                                      RUFF_EXIT=0

$ PYTHONPATH=. .venv/bin/python /tmp/prompt-v2/capture_v1.py && cmp v1_prompts.json v1_prompts.run1.json
V1_BYTE_IDENTICAL_OK      （run1=改前 sha 1ed43297 捕获的 3 组 system/user prompt；改后逐字节相同）

$ PYTHONPATH=. .venv/bin/pytest -q tests/test_ai_prompt_v2.py
21 passed, 13 subtests passed in 3.01s
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_ai_stage_playbook.py tests/test_ai_order_memory.py tests/test_ai_product_scoping.py tests/test_settings_and_reply_strategies.py tests/test_ai_vision_routing.py tests/test_xianyu_image_vision.py
99 passed, 10 subtests passed in 11.60s              （与任务书定稿时一致，tests/ 现有文件零改动）
```

`tests/test_ai_prompt_v2.py`（21 用例，任务书要求 ≥8）：开关 2（默认 off/读设置/env 覆盖/flag 归一）；**off 逐字相同 4**（paid_pending_ship·presale·shipped 三组固化常量 + faq_hint 在 off 下被忽略）；v2 装配 5（买家问题位置早于订单状态、60 字/200 tokens、剧本无「先安抚」「明确告知」起手且每行以「- 若」开头、faq_hint 注入位置与 intent 覆盖、无答案 hint 不改变任何东西）；shadow 路由 3（shadow 下正式=v1 旁路=v2、旁路 wrapper 非 shadow 返回 None 且 model_calls=0、on 下正式走 v2）；系统事件 4；意图词表 3。

反向验证 RED→GREEN（`/tmp/prompt-v2/task1-verify.log`）：
```text
=== 反向验证 RED：v2 user prompt 临时改回「订单状态在前」 ===
REVERSED: order summary moved before buyer question
FAILED tests/test_ai_prompt_v2.py::V2AssemblyTests::test_buyer_question_precedes_order_status
FAILED tests/test_ai_prompt_v2.py::V2AssemblyTests::test_faq_hint_injects_reference_answer_and_intent
2 failed, 19 passed, 13 subtests passed in 3.00s
=== 还原 → GREEN ===
5fe8d7a1c04e2638
21 passed, 13 subtests passed in 2.84s
```

## 任务 2：系统事件与意图词表（仅 v2）— 完成

- `SYSTEM_EVENT_REPLIES`：7 个方括号事件；`[我发起了退款申请]`→固定安抚句、`[我完成了评价]`→固定致谢句、其余 5 个 → None（落账号默认回复，既有行为）。整条消息去空白后**精确等于**事件才命中（混有正文不算）。v2 下在防抖/superseded 检查之后、取设置/图片之前短路返回，`metric_result='system_event'`，有文案且非 shadow 时落 draft。
- `HUMAN_HANDOFF_KEYWORDS=('人工',)` → 固定句「已经帮您转人工跟进啦…」，`metric_result='handoff'`，不调模型。
- `detect_intent(message, cookie_id, version=1)`：v1 词表与判定顺序逐字不变；`version>=2` 且 v1 全部未命中后，再判 `INTENT_V2_TECH_KEYWORDS`（怎么操作/怎么弄/然后呢→tech）与 `INTENT_V2_AVAILABILITY_KEYWORDS`（还有吗/有额度/现在可以吗/直接拍吗/这个可以吗→availability）。
- 验收用例：`test_seven_system_events_skip_model_in_v2`（7 事件逐个跑 shadow 路径，`_record_shadow_metric` 捕获 `model_calls==0`、回复与表一致）、`test_system_event_reply_is_saved_as_draft_only_when_text`、`test_system_events_still_reach_model_when_mode_off`（v1 仍调模型，证明 v2-only）、`test_human_handoff_fixed_reply_in_v2_only`、`test_v2_phrases_only_change_version_2`（5 新短语 v1 仍 default、v2 命中）、`test_availability_prompt_exists_only_in_v2`、`test_v2_availability_message_uses_availability_prompt`。全部在上面的 21 passed 内。

## 任务 3：对拍脚本 — 完成

- `generate_shadow_reply`/`generate_shadow_reply_async`：`prompt_v2_mode() != 'shadow'` → 返回 None（日志「提示词v2开关不是shadow，跳过Shadow旁路候选」）；shadow 时走 `generate_reply(shadow=True)`＝v2 装配、不写库、不防抖。生产 `AI_REPLY_SHADOW_ENABLED` 默认开、开关 off ⇒ 旁路仍是立即 None，与今天行为相同。
- `ops/compare_reply_pipelines.py` 重写（+117/−41）：样本剔除占位符（`NON_TEXT_PLACEHOLDERS`+`[图片]`）/ 7 个系统事件 / ≤2 字 / >300 字，按 (chat, 内容) 去重；v1 实发回复＝紧随买家消息的 assistant 记录并带来源列（assistant_generated/keyword/system）；阶段用 `resolve_order_scope`+`_get_verified_order_summary`+`resolve_trade_stage` 只读求得；**as-of 回放**（`_AsOfContext` 包住 `get_conversation_context`，按 id 截掉该消息之后的记录，不让候选看到当时不存在的对话）；报告列＝买家问题｜阶段｜意图 v1→v2｜v1 实发回复（来源）｜v2 候选，尾部阶段分布 + 评审说明；`--out` 文件 0600；非 dry-run 且开关非 shadow 直接拒跑 exit 2。

```text
$ PYTHONPATH=. .venv/bin/python ops/compare_reply_pipelines.py --dry-run --limit 60      （本机库为空）
0 样本：没有可用的历史买家消息（已剔除占位符/系统事件/≤2 字）。                    EXIT=1
$ PYTHONPATH=. .venv/bin/python ops/compare_reply_pipelines.py --limit 5                  （未设 shadow）
警告：提示词 v2 开关不是 shadow，generate_shadow_reply 会直接返回 None。请以 AI_REPLY_PROMPT_V2=shadow 运行本脚本（只影响本进程）。   EXIT=2

$ PYTHONPATH=. .venv/bin/python /tmp/prompt-v2/smoke_compare.py    （合成临时库：3 个会话 2 笔订单 + 3 条应剔除消息；模型打桩）
SAMPLE_FILTER_OK ['发货了吗', '好的谢谢老板', '这个怎么兑换', '这个怎么用']
STAGE_ANNOTATE_OK ['paid_pending_ship', 'presale', 'shipped_in_use']
REFUSE_WITHOUT_SHADOW_OK
DRY_RUN_OK                              （model_calls=0）
SHADOW_REPLAY_OK model_calls=4 rows=4 stages=3 as_of=OK report_mode=0600
SMOKE_COMPARE=PASS                      （候选 prompt 以「买家刚发来的问题」开头；「发货了吗」的候选上下文不含其后的实发回复；shadow 未写库 assistant 行数不变；本进程外开关仍 off）
```

## 任务 4：全量门禁与发布（开关 off）— 完成（19:00–19:06）

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/
1401 passed, 11 warnings, 322 subtests passed in 186.87s (0:03:06)     EXIT_CODE=0   skipped=0
（基线 1380+309 → 1401+322：恰好 +21 用例 +13 subtests = tests/test_ai_prompt_v2.py；日志 /tmp/prompt-v2/task4-full-pytest.log）
$ .venv/bin/ruff check .            → All checks passed!   EXIT 0
$ git diff --check                  → EXIT 0
```

发布物（`/tmp/prompt-v2/deploy/stage.sh`）：`xianyu-ai-manager:prompt-v2-20260902-1905` = 运行镜像 `cdn-420-20260902-1538` + COPY `ai_reply_engine.py`（`5fe8d7a1…`，相对生产 22 hunk）+ `ops/compare_reply_pipelines.py`（`2e4a5d22…`，相对 HEAD=生产 10 hunk），无迁移。暂存 tgz sha `48c18199…`。

VM 构建（`remote-build.sh`，单次 SSH，日志 `/tmp/prompt-v2/deploy/remote-build.log`）：
```text
STAGING_SHA256=OK
RUNNING_IMAGE_IS_BASE=OK / RUNNING_HEALTHY=OK
1ed432972f0b28f3…  /app/ai_reply_engine.py            9e73707f395de4f1…  /app/ops/compare_reply_pipelines.py
PROD_BASE_FILES=MATCH(2/2)     prod prompt_v2_mode refs=0     prod ai_reply_prompt_v2 setting = <absent>     prod env AI_REPLY_PROMPT_V2 count=0
CANDIDATE_ID=sha256:ebbf0923f30476eb… arch=amd64
IMAGE_PY_COMPILE=OK   IMAGE_FILES=MATCH(2/2)   cand prompt_v2_mode refs=7   STAGE_PLAYBOOKS_V2 refs=2   cdn-420 ua_const_refs=2 / bounded_read_refs=2（未被覆盖）
=== 行为门禁：基底镜像 vs 候选镜像，同一夹具（临时空库、待发货订单、「发货了吗」、模型打桩）===
base : mode=<no-prompt_v2_mode(base image)> formal_calls=1 shadow=None shadow_calls=0 max_tokens=100
cand : mode=off                              formal_calls=1 shadow=None shadow_calls=0 max_tokens=100
system_prompt_bytes=559 user_prompt_bytes=312 identical_to_base=True
ZERO_CHANGE_GATE=PASS
```

VM 切换（`remote-deploy.sh`，日志 `remote-deploy.log`）：
```text
ROLLBACK_SCRIPT_PLACED=…/_rollback/prompt-v2-20260902T190500+0800/rollback-app-a-prompt-v2.sh
PRE_DEPLOY_STATE=PASS image=xianyu-ai-manager:cdn-420-20260902-1538      pre ready=ready migration=2026090101
pre24h: image_fallback=18 cdn_gate=0 ai_fail=0 ai_ok=628 traceback=0        （部署前 24h 图片链路基数）
ROLLBACK_CHECK=PASS candidate=prompt-v2-20260902-1905 previous=cdn-420-20260902-1538
APP_A_DB_BACKUP_CREATED=PASS /app/backups/pre-prompt-v2-20260902T190450.db bytes=44666880 integrity=ok
   counts={'ai_provider_profiles': 5, 'ai_reply_settings': 9, 'cookies': 9, 'orders': 4829, 'ai_conversations': 26386}   sha256 15cfcea7…
COMPOSE_UP=OK started=2026-09-02T11:04:55Z（Recreate→Healthy）
container=running/healthy image=xianyu-ai-manager:prompt-v2-20260902-1905
ready=ready migration=2026090101 (unchanged)        APP_A_DB_INTEGRITY=ok
5fe8d7a1…  /app/ai_reply_engine.py   2e4a5d22…  /app/ops/compare_reply_pipelines.py   CONTAINER_SOURCE_SHA256=MATCH(2/2)
live prompt_v2_mode refs=7   live ai_reply_prompt_v2 setting = <absent> (=> off)   live env AI_REPLY_PROMPT_V2=absent
LIVE_CODE_PROMPT_V2_MODE=off (运行容器内代码、无 env、无设置 => v1 装配、旁路候选 None)
LOG_WINDOW_TRACEBACKS=0   startup_window lines=698 error=0 heartbeat=42 image_fallback=0 cdn_gate=0
loopback ready=ready migration=2026090101     ROLLBACK_CHECK=PASS
DEPLOY_APP_A=PASS image=xianyu-ai-manager:prompt-v2-20260902-1905
```
公网：`xianyu.cxywjx.top` / `xianyu-cloud.cxywjx.top` 均 `ready=ready migration=2026090101`。

部署后 5 分钟只读观察（`remote-observe.log`）：running/healthy、重启 0、CPU 0.19%、MEM 168MiB；自启动 4165 行 Traceback=0、CRITICAL=0、ERROR=8（全部是 19:05:25 启动瞬间两个账号「无法获取有效token」首轮 1/5 重试，随后 8 个账号各 25 次心跳、WebSocket 收包正常，已自愈，与本次改动无关）；ai_ok=12 ai_fail=0、image_fallback=0、cdn_gate=0；`提示词v2开关不是shadow` 7 次（= 每条买家消息旁路 wrapper 立即返回 None，等价于此前「订单感知路径已转正，跳过Shadow旁路候选」）；DB integrity ok、`ai_reply_prompt_v2` 仍 absent。

回滚：VM `_rollback/prompt-v2-20260902T190500+0800/rollback-app-a-prompt-v2.sh --execute`（回 cdn-420-20260902-1538，无迁移）；本地 `outputs/prompt-v2-20260902T190500+0800/rollback/production-rollback.sh`。

## 任务 5：生产对拍 — 完成（19:07，容器内 `AI_REPLY_PROMPT_V2=shadow`，env 只影响该进程）

```text
service env AI_REPLY_PROMPT_V2 count=0 | service setting ai_reply_prompt_v2 = <absent>        （对拍前）
$ docker exec -w /app -e AI_REPLY_PROMPT_V2=shadow app-a-cloud-app-a-1 python3 ops/compare_reply_pipelines.py --limit 60 --out /tmp/reply_compare.md
报告已写入 /tmp/reply_compare.md（60 组）        elapsed_s=53
stderr lines=774 model_api_calls=58 ai_ok=54 ai_fail=0 shadow_skip=0 traceback=0 error=0
service setting ai_reply_prompt_v2 = <absent>（对拍后，服务开关仍 off）   container=running/healthy image=prompt-v2-20260902-1905
REMOTE_REPORT_REMOVED=1（容器内副本已删）
```
拉回本机 `/tmp/prompt-replay/reply_compare.md`（0600，12,545 B，sha `08eb0b32…`；内容含真实买家消息，不进仓库/聊天）。本机只读统计：
```text
rows=60 candidate_failed=0                                   （验收：≥40 组 ✅、v2 生成失败 0 ✅）
阶段分布：已发货/使用中 33 · 交易完成 12 · 售前咨询 8 · 存在多笔订单待确认 6 · 已付款待发货 1   （5 个阶段 ≥3 ✅）
v1 实发来源：assistant_generated 54 / keyword 6；intent v1→v2 变化 1 行；空候选 0
v2 候选长度 n=60 min=9 中位 14 max=28（>60 字 0）；v1 实发 min=9 中位 12 max=47
「存在多笔订单待确认」6 行中 5 行候选=固定追问订单号句（既有 escalate 行为）
样本质检：占位符/系统事件行 0、<3 字行 0（剔除规则生效）
```
说明：`ai_conversations` 在对拍期间 26390→26395 为线上真实买家消息流入（服务在跑），shadow 路径本身不写库（本机冒烟已证 assistant 行数不变）。

## 任务书 5 完成条件核对
1. 守约束：发布后生产开关仍 off（设置 absent、env absent、容器内代码实测 `prompt_v2_mode()=off`）✅；ready 迁移号 2026090101 不变 ✅；图片链路 warning：部署后窗口 `入站图片处理失败`=0、`入站图片响应未通过门禁`=0（部署前 24h 基数 18/0，均为「没配视觉模型」账号的既有降级）✅。
2. 结果指标：对拍报告 60 组 ≥40、5 阶段、失败 0 ✅；`tests/` 1401 passed（≥1380+21）、322 subtests、skipped 0 ✅。
3. 界限自查：`git diff --stat` 相对任务 0 只多 `ai_reply_engine.py`、`ops/compare_reply_pipelines.py`、新文件 `tests/test_ai_prompt_v2.py` 与 PROGRESS/BLOCKED 追加；`tests/` 现有文件零改动；`_prepare_image_parts`/`generate_rule_checked_reply`/`STAGE_STATUS_MAP`/`resolve_order_scope` 行区未触及（diff 22 hunk 均在开关/剧本/装配/意图/shadow 段）✅。
4. 转正动作（领导的活）：看完 `/tmp/prompt-replay/reply_compare.md` 后，后台系统设置 `ai_reply_prompt_v2=on`（或容器 env `AI_REPLY_PROMPT_V2=on`）即生效、无需重启；回退改回 off。

# FAQ 候选挖掘（任务书 6 · faq-mining）· 2026-09-02

## 任务 0：基线核对（19:2x）

```text
$ curl -sI --max-time 10 https://hf-mirror.com/BAAI/bge-small-zh-v1.5/resolve/main/config.json | head -1
HTTP/2 307                                                          （期望 307/200 ✅）

$ git status --short --branch
## fix/session-refresh-misjudge-and-proxy-coverage
 M BLOCKED.md / M PROGRESS.md / …（68 行：视觉线+cdn-420+prompt-v2+登录线在制品；?? .cursor/ 等）

容器内只读（sqlite mode=ro，remote-faq-task0.sh，不打印内容）：
seller_human_total = 2887   seller_human_30d = 2887          （期望 ≥2,671 ✅；比任务书定稿时多 216 条，人工回复仍在增长）
conv_30d_total     = 26335
role x source (30d): user/legacy 6093 · assistant/assistant_generated 5857 · assistant/legacy 5463 · user/buyer 4461 · seller_human/seller_human 2887 · buyer/buyer 1532 · assistant/keyword 42
orders_total       = 4839 (shipped 2217 / completed 2002 / cancelled 450 / pending_ship 61 / refunded 54 / processing 38 / unknown 17)
item_info_total    = 184 ；标题列 item_title ；created_at 为 19 位文本 'YYYY-MM-DD HH:MM:SS'
30d 带 order_id 的买家消息 = 2811
```
三条全部与任务书一致，无差异需进 BLOCKED.md。

## 任务 0：理解确认

1. 目标：把近 30 天「买家问法 × 订单阶段 → 人工标准答案」离线挖成候选清单（固定结构 JSON + report.md），交任务书 7/8 导入为 draft 由领导审核；措辞是「选」人工原话不是「写」。
2. 顺序：任务 1 容器只读导出 JSONL → 任务 2 配对/清洗/阶段标注（pairs.jsonl + 反向验证脱敏检查）→ 任务 3 bge-small-zh 向量化 + Agglomerative 聚类 → faq_candidates.json + report.md + 合成样本 pytest。
3. 最大风险：私有数据外泄——对策：导出经 SSH 直接重定向到本机 `/tmp/faq-mining/`（0600），不经聊天；JSON/报告/PROGRESS 里 6 位以上数字一律 `<num>`；测试只用合成数据；仓库只新增 `tools/faq_mining/`。
4. 第二风险：模型下载——`HF_ENDPOINT=https://hf-mirror.com`（307 已核）；依赖只装进独立 venv `/tmp/faq-mining/.venv`，不碰项目 `.venv`/requirements。
5. 买家消息 = role∈{user,buyer}（source legacy/buyer）；人工答案 = source='seller_human'；阶段 = 买家消息 order_id → orders.order_status → 本地复刻 `STAGE_STATUS_MAP`，无 order_id 记 presale。
6. 界限自查：只新建 `tools/faq_mining/{README.md,requirements.txt,export_conversations.py,mine_faq.py,tests/test_mine_faq.py}`；不写库、不拷整库；不碰 keywords 表/知识档案；不 commit。

## 任务 1：只读导出 — 完成（19:19–19:22）

`tools/faq_mining/export_conversations.py`（仅标准库；`sqlite3 file:…?mode=ro` + `PRAGMA query_only`；每张表短连接一次 `fetchall`，`database is locked` 退避重试）。
- 第一次直出 stdout：26,340 行后遇 `sqlite3.OperationalError: database is locked`（线上服务在写库，长读事务撞 BUSY）→ 改成短连接一次读完再输出。
- 第二次：三表 26,343 + 4,841 + 184 = 31,368 行，本机只收到 31,272 行——`docker exec` 直出 stdout 在进程退出时**尾部截断**（少 96 行 item_info）→ 改为容器内写临时文件 → `docker cp` 到 VM /tmp → `cat` 回本机 → 远端两份副本即删（`run-export.sh`，单次 SSH，stdout 直落本机文件不经聊天）。

```text
export done: {'ai_conversations': 26343, 'orders': 4843, 'item_info': 184} total_lines=31370
31370 /tmp/faq-export.jsonl      sha256 c296897158242d1c…（容器内）
REMOTE_COPIES_REMOVED=1
-rw-------  mac  8446308  /tmp/faq-mining/export.jsonl        local lines=31370  sha256=c296897158242d1c…（与容器内一致）
grep -c seller_human = 2891                                     （验收：行数 ≥14,000 ✅；seller_human ≥2,671 ✅）
tables = {'ai_conversations': 26343, 'orders': 4843, 'item_info': 184} bad_json = 0
```

## 任务 2：配对、清洗、阶段标注 — 完成（19:25–19:29）

`mine_faq.py pair`：问句 = role∈{user,buyer}，剔除占位符/方括号系统事件/归一化后 ≤2 字；答案 = 30 分钟内第一条 `seller_human`，<6 字或应答词不算（应答词不清空待答问题）；阶段 = order_id→orders.order_status→本地复刻 `STAGE_STATUS_MAP`，无 order_id=presale；6 位以上数字→`<num>`；pairs.jsonl 里账号/商品/会话一律掩码（sha256 前 10 位、数字位映射成字母，避免掩码本身触发数字检查）。

```text
$ /tmp/faq-mining/.venv/bin/python tools/faq_mining/mine_faq.py pair --export /tmp/faq-mining/export.jsonl --out /tmp/faq-mining/pairs.jsonl
buyer_messages=12088  excluded_placeholder_or_event=2700  excluded_too_short=1759  questions_kept=7629
human_replies=2891  human_replies_valid=1047 (rejected <6字/应答词 1844)  human_replies_unpaired=755
pairs=292   stage_distribution={shipped_in_use:125, presale:74, completed:72, aftersale:17, closed:4}   digits6plus_lines=0   PAIR_EXIT=0
$ grep -cE '[0-9]{6,}' /tmp/faq-mining/pairs.jsonl = 0   DIGIT_CHECK=PASS                                  （验收 ✅）
```
**「建议」偏离记录**：任务书字面规则「买家消息之后 30 分钟内第一条 seller_human 为答案」会把窗口内所有待答问句都配给同一条答案（`--pairing all` 实测 1,229 对），「你好在吗老板」类开场白会抢走实质问题的答案、拉低簇内答案一致性；默认改为 `--pairing nearest`（一条答案只配它之前最近的一条问句）→ 292 对。让步顺序「每条候选有真实证据 > 覆盖面」，取精度。**292 < 任务书猜的 ≥300**（差 8），按规矩不为凑数放宽窗口/字数门槛，如实记录；`all` 模式保留为参数供领导选择。

反向验证 RED→GREEN（`task2-reverse.log`；导出副本塞入 1 条含 11 位假手机号的合成买家问句 + 5 分钟后的人工答案）：
```text
INJECTED: 1 fake buyer question with 11-digit number + 1 human answer (synthetic account/chat)
=== RED：脱敏函数被替换成原样返回的脚本副本 ===
pairs=293 digits6plus_lines=9   ERROR: pairs.jsonl 含 6 位以上连续数字，脱敏失败   PAIR_EXIT(nomask)=3
grep -cE '[0-9]{6,}' pairs-red.jsonl = 9   DIGIT_CHECK=FAIL
=== GREEN：正式脚本 + 同一份注入导出 ===
pairs=293 digits6plus_lines=0   PAIR_EXIT(real)=0   grep -cE '[0-9]{6,}' pairs-green.jsonl = 0   DIGIT_CHECK=PASS   lines_with_<num>=9
cleanup done; repo file untouched: dd50a8f7acb14670
```

## 任务 3：聚类与候选 — 完成（19:30–19:39）

- **模型下载偏离**：`HF_ENDPOINT=https://hf-mirror.com` 能拿 config/tokenizer，但权重 `model.safetensors` 被 302 到 `us.aws.cdn.hf.co`——本机直连超时、经系统代理 503（`httpx.ProxyError: 503`）。改从 ModelScope 同名仓库 `modelscope.cn/models/BAAI/bge-small-zh-v1.5/resolve/master/*` 拉到 `/tmp/faq-mining/model/`（0700），并用 hf-mirror 的 LFS 指针核对：`raw/main/model.safetensors` → `oid sha256:354763b9b1357bc9…  size 95827648`，本地 `shasum -a 256` = `354763b9b1357bc9…` size 95827648 → **与 HF 原件逐字节一致**。仍是同一模型、全程本机推理、不调在线模型。
- `mine_faq.py cluster`：按账号聚类全部去重问句（含未配对）；`AgglomerativeClustering(distance_threshold=0.35, metric='cosine', linkage='average')`；簇内出现次数 ≥3 才出候选；规范问句=离簇心最近、phrasings=最常见 ≤8、`answers[阶段]`=该阶段最常见人工答案 + `"*"`；无答案→`answers={}`（报告标 needs_answer）；`intent`=本地复刻 `detect_intent(version=2)` 词表。

```text
$ HF_HUB_OFFLINE=1 …/python tools/faq_mining/mine_faq.py cluster --export … --model /tmp/faq-mining/model/bge-small-zh-v1.5 --out /tmp/faq-mining/faq_candidates.json --report /tmp/faq-mining/report.md
real 0m25.98s   CLUSTER_EXIT=0
entries=550 (>=30 ✅)  with_answers=172 (>=15 ✅)  needs_answer=378  min_question_count=3 (每条 ≥3 ✅)  entries_qc_lt3=0
coverage: 6557/7629 合格买家问句出现次数 = 85.9%
digits6plus outside cookie_id = 0 ; in report.md = 0 ✅     cookie_id 值只出现在 cookie_id 字段 ✅（暗卷口径）
phrasings ≤8 ✅  status=draft/source=mined/item_id='' ✅   顶层键 {generated_at, source_window_days, entries}；entry 键集合与任务书接缝逐字一致 ✅
按账号（掩码）：3e39b6a9a5 265 · 40b5f19b5d 123 · 1e8a3c3f27 104 · 9f4fa696b0 34 · 05dfa88831 22 · 3635cafda4 2
question_count 中位 5、≥10 的 150 条；intent：default 469 / tech 24 / price 16 / shipping 13 / payment 12 / availability 11 / aftersale 5
answers 阶段键使用：* 172 · shipped_in_use 81 · completed 58 · presale 53 · aftersale 14 · closed 3

$ /tmp/faq-mining/.venv/bin/pytest -q tools/faq_mining/tests
11 passed in 0.93s          （合成样本；覆盖配对窗口 ×3、应答词过滤、占位/事件/短句剔除、数字脱敏、阶段映射、簇门槛+needs_answer、阈值极限、输出键集合、意图词表复刻）
$ .venv/bin/ruff check tools/faq_mining → All checks passed!
```
**脱敏口径说明**：任务书写「JSON 中 `[0-9]{6,}` 为 0」，但接缝结构要求 `cookie_id`（数字账号 id）原值以便任务书 7 按账号导入，二者冲突；按暗卷「cookie_id 只出现在 cookie_id 字段」执行：JSON 中除 `cookie_id` 字段值外 6 位以上数字为 0，且 cookie_id 值未在其它任何位置出现（脚本自检 `digits_outside_cookie_id`，非 0 即退出码 3）。pairs.jsonl / report.md 则严格为 0。

## 任务书 6 完成条件核对
1. 结果指标：`faq_candidates.json` 550 条候选 ≥30 ✅、172 条带人工答案 ≥15 ✅、每条 question_count ≥3 ✅；`report.md` 给出覆盖比例 85.9%（6557/7629，按非占位买家问句出现次数）✅。
2. 守约束：仓库只新增 `tools/faq_mining/`（`git status --short -- tools/` = `?? tools/faq_mining/`；总 69 行 = 任务 0 的 68 行 + 这一项）✅；`/tmp/faq-mining/{export.jsonl,pairs.jsonl,faq_candidates.json,report.md}` 全 0600、目录 0700 ✅；JSON（cookie_id 字段外）/报告/PROGRESS 中 6 位以上数字为 0 ✅；不调在线模型 ✅；不写库、不拷整库 ✅；未碰 keywords 表/知识档案 ✅；未 commit ✅。
3. 交付物：`/tmp/faq-mining/faq_candidates.json`（316,480 B）供任务书 8 任务 3 导入；`/tmp/faq-mining/report.md`（94 KB，含 550 行候选表 + 378 条「高频无答案」清单）供领导审阅——两者含真实买家问法，不进聊天。

# FAQ 直答后端（任务书 7 · faq-kb）· 2026-09-02

## 任务 0：基线核对（19:41–19:45，改动前）

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/
1401 passed, 11 warnings, 322 subtests passed in 177.87s (0:02:57)     EXIT_CODE=0   skipped=0
（任务书定稿时基线 1380+309；任务书 5 已交付 +21/+13 → 当前基线 1401+322，一致）
$ .venv/bin/ruff check .        → All checks passed!（任务书 6 收尾时实跑）
$ git status --short --branch   → ## fix/session-refresh-misjudge-and-proxy-coverage ；69 行（含 ?? tools/faq_mining/）
$ rg -n "2026090101" schema_migrations.py tests/ → 迁移尾条 2026090101 ai_provider_vision_model_v1；tests/test_client_browser_login.py:174、tests/test_delivery_center_backend.py:131 两处硬断言（任务书允许同步）
$ rg -n faq_hint ai_reply_engine.py → 有结果（任务书 5 已落地）⇒ 任务 4 hint 透传可做
```

## 任务 0：理解确认

1. 目标：后端加「问法 × 订单阶段 → 答案」表 `ai_faq_entries`、导入/审核接口、运行时匹配：买家消息先匹配**已发布**条目直答，匹配不到再走 AI；无已发布条目时分发段行为与今天完全相同（零变化底线）。不部署、不做前端（任务书 8）。
2. 顺序：任务 1 迁移 `2026090201 ai_faq_entries_v1` + db_manager 建表/CRUD（+ 两处迁移号断言同步）→ 任务 2 `/ai-faq/...` 五个接口 → 任务 3 `faq_matcher.py` 纯函数 + `XianyuAutoAsync.get_faq_reply` 接入分发段 → 任务 4 `get_ai_reply(faq_hint=…)` 透传（仅 0.5–0.75）。
3. 最大风险：误答——对策：只匹配 published；≥0.75 才直答、0.5–0.75 只给 hint；≤2 字只许精确匹配；该阶段与 `*` 都没答案就不直答；全部由 `tests/test_faq_matcher.py` 边界用例钉死。
4. 第二风险：分发段零变化——`get_faq_reply` 在没有 published 条目时直接返回 None，且带图消息跳过 FAQ；用测试证明「无发布条目 → get_ai_reply 照常被调、faq_hint 不传」。
5. 界限自查：只改 `schema_migrations.py`（追加）、`db_manager.py`（建表 + 新函数，不改既有函数）、`reply_server.py`（ai_router 新增 `/ai-faq/...`）、`XianyuAutoAsync.py`（分发段、来源映射、新增 `get_faq_reply`、`get_ai_reply` 增参）；新建 `faq_matcher.py`、`tests/test_faq_matcher.py`、`tests/test_faq_entries_api.py`；不碰 `keywords` 表与 `get_keyword_reply`；不 commit、不部署。

## 任务 1：表与迁移 — 完成（19:47–19:55）

- `schema_migrations.py`：新增常量 `AI_FAQ_ENTRIES_TABLE_SQL` / `AI_FAQ_ENTRIES_INDEX_SQL`（表定义与任务书逐字段一致：`UNIQUE(cookie_id, item_id, question)`、`status CHECK IN ('draft','published','rejected') DEFAULT 'draft'`、索引 `(cookie_id, status)`）+ 迁移函数 `_ai_faq_entries_v1`（照 `_ai_provider_vision_model_v1` 写法）+ 账本尾条 `Migration("2026090201", "ai_faq_entries_v1", …)`。
- `db_manager.py`：`init_db` 建表（照 `ai_training_rules` 写法，DDL 与迁移共用同一常量）；新函数 `list_ai_faq_entries` / `get_published_ai_faq_entries` / `import_ai_faq_entries`（只导 cookie_id 匹配、全部 draft、`INSERT OR IGNORE` 幂等，返回 imported/skipped/invalid/other_account）/ `update_ai_faq_entry` / `set_ai_faq_entry_status`（publish 要求 answers 非空否则 `ValueError`）/ `increment_ai_faq_hit`；既有函数零改动。
- `tests/test_client_browser_login.py:174`、`tests/test_delivery_center_backend.py:131`：`2026090101`→`2026090201`（任务书授权的两处字面）。

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_faq_matcher.py tests/test_faq_entries_api.py tests/test_client_browser_login.py tests/test_delivery_center_backend.py
55 passed, 1 warning, 16 subtests passed in 11.40s
```
旧库升级用例 `MigrationUpgradeTests::test_old_database_auto_upgrades_to_2026090201_and_keeps_existing_tables`：把库退回 2026090101 时代（DROP ai_faq_entries + 删账本尾行）→ 新代码重开 → `schema_version=2026090201`、表与索引在位、DDL 含 UNIQUE/CHECK、`ai_training_rules` 原数据无损、integrity ok。

反向验证 A（`/tmp/faq-kb/reverse-verify.log`）：
```text
=== A) RED：去掉 UNIQUE ===
REMOVED UNIQUE(cookie_id, item_id, question)
FAILED tests/test_faq_entries_api.py::MigrationUpgradeTests::test_old_database_auto_upgrades_to_2026090201_and_keeps_existing_tables
FAILED tests/test_faq_entries_api.py::FaqEntriesApiTests::test_import_is_idempotent_only_own_account_and_always_draft
FAILED tests/test_faq_entries_api.py::FaqUniqueConstraintTests::test_unique_index_is_what_makes_import_idempotent
3 failed, 12 passed, 1 warning, 5 subtests passed in 4.41s
=== A) 还原 → GREEN ===
15 passed, 1 warning, 5 subtests passed in 3.99s          （schema_migrations.py sha 0fe84a60… 还原一致）
```

## 任务 2：导入与审核接口 — 完成

`reply_server.py` `ai_router`（与 `/ai-training-rules` 同级、鉴权 `_ensure_ai_cookie_access`）：`GET /ai-faq/{cookie_id}?status=`、`POST /ai-faq/{cookie_id}/import`（接受任务书 6 的整包 JSON 或 `{entries:[…]}`，只导 cookie_id 匹配、全部 draft）、`PUT /ai-faq/{cookie_id}/{entry_id}`（question/phrasings/answers/intent，空 question 400）、`POST …/{entry_id}/publish`（answers 为空 400）、`POST …/{entry_id}/reject`。请求模型 `AIFaqImportRequest` / `AIFaqEntryUpdateRequest`。
`tests/test_faq_entries_api.py` 15 用例（≥6）：五条路由跨租户 403 + 无令牌 401；幂等导入（第一次 imported=2 other_account=1，第二次 imported=0 skipped=2，库里恰 2 行、全 draft）；空答案不许发布（400）→ 补答案后可发布；编辑字段/空 question 400/无字段 400/不存在 404；reject 后不在 get_published、按 status 过滤、非法 status 400；命中计数；UNIQUE 是幂等的来源；分发接入 6 例（见任务 3）；分发段源码顺序契约。

## 任务 3：运行时匹配与分发接入 — 完成

- `faq_matcher.py`（纯函数无 DB）：`normalize_text`（去空白/标点、小写）→ 先精确匹配 question/phrasings（score 1.0）→ 再对每条 phrasing 算字符二元组 Dice；`DIRECT_THRESHOLD=0.75` 直答、`HINT_THRESHOLD=0.5` 只作 hint、归一化后 ≤2 字只许精确；`select_answer`：`answers[阶段]`→`answers["*"]`→无则不直答也不给 hint（其它阶段的答案不拿来暗示模型）；`decide` 返回 `FaqDecision(reply, hint, match, stage, reason)`。
- `XianyuAutoAsync.py`：新增 `get_faq_reply`（读已发布条目→匹配→按阶段选答→`increment_ai_faq_hit`；无已发布条目直接返回 None）、`_get_published_faq_entries`（每账号内存缓存 60 秒）、`_resolve_faq_trade_stage`（只读 `resolve_order_scope`+`_get_verified_order_summary`+`resolve_trade_stage`，失败按无阶段处理）；分发段顺序 关键词 → FAQ 直答 → AI → 默认，带图消息跳过 FAQ，`reply_source='FAQ'`；来源映射加 `'FAQ': 'keyword'`。
- `tests/test_faq_matcher.py` 12 用例（≥8）：归一化、精确忽略标点、Dice 基础、相似问法命中、不相似不命中、阈值边界（0.889/0.778 直答、0.667 只 hint、0.444 无）、「不相似不得直答」钉子、短消息只许精确、阶段选答与 `*` 回退、按阶段挑答案版本、该阶段与 `*` 都无答案不直答不 hint、空输入。分发 6 例：无已发布条目 → None 且不进匹配器；有已发布条目 → 直答 + 命中计数；0.5–0.75 → 只 hint；60 秒缓存；阶段判定失败回退 `*`；源码顺序契约（关键词<FAQ<AI<默认、`'FAQ': 'keyword'`、带图跳过）。

反向验证 B：
```text
=== B) RED：阈值临时改 0.1 ===
THRESHOLDS -> 0.1 / 0.1
FAILED tests/test_faq_matcher.py::SimilarityTests::test_lowering_threshold_is_the_only_way_to_answer_dissimilar_text
FAILED tests/test_faq_matcher.py::SimilarityTests::test_threshold_boundaries_direct_hint_none
FAILED tests/test_faq_entries_api.py::FaqDispatchTests::test_similar_but_not_close_enough_gives_hint_not_reply
3 failed, 24 passed, 1 warning, 5 subtests passed in 4.02s
=== B) 还原 → GREEN ===
27 passed, 1 warning, 5 subtests passed in 4.01s          （faq_matcher.py sha f0e01a3c… 还原一致）
```

## 任务 4：hint 透传 — 完成

`rg -n faq_hint ai_reply_engine.py` 有结果（任务书 5 已落地）→ `get_ai_reply(..., faq_hint=None)`，仅当分发段拿到 0.5–0.75 区间的 hint 时传 `generate_reply_async(faq_hint=…)`；未命中时请求形状与今天完全相同（`test_get_ai_reply_passes_faq_hint_only_when_given` 断言 kwargs 里没有 `faq_hint`）。

## 全量门禁（20:0x）

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/
2 failed, 1426 passed, 11 warnings, 327 subtests passed in 177.56s     skipped=0
FAILED tests/test_application_architecture.py::ApplicationFactoryTests::test_all_legacy_routes_are_registered_through_domain_routers
       → AssertionError: 256 != 251        （tests/test_application_architecture.py:22 把 OpenAPI 路由数写死为 251；本书新增 5 条 /ai-faq 路由）
FAILED tests/test_openapi_contract.py::OpenAPIContractTests::test_path_and_method_contract_matches_snapshot
       → tests/snapshots/openapi_methods.json 路由快照缺 5 条 /ai-faq 路径
$ .venv/bin/ruff check . → All checks passed!     $ git diff --check → 绿
```
1426 = 1401 + 27 条新增（test_faq_matcher 12 + test_faq_entries_api 15）− 2 条上述失败；**两条失败都是「新增路由必须同步的路由登记常量」**（与任务书 1 的迁移号硬断言同类：每次加路由都要改 `test_application_architecture.py` 的 251 与 `openapi_methods.json` 快照，08-30 item-ui-transfer 发布时也这样同步过 250→251），但这两个文件不在任务书 7 §界限 的 `tests/` 白名单（白名单只有两处迁移号字面）→ 未动，记 BLOCKED.md 待领导裁决。

界限自查（`/tmp/faq-kb/task7-hunks.log`；任务 7 专属补丁 `/tmp/faq-kb/patches/*.task7.patch` 供任务书 8 合成干净文件）：
```text
XianyuAutoAsync.py     hunks_vs_HEAD=15 task7_hunks=5 (+97/-4)  other_hunks=10 faq_in_other_hunks=0
   @@ 5069 来源映射 'FAQ': 'keyword' │ @@ 5149 新增 _get_published_faq_entries/_resolve_faq_trade_stage/get_faq_reply + get_ai_reply 签名 │ @@ 5257 ai_kwargs faq_hint │ @@ 9175/9190 分发段
db_manager.py          hunks_vs_HEAD=31 task7_hunks=3 (+217/-1)  other_hunks=28 faq_in_other_hunks=0     （import 常量 / init_db 建表 / 新函数块）
reply_server.py        hunks_vs_HEAD=16 task7_hunks=2 (+80/-0)   other_hunks=14 faq_in_other_hunks=0     （请求模型 / 5 条路由）
schema_migrations.py   vs 生产版(df0dfac2…) hunks=2 (+35/-0)，无 vision 行改动                           （常量+迁移函数 / 账本尾条）
```
`XianyuAutoAsync.py` 新增 diff 只落在分发段、来源映射、新增函数与 `get_ai_reply` 签名 ✅；`keywords` 表与 `get_keyword_reply` 未动 ✅；未 commit、未部署 ✅。

## 任务书 7 完成条件核对
1. 结果指标：`tests/test_faq_matcher.py` 12 ≥8 ✅、`tests/test_faq_entries_api.py` 15 ≥6 ✅ 全绿；「有已发布条目→直答、无→行为不变」由 `FaqDispatchTests` 两例证明 ✅。
2. 守约束：`pytest -q tests/` 1426 passed（≥1401+新增 27 = 1428 差 2）、skipped 0；**2 条红为路由登记常量待授权同步**（BLOCKED.md）；ruff 绿 ✅；`git status` 相比任务 0 只多 `faq_matcher.py`、`tests/test_faq_matcher.py`、`tests/test_faq_entries_api.py` 三个新文件（其余四文件为既有 M）✅。

## 任务书 7 收尾：路由登记常量同步（领导 20:11 决策卡授权 q1a）

`tests/test_application_architecture.py:22` 251→256；`tests/snapshots/openapi_methods.json` 按字典序补 5 条 `/ai-faq` 路径（快照原本即有序，补后仍有序，218 条路径）。断言形式不变（精确相等）。
```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_application_architecture.py tests/test_openapi_contract.py → 8 passed
$ PYTHONPATH=. .venv/bin/pytest -q tests/
1428 passed, 11 warnings, 327 subtests passed in 180.81s (0:03:00)     EXIT_CODE=0   skipped=0
（= 1401 基线 + 27 新增；全绿）
$ .venv/bin/ruff check . → All checks passed!   $ git diff --check → 绿
```
任务书 7 完成条件 2 现已全部满足：`pytest -q tests/` 1428 ≥ 1401+27、skipped 0、ruff 绿；tests/ 现有文件改动 = 两处迁移号字面 + 领导授权的两处路由登记。提示词 v2 开关按领导 q2a 保持 off。

# FAQ 直答发布（任务书 8 · faq-release）· 2026-09-02

## 任务 0：基线核对（20:16）

```text
前置：任务书 7 已交付，pytest -q tests/ 1428 passed / 327 subtests / skipped 0；rg -n ai_faq_entries db_manager.py 有结果 ✅
$ cd frontend && npx tsc --noEmit         → TSC_EXIT=0（0 错）
$ cd frontend && npx vitest run           → Test Files 35 passed (35) / Tests 261 passed (261)  Duration 23.17s   （与任务书基线 35/261 一致）
$ git status --short --branch             → ## fix/session-refresh-misjudge-and-proxy-coverage ；74 行（含任务书 5/6/7 在制品）
$ rg -n "2026090201" schema_migrations.py → 2222:        "2026090201",   ✅
运行镜像（任务书 5 发布后）：xianyu-ai-manager:prompt-v2-20260902-1905（任务书定稿时写的 cdn-420-1538 已被叠加；按「以当时运行镜像为基底」取 prompt-v2-1905）；ready 迁移号 2026090101 → 本次将升到 2026090201。
```

## 任务 0：理解确认

1. 目标：后台「关键词管理」页加第二个标签「AI 问答直答」审核页（列表/编辑/发布/拒绝）；生产跑上任务书 7 的后端 + 迁移 2026090201；任务书 6 的 550 条候选按账号导入为 draft，**生产一条不发布**（发布是领导的活）。
2. 顺序：任务 1 FaqReview.tsx + ai.ts 5 个调用 + ≥5 用例（含反向验证）→ 任务 2 三文件「生产版 + 仅任务 7 diff」干净版 → static 全量重建 → 派生镜像（基底 prompt-v2-1905）→ 迁移演练 → 回滚安全实证 → DB 备份 → manifest CAS → compose 重建 → 核验 ready 2026090201 → 任务 3 导入候选 + 只读核对只有 draft + 观察 10 分钟。
3. 最大风险：带迁移的发布——对策：先在生产库在线快照副本上用候选镜像演练迁移（integrity ok、ai_faq_entries 存在、账本尾 2026090201），再用旧镜像打开已升级库证明回滚安全（多一张表 + 账本多一行，旧 MigrationRunner 忽略未知版本）。
4. 第二风险：三个后端文件工作区混有登录线未提交改动——只能用「容器内生产版 + 任务 7 专属 hunk」合成（补丁已在 outputs/faq-kb-backend-20260902T194100+0800/patch/），py_compile 过、改动行 ⊆ 任务 7 diff。
5. 界限自查：只改 frontend/services/api/ai.ts（追加）、frontend/components/Keywords.tsx（挂标签）；新建 FaqReview.tsx / FaqReview.test.tsx / outputs/faq-kb-<时间戳>/；后端只读；tests/ 与既有 .test.tsx 一行不改；生产只按任务 2 流程发布、库只许迁移与 import 写入；不 commit。

## 任务 1：审核页 — 完成（20:18–20:23）

- `frontend/services/api/ai.ts`（追加）：类型 `AIFaqEntry` / `AIFaqEntriesResponse` / `AIFaqImportResult` + 5 个调用 `getAIFaqEntries(cookieId, status)`、`importAIFaqEntries`、`updateAIFaqEntry`、`publishAIFaqEntry`、`rejectAIFaqEntry`（路径 `/ai-faq/...`，与 `/ai-training-rules` 同级、无 `/api/ai` 前缀）。
- 新建 `frontend/components/FaqReview.tsx`：按账号 + 状态（待审核/已发布/已拒绝）列表；每条显示 intent、证据（N 问/N 答/N 会话）、命中数、各阶段答案（阶段名用 `TRADE_STAGE_LABELS` 中文，`*`=通用）、其它问法；内联编辑问法/其它问法（每行一条）/意图/各阶段答案 → `updateAIFaqEntry`；发布/拒绝按钮；**空答案时发布按钮 disabled 且 title「答案为空，不能发布」**；加载失败显示错误与重试；`onCountChange` 回传条数给父标签。
- `frontend/components/Keywords.tsx`（只挂标签）：`TabType` 加 `'faq'`、tabs 加「AI 问答直答」（Sparkles 图标、count=faqCount）、刷新按钮对 faq 触发 `faqRefreshToken`、faq 标签隐藏「添加」按钮、内容区渲染 `<FaqReview cookieId refreshToken onCountChange />`。其余标签逻辑零改动（既有 `Keywords.test.tsx` 6 例仍绿）。
- `frontend/components/FaqReview.test.tsx` 7 用例（≥5）：列表渲染（阶段中文、证据/命中、待补答案角标、汇总）、切状态标签重拉、编辑保存调用（question/phrasings 去空行/answers 去空/intent）、空答案禁用发布（disabled + title + 点击不调接口 + `hasNonEmptyAnswer` 边界）、发布调用+重拉、拒绝调用+重拉、加载失败重试。

```text
$ npx tsc --noEmit → TSC_EXIT=0
$ npx vitest run components/FaqReview.test.tsx components/Keywords.test.tsx → Tests 13 passed (13)
反向验证（/tmp/faq-kb/fe-reverse.log）：
=== RED：disabled={!publishable || busy} → disabled={busy} ===
 ❯ components/FaqReview.test.tsx (7 tests | 1 failed)
     × disables publishing when every answer is empty
      Tests  1 failed | 6 passed (7)
=== 还原 → GREEN ===   sha e273a31f72a8bc0f 一致
      Tests  7 passed (7)
=== 全量 vitest + tsc ===
TSC_EXIT=0
 Test Files  36 passed (36)      Tests  268 passed (268)      Duration 23.33s        （基线 35/261 → 36/268 = +1 文件 +7 用例 ✅）
```

## 任务 2：发布（带迁移）— 进行中（20:24 static 重建；20:25 取回生产版；21:00 接力续做 ①）

### ② static 全量重建（20:24，`/tmp/faq-kb/fe-build.sh`，工作区 frontend 复制到隔离目录、种子 static=生产代 `index-BvPmkNia.js`）
```text
  OK components/FaqReview.tsx == 工作区 / FaqReview.test.tsx / Keywords.tsx / services/api/ai.ts
  seed assets: 65  entry: assets/index-BvPmkNia.js  index sha: c482798ff985493f（= 容器内 /app/static/index.html sha ✅）
  vite exit=0   entry: assets/index-DbkYENwI.js + assets/index-BE4Vvzf3.css   assets: 66   generations: [33, 33]（新代 + 保留生产代）
  index.html sha256: c05511e19cd0d06c150215d861deedb9fad8d8f4aa43902866873edd7e436d05
  FaqReview 文案落在分片: Keywords-BU4vjUzb.js   孤儿检查 present/present   sourcemaps=0
```

### ① 三文件干净版 = 容器内生产版 + 仅任务书 7 diff（21:00，`/tmp/faq-kb/make-clean.sh`）
生产版取回（20:25，运行镜像 `prompt-v2-20260902-1905`，ready 2026090101，容器内 sha 与本机取回一致）：db_manager `e65814c4…` / reply_server `f1cef0e7…` / XianyuAutoAsync `43a9b7f8…` / schema_migrations `df0dfac2…`（= 任务书 7 补丁基底）。
```text
db_manager.py        prod=e65814c4 HEAD=5d2144a8 worktree=e69130dd
reply_server.py      prod=f1cef0e7 HEAD=a0707155 worktree=7ba649f1
XianyuAutoAsync.py   prod=43a9b7f8 HEAD=0e7d9b22 worktree=4665f019
patch -p1 -F0（不允许 fuzz）：db_manager 3 hunk（offset 0/1/22）、reply_server 2 hunk（offset 35/42）、XianyuAutoAsync 5 hunk（offset 229/233）全部 succeeded、0 FAILED
schema_migrations: prod+patch == worktree ✅        PY_COMPILE=OK（5 文件）
prod->clean 改动行 vs 任务 7 diff 改动行：db_manager 218=218 ✅  reply_server 80=80 ✅  XianyuAutoAsync 101=101 ✅（逐行相等）
并行在制品标记（_mark_renewal_task_claimed / get_active_client_renewal_task）：三文件均 []（零泄漏）✅
CLEAN_FILES=PASS
676baefb…  db_manager.py   e33a7dfa…  reply_server.py   4665f019…  XianyuAutoAsync.py（== 工作区，说明工作区其余 10 hunk 早已在生产）
0fe84a60…  schema_migrations.py（工作区版）   f0e01a3c…  faq_matcher.py（工作区版）
```

### ③ 派生镜像 + 镜像内门禁（21:04–21:07，`remote-build.sh` / `remote-build2.sh`，单次 SSH、脚本落 VM /tmp 再 `sudo bash`）
暂存 `faq-kb-20260902T210000+0800.tgz` sha `34343aa2…`（73 项）；Dockerfile = `FROM xianyu-ai-manager:prompt-v2-20260902-1905` + COPY db_manager/reply_server/XianyuAutoAsync/schema_migrations/faq_matcher + static/index.html + .asset-generations.json + assets/。
```text
STAGING_SHA256=OK (73 files)   AppleDouble=0   RUNNING_IMAGE_IS_BASE=OK   RUNNING_HEALTHY=OK   BASE_ID=sha256:ebbf0923…
prod faq_matcher=absent(expected)  prod ai_faq_entries refs=0  prod entry=assets/index-BvPmkNia.js  prod ai_faq_entries table=absent | ledger_tail=2026090101  prod ready=ready migration=2026090101
CANDIDATE_ID=sha256:4ee6c91215da10b9… arch=amd64   TAG xianyu-ai-manager:faq-kb-20260902-2100
IMAGE_PY_COMPILE=OK   IMAGE_FILES=MATCH(7/7)（5 py + index.html + .asset-generations.json 与暂存 sha 一致）
static: index-BE4Vvzf3.css / index-DbkYENwI.js  assets_total=391  NEW_ENTRY_JS_PRESENT=OK NEW_ENTRY_CSS_PRESENT=OK PREV_ENTRY_RETAINED=OK(index-BvPmkNia.js)  FAQ_UI_CHUNK_PRESENT=OK FAQ_UI_PUBLISH_GUARD_TEXT=OK  appledouble_in_image_assets=0
标记: db_manager ai_faq_entries=11  reply_server /ai-faq=5  XianyuAutoAsync get_faq_reply=1 FAQ_source_map=1  schema_migrations 2026090201=1  PARALLEL_ABSENT=OK  prompt-v2 基底保留 refs=7  cdn-420 基底保留 refs=2
LATEST_MIGRATION= 2026090201 ai_faq_entries_v1
FAQ 行为门禁（候选镜像·临时空库·不联网）：schema 2026090201 + DDL 含 UNIQUE/CHECK；import #1 {imported 2, other_account 1} → #2 幂等 {skipped 2}；导入后 get_published=[] → decide=no_match（分发段保持既有行为）；空答案发布被拒「答案为空的条目不能发布」；发布 1 条后 decide('老板这个怎么用啊', shipped_in_use)=direct 0.833 → 阶段答案；不相似→no_match；命中计数 +1；reject 后 get_published=[]  → FAQ_DAL_MATCHER_GATE=PASS
路由门禁（openapi 口径，= tests/test_application_architecture.py 口径）：/ai-faq 5 路径 GET/POST/PUT/POST/POST 在位；openapi paths=218、method signatures=256（与工作区断言 256 相同 ⇒ 生产树+任务 7 与工作区路由集一致）；XianyuLive 有 get_faq_reply/_get_published_faq_entries/_resolve_faq_trade_stage、get_ai_reply 含 faq_hint → FAQ_ROUTES_AND_DISPATCH_GATE=PASS
（首跑 4b 第二段用 app.routes 数路由得 []——该口径只见 16 条顶层路由，域路由要看 app.openapi()；改口径后续跑 remote-build2，镜像 ID 未变）
```

### ④ 迁移演练（21:07，生产库在线快照副本 → 候选镜像 DBManager 启动迁移）
```text
REHEARSAL_SNAPSHOT=/app/backups/rehearsal-faq-kb-20260902T210715.db integrity=ok → docker cp 到 VM /tmp/faq-rehearsal-*（0700）→ 容器内副本即删
before: ledger_tail=2026090101  ai_faq_entries in tables: False  counts={cookies 9, orders 4910, ai_conversations 26963, ai_training_rules 12, keywords 72, item_info 184, users 5}
after : schema_version=2026090201 | ai_faq_entries present: True | indexes: [idx_ai_faq_entries_lookup, sqlite_autoindex_ai_faq_entries_1] | DDL has UNIQUE: True CHECK: True | faq rows=0
after : integrity=ok fk_violations=0 | ledger_tail=[(2026090201, ai_faq_entries_v1), (2026090101, ai_provider_vision_model_v1)] | counts unchanged: True | new tables=['ai_faq_entries']
after : get_published_ai_faq_entries(first account)=[]（空 ⇒ 运行时分发段与今天相同）
MIGRATION_REHEARSAL=PASS   （副产物：MigrationRunner 预检备份 backups/pre-schema-20260902-210717-*/ + 新建 key 文件，随演练目录一并删除）
```

### ⑤ 回滚安全实证（21:07，BASE 镜像 prompt-v2-1905 = 今天的生产代码，打开已升级到 2026090201 的同一副本）
```text
base-after-upgrade: schema_version=2026090201（旧代码忽略未知版本、不报错、不重跑）  pending=[]  integrity=ok  ai_faq_entries still present (harmless extra table)=True  read paths ok: cookies=9 orders=4910
ROLLBACK_SAFETY=PASS   REHEARSAL_DIR_REMOVED=OK   BUILD_STAGE=DONE
```

### ⑥ 发布（21:08，`remote-deploy.sh`；回滚脚本先落 `_rollback/faq-kb-20260902T210000+0800/`）
```text
ROLLBACK_SCRIPT_PLACED=…/_rollback/faq-kb-20260902T210000+0800/rollback-app-a-faq-kb.sh
PRE_DEPLOY_STATE=PASS image=xianyu-ai-manager:prompt-v2-20260902-1905    pre ready=ready migration=2026090101    pre ai_faq_entries table = absent
pre24h: ai_ok=292 ai_fail=0 keyword_reply=12 traceback=0 image_fallback=7                 （部署前 24h 基数）
ROLLBACK_CHECK=PASS candidate=faq-kb-20260902-2100 previous=prompt-v2-20260902-1905
APP_A_DB_BACKUP_CREATED=PASS /app/backups/pre-faq-kb-20260902T210821.db bytes=44666880 integrity=ok ledger_tail=2026090101
   counts={users 5, cookies 9, orders 4911, ai_conversations 26963, ai_training_rules 12, keywords 72, item_info 184}   sha256 6d103a0a…
manifest CAS → COMPOSE_UP=OK started=2026-09-02T13:08:26Z（Recreate→Healthy）
container=running/healthy image=xianyu-ai-manager:faq-kb-20260902-2100
ready=ready migration=2026090201 (2026090101 -> 2026090201)
APP_A_DB_INTEGRITY=ok fk=0 | ai_faq_entries present rows=0 | ledger_tail=[(2026090201, ai_faq_entries_v1), (2026090101, ai_provider_vision_model_v1)]
启动迁移预检备份：/app/data/backups/pre-schema-20260902-210828-168548/（xianyu_data.db 44666880 B + 3 个 key 文件，MigrationRunner 自建）
容器内 sha：676baefb… db_manager / e33a7dfa… reply_server / 4665f019… XianyuAutoAsync / 0fe84a60… schema_migrations / f0e01a3c… faq_matcher / c05511e1… static/index.html / a52b0a17… .asset-generations.json → CONTAINER_SOURCE_SHA256=MATCH(7/7)
loopback entry js http=200 sha=25ce1b93…（= 暂存）LOOPBACK_ENTRY_JS=OK   loopback index sha=c05511e1… LOOPBACK_INDEX=OK
live ai_faq_entries by status: []（部署时空表）
LOG_WINDOW_TRACEBACKS=0   startup_window lines=1093 error=0 critical=0 heartbeat=57 migration_lines=3（「数据库迁移完成: 2026090201」）
loopback ready=ready migration=2026090201   ROLLBACK_CHECK=PASS   DEPLOY_APP_A=PASS image=xianyu-ai-manager:faq-kb-20260902-2100
```
公网（本机 curl，`public-verify.log`）：`xianyu.cxywjx.top` / `xianyu-cloud.cxywjx.top` 均 `ready=ready migration=2026090201`；`/` sha `c05511e19cd0d06c…` = 本地构建；`/static/assets/index-DbkYENwI.js` http=200 sha `25ce1b931ec16900…` = 暂存。
回滚：VM `_rollback/faq-kb-20260902T210000+0800/rollback-app-a-faq-kb.sh --execute`（回 prompt-v2-1905；只切镜像不改 schema，多一张表无害，回滚后 ready 仍显示 2026090201 属预期）；本地包装 `outputs/faq-kb-20260902T210000+0800/rollback/production-rollback.sh`。

## 任务 3：导入候选 — 完成（21:11，`remote-import.sh`：JSON 经 base64 落 VM /tmp（0600）→ docker cp 进容器 → 容器内 `db_manager.import_ai_faq_entries` 按账号导入 → 两份副本即删）
```text
RUNNING_IMAGE_IS_CANDIDATE=OK RUNNING_HEALTHY=OK   /tmp/faq_candidates.json sha 36a96a4d… OK（= 本机 /tmp/faq-mining/faq_candidates.json，550 条）
before: ai_faq_entries by status = [] | cookies = 9
  account_3e39b6a9a5: candidates=265 -> imported 265 | account_40b5f19b5d: 123 -> 123 | account_1e8a3c3f27: 104 -> 104 | account_9f4fa696b0: 34 -> 34 | account_05dfa88831: 22 -> 22 | account_3635cafda4: 2 -> 2
IMPORT_TOTAL = {imported 550, skipped 0, invalid 0, other_account 0} elapsed_s=0.05      （6 个账号全部在 cookies 表，无跳过）
after : ai_faq_entries by status = [('draft', 550)]    published_any_account = 0    IMPORT_DRAFT_ONLY=PASS
IDEMPOTENT_RERUN = {imported 0, skipped 550, invalid 0, other_account 0}   after rerun = [('draft', 550)]   IMPORT_IDEMPOTENT=PASS
只读核对（独立 sqlite ro 连接）：SELECT status, COUNT(*) FROM ai_faq_entries GROUP BY 1 -> [('draft', 550)]   accounts with entries = 6 | with answers = 172 | integrity = ok
CANDIDATE_COPIES_REMOVED=OK（容器内 + VM /tmp）   post-import ready=ready migration=2026090201   IMPORT_STAGE=DONE
```
部署后 3 分钟只读观察（`remote-observe-1.log`，13:11:37Z）：running/healthy、restarts=0、CPU 0.20%、MEM 173MiB；窗口 3305 行 traceback=0 critical=0 error=0、心跳 233（8 账号各 15）、ai_ok=3 ai_fail=0、FAQ 直答/hint/错误 0（无已发布条目，符合预期）、`ai_faq_entries` 550 draft、hit_count 0、integrity ok、ready 2026090201。

导入后 10 分钟只读观察（`remote-observe-2.log`，13:21:08Z，窗口自 13:08:26Z 部署起 12m42s）：
```text
image=faq-kb-20260902-2100 status=running health=healthy restarts=0   cpu=0.18% mem=186.8MiB
window lines=12449 traceback=0 critical=0 error=0 heartbeat=867（8 账号各 53） ai_ok=3→59 ai_fail=0 keyword_reply=0 faq_reply=0 faq_hint=0 faq_error=0 image_fallback=1（既有「没配视觉模型」降级，部署前 24h 基数 7）
ai_faq_entries by status = [('draft', 550)] | hit_count sum = 0 | integrity = ok | ai_conversations 26967→27033（线上买家消息持续流入）   ready=ready migration=2026090201
VM /tmp 载荷与脚本副本已清理（VM_TMP_CLEANED）
```
收口全量复跑（21:13–21:17，工作区，任务书 8 未改后端）：`PYTHONPATH=. .venv/bin/pytest -q tests/` → **1428 passed, 11 warnings, 327 subtests passed in 217.57s** EXIT_CODE=0 skipped=0（= 任务书 7 交付数）。

## 任务书 8 完成条件核对
1. 结果指标：生产 `SELECT status, COUNT(*) FROM ai_faq_entries GROUP BY 1` → `[('draft', 550)]`（draft ≥30 ✅、published 0 ✅，独立 `mode=ro` 连接查得）；审核页 `FaqReview.test.tsx` 7 用例（≥5）全绿，含发布/拒绝调用与空答案禁发布反向验证 ✅。
2. 守约束：ready 迁移号 **2026090201**（容器内 + 回环 18091 + 双公网）✅；vitest 36 文件 268 ≥ 261+7 ✅；pytest 1428+327 = 任务书 7 交付数、skipped 0 ✅；回滚脚本 `--check` PASS（VM 内 + 本地包装）✅；`outputs/faq-kb-20260902T210000+0800/` 含 deployment/clean/prod-original/evidence/rollback/static-manifest/frontend-patch ✅。
3. 界限自查：前端只改 `frontend/services/api/ai.ts`（追加）、`frontend/components/Keywords.tsx`（挂标签）+ 新建 `FaqReview.tsx`/`FaqReview.test.tsx`；后端工作区零改动（发布物由容器内生产版 + 任务 7 补丁合成）；`tests/` 与既有 `.test.tsx` 零改动；生产只按任务 2 流程发布、库只有迁移与 import 写入；未 commit、未 reset ✅。
4. 交付物：镜像 `xianyu-ai-manager:faq-kb-20260902-2100`（当前运行）；回滚 `_rollback/faq-kb-20260902T210000+0800/rollback-app-a-faq-kb.sh --execute` / `outputs/faq-kb-20260902T210000+0800/rollback/production-rollback.sh --execute`（回 prompt-v2-1905）。

# FAQ 搬运与批量（任务书 9 · faq-transfer）· 2026-09-02 晚（领导 21:40 指令：不等明天）

## 任务 0：基线核对（21:42–21:46，改动前）

```text
前置：运行镜像 faq-kb-20260902-2100、ready 2026090201、ai_faq_entries 550 draft / 0 published；rg -n "def import_ai_faq_entries" db_manager.py → 5608 ✅
$ PYTHONPATH=. .venv/bin/pytest -q tests/     → 1428 passed, 11 warnings, 327 subtests passed in 185.52s   EXIT_CODE=0   skipped=0
$ cd frontend && npx tsc --noEmit            → TSC_EXIT=0
$ cd frontend && npx vitest run              → Test Files 36 passed / Tests 268 passed   Duration 23.74s
$ git status --short --branch                → ## fix/session-refresh-misjudge-and-proxy-coverage ；78 行（任务书 8 收尾 +1：任务书9 文件）
提示词 v2 已于 21:41:47 置 on（与本书无接缝，本书不碰 ai_reply_engine.py）
```

## 任务 0：理解确认
1. 目标：FAQ 条目跨账号复制/导入（可选直接发布）+ 列表多选批量发布/拒绝/撤回/补通用答案/改意图；后端 3 路由 + 3 DAL，前端 FaqReview 复选框工具栏 + FaqTransferModal 弹窗；无迁移。
2. 顺序：任务 1 DAL + 路由 + `tests/test_faq_transfer_api.py` ≥8（含越权整单不写反向验证）+ 路由登记 256→259/快照 +3 → 任务 2 `ai.ts` 3 调用 + `FaqReview.tsx` 工具栏 + `FaqTransferModal.tsx` + 测试 ≥5+3 → 任务 3 发布（干净两文件 = 容器内生产版 + 仅本书 hunk、static 重建、无迁移、回滚脚本、观察 10 分钟）。
3. 最大风险：越权/误发——源与每个目标逐个 `_ensure_ai_cookie_access`（任一 403 在写库前抛出）；`publish=True` 遇空答案整单 ValueError 回滚；批量发布跳过空答案并计数；目标 UNIQUE 冲突跳过不覆盖。
4. 第二风险：既有 7 条 FaqReview 用例与运行时零变化——不用新按钮时列表/编辑/发布路径不变；`XianyuAutoAsync.py`/`faq_matcher.py`/迁移零改动。
5. 界限自查：只改 `db_manager.py`（新函数）、`reply_server.py`（3 路由 + 3 请求模型）、`frontend/services/api/ai.ts`（追加）、`frontend/components/FaqReview.tsx`；新建 `FaqTransferModal.tsx`/`.test.tsx`、`tests/test_faq_transfer_api.py`；tests/ 现有文件只改路由登记两处；不 commit；生产不点发布/复制。

## 任务 1：后端复制/导入/批量 — 完成（21:47–21:55）

- `db_manager.py`（FAQ 段末尾追加，既有函数零改动）：`_normalize_faq_entry_ids`；`copy_ai_faq_entries(source, entry_ids, targets, publish)`——同一事务、目标 `INSERT OR IGNORE`（UNIQUE 冲突跳过不覆盖）、复制品 `status=draft/published`、`hit_count=0`、`source='copied'`、phrasings/answers/evidence 归一化后原样带上、`publish=True` 时任一源条目答案为空 → `ValueError` 整单回滚；返回 `{copied, skipped, published, source_missing, targets:{cookie_id:{copied,skipped}}}`。`batch_set_ai_faq_status`（发布遇空答案跳过并计数、`not_found` 计数、published_at 语义同单条）。`batch_update_ai_faq_entries(answers_star=, intent=)`（只写传入字段，`*` 不覆盖其它阶段答案，空通用答案 ValueError）。
- `reply_server.py`：请求模型 `AIFaqCopyRequest` / `AIFaqImportFromRequest` / `AIFaqBatchRequest`；路由 `POST /ai-faq/{cookie_id}/copy`（源 = 路径账号；目标去重、排除自己；**每个目标逐个 `_ensure_ai_cookie_access`，任一 403 在写库前抛出**）、`POST /ai-faq/{cookie_id}/import-from`（目标 = 路径账号；来源不能是自己；来源也过越权校验）、`POST /ai-faq/{cookie_id}/batch`（publish/reject/draft/set_answer_star/set_intent，后两者缺 value → 400，非法 action → 400）。
- `tests/test_faq_transfer_api.py` 14 用例（≥8）：源越权 403、**任一目标越权整单 403 且库无变化**、import-from 来源越权/自导自/他人目标、无令牌 401；复制幂等（第二次 skipped 2、目标自己改过的答案不被覆盖）+ 复制品 draft/hit 0/source copied/evidence 带上/源不动、`publish=True` 遇空答案 400 一条不写、`publish=True` 全有答案 → 目标 published 且进 get_published、入参校验 + source_missing + 重复目标只算一次、import-from 方向；批量发布跳过空答案计数（消息「已发布 1 条，答案为空跳过 1 条，1 条不存在」）、批量补 `*` 后可发布且其它阶段答案保留、批量改 intent 归一化、reject→draft 往返、非法 action/缺 value/空 ids/他人账号。
- 路由登记同步（09-02 领导授权同类）：`tests/test_application_architecture.py:22` 256→259；`tests/snapshots/openapi_methods.json` +3 路径（字典序，221 条）。

```text
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_faq_transfer_api.py tests/test_faq_entries_api.py tests/test_faq_matcher.py
41 passed, 1 warning, 5 subtests passed in 11.82s              （14 + 15 + 12；既有 27 条零改动仍绿）
$ PYTHONPATH=. .venv/bin/pytest -q tests/test_application_architecture.py tests/test_openapi_contract.py → 8 passed
$ .venv/bin/ruff check . → All checks passed!   $ git diff --check → 绿
反向验证（/tmp/faq-kb/t9-reverse-backend.log）：
=== RED：copy 路由里「每个目标逐个 _ensure_ai_cookie_access」临时删掉 ===
FAILED tests/test_faq_transfer_api.py::FaqTransferAccessTests::test_one_forbidden_target_rejects_the_whole_request_and_writes_nothing
1 failed, 13 passed
=== 还原 → GREEN ===  sha 6e1be079… 一致   14 passed
```

## 任务 2：前端搬运弹窗与批量工具栏 — 完成（21:55–21:59）

- `frontend/services/api/ai.ts`（追加）：`AIFaqCopyResult` / `AIFaqBatchAction` / `AIFaqBatchResult` + `copyAIFaqEntries`、`importAIFaqEntriesFrom`、`batchAIFaqEntries`。
- 新建 `frontend/components/FaqTransferModal.tsx`：双 tab「复制到其他账号 / 从其他账号导入」；账号列表来自 `getAccountDetails()` 并**排除当前账号**（备注/昵称作标签）；分发 = 已选条目 → 多选目标 → 勾「复制后直接发布」（已选有空答案时禁用并提示）→ `confirmDialog` → `copyAIFaqEntries`；导入 = 选来源账号 → `getAIFaqEntries(source,'')` 列条目多选（全选/清空）→ 勾「导入后直接发布」（同上禁用规则）→ `importAIFaqEntriesFrom`；结果按目标显示「复制 N 条 / 跳过 N 条（目标已有同题条目，未覆盖）」+ Toast；失败留在弹窗显示错误。
- `frontend/components/FaqReview.tsx`：每行复选框「选择 <问法>」；工具栏（仅有条目时显示）：全选本页 / 已选 N 条 / 批量发布（confirmDialog 说明空答案自动跳过）/ 批量拒绝（danger 确认）/ 批量补通用答案（内联 textarea + 「应用到已选 N 条」，空文本本地拒绝）/ 复制到其他账号… / 从其他账号导入…；重拉后只保留仍在列表的勾选；切状态或账号清空勾选。既有列表/编辑/单条发布拒绝路径零改动（原 7 用例未动仍绿）。
- 测试：`FaqTransferModal.test.tsx` 5 用例（只列其他账号 + 按钮禁用规则；分发调用参数 + 逐目标 skipped 提示 + onDone；发布勾选需确认且空答案时禁用；导入 tab 拉来源条目 + 选中/空答案禁发布 + 调用参数；后端 403 时弹窗不关、显示错误）；`FaqReview.test.tsx` 追加 4 用例（多选/全选/按钮禁用；批量发布确认文案 + 调用 + 重拉 + 不走单条接口；批量补通用答案空文本拒绝 + 去空格传值；工具栏打开搬运弹窗并关闭）。

```text
$ npx tsc --noEmit → TSC_EXIT=0
$ npx vitest run components/FaqTransferModal.test.tsx components/FaqReview.test.tsx components/Keywords.test.tsx → Tests 22 passed (22)
反向验证（/tmp/faq-kb/t9-reverse-fe.log）：
=== RED：FaqTransferModal「排除当前账号」过滤删掉 ===
     × lists only other accounts as targets and keeps the copy button disabled until one is chosen
      Tests  1 failed | 4 passed (5)
=== 还原 → GREEN ===  sha 6e232d17… 一致   Tests 5 passed (5)
=== 全量 ===  TSC_EXIT=0   Test Files 37 passed (37)   Tests 277 passed (277)   Duration 23.27s     （基线 36/268 → 37/277 = +1 文件 +9 用例 ✅ ≥268+8）
$ PYTHONPATH=. .venv/bin/pytest -q tests/（任务 1 后全量）→ 1442 passed, 327 subtests, skipped 0（= 1428 + 14）
```
（测试期两处调整均为测试写法：`已选 N 条问答` 原被 <b> 拆成多节点改为单元素；导入成功文案在内联提示与 Toast 各出现一次改用 findAllByText。）

## 任务 3：发布（无迁移）— 完成（22:00–22:08；首跑因部署脚本自身 bug 自动回滚，重跑 PASS）

### ① 两文件干净版 = 容器内生产版（任务书 8 clean，676baefb…/e33a7dfa…）+ 仅任务 9 hunk（`/tmp/faq-t9/make-clean9.sh`）
```text
db_manager.py    hunks_vs_prod=4 task9_hunks=1 (+175/-0) other_hunks(登录线在制品)=3 task9_marker_in_other_hunks=0   @@ -5669 +5731,182
reply_server.py  hunks_vs_prod=3 task9_hunks=2 (+109/-0) other_hunks=1 task9_marker_in_other_hunks=0                  @@ -7076 / @@ -8146
HUNK_EXTRACT=PASS  patch -F0 0 FAILED  PY_COMPILE=OK
prod->clean 改动行 vs 任务 9 patch：175=175 ✅ 109=109 ✅（逐行相等）  并行标记 [] ✅  任务 9 符号缺失 [] ✅  CLEAN_FILES=PASS
0bc8857c…  db_manager.py   f3c6b78c…  reply_server.py
```
### ② static 全量重建（`fe-build9.sh`，种子 = 生产代 index-DbkYENwI.js）
```text
6 个前端文件 == 工作区 ✅  vite exit=0  entry index-CD9zNThO.js + index-Cm1MsUuP.css  assets 66  generations [33,33]（新代 + 保留 index-DbkYENwI.js 代）
index.html sha c61583afc53753321d5ca43a8f30eb0bdce33319b108fa6bbffd8f7316b350de   FAQ 搬运文案落在 Keywords-CsFC5fcq.js   孤儿 0  sourcemaps 0
```
### ③④ 派生镜像 + 门禁（`remote-build9.sh`，22:05–22:06）
```text
STAGING_SHA256=OK (70 files)  RUNNING_IMAGE_IS_BASE=OK  PROD_BASE_FILES=MATCH(2/2)（= 任务 9 补丁基底）  prod copy-route refs=0  prod ledger_tail=2026090201  ai_faq_entries=[('draft', 550)]
CANDIDATE_ID=sha256:86930926… TAG xianyu-ai-manager:faq-transfer-20260902-2205（FROM faq-kb-20260902-2100 + db_manager.py + reply_server.py + static 整代）
IMAGE_PY_COMPILE=OK  IMAGE_FILES=MATCH(4/4)  assets_total=424  NEW_ENTRY_JS/CSS_PRESENT=OK  PREV_ENTRY_RETAINED=OK(index-DbkYENwI.js)  FAQ_TRANSFER_UI_CHUNK_PRESENT=OK  FAQ_BATCH_TOOLBAR_TEXT=OK  appledouble=0
标记：copy_ai_faq_entries=1 batch_set=1 batch_update=1 | copy=1 import-from=1 batch=1 | 任务 7 保留 ai_faq_entries=19 /ai-faq=8 | prompt-v2 保留=7 | PARALLEL_ABSENT=OK FAQ_MATCHER_RETAINED=OK | LATEST_MIGRATION=2026090201
FAQ_TRANSFER_GATE=PASS（临时空库：复制 2 条→幂等 skipped 1→空答案直接发布拒绝「有 1 条答案为空…」→答案齐直接发布 published 1 且进 get_published→批量发布 {updated 1, skipped_empty 1, not_found 1}→补 * 后发布→批量拒绝 2 → get_published 空→matcher 对复制品直答）
FAQ_ROUTES_GATE=PASS（openapi /ai-faq 8 条含 copy/import-from/batch；paths 221、签名 259 = 工作区断言）
MIGRATION_NOOP=PASS（生产快照副本：账本 2026090201 不变、新表 []、5 表行数不变、FAQ 分布不变、无 pre-schema 预检备份）  REHEARSAL_DIR_REMOVED=OK  BUILD_STAGE=DONE
```
### ⑤ 发布（`remote-deploy9.sh`）
首跑 22:06:29：Recreate→Healthy、ready 2026090201 都过，**卡在部署脚本自己的 bug**——「FAQ 表状态分布」前置快照写在容器内 `/tmp/pre-faq-dist.txt`，容器重建后消失 → 切换后核验 `FileNotFoundError` → `on_error` 自动回滚到 faq-kb-2100 成功（AUTO_ROLLBACK=DONE healthy）。非代码缺陷、生产无数据变化；代价多一次 Recreate。改为宿主机变量传递后重跑：
```text
PRE_DEPLOY_STATE=PASS image=faq-kb-20260902-2100   pre ready=ready migration=2026090201   pre ai_faq_entries by status = [('draft', 550)]
ROLLBACK_CHECK=PASS candidate=faq-transfer-20260902-2205 previous=faq-kb-20260902-2100
APP_A_DB_BACKUP_CREATED=PASS /app/backups/pre-faq-transfer-20260902T220747.db bytes=44666880 integrity=ok ledger_tail=2026090201 counts={users 5, cookies 9, orders 4968, ai_conversations 27249, ai_faq_entries 550, keywords 72, item_info 185}  sha a3a9a39f…
COMPOSE_UP=OK started=2026-09-02T14:07:51Z（Recreate→Healthy）
container=running/healthy image=xianyu-ai-manager:faq-transfer-20260902-2205
ready=ready migration=2026090201 (unchanged)   APP_A_DB_INTEGRITY=ok fk=0 | ai_faq_entries by status unchanged: [('draft', 550)] | ledger_tail 2026090201
无迁移：最新预检备份仍是 21:08 那次 ✅   CONTAINER_SOURCE_SHA256=MATCH(4/4)（0bc8857c… / f3c6b78c… / c61583af… / 6ad807cf…）
LOOPBACK_ENTRY_JS=OK(200, sha fd75d002…)  LOOPBACK_INDEX=OK   live /ai-faq paths 8 条（含 copy / import-from / batch）
LOG_WINDOW_TRACEBACKS=0  startup_window lines=1047 error=0 critical=0 heartbeat=59   loopback ready=ready migration=2026090201   ROLLBACK_CHECK=PASS
DEPLOY_APP_A=PASS image=xianyu-ai-manager:faq-transfer-20260902-2205
```
公网（`public-verify9.log`）：双域名 `ready=ready migration=2026090201`；`/` sha `c61583af…`、入口 JS `index-CD9zNThO.js` 200 sha `fd75d002…` 均 = 本地构建。
回滚：VM `_rollback/faq-transfer-20260902T220500+0800/rollback-app-a-faq-transfer.sh --execute`（回 faq-kb-2100，无迁移）；本地 `outputs/faq-transfer-20260902T220500+0800/rollback/production-rollback.sh`。

### ⑥ 部署后观察（`observe9-2.log` 14:15:12Z / `observe9-3.log` 14:18Z，窗口自 14:07:51Z 起 ≥10 分钟）
```text
image=faq-transfer-20260902-2205 running/healthy restarts=0 cpu 11%(启动期) mem 179MiB
t+7min : lines=7542  traceback=0 critical=0 error=0 heartbeat=509（8 账号各 31） ai_ok=41 ai_fail=0 keyword_reply=3 faq_reply=0 image_fallback=0
t+10min: lines=10042 traceback=0 error=1（order_status_handler「未能从消息中提取到订单ID」既有日志，与本书无关） ai_ok=53 ai_fail=0 heartbeat=723 faq_hit=0
ai_faq_entries by status = [('draft', 550)]（与部署前一致，本书不动数据） integrity=ok  ready=ready migration=2026090201
视觉（21:30 起）：平台 7/10/11 vision_model 已填（领导 21:3x–21:5x 后台动作）、带图调用 8 次、降级 0
VM /tmp 载荷与脚本副本已清理（VM_TMP_CLEANED）
```

## 任务书 9 完成条件核对
1. 结果指标：`tests/test_faq_transfer_api.py` 14 ≥8 ✅、`FaqTransferModal.test.tsx` 5 ≥5 ✅、`FaqReview.test.tsx` +4 ≥3 ✅ 全绿；「目标越权整单不写」「空答案直接发布整单拒绝」「批量发布跳过空答案」三条均有用例 + 前两条有反向验证/镜像门禁复现 ✅。
2. 守约束：ready 迁移号 2026090201 不变 ✅；pytest 1442 ≥ 1428+14、vitest 277 ≥ 268+9、skipped 0 ✅（收口全量复跑见下）；回滚脚本 `--check` PASS（VM + 本地包装）✅；`outputs/faq-transfer-20260902T220500+0800/` 含 deployment/clean/prod-original/patch/evidence/rollback/static-manifest/frontend-patch ✅。
3. 界限自查：只改 `db_manager.py`（新函数）、`reply_server.py`（3 模型 + 3 路由）、`frontend/services/api/ai.ts`（追加）、`frontend/components/FaqReview.tsx`；新建 `FaqTransferModal.tsx`/`.test.tsx`、`tests/test_faq_transfer_api.py`、outputs 单元；tests/ 现有文件只改路由登记两处；`FaqReview.test.tsx` 只追加（mock 工厂补 4 个新函数名 + 4 新用例，原 7 条未动）；未 commit；生产未复制/发布任何条目 ✅。
4. 教训：跨容器重建传状态必须放宿主机（变量/文件），容器 `/tmp` 随 Recreate 消失——首跑因此触发了一次设计内的自动回滚。
收口全量复跑（22:20–22:23，工作区）：`PYTHONPATH=. .venv/bin/pytest -q tests/` → **1442 passed, 11 warnings, 327 subtests passed in 183.10s** EXIT_CODE=0 skipped=0。

# FAQ 精编发布 + 8 账号三层统一（领导 22:25 指令，无任务书；2026-09-02 22:25–23:50，纯数据写入、无发版）

## 背景
领导 22:25：① 已改好但关闭/未生效的都生效；② 550 条挖掘候选「词不对版」，口述 Codex 邀请商品完整业务规则（条件 / 流程 / 额度换算 / 异常处理），要求据此精编 FAQ、同步全部账号、精炼关键词与 AI 回复。三手接力（5aaaa890 → ff7840ee → 3f756c48），断点均在 `会话-2026-09-02.md`。

## 做了什么（全部为容器内 DAL / SQL 数据写入，写前备份到容器持久卷 `/app/data/backups/`）
1. 22:54 平台 4「现有 AI 配置」`vision_model=deepseek-v4-flash-vision-exp` → 4 平台 9 账号视觉全覆盖。
2. 23:13 精编 21 题（`outputs/faq-curated-20260902T2330+0800/data/faq_curated_codex.json`，本地门禁自匹配 0 错 / 跨条目 0）按 8 个 Codex 账号导入 draft（165 新增 + 3 同题旧行就地更新，备份 `faq-curated-inplace-backup-20260902T231312.json`）。
3. 23:24 决策卡 `faq-curated-rollout-20260902`（领导选 q1a/q2a/q3a/q4a）→ 23:30 一次 SSH 三步：168 条 curated 全部 published；547 条 mined draft 全部 rejected；训练规则追加 58 条（8 条标准事实，按「已覆盖则跳过」，陈潇轩很专业 +4 / 寻艺服务、chen +7 / 其余 +8，既有规则不动）；关键词修硬错（「有效期12个月」→「永久有效」23 条、`AI`→`是ai` 6 处、chen `ai`→`机器人`、chen 字面量 `可以做嘛、可以吗、行嘛` 拆 3 词；备份 `rules-keywords-backup-20260902T233003.json`）。
4. 23:44 决策卡 `keywords-unify-20260902`（领导选精简共同集）→ 23:47 8 账号通用文本关键词统一为 5 词（人工 / 是ai / 机器人 / 重置 / 在哪里看，删 72 插 40），FAQ《能拍吗》8 账号补问法 `可以做嘛/行嘛/直接拍/可以直接拍吗`（15→19；备份 `keywords-unify-backup-20260902T234654.json`）。

## 核验
- 每步脚本自带 before/after 快照、`PRAGMA integrity_check`、残差复算（residual 0）；发布后运行时 `get_published_ai_faq_entries` + `faq_matcher.decide` 抽查 9 句全部 direct 命中正确条目、「多少钱」no_match（设计）。
- canary-1（t+5.5）：healthy、restarts 0、ai_ok 4 / ai_fail 0、FAQ 直答 0 / 未直答(hint) 1 / 匹配失败 0；窗口内 Traceback 12 / ERROR 5 逐条归因 = 登录线 `claim_next_client_renewal_task` 拆事务 P0（23:27:14–23:31:14 每分钟 1 次，早于发布 3 分钟、之后停止）+ 1 次 WebSocket 抖动，与本线无关。
- 证据目录 `outputs/faq-curated-20260902T2330+0800/`（scripts/ 8 个远端脚本、evidence/ 全部日志 + verification-record.md、data/ 精编集 0600）。

## 界限与遗留
- 未改任何源码、未发版、未迁移；工作区仍未 commit（领导 21:24 拍板）。
- 遗留：canary-2（t+30）与次日白天真实流量复盘；陈潇轩很专业 4 条旧措辞 + 简版「怎么操作」id=62 是否统一；GIF 号 `AI` 关键词；规则层在提示词中仅为「强参考」→ 必要时做商品知识档案分发；FAQ 账号级不分商品；登录线 P0 等其自身发布或单点热修。

## 补记（00:06，同一会话）：领导 23:53 三项追加拍板
1. **陈潇轩很专业规则措辞统一**：7 条旧措辞全局规则停用不删（id 46/51/54/55/57/60/62，后台「已停用」可恢复）+ 追加标准第 1/2/5/8 条（id 127–130）→ 全局启用 8 条与其余 7 账号逐字相同；商品级 2 条未动。备份 `chen-gif-backup-20260902T235623.json`。
2. **GIF/软件账号**（非 Codex）`AI`→`是ai` + 补 `机器人`。
3. **登录线 P0 单点热修上云（renewal-claim-fix，无迁移）**：生产 `db_manager.py`（0bc8857c）L3990–4079 两函数 → 工作区三函数（`claim_client_renewal_task` 用 helper / 新 `_mark_renewal_task_claimed` / `claim_next_client_renewal_task` 清扫·选取·领取同事务），块外逐字不变，clean sha `460f2db0…`；隔离树定向测试 8/8 绿 + 反向 3 红；候选镜像 `xianyu-ai-manager:renewal-claim-fix-20260903-0000`（FROM faq-transfer-2205 + COPY db_manager.py）门禁：py_compile / sha / 标记（`get_active_client_renewal_task`=0，登录线其它未发布改动不带）/ **P0_CLAIM_GATE=PASS + P0_REPRODUCED_ON_BASE=YES** / MIGRATION_NOOP=PASS；00:06:13 DEPLOY_APP_A=PASS（DB 备份 `pre-renewal-claim-fix-20260903T000607.db`、迁移 2026090201 不变、数据态不变、Traceback 0、双公网 ready）。**当前运行镜像 `renewal-claim-fix-20260903-0000`**，回退 `_rollback/renewal-claim-fix-20260903T0000+0800/rollback-app-a-renewal-claim-fix.sh --execute`；证据 `outputs/renewal-claim-fix-20260903T0000+0800/`。首跑 4b 门禁因 `python3 <file>` 的 sys.path 不含 /app 报 ModuleNotFoundError，加 `PYTHONPATH=/app` 重跑（教训：容器内跑脚本文件要显式给 PYTHONPATH，`python3 -` 才自动带 cwd）。
4. canary-2（FAQ 发布 t+34）：直答命中 1、hint 7、匹配失败 0、ai_fail 0、无新异常。

# v2 提示词「先看图→再判阶段→再答」根治上云（look-judge-answer · 领导 09-03 00:35 指令，无任务书；2026-09-03 00:39–13:2x，无迁移）

## 背景
09-03 00:32 识图实验：无额度截图问「能拍吗」2/2 错答「能拍」（模型套通用话术不读图）；00:34 第 10 条全店规则（id 139–146）补丁后 16/16 对。领导 00:35 拍板「第 10 条是补丁不是根治——把『先看图→再判阶段→再答』写进 v2 提示词本身」。三手接力（3f756c48 → 8f062c6b → 09-03 Cursor 11:0x → 12:5x），断点在 `会话-2026-09-02.md` 00:57 段与 `会话-2026-09-03.md`。

## 改动（仅 `ai_reply_engine.py`，4 hunk +27/-4；`tests/test_ai_prompt_v2.py` +5 用例）
1. 新常量 `PROMPT_V2_PROCEDURE`（1) 有截图先看截图、以截图为准；2) 看订单状态判阶段；3) 最后回答且与 1)2) 一致）；
2. `_resolve_system_prompt` 仅 v2 拼接在基础人设之后、自定义规则之前；
3. `_build_user_prompt_v2(image_count=0)` 带图时在买家问题后插「买家附带了 N 张截图：先按回答步骤 1) 逐项读出截图事实，再回答」；
4. `generate_reply` v2 分支传 `image_count=len(image_parts or [])`。v1 逐字不变（固化常量测试 + 构建门禁 ZERO_CHANGE 双保险）。

## 门禁与发布（全部实跑，退出码 0；证据 `outputs/look-judge-answer-20260903T1257+0800/`）
- 本机（11:09–11:20）：反向验证 换回生产文件 → 新用例恰好红（10 failed / 23 passed）；定向 120+41；**全量 `pytest -q tests/` 1447 passed + 341 subtests**（= 1442+327 加 5+14，skipped 0）；ruff / `git diff --check` 绿。
- 构建（13:06，`evidence/build.log`）：候选 `xianyu-ai-manager:look-judge-answer-20260903-1257`（FROM renewal-claim-fix-0000 + COPY ai_reply_engine.py）；py_compile / sha 0e274407 / 标记 / 迁移号 2026090201；**V1_ZERO_CHANGE_GATE=PASS**（三场景 v1 prompt 与基底逐字节相同）、**V2_PROCEDURE_GATE=PASS**（7/7 意图带步骤、位置正确、带图标注、v1 不含）、**V2_DELTA_ON_BASE=CONFIRMED**。
- 发布（13:07:17，`evidence/deploy.log`）：DB 备份 `/app/backups/pre-look-judge-answer-20260903T130711.db`（44.7MB integrity ok）→ manifest CAS → Recreate→Healthy → ready + 迁移不变 + 数据态逐项不变（FAQ 176/547、keywords 43、rules 83、第 10 条 8/8、v2 on、档案 125）+ 容器内 ai_reply_engine 0e274407 + **LIVE_V2_PROCEDURE_ASSEMBLY=OK**（真实账号装配）+ 启动窗口 Traceback 0 + ROLLBACK_CHECK=PASS → **DEPLOY_APP_A=PASS**；13:08 双公网 ready + 2026090201。**当前运行镜像 `look-judge-answer-20260903-1257`**，回滚 `_rollback/look-judge-answer-20260903T1257+0800/rollback-app-a-look-judge-answer.sh --execute`（回 renewal-claim-fix-0000）。

## 识图实验（发布后，只读、不改库；`vision-test/`）
- 方法：容器内生产同款装配 + `image_count=1`；**no-rule10** 在脚本内剔除第 10 条后重新装配（不停用生产规则），**with-rule10** 为现状；陈潇轩很专业（平台 7）+ 强子（平台 11），3 张截图，无额度难例 3 轮。
- 结果（两跑合计）：**with-rule10 28/28 ✓**；**no-rule10 28 次 = 21 ✓ + 4 软答 + 3 真错**（全是陈潇轩「无额度图 + 能拍吗」先说「可以拍」再说没额度）。对照改前基线（2/2 干净错答且不读图）：根治后模型每次都先读图并说出「没显示送额度」，但 0.7 温度下仍可能以「可以拍」开头 → **建议第 10 条保留启用作双保险**（待领导拍板）。
- 顺带发现：寻艺服务首跑 16 次 `ValueError('AI客户端创建失败')` → 只读诊断 `ai_reply_settings.ai_enabled=0`（12:16:33 后台改动，早于发布 50 分钟；最后一次 AI 成功 12:06）。**寻艺服务当前无 AI 回复，只走关键词/FAQ**——待领导确认是否有意。

## 金丝雀
- t+9：ai_ok 38 / ai_fail 0 / 客户端创建失败 0 / 带图 2 / 降级 0 / 重答 0 / Traceback 0 / ERROR 0 / tx_err 0；回复长度中位 15 / p90 19（基线 14 / 25）。
- t+30：见 `evidence/canary-30.log` 与会话日志。

## 界限与遗留
- 只 COPY 一个文件、无迁移、未动 FAQ/关键词/规则/档案、实验不写库、未 commit。
- 遗留：第 10 条去留（发卡）；寻艺服务 AI 开关（用户确认）；`任务书10`（知识档案分发）已立项未开工；识图样本仍只有 3 张截图，建议每天抽 10 条带图回复人工看。

# 标准商品知识档案分发（任务书 10 · knowledge-distribution）· 2026-09-03 14:1x 开工（纯数据、无发版、无迁移）

## 任务 0：基线核对（14:11–14:13，只读）
- 前置漂移：任务书写的运行镜像 `renewal-claim-fix-20260903-0000` 已于 13:07 被 `look-judge-answer-20260903-1257` 叠加（只换 `ai_reply_engine.py`，含 v2「先看图→再判→再答」；档案 DAL 所在 `db_manager.py` 仍为 460f2db0 未变）→ 不影响本书，照做。
- 容器内 `db_manager.py` 四个 DAL（copy_to_targets / publish / _publish_locked / rollback）+ save_draft / get_profile / _knowledge_has_pending 全在位（`evidence/task0-remote-inventory.log`）；本机 `rg` 同样 4/4。
- 档案表：profiles 125（published 124 / draft 125）、versions 175 行 max v7；全部落在 8 个 Codex 账号，**非目标账号档案行 = 0**。
- 目标（沿用 remote-step1.sh 正则，商品排除「含 直充|会员|plus|pro 且不含 邀请」）：8 账号 = 精编 FAQ 8 账号（集合相等）；**目标商品 166**（5+15+38+5+12+68+12+11），排除 10（寻艺服务 8、陈潇轩很专业 2，标题前 12 字已列）；目标中已有 published **122**、已有 draft 123、**draft 含 pending 0**、无档案 43。
- 3 个 published 样例形状：7 键、每条目 `id/source/status`（source user 1 + ai 9，status 全 confirmed），含 pricing 1 条、faqs 4 条——与 `_format_item_knowledge` 一致；合并时既有 pricing 保留不动、标准档案不写 pricing。
- 基线（近 1h）：ai_ok 168 / ai_fail 0 / FAQ 直答 11 / hint 15 / 带图 7 / 降级 0 / Traceback 0；回复长度中位 16 / p90 25。寻艺服务 `ai_enabled=0`（领导 13:4x 确认有意）——其 38 个目标商品档案仍照分发（数据层），AI 关着时不会被消费。

## 任务 0：理解确认
1. 目标：把同一套 Codex 邀请业务事实做成标准档案，**合并**进 8 账号 166 个邀请类商品的已发布档案，让事实从「全店规则=强参考」升到「当前商品已确认知识档案=最高业务优先级」。
2. 顺序：任务 1 本机标准档案 JSON + 纯函数合并器 + /tmp 临时测试 ≥6 → 任务 2 容器内 dry-run（只读）出报告贴给领导 → 领导说「跑」→ 任务 3 备份 → 按账号一个事务（自己写 upsert draft + `_publish_knowledge_profile_locked`）→ 只读核验 → 3 商品 prompt 装配断言 → 30 分钟金丝雀；回滚按备份逐商品。
3. 最大风险：① 既有 AI 生成后人工确认的条目若与标准事实**措辞冲突**（如旧口径），合并不替换会让档案里同时出现两种说法 → dry-run 加一列「既有条目含可疑口径 / 同题不同答 FAQ」只读扫描给领导看，不自动改；② 同一事实在既有条目里有近义表述但归一化文本不同 → 会被追加成重复表述（任务书接受）；③ `pricing` 是硬约束 → 标准档案绝不写 pricing，既有 pricing 原样保留。
4. 合并器口径（比任务书多的一条、记录原因）：既有 **draft 里 status=confirmed 且未发布**的条目也保留（并入 merged 一起发布）——它们是人工确认过的事实，让步顺序第 1 条要求不覆盖；本次盘点 pending=0，draft-only 商品仅 1 个（陈潇轩），影响面记进报告。

## 任务 1：标准档案 JSON + 合并器（本机）— 完成（14:14–14:17）
- `outputs/knowledge-dist-20260903T1411+0800/data/standard_profile.json`（sha `5ec9ed22…`）：overview 1 / pricing **0** / process 4 / after_sales 6（⑥ 换号逐字取规则第 9 条）/ forbidden 4 / faqs 8（答案逐字取精编 FAQ `*`）/ notes 3；全部 `source=user`、`status=confirmed`、id `std-<key>-<n>`（26 个稳定 id）。
- `scripts/merge_profile.py`（sha `a43d9c57…`，纯函数、零依赖）：published confirmed 全保留→draft confirmed 且未出现的保留→pending 丢弃计数→overview 既有优先→标准条目同 id 跳过→归一化文本（去空白/标点、小写）判重→追加。
- 临时测试 `/tmp/knowledge-dist/test_merge_profile.py`（副本 `scripts/test_merge_profile.tmp.py`）**9 passed**（空档案→标准 / 既有保留+追加 / 文本判重 / pending 丢弃计数+草稿确认保留 / overview 三策略 / 幂等两次三次 / 畸形输入 / 用工作区 `AIReplyEngine._format_item_knowledge`（= 生产 0e274407）渲染：标准 25 条全进提示词、id 不渗入、既有 pricing 仍在、标准档案无价格段），ruff 绿（`evidence/task1-pytest.log`）。

## 任务 2：dry-run（生产只读）— 完成（14:20–14:24），等领导「跑」
- `scripts/remote-kd-dryrun.sh`（`evidence/task2-dryrun.log`）：合并器 + 标准 JSON docker cp 进容器 `/tmp/kd`（sha 核对）→ 容器内逐目标商品算 merged 不写库 → 用后即删。**166/166 CHECK OK**（`DBManager._knowledge_has_pending(merged)` 全 False、标准 25 条文本全在、`_format_item_knowledge` 渲染 1386–2616 B）。
- 数字：目标 166（既有 published 122 / 无档案 43 / 草稿独有 1）；每商品追加 25 条、总追加 4150、文本判重跳过 **0**（既有条目全是 AI 措辞）；pending 丢弃 0；overview 既有保留 123 / 用标准 43；版本 v0→v1 44、v1→v2 98、v2→v3 12、v3→v4 7、v4→v5 1、v6→v7 2、v7→v8 2。非目标面：排除商品有档案行 2（sha `3748945c…`，apply 后须不变）；FAQ 176/547、keywords 43、rules 83 基线。
- 附加只读扫描（`scripts/remote-kd-suspscan.sh`，`evidence/task2-suspicious-scan.log`）——**修正 dry-run 里 susp=134 的口径：正则把「不支持」误判为「支持」，绝大多数是误报**。真冲突：① **chen 5 个商品共用的卖家自写 overview 含「这个额度有效期12个月」+ 6 条 FAQ「有效期12个月」**（领导 09-02 拍板永久有效，关键词层已改）；② **强子 3 个商品 `pricing`「买多优惠；一次买一个月的3次，可享优惠」**（AI 生成后确认；pricing 在提示词是硬约束，会压过标准 forbidden ④「不承诺优惠」）。其余命中（「免费/Business/团队版不支持」×N、陈潇轩 notes「plus pro x5 ×20 都可以」）与标准一致或不冲突。
- **陈潇轩 4 个「草稿 ≠ 已发布」商品**（…9992 v7 草稿多 27 条 / …5321 v4 多 9 / …4248 v6 多 8 / …4549 v0 草稿独有 9；草稿 08-23/24 改动后未发布）：草稿多出条目含坏数据（`text` 是 `['拍下前，…` 列表字面量）和 pricing「¥3.20」——执行者**建议这 4 个商品本次跳过不动**（任务 0 第 4 条「草稿 confirmed 并入」在此处不适用），交领导拍板。
- 领导待拍三项：① 跑不跑；② 4 个草稿分叉商品：跳过 / 并入 / 只发 published+标准并覆盖草稿；③ 14 条冲突条目：定点修正（chen overview 一句「有效期12个月」→「永久有效」、chen 6 条 FAQ 删除、强子 3 条 pricing 删除，写前备份可回滚）/ 保持不动两说并存 / 领导自己后台改。

## 任务 3：apply + 核验 + 金丝雀 — apply 完成（14:36），金丝雀进行中
- 领导 14:2x 拍板：4 个草稿分叉商品跳过（162 照跑）；授权 14 条定点修正；跑。
- 排练（`scripts/remote-kd-rehearsal.sh`，`evidence/task3-rehearsal*.log`）：生产库快照副本 + 运行镜像临时容器跑同一份 `kd_apply.py`：首跑暴露我的断言取段 bug（副本无害）→ 修后 **REHEARSAL=PASS**（apply / check / rollback / 回滚后 check=ISSUES 全如预期）。
- **生产 apply（`evidence/task3-apply.log`）APPLY=PASS**：备份 `/app/data/backups/knowledge-dist-backup-20260903T063616.json`（0600）→ 8 账号各一个 `BEGIN IMMEDIATE` 事务（upsert draft 保留 source_detail_hash + `_publish_knowledge_profile_locked`）→ 162 商品 version +1、JSON 一致、含标准 25 条、无 pending；跳过 4 行 / 非目标 2 行不变；rows 125→168、versions 175→337；FAQ/关键词/规则不变；integrity ok；3 商品 prompt 装配断言 PASS。14 条修正：chen overview「有效期12个月」→「永久有效」×5、chen FAQ 删 ×6、强子 pricing 优惠删 ×3。
- 回滚：VM `_rollback/knowledge-dist-20260903T1411+0800/` 内 `kd-apply.sh`（MODE=rollback BACKUP=上述 JSON，先 MODE=check）；有旧发布版的商品按 DAL 口径新版本重放旧内容并还原 draft/hash，备份时无行的 43 个商品删行与版本。
- 金丝雀：t+10 / t+30 见 `evidence/task3-canary-*.log`（标准：ai_fail=0、Traceback=0、回复长度中位不涨超 5 字，基线 16 / p90 25）。
- 金丝雀结果：t+9 ai_ok 39 / ai_fail 0 / Traceback 0 / 知识异常 0、回复长度中位 16（基线 16）、**ROLLBACK_CHECK=PASS**；t+30 ai_ok 151 / **ai_fail 0** / **Traceback 0** / 知识异常 0、回复长度中位 15 / p90 21（基线 16 / 25）。窗口内 8 条 ERROR 全为登录线小梅账号 Token 刷新失败（昨日今日全天既有）+ 登录态交接失败 RuntimeError ×5（14 点新现，交接门禁范畴），与本书无关（`evidence/task3-login-errors-context.log`）。

## 任务书 10 完成条件核对
1. 结果指标：目标商品 100% `published_version` +1 且含全部标准条目 ✅（162/162；4 个分叉商品按领导拍板跳过，不计入）；非目标商品（排除 10 + 跳过 4）、FAQ 176/547、关键词 43、规则 83 零变化 ✅；3 商品 prompt 装配含标准条目且无档案商品 pricing 段为空 ✅；30 分钟金丝雀 ai_fail=0、Traceback=0 ✅。
2. 守约束：无代码改动、无发版、迁移号 2026090201 不变 ✅；备份 `/app/data/backups/knowledge-dist-backup-20260903T063616.json`（0600）在位 ✅；`outputs/knowledge-dist-20260903T1411+0800/` 含 scripts/（7 脚本 + 合并器 + 临时测试副本）/ data/（标准档案 + SHA256SUMS）/ evidence/（12 日志 + verification-record.md）✅；PROGRESS.md 逐项更新 ✅；项目记忆 Current Stage/Handoff 同步 ✅。
3. 界限自查：只写两张档案表；标准档案不写 pricing；未用 `copy_ai_item_knowledge_draft_to_targets`；直充/会员/GIF 未动；日志无商品标题全文与买家数据；未 commit。超出原口径且已授权：14 条冲突定点修正、4 个分叉商品跳过、排练用了生产库快照副本（不写生产）。
4. 教训：① 把「疑似冲突」扫描的正则先在样本上看一眼再报数——「不支持」被当成「支持」差点把 134 报成真冲突；② 生产写入前用快照副本 + 临时容器跑同一份脚本的排练，一次就抓到了断言取段 bug（`index("当前商品专属规则")` 撞上更早出现的同词），值得成为数据写入任务的惯例；③ `_publish_knowledge_profile_locked` 是给调用方事务用的，配 `BEGIN IMMEDIATE` 即可做到「按账号一个事务」，不必绕 `publish_ai_item_knowledge` 的逐条 commit。

## 2026-09-12 买家额度事实记忆 Shadow 发布

- 本地候选已完成额度事实表达扩展、模型预算门控、多模态重答结构保持、legacy/v2 共用事实契约；全量 `pytest -q tests` **1467 passed / 341 subtests**，Ruff、py_compile、git diff check 均通过。
- 云生产 `app-a-cloud-app-a-1` 已从 `xianyu-ai-manager:reply-guard-rule-sync-20260910T114953-0800` 派生发布 `xianyu-ai-manager:quota-memory-20260912T201653-fix`；迁移 `2026090201` 不变，容器 healthy，回环与双公网 `/health/ready` 均 ready。
- 环境仅启用 `AI_REPLY_QUOTA_MEMORY_MODE=shadow` + 单个内部选定健康 AI 账号白名单；正式回复链路保持原行为。切换前 DB 备份 `pre-quota-memory-20260912T201043.db` integrity ok。
- 首轮 Shadow 暴露并修复 wrapper 接缝：生产 `prompt_v2=on` 时旧 wrapper 跳过 shadow；当前 quota shadow 可独立启用。修复后初始 5 分钟 Traceback=0、ERROR=0、AI 失败=0、心跳=42；目标账号尚无额度事实样本。
- 云端 30 分钟匿名观察器已启动，输出位于 release `_deploy/quota-memory-20260912T201653-fix/shadow-observation-30m.json`，完成后再决定正式 `on` 灰度。回滚脚本为同 release `_rollback/quota-memory-20260912T201653-fix/rollback.sh`，目标恢复原生产镜像与环境文件。
- 本地证据：`outputs/quota-memory-shadow-20260912T201043/`；完整硬化证据：`outputs/quota-memory-hardening-20260912T204500+0800/`。

## 2026-09-12 法国鱼账号额度记忆正式灰度

- 唯一匹配“法国鱼”账号且 AI 已启用；生产环境将 `AI_REPLY_QUOTA_MEMORY_MODE=on` 配合单账号白名单启用，其他账号仍保持 Shadow/原正式链路。
- 当前镜像保持 `xianyu-ai-manager:quota-memory-20260912T201653-fix`，迁移 `2026090201` 不变；切换后容器 healthy，回环与双公网 readiness 均 ready。
- 初始 2 分钟核验：Traceback=0、ERROR=0、AI 失败=0、心跳=63；未执行外部订单写操作。
- 2 小时匿名观察器已启动，结果写入云端 `_deploy/quota-memory-france-on-20260912T131519Z/observation-2h.json`；暂停条件为事实串线、额度重问重试仍出现、AI 失败/Traceback/客户可见禁词拦截增加。
- 回滚：`_rollback/quota-memory-france-on-20260912T131519Z/rollback.sh` 恢复灰度前 Shadow 环境；完整原生产回退沿前一层 `quota-memory-20260912T201653-fix` 回滚链。
- 本地证据：`outputs/quota-memory-france-on-20260912T131519Z/`。

# AI 会话状态系统：指定账号灰度（2026-09-13）

- 候选镜像 `xianyu-ai-manager:ai-reply-state-france-20260913-1630` 从生产基线 `shop-handoff-static-20260913-ui6` 派生，仅复制 `ai_reply_engine.py`、`XianyuAutoAsync.py`、`support_handoff.py`、`schema_migrations.py`；静态资源未复制。
- 迁移 `2026091301 → 2026091302`：`support_context` 增加 `active_intent/process_stage/buyer_facts/last_evidence/expires_at`，生产完整性通过；部署前迁移演练证据缺失。
- 指定账号灰度：订单闭环与额度事实记忆均开启；其余 10 个 AI 账号两项均关闭。`ai_reply_prompt_v2=on` 保持不变。
- 生产核验：容器 `healthy`、双公网 `/health/ready=ready`、迁移 `2026091302`、`DB_INTEGRITY=ok`、`TRACEBACK=0`、`ERROR=0`、心跳 124；未执行外部订单写操作。
- 首次部署脚本因遗漏 `docker exec -i` 产生空白白名单，期间买家影响待审计；已立即修正并 Recreate，最终白名单核验通过。以后容器 stdin 脚本统一使用 `docker exec -i`。
- 证据：`outputs/ai-reply-state-france-20260913T1630/evidence/verification-record.md`、`remote-deploy.log`、`canary-correction.log`；远端回滚检查 `ROLLBACK_CHECK=PASS`。
