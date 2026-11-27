# xianyu-cad-intake

闲鱼监控台线上 `/app` 后端的基线副本（基线提交 `db39ffc` = 线上 `france-login-alert-20261001T025717Z`），在上面开发 CAD 代画商品的 AI 谈单：收需求、复述确认、转人工报价，AI 不报价、不接单、不承诺交期。功能说明、开关、发布与回退见 `docs/cad-quote-intake.md`；`docs/cad-quote-intake-task.md` 是历史任务书，不按它实现。

## 技术栈与运行

- Python 3.11，FastAPI，SQLite，单 worker（`WEB_CONCURRENCY=1` 是硬约束）。
- 谈单专项测试：`.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_cad_quote_intake.py`
- 全量测试：`.venv/bin/python -m pytest -q -p no:cacheprovider tests`。基线已有 39 个失败（与本功能无关），合并前比对失败名单，只许与基线相同。

## 边界

- 新逻辑放在 `services/cad_quote_intake.py`，现有文件只做接入所需的小改；不改数据库结构、不加迁移。
- 名单外商品的行为必须与原来一致；`AI_REPLY_QUOTE_INTAKE_ITEMS` 为空时所有路径不变。
- 改动了运行文件就要进 `release/make_bundle.sh` 的清单；脚本发现清单漏文件或工作区未提交会直接停下。
- 发给买家的话术都要过 `check_reply`；新增话术或门禁规则时补命中和放行两类测试。
- 本仓库没有远端；主仓库 `咸鱼监控台` 以分支 `live/cad-quote-intake-20261127` 收录本仓库历史。本仓库有新提交时，在主仓库 `git fetch /Users/mac/Projects/xianyu-cad-intake master:live/cad-quote-intake-20261127` 同步。

## 发布

打包 → 云主机 `gzh-tencent` 上 `release.py build`（断网冷启动）→ `qa_host.sh` 真模型试跑（数据库副本，不连闲鱼、不推送）→ `release.py apply`（备份、回滚包、一次重载、自动核对）。增减谈单商品只用回滚目录里的 `set_items.py`，不要手改 env。
