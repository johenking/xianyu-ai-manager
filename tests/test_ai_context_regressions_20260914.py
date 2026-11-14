"""Run with DB_PATH=:memory: to keep the default database isolated."""
import os
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


class ConversationContextRegressions(unittest.TestCase):
    def setUp(self):
        if os.environ.get('DB_PATH') != ':memory:':
            self.skipTest('Set DB_PATH=:memory: before importing the application')
        import ai_reply_engine as ai
        self.ai = ai
        self.connection = sqlite3.connect(':memory:')
        self.addCleanup(self.connection.close)
        self.connection.execute('''CREATE TABLE ai_conversations (
            id INTEGER PRIMARY KEY, chat_id TEXT, cookie_id TEXT, item_id TEXT,
            user_id TEXT, role TEXT, content TEXT, source TEXT,
            delivery_state TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        database = SimpleNamespace(conn=self.connection, lock=threading.RLock())
        self.database_patch = patch.object(ai, 'db_manager', database)
        self.database_patch.start()
        self.addCleanup(self.database_patch.stop)
        self.engine = ai.AIReplyEngine()

    def test_short_answer_keeps_the_assistant_question(self):
        self.connection.executemany('''INSERT INTO ai_conversations
            (chat_id,cookie_id,item_id,user_id,role,content,source,delivery_state)
            VALUES('chat-a','shop-a','item-a',?,?,?,?,?)''', [
                ('seller-a','assistant','你有没有额度？','assistant_generated','succeeded'),
                ('buyer-a','buyer','有','buyer','received'),
            ])
        history = self.engine._get_recent_buyer_fact_context(
            'chat-a', 'shop-a', 'item-a', 'buyer-a')
        facts = self.engine._extract_buyer_facts(history, '怎么买？')
        self.assertEqual(facts.get('quota_status'), 'has')

    def test_earlier_identical_words_are_not_removed(self):
        history = [
            {'role':'assistant','content':'你有没有额度？'},
            {'role':'buyer','content':'有'},
            {'role':'assistant','content':'有没有完成流程？'},
            {'role':'buyer','content':'有'},
        ]
        actual = self.engine._drop_current_message_from_context(history, '有')
        self.assertEqual(actual, history[:-1])

    def test_quality_model_envelope_preserves_reply_and_multiple_updates(self):
        raw = '''{"reply":"可以继续操作", "updates":[
            {"fact_kind":"invite_reward","quote":"邀请送500","value":{"status":"has","amount":500}},
            {"fact_kind":"actual_balance","quote":"余额0","value":{"status":"none","amount":0}}
        ]}'''
        reply, updates = self.engine._decode_quality_output(raw)
        self.assertEqual(reply, '可以继续操作')
        self.assertEqual([value['fact_kind'] for value in updates], ['invite_reward', 'actual_balance'])

    def test_quality_faq_scope_can_exclude_global_entries(self):
        from services.ai_conversation_reply import ConversationReplyCoordinator
        entries = [
            {'id': 1, 'item_id': '', 'answer': '全店旧话术'},
            {'id': 2, 'item_id': 'item-a', 'answer': '当前商品'},
            {'id': 3, 'item_id': 'item-b', 'answer': '其他商品'},
        ]
        scoped = ConversationReplyCoordinator.scoped_faq_entries(
            entries, 'item-a', include_global=False,
        )
        self.assertEqual([value['id'] for value in scoped], [2])


class ConversationQualityLiveEntryRegressions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if os.environ.get('DB_PATH') != ':memory:':
            self.skipTest('Set DB_PATH=:memory: before importing the application')
        import XianyuAutoAsync as live_module
        self.live_module = live_module
        self.live = object.__new__(live_module.XianyuLive)
        self.live.cookie_id = 'shop-a'
        self.live.myid = 'seller-a'
        self.live.last_ai_result = 'generated'
        self.live.get_keyword_reply = AsyncMock(return_value=None)
        self.live.get_faq_reply = AsyncMock(return_value=None)
        self.live.get_ai_reply = AsyncMock(return_value='正常回复')
        self.live.get_default_reply = AsyncMock(return_value=None)
        self.live.send_msg = AsyncMock(return_value={'code': 200, 'headers': {'mid': 'out-1'}})
        self.live.send_image_msg = AsyncMock()
        self.live._mark_ai_reply_delivery = AsyncMock()
        self.live._schedule_ai_shadow_reply = Mock()

    async def _run(self, *, current=True):
        event = SimpleNamespace(event_id='evt-1', generation=3, duplicate=False, mode='on')
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'shop-a',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch('support_handoff.SupportService.route', new=AsyncMock(return_value=None)),
            patch.object(self.live_module.pause_manager, 'is_chat_paused', return_value=False),
            patch.object(self.live_module.AIConversationStateService, 'is_current', return_value=current),
            patch.object(self.live_module.AIConversationStateService, 'set_pending_question', return_value=True) as pending,
            patch.object(self.live_module, 'AUTO_REPLY', {'enabled': True}),
        ):
            await self.live._process_chat_message_reply(
                {}, object(), 'buyer', 'buyer-a', '当前问题', 'item-a', 'chat-a', 'now',
                quality_event=event,
            )
        return pending

    async def test_ack_200_marks_succeeded_and_binds_pending_to_inbound_event(self):
        pending = await self._run(current=True)
        self.live.get_ai_reply.assert_awaited_once()
        kwargs = self.live.get_ai_reply.await_args.kwargs
        self.assertEqual(kwargs['event_id'], 'evt-1')
        self.assertEqual(kwargs['generation'], 3)
        self.live.send_msg.assert_awaited_once()
        self.assertTrue(self.live.send_msg.await_args.kwargs['wait_for_response'])
        self.live._mark_ai_reply_delivery.assert_awaited_once_with(
            'chat-a', 'item-a', '正常回复', 'succeeded', reply_to_id='evt-1',
        )
        pending.assert_called_once()
        self.assertEqual(pending.call_args.kwargs['event_id'], 'evt-1')
        self.assertEqual(pending.call_args.kwargs['generation'], 3)
        self.assertEqual(pending.call_args.kwargs['question_event_id'], 'out-1')

    async def test_stale_generation_is_discarded_before_platform_send(self):
        await self._run(current=False)
        self.live.send_msg.assert_not_awaited()
        self.live._mark_ai_reply_delivery.assert_awaited_once_with(
            'chat-a', 'item-a', '正常回复', 'failed', reply_to_id='evt-1',
        )

    async def test_ai_disabled_does_not_enter_provider(self):
        engine = Mock()
        engine.is_ai_enabled.return_value = False
        engine.generate_reply_async = AsyncMock(return_value='不应生成')
        with patch('ai_reply_engine.ai_reply_engine', engine):
            result = await self.live_module.XianyuLive.get_ai_reply(
                self.live,
                'buyer', 'buyer-a', '当前问题', 'item-a', 'chat-a',
            )
        self.assertIsNone(result)
        engine.generate_reply_async.assert_not_awaited()

    async def test_shadow_event_never_enters_formal_ai_metadata(self):
        event = SimpleNamespace(event_id='shadow-evt', generation=8, duplicate=False, mode='shadow')
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'shadow',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'shop-a',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch('support_handoff.SupportService.route', new=AsyncMock(return_value=None)),
            patch.object(self.live_module.pause_manager, 'is_chat_paused', return_value=False),
            patch.object(self.live_module, 'AUTO_REPLY', {'enabled': True}),
        ):
            await self.live._process_chat_message_reply(
                {}, object(), 'buyer', 'buyer-a', '当前问题', 'item-a', 'chat-a', 'now',
                quality_event=event,
            )
        kwargs = self.live.get_ai_reply.await_args.kwargs
        self.assertIsNone(kwargs.get('event_id'))
        self.assertEqual(kwargs.get('generation'), 8)

    async def test_support_stale_generation_is_blocked_before_send(self):
        event = SimpleNamespace(event_id='evt-support', generation=4, duplicate=False, mode='on')
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        engine._save_conversation_record.return_value = {'id': 9}
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'shop-a',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch('support_handoff.SupportService.route', new=AsyncMock(return_value={
                'reply': '支持回复', 'route': 'order_status', 'order_id': 'order-a',
            })),
            patch.object(self.live_module.pause_manager, 'is_chat_paused', return_value=False),
            patch.object(self.live_module.AIConversationStateService, 'is_current', return_value=False),
            patch.object(self.live_module, 'AUTO_REPLY', {'enabled': True}),
        ):
            await self.live._process_chat_message_reply(
                {}, object(), 'buyer', 'buyer-a', '订单怎么样', 'item-a', 'chat-a', 'now',
                quality_event=event,
            )
        self.live.send_msg.assert_not_awaited()
        engine._save_conversation_record.assert_not_called()

    async def test_support_generation_change_after_draft_cancels_transport(self):
        event = SimpleNamespace(event_id='evt-support', generation=4, duplicate=False, mode='on')
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        engine._save_conversation_record.return_value = {'id': 9}
        engine.mark_conversation_delivery.return_value = True
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'shop-a',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch('support_handoff.SupportService.route', new=AsyncMock(return_value={
                'reply': '支持回复', 'route': 'order_status', 'order_id': 'order-a',
            })),
            patch.object(self.live_module.pause_manager, 'is_chat_paused', return_value=False),
            patch.object(self.live_module.AIConversationStateService, 'is_current', side_effect=[True, False]),
            patch.object(self.live_module.AIConversationStateService, 'update_session', return_value=True),
            patch.object(self.live_module, 'AUTO_REPLY', {'enabled': True}),
        ):
            await self.live._process_chat_message_reply(
                {}, object(), 'buyer', 'buyer-a', '订单怎么样', 'item-a', 'chat-a', 'now',
                quality_event=event,
            )
        self.live.send_msg.assert_not_awaited()
        engine.mark_conversation_delivery.assert_called_once_with(
            'chat-a', 'shop-a', 'item-a', 'failed', record_id=9,
        )

    async def test_support_reply_records_selection_event_and_knowledge_version(self):
        event = SimpleNamespace(event_id='evt-support', generation=4, duplicate=False, mode='on')
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        engine._save_conversation_record.return_value = {'id': 9}
        engine.mark_conversation_delivery.return_value = True
        self.live.send_msg.return_value = {'code': 200, 'headers': {'mid': 'out-support'}}
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'shop-a',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch('support_handoff.SupportService.route', new=AsyncMock(return_value={
                'reply': '支持回复', 'route': 'order_status', 'order_id': 'order-a',
            })),
            patch.object(self.live_module.pause_manager, 'is_chat_paused', return_value=False),
            patch.object(self.live_module.AIConversationStateService, 'is_current', return_value=True),
            patch.object(self.live_module.AIConversationStateService, 'update_session', return_value=True) as update,
            patch.object(self.live_module.db_manager, 'get_ai_item_knowledge_profile', return_value={
                'published_version': 7, 'published': {'overview': [{'text': '知识'}]},
            }),
            patch.object(self.live_module, 'AUTO_REPLY', {'enabled': True}),
        ):
            await self.live._process_chat_message_reply(
                {}, object(), 'buyer', 'buyer-a', '订单怎么样', 'item-a', 'chat-a', 'now',
                quality_event=event,
            )
        selected_updates = [
            call for call in update.call_args_list
            if call.kwargs.get('selected_order_id') == 'order-a'
        ]
        self.assertEqual(len(selected_updates), 1)
        saved = engine._save_conversation_record.call_args
        self.assertEqual(saved.kwargs['reply_to_id'], 'evt-support')
        self.assertEqual(saved.kwargs['metadata']['generation'], 4)
        self.assertEqual(saved.kwargs['metadata']['buyer_id'], 'buyer-a')
        self.assertEqual(saved.kwargs['metadata']['knowledge_version'], 7)

    async def test_default_image_stale_generation_never_sends(self):
        event = SimpleNamespace(event_id='evt-image', generation=5, duplicate=False, mode='on')
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        self.live.get_ai_reply.return_value = None
        self.live.get_default_reply.return_value = {
            'text': '', 'image_url': 'https://gw.alicdn.com/example/default.png',
        }
        self.live._get_image_size_from_url = AsyncMock(return_value=(800, 600))
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'shop-a',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch('support_handoff.SupportService.route', new=AsyncMock(return_value=None)),
            patch.object(self.live_module.pause_manager, 'is_chat_paused', return_value=False),
            patch.object(self.live_module.AIConversationStateService, 'is_current', return_value=False),
            patch.object(self.live_module, 'AUTO_REPLY', {'enabled': True}),
        ):
            await self.live._process_chat_message_reply(
                {}, object(), 'buyer', 'buyer-a', '当前问题', 'item-a', 'chat-a', 'now',
                quality_event=event,
            )
        self.live.send_image_msg.assert_not_awaited()

    async def test_quality_keyword_path_does_not_fall_back_to_global_or_canonical_copy(self):
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        keywords = [
            {'keyword': '额度', 'reply': '全店旧话术', 'item_id': '', 'type': 'text', 'image_url': None},
            {'keyword': '额度', 'reply': '当前商品话术', 'item_id': 'item-a', 'type': 'text', 'image_url': None},
        ]
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'shop-a',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch.object(self.live_module.db_manager, 'get_default_reply', return_value={'enabled': False}),
            patch.object(self.live_module.db_manager, 'get_keywords_with_type', return_value=keywords),
        ):
            exact = await self.live_module.XianyuLive.get_keyword_reply(
                self.live, 'buyer', 'buyer-a', '额度在哪里看', 'item-a',
            )
            other = await self.live_module.XianyuLive.get_keyword_reply(
                self.live, 'buyer', 'buyer-a', '额度在哪里看', 'item-b',
            )
        self.assertEqual(exact, '当前商品话术')
        self.assertIsNone(other)

    async def test_force_default_still_suppresses_canonical_keyword_when_ai_disabled(self):
        engine = Mock()
        engine.is_ai_enabled.return_value = False
        with (
            patch.dict(os.environ, {
                'AI_REPLY_CONVERSATION_QUALITY_MODE': 'off',
                'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': '',
            }, clear=False),
            patch('ai_reply_engine.ai_reply_engine', engine),
            patch.object(self.live_module.db_manager, 'get_default_reply', return_value={'enabled': True}),
            patch.object(self.live_module.db_manager, 'get_keywords_with_type', return_value=[]),
        ):
            result = await self.live_module.XianyuLive.get_keyword_reply(
                self.live, 'buyer', 'buyer-a', '额度在哪里看', 'item-a',
            )
        self.assertIsNone(result)

    async def test_production_reply_account_event_seam_is_present(self):
        live = object.__new__(self.live_module.XianyuLive)
        live.cookie_id = 'ordinary-account'
        live.myid = 'seller-a'
        live.send_msg = AsyncMock()
        result = await live._reply_account_event({}, object(), None)
        self.assertFalse(result)
        live.send_msg.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
