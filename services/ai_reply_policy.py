"""额度收集策略：只收集会改变当前处理决定的信息。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any


FACT_KINDS = frozenset({'invite_reward', 'actual_balance', 'periodic_quota'})
AMOUNT_PURPOSES = frozenset({'equivalence', 'reconciliation'})


def repair_enabled(cookie_id: str, db: Any) -> bool:
    """独立、热生效的明确账号灰度；不改 AI、监听或已有稳定性设置。"""
    try:
        with db.lock:
            row = db.conn.execute("SELECT value FROM system_settings WHERE key='ai_reply_repair_rollout'").fetchone()
            owner = db.conn.execute('SELECT user_id FROM cookies WHERE id=?', (str(cookie_id),)).fetchone()
        if not row or not owner or not owner[0]:
            return False
        policy = json.loads(row[0])
        if (not isinstance(policy, dict) or set(policy) != {'mode', 'accounts'}
                or policy.get('mode') != 'on' or not isinstance(policy.get('accounts'), list)):
            return False
        return any(
            isinstance(pair, dict) and set(pair) == {'user_id', 'account_id'}
            and type(pair.get('user_id')) is int
            and pair['user_id'] == int(owner[0])
            and type(pair.get('account_id')) is str
            and pair['account_id'] == str(cookie_id)
            for pair in policy['accounts']
        )
    except (ValueError, TypeError, AttributeError, sqlite3.Error):
        return False


def requested_field(question: str) -> str:
    """只识别额度的有无/数值请求；位置、时效和截图请求不伪装成 presence。"""
    text = re.sub(r'\s+', '', str(question or ''))
    if re.search(
        r'(?:多少|数值|数字|具体.{0,5}(?:额度|余额|点数|积分)|'
        r'(?:额度|余额|点数|积分).{0,5}(?:是多少|有多少|剩多少|几(?:点|分)))',
        text,
    ):
        return 'amount'
    if re.search(
        r'(?:有没有|有无|是否(?:有|到账)|'
        r'(?:额度|余额|点数|积分).{0,6}(?:有吗|有么|到账了吗|到了吗|存在吗)|'
        r'显示.{0,8}(?:额度|余额|点数|积分)(?:吗|么)|'
        r'(?:到账|显示).{0,4}(?:了吗|没有|没))',
        text,
    ):
        return 'presence'
    return ''


def amount_purpose(message: str, pending: dict[str, Any] | None = None) -> str:
    """仅计算等值或核对数量差异需要金额；一般未到账也不默认需要精确余额。"""
    text = re.sub(r'\s+', '', str(message or ''))
    if re.search(r'不想说|不方便|不知道(?:具体)?多少|不清楚(?:具体)?多少|不记得', text):
        return ''
    if re.search(r'等值|折合|相当于|换算|值多少|合多少|多少(?:美元|美金|刀)', text):
        return 'equivalence'
    if re.search(r'差额|差值|差多少|少了|多了|对不上|(?:额度|余额|点数|数量|到账金额).{0,3}不对', text):
        return 'reconciliation'
    # 必要数值问题被位置插问打断后仍可续接；新售前问题不继承数值任务。
    if (pending and pending.get('pending_question_purpose') in AMOUNT_PURPOSES
            and re.fullmatch(r'(?:有|有的|是|对|嗯|在哪(?:里)?看|哪里看|怎么查看|不知道在哪看)[。？！!？]*', text)):
        return str(pending['pending_question_purpose'])
    return ''


def fact_satisfies(value: dict[str, Any], field: str) -> bool:
    if field == 'amount':
        return value.get('amount') is not None
    if field == 'presence':
        return value.get('status') in {'has', 'none'} or value.get('amount') is not None
    return False


def question_kind(text: str) -> str:
    if re.search(r'周额度|每周额度|周期额度|5小时', text):
        return 'periodic_quota'
    if re.search(r'邀请|赠送|送(?:的)?额度|可获|可得', text):
        return 'invite_reward'
    if re.search(r'余额|到账|实际点数|当前点数|现有点数|实际额度|现有额度|当前额度', text):
        return 'actual_balance'
    return ''


def _message_supplies_amount(kind: str, message: str, pending: dict[str, Any]) -> bool:
    """只使用明确属于当前维度的数值，不能借用旁边另一种额度的数字。"""
    return bool(stated_amounts(kind, message, str(pending.get('pending_question_fact_kind') or '')))


def stated_amounts(kind: str, message: str, pending_kind: str = '') -> set[int]:
    """按局部语法绑定数字；供追问策略与结构化事实校验共同使用。"""
    text = re.sub(r'\s+', '', str(message or ''))
    # 先统一合法千位分隔符，分句逗号不能被误删。
    text = re.sub(r'(?<=\d)[,，](?=\d{3}(?:[,，]\d{3})*(?!\d))', '', text)
    number = r'(?<![\d.,])(?:\d{1,3}(?:,\d{3})+|\d{1,7})(?:\.0+)?(?![\d.,])'
    anchors = {
        'invite_reward': r'邀请(?:奖励)?|赠送|送(?:的)?额度|可获|可得',
        'actual_balance': r'(?:实际|当前|现有)?(?:点数)?余额|实际点数|当前点数|现有点数|实际额度|当前额度|现有额度',
        'periodic_quota': r'每周额度|周额度|周期额度|5小时(?:额度)?',
    }
    anchor_re = re.compile('|'.join(f'(?P<{name}>{pattern})' for name, pattern in anchors.items()))
    result: set[int] = set()
    for clause in re.split(r'[，,。！？!?；;\n]', text):
        dimensions = list(anchor_re.finditer(clause))
        amounts = list(re.finditer(number, clause))
        for value in amounts:
            if any(a.start() <= value.start() < a.end() for a in dimensions):
                continue  # “5小时”里的 5 是名称，不是额度。
            before = [a for a in dimensions if a.end() <= value.start()]
            after = [a for a in dimensions if a.start() >= value.end()]
            bound = ''
            if before:
                nearest = before[-1]
                gap = clause[nearest.end():value.start()]
                if re.fullmatch(r'(?:页面|界面|页|那边|这里|显示|目前|现在|会|送|赠送|奖励|剩余|还剩|有|是|为|能得|可以得|可得|可获|约|大约|:|：){0,8}', gap):
                    bound = str(nearest.lastgroup or '')
            if not bound and after:
                nearest = after[0]
                gap = clause[value.end():nearest.start()]
                if re.fullmatch(r'(?:个|点|分|的|点数|积分|额度){0,3}', gap):
                    bound = str(nearest.lastgroup or '')
            if not bound and not dimensions and pending_kind == kind:
                # 已送达的当前问题可提供语义类型；保留“那个页面写着500啦”
                # 这类自然回答，但不能把价格、次数、日期或编号当作额度。
                if len(amounts) == 1 and not re.search(
                    rf'价格|售价|总价|订单|编号|手机|电话|邮箱|{number}(?:元|美元|美金|刀|次|天|小时|分钟|年|月|日|号)|[?？]',
                    clause,
                ):
                    bound = kind
            if not bound and not dimensions and kind == 'actual_balance':
                if re.fullmatch(rf'(?:我有|已有|现在有|目前有){number}(?:额度|点数|积分)', clause):
                    bound = kind
            if bound == kind:
                result.add(int(float(value.group().replace(',', ''))))
    return result


def _diagnostic_evidence_needed(message: str, pending: dict[str, Any]) -> bool:
    if str(pending.get('diagnosis_stage') or '') == 'await_screenshot':
        return True
    text = re.sub(r'\s+', '', str(message or ''))
    return bool(re.search(r'没到账|未到账|没增加|未增加|没刷新|未刷新|异常|报错|失败|对不上|不一致', text))


def request_allowed(kind: str, field: str, *, message: str,
                    facts: dict[str, Any], pending: dict[str, Any] | None = None,
                    question: str = '') -> bool:
    if kind not in FACT_KINDS:
        return True
    if field not in {'presence', 'amount'}:
        return True
    pending = pending or {}
    if '截图' in str(question or '') and _diagnostic_evidence_needed(message, pending):
        return True
    value = (facts.get(kind) or {}).get('value') or {}
    if fact_satisfies(value, field):
        return False
    if field != 'amount':
        return True
    if _message_supplies_amount(kind, message, pending):
        return False
    return bool(amount_purpose(message, pending))


def unnecessary_requests(reply: str, *, message: str, facts: dict[str, Any],
                         pending: dict[str, Any] | None = None,
                         next_request: dict[str, Any] | None = None) -> list[str]:
    """检查实际回复中的问句，而不只相信模型是否填写 next_request。"""
    pending = pending or {}
    # 明确换账号时旧主体事实不用于阻断新问题，金额必要性依然检查。
    if re.search(r'换(?:了)?(?:个|一个|新)?账号|另一个账号|其他账号|其它账号', message):
        facts, pending = {}, {}
    referent = str(pending.get('pending_question_fact_kind') or '')
    bad: list[str] = []
    for sentence in re.findall(r'[^，,。！？!?；;\n]+[，,。！？!?；;\n]*', str(reply or '')):
        text = sentence.strip()
        explicit = question_kind(text)
        if explicit:
            referent = explicit
        request_cue = re.search(
            r'(?:请|麻烦|劳驾|烦请|告诉我|看一下|查看|确认|发.{0,8}截图|把.{1,24}告诉我)', text
        )
        is_request = bool(re.search(r'[?？]|(?:吗|么|呢)[。！!]*$', text) or request_cue)
        if not is_request:
            continue
        fragment = text[request_cue.start():] if request_cue and request_cue.start() > 0 else text
        if not explicit and re.search(r'价格|售价|多少钱|多少元|订单号|多少天|多少次|小时|分钟|电话|邮箱', fragment):
            continue
        kind = explicit or referent
        if not kind and next_request and str(next_request.get('quote') or '') in text:
            kind = str(next_request.get('fact_kind') or '')
        if not kind and re.search(r'额度|点数|积分|数值|显示多少', fragment):
            known = [k for k in facts if k in FACT_KINDS]
            if len(known) == 1:
                kind = known[0]
        if kind not in FACT_KINDS:
            continue
        field = requested_field(fragment)
        if (re.search(r'截图', fragment)
              and fact_satisfies((facts.get(kind) or {}).get('value') or {}, 'presence')
              and not amount_purpose(message, pending)
              and not _diagnostic_evidence_needed(message, pending)):
            bad.append(fragment)
        elif not request_allowed(
            kind, field, message=message, facts=facts, pending=pending, question=fragment,
        ):
            bad.append(fragment)
    return bad


def remove_unnecessary_requests(reply: str, fragments: list[str]) -> str:
    """只删除违规追问，保留原回复已经给出的答案，不据此宣布交易资格或到账。"""
    for fragment in fragments:
        reply = reply.replace(fragment, '', 1)
    reply = re.sub(r'([。！？!?])[，,；;]+', r'\1', reply)
    reply = re.sub(r'^[，,；;。\s]+|[，,；;\s]+$', '', reply)
    return reply.strip() or '你已提供的额度信息不用重复补充。'
