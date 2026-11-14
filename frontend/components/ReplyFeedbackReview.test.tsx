// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  getAIReplyFeedbackCandidates,
  getAIReplyFeedbackVersions,
  getRecentAIReplyFeedbackReplies,
  publishAIReplyFeedbackCandidate,
  recordAIReplyFeedbackEvaluation,
  reviewAIReplyFeedbackCandidate,
  rollbackAIReplyFeedbackVersion,
  saveAIReplyFeedbackDraft,
} from '../services/api';
import ReplyFeedbackReview from './ReplyFeedbackReview';

vi.mock('../services/api', () => ({
  getRecentAIReplyFeedbackReplies: vi.fn(),
  getAIReplyFeedbackCandidates: vi.fn(),
  getAIReplyFeedbackVersions: vi.fn(),
  saveAIReplyFeedbackDraft: vi.fn(),
  recordAIReplyFeedbackEvaluation: vi.fn(),
  reviewAIReplyFeedbackCandidate: vi.fn(),
  publishAIReplyFeedbackCandidate: vi.fn(),
  rollbackAIReplyFeedbackVersion: vi.fn(),
  submitAIReplyFeedback: vi.fn(),
}));

const candidate = {
  id: 8,
  feedback_id: 32,
  cookie_id: 'account-1',
  item_id: 'item-1',
  question_text: '这个版本可以用吗',
  suggested_correction: '支持标准版',
  candidate_kind: 'correction',
  reason_category: 'factual_error',
  generic_knowledge_eligible: true,
  state: 'draft',
  item_knowledge_version: 7,
  draft_question: '这个版本可以用吗',
  draft_answers: { '*': '支持标准版' },
  draft_evidence: {
    exclusions: [],
    applicability: { cookie_id: 'account-1', item_id: 'item-1' },
    evaluation_mode: 'manual_review',
  },
};

afterEach(cleanup);

describe('ReplyFeedbackReview', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getRecentAIReplyFeedbackReplies).mockResolvedValue({
      items: [{
        id: 42,
        cookie_id: 'account-1',
        chat_id: 'chat-1',
        item_id: 'item-1',
        content: '旧回复',
        question_text: '这个版本可以用吗',
        source: 'assistant_generated',
        delivery_state: 'succeeded',
        feedback_id: 32,
        verdict: 'incorrect',
        reason_category: 'factual_error',
        item_knowledge_version: 7,
      }],
    });
    vi.mocked(getAIReplyFeedbackCandidates).mockResolvedValue({ items: [candidate] } as never);
    vi.mocked(getAIReplyFeedbackVersions).mockResolvedValue({
      items: [{ id: 51, faq_entry_id: 4, cookie_id: 'account-1', item_id: 'item-1', version_no: 1, action: 'publish', is_active: true, can_rollback: true }],
    });
    vi.mocked(saveAIReplyFeedbackDraft).mockResolvedValue(candidate as never);
    vi.mocked(recordAIReplyFeedbackEvaluation).mockResolvedValue({
      id: 61, candidate_id: 8, suite_name: 'seller-manual-review', dataset_version: 'manual', review_mode: 'manual_review', case_count: 1, passed_count: 1, failed_count: 0, passed: true,
    });
    vi.mocked(reviewAIReplyFeedbackCandidate).mockResolvedValue({ ...candidate, state: 'approved' } as never);
    vi.mocked(publishAIReplyFeedbackCandidate).mockResolvedValue({ faq_entry_id: 4, version: {} } as never);
    vi.mocked(rollbackAIReplyFeedbackVersion).mockResolvedValue({ version: {} } as never);
  });

  it('shows real delivered replies, candidate applicability and explicit manual-review scoring', async () => {
    render(<ReplyFeedbackReview cookieId="account-1" />);

    expect(await screen.findByText('回复：旧回复')).toBeInTheDocument();
    expect(screen.getByText(/知识版本 7/)).toBeInTheDocument();
    expect(screen.getByText(/适用记录：仅当前账号 \+ 当前商品/)).toBeInTheDocument();
    expect(screen.getByText('已评价：事实错误')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /人工复核通过/ }));
    await waitFor(() => expect(recordAIReplyFeedbackEvaluation).toHaveBeenCalledWith(8, expect.objectContaining({
      review_mode: 'manual_review',
      suite_name: 'seller-manual-review',
    })));
    await waitFor(() => expect(reviewAIReplyFeedbackCandidate).toHaveBeenCalledWith(8, {
      decision: 'approve', evaluation_id: 61,
    }));
    expect(await screen.findByText(/人工判断，不是模型回放评分/)).toBeInTheDocument();
  });

  it('keeps rollback available for the active published version', async () => {
    render(<ReplyFeedbackReview cookieId="account-1" />);
    await screen.findByText(/FAQ #4/);
    fireEvent.click(screen.getByRole('button', { name: '回退' }));
    await waitFor(() => expect(rollbackAIReplyFeedbackVersion).toHaveBeenCalledWith(51));
    expect(await screen.findByText(/真实命中次数会保留/)).toBeInTheDocument();
  });

  it('prefills a helpful case suggestion without approving or publishing it', async () => {
    vi.mocked(getAIReplyFeedbackCandidates).mockResolvedValue({ items: [{
      ...candidate, state: 'proposed', candidate_kind: 'excellent_example',
      draft_answers: {}, suggested_correction: '待卖家复核的建议答案',
    }] } as never);
    render(<ReplyFeedbackReview cookieId="account-1" />);
    expect(await screen.findByLabelText('人工确认答案 8')).toHaveValue('待卖家复核的建议答案');
    expect(publishAIReplyFeedbackCandidate).not.toHaveBeenCalled();
    expect(recordAIReplyFeedbackEvaluation).not.toHaveBeenCalled();
  });

  it('requires explicit confirmation of the current conflict set before approval', async () => {
    vi.mocked(getAIReplyFeedbackCandidates).mockResolvedValue({ items: [{
      ...candidate, conflict_review_hash: 'review-v1', review_confirmation_required: true,
      reviewable_conflicts: [{ relation: 'potential_conflict', source_type: 'faq', source_id: 17,
        matched_existing_text: '相关版本能用吗', answer_preview: '旧知识可能适用于其他条件',
        semantic_status: 'not_adjudicated' }],
    }] } as never);
    render(<ReplyFeedbackReview cookieId="account-1" />);
    await screen.findByText(/发现 1 条文本重合记录/);
    const approve = screen.getByRole('button', { name: /人工复核通过/ });
    expect(approve).toBeDisabled();
    fireEvent.click(screen.getByLabelText('确认相关知识 8'));
    expect(approve).toBeEnabled();
    fireEvent.click(approve);
    await waitFor(() => expect(reviewAIReplyFeedbackCandidate).toHaveBeenCalledWith(8, {
      decision: 'approve', evaluation_id: 61, confirm_conflicts: true, conflict_review_hash: 'review-v1',
    }));
    expect(publishAIReplyFeedbackCandidate).not.toHaveBeenCalled();
  });

  it('requires saving edited content and preserves the existing phrasings and intent', async () => {
    vi.mocked(getAIReplyFeedbackCandidates).mockResolvedValue({ items: [{
      ...candidate, draft_phrasings: ['其他同义问法'], draft_intent: 'tech',
    }] } as never);
    render(<ReplyFeedbackReview cookieId="account-1" />);
    const answer = await screen.findByLabelText('人工确认答案 8');
    fireEvent.change(answer, { target: { value: '人工修改后的新答案' } });
    expect(screen.getByRole('button', { name: /人工复核通过/ })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '保存/更新草稿' }));
    await waitFor(() => expect(saveAIReplyFeedbackDraft).toHaveBeenCalledWith(8, expect.objectContaining({
      phrasings: ['其他同义问法'], intent: 'tech', answers: { '*': '人工修改后的新答案' },
    })));
    expect(recordAIReplyFeedbackEvaluation).not.toHaveBeenCalled();
  });

  it('keeps a private case out of publication regardless of a stage choice', async () => {
    vi.mocked(getAIReplyFeedbackCandidates).mockResolvedValue({ items: [{
      ...candidate,
      generic_knowledge_eligible: false,
      state: 'proposed',
      question_text: '这个订单额度还没到账',
      draft_question: '',
      draft_answers: {},
      suggested_correction: '付款后当前订单需要等待平台同步',
      draft_evidence: {
        exclusions: ['order_scoped_case'],
        applicability: { cookie_id: 'account-1', item_id: 'item-1', order_scoped: true },
        evaluation_mode: 'manual_review',
      },
    }] } as never);
    render(<ReplyFeedbackReview cookieId="account-1" />);

    await screen.findByText(/仅保留为个案证据，不能发布给其他买家/);
    expect(screen.queryByLabelText('适用阶段 8')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /人工复核通过/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /发布已审核候选/ })).not.toBeInTheDocument();
    expect(saveAIReplyFeedbackDraft).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '不采纳为知识' }));
    await waitFor(() => expect(reviewAIReplyFeedbackCandidate).toHaveBeenCalledWith(8, {
      decision: 'reject', reason: '不采纳为通用知识，保留原始案例证据',
    }));
    expect(publishAIReplyFeedbackCandidate).not.toHaveBeenCalled();
  });

  it('preserves stage-specific editing for a reusable product rule', async () => {
    render(<ReplyFeedbackReview cookieId="account-1" />);
    const stage = await screen.findByLabelText('适用阶段 8');
    fireEvent.change(stage, { target: { value: 'paid_pending_ship' } });
    fireEvent.change(screen.getByLabelText('人工确认答案 8'), {
      target: { value: '付款后按商品说明操作' },
    });
    fireEvent.click(screen.getByRole('button', { name: '保存/更新草稿' }));
    await waitFor(() => expect(saveAIReplyFeedbackDraft).toHaveBeenCalledWith(8,
      expect.objectContaining({ answers: expect.objectContaining({ paid_pending_ship: '付款后按商品说明操作' }) })));
  });

  it('does not offer publication for an old approval rejected by the current server guard', async () => {
    vi.mocked(getAIReplyFeedbackCandidates).mockResolvedValue({ items: [{
      ...candidate, state: 'approved', knowledge_publication_allowed: false,
    }] } as never);
    render(<ReplyFeedbackReview cookieId="account-1" />);
    await screen.findByText(/仅保留为个案证据/);
    expect(screen.queryByRole('button', { name: /发布已审核候选/ })).not.toBeInTheDocument();
    expect(publishAIReplyFeedbackCandidate).not.toHaveBeenCalled();
  });

  it('ignores a previous account response that arrives after switching accounts', async () => {
    let resolvePrevious!: (value: Awaited<ReturnType<typeof getRecentAIReplyFeedbackReplies>>) => void;
    vi.mocked(getRecentAIReplyFeedbackReplies).mockImplementation((cookieId) => cookieId === 'account-1'
      ? new Promise((resolve) => { resolvePrevious = resolve; })
      : Promise.resolve({ items: [] }));
    const view = render(<ReplyFeedbackReview cookieId="account-1" />);
    view.rerender(<ReplyFeedbackReview cookieId="account-2" />);
    await screen.findByText('当前账号近期没有可评价的已确认送达回复。');
    await act(async () => resolvePrevious({ items: [{
      id: 90, cookie_id: 'account-1', chat_id: 'old-chat', item_id: 'old-item',
      content: '旧账号迟到回复', question_text: '旧问题', source: 'assistant_generated',
      delivery_state: 'succeeded', item_knowledge_version: 1,
    }] }));
    expect(screen.queryByText('回复：旧账号迟到回复')).not.toBeInTheDocument();
  });

  it('rebuilds draft state for the selected account even when candidate ids are reused', async () => {
    vi.mocked(getAIReplyFeedbackCandidates).mockImplementation((cookieId) => Promise.resolve({ items: [{
      ...candidate,
      cookie_id: cookieId,
      id: 8,
      question_text: cookieId === 'account-1' ? '账号一问题' : '账号二问题',
      draft_question: cookieId === 'account-1' ? '账号一草稿' : '账号二草稿',
      draft_answers: { '*': cookieId === 'account-1' ? '账号一答案' : '账号二答案' },
    }] } as never));
    const view = render(<ReplyFeedbackReview cookieId="account-1" />);
    expect(await screen.findByDisplayValue('账号一草稿')).toBeInTheDocument();
    expect(screen.getByDisplayValue('账号一答案')).toBeInTheDocument();

    view.rerender(<ReplyFeedbackReview cookieId="account-2" />);
    expect(await screen.findByDisplayValue('账号二草稿')).toBeInTheDocument();
    expect(screen.getByDisplayValue('账号二答案')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('账号一草稿')).toBeNull();
  });
});
