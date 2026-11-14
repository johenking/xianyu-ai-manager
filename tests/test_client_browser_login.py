import json
import os
import tempfile
import time
import unittest

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from client_browser_login import (
    ClientBrowserError,
    ClientLoginSessionManager,
    DeviceChallengeManager,
    b64url_encode,
    canonical_json,
    public_jwk_from_key,
)
from db_manager import DBManager
from schema_migrations import MIGRATIONS


def _raw_signature(private_key, payload):
    from cryptography.hazmat.primitives.asymmetric.utils import (
        decode_dss_signature,
    )

    der = private_key.sign(canonical_json(payload), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return b64url_encode(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


class ClientLoginSessionTests(unittest.TestCase):
    def test_session_is_bound_to_device_mode_and_single_import(self):
        manager = ClientLoginSessionManager(ttl_seconds=300)
        status = manager.create(
            owner_user_id=7,
            device_id="device_fixture_1234",
            mode="password",
        )

        with self.assertRaises(ClientBrowserError) as wrong_device:
            manager.consume_for_import(
                session_id=status["session_id"],
                device_id="other_device_12345",
                mode="password",
            )
        self.assertEqual(wrong_device.exception.http_status, 403)

        manager.consume_for_import(
            session_id=status["session_id"],
            device_id="device_fixture_1234",
            mode="password",
        )
        with self.assertRaises(ClientBrowserError) as replay:
            manager.consume_for_import(
                session_id=status["session_id"],
                device_id="device_fixture_1234",
                mode="password",
            )
        self.assertEqual(replay.exception.http_status, 409)

    def test_success_requires_persisted_account_and_frontend_confirmation(self):
        manager = ClientLoginSessionManager()
        status = manager.create(
            owner_user_id=7,
            device_id="device_fixture_1234",
            mode="qr",
        )
        manager.consume_for_import(
            session_id=status["session_id"],
            device_id="device_fixture_1234", mode="qr",
        )
        persisted = manager.persisted(status["session_id"], account_id="account-1")
        self.assertEqual(persisted["state"], "awaiting_confirmation")
        with self.assertRaises(ClientBrowserError):
            manager.confirm(
                session_id=status["session_id"],
                owner_user_id=7,
                account_id="other-account",
            )
        completed = manager.confirm(
            session_id=status["session_id"],
            owner_user_id=7,
            account_id="account-1",
        )
        self.assertEqual(completed["state"], "success")

    def test_session_rejects_removed_native_helper_client_type(self):
        # 本机助手已彻底移除：native_helper 不再是合法的设备连接类型。
        manager = ClientLoginSessionManager()
        with self.assertRaises(ClientBrowserError) as removed:
            manager.create(
                owner_user_id=7,
                device_id="device_fixture_1234",
                mode="qr",
                client_type="native_helper",
            )
        self.assertEqual(removed.exception.error_code, "unsupported_client_type")


class ClientDeviceProofTests(unittest.TestCase):
    def test_challenge_is_signed_bound_and_not_replayable(self):
        private_key = ec.generate_private_key(ec.SECP256R1())
        public_jwk = public_jwk_from_key(private_key.public_key())
        manager = DeviceChallengeManager(ttl_seconds=60)
        challenge = manager.create(
            device_id="device_fixture_1234",
            owner_user_id=7,
            purpose="login_import",
        )
        binding = {"session_id": "session-1", "mode": "qr"}
        payload = manager.proof_payload(challenge, binding)
        signature = _raw_signature(private_key, payload)

        manager.verify(
            challenge_id=challenge["challenge_id"],
            device_id="device_fixture_1234",
            purpose="login_import",
            public_jwk=public_jwk,
            signature=signature,
            binding=binding,
        )
        with self.assertRaises(ClientBrowserError) as replay:
            manager.verify(
                challenge_id=challenge["challenge_id"],
                device_id="device_fixture_1234",
                purpose="login_import",
                public_jwk=public_jwk,
                signature=signature,
                binding=binding,
            )
        self.assertEqual(replay.exception.http_status, 409)


class ClientRenewalDatabaseTests(unittest.TestCase):
    def setUp(self):
        handle, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.db = DBManager(self.db_path)
        self.signing = ec.generate_private_key(ec.SECP256R1())
        self.encryption = ec.generate_private_key(ec.SECP256R1())
        with self.db.lock:
            self.db.conn.execute(
                "INSERT INTO cookies (id, value, user_id, xianyu_unb) "
                "VALUES ('account-1', 'unb=account-1; cookie2=session', 1, 'account-1')"
            )
            self.db.conn.commit()
        self.db.register_client_browser_device(
            user_id=1,
            device_id="device_fixture_1234",
            browser_family="chrome",
            display_name="Fixture Chrome",
            signing_public_jwk=public_jwk_from_key(self.signing.public_key()),
            encryption_public_jwk=public_jwk_from_key(self.encryption.public_key()),
        )

    def tearDown(self):
        self.db.conn.close()
        os.unlink(self.db_path)

    def test_unapproved_password_does_not_change_credentials_or_refresh_flag(self):
        details = self.db.get_cookie_details("account-1")
        self.assertEqual(details["password"], "")
        self.assertFalse(details["cookie_refresh_enabled"])
        with self.db.lock:
            encrypted, enabled, count = self.db.conn.execute(
                "SELECT password_encrypted, cookie_refresh_enabled, "
                "(SELECT COUNT(*) FROM account_renewal_bindings) "
                "FROM cookies WHERE id = 'account-1'"
            ).fetchone()
        self.assertEqual(encrypted, "")
        self.assertEqual(enabled, 0)
        self.assertEqual(count, 0)
        self.assertEqual(MIGRATIONS[-1].version, "2026091502")

    def test_registered_device_keys_are_immutable(self):
        replacement = ec.generate_private_key(ec.SECP256R1())
        with self.assertRaises(ClientBrowserError) as mismatch:
            self.db.register_client_browser_device(
                user_id=1,
                device_id="device_fixture_1234",
                browser_family="chrome",
                display_name="Fixture Chrome",
                signing_public_jwk=public_jwk_from_key(replacement.public_key()),
                encryption_public_jwk=public_jwk_from_key(self.encryption.public_key()),
            )
        self.assertEqual(mismatch.exception.http_status, 409)
        self.assertEqual(mismatch.exception.error_code, "device_key_mismatch")
        # 本机助手已移除：native_helper 类型在归一化阶段即被拒绝。
        with self.assertRaises(ClientBrowserError) as removed_type:
            self.db.register_client_browser_device(
                user_id=1,
                device_id="device_fixture_1234",
                browser_family="chrome",
                client_type="native_helper",
                display_name="Fixture Chrome",
                signing_public_jwk=public_jwk_from_key(self.signing.public_key()),
                encryption_public_jwk=public_jwk_from_key(self.encryption.public_key()),
            )
        self.assertEqual(removed_type.exception.error_code, "unsupported_client_type")

    def test_removed_native_helper_cannot_register_and_old_devices_default_to_extension(self):
        # 本机助手已移除：注册 native_helper 设备直接被拒；历史设备默认按 extension 解释。
        native = ec.generate_private_key(ec.SECP256R1())
        native_encryption = ec.generate_private_key(ec.SECP256R1())
        with self.assertRaises(ClientBrowserError) as removed:
            self.db.register_client_browser_device(
                user_id=1,
                device_id="native_helper_fixture_1",
                browser_family="chrome",
                client_type="native_helper",
                display_name="Native helper",
                signing_public_jwk=public_jwk_from_key(native.public_key()),
                encryption_public_jwk=public_jwk_from_key(native_encryption.public_key()),
            )
        self.assertEqual(removed.exception.error_code, "unsupported_client_type")
        self.assertEqual(
            self.db.get_client_browser_device(
                user_id=1, device_id="device_fixture_1234"
            )["client_type"],
            "extension",
        )
        # 数据库 CHECK 约束仍保护该列不被写入未知类型。
        with self.db.lock, self.assertRaises(Exception):
            self.db.conn.execute(
                "UPDATE client_browser_devices SET client_type = 'invalid' "
                "WHERE device_id = 'device_fixture_1234'"
            )
        self.db.conn.rollback()

    def test_task_is_device_bound_expires_and_ciphertext_is_single_claim(self):
        authorized_at = time.time()
        self.db.bind_account_renewal_device(
            user_id=1, cookie_id="account-1",
            device_id="device_fixture_1234",
            username="seller@example.com", password="secret",
            authorized_at=authorized_at,
        )
        task = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="test",
        )

        with self.assertRaises(ClientBrowserError) as wrong_device:
            self.db.claim_client_renewal_task(
                user_id=1, device_id="other_device_12345", task_id=task["task_id"],
            )
        self.assertEqual(wrong_device.exception.http_status, 404)
        claimed = self.db.claim_client_renewal_task(
            user_id=1, device_id="device_fixture_1234", task_id=task["task_id"],
        )
        serialized = json.dumps(claimed)
        self.assertNotIn("seller@example.com", serialized)
        self.assertNotIn("secret", serialized)
        with self.db.lock:
            encrypted_payload = self.db.conn.execute(
                "SELECT encrypted_payload_json FROM client_renewal_tasks WHERE task_id = ?",
                (task["task_id"],),
            ).fetchone()[0]
        self.assertEqual(encrypted_payload, "")
        with self.assertRaises(ClientBrowserError) as replay:
            self.db.claim_client_renewal_task(
                user_id=1, device_id="device_fixture_1234", task_id=task["task_id"],
            )
        self.assertEqual(replay.exception.http_status, 409)

        self.assertTrue(self.db.set_client_renewal_task_state(
            user_id=1,
            device_id="device_fixture_1234",
            task_id=task["task_id"],
            expected_state="claimed",
            state="failed",
            error_code="fixture_complete",
        ))
        expired = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="expired", now=100.0,
        )
        # 续期任务 TTL 已放宽到 300 秒；在创建时刻 +301 秒时领取应判定过期。
        with self.assertRaises(ClientBrowserError) as expiry:
            self.db.claim_client_renewal_task(
                user_id=1, device_id="device_fixture_1234",
                task_id=expired["task_id"], now=401.0,
            )
        self.assertEqual(expiry.exception.http_status, 410)

    def _bind(self, cookie_id, *, authorized_at=None):
        with self.db.lock:
            self.db.conn.execute(
                "INSERT OR IGNORE INTO cookies (id, value, user_id, xianyu_unb) "
                "VALUES (?, ?, 1, ?)",
                (cookie_id, f"unb={cookie_id}; cookie2=session", cookie_id),
            )
            self.db.conn.commit()
        self.db.bind_account_renewal_device(
            user_id=1,
            cookie_id=cookie_id,
            device_id="device_fixture_1234",
            username=f"{cookie_id}@example.com",
            password="secret",
            authorized_at=time.time() if authorized_at is None else authorized_at,
        )

    def test_claim_next_task_does_not_leave_a_dangling_transaction(self):
        # 回归 2026-08-31 P0：清扫过期任务的 UPDATE 会隐式开启事务，
        # 而它此前只在 rowcount>0 时提交；没有过期任务时事务悬空，
        # 后续 BEGIN IMMEDIATE 直接抛 "cannot start a transaction within a transaction"。
        self._bind("account-1")
        task = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="test",
        )

        claimed = self.db.claim_next_client_renewal_task(
            user_id=1, device_id="device_fixture_1234",
        )

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["task_id"], task["task_id"])
        self.assertEqual(claimed["state"], "claimed")
        self.assertEqual(claimed["account_id"], "account-1")
        self.assertTrue(claimed["encrypted_payload"])
        self.assertFalse(
            self.db.conn.in_transaction,
            "领取完成后连接不得停留在打开的事务里",
        )
        with self.db.lock:
            state, payload = self.db.conn.execute(
                "SELECT state, encrypted_payload_json FROM client_renewal_tasks "
                "WHERE task_id = ?",
                (task["task_id"],),
            ).fetchone()
        self.assertEqual(state, "claimed")
        self.assertEqual(payload, "", "领取后密文必须清空，保证单次领取")

    def test_claim_next_task_sweeps_expired_and_takes_the_live_one_atomically(self):
        self._bind("account-1")
        self._bind("account-2")
        stale = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="stale", now=100.0,
        )
        fresh = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-2", trigger="fresh", now=1000.0,
        )

        claimed = self.db.claim_next_client_renewal_task(
            user_id=1, device_id="device_fixture_1234", now=1001.0,
        )

        self.assertEqual(claimed["task_id"], fresh["task_id"])
        self.assertFalse(self.db.conn.in_transaction)
        with self.db.lock:
            rows = dict(self.db.conn.execute(
                "SELECT task_id, state FROM client_renewal_tasks"
            ).fetchall())
        self.assertEqual(rows[stale["task_id"]], "expired")
        self.assertEqual(rows[fresh["task_id"]], "claimed")

    def test_claim_next_task_skips_rows_whose_payload_was_already_taken(self):
        # payload 为空说明该行已被领取过（异常残留）；应跳过它继续找下一条，
        # 而不是把整次轮询打成 409。
        self._bind("account-1")
        self._bind("account-2")
        broken = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="broken", now=100.0,
        )
        good = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-2", trigger="good", now=101.0,
        )
        with self.db.lock:
            self.db.conn.execute(
                "UPDATE client_renewal_tasks SET encrypted_payload_json = '' "
                "WHERE task_id = ?",
                (broken["task_id"],),
            )
            self.db.conn.commit()

        claimed = self.db.claim_next_client_renewal_task(
            user_id=1, device_id="device_fixture_1234", now=102.0,
        )

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["task_id"], good["task_id"])
        self.assertFalse(self.db.conn.in_transaction)

    def test_claim_next_task_returns_none_and_commits_the_sweep(self):
        self._bind("account-1")
        stale = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="stale", now=100.0,
        )

        self.assertIsNone(self.db.claim_next_client_renewal_task(
            user_id=1, device_id="device_fixture_1234", now=1000.0,
        ))

        self.assertFalse(self.db.conn.in_transaction)
        with self.db.lock:
            state, error_code = self.db.conn.execute(
                "SELECT state, error_code FROM client_renewal_tasks WHERE task_id = ?",
                (stale["task_id"],),
            ).fetchone()
        self.assertEqual(state, "expired")
        self.assertEqual(error_code, "task_expired")

    def _force_task_state(self, task_id, state):
        with self.db.lock:
            self.db.conn.execute(
                "UPDATE client_renewal_tasks SET state = ? WHERE task_id = ?",
                (state, task_id),
            )
            self.db.conn.commit()

    def test_active_client_task_lookup_tracks_the_live_states(self):
        # 状态页据此判断「浏览器在用户本机上跑着」，服务端注册表在此期间永远为空。
        self._bind("account-1")
        task = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="test", now=100.0,
        )

        for state in ("pending", "claimed", "validating"):
            with self.subTest(state=state):
                self._force_task_state(task["task_id"], state)
                active = self.db.get_active_client_renewal_task("account-1", now=200.0)
                self.assertIsNotNone(active)
                self.assertEqual(active["state"], state)
                self.assertEqual(active["task_id"], task["task_id"])

        for state in ("success", "failed", "expired", "cancelled"):
            with self.subTest(state=state):
                self._force_task_state(task["task_id"], state)
                self.assertIsNone(
                    self.db.get_active_client_renewal_task("account-1", now=200.0)
                )

    def test_action_required_task_keeps_the_extension_grace_window(self):
        # 插件在 action_required 后还会守候 expiresAt + 14 分钟等用户完成验证
        # （browser_extension/background.js），服务端必须用同一个宽限。
        self._bind("account-1")
        task = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="test", now=100.0,
        )
        expires_at = task["expires_at"]
        self._force_task_state(task["task_id"], "action_required")

        self.assertIsNotNone(self.db.get_active_client_renewal_task(
            "account-1", now=expires_at + 60,
        ))
        self.assertIsNone(self.db.get_active_client_renewal_task(
            "account-1", now=expires_at + 14 * 60 + 1,
        ))
        # pending 不享有该宽限：过了 TTL 就算掉线。
        self._force_task_state(task["task_id"], "pending")
        self.assertIsNone(self.db.get_active_client_renewal_task(
            "account-1", now=expires_at + 1,
        ))

    def test_active_client_task_lookup_is_scoped_to_the_account(self):
        self._bind("account-1")
        self._bind("account-2")
        task = self.db.create_client_renewal_task(
            user_id=1, cookie_id="account-1", trigger="test", now=100.0,
        )

        self.assertEqual(
            self.db.get_active_client_renewal_task("account-1", now=200.0)["task_id"],
            task["task_id"],
        )
        self.assertIsNone(
            self.db.get_active_client_renewal_task("account-2", now=200.0)
        )


if __name__ == "__main__":
    unittest.main()
