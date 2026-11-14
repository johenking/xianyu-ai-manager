import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Loader2, RefreshCw } from 'lucide-react';

import { getAIReplyProcessing } from '../services/api';
import type { AIReplyProcessingItem, AIReplyProcessingResponse } from '../services/api';

const STATES: Record<string, { label: string; tone: string; detail: string }> = {
  queued: { label: '等待处理', tone: 'bg-gray-100 text-gray-600', detail: '消息已保留，等待开始处理。' },
  retry_wait: { label: '等待重试', tone: 'bg-amber-50 text-amber-700', detail: '尚未发送，系统会在条件恢复后有限重试。' },
  processing: { label: '正在处理', tone: 'bg-gray-100 text-gray-600', detail: '正在准备本轮回复。' },
  awaiting_ack: { label: '等待平台确认', tone: 'bg-amber-50 text-amber-700', detail: '已开始提交，正在等待平台回执。' },
  waiting_login: { label: '等待登录恢复', tone: 'bg-amber-50 text-amber-700', detail: '请在账号管理中完成登录或官方验证；仍有效的消息会继续处理。' },
  manual_paused: { label: '人工接管', tone: 'bg-gray-100 text-gray-600', detail: '当前会话已暂停自动回复，请由接管人继续处理。' },
  succeeded: { label: '平台已确认', tone: 'bg-emerald-50 text-emerald-700', detail: '平台已确认本轮发送成功，不代表买家已读。' },
  failed: { label: '平台拒绝', tone: 'bg-red-50 text-red-700', detail: '平台明确拒绝本轮发送，需要核对账号或消息状态。' },
  ambiguous: { label: '回执待核对', tone: 'bg-amber-50 text-amber-700', detail: '提交后未取得明确结果，请先在闲鱼核对；系统不会自动再次发送。' },
  needs_review: { label: '需要核对', tone: 'bg-amber-50 text-amber-700', detail: '自动处理已停止，请核对这条会话。' },
  superseded: { label: '已由新消息接续', tone: 'bg-gray-100 text-gray-500', detail: '买家有更新的消息，后续回复按最新一轮处理。' },
  expired: { label: '已超过回复时限', tone: 'bg-gray-100 text-gray-600', detail: '为避免补发过时咨询，系统已停止自动恢复，请按当前会话判断。' },
  skipped: { label: '按设置跳过', tone: 'bg-gray-100 text-gray-500', detail: '本轮按账号或回复设置跳过。' },
};

const REASONS: Record<string, string> = {
  generation_failed: '本轮回复未能生成；仍在恢复范围内时会有限重试。',
  retry_exhausted: '自动尝试已达到上限，请核对这条会话。',
  partial_reply: '本轮已有部分内容发出，请先核对，避免重复发送。',
  connection_changed: '发送前连接已变化，等待连接恢复。',
  inbound_ack_failed: '消息已保留，连接确认失败，等待重新连接。',
  queue_full: '待发队列暂满，消息已保留。',
  queue_timeout: '本次等待超时，仍有效的消息会有限重试。',
  interrupted_before_send: '上次处理在发送前中断，正在恢复。',
  account_disabled: '账号已停用，自动回复停止。',
  ai_disabled: '此账号的 AI 回复已关闭。',
  repair_rollout_disabled: '本轮回复恢复功能已停用。',
  empty_keyword: '命中了设置为不回复的关键词规则。',
  auto_reply_disabled: '自动回复已关闭。',
  pre_send_check_failed: '发送前检查未通过，未尝试发送，请核对账号和会话。',
  send_evidence_missing: '没有完整发送证据，不能认定已回复。',
};

const presentation = (item: AIReplyProcessingItem) => {
  let key = item.state;
  if (key === 'pending') key = item.stage === 'retry_wait' ? 'retry_wait' : 'queued';
  if (key === 'leased') key = 'processing';
  if (key === 'submitted') key = 'awaiting_ack';
  if (key === 'uncertain') key = 'ambiguous';
  if (key === 'disabled' || key === 'cancelled') key = 'skipped';
  if (item.state === 'waiting') {
    if (item.stage === 'waiting_login' || item.reason === 'session_requires_human_action') key = 'waiting_login';
    else if (item.stage === 'manual_pause' || item.reason === 'chat_paused') key = 'manual_paused';
    else key = item.next_attempt_at ? 'retry_wait' : 'needs_review';
  }
  if (item.state === 'failed' && item.stage !== 'platform_rejected' && item.reason !== 'platform_rejected') key = 'needs_review';
  const value = STATES[key] || { label: '状态待核对', tone: 'bg-gray-100 text-gray-600', detail: '暂时无法解释此状态，请核对原会话。' };
  const detail = item.stage === 'retry_exhausted' ? REASONS.retry_exhausted
    : item.stage === 'partial' ? REASONS.partial_reply
    : ['succeeded', 'ambiguous', 'waiting_login', 'manual_paused', 'expired'].includes(key) ? value.detail
    : REASONS[item.reason] || value.detail;
  return { ...value, detail, key };
};

const timeLabel = (seconds?: number): string => {
  if (!seconds || !Number.isFinite(seconds)) return '时间未记录';
  return new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).format(new Date(seconds * 1000));
};

const AIReplyProcessing: React.FC<{ cookieId: string; refreshToken?: number }> = ({ cookieId, refreshToken = 0 }) => {
  const [result, setResult] = useState<AIReplyProcessingResponse | null>(null);
  const [resultAccount, setResultAccount] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [showAll, setShowAll] = useState(false);
  const generation = useRef(0);
  const selected = useRef(cookieId);
  selected.current = cookieId;
  const data = resultAccount === cookieId ? result : null;

  const load = useCallback(async () => {
    if (!cookieId || selected.current !== cookieId) return;
    const request = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const value = await getAIReplyProcessing(cookieId, 30);
      if (request !== generation.current || selected.current !== cookieId) return;
      setResult(value);
      setResultAccount(cookieId);
    } catch (err) {
      if (request === generation.current && selected.current === cookieId) {
        setError(err instanceof Error && err.message ? err.message : '回复处理情况读取失败，请重试');
      }
    } finally {
      if (request === generation.current && selected.current === cookieId) setLoading(false);
    }
  }, [cookieId]);

  useEffect(() => {
    setShowAll(false);
    void load();
    return () => { generation.current += 1; };
  }, [load, refreshToken]);

  const attention = useMemo(() => (data?.items || []).filter((item) => !['succeeded', 'superseded', 'skipped'].includes(presentation(item).key)), [data]);
  const rows = showAll ? data?.items || [] : attention;
  if (!cookieId) return null;

  return (
    <section className="px-5 py-4" aria-label="回复处理情况">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-bold text-gray-900">回复处理情况</h3>
          <p className="mt-1 text-xs leading-relaxed text-gray-500">查看最近 30 条记录，了解消息正在处理、等待恢复，还是需要人工核对。</p>
        </div>
        <button type="button" onClick={() => void load()} disabled={loading} aria-label="刷新回复处理情况"
          className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-bold text-gray-700 disabled:opacity-50">
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}刷新
        </button>
      </div>
      {error && <p role="alert" className="mt-3 text-sm text-red-600">{error}{data ? '；下方保留上次读取的记录。' : ''}</p>}
      {loading && !data && <p role="status" className="py-5 text-sm text-gray-500">正在读取处理情况…</p>}
      {data && <>
        {!data.ai_enabled ? <p className="mt-3 text-xs leading-relaxed text-gray-500">此账号的 AI 回复目前关闭；原有固定回复按已有设置运行。</p>
          : !data.enabled && <p className="mt-3 text-xs leading-relaxed text-gray-500">此账号尚未启用本轮回复恢复；下方仅显示曾记录的处理情况。</p>}
        <div className="mt-4 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="inline-flex rounded-lg bg-gray-100 p-0.5">
            <button type="button" aria-pressed={!showAll} onClick={() => setShowAll(false)} className={`rounded-md px-3 py-1.5 font-medium ${!showAll ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-500'}`}>需要关注 {attention.length}</button>
            <button type="button" aria-pressed={showAll} onClick={() => setShowAll(true)} className={`rounded-md px-3 py-1.5 font-medium ${showAll ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-500'}`}>全部 {data.items.length}</button>
          </div>
          <span className="text-gray-400">读取于 {timeLabel(data.observed_at)}</span>
        </div>
        {rows.length === 0 ? <p className="py-5 text-sm text-gray-500">{data.items.length ? '当前列表没有需要关注的记录，可切换“全部”核对处理结果。' : '启用后尚无可展示的回复处理记录。'}</p> : (
          <ul className="mt-3 divide-y divide-gray-100 border-y border-gray-100">
            {rows.map((item) => {
              const state = presentation(item);
              return <li key={item.id} className="grid min-w-0 gap-2 py-3 md:grid-cols-[minmax(0,1fr)_minmax(12rem,0.8fr)_7rem] md:gap-5" data-testid={`reply-processing-${item.id}`}>
                <p className="min-w-0 whitespace-pre-wrap break-words text-sm leading-relaxed text-gray-800">{item.question_preview || '图片或非文本消息'}</p>
                <div className="min-w-0">
                  <span className={`inline-block rounded-md px-2 py-0.5 text-xs font-medium ${state.tone}`}>{state.label}</span>
                  <p className="mt-1 break-words text-xs leading-relaxed text-gray-500">{state.detail}</p>
                  {state.key === 'waiting_login' && <a href="/?page=accounts" className="mt-1 inline-block text-xs font-medium text-gray-900 underline underline-offset-2">前往账号管理</a>}
                </div>
                <div className="text-xs leading-relaxed text-gray-400 md:text-right">
                  <time>{timeLabel(item.updated_at)}</time>
                  {item.attempts > 1 && <p>已尝试 {item.attempts} 次</p>}
                </div>
              </li>;
            })}
          </ul>
        )}
      </>}
    </section>
  );
};

export default AIReplyProcessing;
