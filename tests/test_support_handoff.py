import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, APIRouter
from fastapi.testclient import TestClient

# DBManager owns an import-time singleton; this suite never opens a project DB.
os.environ['DB_PATH'] = ':memory:'

import ai_reply_engine as ai
from db_manager import DBManager
from support_api import install, public_channel
from support_handoff import SupportService, fresh, migrate


class SupportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.db=DBManager(os.path.join(self.temp.name,'data.db'))
        admin=self.db.get_user_by_username('admin')
        self.owner=admin['id']
        self.db.save_cookie('A','unb=A; cookie2=fixture',self.owner)
        self.db.save_cookie('B','unb=B; cookie2=fixture',self.owner)
        self.svc=SupportService(self.db)
        self.engine=ai.AIReplyEngine()
        self.patch=patch.object(ai,'db_manager',self.db);self.patch.start()
        self.engine.order_closure_enabled=lambda _:True
        self.engine.is_ai_enabled=lambda _:True
        self.live=SimpleNamespace(cookie_id='A',cookies_str='',browser_user_agent='fixture',_send_bark_notification=AsyncMock(return_value=True))
        self.c1=self.db.create_notification_channel('phone-a','bark',json.dumps({'device_key':'key-a'}),self.owner)
        self.c2=self.db.create_notification_channel('phone-b','bark',json.dumps({'device_key':'key-b'}),self.owner)
        now=__import__('time').time()
        with self.db.conn:
            for channel in (self.c1,self.c2):
                self.db.conn.execute("INSERT INTO support_receipts(id,channel_id,state,confirmed_at,created_at,updated_at) VALUES(?,?,'accepted',?,?,?)",(f'confirmed-{channel}',channel,now,now,now))
        self.db.set_message_notification('A',self.c1,False,self.owner,True)
        self.db.set_message_notification('B',self.c2,False,self.owner,True)
        router=APIRouter();app=FastAPI();install(router,lambda:{'user_id':self.owner},lambda:self.db);app.include_router(router)
        self.client=TestClient(app)

    def tearDown(self):
        self.patch.stop();self.db.close();self.temp.cleanup()

    def orders(self):
        with self.db.conn:
            for oid,status in [('1111111111111234','pending_ship'),('2222222222225678','shipped')]:
                self.db.conn.execute("INSERT INTO orders(order_id,cookie_id,chat_id,buyer_id,item_id,order_status,status_synced_at,status_source) VALUES(?,'A','CHAT','BUYER','ITEM',?,CURRENT_TIMESTAMP,'order_detail')",(oid,status))

    def turn(self,text,order=None):
        return asyncio.run(self.svc.route(self.live,self.engine,'BUYER','ITEM','CHAT',text,order))

    def test_selection_then_followup_then_reset_and_collision(self):
        self.orders()
        self.assertEqual(self.turn('发货了吗')['route'],'clarification')
        self.assertEqual(self.turn('第2个')['order_id'],'2222222222225678')
        self.assertEqual(self.turn('什么时候到')['order_id'],'2222222222225678')
        self.assertEqual(self.turn('另一个订单')['route'],'clarification')
        self.assertEqual(self.turn('发货了吗')['route'],'clarification')
        self.assertEqual(self.turn('尾号1234')['order_id'],'1111111111111234')
        self.assertIsNone(self.turn('验证码5678'))
        self.assertIsNone(self.engine._resolve_order_reference('尾号1234和5678',['1111111111111234','2222222222225678']))

    def test_handoff_phone_route_idempotency_pause_and_close(self):
        self.orders()
        self.engine.order_closure_enabled=lambda _:True
        result=self.turn('人工')
        self.assertEqual(result['route'],'handoff')
        self.live._send_bark_notification.assert_awaited_once()
        self.assertEqual(self.live._send_bark_notification.await_args.args[0]['device_key'],'key-a')
        self.assertEqual(self.turn('发货了吗')['route'],'handoff_active')
        task=self.svc.task(result['task_id'],self.owner)
        asyncio.run(self.svc.notify(self.live,task['id']))
        self.live._send_bark_notification.assert_awaited_once()
        self.assertEqual(self.svc.query('SELECT state FROM support_receipts WHERE task_id IS NOT NULL')[0]['state'],'accepted')
        self.svc.update_task(task['id'],self.owner,'closed','已在聊天中处理')
        self.assertIsNone(self.svc.active('A','CHAT'))

    def test_active_handoff_still_allows_generic_product_questions(self):
        task = self.svc.create('A','CHAT','BUYER','ITEM','','buyer_requested','人工',{})
        self.assertIsNotNone(task)
        self.assertIsNone(self.turn('这个商品怎么用'))
        self.assertEqual(self.turn('发货了吗')['route'], 'handoff_active')

    def test_product_diagnosis_is_left_to_contextual_reply_chain(self):
        self.orders()
        key = ('A', 'CHAT', 'BUYER', 'ITEM')
        self.svc.save_context(key, active_intent='quota_missing',
                              process_stage='await_screenshot',
                              buyer_facts={'process_completed': True})
        for text in ('为什么额度还没到账', '流程走完了', '我弄完了，在哪里看？怎么还是没有？'):
            with self.subTest(text=text):
                self.assertIsNone(self.turn(text))
        self.assertEqual(self.svc.context(key)['process_stage'], 'await_screenshot')

    def test_numeric_amount_without_order_selection_is_not_a_handoff(self):
        self.assertIsNone(self.turn('1000'))
        self.assertEqual(self.svc.query('SELECT COUNT(*) AS n FROM support_tasks')[0]['n'], 0)

    def test_credit_delay_without_quota_noun_is_still_a_product_question(self):
        self.orders()
        self.assertIsNone(self.turn('按你说的试了还是没到账'))
        self.assertEqual(self.svc.query('SELECT COUNT(*) AS n FROM support_tasks')[0]['n'], 0)

    def test_attached_order_does_not_turn_a_short_answer_into_a_status_query(self):
        self.orders()
        self.assertIsNone(self.turn('有的', order='2222222222225678'))
        self.assertIsNone(self.turn('1000', order='2222222222225678'))

    def test_generic_questions_are_not_blocked_by_orders_or_unrelated_handoff(self):
        self.orders()
        self.svc.create('A', 'CHAT', 'BUYER', 'ITEM', '', 'action_requested', '申请退款', {})
        for text in ('发货链接在哪里打开', '退款规则是什么', '可以换号吗',
                     '怎么接受邀请', '价格多少？发货了吗？', '额度到账后在哪里看'):
            with self.subTest(text=text):
                self.assertIsNone(self.turn(text, order='2222222222225678'))

    def test_amount_without_pending_order_selection_is_not_an_order_reference(self):
        for existing_orders in (False, True):
            if existing_orders:
                self.orders()
            for amount in ('0', '500', '1000', '8000'):
                with self.subTest(existing_orders=existing_orders, amount=amount):
                    self.assertIsNone(self.turn(amount))
        self.assertIsNone(self.svc.active('A', 'CHAT'))
        self.live._send_bark_notification.assert_not_awaited()

    def test_contextual_missing_credit_is_not_replaced_with_order_status(self):
        self.orders()
        for text in ('按你说的试了还是没到账', '刷新后还没到', '邀请接受了还没有'):
            with self.subTest(text=text):
                self.assertIsNone(self.turn(text))
        self.assertIsNone(self.svc.active('A', 'CHAT'))

    def test_chinese_order_selection_uses_displayed_candidates_without_order_hint(self):
        self.orders()
        self.assertEqual(self.turn('发货了吗')['route'], 'clarification')
        displayed = json.loads(self.svc.context(('A', 'CHAT', 'BUYER', 'ITEM'))['candidates'])
        selected = self.turn('第二笔')
        self.assertIsNotNone(selected)
        self.assertEqual(selected['order_id'], displayed[1])
        self.assertEqual(self.turn('什么时候发')['order_id'], displayed[1])

    def test_other_buyer_task_is_not_used_or_overwritten(self):
        task_id = self.svc.create('A', 'CHAT', 'OTHER', 'ITEM', '', 'buyer_requested', '原问题', {})
        self.assertIsNone(self.svc.active('A', 'CHAT', 'BUYER', 'ITEM'))
        with self.assertRaises(PermissionError):
            self.svc.create('A', 'CHAT', 'BUYER', 'ITEM', '', 'buyer_requested', '别人的问题', {})
        self.assertEqual(self.svc.task(task_id, self.owner)['question'], '原问题')

    def test_disabled_account_does_not_route_existing_handoff(self):
        self.svc.create('A','CHAT','BUYER','ITEM','','buyer_requested','人工',{})
        for switch in ('is_ai_enabled', 'order_closure_enabled'):
            with self.subTest(switch=switch), patch.object(self.engine, switch, return_value=False):
                with patch.object(self.svc, 'active') as lookup:
                    self.assertIsNone(self.turn('发货了吗'))
                lookup.assert_not_called()
        self.live._send_bark_notification.assert_not_awaited()

    def test_partial_context_updates_preserve_facts_evidence_and_selection(self):
        key = ('A', 'CHAT', 'BUYER', 'ITEM')
        facts = {'invite_reward': {'amount': 500, 'source_event_id': 'fixture-1'}}
        evidence = {'page': 'actual_balance', 'amount': 0, 'subject': 'fixture-account'}
        self.svc.save_context(key, selected='fixture-order', candidates=['fixture-order'],
                              buyer_facts=facts, last_evidence=evidence)
        self.svc.save_context(key, process_stage='await_screenshot')
        result = self.svc.context(key)
        self.assertEqual(result['buyer_facts'], facts)
        self.assertEqual(result['last_evidence'], evidence)
        self.assertEqual(result['selected_order'], 'fixture-order')
        self.assertEqual(json.loads(result['candidates']), ['fixture-order'])
        self.assertEqual(result['process_stage'], 'await_screenshot')

    def test_diagnosis_timeout_keeps_buyer_facts_without_reusing_stale_selection(self):
        key = ('A', 'CHAT', 'BUYER', 'ITEM')
        facts = {'invite_reward': {'amount': 500, 'source_event_id': 'fixture-1'}}
        self.svc.save_context(key, selected='fixture-order', question='发货了吗',
                              process_stage='await_screenshot', buyer_facts=facts,
                              expires_at=1)
        expired = self.svc.context(key)
        self.assertEqual(expired['buyer_facts'], facts)
        self.assertEqual(expired['selected_order'], '')
        self.assertEqual(expired['process_stage'], '')
        self.svc.save_context(key, question='在哪里看')
        self.assertEqual(self.svc.context(key)['buyer_facts'], facts)

    def test_closing_task_only_clears_its_scoped_workflow(self):
        key = ('A', 'CHAT', 'BUYER', 'ITEM')
        other = ('A', 'CHAT', 'OTHER_BUYER', 'OTHER_ITEM')
        facts = {'invite_reward': {'amount': 500, 'source_event_id': 'fixture-1'}}
        self.svc.save_context(key, question='需要核对', process_stage='await_screenshot',
                              buyer_facts=facts, last_evidence={'page': 'invite'})
        self.svc.save_context(other, question='另一个问题', process_stage='quota_check',
                              buyer_facts={'periodic_quota': {'amount': 0}})
        task = self.svc.create(*key, '', 'buyer_requested', '需要人工核对', {})
        self.svc.update_task(task, self.owner, 'closed')
        current = self.svc.context(key)
        self.assertEqual(current['buyer_facts'], facts)
        self.assertEqual(current['last_evidence'], {'page': 'invite'})
        self.assertEqual(current['process_stage'], '')
        self.assertEqual(self.svc.context(other)['question'], '另一个问题')
        self.assertEqual(self.svc.context(other)['process_stage'], 'quota_check')

    def test_order_reset_does_not_erase_product_facts(self):
        self.orders()
        key = ('A', 'CHAT', 'BUYER', 'ITEM')
        facts = {'invite_reward': {'amount': 500, 'source_event_id': 'fixture-1'}}
        self.svc.save_context(key, selected='2222222222225678', buyer_facts=facts)
        self.assertEqual(self.turn('另一个订单')['route'], 'clarification')
        self.assertEqual(self.svc.context(key)['buyer_facts'], facts)

    def test_multiple_orders_with_same_fresh_status_answer_directly(self):
        self.orders()
        with self.db.conn:
            self.db.conn.execute("UPDATE orders SET order_status='pending_ship'")
        result = self.turn('发货了吗')
        self.assertEqual(result['route'], 'order_status_common')
        self.assertIn('已付款，待发货', result['reply'])

    def test_wrong_owner_cannot_bind_or_read(self):
        task=self.svc.create('A','CHAT','BUYER','ITEM','','buyer_requested','人工',{})
        with self.assertRaises(PermissionError):self.svc.task(task,self.owner+100)
        self.assertFalse(self.db.set_message_notification('A',self.c1,True,self.owner+100,True))
        self.assertEqual(self.client.get('/support/tasks?cookie_id=NOT_OWNED').status_code,404)

    def test_unknown_freshness_and_refresh_failure_create_task(self):
        self.orders()
        self.db.conn.execute("UPDATE orders SET status_synced_at=NULL");self.db.conn.commit()
        with patch.object(self.svc,'refresh',new=AsyncMock(return_value=False)) as refresh:
            result=self.turn('订单1111111111111234发货了吗',order='1111111111111234')
        self.assertEqual(result['route'],'handoff');refresh.assert_awaited_once()
        self.assertEqual(self.svc.task(result['task_id'],self.owner)['reason'],'status_unverified')
        self.assertFalse(fresh({'order_status':'pending_ship'}))

    def test_unverified_channel_is_not_enabled_and_secrets_not_returned(self):
        with self.db.conn: self.db.conn.execute('UPDATE support_receipts SET confirmed_at=NULL')
        self.assertEqual(self.client.put('/support/accounts/A/notifications',json={'channel_id':self.c1,'ai_handoff_enabled':True}).status_code,400)
        body=self.client.get('/support/channels').json()
        self.assertNotIn('key-a',json.dumps(body))
        self.assertIn('device_key',body[0]['configured_fields'])
        old=self.db.get_notification_channel(self.c1,self.owner)
        self.client.put(f'/support/channels/{self.c1}',json={'name':'rename','type':'bark','config':{'device_key':''}})
        self.assertEqual(self.db.get_notification_channel(self.c1,self.owner)['config'],old['config'])

    def test_schema_migration_repeat_and_legacy_binding_preserve(self):
        with self.db.conn:migrate(self.db.conn.cursor(),self.db.db_path)
        self.db.set_message_notification('A',self.c1,True,self.owner)
        b=self.svc.query('SELECT * FROM message_notifications WHERE cookie_id=?',('A',))[0]
        self.assertEqual(b['ai_handoff_enabled'],1)
        self.assertEqual(self.db.conn.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_partial_notification_failure_is_persisted_not_retried(self):
        self.db.set_message_notification('A',self.c2,False,self.owner,True)
        self.live._send_bark_notification.side_effect=[True,False]
        result=self.turn('人工')
        self.assertEqual(sorted(r['state'] for r in self.svc.query('SELECT state FROM support_receipts WHERE task_id IS NOT NULL')),['accepted','ambiguous'])
        asyncio.run(self.svc.notify(self.live,result['task_id']))
        self.assertEqual(self.live._send_bark_notification.await_count,2)

    def test_closed_resolution_enters_review_once_and_preserves_action_history(self):
        self.orders()
        tid=self.turn('人工')['task_id']
        self.svc.update_task(tid,self.owner,'claimed')
        self.svc.update_task(tid,self.owner,'closed','打开商品页查看使用步骤')
        self.svc.update_task(tid,self.owner,'closed','重复提交')
        rows=self.db.conn.execute("SELECT source,status,answers_json FROM ai_faq_entries WHERE source='human_handoff'").fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][1],'draft')
        self.assertEqual(self.db.get_published_ai_faq_entries('A'),[])
        evidence=json.loads(self.svc.task(tid,self.owner)['evidence'])
        self.assertEqual([x['action'] for x in evidence['actions']],['claimed','closed'])
        self.assertIsNotNone(evidence['faq_review_entry_id'])

    def test_changed_channel_requires_new_receipt_and_disables_only_handoff(self):
        self.db.set_message_notification('A',self.c1,True,self.owner,True)
        res=self.client.put(f'/support/channels/{self.c1}',json={'name':'updated','type':'bark','config':{'device_key':'new-key'}})
        self.assertEqual(res.status_code,200)
        binding=self.svc.query("SELECT enabled,ai_handoff_enabled FROM message_notifications WHERE cookie_id='A'")[0]
        self.assertEqual(binding,{'enabled':1,'ai_handoff_enabled':0})
        self.assertEqual(self.client.put('/support/accounts/A/notifications',json={'channel_id':self.c1,'ai_handoff_enabled':True}).status_code,400)

    def test_channel_confirmation_required_and_task_close_api(self):
        now=__import__('time').time()
        with self.db.conn:
            self.db.conn.execute("INSERT INTO support_receipts(id,channel_id,state,created_at,updated_at) VALUES('test',?,'accepted',?,?)",(self.c1,now,now))
        self.assertEqual(self.client.post('/support/receipts/test/confirm').status_code,200)
        self.assertEqual(self.client.put('/support/accounts/A/notifications',json={'channel_id':self.c1,'ai_handoff_enabled':True}).status_code,200)
        t=self.turn('人工')['task_id']
        self.assertEqual(self.client.post('/support/tasks/'+t,json={'action':'close','resolution':'已处理'}).status_code,200)
        self.assertIsNone(self.svc.active('A','CHAT'))

    def test_unbind_only_removes_current_store_binding(self):
        self.db.set_message_notification('B', self.c1, False, self.owner)
        self.assertEqual(self.client.delete(f'/support/accounts/A/notifications/{self.c1}').status_code, 200)
        rows=self.db.conn.execute('SELECT cookie_id FROM message_notifications WHERE channel_id=? ORDER BY cookie_id',(self.c1,)).fetchall()
        self.assertEqual([r[0] for r in rows], ['B'])


if __name__=='__main__':unittest.main()
