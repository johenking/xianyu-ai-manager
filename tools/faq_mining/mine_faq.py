"""FAQ 候选挖掘（任务书 6 任务 2/3）：配对 → 清洗 → 阶段标注 → 向量聚类 → 候选 JSON + 报告。

全程本机离线，不调在线模型；输入是 export_conversations.py 的 JSONL。两个子命令：

    mine_faq.py pair    --export /tmp/faq-mining/export.jsonl --out /tmp/faq-mining/pairs.jsonl
    mine_faq.py cluster --export /tmp/faq-mining/export.jsonl --pairs /tmp/faq-mining/pairs.jsonl \
                        --out /tmp/faq-mining/faq_candidates.json --report /tmp/faq-mining/report.md

拍板规则（任务书 6）：
- 问句 = role∈{user,buyer} 的买家消息；剔除非文本占位符、方括号系统事件、归一化后 ≤2 字。
- 答案 = 同一 chat 内该买家消息之后 30 分钟内第一条 source='seller_human'；<6 字或应答词不算。
  实现取「答案之前最近的一条买家问句」配对（见 PROGRESS.md 记录的理由：避免「在吗」类开场白抢走实质问题的答案）。
- 阶段 = 买家消息 order_id → orders.order_status → STAGE_STATUS_MAP（本地复刻）；无 order_id 记 presale。
- 6 位以上连续数字 → `<num>`；所有输出文件 chmod 600。
- 聚类：bge-small-zh-v1.5 向量 + AgglomerativeClustering(distance_threshold, cosine, average)；簇内问句 ≥3 才出候选。

输出结构（与任务书 7 的接缝，一字不改）：
{"generated_at","source_window_days":30,"entries":[{"cookie_id","item_id":"","question","phrasings":[…],"intent",
 "answers":{"<阶段>":"…","*":"…"},"evidence":{"question_count":n,"answer_count":n,"chat_count":n},"status":"draft","source":"mined"}]}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import string
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

# ---- 本地复刻 ai_reply_engine 的常量（工具不 import 项目代码，独立 venv 里跑）----
STAGE_STATUS_MAP = {
    'processing': 'ordered_unpaid',
    'pending_ship': 'paid_pending_ship',
    'shipped': 'shipped_in_use',
    'completed': 'completed',
    'refunding': 'aftersale',
    'refunded': 'aftersale',
    'refund_cancelled': 'shipped_in_use',
    'cancelled': 'closed',
}
NON_TEXT_PLACEHOLDERS = ('[卡片消息]', '[语音]', '[视频]', '[图片]')
SYSTEM_EVENTS = (
    '[我完成了评价]', '[我发起了退款申请]', '[退款成功钱款已原路退返]', '[未付款买家关闭了订单]',
    '[我已提交手机号]', '[超时未付款系统关闭了订单]', '[提醒不要直接转账]',
)
ACK_WORDS = {
    '好的', '好', '嗯', '嗯嗯', '在', '在的', 'ok', 'okk', '收到', '好滴', '好嘞', '行', '可以', '是的', '对',
    '不客气', '谢谢', '感谢', '稍等', '好的谢谢', '哦', '哦哦', '嗯好', '好哒', '嗯呢', '谢谢老板', '亲在的',
}
BUYER_ROLES = {'user', 'buyer'}
HUMAN_SOURCE = 'seller_human'
DEFAULT_WINDOW_MINUTES = 30
MIN_ANSWER_CHARS = 6
MIN_QUESTION_CHARS = 3
DIGIT_RE = re.compile(r'\d{6,}')
NUM_TOKEN = '<num>'

# detect_intent 词表复刻（v1 顺序 + v2 增补，与 ai_reply_engine.detect_intent(version=2) 一致）
INTENT_LEXICON = (
    ('aftersale', ('退款', '退货', '退钱', '售后', '投诉', '举报', '换货', '不想要', '申请退', '退了', '维权', '不好用想退')),
    ('shipping', ('发货', '发了吗', '什么时候发', '多久发', '没收到', '还没发', '没发', '发我', '到哪了', '怎么还没',
                  '进度', '几时发', '啥时候发', '什么时候到', '怎么发', '排队')),
    ('payment', ('付款', '付了', '已付', '支付', '拍下', '拍了', '怎么拍', '怎么买', '下单', '付不了', '支付失败', '怎么付', '付完')),
    ('price', ('便宜', '优惠', '刀', '降价', '包邮', '价格', '多少钱', '能少', '还能', '最低', '底价', '实诚价', '到100',
               '能到', '包个邮', '给个价', '什么价')),
    ('tech', ('怎么用', '参数', '坏了', '故障', '设置', '说明书', '功能', '用法', '教程', '驱动', '怎么兑换', '兑换', '激活',
              '怎么操作', '打不开', '用不了', '失效', '无效', '链接怎么', '怎么使用', '如何使用', '怎么弄', '怎么整')),
    ('tech', ('怎么操作', '怎么弄', '然后呢')),
    ('availability', ('还有吗', '有额度', '现在可以吗', '直接拍吗', '这个可以吗')),
)


# ---------------------------------------------------------------- 文本处理
def mask_numbers(text: str) -> str:
    """6 位以上连续数字一律替换为 <num>（订单号 / 手机号 / 卡密不得外泄）。"""
    return DIGIT_RE.sub(NUM_TOKEN, str(text or ''))


def normalize(text: str) -> str:
    """去空白与标点符号、小写；用于去重与匹配。"""
    text = mask_numbers(text).lower()
    out = []
    for ch in text:
        if ch.isspace():
            continue
        if unicodedata.category(ch).startswith(('P', 'S')) and ch not in '<>':
            continue
        out.append(ch)
    return ''.join(out)


def is_placeholder_or_event(text: str) -> bool:
    stripped = re.sub(r'\s+', '', str(text or ''))
    if not stripped:
        return True
    if stripped in SYSTEM_EVENTS:
        return True
    if re.fullmatch(r'(\[[^\[\]]{1,20}\])+', stripped):
        return True
    return False


def is_excluded_question(text: str) -> bool:
    if is_placeholder_or_event(text):
        return True
    return len(normalize(text)) < MIN_QUESTION_CHARS


def is_valid_answer(text: str) -> bool:
    if is_placeholder_or_event(text):
        return False
    norm = normalize(text)
    if norm in ACK_WORDS:
        return False
    return len(norm) >= MIN_ANSWER_CHARS


def detect_intent_local(text: str) -> str:
    lowered = str(text or '').lower()
    for intent, keywords in INTENT_LEXICON:
        if any(kw in lowered for kw in keywords):
            return intent
    return 'default'


def stage_for(order_id: Optional[str], orders: Dict[str, str]) -> str:
    order_id = str(order_id or '').strip()
    if not order_id:
        return 'presale'
    status = orders.get(order_id)
    if status is None:
        return 'unknown'
    return STAGE_STATUS_MAP.get(str(status).strip().lower(), 'unknown')


def parse_time(value: str) -> Optional[datetime]:
    value = str(value or '').strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S.%f'):
        try:
            return datetime.strptime(value[:26], fmt)
        except ValueError:
            continue
    return None


_HEX_TO_LETTERS = str.maketrans(string.digits, 'ghijklmnop')


def short_hash(value: str) -> str:
    """稳定掩码：sha256 前 10 位十六进制，数字位再映射成字母——避免掩码本身出现 6 位以上连续数字触发脱敏检查。"""
    return hashlib.sha256(str(value or '').encode('utf-8')).hexdigest()[:10].translate(_HEX_TO_LETTERS)


def write_private(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(text)
    os.chmod(path, 0o600)


# ---------------------------------------------------------------- 输入
def load_export(path: str) -> dict:
    conversations: List[dict] = []
    orders: Dict[str, str] = {}
    items: Dict[tuple, str] = {}
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            table = record.get('table')
            if table == 'ai_conversations':
                conversations.append(record)
            elif table == 'orders':
                orders[str(record.get('order_id') or '')] = str(record.get('order_status') or '')
            elif table == 'item_info':
                items[(record.get('cookie_id'), record.get('item_id'))] = record.get('title') or ''
    return {'conversations': conversations, 'orders': orders, 'items': items}


# ---------------------------------------------------------------- 任务 2：配对
def pair_conversations(conversations: Iterable[dict], orders: Dict[str, str],
                       window_minutes: int = DEFAULT_WINDOW_MINUTES, pairing: str = 'nearest') -> dict:
    """返回 {'questions': [...全部合格问句...], 'pairs': [...配对成功...], 'stats': {...}}。

    pairing='nearest'：一条有效人工答案只配「它之前最近的一条买家问句」（默认，精度优先）；
    pairing='all'：任务书字面规则——窗口内所有尚未得到答案的买家问句都配这条答案（数量多但噪声大）。
    问句记录：cookie_id / item_id / chat / question / question_norm / stage / created_at / answer(可无)。
    """
    if pairing not in {'nearest', 'all'}:
        raise ValueError(f'unknown pairing mode: {pairing}')
    stats = Counter()
    grouped: Dict[tuple, List[dict]] = defaultdict(list)
    for record in conversations:
        grouped[(record.get('cookie_id'), record.get('chat_id'))].append(record)

    questions: List[dict] = []
    pairs: List[dict] = []
    for (cookie_id, chat_id), records in grouped.items():
        records.sort(key=lambda r: (str(r.get('created_at') or ''), int(r.get('id') or 0)))
        pending: List[dict] = []
        for record in records:
            role = str(record.get('role') or '')
            source = str(record.get('source') or '')
            content = str(record.get('content') or '')
            created = parse_time(record.get('created_at'))
            if role in BUYER_ROLES and source != HUMAN_SOURCE:
                stats['buyer_messages'] += 1
                if is_placeholder_or_event(content):
                    stats['excluded_placeholder_or_event'] += 1
                    continue
                if len(normalize(content)) < MIN_QUESTION_CHARS:
                    stats['excluded_too_short'] += 1
                    continue
                question = {
                    'cookie_id': cookie_id,
                    'item_id': record.get('item_id') or '',
                    'chat': short_hash(chat_id),
                    'question': mask_numbers(content.strip()),
                    'question_norm': normalize(content),
                    'stage': stage_for(record.get('order_id'), orders),
                    'created_at': str(record.get('created_at') or ''),
                    '_time': created,
                }
                questions.append(question)
                pending.append(question)
                stats['questions_kept'] += 1
                continue
            if source == HUMAN_SOURCE or role == HUMAN_SOURCE:
                stats['human_replies'] += 1
                if not is_valid_answer(content):
                    # 「好的」「稍等」这类应答词不算答案，也不清空待答问题：真正的答案往往紧随其后。
                    stats['human_replies_rejected'] += 1
                    continue
                stats['human_replies_valid'] += 1

                def in_window(question: dict) -> bool:
                    return bool(question['_time'] and created and question['_time'] <= created
                                and (created - question['_time']).total_seconds() <= window_minutes * 60)

                if pairing == 'nearest':
                    candidates = [pending[-1]] if pending and in_window(pending[-1]) else []
                else:
                    candidates = [question for question in pending if in_window(question)]
                pending = []
                if not candidates:
                    stats['human_replies_unpaired'] += 1
                    continue
                answer = mask_numbers(content.strip())
                for candidate in candidates:
                    candidate['answer'] = answer
                    pairs.append({
                        'cookie_id': cookie_id,
                        'item_id': candidate['item_id'],
                        'chat': candidate['chat'],
                        'question': candidate['question'],
                        'question_norm': candidate['question_norm'],
                        'answer': answer,
                        'answer_norm': normalize(content),
                        'stage': candidate['stage'],
                        'asked_at': candidate['created_at'],
                        'reply_latency_s': int((created - candidate['_time']).total_seconds()),
                    })
                    stats['pairs'] += 1
    for question in questions:
        question.pop('_time', None)
    stage_distribution = Counter(pair['stage'] for pair in pairs)
    account_distribution = Counter(short_hash(pair['cookie_id']) for pair in pairs)
    return {
        'questions': questions,
        'pairs': pairs,
        'stats': {
            **{key: int(value) for key, value in sorted(stats.items())},
            'stage_distribution': dict(stage_distribution.most_common()),
            'pairs_per_account_masked': dict(account_distribution.most_common()),
        },
    }


def pair_record_for_export(pair: dict) -> dict:
    """pairs.jsonl 是给人看的中间产物：账号/商品都换成掩码，整行不得再出现 6 位以上数字。"""
    return {
        'account': 'account_' + short_hash(pair['cookie_id']),
        'item': 'item_' + short_hash(pair['item_id']) if pair['item_id'] else '',
        'chat': pair['chat'],
        'question': pair['question'],
        'question_norm': pair['question_norm'],
        'answer': pair['answer'],
        'answer_norm': pair['answer_norm'],
        'stage': pair['stage'],
        'asked_at': pair['asked_at'],
        'reply_latency_s': pair['reply_latency_s'],
    }


def run_pair(args) -> int:
    data = load_export(args.export)
    result = pair_conversations(data['conversations'], data['orders'], args.window_minutes, args.pairing)
    lines = [json.dumps(pair_record_for_export(pair), ensure_ascii=False) for pair in result['pairs']]
    write_private(args.out, '\n'.join(lines) + ('\n' if lines else ''))
    leaked = sum(1 for line in lines if DIGIT_RE.search(line))
    stats = {**result['stats'], 'pairing': args.pairing, 'out': args.out, 'digits6plus_lines': leaked}
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if leaked:
        print('ERROR: pairs.jsonl 含 6 位以上连续数字，脱敏失败', file=sys.stderr)
        return 3
    return 0


# ---------------------------------------------------------------- 任务 3：聚类
def default_embedder(model_name: str) -> Callable[[Sequence[str]], Any]:
    """bge-small-zh 向量化（归一化）；模型经 HF_ENDPOINT（hf-mirror）下载到本机缓存。"""
    from sentence_transformers import SentenceTransformer  # 延迟导入：测试用假向量器，不需要 torch

    model = SentenceTransformer(model_name)

    def embed(texts: Sequence[str]):
        return model.encode(list(texts), batch_size=64, normalize_embeddings=True, show_progress_bar=False)

    return embed


def _cluster_labels(embeddings, threshold: float) -> List[int]:
    if len(embeddings) == 1:
        return [0]
    from sklearn.cluster import AgglomerativeClustering

    model = AgglomerativeClustering(
        n_clusters=None, distance_threshold=threshold, metric='cosine', linkage='average',
    )
    return [int(label) for label in model.fit_predict(embeddings)]


def build_entries(questions: List[dict], pairs: List[dict], embed_fn: Callable[[Sequence[str]], Any],
                  threshold: float = 0.35, min_cluster: int = 3, max_phrasings: int = 8) -> dict:
    """按账号聚类全部去重问句（含未配对的），产出候选 entries 与报告用的簇明细。"""
    import numpy as np

    by_account: Dict[str, List[dict]] = defaultdict(list)
    for question in questions:
        by_account[question['cookie_id']].append(question)
    pairs_by_norm: Dict[tuple, List[dict]] = defaultdict(list)
    for pair in pairs:
        pairs_by_norm[(pair['cookie_id'], pair['question_norm'])].append(pair)

    entries: List[dict] = []
    clusters_detail: List[dict] = []
    coverage = {'covered_occurrences': 0, 'total_occurrences': len(questions)}
    for cookie_id, account_questions in by_account.items():
        surface_by_norm: Dict[str, Counter] = defaultdict(Counter)
        chats_by_norm: Dict[str, set] = defaultdict(set)
        stage_by_norm: Dict[str, Counter] = defaultdict(Counter)
        for question in account_questions:
            surface_by_norm[question['question_norm']][question['question']] += 1
            chats_by_norm[question['question_norm']].add(question['chat'])
            stage_by_norm[question['question_norm']][question['stage']] += 1
        norms = list(surface_by_norm)
        surfaces = [surface_by_norm[norm].most_common(1)[0][0] for norm in norms]
        embeddings = np.asarray(embed_fn(surfaces), dtype=float)
        labels = _cluster_labels(embeddings, threshold)
        members_by_label: Dict[int, List[int]] = defaultdict(list)
        for index, label in enumerate(labels):
            members_by_label[label].append(index)

        for label, member_indexes in members_by_label.items():
            occurrences = sum(sum(surface_by_norm[norms[i]].values()) for i in member_indexes)
            chats = set().union(*(chats_by_norm[norms[i]] for i in member_indexes))
            stages = Counter()
            for i in member_indexes:
                stages.update(stage_by_norm[norms[i]])
            if occurrences < min_cluster:
                continue
            centroid = embeddings[member_indexes].mean(axis=0)
            centroid_norm = np.linalg.norm(centroid) or 1.0
            sims = [(float(np.dot(embeddings[i], centroid) / (centroid_norm * (np.linalg.norm(embeddings[i]) or 1.0))), i)
                    for i in member_indexes]
            canonical_index = max(sims, key=lambda pair: (pair[0], sum(surface_by_norm[norms[pair[1]]].values())))[1]
            canonical = surfaces[canonical_index]
            phrasing_counter: Counter = Counter()
            for i in member_indexes:
                phrasing_counter.update(surface_by_norm[norms[i]])
            phrasings = [text for text, _ in phrasing_counter.most_common(max_phrasings)]

            cluster_pairs: List[dict] = []
            for i in member_indexes:
                cluster_pairs.extend(pairs_by_norm.get((cookie_id, norms[i]), []))
            answers = _select_answers(cluster_pairs)
            entry = {
                'cookie_id': cookie_id,
                'item_id': '',
                'question': mask_numbers(canonical),
                'phrasings': [mask_numbers(text) for text in phrasings],
                'intent': detect_intent_local(canonical),
                'answers': answers,
                'evidence': {
                    'question_count': int(occurrences),
                    'answer_count': int(len(cluster_pairs)),
                    'chat_count': int(len(chats)),
                },
                'status': 'draft',
                'source': 'mined',
            }
            entries.append(entry)
            coverage['covered_occurrences'] += occurrences
            clusters_detail.append({
                'cookie_masked': 'account_' + short_hash(cookie_id),
                'question': entry['question'],
                'phrasing_variants': len(phrasing_counter),
                'question_count': int(occurrences),
                'chat_count': int(len(chats)),
                'answer_count': int(len(cluster_pairs)),
                'stages': dict(stages.most_common()),
                'has_answer': bool(answers),
                'intent': entry['intent'],
            })
    entries.sort(key=lambda entry: (-entry['evidence']['question_count'], entry['cookie_id'], entry['question']))
    clusters_detail.sort(key=lambda detail: -detail['question_count'])
    return {'entries': entries, 'clusters': clusters_detail, 'coverage': coverage}


def _select_answers(cluster_pairs: List[dict]) -> Dict[str, str]:
    """按阶段取最常见的人工答案；'*' 为全部阶段合并后最常见者。无配对 → 空 dict（报告标 needs_answer）。"""
    if not cluster_pairs:
        return {}
    answers: Dict[str, str] = {}
    by_stage: Dict[str, List[dict]] = defaultdict(list)
    for pair in cluster_pairs:
        by_stage[pair['stage']].append(pair)
    for stage, stage_pairs in by_stage.items():
        answers[stage] = _most_common_answer(stage_pairs)
    answers['*'] = _most_common_answer(cluster_pairs)
    return answers


def _most_common_answer(stage_pairs: List[dict]) -> str:
    norm_counter = Counter(pair['answer_norm'] for pair in stage_pairs)
    best_norm = norm_counter.most_common(1)[0][0]
    surface_counter = Counter(pair['answer'] for pair in stage_pairs if pair['answer_norm'] == best_norm)
    return mask_numbers(surface_counter.most_common(1)[0][0])


def render_report(result: dict, pair_stats: dict, threshold: float, min_cluster: int, window_days: int) -> str:
    entries = result['entries']
    clusters = result['clusters']
    coverage = result['coverage']
    covered = coverage['covered_occurrences']
    total = coverage['total_occurrences'] or 1
    with_answer = [c for c in clusters if c['has_answer']]
    lines = [
        '# FAQ 候选挖掘报告（任务书 6）',
        '',
        f'- 生成时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}；数据窗口：近 {window_days} 天；全程本机离线（bge-small-zh-v1.5 + Agglomerative）',
        f'- 聚类参数：distance_threshold={threshold}（cosine/average），成簇门槛：簇内问句 ≥{min_cluster} 条',
        f'- 买家消息 {pair_stats.get("buyer_messages", 0)} 条 → 剔除占位符/系统事件 {pair_stats.get("excluded_placeholder_or_event", 0)}、'
        f'≤2 字 {pair_stats.get("excluded_too_short", 0)} → 合格问句 {pair_stats.get("questions_kept", 0)} 条',
        f'- 人工回复 {pair_stats.get("human_replies", 0)} 条 → 有效 {pair_stats.get("human_replies_valid", 0)}（<6 字/应答词剔除 '
        f'{pair_stats.get("human_replies_rejected", 0)}）→ 30 分钟窗口内配对 {pair_stats.get("pairs", 0)} 对',
        f'- 候选 {len(entries)} 条（带人工答案 {len(with_answer)}，需补答案 needs_answer {len(entries) - len(with_answer)}）',
        f'- **覆盖率**：候选簇覆盖合格买家问句 {covered}/{total} = {covered / total:.1%}（按问句出现次数计，非占位买家问句）',
        '',
        '## 配对阶段分布',
        '',
    ]
    for stage, count in (pair_stats.get('stage_distribution') or {}).items():
        lines.append(f'- {stage}：{count}')
    lines += ['', '## 候选清单（按问句次数降序）', '',
              '| # | 账号 | 规范问句 | 问法数 | 问句次数 | 会话数 | 答案数 | 阶段分布 | intent | 状态 |',
              '|---|------|----------|--------|----------|--------|--------|----------|--------|------|']
    for index, cluster in enumerate(clusters, start=1):
        stages = ' / '.join(f'{k}:{v}' for k, v in cluster['stages'].items())
        status = '有答案' if cluster['has_answer'] else 'needs_answer'
        question_cell = mask_numbers(cluster['question']).replace('|', '\\|').replace('\n', ' ')
        lines.append(
            f"| {index} | {cluster['cookie_masked']} | {question_cell} | "
            f"{cluster['phrasing_variants']} | {cluster['question_count']} | {cluster['chat_count']} | {cluster['answer_count']} | "
            f"{stages} | {cluster['intent']} | {status} |"
        )
    needs = [c for c in clusters if not c['has_answer']]
    lines += ['', f'## 高频无答案（needs_answer，{len(needs)} 条）', '']
    for cluster in needs:
        lines.append(f"- {cluster['cookie_masked']} · {mask_numbers(cluster['question'])}（{cluster['question_count']} 次 / {cluster['chat_count']} 会话）")
    lines += ['', '## 说明', '',
              '- 答案是「选」人工原话（同簇同阶段最常见的一条），不是模型写的；措辞润色留给后台人工审核。',
              '- 阶段 = 买家消息 order_id → orders.order_status → STAGE_STATUS_MAP；无 order_id 记 presale。',
              '- 6 位以上连续数字已替换为 <num>；本报告与 JSON 只落 /tmp/faq-mining/（0600）。']
    return '\n'.join(lines) + '\n'


def digits_outside_cookie_id(payload: dict) -> int:
    """候选 JSON 的脱敏检查：cookie_id 字段是任务书 7 按账号导入的键（本身就是数字账号 id），
    其余任何位置出现 6 位以上连续数字都算泄漏。"""
    scrubbed = json.loads(json.dumps(payload, ensure_ascii=False))
    for entry in scrubbed.get('entries', []):
        entry['cookie_id'] = ''
    return len(DIGIT_RE.findall(json.dumps(scrubbed, ensure_ascii=False)))


def run_cluster(args) -> int:
    data = load_export(args.export)
    paired = pair_conversations(data['conversations'], data['orders'], args.window_minutes, args.pairing)
    embed_fn = default_embedder(args.model)
    result = build_entries(paired['questions'], paired['pairs'], embed_fn, args.threshold, args.min_cluster)
    payload = {
        'generated_at': datetime.now().strftime('%Y-%m-%dT%H:%M:%S'),
        'source_window_days': args.window_days,
        'entries': result['entries'],
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    write_private(args.out, text + '\n')
    report = render_report(result, paired['stats'], args.threshold, args.min_cluster, args.window_days)
    write_private(args.report, report)
    with_answer = sum(1 for entry in result['entries'] if entry['answers'])
    summary = {
        'entries': len(result['entries']),
        'with_answers': with_answer,
        'needs_answer': len(result['entries']) - with_answer,
        'min_question_count': min((e['evidence']['question_count'] for e in result['entries']), default=0),
        'coverage': result['coverage'],
        'pairs_used': len(paired['pairs']),
        'pairing': args.pairing,
        'digits6plus_outside_cookie_id': digits_outside_cookie_id(payload),
        'digits6plus_in_report': len(DIGIT_RE.findall(report)),
        'out': args.out,
        'report': args.report,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary['digits6plus_outside_cookie_id'] == 0 and summary['digits6plus_in_report'] == 0 else 3


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='FAQ 候选挖掘（离线）')
    sub = parser.add_subparsers(dest='command', required=True)
    pair = sub.add_parser('pair', help='配对、清洗、阶段标注 → pairs.jsonl')
    pair.add_argument('--export', required=True)
    pair.add_argument('--out', default='/tmp/faq-mining/pairs.jsonl')
    pair.add_argument('--window-minutes', type=int, default=DEFAULT_WINDOW_MINUTES)
    pair.add_argument('--pairing', choices=('nearest', 'all'), default='nearest')
    pair.set_defaults(func=run_pair)
    cluster = sub.add_parser('cluster', help='向量聚类 → faq_candidates.json + report.md（配对在内存里按同样规则重算）')
    cluster.add_argument('--export', required=True)
    cluster.add_argument('--out', default='/tmp/faq-mining/faq_candidates.json')
    cluster.add_argument('--report', default='/tmp/faq-mining/report.md')
    cluster.add_argument('--model', default='BAAI/bge-small-zh-v1.5')
    cluster.add_argument('--threshold', type=float, default=0.35)
    cluster.add_argument('--min-cluster', type=int, default=3)
    cluster.add_argument('--window-minutes', type=int, default=DEFAULT_WINDOW_MINUTES)
    cluster.add_argument('--pairing', choices=('nearest', 'all'), default='nearest')
    cluster.add_argument('--window-days', type=int, default=30)
    cluster.set_defaults(func=run_cluster)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    raise SystemExit(main())
