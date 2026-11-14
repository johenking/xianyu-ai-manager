import os
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from ai_provider_service import (
    PROVIDER_MODEL_MAX_COUNT,
    ProviderTestTokenStore,
    discover_provider_models,
    extract_gemini_models,
    extract_openai_models,
    normalize_provider_models,
    test_provider_reply as run_provider_reply_test,
)
from ai_reply_engine import AIReplyEngine
from db_manager import DBManager
from XianyuAutoAsync import XianyuLive
import reply_server
from utils.outbound_http import OutboundRequestError, PublicHTTPResponse


def _response(payload, status=200):
    return PublicHTTPResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload).encode("utf-8"),
    )


class AIProviderDatabaseTests(unittest.TestCase):
    def setUp(self):
        handle, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = DBManager(self.db_path)
        with self.db.lock:
            self.db.conn.execute(
                "INSERT OR IGNORE INTO users (id, username, email, password_hash) VALUES (2, 'other', 'other@example.com', 'x')"
            )
            self.db.conn.execute(
                "INSERT INTO cookies (id, value, user_id, remark) VALUES ('account-1', 'cookie-value', 1, '主账号')"
            )
            self.db.conn.commit()

    def tearDown(self):
        self.db.conn.close()
        os.unlink(self.db_path)

    def test_provider_profile_crud_is_user_scoped_and_key_is_masked(self):
        profile_id = self.db.create_ai_provider_profile(1, {
            "name": "OpenRouter",
            "provider_type": "openai_compatible",
            "preset": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": "sk-secret-value",
            "default_model": "openai/gpt-4.1-mini",
        })

        public_profile = self.db.get_ai_provider_profile(profile_id, 1)
        private_profile = self.db.get_ai_provider_profile(profile_id, 1, include_secret=True)

        self.assertNotIn("sk-secret-value", str(public_profile))
        self.assertTrue(public_profile["api_key_configured"])
        self.assertTrue(public_profile["api_key_masked"].endswith("alue"))
        self.assertEqual(private_profile["api_key"], "sk-secret-value")
        self.assertIsNone(self.db.get_ai_provider_profile(profile_id, 2))
        self.assertEqual(self.db.list_ai_provider_profiles(2), [])

    def test_referenced_provider_cannot_be_deleted(self):
        profile_id = self.db.create_ai_provider_profile(1, {
            "name": "DeepSeek",
            "provider_type": "openai_compatible",
            "preset": "deepseek",
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-existing",
            "default_model": "deepseek-v4-flash",
        })
        self.db.save_ai_reply_settings("account-1", {
            "ai_enabled": True,
            "provider_profile_id": profile_id,
            "model_name": "deepseek-v4-flash",
        })

        with self.assertRaisesRegex(ValueError, "正在被账号使用"):
            self.db.delete_ai_provider_profile(profile_id, 1)

    def test_model_cache_is_persisted_and_scoped(self):
        profile_id = self.db.create_ai_provider_profile(1, {
            "name": "Cached",
            "provider_type": "openai_compatible",
            "preset": "custom",
            "base_url": "https://provider.example.test/v1",
            "api_key": "sk-cache",
            "default_model": "model-a",
            "models": ["model-z", "model-a", "model-a", "", "x" * 201],
        })

        profile = self.db.get_ai_provider_profile(profile_id, 1)
        self.assertEqual(profile["models"], ["model-a", "model-z"])
        self.assertIsNotNone(profile["models_cached_at"])

        updated = self.db.update_ai_provider_profile(profile_id, 1, {
            "models": ["model-c", "model-b", "model-c"],
            "default_model": "model-b",
        })
        self.assertEqual(updated["models"], ["model-b", "model-c"])
        preserved = self.db.update_ai_provider_profile(profile_id, 1, {"models": []})
        self.assertEqual(preserved["models"], ["model-b", "model-c"])
        self.assertIsNone(self.db.get_ai_provider_profile(profile_id, 2))

    def test_model_normalizer_handles_non_lists_without_leaking_values(self):
        self.assertEqual(normalize_provider_models(None), [])
        self.assertEqual(normalize_provider_models([" z ", "z", None]), ["z"])

    def test_legacy_migration_preserves_effective_account_configuration(self):
        self.db.set_system_setting("ai_api_key", "sk-legacy")
        self.db.set_system_setting("ai_api_url", "https://api.deepseek.com")
        self.db.set_system_setting("ai_model", "deepseek-v4-flash")
        self.db.save_ai_reply_settings("account-1", {
            "ai_enabled": True,
            "model_name": "deepseek-v4-flash",
            "api_key": "",
            "base_url": "https://api.deepseek.com",
        })
        before = self.db.get_ai_reply_settings("account-1")

        migrated = self.db.ensure_legacy_ai_provider_profiles(1)
        after = self.db.get_ai_reply_settings("account-1")

        self.assertEqual(migrated, 1)
        self.assertIsNotNone(after["provider_profile_id"])
        self.assertEqual(after["provider_type"], "openai_compatible")
        self.assertEqual(after["api_key"], before["api_key"])
        self.assertEqual(after["base_url"], before["base_url"])
        self.assertEqual(after["model_name"], before["model_name"])


class SiteDefaultProviderFallbackTests(unittest.TestCase):
    """代理（子账号）未配置 AI 时回退主站（admin）默认平台配置。

    产品决策（2026-08-29）：代理开箱即用主站的 AI Key，消耗主站配置。
    优先级：账号绑定平台 > 账号自有 Key > 站级共享（admin 默认已验证平台）> 系统全局。
    """

    def setUp(self):
        handle, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = DBManager(self.db_path)
        with self.db.lock:
            # user 1 是 DBManager 初始化自动创建的 admin；user 7 模拟代理
            self.db.conn.execute(
                "INSERT OR IGNORE INTO users (id, username, email, password_hash) VALUES (7, 'agent', 'agent@example.com', 'x')"
            )
            self.db.conn.execute(
                "INSERT INTO cookies (id, value, user_id, remark) VALUES ('agent-acc', 'cookie-value', 7, '代理账号')"
            )
            self.db.conn.commit()

    def tearDown(self):
        self.db.conn.close()
        os.unlink(self.db_path)

    def _create_admin_default_profile(self, **overrides):
        data = {
            "name": "主站 DeepSeek",
            "provider_type": "openai_compatible",
            "preset": "deepseek",
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-admin-shared",
            "default_model": "deepseek-chat",
            "is_default": True,
            "verification_status": "verified",
        }
        data.update(overrides)
        return self.db.create_ai_provider_profile(1, data)

    def test_agent_without_key_falls_back_to_site_default(self):
        self._create_admin_default_profile()
        self.db.save_ai_reply_settings("agent-acc", {"ai_enabled": True})

        got = self.db.get_ai_reply_settings("agent-acc")

        self.assertEqual(got["api_key"], "sk-admin-shared")
        self.assertEqual(got["base_url"], "https://api.deepseek.com")
        self.assertEqual(got["model_name"], "deepseek-chat")
        self.assertEqual(got["api_key_source"], "site")
        # 站级 profile 不属于代理，id 不能透出，否则 PUT 属主校验会拒绝保存
        self.assertIsNone(got["provider_profile_id"])
        self.assertTrue(got["ai_enabled"])

    def test_agent_own_key_wins_over_site_default(self):
        self._create_admin_default_profile()
        self.db.save_ai_reply_settings("agent-acc", {
            "ai_enabled": True,
            "api_key": "sk-agent-own",
            "model_name": "agent-model",
            "base_url": "https://agent.example.com",
        })

        got = self.db.get_ai_reply_settings("agent-acc")

        self.assertEqual(got["api_key"], "sk-agent-own")
        self.assertEqual(got["base_url"], "https://agent.example.com")
        self.assertNotEqual(got.get("api_key_source"), "site")

    def test_unverified_admin_default_is_not_shared(self):
        self._create_admin_default_profile(verification_status="unverified")
        self.db.set_system_setting("ai_api_key", "sk-global")
        self.db.save_ai_reply_settings("agent-acc", {"ai_enabled": True})

        got = self.db.get_ai_reply_settings("agent-acc")

        self.assertEqual(got["api_key"], "sk-global")
        self.assertNotEqual(got.get("api_key_source"), "site")

    def test_account_without_settings_row_previews_site_default(self):
        self._create_admin_default_profile()

        got = self.db.get_ai_reply_settings("agent-acc")

        self.assertFalse(got["ai_enabled"])
        self.assertEqual(got["api_key"], "sk-admin-shared")
        self.assertEqual(got["api_key_source"], "site")

    def test_bulk_view_marks_site_source_without_leaking_secret(self):
        self._create_admin_default_profile()
        self.db.save_ai_reply_settings("agent-acc", {"ai_enabled": True})

        resolved = self.db.get_ai_reply_settings_for_user(7)
        view = resolved["agent-acc"]

        self.assertEqual(view["api_key_source"], "site")
        self.assertEqual(view["provider_name"], "主站 DeepSeek")
        self.assertIsNone(view["provider_profile_id"])
        self.assertTrue(view["has_effective_api_key"])
        self.assertEqual(view["api_key"], "")
        self.assertNotIn("sk-admin-shared", json.dumps(view, ensure_ascii=False))
        self.assertTrue(view["api_key_masked"])

    def test_stale_default_model_name_is_replaced_by_site_model(self):
        self._create_admin_default_profile(default_model="deepseek-reasoner")
        # save 的历史默认填充值不可信，应替换为站级模型
        self.db.save_ai_reply_settings("agent-acc", {
            "ai_enabled": True,
            "model_name": "deepseek-v4-flash",
        })

        got = self.db.get_ai_reply_settings("agent-acc")

        self.assertEqual(got["model_name"], "deepseek-reasoner")
        self.assertEqual(got["base_url"], "https://api.deepseek.com")


class AIProviderServiceTests(unittest.TestCase):
    def test_openai_model_list_is_normalized_and_sorted(self):
        result = extract_openai_models({"data": [{"id": "z-model"}, {"id": "a-model"}, {"id": "a-model"}]})
        self.assertEqual(result, ["a-model", "z-model"])

    def test_provider_model_list_is_bounded(self):
        result = extract_openai_models({
            "data": [
                {"id": f"model-{index:04d}"}
                for index in range(PROVIDER_MODEL_MAX_COUNT + 100)
            ]
        })

        self.assertEqual(len(result), PROVIDER_MODEL_MAX_COUNT)

    def test_gemini_model_list_keeps_only_generate_content_models(self):
        result = extract_gemini_models({
            "models": [
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
            ]
        })
        self.assertEqual(result, ["gemini-2.5-flash"])

    def test_test_token_is_bound_to_user_profile_and_model(self):
        store = ProviderTestTokenStore(ttl_seconds=60)
        token = store.issue(user_id=1, profile_id=9, model_name="deepseek-chat")

        self.assertTrue(store.consume(token, user_id=1, profile_id=9, model_name="deepseek-chat"))
        self.assertFalse(store.consume(token, user_id=1, profile_id=9, model_name="deepseek-reasoner"))
        other = store.issue(user_id=1, profile_id=9, model_name="deepseek-chat")
        self.assertFalse(store.consume(other, user_id=2, profile_id=9, model_name="deepseek-chat"))

    def test_test_token_store_is_globally_and_per_user_bounded(self):
        store = ProviderTestTokenStore(
            ttl_seconds=60,
            max_entries=3,
            max_entries_per_user=2,
        )
        first = store.issue(user_id=1, profile_id=1, model_name="model-a")
        second = store.issue(user_id=1, profile_id=1, model_name="model-b")
        third = store.issue(user_id=1, profile_id=1, model_name="model-c")
        fourth = store.issue(user_id=2, profile_id=2, model_name="model-d")

        self.assertFalse(store.consume(first, 1, 1, "model-a"))
        self.assertTrue(store.consume(second, 1, 1, "model-b"))
        self.assertTrue(store.consume(third, 1, 1, "model-c"))
        self.assertTrue(store.consume(fourth, 2, 2, "model-d"))

    def test_model_discovery_and_reply_test_use_guarded_public_requests(self):
        profile = {
            "provider_type": "openai_compatible",
            "preset": "custom",
            "base_url": "https://provider.example.test/v1",
            "api_key": "sk-secret",
        }
        with patch(
            "ai_provider_service.request_public_http_sync",
            side_effect=[
                _response({"data": [{"id": "model-b"}, {"id": "model-a"}]}),
                _response({"choices": [{"message": {"content": "连接成功"}}]}),
            ],
        ) as request_mock:
            models = discover_provider_models(profile)
            reply = run_provider_reply_test(profile, "model-a")

        self.assertEqual(models, ["model-a", "model-b"])
        self.assertEqual(reply, "连接成功")
        self.assertEqual(request_mock.call_count, 2)
        self.assertEqual(
            request_mock.call_args_list[0].kwargs["headers"]["Authorization"],
            "Bearer sk-secret",
        )
        self.assertTrue(
            all(call.kwargs["require_https"] for call in request_mock.call_args_list)
        )


class AIProviderRouteTests(unittest.TestCase):
    def _existing_profile(self):
        return {
            "id": 9,
            "user_id": 7,
            "name": "Saved provider",
            "provider_type": "openai_compatible",
            "preset": "custom",
            "base_url": "https://provider.example.test/v1",
            "default_model": "model-a",
            "api_key": "sk-saved",
            "models": ["model-a"],
        }

    def test_discovery_reuses_saved_key_and_returns_clean_models_only(self):
        payload = reply_server.AIProviderModelDiscoveryRequest(
            profile_id=9,
            provider_type="openai_compatible",
            base_url="https://provider.example.test/v1",
        )
        captured = {}

        def discover(profile):
            captured.update(profile)
            return ["model-z", "model-z", "", "x" * 201]

        with (
            patch.object(reply_server.db_manager, "get_ai_provider_profile", return_value=self._existing_profile()) as get_profile,
            patch.object(reply_server, "discover_provider_models", side_effect=discover),
            patch.object(reply_server, "_run_bounded_ai_call", side_effect=lambda _user_id, operation: operation()),
        ):
            result = reply_server.discover_ai_provider_models(payload, {"user_id": 7})

        get_profile.assert_called_once_with(9, 7, include_secret=True)
        self.assertEqual(result, {"models": ["model-z"]})
        self.assertEqual(captured["api_key"], "sk-saved")
        self.assertNotIn("api_key", result)

    def test_discovery_accepts_new_profile_credentials(self):
        payload = reply_server.AIProviderModelDiscoveryRequest(
            provider_type="openai_compatible",
            preset="custom",
            base_url="https://provider.example.test/v1",
            api_key="sk-new",
        )
        captured = {}

        def discover(profile):
            captured.update(profile)
            return ["model-a"]

        with (
            patch.object(reply_server.db_manager, "get_ai_provider_profile") as get_profile,
            patch.object(reply_server, "discover_provider_models", side_effect=discover),
            patch.object(reply_server, "_run_bounded_ai_call", side_effect=lambda _user_id, operation: operation()),
        ):
            result = reply_server.discover_ai_provider_models(payload, {"user_id": 7})

        get_profile.assert_not_called()
        self.assertEqual(result, {"models": ["model-a"]})
        self.assertEqual(captured["api_key"], "sk-new")

    def test_discovery_rejects_cross_user_profile_before_network_call(self):
        payload = reply_server.AIProviderModelDiscoveryRequest(profile_id=9)
        with (
            patch.object(reply_server.db_manager, "get_ai_provider_profile", return_value=None),
            patch.object(reply_server, "discover_provider_models") as discover,
            self.assertRaises(reply_server.HTTPException) as raised,
        ):
            reply_server.discover_ai_provider_models(payload, {"user_id": 8})

        self.assertEqual(raised.exception.status_code, 404)
        discover.assert_not_called()

    def test_empty_or_failed_discovery_does_not_write_cache(self):
        payload = reply_server.AIProviderModelDiscoveryRequest(profile_id=9)
        existing = self._existing_profile()
        with (
            patch.object(reply_server.db_manager, "get_ai_provider_profile", return_value=existing),
            patch.object(reply_server, "_run_bounded_ai_call", return_value=[]),
            patch.object(reply_server.db_manager, "update_ai_provider_models") as update_cache,
        ):
            self.assertEqual(
                reply_server.discover_ai_provider_models(payload, {"user_id": 7}),
                {"models": []},
            )
            update_cache.assert_not_called()

        with (
            patch.object(reply_server.db_manager, "get_ai_provider_profile", return_value=existing),
            patch.object(reply_server, "_run_bounded_ai_call", side_effect=RuntimeError("provider down")),
            patch.object(reply_server.db_manager, "update_ai_provider_models") as update_cache,
            self.assertRaises(reply_server.HTTPException) as raised,
        ):
            reply_server.discover_ai_provider_models(payload, {"user_id": 7})

        self.assertEqual(raised.exception.status_code, 400)
        update_cache.assert_not_called()

    def test_legacy_refresh_keeps_cached_models_on_empty_response(self):
        existing = {**self._existing_profile(), "models_cached_at": 123.0}
        with (
            patch.object(reply_server.db_manager, "get_ai_provider_profile", return_value=existing),
            patch.object(reply_server, "_run_bounded_ai_call", return_value=[]),
            patch.object(reply_server.db_manager, "update_ai_provider_models") as update_cache,
        ):
            result = reply_server.refresh_ai_provider_models(9, {"user_id": 7})

        self.assertEqual(result, {"models": ["model-a"], "cached_at": 123.0})
        update_cache.assert_not_called()

    def test_plaintext_provider_target_is_rejected_before_resolution(self):
        with self.assertRaises(OutboundRequestError) as raised:
            discover_provider_models({
                "provider_type": "openai_compatible",
                "base_url": "http://127.0.0.1/v1",
                "api_key": "sk-secret",
            })
        self.assertEqual(raised.exception.code, "insecure_transport_denied")

    def test_provider_profile_requires_clean_https_base_url(self):
        base = {
            "name": "Custom",
            "preset": "custom",
            "provider_type": "openai_compatible",
            "default_model": "model-a",
        }
        for url in (
            "http://api.example.test/v1",
            "https://user:secret@api.example.test/v1",
            "https://api.example.test/v1?token=secret",
        ):
            with self.subTest(url=url), self.assertRaises(reply_server.HTTPException):
                reply_server._normalize_provider_payload({**base, "base_url": url})


VISION_MODEL = "deepseek-v4-flash-vision-exp"


class AIProviderVisionModelRouteTests(unittest.TestCase):
    """vision_model 要能经接口存进去、读回来，且留空绝不被预设回填。"""

    def setUp(self):
        handle, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = DBManager(self.db_path)
        self._patcher = patch.object(reply_server, "db_manager", self.db)
        self._patcher.start()
        self.user = {"user_id": 1}

    def tearDown(self):
        self._patcher.stop()
        self.db.conn.close()
        os.unlink(self.db_path)

    def _create(self, **overrides):
        payload = reply_server.AIProviderProfileCreate(**{
            "name": "DeepSeek",
            "provider_type": "openai_compatible",
            "preset": "deepseek",
            "base_url": "https://api.deepseek.com",
            "api_key": "sk-test-key",
            "default_model": "deepseek-v4-flash",
            **overrides,
        })
        return reply_server.create_ai_provider(payload, self.user)

    def _update(self, profile_id, **fields):
        return reply_server.update_ai_provider(
            profile_id, reply_server.AIProviderProfileUpdate(**fields), self.user
        )

    def test_create_persists_and_returns_vision_model(self):
        created = self._create(name="视觉平台", vision_model=VISION_MODEL)

        self.assertEqual(created["vision_model"], VISION_MODEL)
        self.assertEqual(
            self.db.get_ai_provider_profile(created["id"], 1)["vision_model"],
            VISION_MODEL,
        )

    def test_blank_vision_model_is_never_backfilled_from_the_preset(self):
        """default_model 空值会回退预设默认模型；vision_model 绝不许照抄这个行为。"""
        for preset in ("deepseek", "openai", "custom"):
            with self.subTest(preset=preset):
                created = self._create(name=f"纯文本-{preset}", preset=preset)
                self.assertEqual(created["vision_model"], "")
                self.assertNotEqual(created["default_model"], "")

    def test_update_sets_then_clears_vision_model(self):
        profile_id = self._create(name="平台")["id"]

        self.assertEqual(self._update(profile_id, vision_model=VISION_MODEL)["vision_model"], VISION_MODEL)
        self.assertEqual(self._update(profile_id, vision_model="")["vision_model"], "")

    def test_update_without_the_field_keeps_the_current_value(self):
        profile_id = self._create(name="平台", vision_model=VISION_MODEL)["id"]

        updated = self._update(profile_id, name="改个名字")

        self.assertEqual(updated["name"], "改个名字")
        self.assertEqual(updated["vision_model"], VISION_MODEL)

    def test_list_endpoint_exposes_vision_model(self):
        self._create(name="视觉平台", vision_model=VISION_MODEL)

        providers = reply_server.list_ai_providers(self.user)["providers"]

        self.assertEqual([item["vision_model"] for item in providers], [VISION_MODEL])

    def test_vision_model_length_is_bounded_like_default_model(self):
        with self.assertRaises(ValidationError):
            reply_server.AIProviderProfileCreate(
                name="超长",
                base_url="https://api.deepseek.com",
                api_key="sk-test-key",
                vision_model="v" * (reply_server.AI_MODEL_NAME_MAX_LENGTH + 1),
            )


class AIReplyOutboundTests(unittest.TestCase):
    def test_runtime_openai_compatible_call_uses_guarded_request(self):
        engine = AIReplyEngine()
        settings = {
            "model_name": "custom-model",
            "base_url": "https://provider.example.test/v1",
            "api_key": "sk-secret",
        }
        with patch(
            "ai_reply_engine.request_public_http_sync",
            return_value=_response({"choices": [{"message": {"content": "回复内容"}}]}),
        ) as request_mock:
            result = engine._call_openai_api(
                object(),
                settings,
                [{"role": "user", "content": "你好"}],
            )

        self.assertEqual(result, "回复内容")
        self.assertEqual(
            request_mock.call_args.kwargs["headers"]["Authorization"],
            "Bearer sk-secret",
        )
        self.assertTrue(request_mock.call_args.kwargs["require_https"])
        self.assertNotIn("client", request_mock.call_args.kwargs)


class AIInteractiveBoundaryTests(unittest.TestCase):
    def test_provider_test_and_lab_payloads_have_hard_limits(self):
        with self.assertRaises(ValidationError):
            reply_server.AIProviderTestRequest(
                model_name="m" * (reply_server.AI_MODEL_NAME_MAX_LENGTH + 1)
            )
        with self.assertRaises(ValidationError):
            reply_server.AIReplyTestRequest(
                message="m" * (reply_server.AI_MESSAGE_MAX_LENGTH + 1)
            )
        with self.assertRaises(ValidationError):
            reply_server.AIReplyLabRequest(
                message="hello",
                training_rules=["rule"] * (reply_server.AI_TRAINING_RULE_MAX_COUNT + 1),
            )
        with self.assertRaises(ValidationError):
            reply_server.AIReplyLabRequest(
                message="hello",
                training_rules=[{
                    "scope": "item",
                    "text": "x" * (reply_server.AI_TRAINING_RULE_MAX_LENGTH + 1),
                }],
            )

    def test_interactive_work_rejects_saturation_and_times_out(self):
        executor = ThreadPoolExecutor(max_workers=1)
        global_slot = threading.BoundedSemaphore(1)
        per_user_slots = {}
        self.addCleanup(executor.shutdown, wait=True)
        with (
            patch.object(reply_server, "_ai_interactive_executor", executor),
            patch.object(reply_server, "_ai_interactive_global_slots", global_slot),
            patch.object(reply_server, "_ai_interactive_user_slots", per_user_slots),
            patch.object(reply_server, "AI_INTERACTIVE_TIMEOUT_SECONDS", 0.01),
        ):
            self.assertTrue(global_slot.acquire(blocking=False))
            try:
                with self.assertRaises(reply_server.HTTPException) as saturated:
                    reply_server._run_bounded_ai_call(1, lambda: "never")
            finally:
                global_slot.release()
            self.assertEqual(saturated.exception.status_code, 429)

            release = threading.Event()
            with self.assertRaises(reply_server.HTTPException) as timed_out:
                reply_server._run_bounded_ai_call(1, lambda: release.wait(0.2))
            self.assertEqual(timed_out.exception.status_code, 504)
            release.set()
            time.sleep(0.02)

    def test_lab_session_pruning_is_per_user_and_globally_bounded(self):
        now = time.time()
        sessions = {
            f"user-1-{index}": {
                "user_id": 1,
                "timestamp": now + index,
            }
            for index in range(5)
        }
        sessions["user-2"] = {"user_id": 2, "timestamp": now + 9}
        with (
            patch.object(reply_server, "ai_reply_lab_sessions", sessions),
            patch.object(reply_server, "AI_LAB_MAX_SESSIONS_PER_USER", 2),
            patch.object(reply_server, "AI_LAB_MAX_SESSIONS_GLOBAL", 3),
        ):
            reply_server._prune_ai_lab_sessions(now, user_id=1)

        self.assertLessEqual(len(sessions), 3)
        self.assertLessEqual(
            sum(1 for row in sessions.values() if row.get("user_id") == 1),
            2,
        )

    def test_ai_log_reference_never_contains_raw_identifier(self):
        raw = "real-account-and-item-identifier"
        reference = reply_server._ai_log_reference(raw, "account")

        self.assertNotIn(raw, reference)
        self.assertRegex(reference, r"^account_[0-9a-f]{10}$")


class LiveAIReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_reply_awaits_the_async_engine_wrapper(self):
        live = object.__new__(XianyuLive)
        live.cookie_id = "account-1"
        engine = Mock()
        engine.is_ai_enabled.return_value = True
        engine.generate_reply = Mock(
            side_effect=AssertionError("synchronous AI generation entered the event loop")
        )
        engine.generate_reply_async = AsyncMock(return_value="异步回复")

        with (
            patch("ai_reply_engine.ai_reply_engine", engine),
            patch("db_manager.db_manager.get_item_info", return_value=None),
        ):
            result = await live.get_ai_reply(
                "buyer",
                "buyer-1",
                "hello",
                "item-1",
                "chat-1",
            )

        self.assertEqual(result, "异步回复")
        engine.generate_reply_async.assert_awaited_once()
        engine.generate_reply.assert_not_called()

    async def test_live_message_reply_pipeline_uses_async_ai_generation(self):
        live = object.__new__(XianyuLive)
        live.cookie_id = "account-1"
        live.get_keyword_reply = AsyncMock(return_value=None)
        live.get_default_reply = AsyncMock(return_value=None)
        live.send_msg = AsyncMock()
        live.send_image_msg = AsyncMock()

        engine = Mock()
        engine.is_ai_enabled.return_value = True
        engine.generate_reply = Mock(
            side_effect=AssertionError("synchronous AI generation entered the event loop")
        )
        engine.generate_reply_async = AsyncMock(return_value="实时异步回复")
        websocket = object()

        with (
            patch("ai_reply_engine.ai_reply_engine", engine),
            patch("db_manager.db_manager.get_item_info", return_value=None),
            patch("XianyuAutoAsync.pause_manager.is_chat_paused", return_value=False),
            patch("XianyuAutoAsync.AI_REPLY_SHADOW_ENABLED", False),
            patch.dict("XianyuAutoAsync.AUTO_REPLY", {"enabled": True}),
        ):
            await live._process_chat_message_reply(
                {},
                websocket,
                "buyer",
                "buyer-1",
                "hello",
                "item-1",
                "chat-1",
                "2026-07-28 11:00:00",
            )

        engine.generate_reply_async.assert_awaited_once_with(
            message="hello",
            item_info={
                "title": "商品信息获取失败",
                "price": 0,
                "desc": "暂无商品描述",
            },
            chat_id="chat-1",
            cookie_id="account-1",
            user_id="buyer-1",
            item_id="item-1",
            skip_wait=True,
        )
        engine.generate_reply.assert_not_called()
        live.get_default_reply.assert_not_awaited()
        live.send_msg.assert_awaited_once_with(
            websocket,
            "chat-1",
            "buyer-1",
            "实时异步回复",
        )


if __name__ == "__main__":
    unittest.main()
