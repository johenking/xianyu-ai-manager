import asyncio
import unittest
from unittest.mock import AsyncMock

from services.session_probe_coordinator import coalesce_session_probe


class ProbeCoordinationTests(unittest.IsolatedAsyncioTestCase):
    async def test_identical_inflight_inputs_share_request_and_do_not_cache_result(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def response(*args, **kwargs):
            entered.set()
            await release.wait()
            return {"status": "success"}

        probe = AsyncMock(side_effect=response)
        args = ((1, "fixture-account", 2), "fixture-cookie", "fixture-ua", {"device_id": "same"}, probe)
        first = asyncio.create_task(coalesce_session_probe(*args))
        await entered.wait()
        second = asyncio.create_task(coalesce_session_probe(*args))
        await asyncio.sleep(0)
        release.set()
        self.assertEqual(await first, await second)
        self.assertEqual(probe.await_count, 1)
        await coalesce_session_probe(*args)
        self.assertEqual(probe.await_count, 2)

    async def test_cancelling_one_waiter_preserves_the_other(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def response(*args, **kwargs):
            entered.set()
            await release.wait()
            return "valid"

        probe = AsyncMock(side_effect=response)
        args = ((1, "fixture-account", 2), "fixture-cookie", "fixture-ua", {}, probe)
        first = asyncio.create_task(coalesce_session_probe(*args))
        await entered.wait()
        second = asyncio.create_task(coalesce_session_probe(*args))
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        release.set()
        self.assertEqual(await second, "valid")
        self.assertEqual(probe.await_count, 1)

    async def test_distinct_owner_revision_device_or_cookie_never_share(self):
        release = asyncio.Event()

        async def response(*args, **kwargs):
            await release.wait()
            return "valid"

        probe = AsyncMock(side_effect=response)
        cases = [
            ((1, "account", 2), "cookie", {"device_id": "one"}),
            ((2, "account", 2), "cookie", {"device_id": "one"}),
            ((1, "account", 3), "cookie", {"device_id": "one"}),
            ((1, "account", 2), "cookie-new", {"device_id": "one"}),
            ((1, "account", 2), "cookie", {"device_id": "two"}),
        ]
        tasks = [asyncio.create_task(coalesce_session_probe(scope, cookie, "ua", context, probe))
                 for scope, cookie, context in cases]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(probe.await_count, len(cases))
        release.set()
        await asyncio.gather(*tasks)


if __name__ == "__main__":
    unittest.main()
