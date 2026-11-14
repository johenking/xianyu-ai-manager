"""has_l3_memory 只在实测通过时才标 1：堵住四处虚标源。

背景（2026-08-30 线上定案）：全系统从未有账号真实证明过「快速进入」可用，
面板上的青色「免密续签」按钮却大面积亮着——因为四条写入路径都在没有实测
结论时乐观标记 1：官方登录无条件写 1、建档验证结论 None 时乐观放行、CDP
导入根本不验证、扫码二次验证档案晋升后又硬写 1。真过期时才发现免不了密。

这里把口径统一成：只有就地验证真点到「快速进入」（或真实续签换到新会话）
才允许 has_l3_memory=1，其余一律如实回 0。
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import reply_server
from cookie_manager import CookieManager
from db_manager import DBManager
from utils.qr_login import QRLoginSession
from utils.xianyu_l3_memory import L3MemoryService


FRESH_COOKIES = {
    "unb": "9988",
    "cookie2": "session",
    "_m_h5_tk": "token",
    "_m_h5_tk_enc": "enc",
}
STALE_COOKIES = {
    "unb": "9988",
    "cookie2": "stale-session",
    "_m_h5_tk": "stale-token",
}


class _FakeLocator:
    def __init__(self, owner):
        self.owner = owner
        self.first = self

    def wait_for(self, state="visible", timeout=5000):
        del state, timeout

    def click(self, timeout=5000):
        del timeout
        self.owner.clicked = True


class _FakeFrame:
    def __init__(self):
        self.clicked = False

    def wait_for_load_state(self, *_args, **_kwargs):
        return None

    def get_by_text(self, text, exact=True):
        del exact
        if text != "快速进入":
            raise RuntimeError("locator not found")
        return _FakeLocator(self)


class _FakeIframe:
    def __init__(self, frame):
        self._frame = frame

    def content_frame(self):
        return self._frame


class _FakePage:
    def __init__(self, *, iframe=None):
        self.iframe = iframe
        self.goto_calls = []

    def goto(self, url, **_kwargs):
        self.goto_calls.append(url)

    def wait_for_timeout(self, _milliseconds):
        return None

    def query_selector(self, selector):
        return self.iframe if selector == "#alibaba-login-box" else None

    def wait_for_selector(self, _selector, **_kwargs):
        return None

    def evaluate(self, _script):
        return "FakeUA"


class _PlainContext:
    """没有 clear_cookies 的上下文：建档验证无法进行，结论只能是 None。"""

    def __init__(self, page, cookies, *, baseline=None):
        self.pages = [page]
        self.fresh = dict(cookies)
        self.baseline = dict(baseline) if baseline is not None else dict(cookies)
        self.collect_count = 0
        self.seeded = ""

    def add_init_script(self, script):
        del script

    def add_cookies(self, _cookies):
        return None

    def cookies(self, *_args, **_kwargs):
        return [
            {"name": name, "value": value, "domain": ".goofish.com"}
            for name, value in self.fresh.items()
        ]

    def close(self):
        return None


class _VerifiableContext(_PlainContext):
    """可按名删 Cookie：删掉会话后登录框弹出，能给出真实验证结论。"""

    def __init__(self, page, cookies, *, login_iframe=None, baseline=None):
        super().__init__(page, cookies, baseline=baseline)
        self._page = page
        self._login_iframe = login_iframe
        self.cleared_names = []

    def clear_cookies(self, *, name=None, domain=None, path=None):
        del domain, path
        if name:
            self.cleared_names.append(name)
        self._page.iframe = self._login_iframe


class _FakeChromium:
    def __init__(self, context, *, connect_cookies=None):
        self.context = context
        self.connect_cookies = connect_cookies or {}

    def launch_persistent_context(self, profile_path, **_kwargs):
        Path(profile_path).mkdir(parents=True, exist_ok=True)
        (Path(profile_path) / "Default").mkdir(exist_ok=True)
        return self.context

    def connect_over_cdp(self, _endpoint):
        page = _FakePage()
        context = _PlainContext(page, self.connect_cookies)
        return SimpleNamespace(contexts=[context], close=lambda: None)


class _FakePlaywright:
    def __init__(self, chromium):
        self.chromium = chromium

    def start(self):
        return self

    def stop(self):
        return None


class _FakeOfficial:
    def __init__(self, root: Path):
        self.root = root

    def profile_path(self, unb: str) -> Path:
        return self.root / f"user_{unb}"

    def _seed_cookie_if_needed(self, context, cookie_string):
        context.seeded = cookie_string

    def _collect_relevant_cookies(self, context):
        context.collect_count += 1
        if context.collect_count == 1:
            return dict(context.baseline)
        return dict(context.fresh)

    def _browser_user_agent(self, _page):
        return "FakeUA"


class HonestSeedMarkingTests(unittest.TestCase):
    """建档：只有实测点到「快速进入」才允许标记记忆可用。"""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def _service(self, context, *, chromium=None):
        chromium = chromium or _FakeChromium(context)
        return L3MemoryService(
            profile_root=self.root,
            playwright_factory=lambda: _FakePlaywright(chromium),
            official_login=_FakeOfficial(self.root),
            settle_seconds=0,
        )

    def test_inconclusive_verification_is_marked_as_no_memory(self):
        """验证机制跑不起来（结论 None）→ 如实回 0，绝不再乐观放行。"""
        page = _FakePage()
        context = _PlainContext(page, FRESH_COOKIES)
        service = self._service(context)

        result = service.seed_profile_from_cookies("9988", FRESH_COOKIES, settle_seconds=0)

        self.assertEqual(result.status, "success")
        self.assertFalse(result.has_l3_memory)
        self.assertFalse(result.succeeded)
        self.assertIsNone(result.quick_entry_verified)
        self.assertEqual(result.error_code, "quick_entry_unverified")
        self.assertFalse((self.root / "user_9988" / ".l3_ready").exists())

    def test_seed_without_verification_is_marked_as_no_memory(self):
        """verify_quick_entry=False（CDP 来源）从没验证过 → 不得标记有记忆。"""
        page = _FakePage()
        context = _VerifiableContext(page, FRESH_COOKIES, login_iframe=None)
        service = self._service(context)

        result = service.seed_profile_from_cookies(
            "9988", FRESH_COOKIES, settle_seconds=0, verify_quick_entry=False
        )

        self.assertEqual(result.status, "success")
        self.assertFalse(result.has_l3_memory)
        self.assertEqual(context.cleared_names, [])
        self.assertFalse((self.root / "user_9988" / ".l3_ready").exists())

    def test_verified_quick_entry_still_marks_memory(self):
        """实测点到「快速进入」是唯一的标 1 依据，必须保留。"""
        frame = _FakeFrame()
        page = _FakePage()
        context = _VerifiableContext(
            page,
            FRESH_COOKIES,
            login_iframe=_FakeIframe(frame),
            baseline=STALE_COOKIES,
        )
        service = self._service(context)

        result = service.seed_profile_from_cookies("9988", STALE_COOKIES, settle_seconds=0)

        self.assertTrue(result.succeeded)
        self.assertIs(result.quick_entry_verified, True)
        self.assertTrue((self.root / "user_9988" / ".l3_ready").exists())

    def test_passwordless_refresh_keeps_renewal_as_its_own_proof(self):
        """真实续签换到新会话本身就是记忆可用的证据，不受收紧影响。"""
        frame = _FakeFrame()
        page = _FakePage(iframe=_FakeIframe(frame))
        context = _PlainContext(page, FRESH_COOKIES, baseline=STALE_COOKIES)
        (self.root / "user_9988" / "Default").mkdir(parents=True)
        service = self._service(context)

        result = service.passwordless_refresh("9988", STALE_COOKIES, settle_seconds=0)

        self.assertTrue(result.succeeded)
        self.assertTrue(result.has_l3_memory)
        self.assertEqual(result.cookies["cookie2"], "session")

    def test_cdp_import_returns_session_without_claiming_memory(self):
        """CDP 导入建档成功但从不验证 → 登录态可用、记忆如实为 0。"""
        page = _FakePage()
        context = _PlainContext(page, FRESH_COOKIES)
        chromium = _FakeChromium(context, connect_cookies=dict(FRESH_COOKIES))
        service = self._service(context, chromium=chromium)

        result = service.import_from_cdp(
            endpoint="http://127.0.0.1:9222",
            expected_unb="9988",
            persist_profile=True,
        )

        self.assertEqual(result.status, "success")
        self.assertFalse(result.has_l3_memory)
        self.assertEqual(result.cookies["unb"], "9988")
        self.assertFalse((self.root / "user_9988" / ".l3_ready").exists())


class QRSecondaryVerificationMarkingTests(unittest.IsolatedAsyncioTestCase):
    """扫码二次验证：档案晋升会整体替换建档结果，旧验证结论随之作废。"""

    async def test_promoted_profile_is_not_claimed_as_verified_memory(self):
        from utils.qr_login import QRLoginManager

        manager = QRLoginManager.__new__(QRLoginManager)
        manager.sessions = {}
        manager.verification_browser = SimpleNamespace(
            run=Mock(
                return_value={
                    "status": "success",
                    "cookies": dict(FRESH_COOKIES),
                    "unb": "9988",
                }
            ),
            promote_profile=Mock(return_value=Path("/tmp/user_9988")),
            discard_profile=Mock(),
        )
        session = QRLoginSession("qr-session")
        session.verification_url = "https://verify.example"
        session.cookies = dict(FRESH_COOKIES)
        # 建档阶段拿到过肯定结论；档案晋升后它已经不适用于新档案
        session.has_l3_memory = True
        session.l3_quick_entry_verified = True
        manager.sessions["qr-session"] = session
        manager._validate_candidate_session = AsyncMock(return_value=True)

        with patch("utils.qr_login.remove_verification_screenshot", Mock()):
            await manager._run_verification_browser("qr-session")

        self.assertEqual(session.verification_browser_status, "success")
        self.assertFalse(session.has_l3_memory)
        self.assertIs(session.l3_quick_entry_verified, False)


class PersistTriStateTests(unittest.TestCase):
    """落库三态：None 不动、False 如实清零、True 才置位。"""

    def setUp(self):
        handle, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = DBManager(self.db_path)
        self.db.update_cookie_account_info(
            "acct-1",
            cookie_value="unb=9988; cookie2=old",
            user_id=1,
            login_method="qr",
            login_validated=True,
            has_l3_memory=True,
        )

    def tearDown(self):
        self.db.close()
        os.unlink(self.db_path)

    def _persist(self, has_l3_memory):
        with (
            patch.object(reply_server, "db_manager", self.db),
            patch.object(
                reply_server,
                "_update_cookie_manager_after_official_login",
                AsyncMock(),
            ),
        ):
            asyncio.run(
                reply_server._persist_validated_account_login(
                    user_id=1,
                    cookies_str="unb=9988; cookie2=renewed",
                    validated_unb="9988",
                    login_method="qr",
                    has_l3_memory=has_l3_memory,
                )
            )
        return self.db.get_cookie_details("acct-1")

    def test_explicit_false_clears_a_stale_flag(self):
        self.assertFalse(self._persist(False)["has_l3_memory"])

    def test_none_leaves_the_stored_flag_untouched(self):
        self.assertTrue(self._persist(None)["has_l3_memory"])

    def test_true_sets_the_flag(self):
        self.db.mark_l3_memory("acct-1", ready=False)
        self.assertTrue(self._persist(True)["has_l3_memory"])


class OfficialLoginHonestMarkingTests(unittest.IsolatedAsyncioTestCase):
    """官方登录：晋升的档案从未实测，写 0 并排一次后台就地验证。"""

    def setUp(self):
        handle, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = DBManager(self.db_path)

    def tearDown(self):
        self.db.close()
        os.unlink(self.db_path)

    async def test_official_login_writes_zero_and_schedules_verification(self):
        from official_login_sessions import OfficialLoginSessionRecord
        from utils.xianyu_official_login import OfficialLoginResult

        record = OfficialLoginSessionRecord(
            session_id="login-session",
            owner_user_id=1,
            mode="qr",
            account="",
            show_browser=False,
        )
        result = OfficialLoginResult(
            status="success",
            cookies={"unb": "9988", "cookie2": "fresh", "_m_h5_tk": "tk"},
            unb="9988",
            browser_user_agent="Mozilla/5.0 Synthetic",
            access_token="access",
        )
        manager = SimpleNamespace(
            add_cookie=Mock(),
            replace_cookie=AsyncMock(),
            schedule_l3_memory_verification=Mock(),
        )

        with (
            patch.object(reply_server, "db_manager", self.db),
            patch.object(reply_server.cookie_manager, "manager", manager),
        ):
            metadata = await reply_server._complete_official_login_session(
                record, result, "", ""
            )

        details = self.db.get_cookie_details(metadata["account_id"])
        self.assertFalse(details["has_l3_memory"])
        manager.schedule_l3_memory_verification.assert_called_once_with(
            metadata["account_id"]
        )


class CookieManagerL3VerificationTests(unittest.IsolatedAsyncioTestCase):
    """后台就地验证复用既有 _reseed_l3_memory（含交接门禁），不另造轮子。"""

    def _manager(self, loop):
        manager = CookieManager.__new__(CookieManager)
        manager.loop = loop
        manager.live_instances = {}
        return manager

    async def test_verification_reseeds_the_live_listener_profile(self):
        loop = asyncio.get_running_loop()
        manager = self._manager(loop)
        live = SimpleNamespace(_reseed_l3_memory=AsyncMock())
        manager.live_instances["acct-1"] = live
        details = {"xianyu_unb": "9988"}

        with patch("cookie_manager.db_manager") as db:
            db.get_cookie_details.return_value = details
            outcome = await manager.verify_l3_memory("acct-1", delay=0)

        self.assertTrue(outcome["ok"])
        live._reseed_l3_memory.assert_awaited_once_with("9988")

    async def test_verification_waits_for_a_listener_then_gives_up(self):
        loop = asyncio.get_running_loop()
        manager = self._manager(loop)

        outcome = await manager.verify_l3_memory("acct-1", delay=0, wait_seconds=0)

        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["code"], "listener_not_running")

    async def test_scheduling_never_blocks_the_caller(self):
        loop = asyncio.get_running_loop()
        manager = self._manager(loop)
        live = SimpleNamespace(_reseed_l3_memory=AsyncMock())
        manager.live_instances["acct-1"] = live

        with patch("cookie_manager.db_manager") as db:
            db.get_cookie_details.return_value = {"xianyu_unb": "9988"}
            manager.schedule_l3_memory_verification("acct-1", delay=0)
            for _ in range(50):
                if live._reseed_l3_memory.await_count:
                    break
                await asyncio.sleep(0.01)

        live._reseed_l3_memory.assert_awaited_once_with("9988")


if __name__ == "__main__":
    unittest.main()
