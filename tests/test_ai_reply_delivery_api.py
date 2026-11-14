"""回复处理只读接口：真实临时库、归属隔离和脱敏边界。"""

import json
import sqlite3
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

from ai_reply_delivery_api import install
from services.ai_conversation_state import AIConversationStateService, migrate as migrate_state
from services.ai_reply_delivery import AIReplyDeliveryService, migrate as migrate_delivery


class ReplyDeliveryAPITests(unittest.TestCase):
    def setUp(self):
        self.db = SimpleNamespace(conn=sqlite3.connect(':memory:', check_same_thread=False), lock=threading.RLock())
        self.db.conn.executescript('''
            CREATE TABLE cookies(id TEXT PRIMARY KEY,user_id INTEGER);
            CREATE TABLE item_info(cookie_id TEXT,item_id TEXT);
            CREATE TABLE ai_reply_settings(cookie_id TEXT PRIMARY KEY,ai_enabled INTEGER);
            CREATE TABLE system_settings(key TEXT PRIMARY KEY,value TEXT);
            INSERT INTO cookies VALUES('owned-account',1),('other-account',2);
            INSERT INTO item_info VALUES('owned-account','item-owned'),('other-account','item-other');
            INSERT INTO ai_reply_settings VALUES('owned-account',1),('other-account',1);
        ''')
        migrate_state(self.db.conn.cursor())
        migrate_delivery(self.db.conn.cursor())
        self.db.conn.execute('INSERT INTO system_settings VALUES(?,?)', (
            'ai_reply_repair_rollout', json.dumps({'mode': 'on', 'accounts': [
                {'user_id': 1, 'account_id': 'owned-account'}, {'user_id': 2, 'account_id': 'other-account'},
            ]})))
        self.db.conn.commit()
        self.mode = patch.dict('os.environ', {
            'AI_REPLY_CONVERSATION_QUALITY_MODE': 'on',
            'AI_REPLY_CONVERSATION_QUALITY_ACCOUNTS': 'owned-account,other-account',
        })
        self.mode.start()
        state = AIConversationStateService(self.db)
        for cookie, item, buyer, event, content in [
            ('owned-account', 'item-owned', 'private-buyer-a', 'event-a', '有额度，联系 fixture@example.test https://example.test/private 验证码:123456'),
            ('other-account', 'item-other', 'private-buyer-b', 'event-b', '其他租户的提问'),
        ]:
            state.record_inbound(cookie_id=cookie, chat_id='chat-'+cookie, buyer_id=buyer,
                                 item_id=item, event_id=event, content=content)
        self.current_user = {'user_id': 1}

        async def auth():
            if self.current_user is None:
                raise HTTPException(status_code=401, detail='请登录')
            return self.current_user

        router = APIRouter()
        install(router, auth, lambda: self.db)
        install(router, auth, lambda: self.db)
        self.assertEqual(len(router.routes), 1)
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.mode.stop()
        self.db.conn.close()

    def get(self, cookie='owned-account', **params):
        return self.client.get('/api/ai-replies/processing', params={'cookie_id': cookie, **params})

    def test_owned_records_are_redacted_and_tenant_scoped(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['enabled'])
        self.assertTrue(payload['ai_enabled'])
        self.assertEqual(len(payload['items']), 1)
        serialized = json.dumps(payload, ensure_ascii=False)
        for secret in ['private-buyer', 'chat-owned', 'event-a', 'item-owned', 'fixture@example.test', 'https://example.test', '123456', '其他租户']:
            self.assertNotIn(secret, serialized)
        for name in ['state', 'stage', 'reason', 'question_preview', 'attempts']:
            self.assertIn(name, payload['items'][0])

    def test_unknown_and_other_owner_have_same_response(self):
        other, missing = self.get('other-account'), self.get('missing-account')
        self.assertEqual(other.status_code, 404)
        self.assertEqual((other.status_code, other.json()), (missing.status_code, missing.json()))

    def test_authentication_is_required(self):
        self.current_user = None
        self.assertEqual(self.get().status_code, 401)

    def test_transferred_account_does_not_expose_prior_owner_records(self):
        self.db.conn.execute("UPDATE cookies SET user_id=3 WHERE id='owned-account'")
        self.db.conn.commit()
        self.assertEqual(self.get().status_code, 404)
        self.current_user = {'user_id': 3}
        result = self.get()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['items'], [])
        self.assertEqual(AIReplyDeliveryService(self.db).recent('owned-account', 1), [])

    def test_read_requests_do_not_claim_or_recover_jobs(self):
        before = self.db.conn.execute('SELECT * FROM ai_reply_jobs ORDER BY id').fetchall()
        for _ in range(2):
            self.assertEqual(self.get().status_code, 200)
        self.assertEqual(before, self.db.conn.execute('SELECT * FROM ai_reply_jobs ORDER BY id').fetchall())

    def test_invalid_limits_are_rejected(self):
        for limit in [0, 101, -1]:
            with self.subTest(limit=limit):
                self.assertEqual(self.get(limit=limit).status_code, 422)

    def test_missing_schema_is_not_reported_as_empty_success(self):
        self.db.conn.execute('DROP TABLE ai_reply_jobs')
        self.db.conn.commit()
        result = self.get()
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()['detail'], '回复处理记录暂不可用')


if __name__ == '__main__':
    unittest.main()
