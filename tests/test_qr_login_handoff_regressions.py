"""Offline QR regressions: cookie scopes and publication after browser handoff."""

import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from utils.qr_login import QRLoginManager, QRLoginSession
from utils.xianyu_session_probe import SessionProbeResult


class QRLoginHandoffRegressions(unittest.IsolatedAsyncioTestCase):
    def make_manager(self, *, seeder=None):
        cookies = {"unb": "fixture-account", "cookie2": "fixture-original"}
        manager = QRLoginManager(
            verification_browser=SimpleNamespace(discard_profile=Mock()),
            session_validator=AsyncMock(return_value=SessionProbeResult(
                status="success", cookies=dict(cookies), access_token="fixture-token",
            )),
            l3_seeder=seeder or Mock(return_value=SimpleNamespace(succeeded=False)),
        )
        session = QRLoginSession("offline-qr-session")
        session.cookies = dict(cookies)
        session.unb = cookies["unb"]
        manager.sessions[session.session_id] = session
        return manager, session

    async def test_redirect_cookie_scopes_merge_without_conflict_and_final_response_wins(self):
        manager, session = self.make_manager()
        jar = httpx.Cookies()
        jar.set("cookie2", "fixture-host", domain="passport.goofish.com", path="/")
        jar.set("cookie2", "fixture-parent", domain=".goofish.com", path="/")
        history = httpx.Response(
            302, headers={"set-cookie": "cookie2=fixture-redirect; Path=/"},
            request=httpx.Request("POST", manager.api_scan_status),
        )
        response = httpx.Response(
            200, headers={"set-cookie": "cookie2=fixture-final; Path=/"},
            history=[history], request=httpx.Request("GET", manager.api_scan_status),
        )

        manager._merge_response_cookies(session, SimpleNamespace(cookies=jar), response)

        self.assertEqual(session.cookies["cookie2"], "fixture-final")
        self.assertEqual(session.cookies["unb"], "fixture-account")

    async def test_confirmed_poll_accepts_scoped_duplicate_cookies(self):
        manager, session = self.make_manager()
        manager.session_validator.return_value.cookies["cookie2"] = "fixture-final"
        response = httpx.Response(
            200,
            headers=[
                ("set-cookie", "cookie2=fixture-host; Path=/"),
                ("set-cookie", "cookie2=fixture-final; Domain=.goofish.com; Path=/"),
                ("set-cookie", "unb=fixture-account; Domain=.goofish.com; Path=/"),
            ],
            json={"content": {"data": {"qrCodeStatus": "CONFIRMED"}}},
            request=httpx.Request("POST", manager.api_scan_status),
        )
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.__aexit__.return_value = None
        client.cookies = response.cookies
        client.post.return_value = response

        with patch("utils.qr_login.httpx.AsyncClient", return_value=client):
            polled = await manager._poll_qrcode_status(session)
        # Keep the real monitor and validator, replacing only the HTTP boundary.
        manager._poll_qrcode_status = AsyncMock(return_value=polled)
        with patch("utils.qr_login.asyncio.sleep", new=AsyncMock()):
            await manager._monitor_qr_status(session.session_id, max_wait_time=0.05)

        self.assertEqual(session.status, "success")
        self.assertTrue(session.validated)
        manager.session_validator.assert_awaited_once()
        self.assertEqual(session.cookies["cookie2"], "fixture-final")

    async def run_delayed_handoff(self, interrupt=None):
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()

        def seeder(_unb, _cookies):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(3):
                raise TimeoutError("offline test did not release its seeder")
            return SimpleNamespace(
                succeeded=True, quick_entry_verified=True,
                cookies={"unb": "fixture-account", "cookie2": "fixture-rotated"},
            )

        manager, session = self.make_manager(seeder=seeder)
        task = asyncio.create_task(manager._validate_candidate_session(session))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            pending = manager.get_session_status(session.session_id)
            cookies_before = manager.get_session_cookies(session.session_id)
            if interrupt == "cancel":
                manager.cancel_session(session.session_id)
            elif interrupt == "expire":
                session.created_time = time.time() - session.expire_time - 1
                manager.cleanup_expired_sessions()
        finally:
            release.set()
            completed = await task
        return manager, session, pending, cookies_before, completed

    async def test_success_is_published_only_after_rotated_cookies_are_ready(self):
        manager, session, pending, cookies_before, completed = await self.run_delayed_handoff()

        self.assertEqual(pending["status"], "processing")
        self.assertNotIn("cookies", pending)
        self.assertIsNone(cookies_before)
        self.assertTrue(completed)
        self.assertEqual(manager.get_session_status(session.session_id)["status"], "success")
        persisted = manager.get_session_cookies(session.session_id)
        self.assertIn("cookie2=fixture-rotated", persisted["cookies"])
        self.assertIs(persisted["l3_quick_entry_verified"], True)

    async def test_cancel_during_handoff_cannot_turn_back_into_success(self):
        manager, session, _, _, completed = await self.run_delayed_handoff("cancel")

        self.assertFalse(completed)
        self.assertEqual(session.status, "cancelled")
        self.assertFalse(session.validated)
        self.assertIsNone(manager.get_session_cookies(session.session_id))

    async def test_expiry_during_handoff_cannot_turn_back_into_success(self):
        manager, session, _, _, completed = await self.run_delayed_handoff("expire")

        self.assertFalse(completed)
        self.assertEqual(session.status, "expired")
        self.assertFalse(session.validated)
        self.assertIsNone(manager.get_session_cookies(session.session_id))

    async def test_optional_profile_failure_keeps_the_validated_login_usable(self):
        manager, session = self.make_manager(seeder=Mock(side_effect=RuntimeError("fixture")))

        completed = await manager._validate_candidate_session(session)

        self.assertTrue(completed)
        self.assertEqual(session.status, "success")
        self.assertFalse(session.has_l3_memory)
        self.assertIsNone(session.l3_quick_entry_verified)
        self.assertIn("cookie2=fixture-original", manager.get_session_cookies(session.session_id)["cookies"])


if __name__ == "__main__":
    unittest.main()
