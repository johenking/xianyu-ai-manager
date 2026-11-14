#!/usr/bin/env python3
"""只读、脱敏的 AI 回复质量审计。

输出只包含计数、意图、来源、长度和匿名标记，不打印聊天原文、订单号、账号或地址。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


FIXED_MULTI = '你这边有多个订单，请提供订单编号，我帮你核对。'
ORDER_TERMS = ('订单', '订单号', '订单编号', '发货', '物流', '快递', '配送', '付款', '支付', '退款', '售后')
QUESTION_TERMS = ('怎么', '哪里', '多少', '能不能', '可以', '还有', '多久', '收到', '为什么')
BANNED_RE = re.compile(r'gpt|chatgpt|openai', re.IGNORECASE)
ORDER_ID_RE = re.compile(r'(?<!\d)\d{12,24}(?!\d)')


def _category(text: str) -> str:
    if re.search(r'多少钱|价格|便宜|优惠|折扣', text):
        return 'price'
    if re.search(r'能不能|可以吗|有没有|还有吗|能拍|可不可以', text):
        return 'availability'
    if re.search(r'怎么|哪里|操作|使用|教程', text):
        return 'tech'
    if re.search(r'付款|支付|下单|拍下', text):
        return 'payment'
    if re.search(r'发货|物流|快递|配送|多久|到了|收到', text):
        return 'shipping'
    if re.search(r'退款|售后|换|退货|补发', text):
        return 'aftersale'
    return 'default'


def _reply_class(text: str) -> str:
    if text.startswith(FIXED_MULTI):
        return 'multiple_order_clarify'
    if '人工' in text:
        return 'handoff'
    if '稍等' in text or '请耐心' in text:
        return 'wait'
    return 'text'


def audit(db_path: str, since_hours: int) -> dict:
    uri = f'file:{Path(db_path).resolve()}?mode=ro'
    conn = sqlite3.connect(uri, uri=True, timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    since = f'-{max(1, int(since_hours))} hours'
    rows = conn.execute(
        """SELECT id,cookie_id,chat_id,role,content,intent,order_id,source,delivery_state,created_at
           FROM ai_conversations
           WHERE created_at >= datetime('now', ?)
           ORDER BY cookie_id,chat_id,created_at,id""",
        (since,),
    ).fetchall()

    role_source = Counter()
    intents = Counter()
    fixed_intents = Counter()
    reply_classes = Counter()
    lengths = []
    flags = Counter()
    chats = defaultdict(list)
    for row in rows:
        text = str(row['content'] or '')
        role = str(row['role'] or '')
        if role == 'assistant':
            reply_classes[_reply_class(text)] += 1
            lengths.append(len(text))
            if BANNED_RE.search(text):
                flags['banned_terms_in_record'] += 1
            if text.startswith(FIXED_MULTI):
                fixed_intents[str(row['intent'] or 'none')] += 1
        role_source[(role, str(row['source'] or 'none'), str(row['delivery_state'] or 'none'))] += 1
        intents[(role, str(row['intent'] or 'none'))] += 1
        chats[(str(row['cookie_id']), str(row['chat_id']))].append(row)

    followups = Counter()
    pairs = Counter()
    assistant_chat_count = 0
    for values in chats.values():
        if any(row['role'] == 'assistant' for row in values):
            assistant_chat_count += 1
        for index, row in enumerate(values):
            if row['role'] not in {'user', 'buyer'}:
                continue
            for next_row in values[index + 1:]:
                if next_row['role'] == 'assistant':
                    buyer_text = str(row['content'] or '')
                    reply_text = str(next_row['content'] or '')
                    buyer_cat = _category(buyer_text)
                    reply_cat = _reply_class(reply_text)
                    pairs[(buyer_cat, reply_cat)] += 1
                    if reply_cat == 'multiple_order_clarify':
                        followups['buyer_to_multiple_order_reply'] += 1
                        if ORDER_ID_RE.search(buyer_text):
                            followups['order_id_in_buyer_before_reply'] += 1
                    if reply_cat in {'multiple_order_clarify', 'wait'} and buyer_cat not in {'shipping', 'aftersale'}:
                        followups['suspected_non_order_to_order_reply'] += 1
                    break

        for index, row in enumerate(values):
            if row['role'] != 'assistant' or not str(row['content'] or '').startswith(FIXED_MULTI):
                continue
            for next_row in values[index + 1:]:
                if next_row['role'] in {'user', 'buyer'}:
                    delta = 0.0
                    try:
                        left = datetime.fromisoformat(str(row['created_at']).replace(' ', 'T'))
                        right = datetime.fromisoformat(str(next_row['created_at']).replace(' ', 'T'))
                        delta = (right - left).total_seconds()
                    except (TypeError, ValueError):
                        pass
                    if 0 <= delta <= 600:
                        followups['clarification_followup_within_10m'] += 1
                        if ORDER_ID_RE.search(str(next_row['content'] or '')):
                            followups['clarification_followup_order_id'] += 1
                    break

    repeat_chats = 0
    for values in chats.values():
        replies = [str(row['content'] or '') for row in values if row['role'] == 'assistant']
        if len(replies) >= 2 and len(set(replies)) < len(replies):
            repeat_chats += 1

    def percentile(values: list[int], ratio: float) -> int:
        if not values:
            return 0
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, max(0, int(len(ordered) * ratio) - 1))]

    columns = {str(row[1]) for row in conn.execute('PRAGMA table_info(orders)')}
    order_id_count = sum(
        1 for row in rows
        if row['order_id'] is not None and str(row['order_id']).strip()
    )
    result = {
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'window_hours': max(1, int(since_hours)),
        'row_count': len(rows),
        'chat_count': len(chats),
        'assistant_chat_count': assistant_chat_count,
        'role_source_delivery': [
            {'role': key[0], 'source': key[1], 'delivery_state': key[2], 'count': value}
            for key, value in sorted(role_source.items())
        ],
        'intent_counts': [
            {'role': key[0], 'intent': key[1], 'count': value}
            for key, value in sorted(intents.items())
        ],
        'fixed_multiple_order_by_intent': dict(fixed_intents),
        'reply_classes': dict(reply_classes),
        'reply_length': {
            'min': min(lengths or [0]),
            'max': max(lengths or [0]),
            'median': percentile(lengths, 0.5),
            'p90': percentile(lengths, 0.9),
        },
        'flags': dict(flags),
        'followup_flags': dict(followups),
        'repeat_reply_chats': repeat_chats,
        'persisted_order_id_records': order_id_count,
        'orders_table_has_status_sync_fields': {
            'status_synced_at': 'status_synced_at' in columns,
            'status_source': 'status_source' in columns,
        },
        'pair_classes': [
            {'buyer_category': key[0], 'reply_category': key[1], 'count': value}
            for key, value in sorted(pairs.items())
        ],
    }
    conn.close()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description='Run a redacted read-only AI reply audit.')
    parser.add_argument('--db', default=os.getenv('DB_PATH', 'data/xianyu_data.db'))
    parser.add_argument('--since-hours', type=int, default=24 * 7)
    parser.add_argument('--source', help='Optional source file; only its SHA-256 is emitted.')
    args = parser.parse_args()
    result = audit(args.db, args.since_hours)
    if args.source:
        result['source_sha256'] = hashlib.sha256(Path(args.source).read_bytes()).hexdigest()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
