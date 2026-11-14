"""session-refresh 端点的会话状态安全护栏。

背景（2026-08-29 线上事故）：账号「寻艺服务」连续两次扫码成功后仍显示「登录状态
已过期」，监听器与订单同步被全部跳过。根因是本端点把「缺续期设备绑定」当成「会话
过期」写进了 account_session_refresh_status，覆盖掉刚扫码成功的 success，并触发
全系统的人工重登闸门。事后用 mtop 直连探测证实该账号会话一直是活的。

前端把「立即刷新 Cookie」点亮的依据是 auto_refresh_supported，而它认的是
has_l3_memory；后端却只认浏览器插件设备绑定。契约错配导致按钮只在健康号上出现、
一点就把健康号打死。

这里锁死两条：
1. 缺设备绑定只能返回错误，绝不允许改写账号会话状态；
2. 有 L3 浏览器记忆时必须改走免密续签，而不是报错了事。
"""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import reply_server
from client_browser_login import ClientBrowserError


def _call(cookie_id="acct-1", user_id=7):
    return asyncio.run(
        reply_server.refresh_account_session(
            cookie_id, current_user={"user_id": user_id}
        )
    )


class SessionRefreshBindingTests(unittest.TestCase):
    def setUp(self):
        self.db = Mock()
        self.db.create_client_renewal_task = Mock(
            side_effect=ClientBrowserError(
                "账号尚未绑定可用续期设备",
                error_code="client_device_binding_required",
                http_status=409,
            )
        )
        self.db.get_cookie_details = Mock(return_value={"has_l3_memory": 0})
        self.db.update_account_session_refresh = Mock(return_value=True)
        self.db.get_account_session_refresh = Mock(return_value={"state": "success"})

    def test_missing_binding_never_overwrites_session_state(self):
        with patch.object(reply_server, "db_manager", self.db), \
                patch.object(reply_server, "_require_owned_cookie", Mock()), \
                patch.object(
                    reply_server, "_current_session_refresh_status",
                    Mock(return_value={"state": "success"}),
                ):
            result = _call()

        self.db.update_account_session_refresh.assert_not_called()
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "client_device_binding_required")

    def test_l3_account_is_routed_to_passwordless_refresh(self):
        self.db.get_cookie_details = Mock(return_value={"has_l3_memory": 1})
        started = AsyncMock(return_value={"success": True, "status": "l3_renewed"})
        with patch.object(reply_server, "db_manager", self.db), \
                patch.object(reply_server, "_require_owned_cookie", Mock()), \
                patch.object(reply_server, "_start_l3_passwordless_refresh", started), \
                patch.object(
                    reply_server, "_current_session_refresh_status",
                    Mock(return_value={"state": "success"}),
                ):
            result = _call()

        started.assert_awaited_once_with("acct-1")
        self.db.update_account_session_refresh.assert_not_called()
        self.assertTrue(result["success"])


class L3PasswordlessRefreshSingletonTests(unittest.TestCase):
    """_start_l3_passwordless_refresh 必须经 cookie_manager.manager 单例调用。

    2026-08-30 线上 500：该函数把 cookie_manager 模块当 CookieManager 实例
    调用（漏写 .manager），点「免密续签」直接 AttributeError。上面的端点测试
    把本函数整体 Mock 掉了，模块级笔误从未被执行到；这里用只暴露 manager
    属性的严格桩跑真函数，笔误会当场炸红。
    """

    class _StrictModuleStub:
        """只有 manager 属性；对模块本身调实例方法立即 AttributeError。"""

        __slots__ = ("manager",)

        def __init__(self, manager):
            self.manager = manager

    def _run(self, manager):
        db = Mock()
        db.update_account_session_refresh = Mock(return_value=True)
        with patch.object(
            reply_server, "cookie_manager", self._StrictModuleStub(manager)
        ), patch.object(reply_server, "db_manager", db), patch.object(
            reply_server,
            "_current_session_refresh_status",
            Mock(return_value={"state": "success"}),
        ):
            result = asyncio.run(
                reply_server._start_l3_passwordless_refresh("acct-1")
            )
        return result, db

    def test_refresh_goes_through_manager_singleton(self):
        manager = Mock()
        manager.trigger_manual_l3_refresh = AsyncMock(
            return_value={"ok": True, "message": "免密续签成功"}
        )

        result, _ = self._run(manager)

        manager.trigger_manual_l3_refresh.assert_awaited_once_with("acct-1")
        self.assertTrue(result["success"])
        self.assertEqual(result["status"], "l3_renewed")

    def test_manager_not_ready_fails_without_touching_session_state(self):
        result, db = self._run(None)

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "cookie_manager_unavailable")
        db.update_account_session_refresh.assert_not_called()


class _FaithfulRefreshDB:
    """忠实读写 account_session_refresh_status 的假库。

    上面的用例整体 Mock 掉了 _current_session_refresh_status，于是它自己的判据
    从未被执行过——2026-08-31 的「需要开始一次验证」误判就是这么漏网的。
    这里让 update 真写进 dict、get 真读回来，判据必须自己跑一遍。
    """

    def __init__(self, **initial):
        self.status = {
            "state": "idle", "trigger": "", "message": "", "error_code": "",
            "expires_at": None, **initial,
        }
        self.active_task = None
        self.writes = []

    def get_account_session_refresh(self, cookie_id):
        return dict(self.status)

    def update_account_session_refresh(self, cookie_id, **fields):
        self.writes.append(fields)
        self.status.update(fields)
        return True

    def get_active_client_renewal_task(self, cookie_id):
        return dict(self.active_task) if self.active_task else None

    def get_cookie_details(self, cookie_id):
        return {}


class ClientDeviceRenewalStatusTests(unittest.TestCase):
    """客户端设备续期期间，服务端本就不该有浏览器 worker。

    2026-08-31 线上：点「刷新会话」后立刻显示「需要开始一次验证，当前没有正在
    运行的官方浏览器」。_current_session_refresh_status 把「注册表里没有活跃
    worker」直接当成「没人在验证」，可客户端设备续期的浏览器跑在用户自己的
    Chrome 插件里，注册表永远是空的——同一个请求里刚写下的 refreshing 被它
    当场翻成 action_required。改判据：先查 client_renewal_tasks。
    """

    def _status(self, db, *, registry_active=False):
        registry = Mock()
        registry.is_active = Mock(return_value=registry_active)
        registry.browser_active = Mock(return_value=registry_active)
        with patch.object(reply_server, "db_manager", db), \
                patch.object(reply_server, "active_refresh_registry", registry), \
                patch.object(
                    reply_server, "_remove_account_verification_images", Mock()
                ), \
                patch.object(
                    reply_server, "_latest_account_verification_image",
                    Mock(return_value=None),
                ):
            return reply_server._current_session_refresh_status("acct-1")

    def _pending_db(self, task_state="pending"):
        db = _FaithfulRefreshDB(
            state="refreshing",
            trigger="manual",
            message="已通知绑定的当前设备完成续期",
            error_code="client_device_renewal_pending",
        )
        db.active_task = {"task_id": "t-1", "state": task_state}
        return db

    def test_client_device_renewal_is_not_flagged_as_missing_browser(self):
        db = self._pending_db()

        result = self._status(db)

        self.assertEqual(result["state"], "refreshing")
        self.assertNotIn("没有正在运行的官方浏览器", result["message"])
        self.assertEqual(db.writes, [], "状态计算是只读投影，不得回写")

    def test_status_follows_the_live_client_task_state(self):
        seen = set()
        for task_state in ("pending", "claimed", "action_required", "validating"):
            with self.subTest(task_state=task_state):
                db = self._pending_db(task_state)

                result = self._status(db)

                self.assertEqual(result["state"], "refreshing")
                self.assertEqual(result["client_renewal_task_state"], task_state)
                self.assertTrue(result["message"])
                self.assertEqual(db.writes, [])
                seen.add(result["message"])
        self.assertEqual(len(seen), 4, "四种任务状态应各有各的文案")

    def test_unclaimed_client_device_task_falls_back_to_action_required(self):
        db = self._pending_db()
        db.active_task = None

        result = self._status(db)

        self.assertEqual(result["state"], "action_required")
        self.assertEqual(result["error_code"], "client_device_renewal_unclaimed")
        self.assertIn("有效期", result["message"])
        self.assertNotIn("没有正在运行的官方浏览器", result["message"])

    def test_server_side_refresh_without_worker_still_flips_to_action_required(self):
        # 护栏：豁免只对客户端设备续期开口。服务端浏览器真的掉了，
        # 仍必须翻成 action_required / browser_session_missing。
        db = _FaithfulRefreshDB(
            state="verification_required", trigger="manual", error_code="",
        )

        result = self._status(db)

        self.assertEqual(result["state"], "action_required")
        self.assertEqual(result["error_code"], "browser_session_missing")

    def test_active_server_worker_is_left_alone(self):
        db = _FaithfulRefreshDB(state="refreshing", trigger="manual", error_code="")

        result = self._status(db, registry_active=True)

        self.assertEqual(result["state"], "refreshing")
        self.assertEqual(db.writes, [])

    def test_refresh_endpoint_returns_refreshing_in_the_same_request(self):
        # 用户看到的就是这一步：点「刷新会话」，接口自己返回的 data 里
        # 却写着「需要开始一次验证」——同一个请求先写 refreshing，
        # 再被状态计算当场翻掉。
        db = _FaithfulRefreshDB(state="success")
        db.create_client_renewal_task = Mock(
            return_value={"task_id": "t-1", "expires_at": 1e12}
        )
        db.get_active_client_renewal_task = Mock(
            return_value={"task_id": "t-1", "state": "pending"}
        )
        registry = Mock()
        registry.is_active = Mock(return_value=False)
        registry.browser_active = Mock(return_value=False)
        with patch.object(reply_server, "db_manager", db), \
                patch.object(reply_server, "active_refresh_registry", registry), \
                patch.object(reply_server, "_require_owned_cookie", Mock()), \
                patch.object(
                    reply_server, "_latest_account_verification_image",
                    Mock(return_value=None),
                ):
            result = _call(cookie_id="acct-1")

        self.assertTrue(result["success"])
        self.assertEqual(result["status"], "client_device_pending")
        self.assertEqual(result["data"]["state"], "refreshing")
        self.assertNotIn("没有正在运行的官方浏览器", result["data"]["message"])
        self.assertEqual(
            [w["state"] for w in db.writes], ["refreshing"],
            "整个请求只应写一次状态；再写第二次就是当场自我推翻",
        )


if __name__ == "__main__":
    unittest.main()
