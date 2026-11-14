"""A shadow candidate may read context but cannot mutate formal state or send."""

import os
import json
from unittest.mock import patch

os.environ['DB_PATH'] = ':memory:'

from services.ai_conversation_state import AIConversationStateService
from test_ai_stage_playbook import StagePlaybookTestBase


class ConversationShadowReview(StagePlaybookTestBase):
    def counts(self):
        return {table: self.db.conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                for table in ('ai_conversations', 'ai_conversation_sessions', 'ai_conversation_facts', 'support_tasks')}

    def test_shadow_inbound_does_not_advance_formal_conversation_generation(self):
        self.db.conn.execute("INSERT OR IGNORE INTO item_info(cookie_id,item_id) VALUES('account-1','item-1')")
        self.db.conn.commit()
        before = self.counts()
        with patch.dict(os.environ, {'AI_REPLY_CONVERSATION_QUALITY_MODE': 'shadow',
                                    'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'account-1'}):
            AIConversationStateService(self.db).record_inbound(
                cookie_id='account-1', chat_id='shadow-chat', buyer_id='buyer-1', item_id='item-1',
                event_id='shadow-source-1', content='邀请页面有500额度',
            )
        self.assertEqual(self.counts(), before)

    def test_quality_shadow_flag_alone_runs_candidate_without_writes(self):
        self.db.conn.execute("INSERT OR IGNORE INTO item_info(cookie_id,item_id) VALUES('account-1','item-1')")
        self.db.conn.commit()
        before = self.counts()
        expected = '请按当前商品说明完成操作。'
        with (
            patch.dict(os.environ, {'AI_REPLY_CONVERSATION_QUALITY_MODE': 'shadow',
                                    'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'account-1'}),
            patch.object(self.engine, 'prompt_v2_mode', return_value='off'),
            patch.object(self.engine, '_quota_memory_shadow_enabled', return_value=False),
            patch.object(self.engine, '_call_configured_model',
                         return_value=json.dumps({'reply': expected, 'updates': []}, ensure_ascii=False)) as model,
        ):
            reply = self.engine.generate_shadow_reply('怎么操作？', {'title': '合成商品', 'desc': '按说明操作'},
                                                       'shadow-chat', 'account-1', 'buyer-1', 'item-1')
        self.assertEqual(reply, expected)
        self.assertGreater(model.call_count, 0)
        self.assertEqual(self.counts(), before)
