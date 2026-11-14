// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from '../../services/request';
import type { SettlementAccount, SettlementBill, SettlementBootstrapResponse, SettlementMonthlyPreviewResponse, SettlementMonthlyWorkspaceResponse, SettlementMonthlyWorkspaceRow } from '../../types';
import SettlementDashboard from './SettlementDashboard';
import { dashboardMoney, dashboardOverview, dashboardPeriods, debtFromBills, loadHistoricalDebt, loadRevenueHistory, revenueComparison, revenuePoint, rowRevenue, sumCents, type RevenuePoint } from './settlementDashboardModel';

vi.mock('../../services/request', () => ({ get: vi.fn() }));
const row = (id: string, gross: number | null = 10000, partner = '甲'): SettlementMonthlyWorkspaceRow => ({
  account: { account_id: id, account_name: `账号${id}` }, bill: null,
  preview: { partner, partner_key: partner, gross_revenue_cents: gross, exclusion_cents: 0, pre_polish_base_cents: gross, source: { order_count: 1, amount_known_count: 1 }, config: {}, selectable_items: [], selectable_orders: [], blockers: [], warnings: [] },
  polish: { baseline_status: 'missing', baseline_cents: null, baseline_entry_id: null, baseline_period_start: null, needs_override: true },
  transition: { status: 'ready', blocker: null }, blockers: [],
});
const workspace = (rows = [row('a')], start = '2026-09-15'): SettlementMonthlyWorkspaceResponse => ({
  success: true, period: { ...dashboardPeriods(start).at(-1)!, cutoff_date: dashboardPeriods(start).at(-1)!.period_end, slot: 3, month: start.slice(0, 7), is_finished: true, can_confirm: true },
  previous_period: null, next_period: null, rows,
});
const bootstrap = (rows = [row('a')], anchor = '2026-09-15'): SettlementBootstrapResponse => ({
  success: true, accounts: rows.map((r) => ({ account_id: r.account.account_id, account_name: r.account.account_name, schedule: { anchor_date: anchor, revision: 1 }, assignment: null, current_period: null, configured: true })),
  partners: [], rule_templates: [], bill_counts: { draft: 0, confirmed: 0, void: 0 },
});
const review = (id: string, value: number, start = '2026-09-15'): SettlementMonthlyPreviewResponse => ({
  success: true, period: workspace([], start).period, preview: { account_id: id, account_name: `账号${id}`, partner: '甲', owner_share_cents: value, gross_revenue_cents: 10000, source: { order_count: 1, amount_known_count: 1 }, blockers: [], warnings: [] } as unknown as SettlementMonthlyPreviewResponse['preview'], confirmation_token: null, confirmation_expires_at: null,
});
const bill = (id = 1, remaining = 3000, start = '2026-09-08'): SettlementBill => ({
  id, account_id: 'removed-account', account_name: '旧账号', partner_key: '甲', partner: '甲', status: 'confirmed',
  period_start: start, period_end: start === '2026-09-08' ? '2026-09-15' : '2026-09-22',
  owner_share_cents: 4000, gross_revenue_cents: 10000, received_cents: 4000 - remaining, outstanding_cents: remaining,
  source: { order_count: 1, amount_known_count: 1 },
} as SettlementBill);
const response = (items: SettlementBill[], total = items.length, offset = 0) => ({ success: true, items, total, offset, limit: 200 });
beforeEach(() => { vi.resetAllMocks(); vi.mocked(get).mockRejectedValue(new Error('offline')); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('settlement dashboard data boundaries', () => {
  it('adds integer cents and treats absent, negative, decimal and overflow as unknown', () => {
    expect(sumCents([101, 209])).toBe(310); expect(sumCents([])).toBe(0);
    for (const value of [null, undefined, -1, 1.1, Infinity, NaN]) expect(sumCents([1, value])).toBeNull();
    expect(sumCents([Number.MAX_SAFE_INTEGER, 1])).toBeNull();
    expect(dashboardMoney(Number.MAX_SAFE_INTEGER)).toBe('¥90,071,992,547,409.91');
    expect(dashboardMoney(0)).toBe('¥0.00'); expect(dashboardMoney(null)).toBe('待核对');
  });
  it('uses real fixed calendar slots across short month ends, leap years and new years', () => {
    expect(dashboardPeriods('2026-10-01').slice(-3)).toEqual([{ period_start: '2026-09-22', period_end: '2026-09-28' }, { period_start: '2026-09-29', period_end: '2026-09-30' }, { period_start: '2026-10-01', period_end: '2026-10-07' }]);
    expect(dashboardPeriods('2026-03-01').at(-2)?.period_start).toBe('2026-02-22');
    expect(dashboardPeriods('2028-03-01').at(-2)).toEqual({ period_start: '2028-02-29', period_end: '2028-02-29' });
    expect(dashboardPeriods('2027-01-01').at(-2)?.period_end).toBe('2026-12-31');
    expect(() => dashboardPeriods('2026-02-29')).toThrow(); expect(() => dashboardPeriods('2026-09-02')).toThrow();
  });
  it('does not mistake the backend known-amount subtotal for complete revenue', () => {
    const r = row('a', 10000); r.preview!.blockers = [{ code: 'source_amount_missing', message: '缺失' }];
    expect(rowRevenue(r, workspace().period)).toBeNull();
    r.preview!.blockers = []; r.preview!.source = { order_count: 2, amount_known_count: 1 };
    expect(rowRevenue(r, workspace().period)).toBeNull();
  });
  it('keeps confirmed snapshots ahead of current orders or local previews', () => {
    const r = row('a', 99900); r.bill = bill();
    expect(rowRevenue(r, workspace().period, { a: { review: review('a', 3000) } })).toBe(10000);
    expect(dashboardOverview(workspace([r]), bootstrap([r])).confirmed).toBe(4000);
  });
  it('requires every pending account to have a matching server preview, including zero-revenue accounts', () => {
    const w = workspace([row('a', 0), row('b')]); const base = bootstrap(w.rows);
    expect(dashboardOverview(w, base).pending).toBeNull();
    expect(dashboardOverview(w, base, { a: { review: review('a', 0) } }).pendingMissing).toBe(1);
    expect(dashboardOverview(w, base, { a: { review: review('a', 0) }, b: { review: review('b', 3000) } }).pending).toBe(3000);
    expect(dashboardOverview(w, base, { a: { review: review('a', 0, '2026-09-08') } }).pendingMissing).toBe(2);
    expect(dashboardOverview(w, base, { a: { review: review('other', 0) } }).pendingMissing).toBe(2);
  });
  it('uses four mutually exclusive states, including partially received confirmed bills', () => {
    const rows = [row('a', 0), row('b'), row('c'), row('d')]; rows[2].bill = bill(2, 3000); rows[3].bill = bill(3, 0);
    const result = dashboardOverview(workspace(rows), bootstrap(rows), { b: { review: review('b', 1000) } });
    expect(result.states.map((s) => s.count)).toEqual([1, 1, 1, 1]); expect(result.total).toBe(4);
    expect(result.confirmed).toBe(8000); expect(result.received).toBe(5000);
  });
  it('marks anomalous confirmed balances as pending rather than settled', () => {
    const r = row('a'); r.bill = { ...bill(), outstanding_cents: null };
    const result = dashboardOverview(workspace([r]), bootstrap([r]));
    expect(result.invalidStates).toBe(1); expect(result.states[0].count).toBe(1);
  });
  it('ranks partner sums, not the largest individual accounts, without sorting source arrays', () => {
    const rows = [row('a', 600, '甲'), row('b', 600, '甲'), row('c', 1000, '乙'), row('d', 0, '丙')];
    const before = JSON.stringify(rows); const result = dashboardOverview(workspace(rows), bootstrap(rows));
    expect(result.ranking.map((p) => [p.name, p.cents])).toEqual([['甲', 1200], ['乙', 1000], ['丙', 0]]);
    expect(JSON.stringify(rows)).toBe(before);
  });
  it('does not publish an incomplete top-three when any partner value is unknown', () => {
    const rows = [row('a', 1000), row('b', null, '乙')]; const result = dashboardOverview(workspace(rows), bootstrap(rows));
    expect(result.incompletePartners).toBe(1); expect(result.ranking).toEqual([]); expect(result.revenue.cents).toBeNull();
  });
  it('does not invent a zero or a growth figure for periods before cooperation started', () => {
    expect(revenuePoint(workspace(), bootstrap().accounts).cents).toBe(10000);
    expect(revenuePoint(workspace([row('a')], '2026-09-08'), bootstrap().accounts).cents).toBeNull();
  });
  it('only computes change for complete, equal-length, finished, same-cohort periods', () => {
    const p: RevenuePoint = { period_start: '2026-09-08', period_end: '2026-09-14', cents: 10000, cohort: 'a', reason: '' };
    const c = { ...p, period_start: '2026-09-15', period_end: '2026-09-21', cents: 12500 };
    expect(revenueComparison(c, p, true)).toEqual({ text: '较上期 +25%', tone: 'up' });
    expect(revenueComparison(c, p, false).text).toContain('进行中');
    expect(revenueComparison(c, { ...p, cents: null }, true).text).toContain('暂无完整');
    expect(revenueComparison(c, { ...p, cents: 0 }, true).text).toContain('上期为 0');
    expect(revenueComparison(c, { ...p, cohort: 'b' }, true).text).toContain('范围变化');
    expect(revenueComparison(c, { ...p, period_end: '2026-09-09' }, true).text).toContain('天数不同');
  });
  it('uses only completed older bills for debt, including former accounts; excludes drafts and future periods', () => {
    const bills = [bill(), { ...bill(2), status: 'void' as const }, { ...bill(3), status: 'draft' as const }, bill(4, 700, '2026-09-15'), { ...bill(5), period_end: '2026-09-16' }];
    expect(debtFromBills(bills, '2026-09-15')).toBe(3000);
    expect(debtFromBills([{ ...bill(), outstanding_cents: null }], '2026-09-15')).toBeNull();
  });
  it('reads all debt pages with inclusive start-date cutoff and integer cents', async () => {
    vi.mocked(get).mockResolvedValueOnce(response([bill()], 2, 0)).mockResolvedValueOnce(response([bill(2, 700)], 2, 1));
    const controller = new AbortController(); expect(await loadHistoricalDebt('2026-09-15', controller.signal)).toBe(3700);
    expect(get).toHaveBeenNthCalledWith(1, '/api/settlements/periods', { status: 'confirmed', end_date: '2026-09-14', limit: 200, offset: 0 }, controller.signal, 6000);
    expect(get).toHaveBeenNthCalledWith(2, '/api/settlements/periods', expect.objectContaining({ offset: 1 }), controller.signal, 6000);
  });
  it('rejects incomplete, repeated and moving pages instead of displaying a partial balance', async () => {
    const signal = new AbortController().signal;
    vi.mocked(get).mockResolvedValueOnce(response([bill()], 2)).mockResolvedValueOnce(response([], 2, 1));
    await expect(loadHistoricalDebt('2026-09-15', signal)).rejects.toThrow('分页不完整');
    vi.mocked(get).mockResolvedValueOnce(response([bill()], 2)).mockResolvedValueOnce(response([bill()], 2, 1));
    await expect(loadHistoricalDebt('2026-09-15', signal)).rejects.toThrow('重复');
    vi.mocked(get).mockResolvedValueOnce(response([bill()], 2)).mockResolvedValueOnce(response([bill(2)], 3, 1));
    await expect(loadHistoricalDebt('2026-09-15', signal)).rejects.toThrow('变化');
  });
  it('caps debt retrieval at ten pages and honors cancellation before the first request', async () => {
    vi.mocked(get).mockImplementation(async (_path, params) => response([bill(Number(params?.offset) + 1)], 11, Number(params?.offset)) as never);
    await expect(loadHistoricalDebt('2026-09-15', new AbortController().signal)).rejects.toThrow('读取上限'); expect(get).toHaveBeenCalledTimes(10);
    vi.mocked(get).mockClear(); const controller = new AbortController(); controller.abort();
    await expect(loadHistoricalDebt('2026-09-15', controller.signal)).rejects.toThrow('取消'); expect(get).not.toHaveBeenCalled();
  });
  it('bounds history to six sequential GETs and skips unavailable pre-anchor periods', async () => {
    vi.mocked(get).mockImplementation(async (_path, params) => workspace([row('a')], String(params?.period_start)) as never);
    const points = await loadRevenueHistory(workspace(), bootstrap([row('a')], '2026-01-01').accounts, new AbortController().signal);
    expect(get).toHaveBeenCalledTimes(6); expect(points.filter((p) => p.cents === 10000)).toHaveLength(6);
    vi.mocked(get).mockClear(); const absent = await loadRevenueHistory(workspace(), bootstrap().accounts, new AbortController().signal);
    expect(get).not.toHaveBeenCalled(); expect(absent.every((p) => p.cents == null)).toBe(true);
  });
  it('leaves a gap when history returns a different period or a network failure', async () => {
    vi.mocked(get).mockResolvedValue(workspace());
    const points = await loadRevenueHistory(workspace(), bootstrap([row('a')], '2026-01-01').accounts, new AbortController().signal);
    expect(points.every((p) => p.cents == null && p.reason.includes('失败'))).toBe(true);
  });
});

describe('settlement dashboard component', () => {
  it('keeps the original review action in a compact metrics action row without the deleted panels', async () => {
    const onReview = vi.fn(); const w = workspace();
    render(<SettlementDashboard workspace={w} bootstrap={bootstrap()} edits={{}} userId={7} loading={false}
      reviewAction={<><span>已填写 1 个账号</span><button onClick={onReview}>核对本期</button></>} />);
    const status = screen.getByLabelText('本期核对操作');
    expect(status).toHaveClass('sd-review-action');
    expect(screen.queryByRole('article', { name: '账号结算状态' })).not.toBeInTheDocument();
    fireEvent.click(within(status).getByRole('button', { name: '核对本期' }));
    expect(onReview).toHaveBeenCalledTimes(1); expect(get).not.toHaveBeenCalled();
  });
  it('preserves the review action if optional statistics rendering fails and recovers on a new workspace', async () => {
    const errorLog = vi.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const w = workspace(); const b = bootstrap(); const onReview = vi.fn();
      const invalid = { ...w, rows: null as unknown as SettlementMonthlyWorkspaceRow[] };
      const view = render(<SettlementDashboard workspace={invalid} bootstrap={b} edits={{}} userId={7} loading={false}
        reviewAction={<button onClick={onReview}>核对本期</button>} />);
      expect(screen.getByRole('status')).toHaveTextContent('统计暂不可用');
      fireEvent.click(screen.getByRole('button', { name: '核对本期' }));
      expect(onReview).toHaveBeenCalledTimes(1);
      view.rerender(<SettlementDashboard workspace={w} bootstrap={b} edits={{}} userId={7} loading={false}
        reviewAction={<button onClick={onReview}>核对本期</button>} />);
      await waitFor(() => expect(screen.getByRole('article', { name: '本期总营收' })).toBeInTheDocument());
      expect(screen.getAllByRole('button', { name: '核对本期' })).toHaveLength(1);
    } finally { errorLog.mockRestore(); }
  });
  it('renders only four metrics, removes all three panels, retains real zeros, and never writes on mount', async () => {
    const w = workspace([row('a', 0)]); const b = bootstrap(w.rows);
    render(<SettlementDashboard workspace={w} bootstrap={b} edits={{}} userId={7} loading={false} />);
    expect(screen.getAllByRole('article')).toHaveLength(4);
    for (const name of ['营收趋势', '账号结算状态', '合作人营收排名']) expect(screen.queryByRole('article', { name })).not.toBeInTheDocument();
    expect(document.querySelector('.sd-charts,.sd-trend,.sd-status,.sd-ranking')).toBeNull();
    expect(within(screen.getByRole('article', { name: '本期总营收' })).getByText('¥0.00')).toBeInTheDocument();
    expect(within(screen.getByRole('article', { name: '待结算金额' })).getByText('待核对')).toBeInTheDocument();
    await waitFor(() => expect(within(screen.getByRole('article', { name: '历史欠款' })).getByText('¥0.00')).toBeInTheDocument());
    expect(get).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('营收趋势范围')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('本期核对操作')).not.toBeInTheDocument();
  });
  it('does not re-fetch history on typing; changes pending receivable only after a matching review', async () => {
    const w = workspace(); const b = bootstrap();
    const view = render(<SettlementDashboard workspace={w} bootstrap={b} edits={{}} userId={7} loading={false} />);
    await waitFor(() => expect(screen.queryByText('读取中…')).not.toBeInTheDocument());
    view.rerender(<SettlementDashboard workspace={w} bootstrap={b} edits={{ a: { review: review('a', 1234) } }} userId={7} loading={false} />);
    expect(within(screen.getByRole('article', { name: '待结算金额' })).getByText('¥12.34')).toBeInTheDocument();
    view.rerender(<SettlementDashboard workspace={w} bootstrap={b} edits={{ a: { review: null } }} userId={7} loading={false} />);
    expect(within(screen.getByRole('article', { name: '待结算金额' })).getByText('待核对')).toBeInTheDocument(); expect(get).not.toHaveBeenCalled();
  });
  it('isolates late debt responses on period or user changes and aborts abandoned requests', async () => {
    let finish!: (value: unknown) => void; let firstSignal: AbortSignal | undefined;
    vi.mocked(get).mockImplementationOnce((_path, _params, signal) => { firstSignal = signal; return new Promise((resolve) => { finish = resolve; }) as never; });
    const w = workspace(); const b = bootstrap(); b.bill_counts.confirmed = 1;
    const view = render(<SettlementDashboard workspace={w} bootstrap={b} edits={{}} userId={7} loading={false} />);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    const b2 = bootstrap(); const w2 = workspace([row('a')], '2026-09-22');
    view.rerender(<SettlementDashboard workspace={w2} bootstrap={b2} edits={{}} userId={8} loading={false} />);
    expect(firstSignal?.aborted).toBe(true);
    await act(async () => { finish(response([bill()])); });
    expect(within(screen.getByRole('article', { name: '历史欠款' })).queryByText('¥30.00')).not.toBeInTheDocument();
    await waitFor(() => expect(within(screen.getByRole('article', { name: '历史欠款' })).getByText('¥0.00')).toBeInTheDocument());
  });
  it('shows debt failure as unavailable, not a zero, with a local retry', async () => {
    const w = workspace(); const b = bootstrap(); b.bill_counts.confirmed = 1;
    render(<SettlementDashboard workspace={w} bootstrap={b} edits={{}} userId={7} loading={false} />);
    await waitFor(() => expect(within(screen.getByRole('article', { name: '历史欠款' })).getByText('暂不可用')).toBeInTheDocument());
    vi.mocked(get).mockResolvedValue(response([bill()]));
    fireEvent.click(screen.getByRole('button', { name: '刷新统计' }));
    await waitFor(() => expect(within(screen.getByRole('article', { name: '历史欠款' })).getByText('¥30.00')).toBeInTheDocument());
  });
  it('keeps an empty account set at real zero without a donut, ranking or trend controls', async () => {
    const w = workspace([]); render(<SettlementDashboard workspace={w} bootstrap={bootstrap([])} edits={{}} userId={7} loading={false} />);
    await waitFor(() => expect(screen.queryByText('读取中…')).not.toBeInTheDocument());
    expect(screen.getAllByRole('article')).toHaveLength(4);
    expect(screen.getAllByText('¥0.00', { exact: true })).toHaveLength(4);
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    // The retained revenue metric keeps its original bounded, read-only comparison request.
    expect(get).toHaveBeenCalledTimes(6);
    expect(vi.mocked(get).mock.calls.every(([path]) => path === '/api/settlements/monthly/workspace')).toBe(true);
  });
});
