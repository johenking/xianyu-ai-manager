// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { SettlementAccount, SettlementBill, SettlementPreview, SettlementPreviewRequest } from '../types';
import {
  addSettlementReceipt,
  addSettlementTransfer,
  confirmSettlementMonthly,
  confirmSettlementBill,
  createSettlementBill,
  createSettlementRule,
  getSettlementBill,
  getSettlementBootstrap,
  getSettlementMonthlyWorkspace,
  listSettlementBills,
  previewSettlementMonthly,
  previewSettlementPeriod,
  updateSettlementAssignment,
  updateSettlementBill,
  verifyToken,
} from '../services/api';
import {
  AccountBindingRow,
  allocateSettlementTransferOldestFirst,
  BillEditorModal,
  calculateSettlementOwnerShareCents,
  escapeSettlementCsvCell,
  PartnerTransferModal,
  RuleTemplateModal,
  settlementPeriodForAccount,
  settlementPeriodLabel,
  summarizeSettlementOverview,
} from './SettlementCenter';
import SettlementCenter from './SettlementCenter';
import { clearConfirmDialogs, ConfirmDialogHost } from './ui/ConfirmDialog';
import { clearToasts } from './ui/Toast';
import { ApiRequestError } from '../services/request';

vi.mock('../services/api', () => ({
  addSettlementReceipt: vi.fn(),
  addSettlementTransfer: vi.fn(),
  confirmSettlementMonthly: vi.fn(),
  confirmSettlementBill: vi.fn(),
  createSettlementBill: vi.fn(),
  createSettlementRule: vi.fn(),
  getSettlementBill: vi.fn(),
  getSettlementBootstrap: vi.fn(),
  getSettlementMonthlyWorkspace: vi.fn(),
  getSettlementSourceDiff: vi.fn(async () => ({ success: true, diff: { available: true, changed: false } })),
  listSettlementBills: vi.fn(),
  previewSettlementMonthly: vi.fn(),
  previewSettlementPeriod: vi.fn(),
  updateSettlementAssignment: vi.fn(),
  updateSettlementBill: vi.fn(),
  updateSettlementRule: vi.fn(),
  updateSettlementSchedule: vi.fn(),
  verifyToken: vi.fn(),
  voidSettlementBill: vi.fn(),
  voidSettlementReceipt: vi.fn(),
}));

const account: SettlementAccount = {
  account_id: 'account-1',
  account_name: '小小杂货铺',
  schedule: { anchor_date: '2026-09-15', revision: 2 },
  assignment: {
    partner: '小王',
    partner_key: '小王',
    rule_template_id: 1,
    fixed_exclusions: { item_ids: [], order_ids: [] },
    effective_period_start: '2026-09-15',
    current_rule: { version: 1, name: '四六/三七', tiers: [{ up_to_cents: 100000, owner_bps: 4000, partner_bps: 6000 }, { up_to_cents: null, owner_bps: 3000, partner_bps: 7000 }] },
    next_rule: null,
  },
  current_period: { period_start: '2026-09-15', period_end: '2026-09-22' },
  configured: true,
};

const baseInput: SettlementPreviewRequest = {
  period_start: '2026-09-15',
  exclusion: { mode: 'auto', item_ids: [], order_ids: [] },
  polish_fee_cents: 0,
};

const preview = (overrides: Partial<SettlementPreview> = {}): SettlementPreview => ({
  account_id: 'account-1',
  account_name: '小小杂货铺',
  partner: '小王',
  partner_key: '小王',
  period_start: '2026-09-15',
  period_end: '2026-09-22',
  gross_revenue_cents: 120000,
  exclusion_cents: 0,
  polish_fee_cents: 0,
  settlement_base_cents: 120000,
  owner_share_cents: 46000,
  partner_share_cents: 74000,
  owner_receivable_cents: 46000,
  tier_breakdown: [
    { from_cents: 0, to_cents: 100000, amount_cents: 100000, owner_bps: 4000, partner_bps: 6000, owner_share_cents: 40000, partner_share_cents: 60000 },
    { from_cents: 100000, to_cents: null, amount_cents: 20000, owner_bps: 3000, partner_bps: 7000, owner_share_cents: 6000, partner_share_cents: 14000 },
  ],
  source: {
    order_count: 2,
    amount_known_count: 2,
    source_revision: 'source-old',
    source_fingerprint: 'sha256:old',
    selectable_items: [{ item_id: 'item-1', item_title: '普通商品', order_count: 2, amount_cents: 120000, has_missing_amount: false }],
    selectable_orders: [{ order_id: 'order-1', item_id: 'item-1', item_title: '普通商品', amount_cents: 120000 }],
  },
  config: {
    config_version_id: 1,
    account_revision: 2,
    rule_template_id: 1,
    rule_version_id: 1,
    rule_version: 1,
    rule_name: '四六/三七',
    rule_tiers: [{ up_to_cents: 100000, owner_bps: 4000, partner_bps: 6000 }, { up_to_cents: null, owner_bps: 3000, partner_bps: 7000 }],
  },
  exclusion: {
    amount_cents: 0,
    input: { mode: 'auto', item_ids: [], order_ids: [], manual_amount_cents: 0, manual_note: '', fixed_item_ids: [], fixed_order_ids: [], matched_order_ids: [] },
  },
  can_confirm: true,
  blockers: [],
  warnings: [],
  ...overrides,
});

const bill = (overrides: Partial<SettlementBill> = {}): SettlementBill => ({
  id: 9,
  revision: 2,
  account_id: 'account-1',
  account_name: '小小杂货铺',
  partner: '小王',
  partner_key: '小王',
  period_start: '2026-09-15',
  period_end: '2026-09-22',
  status: 'draft',
  gross_revenue_cents: 120000,
  exclusion_cents: 0,
  polish_fee_cents: 0,
  polish_fee_note: '',
  settlement_base_cents: 120000,
  owner_share_cents: 46000,
  partner_share_cents: 74000,
  owner_receivable_cents: 46000,
  received_cents: 0,
  outstanding_cents: 0,
  replaces_bill_id: null,
  exclusion: {
    mode: 'auto',
    amount_cents: 0,
    input: { mode: 'auto', item_ids: [], order_ids: [], manual_amount_cents: 0, manual_note: '', fixed_item_ids: [], fixed_order_ids: [], matched_order_ids: [] },
  },
  tier_breakdown: preview().tier_breakdown,
  rule: { template_id: 1, version_id: 1, name: '四六/三七', tiers: account.assignment!.current_rule!.tiers },
  source: { order_count: 2, amount_known_count: 2, source_revision: 'source-old', source_fingerprint: 'sha256:old' },
  blockers: [],
  warnings: [],
  can_confirm: true,
  receipts: [],
  created_at: 1_789_444_800,
  updated_at: 1_789_444_800,
  ...overrides,
});

describe('SettlementCenter safety behaviors', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    sessionStorage.clear();
    vi.mocked(verifyToken).mockResolvedValue({ authenticated: true, user_id: 7, username: 'tester', is_admin: false });
    vi.mocked(getSettlementMonthlyWorkspace).mockResolvedValue({
      success: true,
      period: { period_start: '2026-09-15', period_end: '2026-09-21', cutoff_date: '2026-09-21', slot: 3, month: '2026-09', is_finished: false, can_confirm: false },
      previous_period: null,
      next_period: null,
      rows: [],
    });
  });

  afterEach(() => {
    clearConfirmDialogs();
    clearToasts();
    cleanup();
  });

  it('shows the inclusive seventh day even though period_end is exclusive', () => {
    expect(settlementPeriodLabel('2026-09-15', '2026-09-22')).toBe('2026/09/15 — 2026/09/21');
  });

  it('defaults each account to its latest ended period and never moves before the anchor', () => {
    const established = {
      ...account,
      schedule: { anchor_date: '2026-09-08', revision: 2 },
    };
    expect(settlementPeriodForAccount(established, 0)).toMatchObject({
      period_start: '2026-09-08',
      period_end: '2026-09-15',
      ongoing: false,
    });

    expect(settlementPeriodForAccount(account, 0)).toMatchObject({
      period_start: '2026-09-15',
      period_end: '2026-09-22',
      ongoing: true,
    });
    expect(settlementPeriodForAccount(account, -1)).toMatchObject({
      period_start: '2026-09-15',
      ongoing: true,
      clamped_to_anchor: true,
    });
  });

  it('allocates a merged transfer to the oldest confirmed debt first', () => {
    expect(allocateSettlementTransferOldestFirst([
      { id: 12, period_start: '2026-09-08', outstanding_cents: 7_000 },
      { id: 11, period_start: '2026-09-01', outstanding_cents: 5_000 },
      { id: 10, period_start: '2026-08-25', outstanding_cents: 0 },
    ], 6_000)).toEqual({ 11: 5_000, 12: 1_000 });
  });

  it('uses the same cumulative tier rounding for inline trial amounts', () => {
    expect(calculateSettlementOwnerShareCents(150_000, account.assignment!.current_rule!.tiers)).toBe(55_000);
  });

  it('uses the same semantic table DOM for history cards', async () => {
    const confirmed = bill({ status: 'confirmed', received_cents: 10_000, outstanding_cents: 36_000 });
    vi.mocked(getSettlementBootstrap).mockResolvedValue({
      success: true,
      accounts: [account],
      rule_templates: [],
      partners: [],
      bill_counts: { draft: 0, confirmed: 1, void: 0 },
    });
    vi.mocked(listSettlementBills).mockImplementation(async (query) => {
      const request = query || {};
      return request.limit === 20
        ? { success: true, items: [confirmed], total: 1, limit: 20, offset: request.offset || 0 }
        : { success: true, items: [], total: 0, limit: 100, offset: 0 };
    });
    vi.mocked(previewSettlementPeriod).mockResolvedValue({ success: true, preview: preview() });

    render(<><SettlementCenter /><ConfirmDialogHost /></>);
    await screen.findByRole('region', { name: '月结算工作台' });
    fireEvent.click(screen.getByRole('tab', { name: '历史账单' }));

    const table = await screen.findByRole('table', { name: '历史结算账单' });
    expect(table).toHaveClass('settlement-responsive-table', 'settlement-history-table');
    expect(screen.getByText('小小杂货铺').closest('td')).toHaveAttribute('data-label', '账号 / 账期');
  });

  it('keeps the legacy draft editor available for historical drafts and preserves its polish note', async () => {
    const staleDraft = bill({
      polish_fee_cents: 100,
      polish_fee_note: '原有擦亮备注',
      blockers: [{ code: 'old_missing_amount', message: '旧的待核对提示' }],
      can_confirm: false,
    });
    const fresh = preview({ blockers: [], can_confirm: true, polish_fee_cents: 100 });
    const refreshed = bill({ ...staleDraft, revision: 3, blockers: [], can_confirm: true });
    vi.mocked(getSettlementBill).mockResolvedValue({ success: true, bill: staleDraft });
    vi.mocked(previewSettlementPeriod).mockResolvedValue({ success: true, preview: fresh });
    vi.mocked(updateSettlementBill).mockResolvedValue({ success: true, bill: refreshed });

    render(<><BillEditorModal account={account} period={{ period_start: staleDraft.period_start, period_end: staleDraft.period_end }} initialBill={staleDraft} initialPreview={null} initialInput={{ ...baseInput, polish_fee_cents: 100, polish_fee_note: '原有擦亮备注' }} onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} /><ConfirmDialogHost /></>);
    const polishNote = await screen.findByDisplayValue('原有擦亮备注');
    expect(polishNote).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重新核算' }));

    await waitFor(() => expect(updateSettlementBill).toHaveBeenCalledTimes(1));
    expect(vi.mocked(updateSettlementBill).mock.calls[0][1].polish_fee_note).toBe('原有擦亮备注');
  });

  it('shows cumulative, baseline, and period polish difference for a confirmed monthly bill', async () => {
    const monthlyBill = bill({
      status: 'confirmed',
      polish_fee_cents: 10_000,
      owner_share_cents: 55_000,
      received_cents: 0,
      outstanding_cents: 55_000,
      monthly: {
        id: 11,
        version: 1,
        polish_cumulative_cents: 23_860,
        polish_baseline_cents: 13_860,
        polish_fee_cents: 10_000,
        baseline_kind: 'manual_override',
        baseline_entry_id: null,
      },
    });
    vi.mocked(getSettlementBill).mockResolvedValue({ success: true, bill: monthlyBill });

    render(<BillEditorModal account={account} period={{ period_start: monthlyBill.period_start, period_end: monthlyBill.period_end }} initialBill={monthlyBill} initialPreview={null} initialInput={{ ...baseInput, polish_fee_cents: 10_000 }} onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);

    const record = await screen.findByLabelText('月累计擦亮费记录');
    expect(within(record).getByText('¥238.60')).toBeInTheDocument();
    expect(within(record).getByText('¥138.60')).toBeInTheDocument();
    expect(within(record).getByText('¥100.00')).toBeInTheDocument();
    expect(within(record).getByText(/不是闲鱼月账单累计/)).toBeInTheDocument();
  });

  it('neutralizes spreadsheet formulas in CSV text fields', () => {
    expect(escapeSettlementCsvCell('=2+2')).toBe('"\'=2+2"');
    expect(escapeSettlementCsvCell('  @SUM(A:A)')).toBe('"\'  @SUM(A:A)"');
    expect(escapeSettlementCsvCell('normal')).toBe('"normal"');
  });

  it('keeps draft estimates out of confirmed receivable and outstanding totals', () => {
    expect(summarizeSettlementOverview([
      { state: 'confirmed', owner_share_cents: 55_000, received_cents: 30_000, outstanding_cents: 25_000 },
      { state: 'draft', owner_share_cents: 32_000, received_cents: 0, outstanding_cents: 0 },
    ])).toEqual({
      confirmed_receivable_cents: 55_000,
      received_cents: 30_000,
      outstanding_cents: 25_000,
      pending_estimated_cents: 32_000,
      pending_count: 1,
    });

    expect(summarizeSettlementOverview([
      { state: 'confirmed', owner_share_cents: 55_000, received_cents: 30_000, outstanding_cents: 25_000 },
      { state: 'confirmed', owner_share_cents: 32_000, received_cents: 0, outstanding_cents: 32_000 },
    ])).toEqual({
      confirmed_receivable_cents: 87_000,
      received_cents: 30_000,
      outstanding_cents: 57_000,
      pending_estimated_cents: 0,
      pending_count: 0,
    });
  });

  it('reuses the same receipt idempotency key after an ambiguous failed response', async () => {
    const confirmed = bill({ status: 'confirmed', outstanding_cents: 46000 });
    vi.mocked(getSettlementBill).mockResolvedValue({ success: true, bill: confirmed });
    vi.mocked(addSettlementReceipt)
      .mockRejectedValueOnce(new Error('response lost after write'))
      .mockResolvedValueOnce({
        success: true,
        receipt: { id: 1, bill_id: 9, idempotency_key: 'server-copy', amount_cents: 1000, note: '', status: 'active', created_at: 1_789_448_400 },
        payment: { receivable_cents: 46000, received_cents: 1000, outstanding_cents: 45000 },
      });

    render(<BillEditorModal account={account} period={account.current_period!} initialBill={confirmed} initialPreview={null} initialInput={baseInput} onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);

    await screen.findByText('分次收款');
    fireEvent.change(screen.getByLabelText('本次收款金额'), { target: { value: '10.00' } });
    fireEvent.click(screen.getByRole('button', { name: '记一笔收款' }));
    await waitFor(() => expect(addSettlementReceipt).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: '记一笔收款' })).not.toBeDisabled());

    fireEvent.click(screen.getByRole('button', { name: '记一笔收款' }));
    await waitFor(() => expect(addSettlementReceipt).toHaveBeenCalledTimes(2));

    const firstKey = vi.mocked(addSettlementReceipt).mock.calls[0][1].idempotency_key;
    const secondKey = vi.mocked(addSettlementReceipt).mock.calls[1][1].idempotency_key;
    expect(firstKey).toBeTruthy();
    expect(secondKey).toBe(firstKey);
  });

  it('asks before closing a bill detail with unsaved input', async () => {
    const onClose = vi.fn();
    render(<><BillEditorModal account={account} period={account.current_period!} initialBill={null} initialPreview={preview()} initialInput={baseInput} onClose={onClose} onChanged={vi.fn(async () => undefined)} /><ConfirmDialogHost /></>);

    const polish = screen.getByPlaceholderText('0.00');
    fireEvent.change(polish, { target: { value: '1.00' } });
    fireEvent.click(screen.getByRole('button', { name: '关闭弹窗' }));

    expect(onClose).not.toHaveBeenCalled();
    expect(await screen.findByText('放弃未保存修改？')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '放弃并关闭' }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('refuses to close a bill detail while a save is still in flight', async () => {
    const onClose = vi.fn();
    let resolvePreview!: (value: { success: true; preview: SettlementPreview }) => void;
    vi.mocked(previewSettlementPeriod).mockImplementationOnce(() => new Promise<{ success: true; preview: SettlementPreview }>((resolve) => { resolvePreview = resolve; }));
    vi.mocked(createSettlementBill).mockResolvedValue({ success: true, bill: bill() });

    render(<><BillEditorModal account={account} period={account.current_period!} initialBill={null} initialPreview={preview()} initialInput={baseInput} onClose={onClose} onChanged={vi.fn(async () => undefined)} /><ConfirmDialogHost /></>);
    fireEvent.change(screen.getByPlaceholderText('0.00'), { target: { value: '1.00' } });
    fireEvent.click(screen.getByRole('button', { name: '生成草稿' }));
    await waitFor(() => expect(previewSettlementPeriod).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole('button', { name: '关闭弹窗' }));
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.queryByText('放弃未保存修改？')).not.toBeInTheDocument();

    resolvePreview({ success: true, preview: preview() });
    await waitFor(() => expect(createSettlementBill).toHaveBeenCalledTimes(1));
  });

  it('retries an ambiguous merged transfer with the exact same payload and idempotency key', async () => {
    const older = bill({ id: 21, account_id: 'a-old', account_name: '旧账账号', status: 'confirmed', period_start: '2026-09-01', period_end: '2026-09-08', owner_share_cents: 5_000, received_cents: 0, outstanding_cents: 5_000 });
    const newer = bill({ id: 22, account_id: 'a-new', account_name: '新账账号', status: 'confirmed', period_start: '2026-09-08', period_end: '2026-09-15', owner_share_cents: 7_000, received_cents: 0, outstanding_cents: 7_000 });
    vi.mocked(listSettlementBills).mockResolvedValue({ success: true, items: [newer, older], total: 2, limit: 100, offset: 0 });
    vi.mocked(addSettlementTransfer)
      .mockRejectedValueOnce(new Error('response lost after commit'))
      .mockResolvedValueOnce({
        success: true,
        replayed: true,
        transfer: { idempotency_key: 'same-on-server', partner_key: '小王', amount_cents: 6_000, note: '', receipts: [] },
      });
    const onClose = vi.fn();

    render(<PartnerTransferModal partnerKey="小王" partnerName="小王" onClose={onClose} onChanged={vi.fn(async () => undefined)} />);
    const amount = await screen.findByLabelText('本次实际转款');
    fireEvent.change(amount, { target: { value: '60.00' } });
    expect(screen.getByLabelText('旧账账号 本次分配')).toHaveValue('50.00');
    expect(screen.getByLabelText('新账账号 本次分配')).toHaveValue('10.00');

    fireEvent.click(screen.getByRole('button', { name: '确认收到' }));
    await waitFor(() => expect(addSettlementTransfer).toHaveBeenCalledTimes(1));
    const firstPayload = vi.mocked(addSettlementTransfer).mock.calls[0][0];
    expect(firstPayload.allocations).toEqual([
      { bill_id: 21, amount_cents: 5_000, expected_outstanding_cents: 5_000 },
      { bill_id: 22, amount_cents: 1_000, expected_outstanding_cents: 7_000 },
    ]);
    expect(firstPayload.idempotency_key).toBeTruthy();

    const retry = await screen.findByRole('button', { name: '重试同一笔收款' });
    fireEvent.click(retry);
    await waitFor(() => expect(addSettlementTransfer).toHaveBeenCalledTimes(2));
    expect(vi.mocked(addSettlementTransfer).mock.calls[1][0]).toEqual(firstPayload);
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('restores an ambiguous merged transfer after reload for the same authenticated user', async () => {
    const confirmed = bill({ id: 41, status: 'confirmed', period_start: '2026-09-01', period_end: '2026-09-08', received_cents: 0, outstanding_cents: 6_000 });
    vi.mocked(listSettlementBills).mockResolvedValue({ success: true, items: [confirmed], total: 1, limit: 100, offset: 0 });
    vi.mocked(addSettlementTransfer)
      .mockRejectedValueOnce(new Error('response lost after commit'))
      .mockResolvedValueOnce({
        success: true,
        replayed: true,
        transfer: { idempotency_key: 'server-copy', partner_key: '小王', amount_cents: 6_000, note: '', receipts: [] },
      });

    const first = render(<PartnerTransferModal partnerKey="小王" partnerName="小王" onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);
    const amount = await screen.findByLabelText('本次实际转款');
    fireEvent.change(amount, { target: { value: '60.00' } });
    fireEvent.click(screen.getByRole('button', { name: '确认收到' }));
    await waitFor(() => expect(addSettlementTransfer).toHaveBeenCalledTimes(1));
    const originalPayload = vi.mocked(addSettlementTransfer).mock.calls[0][0];
    expect(await screen.findByRole('button', { name: '重试同一笔收款' })).toBeInTheDocument();
    first.unmount();

    render(<PartnerTransferModal partnerKey="小王" partnerName="小王" onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);
    const retry = await screen.findByRole('button', { name: '重试同一笔收款' });
    expect(screen.getByLabelText('本次实际转款')).toHaveValue('60.00');
    expect(screen.getByLabelText('本次实际转款')).toBeDisabled();
    fireEvent.click(retry);

    await waitFor(() => expect(addSettlementTransfer).toHaveBeenCalledTimes(2));
    expect(vi.mocked(addSettlementTransfer).mock.calls[1][0]).toEqual(originalPayload);
  });

  it('persists a full 870 receipt before POST and can replay it after refresh even when outstanding is already zero', async () => {
    const accountA = bill({ id: 51, account_id: 'a', account_name: '示例账号 A', status: 'confirmed', period_start: '2026-09-08', period_end: '2026-09-15', owner_share_cents: 55_000, received_cents: 0, outstanding_cents: 55_000 });
    const accountB = bill({ id: 52, account_id: 'b', account_name: '示例账号 B', status: 'confirmed', period_start: '2026-09-08', period_end: '2026-09-15', owner_share_cents: 32_000, received_cents: 0, outstanding_cents: 32_000 });
    const paidA = { ...accountA, received_cents: 55_000, outstanding_cents: 0 };
    const paidB = { ...accountB, received_cents: 32_000, outstanding_cents: 0 };
    vi.mocked(listSettlementBills)
      .mockResolvedValueOnce({ success: true, items: [accountA, accountB], total: 2, limit: 100, offset: 0 })
      .mockResolvedValueOnce({ success: true, items: [paidA, paidB], total: 2, limit: 100, offset: 0 });
    vi.mocked(addSettlementTransfer)
      .mockImplementationOnce(async (payload) => {
        const storedKey = Array.from({ length: sessionStorage.length }, (_, index) => sessionStorage.key(index))
          .find((key) => key?.startsWith('settlement:pending-transfer:v1:7:'));
        expect(storedKey).toBeTruthy();
        const stored = JSON.parse(sessionStorage.getItem(storedKey!) || '{}');
        expect(stored.user_id).toBe(7);
        expect(stored.partner_name).toBe('小王');
        expect(stored.payload).toEqual(payload);
        throw new Error('response lost after full receipt commit');
      })
      .mockResolvedValueOnce({
        success: true,
        replayed: true,
        transfer: { idempotency_key: 'server-copy', partner_key: '小王', amount_cents: 87_000, note: '', receipts: [] },
      });

    const first = render(<PartnerTransferModal partnerKey="小王" partnerName="小王" defaultAmountCents={87_000} currentDueCents={87_000} oldDebtCents={0} onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);
    const fullAmount = await screen.findByLabelText('本次实际转款');
    await waitFor(() => expect(fullAmount).toHaveValue('870.00'));
    fireEvent.click(screen.getByRole('button', { name: '确认收到' }));
    await waitFor(() => expect(addSettlementTransfer).toHaveBeenCalledTimes(1));
    const originalPayload = vi.mocked(addSettlementTransfer).mock.calls[0][0];
    expect(originalPayload.amount_cents).toBe(87_000);
    expect(originalPayload.allocations).toEqual([
      { bill_id: 51, amount_cents: 55_000, expected_outstanding_cents: 55_000 },
      { bill_id: 52, amount_cents: 32_000, expected_outstanding_cents: 32_000 },
    ]);
    expect(await screen.findByRole('button', { name: '重试同一笔收款' })).toBeInTheDocument();
    first.unmount();

    render(<PartnerTransferModal partnerKey="小王" partnerName="小王" defaultAmountCents={87_000} currentDueCents={0} oldDebtCents={0} onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);
    const retry = await screen.findByRole('button', { name: '重试同一笔收款' });
    expect(screen.getByText(/未收总额/)).toHaveTextContent('¥0.00');
    expect(retry).not.toBeDisabled();
    fireEvent.click(retry);

    await waitFor(() => expect(addSettlementTransfer).toHaveBeenCalledTimes(2));
    expect(vi.mocked(addSettlementTransfer).mock.calls[1][0]).toEqual(originalPayload);
  });

  it('does not restore another user’s ambiguous merged transfer', async () => {
    const confirmed = bill({ id: 42, status: 'confirmed', period_start: '2026-09-01', period_end: '2026-09-08', received_cents: 0, outstanding_cents: 5_000 });
    vi.mocked(listSettlementBills).mockResolvedValue({ success: true, items: [confirmed], total: 1, limit: 100, offset: 0 });
    vi.mocked(addSettlementTransfer).mockRejectedValueOnce(new Error('response lost after commit'));

    const first = render(<PartnerTransferModal partnerKey="小王" partnerName="小王" onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);
    const amount = await screen.findByLabelText('本次实际转款');
    fireEvent.change(amount, { target: { value: '50.00' } });
    fireEvent.click(screen.getByRole('button', { name: '确认收到' }));
    expect(await screen.findByRole('button', { name: '重试同一笔收款' })).toBeInTheDocument();
    first.unmount();

    vi.mocked(verifyToken).mockResolvedValue({ authenticated: true, user_id: 8, username: 'other', is_admin: false });
    render(<PartnerTransferModal partnerKey="小王" partnerName="小王" onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);

    await waitFor(() => expect(verifyToken).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: '重试同一笔收款' })).not.toBeInTheDocument();
    expect(await screen.findByLabelText('本次实际转款')).toHaveValue('');
  });

  it('unlocks and reloads allocations after an explicit payment-changed rejection', async () => {
    const confirmed = bill({ id: 31, status: 'confirmed', period_start: '2026-09-01', period_end: '2026-09-08', received_cents: 0, outstanding_cents: 5_000 });
    vi.mocked(listSettlementBills).mockResolvedValue({ success: true, items: [confirmed], total: 1, limit: 100, offset: 0 });
    vi.mocked(addSettlementTransfer).mockRejectedValue(new ApiRequestError('未收金额已变化', { status: 409, code: 'payment_changed' }));

    render(<PartnerTransferModal partnerKey="小王" partnerName="小王" onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);
    const amount = await screen.findByLabelText('本次实际转款');
    fireEvent.change(amount, { target: { value: '50.00' } });
    fireEvent.click(screen.getByRole('button', { name: '确认收到' }));

    await waitFor(() => expect(addSettlementTransfer).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/服务端明确拒绝/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试同一笔收款' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '确认收到' })).toBeInTheDocument();
    expect(screen.getByLabelText('本次实际转款')).not.toBeDisabled();
    await waitFor(() => expect(listSettlementBills).toHaveBeenCalledTimes(2));
  });

  it('does not auto-confirm when fresh source data differs from the saved draft', async () => {
    const saved = bill();
    const fresh = preview({
      gross_revenue_cents: 150000,
      settlement_base_cents: 150000,
      owner_share_cents: 55000,
      partner_share_cents: 95000,
      owner_receivable_cents: 55000,
      source: {
        ...preview().source,
        source_revision: 'source-new',
        source_fingerprint: 'sha256:new',
      },
    });
    const refreshedBill = bill({
      revision: 3,
      gross_revenue_cents: 150000,
      settlement_base_cents: 150000,
      owner_share_cents: 55000,
      partner_share_cents: 95000,
      source: { order_count: 2, amount_known_count: 2, source_revision: 'source-new', source_fingerprint: 'sha256:new' },
    });
    vi.mocked(getSettlementBill).mockResolvedValue({ success: true, bill: saved });
    vi.mocked(previewSettlementPeriod).mockResolvedValue({ success: true, preview: fresh });
    vi.mocked(updateSettlementBill).mockResolvedValue({ success: true, bill: refreshedBill });

    render(<BillEditorModal account={account} period={account.current_period!} initialBill={saved} initialPreview={null} initialInput={baseInput} onClose={vi.fn()} onChanged={vi.fn(async () => undefined)} />);

    expect(await screen.findByText('同期订单已变化，当前展示仍是已保存草稿金额')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '确认冻结' })).toBeDisabled();
    expect(screen.getByText(/已保存营收 ¥1,200.00；最新预览营收 ¥1,500.00/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '保存并重新核算' }));
    await waitFor(() => expect(updateSettlementBill).toHaveBeenCalledTimes(1));
    expect(vi.mocked(updateSettlementBill).mock.calls[0][1]).not.toHaveProperty('period_start');
    expect(confirmSettlementBill).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole('button', { name: '确认冻结' })).not.toBeDisabled());
  });

  it('lets the account save fixed exclusions chosen by title from a saved anchor period', async () => {
    const fixedAccount: SettlementAccount = {
      ...account,
      schedule: { anchor_date: '2026-09-08', revision: 2 },
      current_period: { period_start: '2026-09-15', period_end: '2026-09-22' },
    };
    vi.mocked(listSettlementBills).mockResolvedValue({ success: true, items: [], total: 0, limit: 20, offset: 0 });
    vi.mocked(previewSettlementPeriod).mockImplementation(async (_accountId, request) => ({
      success: true,
      preview: request.period_start === '2026-09-08'
        ? preview()
        : preview({
            period_start: '2026-09-15',
            period_end: '2026-09-22',
            source: { ...preview().source, selectable_items: [], selectable_orders: [] },
          }),
    }));
    vi.mocked(updateSettlementAssignment).mockResolvedValue({
      success: true,
      account: {
        ...fixedAccount,
        assignment: {
          ...fixedAccount.assignment!,
          fixed_exclusions: { item_ids: ['item-1'], order_ids: [] },
        },
      },
    });

    const bootstrap = {
      success: true as const,
      accounts: [fixedAccount],
      rule_templates: [{
        id: 1,
        name: '四六/三七',
        revision: 1,
        latest_version: 1,
        latest_tiers: fixedAccount.assignment!.current_rule!.tiers,
      }],
      partners: [],
      bill_counts: { draft: 0, confirmed: 0, void: 0 },
    };
    render(<AccountBindingRow account={fixedAccount} bootstrap={bootstrap} onSaved={vi.fn(async () => undefined)} />);

    fireEvent.click(screen.getByRole('button', { name: /固定排除/ }));
    expect(await screen.findByText('普通商品')).toBeInTheDocument();
    expect(vi.mocked(previewSettlementPeriod).mock.calls.some(([, request]) => request.period_start === '2026-09-08')).toBe(true);
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(updateSettlementAssignment).toHaveBeenCalledTimes(1));
    expect(vi.mocked(updateSettlementAssignment).mock.calls[0][1].fixed_exclusions).toEqual({ item_ids: ['item-1'], order_ids: [] });
  });

  it('clears the new final tier threshold when deleting the former final tier', async () => {
    vi.mocked(createSettlementRule).mockResolvedValue({
      success: true,
      rule_template: {
        id: 2,
        name: '单档模板',
        revision: 1,
        latest_version: 1,
        latest_tiers: [{ up_to_cents: null, owner_bps: 4000, partner_bps: 6000 }],
      },
    });
    render(<RuleTemplateModal template={null} onClose={vi.fn()} onSaved={vi.fn(async () => undefined)} />);

    fireEvent.change(screen.getByPlaceholderText('例如：标准四六 / 超额三七'), { target: { value: '单档模板' } });
    expect(screen.getByPlaceholderText('1000')).toHaveAttribute('inputmode', 'decimal');
    expect(screen.getByPlaceholderText('1000')).toHaveClass('settlement-field');
    fireEvent.click(screen.getByRole('button', { name: '删除第 2 档' }));
    fireEvent.click(screen.getByRole('button', { name: '保存模板' }));

    await waitFor(() => expect(createSettlementRule).toHaveBeenCalledTimes(1));
    expect(vi.mocked(createSettlementRule).mock.calls[0][0]).toEqual({
      name: '单档模板',
      tiers: [{ up_to_cents: null, owner_bps: 4000, partner_bps: 6000 }],
    });
  });
});
