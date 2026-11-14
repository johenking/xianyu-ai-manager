import React, { useState } from 'react';
import { MonthlyCloudDrafts } from './MonthlyCloudDrafts';
import type { MonthlyDraftData } from '../../services/api/settlementDrafts';
import { confirmDialog } from '../ui/ConfirmDialog';

export default function MonthlyCloudNotice({ sync, names, accountId, onRetry, onRestore }: {
  sync: MonthlyCloudDrafts | null; names: Record<string, string>; accountId?: string;
  onRetry: () => Promise<unknown>; onRestore: (id: string, data: MonthlyDraftData) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!sync) return null;
  const conflicts = [...sync.docs].filter(([id, d]) => d.phase === 'conflict' && (!accountId || accountId === id));
  const prior = accountId ? sync.pendingPrevious.find(p => p.account_id === accountId) : null;
  const resolve = async (id: string, choice: 'cloud' | 'local') => {
    if (choice === 'local' && !await confirmDialog({ title: '用本机填写更新云端？', message: '将保留本机这份未确认填写，并尝试更新最新云端版本；不会修改任何已确认账单。', confirmText: '保留本机并同步' })) return;
    setBusy(true); setError('');
    try { onRestore(id, await sync.resolve(id, choice)); }
    catch (e) { setError(e instanceof Error ? e.message : '同步失败，请重试'); }
    finally { setBusy(false); }
  };
  return <div className="rounded-xl border border-gray-200 bg-gray-50 px-3 py-2 text-xs leading-5 text-gray-600" aria-label="云端填写同步">
    <div className="flex flex-wrap items-center justify-between gap-2"><span role="status">{sync.status()}</span>
      {sync.hasPending() && <button type="button" disabled={busy} className="min-h-11 rounded-lg border border-gray-200 bg-white px-3 font-bold disabled:opacity-50" onClick={() => { setBusy(true); void onRetry().finally(() => setBusy(false)); }}>重试同步 / 刷新</button>}
    </div>
    {prior && <p className="mt-2 text-amber-700">上期截至 {prior.cutoff_date} 的累计 {prior.cumulative} 元已存云端，但尚未确认。请先确认上一期，确认后会自动带入，无需重填。</p>}
    {conflicts.map(([id, d]) => <div key={id} className="mt-2 border-t border-gray-200 pt-2"><p className="text-amber-800">{names[id] || '此账号'}：{d.error}</p>
      {d.code !== 'draft_period_locked' && <div className="mt-1 flex flex-wrap gap-2"><button type="button" disabled={busy} className="min-h-11 rounded-lg border bg-white px-3" onClick={() => void resolve(id, 'cloud')}>使用云端记录</button><button type="button" disabled={busy} className="min-h-11 rounded-lg border bg-white px-3" onClick={() => void resolve(id, 'local')}>保留本机填写</button></div>}
    </div>)}
    {error && <p role="alert" className="text-red-700">{error}</p>}
  </div>;
}
