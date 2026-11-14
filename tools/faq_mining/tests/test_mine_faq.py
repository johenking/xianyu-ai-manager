"""tools/faq_mining/mine_faq.py 的合成样本测试（任务书 6 任务 3）。

只用虚构对话，不含任何真实买家/卖家数据；聚类用字符二元组假向量器，不下载模型、不依赖 torch。
运行：/tmp/faq-mining/.venv/bin/pytest -q tools/faq_mining/tests
"""

import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mine_faq  # noqa: E402

T0 = datetime(2026, 9, 1, 10, 0, 0)
# 合成的长数字（拼接生成，避免仓库里出现任何形似真实订单号/手机号的连续数字字面量）
FAKE_PHONE = '138' + '0000' + '0000'          # 11 位
FAKE_ORDER = '9' + '0' * 17 + '1'             # 19 位


def _ts(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M:%S')


def _msg(rid, chat, role, content, minutes, order_id='', source=None, cookie='acct-A'):
    if source is None:
        source = 'seller_human' if role == 'seller_human' else ('buyer' if role in ('user', 'buyer') else 'assistant_generated')
    return {
        'table': 'ai_conversations', 'id': rid, 'cookie_id': cookie, 'chat_id': chat, 'item_id': 'item-1',
        'role': role, 'source': source, 'content': content, 'intent': 'default',
        'order_id': order_id, 'created_at': _ts(minutes),
    }


def bigram_embedder(texts):
    """确定性假向量：字符二元组哈希到 256 维再归一化；相近字符串余弦距离小。"""
    vectors = []
    for text in texts:
        vec = np.zeros(256)
        norm = mine_faq.normalize(text) or text
        grams = [norm[i:i + 2] for i in range(max(1, len(norm) - 1))]
        for gram in grams:
            vec[hash(gram) % 256] += 1.0
        vectors.append(vec / (np.linalg.norm(vec) or 1.0))
    return np.asarray(vectors)


class TestPairingWindow:
    def test_answer_within_30_minutes_pairs_with_nearest_question(self):
        records = [
            _msg(1, 'c1', 'user', '你好在吗老板', 0),
            _msg(2, 'c1', 'user', '这个怎么用啊', 1),
            _msg(3, 'c1', 'seller_human', '拍下后按聊天记录里的步骤操作就行', 5),
        ]
        result = mine_faq.pair_conversations(records, {})
        assert len(result['pairs']) == 1
        assert result['pairs'][0]['question'] == '这个怎么用啊'
        assert result['pairs'][0]['reply_latency_s'] == 4 * 60
        assert result['stats']['questions_kept'] == 2

    def test_answer_after_30_minutes_is_not_paired(self):
        records = [
            _msg(1, 'c1', 'user', '这个怎么用啊', 0),
            _msg(2, 'c1', 'seller_human', '拍下后按聊天记录里的步骤操作就行', 31),
        ]
        result = mine_faq.pair_conversations(records, {})
        assert result['pairs'] == []
        assert result['stats']['human_replies_unpaired'] == 1

    def test_pairing_all_mode_pairs_every_pending_question_in_window(self):
        records = [
            _msg(1, 'c1', 'user', '你好在吗老板', 0),
            _msg(2, 'c1', 'user', '这个怎么用啊', 1),
            _msg(3, 'c1', 'seller_human', '拍下后按聊天记录里的步骤操作就行', 5),
        ]
        result = mine_faq.pair_conversations(records, {}, pairing='all')
        assert sorted(pair['question'] for pair in result['pairs']) == ['你好在吗老板', '这个怎么用啊']


class TestAnswerAndQuestionFilters:
    def test_ack_words_and_short_replies_are_not_answers_but_do_not_block_real_answer(self):
        records = [
            _msg(1, 'c1', 'user', '这个怎么用啊', 0),
            _msg(2, 'c1', 'seller_human', '好的', 1),
            _msg(3, 'c1', 'seller_human', '稍等', 2),
            _msg(4, 'c1', 'seller_human', '拍下后按聊天记录里的步骤操作就行', 3),
        ]
        result = mine_faq.pair_conversations(records, {})
        assert result['stats']['human_replies_rejected'] == 2
        assert len(result['pairs']) == 1
        assert result['pairs'][0]['answer'].startswith('拍下后')
        assert not mine_faq.is_valid_answer('可以的')  # <6 字
        assert not mine_faq.is_valid_answer('收到')

    def test_placeholders_system_events_and_short_questions_are_excluded(self):
        records = [
            _msg(1, 'c1', 'user', '[图片]', 0),
            _msg(2, 'c1', 'user', '[卡片消息]', 1),
            _msg(3, 'c1', 'user', '[我完成了评价]', 2),
            _msg(4, 'c1', 'user', '在吗', 3),
            _msg(5, 'c1', 'user', '？？', 4),
            _msg(6, 'c1', 'user', '这个怎么用啊', 5),
        ]
        result = mine_faq.pair_conversations(records, {})
        assert result['stats']['excluded_placeholder_or_event'] == 3
        assert result['stats']['excluded_too_short'] == 2
        assert [q['question'] for q in result['questions']] == ['这个怎么用啊']


class TestMaskingAndStage:
    def test_six_plus_digit_runs_are_masked_everywhere(self):
        records = [
            _msg(1, 'c1', 'user', f'我的手机号{FAKE_PHONE}发我一下怎么用', 0, order_id=FAKE_ORDER),
            _msg(2, 'c1', 'seller_human', f'订单{FAKE_ORDER}已经发货了，请查看聊天记录', 2),
        ]
        result = mine_faq.pair_conversations(records, {FAKE_ORDER: 'shipped'})
        pair = result['pairs'][0]
        assert pair['question'] == '我的手机号<num>发我一下怎么用'
        assert pair['answer'] == '订单<num>已经发货了，请查看聊天记录'
        assert not mine_faq.DIGIT_RE.search(json.dumps(mine_faq.pair_record_for_export(pair), ensure_ascii=False))
        assert mine_faq.mask_numbers('12345') == '12345'  # 5 位不动
        assert '<num>' in mine_faq.normalize(f'卡号 {"1" * 6} 用不了')

    def test_stage_mapping_follows_order_status_and_presale_default(self):
        orders = {'o-ship': 'shipped', 'o-pend': 'pending_ship', 'o-refund': 'refunding', 'o-cancel': 'cancelled', 'o-proc': 'processing'}
        assert mine_faq.stage_for('', orders) == 'presale'
        assert mine_faq.stage_for(None, orders) == 'presale'
        assert mine_faq.stage_for('o-ship', orders) == 'shipped_in_use'
        assert mine_faq.stage_for('o-pend', orders) == 'paid_pending_ship'
        assert mine_faq.stage_for('o-refund', orders) == 'aftersale'
        assert mine_faq.stage_for('o-cancel', orders) == 'closed'
        assert mine_faq.stage_for('o-proc', orders) == 'ordered_unpaid'
        assert mine_faq.stage_for('o-missing', orders) == 'unknown'
        records = [
            _msg(1, 'c1', 'user', '这个怎么用啊', 0, order_id='o-ship'),
            _msg(2, 'c1', 'seller_human', '拍下后按聊天记录里的步骤操作就行', 1),
            _msg(3, 'c2', 'user', '这个怎么用啊', 0),
        ]
        result = mine_faq.pair_conversations(records, orders)
        assert Counter(q['stage'] for q in result['questions']) == Counter({'shipped_in_use': 1, 'presale': 1})
        assert result['pairs'][0]['stage'] == 'shipped_in_use'


class TestClustering:
    def _questions(self):
        records = []
        rid = 1
        # 簇 A：3 种问法 × 若干次，其中 2 条有人工答案（同阶段）
        for chat, text, minutes in (('c1', '这个怎么用', 0), ('c2', '这个怎么用啊', 0), ('c3', '请问这个怎么用', 0), ('c4', '这个怎么用', 0)):
            records.append(_msg(rid, chat, 'user', text, minutes, order_id='o-ship')); rid += 1
        records.append(_msg(rid, 'c1', 'seller_human', '拍下后按聊天记录里的步骤操作就行', 2)); rid += 1
        records.append(_msg(rid, 'c2', 'seller_human', '拍下后按聊天记录里的步骤操作就行', 3)); rid += 1
        # 簇 B：只出现 2 次，不够门槛
        records.append(_msg(rid, 'c5', 'user', '发货了吗老板', 0)); rid += 1
        records.append(_msg(rid, 'c6', 'user', '发货了吗老板', 0)); rid += 1
        # 簇 C：3 次、无人工答案 → needs_answer
        for chat in ('c7', 'c8', 'c9'):
            records.append(_msg(rid, chat, 'user', '还有额度吗现在可以拍吗', 0)); rid += 1
        return mine_faq.pair_conversations(records, {'o-ship': 'shipped'})

    def test_min_cluster_gate_and_needs_answer(self):
        paired = self._questions()
        result = mine_faq.build_entries(paired['questions'], paired['pairs'], bigram_embedder, threshold=0.35, min_cluster=3)
        entries = result['entries']
        questions = {entry['question'] for entry in entries}
        assert '发货了吗老板' not in questions, '2 次的簇不得出候选'
        assert len(entries) == 2
        usage = next(e for e in entries if e['evidence']['answer_count'] > 0)
        assert usage['evidence']['question_count'] == 4
        assert usage['evidence']['chat_count'] == 4
        assert usage['evidence']['answer_count'] == 2
        assert usage['answers']['shipped_in_use'].startswith('拍下后')
        assert usage['answers']['*'].startswith('拍下后')
        assert set(usage['phrasings']) == {'这个怎么用', '这个怎么用啊', '请问这个怎么用'}
        assert usage['phrasings'][0] == '这个怎么用'  # 最常见的排第一
        needs = next(e for e in entries if e['evidence']['answer_count'] == 0)
        assert needs['answers'] == {}
        assert needs['intent'] == 'availability'
        assert result['coverage'] == {'covered_occurrences': 7, 'total_occurrences': 9}

    def test_threshold_zero_splits_every_phrasing(self):
        paired = self._questions()
        result = mine_faq.build_entries(paired['questions'], paired['pairs'], bigram_embedder, threshold=1e-6, min_cluster=1)
        assert len(result['entries']) == 5, '阈值趋近 0 时每个去重问法各成一簇'

    def test_output_key_set_matches_contract(self):
        paired = self._questions()
        result = mine_faq.build_entries(paired['questions'], paired['pairs'], bigram_embedder, threshold=0.35, min_cluster=3)
        for entry in result['entries']:
            assert set(entry) == {'cookie_id', 'item_id', 'question', 'phrasings', 'intent', 'answers', 'evidence', 'status', 'source'}
            assert set(entry['evidence']) == {'question_count', 'answer_count', 'chat_count'}
            assert entry['item_id'] == '' and entry['status'] == 'draft' and entry['source'] == 'mined'
            assert isinstance(entry['phrasings'], list) and 1 <= len(entry['phrasings']) <= 8
        payload = {'generated_at': 'x', 'source_window_days': 30, 'entries': result['entries']}
        assert set(payload) == {'generated_at', 'source_window_days', 'entries'}
        assert mine_faq.digits_outside_cookie_id(payload) == 0


def test_intent_lexicon_replica_matches_engine_semantics():
    assert mine_faq.detect_intent_local('想申请退款') == 'aftersale'
    assert mine_faq.detect_intent_local('什么时候发货') == 'shipping'
    assert mine_faq.detect_intent_local('怎么拍下') == 'payment'
    assert mine_faq.detect_intent_local('能便宜点吗') == 'price'
    assert mine_faq.detect_intent_local('怎么兑换') == 'tech'
    assert mine_faq.detect_intent_local('然后呢') == 'tech'
    assert mine_faq.detect_intent_local('还有吗') == 'availability'
    assert mine_faq.detect_intent_local('你好老板') == 'default'
