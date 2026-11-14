import React, { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Download, Loader2, Upload, X } from 'lucide-react';
import type { AccountDetail } from '../types';
import type { AIFaqCopyResult, AIFaqEntry } from '../services/api';
import { copyAIFaqEntries, getAccountDetails, getAIFaqEntries, importAIFaqEntriesFrom } from '../services/api';
import { InlineNotice } from './ui/StatusControls';
import { confirmDialog } from './ui/ConfirmDialog';
import { pushToast } from './ui/Toast';

export type FaqTransferTab = 'distribute' | 'import';

// 与 FaqReview.hasNonEmptyAnswer 同语义；不从 FaqReview 引入以免两组件互相 import。
const hasNonEmptyAnswer = (answers: Record<string, string> | undefined): boolean =>
  Boolean(answers && Object.values(answers).some((value) => String(value || '').trim().length > 0));

interface FaqTransferModalProps {
  /** 当前账号（分发的来源 / 导入的目标） */
  cookieId: string;
  /** 分发 tab 使用：当前列表里已勾选的条目 */
  selectedEntries: AIFaqEntry[];
  initialTab?: FaqTransferTab;
  /** 复制/导入成功后回调（父组件重拉列表） */
  onDone?: () => void;
  onClose: () => void;
}

const STATUS_LABEL: Record<string, string> = { draft: '待审核', published: '已发布', rejected: '已拒绝' };

export const accountLabelOf = (accounts: AccountDetail[], cookieId: string): string => {
  const account = accounts.find((candidate) => candidate.id === cookieId);
  return account?.remark || account?.nickname || account?.xianyu_nick || cookieId;
};

const summarizeResult = (result: AIFaqCopyResult, accounts: AccountDetail[]): string[] => {
  const lines = Object.entries(result.targets || {}).map(([target, counts]) =>
    `${accountLabelOf(accounts, target)}：复制 ${counts.copied} 条${counts.skipped > 0 ? `，跳过 ${counts.skipped} 条（目标已有同题条目，未覆盖）` : ''}`
  );
  if (result.source_missing > 0) lines.push(`${result.source_missing} 条来源条目不存在，已忽略`);
  return lines;
};

const FaqTransferModal: React.FC<FaqTransferModalProps> = ({ cookieId, selectedEntries, initialTab = 'distribute', onDone, onClose }) => {
  const [tab, setTab] = useState<FaqTransferTab>(initialTab);
  const [accounts, setAccounts] = useState<AccountDetail[]>([]);
  const [loadingAccounts, setLoadingAccounts] = useState(true);
  const [working, setWorking] = useState(false);
  const [targetIds, setTargetIds] = useState<string[]>([]);
  const [publishAfterCopy, setPublishAfterCopy] = useState(false);
  const [sourceId, setSourceId] = useState<string | null>(null);
  const [sourceEntries, setSourceEntries] = useState<AIFaqEntry[]>([]);
  const [sourceLoading, setSourceLoading] = useState(false);
  const [sourceSelected, setSourceSelected] = useState<number[]>([]);
  const [publishAfterImport, setPublishAfterImport] = useState(false);
  const [notice, setNotice] = useState<{ tone: 'success' | 'error'; lines: string[] } | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await getAccountDetails();
        if (!cancelled) setAccounts(list);
      } catch (error) {
        if (!cancelled) setNotice({ tone: 'error', lines: [error instanceof Error ? error.message : '账号列表加载失败'] });
      } finally {
        if (!cancelled) setLoadingAccounts(false);
      }
    })();
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  // 其他账号：分发的目标候选 / 导入的来源候选都排除当前账号本身
  const otherAccounts = useMemo(() => accounts.filter((account) => account.id !== cookieId), [accounts, cookieId]);

  const selectedWithoutAnswer = selectedEntries.filter((entry) => !hasNonEmptyAnswer(entry.answers)).length;
  const copyPublishable = selectedEntries.length > 0 && selectedWithoutAnswer === 0;
  useEffect(() => { if (!copyPublishable) setPublishAfterCopy(false); }, [copyPublishable]);

  const chooseSource = async (accountId: string) => {
    setSourceId(accountId);
    setSourceSelected([]);
    setSourceLoading(true);
    setNotice(null);
    try {
      const data = await getAIFaqEntries(accountId, '');
      setSourceEntries(data.entries || []);
    } catch (error) {
      setSourceEntries([]);
      setNotice({ tone: 'error', lines: [error instanceof Error ? error.message : '来源条目加载失败'] });
    } finally {
      setSourceLoading(false);
    }
  };

  const chosenSourceEntries = sourceEntries.filter((entry) => sourceSelected.includes(entry.id));
  const importWithoutAnswer = chosenSourceEntries.filter((entry) => !hasNonEmptyAnswer(entry.answers)).length;
  const importPublishable = chosenSourceEntries.length > 0 && importWithoutAnswer === 0;
  useEffect(() => { if (!importPublishable) setPublishAfterImport(false); }, [importPublishable]);

  const toggleTarget = (accountId: string) => {
    setTargetIds((current) => (current.includes(accountId) ? current.filter((id) => id !== accountId) : [...current, accountId]));
  };

  const toggleSourceEntry = (entryId: number) => {
    setSourceSelected((current) => (current.includes(entryId) ? current.filter((id) => id !== entryId) : [...current, entryId]));
  };

  const runDistribute = async () => {
    if (selectedEntries.length === 0 || targetIds.length === 0) return;
    if (publishAfterCopy) {
      const confirmed = await confirmDialog({
        title: '复制并直接发布',
        message: `将把已选 ${selectedEntries.length} 条问答复制到 ${targetIds.length} 个账号并立即发布，这些账号的买家消息命中问法后会直接收到答案；目标已有同题条目的不会被覆盖。`,
        confirmText: '复制并发布',
        tone: 'danger',
      });
      if (!confirmed) return;
    }
    setWorking(true);
    setNotice(null);
    try {
      const result = await copyAIFaqEntries(cookieId, {
        entry_ids: selectedEntries.map((entry) => entry.id),
        target_cookie_ids: targetIds,
        publish: publishAfterCopy,
      });
      setNotice({ tone: 'success', lines: [result.message || '已复制', ...summarizeResult(result, accounts)] });
      pushToast('success', result.message || '已复制');
      setTargetIds([]);
      onDone?.();
    } catch (error) {
      const text = error instanceof Error ? error.message : '复制失败';
      setNotice({ tone: 'error', lines: [text] });
      pushToast('error', text);
    } finally {
      setWorking(false);
    }
  };

  const runImport = async () => {
    if (!sourceId || sourceSelected.length === 0) return;
    if (publishAfterImport) {
      const confirmed = await confirmDialog({
        title: '导入并直接发布',
        message: `将从「${accountLabelOf(accounts, sourceId)}」导入 ${sourceSelected.length} 条问答到当前账号并立即发布，买家消息命中问法后会直接收到答案；当前账号已有同题条目的不会被覆盖。`,
        confirmText: '导入并发布',
        tone: 'danger',
      });
      if (!confirmed) return;
    }
    setWorking(true);
    setNotice(null);
    try {
      const result = await importAIFaqEntriesFrom(cookieId, {
        source_cookie_id: sourceId,
        entry_ids: sourceSelected,
        publish: publishAfterImport,
      });
      setNotice({ tone: 'success', lines: [result.message || '已导入', ...summarizeResult(result, accounts)] });
      pushToast('success', result.message || '已导入');
      setSourceSelected([]);
      onDone?.();
    } catch (error) {
      const text = error instanceof Error ? error.message : '导入失败';
      setNotice({ tone: 'error', lines: [text] });
      pushToast('error', text);
    } finally {
      setWorking(false);
    }
  };

  const renderAccountList = () => {
    if (loadingAccounts) {
      return (
        <div className="flex items-center justify-center gap-2 py-10 text-sm text-gray-500">
          <Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />
          加载账号...
        </div>
      );
    }
    if (otherAccounts.length === 0) {
      return <p className="py-10 text-center text-sm text-gray-500">没有其他账号</p>;
    }
    return (
      <div className="grid gap-2 sm:grid-cols-2">
        {otherAccounts.map((account) => {
          const label = accountLabelOf(accounts, account.id);
          const checked = tab === 'distribute' ? targetIds.includes(account.id) : sourceId === account.id;
          return (
            <label
              key={account.id}
              className={`flex cursor-pointer items-center gap-3 rounded-2xl border px-3 py-2.5 transition-colors ${
                checked ? 'border-gray-900 bg-white shadow-sm' : 'border-gray-200 bg-white hover:border-gray-300'
              }`}
            >
              <input
                type={tab === 'distribute' ? 'checkbox' : 'radio'}
                name={tab === 'import' ? 'faq-transfer-source' : undefined}
                aria-label={tab === 'distribute' ? `目标账号 ${label}` : `来源账号 ${label}`}
                checked={checked}
                onChange={() => (tab === 'distribute' ? toggleTarget(account.id) : void chooseSource(account.id))}
                className="h-4 w-4 shrink-0 accent-gray-900"
              />
              <span className="min-w-0 flex-1">
                <b className="block truncate text-sm text-gray-900">{label}</b>
                <span className="text-[11px] text-gray-400">{account.enabled ? '已启用' : '已停用'}</span>
              </span>
            </label>
          );
        })}
      </div>
    );
  };

  const currentLabel = accountLabelOf(accounts, cookieId);

  return createPortal(
    <div className="modal-overlay-centered">
      <div className="modal-container" style={{ maxWidth: '820px', width: '94vw', maxHeight: '90vh' }}>
        <div className="modal-header flex w-full items-start justify-between">
          <div>
            <h3 className="text-xl font-extrabold text-gray-900">FAQ 搬运</h3>
            <p className="mt-1 text-sm text-gray-500">当前账号 · {currentLabel} · 同题条目不覆盖，只补目标没有的问法</p>
          </div>
          <button type="button" onClick={onClose} className="rounded-lg p-2 hover:bg-gray-100" title="关闭" aria-label="关闭"><X className="h-5 w-5" /></button>
        </div>

        <div className="modal-body space-y-4">
          <div className="grid grid-cols-2 gap-1 rounded-2xl bg-gray-100 p-1" role="tablist" aria-label="搬运方向">
            {([
              ['distribute', '复制到其他账号', <Upload key="d" className="h-4 w-4" />],
              ['import', '从其他账号导入', <Download key="i" className="h-4 w-4" />],
            ] as Array<[FaqTransferTab, string, React.ReactNode]>).map(([value, label, icon]) => (
              <button
                key={value}
                type="button"
                role="tab"
                aria-selected={tab === value}
                onClick={() => { setTab(value); setNotice(null); }}
                className={`flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-bold transition-colors ${
                  tab === value ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-500 hover:text-gray-800'
                }`}
              >
                {icon}
                {label}
              </button>
            ))}
          </div>

          {notice && (
            <InlineNotice tone={notice.tone}>
              <div className="space-y-0.5">{notice.lines.map((line, index) => <div key={index}>{line}</div>)}</div>
            </InlineNotice>
          )}

          {tab === 'distribute' ? (
            <>
              <div className="rounded-2xl bg-gray-50 px-4 py-3 text-sm text-gray-700">
                <b>已选 {selectedEntries.length} 条问答</b>
                {selectedEntries.length === 0 && <span className="ml-1 text-gray-500">——先在列表里勾选要复制的条目</span>}
                {selectedWithoutAnswer > 0 && <span className="ml-1 text-amber-700">（其中 {selectedWithoutAnswer} 条答案为空，只能复制为草稿）</span>}
              </div>
              <p className="text-xs font-bold text-gray-600">复制到这些账号：</p>
              {renderAccountList()}
            </>
          ) : (
            <>
              <p className="text-xs font-bold text-gray-600">从哪个账号导入：</p>
              {renderAccountList()}
              {sourceId && (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <p className="text-xs font-bold text-gray-600">「{accountLabelOf(accounts, sourceId)}」的问答（{sourceEntries.length} 条）：</p>
                    {sourceEntries.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setSourceSelected(sourceSelected.length === sourceEntries.length ? [] : sourceEntries.map((entry) => entry.id))}
                        className="text-xs font-bold text-gray-700 hover:underline"
                      >
                        {sourceSelected.length === sourceEntries.length ? '清空' : '全选'}
                      </button>
                    )}
                  </div>
                  {sourceLoading ? (
                    <div className="flex items-center justify-center gap-2 py-6 text-sm text-gray-500"><Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />加载条目...</div>
                  ) : sourceEntries.length === 0 ? (
                    <p className="py-6 text-center text-sm text-gray-500">该账号没有问答条目</p>
                  ) : (
                    <ul className="max-h-64 space-y-1 overflow-y-auto">
                      {sourceEntries.map((entry) => {
                        const answered = hasNonEmptyAnswer(entry.answers);
                        return (
                          <li key={entry.id}>
                            <label className="flex cursor-pointer items-center gap-3 rounded-xl border border-gray-200 px-3 py-2 hover:border-gray-300">
                              <input
                                type="checkbox"
                                aria-label={`导入条目 ${entry.question}`}
                                checked={sourceSelected.includes(entry.id)}
                                onChange={() => toggleSourceEntry(entry.id)}
                                className="h-4 w-4 shrink-0 accent-gray-900"
                              />
                              <span className="min-w-0 flex-1">
                                <span className="block truncate text-sm text-gray-900">{entry.question}</span>
                                <span className="text-[11px] text-gray-400">
                                  {STATUS_LABEL[entry.status] || entry.status} · {answered ? `${Object.keys(entry.answers || {}).length} 个阶段有答案` : '答案为空'} · 命中 {entry.hit_count ?? 0}
                                </span>
                              </span>
                            </label>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              )}
            </>
          )}
        </div>

        <div className="modal-footer flex flex-col gap-3 border-t border-gray-100 px-6 py-4 sm:flex-row sm:items-center sm:justify-between">
          {tab === 'distribute' ? (
            <>
              <label className={`flex w-fit items-center gap-1.5 text-xs font-bold ${copyPublishable ? 'cursor-pointer text-gray-700' : 'cursor-not-allowed text-gray-300'}`}>
                <input
                  type="checkbox"
                  aria-label="复制后直接发布"
                  checked={publishAfterCopy}
                  disabled={!copyPublishable}
                  onChange={(event) => setPublishAfterCopy(event.target.checked)}
                  className="h-3.5 w-3.5 shrink-0 accent-gray-900"
                />
                复制后直接发布
                {selectedWithoutAnswer > 0
                  ? <span className="font-bold text-amber-700">已选条目里有 {selectedWithoutAnswer} 条答案为空，先补答案才能直接发布</span>
                  : <span className="font-normal text-gray-400">目标账号 60 秒内开始直答</span>}
              </label>
              <button
                type="button"
                onClick={() => { void runDistribute(); }}
                disabled={working || selectedEntries.length === 0 || targetIds.length === 0}
                className="ios-btn-primary shrink-0 rounded-2xl px-5 py-3 text-sm font-bold disabled:opacity-40"
              >
                {working ? '复制中…' : `${publishAfterCopy ? '复制并发布' : '复制'}到 ${targetIds.length} 个账号`}
              </button>
            </>
          ) : (
            <>
              <label className={`flex w-fit items-center gap-1.5 text-xs font-bold ${importPublishable ? 'cursor-pointer text-gray-700' : 'cursor-not-allowed text-gray-300'}`}>
                <input
                  type="checkbox"
                  aria-label="导入后直接发布"
                  checked={publishAfterImport}
                  disabled={!importPublishable}
                  onChange={(event) => setPublishAfterImport(event.target.checked)}
                  className="h-3.5 w-3.5 shrink-0 accent-gray-900"
                />
                导入后直接发布
                {importWithoutAnswer > 0
                  ? <span className="font-bold text-amber-700">已选条目里有 {importWithoutAnswer} 条答案为空，先补答案才能直接发布</span>
                  : <span className="font-normal text-gray-400">当前账号 60 秒内开始直答</span>}
              </label>
              <button
                type="button"
                onClick={() => { void runImport(); }}
                disabled={working || !sourceId || sourceSelected.length === 0}
                className="ios-btn-primary shrink-0 rounded-2xl px-5 py-3 text-sm font-bold disabled:opacity-40"
              >
                {working ? '导入中…' : `${publishAfterImport ? '导入并发布' : '导入'} ${sourceSelected.length} 条`}
              </button>
            </>
          )}
        </div>
      </div>
    </div>,
    document.body
  );
};

export default FaqTransferModal;
