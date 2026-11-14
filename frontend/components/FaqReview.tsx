import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CheckCircle2, Download, Edit2, Loader2, MessageSquarePlus, RefreshCw, Save, Sparkles, Upload, X, XCircle } from 'lucide-react';
import type { AIFaqBatchAction, AIFaqEntry, AIFaqStatus } from '../services/api';
import { batchAIFaqEntries, getAIFaqEntries, publishAIFaqEntry, rejectAIFaqEntry, updateAIFaqEntry } from '../services/api';
import { InlineNotice } from './ui/StatusControls';
import { confirmDialog } from './ui/ConfirmDialog';
import FaqTransferModal, { type FaqTransferTab } from './FaqTransferModal';

// 与后端 ai_reply_engine.TRADE_STAGE_LABELS 一致的中文阶段名；'*' 是所有阶段的兜底答案。
export const FAQ_STAGE_LABELS: Array<{ key: string; label: string }> = [
  { key: '*', label: '通用（所有阶段）' },
  { key: 'presale', label: '售前咨询（未查到本商品订单）' },
  { key: 'ordered_unpaid', label: '已拍下待付款' },
  { key: 'paid_pending_ship', label: '已付款待发货' },
  { key: 'shipped_in_use', label: '已发货/使用中' },
  { key: 'completed', label: '交易完成' },
  { key: 'aftersale', label: '售后/退款处理中' },
  { key: 'closed', label: '订单已关闭' },
  { key: 'multiple_orders', label: '存在多笔订单待确认' },
  { key: 'unknown', label: '订单状态未知' },
];

const INTENT_OPTIONS = ['default', 'price', 'tech', 'shipping', 'payment', 'aftersale', 'availability'];

const STATUS_TABS: Array<{ key: AIFaqStatus; label: string }> = [
  { key: 'draft', label: '待审核' },
  { key: 'published', label: '已发布' },
  { key: 'rejected', label: '已拒绝' },
];

const FIELD_CLASS = 'w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 focus:border-gray-400 focus:outline-none';

export const hasNonEmptyAnswer = (answers: Record<string, string> | undefined): boolean =>
  Boolean(answers && Object.values(answers).some((value) => String(value || '').trim().length > 0));

const stageLabel = (key: string): string => FAQ_STAGE_LABELS.find((stage) => stage.key === key)?.label || key;

interface EditState {
  question: string;
  phrasingsText: string;
  intent: string;
  answers: Record<string, string>;
}

const toEditState = (entry: AIFaqEntry): EditState => ({
  question: entry.question,
  phrasingsText: (entry.phrasings || []).join('\n'),
  intent: entry.intent || 'default',
  answers: FAQ_STAGE_LABELS.reduce<Record<string, string>>((acc, stage) => {
    acc[stage.key] = entry.answers?.[stage.key] || '';
    return acc;
  }, {}),
});

interface FaqReviewProps {
  cookieId: string;
  refreshToken?: number;
  onCountChange?: (count: number) => void;
}

const FaqReview: React.FC<FaqReviewProps> = ({ cookieId, refreshToken = 0, onCountChange }) => {
  const [status, setStatus] = useState<AIFaqStatus>('draft');
  const [entries, setEntries] = useState<AIFaqEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [edit, setEdit] = useState<EditState | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [batchBusy, setBatchBusy] = useState(false);
  const [starOpen, setStarOpen] = useState(false);
  const [starText, setStarText] = useState('');
  const [transferTab, setTransferTab] = useState<FaqTransferTab | null>(null);
  const generation = useRef(0);

  const load = useCallback(async () => {
    if (!cookieId) return;
    const current = ++generation.current;
    setLoading(true);
    setError(null);
    try {
      const data = await getAIFaqEntries(cookieId, status);
      if (generation.current !== current) return;
      const list = data.entries || [];
      setEntries(list);
      // 重拉后只保留仍在列表里的勾选
      setSelectedIds((ids) => ids.filter((id) => list.some((entry) => entry.id === id)));
      onCountChange?.(data.total ?? list.length);
    } catch (e) {
      if (generation.current !== current) return;
      setError((e as Error).message || '加载失败');
    } finally {
      if (generation.current === current) setLoading(false);
    }
  }, [cookieId, status, onCountChange]);

  useEffect(() => {
    setEditingId(null);
    setEdit(null);
    setSelectedIds([]);
    setStarOpen(false);
    void load();
  }, [load, refreshToken]);

  const toggleSelected = (entryId: number) => {
    setSelectedIds((ids) => (ids.includes(entryId) ? ids.filter((id) => id !== entryId) : [...ids, entryId]));
  };

  const selectedEntries = useMemo(() => entries.filter((entry) => selectedIds.includes(entry.id)), [entries, selectedIds]);
  const allSelected = entries.length > 0 && selectedIds.length === entries.length;

  const runBatch = async (action: AIFaqBatchAction, value?: string) => {
    if (selectedIds.length === 0) return;
    setBatchBusy(true);
    try {
      const result = await batchAIFaqEntries(cookieId, { entry_ids: selectedIds, action, value });
      setNotice({ tone: 'success', text: result.message || '批量操作完成' });
      if (action === 'set_answer_star') {
        setStarOpen(false);
        setStarText('');
      }
      await load();
    } catch (e) {
      setNotice({ tone: 'error', text: `批量操作失败：${(e as Error).message}` });
    } finally {
      setBatchBusy(false);
    }
  };

  const batchPublish = async () => {
    const withoutAnswer = selectedEntries.filter((entry) => !hasNonEmptyAnswer(entry.answers)).length;
    const confirmed = await confirmDialog({
      title: '批量发布',
      message: `将发布已选 ${selectedIds.length} 条问答${withoutAnswer > 0 ? `，其中 ${withoutAnswer} 条答案为空会自动跳过` : ''}；发布后买家消息命中问法会直接收到答案（60 秒内生效）。`,
      confirmText: '发布',
    });
    if (!confirmed) return;
    await runBatch('publish');
  };

  const batchReject = async () => {
    const confirmed = await confirmDialog({
      title: '批量拒绝',
      message: `将把已选 ${selectedIds.length} 条问答标记为已拒绝，已发布的会立即停止直答；之后仍可在「已拒绝」里撤回为待审核。`,
      confirmText: '拒绝',
      tone: 'danger',
    });
    if (!confirmed) return;
    await runBatch('reject');
  };

  const applyStar = async () => {
    const text = starText.trim();
    if (!text) {
      setNotice({ tone: 'error', text: '通用答案不能为空' });
      return;
    }
    await runBatch('set_answer_star', text);
  };

  const startEdit = (entry: AIFaqEntry) => {
    setEditingId(entry.id);
    setEdit(toEditState(entry));
  };

  const cancelEdit = () => {
    setEditingId(null);
    setEdit(null);
  };

  const saveEdit = async (entry: AIFaqEntry) => {
    if (!edit) return;
    const question = edit.question.trim();
    if (!question) {
      setNotice({ tone: 'error', text: '问法不能为空' });
      return;
    }
    const phrasings = edit.phrasingsText.split('\n').map((line) => line.trim()).filter(Boolean);
    const answers: Record<string, string> = {};
    for (const [key, value] of Object.entries(edit.answers)) {
      const trimmed = String(value || '').trim();
      if (trimmed) answers[key] = trimmed;
    }
    setBusyId(entry.id);
    try {
      await updateAIFaqEntry(cookieId, entry.id, { question, phrasings, answers, intent: edit.intent });
      setNotice({ tone: 'success', text: '条目已保存' });
      cancelEdit();
      await load();
    } catch (e) {
      setNotice({ tone: 'error', text: `保存失败：${(e as Error).message}` });
    } finally {
      setBusyId(null);
    }
  };

  const changeStatus = async (entry: AIFaqEntry, next: 'published' | 'rejected') => {
    setBusyId(entry.id);
    try {
      if (next === 'published') await publishAIFaqEntry(cookieId, entry.id);
      else await rejectAIFaqEntry(cookieId, entry.id);
      setNotice({ tone: 'success', text: next === 'published' ? '已发布，运行时立即生效（60 秒内）' : '条目已拒绝' });
      await load();
    } catch (e) {
      setNotice({ tone: 'error', text: `操作失败：${(e as Error).message}` });
    } finally {
      setBusyId(null);
    }
  };

  const summary = useMemo(() => {
    const withAnswers = entries.filter((entry) => hasNonEmptyAnswer(entry.answers)).length;
    return { total: entries.length, withAnswers, needsAnswer: entries.length - withAnswers };
  }, [entries]);

  if (!cookieId) {
    return <div className="px-6 py-16 text-center text-sm text-gray-500">请选择账号</div>;
  }

  return (
    <div>
      <div className="flex flex-col gap-3 border-b border-gray-100 px-5 py-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex gap-1 rounded-xl bg-gray-100 p-1" role="tablist" aria-label="FAQ 状态">
          {STATUS_TABS.map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={status === tab.key}
              onClick={() => setStatus(tab.key)}
              className={`rounded-lg px-3 py-1.5 text-[13px] font-bold transition-colors ${
                status === tab.key ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-500 hover:text-gray-800'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-3 text-xs text-gray-500">
          <span>共 {summary.total} 条 · 有答案 {summary.withAnswers} · 待补答案 {summary.needsAnswer}</span>
          <button
            type="button"
            onClick={() => { void load(); }}
            className="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1 text-xs font-bold text-gray-700 hover:bg-gray-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            刷新
          </button>
        </div>
      </div>
      {notice && (
        <div className="px-5 pt-3">
          <InlineNotice tone={notice.tone}>{notice.text}</InlineNotice>
        </div>
      )}
      {!loading && !error && entries.length > 0 && (
        <div className="border-b border-gray-100 px-5 py-2" data-testid="faq-batch-toolbar">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <label className="inline-flex items-center gap-1.5 font-bold text-gray-700">
              <input
                type="checkbox"
                aria-label="全选本页"
                checked={allSelected}
                onChange={() => setSelectedIds(allSelected ? [] : entries.map((entry) => entry.id))}
                className="h-3.5 w-3.5 accent-gray-900"
              />
              全选本页
            </label>
            <span className="text-gray-500">已选 {selectedIds.length} 条</span>
            <span className="mx-1 h-4 w-px bg-gray-200" aria-hidden="true" />
            <button
              type="button"
              onClick={() => { void batchPublish(); }}
              disabled={selectedIds.length === 0 || batchBusy}
              className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-bold text-emerald-700 hover:bg-emerald-50 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              批量发布
            </button>
            <button
              type="button"
              onClick={() => { void batchReject(); }}
              disabled={selectedIds.length === 0 || batchBusy}
              className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-bold text-red-600 hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <XCircle className="h-3.5 w-3.5" />
              批量拒绝
            </button>
            <button
              type="button"
              onClick={() => setStarOpen((open) => !open)}
              disabled={selectedIds.length === 0 || batchBusy}
              aria-expanded={starOpen}
              className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-bold text-gray-700 hover:bg-gray-100 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <MessageSquarePlus className="h-3.5 w-3.5" />
              批量补通用答案
            </button>
            <button
              type="button"
              onClick={() => setTransferTab('distribute')}
              disabled={selectedIds.length === 0 || batchBusy}
              className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-bold text-gray-700 hover:bg-gray-100 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Upload className="h-3.5 w-3.5" />
              复制到其他账号…
            </button>
            <button
              type="button"
              onClick={() => setTransferTab('import')}
              disabled={batchBusy}
              className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-bold text-gray-700 hover:bg-gray-100 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Download className="h-3.5 w-3.5" />
              从其他账号导入…
            </button>
          </div>
          {starOpen && selectedIds.length > 0 && (
            <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-start">
              <textarea
                aria-label="通用答案"
                placeholder="填一条通用答案（所有阶段兜底），会写进已选条目的「通用」答案；原有各阶段答案保留"
                className={`${FIELD_CLASS} min-h-12 flex-1`}
                value={starText}
                onChange={(e) => setStarText(e.target.value)}
              />
              <button
                type="button"
                onClick={() => { void applyStar(); }}
                disabled={batchBusy}
                className="ios-btn-primary shrink-0 rounded-xl px-4 py-2 text-sm font-bold disabled:opacity-50"
              >
                应用到已选 {selectedIds.length} 条
              </button>
            </div>
          )}
        </div>
      )}
      {loading ? (
        <div className="flex flex-col items-center justify-center gap-3 px-6 py-16 text-center">
          <Loader2 className="h-8 w-8 animate-spin text-[#FFE815]" />
          <p className="text-sm text-gray-500">加载中...</p>
        </div>
      ) : error ? (
        <div className="px-6 py-10 text-center">
          <p className="text-sm font-bold text-red-600">FAQ 条目加载失败</p>
          <p className="mt-1 text-xs text-gray-500">{error}</p>
          <button type="button" onClick={() => { void load(); }} className="mt-3 rounded-xl border border-gray-200 px-4 py-2 text-sm font-bold text-gray-700 hover:bg-gray-50">重试</button>
        </div>
      ) : entries.length === 0 ? (
        <div className="px-6 py-16 text-center">
          <Sparkles className="mx-auto h-6 w-6 text-gray-400" />
          <p className="mt-2 text-sm font-bold text-gray-700">暂无{STATUS_TABS.find((tab) => tab.key === status)?.label}条目</p>
          <p className="mt-1 text-xs text-gray-500">候选由离线挖掘导入为待审核；发布后买家消息命中问法即直接回复对应阶段答案。</p>
        </div>
      ) : (
        <ul className="divide-y divide-gray-100">
          {entries.map((entry) => {
            const isEditing = editingId === entry.id && edit;
            const publishable = hasNonEmptyAnswer(entry.answers);
            const busy = busyId === entry.id;
            return (
              <li key={entry.id} className="px-5 py-4" data-testid={`faq-entry-${entry.id}`}>
                {isEditing ? (
                  <div className="space-y-3">
                    <label className="block text-xs font-bold text-gray-600">
                      规范问法
                      <input
                        aria-label="规范问法"
                        className={`${FIELD_CLASS} mt-1`}
                        value={edit.question}
                        onChange={(e) => setEdit({ ...edit, question: e.target.value })}
                      />
                    </label>
                    <label className="block text-xs font-bold text-gray-600">
                      其它问法（每行一条）
                      <textarea
                        aria-label="其它问法"
                        className={`${FIELD_CLASS} mt-1 min-h-20`}
                        value={edit.phrasingsText}
                        onChange={(e) => setEdit({ ...edit, phrasingsText: e.target.value })}
                      />
                    </label>
                    <label className="block text-xs font-bold text-gray-600">
                      意图
                      <select
                        aria-label="意图"
                        className={`${FIELD_CLASS} mt-1`}
                        value={edit.intent}
                        onChange={(e) => setEdit({ ...edit, intent: e.target.value })}
                      >
                        {INTENT_OPTIONS.map((intent) => (
                          <option key={intent} value={intent}>{intent}</option>
                        ))}
                      </select>
                    </label>
                    <div className="space-y-2">
                      <p className="text-xs font-bold text-gray-600">各阶段答案（留空表示该阶段不直答；「通用」为兜底）</p>
                      {FAQ_STAGE_LABELS.map((stage) => (
                        <label key={stage.key} className="block text-xs text-gray-500">
                          {stage.label}
                          <textarea
                            aria-label={`答案：${stage.label}`}
                            className={`${FIELD_CLASS} mt-1 min-h-12`}
                            value={edit.answers[stage.key] || ''}
                            onChange={(e) => setEdit({ ...edit, answers: { ...edit.answers, [stage.key]: e.target.value } })}
                          />
                        </label>
                      ))}
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => { void saveEdit(entry); }}
                        disabled={busy}
                        className="ios-btn-primary inline-flex items-center gap-1 rounded-xl px-4 py-2 text-sm font-bold disabled:opacity-50"
                      >
                        <Save className="h-4 w-4" />
                        保存
                      </button>
                      <button type="button" onClick={cancelEdit} className="inline-flex items-center gap-1 rounded-xl border border-gray-200 px-4 py-2 text-sm font-bold text-gray-700 hover:bg-gray-50">
                        <X className="h-4 w-4" />
                        取消
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
                    <input
                      type="checkbox"
                      aria-label={`选择 ${entry.question}`}
                      checked={selectedIds.includes(entry.id)}
                      onChange={() => toggleSelected(entry.id)}
                      className="mt-1 h-4 w-4 shrink-0 accent-gray-900"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-[15px] font-bold text-gray-900">{entry.question}</h3>
                        <span className="rounded-md bg-gray-100 px-1.5 py-0.5 text-[11px] font-bold text-gray-500">{entry.intent}</span>
                        <span className="rounded-md bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-500">
                          证据 {entry.evidence?.question_count ?? 0} 问 / {entry.evidence?.answer_count ?? 0} 答 / {entry.evidence?.chat_count ?? 0} 会话
                        </span>
                        <span className="rounded-md bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-500">命中 {entry.hit_count ?? 0}</span>
                        {!publishable && (
                          <span className="rounded-md bg-amber-50 px-1.5 py-0.5 text-[11px] font-bold text-amber-700">待补答案</span>
                        )}
                      </div>
                      {entry.phrasings?.length > 0 && (
                        <p className="mt-1 text-xs text-gray-500">其它问法：{entry.phrasings.join(' ｜ ')}</p>
                      )}
                      <dl className="mt-2 space-y-1">
                        {Object.entries(entry.answers || {}).filter(([, value]) => String(value || '').trim()).map(([stage, value]) => (
                          <div key={stage} className="flex gap-2 text-sm">
                            <dt className="shrink-0 text-gray-500">{stageLabel(stage)}：</dt>
                            <dd className="text-gray-800">{value}</dd>
                          </div>
                        ))}
                      </dl>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        type="button"
                        title="编辑"
                        aria-label={`编辑 ${entry.question}`}
                        onClick={() => startEdit(entry)}
                        className="rounded-lg p-2 text-gray-500 hover:bg-gray-100 hover:text-gray-900"
                      >
                        <Edit2 className="h-4 w-4" />
                      </button>
                      {entry.status !== 'published' && (
                        <button
                          type="button"
                          aria-label={`发布 ${entry.question}`}
                          disabled={!publishable || busy}
                          title={publishable ? '发布后运行时立即匹配直答' : '答案为空，不能发布'}
                          onClick={() => { void changeStatus(entry, 'published'); }}
                          className="inline-flex items-center gap-1 rounded-lg px-3 py-1.5 text-sm font-bold text-emerald-700 hover:bg-emerald-50 disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          <CheckCircle2 className="h-4 w-4" />
                          发布
                        </button>
                      )}
                      {entry.status !== 'rejected' && (
                        <button
                          type="button"
                          aria-label={`拒绝 ${entry.question}`}
                          disabled={busy}
                          onClick={() => { void changeStatus(entry, 'rejected'); }}
                          className="inline-flex items-center gap-1 rounded-lg px-3 py-1.5 text-sm font-bold text-red-600 hover:bg-red-50 disabled:opacity-40"
                        >
                          <XCircle className="h-4 w-4" />
                          拒绝
                        </button>
                      )}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {transferTab && (
        <FaqTransferModal
          cookieId={cookieId}
          selectedEntries={selectedEntries}
          initialTab={transferTab}
          onDone={() => { void load(); }}
          onClose={() => setTransferTab(null)}
        />
      )}
    </div>
  );
};

export default FaqReview;
