"""Bounded recovery of one reply segment that was provably never submitted.

This does not retry a whole conversation, generate another answer, or own an
outbox. The existing send scheduler must revalidate the account, websocket,
pause and generation before each attempt. Unknown outcomes are never retried.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, TypeVar

from services.chat_send_scheduler import NotSent


T = TypeVar("T")
# A new login/owner/generation is not a transient queue failure. In particular,
# do not spin while an account requires human action or reuse an old socket.
RETRYABLE_NOT_SENT = frozenset({"queue_full", "queue_timeout"})
SEND_RECOVERY_BUDGET_SECONDS = 35.0
SEND_RECOVERY_DELAYS = (0.5, 1.0)


async def send_reply_segment(
    send: Callable[..., Awaitable[T]],
    *args: Any,
    **kwargs: Any,
) -> T:
    """Retry at most twice, within one elapsed-time budget, before any write.

Each invocation represents exactly one text or image segment, never the
combined image+text workflow. A cancelled or timed-out in-flight send remains
unknown: only an explicit NotSent(queue_*) permits the next attempt.
"""
    deadline = time.monotonic() + SEND_RECOVERY_BUDGET_SECONDS
    for attempt in range(len(SEND_RECOVERY_DELAYS) + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # This branch is reached only between attempts, after NotSent.
            raise NotSent("reply_send_retry_budget_exhausted")
        try:
            return await asyncio.wait_for(send(*args, **kwargs), timeout=remaining)
        except NotSent as exc:
            if exc.reason not in RETRYABLE_NOT_SENT or attempt >= len(SEND_RECOVERY_DELAYS):
                raise
            delay = SEND_RECOVERY_DELAYS[attempt]
            if time.monotonic() + delay >= deadline:
                raise NotSent("reply_send_retry_budget_exhausted") from exc
            await asyncio.sleep(delay)
    raise AssertionError("unreachable reply retry state")
