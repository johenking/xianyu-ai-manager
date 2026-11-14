"""Isolated regressions for versioned browser-login handoff (no platform requests)."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

if not os.environ.get("DB_PATH"):
    _import_state = tempfile.TemporaryDirectory(prefix="chat-session-import-")
    os.environ["DB_PATH"] = str(Path(_import_state.name) / "bootstrap.db")
    os.environ["SYSTEM_SECRET_KEY_FILE"] = str(Path(_import_state.name) / ".system-key")

_original_cwd = Path.cwd()
try:
    if "_import_state" in globals():
        os.chdir(_import_state.name)
    import reply_server
    import cookie_manager
    from client_browser_login import ClientBrowserError
    from db_manager import DBManager
    from utils.xianyu_session_probe import SessionProbeResult
finally:
    os.chdir(_original_cwd)


class SessionHandoffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = DBManager(str(Path(self.directory.name) / "sessions.db"))
        self.owner = self.db.get_user_by_username("admin")["id"]
        self.db.save_cookie(
            "fixture-account", "unb=9988; cookie2=old", self.owner,
            login_method="chrome_extension",
        )
        self.db.set_account_proxy(
            "fixture-account", server="http://proxy.example.test:8080", enabled=True,
        )
        self.db.set_system_setting("chat_stability_rollout", json.dumps({
            "mode": "on", "accounts": [{"user_id": self.owner, "account_id": "fixture-account"}],
        }))
        self.live = SimpleNamespace(
            cookie_id="fixture-account", user_id=self.owner, myid="9988", device_id="fixture-did",
        )
        self.manager = SimpleNamespace(
            live_instances={"fixture-account": self.live},
            replace_cookie=AsyncMock(return_value={"status": "restarted"}),
        )
        self.patches = [
            patch.object(reply_server, "db_manager", self.db),
            patch.object(cookie_manager, "db_manager", self.db),
            patch.object(cookie_manager, "manager", self.manager),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.db.close()
        self.directory.cleanup()

    def snapshot(self):
        return reply_server._chat_stability_login_snapshot(self.owner, "9988")

    async def persist(self, snapshot, *, value="unb=9988; cookie2=new"):
        return await reply_server._persist_validated_account_login(
            user_id=self.owner, cookies_str=value, validated_unb="9988",
            login_method="password" if snapshot.get("renewal_task") else "chrome_extension",
            browser_user_agent="fixture-browser",
            runtime_state={"device_id": "fixture-did", "current_token": "fixture-im-token"},
            expected_session=snapshot,
        )

    def test_snapshot_captures_only_enabled_owned_account_without_writes(self):
        before = self.db.get_cookie_details("fixture-account")
        snapshot = self.snapshot()
        self.assertEqual(snapshot["probe_context"]["device_id"], "fixture-did")
        self.assertEqual(snapshot["probe_context"]["proxy"]["server"], "http://proxy.example.test:8080")
        self.assertEqual(self.db.get_cookie_details("fixture-account"), before)
        self.assertIsNone(reply_server._chat_stability_login_snapshot(self.owner + 1, "9988"))
        self.db.set_system_setting("chat_stability_rollout", '{"mode":"off"}')
        self.assertIsNone(self.snapshot())

    async def test_newer_login_is_not_overwritten_by_late_validation(self):
        snapshot = self.snapshot()
        self.db.update_cookie_account_info(
            "fixture-account", cookie_value="unb=9988; cookie2=newer",
            user_id=self.owner, login_method="chrome_extension", login_validated=True,
        )
        before = self.db.get_cookie_details("fixture-account")
        with self.assertRaises(ClientBrowserError) as failure:
            await self.persist(snapshot)
        self.assertEqual(failure.exception.error_code, "session_changed_during_validation")
        self.assertEqual(self.db.get_cookie_details("fixture-account"), before)
        self.manager.replace_cookie.assert_not_awaited()

    async def test_changed_network_context_rejects_old_probe(self):
        snapshot = self.snapshot()
        self.db.set_account_proxy("fixture-account", server="http://other.example.test:8081", enabled=True)
        with self.assertRaises(ClientBrowserError):
            await self.persist(snapshot)
        self.assertEqual(self.db.get_cookie_details("fixture-account")["value"], "unb=9988; cookie2=old")
        self.manager.replace_cookie.assert_not_awaited()

    async def test_success_passes_saved_revision_and_same_device_to_runtime(self):
        snapshot = self.snapshot()
        result = await self.persist(snapshot)
        self.assertEqual(result["account_id"], "fixture-account")
        saved = self.db.get_cookie_details("fixture-account")
        call = self.manager.replace_cookie.await_args
        self.assertEqual(call.kwargs["expected_cookie_revision"], saved["cookie_revision"])
        self.assertEqual(call.kwargs["expected_cookie_value"], saved["value"])
        self.assertEqual(call.kwargs["runtime_state"]["device_id"], "fixture-did")

    async def test_listener_reject_is_not_reported_as_success(self):
        snapshot = self.snapshot()
        self.manager.replace_cookie.return_value = {"status": "superseded"}
        with self.assertRaises(ClientBrowserError) as failure:
            await self.persist(snapshot)
        self.assertEqual(failure.exception.error_code, "listener_handoff_incomplete")

    async def test_concurrent_results_cannot_both_replace_listener(self):
        first, second = self.snapshot(), self.snapshot()
        results = await asyncio.gather(
            self.persist(first, value="unb=9988; cookie2=first"),
            self.persist(second, value="unb=9988; cookie2=second"),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(item, dict) for item in results), 1)
        self.assertEqual(sum(isinstance(item, ClientBrowserError) for item in results), 1)
        self.manager.replace_cookie.assert_awaited_once()

    async def test_client_import_uses_context_and_snapshot_through_real_route(self):
        record = SimpleNamespace(owner_user_id=self.owner, client_type="extension")
        sessions = Mock()
        sessions.get_for_device.return_value = record
        sessions.consume_for_import.return_value = record
        sessions.persisted.return_value = {"state": "success", "account_id": "fixture-account"}
        payload = reply_server.ClientBrowserLoginImportIn(
            session_id="fixture-login", device_id="device_fixture_1234", mode="qr",
            challenge_id="fixture-challenge", signature="fixture-signature-" * 4,
            user_agent="fixture-browser", cookies=[
                {"name": "unb", "value": "9988", "domain": ".goofish.com", "path": "/"},
                {"name": "cookie2", "value": "new", "domain": ".goofish.com", "path": "/"},
            ],
        )
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success", cookies={"unb": "9988", "cookie2": "new"}, access_token="fixture-token",
        ))
        with (
            patch.object(reply_server, "client_login_sessions", sessions),
            patch.object(reply_server.device_challenges, "verify"),
            patch.object(self.db, "get_client_browser_device", return_value={
                "client_type": "extension", "revoked": False, "signing_public_jwk": {},
            }),
            patch.object(self.db, "touch_client_browser_device"),
            patch.object(reply_server, "probe_message_session_async", probe),
        ):
            result = await reply_server.import_client_browser_login(payload)
        self.assertTrue(result["success"])
        self.assertEqual(probe.await_args.kwargs["device_id"], "fixture-did")
        self.assertEqual(probe.await_args.kwargs["proxy"]["server"], "http://proxy.example.test:8080")
        self.assertEqual(self.manager.replace_cookie.await_args.kwargs["runtime_state"]["device_id"], "fixture-did")

    async def test_ended_renewal_does_not_persist_probe_result(self):
        snapshot = self.snapshot()
        snapshot["renewal_task"] = {
            "task_id": "fixture-renewal", "device_id": "device_fixture_1234", "expected_state": "claimed",
        }
        with (
            patch.object(self.db, "get_client_renewal_task", return_value={
                "account_id": "fixture-account", "state": "failed",
            }),
        ):
            with self.assertRaises(ClientBrowserError) as failure:
                await self.persist(snapshot)
        self.assertEqual(failure.exception.error_code, "renewal_task_already_updated")
        self.assertEqual(self.db.get_cookie_details("fixture-account")["value"], "unb=9988; cookie2=old")

    async def run_renewal_route(self, probe, *, active=True, imported_unb="9988"):
        from cryptography.hazmat.primitives.asymmetric import ec
        from client_browser_login import public_jwk_from_key

        key = public_jwk_from_key(ec.generate_private_key(ec.SECP256R1()).public_key())
        self.db.register_client_browser_device(
            user_id=self.owner, device_id="device_fixture_1234", browser_family="chrome",
            display_name="fixture", signing_public_jwk=key, encryption_public_jwk=key,
        )
        now = time.time()
        with self.db.lock:
            self.db.conn.execute(
                "INSERT INTO account_renewal_bindings "
                "(cookie_id,user_id,device_id,credential_authorized_at,bound_at) VALUES (?,?,?,?,?)",
                ("fixture-account", self.owner, "device_fixture_1234", now, now),
            )
            self.db.conn.execute(
                "INSERT INTO client_renewal_tasks "
                "(task_id,user_id,cookie_id,device_id,state,expires_at,created_at,updated_at) "
                "VALUES (?,?,?,?,'claimed',?,?,?)",
                ("fixture-renewal", self.owner, "fixture-account", "device_fixture_1234",
                 now + 30 if active else now - 1, now, now),
            )
            self.db.conn.commit()
        payload = SimpleNamespace(
            device_id="device_fixture_1234", outcome="success", user_agent="fixture-browser",
            cookies=[SimpleNamespace(model_dump=lambda name=name, value=value: {
                "name": name, "value": value, "domain": ".goofish.com", "path": "/",
            }) for name, value in (("unb", imported_unb), ("cookie2", "new"))],
        )
        with (
            patch.object(reply_server, "_verify_renewal_device_proof"),
            patch.object(reply_server, "probe_message_session_async", probe),
        ):
            return await reply_server.complete_client_renewal_task("fixture-renewal", payload)

    async def test_renewal_route_hands_the_same_device_and_proxy_to_probe_and_listener(self):
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success", cookies={"unb": "9988", "cookie2": "new"}, access_token="fixture-token",
        ))
        result = await self.run_renewal_route(probe)
        self.assertEqual(result["data"]["state"], "success")
        self.assertEqual(probe.await_args.kwargs["device_id"], "fixture-did")
        self.assertEqual(probe.await_args.kwargs["proxy"]["server"], "http://proxy.example.test:8080")
        self.assertEqual(self.manager.replace_cookie.await_args.kwargs["runtime_state"]["device_id"], "fixture-did")

    async def test_renewal_does_not_depend_on_unpublished_legacy_getter(self):
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success", cookies={"unb": "9988", "cookie2": "new"}, access_token="fixture-token",
        ))
        with patch.object(DBManager, "get_active_client_renewal_task", create=True,
                          side_effect=AssertionError("unpublished helper must not be used")):
            result = await self.run_renewal_route(probe)
        self.assertEqual(result["data"]["state"], "success")

    async def test_renewal_that_expires_during_probe_does_not_overwrite_session(self):
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success", cookies={"unb": "9988", "cookie2": "new"}, access_token="fixture-token",
        ))
        with self.assertRaises(reply_server.HTTPException) as failure:
            await self.run_renewal_route(probe, active=False)
        self.assertEqual(failure.exception.detail["code"], "renewal_task_already_updated")
        self.assertEqual(self.db.get_cookie_details("fixture-account")["value"], "unb=9988; cookie2=old")
        self.manager.replace_cookie.assert_not_awaited()

    async def test_wrong_renewal_identity_is_rejected_before_platform_request(self):
        probe = AsyncMock()
        with self.assertRaises(reply_server.HTTPException):
            await self.run_renewal_route(probe, imported_unb="different-account")
        probe.assert_not_awaited()
        self.manager.replace_cookie.assert_not_awaited()

    async def test_committed_renewal_does_not_expire_during_listener_handoff(self):
        async def handoff(*args, **kwargs):
            with self.db.lock:
                self.db.conn.execute("UPDATE client_renewal_tasks SET expires_at=0")
                self.db.conn.commit()
            return {"status": "restarted"}

        self.manager.replace_cookie.side_effect = handoff
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success", cookies={"unb": "9988", "cookie2": "new"}, access_token="fixture-token",
        ))
        result = await self.run_renewal_route(probe)
        self.assertEqual(result["data"]["state"], "success")
        task = self.db.get_client_renewal_task(
            user_id=self.owner, device_id="device_fixture_1234", task_id="fixture-renewal",
        )
        self.assertEqual(task["state"], "success")

    async def test_old_device_result_is_rejected_after_account_binding_changes(self):
        async def changed_binding(*args, **kwargs):
            from cryptography.hazmat.primitives.asymmetric import ec
            from client_browser_login import public_jwk_from_key

            key = public_jwk_from_key(ec.generate_private_key(ec.SECP256R1()).public_key())
            self.db.register_client_browser_device(
                user_id=self.owner, device_id="device_fixture_other", browser_family="chrome",
                display_name="second fixture", signing_public_jwk=key, encryption_public_jwk=key,
            )
            with self.db.lock:
                self.db.conn.execute(
                    "UPDATE account_renewal_bindings SET device_id=? WHERE cookie_id=?",
                    ("device_fixture_other", "fixture-account"),
                )
                self.db.conn.commit()
            return SessionProbeResult(
                status="success", cookies={"unb": "9988", "cookie2": "new"}, access_token="fixture-token",
            )

        with self.assertRaises(reply_server.HTTPException) as failure:
            await self.run_renewal_route(AsyncMock(side_effect=changed_binding))
        self.assertEqual(failure.exception.detail["code"], "renewal_task_already_updated")
        self.assertEqual(self.db.get_cookie_details("fixture-account")["value"], "unb=9988; cookie2=old")
        task = self.db.get_client_renewal_task(
            user_id=self.owner, device_id="device_fixture_1234", task_id="fixture-renewal",
        )
        self.assertEqual(task["state"], "claimed")
        self.manager.replace_cookie.assert_not_awaited()

    async def test_renewal_transaction_rolls_back_task_when_cookie_update_fails(self):
        with self.db.lock:
            self.db.conn.execute(
                "CREATE TRIGGER fixture_fail_cookie BEFORE UPDATE OF value ON cookies "
                "BEGIN SELECT RAISE(ABORT,'fixture-reject'); END"
            )
            self.db.conn.commit()
        probe = AsyncMock(return_value=SessionProbeResult(
            status="success", cookies={"unb": "9988", "cookie2": "new"}, access_token="fixture-token",
        ))
        with self.assertRaises(reply_server.HTTPException):
            await self.run_renewal_route(probe)
        task = self.db.get_client_renewal_task(
            user_id=self.owner, device_id="device_fixture_1234", task_id="fixture-renewal",
        )
        self.assertEqual(task["state"], "claimed")
        self.assertEqual(self.db.get_cookie_details("fixture-account")["value"], "unb=9988; cookie2=old")
        self.assertFalse(self.db.conn.in_transaction)

    async def test_owner_change_during_shutdown_cannot_start_old_owner_listener(self):
        loop = asyncio.get_running_loop()
        manager = cookie_manager.CookieManager(loop)
        old_started = asyncio.Event()

        async def old_listener():
            old_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.db.create_user("new-owner", "new-owner@example.test", "fixture-password")
                new_owner = self.db.get_user_by_username("new-owner")["id"]
                with self.db.lock:
                    self.db.conn.execute("UPDATE cookies SET user_id=? WHERE id=?", (new_owner, "fixture-account"))
                    self.db.conn.commit()
                raise

        old = loop.create_task(old_listener())
        manager.tasks["fixture-account"] = old
        manager._run_xianyu = AsyncMock()
        await old_started.wait()
        details = self.db.get_cookie_details("fixture-account")
        result = await manager.replace_cookie(
            "fixture-account", details["value"], save_to_db=False, user_id=self.owner,
            expected_cookie_revision=details["cookie_revision"], expected_cookie_value=details["value"],
        )
        self.assertEqual(result["status"], "superseded")
        manager._run_xianyu.assert_not_awaited()

    async def test_stale_runtime_handoff_does_not_cancel_current_listener(self):
        loop = asyncio.get_running_loop()
        manager = cookie_manager.CookieManager(loop)
        old = loop.create_task(asyncio.Event().wait())
        manager.tasks["fixture-account"] = old
        await asyncio.sleep(0)
        try:
            result = await manager.replace_cookie(
                "fixture-account", "unb=9988; cookie2=stale", save_to_db=False,
                user_id=self.owner, expected_cookie_revision=999,
                expected_cookie_value="unb=9988; cookie2=stale",
            )
            self.assertEqual(result["status"], "superseded")
            self.assertFalse(old.done())
            self.assertIs(manager.tasks["fixture-account"], old)
        finally:
            old.cancel()
            await asyncio.gather(old, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
