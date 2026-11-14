import asyncio
import sqlite3
import sys
import threading
import types

import pytest

import invite_bridge
import invite_bridge_poller as poller_module
from services.chat_send_scheduler import NotSent


class _BridgeDatabase:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.lock = threading.RLock()
        self.conn.execute(
            """
            CREATE TABLE invite_bridge_operations (
                operation_key TEXT PRIMARY KEY,
                operation_type TEXT NOT NULL,
                order_id TEXT NOT NULL,
                cookie_id TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                provider_ref TEXT DEFAULT '',
                response_json TEXT DEFAULT '{}',
                last_error TEXT DEFAULT '',
                attempts INTEGER DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        self.conn.commit()
        self.order = {
            "order_id": "order-1",
            "cookie_id": "account-1",
            "item_id": "item-1",
            "buyer_id": "buyer-1",
            "chat_id": "chat-1",
            "order_status": "pending_ship",
        }

    def close(self):
        self.conn.close()

    def get_order_by_id(self, _order_id):
        return dict(self.order)

    def is_invite_auto_fulfillment_enabled(self, cookie_id, item_id):
        return (cookie_id, item_id) == ("account-1", "item-1")


def _message_body(operation_key: str) -> invite_bridge.SendMessageRequest:
    return invite_bridge.SendMessageRequest(
        operationKey=operation_key,
        orderId="order-1",
        cookieId="account-1",
        chatId="chat-1",
        toUserId="buyer-1",
        text="fixture message",
        requestId=operation_key,
    )


def _install_fake_xianyu(monkeypatch, live):
    module = types.ModuleType("XianyuAutoAsync")

    class DirectMessageNotSubmitted(RuntimeError):
        pass

    class XianyuLive:
        @staticmethod
        def get_instance(_cookie_id):
            return live

        @staticmethod
        def _direct_frame_error_summary(response):
            code = response.get("code") if isinstance(response, dict) else None
            return {"code": None if code is None else str(code)}

    module.DirectMessageNotSubmitted = DirectMessageNotSubmitted
    module.XianyuLive = XianyuLive
    monkeypatch.setitem(sys.modules, "XianyuAutoAsync", module)


@pytest.fixture()
def bridge_database(monkeypatch):
    database = _BridgeDatabase()
    monkeypatch.setattr(invite_bridge, "db_manager", database)

    async def accept_request(_request, _payload):
        return None

    monkeypatch.setattr(invite_bridge, "_verify_request", accept_request)
    yield database
    database.close()


def test_not_sent_is_recoverable_failed_and_same_key_retries(monkeypatch, bridge_database):
    class _Socket:
        closed = False

    class _Live:
        ws = _Socket()

        def __init__(self):
            self.calls = 0

        async def _verify_paid_order_for_delivery(self, **_kwargs):
            return {"allowed": True}

        async def send_msg(self, *_args, wait_for_response=False):
            assert wait_for_response is True
            self.calls += 1
            if self.calls == 1:
                raise NotSent("queue_timeout")
            return {"code": 200}

    live = _Live()
    _install_fake_xianyu(monkeypatch, live)
    body = _message_body("confirmation-message-not-sent")

    first = asyncio.run(invite_bridge.send_invite_message(None, body))
    second = asyncio.run(invite_bridge.send_invite_message(None, body))

    assert first["state"] == "failed"
    assert first["lastError"] == "message_not_sent_prewrite"
    assert first["providerRef"] is None
    assert second["state"] == "succeeded"
    assert second["attempts"] == 2
    assert live.calls == 2


def test_unknown_write_stays_ambiguous_and_is_never_replayed(monkeypatch, bridge_database):
    class _Socket:
        closed = False

    class _Live:
        ws = _Socket()

        def __init__(self):
            self.calls = 0

        async def _verify_paid_order_for_delivery(self, **_kwargs):
            return {"allowed": True}

        async def send_msg(self, *_args, **_kwargs):
            self.calls += 1
            raise RuntimeError("write outcome unknown")

    live = _Live()
    _install_fake_xianyu(monkeypatch, live)
    body = _message_body("confirmation-message-unknown")

    first = asyncio.run(invite_bridge.send_invite_message(None, body))
    replay = asyncio.run(invite_bridge.send_invite_message(None, body))

    assert first["state"] == "ambiguous"
    assert first["providerRef"] == body.operation_key
    assert replay["state"] == "ambiguous"
    assert replay["attempts"] == 1
    assert live.calls == 1


def test_successful_ack_is_idempotent_and_is_never_resent(monkeypatch, bridge_database):
    class _Socket:
        closed = False

    class _Live:
        ws = _Socket()

        def __init__(self):
            self.calls = 0

        async def _verify_paid_order_for_delivery(self, **_kwargs):
            return {"allowed": True}

        async def send_msg(self, *_args, **_kwargs):
            self.calls += 1
            return {"code": 200}

    live = _Live()
    _install_fake_xianyu(monkeypatch, live)
    body = _message_body("confirmation-message-success")

    first = asyncio.run(invite_bridge.send_invite_message(None, body))
    replay = asyncio.run(invite_bridge.send_invite_message(None, body))

    assert first["state"] == "succeeded"
    assert replay["state"] == "succeeded"
    assert replay["attempts"] == 1
    assert live.calls == 1


class _PollerDatabase:
    def __init__(self):
        self.orders = {
            "order-fast": {
                "order_id": "order-fast",
                "cookie_id": "account-fast",
                "item_id": "item-1",
                "buyer_id": "buyer-fast",
                "chat_id": "chat-fast",
                "order_status": "pending_ship",
                "amount": "3.88",
                "quantity": 1,
                "system_shipped": 0,
            }
        }

    def get_all_cookies(self):
        return {
            "account-slow": "fixture-cookie-slow",
            "account-fast": "fixture-cookie-fast",
        }

    def get_orders_by_cookie(self, cookie_id, limit=200):
        del limit
        return [
            dict(order)
            for order in self.orders.values()
            if order["cookie_id"] == cookie_id
        ]

    def get_order_by_id(self, order_id):
        order = self.orders.get(order_id)
        return dict(order) if order else None

    def find_chat_id_by_buyer(self, _cookie_id, _buyer_id):
        return None


def _install_poller_xianyu(monkeypatch):
    module = types.ModuleType("XianyuAutoAsync")

    class _Socket:
        closed = False

    class _Live:
        ws = _Socket()

        async def _verify_paid_order_for_delivery(self, **_kwargs):
            return {"allowed": True}

    class XianyuLive:
        @staticmethod
        def get_instance(_cookie_id):
            return _Live()

    module.XianyuLive = XianyuLive
    module.DirectMessageNotSubmitted = RuntimeError
    monkeypatch.setitem(sys.modules, "XianyuAutoAsync", module)


def test_slow_discovery_no_longer_blocks_fast_local_dispatch_and_reconcile_is_last(
    monkeypatch,
):
    database = _PollerDatabase()
    poller = poller_module.InviteBridgePoller()
    sequence = []

    monkeypatch.setattr(poller_module, "db_manager", database)
    monkeypatch.setattr(poller_module, "_allowed_item_ids", lambda _cookie_id: {"item-1"})
    monkeypatch.setattr(poller_module, "_message_operation_exists", lambda *_args: False)
    monkeypatch.setattr(poller_module, "record_delivery_stage", lambda *_args: None)
    _install_poller_xianyu(monkeypatch)

    discovery_started = asyncio.Event()
    release_discovery = asyncio.Event()
    fast_sent = asyncio.Event()

    async def blocked_discovery():
        sequence.append("discovery-start")
        discovery_started.set()
        await release_discovery.wait()
        sequence.append("discovery-end")

    async def reconcile():
        sequence.append("reconcile")
        return 0

    async def send_event(payload):
        sequence.append(f"send:{payload['cookieId']}")
        fast_sent.set()

    monkeypatch.setattr(poller, "_discover_platform_orders", blocked_discovery)
    monkeypatch.setattr(poller, "_reconcile_shipped_drift", reconcile)
    monkeypatch.setattr(poller_module, "_send_order_event_to_invite", send_event)

    async def run():
        task = asyncio.create_task(poller.scan_once())
        await asyncio.wait_for(discovery_started.wait(), timeout=0.5)
        await asyncio.wait_for(fast_sent.wait(), timeout=0.5)
        assert not task.done()
        release_discovery.set()
        sent = await asyncio.wait_for(task, timeout=0.5)
        return sent

    assert asyncio.run(run()) == 1
    assert "send:account-fast" in sequence
    assert sequence.index("send:account-fast") < sequence.index("discovery-end")
    assert sequence[-1] == "reconcile"


def test_newly_discovered_fast_account_dispatches_before_slow_peer_finishes(monkeypatch):
    class _Database:
        def __init__(self):
            self.orders = {}

        def get_all_cookies(self):
            return {
                "account-fast": "fixture-fast",
                "account-slow": "fixture-slow",
            }

        def get_cookie_details(self, _cookie_id):
            return {}

        def get_orders_by_cookie(self, cookie_id, limit=200):
            del limit
            return [
                dict(order)
                for order in self.orders.values()
                if order["cookie_id"] == cookie_id
            ]

        def get_order_by_id(self, order_id):
            order = self.orders.get(order_id)
            return dict(order) if order else None

        def insert_or_update_order(self, **values):
            self.orders[values["order_id"]] = dict(values)
            return True

        def apply_order_sync_update(self, **values):
            order = self.orders[values["order_id"]]
            order["order_status"] = values["incoming_status"]
            return {"updated": True}

        def find_chat_id_by_buyer(self, _cookie_id, _buyer_id):
            return None

    database = _Database()
    poller = poller_module.InviteBridgePoller()
    slow_started = asyncio.Event()
    release_slow = asyncio.Event()
    fast_sent = asyncio.Event()

    class _OrderClient:
        def __init__(self, **_kwargs):
            pass

        async def discover(self, *, cookie_id, **_kwargs):
            if cookie_id == "account-slow":
                slow_started.set()
                await release_slow.wait()
                return {"success": True, "orders": []}
            return {
                "success": True,
                "orders": [
                    {
                        "order_id": "order-discovered-fast",
                        "item_id": "item-1",
                        "buyer_id": "buyer-fast",
                        "order_status": "pending_ship",
                        "order_business_type": poller_module.ORDER_BUSINESS_ORDINARY,
                        "amount": "3.88",
                        "quantity": "1",
                        "item_title": "fixture",
                    }
                ],
            }

    monkeypatch.setattr(poller_module, "db_manager", database)
    monkeypatch.setattr(poller_module, "_allowed_item_ids", lambda _cookie_id: {"item-1"})
    monkeypatch.setattr(poller_module, "_message_operation_exists", lambda *_args: False)
    monkeypatch.setattr(poller_module, "XianyuOrderListClient", _OrderClient)
    monkeypatch.setattr(poller_module, "get_order_sync_lock", lambda _cookie_id: asyncio.Lock())
    monkeypatch.setattr(poller_module, "record_delivery_stage", lambda *_args: None)
    _install_poller_xianyu(monkeypatch)

    async def send_event(payload):
        assert payload["cookieId"] == "account-fast"
        fast_sent.set()

    async def no_reconcile():
        return 0

    monkeypatch.setattr(poller_module, "_send_order_event_to_invite", send_event)
    monkeypatch.setattr(poller, "_reconcile_shipped_drift", no_reconcile)

    async def run():
        task = asyncio.create_task(poller.scan_once())
        await asyncio.wait_for(slow_started.wait(), timeout=0.5)
        await asyncio.wait_for(fast_sent.wait(), timeout=0.5)
        assert not task.done()
        release_slow.set()
        return await asyncio.wait_for(task, timeout=0.5)

    assert asyncio.run(run()) == 1


def test_new_platform_order_dispatches_while_other_account_local_pending_is_blocked(
    monkeypatch,
):
    class _Database:
        def __init__(self):
            self.orders = {
                "order-local-slow": {
                    "order_id": "order-local-slow",
                    "cookie_id": "account-slow",
                    "item_id": "item-1",
                    "buyer_id": "buyer-slow",
                    "chat_id": "chat-slow",
                    "order_status": "pending_ship",
                    "amount": "3.88",
                    "quantity": 1,
                    "system_shipped": 0,
                }
            }

        def get_all_cookies(self):
            return {
                "account-fast": "fixture-fast",
                "account-slow": "fixture-slow",
            }

        def get_cookie_details(self, _cookie_id):
            return {}

        def get_orders_by_cookie(self, cookie_id, limit=200):
            del limit
            return [
                dict(order)
                for order in self.orders.values()
                if order["cookie_id"] == cookie_id
            ]

        def get_order_by_id(self, order_id):
            order = self.orders.get(order_id)
            return dict(order) if order else None

        def insert_or_update_order(self, **values):
            self.orders[values["order_id"]] = dict(values)
            return True

        def apply_order_sync_update(self, **values):
            order = self.orders[values["order_id"]]
            order["order_status"] = values["incoming_status"]
            return {"updated": True}

        def find_chat_id_by_buyer(self, _cookie_id, _buyer_id):
            return None

    database = _Database()
    poller = poller_module.InviteBridgePoller()
    slow_local_started = asyncio.Event()
    release_slow_local = asyncio.Event()
    fast_sent = asyncio.Event()

    class _OrderClient:
        def __init__(self, **_kwargs):
            pass

        async def discover(self, *, cookie_id, **_kwargs):
            if cookie_id == "account-fast":
                # Make the critical ordering deterministic without sleeping: the
                # newly discovered A order appears only after B is demonstrably
                # blocked inside its pre-existing local pending verification.
                await slow_local_started.wait()
                return {
                    "success": True,
                    "orders": [
                        {
                            "order_id": "order-new-fast",
                            "item_id": "item-1",
                            "buyer_id": "buyer-fast",
                            "order_status": "pending_ship",
                            "order_business_type": poller_module.ORDER_BUSINESS_ORDINARY,
                            "amount": "3.88",
                            "quantity": 1,
                            "item_title": "fixture",
                        }
                    ],
                }
            return {"success": True, "orders": []}

    class _Socket:
        closed = False

    class _Live:
        ws = _Socket()

        async def _verify_paid_order_for_delivery(self, *, order_id, **_kwargs):
            if order_id == "order-local-slow":
                slow_local_started.set()
                await release_slow_local.wait()
            return {"allowed": True}

    xianyu = types.ModuleType("XianyuAutoAsync")

    class XianyuLive:
        @staticmethod
        def get_instance(_cookie_id):
            return _Live()

    xianyu.XianyuLive = XianyuLive
    xianyu.DirectMessageNotSubmitted = RuntimeError

    async def send_event(payload):
        if payload["cookieId"] == "account-fast":
            assert not release_slow_local.is_set()
            fast_sent.set()

    monkeypatch.setitem(sys.modules, "XianyuAutoAsync", xianyu)
    monkeypatch.setattr(poller_module, "db_manager", database)
    monkeypatch.setattr(poller_module, "_allowed_item_ids", lambda _cookie_id: {"item-1"})
    monkeypatch.setattr(poller_module, "_message_operation_exists", lambda *_args: False)
    monkeypatch.setattr(poller_module, "XianyuOrderListClient", _OrderClient)
    monkeypatch.setattr(poller_module, "get_order_sync_lock", lambda _cookie_id: asyncio.Lock())
    monkeypatch.setattr(poller_module, "record_delivery_stage", lambda *_args: None)
    monkeypatch.setattr(poller_module, "_send_order_event_to_invite", send_event)
    monkeypatch.setattr(poller, "_reconcile_shipped_drift", lambda: asyncio.sleep(0, result=0))

    async def run():
        task = asyncio.create_task(poller.scan_once())
        await asyncio.wait_for(slow_local_started.wait(), timeout=0.5)
        await asyncio.wait_for(fast_sent.wait(), timeout=0.5)
        assert not release_slow_local.is_set()
        assert not task.done()
        release_slow_local.set()
        return await asyncio.wait_for(task, timeout=0.5)

    assert asyncio.run(run()) == 2


def test_scan_round_cancellation_collects_local_discovery_tasks_and_guards(monkeypatch):
    poller = poller_module.InviteBridgePoller()
    local_started = asyncio.Event()
    discovery_started = asyncio.Event()
    never = asyncio.Event()
    cancelled = set()

    class _Database:
        def get_all_cookies(self):
            return {"account-blocked": "fixture-cookie"}

    async def blocked_local(_accounts, _trusted):
        try:
            async with poller._account_dispatch_guard("account-blocked"):
                async with poller._dispatch_semaphore:
                    local_started.set()
                    await never.wait()
        finally:
            cancelled.add("local")

    async def blocked_discovery(*, on_account_ready=None):
        assert on_account_ready is not None
        discovery_started.set()
        try:
            await never.wait()
        finally:
            cancelled.add("discovery")

    monkeypatch.setattr(poller_module, "db_manager", _Database())
    monkeypatch.setattr(poller, "_scan_accounts_pending", blocked_local)
    monkeypatch.setattr(poller, "_discover_platform_orders", blocked_discovery)

    async def run():
        task = asyncio.create_task(poller.scan_once())
        await asyncio.wait_for(local_started.wait(), timeout=0.5)
        await asyncio.wait_for(discovery_started.wait(), timeout=0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())

    assert cancelled == {"local", "discovery"}
    assert poller._account_dispatch_locks == {}
    assert poller._account_dispatch_users == {}
    assert poller._dispatch_semaphore._value == poller_module.ACCOUNT_DISPATCH_CONCURRENCY


def test_account_dispatch_is_bounded_and_same_account_is_serialized(monkeypatch):
    poller = poller_module.InviteBridgePoller()
    active = 0
    max_active = 0
    per_account_active = {}
    per_account_max = {}

    async def fake_scan(cookie_id, _trusted):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        per_account_active[cookie_id] = per_account_active.get(cookie_id, 0) + 1
        per_account_max[cookie_id] = max(
            per_account_max.get(cookie_id, 0), per_account_active[cookie_id]
        )
        try:
            await asyncio.sleep(0.02)
            return 0
        finally:
            active -= 1
            per_account_active[cookie_id] -= 1

    monkeypatch.setattr(poller, "_scan_account_pending_unlocked", fake_scan)

    asyncio.run(
        poller._scan_accounts_pending(
            ["account-a", "account-a", "account-b", "account-c", "account-d"],
            set(),
        )
    )

    assert max_active <= poller_module.ACCOUNT_DISPATCH_CONCURRENCY
    assert max_active >= 2
    assert per_account_max["account-a"] == 1
    assert poller._account_dispatch_locks == {}
    assert poller._account_dispatch_users == {}


def test_concurrent_trusted_scans_share_the_global_dispatch_bound(monkeypatch):
    poller = poller_module.InviteBridgePoller()
    active = 0
    max_active = 0

    async def fake_trusted(**_kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0.02)
            return 1
        finally:
            active -= 1

    monkeypatch.setattr(poller, "_scan_trusted_order_unlocked", fake_trusted)

    async def run():
        return await asyncio.gather(
            *(
                poller.scan_trusted_order(
                    cookie_id=f"account-{index}",
                    order_id=f"order-{index}",
                    item_id="item-1",
                    buyer_id=f"buyer-{index}",
                    chat_id=f"chat-{index}",
                    payment_check={"allowed": True},
                )
                for index in range(8)
            )
        )

    assert asyncio.run(run()) == [1] * 8
    assert max_active <= poller_module.ACCOUNT_DISPATCH_CONCURRENCY
    assert max_active == poller_module.ACCOUNT_DISPATCH_CONCURRENCY
    assert poller._account_dispatch_locks == {}
    assert poller._account_dispatch_users == {}


def test_account_dispatch_cancellation_releases_active_locks(monkeypatch):
    poller = poller_module.InviteBridgePoller()
    started = set()
    cancelled = set()
    enough_started = asyncio.Event()
    never = asyncio.Event()

    async def blocked_scan(cookie_id, _trusted):
        started.add(cookie_id)
        if len(started) == poller_module.ACCOUNT_DISPATCH_CONCURRENCY:
            enough_started.set()
        try:
            await never.wait()
            return 0
        finally:
            cancelled.add(cookie_id)

    monkeypatch.setattr(poller, "_scan_account_pending_unlocked", blocked_scan)

    async def run():
        task = asyncio.create_task(
            poller._scan_accounts_pending(
                ["account-a", "account-b", "account-c", "account-d"],
                set(),
            )
        )
        await asyncio.wait_for(enough_started.wait(), timeout=0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

    asyncio.run(run())

    assert cancelled == started
    assert poller._account_dispatch_locks == {}
    assert poller._account_dispatch_users == {}


def test_prewrite_failed_message_still_counts_as_downstream_operation(monkeypatch):
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.execute(
        """
        CREATE TABLE invite_bridge_operations (
            operation_key TEXT PRIMARY KEY,
            operation_type TEXT NOT NULL,
            order_id TEXT NOT NULL,
            cookie_id TEXT NOT NULL,
            status TEXT NOT NULL,
            last_error TEXT DEFAULT ''
        )
        """
    )
    connection.execute(
        "INSERT INTO invite_bridge_operations(operation_key,operation_type,order_id,cookie_id,status,last_error) "
        "VALUES ('confirmation-message-1','message','order-1','account-1','failed','message_not_sent_prewrite')"
    )
    connection.commit()
    database = types.SimpleNamespace(conn=connection, lock=threading.RLock())
    monkeypatch.setattr(poller_module, "db_manager", database)

    try:
        assert poller_module._message_operation_exists("order-1", "account-1") is True
    finally:
        connection.close()
