"""Share only identical in-flight probes; never cache a credential or a result."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any, Awaitable, Callable
import weakref


_flights: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


async def coalesce_session_probe(
    scope: tuple[int, str, int],
    cookie_string: str,
    user_agent: str,
    context: dict[str, Any],
    probe: Callable[..., Awaitable[Any]],
) -> Any:
    """Use the same task for matching owner/account/revision and network inputs.

    Cancelling one waiter does not cancel another waiter's probe.  Once the
    request finishes, its entry and credentials are released.  Distinct Cookie,
    device, proxy, User-Agent or revision values never share a result.
    """
    owner, account, revision = scope
    if isinstance(owner, bool) or int(owner) <= 0 or not account or int(revision) < 0:
        raise ValueError("invalid_probe_scope")
    fingerprint = hashlib.sha256(json.dumps(
        [cookie_string, user_agent, context], sort_keys=True, separators=(",", ":"),
    ).encode()).digest()
    key = (int(owner), str(account), int(revision), fingerprint)
    loop = asyncio.get_running_loop()
    pending = _flights.setdefault(loop, {})
    task = pending.get(key)
    if task is None or task.done():
        task = loop.create_task(probe(cookie_string, user_agent, **context))
        pending[key] = task

        def finished(done: asyncio.Task) -> None:
            if pending.get(key) is done:
                pending.pop(key, None)
            if not done.cancelled():
                done.exception()  # A sole waiter may have gone away.

        task.add_done_callback(finished)
    return await asyncio.shield(task)
