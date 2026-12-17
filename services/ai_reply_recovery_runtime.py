"""普通买家聊天的持久恢复接线；不改变模型、提示词和现有账号开关。

只有新入站事务创建的任务会进入此流程。实际发送闭包显式捕获所属任务，
不能依赖共享发送调度器工作任务创建时继承的 ContextVar。
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
import json
import time
from types import SimpleNamespace
from typing import Any
import uuid

from loguru import logger

from services.ai_reply_recovery import AIReplyRecoveryStore, JOB_TERMINAL_STATES, RecoveryConflict
from services.chat_send_scheduler import NotSent


RECOVERY_POLL_SECONDS = 2.0
RECOVERY_WORKERS = 3
RECOVERY_TURN_SECONDS = 150.0
RECOVERY_LEASE_SECONDS = 180.0
MAX_SEGMENTS = 8
_CURRENT: ContextVar[Any] = ContextVar('durable_ai_reply_turn', default=None)


@dataclass
class ReplyTurn:
    runtime: Any
    live: Any
    job: dict[str, Any]
    segment_index: int = 0


def active_reply_context(live: Any, chat_id: str, buyer_id: str, item_id: str, event_id: str = '') -> ReplyTurn | None:
    turn = _CURRENT.get()
    if not isinstance(turn, ReplyTurn) or turn.live is not live:
        return None
    job = turn.job
    if (str(job['cookie_id']), str(job['chat_id']), str(job['buyer_id']), str(job['item_id'])) != (
        str(live.cookie_id), str(chat_id), str(buyer_id), str(item_id),
    ):
        raise NotSent('recovery_send_scope_mismatch')
    if event_id and str(event_id) not in {
        str(job['event_id']), str(job.get('quality_event_id') or job['event_id']),
    }:
        raise NotSent('recovery_send_event_mismatch')
    return turn


def runtime_for(database: Any) -> 'ReplyRecoveryRuntime':
    current = getattr(database, '_reply_recovery_runtime', None)
    if isinstance(current, ReplyRecoveryRuntime):
        return current
    current = ReplyRecoveryRuntime(database)
    database._reply_recovery_runtime = current
    return current


def _database() -> Any:
    from db_manager import db_manager
    return db_manager


async def durable_reply_entry(live: Any, *, message_data: dict, websocket: Any,
                              send_user_name: str, send_user_id: str, send_message: str,
                              item_id: str, chat_id: str, msg_time: str, image_refs: Any = None,
                              order_id: str | None = None, quality_event: Any = None) -> bool:
    """持久任务接管正常入口；任务内部重入原处理函数时返回 False。"""
    quality_event_id = str(getattr(quality_event, 'event_id', '') or '')
    if not quality_event_id or str(getattr(quality_event, 'mode', '') or '') != 'on':
        return False
    event_id = ''
    extractor = getattr(live, '_extract_message_id', None)
    if callable(extractor):
        try:
            event_id = str(extractor(message_data) or '')
        except Exception:
            event_id = ''
    event_id = event_id or quality_event_id
    turn = _CURRENT.get()
    if isinstance(turn, ReplyTurn):
        if (
            turn.live is live
            and str(turn.job['event_id']) == event_id
            and str(turn.job.get('quality_event_id') or turn.job['event_id']) == quality_event_id
        ):
            return False
        raise NotSent('recovery_nested_scope_mismatch')
    runtime = runtime_for(_database())
    job = await asyncio.to_thread(runtime.store.get_event, str(live.cookie_id), event_id)
    if job is None:
        # 不回填发布前的旧聊天，也不改变训练或其他调用者的原行为。
        return False
    await runtime.execute(
        live,
        job,
        entry_context={"send_user_name": str(send_user_name or "")},
    )
    return True


class ReplyRecoveryRuntime:
    def __init__(self, database: Any):
        self.db = database
        self.store = AIReplyRecoveryStore(database)
        self.worker_id = 'reply-recovery-' + uuid.uuid4().hex
        self._loop_task: asyncio.Task | None = None
        self._tasks: dict[int, asyncio.Task] = {}
        self._dispatch_tasks: dict[int, asyncio.Task] = {}
        self._stopping = False

    def _policy(self, job: dict, live: Any | None) -> dict:
        """只读取当前归属和开关；不能使用入队时的登录状态或旧连接。"""
        from ai_reply_engine import ai_reply_engine
        from config import AUTO_REPLY
        from services.ai_conversation_state import AIConversationStateService, quality_mode

        cookie_id = str(job['cookie_id'])
        owner_id = int(self.db.get_cookie_user_id(cookie_id) or 0)
        with self.db.lock:
            user = self.db.conn.execute('SELECT is_active FROM users WHERE id=?', (owner_id,)).fetchone()
        enabled = bool(
            owner_id > 0 and user and user[0]
            and self.db.get_cookie_status(cookie_id)
            and ai_reply_engine.is_ai_enabled(cookie_id)
            and AUTO_REPLY.get('enabled', True)
            and quality_mode(cookie_id) == 'on'
        )
        session = AIConversationStateService(self.db).get_session(
            cookie_id, str(job['chat_id']), str(job['buyer_id']), str(job['item_id']),
        )
        event_id = str(session.get('latest_event_id') or '')
        generation = int(session.get('generation') or 0)
        permanent = ''
        if owner_id != int(job['owner_user_id']):
            permanent = 'owner_changed'
        elif not enabled:
            permanent = 'account_or_ai_disabled'
        elif event_id != str(job.get('quality_event_id') or job['event_id']) or generation != int(job['generation']):
            permanent = 'newer_generation'

        temporary = ''
        if not permanent:
            if live is None or int(getattr(live, 'user_id', 0) or 0) != owner_id:
                temporary = 'listener_unavailable'
            elif (getattr(live, 'ws', None) is None or getattr(live.ws, 'closed', False)
                  or getattr(live, '_websocket_bootstrap_active', False)):
                temporary = 'connection_unavailable'
            elif live._session_refresh_blocks_listener(self.db.get_account_session_refresh(cookie_id) or {}):
                temporary = 'session_requires_human_action'
        return {'owner_id': owner_id, 'enabled': enabled, 'event_id': event_id,
                'generation': generation, 'permanent': permanent, 'temporary': temporary}

    async def _checked_claim(self, live: Any | None, job: dict) -> dict | None:
        policy = await asyncio.to_thread(self._policy, job, live)
        claim_task = asyncio.create_task(
            asyncio.to_thread(
                self.store.claim_event,
                owner_id=policy['owner_id'], cookie_id=str(job['cookie_id']), event_id=str(job['event_id']),
                current_event_id=policy['event_id'], current_generation=policy['generation'],
                worker_id=self.worker_id, ai_enabled=policy['enabled'], lease_seconds=RECOVERY_LEASE_SECONDS,
            ),
            name='durable-reply-claim',
        )
        try:
            claimed = await asyncio.shield(claim_task)
        except asyncio.CancelledError:
            # asyncio.to_thread cannot be force-cancelled once running.  Collect
            # the real claim result before leaving so stop/caller cancellation
            # cannot strand a freshly committed lease until expiry.
            claimed = await asyncio.shield(claim_task)
            if claimed is not None:
                await asyncio.to_thread(
                    self.store.defer, claimed['id'], claimed['lease_token'],
                    reason='runtime_stopping' if self._stopping else 'claim_cancelled', delay_seconds=1,
                )
            raise
        if claimed is None:
            return None
        if policy['temporary']:
            await asyncio.to_thread(self.store.defer, claimed['id'], claimed['lease_token'],
                                    reason=policy['temporary'], delay_seconds=10)
            return None
        from XianyuAutoAsync import pause_manager
        if pause_manager.is_chat_paused(str(job['chat_id']), str(job['cookie_id'])):
            delay = max(1, min(60, pause_manager.get_remaining_pause_time(str(job['chat_id']), str(job['cookie_id']))))
            await asyncio.to_thread(self.store.defer, claimed['id'], claimed['lease_token'],
                                    reason='chat_paused', delay_seconds=delay)
            return None
        return claimed

    async def execute(self, live: Any | None, job: dict, *, entry_context: dict[str, Any] | None = None) -> None:
        if self._stopping or int(job['id']) in self._tasks:
            return
        claimed = None
        task = None
        try:
            claimed = await self._checked_claim(live, job)
            if claimed is None:
                return
            if self._stopping:
                await asyncio.to_thread(
                    self.store.defer, claimed['id'], claimed['lease_token'],
                    reason='runtime_stopping', delay_seconds=1,
                )
                return
            task = asyncio.create_task(
                self._run_claimed(live, claimed, entry_context=entry_context),
                name='durable-reply-turn',
            )
            self._tasks[int(claimed['id'])] = task
            await task
        except asyncio.CancelledError:
            if claimed is not None and task is None:
                await asyncio.to_thread(
                    self.store.defer, claimed['id'], claimed['lease_token'],
                    reason='runtime_stopping' if self._stopping else 'execute_cancelled', delay_seconds=1,
                )
            raise
        finally:
            if claimed is not None and task is not None and self._tasks.get(int(claimed['id'])) is task:
                self._tasks.pop(int(claimed['id']), None)

    async def _run_claimed(self, live: Any, job: dict, *, entry_context: dict[str, Any] | None = None) -> None:
        turn = ReplyTurn(self, live, job)
        token = _CURRENT.set(turn)
        try:
            reset = await asyncio.to_thread(
                self.store.reset_pending_dynamic_plan,
                job['id'], job['lease_token'],
            )
            if not reset:
                raise RecoveryConflict('dynamic_pending_plan_not_resettable')
            refs = tuple(SimpleNamespace(url=r['url']) for r in job.get('image_refs', ()))
            quality_event = SimpleNamespace(
                event_id=job.get('quality_event_id') or job['event_id'],
                generation=job['generation'], mode='on',
            )
            send_user_name = str((entry_context or {}).get('send_user_name') or '').strip() or '买家'
            # 生成段和每个发送分段仍保留自身预算；此处只是回收卡住的恢复任务。
            await asyncio.wait_for(live._process_chat_message_reply(
                {}, live.ws, send_user_name, str(job['buyer_id']), str(job['message']), str(job['item_id']),
                str(job['chat_id']), str(job.get('msg_time') or ''), refs,
                str(job.get('order_id') or '') or None, quality_event,
            ), timeout=RECOVERY_TURN_SECONDS)
            current = await asyncio.to_thread(self.store.get_job, job['id'])
            if not current or current['state'] in JOB_TERMINAL_STATES:
                return
            segments = await asyncio.to_thread(self.store.get_segments, job['id'])
            if segments and all(s['state'] == 'succeeded' for s in segments):
                finished = await asyncio.to_thread(self.store.finish_job, job['id'], job['lease_token'],
                                                  outcome='succeeded', reason='all_observed_segments_acknowledged')
                if not finished:
                    raise RecoveryConflict('dynamic_success_not_sealed')
            elif any(s['state'] != 'pending' for s in segments):
                await asyncio.to_thread(self.store.finish_job, job['id'], job['lease_token'],
                                        outcome='unknown', reason='partial_reply_requires_review')
            else:
                # 原业务选择不回复（空关键词/默认为空等）不是资源失败，不擅自循环。
                await asyncio.to_thread(self.store.finish_job, job['id'], job['lease_token'],
                                        outcome='failed', reason='business_no_reply')
        except asyncio.CancelledError:
            await self._settle_interruption(job, 'cancelled_before_completion', defer=True)
            raise
        except NotSent as exc:
            temporary = exc.reason in {'connection_changed', 'connection_unavailable', 'session_requires_human_action',
                                       'chat_paused', 'listener_unavailable', 'runtime_stopping'}
            await self._settle_interruption(job, exc.reason, defer=temporary)
            raise
        except Exception as exc:
            await self._settle_interruption(job, type(exc).__name__)
            logger.warning('AI_REPLY_RECOVERY turn_interrupted error_type={}', type(exc).__name__)
        finally:
            _CURRENT.reset(token)

    async def _settle_interruption(self, job: dict, reason: str, *, defer: bool = False) -> None:
        segments = await asyncio.to_thread(self.store.get_segments, job['id'])
        if any(s['state'] != 'pending' for s in segments):
            await asyncio.to_thread(self.store.finish_job, job['id'], job['lease_token'],
                                    outcome='unknown', reason='partial_or_submitted_reply')
            return
        method = self.store.defer if defer else self.store.retry_unsubmitted
        await asyncio.to_thread(method, job['id'], job['lease_token'], reason=str(reason)[:96], delay_seconds=5)

    async def validate_send(self, turn: ReplyTurn, websocket: Any) -> None:
        from XianyuAutoAsync import pause_manager
        policy = await asyncio.to_thread(self._policy, turn.job, turn.live)
        reason = policy['permanent'] or policy['temporary']
        if reason:
            raise NotSent(reason)
        if websocket is not getattr(turn.live, 'ws', None) or getattr(websocket, 'closed', False):
            raise NotSent('connection_changed')
        if pause_manager.is_chat_paused(str(turn.job['chat_id']), str(turn.job['cookie_id'])):
            raise NotSent('chat_paused')

    async def start(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._stopping = False
        self._loop_task = asyncio.create_task(self._poll(), name='ai-reply-durable-recovery')

    async def stop(self) -> None:
        self._stopping = True
        tasks = []
        if self._loop_task is not None:
            tasks.append(self._loop_task)
        dispatch_ids = set(self._dispatch_tasks)
        tasks.extend(self._dispatch_tasks.values())
        tasks.extend(task for job_id, task in self._tasks.items() if job_id not in dispatch_ids)
        # Preserve order but do not double-cancel the same Task object.
        tasks = list(dict.fromkeys(tasks))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # A dispatch task can create its turn task while stop is collecting a
        # claim.  Sweep once more after all claim/dispatch wrappers have settled.
        leftovers = [task for task in self._tasks.values() if not task.done()]
        for task in leftovers:
            task.cancel()
        if leftovers:
            await asyncio.gather(*leftovers, return_exceptions=True)
        self._tasks.clear()
        self._dispatch_tasks.clear()
        self._loop_task = None

    def _dispatch_done(self, job_id: int, task: asyncio.Task) -> None:
        if self._dispatch_tasks.get(int(job_id)) is task:
            self._dispatch_tasks.pop(int(job_id), None)
        if task.cancelled():
            return
        try:
            task.exception()
        except BaseException:
            pass

    async def _poll(self) -> None:
        while not self._stopping:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning('AI_REPLY_RECOVERY poll_error error_type={}', type(exc).__name__)
            await asyncio.sleep(RECOVERY_POLL_SECONDS)

    async def poll_once(self) -> None:
        from XianyuAutoAsync import XianyuLive
        due = []
        accounts = await asyncio.to_thread(self.db.get_all_cookies)
        for cookie_id in accounts:
            owner_id = int(await asyncio.to_thread(self.db.get_cookie_user_id, cookie_id) or 0)
            if owner_id <= 0:
                continue
            rows = await asyncio.to_thread(self.store.list_due, owner_id=owner_id, cookie_id=cookie_id, limit=8)
            live = XianyuLive.get_instance(cookie_id)
            grace = max(2.0, float(getattr(live, 'message_debounce_delay', 1) or 1) + .5)
            for row in rows:
                if (
                    row['id'] in self._tasks or row['id'] in self._dispatch_tasks
                    or (int(row['attempts']) == 0 and time.time() - row['created_at'] < grace)
                ):
                    continue
                due.append((live, row))
                break  # 每账号每轮一个任务，不让单账号占满所有恢复槽。
        active_ids = set(self._tasks) | set(self._dispatch_tasks)
        capacity = max(0, RECOVERY_WORKERS - len(active_ids))
        for live, row in due:
            job_id = int(row['id'])
            if capacity <= 0:
                break
            if job_id in self._tasks or job_id in self._dispatch_tasks:
                continue
            task = asyncio.create_task(self.execute(live, row), name='durable-reply-dispatch')
            self._dispatch_tasks[job_id] = task
            task.add_done_callback(lambda done, jid=job_id: self._dispatch_done(jid, done))
            capacity -= 1


async def send_durable_message(live: Any, turn: ReplyTurn, websocket: Any, body: list,
                               *, policy: Any = None, respect_pause: bool = True, before_send=None) -> Any:
    """一次分段的发送前事务与回执；队列拒绝不会留下提交标记。"""
    runtime, job = turn.runtime, turn.job
    index = turn.segment_index
    if index >= MAX_SEGMENTS:
        raise NotSent('recovery_segment_limit')
    # uuid 是传输实例而不是消息内容，排队重试时会改变，不能纳入载荷身份。
    payload_body = [{k: v for k, v in row.items() if k != 'uuid'} for row in body]
    payload = json.dumps(payload_body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    await asyncio.to_thread(runtime.store.append_segment, job['id'], job['lease_token'], index, payload)

    async def transport():
        from XianyuAutoAsync import CustomerMessageOutcomeUnknown
        await runtime.validate_send(turn, websocket)
        if before_send is not None:
            before_send()
        segment = await asyncio.to_thread(runtime.store.fence_segment, job['id'], job['lease_token'], index)
        if not segment:
            raise CustomerMessageOutcomeUnknown('recovery_segment_not_sendable')

        # Cross-version rollback fence: the new recovery ledger is unknown to the
        # previous 1601 listener.  Persist the legacy ai_conversations ambiguous
        # marker only after the scheduler has admitted this send and after the new
        # segment fence is durable, but before any network write can leave.
        # Queue-level NotSent therefore remains safely retryable, while a process
        # crash after MessageSend cannot be replayed by old code after rollback.
        legacy_event_id = str(job.get('quality_event_id') or job['event_id'])
        try:
            marker_state = await live._mark_quality_send_started_ambiguous(
                chat_id=str(job['chat_id']),
                buyer_id=str(job['buyer_id']),
                item_id=str(job['item_id']),
                event_id=legacy_event_id,
            )
        except BaseException:
            await asyncio.to_thread(
                runtime.store.record_ack,
                job['id'], segment['id'], segment['fence_token'],
                outcome='unknown', reason='legacy_marker_exception',
            )
            raise
        if marker_state != 'marked':
            await asyncio.to_thread(
                runtime.store.record_ack,
                job['id'], segment['id'], segment['fence_token'],
                outcome='unknown', reason=f'legacy_marker_{marker_state}',
            )
            raise CustomerMessageOutcomeUnknown(f'recovery_legacy_marker_{marker_state}')

        if before_send is not None:
            try:
                before_send()
            except NotSent as exc:
                # 已占用提交标记，但还没调用传输；明确终止，不按未知结果重试。
                await asyncio.to_thread(runtime.store.record_ack, job['id'], segment['id'], segment['fence_token'],
                                        outcome='rejected', reason=exc.reason)
                raise
        turn.segment_index += 1
        try:
            response = await live._request_lwp_response(
                websocket, '/r/MessageSend/sendByReceiverScope', body=body, timeout=10,
            )
        except BaseException:
            await asyncio.to_thread(runtime.store.record_ack, job['id'], segment['id'], segment['fence_token'],
                                    outcome='unknown', reason='transport_outcome_unknown')
            raise
        status = live._customer_send_status(response)
        outcome = {'succeeded': 'succeeded', 'failed': 'rejected'}.get(status, 'unknown')
        saved = await asyncio.to_thread(runtime.store.record_ack, job['id'], segment['id'], segment['fence_token'],
                                        outcome=outcome, reason='platform_' + outcome)
        if not saved or outcome == 'unknown':
            raise CustomerMessageOutcomeUnknown('recovery_ack_unknown')
        return response

    if policy is None:
        return await transport()
    return await live._run_chat_stability_send(
        policy=policy, websocket=websocket, chat_id=str(job['chat_id']), send_callable=transport,
        respect_pause=respect_pause, buyer_id=str(job['buyer_id']), item_id=str(job['item_id']),
        quality_event_id=str(job.get('quality_event_id') or job['event_id']),
        quality_generation=int(job['generation']),
    )
