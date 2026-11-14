# tools/faq_mining · FAQ 候选离线挖掘（任务书 6）

把近 30 天「买家问法 × 订单阶段 → 卖家人工标准答案」挖成候选清单（`faq_candidates.json` + `report.md`），
交后台人工审核（任务书 7/8 导入为 `draft`）后变成直答规则。**措辞是「选」人工原话，不是模型写的。**

## 硬约束
- 全程本机离线：向量化 `BAAI/bge-small-zh-v1.5`（sentence-transformers），聚类 scikit-learn；不调在线大模型。
- 生产只读：`export_conversations.py` 在容器内以 `sqlite3 ... ?mode=ro` 读，不写库、不拷整库。
- 私有数据只落 `/tmp/faq-mining/`（0600）：导出、配对、候选、报告都不进仓库 / outputs / 聊天。
- 6 位以上连续数字（订单号、手机号、卡密）在所有产物里一律替换为 `<num>`；`faq_candidates.json` 只允许
  `cookie_id` 字段本身是数字账号 id（任务书 7 按它导入），其余位置出现 6 位以上数字即视为泄漏（脚本自检，非 0 退出码 3）。
- 依赖装在独立 venv `/tmp/faq-mining/.venv`，不进项目 `.venv`、`requirements*.lock`。

## 安装
```bash
python3 -m venv /tmp/faq-mining/.venv
/tmp/faq-mining/.venv/bin/pip install -r tools/faq_mining/requirements.txt
```
模型：hf-mirror 的权重会 302 到 `us.aws.cdn.hf.co`（本机不可达），改从 ModelScope 同名仓库拉到本地目录，
并用 hf-mirror 的 LFS 指针（`raw/main/model.safetensors` 里的 `oid sha256`）核对权重哈希：
```bash
D=/tmp/faq-mining/model/bge-small-zh-v1.5; mkdir -p $D/1_Pooling
B=https://modelscope.cn/models/BAAI/bge-small-zh-v1.5/resolve/master
for f in config.json config_sentence_transformers.json modules.json sentence_bert_config.json \
         special_tokens_map.json tokenizer.json tokenizer_config.json vocab.txt model.safetensors; do curl -fsSL -o $D/$f $B/$f; done
curl -fsSL -o $D/1_Pooling/config.json $B/1_Pooling/config.json
curl -fsS https://hf-mirror.com/BAAI/bge-small-zh-v1.5/raw/main/model.safetensors   # oid sha256 应等于 shasum -a 256 $D/model.safetensors
```

## 三步
```bash
# 1) 容器内只读导出（写容器内临时文件 → docker cp → cat 回本机，避免 docker exec 直出 stdout 尾部截断）
docker exec -i -w /app app-a-cloud-app-a-1 python3 - --days 30 --out /tmp/faq-export.jsonl < tools/faq_mining/export_conversations.py
#    → /tmp/faq-mining/export.jsonl（chmod 600）；行数 ≥14,000、grep -c seller_human ≥2,671
# 2) 配对 / 清洗 / 阶段标注
/tmp/faq-mining/.venv/bin/python tools/faq_mining/mine_faq.py pair --export /tmp/faq-mining/export.jsonl --out /tmp/faq-mining/pairs.jsonl
#    grep -cE '[0-9]{6,}' /tmp/faq-mining/pairs.jsonl 必须为 0
# 3) 聚类 → 候选 + 报告
HF_HUB_OFFLINE=1 /tmp/faq-mining/.venv/bin/python tools/faq_mining/mine_faq.py cluster \
  --export /tmp/faq-mining/export.jsonl --model /tmp/faq-mining/model/bge-small-zh-v1.5 \
  --out /tmp/faq-mining/faq_candidates.json --report /tmp/faq-mining/report.md
```

## 规则（任务书拍板 + 实现口径）
- 问句 = `role∈{user,buyer}` 的买家消息；剔除非文本占位符（`[卡片消息]/[图片]/[语音]/[视频]`）、方括号系统事件、归一化后 ≤2 字。
- 答案 = 同一 chat 内该问句之后 **30 分钟**内第一条 `source='seller_human'`；<6 字或应答词（好的/嗯/在/ok/收到…）不算，
  且应答词不清空待答问题（真正的答案常紧随其后）。默认 `--pairing nearest`：一条答案只配它之前最近的一条问句
  （避免「你好在吗」类开场白抢走实质问题的答案）；`--pairing all` 为任务书字面规则（窗口内所有待答问句都配，数量多噪声大）。
- 阶段 = 问句 `order_id → orders.order_status → STAGE_STATUS_MAP`（本地复刻 `ai_reply_engine`），无 order_id 记 `presale`，查不到订单记 `unknown`。
- 聚类按账号进行：去重问句（含未配对的）→ bge 向量 → `AgglomerativeClustering(distance_threshold=0.35, metric='cosine', linkage='average')`；
  簇内问句出现次数 ≥3 才出候选；规范问句 = 离簇心最近者；`phrasings` = 簇内最常见 ≤8 条；
  `answers[阶段]` = 该阶段最常见的人工答案，`answers["*"]` = 全阶段最常见；无配对答案 → `answers={}`（报告标 `needs_answer`）。
- `intent` = 本地复刻 `detect_intent(version=2)` 词表。

## 输出结构（与任务书 7 的接缝，一字不改）
```json
{"generated_at":"…","source_window_days":30,"entries":[{"cookie_id":"…","item_id":"","question":"…","phrasings":["…"],
 "intent":"default","answers":{"presale":"…","shipped_in_use":"…","*":"…"},
 "evidence":{"question_count":12,"answer_count":3,"chat_count":9},"status":"draft","source":"mined"}]}
```

## 测试（合成样本，不含真实数据、不下载模型）
```bash
/tmp/faq-mining/.venv/bin/pytest -q tools/faq_mining/tests
```
