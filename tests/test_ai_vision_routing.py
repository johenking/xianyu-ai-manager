"""视觉模型路由回归测试。

覆盖两件事：
1. `vision_model` 从 provider profile 一路带到 `get_ai_reply_settings` 的每一个返回分支；
2. 请求按 messages 里真实存在的 image_url 内容块选模型，带图走视觉模型、纯文本不受影响。
"""

import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from ai_reply_engine import AIReplyEngine
from db_manager import DBManager
from utils.outbound_http import PublicHTTPResponse
from utils.xianyu_message import IMAGE_PLACEHOLDER, ImageReference

VISION_MODEL = 'deepseek-v4-flash-vision-exp'
TEXT_MODEL = 'deepseek-v4-flash'

# get_ai_reply_settings 的全部返回分支，逐个用例对号入座。
SETTINGS_RETURN_BRANCHES = (
    'profile_bound',
    'account_row_site_fallback',
    'account_row_system_fallback',
    'no_account_row_site_fallback',
    'no_account_row_system_fallback',
    'exception_fallback',
)


def _chat_response(content='好的') -> PublicHTTPResponse:
    return PublicHTTPResponse(
        status=200,
        headers={'Content-Type': 'application/json'},
        body=json.dumps({
            'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}],
        }).encode('utf-8'),
    )


def _image_messages():
    return [
        {'role': 'system', 'content': '你是客服'},
        {'role': 'user', 'content': [
            {'type': 'text', 'text': '这个是什么'},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}},
        ]},
    ]


def _text_messages():
    return [
        {'role': 'system', 'content': '你是客服'},
        {'role': 'user', 'content': '这个还在吗'},
    ]


class VisionModelSettingsTests(unittest.TestCase):
    """任务 1：vision_model 落库并透出到每一个 settings 返回分支。"""

    def setUp(self):
        self._open_db()

    def tearDown(self):
        self._close_db()

    def _open_db(self):
        handle, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(handle)
        self.db = DBManager(self.db_path)
        with self.db.lock:
            self.db.conn.execute(
                "INSERT INTO cookies (id, value, user_id, remark) "
                "VALUES ('account-1', 'cookie-value', 1, '主账号')"
            )
            self.db.conn.commit()

    def _close_db(self):
        self.db.conn.close()
        os.unlink(self.db_path)

    def _reset_db(self):
        """分支之间必须互相隔离：站级平台和账号设置行都会改变命中的分支。"""
        self._close_db()
        self._open_db()

    def _make_profile(self, name, vision_model='', is_default=False, verified=False):
        profile_id = self.db.create_ai_provider_profile(1, {
            'name': name,
            'provider_type': 'openai_compatible',
            'preset': 'deepseek',
            'base_url': 'https://api.deepseek.com',
            'api_key': 'sk-test-key',
            'default_model': TEXT_MODEL,
            'vision_model': vision_model,
            'is_default': is_default,
        })
        if verified:
            self.db.update_ai_provider_verification(profile_id, 1, 'verified', '')
        return profile_id

    def test_profile_roundtrips_vision_model(self):
        profile_id = self._make_profile('DeepSeek 视觉', vision_model=VISION_MODEL)

        self.assertEqual(
            self.db.get_ai_provider_profile(profile_id, 1)['vision_model'],
            VISION_MODEL,
        )
        self.assertEqual(
            self.db.list_ai_provider_profiles(1)[0]['vision_model'],
            VISION_MODEL,
        )

    def test_profile_without_vision_model_is_empty_string(self):
        profile_id = self._make_profile('DeepSeek 纯文本')

        self.assertEqual(self.db.get_ai_provider_profile(profile_id, 1)['vision_model'], '')

    def test_other_profile_fields_are_not_shifted_by_the_new_column(self):
        """位置取列回归：新列必须追加在 SELECT 末尾，否则这些字段会整体错位。"""
        profile_id = self._make_profile('DeepSeek 视觉', vision_model=VISION_MODEL)

        profile = self.db.get_ai_provider_profile(profile_id, 1)

        self.assertEqual(profile['default_model'], TEXT_MODEL)
        self.assertEqual(profile['base_url'], 'https://api.deepseek.com')
        self.assertEqual(profile['preset'], 'deepseek')
        self.assertEqual(profile['models'], [])
        self.assertEqual(profile['verification_status'], 'unverified')
        self.assertFalse(profile['is_default'])

    def test_update_persists_vision_model_and_keeps_it_when_absent(self):
        profile_id = self._make_profile('DeepSeek')

        self.db.update_ai_provider_profile(profile_id, 1, {
            'api_key_action': 'keep',
            'vision_model': VISION_MODEL,
        })
        self.assertEqual(
            self.db.get_ai_provider_profile(profile_id, 1)['vision_model'],
            VISION_MODEL,
        )

        self.db.update_ai_provider_profile(profile_id, 1, {'api_key_action': 'keep'})
        self.assertEqual(
            self.db.get_ai_provider_profile(profile_id, 1)['vision_model'],
            VISION_MODEL,
        )

    def test_bound_profile_branch_carries_vision_model(self):
        profile_id = self._make_profile('DeepSeek 视觉', vision_model=VISION_MODEL)
        self.db.save_ai_reply_settings('account-1', {
            'ai_enabled': True,
            'provider_profile_id': profile_id,
            'model_name': TEXT_MODEL,
        })

        settings = self.db.get_ai_reply_settings('account-1')

        self.assertEqual(settings['vision_model'], VISION_MODEL)
        self.assertEqual(settings['model_name'], TEXT_MODEL)

    def test_site_fallback_branch_carries_vision_model(self):
        """账号无自有 Key → 回退站级共享平台，视觉模型同样要带出来。"""
        self._make_profile('站级共享', vision_model=VISION_MODEL, is_default=True, verified=True)
        self.db.save_ai_reply_settings('account-1', {'ai_enabled': True, 'api_key': ''})

        settings = self.db.get_ai_reply_settings('account-1')

        self.assertEqual(settings['api_key_source'], 'site')
        self.assertEqual(settings['vision_model'], VISION_MODEL)

    def test_no_account_row_site_fallback_branch_carries_vision_model(self):
        self._make_profile('站级共享', vision_model=VISION_MODEL, is_default=True, verified=True)

        settings = self.db.get_ai_reply_settings('account-1')

        self.assertEqual(settings['api_key_source'], 'site')
        self.assertEqual(settings['vision_model'], VISION_MODEL)

    def test_system_fallback_branches_report_no_vision(self):
        """没有平台配置就没有视觉模型来源，必须是空串而不是缺键。"""
        self.db.save_ai_reply_settings('account-1', {
            'ai_enabled': True,
            'api_key': 'sk-account-own',
            'model_name': TEXT_MODEL,
        })
        self.assertEqual(self.db.get_ai_reply_settings('account-1')['vision_model'], '')

        self.assertEqual(self.db.get_ai_reply_settings('account-missing')['vision_model'], '')

    def test_exception_fallback_branch_carries_vision_model(self):
        with patch.object(
            DBManager, 'get_system_setting', side_effect=RuntimeError('boom')
        ):
            settings = self.db.get_ai_reply_settings('account-1')

        self.assertFalse(settings['ai_enabled'])
        self.assertEqual(settings['vision_model'], '')

    def test_every_settings_return_branch_contains_the_key(self):
        """六个 return 分支逐个走一遍，漏补任何一个都会在这里暴露。"""
        for branch in SETTINGS_RETURN_BRANCHES:
            with self.subTest(branch=branch):
                self._reset_db()
                settings = self._settings_for_branch(branch)
                self.assertIn('vision_model', settings)
                self.assertIsInstance(settings['vision_model'], str)

    def _settings_for_branch(self, branch):
        if branch == 'profile_bound':
            profile_id = self._make_profile('绑定平台', vision_model=VISION_MODEL)
            self.db.save_ai_reply_settings('account-1', {
                'ai_enabled': True, 'provider_profile_id': profile_id,
            })
            return self.db.get_ai_reply_settings('account-1')
        if branch == 'account_row_site_fallback':
            self._make_profile('站级', vision_model=VISION_MODEL, is_default=True, verified=True)
            self.db.save_ai_reply_settings('account-1', {'ai_enabled': True, 'api_key': ''})
            return self.db.get_ai_reply_settings('account-1')
        if branch == 'account_row_system_fallback':
            self.db.save_ai_reply_settings('account-1', {
                'ai_enabled': True, 'api_key': 'sk-account-own', 'model_name': TEXT_MODEL,
            })
            return self.db.get_ai_reply_settings('account-1')
        if branch == 'no_account_row_site_fallback':
            self._make_profile('站级', vision_model=VISION_MODEL, is_default=True, verified=True)
            return self.db.get_ai_reply_settings('account-1')
        if branch == 'no_account_row_system_fallback':
            return self.db.get_ai_reply_settings('account-1')
        with patch.object(DBManager, 'get_system_setting', side_effect=RuntimeError('boom')):
            return self.db.get_ai_reply_settings('account-1')

    def test_batch_display_settings_carry_vision_model(self):
        profile_id = self._make_profile('绑定平台', vision_model=VISION_MODEL)
        self.db.save_ai_reply_settings('account-1', {
            'ai_enabled': True, 'provider_profile_id': profile_id,
        })

        resolved = self.db.get_ai_reply_settings_for_user(1)

        self.assertEqual(resolved['account-1']['vision_model'], VISION_MODEL)


class VisionModelRoutingTests(unittest.TestCase):
    """任务 2：按 messages 里真实存在的图片内容块选模型。"""

    def setUp(self):
        self.engine = AIReplyEngine()
        self.settings = {
            'provider_type': 'openai_compatible',
            'model_name': TEXT_MODEL,
            'vision_model': VISION_MODEL,
            'base_url': 'https://api.deepseek.com',
            'api_key': 'sk-test-key',
        }

    def _sent_body(self, http_mock):
        return http_mock.call_args.kwargs['json_body']

    def test_image_request_is_routed_to_vision_model(self):
        with patch(
            'ai_reply_engine.request_public_http_sync', return_value=_chat_response()
        ) as http:
            self.engine._call_openai_api(None, self.settings, _image_messages())

        self.assertEqual(self._sent_body(http)['model'], VISION_MODEL)

    def test_text_request_keeps_the_configured_text_model(self):
        with patch(
            'ai_reply_engine.request_public_http_sync', return_value=_chat_response()
        ) as http:
            self.engine._call_openai_api(None, self.settings, _text_messages())

        self.assertEqual(self._sent_body(http)['model'], TEXT_MODEL)

    def test_vision_routing_keeps_deepseek_thinking_disabled(self):
        with patch(
            'ai_reply_engine.request_public_http_sync', return_value=_chat_response()
        ) as http:
            self.engine._call_openai_api(None, self.settings, _image_messages())

        self.assertEqual(self._sent_body(http)['thinking'], {'type': 'disabled'})

    def test_image_request_without_vision_model_is_not_sent(self):
        settings = {**self.settings, 'vision_model': ''}
        with (
            patch('ai_reply_engine.request_public_http_sync') as http,
            self.assertRaisesRegex(ValueError, 'no vision model'),
        ):
            self.engine._call_openai_api(None, settings, _image_messages())

        http.assert_not_called()

    def test_missing_vision_model_skips_the_image_download_entirely(self):
        settings = {**self.settings, 'vision_model': ''}
        with (
            patch('ai_reply_engine.request_public_http_sync') as http,
            self.assertRaisesRegex(ValueError, 'no vision model'),
        ):
            self.engine._prepare_image_parts(
                settings, [ImageReference('https://gw.alicdn.com/test/image.png')]
            )

        http.assert_not_called()

    def test_modality_is_read_from_messages_not_from_a_caller_flag(self):
        """调用方谎报没有图片也不管用：模型名只按 messages 实际内容决定。"""
        settings = {**self.settings, 'has_images': False, 'vision': False}
        with patch(
            'ai_reply_engine.request_public_http_sync', return_value=_chat_response()
        ) as http:
            self.engine._call_openai_api(None, settings, _image_messages())

        self.assertEqual(self._sent_body(http)['model'], VISION_MODEL)

    def test_rule_audit_call_stays_on_the_text_model(self):
        """主回复带图走视觉模型，其后不含图片的规则审计仍走文本模型。"""
        responses = [
            _chat_response('这是充电器'),
            _chat_response('{"results":[{"rule_id":1,"status":"followed","reason":"ok"}],"conflicts":[]}'),
        ]
        with (
            patch.object(self.engine, '_create_openai_client', return_value=Mock()),
            patch(
                'ai_reply_engine.request_public_http_sync', side_effect=responses
            ) as http,
        ):
            self.engine.generate_rule_checked_reply(
                settings=self.settings,
                cookie_id='account-1',
                messages=_image_messages(),
                buyer_message='这个是什么',
                rules=[{'id': 1, 'text': '不许承诺包邮'}],
                knowledge_text='',
                max_tokens=200,
                temperature=0.7,
            )

        models = [call.kwargs['json_body']['model'] for call in http.call_args_list]
        self.assertEqual(models, [VISION_MODEL, TEXT_MODEL])

    def test_pure_image_message_degrades_when_provider_has_no_vision_model(self):
        """端到端：平台没配视觉模型时不下载图片、直接回固定引导语。"""
        settings = {**self.settings, 'vision_model': ''}
        checked_reply = Mock(return_value={'reply': '不应走到模型', 'regenerated': False})
        save_record = Mock(return_value={'id': 1, 'created_at': '2026-09-01 10:00:00'})
        with (
            patch('ai_reply_engine.request_public_http_sync') as http,
            patch.object(self.engine, 'order_aware_enabled', return_value=True),
            patch.object(self.engine, 'is_ai_enabled', return_value=True),
            patch.object(
                self.engine, 'resolve_order_scope',
                return_value={'scope': 'legacy', 'order_id': None},
            ),
            patch.object(self.engine, 'detect_intent', return_value='default'),
            patch.object(self.engine, '_save_conversation_record', save_record),
            patch.object(self.engine, '_get_recent_user_messages', return_value=[]),
            patch.object(self.engine, '_record_shadow_metric'),
            patch.object(self.engine, 'generate_rule_checked_reply', checked_reply),
            patch('ai_reply_engine.db_manager.get_ai_reply_settings', return_value=settings),
        ):
            result = self.engine.generate_reply(
                message=IMAGE_PLACEHOLDER,
                item_info={'title': 'item', 'price': 1, 'desc': 'desc'},
                chat_id='chat-1',
                cookie_id='account-1',
                user_id='buyer-1',
                item_id='item-1',
                skip_wait=True,
                image_refs=[ImageReference('https://gw.alicdn.com/test/image.png')],
            )

        self.assertEqual(result, self.engine.NON_TEXT_GUIDANCE_REPLY)
        http.assert_not_called()
        checked_reply.assert_not_called()


if __name__ == '__main__':
    unittest.main()
