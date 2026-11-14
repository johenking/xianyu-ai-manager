import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Banknote,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ClipboardCopy,
  Loader2,
  ReceiptText,
  RefreshCw,
  Settings2,
  Users,
} from 'lucide-react';

import {
  confirmSettlementMonthly,
  getSettlementBootstrap,
  getSettlementMonthlyWorkspace,
  previewSettlementMonthly,
  verifyToken,
} from '../../services/api';
import { ApiRequestError, get } from '../../services/request';
import type {
  SettlementAccount,
  SettlementBootstrapResponse,
  SettlementExclusionInput,
  SettlementMonthlyConfirmRequest,
  SettlementMonthlyConfirmResponse,
  SettlementMonthlyPeriod,
  SettlementMonthlyPreviewRequest,
  SettlementMonthlyPreviewResponse,
  SettlementMonthlyWorkspaceResponse,
  SettlementMonthlyWorkspaceRow,
} from '../../types';
import { PANEL_CLASS } from '../ui/dashboardParts';
import { confirmDialog } from '../ui/ConfirmDialog';
import { SettlementModal as Modal } from '../ui/SettlementModal';
import { pushToast } from '../ui/Toast';
import { AccountAvatar } from '../ui/AccountVisuals';
import SettlementDashboard from './SettlementDashboard';
import { MonthlyCloudDrafts, draftData } from './MonthlyCloudDrafts';
import MonthlyCloudNotice from './MonthlyCloudNotice';
import './MonthlyAccountCards.css';

const FIELD_CLASS = 'settlement-field min-h-11 w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm font-medium text-gray-800 outline-none transition-colors focus:border-gray-900 disabled:bg-gray-100 disabled:text-gray-400';
const SECONDARY_BUTTON = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-gray-200 bg-white px-4 text-sm font-bold text-gray-700 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50';
const PRIMARY_BUTTON = 'ios-btn-primary inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-4 text-sm font-bold disabled:cursor-not-allowed disabled:opacity-50';

const currency = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export const monthlyMoneyLabel = (cents: number | null | undefined): string => {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents)) return '待核对';
  return `¥${currency.format(cents / 100)}`;
};

const parseYuanToCents = (value: string): number | null => {
  const match = value.trim().match(/^(\d+)(?:\.(\d{0,2}))?$/);
  if (!match) return null;
  try {
    const whole = BigInt(match[1]);
    const fraction = BigInt(((match[2] || '') + '00').slice(0, 2));
    const result = whole * 100n + fraction;
    return result <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(result) : null;
  } catch {
    return null;
  }
};

const centsToYuanInput = (cents: number | null | undefined): string => {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents) || cents < 0) return '';
  return `${Math.floor(cents / 100)}.${String(cents % 100).padStart(2, '0')}`;
};

const compactDate = (value: string): string => {
  const match = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  return match ? `${match[1]}/${match[2]}/${match[3]}` : value;
};

/** Monthly period_end is inclusive. Do not reuse the legacy exclusive-end formatter. */
export const monthlyPeriodLabel = (period: Pick<SettlementMonthlyPeriod, 'period_start' | 'period_end'>): string =>
  `${compactDate(period.period_start)} — ${compactDate(period.period_end)}`;

const previousDay = (value: string): string => {
  const match = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) return value;
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]) - 1));
  return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`;
};

const makeIdempotencyKey = (periodStart: string, accountId: string): string => {
  const random = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `monthly-${periodStart.replaceAll('-', '')}-${accountId}-${random}`;
};

type RowEdit = {
  cumulative: string;
  baselineOverride: string;
  exclusionMode: SettlementExclusionInput['mode'];
  manualAmount: string;
  manualNote: string;
  itemIds: string[];
  orderIds: string[];
  dirty: boolean;
  review: SettlementMonthlyPreviewResponse | null;
  reviewError: string;
};

type ReviewStatus = 'ready' | 'preview_only' | 'review_failed' | 'confirming' | 'confirmed' | 'confirm_failed' | 'confirm_unknown';

type ReviewItem = {
  accountId: string;
  accountName: string;
  request: SettlementMonthlyPreviewRequest | null;
  response: SettlementMonthlyPreviewResponse | null;
  idempotencyKey: string | null;
  status: ReviewStatus;
  error: string;
  confirmResponse?: SettlementMonthlyConfirmResponse;
};

type PersistedRowEdit = Pick<RowEdit,
  'cumulative' | 'baselineOverride' | 'exclusionMode' | 'manualAmount' | 'manualNote' | 'itemIds' | 'orderIds' | 'dirty'>;

type PersistedPendingConfirm = {
  accountId: string;
  accountName: string;
  payload: SettlementMonthlyConfirmRequest;
  response: SettlementMonthlyPreviewResponse;
};

const MONTHLY_STORAGE_VERSION = 1;

const monthlyEditsStorageKey = (userId: number, periodStart: string): string =>
  `settlement:monthly-edits:v${MONTHLY_STORAGE_VERSION}:${userId}:${periodStart}`;

const monthlyPendingStorageKey = (userId: number): string =>
  `settlement:monthly-confirm:v${MONTHLY_STORAGE_VERSION}:${userId}`;

const readMonthlyEdits = (userId: number, periodStart: string): Record<string, PersistedRowEdit> => {
  try {
    const raw = localStorage.getItem(monthlyEditsStorageKey(userId, periodStart))
      ?? sessionStorage.getItem(monthlyEditsStorageKey(userId, periodStart));
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, PersistedRowEdit>;
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
};

const persistMonthlyEdits = (userId: number, periodStart: string, edits: Record<string, RowEdit>) => {
  try {
    const payload = Object.fromEntries(Object.entries(edits).map(([accountId, edit]) => [accountId, {
      cumulative: edit.cumulative,
      baselineOverride: edit.baselineOverride,
      exclusionMode: edit.exclusionMode,
      manualAmount: edit.manualAmount,
      manualNote: edit.manualNote,
      itemIds: edit.itemIds,
      orderIds: edit.orderIds,
      dirty: edit.dirty,
    } satisfies PersistedRowEdit]));
    localStorage.setItem(monthlyEditsStorageKey(userId, periodStart), JSON.stringify(payload));
  } catch {
    // Best effort. Confirmation itself is separately protected by the pending-confirm store.
  }
};

const readPendingConfirms = (userId: number): PersistedPendingConfirm[] => {
  try {
    const raw = localStorage.getItem(monthlyPendingStorageKey(userId))
      ?? sessionStorage.getItem(monthlyPendingStorageKey(userId));
    if (!raw) return [];
    const parsed = JSON.parse(raw) as { version?: number; user_id?: number; items?: PersistedPendingConfirm[] };
    if (parsed.version !== MONTHLY_STORAGE_VERSION || parsed.user_id !== userId || !Array.isArray(parsed.items)) return [];
    return parsed.items.filter((item) => Boolean(
      item?.accountId
      && item?.accountName
      && item?.payload?.account_id === item.accountId
      && item?.payload?.confirmation_token
      && item?.payload?.idempotency_key
      && item?.response?.confirmation_token === item.payload.confirmation_token,
    ));
  } catch {
    return [];
  }
};

const writePendingConfirms = (userId: number, items: PersistedPendingConfirm[]) => {
  try {
    if (!items.length) {
      localStorage.removeItem(monthlyPendingStorageKey(userId));
      return;
    }
    localStorage.setItem(monthlyPendingStorageKey(userId), JSON.stringify({
      version: MONTHLY_STORAGE_VERSION,
      user_id: userId,
      items,
    }));
  } catch {
    // Caller treats a failed persistence attempt as a blocker before sending.
  }
};

const persistPendingConfirm = (userId: number, item: ReviewItem, payload: SettlementMonthlyConfirmRequest): boolean => {
  if (!item.response) return false;
  try {
    const current = readPendingConfirms(userId).filter((entry) => entry.accountId !== item.accountId || entry.payload.period_start !== payload.period_start);
    const next = [...current, { accountId: item.accountId, accountName: item.accountName, payload, response: item.response }];
    localStorage.setItem(monthlyPendingStorageKey(userId), JSON.stringify({ version: MONTHLY_STORAGE_VERSION, user_id: userId, items: next }));
    return true;
  } catch {
    return false;
  }
};

const clearPendingConfirm = (userId: number, accountId: string, periodStart: string): number => {
  const remaining = readPendingConfirms(userId).filter((entry) => entry.accountId !== accountId || entry.payload.period_start !== periodStart);
  writePendingConfirms(userId, remaining);
  return remaining.length;
};

const reviewItemFromPending = (pending: PersistedPendingConfirm): ReviewItem => {
  const { confirmation_token: _token, idempotency_key, ...request } = pending.payload;
  return {
    accountId: pending.accountId,
    accountName: pending.accountName,
    request,
    response: pending.response,
    idempotencyKey: idempotency_key,
    status: 'confirm_unknown',
    error: '检测到上次结果不明确的确认请求。已恢复原核对结果、原确认令牌和同一幂等键，可安全重试，不会重新生成请求。',
  };
};

export type MonthlyReceiveMoneyTarget = {
  partnerKey: string;
  partnerName: string;
  defaultAmountCents: number;
  currentDueCents: number;
  oldDebtCents: number;
};

export interface MonthlyWorkspaceProps {
  refreshNonce?: number;
  pendingReceipts?: MonthlyReceiveMoneyTarget[];
  onOpenRules: () => void;
  onReceiveMoney: (target: MonthlyReceiveMoneyTarget) => void;
}

const initialEdit = (row: SettlementMonthlyWorkspaceRow): RowEdit => ({
  cumulative: row.bill?.monthly ? centsToYuanInput(row.bill.monthly.polish_cumulative_cents) : '',
  baselineOverride: '',
  exclusionMode: 'auto',
  manualAmount: '',
  manualNote: '',
  itemIds: [],
  orderIds: [],
  dirty: false,
  review: null,
  reviewError: '',
});

const rowBlockerMessage = (row: SettlementMonthlyWorkspaceRow): string => {
  const direct = row.blockers?.[0]?.message;
  if (direct) return direct;
  const transition = row.transition?.blocker;
  if (typeof transition === 'string') return transition;
  return transition?.message || '';
};

const buildExclusion = (edit: RowEdit): { exclusion: SettlementExclusionInput | null; error: string } => {
  if (edit.exclusionMode === 'manual') {
    const amount = parseYuanToCents(edit.manualAmount);
    if (amount == null || amount < 0) return { exclusion: null, error: '手工无关收入请输入不小于 0、最多两位小数的金额' };
    if (amount > 0 && !edit.manualNote.trim()) return { exclusion: null, error: '手工无关收入大于 0 时请填写备注' };
    return { exclusion: { mode: 'manual', manual_amount_cents: amount, manual_note: edit.manualNote.trim() }, error: '' };
  }
  if (edit.exclusionMode === 'none') return { exclusion: { mode: 'none' }, error: '' };
  return {
    exclusion: {
      mode: 'auto',
      item_ids: Array.from(new Set(edit.itemIds)),
      order_ids: Array.from(new Set(edit.orderIds)),
    },
    error: '',
  };
};

export const buildMonthlyPreviewRequest = (
  row: SettlementMonthlyWorkspaceRow,
  period: SettlementMonthlyPeriod,
  edit: RowEdit,
): { request: SettlementMonthlyPreviewRequest | null; error: string } => {
  const cumulative = parseYuanToCents(edit.cumulative);
  if (cumulative == null || cumulative < 0) {
    return { request: null, error: '请填写闲鱼本月累计擦亮费；确认为 0 也要输入 0' };
  }

  let baselineOverride: number | null = null;
  let effectiveBaseline = row.polish.baseline_cents;
  if (row.polish.needs_override) {
    baselineOverride = parseYuanToCents(edit.baselineOverride);
    if (baselineOverride == null || baselineOverride < 0) {
      return { request: null, error: `缺少可信上期累计，请补录截至 ${previousDay(period.period_start)} 的本月累计擦亮费` };
    }
    effectiveBaseline = baselineOverride;
  }
  if (effectiveBaseline == null) {
    return { request: null, error: '缺少可信擦亮费基准，不能按 0 继续' };
  }
  if (cumulative < effectiveBaseline) {
    return { request: null, error: `本月累计不能小于基准 ${monthlyMoneyLabel(effectiveBaseline)}` };
  }

  const exclusion = buildExclusion(edit);
  if (!exclusion.exclusion) return { request: null, error: exclusion.error };

  return {
    request: {
      account_id: row.account.account_id,
      period_start: period.period_start,
      cutoff_date: period.cutoff_date,
      polish_cumulative_cents: cumulative,
      baseline_override_cents: baselineOverride,
      exclusion: exclusion.exclusion,
    },
    error: '',
  };
};

/** Presentation only: amounts remain server-owned; a local fee difference is labelled explicitly. */
const accountSummary = (row: SettlementMonthlyWorkspaceRow, edit: RowEdit, period: SettlementMonthlyPeriod) => {
  const confirmed = row.bill?.status === 'confirmed';
  const preview = edit.review?.preview;
  const baseline = confirmed ? row.bill?.monthly?.polish_baseline_cents
    : preview?.polish.baseline_cents ?? (row.polish.needs_override ? parseYuanToCents(edit.baselineOverride) : row.polish.baseline_cents);
  const cumulative = confirmed ? row.bill?.monthly?.polish_cumulative_cents
    : preview?.polish.cumulative_cents ?? parseYuanToCents(edit.cumulative);
  const enteredFee = cumulative != null && baseline != null && cumulative >= baseline ? cumulative - baseline : null;
  const periodFee = confirmed ? row.bill?.monthly?.polish_fee_cents ?? row.bill?.polish_fee_cents
    : preview?.polish.fee_cents ?? enteredFee;
  const customExclusion = edit.exclusionMode === 'manual' || (edit.exclusionMode === 'auto' && (edit.itemIds.length > 0 || edit.orderIds.length > 0));
  const exclusion = confirmed ? row.bill?.exclusion_cents
    : preview ? preview.exclusion_cents : customExclusion ? null : row.preview?.exclusion_cents;
  const built = buildMonthlyPreviewRequest(row, period, edit);
  const status = confirmed
    ? row.bill?.outstanding_cents === 0 ? '已收齐' : (row.bill?.received_cents || 0) > 0 ? '部分收款' : '已确认，未收'
    : edit.reviewError ? '核对未通过'
      : row.polish.needs_override && parseYuanToCents(edit.baselineOverride) == null ? '待补基准'
        : !edit.cumulative.trim() ? '待填累计'
          : !built.request ? '信息待检查'
            : preview ? !preview.can_confirm && period.can_confirm ? '核对待处理' : period.can_confirm ? '已核对，待确认' : '已预览'
              : '待核对';
  const attention = !confirmed && (Boolean(edit.reviewError) || !built.request || Boolean(preview && !preview.can_confirm && period.can_confirm));
  return {
    confirmed, baseline, cumulative, periodFee, exclusion, status, attention,
    feeEnteredOnly: !confirmed && !preview && periodFee != null,
    exclusionPending: !confirmed && !preview && customExclusion,
    gross: confirmed ? row.bill?.gross_revenue_cents : preview ? preview.gross_revenue_cents : row.preview?.gross_revenue_cents,
    owner: confirmed ? row.bill?.owner_share_cents : preview?.owner_share_cents,
  };
};

const exclusionCaption = (edit: RowEdit): string => {
  if (edit.exclusionMode === 'manual') return `手工汇总 · ${monthlyMoneyLabel(parseYuanToCents(edit.manualAmount))}`;
  if (edit.exclusionMode === 'none') return '仅固定规则';
  if (edit.itemIds.length || edit.orderIds.length) return `另选 ${edit.itemIds.length} 个商品 · ${edit.orderIds.length} 笔订单`;
  return '沿用固定规则';
};

const AccountSummaryChip: React.FC<{
  row: SettlementMonthlyWorkspaceRow;
  period: SettlementMonthlyPeriod;
  edit: RowEdit;
  avatarUrl?: string;
  disabled: boolean;
  onOpen: (trigger: HTMLButtonElement) => void;
}> = ({ row, period, edit, avatarUrl, disabled, onOpen }) => {
  const summary = accountSummary(row, edit, period);
  const descriptionId = useId();
  return (
    <button type="button" className="monthly-account-chip" disabled={disabled}
      aria-label={`${summary.confirmed ? '查看' : '编辑'} ${row.account.account_name} 结算`}
      aria-describedby={descriptionId}
      title={`${row.account.account_name} · 本期营收 ${monthlyMoneyLabel(summary.gross)} · ${summary.status}`}
      aria-haspopup="dialog" onClick={(event) => onOpen(event.currentTarget)}>
      <AccountAvatar src={avatarUrl} label={row.account.account_name} className="monthly-chip-avatar" />
      <span className="monthly-chip-copy">
        <span className="monthly-chip-name">{row.account.account_name}</span>
        <strong className="monthly-chip-revenue">{monthlyMoneyLabel(summary.gross)}</strong>
      </span>
      <span id={descriptionId} className="sr-only">本期营收 {monthlyMoneyLabel(summary.gross)}，{summary.status}，点击打开账号详情</span>
    </button>
  );
};

/** Edits live in the workspace (and its existing per-user/per-period store), not a second modal draft. */
const AccountEditor: React.FC<{
  row: SettlementMonthlyWorkspaceRow;
  period: SettlementMonthlyPeriod;
  edit: RowEdit;
  busy: boolean;
  onChange: (patch: Partial<RowEdit>) => void;
  onReview: () => void;
  onClose: () => void;
  cloudNotice?: React.ReactNode;
}> = ({ row, period, edit, busy, onChange, onReview, onClose, cloudNotice }) => {
  const [adjustmentsOpen, setAdjustmentsOpen] = useState(false);
  const adjustmentsId = useId();
  const summary = accountSummary(row, edit, period);
  const error = edit.reviewError;
  const serverNotes = edit.review ? edit.review.preview.blockers.map((entry) => entry.message)
    : [rowBlockerMessage(row), ...(row.preview?.blockers || []).map((entry) => entry.message)].filter(Boolean);
  const name = row.account.account_name;
  const close = () => { if (!busy) onClose(); };
  return (
    <Modal title={summary.confirmed ? `${name} · 结算详情` : `${name} · 编辑结算`}
      subtitle={`${monthlyPeriodLabel(period)} · 合作人 ${row.bill?.partner || edit.review?.preview.partner || row.preview?.partner || '待配置'}`}
      onClose={close} maxWidth="max-w-3xl"
      footer={<div className="monthly-editor-footer">
        <span className="text-xs leading-5 text-gray-500">{summary.confirmed ? '已确认金额只读；收款仍在合作人卡片登记。' : '填写会自动保存到云端，请留意同步状态；保存不会确认账单或登记收款。'}</span>
        <div className="flex shrink-0 gap-2">
          <button type="button" disabled={busy} onClick={close} className={SECONDARY_BUTTON}>{summary.confirmed ? '关闭详情' : '保留并关闭'}</button>
          {!summary.confirmed && <button type="button" aria-label={`核对 ${name}`} disabled={busy} onClick={onReview} className={PRIMARY_BUTTON}>{busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ReceiptText className="h-4 w-4" />}{period.can_confirm ? '核对本账号' : '预览本账号'}</button>}
        </div>
      </div>}>
      <div className="monthly-account-editor space-y-5" aria-busy={busy}>
        {!summary.confirmed && cloudNotice}
        <div className="monthly-editor-overview">
          <div><span className="monthly-metric-label">本期营收</span><strong>{monthlyMoneyLabel(summary.gross)}</strong></div>
          <div><span className="monthly-metric-label">不参与分成</span><strong>{monthlyMoneyLabel(summary.exclusion)}</strong></div>
          <div><span className="monthly-metric-label">{summary.confirmed ? '本期已确认应收' : '预览应收 · 未确认'}</span><strong>{monthlyMoneyLabel(summary.owner)}</strong></div>
        </div>

        {summary.confirmed ? (
          <section className="space-y-4" aria-label="已确认结算记录">
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
              {([['上期累计基准', summary.baseline], ['本月累计擦亮费', summary.cumulative], ['本期擦亮差额', summary.periodFee], ['本期已收', row.bill?.received_cents], ['本期未收', row.bill?.outstanding_cents]] as const).map(([label, cents]) => <div key={label}><span className="monthly-metric-label">{label}</span><strong className="text-sm text-gray-900">{monthlyMoneyLabel(cents)}</strong></div>)}
            </div>
            <p className="rounded-xl bg-emerald-50 p-3 text-xs leading-5 text-emerald-800">账单 #{row.bill?.id} · {summary.status}。此处展示确认时的金额，不使用今天的规则重算历史。</p>
          </section>
        ) : (
          <>
            <fieldset disabled={busy} className="min-w-0 space-y-4">
              <legend className="mb-3 text-sm font-extrabold text-gray-900">擦亮费用</legend>
              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  {row.polish.needs_override ? <label><span className="mb-2 block text-xs font-bold text-gray-600">上期累计基准（元）</span><input aria-label={`${name} 上期累计基准`} value={edit.baselineOverride} onChange={(event) => onChange({ baselineOverride: event.target.value })} inputMode="decimal" className={FIELD_CLASS} placeholder="首次缺基准时补录" /><span className="mt-1.5 block text-[11px] leading-5 text-amber-700">截至 {compactDate(previousDay(period.period_start))} 的本月累计；未知不能按 0。</span></label>
                    : <div className="rounded-xl bg-gray-50 px-4 py-3"><span className="monthly-metric-label">上期累计基准 · 自动带入</span><strong className="text-base text-gray-900">{monthlyMoneyLabel(summary.baseline)}</strong><span className="mt-1.5 block text-[11px] leading-5 text-gray-500">{row.polish.baseline_status === 'month_start' ? '月初基准为 0，不使用上月累计。' : `截至 ${compactDate(previousDay(period.period_start))}，来自已确认记录。`}</span></div>}
                </div>
                <label><span className="mb-2 block text-xs font-bold text-gray-600">本月累计擦亮费（元）</span><input aria-label={`${name} 本月累计擦亮费`} value={edit.cumulative} onChange={(event) => onChange({ cumulative: event.target.value })} inputMode="decimal" className={FIELD_CLASS} placeholder="填写闲鱼月账单累计" /><span className="mt-1.5 block text-[11px] leading-5 text-gray-500">填写截至 {compactDate(period.cutoff_date)} 的月累计，确认为 0 也要输入 0。</span></label>
              </div>
              <div className="monthly-fee-equation"><span>本期擦亮费 = 本月累计 − 上期累计</span><strong>{monthlyMoneyLabel(summary.periodFee)}</strong></div>
              {!period.can_confirm && <p className="text-xs leading-5 text-blue-700">本期尚未结束，只能预览；到期后再核对截至期末的累计并确认。</p>}
            </fieldset>

            <section className="monthly-editor-adjustments overflow-hidden rounded-xl border border-gray-200">
              <button type="button" aria-label="调整无关收入" aria-expanded={adjustmentsOpen} aria-controls={adjustmentsId} disabled={busy}
                onClick={() => setAdjustmentsOpen((value) => !value)} className="monthly-adjustments-toggle">
                <span><span className="block text-sm font-bold text-gray-800">调整无关收入</span><span className="mt-1 block text-xs text-gray-500">{exclusionCaption(edit)}</span></span>
                <ChevronDown aria-hidden="true" className={`h-4 w-4 shrink-0 transition-transform ${adjustmentsOpen ? 'rotate-180' : ''}`} />
              </button>
              <div id={adjustmentsId} hidden={!adjustmentsOpen} className="border-t border-gray-100 p-4">
                {adjustmentsOpen && <fieldset disabled={busy} className="min-w-0 space-y-4">
                  <label className="block"><span className="mb-2 block text-xs font-bold text-gray-600">处理方式</span><select aria-label={`${name} 无关收入方式`} value={edit.exclusionMode} onChange={(event) => onChange({ exclusionMode: event.target.value as SettlementExclusionInput['mode'] })} className={FIELD_CLASS}><option value="auto">固定规则 + 本期选择</option><option value="manual">手工汇总替代</option><option value="none">仅固定规则</option></select></label>
                  {edit.exclusionMode === 'manual' ? <>
                    <div className="grid gap-3 sm:grid-cols-2"><label><span className="mb-2 block text-xs font-bold text-gray-600">手工无关收入（元）</span><input aria-label={`${name} 手工无关收入`} value={edit.manualAmount} onChange={(event) => onChange({ manualAmount: event.target.value })} inputMode="decimal" className={FIELD_CLASS} placeholder="0.00" /></label><label><span className="mb-2 block text-xs font-bold text-gray-600">核对备注</span><input aria-label={`${name} 无关收入备注`} value={edit.manualNote} onChange={(event) => onChange({ manualNote: event.target.value })} className={FIELD_CLASS} placeholder="金额大于 0 时必填" /></label></div>
                    <p className="text-xs leading-5 text-gray-500">此金额替代全部无关收入，不再叠加固定规则或已勾选项。</p>
                  </> : edit.exclusionMode === 'auto' ? <>
                    <p className="text-xs leading-5 text-gray-500">这里只选本期额外排除项；固定规则继续生效，商品和订单重复覆盖只扣一次。</p>
                    {row.preview ? <div className="grid gap-4 sm:grid-cols-2">
                      <div><h4 className="mb-2 text-xs font-bold text-gray-600">额外排除商品 · 已选 {edit.itemIds.length}</h4><div className="monthly-selection-list">{row.preview.selectable_items.length === 0 ? <p className="p-3 text-xs text-gray-500">本期无额外商品可选</p> : row.preview.selectable_items.map((item) => <label key={item.item_id} className="monthly-selection-option"><input type="checkbox" aria-label={`排除商品 ${item.item_title || item.item_id}`} checked={edit.itemIds.includes(item.item_id)} onChange={() => onChange({ itemIds: edit.itemIds.includes(item.item_id) ? edit.itemIds.filter((id) => id !== item.item_id) : [...edit.itemIds, item.item_id] })} /><span><span className="block break-words font-medium">{item.item_title || item.item_id}</span><span className="mt-1 block text-[11px] text-gray-500">{item.order_count} 笔订单</span></span><span className="monthly-selection-amount">{monthlyMoneyLabel(item.amount_cents)}</span></label>)}</div></div>
                      <div><h4 className="mb-2 text-xs font-bold text-gray-600">额外排除订单 · 已选 {edit.orderIds.length}</h4><div className="monthly-selection-list">{row.preview.selectable_orders.length === 0 ? <p className="p-3 text-xs text-gray-500">本期无额外订单可选</p> : row.preview.selectable_orders.map((order) => <label key={order.order_id} className="monthly-selection-option"><input type="checkbox" aria-label={`排除订单 ${order.order_id}`} checked={edit.orderIds.includes(order.order_id)} onChange={() => onChange({ orderIds: edit.orderIds.includes(order.order_id) ? edit.orderIds.filter((id) => id !== order.order_id) : [...edit.orderIds, order.order_id] })} /><span><span className="block break-words font-medium">{order.item_title || '未命名商品'}</span><span className="mt-1 block break-all text-[11px] text-gray-500">订单 {order.order_id}</span></span><span className="monthly-selection-amount">{monthlyMoneyLabel(order.amount_cents)}</span></label>)}</div></div>
                    </div> : <p className="text-xs text-amber-700">本期候选未加载，请关闭后刷新工作台再选择。</p>}
                  </> : <p className="text-xs leading-5 text-gray-500">本期仅使用已生效的固定排除规则，不追加本期选择。</p>}
                </fieldset>}
              </div>
            </section>
            {error && <p role="alert" className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-800">{error}</p>}
            {serverNotes.length > 0 && <div className="rounded-xl bg-gray-50 p-3 text-xs leading-5 text-gray-600"><div className="mb-1 font-bold">{edit.dirty ? '上次读取的待办（修改后请重新核对）' : '当前核对提示'}</div>{Array.from(new Set(serverNotes)).map((note) => <p key={note}>{note}</p>)}</div>}
          </>
        )}
      </div>
    </Modal>
  );
};

const ReviewSheet: React.FC<{
  period: SettlementMonthlyPeriod;
  items: ReviewItem[];
  onItemsChange: (items: ReviewItem[]) => void;
  onPersistPending: (item: ReviewItem, payload: SettlementMonthlyConfirmRequest) => Promise<void>;
  onClearPending: (accountId: string, periodStart: string) => void;
  onConfirmed: () => void;
  onClose: () => void;
}> = ({ period, items, onItemsChange, onPersistPending, onClearPending, onConfirmed, onClose }) => {
  const itemsRef = useRef(items);
  const [busy, setBusy] = useState(false);
  useEffect(() => { itemsRef.current = items; }, [items]);

  const replace = (accountId: string, update: (item: ReviewItem) => ReviewItem) => {
    const next = itemsRef.current.map((item) => item.accountId === accountId ? update(item) : item);
    itemsRef.current = next;
    onItemsChange(next);
  };

  const submitItem = async (item: ReviewItem) => {
    if (!item.request || !item.response?.confirmation_token || !item.idempotencyKey) return;
    const payload: SettlementMonthlyConfirmRequest = {
      ...item.request,
      confirmation_token: item.response.confirmation_token,
      idempotency_key: item.idempotencyKey,
    };
    try {
      await onPersistPending(item, payload);
    } catch (reason) {
      replace(item.accountId, (entry) => ({
        ...entry,
        status: 'confirm_failed',
        error: reason instanceof Error ? reason.message : '无法保存本次确认的安全重试信息，请刷新登录状态后再试。',
      }));
      return false;
    }
    replace(item.accountId, (entry) => ({ ...entry, status: 'confirming', error: '' }));
    try {
      const result = await confirmSettlementMonthly(payload);
      onClearPending(item.accountId, payload.period_start);
      replace(item.accountId, (entry) => ({ ...entry, status: 'confirmed', confirmResponse: result, error: '' }));
      return true;
    } catch (reason) {
      const explicit = reason instanceof ApiRequestError
        && [400, 404, 409, 422].includes(reason.status)
        && Boolean(reason.code);
      if (explicit) onClearPending(item.accountId, payload.period_start);
      replace(item.accountId, (entry) => ({
        ...entry,
        status: explicit ? 'confirm_failed' : 'confirm_unknown',
        error: explicit
          ? `${reason.message}。这张未确认，请重新核对后再处理。`
          : `${reason instanceof Error ? reason.message : '确认响应丢失'}。结果暂不明确，可用同一请求安全重试。`,
      }));
      return false;
    }
  };

  const runConfirm = async (retryUnknownOnly = false) => {
    if (busy) return;
    const targets = itemsRef.current.filter((item) => retryUnknownOnly
      ? item.status === 'confirm_unknown'
      : item.status === 'ready');
    if (!targets.length) return;
    setBusy(true);
    let changed = false;
    try {
      for (const item of targets) {
        const success = await submitItem(item);
        changed = changed || Boolean(success);
      }
    } finally {
      setBusy(false);
      if (changed) onConfirmed();
    }
  };

  const readyCount = items.filter((item) => item.status === 'ready').length;
  const unknownCount = items.filter((item) => item.status === 'confirm_unknown').length;
  const confirmedCount = items.filter((item) => item.status === 'confirmed').length;
  const partnerTotals = useMemo(() => {
    const totals = new Map<string, number>();
    items.forEach((item) => {
      const preview = item.response?.preview;
      if (!preview || typeof preview.owner_share_cents !== 'number') return;
      totals.set(preview.partner || '未配置合作人', (totals.get(preview.partner || '未配置合作人') || 0) + preview.owner_share_cents);
    });
    return [...totals.entries()];
  }, [items]);

  const copyReconciliation = async () => {
    const confirmed = itemsRef.current.filter((item) => item.status === 'confirmed' && item.response?.preview);
    if (!confirmed.length) return;
    const lines = confirmed.map((item) => {
      const preview = item.response!.preview;
      return `${preview.partner}｜${item.accountName}｜${monthlyPeriodLabel(period)}｜营收 ${monthlyMoneyLabel(preview.gross_revenue_cents)}｜不参与分成 ${monthlyMoneyLabel(preview.exclusion_cents)}｜本月累计擦亮 ${monthlyMoneyLabel(preview.polish.cumulative_cents)}｜上期累计基准 ${monthlyMoneyLabel(preview.polish.baseline_cents)}｜本期擦亮差额 ${monthlyMoneyLabel(preview.polish.fee_cents)}｜本次你应收 ${monthlyMoneyLabel(preview.owner_share_cents)}`;
    });
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      pushToast('success', '本期对账内容已复制');
    } catch {
      pushToast('error', '复制失败，请检查浏览器剪贴板权限');
    }
  };

  return (
    <Modal
      title="本期核对单"
      subtitle={`${monthlyPeriodLabel(period)} · 核对结果来自服务器；这里只确认账单，不代表已经收到钱。`}
      onClose={() => { if (!busy) onClose(); }}
      maxWidth="max-w-4xl"
      footer={(
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div className="text-xs text-gray-500">已确认 {confirmedCount} · 可确认 {readyCount} · 结果不明 {unknownCount}</div>
          <div className="flex flex-wrap justify-end gap-2">
            <button type="button" disabled={busy} onClick={onClose} className={SECONDARY_BUTTON}>关闭核对单</button>
            {confirmedCount > 0 && <button type="button" disabled={busy} onClick={() => void copyReconciliation()} className={SECONDARY_BUTTON}><ClipboardCopy className="h-4 w-4" />复制对账内容</button>}
            {unknownCount > 0 && <button type="button" disabled={busy} onClick={() => void runConfirm(true)} className={SECONDARY_BUTTON}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}重试结果不明 {unknownCount} 项</button>}
            <button type="button" disabled={busy || readyCount === 0 || !period.can_confirm} onClick={() => void runConfirm(false)} className={PRIMARY_BUTTON}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}
              {period.can_confirm ? `确认以上 ${readyCount} 张账单` : '进行中，仅可预览'}
            </button>
          </div>
        </div>
      )}
    >
      <div className="space-y-3" aria-live="polite">
        {partnerTotals.length > 0 && <div className="grid gap-2 sm:grid-cols-2" aria-label="核对单合作人合计">{partnerTotals.map(([partner, total]) => <div key={partner} className="flex items-center justify-between gap-3 rounded-xl border border-gray-100 bg-gray-50/70 px-4 py-3"><div><div className="text-[11px] text-gray-400">合作人</div><div className="mt-0.5 text-sm font-extrabold text-gray-900">{partner}</div></div><div className="text-right"><div className="text-[11px] text-gray-400">本次你应收合计</div><div className="mt-0.5 text-sm font-extrabold text-gray-950">{monthlyMoneyLabel(total)}</div></div></div>)}</div>}
        {items.map((item) => {
          const preview = item.response?.preview;
          const label = item.status === 'confirmed'
            ? '已确认'
            : item.status === 'confirming'
              ? '确认中'
              : item.status === 'confirm_unknown'
                ? '结果不明'
                : item.status === 'confirm_failed' || item.status === 'review_failed'
                  ? '需重新核对'
                  : item.status === 'preview_only'
                    ? '仅预览'
                    : '待确认';
          return (
            <div key={item.accountId} className={`rounded-[16px] border p-4 ${item.status === 'confirmed' ? 'border-emerald-100 bg-emerald-50/50' : item.error ? 'border-amber-200 bg-amber-50/60' : 'border-gray-100 bg-white'}`}>
              <div className="flex flex-col gap-3">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0"><div className="font-extrabold text-gray-950">{item.accountName}</div><div className="mt-1 text-xs text-gray-400">{preview?.partner ? `合作人 ${preview.partner} · ` : ''}截止 {compactDate(period.cutoff_date)}</div></div>
                  <span className="shrink-0 rounded-lg bg-gray-100 px-2.5 py-1 text-xs font-bold text-gray-700">{label}</span>
                </div>
                {preview ? (
                  <>
                    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                      <div><div className="text-[11px] text-gray-400">本月累计擦亮</div><div className="mt-1 text-sm font-bold text-gray-800">{monthlyMoneyLabel(preview.polish.cumulative_cents)}</div></div>
                      <div><div className="text-[11px] text-gray-400">上期累计基准</div><div className="mt-1 text-sm font-bold text-gray-800">{monthlyMoneyLabel(preview.polish.baseline_cents)}</div></div>
                      <div><div className="text-[11px] text-gray-400">本期擦亮差额</div><div className="mt-1 text-sm font-bold text-gray-800">{monthlyMoneyLabel(preview.polish.fee_cents)}</div></div>
                      <div><div className="text-[11px] text-gray-400">监控台营收</div><div className="mt-1 text-sm font-bold text-gray-800">{monthlyMoneyLabel(preview.gross_revenue_cents)}</div></div>
                      <div><div className="text-[11px] text-gray-400">无关收入</div><div className="mt-1 text-sm font-bold text-gray-800">{monthlyMoneyLabel(preview.exclusion_cents)}</div></div>
                      <div><div className="text-[11px] text-gray-400">我方应收</div><div className="mt-1 text-sm font-extrabold text-gray-950">{monthlyMoneyLabel(preview.owner_share_cents)}</div></div>
                    </div>
                    <details className="monthly-review-breakdown rounded-xl border border-gray-100 bg-gray-50/60">
                      <summary className="settlement-touch flex min-h-11 cursor-pointer list-none items-center justify-between gap-3 px-3 text-xs font-bold text-gray-600">计算明细 <span className="font-medium text-gray-400">查看营收、扣减与分成基数</span></summary>
                      <div className="grid gap-2 border-t border-gray-100 px-3 py-3 text-xs text-gray-600 sm:grid-cols-2">
                        <div>监控台营收 <strong className="text-gray-900">{monthlyMoneyLabel(preview.gross_revenue_cents)}</strong></div>
                        <div>不参与分成 <strong className="text-gray-900">{monthlyMoneyLabel(preview.exclusion_cents)}</strong></div>
                        <div>本期擦亮差额 <strong className="text-gray-900">{monthlyMoneyLabel(preview.polish.fee_cents)}</strong></div>
                        <div>分成基数 <strong className="text-gray-900">{monthlyMoneyLabel(preview.settlement_base_cents)}</strong></div>
                        <div>本次你应收 <strong className="text-gray-900">{monthlyMoneyLabel(preview.owner_share_cents)}</strong></div>
                        <div>合作人分成 <strong className="text-gray-900">{monthlyMoneyLabel(preview.partner_share_cents)}</strong></div>
                      </div>
                    </details>
                    {(preview.blockers.length > 0 || preview.warnings.length > 0) && <div className="space-y-1 text-xs leading-5">{preview.blockers.map((blocker, index) => <div key={`b-${index}`} className="text-amber-700">{blocker.message}</div>)}{preview.warnings.map((warning, index) => <div key={`w-${index}`} className="text-gray-500">{warning.message}</div>)}</div>}
                  </>
                ) : <div className="text-xs text-gray-400">未取得服务器核对结果。</div>}
                {item.error && <div role="alert" className="text-xs font-medium leading-5 text-amber-700">{item.error}</div>}
              </div>
            </div>
          );
        })}
      </div>
    </Modal>
  );
};

const MonthlyWorkspace: React.FC<MonthlyWorkspaceProps> = ({ refreshNonce = 0, pendingReceipts = [], onOpenRules, onReceiveMoney }) => {
  const [workspace, setWorkspace] = useState<SettlementMonthlyWorkspaceResponse | null>(null);
  const [bootstrap, setBootstrap] = useState<SettlementBootstrapResponse | null>(null);
  const [accountAvatars, setAccountAvatars] = useState<Record<string, string>>({});
  const [edits, setEdits] = useState<Record<string, RowEdit>>({});
  const [loading, setLoading] = useState(true);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [editorTarget, setEditorTarget] = useState<{ accountId: string; periodStart: string } | null>(null);
  const reviewBusyRef = useRef(false);
  const editorTriggerRef = useRef<HTMLButtonElement | null>(null);
  const restoreCardFocusRef = useRef(false);
  const [pageError, setPageError] = useState('');
  const [reviewItems, setReviewItems] = useState<ReviewItem[] | null>(null);
  const [storageUserId, setStorageUserId] = useState<number | null>(null);
  const [pendingRecoveryCount, setPendingRecoveryCount] = useState(0);
  const selectedPeriodRef = useRef<string | undefined>(undefined);
  const confirmChangedRef = useRef(false);
  const identityPromiseRef = useRef<Promise<number | null> | null>(null);
  const pendingRestoredRef = useRef(false);
  const storageUserIdRef = useRef<number | null>(null);
  const cloudRef = useRef<MonthlyCloudDrafts | null>(null);
  const loadSequence = useRef(0);
  const [, setCloudVersion] = useState(0);

  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => {
      if (cloudRef.current?.hasPending()) { event.preventDefault(); event.returnValue = ''; }
    };
    const online = () => { void cloudRef.current?.flush(); };
    const hidden = () => { if (document.visibilityState === 'hidden') void cloudRef.current?.flush(); };
    window.addEventListener('beforeunload', beforeUnload);
    window.addEventListener('online', online);
    document.addEventListener('visibilitychange', hidden);
    return () => {
      ++loadSequence.current;
      cloudRef.current?.dispose();
      window.removeEventListener('beforeunload', beforeUnload);
      window.removeEventListener('online', online);
      document.removeEventListener('visibilitychange', hidden);
    };
  }, []);

  useEffect(() => {
    // 头像只作装饰，不加入结算加载门禁；只在当前身份下读一次，不保存账号详情或凭据。
    setAccountAvatars({});
    if (storageUserId == null) return;
    const controller = new AbortController();
    void get<Array<{ id: string; avatar_url?: string }>>('/cookies/details', undefined, controller.signal, 8_000)
      .then((accounts) => {
        if (controller.signal.aborted || !Array.isArray(accounts)) return;
        const entries = accounts.flatMap((account) => {
          if (typeof account.id !== 'string' || typeof account.avatar_url !== 'string') return [];
          try {
            const url = new URL(account.avatar_url);
            if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) return [];
            url.protocol = 'https:';
            return [[account.id, url.href]];
          } catch { return []; }
        });
        setAccountAvatars(Object.fromEntries(entries));
      })
      .catch(() => { /* 请求失败继续用首字头像，不中断填写、核对或收款。 */ });
    return () => controller.abort();
  }, [storageUserId]);

  useEffect(() => {
    // Closing both the editor and its review can remove the review's original trigger.
    // Wait until refreshed cards are enabled before restoring the outer trigger.
    if (!restoreCardFocusRef.current || loading || editorTarget || reviewItems) return;
    restoreCardFocusRef.current = false;
    if (editorTriggerRef.current?.isConnected) editorTriggerRef.current.focus({ preventScroll: true });
  }, [editorTarget, loading, reviewItems]);

  const resolveStorageUserId = useCallback((): Promise<number | null> => {
    if (storageUserIdRef.current != null) return Promise.resolve(storageUserIdRef.current);
    if (!identityPromiseRef.current) {
      identityPromiseRef.current = verifyToken()
        .then((identity) => identity.authenticated ? identity.user_id : null)
        .catch(() => null);
    }
    return identityPromiseRef.current.then((userId) => {
      if (userId != null) {
        storageUserIdRef.current = userId;
        setStorageUserId(userId);
      }
      return userId;
    });
  }, []);

  const loadWorkspace = useCallback(async (periodStart?: string, ownerId?: number | null) => {
    const sequence = ++loadSequence.current;
    const token = localStorage.getItem('auth_token');
    setLoading(true);
    setPageError('');
    try {
      await cloudRef.current?.flush();
      const identity = await verifyToken();
      if (!identity.authenticated || (ownerId != null && identity.user_id !== ownerId)) throw new Error('登录身份已变化，请重新进入结算中心');
      ownerId = identity.user_id;
      const [monthly, base] = await Promise.all([
        getSettlementMonthlyWorkspace(periodStart),
        getSettlementBootstrap(),
      ]);
      if (sequence !== loadSequence.current || localStorage.getItem('auth_token') !== token) return;
      const persisted = readMonthlyEdits(ownerId, monthly.period.period_start);
      const initial = Object.fromEntries(monthly.rows.filter(row => !row.bill).map(row => [row.account.account_id, draftData(initialEdit(row))]));
      const cloud = new MonthlyCloudDrafts(ownerId, monthly.period.period_start, monthly.period.cutoff_date, initial, () => setCloudVersion(n => n + 1));
      const restored = await cloud.load(persisted);
      if (sequence !== loadSequence.current || localStorage.getItem('auth_token') !== token) { cloud.dispose(); return; }
      cloudRef.current?.dispose();
      cloudRef.current = cloud;
      selectedPeriodRef.current = monthly.period.period_start;
      setWorkspace(monthly);
      setBootstrap(base);
      setEdits(Object.fromEntries(monthly.rows.map((row) => {
        const stored = restored[row.account.account_id];
        const baseEdit = initialEdit(row);
        return [row.account.account_id, stored && !row.bill ? { ...baseEdit, ...stored, dirty: true } : baseEdit];
      })));
      if (ownerId != null) {
        const pending = readPendingConfirms(ownerId);
        setPendingRecoveryCount(pending.length);
        const matching = pending.filter((entry) => entry.payload.period_start === monthly.period.period_start);
        if (matching.length > 0 && !pendingRestoredRef.current) {
          setReviewItems(matching.map(reviewItemFromPending));
          pendingRestoredRef.current = true;
        }
      }
    } catch (reason) {
      if (sequence === loadSequence.current) setPageError(reason instanceof Error ? reason.message : '月结算工作台加载失败');
    } finally {
      if (sequence === loadSequence.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    void resolveStorageUserId().then((userId) => {
      if (cancelled) return;
      const pending = userId != null ? readPendingConfirms(userId) : [];
      setPendingRecoveryCount(pending.length);
      const pendingPeriod = pending[0]?.payload.period_start;
      pendingRestoredRef.current = false;
      void loadWorkspace(pendingPeriod || selectedPeriodRef.current, userId);
    });
    return () => { cancelled = true; };
  }, [loadWorkspace, refreshNonce, resolveStorageUserId]);

  const accountMap = useMemo(() => new Map((bootstrap?.accounts || []).map((account) => [account.account_id, account])), [bootstrap]);

  const updateEdit = (accountId: string, patch: Partial<RowEdit>) => {
    setEdits((current) => {
      const existing = current[accountId];
      if (!existing) return current;
      const next = {
        ...current,
        [accountId]: {
          ...existing,
          ...patch,
          dirty: true,
          review: null,
          reviewError: '',
        },
      };
      return next;
    });
  };

  const storagePeriodStart = workspace?.period.period_start ?? null;

  useEffect(() => {
    if (storageUserId == null || storagePeriodStart == null) return;
    persistMonthlyEdits(storageUserId, storagePeriodStart, edits);
    if (!loading && cloudRef.current?.userId === storageUserId && cloudRef.current.periodStart === storagePeriodStart) cloudRef.current.observe(edits);
  }, [edits, storagePeriodStart, storageUserId, loading]);

  const persistConfirmBeforeSend = useCallback(async (item: ReviewItem, payload: SettlementMonthlyConfirmRequest) => {
    const userId = storageUserId ?? await resolveStorageUserId();
    if (userId == null) throw new Error('无法确认当前登录用户，已停止发送。请刷新登录状态后重试。');
    if (!persistPendingConfirm(userId, item, payload)) {
      throw new Error('无法保存本次确认的安全重试信息，已停止发送。请检查浏览器存储权限后重试。');
    }
    setPendingRecoveryCount(readPendingConfirms(userId).length);
  }, [resolveStorageUserId, storageUserId]);

  const clearPersistedConfirm = useCallback((accountId: string, periodStart: string) => {
    if (storageUserId == null) return;
    setPendingRecoveryCount(clearPendingConfirm(storageUserId, accountId, periodStart));
  }, [storageUserId]);

  const reviewRows = async (rows: SettlementMonthlyWorkspaceRow[]) => {
    if (!workspace || loading || reviewBusyRef.current || rows.length === 0) return;
    if (!editorTarget) editorTriggerRef.current = null;
    reviewBusyRef.current = true;
    setReviewBusy(true);
    cloudRef.current?.observe(edits);
    if (cloudRef.current && !await cloudRef.current.flush()) {
      setPageError('填写尚未同步到云端，请先处理同步错误或版本冲突，再核对。');
      setReviewBusy(false); reviewBusyRef.current = false; return;
    }
    const results = await Promise.all(rows.map(async (row): Promise<ReviewItem> => {
      const edit = edits[row.account.account_id] || initialEdit(row);
      const built = buildMonthlyPreviewRequest(row, workspace.period, edit);
      if (!built.request) {
        setEdits((current) => current[row.account.account_id] ? {
          ...current,
          [row.account.account_id]: { ...current[row.account.account_id], reviewError: built.error },
        } : current);
        return { accountId: row.account.account_id, accountName: row.account.account_name, request: null, response: null, idempotencyKey: null, status: 'review_failed', error: built.error };
      }
      try {
        const response = await previewSettlementMonthly(built.request);
        const canConfirm = response.period.can_confirm && response.preview.can_confirm && Boolean(response.confirmation_token);
        setEdits((current) => current[row.account.account_id] ? {
          ...current,
          [row.account.account_id]: { ...current[row.account.account_id], review: response, reviewError: '', dirty: false },
        } : current);
        return {
          accountId: row.account.account_id,
          accountName: row.account.account_name,
          request: built.request,
          response,
          idempotencyKey: canConfirm ? makeIdempotencyKey(response.period.period_start, row.account.account_id) : null,
          status: canConfirm ? 'ready' : 'preview_only',
          error: '',
        };
      } catch (reason) {
        const message = reason instanceof Error ? reason.message : '服务器核对失败';
        setEdits((current) => current[row.account.account_id] ? {
          ...current,
          [row.account.account_id]: { ...current[row.account.account_id], reviewError: message },
        } : current);
        return { accountId: row.account.account_id, accountName: row.account.account_name, request: built.request, response: null, idempotencyKey: null, status: 'review_failed', error: message };
      }
    }));
    setReviewItems(results);
    setReviewBusy(false);
    reviewBusyRef.current = false;
  };

  const groups = useMemo(() => {
    if (!workspace) return [];
    const map = new Map<string, { key: string; name: string; rows: SettlementMonthlyWorkspaceRow[]; accountMeta: SettlementAccount[] }>();
    workspace.rows.forEach((row) => {
      const meta = accountMap.get(row.account.account_id);
      const key = row.bill?.partner_key || row.preview?.partner_key || meta?.assignment?.partner_key || `unconfigured:${row.account.account_id}`;
      const name = row.bill?.partner || row.preview?.partner || meta?.assignment?.partner || '待配置';
      const group = map.get(key) || { key, name, rows: [], accountMeta: [] };
      group.rows.push(row);
      if (meta) group.accountMeta.push(meta);
      map.set(key, group);
    });
    return [...map.values()];
  }, [accountMap, workspace]);

  const completeRows = useMemo(() => {
    if (!workspace) return [];
    return workspace.rows.filter((row) => {
      if (row.bill?.status === 'confirmed') return false;
      const edit = edits[row.account.account_id];
      if (!edit?.cumulative.trim()) return false;
      if (row.polish.needs_override && !edit.baselineOverride.trim()) return false;
      return true;
    });
  }, [edits, workspace]);

  const confirmedCount = workspace?.rows.filter((row) => row.bill?.status === 'confirmed').length || 0;
  const previewedCount = Object.keys(edits).filter((accountId) => Boolean(edits[accountId]?.review)).length;
  const hasUnconfirmedInputs = Boolean(workspace?.rows.some((row) => {
    if (row.bill?.status === 'confirmed') return false;
    const edit = edits[row.account.account_id];
    if (!edit) return false;
    return Boolean(
      edit.cumulative.trim()
      || edit.baselineOverride.trim()
      || edit.manualAmount.trim()
      || edit.manualNote.trim()
      || edit.itemIds.length
      || edit.orderIds.length,
    );
  }));

  const switchPeriod = async (periodStart: string) => {
    if (workspace?.period.period_start === periodStart) return;
    cloudRef.current?.observe(edits);
    if (cloudRef.current && !await cloudRef.current.flush()) {
      setPageError('当前填写尚未同步到云端；本机内容已保留，请先重试同步或处理冲突。');
      return;
    }
    if (storageUserId != null && workspace) persistMonthlyEdits(storageUserId, workspace.period.period_start, edits);
    if (hasUnconfirmedInputs) {
      const accepted = await confirmDialog({
        title: '切换到其他账期？',
        message: '当前未确认输入已经按当前登录用户和账期保留。切换后不会清空，返回本期会自动恢复。',
        confirmText: '保留并切换',
      });
      if (!accepted) return;
    }
    await loadWorkspace(periodStart, storageUserId);
  };

  const reopenPending = async () => {
    const userId = storageUserId ?? await resolveStorageUserId();
    if (userId == null) return;
    const pending = readPendingConfirms(userId);
    setPendingRecoveryCount(pending.length);
    if (!pending.length) return;
    const targetPeriod = pending[0].payload.period_start;
    pendingRestoredRef.current = false;
    if (workspace?.period.period_start === targetPeriod) {
      setReviewItems(pending.filter((entry) => entry.payload.period_start === targetPeriod).map(reviewItemFromPending));
      pendingRestoredRef.current = true;
      return;
    }
    await loadWorkspace(targetPeriod, userId);
  };

  const closeReview = () => {
    if (reviewItems?.some((item) => item.status === 'confirm_unknown')) {
      restoreCardFocusRef.current = Boolean(editorTriggerRef.current);
      setEditorTarget(null);
    }
    setReviewItems(null);
    if (confirmChangedRef.current) {
      restoreCardFocusRef.current = Boolean(editorTriggerRef.current);
      setEditorTarget(null);
      confirmChangedRef.current = false;
      void loadWorkspace(selectedPeriodRef.current, storageUserId);
    }
  };

  if (loading && !workspace) {
    return <section className={`${PANEL_CLASS} flex min-h-72 items-center justify-center gap-2 text-sm text-gray-400`} aria-label="月结算工作台"><Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />正在读取本期月结算…</section>;
  }

  if (!workspace) {
    return <section className={`${PANEL_CLASS} p-5`} aria-label="月结算工作台"><div role="alert" className="text-sm text-red-700">{pageError || '月结算工作台暂不可用'}</div><button type="button" onClick={() => void loadWorkspace(undefined, storageUserId)} className={`${SECONDARY_BUTTON} mt-4`}><RefreshCw className="h-4 w-4" />重试</button></section>;
  }

  const period = workspace.period;
  const cloudNotice = (accountId?: string) => <MonthlyCloudNotice sync={cloudRef.current} accountId={accountId}
    names={Object.fromEntries(workspace.rows.map(row => [row.account.account_id, row.account.account_name]))}
    onRetry={async () => {
      const cloud = cloudRef.current;
      if (cloud?.loadError || [...(cloud?.docs.values() || [])].some(d => d.code === 'draft_period_locked')) await loadWorkspace(period.period_start, storageUserId);
      else await cloud?.flush();
    }}
    onRestore={(id, data) => setEdits(current => current[id] ? { ...current, [id]: { ...current[id], ...data, dirty: true, review: null, reviewError: '' } } : current)} />;
  const editorRow = editorTarget?.periodStart === period.period_start
    ? workspace.rows.find((row) => row.account.account_id === editorTarget.accountId) : undefined;
  const openAccount = (row: SettlementMonthlyWorkspaceRow, trigger: HTMLButtonElement) => {
    if (loading || reviewBusyRef.current || reviewItems) return;
    editorTriggerRef.current = trigger;
    trigger.focus({ preventScroll: true });
    const pending = storageUserId == null ? [] : readPendingConfirms(storageUserId).filter((entry) => entry.accountId === row.account.account_id && entry.payload.period_start === period.period_start);
    if (pending.length) { setReviewItems(pending.map(reviewItemFromPending)); return; }
    setEditorTarget({ accountId: row.account.account_id, periodStart: period.period_start });
  };
  const reviewEditor = () => {
    if (!editorRow || loading || reviewBusyRef.current || reviewItems || editorRow.bill?.status === 'confirmed') return;
    const built = buildMonthlyPreviewRequest(editorRow, period, edits[editorRow.account.account_id] || initialEdit(editorRow));
    if (!built.request) {
      setEdits((current) => ({ ...current, [editorRow.account.account_id]: { ...current[editorRow.account.account_id], reviewError: built.error } }));
      return;
    }
    void reviewRows([editorRow]);
  };

  return (
    <section className="monthly-workspace space-y-4" aria-label="月结算工作台">
      <div className={`${PANEL_CLASS} overflow-hidden`}>
        <div className="flex flex-col gap-4 px-4 py-4 sm:px-5 lg:flex-row lg:items-center lg:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-base font-extrabold text-gray-950">{monthlyPeriodLabel(period)}</span>
              <span className={`rounded-lg px-2.5 py-1 text-xs font-bold ${period.is_finished ? 'bg-emerald-50 text-emerald-700' : 'bg-blue-50 text-blue-700'}`}>{period.is_finished ? '已结束，可结算' : '进行中，仅预览'}</span>
            </div>
            <div className="mt-1 text-xs leading-5 text-gray-500">第 {period.slot} 期 · 账号金额为本期营收；点击头像或账号名称编辑结算。</div>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" aria-label="上一个月内账期" disabled={loading || reviewBusy || !workspace.previous_period} onClick={() => workspace.previous_period && void switchPeriod(workspace.previous_period.period_start)} className={SECONDARY_BUTTON}><ChevronLeft className="h-4 w-4" />上一期</button>
            <button type="button" aria-label="下一个月内账期" disabled={loading || reviewBusy || !workspace.next_period} onClick={() => workspace.next_period && void switchPeriod(workspace.next_period.period_start)} className={SECONDARY_BUTTON}>下一期<ChevronRight className="h-4 w-4" /></button>
            <button type="button" aria-label="刷新月结算" disabled={loading || reviewBusy} onClick={() => void loadWorkspace(period.period_start, storageUserId)} className="settlement-touch flex h-11 w-11 items-center justify-center rounded-xl border border-gray-200 bg-white text-gray-500 disabled:opacity-50"><RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} /></button>
          </div>
        </div>
        <div className="grid grid-cols-3 border-t border-gray-100 bg-gray-50/60 text-center">
          <div className="px-3 py-3"><div className="text-[11px] text-gray-400">账号</div><div className="mt-1 text-sm font-extrabold text-gray-900">{workspace.rows.length}</div></div>
          <div className="border-x border-gray-100 px-3 py-3"><div className="text-[11px] text-gray-400">已核对</div><div className="mt-1 text-sm font-extrabold text-gray-900">{previewedCount}</div></div>
          <div className="px-3 py-3"><div className="text-[11px] text-gray-400">已确认</div><div className="mt-1 text-sm font-extrabold text-gray-900">{confirmedCount}</div></div>
        </div>
      </div>

      {cloudNotice()}
      <SettlementDashboard workspace={workspace} bootstrap={bootstrap} edits={edits} userId={storageUserId} loading={loading}
        reviewAction={<><span>已填写 {completeRows.length} 个账号</span><button type="button" disabled={loading || reviewBusy || completeRows.length === 0} onClick={() => void reviewRows(completeRows)} className={PRIMARY_BUTTON}>{reviewBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ReceiptText className="h-4 w-4" />}核对本期</button></>} />
      {pageError && <div role="alert" className="flex items-start gap-2 rounded-[16px] border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700"><AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />{pageError}</div>}
      {pendingRecoveryCount > 0 && !reviewItems && <div className="flex flex-col gap-3 rounded-[16px] border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800 sm:flex-row sm:items-center sm:justify-between" role="status"><span>有 {pendingRecoveryCount} 个确认请求的结果尚不明确。原请求和幂等键已按当前用户保留。</span><button type="button" onClick={() => void reopenPending()} className={SECONDARY_BUTTON}>恢复结果不明确认</button></div>}
      {pendingReceipts.length > 0 && <div className="flex flex-col gap-3 rounded-[16px] border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800" role="status" aria-label="结果不明收款恢复"><span>有 {pendingReceipts.length} 笔收款的提交结果尚不明确。即使服务器未收已经归零，也请用原请求确认结果。</span><div className="flex flex-wrap gap-2">{pendingReceipts.map((pending) => <button key={pending.partnerKey} type="button" aria-label={`恢复 ${pending.partnerName} 结果不明收款`} onClick={() => onReceiveMoney(pending)} className={SECONDARY_BUTTON}>恢复 {pending.partnerName} 收款</button>)}</div></div>}

      {groups.length === 0 ? (
        <div className={`${PANEL_CLASS} flex min-h-56 flex-col items-center justify-center gap-3 px-6 text-center`}><Users className="h-9 w-9 text-gray-300" /><div className="text-sm font-bold text-gray-700">暂无可结算账号</div><button type="button" onClick={onOpenRules} className={SECONDARY_BUTTON}><Settings2 className="h-4 w-4" />合作与规则</button></div>
      ) : groups.map((group) => {
        const summary = bootstrap?.partners.find((partner) => partner.partner_key === group.key);
        const currentConfirmed = group.rows.filter((row) => row.bill?.status === 'confirmed');
        const currentReceivable = currentConfirmed.reduce((sum, row) => sum + (row.bill?.owner_share_cents || 0), 0);
        const currentOutstanding = currentConfirmed.reduce((sum, row) => sum + (row.bill?.outstanding_cents || 0), 0);
        const totalOutstanding = Math.max(summary?.outstanding_cents ?? 0, currentOutstanding);
        const oldDebt = Math.max(0, totalOutstanding - currentOutstanding);
        const unconfigured = group.key.startsWith('unconfigured:');
        const pendingReceipt = pendingReceipts.find((pending) => pending.partnerKey === group.key);

        return (
          <div key={group.key} className={`${PANEL_CLASS} monthly-partner-card monthly-partner-inline`} aria-label={`${group.name} 结算组`}>
            <div className="monthly-partner-identity"><span className="monthly-partner-icon"><Users className="h-4 w-4" aria-hidden="true" /></span><div className="min-w-0"><div className="monthly-partner-name" title={group.name}>{group.name}</div><div className="monthly-partner-note">{group.rows.length} 个账号 · 本期已确认</div><div className="monthly-partner-subtotal">{monthlyMoneyLabel(currentReceivable)}</div></div></div>
            <div className="monthly-partner-accounts" role="group" aria-label={`${group.name} 的账号`}>
              {group.rows.map((row) => <AccountSummaryChip key={row.account.account_id} row={row} period={period}
                avatarUrl={accountAvatars[row.account.account_id]}
                edit={edits[row.account.account_id] || initialEdit(row)} disabled={loading || reviewBusy}
                onOpen={(trigger) => openAccount(row, trigger)} />)}
            </div>
            <div className="monthly-partner-finance">
              {!unconfigured && <div className="monthly-partner-balances"><div><span>本期未收</span><strong>{monthlyMoneyLabel(currentOutstanding)}</strong></div><div><span>历史欠款</span><strong className={oldDebt > 0 ? 'text-amber-700' : ''}>{monthlyMoneyLabel(oldDebt)}</strong></div></div>}
              {unconfigured ? <button type="button" onClick={onOpenRules} className={SECONDARY_BUTTON}><Settings2 className="h-4 w-4" />去配置</button> : pendingReceipt ? <span className="inline-flex min-h-11 items-center justify-center rounded-xl bg-blue-50 px-4 text-xs font-bold text-blue-700">收款结果待恢复</span> : <button type="button" aria-label={`收到 ${group.name} 的钱`} disabled={totalOutstanding <= 0} onClick={() => onReceiveMoney({ partnerKey: group.key, partnerName: group.name, defaultAmountCents: totalOutstanding, currentDueCents: currentOutstanding, oldDebtCents: oldDebt })} className={PRIMARY_BUTTON}><Banknote className="h-4 w-4" />收到钱了</button>}
            </div>
          </div>
        );
      })}

      {editorRow && <AccountEditor key={`${period.period_start}:${editorRow.account.account_id}`} row={editorRow} period={period}
        cloudNotice={cloudNotice(editorRow.account.account_id)}
        edit={edits[editorRow.account.account_id] || initialEdit(editorRow)} busy={loading || reviewBusy || Boolean(reviewItems)}
        onChange={(patch) => { if (!loading && !reviewBusyRef.current && !reviewItems && editorRow.bill?.status !== 'confirmed') updateEdit(editorRow.account.account_id, patch); }}
        onReview={reviewEditor} onClose={() => { if (!loading && !reviewBusyRef.current && !reviewItems) { cloudRef.current?.observe(edits); void cloudRef.current?.flush(); setEditorTarget(null); } }} />}
      {reviewItems && <ReviewSheet period={period} items={reviewItems} onItemsChange={setReviewItems} onPersistPending={persistConfirmBeforeSend} onClearPending={clearPersistedConfirm} onConfirmed={() => { confirmChangedRef.current = true; }} onClose={closeReview} />}
    </section>
  );
};

export default MonthlyWorkspace;
