"""闲鱼 PC 详情页商品指标采集器：合同、曝光缺省、容错、有界与脱敏。"""

import asyncio
import inspect
import time
import unittest
from unittest.mock import AsyncMock, patch

import item_metric_collector_xianyu as collector_module
from item_metric_collector_xianyu import collect


def _list_page(item_ids, has_next_page=False):
    return {
        "success": True,
        "items": [{"id": item_id} for item_id in item_ids],
        "has_next_page": has_next_page,
    }


def _detail(browse_cnt, want_cnt=3):
    return {
        "ret": ["SUCCESS::调用成功"],
        "data": {"itemDO": {"browseCnt": browse_cnt, "wantCnt": want_cnt}},
    }


class FakeLive:
    """只实现采集器用到的三个方法，不触碰真实网络与实例注册表。"""

    def __init__(self, pages, details):
        self._pages = pages
        self._details = details
        self.detail_calls = []
        self.closed = False
        self.max_concurrent_details = 0
        self._active_details = 0

    async def get_item_list_info(self, page_number=1, page_size=20, save_to_db=True):
        assert save_to_db is False, "采集器不得让列表接口写库"
        if page_number > len(self._pages):
            return {"success": False, "error_code": "out_of_range"}
        return self._pages[page_number - 1]

    async def get_item_info(self, item_id):
        self._active_details += 1
        self.max_concurrent_details = max(
            self.max_concurrent_details,
            self._active_details,
        )
        try:
            self.detail_calls.append(item_id)
            outcome = self._details.get(item_id)
            if isinstance(outcome, Exception):
                raise outcome
            await asyncio.sleep(0)
            return outcome
        finally:
            self._active_details -= 1

    async def close_session(self):
        self.closed = True


class ItemMetricCollectorContractTests(unittest.TestCase):
    def setUp(self):
        # 抖动只用于线上避让风控，测试里归零以免拖慢用例。
        self._jitter = patch.object(
            collector_module,
            "DETAIL_JITTER_SECONDS",
            (0.0, 0.0),
        )
        self._jitter.start()
        self.addCleanup(self._jitter.stop)

    def _run(self, live):
        with patch.object(collector_module, "_build_live", return_value=live):
            return asyncio.run(collect(
                cookie_id="account-one",
                cookie_string="unb=one; cookie2=secret-session",
            ))

    def test_collector_is_async_and_returns_bounded_rows(self):
        self.assertTrue(inspect.iscoroutinefunction(collect))
        live = FakeLive(
            [_list_page(["item-1", "item-2"])],
            {"item-1": _detail(120), "item-2": _detail(80)},
        )
        rows = self._run(live)

        self.assertIsInstance(rows, list)
        self.assertEqual(len(rows), 2)
        self.assertTrue(live.closed)
        self.assertLessEqual(live.max_concurrent_details, collector_module.DETAIL_CONCURRENCY)
        for row in rows:
            self.assertEqual(row["source"], "seller_backend_api")
            self.assertGreater(row["observed_at"], 0)
            self.assertLessEqual(row["observed_at"], time.time() + 1)

    def test_collector_omits_exposure_count(self):
        live = FakeLive([_list_page(["item-1"])], {"item-1": _detail(120, 7)})
        rows = self._run(live)

        self.assertEqual(len(rows), 1)
        self.assertNotIn("exposure_count", rows[0])
        self.assertEqual(rows[0]["view_count"], 120)
        self.assertEqual(rows[0]["want_count"], 7)

    def test_collector_skips_failed_detail_without_aborting_batch(self):
        live = FakeLive(
            [_list_page(["item-1", "item-2", "item-3"])],
            {
                "item-1": _detail(10),
                "item-2": RuntimeError("detail exploded"),
                "item-3": _detail(30),
            },
        )
        rows = self._run(live)

        self.assertEqual({row["item_id"] for row in rows}, {"item-1", "item-3"})

    def test_collector_skips_response_without_usable_counters(self):
        live = FakeLive(
            [_list_page(["item-1", "item-2"])],
            {
                "item-1": {"ret": ["FAIL_SYS_TOKEN_EXPIRED::令牌过期"]},
                "item-2": _detail(30),
            },
        )
        rows = self._run(live)

        self.assertEqual([row["item_id"] for row in rows], ["item-2"])

    def test_collector_caps_rows_at_two_hundred(self):
        pages = [
            _list_page(
                [f"item-{page * 20 + index}" for index in range(20)],
                has_next_page=True,
            )
            for page in range(15)
        ]
        details = {
            f"item-{index}": _detail(index + 1)
            for index in range(15 * 20)
        }
        live = FakeLive(pages, details)
        rows = self._run(live)

        self.assertLessEqual(len(rows), collector_module.MAX_ITEMS)
        self.assertLessEqual(len(live.detail_calls), collector_module.MAX_ITEMS)

    def test_collector_never_leaks_cookie_in_logs_or_rows(self):
        secret = "cookie2=secret-session"
        live = FakeLive(
            [_list_page(["item-1"])],
            {"item-1": RuntimeError(f"boom {secret}")},
        )
        with patch.object(collector_module.logger, "warning") as warning:
            rows = self._run(live)

        self.assertEqual(rows, [])
        emitted = " ".join(str(call) for call in warning.call_args_list)
        self.assertNotIn("secret-session", emitted)
        self.assertNotIn("secret-session", str(rows))

    def test_collector_returns_partial_result_when_budget_is_exhausted(self):
        live = FakeLive(
            [_list_page(["item-1", "item-2", "item-3"])],
            {item: _detail(10) for item in ("item-1", "item-2", "item-3")},
        )
        with patch.object(collector_module, "COLLECT_BUDGET_SECONDS", 0.0):
            rows = self._run(live)

        self.assertEqual(rows, [])
        self.assertTrue(live.closed)

    def test_collector_returns_empty_list_when_no_items_are_on_sale(self):
        live = FakeLive([_list_page([])], {})
        rows = self._run(live)

        self.assertEqual(rows, [])
        self.assertTrue(live.closed)


class ItemMetricCollectorRegistrationTests(unittest.TestCase):
    def test_runtime_registers_collector_before_scheduler_start(self):
        import application_runtime

        order = []

        async def fake_start():
            order.append("scheduler_start")
            return False

        with (
            patch.object(
                application_runtime,
                "register_item_metric_collector",
                side_effect=lambda collector: order.append(("register", collector)),
            ),
            patch.object(
                application_runtime.item_metric_scheduler,
                "start",
                side_effect=fake_start,
            ),
            patch.object(
                application_runtime.invite_bridge_poller,
                "start",
                new=AsyncMock(),
            ),
            patch.object(
                application_runtime.auto_rate_scheduler,
                "start",
                new=AsyncMock(),
            ),
            patch.object(
                application_runtime,
                "initialize_session_registry",
            ),
            patch.object(
                application_runtime,
                "_normalize_orphaned_refresh_states",
                return_value=0,
            ),
            patch.object(application_runtime, "COOKIES_LIST", []),
            patch.dict("os.environ", {}, clear=False) as environ,
        ):
            environ.pop("COOKIES_STR", None)
            manager = type("FakeManager", (), {
                "cookies": {},
                "tasks": {},
                "loop": None,
                "get_cookie_status": lambda self, cookie_id: False,
            })()
            with patch.object(
                application_runtime.cookie_manager_module,
                "manager",
                manager,
            ):
                manager.loop = asyncio.new_event_loop()
                try:
                    async def run():
                        manager.loop = asyncio.get_running_loop()
                        await application_runtime.start_runtime()

                    asyncio.run(run())
                finally:
                    pass

        self.assertEqual(len(order), 2)
        self.assertEqual(order[0][0], "register")
        self.assertIs(order[0][1], collector_module.collect)
        self.assertEqual(order[1], "scheduler_start")


if __name__ == "__main__":
    unittest.main()
