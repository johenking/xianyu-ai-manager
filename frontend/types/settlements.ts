export type SettlementBillStatus = 'draft' | 'confirmed' | 'void';
export type SettlementReceiptStatus = 'active' | 'void';
export type SettlementExclusionMode = 'auto' | 'manual' | 'none';

export interface SettlementRuleTier {
  up_to_cents: number | null;
  owner_bps: number;
  partner_bps: number;
}

export interface SettlementRuleTemplate {
  id: number;
  name: string;
  revision: number;
  latest_version: number;
  latest_tiers: SettlementRuleTier[];
}

export interface SettlementRuleSnapshot {
  version: number;
  name: string;
  tiers: SettlementRuleTier[];
  effective_period_start?: string;
}

export interface SettlementFixedExclusions {
  item_ids: string[];
  order_ids: string[];
}

export interface SettlementSchedule {
  anchor_date: string;
  revision: number;
}

export interface SettlementAssignment {
  partner: string;
  partner_key: string;
  rule_template_id: number;
  fixed_exclusions: SettlementFixedExclusions;
  effective_period_start: string;
  current_rule: SettlementRuleSnapshot | null;
  next_rule: SettlementRuleSnapshot | null;
  pending_assignment?: {
    partner: string;
    partner_key: string;
    rule_template_id: number;
    fixed_exclusions: SettlementFixedExclusions;
    effective_period_start: string;
  } | null;
}

export interface SettlementPeriodRange {
  period_start: string;
  /** Exclusive end date. The user-visible final day is one day earlier. */
  period_end: string;
}

export interface SettlementAccount {
  account_id: string;
  account_name: string;
  schedule: SettlementSchedule | null;
  assignment: SettlementAssignment | null;
  current_period: SettlementPeriodRange | null;
  configured: boolean;
}

export interface SettlementPartnerSummary {
  partner_key: string;
  partner: string;
  account_count: number;
  bill_count?: number;
  confirmed_owner_share_cents: number;
  confirmed_partner_share_cents?: number;
  received_cents: number;
  outstanding_cents: number;
}

export interface SettlementBillCounts {
  draft: number;
  confirmed: number;
  void: number;
}

export interface SettlementBootstrapResponse {
  success: true;
  accounts: SettlementAccount[];
  rule_templates: SettlementRuleTemplate[];
  partners: SettlementPartnerSummary[];
  bill_counts: SettlementBillCounts;
}

export interface SettlementBlocker {
  code?: string;
  message: string;
}

export interface SettlementWarning {
  code?: string;
  message: string;
}

export interface SettlementSelectableItem {
  item_id: string;
  item_title: string | null;
  order_count: number;
  amount_cents: number | null;
  has_missing_amount: boolean;
}

export interface SettlementSelectableOrder {
  order_id: string;
  item_id: string | null;
  item_title: string | null;
  amount_cents: number | null;
}

export interface SettlementSourceSnapshot {
  order_count: number;
  amount_known_count: number;
  source_revision: string;
  source_fingerprint: string;
  selectable_items?: SettlementSelectableItem[];
  selectable_orders?: SettlementSelectableOrder[];
}

export interface SettlementPreviewConfig {
  config_version_id: number | null;
  account_revision: number;
  rule_template_id: number | null;
  rule_version_id: number | null;
  rule_version: number | null;
  rule_name: string;
  rule_tiers: SettlementRuleTier[];
}

export interface SettlementTierBreakdown {
  from_cents: number;
  to_cents: number | null;
  amount_cents: number;
  owner_bps: number;
  partner_bps: number;
  owner_share_cents: number;
  partner_share_cents: number;
}

export type SettlementExclusionInput =
  | { mode: 'auto'; item_ids: string[]; order_ids: string[] }
  | { mode: 'manual'; manual_amount_cents: number; manual_note: string }
  | { mode: 'none' };

export interface SettlementPreviewRequest {
  period_start?: string;
  exclusion: SettlementExclusionInput;
  polish_fee_cents: number;
  polish_fee_note?: string;
}

export interface SettlementPreview extends SettlementPeriodRange {
  account_id: string;
  account_name: string;
  partner: string;
  partner_key: string;
  gross_revenue_cents: number | null;
  exclusion_cents: number | null;
  polish_fee_cents: number;
  settlement_base_cents: number | null;
  owner_share_cents: number | null;
  partner_share_cents: number | null;
  owner_receivable_cents: number | null;
  tier_breakdown: SettlementTierBreakdown[];
  source: SettlementSourceSnapshot;
  config: SettlementPreviewConfig;
  exclusion: SettlementExclusionSnapshot;
  can_confirm: boolean;
  blockers: SettlementBlocker[];
  warnings: SettlementWarning[];
}

export interface SettlementPreviewResponse {
  success: true;
  preview: SettlementPreview;
}

export interface SettlementReceipt {
  id: number;
  bill_id?: number;
  idempotency_key?: string;
  amount_cents: number;
  note?: string | null;
  status: SettlementReceiptStatus;
  created_at: number;
  voided_at?: number | null;
  void_reason?: string | null;
}

export interface SettlementNormalizedExclusionInput {
  mode: SettlementExclusionMode;
  item_ids: string[];
  order_ids: string[];
  manual_amount_cents: number;
  manual_note: string;
  fixed_item_ids?: string[];
  fixed_order_ids?: string[];
  matched_order_ids?: string[];
}

export interface SettlementExclusionSnapshot {
  mode?: SettlementExclusionMode;
  amount_cents: number;
  input: SettlementNormalizedExclusionInput;
}

export interface SettlementBillRuleSnapshot {
  template_id: number | null;
  version_id: number | null;
  name: string;
  tiers: SettlementRuleTier[];
}

/**
 * Bill fields use the API's frozen snapshot names. Detail-only fields are
 * optional because list rows intentionally return a compact subset.
 */
export interface SettlementBill extends SettlementPeriodRange {
  id: number;
  revision: number;
  account_id: string;
  account_name: string;
  partner: string;
  partner_key: string;
  status: SettlementBillStatus;
  gross_revenue_cents: number | null;
  exclusion_cents: number | null;
  polish_fee_cents: number;
  settlement_base_cents: number | null;
  owner_share_cents: number | null;
  partner_share_cents: number | null;
  owner_receivable_cents?: number | null;
  received_cents: number;
  outstanding_cents: number | null;
  replaces_bill_id?: number | null;
  exclusion: SettlementExclusionSnapshot;
  polish_fee_note?: string | null;
  tier_breakdown?: SettlementTierBreakdown[];
  source: SettlementSourceSnapshot;
  rule: SettlementBillRuleSnapshot;
  can_confirm?: boolean;
  blockers?: SettlementBlocker[];
  warnings?: SettlementWarning[];
  receipts?: SettlementReceipt[];
  confirmed_at?: number | null;
  voided_at?: number | null;
  void_reason?: string | null;
  created_at?: number;
  updated_at?: number;
  monthly?: SettlementMonthlyBillSnapshot | null;
}

export interface SettlementBillResponse {
  success: true;
  bill: SettlementBill;
}

export interface SettlementBillListResponse {
  success: true;
  items: SettlementBill[];
  total: number;
  limit: number;
  offset: number;
}

export interface SettlementBillListQuery {
  account_id?: string;
  partner_key?: string;
  status?: SettlementBillStatus;
  start_date?: string;
  end_date?: string;
  limit?: number;
  offset?: number;
}

export interface SettlementCreateBillRequest extends SettlementPreviewRequest {
  account_id: string;
  source_revision: string;
  source_fingerprint: string;
}

export interface SettlementUpdateBillRequest {
  bill_revision: number;
  exclusion: SettlementExclusionInput;
  polish_fee_cents: number;
  polish_fee_note?: string;
  source_revision: string;
  source_fingerprint: string;
}

export interface SettlementConfirmBillRequest {
  bill_revision: number;
  source_revision: string;
  source_fingerprint: string;
}

export interface SettlementVoidBillRequest {
  bill_revision: number;
  reason: string;
}

export interface SettlementScheduleRequest {
  anchor_date: string;
  expected_revision: number;
}

export interface SettlementAssignmentRequest {
  partner: string;
  rule_template_id: number;
  fixed_exclusions: SettlementFixedExclusions;
  expected_revision: number;
}

export interface SettlementAccountResponse {
  success: true;
  account: SettlementAccount;
}

export interface SettlementCreateRuleRequest {
  name: string;
  tiers: SettlementRuleTier[];
}

export interface SettlementUpdateRuleRequest extends SettlementCreateRuleRequest {
  expected_revision: number;
}

export interface SettlementRuleResponse {
  success: true;
  rule_template: SettlementRuleTemplate;
}

export interface SettlementPartnerSummaryResponse {
  success: true;
  items: SettlementPartnerSummary[];
  total: number;
}

export interface SettlementSourceDiff {
  available: boolean;
  reason?: string;
  changed: boolean | null;
  old_source_revision?: string;
  new_source_revision?: string;
  old_source_fingerprint?: string;
  new_source_fingerprint?: string;
  old_gross_revenue_cents?: number | null;
  new_gross_revenue_cents?: number | null;
  gross_revenue_delta_cents?: number | null;
  current_amount_known_count?: number;
  current_order_count?: number;
  added_order_ids?: string[];
  removed_order_ids?: string[];
  changed_order_ids?: string[];
}

export interface SettlementSourceDiffResponse {
  success: true;
  diff: SettlementSourceDiff;
}

export interface SettlementReceiptRequest {
  idempotency_key: string;
  amount_cents: number;
  note?: string;
}

export interface SettlementReceiptVoidRequest {
  reason: string;
}

export interface SettlementPaymentSummary {
  receivable_cents: number;
  received_cents: number;
  outstanding_cents: number;
}

export interface SettlementReceiptResponse {
  success: true;
  receipt: SettlementReceipt;
  payment: SettlementPaymentSummary;
}

export interface SettlementTransferRequest {
  partner_key: string;
  idempotency_key: string;
  amount_cents: number;
  note?: string;
  allocations: Array<{
    bill_id: number;
    amount_cents: number;
    expected_outstanding_cents: number;
  }>;
}

export interface SettlementTransferResponse {
  success: true;
  replayed: boolean;
  transfer: {
    idempotency_key: string;
    partner_key: string;
    amount_cents: number;
    note: string;
    receipts: Array<{ receipt: SettlementReceipt; payment: SettlementPaymentSummary }>;
  };
}

/** Monthly fixed-period APIs use inclusive period_end/cutoff dates. */
export interface SettlementMonthlyPeriod {
  period_start: string;
  period_end: string;
  cutoff_date: string;
  slot: number;
  month: string;
  is_finished: boolean;
  can_confirm: boolean;
}

export interface SettlementMonthlyAdjacentPeriod {
  period_start: string;
  period_end: string;
  slot: number;
  month: string;
}

export interface SettlementMonthlyBillSnapshot {
  id: number;
  version: number;
  polish_cumulative_cents: number;
  polish_baseline_cents: number;
  polish_fee_cents: number;
  baseline_kind: string;
  baseline_entry_id: number | null;
}

export interface SettlementMonthlyWorkspacePreview {
  partner: string;
  partner_key: string;
  gross_revenue_cents: number | null;
  exclusion_cents: number | null;
  pre_polish_base_cents: number | null;
  source: Record<string, unknown>;
  config: Record<string, unknown>;
  selectable_items: SettlementSelectableItem[];
  selectable_orders: SettlementSelectableOrder[];
  blockers: SettlementBlocker[];
  warnings: SettlementWarning[];
}

export interface SettlementMonthlyWorkspaceRow {
  account: {
    account_id: string;
    account_name: string;
  };
  bill: SettlementBill | null;
  preview: SettlementMonthlyWorkspacePreview | null;
  polish: {
    baseline_status: string;
    baseline_cents: number | null;
    baseline_entry_id: number | null;
    baseline_period_start: string | null;
    needs_override: boolean;
  };
  transition: {
    status: string;
    blocker: SettlementBlocker | string | null;
  };
  blockers: SettlementBlocker[];
}

export interface SettlementMonthlyWorkspaceResponse {
  success: true;
  period: SettlementMonthlyPeriod;
  previous_period: SettlementMonthlyAdjacentPeriod | null;
  next_period: SettlementMonthlyAdjacentPeriod | null;
  rows: SettlementMonthlyWorkspaceRow[];
}

export interface SettlementMonthlyPreviewRequest {
  account_id: string;
  period_start: string;
  cutoff_date: string;
  polish_cumulative_cents: number;
  baseline_override_cents: number | null;
  exclusion: SettlementExclusionInput;
}

export interface SettlementMonthlyPreviewResult {
  account_id: string;
  account_name: string;
  partner: string;
  polish: {
    cumulative_cents: number;
    baseline_cents: number;
    fee_cents: number;
    baseline_kind: string;
    baseline_entry_id: number | null;
    baseline_period_start: string | null;
  };
  gross_revenue_cents: number | null;
  exclusion_cents: number | null;
  polish_fee_cents: number;
  settlement_base_cents: number | null;
  owner_share_cents: number | null;
  partner_share_cents: number | null;
  source: Record<string, unknown>;
  config: Record<string, unknown>;
  can_confirm: boolean;
  blockers: SettlementBlocker[];
  warnings: SettlementWarning[];
  input_fingerprint: string;
  result_fingerprint: string;
}

export interface SettlementMonthlyPreviewResponse {
  success: true;
  period: SettlementMonthlyPeriod;
  preview: SettlementMonthlyPreviewResult;
  confirmation_token: string | null;
  confirmation_expires_at: number | null;
}

export interface SettlementMonthlyConfirmRequest extends SettlementMonthlyPreviewRequest {
  confirmation_token: string;
  idempotency_key: string;
}

export interface SettlementMonthlyEntry {
  id: number;
  version: number;
  period_start: string;
  period_end: string;
  cutoff_date: string;
  polish_cumulative_cents: number;
  polish_baseline_cents: number;
  polish_fee_cents: number;
  baseline_kind: string;
  baseline_entry_id: number | null;
}

export interface SettlementMonthlyConfirmResponse {
  success: true;
  replayed: boolean;
  monthly_entry: SettlementMonthlyEntry;
  bill: SettlementBill;
}
