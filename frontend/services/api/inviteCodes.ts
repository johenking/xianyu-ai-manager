import { post } from '../request';

export type InviteCodeGenerateRequest = {
  count: number;
  validity_unit: 'permanent' | 'months' | 'days';
  validity_value: number;
  shop_limit: number;
};

export type InviteCodeGenerateResponse = InviteCodeGenerateRequest & {
  codes: string[];
};

export const generateInviteCodes = (data: InviteCodeGenerateRequest) =>
  post<InviteCodeGenerateResponse>('/api/admin/invite-codes/generate', data);
