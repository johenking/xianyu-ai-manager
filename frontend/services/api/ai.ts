import { del, get, patch, post, put } from '../request';
import type {
  AIProviderListResponse,
  AIProviderProfile,
  AIReplySettings,
  ApiResponse,
} from '../../types';

const CUSTOM_PROMPT_MARKER = '额外商品/回复规则：';

const decodeCustomPromptsForEditor = (value?: string): string => {
  const raw = value || '';
  if (!raw.trim()) return '';

  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return raw;
    }

    const promptMap = parsed as Record<string, unknown>;
    const values = ['default', 'price', 'tech']
      .map((key) => promptMap[key])
      .filter((item): item is string => typeof item === 'string' && item.trim().length > 0);

    if (values.length === 0) return raw;

    const markerIndex = values[0].lastIndexOf(CUSTOM_PROMPT_MARKER);
    if (markerIndex >= 0) {
      const customText = values[0].slice(markerIndex + CUSTOM_PROMPT_MARKER.length).trim();
      if (customText) return customText;
    }

    if (values.every((item) => item === values[0])) {
      return values[0];
    }

    return raw;
  } catch {
    return raw;
  }
};

const encodeCustomPromptsForBackend = (value?: string): string => {
  const raw = (value || '').trim();
  if (!raw) return '';

  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object') {
      return raw;
    }
  } catch {
    // Plain text is the normal editor format.
  }

  return JSON.stringify({
    default: raw,
    price: raw,
    tech: raw,
  });
};

export const getAccountAISettings = async (cookieId: string): Promise<AIReplySettings> => {
    const settings = await get<AIReplySettings>(`/ai-reply-settings/${cookieId}`);
    return {
      ...settings,
      custom_prompts: decodeCustomPromptsForEditor(settings.custom_prompts),
    };
}

export const updateAccountAISettings = async (cookieId: string, settings: Partial<AIReplySettings>): Promise<ApiResponse> => {
  const payload = {
    ai_enabled: settings.ai_enabled ?? false,
    provider_profile_id: settings.provider_profile_id ?? null,
    model_name: settings.model_name ?? 'deepseek-v4-flash',
    api_key: settings.api_key ?? '',
    base_url: settings.base_url ?? 'https://api.deepseek.com',
    max_discount_percent: settings.max_discount_percent ?? 10,
    max_discount_amount: settings.max_discount_amount ?? 100,
    max_bargain_rounds: settings.max_bargain_rounds ?? 3,
    custom_prompts: encodeCustomPromptsForBackend(settings.custom_prompts),
    api_key_action: settings.api_key_action ?? 'keep',
    provider_test_token: settings.provider_test_token ?? '',
  };
  return put(`/ai-reply-settings/${cookieId}`, payload);
}

// ===== 高级回复策略（归并自原「AI 专家客服」，用户级、跨账号共享）=====
export interface ReplyStrategy {
  prompt_type: 'price' | 'tech' | 'default';
  title: string;
  content: string;
  enabled: boolean;
  updated_at?: string | null;
}

export const getAiReplyStrategies = async (): Promise<ReplyStrategy[]> => {
  const res = await get<{ success: boolean; data: ReplyStrategy[] }>('/api/ai/reply-strategies');
  return res.data || [];
};

export const updateAiReplyStrategy = async (
  promptType: ReplyStrategy['prompt_type'],
  data: { content: string; enabled: boolean },
): Promise<ApiResponse> => {
  return put(`/api/ai/reply-strategies/${promptType}`, data);
};

export const updateAiReplyStrategies = async (
  strategies: ReplyStrategy[],
): Promise<ApiResponse & { data?: ReplyStrategy[] }> => {
  const byType = Object.fromEntries(strategies.map((strategy) => [strategy.prompt_type, {
    content: strategy.content,
    enabled: strategy.enabled,
  }]));
  return put('/api/ai/reply-strategies', byType);
};

export const getAIProviders = async (): Promise<AIProviderListResponse> => get('/api/ai/providers');

export const createAIProvider = async (data: {
  name: string;
  provider_type: 'openai_compatible' | 'gemini';
  preset: string;
  base_url: string;
  api_key: string;
  default_model: string;
  vision_model?: string;
  models?: string[];
  is_default?: boolean;
}): Promise<AIProviderProfile> => post('/api/ai/providers', data);

export const updateAIProvider = async (id: number, data: Partial<{
  name: string;
  provider_type: 'openai_compatible' | 'gemini';
  preset: string;
  base_url: string;
  api_key: string;
  api_key_action: 'keep' | 'set' | 'clear';
  default_model: string;
  vision_model: string;
  models: string[];
  is_default: boolean;
}>): Promise<AIProviderProfile> => put(`/api/ai/providers/${id}`, data);

export const deleteAIProvider = async (id: number): Promise<ApiResponse> => del(`/api/ai/providers/${id}`);

export const refreshAIProviderModels = async (id: number): Promise<{ models: string[]; cached_at: number | null }> => (
  post(`/api/ai/providers/${id}/models/refresh`, {})
);

export const discoverAIProviderModels = async (data: {
  profile_id?: number;
  provider_type?: 'openai_compatible' | 'gemini';
  preset?: string;
  base_url?: string;
  api_key?: string;
}): Promise<{ models: string[] }> => post('/api/ai/providers/discover-models', data);

export const testAIProvider = async (id: number, modelName: string): Promise<{
  message: string;
  reply: string;
  test_token: string;
  model_name: string;
}> => post(`/api/ai/providers/${id}/test`, { model_name: modelName });

export const testAIConnection = async (cookieId: string, data?: {
  message?: string;
  item_title?: string;
  item_price?: number;
  item_desc?: string;
}): Promise<ApiResponse & { reply?: string }> => {
  const result = await post<{ success?: boolean; message?: string; reply?: string }>(`/ai-reply-test/${cookieId}`, {
    message: data?.message || '你好，这是一条测试消息',
    item_title: data?.item_title || '测试商品',
    item_price: data?.item_price ?? 100,
    item_desc: data?.item_desc || '这是一个测试商品',
  });
  if (result.reply) {
    return { success: true, message: `AI 回复: ${result.reply}`, reply: result.reply };
  }
  return { success: result.success ?? true, message: result.message || 'AI 连接测试成功' };
}

export interface AIReplyLabMessage {
  role: 'user' | 'assistant';
  content: string;
}

export interface AIReplyLabResponse {
  session_id: string;
  reply: string;
  warnings: string[];
  history?: AIReplyLabMessage[];
  rule_context?: AITrainingRuleContext;
  rule_audit?: AIRuleAudit;
  regenerated?: boolean;
  guarded_by_rule?: boolean;
  guard_reason?: string;
  guarded_rule_ids?: Array<number | string>;
  knowledge_source?: 'draft' | 'published' | 'none';
  knowledge_version?: number;
}

export interface AITrainingRule {
  id?: number;
  item_id?: string;
  scope: 'global' | 'item';
  text: string;
  enabled?: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface AITrainingRulesResponse {
  global_rules: AITrainingRule[];
  item_rules: AITrainingRule[];
  context?: AITrainingRuleContext;
}

export interface AITrainingRuleContext {
  applied_rules: AITrainingRule[];
  excluded_rules: (AITrainingRule & { reason?: string })[];
  disabled_rules: (AITrainingRule & { reason?: string })[];
  applied_count: number;
  excluded_count: number;
  disabled_count: number;
  total_count: number;
}

export interface AIRuleAuditEntry {
  rule_id?: number | string;
  text: string;
  status: 'followed' | 'violated' | 'not_relevant' | 'unknown';
  reason?: string;
}

export interface AIRuleAudit {
  results: AIRuleAuditEntry[];
  violation_count: number;
  unknown_count: number;
  conflicts: string[];
}

export type AIKnowledgeStatus = 'confirmed' | 'pending';
export type AIKnowledgeSource = 'user' | 'item_detail' | 'ai';

export interface AIKnowledgeEntry {
  id?: string;
  text?: string;
  label?: string;
  amount?: string;
  note?: string;
  question?: string;
  answer?: string;
  source?: AIKnowledgeSource;
  status?: AIKnowledgeStatus;
}

export interface AIItemKnowledge {
  overview?: AIKnowledgeEntry;
  pricing: AIKnowledgeEntry[];
  process: AIKnowledgeEntry[];
  after_sales: AIKnowledgeEntry[];
  forbidden: AIKnowledgeEntry[];
  faqs: AIKnowledgeEntry[];
  notes: AIKnowledgeEntry[];
}

export interface AIItemKnowledgeProfile {
  cookie_id: string;
  item_id: string;
  draft: AIItemKnowledge | Record<string, never>;
  published: AIItemKnowledge | Record<string, never>;
  source_detail_hash: string;
  current_source_hash: string;
  source_changed: boolean;
  published_version: number;
  draft_updated_at?: string | null;
  published_at?: string | null;
  item: {
    item_id: string;
    title: string;
    price: string;
    detail: string;
    updated_at?: string;
  };
}

export interface AIItemKnowledgeVersion {
  version: number;
  profile: AIItemKnowledge;
  source_detail_hash: string;
  created_at: string;
}

export const sendAITrainingMessage = async (cookieId: string, data: {
  session_id?: string;
  message: string;
  item_id?: string;
  item_title?: string;
  item_price?: string | number;
  item_desc?: string;
  training_rules?: AITrainingRule[];
  prompt_override?: string;
}): Promise<AIReplyLabResponse> => {
  return post(`/ai-reply-lab/reply/${cookieId}`, data);
}

export const getAITrainingRules = async (cookieId: string, itemId: string): Promise<AITrainingRulesResponse> => {
  return get(`/ai-training-rules/${cookieId}?item_id=${encodeURIComponent(itemId)}`);
}

export const saveAITrainingRules = async (
  cookieId: string,
  itemId: string,
  trainingRules: AITrainingRule[]
): Promise<ApiResponse & { rules?: AITrainingRule[] }> => {
  return post(`/ai-training-rules/${cookieId}`, { item_id: itemId, training_rules: trainingRules });
}

export const deleteAITrainingRule = async (cookieId: string, ruleId: number): Promise<ApiResponse> => {
  return del(`/ai-training-rules/${cookieId}/${ruleId}`);
}

export const setAITrainingRuleEnabled = async (cookieId: string, ruleId: number, enabled: boolean): Promise<ApiResponse> => {
  return patch(`/ai-training-rules/${cookieId}/${ruleId}`, { enabled });
}

export const getAIItemKnowledge = async (cookieId: string, itemId: string): Promise<AIItemKnowledgeProfile> => {
  return get(`/ai-item-knowledge/${cookieId}/${itemId}`);
}

export const generateAIItemKnowledge = async (
  cookieId: string,
  itemId: string,
  data: { overview: string }
): Promise<{ message: string; draft: AIItemKnowledge; source_detail_hash: string }> => {
  return post(`/ai-item-knowledge/${cookieId}/${itemId}/generate`, data);
}

export interface AIItemKnowledgeTargetRef {
  cookie_id: string;
  item_id: string;
}

export const copyAIItemKnowledge = async (
  cookieId: string,
  sourceItemId: string,
  targets: AIItemKnowledgeTargetRef[],
  options?: { publish?: boolean }
): Promise<{
  message: string;
  copied_item_ids: string[];
  skipped_item_ids: string[];
  missing_item_ids: string[];
  source_kind?: 'draft' | 'published';
  copied_count?: number;
  skipped_count?: number;
  missing_count?: number;
  published_count?: number;
  skipped_reasons?: Record<string, string>;
}> => post(`/ai-item-knowledge/${cookieId}/${sourceItemId}/copy`, {
  targets,
  publish: Boolean(options?.publish),
});

export const importAIItemKnowledge = async (
  cookieId: string,
  itemId: string,
  source: AIItemKnowledgeTargetRef,
  options?: { publish?: boolean }
): Promise<ApiResponse & AIItemKnowledgeProfile & { source_kind: 'draft' | 'published' }> => post(
  `/ai-item-knowledge/${cookieId}/${itemId}/import`,
  {
    source_cookie_id: source.cookie_id,
    source_item_id: source.item_id,
    publish: Boolean(options?.publish),
  },
);

export const saveAIItemKnowledgeDraft = async (cookieId: string, itemId: string, profile: AIItemKnowledge): Promise<ApiResponse & AIItemKnowledgeProfile> => {
  return put(`/ai-item-knowledge/${cookieId}/${itemId}/draft`, { profile });
}

export const publishAIItemKnowledge = async (cookieId: string, itemId: string): Promise<ApiResponse & AIItemKnowledgeProfile & { version: number }> => {
  return post(`/ai-item-knowledge/${cookieId}/${itemId}/publish`, {});
}

export const getAIItemKnowledgeVersions = async (cookieId: string, itemId: string): Promise<{ versions: AIItemKnowledgeVersion[] }> => {
  return get(`/ai-item-knowledge/${cookieId}/${itemId}/versions`);
}

export const rollbackAIItemKnowledge = async (cookieId: string, itemId: string, version: number): Promise<ApiResponse & AIItemKnowledgeProfile & { version: number }> => {
  return post(`/ai-item-knowledge/${cookieId}/${itemId}/rollback/${version}`, {});
}

// ---- AI 问答直答（FAQ）审核：与 /ai-training-rules 同级，无 /api/ai 前缀（任务书 8） ----
export type AIFaqStatus = 'draft' | 'published' | 'rejected';

export interface AIFaqEntry {
  id: number;
  cookie_id: string;
  item_id: string;
  question: string;
  phrasings: string[];
  intent: string;
  answers: Record<string, string>;
  status: AIFaqStatus;
  source: string;
  evidence: { question_count?: number; answer_count?: number; chat_count?: number } & Record<string, unknown>;
  hit_count: number;
  created_at?: string;
  updated_at?: string;
  published_at?: string | null;
}

export interface AIFaqEntriesResponse {
  cookie_id: string;
  status: string;
  entries: AIFaqEntry[];
  total: number;
}

export interface AIFaqImportResult extends ApiResponse {
  imported: number;
  skipped: number;
  invalid: number;
  other_account: number;
}

export const getAIFaqEntries = async (cookieId: string, status: AIFaqStatus | '' = ''): Promise<AIFaqEntriesResponse> => {
  return get(`/ai-faq/${cookieId}?status=${encodeURIComponent(status)}`);
}

export const importAIFaqEntries = async (
  cookieId: string,
  payload: { entries: Array<Partial<AIFaqEntry> & { question: string; cookie_id: string }>; generated_at?: string; source_window_days?: number }
): Promise<AIFaqImportResult> => {
  return post(`/ai-faq/${cookieId}/import`, payload);
}

export const updateAIFaqEntry = async (
  cookieId: string,
  entryId: number,
  data: { question?: string; phrasings?: string[]; answers?: Record<string, string>; intent?: string }
): Promise<ApiResponse> => {
  return put(`/ai-faq/${cookieId}/${entryId}`, data);
}

export const publishAIFaqEntry = async (cookieId: string, entryId: number): Promise<ApiResponse & { status: AIFaqStatus }> => {
  return post(`/ai-faq/${cookieId}/${entryId}/publish`, {});
}

export const rejectAIFaqEntry = async (cookieId: string, entryId: number): Promise<ApiResponse & { status: AIFaqStatus }> => {
  return post(`/ai-faq/${cookieId}/${entryId}/reject`, {});
}

// ---- FAQ 跨账号搬运与批量（任务书 9） ----
export interface AIFaqCopyResult extends ApiResponse {
  copied: number;
  skipped: number;
  published: number;
  source_missing: number;
  targets: Record<string, { copied: number; skipped: number }>;
}

export type AIFaqBatchAction = 'publish' | 'reject' | 'draft' | 'set_answer_star' | 'set_intent';

export interface AIFaqBatchResult extends ApiResponse {
  action: AIFaqBatchAction | string;
  updated: number;
  skipped_empty_answers?: number;
  not_found?: number;
}

export const copyAIFaqEntries = async (
  cookieId: string,
  payload: { entry_ids: number[]; target_cookie_ids: string[]; publish?: boolean }
): Promise<AIFaqCopyResult> => {
  return post(`/ai-faq/${cookieId}/copy`, payload);
}

export const importAIFaqEntriesFrom = async (
  cookieId: string,
  payload: { source_cookie_id: string; entry_ids: number[]; publish?: boolean }
): Promise<AIFaqCopyResult> => {
  return post(`/ai-faq/${cookieId}/import-from`, payload);
}

export const batchAIFaqEntries = async (
  cookieId: string,
  payload: { entry_ids: number[]; action: AIFaqBatchAction; value?: string }
): Promise<AIFaqBatchResult> => {
  return post(`/ai-faq/${cookieId}/batch`, payload);
}

// ---- 已送达 AI 回复反馈 / 人工审核学习闭环 ----
export type AIReplyFeedbackVerdict = 'helpful' | 'incorrect';
export type AIReplyFeedbackReason = 'helpful' | 'repeated_followup' | 'omission' | 'factual_error' | 'unnecessary_order_block' | 'seller_correction';

export interface AIReplyFeedbackRecentReply {
  id: number;
  cookie_id: string;
  chat_id: string;
  item_id: string;
  order_id?: string | null;
  content: string;
  question_text: string;
  source: 'assistant_generated' | 'keyword';
  delivery_state: 'succeeded';
  created_at?: string | number;
  feedback_id?: number | null;
  verdict?: AIReplyFeedbackVerdict | null;
  reason_category?: AIReplyFeedbackReason | null;
  item_knowledge_version: number;
}

export interface AIReplyFeedbackEvaluation {
  id: number;
  candidate_id: number;
  suite_name: string;
  dataset_version: string;
  review_mode: 'manual_review';
  case_count: number;
  passed_count: number;
  failed_count: number;
  passed: boolean;
}

export interface AIReplyFeedbackConflict {
  relation: 'duplicate' | 'potential_conflict' | string;
  source_type: 'faq' | 'candidate' | string;
  source_id: number;
  source_state?: string;
  source_origin?: string;
  is_update_target?: boolean;
  matched_draft_text?: string;
  matched_existing_text?: string;
  answer_preview?: string;
  similarity?: number;
  semantic_status?: 'not_adjudicated' | string;
  manual_confirmation_required?: boolean;
}

export interface AIReplyFeedbackCandidate {
  id: number;
  feedback_id: number;
  cookie_id: string;
  item_id: string;
  question_text: string;
  suggested_correction: string;
  candidate_kind: 'correction' | 'excellent_example' | string;
  reason_category: AIReplyFeedbackReason | string;
  generic_knowledge_eligible: boolean;
  state: 'proposed' | 'draft' | 'approved' | 'rejected' | 'published' | 'rolled_back';
  target_mode?: 'create' | 'update';
  faq_entry_id?: number | null;
  item_knowledge_version: number;
  draft_question: string;
  draft_phrasings?: string[];
  draft_intent?: string;
  draft_answers: Record<string, string>;
  draft_evidence: Record<string, unknown> & {
    context?: { history?: Array<{ record_id: number; role: string; content: string }> };
    exclusions?: string[];
    applicability?: Record<string, unknown>;
    basis?: Record<string, unknown>;
    product_scope?: Record<string, unknown>;
    conflicts?: unknown[];
    evaluation_mode?: string;
  };
  approved_evaluation_id?: number | null;
  published_version_id?: number | null;
  evaluations?: AIReplyFeedbackEvaluation[];
  publish_ready?: boolean;
  knowledge_publication_allowed?: boolean;
  reviewable_conflicts?: AIReplyFeedbackConflict[];
  has_reviewable_conflicts?: boolean;
  conflict_review_hash?: string;
  conflicts_confirmed?: boolean;
  review_confirmation_required?: boolean;
}

export interface AIReplyFeedbackVersion {
  id: number;
  candidate_id?: number | null;
  faq_entry_id: number;
  cookie_id: string;
  item_id: string;
  version_no: number;
  action: 'publish' | 'rollback';
  is_active: boolean;
  can_rollback: boolean;
  created_at?: number;
}

export interface AIReplyFeedbackSubmitResponse {
  feedback: { id: number; verdict: AIReplyFeedbackVerdict; reason_category: AIReplyFeedbackReason };
  candidate: AIReplyFeedbackCandidate | null;
  created: boolean;
}

export const submitAIReplyFeedback = async (payload: {
  reply_id: number;
  verdict: AIReplyFeedbackVerdict;
  reason_category: AIReplyFeedbackReason;
  correction_text?: string;
  note?: string;
}): Promise<AIReplyFeedbackSubmitResponse> => post('/ai-reply-feedback', payload);

export const getRecentAIReplyFeedbackReplies = async (cookieId: string, limit = 30): Promise<{ items: AIReplyFeedbackRecentReply[] }> => get(
  `/ai-reply-feedback/recent-replies?cookie_id=${encodeURIComponent(cookieId)}&limit=${limit}`,
);

export const getAIReplyFeedbackCandidates = async (cookieId: string, state = ''): Promise<{ items: AIReplyFeedbackCandidate[] }> => get(
  `/ai-reply-feedback/candidates?cookie_id=${encodeURIComponent(cookieId)}&state=${encodeURIComponent(state)}`,
);

export const saveAIReplyFeedbackDraft = async (
  candidateId: number,
  payload: { question?: string; phrasings?: string[]; intent?: string; answers: Record<string, string>; target_faq_entry_id?: number },
): Promise<AIReplyFeedbackCandidate> => post(`/ai-reply-feedback/candidates/${candidateId}/faq-draft`, payload);

export const recordAIReplyFeedbackEvaluation = async (
  candidateId: number,
  payload: { suite_name: string; dataset_version: string; review_mode: 'manual_review'; cases: Array<{ case_id: string; passed: boolean; note?: string }> },
): Promise<AIReplyFeedbackEvaluation> => post(`/ai-reply-feedback/candidates/${candidateId}/evaluations`, payload);

export const reviewAIReplyFeedbackCandidate = async (
  candidateId: number,
  payload: { decision: 'approve' | 'reject'; evaluation_id?: number; reason?: string; confirm_conflicts?: boolean; conflict_review_hash?: string },
): Promise<AIReplyFeedbackCandidate> => post(`/ai-reply-feedback/candidates/${candidateId}/review`, payload);

export const publishAIReplyFeedbackCandidate = async (candidateId: number): Promise<{ faq_entry_id: number; version: AIReplyFeedbackVersion }> => post(
  `/ai-reply-feedback/candidates/${candidateId}/publish`, {},
);

export const getAIReplyFeedbackVersions = async (cookieId: string): Promise<{ items: AIReplyFeedbackVersion[] }> => get(
  `/ai-reply-feedback/versions?cookie_id=${encodeURIComponent(cookieId)}`,
);

export const rollbackAIReplyFeedbackVersion = async (versionId: number): Promise<{ version: AIReplyFeedbackVersion }> => post(
  `/ai-reply-feedback/versions/${versionId}/rollback`, {},
);
