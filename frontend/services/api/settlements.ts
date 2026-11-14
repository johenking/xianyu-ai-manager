import { get, post, put } from '../request';
import type {
  SettlementAccountResponse,
  SettlementAssignmentRequest,
  SettlementBillListQuery,
  SettlementBillListResponse,
  SettlementBillResponse,
  SettlementBootstrapResponse,
  SettlementConfirmBillRequest,
  SettlementCreateBillRequest,
  SettlementCreateRuleRequest,
  SettlementMonthlyConfirmRequest,
  SettlementMonthlyConfirmResponse,
  SettlementMonthlyPreviewRequest,
  SettlementMonthlyPreviewResponse,
  SettlementMonthlyWorkspaceResponse,
  SettlementPartnerSummaryResponse,
  SettlementPreviewRequest,
  SettlementPreviewResponse,
  SettlementReceiptRequest,
  SettlementReceiptResponse,
  SettlementReceiptVoidRequest,
  SettlementRuleResponse,
  SettlementScheduleRequest,
  SettlementSourceDiffResponse,
  SettlementUpdateBillRequest,
  SettlementUpdateRuleRequest,
  SettlementVoidBillRequest,
  SettlementTransferRequest,
  SettlementTransferResponse,
} from '../../types/settlements';

const BASE = '/api/settlements';

export const getSettlementBootstrap = (): Promise<SettlementBootstrapResponse> =>
  get(`${BASE}/bootstrap`);

export const updateSettlementSchedule = (
  accountId: string,
  data: SettlementScheduleRequest,
): Promise<SettlementAccountResponse> =>
  put(`${BASE}/accounts/${encodeURIComponent(accountId)}/schedule`, data);

export const updateSettlementAssignment = (
  accountId: string,
  data: SettlementAssignmentRequest,
): Promise<SettlementAccountResponse> =>
  put(`${BASE}/accounts/${encodeURIComponent(accountId)}/assignment`, data);

export const createSettlementRule = (
  data: SettlementCreateRuleRequest,
): Promise<SettlementRuleResponse> =>
  post(`${BASE}/rules`, data);

export const updateSettlementRule = (
  ruleTemplateId: number,
  data: SettlementUpdateRuleRequest,
): Promise<SettlementRuleResponse> =>
  put(`${BASE}/rules/${ruleTemplateId}`, data);

export const previewSettlementPeriod = (
  accountId: string,
  data: SettlementPreviewRequest,
): Promise<SettlementPreviewResponse> =>
  post(`${BASE}/accounts/${encodeURIComponent(accountId)}/periods/preview`, data);

export const createSettlementBill = (
  data: SettlementCreateBillRequest,
): Promise<SettlementBillResponse> =>
  post(`${BASE}/periods`, data);

export const updateSettlementBill = (
  billId: number,
  data: SettlementUpdateBillRequest,
): Promise<SettlementBillResponse> =>
  put(`${BASE}/periods/${billId}`, data);

export const confirmSettlementBill = (
  billId: number,
  data: SettlementConfirmBillRequest,
): Promise<SettlementBillResponse> =>
  post(`${BASE}/periods/${billId}/confirm`, data);

export const voidSettlementBill = (
  billId: number,
  data: SettlementVoidBillRequest,
): Promise<SettlementBillResponse> =>
  post(`${BASE}/periods/${billId}/void`, data);

export const listSettlementBills = (
  query: SettlementBillListQuery = {},
): Promise<SettlementBillListResponse> =>
  get(`${BASE}/periods`, { ...query });

export const getSettlementBill = (billId: number): Promise<SettlementBillResponse> =>
  get(`${BASE}/periods/${billId}`);

export const getSettlementPartnerSummary = (): Promise<SettlementPartnerSummaryResponse> =>
  get(`${BASE}/partners/summary`);

export const getSettlementSourceDiff = (billId: number): Promise<SettlementSourceDiffResponse> =>
  get(`${BASE}/periods/${billId}/source-diff`);

export const addSettlementReceipt = (
  billId: number,
  data: SettlementReceiptRequest,
): Promise<SettlementReceiptResponse> =>
  post(`${BASE}/periods/${billId}/receipts`, data);

export const voidSettlementReceipt = (
  billId: number,
  receiptId: number,
  data: SettlementReceiptVoidRequest,
): Promise<SettlementReceiptResponse> =>
  post(`${BASE}/periods/${billId}/receipts/${receiptId}/void`, data);

/** 一笔实际转款在服务端原子分配；结果不明时使用同一请求重试。 */
export const addSettlementTransfer = (data: SettlementTransferRequest): Promise<SettlementTransferResponse> =>
  post(`${BASE}/transfers`, data);

export const getSettlementMonthlyWorkspace = (
  periodStart?: string,
): Promise<SettlementMonthlyWorkspaceResponse> =>
  get(`${BASE}/monthly/workspace`, { period_start: periodStart });

export const previewSettlementMonthly = (
  data: SettlementMonthlyPreviewRequest,
): Promise<SettlementMonthlyPreviewResponse> =>
  post(`${BASE}/monthly/preview`, data);

export const confirmSettlementMonthly = (
  data: SettlementMonthlyConfirmRequest,
): Promise<SettlementMonthlyConfirmResponse> =>
  post(`${BASE}/monthly/confirm`, data);
