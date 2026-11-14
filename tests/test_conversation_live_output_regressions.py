"""Regression inputs reduced from real-provider failures; no provider calls."""

import json
import os
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services.ai_conversation_state import AIConversationStateService, migrate
from services.ai_reply_delivery import migrate as migrate_delivery
from services.ai_reply_policy import repair_enabled, remove_unnecessary_requests, unnecessary_requests


@pytest.fixture
def state(monkeypatch):
    monkeypatch.setenv('AI_REPLY_CONVERSATION_QUALITY_MODE', 'on')
    monkeypatch.setenv('AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS', 'live-review-shop')
    connection = sqlite3.connect(':memory:')
    connection.executescript('''
        CREATE TABLE cookies(id TEXT PRIMARY KEY, user_id INTEGER);
        CREATE TABLE item_info(cookie_id TEXT, item_id TEXT);
        CREATE TABLE system_settings(key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO cookies VALUES('live-review-shop',1);
        INSERT INTO item_info VALUES('live-review-shop','live-review-item');
    ''')
    migrate(connection.cursor())
    connection.commit()
    service = AIConversationStateService(SimpleNamespace(conn=connection, lock=threading.RLock()))
    scope = dict(cookie_id='live-review-shop', chat_id='live-review-chat',
                 buyer_id='live-review-buyer', item_id='live-review-item')
    yield connection, service, scope
    connection.close()


def _enable_repair(connection):
    connection.execute(
        "INSERT OR REPLACE INTO system_settings(key,value) VALUES('ai_reply_repair_rollout',?)",
        (json.dumps({'mode': 'on', 'accounts': [
            {'user_id': 1, 'account_id': 'live-review-shop'},
        ]}),),
    )
    connection.commit()


def test_repair_rollout_requires_exact_owner_scoped_pair(state):
    connection, _, _ = state
    db = SimpleNamespace(conn=connection, lock=threading.RLock())
    invalid = [
        {'mode': 'off', 'accounts': [{'user_id': 1, 'account_id': 'live-review-shop'}]},
        {'mode': 'on', 'accounts': [{'user_id': '1', 'account_id': 'live-review-shop'}]},
        {'mode': 'on', 'accounts': [{'user_id': 1, 'account_id': 'other-shop'}]},
        {'mode': 'on', 'accounts': [{'user_id': 1, 'account_id': 'live-review-shop', 'extra': True}]},
        {'mode': 'on', 'accounts': [{'user_id': 1, 'account_id': 'live-review-shop'}], 'extra': True},
    ]
    for value in invalid:
        connection.execute(
            "INSERT OR REPLACE INTO system_settings(key,value) VALUES('ai_reply_repair_rollout',?)",
            (json.dumps(value),),
        )
        connection.commit()
        assert repair_enabled('live-review-shop', db) is False
    _enable_repair(connection)
    assert repair_enabled('live-review-shop', db) is True


def test_repair_inbound_and_delivery_job_are_atomic_and_duplicate_safe(state):
    connection, service, scope = state
    migrate_delivery(connection.cursor())
    connection.commit()
    _enable_repair(connection)
    first = service.record_inbound(**scope, event_id='job-event', content='有')
    assert first.duplicate is False
    row = connection.execute(
        "SELECT owner_user_id,inbound_row_id,generation,state FROM ai_reply_jobs "
        "WHERE cookie_id=? AND event_id=?",
        (scope['cookie_id'], first.event_id),
    ).fetchone()
    assert row == (1, first.conversation_id, first.generation, 'pending')
    duplicate = service.record_inbound(**scope, event_id='job-event', content='有')
    assert duplicate.duplicate is True
    assert connection.execute(
        "SELECT COUNT(*) FROM ai_reply_jobs WHERE cookie_id=? AND event_id=?",
        (scope['cookie_id'], first.event_id),
    ).fetchone()[0] == 1


@pytest.mark.parametrize(('visible', 'amount', 'stored'), [
    ('获得 1,000 额度；每月最多3次邀请奖励', 1000, True),
    ('邀请页面赠送1,000,000额度', 1000000, True),
    ('邀请页面赠送1500额度', 500, False),
    ('邀请页面赠送1000.5额度', 1000, False),
    ('邀请页面显示1,00额度', 100, False),
])
def test_image_amount_must_be_a_complete_visible_number(state, visible, amount, stored):
    _, service, scope = state
    event = service.record_inbound(**scope, event_id='image-event', content='帮我看图片',
                                   image_refs=['https://example.invalid/image.jpg'])
    service.apply_structured_updates(
        **scope, source_event_id=event.event_id, generation=event.generation,
        source_content='帮我看图片', source_image_count=1,
        updates=[{'fact_kind': 'image_observed', 'source_event_id': event.event_id,
                  'subject': 'default', 'quote': '[图片]', 'value': {
                      'image_count': 1, 'observations': [{'image_index': 0, 'page': 'invite',
                          'visible': visible, 'limitations': '不代表实际余额',
                          'facts': {'invite_reward': {'status': 'has', 'amount': amount}}}],
                  }}],
    )
    facts = service.fact_snapshot(**scope)
    assert ('invite_reward' in facts) is stored
    if stored:
        assert facts['invite_reward']['value']['amount'] == amount
        assert facts['invite_reward']['source'] == 'image_observation'
    assert 'actual_balance' not in facts


def _deliver_question(connection, service, scope, event, question, reply_id):
    connection.execute('''INSERT INTO ai_conversations
        (cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state,event_id,reply_to_id,metadata_json)
        VALUES(?,?,?,?,'assistant',?,'assistant_generated','succeeded',?,?,?)''',
        (*scope.values(), question, reply_id, event.event_id,
         json.dumps({'buyer_id': scope['buyer_id']})))
    connection.commit()
    assert service.set_pending_question(**scope, event_id=event.event_id, generation=event.generation,
                                        question=question, question_event_id=reply_id)


def test_presence_answer_does_not_create_an_unneeded_amount_task(state):
    connection, service, scope = state
    _enable_repair(connection)
    first = service.record_inbound(**scope, event_id='intro', content='怎么开始')
    _deliver_question(connection, service, scope, first, '邀请页面显示赠送额度吗？', 'question-1')
    yes = service.record_inbound(**scope, event_id='yes', content='有')
    assert service.apply_structured_updates(
        **scope, source_event_id=yes.event_id, generation=yes.generation, source_content='有',
        updates=[{'fact_kind': 'invite_reward', 'subject': 'default', 'source_event_id': yes.event_id,
                  'quote': '有', 'value': {'status': 'has'}}],
    ) == 1
    _deliver_question(connection, service, scope, yes, '请确认邀请页面显示多少赠送额度？', 'question-2')
    session = service.get_session(**scope)
    assert session['pending_question'] == ''
    assert session['pending_question_fact_kind'] == ''
    assert service.fact_snapshot(**scope)['invite_reward']['value'] == {
        'question_event_id': 'question-1', 'quote': '有', 'statement': '有', 'status': 'has',
    }


def test_amount_task_survives_yes_only_when_equivalence_needs_the_number(state):
    connection, service, scope = state
    _enable_repair(connection)
    first = service.record_inbound(**scope, event_id='equivalence', content='这个赠送额度等值多少美元？')
    _deliver_question(
        connection, service, scope, first,
        '邀请页面显示多少赠送额度？', 'amount-question-1',
    )
    session = service.get_session(**scope)
    assert session['pending_question_requested_field'] == 'amount'
    assert session['pending_question_purpose'] == 'equivalence'

    yes = service.record_inbound(**scope, event_id='yes-only', content='有')
    assert service.apply_structured_updates(
        **scope, source_event_id=yes.event_id, generation=yes.generation, source_content='有',
        updates=[{'fact_kind': 'invite_reward', 'subject': 'default', 'source_event_id': yes.event_id,
                  'quote': '有', 'value': {'status': 'has'}}],
    ) == 1
    session = service.get_session(**scope)
    assert session['pending_question_requested_field'] == 'amount'
    assert session['pending_question_purpose'] == 'equivalence'

    _deliver_question(
        connection, service, scope, yes,
        '邀请页面显示多少赠送额度？', 'amount-question-2',
    )
    amount = service.record_inbound(**scope, event_id='amount', content='1000')
    assert service.apply_structured_updates(
        **scope, source_event_id=amount.event_id, generation=amount.generation, source_content='1000',
        updates=[{'fact_kind': 'invite_reward', 'subject': 'default', 'source_event_id': amount.event_id,
                  'quote': '1000', 'value': {'status': 'has', 'amount': 1000}}],
    ) == 1
    assert service.fact_snapshot(**scope)['invite_reward']['value']['amount'] == 1000
    assert service.get_session(**scope)['pending_question'] == ''


@pytest.mark.parametrize(('remaining', 'valid_second', 'expected_calls', 'expected_errors'), [
    (1, True, 2, []), (1, False, 2, ['image_observation_missing']),
    (0, True, 1, ['image_observation_missing']),
])
def test_missing_visual_structure_is_repaired_once_within_existing_budget(
    remaining, valid_second, expected_calls, expected_errors,
):
    os.environ['DB_PATH'] = ':memory:'
    from ai_reply_engine import AIReplyEngine
    engine = AIReplyEngine()
    first = {'reply': '图中显示500。', 'updates': [{'fact_kind': 'invite_reward',
        'source_event_id': 'image-event', 'quote': '这张图显示多少？',
        'value': {'status': 'has', 'amount': 500}}]}
    repaired = {'reply': '图中显示500。', 'updates': [{'fact_kind': 'image_observed',
        'source_event_id': 'image-event', 'quote': '[图片]', 'value': {'image_count': 1,
        'observations': [{'image_index': 0, 'page': 'invite', 'visible': '赠送500额度',
        'limitations': '不代表实际余额', 'facts': {'invite_reward': {'status': 'has', 'amount': 500}}}]}}]}
    with patch.object(engine, '_model_call_budget_remaining', return_value=remaining), \
            patch.object(engine, '_call_configured_model', side_effect=[
                json.dumps(first), json.dumps(repaired if valid_second else first),
            ]) as model:
        checked = engine.generate_rule_checked_reply(
            {}, 'live-review-shop', [{'role': 'system', 'content': '测试客服'},
                {'role': 'user', 'content': [{'type': 'text', 'text': '这张图显示多少？'},
                    {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,fixture'}}]}],
            '这张图显示多少？', [], '', 1280, 0.7,
            structured_updates=True, structured_event_id='image-event', structured_image_count=1,
        )
    assert model.call_count == expected_calls
    assert checked['quality_contract_errors'] == expected_errors
    if not expected_errors:
        assert checked['structured_updates'][0]['fact_kind'] == 'image_observed'
    else:
        assert all(update['fact_kind'] != 'image_observed' for update in checked['structured_updates'])


def test_observation_statement_cannot_become_a_pending_question():
    os.environ['DB_PATH'] = ':memory:'
    from ai_reply_engine import AIReplyEngine
    statement = '截图只显示邀请输入框，没显示赠送额度'
    reply = statement + '。请确认是否为个人付费账号？'
    raw = json.dumps({'reply': reply, 'updates': [],
                      'next_request': {'fact_kind': 'invite_reward', 'quote': statement}})
    assert AIReplyEngine._decode_quality_next_request(raw, reply) is None
    question = '请查看实际点数余额，把显示数值告诉我'
    valid = json.dumps({'reply': question, 'updates': [],
                        'next_request': {'fact_kind': 'actual_balance', 'quote': question}})
    assert AIReplyEngine._decode_quality_next_request(valid, question)['fact_kind'] == 'actual_balance'
    assert 'requested_field' not in AIReplyEngine._decode_quality_next_request(valid, question)
    repaired = AIReplyEngine._decode_quality_next_request(valid, question, quota_repair=True)
    assert repaired['requested_field'] == 'amount'


def test_request_guard_keeps_answer_clause_and_drops_only_unneeded_numeric_followup():
    facts = {'invite_reward': {'value': {'status': 'has'}}}
    reply = '这项已经确认，可以继续看当前问题，请告诉我邀请页面具体多少赠送额度？'
    bad = unnecessary_requests(reply, message='那接下来呢', facts=facts, pending={})
    assert bad == ['请告诉我邀请页面具体多少赠送额度？']
    assert remove_unnecessary_requests(reply, bad) == '这项已经确认，可以继续看当前问题'


def test_request_guard_preserves_diagnostic_screenshot_when_stage_requires_evidence():
    facts = {'actual_balance': {'value': {'status': 'has'}}}
    reply = '请发实际点数余额截图，我看下为什么还是没到账。'
    pending = {'diagnosis_stage': 'await_screenshot'}
    assert unnecessary_requests(reply, message='还是没到账', facts=facts, pending=pending) == []


def test_positive_balance_presence_does_not_resolve_prior_reward_not_credited(state):
    connection, service, scope = state
    _enable_repair(connection)

    complaint = service.record_inbound(**scope, event_id='credit-missing', content='还是没到账')
    assert service.apply_structured_updates(
        **scope,
        source_event_id=complaint.event_id,
        generation=complaint.generation,
        source_content='还是没到账',
        updates=[{
            'fact_kind': 'issue_persists', 'subject': 'default',
            'source_event_id': complaint.event_id, 'quote': '还是没到账',
            'value': {'status': 'observed'},
        }],
    ) == 1
    assert service.get_session(**scope)['diagnosis_evidence']['issue_persists_event_id'] == complaint.event_id

    present = service.record_inbound(
        **scope, event_id='balance-present', content='实际点数那边有，但我不知道多少',
    )
    assert service.apply_structured_updates(
        **scope,
        source_event_id=present.event_id,
        generation=present.generation,
        source_content='实际点数那边有，但我不知道多少',
        updates=[{
            'fact_kind': 'actual_balance', 'subject': 'default',
            'source_event_id': present.event_id, 'quote': '实际点数那边有，但我不知道多少',
            'value': {'status': 'has'},
        }],
    ) == 1
    evidence = service.get_session(**scope)['diagnosis_evidence']
    assert evidence['issue_persists_event_id'] == complaint.event_id
    assert 'issue_resolved_event_id' not in evidence

    arrived = service.record_inbound(
        **scope, event_id='balance-arrived', content='实际点数余额500到账了',
    )
    assert service.apply_structured_updates(
        **scope,
        source_event_id=arrived.event_id,
        generation=arrived.generation,
        source_content='实际点数余额500到账了',
        updates=[{
            'fact_kind': 'actual_balance', 'subject': 'default',
            'source_event_id': arrived.event_id, 'quote': '实际点数余额500到账了',
            'value': {'status': 'has', 'amount': 500},
        }],
    ) == 1
    evidence = service.get_session(**scope)['diagnosis_evidence']
    assert 'issue_persists_event_id' not in evidence
    assert evidence['issue_resolved_event_id'] == arrived.event_id


@pytest.mark.parametrize('content', ['实际点数那边有，但我不知道多少', '实际余额有，不清楚具体数值',
                                    '邀请额度有但不知道具体多少'])
def test_full_declarative_quote_with_unknown_amount_is_saved(state, content):
    connection, service, scope = state
    _enable_repair(connection)
    kind = 'invite_reward' if '邀请' in content else 'actual_balance'
    event = service.record_inbound(**scope, event_id='full-quote-present', content=content)
    assert service.apply_structured_updates(
        **scope, source_event_id=event.event_id, generation=event.generation, source_content=content,
        updates=[{'fact_kind': kind, 'subject': 'default', 'source_event_id': event.event_id,
                  'quote': content, 'value': {'status': 'has'}}],
    ) == 1
    fact = service.fact_snapshot(**scope)[kind]['value']
    assert fact['status'] == 'has' and 'amount' not in fact


@pytest.mark.parametrize('question', ['实际余额有多少', '实际余额有，但我不知道多少？',
                                     '邀请额度有没有', '实际余额是多少？'])
def test_actual_questions_are_not_presence_facts(state, question):
    connection, service, scope = state
    _enable_repair(connection)
    event = service.record_inbound(**scope, event_id='still-a-question', content=question)
    assert service.apply_structured_updates(
        **scope, source_event_id=event.event_id, generation=event.generation, source_content=question,
        updates=[{'fact_kind': 'actual_balance', 'subject': 'default', 'source_event_id': event.event_id,
                  'quote': question, 'value': {'status': 'has'}}],
    ) == 0
