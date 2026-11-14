// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  confirmSettlementMonthly,
  getSettlementBootstrap,
  getSettlementMonthlyWorkspace,
  previewSettlementMonthly,
  verifyToken,
} from '../../services/api';
import type {
  SettlementAccount,
  SettlementBill,
  SettlementBootstrapResponse,
  SettlementMonthlyPeriod,
  SettlementMonthlyPreviewResponse,
  SettlementMonthlyWorkspaceResponse,
  SettlementMonthlyWorkspaceRow,
} from '../../types';
import MonthlyWorkspace, { buildMonthlyPreviewRequest, monthlyPeriodLabel } from './MonthlyWorkspace';
import { clearConfirmDialogs, ConfirmDialogHost } from '../ui/ConfirmDialog';
import { get } from '../../services/request';
import { getCloudDrafts, saveCloudDraft } from '../../services/api/settlementDrafts';
import type { MonthlyCloudDraft } from '../../services/api/settlementDrafts';
vi.mock('../../services/api/settlementDrafts', () => ({ getCloudDrafts: vi.fn(), saveCloudDraft: vi.fn() }));

vi.mock('../../services/request', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../services/request')>(),
  get: vi.fn(),
}));

vi.mock('../../services/api', () => ({
  confirmSettlementMonthly: vi.fn(),
  getSettlementBootstrap: vi.fn(),
  getSettlementMonthlyWorkspace: vi.fn(),
  previewSettlementMonthly: vi.fn(),
  verifyToken: vi.fn(),
}));

const period = (overrides: Partial<SettlementMonthlyPeriod> = {}): SettlementMonthlyPeriod => ({
  period_start: '2026-09-15',
  period_end: '2026-09-21',
  cutoff_date: '2026-09-21',
  slot: 3,
  month: '2026-09',
  is_finished: false,
  can_confirm: false,
  ...overrides,
});

const account = (id: string, name: string): SettlementAccount => ({
  account_id: id,
  account_name: name,
  schedule: { anchor_date: '2026-09-15', revision: 1 },
  assignment: {
    partner: '小王',
    partner_key: 'partner-xw',
    rule_template_id: 1,
    fixed_exclusions: { item_ids: [], order_ids: [] },
    effective_period_start: '2026-09-15',
    current_rule: { version: 1, name: '四六', tiers: [{ up_to_cents: null, owner_bps: 4000, partner_bps: 6000 }] },
    next_rule: null,
  },
  current_period: { period_start: '2026-09-15', period_end: '2026-09-22' },
  configured: true,
});

const workspaceRow = (
  id: string,
  name: string,
  overrides: Partial<SettlementMonthlyWorkspaceRow> = {},
): SettlementMonthlyWorkspaceRow => ({
  account: { account_id: id, account_name: name },
  bill: null,
  preview: {
    partner: '小王',
    partner_key: 'partner-xw',
    gross_revenue_cents: 180_000,
    exclusion_cents: 20_000,
    pre_polish_base_cents: 160_000,
    source: {},
    config: {},
    selectable_items: [],
    selectable_orders: [],
    blockers: [],
    warnings: [],
  },
  polish: {
    baseline_status: 'missing',
    baseline_cents: null,
    baseline_entry_id: null,
    baseline_period_start: null,
    needs_override: true,
  },
  transition: { status: 'ready', blocker: null },
  blockers: [],
  ...overrides,
});

const bootstrap = (accounts: SettlementAccount[]): SettlementBootstrapResponse => ({
  success: true,
  accounts,
  rule_templates: [],
  partners: [{
    partner_key: 'partner-xw',
    partner: '小王',
    account_count: accounts.length,
    confirmed_owner_share_cents: 0,
    received_cents: 0,
    outstanding_cents: 0,
  }],
  bill_counts: { draft: 0, confirmed: 0, void: 0 },
});

const workspace = (
  rows: SettlementMonthlyWorkspaceRow[],
  currentPeriod = period(),
): SettlementMonthlyWorkspaceResponse => ({
  success: true,
  period: currentPeriod,
  previous_period: { period_start: '2026-09-08', period_end: '2026-09-14', slot: 2, month: '2026-09' },
  next_period: { period_start: '2026-09-22', period_end: '2026-09-28', slot: 4, month: '2026-09' },
  rows,
});

const previewResponse = (
  id: string,
  name: string,
  cumulative: number,
  baseline: number,
  ownerShare: number,
  token: string | null,
  currentPeriod: SettlementMonthlyPeriod,
): SettlementMonthlyPreviewResponse => ({
  success: true,
  period: currentPeriod,
  preview: {
    account_id: id,
    account_name: name,
    partner: '小王',
    polish: {
      cumulative_cents: cumulative,
      baseline_cents: baseline,
      fee_cents: cumulative - baseline,
      baseline_kind: baseline === 0 ? 'month_start' : 'prior_confirmed',
      baseline_entry_id: baseline === 0 ? null : 1,
      baseline_period_start: baseline === 0 ? null : '2026-09-08',
    },
    gross_revenue_cents: id === 'a' ? 180_000 : 90_000,
    exclusion_cents: id === 'a' ? 20_000 : 5_000,
    polish_fee_cents: cumulative - baseline,
    settlement_base_cents: id === 'a' ? 150_000 : 80_000,
    owner_share_cents: ownerShare,
    partner_share_cents: id === 'a' ? 105_000 : 48_000,
    source: {},
    config: {},
    can_confirm: Boolean(token),
    blockers: token ? [] : [{ message: '本账期尚未结束，只能预览' }],
    warnings: [],
    input_fingerprint: `input-${id}`,
    result_fingerprint: `result-${id}`,
  },
  confirmation_token: token,
  confirmation_expires_at: token ? 9999999999 : null,
});

const confirmedBill = (id: number, accountId: string, accountName: string, ownerShare: number): SettlementBill => ({
  id,
  revision: 1,
  account_id: accountId,
  account_name: accountName,
  partner: '小王',
  partner_key: 'partner-xw',
  period_start: '2026-09-15',
  period_end: '2026-09-22',
  status: 'confirmed',
  gross_revenue_cents: 100_000,
  exclusion_cents: 0,
  polish_fee_cents: 1_000,
  settlement_base_cents: 99_000,
  owner_share_cents: ownerShare,
  partner_share_cents: 99_000 - ownerShare,
  received_cents: 0,
  outstanding_cents: ownerShare,
  exclusion: { amount_cents: 0, input: { mode: 'none', item_ids: [], order_ids: [], manual_amount_cents: 0, manual_note: '' } },
  source: { order_count: 1, amount_known_count: 1, source_revision: 'r', source_fingerprint: 'f' },
  rule: { template_id: 1, version_id: 1, name: '四六', tiers: [{ up_to_cents: null, owner_bps: 4000, partner_bps: 6000 }] },
  blockers: [],
  warnings: [],
});

const openEditor = async (name = '示例账号 A') => {
  const card = await screen.findByRole('button', { name: `编辑 ${name} 结算` });
  card.focus();
  fireEvent.click(card);
  return screen.findByRole('dialog', { name: `${name} · 编辑结算` });
};

const closeEditor = () => fireEvent.click(screen.getByRole('button', { name: '保留并关闭' }));

describe('MonthlyWorkspace', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    vi.mocked(get).mockResolvedValue([]);
    vi.mocked(verifyToken).mockResolvedValue({ authenticated: true, user_id: 7, username: 'tester', is_admin: false });
    const drafts = new Map<string, MonthlyCloudDraft>();
    vi.mocked(getCloudDrafts).mockImplementation(async start => {
      const owner = (await verifyToken()).user_id;
      return { success: true, owner_user_id: owner, period_start: start, items: [...drafts.values()].filter(d => d.owner_user_id === owner && d.period_start === start), pending_previous: [] };
    });
    vi.mocked(saveCloudDraft).mockImplementation(async (id, request) => {
      const draft: MonthlyCloudDraft = { version: 1, owner_user_id: (await verifyToken()).user_id, account_id: id, period_start: request.period_start, cutoff_date: request.cutoff_date, revision: request.expected_revision + 1, previous_revision: request.expected_revision, save_id: request.save_id, updated_at: Date.now() / 1000, data: request.data };
      drafts.set(`${draft.owner_user_id}:${draft.period_start}:${id}`, draft);
      return { success: true, draft, replayed: false };
    });
  });

  afterEach(() => {
    clearConfirmDialogs();
    cleanup();
  });

  it('renders monthly period_end as an inclusive cutoff', () => {
    expect(monthlyPeriodLabel(period())).toBe('2026/09/15 — 2026/09/21');
  });

  it('requires an explicit missing baseline and never substitutes zero', () => {
    const row = workspaceRow('a', '示例账号 A');
    const missing = buildMonthlyPreviewRequest(row, period(), {
      cumulative: '238.60',
      baselineOverride: '',
      exclusionMode: 'none',
      manualAmount: '',
      manualNote: '',
      itemIds: [],
      orderIds: [],
      dirty: true,
      review: null,
      reviewError: '',
    });
    expect(missing.request).toBeNull();
    expect(missing.error).toContain('截至 2026-09-14');

    const explicit = buildMonthlyPreviewRequest(row, period(), {
      cumulative: '238.60',
      baselineOverride: '138.60',
      exclusionMode: 'none',
      manualAmount: '',
      manualNote: '',
      itemIds: [],
      orderIds: [],
      dirty: true,
      review: null,
      reviewError: '',
    });
    expect(explicit.request).toMatchObject({
      account_id: 'a',
      period_start: '2026-09-15',
      cutoff_date: '2026-09-21',
      polish_cumulative_cents: 23_860,
      baseline_override_cents: 13_860,
      exclusion: { mode: 'none' },
    });
  });

  it('groups a historical period by the partner snapshot effective for that period', async () => {
    const baseRow = workspaceRow('a', '示例账号 A');
    const historicalRow: SettlementMonthlyWorkspaceRow = {
      ...baseRow,
      preview: baseRow.preview ? { ...baseRow.preview, partner: '老王', partner_key: 'partner-old' } : null,
    };
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([historicalRow]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));

    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);

    expect(await screen.findByLabelText('老王 结算组')).toBeInTheDocument();
    expect(screen.queryByLabelText('小王 结算组')).not.toBeInTheDocument();
  });

  it('defaults an anchored account to the server supplied 15–21 ongoing period and keeps it preview-only', async () => {
    const row = workspaceRow('a', '示例账号 A');
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    vi.mocked(previewSettlementMonthly).mockResolvedValue(previewResponse('a', '示例账号 A', 23_860, 13_860, 55_000, null, period()));

    render(<><MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} /><ConfirmDialogHost /></>);

    expect(await screen.findByRole('region', { name: '月结算工作台' })).toBeInTheDocument();
    expect(screen.getAllByText('2026/09/15 — 2026/09/21').length).toBeGreaterThan(0);
    expect(screen.getByText('进行中，仅预览')).toBeInTheDocument();
    await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '138.60' } });
    const cumulative = screen.getByLabelText('示例账号 A 本月累计擦亮费');
    cumulative.focus();
    fireEvent.change(cumulative, { target: { value: '238.60' } });
    expect(screen.getByLabelText('示例账号 A 本月累计擦亮费')).toBe(cumulative);
    expect(cumulative).toHaveFocus();
    closeEditor();
    fireEvent.click(screen.getByRole('button', { name: '下一个月内账期' }));
    expect(await screen.findByRole('alertdialog', { name: '切换到其他账期？' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    await openEditor();
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));

    await waitFor(() => expect(previewSettlementMonthly).toHaveBeenCalledWith({
      account_id: 'a',
      period_start: '2026-09-15',
      cutoff_date: '2026-09-21',
      polish_cumulative_cents: 23_860,
      baseline_override_cents: 13_860,
      exclusion: { mode: 'auto', item_ids: [], order_ids: [] },
    }));
    expect(await screen.findByRole('dialog', { name: '本期核对单' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '进行中，仅可预览' })).toBeDisabled();
    expect(screen.getAllByText('¥100.00').length).toBeGreaterThan(0);
  });

  it('uses one review sheet to confirm multiple accounts while preserving each exact reviewed request', async () => {
    const finished = period({ is_finished: true, can_confirm: true });
    const rows = [
      workspaceRow('a', '示例账号 A', { polish: { baseline_status: 'prior_confirmed', baseline_cents: 13_860, baseline_entry_id: 1, baseline_period_start: '2026-09-08', needs_override: false } }),
      workspaceRow('b', '示例账号 B', { preview: { ...workspaceRow('b', '示例账号 B').preview!, gross_revenue_cents: 90_000, exclusion_cents: 5_000, pre_polish_base_cents: 85_000 }, polish: { baseline_status: 'prior_confirmed', baseline_cents: 5_000, baseline_entry_id: 2, baseline_period_start: '2026-09-08', needs_override: false } }),
    ];
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace(rows, finished));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A'), account('b', '示例账号 B')]));
    vi.mocked(previewSettlementMonthly).mockImplementation(async (request) => request.account_id === 'a'
      ? previewResponse('a', '示例账号 A', request.polish_cumulative_cents, 13_860, 55_000, 'token-a', finished)
      : previewResponse('b', '示例账号 B', request.polish_cumulative_cents, 5_000, 32_000, 'token-b', finished));
    vi.mocked(confirmSettlementMonthly).mockImplementation(async (request) => ({
      success: true,
      replayed: false,
      monthly_entry: {
        id: request.account_id === 'a' ? 11 : 12,
        version: 1,
        period_start: request.period_start,
        period_end: finished.period_end,
        cutoff_date: request.cutoff_date,
        polish_cumulative_cents: request.polish_cumulative_cents,
        polish_baseline_cents: request.account_id === 'a' ? 13_860 : 5_000,
        polish_fee_cents: request.account_id === 'a' ? 10_000 : 5_000,
        baseline_kind: 'prior_confirmed',
        baseline_entry_id: request.account_id === 'a' ? 1 : 2,
      },
      bill: confirmedBill(request.account_id === 'a' ? 101 : 102, request.account_id, request.account_id === 'a' ? '示例账号 A' : '示例账号 B', request.account_id === 'a' ? 55_000 : 32_000),
    }));

    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '238.60' } });
    closeEditor();
    await openEditor('示例账号 B');
    fireEvent.change(screen.getByLabelText('示例账号 B 本月累计擦亮费'), { target: { value: '100.00' } });
    closeEditor();
    fireEvent.click(screen.getByRole('button', { name: '核对本期' }));

    const confirmAll = await screen.findByRole('button', { name: '确认以上 2 张账单' });
    const totals = screen.getByLabelText('核对单合作人合计');
    expect(within(totals).getByText('小王')).toBeInTheDocument();
    expect(within(totals).getByText('¥870.00')).toBeInTheDocument();
    expect(screen.getAllByText('计算明细')).toHaveLength(2);
    expect(screen.getAllByText('¥550.00').length).toBeGreaterThan(0);
    expect(screen.getAllByText('¥320.00').length).toBeGreaterThan(0);
    fireEvent.click(confirmAll);

    await waitFor(() => expect(confirmSettlementMonthly).toHaveBeenCalledTimes(2));
    const [first, second] = vi.mocked(confirmSettlementMonthly).mock.calls.map((call) => call[0]);
    expect(first).toMatchObject({
      account_id: 'a',
      cutoff_date: '2026-09-21',
      polish_cumulative_cents: 23_860,
      baseline_override_cents: null,
      confirmation_token: 'token-a',
    });
    expect(second).toMatchObject({
      account_id: 'b',
      cutoff_date: '2026-09-21',
      polish_cumulative_cents: 10_000,
      baseline_override_cents: null,
      confirmation_token: 'token-b',
    });
    expect(first.idempotency_key).toMatch(/^monthly-20260915-a-/);
    expect(second.idempotency_key).toMatch(/^monthly-20260915-b-/);
    await waitFor(() => expect(screen.getAllByText('已确认').length).toBeGreaterThanOrEqual(2));
    expect(screen.getByRole('button', { name: '复制对账内容' })).toBeInTheDocument();
  });

  it('persists an unknown confirmation before send and restores the exact request after close and reload', async () => {
    const finished = period({ is_finished: true, can_confirm: true });
    const row = workspaceRow('a', '示例账号 A', { polish: { baseline_status: 'prior_confirmed', baseline_cents: 13_860, baseline_entry_id: 1, baseline_period_start: '2026-09-08', needs_override: false } });
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row], finished));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    vi.mocked(previewSettlementMonthly).mockResolvedValue(previewResponse('a', '示例账号 A', 23_860, 13_860, 55_000, 'token-a', finished));
    vi.mocked(confirmSettlementMonthly)
      .mockRejectedValueOnce(new Error('response lost after commit'))
      .mockResolvedValueOnce({
        success: true,
        replayed: true,
        monthly_entry: { id: 11, version: 1, period_start: finished.period_start, period_end: finished.period_end, cutoff_date: finished.cutoff_date, polish_cumulative_cents: 23_860, polish_baseline_cents: 13_860, polish_fee_cents: 10_000, baseline_kind: 'prior_confirmed', baseline_entry_id: 1 },
        bill: confirmedBill(101, 'a', '示例账号 A', 55_000),
      });

    const firstRender = render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    fireEvent.change(await screen.findByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '238.60' } });
    closeEditor();
    fireEvent.click(screen.getByRole('button', { name: '核对本期' }));
    fireEvent.click(await screen.findByRole('button', { name: '确认以上 1 张账单' }));

    await waitFor(() => expect(confirmSettlementMonthly).toHaveBeenCalledTimes(1));
    const originalPayload = vi.mocked(confirmSettlementMonthly).mock.calls[0][0];
    expect(await screen.findByRole('button', { name: '重试结果不明 1 项' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '关闭核对单' }));
    expect(await screen.findByRole('button', { name: '恢复结果不明确认' })).toBeInTheDocument();
    firstRender.unmount();

    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    expect(await screen.findByRole('dialog', { name: '本期核对单' })).toBeInTheDocument();
    expect(previewSettlementMonthly).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: '重试结果不明 1 项' }));

    await waitFor(() => expect(confirmSettlementMonthly).toHaveBeenCalledTimes(2));
    expect(vi.mocked(confirmSettlementMonthly).mock.calls[1][0]).toEqual(originalPayload);
  });

  it('restores unfinished inputs for the same user but not another authenticated user', async () => {
    const row = workspaceRow('a', '示例账号 A');
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));

    const firstRender = render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    fireEvent.change(await screen.findByLabelText('示例账号 A 上期累计基准'), { target: { value: '138.60' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '238.60' } });
    firstRender.unmount();

    const sameUser = render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    expect(await screen.findByLabelText('示例账号 A 上期累计基准')).toHaveValue('138.60');
    expect(screen.getByLabelText('示例账号 A 本月累计擦亮费')).toHaveValue('238.60');
    sameUser.unmount();

    vi.mocked(verifyToken).mockResolvedValue({ authenticated: true, user_id: 8, username: 'other', is_admin: false });
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    expect(await screen.findByLabelText('示例账号 A 上期累计基准')).toHaveValue('');
    expect(screen.getByLabelText('示例账号 A 本月累计擦亮费')).toHaveValue('');
  });

  it('keeps compact accounts in the partner row; editors preserve isolated inputs and focus', async () => {
    const rows = [workspaceRow('a', '示例账号 A'), workspaceRow('b', '示例账号 B')];
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace(rows));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A'), account('b', '示例账号 B')]));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    const a = await screen.findByRole('button', { name: '编辑 示例账号 A 结算' });
    expect(a).toHaveAttribute('aria-haspopup', 'dialog');
    expect(a).toHaveClass('monthly-account-chip');
    expect(within(a).getByRole('img', { name: '示例账号 A头像' })).toBeInTheDocument();
    expect(within(a).getByText('¥1,800.00')).toBeInTheDocument();
    expect(a).toHaveAccessibleDescription(expect.stringContaining('待补基准'));
    expect(within(a).queryByText('本次你应收')).not.toBeInTheDocument();
    expect(within(a).queryByText('本期擦亮费')).not.toBeInTheDocument();
    expect(a.closest('.monthly-partner-accounts')?.parentElement).toBe(screen.getByLabelText('小王 结算组'));
    expect(document.querySelector('.monthly-account-grid')).toBeNull();
    expect(document.querySelector('.monthly-workspace .sticky')).toBeNull();
    expect(screen.getByRole('button', { name: '核对本期' }).closest('.sd-review-action')).not.toBeNull();
    expect(screen.getByRole('group', { name: '小王 的账号' }).querySelectorAll('button')).toHaveLength(2);
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(within(screen.getByLabelText('小王 结算组')).queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: '营收趋势范围' })).not.toBeInTheDocument();
    expect(document.querySelector('.sd-charts,.sd-status,.sd-ranking')).toBeNull();
    expect(document.querySelectorAll('.sd-metric')).toHaveLength(4);
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    await openEditor();
    expect(screen.queryByLabelText('示例账号 B 本月累计擦亮费')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '138.60' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '238.60' } });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(a).toHaveFocus();
    expect(within(a).getByText('¥1,800.00')).toBeInTheDocument();
    expect(a).toHaveAccessibleDescription(expect.stringContaining('待核对'));
    await openEditor('示例账号 B');
    expect(screen.getByLabelText('示例账号 B 本月累计擦亮费')).toHaveValue('');
    closeEditor();
    await openEditor();
    expect(screen.getByLabelText('示例账号 A 上期累计基准')).toHaveValue('138.60');
    expect(screen.getByLabelText('示例账号 A 本月累计擦亮费')).toHaveValue('238.60');
    expect(screen.getByText('¥100.00')).toBeInTheDocument();
    expect(within(screen.getByRole('dialog', { name: '示例账号 A · 编辑结算' })).getByText('待核对', { selector: 'strong' })).toBeInTheDocument();
    expect(previewSettlementMonthly).not.toHaveBeenCalled();
    expect(confirmSettlementMonthly).not.toHaveBeenCalled();
  });

  it('mounts exclusion options only when expanded and preserves marks without preserving expansion', async () => {
    const row = workspaceRow('a', '示例账号 A');
    row.preview!.selectable_items = [{ item_id: 'product-1', item_title: '资料包', amount_cents: 240, order_count: 1, has_missing_amount: false }];
    row.preview!.selectable_orders = [{ order_id: 'order-1', item_id: 'product-1', item_title: '资料包', amount_cents: 240 }];
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    vi.mocked(previewSettlementMonthly).mockResolvedValue(previewResponse('a', '示例账号 A', 1000, 0, 55_000, null, period()));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    const toggle = screen.getByRole('button', { name: '调整无关收入' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole('checkbox', { name: '排除商品 资料包' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '排除订单 order-1' }));
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '10' } });
    closeEditor();
    const card = screen.getByRole('button', { name: '编辑 示例账号 A 结算' });
    expect(card).toHaveAccessibleDescription(expect.stringContaining('待核对'));
    await openEditor();
    expect(within(screen.getByRole('dialog', { name: '示例账号 A · 编辑结算' })).getAllByText('待核对', { selector: 'strong' })).toHaveLength(2);
    expect(screen.getByRole('button', { name: '调整无关收入' })).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByText('另选 1 个商品 · 1 笔订单')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '调整无关收入' }));
    expect(screen.getByRole('checkbox', { name: '排除商品 资料包' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: '排除订单 order-1' })).toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    await waitFor(() => expect(previewSettlementMonthly).toHaveBeenCalledWith(expect.objectContaining({ exclusion: { mode: 'auto', item_ids: ['product-1'], order_ids: ['order-1'] } })));
    expect(confirmSettlementMonthly).not.toHaveBeenCalled();
  });

  it('keeps invalid inputs in the editor without posting or opening an empty review sheet', async () => {
    const row = workspaceRow('a', '示例账号 A');
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    const editor = await openEditor();
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    expect(within(editor).getByRole('alert')).toHaveTextContent('确认为 0 也要输入 0');
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '10' } });
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    expect(within(editor).getByRole('alert')).toHaveTextContent('缺少可信上期累计');
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '20' } });
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    expect(within(editor).getByRole('alert')).toHaveTextContent('本月累计不能小于基准');
    expect(screen.queryByRole('dialog', { name: '本期核对单' })).not.toBeInTheDocument();
    expect(previewSettlementMonthly).not.toHaveBeenCalled();
    expect(confirmSettlementMonthly).not.toHaveBeenCalled();
  });

  it('shows confirmed account snapshot as read-only rather than opening editable fees', async () => {
    const bill = confirmedBill(101, 'a', '示例账号 A', 55_000);
    bill.monthly = { id: 11, version: 1, polish_cumulative_cents: 23_860, polish_baseline_cents: 13_860, polish_fee_cents: 10_000, baseline_kind: 'prior_confirmed', baseline_entry_id: 1 };
    const row = workspaceRow('a', '示例账号 A', { bill });
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row], period({ is_finished: true, can_confirm: true })));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '查看 示例账号 A 结算' }));
    const dialog = await screen.findByRole('dialog', { name: '示例账号 A · 结算详情' });
    expect(within(dialog).getByText('¥238.60')).toBeInTheDocument();
    expect(within(dialog).getByText('¥138.60')).toBeInTheDocument();
    expect(within(dialog).getByText('¥100.00')).toBeInTheDocument();
    expect(within(dialog).queryByRole('textbox')).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: '核对 示例账号 A' })).not.toBeInTheDocument();
    expect(previewSettlementMonthly).not.toHaveBeenCalled();
  });

  it('locks modal inputs and close actions during preview and does not duplicate a request', async () => {
    const row = workspaceRow('a', '示例账号 A');
    let resolve!: (value: SettlementMonthlyPreviewResponse) => void;
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    vi.mocked(previewSettlementMonthly).mockReturnValue(new Promise((done) => { resolve = done; }));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    const editor = await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '0' } });
    const review = screen.getByRole('button', { name: '核对 示例账号 A' });
    fireEvent.click(review);
    fireEvent.click(review);
    expect(screen.getByLabelText('示例账号 A 本月累计擦亮费')).toBeDisabled();
    expect(screen.getByRole('button', { name: '保留并关闭' })).toBeDisabled();
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.pointerDown(editor);
    expect(editor).toBeInTheDocument();
    await waitFor(() => expect(previewSettlementMonthly).toHaveBeenCalledTimes(1));
    expect(vi.mocked(saveCloudDraft).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(previewSettlementMonthly).mock.invocationCallOrder[0]);
    resolve(previewResponse('a', '示例账号 A', 0, 0, 55_000, null, period()));
    await screen.findByRole('dialog', { name: '本期核对单' });
    fireEvent.click(screen.getByRole('button', { name: '关闭核对单' }));
    expect(screen.getByRole('dialog', { name: '示例账号 A · 编辑结算' })).toBeInTheDocument();
    expect(screen.getByLabelText('示例账号 A 本月累计擦亮费')).not.toBeDisabled();
    closeEditor();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(document.body.style.position).not.toBe('fixed');
  });

  it('invalidates the visible server receivable when inputs change after review', async () => {
    const row = workspaceRow('a', '示例账号 A');
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    vi.mocked(previewSettlementMonthly).mockResolvedValue(previewResponse('a', '示例账号 A', 1000, 0, 55_000, null, period()));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '10' } });
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    await screen.findByRole('dialog', { name: '本期核对单' });
    fireEvent.click(screen.getByRole('button', { name: '关闭核对单' }));
    closeEditor();
    const card = screen.getByRole('button', { name: '编辑 示例账号 A 结算' });
    expect(within(card).getByText('¥1,800.00')).toBeInTheDocument();
    const editor = await openEditor();
    expect(within(editor).getByText('¥550.00')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '20' } });
    expect(within(editor).queryByText('¥550.00')).not.toBeInTheDocument();
    expect(within(editor).getByText('¥20.00')).toBeInTheDocument();
    expect(within(editor).getByText('待核对', { selector: 'strong' })).toBeInTheDocument();
    closeEditor();
    expect(within(card).queryByText('¥550.00')).not.toBeInTheDocument();
    expect(within(card).getByText('¥1,800.00')).toBeInTheDocument();
  });

  it('returns to the originating card after a single-account confirmation and releases both modal layers', async () => {
    const finished = period({ is_finished: true, can_confirm: true });
    const row = workspaceRow('a', '示例账号 A');
    const bill = confirmedBill(101, 'a', '示例账号 A', 55_000);
    bill.monthly = { id: 11, version: 1, polish_cumulative_cents: 1000, polish_baseline_cents: 0, polish_fee_cents: 1000, baseline_kind: 'override', baseline_entry_id: null };
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValueOnce(workspace([row], finished)).mockResolvedValue(workspace([{ ...row, bill }], finished));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    vi.mocked(previewSettlementMonthly).mockResolvedValue(previewResponse('a', '示例账号 A', 1000, 0, 55_000, 'token-a', finished));
    vi.mocked(confirmSettlementMonthly).mockResolvedValue({ success: true, replayed: false, bill, monthly_entry: { id: 11, version: 1, period_start: finished.period_start, period_end: finished.period_end, cutoff_date: finished.cutoff_date, polish_cumulative_cents: 1000, polish_baseline_cents: 0, polish_fee_cents: 1000, baseline_kind: 'override', baseline_entry_id: null } });
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '10' } });
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    fireEvent.click(await screen.findByRole('button', { name: '确认以上 1 张账单' }));
    await screen.findByRole('button', { name: '复制对账内容' });
    fireEvent.click(screen.getByRole('button', { name: '关闭核对单' }));
    const card = await screen.findByRole('button', { name: '查看 示例账号 A 结算' });
    await waitFor(() => expect(card).toHaveFocus());
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(document.body.style.position).not.toBe('fixed');
    expect(card.closest('[inert]')).toBeNull();
    expect(confirmSettlementMonthly).toHaveBeenCalledTimes(1);
  });

  it('validates manual replacement notes and excludes remembered checkboxes from the manual request', async () => {
    const row = workspaceRow('a', '示例账号 A');
    row.preview!.selectable_orders = [{ order_id: 'order-1', item_id: null, item_title: '示例商品', amount_cents: 240 }];
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    vi.mocked(previewSettlementMonthly).mockResolvedValue(previewResponse('a', '示例账号 A', 1000, 0, 55_000, null, period()));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 上期累计基准'), { target: { value: '0' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '10' } });
    fireEvent.click(screen.getByRole('button', { name: '调整无关收入' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '排除订单 order-1' }));
    fireEvent.change(screen.getByLabelText('示例账号 A 无关收入方式'), { target: { value: 'manual' } });
    fireEvent.change(screen.getByLabelText('示例账号 A 手工无关收入'), { target: { value: '2.40' } });
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    expect(screen.getByRole('alert')).toHaveTextContent('请填写备注');
    expect(previewSettlementMonthly).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('示例账号 A 无关收入备注'), { target: { value: ' 本期无关订单汇总 ' } });
    fireEvent.click(screen.getByRole('button', { name: '核对 示例账号 A' }));
    await waitFor(() => expect(previewSettlementMonthly).toHaveBeenCalledWith(expect.objectContaining({ exclusion: { mode: 'manual', manual_amount_cents: 240, manual_note: '本期无关订单汇总' } })));
  });

  it('uses account IDs for optional avatars and keeps only images in memory, not account details', async () => {
    const rows = [workspaceRow('a', '同名'), workspaceRow('b', '同名')];
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace(rows));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '同名'), account('b', '同名')]));
    vi.mocked(get).mockResolvedValue([{ id: 'b', avatar_url: 'http://avatar.example.test/b.png', value: 'fixture-not-for-storage' }, { id: 'a', avatar_url: 'https://avatar.example.test/a.png' }]);
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    const chips = await screen.findAllByRole('button', { name: '编辑 同名 结算' });
    await waitFor(() => expect(chips[0].querySelector('img')).toHaveAttribute('src', 'https://avatar.example.test/a.png'));
    expect(chips[1].querySelector('img')).toHaveAttribute('src', 'https://avatar.example.test/b.png');
    fireEvent.error(chips[0].querySelector('img')!);
    expect(within(chips[0]).getByRole('img')).toHaveTextContent('同');
    fireEvent.click(chips[1]);
    fireEvent.change(screen.getByLabelText('同名 本月累计擦亮费'), { target: { value: '12.34' } });
    closeEditor();
    fireEvent.click(chips[0]);
    expect(screen.getByLabelText('同名 本月累计擦亮费')).toHaveValue('');
    expect(get).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledWith('/cookies/details', undefined, expect.any(AbortSignal), 8000);
    expect(JSON.stringify(sessionStorage)).not.toContain('fixture-not-for-storage');
    expect(JSON.stringify(sessionStorage)).not.toContain('avatar.example.test');
  });

  it('does not block settlement while avatars are loading or when the optional request fails', async () => {
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([workspaceRow('a', '示例账号 A')]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    let reject!: (reason: Error) => void;
    vi.mocked(get).mockReturnValue(new Promise((_resolve, fail) => { reject = fail; }));
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    const editor = await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '10' } });
    reject(new Error('头像加载失败'));
    await waitFor(() => expect(within(editor).getByLabelText('示例账号 A 本月累计擦亮费')).toHaveValue('10'));
    expect(screen.queryByText('月结算工作台加载失败')).not.toBeInTheDocument();
    closeEditor();
    expect(screen.getByRole('img', { name: '示例账号 A头像' })).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(1);
  });

  it('renders every account and distinguishes unknown revenue from a real zero and confirmed snapshots', async () => {
    const rows = Array.from({ length: 7 }, (_, i) => workspaceRow(String(i), `账号 ${i}`));
    rows[0].preview!.gross_revenue_cents = 0;
    rows[1].preview!.gross_revenue_cents = null;
    rows[2].bill = confirmedBill(10, '2', '账号 2', 55_000);
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace(rows));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap(rows.map((r) => account(r.account.account_id, r.account.account_name))));
    vi.mocked(get).mockResolvedValue([{ id: '0', avatar_url: 'javascript:alert(1)' }, { id: '1', avatar_url: 'https://name:pass@avatar.example.test/p.png' }]);
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    const group = await screen.findByRole('group', { name: '小王 的账号' });
    expect(within(group).getAllByRole('button')).toHaveLength(7);
    expect(within(group).getAllByRole('img')).toHaveLength(7);
    expect(group.querySelectorAll('img')).toHaveLength(0);
    expect(within(screen.getByRole('button', { name: '编辑 账号 0 结算' })).getByText('¥0.00')).toBeInTheDocument();
    expect(within(screen.getByRole('button', { name: '编辑 账号 1 结算' })).getByText('待核对')).toBeInTheDocument();
    expect(within(screen.getByRole('button', { name: '查看 账号 2 结算' })).getByText('¥1,000.00')).toBeInTheDocument();
    expect(document.querySelectorAll('.monthly-account-card,.monthly-account-grid')).toHaveLength(0);
  });

  it('keeps an independent recovery entry for an unknown receipt after the server balance is already zero', async () => {
    const finished = period({ is_finished: true, can_confirm: true });
    const zeroBalanceBill = confirmedBill(101, 'a', '示例账号 A', 55_000);
    zeroBalanceBill.received_cents = 55_000;
    zeroBalanceBill.outstanding_cents = 0;
    const row = workspaceRow('a', '示例账号 A', {
      bill: zeroBalanceBill,
      polish: { baseline_status: 'prior_confirmed', baseline_cents: 13_860, baseline_entry_id: 1, baseline_period_start: '2026-09-08', needs_override: false },
    });
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row], finished));
    vi.mocked(getSettlementBootstrap).mockResolvedValue({
      ...bootstrap([account('a', '示例账号 A')]),
      partners: [{ partner_key: 'partner-xw', partner: '小王', account_count: 1, confirmed_owner_share_cents: 55_000, received_cents: 55_000, outstanding_cents: 0 }],
    });
    const onReceiveMoney = vi.fn();
    const pendingReceipt = { partnerKey: 'partner-xw', partnerName: '小王', defaultAmountCents: 87_000, currentDueCents: 0, oldDebtCents: 0 };

    render(<MonthlyWorkspace pendingReceipts={[pendingReceipt]} onOpenRules={vi.fn()} onReceiveMoney={onReceiveMoney} />);

    const recovery = await screen.findByRole('button', { name: '恢复 小王 结果不明收款' });
    expect(recovery).not.toBeDisabled();
    fireEvent.click(recovery);
    expect(onReceiveMoney).toHaveBeenCalledWith(pendingReceipt);
  });

  it('restores unfinished polish inputs from localStorage after remount', async () => {
    const row = workspaceRow('a', '示例账号 A');
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));

    const first = render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    fireEvent.change(screen.getByLabelText('示例账号 A 本月累计擦亮费'), { target: { value: '12.34' } });

    await waitFor(() => {
      const stored = JSON.parse(localStorage.getItem('settlement:monthly-edits:v1:7:2026-09-15') || '{}');
      expect(stored.a?.cumulative).toBe('12.34');
    });

    first.unmount();
    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={vi.fn()} />);
    await openEditor();
    expect(screen.getByLabelText('示例账号 A 本月累计擦亮费')).toHaveValue('12.34');
  });

  it('keeps received-money enabled when the partner summary is stale zero but current bills are unpaid', async () => {
    const bill = confirmedBill(101, 'a', '示例账号 A', 55_000);
    const row = workspaceRow('a', '示例账号 A', { bill });
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue(workspace([row]));
    vi.mocked(getSettlementBootstrap).mockResolvedValue(bootstrap([account('a', '示例账号 A')]));
    const onReceiveMoney = vi.fn();

    render(<MonthlyWorkspace onOpenRules={vi.fn()} onReceiveMoney={onReceiveMoney} />);

    const receive = await screen.findByRole('button', { name: '收到 小王 的钱' });
    expect(receive).not.toBeDisabled();
    fireEvent.click(receive);
    expect(onReceiveMoney).toHaveBeenCalledWith({
      partnerKey: 'partner-xw',
      partnerName: '小王',
      defaultAmountCents: 55_000,
      currentDueCents: 55_000,
      oldDebtCents: 0,
    });
  });

});
