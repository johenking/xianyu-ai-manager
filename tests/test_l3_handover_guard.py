"""免密续签交接门禁与 device_id 连续性测试（2026-08-30 小梅掉线事故的机理修复）。

事故机理（复盘实证）：
1. `generate_device_id` 纯随机（user_id 形参不参与生成）→ 交接重建监听必换新 device_id；
2. `_update_cookies_and_restart` 的 runtime_state 只带旧 token 不带 device_id
   → 新监听拿「旧 token + 新 did」注册 WS → 401 device_id_or_appkey_is_not_equal；
3. 重连清 token 后用换发 jar 重探又被判过期 → 健康号被冻结转人工（14:19 小梅掉线）。

这里锁死的行为：
A. device_id 连续性——runtime_state 带 device_id 时构造函数必须沿用（token/did 成对旅行）；
B. 交接门禁——preflight_ws=True 时先用候选 jar 换 token + 真实 /reg 注册演练，
   任一步失败：不 CAS、不换监听、只记可重试失败（绝不冻结账号、绝不标过期）；
C. L3 两条换发路径（主动保活 / 重建附带换发）必须启用门禁；
   死会话恢复路径不启用（保持原语义，避免误拦仅剩的复活机会）。
"""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from utils.xianyu_session_probe import (
    PROBE_EXPIRED,
    SessionProbeResult,
    cookies_to_string as probe_cookies_to_string,
)
from utils.xianyu_utils import trans_cookies

from XianyuAutoAsync import XianyuLive


OLD_COOKIES = "unb=123; cookie2=old; _m_h5_tk=tk_old"
NEW_COOKIES = "unb=123; cookie2=new"

# 死会话独有、与旧 cookie2 绑定的会话一致性残留（小梅 session_expired 根因样本）。
OLD_COOKIES_WITH_RESIDUE = (
    "unb=123; cookie2=old; _m_h5_tk=tk_old; "
    "csg=old-csg; siv20=old-siv; JSESSIONID=old-js; "
    "ivActionType=old-iv; tmp0=old-tmp"
)


def _make_live(**overrides):
    """构造只带必要属性的实例，避开真实构造函数的登录与网络依赖。"""
    live = object.__new__(XianyuLive)
    live.cookie_id = "acct-guard"
    live.user_id = 7
    live.myid = "123"
    live.cookies_str = OLD_COOKIES
    live.cookies = trans_cookies(OLD_COOKIES)
    live.browser_user_agent = "UA-test"
    live.current_token = "token-old"
    live.last_token_refresh_time = 1000.0
    live.device_id = "did-old"
    live.last_l3_keepalive_time = 42.0
    live._safe_str = staticmethod(str)
    for key, value in overrides.items():
        setattr(live, key, value)
    return live


def _fake_db(revision=5):
    db = Mock()
    db.get_cookie_details = Mock(
        return_value={
            "user_id": 7,
            "cookie_revision": revision,
            "xianyu_unb": "123",
            "value": OLD_COOKIES,
            "browser_user_agent": "UA-db",
        }
    )
    db.compare_and_swap_cookie_session = Mock(
        return_value={"state": "updated", "cookie_revision": revision + 1}
    )
    db.update_account_session_refresh = Mock(return_value=True)
    db.get_account_proxy_config = Mock(return_value=None)
    return db


def _fake_db_with_value(value, revision=5):
    """复用 _fake_db，但让 get_cookie_details 返回指定的旧 jar 值。"""
    db = _fake_db(revision=revision)
    db.get_cookie_details = Mock(
        return_value={
            "user_id": 7,
            "cookie_revision": revision,
            "xianyu_unb": "123",
            "value": value,
            "browser_user_agent": "UA-db",
        }
    )
    return db


def _fake_manager():
    mgr = Mock()
    mgr.replace_cookie = AsyncMock(return_value={"status": "restarted"})
    return mgr


def _probe_ok(access_token="token-guard", cookies=None):
    return SessionProbeResult(
        status="success",
        cookies=cookies if cookies is not None else {"unb": "123", "cookie2": "probe"},
        access_token=access_token,
    )


def _probe_dead():
    return SessionProbeResult(
        status=PROBE_EXPIRED,
        cookies={},
        error_code="session_expired",
        message="登录已过期",
    )


class ResolveDeviceIdTests(unittest.TestCase):
    """A. device_id 连续性：token 与 did 必须成对旅行。"""

    def test_handoff_device_id_is_reused(self):
        self.assertEqual(
            XianyuLive._resolve_device_id({"device_id": "did-handoff"}, "123"),
            "did-handoff",
        )

    def test_missing_runtime_state_generates_fresh_did(self):
        did = XianyuLive._resolve_device_id(None, "123")
        self.assertTrue(did)
        # generate_device_id 形如 "<uuid>-<user_id>"，以真实实现为准
        self.assertTrue(did.endswith("-123"))

    def test_blank_handoff_value_falls_back_to_generated(self):
        did = XianyuLive._resolve_device_id({"device_id": "   "}, "123")
        self.assertTrue(did.strip())
        self.assertNotEqual(did, "   ")


class HandoffRuntimeStateTests(unittest.IsolatedAsyncioTestCase):
    """交接 runtime_state 必须携带与 token 配对的 device_id（小梅 401 的根因）。"""

    async def test_default_handoff_carries_current_device_id(self):
        live = _make_live()
        db = _fake_db()
        mgr = _fake_manager()
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr):
            updated = await live._update_cookies_and_restart(NEW_COOKIES)

        self.assertTrue(updated)
        kwargs = mgr.replace_cookie.await_args.kwargs
        runtime_state = kwargs["runtime_state"]
        self.assertEqual(runtime_state["device_id"], "did-old")
        self.assertEqual(runtime_state["current_token"], "token-old")

    async def test_access_token_handoff_still_carries_device_id(self):
        """带新 token 交接（轻量续期路径）：token 是用 self.device_id 探来的，did 必须同行。"""
        live = _make_live()
        db = _fake_db()
        mgr = _fake_manager()
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr):
            updated = await live._update_cookies_and_restart(
                NEW_COOKIES,
                access_token="token-fresh",
            )

        self.assertTrue(updated)
        runtime_state = mgr.replace_cookie.await_args.kwargs["runtime_state"]
        self.assertEqual(runtime_state["device_id"], "did-old")
        self.assertEqual(runtime_state["current_token"], "token-fresh")


class HandoverPreflightTests(unittest.IsolatedAsyncioTestCase):
    """B. 交接门禁：候选会话演练不过，旧会话必须原样保留。"""

    async def test_probe_failure_blocks_handover_and_keeps_old_session(self):
        live = _make_live()
        db = _fake_db()
        mgr = _fake_manager()
        probe = AsyncMock(return_value=_probe_dead())
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr), \
                patch("XianyuAutoAsync.probe_message_session_async", probe):
            updated = await live._update_cookies_and_restart(
                NEW_COOKIES,
                preflight_ws=True,
            )

        self.assertFalse(updated)
        mgr.replace_cookie.assert_not_awaited()
        db.compare_and_swap_cookie_session.assert_not_called()
        db.mark_cookie_expired.assert_not_called()
        # 只记一次可重试失败，绝不冻结
        states = [
            call.kwargs.get("state")
            for call in db.update_account_session_refresh.call_args_list
        ]
        self.assertIn("failed", states)
        self.assertNotIn("manual_reauth_required", states)
        self.assertNotIn("action_required", states)
        error_code = db.update_account_session_refresh.call_args.kwargs["error_code"]
        self.assertTrue(error_code.startswith("handover_preflight"))
        # 旧实例的会话状态未被改动
        self.assertEqual(live.cookies_str, OLD_COOKIES)
        self.assertEqual(live.current_token, "token-old")

    async def test_registration_failure_blocks_handover(self):
        """/reg 演练 401（小梅事故的直接症状）→ 拦下交接。"""
        live = _make_live()
        db = _fake_db()
        mgr = _fake_manager()
        probe = AsyncMock(return_value=_probe_ok())
        live._preflight_ws_registration = AsyncMock(
            return_value=(False, "handover_preflight_reg_code_401")
        )
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr), \
                patch("XianyuAutoAsync.probe_message_session_async", probe):
            updated = await live._update_cookies_and_restart(
                NEW_COOKIES,
                preflight_ws=True,
            )

        self.assertFalse(updated)
        mgr.replace_cookie.assert_not_awaited()
        db.compare_and_swap_cookie_session.assert_not_called()
        error_code = db.update_account_session_refresh.call_args.kwargs["error_code"]
        self.assertEqual(error_code, "handover_preflight_reg_code_401")

    async def test_identity_drift_in_probe_result_blocks_handover(self):
        live = _make_live()
        db = _fake_db()
        mgr = _fake_manager()
        probe = AsyncMock(
            return_value=_probe_ok(cookies={"unb": "999", "cookie2": "probe"})
        )
        live._preflight_ws_registration = AsyncMock(return_value=(True, ""))
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr), \
                patch("XianyuAutoAsync.probe_message_session_async", probe):
            updated = await live._update_cookies_and_restart(
                NEW_COOKIES,
                preflight_ws=True,
            )

        self.assertFalse(updated)
        mgr.replace_cookie.assert_not_awaited()
        error_code = db.update_account_session_refresh.call_args.kwargs["error_code"]
        self.assertEqual(error_code, "handover_preflight_identity_mismatch")

    async def test_preflight_success_hands_over_validated_pair(self):
        """门禁通过 → 交接必须携带演练验证过的 (token, device_id, jar) 三元组。"""
        live = _make_live()
        db = _fake_db()
        mgr = _fake_manager()
        probe_cookies = {"unb": "123", "cookie2": "probe", "_m_h5_tk": "tk_new"}
        probe = AsyncMock(return_value=_probe_ok(cookies=probe_cookies))
        live._preflight_ws_registration = AsyncMock(return_value=(True, ""))
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr), \
                patch("XianyuAutoAsync.probe_message_session_async", probe), \
                patch("XianyuAutoAsync.generate_device_id", return_value="did-guard"):
            updated = await live._update_cookies_and_restart(
                NEW_COOKIES,
                preflight_ws=True,
            )

        self.assertTrue(updated)
        # 探测必须用「即将交接的候选 jar + 门禁专用 did」
        probe_args = probe.await_args
        self.assertEqual(probe_args.kwargs.get("device_id"), "did-guard")
        merged_expected = probe_cookies_to_string(
            {**trans_cookies(OLD_COOKIES), **trans_cookies(NEW_COOKIES)}
        )
        self.assertEqual(probe_args.args[0], merged_expected)
        # /reg 演练必须用探测返回的 token 与同一个 did
        reg_args = live._preflight_ws_registration.await_args.args
        self.assertEqual(reg_args[1], "token-guard")
        self.assertEqual(reg_args[2], "did-guard")
        # CAS 与交接采用探测后的最新 jar
        final_jar = probe_cookies_to_string(probe_cookies)
        cas_kwargs = db.compare_and_swap_cookie_session.call_args.kwargs
        self.assertEqual(cas_kwargs["cookie_value"], final_jar)
        runtime_state = mgr.replace_cookie.await_args.kwargs["runtime_state"]
        self.assertEqual(runtime_state["current_token"], "token-guard")
        self.assertEqual(runtime_state["device_id"], "did-guard")

    async def test_no_preflight_keeps_recovery_semantics(self):
        """死会话恢复路径（不传 preflight_ws）：绝不发起探测演练。"""
        live = _make_live()
        db = _fake_db()
        mgr = _fake_manager()
        probe = AsyncMock(return_value=_probe_dead())
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr), \
                patch("XianyuAutoAsync.probe_message_session_async", probe):
            updated = await live._update_cookies_and_restart(NEW_COOKIES)

        self.assertTrue(updated)
        probe.assert_not_awaited()
        mgr.replace_cookie.assert_awaited_once()


class L3CallSitesRequestPreflightTests(unittest.IsolatedAsyncioTestCase):
    """C. L3 两条换发路径必须启用门禁。"""

    def _l3_live(self):
        live = _make_live()
        live.cookie_id = "acct-l3"
        live.l3_keepalive_lock = asyncio.Lock()
        live.cookie_refresh_lock = asyncio.Lock()
        live._update_cookies_and_restart = AsyncMock(return_value=True)
        return live

    @staticmethod
    def _l3_db(unb="123"):
        db = Mock()
        db.get_cookie_details = Mock(
            return_value={"has_l3_memory": 1, "xianyu_unb": unb}
        )
        db.mark_cookie_validated = Mock(return_value=True)
        db.get_account_proxy_config = Mock(return_value=None)
        db.record_proxy_probe = Mock(return_value=True)
        db.mark_l3_memory = Mock(return_value=True)
        return db

    async def test_keepalive_renewal_requests_preflight(self):
        live = self._l3_live()
        live._recover_via_passwordless_refresh = AsyncMock(
            return_value="unb=123; cookie2=renewed"
        )
        db = self._l3_db()
        registry = Mock()
        registry.is_active = Mock(return_value=False)
        with patch("XianyuAutoAsync.L3_KEEPALIVE_ENABLED", True), \
                patch("db_manager.db_manager", db), \
                patch("account_session_refresh.active_refresh_registry", registry):
            result = await live._execute_l3_keepalive(manual=True)

        self.assertTrue(result["ok"])
        kwargs = live._update_cookies_and_restart.await_args.kwargs
        self.assertTrue(kwargs.get("preflight_ws"))

    async def test_reseed_renewal_requests_preflight(self):
        live = self._l3_live()
        db = self._l3_db()
        seeded = SimpleNamespace(
            status="success",
            has_l3_memory=True,
            quick_entry_verified=True,
            cookies={"unb": "123", "cookie2": "renewed", "_m_h5_tk": "tk"},
            browser_user_agent="UA-seed",
            error_code="",
        )
        with patch("db_manager.db_manager", db), \
                patch(
                    "utils.xianyu_l3_memory.seed_profile_from_cookies",
                    Mock(return_value=seeded),
                ):
            await live._reseed_l3_memory("123")

        live._update_cookies_and_restart.assert_awaited_once()
        kwargs = live._update_cookies_and_restart.await_args.kwargs
        self.assertTrue(kwargs.get("preflight_ws"))


class MergePollutionStripTests(unittest.IsolatedAsyncioTestCase):
    """H4 合并污染修复：换发轮换了 cookie2 时，旧会话绑定残留必须被剔除。

    根因（2026-08-30 小梅 session_expired）：`merged = old; merged.update(incoming)`
    把 old 独有、incoming 未随之轮换的 csg/siv20 等会话一致性残留和新 cookie2 拼进
    同一罐 → mtop 校验整罐判「新 cookie2 + 旧 csg/siv20」不一致 → session_expired。
    """

    def _final_jar(self, db, mgr):
        """交接落库用的最终 jar（CAS cookie_value 与 replace_cookie 第二参必一致）。"""
        cas_value = db.compare_and_swap_cookie_session.call_args.kwargs["cookie_value"]
        replace_value = mgr.replace_cookie.await_args.args[1]
        self.assertEqual(cas_value, replace_value)
        return trans_cookies(cas_value)

    async def test_rotation_strips_stale_session_bound_residue(self):
        live = _make_live()
        db = _fake_db_with_value(OLD_COOKIES_WITH_RESIDUE)
        mgr = _fake_manager()
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr):
            updated = await live._update_cookies_and_restart(
                "unb=123; cookie2=rotated; _m_h5_tk=tk_new"
            )

        self.assertTrue(updated)
        jar = self._final_jar(db, mgr)
        for name in ("csg", "siv20", "JSESSIONID", "ivActionType", "tmp0"):
            self.assertNotIn(name, jar)  # 旧会话残留全部剔除
        self.assertEqual(jar["cookie2"], "rotated")  # 新会话身份保留
        self.assertEqual(jar["_m_h5_tk"], "tk_new")
        self.assertEqual(jar["unb"], "123")  # 长效身份锚保留

    async def test_no_rotation_keeps_existing_merge_semantics(self):
        """incoming 未换 cookie2（同值）→ 未发生换代，保持原合并语义、残留不动。"""
        live = _make_live()
        db = _fake_db_with_value(OLD_COOKIES_WITH_RESIDUE)
        mgr = _fake_manager()
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr):
            updated = await live._update_cookies_and_restart(
                "unb=123; cookie2=old; _m_h5_tk=tk_new"
            )

        self.assertTrue(updated)
        jar = self._final_jar(db, mgr)
        for name in ("csg", "siv20", "JSESSIONID", "ivActionType", "tmp0"):
            self.assertIn(name, jar)

    async def test_incoming_fresh_residue_value_is_preserved(self):
        """incoming 亲自带来同名会话 cookie（新值）→ 保留新值，只剔除纯旧残留。"""
        live = _make_live()
        db = _fake_db_with_value(OLD_COOKIES_WITH_RESIDUE)
        mgr = _fake_manager()
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr):
            updated = await live._update_cookies_and_restart(
                "unb=123; cookie2=rotated; csg=fresh-csg"
            )

        self.assertTrue(updated)
        jar = self._final_jar(db, mgr)
        self.assertEqual(jar.get("csg"), "fresh-csg")  # incoming 提供的同名值保留
        for name in ("siv20", "JSESSIONID", "ivActionType", "tmp0"):
            self.assertNotIn(name, jar)  # 其余纯旧残留剔除

    async def test_preflight_probe_receives_clean_jar(self):
        """门禁路径：真正决定 session_expired 的候选 jar 探测入口也必须已剔除残留。"""
        live = _make_live()
        db = _fake_db_with_value(OLD_COOKIES_WITH_RESIDUE)
        mgr = _fake_manager()
        probe = AsyncMock(
            return_value=_probe_ok(
                cookies={"unb": "123", "cookie2": "rotated", "_m_h5_tk": "tk_new"}
            )
        )
        live._preflight_ws_registration = AsyncMock(return_value=(True, ""))
        with patch("db_manager.db_manager", db), \
                patch("cookie_manager.manager", mgr), \
                patch("XianyuAutoAsync.probe_message_session_async", probe), \
                patch("XianyuAutoAsync.generate_device_id", return_value="did-guard"):
            updated = await live._update_cookies_and_restart(
                "unb=123; cookie2=rotated; _m_h5_tk=tk_new",
                preflight_ws=True,
            )

        self.assertTrue(updated)
        probe_jar = trans_cookies(probe.await_args.args[0])
        for name in ("csg", "siv20", "JSESSIONID", "ivActionType", "tmp0"):
            self.assertNotIn(name, probe_jar)
        self.assertEqual(probe_jar["cookie2"], "rotated")


class _FakeWebSocket:
    def __init__(self, frames):
        self._frames = list(frames)
        self.sent = []

    async def send(self, raw):
        self.sent.append(raw)

    async def recv(self):
        if not self._frames:
            await asyncio.sleep(3600)
        item = self._frames.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeConnectContext:
    def __init__(self, websocket):
        self._websocket = websocket

    async def __aenter__(self):
        return self._websocket

    async def __aexit__(self, *exc_info):
        return False


class PreflightWsRegistrationTests(unittest.IsolatedAsyncioTestCase):
    """/reg 演练本体：按 mid 对账应答，成功/失败/超时/连接异常四种归宿。"""

    def _live_with_ws(self, frames):
        live = _make_live()
        websocket = _FakeWebSocket(frames)
        live._create_websocket_connection = AsyncMock(
            return_value=_FakeConnectContext(websocket)
        )
        return live, websocket

    async def test_matching_mid_with_ok_code_passes(self):
        frames = [
            json.dumps({"headers": {"mid": "mid-other"}, "code": 500}),
            json.dumps({"headers": {"mid": "mid-guard"}, "code": 200}),
        ]
        live, websocket = self._live_with_ws(frames)
        with patch("XianyuAutoAsync.generate_mid", return_value="mid-guard"):
            ok, code = await live._preflight_ws_registration(
                NEW_COOKIES, "token-guard", "did-guard", "UA-test"
            )

        self.assertTrue(ok)
        self.assertEqual(code, "")
        sent = json.loads(websocket.sent[0])
        self.assertEqual(sent["lwp"], "/reg")
        self.assertEqual(sent["headers"]["did"], "did-guard")
        self.assertEqual(sent["headers"]["token"], "token-guard")
        self.assertEqual(sent["headers"]["mid"], "mid-guard")

    async def test_error_code_fails_with_reg_code(self):
        frames = [json.dumps({"headers": {"mid": "mid-guard"}, "code": 401})]
        live, _ = self._live_with_ws(frames)
        with patch("XianyuAutoAsync.generate_mid", return_value="mid-guard"):
            ok, code = await live._preflight_ws_registration(
                NEW_COOKIES, "token-guard", "did-guard", "UA-test"
            )

        self.assertFalse(ok)
        self.assertEqual(code, "handover_preflight_reg_code_401")

    async def test_no_matching_response_times_out(self):
        frames = [json.dumps({"headers": {"mid": "mid-other"}, "code": 200})]
        live, _ = self._live_with_ws(frames)
        with patch("XianyuAutoAsync.generate_mid", return_value="mid-guard"):
            ok, code = await live._preflight_ws_registration(
                NEW_COOKIES,
                "token-guard",
                "did-guard",
                "UA-test",
                timeout=0.2,
            )

        self.assertFalse(ok)
        self.assertEqual(code, "handover_preflight_reg_timeout")

    async def test_connect_error_reports_error_type(self):
        live = _make_live()
        live._create_websocket_connection = AsyncMock(
            side_effect=OSError("connect refused")
        )
        ok, code = await live._preflight_ws_registration(
            NEW_COOKIES, "token-guard", "did-guard", "UA-test"
        )

        self.assertFalse(ok)
        self.assertTrue(code.startswith("handover_preflight_reg_error"))


if __name__ == "__main__":
    unittest.main()
