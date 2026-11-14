import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CheckCircle2, Loader2, RefreshCw, RotateCcw, ShieldCheck } from 'lucide-react';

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
import type { AIReplyFeedbackCandidate, AIReplyFeedbackRecentReply, AIReplyFeedbackVersion } from '../services/api';
import { FAQ_STAGE_LABELS } from './FaqReview';
import ReplyFeedback from './ReplyFeedback';
import { InlineNotice } from './ui/StatusControls';

interface ReplyFeedbackReviewProps {
  cookieId: string;
  refreshToken?: number;
  onCountChange?: (count: number) => void;
}

const reasonLabel = (value: string): string => ({
  helpful: '有帮助案例',
  repeated_followup: '重复追问',
  omission: '漏答',
  factual_error: '事实错误',
  unnecessary_order_block: '不必要订单拦截',
  seller_correction: '卖家纠正',
}[value] || value);

const stateLabel = (value: string): string => ({
  proposed: '待整理', draft: '待人工复核', approved: '已审核待发布', rejected: '已拒绝', published: '已发布', rolled_back: '已回退',
}[value] || value);

type DraftState = {
  question: string;
  stage: string;
  answers: Record<string, string>;
};

const draftStateFor = (candidate: AIReplyFeedbackCandidate): DraftState => {
  const answers = { ...(candidate.draft_answers || {}) };
  const existingStages = Object.keys(answers).filter((key) => String(answers[key] || '').trim());
  const stage = existingStages[0] || (candidate.generic_knowledge_eligible ? '*' : '');
  if (stage && !answers[stage] && candidate.suggested_correction) answers[stage] = candidate.suggested_correction;
  return {
    question: candidate.draft_question || candidate.question_text,
    stage,
    answers,
  };
};

const ReplyFeedbackReview: React.FC<ReplyFeedbackReviewProps> = ({ cookieId, refreshToken = 0, onCountChange }) => {
  const [replies, setReplies] = useState<AIReplyFeedbackRecentReply[]>([]);
  const [candidates, setCandidates] = useState<AIReplyFeedbackCandidate[]>([]);
  const [versions, setVersions] = useState<AIReplyFeedbackVersion[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState<{ tone: 'success' | 'error' | 'info'; text: string } | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [drafts, setDrafts] = useState<Record<number, DraftState>>({});
  const [conflictConfirmations, setConflictConfirmations] = useState<Record<number, string>>({});
  const loadGeneration = useRef(0);
  const selectedAccount = useRef(cookieId);
  selectedAccount.current = cookieId;

  useEffect(() => {
    setReplies([]);
    setCandidates([]);
    setVersions([]);
    setDrafts({});
    setConflictConfirmations({});
    setNotice(null);
    setBusyId(null);
  }, [cookieId]);

  const load = useCallback(async () => {
    if (!cookieId || selectedAccount.current !== cookieId) return;
    const generation = ++loadGeneration.current;
    setLoading(true);
    setError('');
    try {
      const [replyData, candidateData, versionData] = await Promise.all([
        getRecentAIReplyFeedbackReplies(cookieId, 30),
        getAIReplyFeedbackCandidates(cookieId),
        getAIReplyFeedbackVersions(cookieId),
      ]);
      if (generation !== loadGeneration.current || selectedAccount.current !== cookieId) return;
      setReplies(replyData.items || []);
      setCandidates(candidateData.items || []);
      setVersions(versionData.items || []);
      onCountChange?.((candidateData.items || []).filter((item) => ['proposed', 'draft', 'approved'].includes(item.state)).length);
      setDrafts(Object.fromEntries(
        (candidateData.items || []).map((candidate) => [candidate.id, draftStateFor(candidate)]),
      ));
      setConflictConfirmations({});
    } catch (e) {
      if (generation === loadGeneration.current && selectedAccount.current === cookieId) {
        setError((e as Error).message || '回复反馈加载失败');
      }
    } finally {
      if (generation === loadGeneration.current && selectedAccount.current === cookieId) setLoading(false);
    }
  }, [cookieId, onCountChange]);

  useEffect(() => {
    void load();
    return () => { loadGeneration.current += 1; };
  }, [load, refreshToken]);

  const pending = useMemo(() => candidates.filter((item) => ['proposed', 'draft', 'approved'].includes(item.state)), [candidates]);

  const draftChanged = (candidate: AIReplyFeedbackCandidate): boolean => {
    const draft = drafts[candidate.id];
    if (!draft) return false;
    const savedAnswers = candidate.draft_answers || {};
    const currentAnswers = Object.fromEntries(
      Object.entries(draft.answers)
        .map(([key, value]) => [key, String(value || '').trim()])
        .filter(([, value]) => value),
    );
    return draft.question.trim() !== candidate.draft_question
      || JSON.stringify(currentAnswers) !== JSON.stringify(savedAnswers);
  };

  const canConfirm = (candidate: AIReplyFeedbackCandidate): boolean =>
    !(candidate.reviewable_conflicts || []).length || Boolean(candidate.conflict_review_hash
      && conflictConfirmations[candidate.id] === candidate.conflict_review_hash);

  const saveDraft = async (candidate: AIReplyFeedbackCandidate) => {
    const draft = drafts[candidate.id];
    if (!draft?.question.trim()) {
      setNotice({ tone: 'error', text: '人工整理后的问法不能为空。' });
      return;
    }
    if (!draft.stage) {
      setNotice({ tone: 'error', text: '请选择这条答案明确适用的阶段。' });
      return;
    }
    if (draft.stage === '*' && !candidate.generic_knowledge_eligible) {
      setNotice({ tone: 'error', text: '当前材料不可泛化，不能保存为所有阶段通用答案。' });
      return;
    }
    const answers = Object.fromEntries(
      Object.entries(draft.answers)
        .map(([key, value]) => [key, String(value || '').trim()])
        .filter(([key, value]) => value && (candidate.generic_knowledge_eligible || key !== '*')),
    );
    if (!answers[draft.stage]) {
      setNotice({ tone: 'error', text: '人工整理后的答案不能为空。' });
      return;
    }
    setBusyId(candidate.id);
    try {
      await saveAIReplyFeedbackDraft(candidate.id, {
        question: draft.question.trim(),
        phrasings: candidate.draft_phrasings || [],
        intent: candidate.draft_intent || 'default',
        answers,
        ...(candidate.target_mode === 'update' && candidate.faq_entry_id
          ? { target_faq_entry_id: candidate.faq_entry_id }
          : {}),
      });
      setNotice({ tone: 'success', text: '草稿已保存；修改草稿会自动让旧的人工评测失效。' });
      await load();
    } catch (e) {
      setNotice({ tone: 'error', text: (e as Error).message || '保存草稿失败' });
    } finally {
      setBusyId(null);
    }
  };

  const manualApprove = async (candidate: AIReplyFeedbackCandidate) => {
    if (draftChanged(candidate)) {
      setNotice({ tone: 'error', text: '请先保存当前修改，再进行人工复核。' });
      return;
    }
    if (!canConfirm(candidate)) {
      setNotice({ tone: 'error', text: '请先核对相关知识，并确认当前答案的适用范围。' });
      return;
    }
    setBusyId(candidate.id);
    try {
      const evaluation = candidate.state === 'approved' && candidate.approved_evaluation_id
        ? { id: candidate.approved_evaluation_id }
        : await recordAIReplyFeedbackEvaluation(candidate.id, {
        suite_name: 'seller-manual-review',
        dataset_version: `manual-${new Date().toISOString().slice(0, 10)}`,
        review_mode: 'manual_review',
        cases: [{ case_id: `candidate-${candidate.id}`, passed: true, note: '卖家在后台逐条人工核对通过' }],
      });
      await reviewAIReplyFeedbackCandidate(candidate.id, {
        decision: 'approve', evaluation_id: evaluation.id,
        ...((candidate.reviewable_conflicts || []).length ? {
          confirm_conflicts: true, conflict_review_hash: candidate.conflict_review_hash,
        } : {}),
      });
      setNotice({ tone: 'success', text: '已记录为人工复核通过。这里记录的是人工判断，不是模型回放评分。' });
      await load();
    } catch (e) {
      setNotice({ tone: 'error', text: (e as Error).message || '人工复核失败' });
    } finally {
      setBusyId(null);
    }
  };

  const publish = async (candidate: AIReplyFeedbackCandidate) => {
    setBusyId(candidate.id);
    try {
      await publishAIReplyFeedbackCandidate(candidate.id);
      setNotice({ tone: 'success', text: '候选已发布为 FAQ，版本已记录，可从下方回退。' });
      await load();
    } catch (e) {
      setNotice({ tone: 'error', text: (e as Error).message || '发布失败' });
    } finally {
      setBusyId(null);
    }
  };

  const reject = async (candidate: AIReplyFeedbackCandidate) => {
    setBusyId(candidate.id);
    try {
      await reviewAIReplyFeedbackCandidate(candidate.id, {
        decision: 'reject', reason: '不采纳为通用知识，保留原始案例证据',
      });
      if (selectedAccount.current !== cookieId) return;
      setNotice({ tone: 'success', text: '已不采纳为知识，原始案例证据仍保留。' });
      await load();
    } catch (e) {
      if (selectedAccount.current === cookieId) {
        setNotice({ tone: 'error', text: (e as Error).message || '处理候选失败' });
      }
    } finally {
      if (selectedAccount.current === cookieId) setBusyId(null);
    }
  };

  const rollback = async (version: AIReplyFeedbackVersion) => {
    setBusyId(-version.id);
    try {
      await rollbackAIReplyFeedbackVersion(version.id);
      setNotice({ tone: 'success', text: '版本已回退；FAQ 的真实命中次数会保留。' });
      await load();
    } catch (e) {
      setNotice({ tone: 'error', text: (e as Error).message || '回退失败' });
    } finally {
      setBusyId(null);
    }
  };

  if (!cookieId) return <div className="px-6 py-14 text-center text-sm text-gray-500">请选择账号</div>;

  return (
    <div className="divide-y divide-gray-100">
      <div className="flex items-center justify-between px-5 py-3">
        <div>
          <h3 className="text-sm font-bold text-gray-900">真实回复纠错与知识候选</h3>
          <p className="mt-0.5 text-xs text-gray-500">只展示平台确认送达的自动回复。模糊/失败发送不会被当作成功样本。</p>
        </div>
        <button type="button" onClick={() => void load()} className="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs font-bold text-gray-700">
          <RefreshCw className="h-3.5 w-3.5" />刷新
        </button>
      </div>
      {notice && <div className="px-5 py-3"><InlineNotice tone={notice.tone}>{notice.text}</InlineNotice></div>}
      {loading ? (
        <div className="flex items-center justify-center gap-2 px-5 py-10 text-sm text-gray-500"><Loader2 className="h-4 w-4 animate-spin" />加载中…</div>
      ) : error ? (
        <div className="px-5 py-8 text-sm text-red-600" role="alert">{error}</div>
      ) : (
        <>
          <section className="px-5 py-4">
            <h4 className="text-xs font-bold uppercase tracking-wide text-gray-500">近期真实自动回复</h4>
            {replies.length === 0 ? <p className="mt-3 text-sm text-gray-500">当前账号近期没有可评价的已确认送达回复。</p> : (
              <ul className="mt-2 space-y-3">
                {replies.map((reply) => (
                  <li key={reply.id} className="rounded-xl border border-gray-200 bg-white p-3">
                    <p className="text-xs text-gray-500">商品 {reply.item_id} · 知识版本 {reply.item_knowledge_version || '未记录'}</p>
                    <p className="mt-1 text-sm text-gray-700">买家：{reply.question_text || '（未能恢复提问文本）'}</p>
                    <p className="mt-1 text-sm font-medium text-gray-900">回复：{reply.content}</p>
                    {reply.feedback_id ? (
                      <p className="mt-2 text-xs font-bold text-emerald-700">已评价：{reasonLabel(reply.reason_category || reply.verdict || '')}</p>
                    ) : <ReplyFeedback replyId={reply.id} onSubmitted={() => void load()} />}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="px-5 py-4">
            <h4 className="text-xs font-bold uppercase tracking-wide text-gray-500">待审候选（{pending.length}）</h4>
            {pending.length === 0 ? <p className="mt-3 text-sm text-gray-500">暂无待审候选。</p> : (
              <ul className="mt-2 space-y-3">
                {pending.map((candidate) => {
                  const draft = drafts[candidate.id] || { question: candidate.question_text, answer: '' };
                  const exclusions = candidate.draft_evidence?.exclusions || [];
                  const conflicts = candidate.reviewable_conflicts || [];
                  const history = candidate.draft_evidence?.context?.history || [];
                  const publicationAllowed = candidate.knowledge_publication_allowed
                    ?? candidate.generic_knowledge_eligible;
                  return (
                    <li key={candidate.id} className="rounded-xl border border-gray-200 bg-white p-3" data-testid={`feedback-candidate-${candidate.id}`}>
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="font-bold text-gray-900">{reasonLabel(candidate.reason_category)}</span>
                        <span className="rounded bg-gray-100 px-1.5 py-0.5 text-gray-600">{stateLabel(candidate.state)}</span>
                        <span className="text-gray-500">商品 {candidate.item_id} · 生成时知识 v{candidate.item_knowledge_version || 0}</span>
                      </div>
                      <p className="mt-2 text-sm text-gray-700">源问：{candidate.question_text}</p>
                      <p className="mt-1 text-xs text-gray-500">
                        {candidate.candidate_kind === 'correction' ? '卖家纠正建议' : '来源回复（仅供核对，不作为正确性证明）'}：{candidate.suggested_correction || '（空）'}
                      </p>
                      <p className="mt-1 text-xs text-gray-500">适用记录：仅当前账号 + 当前商品；{candidate.generic_knowledge_eligible ? '可继续整理为知识草稿' : '当前材料不可直接泛化'}。</p>
                      {exclusions.length > 0 && <p className="mt-1 text-xs font-medium text-amber-700">排除条件：{exclusions.join('、')}</p>}
                      {history.length > 0 && (
                        <details className="mt-2 text-xs text-gray-600">
                          <summary className="cursor-pointer">查看案例前文</summary>
                          <div className="mt-2 space-y-1">
                            {history.map((entry) => <p key={entry.record_id}>{['buyer', 'user'].includes(entry.role) ? '买家' : '客服'}：{entry.content}</p>)}
                          </div>
                        </details>
                      )}
                      {conflicts.length > 0 && (
                        <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                          <p className="font-bold">发现 {conflicts.length} 条文本重合记录，需要人工核对</p>
                          <p className="mt-1">这里只提示重复或潜在冲突；系统没有判定哪条内容正确。</p>
                          {conflicts.map((conflict) => (
                            <div key={`${conflict.source_type}-${conflict.source_id}`} className="mt-2">
                              <p className="font-medium">
                                {conflict.relation === 'duplicate' ? '高度重复' : '潜在冲突'} · {conflict.source_type === 'faq' ? `FAQ #${conflict.source_id}` : `候选 #${conflict.source_id}`}
                              </p>
                              {conflict.matched_existing_text && <p>已有问法：{conflict.matched_existing_text}</p>}
                              {conflict.answer_preview && <p>已有答案：{conflict.answer_preview}</p>}
                            </div>
                          ))}
                          <label className="mt-3 flex items-start gap-2">
                            <input type="checkbox" aria-label={`确认相关知识 ${candidate.id}`}
                              checked={canConfirm(candidate)}
                              onChange={(event) => setConflictConfirmations((current) => ({
                                ...current, [candidate.id]: event.target.checked ? candidate.conflict_review_hash || '' : '',
                              }))} />
                            我已逐条核对上述当前冲突记录，并确认当前草稿仍可进入人工审核。
                          </label>
                        </div>
                      )}
                      {!publicationAllowed && (
                        <p className="mt-3 text-sm text-amber-800">仅保留为个案证据，不能发布给其他买家。选择适用阶段不会改变这个限制。</p>
                      )}
                      {publicationAllowed && ['proposed', 'draft'].includes(candidate.state) && (
                        <div className="mt-3 space-y-2">
                          <input aria-label={`候选问法 ${candidate.id}`} value={draft.question} onChange={(e) => setDrafts({ ...drafts, [candidate.id]: { ...draft, question: e.target.value } })} className="w-full rounded-lg border border-gray-200 px-3 py-2 text-sm" />
                          <label className="block text-xs font-bold text-gray-600">
                            适用阶段
                            <select
                              aria-label={`适用阶段 ${candidate.id}`}
                              value={draft.stage}
                              onChange={(e) => setDrafts({ ...drafts, [candidate.id]: { ...draft, stage: e.target.value } })}
                              className="mt-1 w-full rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm text-gray-800"
                            >
                              {!candidate.generic_knowledge_eligible && <option value="">请选择明确适用阶段</option>}
                              {(candidate.generic_knowledge_eligible ? FAQ_STAGE_LABELS : FAQ_STAGE_LABELS.filter((stage) => stage.key !== '*')).map((stage) => (
                                <option key={stage.key} value={stage.key}>{stage.label}</option>
                              ))}
                            </select>
                          </label>
                          <textarea
                            aria-label={`人工确认答案 ${candidate.id}`}
                            value={draft.stage ? draft.answers[draft.stage] || '' : ''}
                            disabled={!draft.stage}
                            onChange={(e) => setDrafts({ ...drafts, [candidate.id]: { ...draft, answers: { ...draft.answers, [draft.stage]: e.target.value } } })}
                            placeholder={draft.stage ? '请填写你人工确认过的答案' : '先选择这条答案适用的阶段'}
                            className="min-h-16 w-full rounded-lg border border-gray-200 px-3 py-2 text-sm disabled:bg-gray-50"
                          />
                          <div className="flex flex-wrap gap-2">
                            <button type="button" disabled={busyId === candidate.id} onClick={() => void saveDraft(candidate)} className="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-bold text-gray-700">保存/更新草稿</button>
                            {candidate.state === 'draft' && <button type="button" disabled={busyId === candidate.id || draftChanged(candidate) || !canConfirm(candidate)} onClick={() => void manualApprove(candidate)} className="inline-flex items-center gap-1 rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-bold text-white disabled:opacity-40"><ShieldCheck className="h-3.5 w-3.5" />人工复核通过</button>}
                          </div>
                        </div>
                      )}
                      {publicationAllowed && candidate.state === 'approved' && (
                        candidate.review_confirmation_required && !candidate.conflicts_confirmed
                          ? <button type="button" disabled={busyId === candidate.id || !canConfirm(candidate)} onClick={() => void manualApprove(candidate)} className="mt-3 rounded-lg border px-3 py-1.5 text-xs font-bold disabled:opacity-40">重新确认相关知识</button>
                          : <button type="button" disabled={busyId === candidate.id} onClick={() => void publish(candidate)} className="mt-3 inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-bold text-white"><CheckCircle2 className="h-3.5 w-3.5" />发布已审核候选</button>
                      )}
                      <button type="button" disabled={busyId === candidate.id}
                        onClick={() => void reject(candidate)}
                        className="mt-3 text-xs font-medium text-gray-500 underline underline-offset-2 disabled:opacity-40">
                        不采纳为知识
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          <section className="px-5 py-4">
            <h4 className="text-xs font-bold uppercase tracking-wide text-gray-500">发布版本</h4>
            <div className="mt-2 space-y-2">
              {versions.filter((item) => item.can_rollback).map((version) => (
                <div key={version.id} className="flex items-center justify-between rounded-lg border border-gray-200 px-3 py-2 text-xs">
                  <span>FAQ #{version.faq_entry_id} · v{version.version_no} · 商品 {version.item_id}</span>
                  <button type="button" disabled={busyId === -version.id} onClick={() => void rollback(version)} className="inline-flex items-center gap-1 font-bold text-amber-700"><RotateCcw className="h-3.5 w-3.5" />回退</button>
                </div>
              ))}
              {versions.filter((item) => item.can_rollback).length === 0 && <p className="text-sm text-gray-500">暂无可回退的当前发布版本。</p>}
            </div>
          </section>
        </>
      )}
    </div>
  );
};

export default ReplyFeedbackReview;
