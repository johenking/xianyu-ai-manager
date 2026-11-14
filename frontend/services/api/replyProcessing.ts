import { get } from '../request';

export interface AIReplyProcessingItem {
  id: number;
  state: string;
  stage: string;
  reason: string;
  attempts: number;
  question_preview: string;
  created_at: number;
  updated_at: number;
  next_attempt_at?: number;
  expires_at?: number;
}

export interface AIReplyProcessingResponse {
  enabled: boolean;
  ai_enabled: boolean;
  items: AIReplyProcessingItem[];
  observed_at: number;
}

export const getAIReplyProcessing = (cookieId: string, limit = 30): Promise<AIReplyProcessingResponse> => get(
  `/api/ai-replies/processing?cookie_id=${encodeURIComponent(cookieId)}&limit=${limit}`,
);
