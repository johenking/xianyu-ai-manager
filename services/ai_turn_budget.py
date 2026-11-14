"""Bounded execution budget for asynchronous AI reply turns.

The reply engine is mostly synchronous and runs inside ``asyncio.to_thread``.
An outer ``wait_for`` alone is not sufficient: cancelling the await does not stop
the worker thread.  This module therefore provides a cooperative deadline that is
visible inside the worker, plus process-local active/pending admission limits.

No business policy lives here.  It does not select accounts, models, prompts or
reply eligibility; it only bounds transport/resource use.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Iterator, Optional


class AITurnAbort(BaseException):
    """Internal cooperative-stop signal for a timed-out/revoked AI turn.

    This intentionally derives from ``BaseException`` rather than ``Exception``.
    The legacy reply engine has broad ``except Exception`` fallbacks that should
    not convert a deadline into another model attempt or a later state write.
    ``generate_reply_async`` catches this signal at the worker boundary.
    """


class AITurnUnavailable(RuntimeError):
    """Public signal that generation could not run within its resource budget."""

    def __init__(self, reason: str):
        self.reason = str(reason or 'cooperative_abort').strip() or 'cooperative_abort'
        super().__init__(self.reason)


class AITurnCapacityExceeded(AITurnUnavailable):
    """Raised when the bounded pending queue cannot accept another AI turn."""

    def __init__(self):
        super().__init__('queue_full')


def _env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = str(os.getenv(name, '') or '').strip()
    try:
        value = float(raw) if raw else float(default)
    except (TypeError, ValueError):
        value = float(default)
    return min(maximum, max(minimum, value))


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = str(os.getenv(name, '') or '').strip()
    try:
        value = int(raw) if raw else int(default)
    except (TypeError, ValueError):
        value = int(default)
    return min(maximum, max(minimum, value))


@dataclass
class AITurnLease:
    """One admitted-or-pending AI turn with a monotonic absolute deadline."""

    generation: int
    deadline: float
    created_at: float
    _revoked: threading.Event = field(default_factory=threading.Event, repr=False)
    _reason_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _reason: str = field(default='', repr=False)

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    @property
    def revoked(self) -> bool:
        return self._revoked.is_set()

    @property
    def reason(self) -> str:
        with self._reason_lock:
            return self._reason

    def revoke(self, reason: str) -> None:
        with self._reason_lock:
            if not self._reason:
                self._reason = str(reason or 'revoked')
        self._revoked.set()

    def checkpoint(self, stage: str = '') -> None:
        if self.revoked:
            raise AITurnAbort(self.reason or stage or 'revoked')
        if self.remaining() <= 0:
            self.revoke(f'deadline:{stage}' if stage else 'deadline')
            raise AITurnAbort(self.reason)

    def timeout_seconds(self, cap: float) -> float:
        self.checkpoint('provider_request')
        remaining = self.remaining()
        if remaining <= 0:
            self.revoke('deadline:provider_request')
            raise AITurnAbort(self.reason)
        return max(0.001, min(float(cap), remaining))

    def cooperative_sleep(self, seconds: float, stage: str = 'sleep') -> None:
        target = max(0.0, float(seconds))
        if target <= 0:
            self.checkpoint(stage)
            return
        self.checkpoint(stage)
        wait_for = min(target, self.remaining())
        self._revoked.wait(wait_for)
        if self.revoked or wait_for + 1e-6 < target:
            self.checkpoint(stage)
        self.checkpoint(stage)


_CURRENT_AI_TURN: ContextVar[Optional[AITurnLease]] = ContextVar(
    'current_ai_turn_budget', default=None
)


@contextmanager
def bind_ai_turn(lease: AITurnLease) -> Iterator[AITurnLease]:
    token = _CURRENT_AI_TURN.set(lease)
    try:
        yield lease
    finally:
        _CURRENT_AI_TURN.reset(token)


def current_ai_turn() -> Optional[AITurnLease]:
    return _CURRENT_AI_TURN.get()


def checkpoint_ai_turn(stage: str = '') -> None:
    lease = current_ai_turn()
    if lease is not None:
        lease.checkpoint(stage)


def ai_turn_timeout_seconds(cap: float) -> float:
    lease = current_ai_turn()
    return lease.timeout_seconds(cap) if lease is not None else float(cap)


def cooperative_ai_turn_sleep(seconds: float, stage: str = 'sleep') -> None:
    lease = current_ai_turn()
    if lease is None:
        time.sleep(max(0.0, float(seconds)))
        return
    lease.cooperative_sleep(seconds, stage)


@contextmanager
def budgeted_thread_lock(lock: Optional[threading.Lock], stage: str = 'chat_lock') -> Iterator[None]:
    """Acquire a blocking lock without waiting past the current AI turn deadline."""

    if lock is None:
        yield
        return

    lease = current_ai_turn()
    if lease is None:
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
        return

    acquired = False
    try:
        while not acquired:
            lease.checkpoint(stage)
            remaining = lease.remaining()
            acquired = lock.acquire(timeout=max(0.001, min(0.05, remaining)))
        lease.checkpoint(stage)
        yield
    finally:
        if acquired:
            lock.release()


class AITurnBudgetController:
    """Process-local bounded admission controller for AI reply workers.

    ``active`` is released by the worker's ``finally`` block, not by the outer
    coroutine timing out.  Therefore an uncooperative old thread still consumes a
    slot and cannot trigger unbounded thread growth.
    """

    def __init__(
        self,
        *,
        total_seconds: Optional[float] = None,
        queue_wait_seconds: Optional[float] = None,
        max_active: Optional[int] = None,
        max_pending: Optional[int] = None,
        cancel_grace_seconds: Optional[float] = None,
    ) -> None:
        self.total_seconds = (
            float(total_seconds) if total_seconds is not None
            else _env_float('AI_REPLY_TURN_TIMEOUT_SECONDS', 45.0, 5.0, 120.0)
        )
        self.queue_wait_seconds = (
            float(queue_wait_seconds) if queue_wait_seconds is not None
            else _env_float('AI_REPLY_TURN_QUEUE_WAIT_SECONDS', 5.0, 0.05, 30.0)
        )
        self.max_active = (
            int(max_active) if max_active is not None
            else _env_int('AI_REPLY_TURN_MAX_ACTIVE', 8, 1, 32)
        )
        self.max_pending = (
            int(max_pending) if max_pending is not None
            else _env_int('AI_REPLY_TURN_MAX_PENDING', 64, 1, 256)
        )
        self.cancel_grace_seconds = (
            float(cancel_grace_seconds) if cancel_grace_seconds is not None
            else _env_float('AI_REPLY_TURN_CANCEL_GRACE_SECONDS', 0.25, 0.0, 2.0)
        )
        self._lock = threading.Lock()
        self._active = 0
        self._pending = 0
        self._generation = 0
        self._completed = 0
        self._timed_out = 0
        self._rejected = 0

    def new_lease(self) -> AITurnLease:
        now = time.monotonic()
        with self._lock:
            self._generation += 1
            generation = self._generation
        return AITurnLease(
            generation=generation,
            created_at=now,
            deadline=now + max(0.001, self.total_seconds),
        )

    async def acquire(self, lease: AITurnLease) -> bool:
        """Reserve bounded pending capacity, then wait briefly for an active slot."""

        with self._lock:
            if self._pending >= self.max_pending:
                self._rejected += 1
                raise AITurnCapacityExceeded()
            self._pending += 1

        acquired = False
        queue_deadline = min(lease.deadline, time.monotonic() + max(0.001, self.queue_wait_seconds))
        try:
            while True:
                lease.checkpoint('capacity_queue')
                with self._lock:
                    if self._active < self.max_active:
                        self._active += 1
                        self._pending -= 1
                        acquired = True
                        return True
                remaining = min(lease.remaining(), queue_deadline - time.monotonic())
                if remaining <= 0:
                    lease.revoke('capacity_queue_timeout')
                    raise AITurnUnavailable('queue_timeout')
                await asyncio.sleep(min(0.01, remaining))
        finally:
            if not acquired:
                with self._lock:
                    self._pending = max(0, self._pending - 1)

    def worker_finished(self, lease: AITurnLease) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)
            self._completed += 1

    def note_timeout(self) -> None:
        with self._lock:
            self._timed_out += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                'active': self._active,
                'pending': self._pending,
                'completed': self._completed,
                'timed_out': self._timed_out,
                'rejected': self._rejected,
                'max_active': self.max_active,
                'max_pending': self.max_pending,
                'total_seconds': self.total_seconds,
                'queue_wait_seconds': self.queue_wait_seconds,
            }


class AITurnWorkerSlot:
    """Release one admitted active slot exactly once across task/thread races.

    ``asyncio.to_thread`` first queues work in the executor.  The asyncio Task can
    be cancelled before the callable starts, in which case the worker's ``finally``
    never runs.  Conversely, once the callable has started, cancelling the asyncio
    Task does not stop the thread and must not release capacity early.
    """

    def __init__(self, controller: AITurnBudgetController, lease: AITurnLease) -> None:
        self._controller = controller
        self._lease = lease
        self._lock = threading.Lock()
        self._state = 'queued'

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def mark_started(self) -> bool:
        """Claim the slot for the real worker; False means it was released queued."""
        with self._lock:
            if self._state == 'queued':
                self._state = 'started'
                return True
            if self._state == 'started':
                return True
            return False

    def finish_started(self) -> bool:
        """Release an actually-started worker exactly once."""
        should_release = False
        with self._lock:
            if self._state == 'started':
                self._state = 'finished'
                should_release = True
        if should_release:
            self._controller.worker_finished(self._lease)
        return should_release

    def release_if_not_started(self) -> bool:
        """Release capacity only if executor work never entered the callable."""
        should_release = False
        with self._lock:
            if self._state == 'queued':
                self._state = 'released_before_start'
                should_release = True
        if should_release:
            self._controller.worker_finished(self._lease)
        return should_release
