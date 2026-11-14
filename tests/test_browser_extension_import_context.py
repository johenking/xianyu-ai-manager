import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from starlette.requests import Request

from browser_extension_pairing import BrowserExtensionPairingManager
from db_manager import DBManager
import reply_server
from utils.xianyu_session_probe import SessionProbeResult


def _request() -> Request:
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/browser-extension/import",
        "raw_path": b"/api/browser-extension/import",
        "query_string": b"",
        "headers": [
            (b"host", b"xianyu.cxywjx.top"),
            (b"content-length", b"1024"),
        ],
        "client": ("203.0.113.20", 44321),
        "server": ("xianyu.cxywjx.top", 443),
    })


def _cookies(unb: str = "9988") -> list[dict[str, object]]:
    return [
        {
            "name": "unb",
            "value": unb,
            "domain": ".goofish.com",
            "path": "/",
        },
        {
            "name": "cookie2",
            "value": "session-cookie",
            "domain": ".goofish.com",
            "path": "/",
        },
        {
            "name": "_m_h5_tk",
            "value": "fixture-token_2000000000000",
            "domain": ".taobao.com",
            "path": "/",
        },
    ]


def _user_id(user: dict) -> int:
    return int(user.get("user_id") or user.get("id"))


class BrowserImportContextFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.previous_key_file = os.environ.get("SYSTEM_SECRET_KEY_FILE")
        os.environ["SYSTEM_SECRET_KEY_FILE"] = str(self.root / ".system-key")
        self.db = DBManager(str(self.root / "browser-import-context.db"))
        self.original_db = reply_server.db_manager
        reply_server.db_manager = self.db
        self._db_patch = patch("db_manager.db_manager", self.db)
        self._db_patch.start()

        self.owner = self.db.get_user_by_username("admin")
        self.owner_id = _user_id(self.owner)
        self.assertTrue(
            self.db.create_user("other-user", "other-user@example.test", "fixture-password")
        )
        self.other = self.db.get_user_by_username("other-user")
        self.other_id = _user_id(self.other)
        self.manager = BrowserExtensionPairingManager()

    def tearDown(self):
        self._db_patch.stop()
        reply_server.db_manager = self.original_db
        self.db.close()
        if self.previous_key_file is None:
            os.environ.pop("SYSTEM_SECRET_KEY_FILE", None)
        else:
            os.environ["SYSTEM_SECRET_KEY_FILE"] = self.previous_key_file
        self.tempdir.cleanup()

    def _seed_account(
        self,
        cookie_id: str,
        *,
        user_id: int | None = None,
        unb: str = "9988",
        proxy_enabled: bool = True,
    ) -> None:
        owner_id = self.owner_id if user_id is None else int(user_id)
        self.assertTrue(
            self.db.save_cookie(
                cookie_id,
                f"unb={unb}; cookie2=stored-session; _m_h5_tk=stored-token_1",
                owner_id,
                login_method="chrome_extension",
            )
        )
        self.assertTrue(
            self.db.set_account_proxy(
                cookie_id,
                server="http://proxy.example.test:18080",
                username="fixture-user",
                password="fixture-pass",
                enabled=proxy_enabled,
            )
        )

    def _payload(self, *, unb: str = "9988") -> reply_server.BrowserExtensionImportIn:
        with patch.object(reply_server, "browser_extension_pairings", self.manager):
            created = reply_server.create_browser_extension_pairing(
                current_user={"user_id": self.owner_id, "username": "admin"},
            )["data"]
        return reply_server.BrowserExtensionImportIn(
            protocol_version=2,
            pairing_id=created["pairing_id"],
            pairing_token=created["pairing_token"],
            cookies=_cookies(unb),
            user_agent="Mozilla/5.0 Chrome Browser Import Context Test",
        )

    def _raw_account_rows(self, cookie_id: str) -> tuple[tuple | None, tuple | None]:
        with self.db.lock:
            cookie_row = self.db.conn.execute(
                "SELECT * FROM cookies WHERE id = ?",
                (cookie_id,),
            ).fetchone()
            refresh_row = self.db.conn.execute(
                "SELECT * FROM account_session_refresh_status WHERE cookie_id = ?",
                (cookie_id,),
            ).fetchone()
        return (
            tuple(cookie_row) if cookie_row is not None else None,
            tuple(refresh_row) if refresh_row is not None else None,
        )

    def test_context_uses_owned_proxy_and_matching_live_device_id(self):
        self._seed_account("owner-account")
        live = SimpleNamespace(
            user_id=self.owner_id,
            myid="9988",
            cookie_id="owner-account",
            device_id="listener-device-owner-9988",
        )
        manager = SimpleNamespace(live_instances={"owner-account": live})

        with (
            patch.object(reply_server.cookie_manager, "manager", manager),
            patch.object(
                reply_server,
                "generate_device_id",
                return_value="generated-device-should-not-be-used",
                create=True,
            ) as generated,
        ):
            context = reply_server._browser_import_probe_context(self.owner_id, "9988")

        self.assertEqual(context["device_id"], "listener-device-owner-9988")
        self.assertEqual(
            context["proxy"],
            {
                "server": "http://proxy.example.test:18080",
                "username": "fixture-user",
                "password": "fixture-pass",
                "bypass": "",
                "region": "",
            },
        )
        generated.assert_not_called()

    def test_context_disabled_proxy_falls_back_to_generated_device_id(self):
        self._seed_account("owner-account", proxy_enabled=False)
        manager = SimpleNamespace(live_instances={})

        with (
            patch.object(reply_server.cookie_manager, "manager", manager),
            patch.object(
                reply_server,
                "generate_device_id",
                return_value="generated-device-owner-9988",
                create=True,
            ) as generated,
        ):
            context = reply_server._browser_import_probe_context(self.owner_id, "9988")

        self.assertIsNone(context["proxy"])
        self.assertEqual(context["device_id"], "generated-device-owner-9988")
        generated.assert_called_once_with("9988")

    def test_context_never_uses_other_tenants_same_unb_or_live_instance(self):
        self._seed_account("foreign-account", user_id=self.other_id)
        foreign_live = SimpleNamespace(
            user_id=self.other_id,
            myid="9988",
            cookie_id="foreign-account",
            device_id="foreign-listener-device",
        )
        manager = SimpleNamespace(live_instances={"foreign-account": foreign_live})

        with (
            patch.object(reply_server.cookie_manager, "manager", manager),
            patch.object(
                reply_server,
                "generate_device_id",
                return_value="generated-owner-device",
                create=True,
            ) as generated,
        ):
            context = reply_server._browser_import_probe_context(self.owner_id, "9988")

        self.assertIsNone(context["proxy"])
        self.assertEqual(context["device_id"], "generated-owner-device")
        generated.assert_called_once_with("9988")

    def test_context_matches_legacy_unb_from_cookie_without_backfilling_row(self):
        self._seed_account("legacy-account")
        with self.db.lock:
            self.db.conn.execute(
                "UPDATE cookies SET xianyu_unb = NULL WHERE id = ?",
                ("legacy-account",),
            )
            self.db.conn.commit()
        live = SimpleNamespace(
            user_id=self.owner_id,
            myid="9988",
            cookie_id="legacy-account",
            device_id="legacy-listener-device",
        )
        manager = SimpleNamespace(live_instances={"legacy-account": live})

        with patch.object(reply_server.cookie_manager, "manager", manager):
            context = reply_server._browser_import_probe_context(self.owner_id, "9988")

        self.assertEqual(context["device_id"], "legacy-listener-device")
        self.assertEqual(context["proxy"]["server"], "http://proxy.example.test:18080")
        with self.db.lock:
            stored_unb = self.db.conn.execute(
                "SELECT xianyu_unb FROM cookies WHERE id = ?",
                ("legacy-account",),
            ).fetchone()[0]
        self.assertIsNone(stored_unb)

    def test_context_rejects_live_device_when_owner_or_platform_identity_mismatches(self):
        self._seed_account("owner-account")
        cases = (
            (
                "wrong-live-unb",
                SimpleNamespace(
                    user_id=self.owner_id,
                    myid="other-unb",
                    cookie_id="owner-account",
                    device_id="must-not-borrow-wrong-unb",
                ),
            ),
            (
                "wrong-live-owner",
                SimpleNamespace(
                    user_id=self.other_id,
                    myid="9988",
                    cookie_id="owner-account",
                    device_id="must-not-borrow-wrong-owner",
                ),
            ),
        )

        for label, live in cases:
            with self.subTest(label=label):
                generated_device_id = f"generated-{label}"
                manager = SimpleNamespace(live_instances={"owner-account": live})
                with (
                    patch.object(reply_server.cookie_manager, "manager", manager),
                    patch.object(
                        reply_server,
                        "generate_device_id",
                        return_value=generated_device_id,
                        create=True,
                    ) as generated,
                ):
                    context = reply_server._browser_import_probe_context(
                        self.owner_id,
                        "9988",
                    )

                self.assertEqual(context["device_id"], generated_device_id)
                self.assertEqual(
                    context["proxy"]["server"],
                    "http://proxy.example.test:18080",
                )
                generated.assert_called_once_with("9988")

    async def test_verification_required_keeps_pairing_then_retries_with_same_context(self):
        self._seed_account("owner-account")
        self.db.update_account_session_refresh(
            "owner-account",
            state="manual_reauth_required",
            trigger="existing-trigger",
            message="existing-message",
            error_code="existing-error",
        )
        before_rows = self._raw_account_rows("owner-account")
        payload = self._payload()
        live = SimpleNamespace(
            user_id=self.owner_id,
            myid="9988",
            cookie_id="owner-account",
            device_id="listener-device-owner-9988",
        )
        live_manager = SimpleNamespace(live_instances={"owner-account": live})
        expected_proxy = self.db.get_account_proxy_config("owner-account")
        probe = AsyncMock(side_effect=[
            SessionProbeResult(
                status="verification_required",
                cookies={"unb": "9988", "cookie2": "session-cookie"},
                error_code="human_verification_required",
                message="需要在闲鱼官方页面完成人工验证",
            ),
            SessionProbeResult(
                status="success",
                cookies={
                    "unb": "9988",
                    "cookie2": "renewed-session",
                    "_m_h5_tk": "renewed-token_2000000000001",
                },
                access_token="validated-message-token",
            ),
        ])
        persist = AsyncMock(return_value={
            "account_id": "owner-account",
            "is_new_account": False,
        })

        with (
            patch.object(reply_server, "browser_extension_pairings", self.manager),
            patch.object(reply_server.cookie_manager, "manager", live_manager),
            patch.object(reply_server, "probe_message_session_async", probe),
            patch.object(reply_server, "_persist_validated_account_login", persist),
        ):
            with self.assertRaises(HTTPException) as failed:
                await reply_server.import_browser_extension_cookies(payload, _request())
            after_first_rows = self._raw_account_rows("owner-account")
            pairing_pending = self.manager.get(payload.pairing_id, self.owner_id)
            imported = await reply_server.import_browser_extension_cookies(payload, _request())

        self.assertEqual(failed.exception.detail["code"], "human_verification_required")
        self.assertEqual(failed.exception.status_code, 409)
        self.assertEqual(after_first_rows, before_rows)
        self.assertEqual(pairing_pending["status"], "verification_required")
        self.assertEqual(pairing_pending["error_code"], "human_verification_required")
        self.assertTrue(imported["success"])
        self.assertEqual(probe.await_count, 2)
        for probe_call in probe.await_args_list:
            self.assertEqual(probe_call.args[1], payload.user_agent)
            self.assertEqual(probe_call.kwargs["proxy"], expected_proxy)
            self.assertEqual(
                probe_call.kwargs["device_id"],
                "listener-device-owner-9988",
            )
        persist.assert_awaited_once()
        pairing_status = self.manager.get(payload.pairing_id, self.owner_id)
        self.assertEqual(pairing_status["status"], "success")
        self.assertEqual(pairing_status["error_code"], "")
        self.assertEqual(pairing_status["ended_by"], "validated_and_persisted")

    async def test_platform_identity_mismatch_never_persists(self):
        payload = self._payload()
        context = {"proxy": None, "device_id": "probe-device-9988"}
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success",
            cookies={"unb": "other-account", "cookie2": "session-cookie"},
            access_token="validated-token",
        ))
        persist = AsyncMock()

        with (
            patch.object(reply_server, "browser_extension_pairings", self.manager),
            patch.object(
                reply_server,
                "_browser_import_probe_context",
                return_value=context,
                create=True,
            ),
            patch.object(reply_server, "probe_message_session_async", probe),
            patch.object(reply_server, "_persist_validated_account_login", persist),
        ):
            with self.assertRaises(HTTPException) as failed:
                await reply_server.import_browser_extension_cookies(payload, _request())

        self.assertEqual(failed.exception.detail["code"], "account_mismatch")
        persist.assert_not_awaited()

    async def test_success_hands_probe_token_and_same_device_id_to_listener_runtime(self):
        self._seed_account("owner-account")
        payload = self._payload()
        expected_proxy = self.db.get_account_proxy_config("owner-account")
        live_manager = SimpleNamespace(live_instances={})
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success",
            cookies={
                "unb": "9988",
                "cookie2": "renewed-session",
                "_m_h5_tk": "renewed-token_2000000000001",
            },
            access_token="validated-message-token",
        ))
        persist = AsyncMock(return_value={
            "account_id": "owner-account",
            "is_new_account": False,
        })

        with (
            patch.object(reply_server, "browser_extension_pairings", self.manager),
            patch.object(reply_server.cookie_manager, "manager", live_manager),
            patch.object(
                reply_server,
                "generate_device_id",
                return_value="generated-probe-device-9988",
                create=True,
            ) as generated,
            patch.object(reply_server, "probe_message_session_async", probe),
            patch.object(reply_server, "_persist_validated_account_login", persist),
        ):
            imported = await reply_server.import_browser_extension_cookies(payload, _request())

        self.assertTrue(imported["success"])
        probe.assert_awaited_once_with(
            "unb=9988; cookie2=session-cookie; _m_h5_tk=fixture-token_2000000000000",
            payload.user_agent,
            proxy=expected_proxy,
            device_id="generated-probe-device-9988",
        )
        generated.assert_called_once_with("9988")
        persist.assert_awaited_once()
        runtime_state = persist.await_args.kwargs["runtime_state"]
        self.assertEqual(runtime_state["current_token"], "validated-message-token")
        self.assertEqual(runtime_state["device_id"], "generated-probe-device-9988")
        self.assertEqual(persist.await_args.kwargs["validated_unb"], "9988")


if __name__ == "__main__":
    unittest.main()
