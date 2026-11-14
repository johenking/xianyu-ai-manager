import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Banknote,
  CalendarDays,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ClipboardCopy,
  Download,
  FileClock,
  Loader2,
  Pencil,
  Plus,
  ReceiptText,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Settings2,
  Users,
  WalletCards,
  X,
} from 'lucide-react';
import type {
  SettlementAccount,
  SettlementAssignmentRequest,
  SettlementBill,
  SettlementBillListQuery,
  SettlementBillStatus,
  SettlementBootstrapResponse,
  SettlementCreateBillRequest,
  SettlementExclusionInput,
  SettlementPreview,
  SettlementPreviewRequest,
  SettlementReceipt,
  SettlementRuleTemplate,
  SettlementRuleTier,
  SettlementSelectableItem,
  SettlementSelectableOrder,
  SettlementSourceDiff,
  SettlementTransferRequest,
} from '../types';
import {
  addSettlementReceipt,
  addSettlementTransfer,
  confirmSettlementBill,
  createSettlementBill,
  createSettlementRule,
  getSettlementBill,
  getSettlementBootstrap,
  getSettlementSourceDiff,
  listSettlementBills,
  previewSettlementPeriod,
  updateSettlementAssignment,
  updateSettlementBill,
  updateSettlementRule,
  updateSettlementSchedule,
  verifyToken,
  voidSettlementBill,
  voidSettlementReceipt,
} from '../services/api';
import { ApiRequestError } from '../services/request';
import { PANEL_CLASS } from './ui/dashboardParts';
import { confirmDialog } from './ui/ConfirmDialog';
import { SettlementModal as Modal } from './ui/SettlementModal';
import { pushToast } from './ui/Toast';
import MonthlyWorkspace, { type MonthlyReceiveMoneyTarget } from './settlement/MonthlyWorkspace';
import './settlement.css';

type TabKey = 'current' | 'history' | 'rules';

type CurrentRow = {
  account: SettlementAccount;
  period: { period_start: string; period_end: string } | null;
  bill: SettlementBill | null;
  preview: SettlementPreview | null;
  input: SettlementPreviewRequest;
  error: string;
};

type QuickRowEdit = {
  polishFee: string;
  polishReviewed: boolean;
  mode: SettlementExclusionInput['mode'];
  manualAmount: string;
  manualReviewed: boolean;
  manualNote: string;
  selected: boolean;
  dirty: boolean;
  error: string;
};

type CurrentStatusFilter = 'all' | 'review' | 'draft' | 'confirmed' | 'missing';

type BatchReviewItem = {
  key: string;
  accountName: string;
  periodLabel: string;
  bill: SettlementBill | null;
  preview: SettlementPreview | null;
  status: 'ready' | 'confirmed' | 'failed';
  error: string;
};

const FIELD_CLASS = 'settlement-field min-h-11 w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm font-medium text-gray-800 outline-none transition-colors focus:border-gray-900 disabled:bg-gray-100 disabled:text-gray-400';
const INLINE_FIELD_CLASS = 'inline-field min-h-11 w-full rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-medium text-gray-800 outline-none transition-colors focus:border-gray-900 disabled:bg-gray-100 disabled:text-gray-400';
const SECONDARY_BUTTON = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-gray-200 bg-white px-4 text-sm font-bold text-gray-700 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50';
const PRIMARY_BUTTON = 'ios-btn-primary inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-4 text-sm font-bold disabled:cursor-not-allowed disabled:opacity-50';
const EMPTY_BOOTSTRAP: SettlementBootstrapResponse = {
  success: true,
  accounts: [],
  rule_templates: [],
  partners: [],
  bill_counts: { draft: 0, confirmed: 0, void: 0 },
};

const currency = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export const settlementMoneyLabel = (cents: number | null | undefined): string => {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents)) return '待核对';
  return `¥${currency.format(cents / 100)}`;
};

const centsToYuanInput = (cents: number | null | undefined): string => {
  if (typeof cents !== 'number' || !Number.isSafeInteger(cents)) return '';
  const sign = cents < 0 ? '-' : '';
  const absolute = Math.abs(cents);
  return `${sign}${Math.floor(absolute / 100)}.${String(absolute % 100).padStart(2, '0')}`;
};

const decimalToScaledInteger = (value: string, scaleDigits: number): number | null => {
  const match = value.trim().match(/^(-?)(\d+)(?:\.(\d*))?$/);
  if (!match) return null;
  const decimals = match[3] || '';
  if (decimals.length > scaleDigits) return null;
  try {
    const scale = 10n ** BigInt(scaleDigits);
    const whole = BigInt(match[2]);
    const fraction = BigInt((decimals + '0'.repeat(scaleDigits)).slice(0, scaleDigits) || '0');
    const signed = (whole * scale + fraction) * (match[1] === '-' ? -1n : 1n);
    if (signed > BigInt(Number.MAX_SAFE_INTEGER) || signed < BigInt(Number.MIN_SAFE_INTEGER)) return null;
    return Number(signed);
  } catch {
    return null;
  }
};

const yuanInputToCents = (value: string): number | null => decimalToScaledInteger(value, 2);
const percentInputToBps = (value: string): number | null => decimalToScaledInteger(value, 2);
const bpsLabel = (bps: number): string => `${(bps / 100).toFixed(bps % 100 === 0 ? 0 : 2)}%`;

const parseCivilDate = (value: string): { year: number; month: number; day: number } | null => {
  const match = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (!Number.isInteger(year) || month < 1 || month > 12 || day < 1 || day > 31) return null;
  return { year, month, day };
};

export const shiftSettlementDate = (value: string, days: number): string => {
  const parsed = parseCivilDate(value);
  if (!parsed) return value;
  const date = new Date(Date.UTC(parsed.year, parsed.month - 1, parsed.day + days));
  return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`;
};

const compactDate = (value: string): string => {
  const parsed = parseCivilDate(value);
  if (!parsed) return value;
  return `${parsed.year}/${String(parsed.month).padStart(2, '0')}/${String(parsed.day).padStart(2, '0')}`;
};

/** API period_end is exclusive; the UI always shows the actual seventh calendar day. */
export const settlementPeriodLabel = (periodStart: string, periodEndExclusive: string): string =>
  `${compactDate(periodStart)} — ${compactDate(shiftSettlementDate(periodEndExclusive, -1))}`;

const timestampLabel = (value?: number | null): string => {
  if (!value) return '—';
  const date = new Date(value * 1000);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).format(date);
};

const billStatusMeta: Record<SettlementBillStatus, { label: string; className: string }> = {
  draft: { label: '草稿', className: 'bg-gray-100 text-gray-600' },
  confirmed: { label: '已确认', className: 'bg-emerald-50 text-emerald-700' },
  void: { label: '已作废', className: 'bg-red-50 text-red-600' },
};

const BillStatusBadge: React.FC<{ status: SettlementBillStatus }> = ({ status }) => {
  const meta = billStatusMeta[status] || billStatusMeta.draft;
  return <span className={`inline-flex rounded-md px-2.5 py-1 text-xs font-bold ${meta.className}`}>{meta.label}</span>;
};

const MoneyText: React.FC<{ cents: number | null | undefined; strong?: boolean }> = ({ cents, strong }) => (
  <span className={`settlement-money tabular-nums ${strong ? 'font-extrabold text-gray-950' : 'font-semibold text-gray-800'} ${cents == null ? 'text-amber-700' : ''}`}>
    {settlementMoneyLabel(cents)}
  </span>
);

const MetricCard: React.FC<{ label: string; cents?: number | null; count?: number; hint: string; review?: boolean }> = ({ label, cents, count, hint, review }) => (
  <div className={`${PANEL_CLASS} min-w-0 p-4 sm:p-5`}>
    <div className="text-xs font-bold text-gray-400">{label}</div>
    <div className={`settlement-money mt-2 text-xl font-extrabold tabular-nums sm:text-2xl ${review ? 'text-amber-700' : 'text-gray-950'}`}>{review ? count ?? 0 : settlementMoneyLabel(cents)}</div>
    <div className="mt-1 text-xs leading-5 text-gray-400">{hint}</div>
  </div>
);

export type SettlementOverviewEntry = {
  state: SettlementBillStatus | 'preview';
  owner_share_cents: number | null;
  received_cents?: number | null;
  outstanding_cents?: number | null;
};

export type SettlementOverviewSummary = {
  confirmed_receivable_cents: number | null;
  received_cents: number | null;
  outstanding_cents: number | null;
  pending_estimated_cents: number | null;
  pending_count: number;
};

const sumSettlementValues = (
  entries: SettlementOverviewEntry[],
  getter: (entry: SettlementOverviewEntry) => number | null | undefined,
): number | null => {
  let total = 0;
  for (const entry of entries) {
    const value = getter(entry);
    if (value == null || !Number.isSafeInteger(value)) return null;
    total += value;
    if (!Number.isSafeInteger(total)) return null;
  }
  return total;
};

export const summarizeSettlementOverview = (entries: SettlementOverviewEntry[]): SettlementOverviewSummary => {
  const confirmed = entries.filter((entry) => entry.state === 'confirmed');
  const pending = entries.filter((entry) => entry.state === 'draft' || entry.state === 'preview');
  return {
    confirmed_receivable_cents: sumSettlementValues(confirmed, (entry) => entry.owner_share_cents),
    received_cents: sumSettlementValues(confirmed, (entry) => entry.received_cents),
    outstanding_cents: sumSettlementValues(confirmed, (entry) => entry.outstanding_cents),
    pending_estimated_cents: sumSettlementValues(pending, (entry) => entry.owner_share_cents),
    pending_count: pending.length,
  };
};

const overviewEntryFromRow = (row: CurrentRow): SettlementOverviewEntry | null => {
  if (row.bill) {
    return {
      state: row.bill.status,
      owner_share_cents: row.bill.owner_share_cents,
      received_cents: row.bill.received_cents,
      outstanding_cents: row.bill.outstanding_cents,
    };
  }
  if (!row.preview) return null;
  return {
    state: 'preview',
    owner_share_cents: row.preview.owner_share_cents,
  };
};

export const settlementPaymentProgress = (receivedCents: number, outstandingCents: number | null): string => {
  if (outstandingCents === 0) return '已收齐';
  if (receivedCents > 0) return '部分收款';
  return '未收';
};

const defaultPreviewInput = (periodStart: string): SettlementPreviewRequest => ({
  period_start: periodStart,
  exclusion: { mode: 'auto', item_ids: [], order_ids: [] },
  polish_fee_cents: 0,
});

const billPreviewInput = (bill: SettlementBill): SettlementPreviewRequest => ({
  period_start: bill.period_start,
  exclusion: bill.exclusion?.input?.mode === 'manual'
    ? {
        mode: 'manual',
        manual_amount_cents: bill.exclusion.input.manual_amount_cents,
        manual_note: bill.exclusion.input.manual_note,
      }
    : bill.exclusion?.input?.mode === 'none'
      ? { mode: 'none' }
      : {
          mode: 'auto',
          item_ids: bill.exclusion?.input?.item_ids || [],
          order_ids: bill.exclusion?.input?.order_ids || [],
        },
  polish_fee_cents: bill.polish_fee_cents || 0,
  polish_fee_note: bill.polish_fee_note || undefined,
});

export const settlementPeriodForAccount = (
  account: SettlementAccount,
  offset: number,
): ({ period_start: string; period_end: string; ongoing: boolean; clamped_to_anchor: boolean } | null) => {
  if (!account.current_period) return null;
  const anchor = account.schedule?.anchor_date || null;
  const endedStart = shiftSettlementDate(account.current_period.period_start, -7);
  const baseStart = anchor && endedStart < anchor ? account.current_period.period_start : endedStart;
  const requestedStart = shiftSettlementDate(baseStart, offset * 7);
  let start = requestedStart;
  let clampedToAnchor = false;
  if (anchor && start < anchor) {
    start = anchor;
    clampedToAnchor = true;
  }
  if (start > account.current_period.period_start) start = account.current_period.period_start;
  return {
    period_start: start,
    period_end: shiftSettlementDate(start, 7),
    ongoing: start === account.current_period.period_start,
    clamped_to_anchor: clampedToAnchor,
  };
};

const periodAtOffset = (account: SettlementAccount, offset: number): { period_start: string; period_end: string } | null => {
  const selected = settlementPeriodForAccount(account, offset);
  return selected ? { period_start: selected.period_start, period_end: selected.period_end } : null;
};

const reconciliationText = (bill: SettlementBill): string => {
  const lines = [
    `结算账号：${bill.account_name}`,
    `合作人：${bill.partner}`,
    `账期：${settlementPeriodLabel(bill.period_start, bill.period_end)}`,
    `监控台营收：${settlementMoneyLabel(bill.gross_revenue_cents)}`,
    `无关商品净收入：${settlementMoneyLabel(bill.exclusion_cents)}`,
    ...(bill.monthly ? [
      `本月累计擦亮费：${settlementMoneyLabel(bill.monthly.polish_cumulative_cents)}`,
      `上期累计基准：${settlementMoneyLabel(bill.monthly.polish_baseline_cents)}`,
      `本期擦亮差额：${settlementMoneyLabel(bill.monthly.polish_fee_cents)}`,
    ] : [`对方自付擦亮费：${settlementMoneyLabel(bill.polish_fee_cents)}`]),
    `参与分成基数：${settlementMoneyLabel(bill.settlement_base_cents)}`,
    `我方应收：${settlementMoneyLabel(bill.owner_share_cents)}`,
    `已收：${settlementMoneyLabel(bill.received_cents)}`,
    `未收：${settlementMoneyLabel(bill.outstanding_cents)}`,
  ];
  if (bill.tier_breakdown?.length) {
    lines.push('分档：');
    bill.tier_breakdown.forEach((tier, index) => {
      lines.push(`  ${index + 1}. ${settlementMoneyLabel(tier.amount_cents)} × 我 ${bpsLabel(tier.owner_bps)} / 对方 ${bpsLabel(tier.partner_bps)} = 我 ${settlementMoneyLabel(tier.owner_share_cents)} / 对方 ${settlementMoneyLabel(tier.partner_share_cents)}`);
    });
  }
  return lines.join('\n');
};

const neutralizeSpreadsheetFormula = (value: string): string => (/^\s*[=+\-@]/.test(value) ? `'${value}` : value);

export const escapeSettlementCsvCell = (value: string | number | null | undefined): string => {
  const safe = neutralizeSpreadsheetFormula(value == null ? '' : String(value));
  return `"${safe.replace(/"/g, '""')}"`;
};

const exportBillCsv = (bill: SettlementBill) => {
  const yuan = (value: number | null | undefined) => value == null ? '' : centsToYuanInput(value);
  const headers = ['账号', '合作人', '账期开始', '账期结束(不含)', '监控台营收(元)', '无关商品净收入(元)', '擦亮费(元)', '参与分成基数(元)', '我方应收(元)', '已收(元)', '未收(元)', '状态'];
  const values = [bill.account_name, bill.partner, bill.period_start, bill.period_end, yuan(bill.gross_revenue_cents), yuan(bill.exclusion_cents), yuan(bill.polish_fee_cents), yuan(bill.settlement_base_cents), yuan(bill.owner_share_cents), yuan(bill.received_cents), yuan(bill.outstanding_cents), billStatusMeta[bill.status]?.label || bill.status];
  const csv = `\uFEFF${headers.map(escapeSettlementCsvCell).join(',')}\r\n${values.map(escapeSettlementCsvCell).join(',')}\r\n`;
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = `结算_${bill.account_name}_${bill.period_start}.csv`.replace(/[\\/:*?"<>|]/g, '_');
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
};

const Breakdown: React.FC<{ source: SettlementBill | SettlementPreview }> = ({ source }) => {
  const tiers = source.tier_breakdown || [];
  const owner = 'received_cents' in source ? source.owner_share_cents : source.owner_share_cents;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {[
          ['监控台营收', source.gross_revenue_cents],
          ['无关商品净收入', source.exclusion_cents],
          ['对方自付擦亮费', source.polish_fee_cents],
          ['参与分成基数', source.settlement_base_cents],
          ['我方应收', owner],
          ['对方所得', source.partner_share_cents],
        ].map(([label, cents]) => (
          <div key={String(label)} className="rounded-xl border border-gray-100 bg-gray-50/60 px-3 py-3">
            <div className="text-[11px] font-medium text-gray-400">{label}</div>
            <div className="mt-1 text-sm"><MoneyText cents={cents as number | null} strong={label === '我方应收'} /></div>
          </div>
        ))}
      </div>
      <div className="overflow-hidden rounded-xl border border-gray-100">
        <div className="border-b border-gray-100 px-4 py-3 text-sm font-bold text-gray-900">分档算式</div>
        {tiers.length === 0 ? <div className="px-4 py-5 text-sm text-gray-400">尚未生成分档计算结果</div> : (
          <div className="divide-y divide-gray-100">
            {tiers.map((tier, index) => (
              <div key={`${tier.from_cents}-${tier.to_cents ?? 'inf'}`} className="grid gap-1 px-4 py-3 text-xs text-gray-500 sm:grid-cols-[1fr_auto] sm:gap-4">
                <span>第 {index + 1} 档 · {settlementMoneyLabel(tier.amount_cents)} · 我 {bpsLabel(tier.owner_bps)} / 对方 {bpsLabel(tier.partner_bps)}</span>
                <span className="settlement-money font-bold tabular-nums text-gray-900">我 {settlementMoneyLabel(tier.owner_share_cents)} · 对方 {settlementMoneyLabel(tier.partner_share_cents)}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

interface BillEditorModalProps {
  account: SettlementAccount;
  period: { period_start: string; period_end: string };
  initialBill: SettlementBill | null;
  initialPreview: SettlementPreview | null;
  initialInput: SettlementPreviewRequest;
  onClose: () => void;
  onChanged: () => Promise<void>;
}

export const BillEditorModal: React.FC<BillEditorModalProps> = ({ account, period, initialBill, initialPreview, initialInput, onClose, onChanged }) => {
  const [bill, setBill] = useState<SettlementBill | null>(initialBill);
  const [preview, setPreview] = useState<SettlementPreview | null>(initialPreview);
  const [loading, setLoading] = useState(Boolean(initialBill));
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState<SettlementExclusionInput['mode']>(initialInput.exclusion.mode);
  const [itemIds, setItemIds] = useState<string[]>(initialInput.exclusion.mode === 'auto' ? initialInput.exclusion.item_ids : []);
  const [orderIds, setOrderIds] = useState<string[]>(initialInput.exclusion.mode === 'auto' ? initialInput.exclusion.order_ids : []);
  const [manualAmount, setManualAmount] = useState(initialBill && initialInput.exclusion.mode === 'manual' ? centsToYuanInput(initialInput.exclusion.manual_amount_cents) : '');
  const [manualNote, setManualNote] = useState(initialInput.exclusion.mode === 'manual' ? initialInput.exclusion.manual_note : '');
  const [polishFee, setPolishFee] = useState(initialBill ? centsToYuanInput(initialInput.polish_fee_cents) : '');
  const [polishNote, setPolishNote] = useState(initialInput.polish_fee_note || '');
  const [selectionView, setSelectionView] = useState<'orders' | 'items'>('orders');
  const [paymentAmount, setPaymentAmount] = useState('');
  const [paymentNote, setPaymentNote] = useState('');
  const [voidReason, setVoidReason] = useState('');
  const [showVoid, setShowVoid] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [sourceDiff, setSourceDiff] = useState<SettlementSourceDiff | null>(null);
  const [sourceDiffLoading, setSourceDiffLoading] = useState(false);
  const receiptIdempotencyKeyRef = useRef<string | null>(null);

  const hydrateInput = useCallback((input: SettlementPreviewRequest) => {
    setMode(input.exclusion.mode);
    setItemIds(input.exclusion.mode === 'auto' ? input.exclusion.item_ids : []);
    setOrderIds(input.exclusion.mode === 'auto' ? input.exclusion.order_ids : []);
    setManualAmount(input.exclusion.mode === 'manual' ? centsToYuanInput(input.exclusion.manual_amount_cents) : '');
    setManualNote(input.exclusion.mode === 'manual' ? input.exclusion.manual_note : '');
    setPolishFee(centsToYuanInput(input.polish_fee_cents));
    setPolishNote(input.polish_fee_note || '');
    setDirty(false);
  }, []);

  const loadBill = useCallback(async (billId: number) => {
    setLoading(true);
    try {
      const detail = (await getSettlementBill(billId)).bill;
      setBill(detail);
      setSourceDiff(null);
      if (detail.status === 'draft') {
        const input = billPreviewInput(detail);
        hydrateInput(input);
        try {
          const fresh = (await previewSettlementPeriod(detail.account_id, input)).preview;
          setPreview(fresh);
        } catch (error) {
          setPreview(null);
          pushToast('error', error instanceof Error ? error.message : '草稿同期订单核对失败');
        }
      } else if (detail.status === 'confirmed') {
        setSourceDiffLoading(true);
        try {
          setSourceDiff((await getSettlementSourceDiff(detail.id)).diff);
        } catch (error) {
          pushToast('error', error instanceof Error ? error.message : '账单源差额加载失败');
        } finally {
          setSourceDiffLoading(false);
        }
      }
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '结算账单加载失败');
    } finally {
      setLoading(false);
    }
  }, [hydrateInput]);

  useEffect(() => {
    if (initialBill?.id) void loadBill(initialBill.id);
  }, [initialBill?.id, loadBill]);

  const buildInput = (): SettlementPreviewRequest | null => {
    if (!polishFee.trim()) {
      pushToast('error', '请先核对擦亮费；确认为 0 时也请明确输入 0');
      return null;
    }
    const polish = yuanInputToCents(polishFee);
    if (polish == null || polish < 0) {
      pushToast('error', '擦亮费请输入不小于 0、最多两位小数的金额');
      return null;
    }
    let exclusion: SettlementExclusionInput;
    if (mode === 'auto') {
      exclusion = { mode: 'auto', item_ids: itemIds, order_ids: orderIds };
    } else if (mode === 'manual') {
      if (!manualAmount.trim()) {
        pushToast('error', '请先核对手工无关收入；确认为 0 时也请明确输入 0');
        return null;
      }
      const amount = yuanInputToCents(manualAmount);
      if (amount == null || amount < 0) {
        pushToast('error', '手工无关收入请输入不小于 0、最多两位小数的金额');
        return null;
      }
      if (amount > 0 && !manualNote.trim()) {
        pushToast('error', '手工无关收入大于 0 时必须填写核对备注');
        return null;
      }
      exclusion = { mode: 'manual', manual_amount_cents: amount, manual_note: manualNote.trim() };
    } else {
      exclusion = { mode: 'none' };
    }
    return { period_start: period.period_start, exclusion, polish_fee_cents: polish, polish_fee_note: polishNote.trim() || undefined };
  };

  const previewAndSave = async (): Promise<{ saved: SettlementBill; fresh: SettlementPreview } | null> => {
    const input = buildInput();
    if (!input) return null;
    setBusy(true);
    try {
      const fresh = (await previewSettlementPeriod(account.account_id, input)).preview;
      setPreview(fresh);
      const source = fresh.source;
      let saved: SettlementBill;
      if (bill) {
        saved = (await updateSettlementBill(bill.id, {
          bill_revision: bill.revision,
          exclusion: input.exclusion,
          polish_fee_cents: input.polish_fee_cents,
          polish_fee_note: input.polish_fee_note,
          source_revision: source.source_revision,
          source_fingerprint: source.source_fingerprint,
        })).bill;
      } else {
        const request: SettlementCreateBillRequest = {
          ...input,
          account_id: account.account_id,
          source_revision: source.source_revision,
          source_fingerprint: source.source_fingerprint,
        };
        saved = (await createSettlementBill(request)).bill;
      }
      setBill(saved);
      setDirty(false);
      await onChanged();
      return { saved, fresh };
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '结算草稿保存失败');
      return null;
    } finally {
      setBusy(false);
    }
  };

  const saveOnly = async () => {
    const result = await previewAndSave();
    if (result) pushToast('success', '结算草稿已按最新同期订单重新核算并保存');
  };

  const confirmBill = async () => {
    if (!bill || bill.status !== 'draft') {
      pushToast('error', '请先保存草稿并核对最终金额');
      return;
    }
    if (dirty) {
      pushToast('error', '当前扣减项有未保存修改，请先保存并查看最新金额');
      return;
    }
    if (!preview) {
      pushToast('error', '当前无法核对最新同期订单，请重新打开草稿或先重新核算');
      return;
    }
    const sourceChanged = Boolean(
      preview
      && (
        preview.source.source_revision !== bill.source.source_revision
        || preview.source.source_fingerprint !== bill.source.source_fingerprint
      )
    );
    if (sourceChanged) {
      pushToast('error', '同期订单已变化，请先保存并查看重新计算后的金额');
      return;
    }
    if (!bill.can_confirm) {
      pushToast('error', bill.blockers?.[0]?.message || '当前账单仍有待核对项，不能确认');
      return;
    }
    const accepted = await confirmDialog({
      title: '确认并冻结本期账单',
      message: `${bill.account_name} · ${settlementPeriodLabel(bill.period_start, bill.period_end)} · 我方应收 ${settlementMoneyLabel(bill.owner_share_cents)}。确认后本期订单记录、扣减项、分档比例和金额都会冻结。`,
      confirmText: '确认冻结',
    });
    if (!accepted) return;
    setBusy(true);
    try {
      const confirmed = (await confirmSettlementBill(bill.id, {
        bill_revision: bill.revision,
        source_revision: bill.source.source_revision,
        source_fingerprint: bill.source.source_fingerprint,
      })).bill;
      setBill(confirmed);
      await loadBill(confirmed.id);
      await onChanged();
      pushToast('success', '账单已确认并冻结');
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '账单确认失败，请重新预览');
    } finally {
      setBusy(false);
    }
  };

  const addReceipt = async () => {
    if (!bill || bill.status !== 'confirmed') return;
    const amount = yuanInputToCents(paymentAmount);
    if (amount == null || amount <= 0) {
      pushToast('error', '收款金额请输入大于 0、最多两位小数的金额');
      return;
    }
    if (!receiptIdempotencyKeyRef.current) {
      const random = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      receiptIdempotencyKeyRef.current = `settlement-ui-${bill.id}-${random}`;
    }
    setBusy(true);
    try {
      await addSettlementReceipt(bill.id, { idempotency_key: receiptIdempotencyKeyRef.current, amount_cents: amount, note: paymentNote.trim() || undefined });
      receiptIdempotencyKeyRef.current = null;
      setPaymentAmount('');
      setPaymentNote('');
      await loadBill(bill.id);
      await onChanged();
      pushToast('success', '收款记录已添加');
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '收款记录添加失败');
    } finally {
      setBusy(false);
    }
  };

  const reverseReceipt = async (receipt: SettlementReceipt) => {
    if (!bill) return;
    const accepted = await confirmDialog({
      title: '撤销这笔错误收款',
      message: '原记录会保留并标记为已撤销，已收与未收会由后端重新计算。',
      confirmText: '确认撤销',
      tone: 'danger',
    });
    if (!accepted) return;
    setBusy(true);
    try {
      await voidSettlementReceipt(bill.id, receipt.id, { reason: '结算中心撤销错误收款' });
      await loadBill(bill.id);
      await onChanged();
      pushToast('success', '错误收款已撤销');
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '收款撤销失败');
    } finally {
      setBusy(false);
    }
  };

  const voidBill = async () => {
    if (!bill || !voidReason.trim()) {
      pushToast('error', '请填写作废原因');
      return;
    }
    const activeReceipts = bill.receipts?.some((receipt) => receipt.status === 'active');
    if (activeReceipts) {
      pushToast('error', '请先撤销这张账单的有效收款，再作废账单');
      return;
    }
    const accepted = await confirmDialog({
      title: '作废这张账单',
      message: '账单会保留完整审计记录并释放本账期活动占位；随后可重新生成替代草稿。',
      confirmText: '确认作废',
      tone: 'danger',
    });
    if (!accepted) return;
    setBusy(true);
    try {
      const voided = (await voidSettlementBill(bill.id, { bill_revision: bill.revision, reason: voidReason.trim() })).bill;
      setBill(voided);
      await onChanged();
      pushToast('success', '账单已作废，可重新生成本账期草稿');
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '账单作废失败');
    } finally {
      setBusy(false);
    }
  };

  const copyText = async () => {
    if (!bill) return;
    try {
      await navigator.clipboard.writeText(reconciliationText(bill));
      pushToast('success', '对账文字已复制');
    } catch {
      pushToast('error', '复制失败，请检查浏览器剪贴板权限');
    }
  };

  const shown = bill || preview;
  const selectableOrders = preview?.source.selectable_orders || [];
  const selectableItems = preview?.source.selectable_items || [];
  const blockers = bill ? (bill.blockers || []) : (preview?.blockers || []);
  const warnings = bill ? (bill.warnings || []) : (preview?.warnings || []);
  const editable = !bill || bill.status === 'draft';
  const sourceChanged = Boolean(
    bill?.status === 'draft'
    && preview
    && (
      preview.source.source_revision !== bill.source.source_revision
      || preview.source.source_fingerprint !== bill.source.source_fingerprint
    )
  );
  const closeGuardRef = useRef({
    busy,
    loading,
    hasUnsaved: Boolean(dirty || paymentAmount.trim() || paymentNote.trim() || voidReason.trim()),
  });
  closeGuardRef.current = {
    busy,
    loading,
    hasUnsaved: Boolean(dirty || paymentAmount.trim() || paymentNote.trim() || voidReason.trim()),
  };
  const requestClose = useCallback(() => {
    const state = closeGuardRef.current;
    if (state.busy || state.loading) {
      pushToast('error', '当前结算操作尚未完成，请完成后再关闭详情');
      return;
    }
    if (!state.hasUnsaved) {
      onClose();
      return;
    }
    void (async () => {
      const accepted = await confirmDialog({
        title: '放弃未保存修改？',
        message: '当前详情里还有尚未保存的费用、收款或作废输入。关闭后这些输入会丢失。',
        confirmText: '放弃并关闭',
        tone: 'danger',
      });
      if (accepted) onClose();
    })();
  }, [onClose]);

  return (
    <Modal
      title={bill ? '结算账单详情' : '生成结算草稿'}
      subtitle={`${account.account_name} · ${settlementPeriodLabel(period.period_start, period.period_end)}`}
      onClose={requestClose}
      maxWidth="max-w-5xl"
      footer={(
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-wrap gap-2">
            {bill && <button type="button" onClick={() => void copyText()} className={SECONDARY_BUTTON}><ClipboardCopy className="h-4 w-4" />复制对账文字</button>}
            {bill && <button type="button" onClick={() => exportBillCsv(bill)} className={SECONDARY_BUTTON}><Download className="h-4 w-4" />导出 CSV</button>}
          </div>
          {editable && (
            <div className="flex flex-wrap justify-end gap-2">
              <button type="button" disabled={busy || loading} onClick={() => void saveOnly()} className={SECONDARY_BUTTON}><Save className="h-4 w-4" />{bill ? (dirty || sourceChanged ? '保存并重新核算' : '重新核算') : '生成草稿'}</button>
              <button type="button" disabled={busy || loading || !bill || !preview || dirty || sourceChanged || !bill.can_confirm} onClick={() => void confirmBill()} className={PRIMARY_BUTTON}><CheckCircle2 className="h-4 w-4" />确认冻结</button>
            </div>
          )}
        </div>
      )}
    >
      {loading ? (
        <div className="flex min-h-64 items-center justify-center gap-2 text-sm text-gray-400"><Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />正在加载账单详情…</div>
      ) : (
        <div className="space-y-6">
          <div className="flex flex-wrap items-center gap-2">
            {bill && <BillStatusBadge status={bill.status} />}
            <span className="rounded-md bg-gray-100 px-2.5 py-1 text-xs font-bold text-gray-600">合作人：{bill?.partner || preview?.partner || account.assignment?.partner || '未配置'}</span>
            {bill?.replaces_bill_id && <span className="rounded-md bg-amber-50 px-2.5 py-1 text-xs font-bold text-amber-700">替代已作废账单 #{bill.replaces_bill_id}</span>}
          </div>

          {blockers.length > 0 && (
            <div role="alert" className="rounded-xl border border-amber-200 bg-amber-50/70 px-4 py-3 text-sm text-amber-800">
              <div className="font-bold">当前不能确认</div>
              <ul className="mt-1 list-disc space-y-1 pl-5 text-xs leading-5">{blockers.map((blocker, index) => <li key={`${blocker.code || 'blocker'}-${index}`}>{blocker.message}</li>)}</ul>
            </div>
          )}
          {sourceChanged && (
            <div role="alert" className="rounded-xl border border-blue-200 bg-blue-50/70 px-4 py-3 text-sm text-blue-800">
              <div className="font-bold">同期订单已变化，当前展示仍是已保存草稿金额</div>
              <div className="mt-1 text-xs leading-5">已保存营收 {settlementMoneyLabel(bill?.gross_revenue_cents)}；最新预览营收 {settlementMoneyLabel(preview?.gross_revenue_cents)}。请先“保存并重新核算”，查看新金额后再单独确认。</div>
            </div>
          )}
          {editable && (
            <div className="settlement-editor-dirty-slot" aria-live="polite">
              {dirty && <div className="rounded-xl border border-gray-200 bg-gray-50 px-4 py-3 text-xs leading-5 text-gray-600">扣减项有未保存修改。保存后会重新读取同期订单并展示系统核算金额；确认按钮会在保存完成前保持禁用。</div>}
            </div>
          )}
          {warnings.length > 0 && <div className="rounded-xl border border-gray-200 bg-gray-50 px-4 py-3 text-xs leading-5 text-gray-600">{warnings.map((warning) => warning.message).join('；')}</div>}

          {shown && <Breakdown source={shown} />}

          {bill?.monthly && (
            <section className="rounded-xl border border-blue-100 bg-blue-50/50 px-4 py-4" aria-label="月累计擦亮费记录">
              <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <div className="text-xs font-extrabold text-blue-900">月累计擦亮费记录</div>
                  <div className="mt-1 text-[11px] leading-5 text-blue-700">这张月结算账单保存的是“累计 - 基准 = 本期差额”。下方旧账单字段里的擦亮费是本期差额，不是闲鱼月账单累计。</div>
                </div>
                <div className="mt-1 text-[11px] font-medium text-blue-700 sm:mt-0">monthly entry #{bill.monthly.id} · v{bill.monthly.version}</div>
              </div>
              <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div><div className="text-[11px] text-blue-600">本月累计擦亮费</div><div className="settlement-money mt-1 text-sm font-extrabold text-gray-950">{settlementMoneyLabel(bill.monthly.polish_cumulative_cents)}</div></div>
                <div><div className="text-[11px] text-blue-600">上期累计基准</div><div className="settlement-money mt-1 text-sm font-extrabold text-gray-950">{settlementMoneyLabel(bill.monthly.polish_baseline_cents)}</div></div>
                <div><div className="text-[11px] text-blue-600">本期擦亮差额</div><div className="settlement-money mt-1 text-sm font-extrabold text-gray-950">{settlementMoneyLabel(bill.monthly.polish_fee_cents)}</div></div>
              </div>
            </section>
          )}

          {bill?.status === 'confirmed' && (
            <section className="rounded-xl border border-gray-100 bg-gray-50/60 px-4 py-3">
              <div className="text-xs font-bold text-gray-700">确认后订单变化核对</div>
              {sourceDiffLoading ? (
                <div className="mt-2 flex items-center gap-2 text-xs text-gray-400"><Loader2 className="h-3.5 w-3.5 animate-spin" />正在比对当前同账期订单…</div>
              ) : sourceDiff?.available === false ? (
                <div className="mt-2 text-xs leading-5 text-gray-500">当前账号已不再属于本账本或已删除，无法读取新的同期订单；历史账单继续保留确认时快照。</div>
              ) : sourceDiff?.available && sourceDiff.changed ? (
                <div className="mt-2 text-xs leading-5 text-amber-700">确认后同期订单发生变化：营收差额 {settlementMoneyLabel(sourceDiff.gross_revenue_delta_cents)}，新增 {sourceDiff.added_order_ids?.length || 0} 笔、移除 {sourceDiff.removed_order_ids?.length || 0} 笔、变化 {sourceDiff.changed_order_ids?.length || 0} 笔。历史应收不会自动改动。</div>
              ) : sourceDiff?.available ? (
                <div className="mt-2 text-xs leading-5 text-emerald-700">当前同期订单与确认时记录一致。</div>
              ) : (
                <div className="mt-2 text-xs leading-5 text-gray-400">暂无源差额信息。</div>
              )}
            </section>
          )}

          {editable && (
            <section className="space-y-4 border-t border-gray-100 pt-5">
              <div>
                <h4 className="text-sm font-extrabold text-gray-950">本期扣减项</h4>
              <p className="mt-1 text-xs leading-5 text-gray-400">监控台营收按现有净销售口径读取。这里仅补充无关商品净收入和对方自己支付的擦亮费；最终金额以系统重新核算结果为准。</p>
              </div>
              <div className="grid gap-4 sm:grid-cols-2">
                <label>
                  <span className="mb-2 block text-xs font-bold text-gray-600">对方自付擦亮费（元）</span>
                  <input value={polishFee} onChange={(event) => { setPolishFee(event.target.value); setDirty(true); }} inputMode="decimal" className={FIELD_CLASS} placeholder="0.00" />
                </label>
                <label>
                  <span className="mb-2 block text-xs font-bold text-gray-600">擦亮费备注（可选）</span>
                  <input value={polishNote} onChange={(event) => { setPolishNote(event.target.value); setDirty(true); }} className={FIELD_CLASS} placeholder="例如：本期两次擦亮" />
                </label>
              </div>

              <div>
                <div className="mb-2 text-xs font-bold text-gray-600">无关商品净收入</div>
                <div className="grid grid-cols-3 rounded-xl bg-gray-100 p-1 sm:max-w-md">
                  {([['auto', '选择订单/商品'], ['manual', '手工汇总'], ['none', '仅用固定规则']] as const).map(([value, label]) => (
                    <button key={value} type="button" onClick={() => { setMode(value); setDirty(true); }} className={`settlement-touch min-h-11 rounded-lg px-2 text-xs font-bold ${mode === value ? 'bg-white text-gray-950 shadow-sm' : 'text-gray-500'}`}>{label}</button>
                  ))}
                </div>
              </div>

              {mode === 'manual' && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <label><span className="mb-2 block text-xs font-bold text-gray-600">手工核对合计（元）</span><input value={manualAmount} onChange={(event) => { setManualAmount(event.target.value); setDirty(true); }} inputMode="decimal" className={FIELD_CLASS} placeholder="0.00" /></label>
                  <label><span className="mb-2 block text-xs font-bold text-gray-600">核对备注</span><input value={manualNote} onChange={(event) => { setManualNote(event.target.value); setDirty(true); }} className={FIELD_CLASS} placeholder="金额大于 0 时必填" /></label>
                  <p className="text-[11px] leading-5 text-gray-400 sm:col-span-2">手工汇总模式与订单/商品选择互斥，且不会叠加账号固定排除项。</p>
                </div>
              )}

              {mode === 'auto' && (
                <div className="overflow-hidden rounded-xl border border-gray-200">
                  <div className="flex flex-col gap-3 border-b border-gray-100 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
                    <div><div className="text-xs font-bold text-gray-700">从本账期订单选择</div><div className="mt-1 text-[11px] text-gray-400">只展示商品、订单号与金额，不加载买家隐私。订单与商品重复覆盖时由系统按订单去重。</div></div>
                    <div className="flex rounded-lg bg-gray-100 p-1">
                      <button type="button" onClick={() => setSelectionView('orders')} className={`settlement-touch min-h-11 rounded-md px-3 text-xs font-bold ${selectionView === 'orders' ? 'bg-white shadow-sm' : 'text-gray-500'}`}>订单</button>
                      <button type="button" onClick={() => setSelectionView('items')} className={`settlement-touch min-h-11 rounded-md px-3 text-xs font-bold ${selectionView === 'items' ? 'bg-white shadow-sm' : 'text-gray-500'}`}>商品</button>
                    </div>
                  </div>
                  <div className="max-h-64 overflow-y-auto">
                    {selectionView === 'orders' ? (
                      selectableOrders.length ? selectableOrders.map((order) => {
                        const checked = orderIds.includes(order.order_id);
                        return <label key={order.order_id} className="flex cursor-pointer items-start gap-3 border-b border-gray-100 px-4 py-3 last:border-b-0 hover:bg-gray-50"><input type="checkbox" checked={checked} onChange={() => { setOrderIds((current) => checked ? current.filter((id) => id !== order.order_id) : [...current, order.order_id]); setDirty(true); }} className="mt-0.5 h-4 w-4 accent-[#111]" /><span className="min-w-0 flex-1"><span className="block truncate text-xs font-bold text-gray-800">{order.item_title || order.item_id || '未命名商品'}</span><span className="mt-1 block break-all text-[11px] text-gray-400">订单 {order.order_id}</span></span><span className="settlement-money max-w-[40%] text-right text-xs font-bold text-gray-700">{settlementMoneyLabel(order.amount_cents)}</span></label>;
                      }) : <div className="px-4 py-8 text-center text-sm text-gray-400">预览后会列出本账期可选择订单</div>
                    ) : (
                      selectableItems.length ? selectableItems.map((item) => {
                        const checked = itemIds.includes(item.item_id);
                        return <label key={item.item_id} className="flex cursor-pointer items-start gap-3 border-b border-gray-100 px-4 py-3 last:border-b-0 hover:bg-gray-50"><input type="checkbox" checked={checked} onChange={() => { setItemIds((current) => checked ? current.filter((id) => id !== item.item_id) : [...current, item.item_id]); setDirty(true); }} className="mt-0.5 h-4 w-4 accent-[#111]" /><span className="min-w-0 flex-1"><span className="block truncate text-xs font-bold text-gray-800">{item.item_title || item.item_id}</span><span className="mt-1 block text-[11px] text-gray-400">{item.order_count} 笔订单{item.has_missing_amount ? ' · 含金额待核对订单' : ''}</span></span><span className="settlement-money max-w-[40%] text-right text-xs font-bold text-gray-700">{settlementMoneyLabel(item.amount_cents)}</span></label>;
                      }) : <div className="px-4 py-8 text-center text-sm text-gray-400">预览后会列出本账期可选择商品</div>
                    )}
                  </div>
                </div>
              )}
            </section>
          )}

          {bill?.status === 'confirmed' && (
            <section className="space-y-4 border-t border-gray-100 pt-5">
              <div className="flex flex-wrap items-end justify-between gap-3">
                <div><h4 className="text-sm font-extrabold text-gray-950">分次收款</h4><p className="mt-1 text-xs text-gray-400">欠款只留在这张账单，不进入下一期分档。</p></div>
                <div className="text-xs text-gray-500">已收 <MoneyText cents={bill.received_cents} /> · 未收 <MoneyText cents={bill.outstanding_cents} /></div>
              </div>
              <div className="grid gap-2 sm:grid-cols-[160px_1fr_auto]">
                <input aria-label="本次收款金额" value={paymentAmount} onChange={(event) => setPaymentAmount(event.target.value)} inputMode="decimal" className={FIELD_CLASS} placeholder="本次收款（元）" />
                <input aria-label="收款备注" value={paymentNote} onChange={(event) => setPaymentNote(event.target.value)} className={FIELD_CLASS} placeholder="备注（可选）" />
                <button type="button" disabled={busy} onClick={() => void addReceipt()} className={PRIMARY_BUTTON}><Banknote className="h-4 w-4" />记一笔收款</button>
              </div>
              <div className="overflow-hidden rounded-xl border border-gray-100">
                {!bill.receipts?.length ? <div className="px-4 py-6 text-center text-sm text-gray-400">暂无收款记录</div> : bill.receipts.map((receipt) => (
                  <div key={receipt.id} className="flex flex-col gap-2 border-b border-gray-100 px-4 py-3 last:border-b-0 sm:flex-row sm:items-center">
                  <div className="min-w-0 flex-1"><div className={`settlement-money text-sm font-bold tabular-nums ${receipt.status === 'void' ? 'text-gray-400 line-through' : 'text-gray-900'}`}>{settlementMoneyLabel(receipt.amount_cents)}</div><div className="mt-1 break-words text-[11px] text-gray-400">{timestampLabel(receipt.created_at)}{receipt.note ? ` · ${receipt.note}` : ''}{receipt.status === 'void' ? ` · 已撤销${receipt.void_reason ? `：${receipt.void_reason}` : ''}` : ''}</div></div>
                    {receipt.status === 'active' && <button type="button" disabled={busy} onClick={() => void reverseReceipt(receipt)} className="settlement-touch inline-flex min-h-11 items-center justify-center gap-1.5 rounded-lg border border-red-100 px-3 text-xs font-bold text-red-600 hover:bg-red-50"><RotateCcw className="h-3.5 w-3.5" />撤销错误收款</button>}
                  </div>
                ))}
              </div>
            </section>
          )}

          {bill && bill.status !== 'void' && (
            <section className="border-t border-gray-100 pt-5">
              {!showVoid ? <button type="button" onClick={() => setShowVoid(true)} className="settlement-touch inline-flex min-h-11 items-center text-xs font-bold text-red-600 hover:text-red-700">作废这张账单…</button> : (
                <div className="rounded-xl border border-red-100 bg-red-50/60 p-4">
                  <div className="text-xs font-bold text-red-700">作废后保留审计记录，并允许重新生成本账期替代账单。</div>
                  <div className="mt-3 flex flex-col gap-2 sm:flex-row"><input value={voidReason} onChange={(event) => setVoidReason(event.target.value)} className={FIELD_CLASS} placeholder="填写作废原因" /><button type="button" disabled={busy} onClick={() => void voidBill()} className="inline-flex min-h-11 shrink-0 items-center justify-center rounded-xl bg-red-600 px-4 text-sm font-bold text-white hover:bg-red-700 disabled:opacity-50">确认作废</button><button type="button" onClick={() => { setShowVoid(false); setVoidReason(''); }} className={SECONDARY_BUTTON}>取消</button></div>
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </Modal>
  );
};

export const RuleTemplateModal: React.FC<{ template: SettlementRuleTemplate | null; onClose: () => void; onSaved: () => Promise<void> }> = ({ template, onClose, onSaved }) => {
  const [name, setName] = useState(template?.name || '');
  const [rows, setRows] = useState<Array<{ threshold: string; owner: string; partner: string }>>(() => template?.latest_tiers.length
    ? template.latest_tiers.map((tier) => ({ threshold: tier.up_to_cents == null ? '' : centsToYuanInput(tier.up_to_cents), owner: String(tier.owner_bps / 100), partner: String(tier.partner_bps / 100) }))
    : [{ threshold: '1000', owner: '40', partner: '60' }, { threshold: '', owner: '30', partner: '70' }]);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    if (!name.trim()) { pushToast('error', '请填写模板名称'); return; }
    const tiers: SettlementRuleTier[] = [];
    let previous: number | null = null;
    for (let index = 0; index < rows.length; index += 1) {
      const row = rows[index];
      const last = index === rows.length - 1;
      const upTo = row.threshold.trim() ? yuanInputToCents(row.threshold) : null;
      const owner = percentInputToBps(row.owner);
      const partner = percentInputToBps(row.partner);
      if (owner == null || partner == null || owner < 0 || partner < 0 || owner + partner !== 10_000) { pushToast('error', `第 ${index + 1} 档比例必须相加等于 100%`); return; }
      if (!last && (upTo == null || upTo <= 0)) { pushToast('error', `第 ${index + 1} 档请填写大于 0 的累计上限`); return; }
      if (last && upTo != null) { pushToast('error', '最后一档上限必须留空，表示以上部分'); return; }
      if (upTo != null && previous != null && upTo <= previous) { pushToast('error', '分档累计上限必须逐档递增'); return; }
      if (upTo != null) previous = upTo;
      tiers.push({ up_to_cents: upTo, owner_bps: owner, partner_bps: partner });
    }
    setSaving(true);
    try {
      if (template) await updateSettlementRule(template.id, { name: name.trim(), tiers, expected_revision: template.revision });
      else await createSettlementRule({ name: name.trim(), tiers });
      await onSaved();
      pushToast('success', template ? '分成模板新版本已保存' : '分成模板已创建');
      onClose();
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '分成模板保存失败');
    } finally { setSaving(false); }
  };

  return (
    <Modal title={template ? '编辑分成模板' : '新增分成模板'} subtitle="每档按累计上限做累进计算；最后一档只作用于超过前一档的部分。" onClose={onClose} maxWidth="max-w-2xl" footer={<div className="flex justify-end gap-2"><button type="button" onClick={onClose} className={SECONDARY_BUTTON}>取消</button><button type="button" disabled={saving} onClick={() => void save()} className={PRIMARY_BUTTON}>{saving && <Loader2 className="h-4 w-4 animate-spin" />}保存模板</button></div>}>
      <div className="space-y-5">
        <label><span className="mb-2 block text-xs font-bold text-gray-600">模板名称</span><input value={name} onChange={(event) => setName(event.target.value)} className={FIELD_CLASS} placeholder="例如：标准四六 / 超额三七" /></label>
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-3"><div><div className="text-xs font-bold text-gray-700">累进档位</div><div className="mt-1 text-[11px] text-gray-400">比例按百分比输入，系统会精确保存到万分之一。</div></div><button type="button" onClick={() => setRows((current) => [...current.slice(0, -1), { threshold: '', owner: '40', partner: '60' }, current[current.length - 1]])} className={SECONDARY_BUTTON}><Plus className="h-4 w-4" />插入一档</button></div>
          {rows.map((row, index) => {
            const last = index === rows.length - 1;
            return <div key={index} className="grid gap-2 rounded-xl border border-gray-100 bg-gray-50/60 p-3 sm:grid-cols-[1fr_1fr_1fr_auto] sm:items-end"><label><span className="mb-1.5 block text-[11px] font-bold text-gray-500">累计上限（元）</span><input value={row.threshold} disabled={last} onChange={(event) => setRows((current) => current.map((entry, i) => i === index ? { ...entry, threshold: event.target.value } : entry))} className={FIELD_CLASS} inputMode="decimal" placeholder={last ? '无上限' : '1000'} /></label><label><span className="mb-1.5 block text-[11px] font-bold text-gray-500">我方 %</span><input value={row.owner} onChange={(event) => setRows((current) => current.map((entry, i) => i === index ? { ...entry, owner: event.target.value } : entry))} className={FIELD_CLASS} inputMode="decimal" /></label><label><span className="mb-1.5 block text-[11px] font-bold text-gray-500">对方 %</span><input value={row.partner} onChange={(event) => setRows((current) => current.map((entry, i) => i === index ? { ...entry, partner: event.target.value } : entry))} className={FIELD_CLASS} inputMode="decimal" /></label><button type="button" aria-label={`删除第 ${index + 1} 档`} disabled={rows.length <= 1} onClick={() => setRows((current) => {
              const next = current.filter((_, i) => i !== index);
              if (!next.length) return next;
              return next.map((entry, i) => i === next.length - 1 ? { ...entry, threshold: '' } : entry);
            })} className="flex h-11 w-11 items-center justify-center rounded-xl text-gray-400 hover:bg-white hover:text-red-500 disabled:opacity-30"><X className="h-4 w-4" /></button></div>;
          })}
        </div>
      </div>
    </Modal>
  );
};

export const AccountBindingRow: React.FC<{ account: SettlementAccount; bootstrap: SettlementBootstrapResponse; onSaved: () => Promise<void> }> = ({ account, bootstrap, onSaved }) => {
  const effectiveFixed = account.assignment?.pending_assignment?.fixed_exclusions || account.assignment?.fixed_exclusions || { item_ids: [], order_ids: [] };
  const [anchor, setAnchor] = useState(account.schedule?.anchor_date || '');
  const [partner, setPartner] = useState(account.assignment?.pending_assignment?.partner || account.assignment?.partner || '');
  const [ruleId, setRuleId] = useState(account.assignment?.pending_assignment?.rule_template_id ? String(account.assignment.pending_assignment.rule_template_id) : account.assignment?.rule_template_id ? String(account.assignment.rule_template_id) : '');
  const [fixedItemIds, setFixedItemIds] = useState<string[]>(effectiveFixed.item_ids);
  const [fixedOrderIds, setFixedOrderIds] = useState<string[]>(effectiveFixed.order_ids);
  const [fixedOpen, setFixedOpen] = useState(false);
  const [fixedView, setFixedView] = useState<'items' | 'orders'>('items');
  const [fixedItems, setFixedItems] = useState<SettlementSelectableItem[]>([]);
  const [fixedOrders, setFixedOrders] = useState<SettlementSelectableOrder[]>([]);
  const [fixedLoaded, setFixedLoaded] = useState(false);
  const [fixedLoading, setFixedLoading] = useState(false);
  const [fixedError, setFixedError] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const nextFixed = account.assignment?.pending_assignment?.fixed_exclusions || account.assignment?.fixed_exclusions || { item_ids: [], order_ids: [] };
    setAnchor(account.schedule?.anchor_date || '');
    setPartner(account.assignment?.pending_assignment?.partner || account.assignment?.partner || '');
    setRuleId(account.assignment?.pending_assignment?.rule_template_id ? String(account.assignment.pending_assignment.rule_template_id) : account.assignment?.rule_template_id ? String(account.assignment.rule_template_id) : '');
    setFixedItemIds(nextFixed.item_ids);
    setFixedOrderIds(nextFixed.order_ids);
    setFixedItems([]);
    setFixedOrders([]);
    setFixedLoaded(false);
    setFixedError('');
  }, [account]);

  const loadFixedCandidates = async () => {
    if (!account.schedule || !account.current_period) {
      setFixedError('请先保存合作开始日，再从账期订单中选择固定排除项。');
      return;
    }
    setFixedLoading(true);
    setFixedError('');
    try {
      const starts = [account.current_period.period_start];
      if (!starts.includes(account.schedule.anchor_date)) starts.push(account.schedule.anchor_date);
      try {
        const history = await listSettlementBills({ account_id: account.account_id, limit: 20, offset: 0 });
        history.items.forEach((bill) => {
          if (!starts.includes(bill.period_start)) starts.push(bill.period_start);
        });
      } catch {
        // Current-period preview still provides useful candidates when history is unavailable.
      }
      const itemMap = new Map<string, SettlementSelectableItem>();
      const orderMap = new Map<string, SettlementSelectableOrder>();
      let lastError = '';
      for (const periodStart of starts.slice(0, 8)) {
        try {
          const result = await previewSettlementPeriod(account.account_id, {
            period_start: periodStart,
            exclusion: { mode: 'none' },
            polish_fee_cents: 0,
          });
          (result.preview.source.selectable_items || []).forEach((item) => itemMap.set(item.item_id, item));
          (result.preview.source.selectable_orders || []).forEach((order) => orderMap.set(order.order_id, order));
        } catch (error) {
          lastError = error instanceof Error ? error.message : '账期候选加载失败';
        }
      }
      setFixedItems([...itemMap.values()]);
      setFixedOrders([...orderMap.values()]);
      setFixedLoaded(true);
      if (!itemMap.size && !orderMap.size && lastError) setFixedError(lastError);
    } finally {
      setFixedLoading(false);
    }
  };

  const toggleFixed = () => {
    const next = !fixedOpen;
    setFixedOpen(next);
    if (next && !fixedLoaded && !fixedLoading) void loadFixedCandidates();
  };

  const sameIds = (left: string[], right: string[]) => {
    const a = [...new Set(left)].sort();
    const b = [...new Set(right)].sort();
    return a.length === b.length && a.every((value, index) => value === b[index]);
  };

  const save = async () => {
    if (!anchor || !partner.trim() || !ruleId) { pushToast('error', `${account.account_name}：请完整填写合作开始日、合作人和分成模板`); return; }
    setSaving(true);
    try {
      let latest = account;
      if (anchor !== account.schedule?.anchor_date) {
        latest = (await updateSettlementSchedule(account.account_id, { anchor_date: anchor, expected_revision: account.schedule?.revision ?? 0 })).account;
      }
      const currentFixed = latest.assignment?.pending_assignment?.fixed_exclusions || latest.assignment?.fixed_exclusions || { item_ids: [], order_ids: [] };
      const nextFixed = {
        item_ids: Array.from(new Set<string>(fixedItemIds)).sort(),
        order_ids: Array.from(new Set<string>(fixedOrderIds)).sort(),
      };
      const effectivePartner = latest.assignment?.pending_assignment?.partner || latest.assignment?.partner;
      const effectiveRuleId = latest.assignment?.pending_assignment?.rule_template_id || latest.assignment?.rule_template_id;
      const assignmentChanged = partner.trim() !== effectivePartner
        || Number(ruleId) !== effectiveRuleId
        || !sameIds(nextFixed.item_ids, currentFixed.item_ids)
        || !sameIds(nextFixed.order_ids, currentFixed.order_ids);
      if (assignmentChanged || !latest.assignment) {
        const payload: SettlementAssignmentRequest = {
          partner: partner.trim(),
          rule_template_id: Number(ruleId),
          fixed_exclusions: nextFixed,
          expected_revision: latest.schedule?.revision ?? account.schedule?.revision ?? 0,
        };
        await updateSettlementAssignment(account.account_id, payload);
      }
      await onSaved();
      pushToast('success', `${account.account_name} 的结算配置已保存`);
    } catch (error) {
      pushToast('error', error instanceof Error ? error.message : '账号结算配置保存失败');
    } finally { setSaving(false); }
  };

  const visibleItemIds = new Set(fixedItems.map((item) => item.item_id));
  const visibleOrderIds = new Set(fixedOrders.map((order) => order.order_id));
  const hiddenFixedCount = fixedItemIds.filter((id) => !visibleItemIds.has(id)).length + fixedOrderIds.filter((id) => !visibleOrderIds.has(id)).length;
  const fixedCount = fixedItemIds.length + fixedOrderIds.length;

  return (
    <div className="border-b border-gray-100 last:border-b-0">
      <div className="grid gap-3 px-4 py-4 lg:grid-cols-[minmax(150px,1fr)_150px_minmax(150px,1fr)_minmax(190px,1.2fr)_auto] lg:items-end">
        <div className="min-w-0"><div className="truncate text-sm font-bold text-gray-900" title={account.account_name}>{account.account_name}</div><div className={`mt-1 text-[11px] font-medium ${account.configured ? 'text-emerald-600' : 'text-amber-700'}`}>{account.configured ? '已配置' : '待配置'}</div>{account.assignment?.pending_assignment && <div className="mt-1 text-[11px] text-blue-600">下期合作配置：{account.assignment.pending_assignment.partner}</div>}{account.assignment?.next_rule && <div className="mt-1 text-[11px] text-blue-600">下期规则：{account.assignment.next_rule.name} v{account.assignment.next_rule.version}</div>}</div>
        <label><span className="mb-1.5 block text-[11px] font-bold text-gray-400 lg:hidden">合作开始日</span><input type="date" value={anchor} onChange={(event) => setAnchor(event.target.value)} className={FIELD_CLASS} aria-label={`${account.account_name} 合作开始日`} /></label>
        <label><span className="mb-1.5 block text-[11px] font-bold text-gray-400 lg:hidden">合作人</span><input list="settlement-partners" value={partner} onChange={(event) => setPartner(event.target.value)} className={FIELD_CLASS} placeholder="输入合作人名称" aria-label={`${account.account_name} 合作人`} /></label>
        <label><span className="mb-1.5 block text-[11px] font-bold text-gray-400 lg:hidden">分成模板</span><select value={ruleId} onChange={(event) => setRuleId(event.target.value)} className={FIELD_CLASS} aria-label={`${account.account_name} 分成模板`}><option value="">选择分成模板</option>{bootstrap.rule_templates.map((template) => <option key={template.id} value={template.id}>{template.name} · v{template.latest_version}</option>)}</select></label>
        <div className="flex flex-wrap gap-2 lg:flex-col">
          <button type="button" disabled={saving} onClick={() => void save()} className={SECONDARY_BUTTON}>{saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}保存</button>
          <button type="button" onClick={toggleFixed} className="settlement-touch inline-flex min-h-11 items-center justify-center gap-1.5 rounded-lg px-2 text-xs font-bold text-gray-500 hover:bg-gray-100 hover:text-gray-900" aria-expanded={fixedOpen}><ChevronDown className={`h-3.5 w-3.5 transition-transform ${fixedOpen ? 'rotate-180' : ''}`} />固定排除 {fixedCount ? `(${fixedCount})` : ''}</button>
        </div>
      </div>
      {fixedOpen && (
        <div className="border-t border-gray-100 bg-gray-50/50 px-4 py-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div><div className="text-xs font-bold text-gray-800">固定无关商品 / 订单</div><div className="mt-1 text-[11px] leading-5 text-gray-400">从该账号近期账期候选中勾选。首次配置从合作开始日生效；已有配置的修改从下一固定月内账期生效。本期详情选择与固定规则会按订单去重。</div></div>
            <div className="flex shrink-0 rounded-lg bg-gray-100 p-1"><button type="button" onClick={() => setFixedView('items')} className={`settlement-touch min-h-11 rounded-md px-3 text-xs font-bold ${fixedView === 'items' ? 'bg-white shadow-sm' : 'text-gray-500'}`}>按商品</button><button type="button" onClick={() => setFixedView('orders')} className={`settlement-touch min-h-11 rounded-md px-3 text-xs font-bold ${fixedView === 'orders' ? 'bg-white shadow-sm' : 'text-gray-500'}`}>按订单</button></div>
          </div>
          {fixedLoading ? <div className="flex items-center justify-center gap-2 py-8 text-xs text-gray-400"><Loader2 className="h-4 w-4 animate-spin" />正在读取近期账期候选…</div> : fixedError ? <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-700">{fixedError}</div> : (
            <div className="mt-3 max-h-56 overflow-y-auto rounded-xl border border-gray-200 bg-white">
              {fixedView === 'items' ? (fixedItems.length ? fixedItems.map((item) => {
                const checked = fixedItemIds.includes(item.item_id);
                return <label key={item.item_id} className="flex cursor-pointer items-start gap-3 border-b border-gray-100 px-4 py-3 last:border-b-0 hover:bg-gray-50"><input type="checkbox" checked={checked} onChange={() => setFixedItemIds((current) => checked ? current.filter((id) => id !== item.item_id) : [...current, item.item_id])} className="mt-0.5 h-4 w-4 accent-[#111]" /><span className="min-w-0 flex-1"><span className="block truncate text-xs font-bold text-gray-800">{item.item_title || '未命名商品'}</span><span className="mt-1 block text-[11px] text-gray-400">近期 {item.order_count} 笔订单{item.has_missing_amount ? ' · 含金额待核对订单' : ''}</span></span><span className="settlement-money max-w-[40%] text-right text-xs font-bold text-gray-700">{settlementMoneyLabel(item.amount_cents)}</span></label>;
              }) : <div className="px-4 py-7 text-center text-xs text-gray-400">近期账期暂无可选商品</div>) : (fixedOrders.length ? fixedOrders.map((order) => {
                const checked = fixedOrderIds.includes(order.order_id);
                return <label key={order.order_id} className="flex cursor-pointer items-start gap-3 border-b border-gray-100 px-4 py-3 last:border-b-0 hover:bg-gray-50"><input type="checkbox" checked={checked} onChange={() => setFixedOrderIds((current) => checked ? current.filter((id) => id !== order.order_id) : [...current, order.order_id])} className="mt-0.5 h-4 w-4 accent-[#111]" /><span className="min-w-0 flex-1"><span className="block truncate text-xs font-bold text-gray-800">{order.item_title || order.item_id || '未命名商品'}</span><span className="mt-1 block break-all text-[11px] text-gray-400">订单 {order.order_id}</span></span><span className="settlement-money max-w-[40%] text-right text-xs font-bold text-gray-700">{settlementMoneyLabel(order.amount_cents)}</span></label>;
              }) : <div className="px-4 py-7 text-center text-xs text-gray-400">近期账期暂无可选订单</div>)}
            </div>
          )}
          {hiddenFixedCount > 0 && <div className="mt-2 text-[11px] leading-5 text-gray-400">另有 {hiddenFixedCount} 个已保存固定项未出现在这些近期候选中；本次保存会继续保留，避免误删。</div>}
        </div>
      )}
    </div>
  );
};

const fetchAllBills = async (query: Omit<SettlementBillListQuery, 'limit' | 'offset'> = {}): Promise<SettlementBill[]> => {
  const first = await listSettlementBills({ ...query, limit: 100, offset: 0 });
  const items = [...first.items];
  for (let offset = items.length; offset < first.total; offset += 100) {
    const next = await listSettlementBills({ ...query, limit: 100, offset });
    items.push(...next.items);
    if (!next.items.length) break;
  }
  return items;
};

const currentRowKey = (row: CurrentRow): string => `${row.account.account_id}:${row.period?.period_start || 'unset'}`;

const quickEditFromRow = (row: CurrentRow): QuickRowEdit => {
  const input = row.bill ? billPreviewInput(row.bill) : row.input;
  return {
    polishFee: row.bill ? centsToYuanInput(input.polish_fee_cents) : '',
    polishReviewed: Boolean(row.bill),
    mode: input.exclusion.mode,
    manualAmount: row.bill && input.exclusion.mode === 'manual' ? centsToYuanInput(input.exclusion.manual_amount_cents) : '',
    manualReviewed: Boolean(row.bill && input.exclusion.mode === 'manual'),
    manualNote: row.bill && input.exclusion.mode === 'manual' ? input.exclusion.manual_note : '',
    selected: false,
    dirty: false,
    error: '',
  };
};

const quickEditComplete = (edit: QuickRowEdit | undefined): boolean => {
  if (!edit?.polishReviewed || !edit.polishFee.trim()) return false;
  if (edit.mode !== 'manual') return true;
  if (!edit.manualReviewed || !edit.manualAmount.trim()) return false;
  const manual = yuanInputToCents(edit.manualAmount);
  return manual != null && manual >= 0 && (manual === 0 || Boolean(edit.manualNote.trim()));
};

const buildQuickInput = (row: CurrentRow, edit: QuickRowEdit): { input: SettlementPreviewRequest | null; error: string } => {
  if (!row.period) return { input: null, error: '账期未设置' };
  if (!edit.polishReviewed || !edit.polishFee.trim()) return { input: null, error: '请核对擦亮费；确认为 0 也要明确输入 0' };
  const polish = yuanInputToCents(edit.polishFee);
  if (polish == null || polish < 0) return { input: null, error: '擦亮费请输入不小于 0、最多两位小数的金额' };

  let exclusion: SettlementExclusionInput;
  if (edit.mode === 'manual') {
    if (!edit.manualReviewed || !edit.manualAmount.trim()) return { input: null, error: '请核对手工无关收入；确认为 0 也要明确输入 0' };
    const manual = yuanInputToCents(edit.manualAmount);
    if (manual == null || manual < 0) return { input: null, error: '手工无关收入请输入不小于 0、最多两位小数的金额' };
    if (manual > 0 && !edit.manualNote.trim()) return { input: null, error: '手工无关收入大于 0 时必须填写核对备注' };
    exclusion = { mode: 'manual', manual_amount_cents: manual, manual_note: edit.manualNote.trim() };
  } else if (edit.mode === 'none') {
    exclusion = { mode: 'none' };
  } else {
    const sourceInput = row.bill ? billPreviewInput(row.bill).exclusion : row.input.exclusion;
    exclusion = sourceInput.mode === 'auto'
      ? { mode: 'auto', item_ids: sourceInput.item_ids, order_ids: sourceInput.order_ids }
      : { mode: 'auto', item_ids: [], order_ids: [] };
  }
  return {
    input: {
      period_start: row.period.period_start,
      exclusion,
      polish_fee_cents: polish,
      polish_fee_note: row.bill?.polish_fee_note || row.input.polish_fee_note || undefined,
    },
    error: '',
  };
};

const halfUpBpsShare = (amountCents: number, bps: number): number => {
  const numerator = BigInt(amountCents) * BigInt(bps);
  return Number((numerator + 5_000n) / 10_000n);
};

export const calculateSettlementOwnerShareCents = (
  settlementBaseCents: number,
  tiers: SettlementRuleTier[],
): number | null => {
  if (!Number.isSafeInteger(settlementBaseCents) || settlementBaseCents < 0 || !tiers.length) return null;
  let remaining = settlementBaseCents;
  let previousUpper = 0;
  let total = 0;
  for (const tier of tiers) {
    if (remaining <= 0) break;
    const capacity = tier.up_to_cents == null ? remaining : Math.max(0, tier.up_to_cents - previousUpper);
    const amount = Math.min(remaining, capacity);
    total += halfUpBpsShare(amount, tier.owner_bps);
    if (!Number.isSafeInteger(total)) return null;
    remaining -= amount;
    if (tier.up_to_cents != null) previousUpper = tier.up_to_cents;
  }
  return remaining === 0 ? total : null;
};

const quickTrialOwnerShare = (row: CurrentRow, edit: QuickRowEdit): number | null => {
  const source = row.bill || row.preview;
  if (!source || source.gross_revenue_cents == null) return null;
  const polish = yuanInputToCents(edit.polishFee);
  if (polish == null || polish < 0) return null;
  const originalMode = row.bill ? billPreviewInput(row.bill).exclusion.mode : row.input.exclusion.mode;
  let exclusion: number | null = null;
  if (edit.mode === 'manual') {
    exclusion = yuanInputToCents(edit.manualAmount);
  } else if (edit.mode === originalMode) {
    exclusion = source.exclusion_cents;
  }
  if (exclusion == null || exclusion < 0) return null;
  const base = source.gross_revenue_cents - exclusion - polish;
  const tiers = row.preview?.config.rule_tiers || row.bill?.rule.tiers || row.account.assignment?.current_rule?.tiers || [];
  return calculateSettlementOwnerShareCents(base, tiers);
};

export const allocateSettlementTransferOldestFirst = (
  bills: Array<Pick<SettlementBill, 'id' | 'period_start' | 'outstanding_cents'>>,
  amountCents: number,
): Record<number, number> => {
  let remaining = Math.max(0, amountCents);
  const allocation: Record<number, number> = {};
  [...bills]
    .filter((bill) => typeof bill.outstanding_cents === 'number' && bill.outstanding_cents > 0)
    .sort((left, right) => left.period_start.localeCompare(right.period_start) || left.id - right.id)
    .forEach((bill) => {
      const value = Math.min(remaining, bill.outstanding_cents as number);
      allocation[bill.id] = value;
      remaining -= value;
    });
  return allocation;
};

const PENDING_TRANSFER_STORAGE_VERSION = 1;

type PersistedPendingTransfer = {
  version: typeof PENDING_TRANSFER_STORAGE_VERSION;
  user_id: number;
  partner_key: string;
  partner_name: string;
  payload: SettlementTransferRequest;
};

const pendingTransferStorageKey = (userId: number, partnerKey: string): string =>
  `settlement:pending-transfer:v${PENDING_TRANSFER_STORAGE_VERSION}:${userId}:${encodeURIComponent(partnerKey)}`;

const isSettlementTransferRequest = (value: unknown, partnerKey: string): value is SettlementTransferRequest => {
  if (!value || typeof value !== 'object') return false;
  const payload = value as Partial<SettlementTransferRequest>;
  return payload.partner_key === partnerKey
    && typeof payload.idempotency_key === 'string'
    && Boolean(payload.idempotency_key)
    && Number.isSafeInteger(payload.amount_cents)
    && (payload.amount_cents as number) > 0
    && Array.isArray(payload.allocations)
    && payload.allocations.every((entry) => Boolean(entry)
      && typeof entry === 'object'
      && Number.isSafeInteger(entry.bill_id)
      && Number.isSafeInteger(entry.amount_cents)
      && Number.isSafeInteger(entry.expected_outstanding_cents));
};

const readPendingTransferRecord = (userId: number, partnerKey: string): PersistedPendingTransfer | null => {
  try {
    const stored = sessionStorage.getItem(pendingTransferStorageKey(userId, partnerKey));
    if (!stored) return null;
    const parsed = JSON.parse(stored) as Partial<PersistedPendingTransfer>;
    if (parsed.version !== PENDING_TRANSFER_STORAGE_VERSION
      || parsed.user_id !== userId
      || parsed.partner_key !== partnerKey
      || !isSettlementTransferRequest(parsed.payload, partnerKey)) return null;
    return {
      version: PENDING_TRANSFER_STORAGE_VERSION,
      user_id: userId,
      partner_key: partnerKey,
      partner_name: typeof parsed.partner_name === 'string' && parsed.partner_name.trim() ? parsed.partner_name : partnerKey,
      payload: parsed.payload,
    };
  } catch {
    return null;
  }
};

const readPendingTransfer = (userId: number, partnerKey: string): SettlementTransferRequest | null =>
  readPendingTransferRecord(userId, partnerKey)?.payload || null;

const listPendingTransferTargets = (userId: number): MonthlyReceiveMoneyTarget[] => {
  try {
    const prefix = `settlement:pending-transfer:v${PENDING_TRANSFER_STORAGE_VERSION}:${userId}:`;
    const targets: MonthlyReceiveMoneyTarget[] = [];
    for (let index = 0; index < sessionStorage.length; index += 1) {
      const key = sessionStorage.key(index);
      if (!key?.startsWith(prefix)) continue;
      const encodedPartner = key.slice(prefix.length);
      let partnerKey = encodedPartner;
      try { partnerKey = decodeURIComponent(encodedPartner); } catch { /* keep encoded key for validation failure */ }
      const stored = readPendingTransferRecord(userId, partnerKey);
      if (!stored) continue;
      targets.push({
        partnerKey: stored.partner_key,
        partnerName: stored.partner_name,
        defaultAmountCents: stored.payload.amount_cents,
        currentDueCents: 0,
        oldDebtCents: 0,
      });
    }
    return targets;
  } catch {
    return [];
  }
};

const persistPendingTransfer = (
  userId: number,
  partnerKey: string,
  partnerName: string,
  payload: SettlementTransferRequest,
): boolean => {
  try {
    const stored: PersistedPendingTransfer = {
      version: PENDING_TRANSFER_STORAGE_VERSION,
      user_id: userId,
      partner_key: partnerKey,
      partner_name: partnerName,
      payload,
    };
    sessionStorage.setItem(pendingTransferStorageKey(userId, partnerKey), JSON.stringify(stored));
    return sessionStorage.getItem(pendingTransferStorageKey(userId, partnerKey)) === JSON.stringify(stored);
  } catch {
    return false;
  }
};

const clearPendingTransfer = (userId: number | null, partnerKey: string) => {
  if (userId == null) return;
  try {
    sessionStorage.removeItem(pendingTransferStorageKey(userId, partnerKey));
  } catch {
    // Best effort only; a successfully replayed server request stays idempotent even if browser storage is unavailable.
  }
};

const PaymentProgressBar: React.FC<{ received: number; outstanding: number | null; compact?: boolean }> = ({ received, outstanding, compact }) => {
  const total = outstanding == null ? null : received + outstanding;
  const percent = total && total > 0 ? Math.max(0, Math.min(100, (received / total) * 100)) : outstanding === 0 ? 100 : 0;
  return (
    <div className={compact ? 'w-28' : 'w-full'}>
      <div className="h-1.5 overflow-hidden rounded-full bg-gray-100">
        <div className="h-full rounded-full bg-[#FFE815] transition-[width]" style={{ width: `${percent}%` }} />
      </div>
      {!compact && <div className="mt-1 text-[11px] text-gray-400">已收 {settlementMoneyLabel(received)} · 未收 {settlementMoneyLabel(outstanding)}</div>}
    </div>
  );
};

const BatchReviewModal: React.FC<{
  items: BatchReviewItem[];
  onItemsChange: (items: BatchReviewItem[]) => void;
  onBillConfirmed: (key: string, bill: SettlementBill) => void;
  onClose: () => void;
}> = ({ items, onItemsChange, onBillConfirmed, onClose }) => {
  const itemsRef = useRef(items);
  const [busy, setBusy] = useState(false);
  const [busyKey, setBusyKey] = useState('');

  useEffect(() => { itemsRef.current = items; }, [items]);

  const replaceItem = (key: string, update: (item: BatchReviewItem) => BatchReviewItem) => {
    const next = itemsRef.current.map((item) => item.key === key ? update(item) : item);
    itemsRef.current = next;
    onItemsChange(next);
  };

  const confirmSavedItem = async (item: BatchReviewItem) => {
    if (!item.bill || item.status !== 'ready') return;
    try {
      const confirmed = (await confirmSettlementBill(item.bill.id, {
        bill_revision: item.bill.revision,
        source_revision: item.bill.source.source_revision,
        source_fingerprint: item.bill.source.source_fingerprint,
      })).bill;
      replaceItem(item.key, (entry) => ({ ...entry, bill: confirmed, status: 'confirmed', error: '' }));
      onBillConfirmed(item.key, confirmed);
    } catch (error) {
      const message = error instanceof Error ? error.message : '确认失败，请重新核对该账号';
      replaceItem(item.key, (entry) => ({ ...entry, status: 'failed', error: `${message}。未自动重算或覆盖草稿，请重新核对后再确认。` }));
    }
  };

  const confirmOne = async (item: BatchReviewItem) => {
    if (busy) return;
    setBusy(true);
    setBusyKey(item.key);
    try { await confirmSavedItem(item); }
    finally { setBusyKey(''); setBusy(false); }
  };

  const confirmAll = async () => {
    if (busy) return;
    const ready = itemsRef.current.filter((item) => item.status === 'ready' && item.bill);
    if (!ready.length) return;
    setBusy(true);
    try {
      for (const item of ready) {
        setBusyKey(item.key);
        await confirmSavedItem(item);
      }
    } finally {
      setBusyKey('');
      setBusy(false);
    }
  };

  const readyCount = items.filter((item) => item.status === 'ready' && item.bill).length;

  return (
    <Modal
      title="最终金额核对"
      subtitle="下面是服务端按刚才输入重新预览并保存后的最终草稿。确认只冻结这些金额，不代表已经收款；确认失败不会自动重算。"
      onClose={() => { if (!busy) onClose(); }}
      maxWidth="max-w-4xl"
      footer={<div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between"><div className="text-xs text-gray-500">可确认 {readyCount} 张 · 已确认 {items.filter((item) => item.status === 'confirmed').length} 张</div><div className="flex flex-wrap justify-end gap-2"><button type="button" disabled={busy} onClick={onClose} className={SECONDARY_BUTTON}>关闭核对单</button><button type="button" disabled={busy || readyCount === 0} onClick={() => void confirmAll()} className={PRIMARY_BUTTON}>{busy && !busyKey ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}确认以上 {readyCount} 张账单</button></div></div>}
    >
      <div className="space-y-3">
        {items.map((item) => (
          <div key={item.key} className={`rounded-[16px] border p-4 ${item.status === 'confirmed' ? 'border-emerald-100 bg-emerald-50/50' : item.status === 'failed' ? 'border-amber-200 bg-amber-50/60' : 'border-gray-100 bg-white'}`}>
            <div className="flex flex-col gap-3">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between"><div className="min-w-0"><div className="font-extrabold text-gray-950">{item.accountName}</div><div className="mt-1 text-xs text-gray-400">{item.periodLabel}{item.bill?.partner ? ` · 合作人 ${item.bill.partner}` : ''}</div></div><div className="shrink-0">{item.status === 'confirmed' ? <span className="inline-flex min-h-10 items-center text-xs font-bold text-emerald-700">已确认</span> : item.status === 'failed' ? <span className="inline-flex min-h-10 items-center text-xs font-bold text-amber-700">需重新核对</span> : <button type="button" disabled={busy} onClick={() => void confirmOne(item)} className={PRIMARY_BUTTON}>{busyKey === item.key ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}确认这张</button>}</div></div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                {[['监控台营收', item.bill?.gross_revenue_cents ?? item.preview?.gross_revenue_cents], ['无关收入', item.bill?.exclusion_cents ?? item.preview?.exclusion_cents], ['擦亮费', item.bill?.polish_fee_cents ?? item.preview?.polish_fee_cents], ['扣减后基数', item.bill?.settlement_base_cents ?? item.preview?.settlement_base_cents], ['我方应收', item.bill?.owner_share_cents ?? item.preview?.owner_share_cents]].map(([label, value]) => <div className="min-w-0" key={String(label)}><div className="text-[11px] text-gray-400">{label}</div><div className={`settlement-money mt-1 text-sm ${label === '我方应收' ? 'font-extrabold text-gray-950' : 'font-bold text-gray-800'}`}>{settlementMoneyLabel(value as number | null | undefined)}</div></div>)}
                <div><div className="text-[11px] text-gray-400">分成规则</div><div className="mt-1 text-xs font-bold leading-5 text-gray-800">{item.bill?.rule.name || item.preview?.config.rule_name || '待核对'}</div></div>
              </div>
              {item.error && <div className="text-xs font-medium leading-5 text-amber-700">{item.error}</div>}
            </div>
          </div>
        ))}
      </div>
    </Modal>
  );
};

export const PartnerTransferModal: React.FC<{
  partnerKey: string;
  partnerName: string;
  defaultAmountCents?: number;
  currentDueCents?: number;
  oldDebtCents?: number;
  onClose: () => void;
  onChanged: () => Promise<void>;
}> = ({ partnerKey, partnerName, defaultAmountCents, currentDueCents, oldDebtCents, onClose, onChanged }) => {
  const [bills, setBills] = useState<SettlementBill[]>([]);
  const [loading, setLoading] = useState(true);
  const [amount, setAmount] = useState('');
  const [note, setNote] = useState('');
  const [allocations, setAllocations] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [retryPayload, setRetryPayload] = useState<SettlementTransferRequest | null>(null);
  const [retryUserId, setRetryUserId] = useState<number | null>(null);
  const idempotencyKeyRef = useRef<string | null>(null);
  const retryIdentityPromiseRef = useRef<Promise<number | null> | null>(null);

  const resolveRetryUserId = useCallback((): Promise<number | null> => {
    if (retryUserId != null) return Promise.resolve(retryUserId);
    if (!retryIdentityPromiseRef.current) {
      retryIdentityPromiseRef.current = verifyToken()
        .then((identity) => identity.authenticated ? identity.user_id : null)
        .catch(() => null);
    }
    return retryIdentityPromiseRef.current.then((userId) => {
      if (userId != null) setRetryUserId(userId);
      return userId;
    });
  }, [retryUserId]);

  const loadPartnerBills = useCallback(async () => {
    setLoading(true);
    try {
      const items = await fetchAllBills({ partner_key: partnerKey, status: 'confirmed' });
      setBills(items.sort((left, right) => left.period_start.localeCompare(right.period_start) || left.id - right.id));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '合作人账单加载失败');
    } finally {
      setLoading(false);
    }
  }, [partnerKey]);

  useEffect(() => {
    void loadPartnerBills();
  }, [loadPartnerBills]);

  useEffect(() => {
    let cancelled = false;
    void resolveRetryUserId().then((userId) => {
      if (cancelled || userId == null) return;
      const restored = readPendingTransfer(userId, partnerKey);
      if (!restored) return;
      idempotencyKeyRef.current = restored.idempotency_key;
      setRetryPayload(restored);
      setAmount(centsToYuanInput(restored.amount_cents));
      setNote(restored.note || '');
      setAllocations(Object.fromEntries(restored.allocations.map((entry) => [entry.bill_id, centsToYuanInput(entry.amount_cents)])));
      setError('检测到刷新前结果不明确的收款。金额和分配已锁定，请重试同一笔收款确认结果。');
    });
    return () => { cancelled = true; };
  }, [partnerKey, resolveRetryUserId]);

  const outstandingBills = bills.filter((bill) => typeof bill.outstanding_cents === 'number' && (bill.outstanding_cents as number) > 0);
  const totalOutstanding = outstandingBills.reduce((sum, bill) => sum + (bill.outstanding_cents || 0), 0);
  const allocationCents = Object.fromEntries((Object.entries(allocations) as Array<[string, string]>).map(([key, value]) => [Number(key), yuanInputToCents(value) ?? -1]));
  const allocatedTotal = Object.values(allocationCents).reduce((sum, value) => sum + Math.max(0, value), 0);
  const amountCents = yuanInputToCents(amount);

  useEffect(() => {
    if (loading || retryPayload || amount.trim() || totalOutstanding <= 0 || typeof defaultAmountCents !== 'number' || defaultAmountCents <= 0) return;
    const suggested = Math.min(defaultAmountCents, totalOutstanding);
    if (suggested <= 0) return;
    setAmount(centsToYuanInput(suggested));
    const next = allocateSettlementTransferOldestFirst(outstandingBills, suggested);
    setAllocations(Object.fromEntries(outstandingBills.map((bill) => [bill.id, centsToYuanInput(next[bill.id] || 0)])));
  }, [amount, defaultAmountCents, loading, outstandingBills, retryPayload, totalOutstanding]);

  const safeClose = () => {
    if (busy) return;
    if (retryPayload) {
      pushToast('error', '这笔收款的提交结果尚未确认，请先重试同一笔收款，避免重复记账。');
      return;
    }
    onClose();
  };

  const autoAllocate = (nextAmount: string) => {
    setAmount(nextAmount);
    const cents = yuanInputToCents(nextAmount);
    if (cents == null || cents < 0) return;
    const next = allocateSettlementTransferOldestFirst(outstandingBills, cents);
    setAllocations(Object.fromEntries(outstandingBills.map((bill) => [bill.id, centsToYuanInput(next[bill.id] || 0)])));
  };

  const submit = async () => {
    let payload = retryPayload;
    if (!payload) {
      if (amountCents == null || amountCents <= 0) { setError('请输入本次实际收到的金额'); return; }
      if (amountCents > totalOutstanding) { setError('实际收到金额不能超过该合作人当前全部未收'); return; }
      const invalidBill = outstandingBills.find((bill) => {
        const value = allocationCents[bill.id] ?? 0;
        return value < 0 || value > (bill.outstanding_cents || 0);
      });
      if (invalidBill) { setError(`${invalidBill.account_name} 的分配金额无效或超过未收余额`); return; }
      if (allocatedTotal !== amountCents) { setError('各账单分配合计必须与本次实际收到金额完全一致'); return; }
      if (!idempotencyKeyRef.current) {
        const random = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
        idempotencyKeyRef.current = `settlement-transfer-${partnerKey}-${random}`;
      }
      payload = {
        partner_key: partnerKey,
        idempotency_key: idempotencyKeyRef.current,
        amount_cents: amountCents,
        note: note.trim() || undefined,
        allocations: outstandingBills
          .map((bill) => ({ bill_id: bill.id, amount_cents: allocationCents[bill.id] || 0, expected_outstanding_cents: bill.outstanding_cents as number }))
          .filter((entry) => entry.amount_cents > 0),
      };
    }

    const userId = retryUserId ?? await resolveRetryUserId();
    if (userId == null) {
      setError('无法确认当前登录用户，已停止发送收款。请刷新登录状态后重试。');
      return;
    }
    if (!persistPendingTransfer(userId, partnerKey, partnerName, payload)) {
      setError('无法保存本次收款的安全重试信息，已停止发送。请检查浏览器存储权限后重试。');
      return;
    }
    setRetryUserId(userId);
    setRetryPayload(payload);
    setBusy(true);
    setError('');
    let response;
    try {
      response = await addSettlementTransfer(payload);
    } catch (reason) {
      const explicitRejection = reason instanceof ApiRequestError
        && [400, 404, 409, 422].includes(reason.status)
        && Boolean(reason.code);
      if (explicitRejection) {
        clearPendingTransfer(userId, partnerKey);
        setRetryPayload(null);
        idempotencyKeyRef.current = null;
        setAllocations({});
        setError(`${reason.message}。这次请求已被服务端明确拒绝，没有按未知结果锁定；请按最新未收重新分配。`);
        await loadPartnerBills();
      } else {
        setError(`${reason instanceof Error ? reason.message : '收款提交失败'}。提交结果暂不明确，请重试同一笔收款；系统会避免重复记账。`);
      }
      setBusy(false);
      return;
    }
    clearPendingTransfer(userId, partnerKey);
    setRetryPayload(null);
    idempotencyKeyRef.current = null;
    setBusy(false);
    pushToast('success', response.replayed ? '已确认这笔收款，未重复记账' : '收款已按账单分配登记');
    try {
      await onChanged();
    } catch {
      pushToast('error', '收款已成功登记，但当前页面刷新失败；请稍后手动刷新查看最新余额。');
    }
    onClose();
  };

  return (
    <Modal
      title="收到钱了"
      subtitle={`${partnerName} · 实际到账后登记；只分配到已确认账单。`}
      onClose={safeClose}
      maxWidth="max-w-4xl"
      footer={<div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between"><div className="text-xs text-gray-500">分配 {settlementMoneyLabel(allocatedTotal)} / 实收 {settlementMoneyLabel(amountCents)}</div><div className="flex gap-2"><button type="button" disabled={busy} onClick={safeClose} className={SECONDARY_BUTTON}>{retryPayload ? '暂不能关闭' : '取消'}</button><button type="button" disabled={busy || loading || (!retryPayload && !outstandingBills.length)} onClick={() => void submit()} className={PRIMARY_BUTTON}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}{retryPayload ? '重试同一笔收款' : '确认收到'}</button></div></div>}
    >
      {loading ? <div className="flex min-h-48 items-center justify-center gap-2 text-sm text-gray-400"><Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />正在读取该合作人全部已确认账单…</div> : (
        <div className="space-y-5">
          {error && <div role="alert" className="flex flex-col gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs leading-5 text-amber-800 sm:flex-row sm:items-center sm:justify-between"><span>{error}</span>{!retryPayload && <button type="button" disabled={busy || loading} onClick={() => void loadPartnerBills()} className="settlement-touch inline-flex min-h-11 shrink-0 items-center font-bold underline underline-offset-4">重新读取未收</button>}</div>}
          {retryPayload && <div className="rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-xs leading-5 text-blue-800">上一次提交结果不明确。为避免重复收款，金额、备注和分配已锁定；请直接“重试同一笔收款”。刷新页面后也会按当前登录用户恢复这一笔。</div>}
          {(typeof currentDueCents === 'number' || typeof oldDebtCents === 'number') && <div className="grid grid-cols-2 gap-3 rounded-xl border border-gray-100 bg-gray-50/70 p-3"><div><div className="text-[11px] text-gray-400">本期未收</div><div className="mt-1 text-sm font-extrabold text-gray-900">{settlementMoneyLabel(currentDueCents ?? 0)}</div></div><div><div className="text-[11px] text-gray-400">历史欠款</div><div className={`mt-1 text-sm font-extrabold ${(oldDebtCents || 0) > 0 ? 'text-amber-700' : 'text-gray-900'}`}>{settlementMoneyLabel(oldDebtCents ?? 0)}</div></div></div>}
          <div className="grid gap-3 sm:grid-cols-[180px_1fr]">
            <label><span className="mb-1.5 block text-xs font-bold text-gray-600">本次实际收到（元）</span><input aria-label="本次实际转款" disabled={busy || Boolean(retryPayload)} value={amount} onChange={(event) => autoAllocate(event.target.value)} inputMode="decimal" className={FIELD_CLASS} placeholder="例如 870.00" /></label>
            <label><span className="mb-1.5 block text-xs font-bold text-gray-600">收款备注（可选）</span><input aria-label="合并转款备注" disabled={busy || Boolean(retryPayload)} value={note} onChange={(event) => setNote(event.target.value)} className={FIELD_CLASS} placeholder="例如：9月第2期到账" /></label>
          </div>
          <div className="flex items-center justify-between gap-3 rounded-xl bg-gray-50 px-4 py-3 text-xs text-gray-500"><span>未收总额 <strong className="text-gray-900">{settlementMoneyLabel(totalOutstanding)}</strong></span><button type="button" disabled={busy || Boolean(retryPayload) || amountCents == null || amountCents < 0} onClick={() => autoAllocate(amount)} className="settlement-touch inline-flex min-h-11 items-center text-right font-bold text-gray-900 underline underline-offset-4">按最旧账单优先重新分配</button></div>
          <details className="overflow-hidden rounded-[16px] border border-gray-100">
            <summary className="settlement-touch flex min-h-11 cursor-pointer list-none items-center justify-between gap-3 bg-gray-50/60 px-4 text-xs font-bold text-gray-700">调整分配 <span className="font-medium text-gray-400">默认按最旧账单优先</span></summary>
            <div className="border-t border-gray-100">
            {outstandingBills.length === 0 ? <div className="px-5 py-10 text-center text-sm text-gray-400">这个合作人目前没有已确认未收账单</div> : outstandingBills.map((bill) => {
              const assigned = allocationCents[bill.id] ?? 0;
              const outstanding = bill.outstanding_cents || 0;
              const ratio = outstanding > 0 ? Math.min(100, Math.max(0, assigned) / outstanding * 100) : 0;
              return <div key={bill.id} className="grid gap-3 border-b border-gray-100 px-4 py-4 last:border-b-0 md:grid-cols-[minmax(0,1fr)_150px_180px] md:items-center"><div className="min-w-0"><div className="truncate text-sm font-bold text-gray-900">{bill.account_name}</div><div className="mt-1 text-[11px] text-gray-400">{settlementPeriodLabel(bill.period_start, bill.period_end)} · 账单 #{bill.id}</div><div className="mt-2 h-1.5 overflow-hidden rounded-full bg-gray-100"><div className="h-full rounded-full bg-[#FFE815]" style={{ width: `${ratio}%` }} /></div></div><div className="min-w-0"><div className="text-[11px] text-gray-400">当前未收</div><div className="settlement-money mt-1 text-sm font-extrabold text-gray-900">{settlementMoneyLabel(outstanding)}</div></div><label><span className="mb-1 block text-[11px] font-bold text-gray-500">本次分配（元）</span><input aria-label={`${bill.account_name} 本次分配`} disabled={busy || Boolean(retryPayload)} value={allocations[bill.id] ?? '0.00'} onChange={(event) => setAllocations((current) => ({ ...current, [bill.id]: event.target.value }))} inputMode="decimal" className={FIELD_CLASS} /></label></div>;
            })}
            </div>
          </details>
        </div>
      )}
    </Modal>
  );
};

const SettlementCenter: React.FC = () => {
  const [tab, setTab] = useState<TabKey>('current');
  const [bootstrap, setBootstrap] = useState<SettlementBootstrapResponse>(EMPTY_BOOTSTRAP);
  const [rows, setRows] = useState<CurrentRow[]>([]);
  const [periodOffset, setPeriodOffset] = useState(0);
  const [quickEdits, setQuickEdits] = useState<Record<string, QuickRowEdit>>({});
  const [currentSearch, setCurrentSearch] = useState('');
  const [currentStatus, setCurrentStatus] = useState<CurrentStatusFilter>('all');
  const [missingFilterKeys, setMissingFilterKeys] = useState<Set<string> | null>(null);
  const [currentLoading, setCurrentLoading] = useState(false);
  const [history, setHistory] = useState<SettlementBill[]>([]);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [historyStatus, setHistoryStatus] = useState<'all' | SettlementBillStatus>('all');
  const [historyLoading, setHistoryLoading] = useState(false);
  const [rulesLoading, setRulesLoading] = useState(false);
  const [pageError, setPageError] = useState('');
  const [batchBusy, setBatchBusy] = useState(false);
  const [batchReview, setBatchReview] = useState<BatchReviewItem[] | null>(null);
  const [transferPartner, setTransferPartner] = useState<MonthlyReceiveMoneyTarget | null>(null);
  const [pendingTransferTargets, setPendingTransferTargets] = useState<MonthlyReceiveMoneyTarget[]>([]);
  const [monthlyRefreshNonce, setMonthlyRefreshNonce] = useState(0);
  const [editor, setEditor] = useState<CurrentRow | null>(null);
  const [historyEditorBill, setHistoryEditorBill] = useState<SettlementBill | null>(null);
  const [templateModal, setTemplateModal] = useState<SettlementRuleTemplate | null | 'new'>(null);

  const loadBootstrap = useCallback(async (): Promise<SettlementBootstrapResponse> => {
    const data = await getSettlementBootstrap();
    setBootstrap(data);
    return data;
  }, []);

  const refreshPendingTransferTargets = useCallback(async () => {
    try {
      const identity = await verifyToken();
      setPendingTransferTargets(identity.authenticated ? listPendingTransferTargets(identity.user_id) : []);
    } catch {
      setPendingTransferTargets([]);
    }
  }, []);

  const loadCurrent = useCallback(async (offset: number, sourceBootstrap?: SettlementBootstrapResponse) => {
    setCurrentLoading(true);
    setPageError('');
    try {
      const base = sourceBootstrap || await loadBootstrap();
      const allBills = await fetchAllBills();
      const activeByPeriod = new Map<string, SettlementBill>();
      allBills.filter((bill) => bill.status !== 'void').forEach((bill) => activeByPeriod.set(`${bill.account_id}\n${bill.period_start}`, bill));
      const pending = base.accounts.map(async (account): Promise<CurrentRow> => {
        const period = periodAtOffset(account, offset);
        if (!period) return { account, period: null, bill: null, preview: null, input: { exclusion: { mode: 'none' }, polish_fee_cents: 0 }, error: '请先设置首次账期起点' };
        const bill = activeByPeriod.get(`${account.account_id}\n${period.period_start}`) || null;
        if (bill) return { account, period, bill, preview: null, input: billPreviewInput(bill), error: '' };
        const input = defaultPreviewInput(period.period_start);
        if (!account.configured) return { account, period, bill: null, preview: null, input, error: '合作人或分成模板尚未配置' };
        try {
          const preview = (await previewSettlementPeriod(account.account_id, input)).preview;
          return { account, period, bill: null, preview, input, error: '' };
        } catch (error) {
          return { account, period, bill: null, preview: null, input, error: error instanceof Error ? error.message : '预览失败' };
        }
      });
      const nextRows = await Promise.all(pending);
      setRows(nextRows);
      setQuickEdits((current) => Object.fromEntries(nextRows.map((row) => {
        const key = currentRowKey(row);
        const existing = current[key];
        return [key, existing?.dirty ? existing : quickEditFromRow(row)];
      })));
    } catch (error) {
      setPageError(error instanceof Error ? error.message : '结算数据加载失败');
    } finally { setCurrentLoading(false); }
  }, [loadBootstrap]);

  const loadHistory = useCallback(async (offset = historyOffset, status = historyStatus) => {
    setHistoryLoading(true);
    setPageError('');
    try {
      const data = await listSettlementBills({ status: status === 'all' ? undefined : status, limit: 20, offset });
      setHistory(data.items);
      setHistoryTotal(data.total);
    } catch (error) { setPageError(error instanceof Error ? error.message : '历史账单加载失败'); }
    finally { setHistoryLoading(false); }
  }, [historyOffset, historyStatus]);

  const loadRules = useCallback(async () => {
    setRulesLoading(true);
    setPageError('');
    try { await loadBootstrap(); }
    catch (error) { setPageError(error instanceof Error ? error.message : '合作与规则加载失败'); }
    finally { setRulesLoading(false); }
  }, [loadBootstrap]);

  useEffect(() => { if (tab === 'history') void loadHistory(historyOffset, historyStatus); }, [tab, historyOffset, historyStatus, loadHistory]);
  useEffect(() => { if (tab === 'rules') void loadRules(); }, [tab, loadRules]);
  useEffect(() => { if (tab === 'current') void refreshPendingTransferTargets(); }, [tab, monthlyRefreshNonce, refreshPendingTransferTargets]);

  const refreshVisible = async () => {
    if (tab === 'current') setMonthlyRefreshNonce((value) => value + 1);
    else if (tab === 'history') await loadHistory(historyOffset, historyStatus);
    else await loadRules();
  };

  const hasUnsavedQuickEdits = (Object.values(quickEdits) as QuickRowEdit[]).some((edit) => edit.dirty);

  useEffect(() => {
    if (!hasUnsavedQuickEdits) return undefined;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [hasUnsavedQuickEdits]);

  const guardUnsaved = async (action: () => void | Promise<void>) => {
    if (!hasUnsavedQuickEdits) { await action(); return; }
    const accepted = await confirmDialog({
      title: '还有未保存的行内修改',
      message: '切换账期、刷新或离开本期结算会丢失尚未预览保存的费用输入。确认放弃这些未保存修改吗？',
      confirmText: '放弃并继续',
      tone: 'danger',
    });
    if (!accepted) return;
    setQuickEdits({});
    await action();
  };

  const changePeriod = (nextOffset: number) => { void guardUnsaved(() => setPeriodOffset(nextOffset)); };

  const changeTab = (nextTab: TabKey) => {
    if (nextTab === tab) return;
    void guardUnsaved(() => { setTab(nextTab); setPageError(''); });
  };

  const refreshWithGuard = () => { void guardUnsaved(() => refreshVisible()); };

  const updateQuickEdit = (row: CurrentRow, patch: Partial<QuickRowEdit>) => {
    const key = currentRowKey(row);
    setQuickEdits((current) => ({ ...current, [key]: { ...(current[key] || quickEditFromRow(row)), ...patch } }));
  };

  const openRowEditor = (row: CurrentRow) => {
    const edit = quickEdits[currentRowKey(row)];
    if (edit?.dirty) {
      pushToast('error', '这一行还有未保存修改。请先勾选并“预览并保存草稿”，再进入订单/商品明细，避免丢失当前输入。');
      return;
    }
    setEditor(row);
  };

  const prepareSelectedDrafts = async () => {
    const targets = rows.filter((row) => quickEdits[currentRowKey(row)]?.selected);
    if (!targets.length) { pushToast('error', '请先勾选至少一个已核对费用的账号'); return; }
    const accepted = await confirmDialog({
      title: '预览并保存所选草稿',
      message: `将逐账号重新读取同期订单、按当前行内输入重新计算并保存 ${targets.length} 张草稿。这里只保存草稿，下一步仍需逐张确认。`,
      confirmText: '开始核对',
    });
    if (!accepted) return;
    setBatchBusy(true);
    const reviewItems: BatchReviewItem[] = [];
    const successful = new Map<string, { bill: SettlementBill; preview: SettlementPreview; input: SettlementPreviewRequest }>();
    const failures = new Map<string, string>();
    for (const row of targets) {
      const key = currentRowKey(row);
      const edit = quickEdits[key] || quickEditFromRow(row);
      const built = buildQuickInput(row, edit);
      if (!built.input) {
        failures.set(key, built.error);
        reviewItems.push({ key, accountName: row.account.account_name, periodLabel: row.period ? settlementPeriodLabel(row.period.period_start, row.period.period_end) : '账期未设置', bill: null, preview: null, status: 'failed', error: built.error });
        continue;
      }
      try {
        const fresh = (await previewSettlementPeriod(row.account.account_id, built.input)).preview;
        const saved = row.bill?.status === 'draft'
          ? (await updateSettlementBill(row.bill.id, {
              bill_revision: row.bill.revision,
              exclusion: built.input.exclusion,
              polish_fee_cents: built.input.polish_fee_cents,
              polish_fee_note: built.input.polish_fee_note,
              source_revision: fresh.source.source_revision,
              source_fingerprint: fresh.source.source_fingerprint,
            })).bill
          : (await createSettlementBill({
              ...built.input,
              account_id: row.account.account_id,
              source_revision: fresh.source.source_revision,
              source_fingerprint: fresh.source.source_fingerprint,
            })).bill;
        successful.set(key, { bill: saved, preview: fresh, input: built.input });
        const canConfirm = saved.can_confirm ?? fresh.can_confirm;
        const blockerMessage = saved.blockers?.[0]?.message || fresh.blockers?.[0]?.message || '';
        reviewItems.push({
          key,
          accountName: row.account.account_name,
          periodLabel: settlementPeriodLabel(saved.period_start, saved.period_end),
          bill: saved,
          preview: fresh,
          status: canConfirm && !blockerMessage ? 'ready' : 'failed',
          error: canConfirm && !blockerMessage ? '' : `草稿已保存，但当前不能确认：${blockerMessage || '仍有待核对项'}`,
        });
      } catch (error) {
        const message = error instanceof Error ? error.message : '预览或保存失败';
        failures.set(key, message);
        reviewItems.push({ key, accountName: row.account.account_name, periodLabel: row.period ? settlementPeriodLabel(row.period.period_start, row.period.period_end) : '账期未设置', bill: null, preview: null, status: 'failed', error: message });
      }
    }
    setRows((current) => current.map((row) => {
      const success = successful.get(currentRowKey(row));
      return success ? { ...row, bill: success.bill, preview: success.preview, input: success.input, error: '' } : row;
    }));
    setQuickEdits((current) => {
      const next = { ...current };
      targets.forEach((row) => {
        const key = currentRowKey(row);
        if (successful.has(key)) next[key] = { ...(next[key] || quickEditFromRow(row)), selected: false, dirty: false, error: '' };
        else next[key] = { ...(next[key] || quickEditFromRow(row)), error: failures.get(key) || '保存失败' };
      });
      return next;
    });
    setBatchReview(reviewItems);
    setBatchBusy(false);
  };

  const rowNeedsInfo = useCallback((row: CurrentRow) => {
    const edit = quickEdits[currentRowKey(row)];
    const blockers = row.preview?.blockers || row.bill?.blockers || [];
    if (row.bill?.status === 'confirmed') return Boolean(row.error || blockers.length);
    return Boolean(row.error || blockers.length || !quickEditComplete(edit));
  }, [quickEdits]);

  // 资料待补筛选冻结本轮行资格；只有数据集换代或用户显式调整筛选时才重建，避免输入完成瞬间卸载当前行。
  useEffect(() => {
    if (currentStatus !== 'missing') return;
    setMissingFilterKeys(new Set(rows.filter(rowNeedsInfo).map(currentRowKey)));
    // rowNeedsInfo 会随行内输入变化；这里刻意只跟随 rows/status，保证键入过程保持同一 DOM。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, currentStatus]);

  const changeCurrentStatus = (nextStatus: CurrentStatusFilter) => {
    setCurrentStatus(nextStatus);
    setMissingFilterKeys(nextStatus === 'missing'
      ? new Set(rows.filter(rowNeedsInfo).map(currentRowKey))
      : null);
  };

  const changeCurrentSearch = (nextSearch: string) => {
    setCurrentSearch(nextSearch);
    if (currentStatus === 'missing') {
      setMissingFilterKeys(new Set(rows.filter(rowNeedsInfo).map(currentRowKey)));
    }
  };

  const visibleRows = useMemo(() => {
    const needle = currentSearch.trim().toLocaleLowerCase();
    return rows.filter((row) => {
      const partner = row.bill?.partner || row.preview?.partner || row.account.assignment?.partner || '';
      const haystack = `${row.account.account_name} ${partner} ${row.period?.period_start || ''} ${row.period?.period_end || ''}`.toLocaleLowerCase();
      if (needle && !haystack.includes(needle)) return false;
      if (currentStatus === 'all') return true;
      if (currentStatus === 'confirmed') return row.bill?.status === 'confirmed';
      if (currentStatus === 'draft') return row.bill?.status === 'draft';
      if (currentStatus === 'missing') return missingFilterKeys?.has(currentRowKey(row)) ?? rowNeedsInfo(row);
      return row.bill?.status === 'draft' || (!row.bill && Boolean(row.preview));
    });
  }, [currentSearch, currentStatus, missingFilterKeys, rowNeedsInfo, rows]);

  const groups = useMemo(() => {
    const map = new Map<string, { key: string; name: string; rows: CurrentRow[] }>();
    visibleRows.forEach((row) => {
      const key = row.bill?.partner_key || row.preview?.partner_key || row.account.assignment?.partner_key || `unconfigured:${row.account.account_id}`;
      const name = row.bill?.partner || row.preview?.partner || row.account.assignment?.partner || '待配置';
      const existing = map.get(key) || { key, name, rows: [] };
      existing.rows.push(row);
      map.set(key, existing);
    });
    return [...map.values()];
  }, [visibleRows]);

  const overviewEntries = rows.map((row): SettlementOverviewEntry | null => {
    const entry = overviewEntryFromRow(row);
    if (!entry) return null;
    if (entry.state !== 'confirmed') {
      const edit = quickEdits[currentRowKey(row)];
      if (!quickEditComplete(edit) || edit?.dirty) return { ...entry, owner_share_cents: null };
    }
    return entry;
  }).filter((entry): entry is SettlementOverviewEntry => entry !== null);
  const overview = summarizeSettlementOverview(overviewEntries);
  const reviewCount = rows.filter(rowNeedsInfo).length;
  const selectedCount = rows.filter((row) => quickEdits[currentRowKey(row)]?.selected).length;
  const pageIndex = Math.floor(historyOffset / 20) + 1;
  const pageCount = Math.max(1, Math.ceil(historyTotal / 20));
  const periodCaption = periodOffset === 0 ? '默认：各账号最近已结束账期' : periodOffset < 0 ? `各账号再向前 ${Math.abs(periodOffset)} 期` : `各账号向后 ${periodOffset} 期（最多到当前进行中账期）`;

  return (
    <div className="settlement-center min-w-0 max-w-full space-y-5 animate-fade-in">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0"><p className="text-xs font-bold uppercase tracking-[0.18em] text-gray-400">Settlement Center</p><h2 className="mt-2 text-2xl font-extrabold tracking-tight text-gray-950 sm:text-3xl">结算中心</h2><p className="mt-2 max-w-3xl text-sm leading-6 text-gray-500">按每月固定账期结算。日常只填闲鱼本月累计擦亮费，核对服务器结果后一次确认；到账后再记实际收款。</p></div>
        <button type="button" aria-label="刷新结算中心" disabled={batchBusy || currentLoading || historyLoading || rulesLoading} onClick={refreshWithGuard} className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-gray-200 bg-white text-gray-500 shadow-sm hover:bg-gray-50 disabled:opacity-50"><RefreshCw className={`h-4 w-4 ${(currentLoading || historyLoading || rulesLoading) ? 'animate-spin' : ''}`} /></button>
      </div>

      <div className="settlement-tabs flex max-w-full gap-1 overflow-x-auto rounded-xl bg-gray-100 p-1" role="tablist" aria-label="结算中心页面">
        {([['current', '月结算', WalletCards], ['history', '历史账单', FileClock], ['rules', '合作与规则', Settings2]] as const).map(([key, label, Icon]) => <button key={key} type="button" role="tab" aria-selected={tab === key} disabled={batchBusy} onClick={() => changeTab(key)} className={`settlement-tab inline-flex min-h-11 shrink-0 items-center justify-center gap-2 rounded-lg px-4 text-sm font-bold disabled:opacity-50 ${tab === key ? 'bg-white text-gray-950 shadow-sm' : 'text-gray-500 hover:text-gray-800'}`}><Icon className="h-4 w-4" />{label}</button>)}
      </div>

      {pageError && <div role="alert" className="flex flex-col gap-3 rounded-[16px] border border-red-200 bg-red-50 px-4 py-4 text-sm text-red-700 sm:flex-row sm:items-center sm:justify-between"><span className="flex items-start gap-2"><AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />{pageError}</span><button type="button" onClick={refreshWithGuard} className="settlement-touch min-h-11 shrink-0 rounded-lg border border-red-200 bg-white px-3 py-2 text-xs font-bold">重试</button></div>}

      {tab === 'current' && <MonthlyWorkspace refreshNonce={monthlyRefreshNonce} pendingReceipts={pendingTransferTargets} onOpenRules={() => changeTab('rules')} onReceiveMoney={setTransferPartner} />}

      {false && tab === 'current' && (
        <section className="space-y-5" aria-label="本期结算">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <MetricCard label="待核对分成" cents={overview.pending_estimated_cents} hint={`${overview.pending_count} 个草稿 / 预览；未填写费用不会按 0 算作已核对`} />
            <MetricCard label="已确认未收" cents={overview.outstanding_cents} hint="只统计已经冻结确认的账单" />
            <MetricCard label="已确认应收" cents={overview.confirmed_receivable_cents} hint="确认账单才进入正式应收" />
            <MetricCard label="资料待补" count={reviewCount} hint="费用未核对、缺配置、缺金额或其他阻断" review />
          </div>

          <div className={`${PANEL_CLASS} overflow-hidden`}>
            <div className="flex flex-col gap-4 border-b border-gray-100 px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-5">
              <div><div className="flex items-center gap-2 text-sm font-extrabold text-gray-950"><CalendarDays className="h-4 w-4" />{periodCaption}</div><div className="mt-1 max-w-2xl text-xs leading-5 text-gray-400">每个账号保留自己的实际起止日期。默认取最近已经结束的一期；如果账号才刚开始首期、没有更早完整账期，会明确显示“进行中”。</div></div>
              <div className="flex flex-wrap gap-2"><button type="button" disabled={batchBusy || currentLoading} onClick={() => changePeriod(periodOffset - 1)} className={SECONDARY_BUTTON}><ChevronLeft className="h-4 w-4" />上一期</button>{periodOffset !== 0 && <button type="button" disabled={batchBusy || currentLoading} onClick={() => changePeriod(0)} className={SECONDARY_BUTTON}>回到最近结束</button>}<button type="button" disabled={batchBusy || currentLoading} onClick={() => changePeriod(periodOffset + 1)} className={SECONDARY_BUTTON}>下一期<ChevronRight className="h-4 w-4" /></button><button type="button" disabled={batchBusy || currentLoading || selectedCount === 0} onClick={() => void prepareSelectedDrafts()} className={PRIMARY_BUTTON}>{batchBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ReceiptText className="h-4 w-4" />}预览并保存 {selectedCount || ''} 草稿</button></div>
            </div>
            <div className="flex flex-col gap-3 border-b border-gray-100 bg-gray-50/50 px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-5">
              <label className="relative min-w-0 flex-1 sm:max-w-sm"><Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" /><input aria-label="搜索结算账号或合作人" disabled={batchBusy} value={currentSearch} onChange={(event) => changeCurrentSearch(event.target.value)} className={`${FIELD_CLASS} pl-9`} placeholder="搜索账号、合作人或日期" /></label>
              <select aria-label="筛选本期结算状态" disabled={batchBusy || currentLoading} value={currentStatus} onChange={(event) => changeCurrentStatus(event.target.value as CurrentStatusFilter)} className={`${FIELD_CLASS} sm:w-44`}><option value="all">全部状态</option><option value="review">待核对</option><option value="draft">草稿</option><option value="confirmed">已确认</option><option value="missing">资料待补</option></select>
            </div>
            <div className="settlement-dirty-slot border-b border-gray-100" aria-live="polite">
              {hasUnsavedQuickEdits && <div className="h-full border-amber-100 bg-amber-50/70 px-5 py-2.5 text-xs leading-5 text-amber-800">有行内费用尚未保存。切账期、刷新或切换页签前会先提醒。</div>}
            </div>
            {currentLoading ? <div className="flex min-h-64 items-center justify-center gap-2 text-sm text-gray-400"><Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />正在逐账号核对账期与金额…</div> : rows.length === 0 ? <div className="flex min-h-64 flex-col items-center justify-center gap-2 px-6 text-center text-gray-400"><WalletCards className="h-10 w-10 opacity-30" /><div className="text-sm font-bold text-gray-600">暂无可结算账号</div><button type="button" onClick={() => changeTab('rules')} className="settlement-touch mt-2 inline-flex min-h-11 items-center text-xs font-bold text-gray-900 underline underline-offset-4">前往合作与规则</button></div> : groups.length === 0 ? <div className="px-6 py-14 text-center text-sm text-gray-400">没有符合当前搜索或状态筛选的账号</div> : (
              <div className="space-y-4 bg-gray-50/40 p-3 sm:p-4">{groups.map((group) => {
                const groupConfirmed = group.rows.filter((row) => row.bill?.status === 'confirmed').map(overviewEntryFromRow).filter((entry): entry is SettlementOverviewEntry => Boolean(entry));
                const groupOverview = summarizeSettlementOverview(groupConfirmed);
                const confirmedCount = group.rows.filter((row) => row.bill?.status === 'confirmed').length;
                return <div key={group.key} className="overflow-hidden rounded-[16px] border border-black/[0.05] bg-white shadow-[0_1px_2px_rgba(0,0,0,0.03)]">
                  <div className="flex flex-col gap-3 border-b border-gray-100 px-4 py-4 sm:flex-row sm:items-center sm:px-5">
                    <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gray-100 text-gray-600"><Users className="h-4 w-4" /></span>
                    <div className="min-w-0 flex-1"><div className="truncate text-sm font-extrabold text-gray-950">{group.name}</div><div className="mt-1 text-xs text-gray-400">{group.rows.length} 个账号 · 当前筛选中 {confirmedCount} 张已确认账单</div></div>
                    {confirmedCount > 0 && <div className="min-w-[180px]"><div className="flex items-center justify-between text-[11px] text-gray-400"><span>已确认应收 {settlementMoneyLabel(groupOverview.confirmed_receivable_cents)}</span><span>未收 {settlementMoneyLabel(groupOverview.outstanding_cents)}</span></div><div className="mt-2"><PaymentProgressBar received={groupOverview.received_cents || 0} outstanding={groupOverview.outstanding_cents} /></div></div>}
                    {!group.key.startsWith('unconfigured:') && <button type="button" disabled={batchBusy} onClick={() => setTransferPartner({ partnerKey: group.key, partnerName: group.name, defaultAmountCents: groupOverview.outstanding_cents, currentDueCents: groupOverview.outstanding_cents, oldDebtCents: 0 })} className={SECONDARY_BUTTON}><Banknote className="h-4 w-4" />登记合并转款</button>}
                  </div>
                  <div className="settlement-table-wrap max-w-full overflow-x-auto"><table className="settlement-responsive-table settlement-current-table w-full text-left text-sm"><caption className="sr-only">{group.name} 本期结算账号</caption><thead><tr className="border-b border-gray-100 bg-gray-50/60 text-xs font-medium text-gray-400"><th scope="col" className="w-10 px-3 py-3">选</th><th scope="col" className="px-3 py-3">账号 / 实际账期</th><th scope="col" className="px-3 py-3">营收</th><th scope="col" className="px-3 py-3">擦亮费（元）</th><th scope="col" className="px-3 py-3">无关净收入</th><th scope="col" className="px-3 py-3">我方应收</th><th scope="col" className="px-3 py-3">状态 / 收款</th><th scope="col" className="px-3 py-3 text-right">操作</th></tr></thead><tbody className="divide-y divide-gray-100">{group.rows.map((row) => {
                    const key = currentRowKey(row);
                    const edit = quickEdits[key] || quickEditFromRow(row);
                    const source = row.bill || row.preview;
                    const blockers = row.preview?.blockers || row.bill?.blockers || [];
                    const confirmed = row.bill?.status === 'confirmed';
                    const readonly = confirmed || row.bill?.status === 'void';
                    const complete = quickEditComplete(edit);
                    const eligible = Boolean(row.period && !readonly && (row.preview || row.bill?.status === 'draft') && !row.error && complete);
                    const paymentProgress = confirmed ? settlementPaymentProgress(row.bill?.received_cents || 0, row.bill?.outstanding_cents ?? null) : null;
                    const periodMeta = settlementPeriodForAccount(row.account, periodOffset);
                    const fixed = row.account.assignment?.fixed_exclusions;
                    const fixedCount = (fixed?.item_ids.length || 0) + (fixed?.order_ids.length || 0);
                    const selectedAuto = row.bill ? billPreviewInput(row.bill).exclusion : row.input.exclusion;
                    const selectedAutoCount = selectedAuto.mode === 'auto' ? selectedAuto.item_ids.length + selectedAuto.order_ids.length : 0;
                    const trialOwnerShare = !confirmed && edit.dirty && complete ? quickTrialOwnerShare(row, edit) : null;
                    return <tr key={key} className={`settlement-card-row ${edit.dirty ? 'bg-amber-50/20' : 'bg-white hover:bg-gray-50/50'}`}>
                      <td data-label="选择" className="px-4 py-3 align-top"><label className="settlement-checkbox-target"><input aria-label={`选择账号 ${row.account.account_name}`} type="checkbox" disabled={!eligible || batchBusy} checked={Boolean(edit.selected)} onChange={(event) => updateQuickEdit(row, { selected: event.target.checked })} className="h-4 w-4 accent-[#111] disabled:opacity-30" /></label></td>
                      <td data-label="账号 / 实际账期" className="px-3 py-3 align-top"><div className="settlement-card-primary min-w-0 break-words font-bold text-gray-900">{row.account.account_name}</div><div className="mt-1 text-[11px] text-gray-400">{row.period ? settlementPeriodLabel(row.period.period_start, row.period.period_end) : '账期未设置'}</div>{periodMeta?.ongoing && <div className="mt-1 inline-flex rounded-md bg-blue-50 px-2 py-0.5 text-[10px] font-bold text-blue-700">进行中</div>}{periodMeta?.clamped_to_anchor && <div className="mt-1 text-[10px] text-gray-400">已到首次账期起点</div>}{(row.error || blockers.length > 0 || edit.error) && <div className="mt-1 max-w-[220px] text-[11px] font-medium leading-4 text-amber-700">{edit.error || row.error || blockers[0]?.message}</div>}</td>
                      <td data-label="营收" className="px-3 py-3 align-top"><MoneyText cents={source?.gross_revenue_cents} /></td>
                      <td data-label="擦亮费（元）" className="px-3 py-3 align-top">{readonly ? <MoneyText cents={row.bill?.polish_fee_cents} /> : <><input aria-label={`${row.account.account_name} 擦亮费`} disabled={batchBusy} value={edit.polishFee} onChange={(event) => updateQuickEdit(row, { polishFee: event.target.value, polishReviewed: Boolean(event.target.value.trim()), selected: false, dirty: true, error: '' })} inputMode="decimal" className={INLINE_FIELD_CLASS} placeholder="0也要填" />{!edit.polishReviewed && <div className="mt-1 text-[10px] font-medium text-amber-700">未填写 ≠ 0</div>}</>}</td>
                      <td data-label="无关净收入" className="px-3 py-3 align-top">{readonly ? <div className="text-xs text-gray-600">{row.bill?.exclusion?.input?.mode === 'manual' ? `手工汇总 ${settlementMoneyLabel(row.bill.exclusion_cents)}` : row.bill?.exclusion?.input?.mode === 'none' ? `仅固定规则 · ${settlementMoneyLabel(row.bill.exclusion_cents)}` : `订单/商品 + 固定 · ${settlementMoneyLabel(row.bill?.exclusion_cents)}`}</div> : <div className="space-y-2"><select aria-label={`${row.account.account_name} 无关收入方式`} disabled={batchBusy} value={edit.mode} onChange={(event) => updateQuickEdit(row, { mode: event.target.value as SettlementExclusionInput['mode'], manualAmount: event.target.value === 'manual' ? edit.manualAmount : '', manualReviewed: event.target.value === 'manual' ? edit.manualReviewed : false, selected: false, dirty: true, error: '' })} className={`${INLINE_FIELD_CLASS} font-bold text-gray-700`}><option value="auto">固定 + 订单/商品</option><option value="manual">手工汇总（替代）</option><option value="none">仅固定规则</option></select>{edit.mode === 'manual' ? <div className="grid grid-cols-1 gap-2 lg:grid-cols-2"><input aria-label={`${row.account.account_name} 手工无关净收入`} disabled={batchBusy} value={edit.manualAmount} onChange={(event) => updateQuickEdit(row, { manualAmount: event.target.value, manualReviewed: Boolean(event.target.value.trim()), selected: false, dirty: true, error: '' })} inputMode="decimal" className={`${INLINE_FIELD_CLASS} min-w-0 px-2`} placeholder="0也要填" /><input aria-label={`${row.account.account_name} 无关收入备注`} disabled={batchBusy} value={edit.manualNote} onChange={(event) => updateQuickEdit(row, { manualNote: event.target.value, selected: false, dirty: true, error: '' })} className={`${INLINE_FIELD_CLASS} min-w-0 px-2`} placeholder=">0 备注" /></div> : edit.mode === 'auto' ? <div className="flex min-w-0 items-center justify-between gap-2 text-[10px] text-gray-400"><span className="min-w-0 break-words">固定 {fixedCount} · 本期 {selectedAutoCount} · 按订单去重</span><button type="button" disabled={batchBusy} onClick={() => openRowEditor(row)} className="settlement-touch inline-flex min-h-11 shrink-0 items-center font-bold text-gray-900 underline underline-offset-4 disabled:opacity-40">选明细</button></div> : <div className="text-[10px] leading-4 text-gray-400">仅固定排除 {fixedCount} 项。</div>}</div>}</td>
                      <td data-label="我方应收" className="px-3 py-3 align-top">{!confirmed && !complete ? <span className="text-xs font-bold text-blue-700">待核对</span> : !confirmed && edit.dirty ? (trialOwnerShare == null ? <div><span className="text-xs font-bold text-amber-700">待服务端重算</span><div className="mt-1 text-[10px] text-gray-400">切换排除方式时以保存结果为准</div></div> : <div><div className="text-[10px] font-bold text-amber-700">试算</div><MoneyText cents={trialOwnerShare} strong /><div className="mt-1 text-[10px] text-gray-400">保存后以系统金额为准</div></div>) : <MoneyText cents={source?.owner_share_cents} strong />}</td>
                      <td data-label="状态 / 收款" className="px-3 py-3 align-top"><div className="flex flex-wrap gap-1.5">{row.bill ? <BillStatusBadge status={row.bill.status} /> : row.preview ? <span className="rounded-md bg-blue-50 px-2.5 py-1 text-xs font-bold text-blue-700">待核对</span> : <span className="rounded-md bg-amber-50 px-2.5 py-1 text-xs font-bold text-amber-700">待配置</span>}{!confirmed && !complete && <span className="rounded-md bg-amber-50 px-2 py-1 text-[11px] font-bold text-amber-700">资料待补</span>}{paymentProgress && <span className="rounded-md bg-gray-100 px-2 py-1 text-[11px] font-bold text-gray-600">{paymentProgress}</span>}</div>{confirmed && <div className="mt-2"><PaymentProgressBar received={row.bill?.received_cents || 0} outstanding={row.bill?.outstanding_cents ?? null} compact /></div>}</td>
                      <td data-label="操作" className="settlement-card-action px-3 py-3 text-right align-top">{row.period && (row.bill || row.preview) ? <button type="button" disabled={batchBusy} onClick={() => openRowEditor(row)} className="settlement-touch min-h-11 rounded-lg border border-gray-200 bg-white px-3 text-xs font-bold text-gray-700 hover:bg-gray-50 disabled:opacity-40">{confirmed ? '详情 / 收款' : '详细核对'}</button> : <button type="button" disabled={batchBusy} onClick={() => changeTab('rules')} className="settlement-touch min-h-11 rounded-lg border border-gray-200 bg-white px-3 text-xs font-bold text-gray-700 disabled:opacity-40">去配置</button>}</td>
                    </tr>;
                  })}</tbody></table></div>
                </div>;
              })}</div>
            )}
          </div>
        </section>
      )}

      {tab === 'history' && (
        <section className={`${PANEL_CLASS} overflow-hidden`} aria-label="历史账单">
          <div className="flex flex-col gap-3 border-b border-gray-100 bg-gray-50/60 px-4 py-4 sm:flex-row sm:items-center sm:justify-between"><div><div className="text-sm font-extrabold text-gray-950">历史账单</div><div className="mt-1 text-xs text-gray-400">确认账单保留当期订单和分成规则记录；作废账单也会保留以便核对。</div></div><select value={historyStatus} onChange={(event) => { setHistoryStatus(event.target.value as typeof historyStatus); setHistoryOffset(0); }} className={`${FIELD_CLASS} sm:w-44`} aria-label="筛选账单状态"><option value="all">全部状态</option><option value="draft">草稿</option><option value="confirmed">已确认</option><option value="void">已作废</option></select></div>
          {historyLoading ? <div className="flex min-h-64 items-center justify-center gap-2 text-sm text-gray-400"><Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />正在加载历史账单…</div> : history.length === 0 ? <div className="flex min-h-64 flex-col items-center justify-center gap-2 px-6 text-center text-gray-400"><FileClock className="h-10 w-10 opacity-30" /><div className="text-sm font-bold text-gray-600">暂无历史账单</div></div> : <div className="settlement-table-wrap overflow-x-auto"><table className="settlement-responsive-table settlement-history-table w-full text-left text-sm"><caption className="sr-only">历史结算账单</caption><thead><tr className="border-b border-gray-100 text-xs font-medium text-gray-400"><th scope="col" className="px-5 py-4">账号 / 账期</th><th scope="col" className="px-4 py-4">合作人</th><th scope="col" className="px-4 py-4">我方应收</th><th scope="col" className="px-4 py-4">已收</th><th scope="col" className="px-4 py-4">未收</th><th scope="col" className="px-4 py-4">状态</th><th scope="col" className="px-5 py-4 text-right">操作</th></tr></thead><tbody className="divide-y divide-gray-100">{history.map((bill) => {
            const paymentProgress = bill.status === 'confirmed' ? settlementPaymentProgress(bill.received_cents, bill.outstanding_cents) : null;
            return <tr key={bill.id} className="settlement-card-row hover:bg-gray-50/60"><td data-label="账号 / 账期" className="px-5 py-4"><div className="settlement-card-primary min-w-0 break-words font-bold text-gray-900">{bill.account_name}</div><div className="mt-1 text-xs text-gray-400">{settlementPeriodLabel(bill.period_start, bill.period_end)}</div>{bill.replaces_bill_id && <div className="mt-1 text-[11px] text-amber-700">替代已作废账单 #{bill.replaces_bill_id}</div>}</td><td data-label="合作人" className="min-w-0 break-words px-4 py-4 font-medium text-gray-700">{bill.partner}</td><td data-label="我方应收" className="px-4 py-4"><MoneyText cents={bill.owner_share_cents} strong /></td><td data-label="已收" className="px-4 py-4">{bill.status === 'confirmed' ? <MoneyText cents={bill.received_cents} /> : <span className="text-xs font-bold text-gray-400">—</span>}</td><td data-label="未收" className="px-4 py-4">{bill.status === 'confirmed' ? <MoneyText cents={bill.outstanding_cents} /> : bill.status === 'draft' ? <span className="text-xs font-bold text-blue-700">待确认</span> : <span className="text-xs font-bold text-gray-400">—</span>}</td><td data-label="状态" className="px-4 py-4"><div className="flex flex-wrap items-center gap-1.5"><BillStatusBadge status={bill.status} />{paymentProgress && <span className={`rounded-md px-2 py-1 text-[11px] font-bold ${paymentProgress === '已收齐' ? 'bg-emerald-50 text-emerald-700' : paymentProgress === '部分收款' ? 'bg-amber-50 text-amber-700' : 'bg-gray-100 text-gray-600'}`}>{paymentProgress}</span>}</div></td><td data-label="操作" className="settlement-card-action px-5 py-4 text-right"><button type="button" onClick={() => setHistoryEditorBill(bill)} className="settlement-touch min-h-11 rounded-lg border border-gray-200 bg-white px-3 text-xs font-bold text-gray-700 hover:bg-gray-50">详情</button></td></tr>;
          })}</tbody></table></div>}
          <div className="flex items-center justify-between border-t border-gray-100 bg-gray-50/60 px-4 py-3 text-xs text-gray-500"><span>第 {pageIndex} / {pageCount} 页 · 共 {historyTotal} 张</span><div className="flex gap-2"><button type="button" aria-label="历史账单上一页" disabled={historyOffset <= 0 || historyLoading} onClick={() => setHistoryOffset((value) => Math.max(0, value - 20))} className="settlement-touch flex h-11 w-11 items-center justify-center rounded-lg border border-gray-200 bg-white disabled:opacity-40"><ChevronLeft className="h-4 w-4" /></button><button type="button" aria-label="历史账单下一页" disabled={historyOffset + 20 >= historyTotal || historyLoading} onClick={() => setHistoryOffset((value) => value + 20)} className="settlement-touch flex h-11 w-11 items-center justify-center rounded-lg border border-gray-200 bg-white disabled:opacity-40"><ChevronRight className="h-4 w-4" /></button></div></div>
        </section>
      )}

      {tab === 'rules' && (
        <section className="space-y-5" aria-label="合作与规则">
          {rulesLoading && bootstrap.accounts.length === 0 ? <div className={`${PANEL_CLASS} flex min-h-64 items-center justify-center gap-2 text-sm text-gray-400`}><Loader2 className="h-5 w-5 animate-spin text-[#FFE815]" />正在加载合作与规则…</div> : <>
            <div className="grid gap-5 xl:grid-cols-[0.9fr_1.1fr]">
              <div className={`${PANEL_CLASS} overflow-hidden`}><div className="border-b border-gray-100 px-5 py-4"><div className="text-sm font-extrabold text-gray-950">合作人汇总</div><div className="mt-1 text-xs text-gray-400">合作人随账号分配自动建立；这里展示已确认账单汇总。</div></div><div className="divide-y divide-gray-100">{bootstrap.partners.length === 0 ? <div className="px-5 py-8 text-center text-sm text-gray-400">暂无合作人结算汇总</div> : bootstrap.partners.map((partner) => <div key={partner.partner_key} className="grid grid-cols-[1fr_auto] gap-3 px-5 py-4"><div className="min-w-0"><div className="truncate text-sm font-bold text-gray-900">{partner.partner}</div><div className="mt-1 text-xs text-gray-400">{partner.account_count} 个账号</div></div><div className="text-right"><div className="text-sm font-extrabold text-gray-900">{settlementMoneyLabel(partner.confirmed_owner_share_cents)}</div><div className="mt-1 text-[11px] text-gray-400">未收 {settlementMoneyLabel(partner.outstanding_cents)}</div></div></div>)}</div></div>
              <div className={`${PANEL_CLASS} overflow-hidden`}><div className="flex items-center justify-between gap-3 border-b border-gray-100 px-5 py-4"><div><div className="text-sm font-extrabold text-gray-950">分成模板</div><div className="mt-1 text-xs text-gray-400">模板改版默认从各账号下一账期生效。</div></div><button type="button" onClick={() => setTemplateModal('new')} className={SECONDARY_BUTTON}><Plus className="h-4 w-4" />新增模板</button></div><div className="space-y-3 p-4">{bootstrap.rule_templates.length === 0 ? <div className="rounded-xl border border-dashed border-gray-200 px-4 py-8 text-center text-sm text-gray-400">还没有分成模板</div> : bootstrap.rule_templates.map((template) => <div key={template.id} className="rounded-xl border border-gray-100 p-4"><div className="flex items-start justify-between gap-3"><div className="min-w-0"><div className="truncate text-sm font-bold text-gray-900">{template.name} <span className="text-xs font-medium text-gray-400">v{template.latest_version}</span></div><div className="mt-2 flex flex-wrap gap-2">{template.latest_tiers.map((tier, index) => <span key={index} className="rounded-lg bg-gray-100 px-2.5 py-1 text-[11px] font-medium text-gray-600">{tier.up_to_cents == null ? '以上' : `至 ${settlementMoneyLabel(tier.up_to_cents)}`} · 我 {bpsLabel(tier.owner_bps)} / 对方 {bpsLabel(tier.partner_bps)}</span>)}</div></div><button type="button" onClick={() => setTemplateModal(template)} aria-label={`编辑模板 ${template.name}`} className="settlement-touch flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-gray-400 hover:bg-gray-100 hover:text-gray-900"><Pencil className="h-4 w-4" /></button></div></div>)}</div></div>
            </div>
            <div className={`${PANEL_CLASS} overflow-hidden`}><div className="border-b border-gray-100 px-5 py-4"><div className="text-sm font-extrabold text-gray-950">账号合作关系</div><div className="mt-1 text-xs leading-5 text-gray-400">合作开始日继续作为历史切换下界；日常结算按每月固定 1–7、8–14、15–21、22–28、29–月底分段。合作人与规则仍按账号独立配置。</div></div><datalist id="settlement-partners">{bootstrap.partners.map((partner) => <option key={partner.partner_key} value={partner.partner} />)}</datalist><div className="hidden grid-cols-[minmax(150px,1fr)_150px_minmax(150px,1fr)_minmax(190px,1.2fr)_auto] gap-3 border-b border-gray-100 bg-gray-50/60 px-4 py-3 text-[11px] font-bold text-gray-400 lg:grid"><span>账号</span><span>合作开始日</span><span>合作人</span><span>分成模板</span><span>操作</span></div>{bootstrap.accounts.length === 0 ? <div className="px-5 py-10 text-center text-sm text-gray-400">暂无可配置账号</div> : bootstrap.accounts.map((account) => <AccountBindingRow key={account.account_id} account={account} bootstrap={bootstrap} onSaved={loadRules} />)}</div>
          </>}
        </section>
      )}

      {editor?.period && <BillEditorModal account={editor.account} period={editor.period} initialBill={editor.bill} initialPreview={editor.preview} initialInput={editor.input} onClose={() => setEditor(null)} onChanged={async () => { await loadCurrent(periodOffset); }} />}
      {historyEditorBill && <BillEditorModal account={{ account_id: historyEditorBill.account_id, account_name: historyEditorBill.account_name, schedule: null, assignment: null, current_period: { period_start: historyEditorBill.period_start, period_end: historyEditorBill.period_end }, configured: true }} period={{ period_start: historyEditorBill.period_start, period_end: historyEditorBill.period_end }} initialBill={historyEditorBill} initialPreview={null} initialInput={billPreviewInput(historyEditorBill)} onClose={() => setHistoryEditorBill(null)} onChanged={async () => { await loadHistory(historyOffset, historyStatus); }} />}
      {batchReview && <BatchReviewModal items={batchReview} onItemsChange={setBatchReview} onBillConfirmed={(key, bill) => {
        setRows((current) => current.map((row) => currentRowKey(row) === key ? { ...row, bill, preview: null, input: billPreviewInput(bill) } : row));
        setQuickEdits((current) => current[key] ? { ...current, [key]: { ...current[key], dirty: false, selected: false, error: '' } } : current);
      }} onClose={() => setBatchReview(null)} />}
      {transferPartner && <PartnerTransferModal partnerKey={transferPartner.partnerKey} partnerName={transferPartner.partnerName} defaultAmountCents={transferPartner.defaultAmountCents} currentDueCents={transferPartner.currentDueCents} oldDebtCents={transferPartner.oldDebtCents} onClose={() => setTransferPartner(null)} onChanged={async () => { setMonthlyRefreshNonce((value) => value + 1); await refreshPendingTransferTargets(); }} />}
      {templateModal && <RuleTemplateModal template={templateModal === 'new' ? null : templateModal} onClose={() => setTemplateModal(null)} onSaved={loadRules} />}
    </div>
  );
};

export default SettlementCenter;
