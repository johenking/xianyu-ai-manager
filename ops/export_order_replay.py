"""Export bounded, de-identified conversation chains with stdlib-only read access.

Current order snapshots are evidence, not historical expected answers.
Review labels remain null until a reviewer supplies them.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path


def alias(kind, value):
    return kind + '_' + hashlib.sha256(str(value or '').encode()).hexdigest()[:12]


def redact(text, identifiers=()):
    text = str(text or '')
    for value in sorted(set(str(v) for v in identifiers if v), key=len, reverse=True):
        text = text.replace(value, alias('REF', value))
    for pattern, replacement in [
        (r'https?://[^\s<>]+', '<URL>'),
        (r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '<EMAIL>'),
        (r'(?<!\d)\d{7,}(?!\d)', '<NUMBER>'),
        (r'(?i)(?:sk-|bearer\s+)[A-Za-z0-9_./+=-]+', '<SECRET>'),
        (r'(?:卡密|兑换码|验证码|密码)\s*[:：]\s*\S+', '<CODE>'),
    ]:
        text = re.sub(pattern, replacement, text)
    if re.search(r'收货地址|身份证|收件人|联系人|电话[:：]|姓名[:：]', text):
        return '<CONTACT_MESSAGE>'
    return text[:1200]


def export(db_path, limit=60):
    con = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True, timeout=8)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA query_only=ON')
    rows = con.execute(
        "SELECT * FROM ai_conversations WHERE role IN ('user','buyer') "
        "AND created_at>=datetime('now','-30 days') ORDER BY id DESC LIMIT 2000"
    ).fetchall()
    buckets = defaultdict(list)
    seen = set()
    try:
        for r in rows:
            text = str(r['content'] or '').strip()
            key = (r['cookie_id'], r['chat_id'], r['item_id'], text)
            if not text or len(text)>300 or key in seen or re.fullmatch(r'\[[^]]+\]', text):
                continue
            seen.add(key)
            order_rows = con.execute(
                "SELECT order_id,order_status,status_synced_at,status_source,created_at,"
                "spec_name,spec_value FROM orders WHERE cookie_id=? AND item_id=? AND buyer_id=? "
                "AND (chat_id=? OR chat_id='' OR chat_id IS NULL) ORDER BY order_id LIMIT 30",
                (r['cookie_id'], r['item_id'], r['user_id'], r['chat_id']),
            ).fetchall()
            terms = bool(re.search(r'订单|发货|付款|退款|没收到|进度|查好|什么时候', text))
            kind = ('sequence' if re.fullmatch(r'(?:第)?[1-5](?:个|号|笔)?', text) else
                    'tail' if re.fullmatch(r'(?:尾号\s*)?\d{4,6}', text) else
                    'full_order' if re.search(r'\d{12,24}', text) else
                    'multiple_order_query' if len(order_rows)>1 and terms else
                    'multiple_general' if len(order_rows)>1 else
                    'single_order' if len(order_rows)==1 else 'no_order')
            # Bound per-bucket storage; keep short selection messages excluded by the old sampler.
            if len(buckets[kind]) < limit:
                buckets[kind].append((r, order_rows))
        selected = []
        while len(selected)<limit and any(buckets.values()):
            for kind in sorted(buckets):
                if buckets[kind] and len(selected)<limit:
                    selected.append((kind, *buckets[kind].pop(0)))
        result = []
        for kind, r, orders in selected:
            ids = [r[k] for k in ('cookie_id','chat_id','user_id','item_id')]
            ids += [o['order_id'] for o in orders]
            history = con.execute(
                "SELECT role,content,order_id,source,delivery_state FROM ai_conversations "
                "WHERE cookie_id=? AND chat_id=? AND item_id=? AND id<? ORDER BY id DESC LIMIT 12",
                (r['cookie_id'], r['chat_id'], r['item_id'], r['id']),
            ).fetchall()
            following = con.execute(
                "SELECT role,content,source,delivery_state FROM ai_conversations "
                "WHERE cookie_id=? AND chat_id=? AND item_id=? AND id>? ORDER BY id LIMIT 1",
                (r['cookie_id'], r['chat_id'], r['item_id'], r['id']),
            ).fetchone()
            observed = None
            if following and following['role'] in ('assistant','assistant_generated'):
                observed = {'text': redact(following['content'], ids),
                            'source': following['source'], 'delivery_state': following['delivery_state'],
                            'confirmed_sent': following['delivery_state']=='succeeded'}
            result.append({
                'case_id': alias('CASE', r['id']), 'category': kind,
                'account_ref': alias('ACCOUNT', r['cookie_id']),
                'message': redact(r['content'], ids),
                'context_before': [{'role':h['role'], 'text':redact(h['content'], ids),
                                    'source':h['source'], 'delivery_state':h['delivery_state']}
                                   for h in reversed(history)],
                'order_snapshot_now': [{'order_ref':alias('REF',o['order_id']),
                                        'status':o['order_status'], 'synced_at':o['status_synced_at'],
                                        'source':o['status_source'],
                                        'spec':redact(str(o['spec_name'] or '')+' '+str(o['spec_value'] or ''),ids)}
                                       for o in orders],
                'observed_reply': observed, 'historical_order_state_verified': False,
                'expected': None, 'relevance_score': None, 'review_state':'pending',
            })
        return result
    finally:
        con.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--db', default='/app/data/xianyu_data.db')
    parser.add_argument('--limit', type=int, default=60)
    parser.add_argument('--out', required=True)
    args=parser.parse_args()
    records=export(args.db, max(1,min(args.limit,60)))
    path=Path(args.out)
    path.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as stream:
        for record in records: stream.write(json.dumps(record,ensure_ascii=False)+'\n')
    print(json.dumps({'count':len(records),'categories':dict(Counter(r['category'] for r in records)),
                      'reviewed':0,'relevance_pass':None,'canary_ready':False}))


if __name__=='__main__':
    main()
