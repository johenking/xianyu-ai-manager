"""Small, fail-closed scheduler for buyer-visible chat sends.

The module is intentionally self-contained.  It owns no database lifecycle and
does not send control frames; callers opt an account in through
``chat_stability_policy`` and pass the actual business-message send callable to
``ChatSendScheduler.run``.

Design constraints:

* rollout is an explicit ``(user_id, account_id)`` allow-list;
* one scheduler instance is reused per asyncio event loop;
* accounts are isolated from one another;
* a single account sends serially, preserving FIFO inside each chat while
  rotating fairly across chats;
* queue capacity and queue wait are bounded;
* a validation callback is awaited immediately before the irreversible send;
* cancellation before the send starts guarantees the send callable is not run;
* once the send callable starts, its result is unknown on caller cancellation
  and is never retried here.

The default rate is an engineering starting point, not a platform-safety
guarantee.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import inspect
import json
import math
from typing import Any, Callable, Deque, Dict, Mapping, TypeVar
import weakref


ROLLOUT_SETTING_KEY = "chat_stability_rollout"

DEFAULT_RATE_PER_SECOND = 1.0
DEFAULT_BURST = 1
DEFAULT_MAX_PENDING = 64
DEFAULT_MAX_WAIT_SECONDS = 30.0

# Configuration is deliberately bounded.  Values outside these ranges disable
# the policy instead of being silently clamped into a surprising rollout.
MIN_RATE_PER_SECOND = 0.1
MAX_RATE_PER_SECOND = 5.0
MIN_BURST = 1
MAX_BURST = 8
MIN_MAX_PENDING = 1
MAX_MAX_PENDING = 256
MIN_MAX_WAIT_SECONDS = 1.0
MAX_MAX_WAIT_SECONDS = 120.0

_WILDCARD_CHARS = frozenset("*?[]")

AccountKey = tuple[str, str]
T = TypeVar("T")


class NotSent(RuntimeError):
    """The scheduler proved that the send callable was never started."""

    def __init__(self, reason: str):
        self.reason = str(reason or "not_sent")
        super().__init__(self.reason)


@dataclass(frozen=True, slots=True)
class SendPolicy:
    """Bounded scheduling parameters for one explicitly enabled account."""

    rate_per_second: float = DEFAULT_RATE_PER_SECOND
    burst: int = DEFAULT_BURST
    max_pending: int = DEFAULT_MAX_PENDING
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS


def _explicit_identity(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    if not text or any(char in text for char in _WILDCARD_CHARS):
        return None
    return text


def _bounded_float(
    payload: Mapping[str, Any],
    key: str,
    default: float,
    minimum: float,
    maximum: float,
) -> float | None:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < minimum or number > maximum:
        return None
    return number


def _bounded_int(
    payload: Mapping[str, Any],
    key: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int | None:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or not number.is_integer():
        return None
    integer = int(number)
    if integer < minimum or integer > maximum:
        return None
    return integer


def chat_stability_policy(
    cookie_id: Any,
    user_id: Any,
    database: Any,
) -> SendPolicy | None:
    """Return a policy only for an explicit, exact rollout-list match.

    The setting must be JSON shaped like::

        {
          "mode": "on",
          "accounts": [{"user_id": 7, "account_id": "account-1"}],
          "rate_per_second": 1,
          "burst": 1,
          "max_pending": 64,
          "max_wait_seconds": 30
        }

    Missing, malformed, empty or wildcard account configuration fails closed.
    ``database`` only needs to provide ``get_system_setting(key)``.
    """

    target_user = _explicit_identity(user_id)
    target_account = _explicit_identity(cookie_id)
    if target_user is None or target_account is None:
        return None

    getter = getattr(database, "get_system_setting", None)
    if not callable(getter):
        return None
    try:
        raw = getter(ROLLOUT_SETTING_KEY)
    except Exception:
        return None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, Mapping) or payload.get("mode") != "on":
        return None

    accounts = payload.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        return None

    enabled = False
    for entry in accounts:
        if not isinstance(entry, Mapping):
            return None
        configured_user = _explicit_identity(entry.get("user_id"))
        configured_account = _explicit_identity(entry.get("account_id"))
        if configured_user is None or configured_account is None:
            return None
        if (configured_user, configured_account) == (target_user, target_account):
            enabled = True
    if not enabled:
        return None

    rate = _bounded_float(
        payload,
        "rate_per_second",
        DEFAULT_RATE_PER_SECOND,
        MIN_RATE_PER_SECOND,
        MAX_RATE_PER_SECOND,
    )
    burst = _bounded_int(
        payload,
        "burst",
        DEFAULT_BURST,
        MIN_BURST,
        MAX_BURST,
    )
    max_pending = _bounded_int(
        payload,
        "max_pending",
        DEFAULT_MAX_PENDING,
        MIN_MAX_PENDING,
        MAX_MAX_PENDING,
    )
    max_wait = _bounded_float(
        payload,
        "max_wait_seconds",
        DEFAULT_MAX_WAIT_SECONDS,
        MIN_MAX_WAIT_SECONDS,
        MAX_MAX_WAIT_SECONDS,
    )
    if None in {rate, burst, max_pending, max_wait}:
        return None
    return SendPolicy(
        rate_per_second=rate,
        burst=burst,
        max_pending=max_pending,
        max_wait_seconds=max_wait,
    )


@dataclass(slots=True)
class _Stats:
    queued: int = 0
    started: int = 0
    completed: int = 0
    send_errors: int = 0
    not_sent: int = 0
    cancelled_before_start: int = 0
    cancelled_after_start: int = 0
    queue_wait_seconds_total: float = 0.0
    queue_wait_seconds_max: float = 0.0
    queue_wait_seconds_last: float = 0.0
    queue_wait_observations: int = 0
    not_sent_reasons: Dict[str, int] = field(default_factory=dict)

    def record_wait(self, seconds: float) -> None:
        wait = max(0.0, float(seconds))
        self.queue_wait_seconds_last = wait
        self.queue_wait_seconds_total += wait
        self.queue_wait_seconds_max = max(self.queue_wait_seconds_max, wait)
        self.queue_wait_observations += 1

    def record_not_sent(self, reason: str) -> None:
        self.not_sent += 1
        self.not_sent_reasons[reason] = self.not_sent_reasons.get(reason, 0) + 1

    def as_dict(self, *, pending: int, worker_running: bool) -> dict[str, Any]:
        mean = (
            self.queue_wait_seconds_total / self.queue_wait_observations
            if self.queue_wait_observations
            else 0.0
        )
        return {
            "queued": self.queued,
            "started": self.started,
            "completed": self.completed,
            "send_errors": self.send_errors,
            "not_sent": self.not_sent,
            "cancelled_before_start": self.cancelled_before_start,
            "cancelled_after_start": self.cancelled_after_start,
            "pending": pending,
            "worker_running": bool(worker_running),
            "queue_wait_seconds_last": self.queue_wait_seconds_last,
            "queue_wait_seconds_max": self.queue_wait_seconds_max,
            "queue_wait_seconds_mean": mean,
            "queue_wait_observations": self.queue_wait_observations,
            "not_sent_reasons": dict(self.not_sent_reasons),
        }


@dataclass(slots=True)
class _QueuedSend:
    chat_id: str
    send_callable: Callable[[], Any]
    validate_callable: Callable[[], Any]
    policy: SendPolicy
    future: asyncio.Future[Any]
    started: asyncio.Event
    aborted: asyncio.Event
    enqueued_at: float
    prestart_reason: str | None = None
    wait_recorded: bool = False
    not_sent_recorded: bool = False


@dataclass(slots=True)
class _AccountState:
    chat_queues: Dict[str, Deque[_QueuedSend]] = field(default_factory=dict)
    active_chats: Deque[str] = field(default_factory=deque)
    pending_count: int = 0
    worker: asyncio.Task[None] | None = None
    tokens: float = 0.0
    token_updated_at: float | None = None
    stats: _Stats = field(default_factory=_Stats)


def _consume_future_exception(future: asyncio.Future[Any]) -> None:
    if future.cancelled():
        return
    try:
        future.exception()
    except asyncio.CancelledError:
        return


def _consume_task_exception(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except asyncio.CancelledError:
        return


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _call_and_maybe_await(callback: Callable[[], Any]) -> Any:
    return await _maybe_await(callback())


def _runtime_account_key(value: Any) -> AccountKey | None:
    if not isinstance(value, tuple) or len(value) != 2:
        return None
    user = _explicit_identity(value[0])
    account = _explicit_identity(value[1])
    if user is None or account is None:
        return None
    return user, account


def _valid_runtime_policy(policy: Any) -> bool:
    if not isinstance(policy, SendPolicy):
        return False
    return (
        math.isfinite(policy.rate_per_second)
        and math.isfinite(policy.max_wait_seconds)
        and policy.rate_per_second > 0
        and policy.burst >= 1
        and policy.max_pending >= 1
        and policy.max_wait_seconds > 0
    )


class ChatSendScheduler:
    """Per-loop, per-account bounded scheduler for business chat sends."""

    def __init__(self) -> None:
        self._accounts: Dict[AccountKey, _AccountState] = {}

    async def run(
        self,
        account_key: AccountKey,
        chat_id: Any,
        send_callable: Callable[[], T],
        validate_callable: Callable[[], Any],
        policy: SendPolicy,
    ) -> T:
        """Schedule one customer-visible send and return its callable result.

        ``NotSent`` means ``send_callable`` was never started.  Once
        ``send_callable`` begins, any exception it raises is propagated as-is.
        If the caller is cancelled after that point, the send is allowed to
        finish in the account worker and is never retried by this scheduler.
        """

        normalized_key = _runtime_account_key(account_key)
        if normalized_key is None:
            raise NotSent("invalid_account_key")
        normalized_chat = str(chat_id or "").strip()
        if not normalized_chat:
            raise NotSent("invalid_chat_id")
        if not callable(send_callable):
            raise NotSent("invalid_send_callable")
        if not callable(validate_callable):
            raise NotSent("invalid_validate_callable")
        if not _valid_runtime_policy(policy):
            raise NotSent("invalid_policy")

        loop = asyncio.get_running_loop()
        state = self._accounts.setdefault(normalized_key, _AccountState())
        self._prune_aborted(state)
        if state.pending_count >= policy.max_pending:
            state.stats.record_wait(0.0)
            state.stats.record_not_sent("queue_full")
            raise NotSent("queue_full")

        future = loop.create_future()
        future.add_done_callback(_consume_future_exception)
        item = _QueuedSend(
            chat_id=normalized_chat,
            send_callable=send_callable,
            validate_callable=validate_callable,
            policy=policy,
            future=future,
            started=asyncio.Event(),
            aborted=asyncio.Event(),
            enqueued_at=loop.time(),
        )
        self._enqueue(state, item)
        state.stats.queued += 1
        self._ensure_worker(normalized_key, state)
        return await self._wait_for_item(state, item)

    def snapshot(self, account_key: AccountKey | None = None) -> dict[str, Any]:
        """Return counters and queue-wait metrics without message contents."""

        if account_key is not None:
            normalized_key = _runtime_account_key(account_key)
            if normalized_key is None:
                return _Stats().as_dict(pending=0, worker_running=False)
            state = self._accounts.get(normalized_key)
            if state is None:
                return _Stats().as_dict(pending=0, worker_running=False)
            self._prune_aborted(state)
            worker_running = bool(state.worker and not state.worker.done())
            return state.stats.as_dict(
                pending=state.pending_count,
                worker_running=worker_running,
            )

        aggregate = _Stats()
        pending = 0
        workers_running = 0
        for state in self._accounts.values():
            self._prune_aborted(state)
            stats = state.stats
            aggregate.queued += stats.queued
            aggregate.started += stats.started
            aggregate.completed += stats.completed
            aggregate.send_errors += stats.send_errors
            aggregate.not_sent += stats.not_sent
            aggregate.cancelled_before_start += stats.cancelled_before_start
            aggregate.cancelled_after_start += stats.cancelled_after_start
            aggregate.queue_wait_seconds_total += stats.queue_wait_seconds_total
            aggregate.queue_wait_seconds_max = max(
                aggregate.queue_wait_seconds_max,
                stats.queue_wait_seconds_max,
            )
            if stats.queue_wait_observations:
                aggregate.queue_wait_seconds_last = stats.queue_wait_seconds_last
            aggregate.queue_wait_observations += stats.queue_wait_observations
            for reason, count in stats.not_sent_reasons.items():
                aggregate.not_sent_reasons[reason] = (
                    aggregate.not_sent_reasons.get(reason, 0) + count
                )
            pending += state.pending_count
            workers_running += int(bool(state.worker and not state.worker.done()))
        result = aggregate.as_dict(pending=pending, worker_running=bool(workers_running))
        result["workers_running"] = workers_running
        result["account_states"] = len(self._accounts)
        return result

    async def wait_idle(self, account_key: AccountKey | None = None) -> None:
        """Wait for current worker tasks without cancelling them if this waiter stops."""

        normalized_key = _runtime_account_key(account_key) if account_key is not None else None
        if account_key is not None and normalized_key is None:
            return
        while True:
            if normalized_key is None:
                tasks = [
                    state.worker
                    for state in self._accounts.values()
                    if state.worker is not None and not state.worker.done()
                ]
            else:
                state = self._accounts.get(normalized_key)
                tasks = (
                    [state.worker]
                    if state is not None
                    and state.worker is not None
                    and not state.worker.done()
                    else []
                )
            if not tasks:
                return
            await asyncio.gather(
                *(asyncio.shield(task) for task in tasks),
                return_exceptions=True,
            )

    def _enqueue(self, state: _AccountState, item: _QueuedSend) -> None:
        queue = state.chat_queues.get(item.chat_id)
        if queue is None:
            queue = deque()
            state.chat_queues[item.chat_id] = queue
            state.active_chats.append(item.chat_id)
        queue.append(item)
        state.pending_count += 1

    def _ensure_worker(self, account_key: AccountKey, state: _AccountState) -> None:
        if state.worker is not None and not state.worker.done():
            return
        state.worker = asyncio.create_task(self._account_worker(account_key, state))
        state.worker.add_done_callback(_consume_task_exception)

    def _prune_aborted(self, state: _AccountState) -> None:
        removed = 0
        for chat_id in list(state.chat_queues):
            queue = state.chat_queues[chat_id]
            kept = deque(
                item
                for item in queue
                if item.prestart_reason is None and not item.future.cancelled()
            )
            removed += len(queue) - len(kept)
            if kept:
                state.chat_queues[chat_id] = kept
            else:
                state.chat_queues.pop(chat_id, None)
        if removed:
            state.pending_count = max(0, state.pending_count - removed)

        if not state.chat_queues:
            state.active_chats.clear()
            return
        seen: set[str] = set()
        rebuilt: Deque[str] = deque()
        for chat_id in state.active_chats:
            if chat_id in state.chat_queues and chat_id not in seen:
                rebuilt.append(chat_id)
                seen.add(chat_id)
        for chat_id in state.chat_queues:
            if chat_id not in seen:
                rebuilt.append(chat_id)
        state.active_chats = rebuilt

    def _pop_next(self, state: _AccountState) -> _QueuedSend | None:
        self._prune_aborted(state)
        while state.active_chats:
            chat_id = state.active_chats.popleft()
            queue = state.chat_queues.get(chat_id)
            if not queue:
                state.chat_queues.pop(chat_id, None)
                continue
            item = queue.popleft()
            state.pending_count = max(0, state.pending_count - 1)
            if queue:
                state.active_chats.append(chat_id)
            else:
                state.chat_queues.pop(chat_id, None)
            return item
        return None

    async def _account_worker(
        self,
        account_key: AccountKey,
        state: _AccountState,
    ) -> None:
        del account_key  # identity scopes state only; never log it here.
        current = asyncio.current_task()
        try:
            while True:
                item = self._pop_next(state)
                if item is None:
                    return
                await self._process_item(state, item)
        finally:
            if state.worker is current:
                state.worker = None

    async def _process_item(self, state: _AccountState, item: _QueuedSend) -> None:
        if item.prestart_reason is not None or item.future.cancelled():
            return

        deadline = item.enqueued_at + item.policy.max_wait_seconds
        if not await self._acquire_rate_slot(state, item, deadline):
            return
        if item.prestart_reason is not None or item.future.cancelled():
            return

        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            self._mark_not_sent(state, item, "queue_timeout")
            return

        validation_task = asyncio.create_task(
            _call_and_maybe_await(item.validate_callable)
        )
        abort_waiter = asyncio.create_task(item.aborted.wait())
        try:
            done, _ = await asyncio.wait(
                {validation_task, abort_waiter},
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if item.aborted.is_set():
                return
            if validation_task not in done:
                self._mark_not_sent(state, item, "queue_timeout")
                return
            validation = await validation_task
        except NotSent as exc:
            self._mark_not_sent(state, item, exc.reason)
            return
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            self._mark_not_sent(state, item, "validation_error")
            return
        except Exception:
            self._mark_not_sent(state, item, "validation_error")
            return
        finally:
            for task in (validation_task, abort_waiter):
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                validation_task,
                abort_waiter,
                return_exceptions=True,
            )

        if validation is False:
            self._mark_not_sent(state, item, "validation_failed")
            return
        if item.prestart_reason is not None or item.future.cancelled():
            return
        if asyncio.get_running_loop().time() >= deadline:
            self._mark_not_sent(state, item, "queue_timeout")
            return

        self._record_wait(state, item)
        state.stats.started += 1
        item.started.set()

        try:
            result = await _maybe_await(item.send_callable())
        except asyncio.CancelledError as exc:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            state.stats.send_errors += 1
            if not item.future.done():
                item.future.set_exception(exc)
            return
        except Exception as exc:
            state.stats.send_errors += 1
            if not item.future.done():
                item.future.set_exception(exc)
            return

        state.stats.completed += 1
        if not item.future.done():
            item.future.set_result(result)

    async def _acquire_rate_slot(
        self,
        state: _AccountState,
        item: _QueuedSend,
        deadline: float,
    ) -> bool:
        loop = asyncio.get_running_loop()
        rate = float(item.policy.rate_per_second)
        burst = float(item.policy.burst)

        while True:
            if item.prestart_reason is not None or item.future.cancelled():
                return False
            now = loop.time()
            if now >= deadline:
                self._mark_not_sent(state, item, "queue_timeout")
                return False

            if state.token_updated_at is None:
                state.tokens = burst
                state.token_updated_at = now
            else:
                elapsed = max(0.0, now - state.token_updated_at)
                state.tokens = min(burst, state.tokens + elapsed * rate)
                state.token_updated_at = now

            if state.tokens >= 1.0:
                state.tokens -= 1.0
                return True

            delay = (1.0 - state.tokens) / rate
            remaining = deadline - now
            try:
                await asyncio.wait_for(
                    item.aborted.wait(),
                    timeout=min(delay, remaining),
                )
                return False
            except asyncio.TimeoutError:
                continue

    async def _wait_for_item(self, state: _AccountState, item: _QueuedSend) -> Any:
        loop = asyncio.get_running_loop()
        timeout = max(0.0, item.enqueued_at + item.policy.max_wait_seconds - loop.time())
        started_waiter = asyncio.create_task(item.started.wait())
        try:
            done, _ = await asyncio.wait(
                {item.future, started_waiter},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if item.future in done or item.future.done():
                return await item.future
            if started_waiter in done or item.started.is_set():
                return await asyncio.shield(item.future)

            # Timeout races with the account worker.  If the irreversible send
            # already started, preserve the started-send semantics instead of
            # claiming NotSent.
            if item.started.is_set():
                return await asyncio.shield(item.future)
            self._abort_before_start(state, item, "queue_timeout")
            raise NotSent("queue_timeout")
        except asyncio.CancelledError:
            if item.started.is_set():
                state.stats.cancelled_after_start += 1
            else:
                state.stats.cancelled_before_start += 1
                self._abort_before_start(state, item, "caller_cancelled")
            raise
        finally:
            if not started_waiter.done():
                started_waiter.cancel()
            try:
                await started_waiter
            except asyncio.CancelledError:
                pass

    def _record_wait(self, state: _AccountState, item: _QueuedSend) -> None:
        if item.wait_recorded:
            return
        item.wait_recorded = True
        state.stats.record_wait(asyncio.get_running_loop().time() - item.enqueued_at)

    def _mark_not_sent(
        self,
        state: _AccountState,
        item: _QueuedSend,
        reason: str,
    ) -> None:
        if item.started.is_set():
            return
        if item.prestart_reason is None:
            item.prestart_reason = reason
        reason = item.prestart_reason
        item.aborted.set()
        self._record_wait(state, item)
        if not item.not_sent_recorded:
            item.not_sent_recorded = True
            state.stats.record_not_sent(reason)
        if not item.future.done():
            item.future.set_exception(NotSent(reason))

    def _abort_before_start(
        self,
        state: _AccountState,
        item: _QueuedSend,
        reason: str,
    ) -> None:
        if item.started.is_set():
            return
        if item.prestart_reason is None:
            item.prestart_reason = reason
        item.aborted.set()
        self._record_wait(state, item)
        if not item.not_sent_recorded:
            item.not_sent_recorded = True
            state.stats.record_not_sent(item.prestart_reason)
        if not item.future.done():
            item.future.cancel()


_LOOP_SCHEDULERS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, ChatSendScheduler]" = (
    weakref.WeakKeyDictionary()
)


def get_chat_send_scheduler() -> ChatSendScheduler:
    """Return the unique scheduler associated with the current event loop."""

    loop = asyncio.get_running_loop()
    scheduler = _LOOP_SCHEDULERS.get(loop)
    if scheduler is None:
        scheduler = ChatSendScheduler()
        _LOOP_SCHEDULERS[loop] = scheduler
    return scheduler


__all__ = [
    "AccountKey",
    "ChatSendScheduler",
    "NotSent",
    "SendPolicy",
    "chat_stability_policy",
    "get_chat_send_scheduler",
]
