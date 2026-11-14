import { get } from '../../services/request';
import type {
  SettlementAccount, SettlementBill, SettlementBillListResponse, SettlementBootstrapResponse,
  SettlementMonthlyPeriod, SettlementMonthlyPreviewResponse, SettlementMonthlyWorkspaceResponse,
  SettlementMonthlyWorkspaceRow,
} from '../../types';

export type DashboardEdits = Record<string, { review: SettlementMonthlyPreviewResponse | null }>;
export type DashboardPeriod = Pick<SettlementMonthlyPeriod, 'period_start' | 'period_end'>;
export type RevenuePoint = DashboardPeriod & { cents: number | null; cohort: string; reason: string };

export const validCents = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
export const sumCents = (values: Array<number | null | undefined>): number | null => {
  let total = 0;
  for (const value of values) {
    if (!validCents(value) || !Number.isSafeInteger(total + value)) return null;
    total += value;
  }
  return total;
};
const moneyFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 });
export const dashboardMoney = (cents: number | null | undefined): string => {
  if (!validCents(cents)) return '待核对';
  const exact = BigInt(cents);
  return `¥${moneyFormatter.format(exact / 100n)}.${String(exact % 100n).padStart(2, '0')}`;
};

const dateOf = (value: string): Date => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) throw new Error('账期日期无效');
  const date = new Date(`${value}T00:00:00Z`);
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) throw new Error('账期日期无效');
  return date;
};
export const dayBefore = (value: string): string => {
  const date = dateOf(value); date.setUTCDate(date.getUTCDate() - 1);
  return date.toISOString().slice(0, 10);
};
const containingPeriod = (value: string): DashboardPeriod => {
  const date = dateOf(value); const day = date.getUTCDate();
  const startDay = day <= 7 ? 1 : day <= 14 ? 8 : day <= 21 ? 15 : day <= 28 ? 22 : 29;
  const lastDay = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 0)).getUTCDate();
  const prefix = value.slice(0, 8);
  return { period_start: prefix + String(startDay).padStart(2, '0'), period_end: prefix + String(Math.min(startDay + 6, lastDay)).padStart(2, '0') };
};
/** Calendar slots, not a seven-day subtraction across a short month-end slot. */
export const dashboardPeriods = (start: string): DashboardPeriod[] => {
  const current = containingPeriod(start);
  if (current.period_start !== start) throw new Error('不是月内固定账期起点');
  const periods = [current];
  while (periods.length < 7) periods.unshift(containingPeriod(dayBefore(periods[0].period_start)));
  return periods;
};

const sourceIncomplete = (entry: { source?: unknown; blockers?: Array<{ code?: string }> } | null | undefined): boolean => {
  if (entry?.blockers?.some((b) => b.code === 'source_amount_missing' || b.code === 'source_amount_invalid')) return true;
  const source = entry?.source as { order_count?: number; amount_known_count?: number } | undefined;
  return typeof source?.order_count === 'number' && typeof source.amount_known_count === 'number'
    && source.order_count !== source.amount_known_count;
};
const matchingReview = (row: SettlementMonthlyWorkspaceRow, period: DashboardPeriod, edits: DashboardEdits) => {
  const response = edits[row.account.account_id]?.review;
  return response?.preview.account_id === row.account.account_id
    && response.period.period_start === period.period_start && response.period.period_end === period.period_end
    ? response.preview : null;
};
export const rowRevenue = (row: SettlementMonthlyWorkspaceRow, period: DashboardPeriod, edits: DashboardEdits = {}): number | null => {
  const entry = row.bill?.status === 'confirmed' ? row.bill : matchingReview(row, period, edits) || row.preview;
  return entry && !sourceIncomplete(entry) && validCents(entry.gross_revenue_cents) ? entry.gross_revenue_cents : null;
};
const hasStarted = (row: SettlementMonthlyWorkspaceRow, start: string, meta?: SettlementAccount): boolean => {
  if (row.bill?.status === 'confirmed') return true;
  const blocker = row.transition?.blocker;
  if ((typeof blocker === 'object' && blocker?.code === 'before_account_anchor')
    || row.blockers?.some((entry) => entry.code === 'before_account_anchor')) return false;
  return !meta?.schedule?.anchor_date || meta.schedule.anchor_date <= start;
};
export const revenuePoint = (workspace: SettlementMonthlyWorkspaceResponse, accounts: SettlementAccount[], edits: DashboardEdits = {}): RevenuePoint => {
  const meta = new Map(accounts.map((a) => [a.account_id, a]));
  const rows = workspace.rows.filter((r) => hasStarted(r, workspace.period.period_start, meta.get(r.account.account_id)));
  const cohort = rows.map((r) => r.account.account_id).sort().join('\u0000');
  const cents = rows.length === 0 && workspace.rows.length > 0 ? null : sumCents(rows.map((r) => rowRevenue(r, workspace.period, edits)));
  return { period_start: workspace.period.period_start, period_end: workspace.period.period_end, cents, cohort,
    reason: rows.length === 0 ? '尚无已开始合作的账号' : cents == null ? '部分账号金额不完整' : '已确认取账单快照；未确认取当前订单' };
};

export const dashboardOverview = (workspace: SettlementMonthlyWorkspaceResponse, bootstrap: SettlementBootstrapResponse | null, edits: DashboardEdits = {}) => {
  const meta = new Map((bootstrap?.accounts || []).map((a) => [a.account_id, a]));
  const confirmed = workspace.rows.filter((r) => r.bill?.status === 'confirmed');
  const pending = workspace.rows.filter((r) => r.bill?.status !== 'confirmed');
  const pendingAmounts = pending.map((row) => {
    const preview = matchingReview(row, workspace.period, edits);
    return preview && !sourceIncomplete(preview) && validCents(preview.owner_share_cents) ? preview.owner_share_cents : null;
  });
  // These categories are mutually exclusive. Zero revenue never automatically means settled.
  const states = [
    { key: 'pending', label: '待核对', count: 0, color: '#ffd34e' },
    { key: 'reviewed', label: '已核对待确认', count: 0, color: '#6b9cfa' },
    { key: 'due', label: '已确认待收', count: 0, color: '#ef7477' },
    { key: 'settled', label: '已结清', count: 0, color: '#43bea1' },
  ];
  let invalidStates = 0;
  const partners = new Map<string, { key: string; name: string; amounts: Array<number | null> }>();
  for (const row of workspace.rows) {
    const bill = row.bill?.status === 'confirmed' ? row.bill : null;
    const preview = matchingReview(row, workspace.period, edits);
    if (bill && !validCents(bill.outstanding_cents)) { states[0].count++; invalidStates++; }
    else if (bill) states[bill.outstanding_cents === 0 ? 3 : 2].count++;
    else states[preview && validCents(preview.owner_share_cents) && !sourceIncomplete(preview) ? 1 : 0].count++;
    if (!hasStarted(row, workspace.period.period_start, meta.get(row.account.account_id))) continue;
    const assignment = meta.get(row.account.account_id)?.assignment;
    const key = bill?.partner_key || row.preview?.partner_key || assignment?.partner_key || `unconfigured:${row.account.account_id}`;
    const group = partners.get(key) || { key, name: bill?.partner || row.preview?.partner || assignment?.partner || '待配置合作人', amounts: [] };
    group.amounts.push(rowRevenue(row, workspace.period, edits)); partners.set(key, group);
  }
  const ranks = [...partners.values()].map((p) => ({ key: p.key, name: p.name, cents: sumCents(p.amounts) }));
  const incompletePartners = ranks.filter((r) => r.cents == null || r.key.startsWith('unconfigured:')).length;
  return {
    revenue: revenuePoint(workspace, bootstrap?.accounts || [], edits),
    pending: sumCents(pendingAmounts), pendingCount: pending.length,
    pendingMissing: pendingAmounts.filter((v) => v == null).length,
    confirmed: sumCents(confirmed.map((r) => r.bill?.owner_share_cents)),
    received: sumCents(confirmed.map((r) => r.bill?.received_cents)),
    states, invalidStates, total: workspace.rows.length, incompletePartners,
    ranking: incompletePartners ? [] : ranks.sort((a, b) => (b.cents! - a.cents!) || a.key.localeCompare(b.key)).slice(0, 3),
  };
};

export const revenueComparison = (current: RevenuePoint, previous: RevenuePoint | undefined, finished: boolean): { text: string; tone: string } => {
  if (!finished) return { text: '进行中 · 不与完整上期比较', tone: 'neutral' };
  if (!previous || current.cents == null || previous.cents == null) return { text: '暂无完整上期数据', tone: 'neutral' };
  if (current.cohort !== previous.cohort) return { text: '账号范围变化 · 不作环比', tone: 'neutral' };
  const duration = (p: DashboardPeriod) => dateOf(p.period_end).getTime() - dateOf(p.period_start).getTime();
  if (duration(current) !== duration(previous)) return { text: '账期天数不同 · 不作环比', tone: 'neutral' };
  if (previous.cents === 0) return { text: current.cents === 0 ? '较上期持平' : '上期为 0 · 不计算增长率', tone: 'neutral' };
  const rate = ((current.cents - previous.cents) / previous.cents) * 100;
  const percentage = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format(Math.abs(rate));
  return { text: rate === 0 ? '较上期持平' : `较上期 ${rate > 0 ? '+' : '−'}${percentage}%`, tone: rate > 0 ? 'up' : rate < 0 ? 'down' : 'neutral' };
};

/** Read-only, bounded and cancellable. No preview tokens, bills or receipts are created. */
export const loadRevenueHistory = async (workspace: SettlementMonthlyWorkspaceResponse, accounts: SettlementAccount[], signal: AbortSignal): Promise<RevenuePoint[]> => {
  const periods = dashboardPeriods(workspace.period.period_start).slice(0, -1);
  const points: RevenuePoint[] = periods.map((p) => ({ ...p, cents: null, cohort: '', reason: '暂无历史数据' }));
  const anchors = accounts.map((a) => a.schedule?.anchor_date).filter((v): v is string => Boolean(v));
  const earliest = anchors.length ? anchors.sort()[0] : undefined;
  // Most recent first for the comparison; at most six requests, strictly sequential.
  for (let i = periods.length - 1; i >= 0; i--) {
    if (signal.aborted) break;
    const p = periods[i];
    if (earliest && p.period_start < earliest) { points[i].reason = '早于合作起点'; continue; }
    try {
      const result = await get<SettlementMonthlyWorkspaceResponse>('/api/settlements/monthly/workspace', { period_start: p.period_start }, signal, 6_000);
      if (!result?.success || result.period?.period_start !== p.period_start || result.period.period_end !== p.period_end || !Array.isArray(result.rows)) throw new Error('历史账期响应不匹配');
      points[i] = revenuePoint(result, accounts);
    } catch { points[i].reason = signal.aborted ? '历史读取已取消' : '历史读取失败'; }
  }
  return points;
};

export const debtFromBills = (bills: SettlementBill[], periodStart: string): number | null =>
  sumCents(bills.filter((b) => b.status === 'confirmed' && b.period_start < periodStart && b.period_end <= periodStart).map((b) => b.outstanding_cents));

export const loadHistoricalDebt = async (periodStart: string, signal: AbortSignal): Promise<number | null> => {
  const bills: SettlementBill[] = []; const seen = new Set<number>(); let expectedTotal: number | undefined;
  for (let page = 0; page < 10; page++) {
    if (signal.aborted) throw new Error('欠款读取已取消');
    const response = await get<SettlementBillListResponse>('/api/settlements/periods', {
      status: 'confirmed', end_date: dayBefore(periodStart), limit: 200, offset: bills.length,
    }, signal, 6_000);
    if (!response?.success || !Array.isArray(response.items) || !Number.isSafeInteger(response.total) || response.total < 0
      || response.offset !== bills.length || response.items.length > 200
      || (expectedTotal != null && response.total !== expectedTotal)) throw new Error('账单列表变化或不完整，请刷新');
    expectedTotal = response.total;
    for (const bill of response.items) {
      if (!Number.isSafeInteger(bill.id) || seen.has(bill.id) || bill.status !== 'confirmed' || bill.period_start >= periodStart) throw new Error('账单重复或账期不匹配');
      dateOf(bill.period_start); dateOf(bill.period_end);
      if (bill.period_end <= bill.period_start) throw new Error('账单日期无效');
      seen.add(bill.id); bills.push(bill);
    }
    if (bills.length === expectedTotal) return debtFromBills(bills, periodStart);
    if (!response.items.length || bills.length > expectedTotal) throw new Error('账单分页不完整');
  }
  throw new Error('历史账单较多，超过本次读取上限；请在历史账单中核对');
};
