import { ApiRequestError } from '../request';

// Keep this autosave transport bounded and bind authentication to this request.
// A late 401 from an old login must not log a different, newly signed-in user out.
async function draftRequest<T>(path: string, body?: unknown): Promise<T> {
  const token = localStorage.getItem('auth_token');
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 12_000);
  try {
    const response = await fetch(path, { method: body === undefined ? 'GET' : 'PUT',
      headers: { Accept: 'application/json', ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body), cache: 'no-store', signal: controller.signal });
    const value = await response.json().catch(() => null);
    if (!response.ok) {
      if (response.status === 401 && localStorage.getItem('auth_token') === token) {
        localStorage.removeItem('auth_token'); window.dispatchEvent(new Event('auth:logout'));
      }
      throw new ApiRequestError(value?.detail?.message || '云端填写同步失败，请重试', { status: response.status, code: value?.detail?.code });
    }
    return value as T;
  } catch (error) {
    if (controller.signal.aborted) throw new ApiRequestError('云端保存响应超时，原请求已保留，可安全重试', { status: 408, code: 'CLIENT_TIMEOUT' });
    throw error;
  } finally { clearTimeout(timer); }
}

export type MonthlyDraftData = {
  cumulative: string;
  baselineOverride: string;
  exclusionMode: 'none' | 'auto' | 'manual';
  manualAmount: string;
  manualNote: string;
  itemIds: string[];
  orderIds: string[];
};
export type MonthlyCloudDraft = {
  version: 1; owner_user_id: number; account_id: string; period_start: string;
  cutoff_date: string; revision: number; previous_revision: number; save_id: string;
  updated_at: number; data: MonthlyDraftData;
};
export type MonthlyDraftSave = {
  period_start: string; cutoff_date: string; expected_revision: number;
  save_id: string; data: MonthlyDraftData;
};
export type MonthlyDraftList = {
  success: true; owner_user_id: number; period_start: string; items: MonthlyCloudDraft[];
  pending_previous: Array<{ account_id: string; cutoff_date: string; cumulative: string }>;
};
export const getCloudDrafts = (periodStart: string): Promise<MonthlyDraftList> =>
  draftRequest(`/api/settlements/monthly/drafts?period_start=${encodeURIComponent(periodStart)}`);
export const saveCloudDraft = (accountId: string, data: MonthlyDraftSave): Promise<{ success: true; draft: MonthlyCloudDraft; replayed: boolean }> =>
  draftRequest(`/api/settlements/monthly/drafts/${encodeURIComponent(accountId)}`, data);
