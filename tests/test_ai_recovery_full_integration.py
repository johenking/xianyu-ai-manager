"""真实 DBManager/监听器/恢复账本集成；只替换模型和平台响应，不替换数据库。"""
import asyncio
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import uuid

_ROOT = Path(tempfile.mkdtemp(prefix='reliability-full-integration-'))
os.environ['DB_PATH'] = str(_ROOT / 'test.sqlite3')
for name in ('SYSTEM_SECRET_KEY_FILE', 'ACCOUNT_CREDENTIAL_KEY_FILE', 'AI_PROVIDER_KEY_FILE'):
    os.environ[name] = str(_ROOT / name.lower())
os.environ['LOGURU_LEVEL'] = 'ERROR'
os.chdir(_ROOT)

from db_manager import db_manager  # noqa: E402
from XianyuAutoAsync import XianyuLive  # noqa: E402
from services.ai_conversation_state import AIConversationStateService  # noqa: E402
from services.ai_reply_recovery import AIReplyRecoveryStore  # noqa: E402
from services.ai_reply_recovery_runtime import ReplyRecoveryRuntime, runtime_for  # noqa: E402
from services.ai_turn_budget import AITurnUnavailable  # noqa: E402


class FullRecoveryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cookie = 'recovery-fixture-' + uuid.uuid4().hex[:10]
        self.chat, self.buyer, self.item = 'fixture-chat', 'fixture-buyer', 'fixture-item'
        with db_manager.lock:
            user = db_manager.conn.execute('SELECT id FROM users WHERE is_active=1 ORDER BY id LIMIT 1').fetchone()
        self.assertIsNotNone(user)
        self.owner = int(user[0])
        self.assertTrue(db_manager.save_cookie(self.cookie, f'unb={self.cookie}; cookie2=fixture', user_id=self.owner))
        db_manager.save_item_basic_info(self.cookie, self.item, item_title='合成测试商品', item_detail='合成测试资料')
        with db_manager.lock, db_manager.conn:
            db_manager.conn.execute(
                'INSERT INTO ai_reply_settings(cookie_id,ai_enabled) VALUES(?,1) '
                'ON CONFLICT(cookie_id) DO UPDATE SET ai_enabled=1', (self.cookie,),
            )
        self.env = patch.dict(os.environ, {
            'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
            'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': self.cookie,
        })
        self.env.start(); self.addCleanup(self.env.stop)
        from config import AUTO_REPLY
        self.auto_reply = patch.dict(AUTO_REPLY, {'enabled': True})
        self.auto_reply.start(); self.addCleanup(self.auto_reply.stop)
        self.route = patch('support_handoff.SupportService.route', new=AsyncMock(return_value=None))
        self.route.start(); self.addCleanup(self.route.stop)
        self.state = AIConversationStateService(db_manager)
        self.store = AIReplyRecoveryStore(db_manager)
        self.live = object.__new__(XianyuLive)
        live = self.live
        live.cookie_id, live.user_id, live.myid = self.cookie, self.owner, 'fixture-seller'
        live.ws = SimpleNamespace(closed=False)
        live._websocket_bootstrap_active = False
        live.message_debounce_delay = 0
        live.last_ai_result = 'generated'
        live._chat_stability_policy = lambda: None
        live.get_keyword_reply = AsyncMock(return_value=None)
        live.get_faq_reply = AsyncMock(return_value=None)
        async def generated_fixture(*_args, **_kwargs):
            # 模型传输仍为合成响应，但保留真实生成入口应产生的 draft 行，
            # 以便旧版本也能识别发送前的不确定性标记。
            from ai_reply_engine import ai_reply_engine
            session = self.state.get_session(self.cookie, self.chat, self.buyer, self.item)
            record = ai_reply_engine._save_conversation_record(
                self.chat, self.cookie, self.buyer, self.item, 'assistant_generated', '合成测试回复',
                source='ai', delivery_state='draft', reply_to_id=session['latest_event_id'],
                metadata={'generation': session['generation'], 'buyer_id': self.buyer},
            )
            self.assertIsNotNone(record)
            return '合成测试回复'
        self.generated_fixture = generated_fixture
        live.get_ai_reply = AsyncMock(side_effect=generated_fixture)
        live.get_default_reply = AsyncMock(return_value=None)
        live._schedule_ai_shadow_reply = Mock()
        live._request_lwp_response = AsyncMock(return_value={'code': 200, 'headers': {'mid': 'fixture-ack'}})
        live._get_image_size_from_url = AsyncMock(return_value=(80, 80))
        self.registry = patch.dict(XianyuLive._instances, {self.cookie: live})
        self.registry.start(); self.addCleanup(self.registry.stop)

    async def asyncTearDown(self):
        await runtime_for(db_manager).stop()
        db_manager._reply_recovery_runtime = None

    def inbound(self, name='event-1', *, content='合成问题', images=None):
        return self.state.record_inbound(
            cookie_id=self.cookie, chat_id=self.chat, buyer_id=self.buyer, item_id=self.item,
            event_id=name, content=content, image_refs=images,
            metadata={'message_kind': 'customer_chat'},
        )

    async def process(self, event, *, content='合成问题', images=None):
        await self.live._process_chat_message_reply(
            {}, self.live.ws, '测试买家', self.buyer, content, self.item, self.chat,
            'fixture-time', images, None, event,
        )

    async def test_new_inbound_and_recovery_job_commit_together(self):
        event = self.inbound()
        job = self.store.get_event(self.cookie, event.event_id)
        self.assertEqual(job['generation'], event.generation)
        self.assertEqual(job['owner_user_id'], self.owner)
        self.assertEqual(job['message'], '合成问题')
        self.assertTrue(self.inbound().duplicate)
        with db_manager.lock:
            count = db_manager.conn.execute('SELECT COUNT(*) FROM reply_recovery_jobs WHERE cookie_id=?', (self.cookie,)).fetchone()[0]
        self.assertEqual(count, 1)

    async def test_enqueue_failure_rolls_back_inbound_and_generation(self):
        with patch('services.ai_reply_recovery.enqueue_txn', side_effect=RuntimeError('synthetic transaction fault')):
            with self.assertRaises(RuntimeError):
                self.inbound('fault-event')
        with db_manager.lock:
            count = db_manager.conn.execute('SELECT COUNT(*) FROM ai_conversations WHERE cookie_id=?', (self.cookie,)).fetchone()[0]
        self.assertEqual(count, 0)
        self.assertEqual(self.inbound().generation, 1)

    async def test_actual_listener_send_commits_fence_and_success(self):
        event = self.inbound()
        async def ack(*_args, **_kwargs):
            job = self.store.get_event(self.cookie, event.event_id)
            segments = self.store.get_segments(job['id'])
            self.assertEqual(segments[0]['state'], 'fenced')
            with db_manager.lock:
                legacy = db_manager.conn.execute(
                    "SELECT delivery_state FROM ai_conversations WHERE cookie_id=? AND reply_to_id=? "
                    "AND role IN ('assistant','assistant_generated') ORDER BY id DESC LIMIT 1",
                    (self.cookie, event.event_id),
                ).fetchone()
            self.assertEqual(legacy[0], 'ambiguous')
            return {'code': 200, 'headers': {'mid': 'fixture-ack'}}
        self.live._request_lwp_response.side_effect = ack
        await self.process(event)
        job = self.store.get_event(self.cookie, event.event_id)
        self.assertEqual(job['state'], 'succeeded')
        self.assertEqual(self.live._request_lwp_response.await_count, 1)
        await self.process(event)
        self.assertEqual(self.live._request_lwp_response.await_count, 1)

    async def test_actual_image_then_text_is_two_segments_not_early_complete(self):
        event = self.inbound()
        self.live.get_ai_reply.side_effect = None
        self.live.get_ai_reply.return_value = None
        self.live.get_default_reply.return_value = {'image_url': 'https://img.alicdn.com/fixture.jpg', 'text': '合成默认文字'}
        await self.process(event)
        job = self.store.get_event(self.cookie, event.event_id)
        segments = self.store.get_segments(job['id'])
        self.assertEqual([s['state'] for s in segments], ['succeeded', 'succeeded'])
        self.assertEqual(job['state'], 'succeeded')
        self.assertEqual(self.live._request_lwp_response.await_count, 2)

    async def test_generation_resource_failure_survives_runtime_replacement(self):
        event = self.inbound()
        self.live.get_ai_reply.side_effect = AITurnUnavailable('deadline')
        from services.chat_send_scheduler import NotSent
        with self.assertRaises(NotSent):
            await self.process(event)
        job = self.store.get_event(self.cookie, event.event_id)
        self.assertEqual(job['state'], 'waiting')
        self.live._request_lwp_response.assert_not_awaited()
        await runtime_for(db_manager).stop()
        db_manager._reply_recovery_runtime = ReplyRecoveryRuntime(db_manager)
        self.live.get_ai_reply.side_effect = self.generated_fixture
        with db_manager.lock, db_manager.conn:
            db_manager.conn.execute('UPDATE reply_recovery_jobs SET next_attempt_at=? WHERE id=?', (time.time() - 1, job['id']))
        await runtime_for(db_manager).execute(self.live, self.store.get_job(job['id']))
        self.assertEqual(self.store.get_job(job['id'])['state'], 'succeeded')
        self.assertEqual(self.live._request_lwp_response.await_count, 1)

    async def test_lost_ack_is_unknown_and_never_replayed(self):
        event = self.inbound()
        self.live._request_lwp_response.side_effect = RuntimeError('synthetic ACK loss')
        await self.process(event)
        job = self.store.get_event(self.cookie, event.event_id)
        self.assertEqual(job['state'], 'unknown')
        self.assertTrue(await self.live._durable_quality_reply_blocks_duplicate(
            chat_id=self.chat, buyer_id=self.buyer, item_id=self.item, event_id=event.event_id,
        ))
        self.live._request_lwp_response.side_effect = None
        await self.process(event)
        self.assertEqual(self.live._request_lwp_response.await_count, 1)

    async def test_new_generation_and_disabled_ai_do_not_resume(self):
        old = self.inbound()
        self.inbound('event-2', content='新问题')
        await self.process(old)
        self.assertEqual(self.store.get_event(self.cookie, old.event_id)['state'], 'superseded')
        with db_manager.lock, db_manager.conn:
            db_manager.conn.execute('UPDATE ai_reply_settings SET ai_enabled=0 WHERE cookie_id=?', (self.cookie,))
        await runtime_for(db_manager).execute(self.live, self.store.get_event(self.cookie, 'event-2'))
        self.assertEqual(self.store.get_event(self.cookie, 'event-2')['state'], 'disabled')
        self.live._request_lwp_response.assert_not_awaited()

    async def test_image_only_inbound_persists_exact_url_without_object_repr(self):
        images = [SimpleNamespace(url='https://img.alicdn.com/inbound-fixture.jpg')]
        event = self.inbound(content='', images=images)
        job = self.store.get_event(self.cookie, event.event_id)
        self.assertEqual(job['message'], '')
        self.assertEqual(job['image_refs'][0]['url'], images[0].url)

    async def test_global_reply_off_is_respected_by_durable_recovery(self):
        from config import AUTO_REPLY
        event = self.inbound()
        with patch.dict(AUTO_REPLY, {'enabled': False}):
            await self.process(event)
        self.assertEqual(self.store.get_event(self.cookie, event.event_id)['state'], 'disabled')
        self.live._request_lwp_response.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
