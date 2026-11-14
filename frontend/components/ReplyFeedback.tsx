import React, { FormEvent, useState } from 'react';

import { submitAIReplyFeedback } from '../services/api';
import type { AIReplyFeedbackReason, AIReplyFeedbackSubmitResponse } from '../services/api';

export type ReplyFeedbackProps = {
  replyId: number;
  disabled?: boolean;
  className?: string;
  onSubmitted?: (response: AIReplyFeedbackSubmitResponse) => void;
};

const REASONS: Array<{ value: Exclude<AIReplyFeedbackReason, 'helpful'>; label: string }> = [
  { value: 'factual_error', label: '事实错误' },
  { value: 'omission', label: '漏答/没答完整' },
  { value: 'repeated_followup', label: '重复追问' },
  { value: 'unnecessary_order_block', label: '不必要的订单拦截' },
  { value: 'seller_correction', label: '卖家人工纠正' },
];

const errorMessage = (error: unknown) => (
  error instanceof Error && error.message.trim()
    ? error.message
    : '反馈提交失败，请重试'
);

const ReplyFeedback: React.FC<ReplyFeedbackProps> = ({
  replyId,
  disabled = false,
  className = '',
  onSubmitted,
}) => {
  const [showCorrection, setShowCorrection] = useState(false);
  const [correction, setCorrection] = useState('');
  const [reason, setReason] = useState<Exclude<AIReplyFeedbackReason, 'helpful'>>('seller_correction');
  const [pending, setPending] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [success, setSuccess] = useState('');
  const [error, setError] = useState('');

  const send = async (verdict: 'helpful' | 'incorrect', correctionText = '') => {
    if (pending || submitted || disabled) return;
    setPending(true);
    setError('');
    setSuccess('');
    try {
      const response = await submitAIReplyFeedback({
        reply_id: replyId,
        verdict,
        reason_category: verdict === 'helpful' ? 'helpful' : reason,
        correction_text: correctionText,
        note: '',
      });
      setSubmitted(true);
      setShowCorrection(false);
      setSuccess(
        verdict === 'helpful'
          ? '已记录为有帮助，并进入待审优秀案例；这不代表系统已自动判定答案正确。'
          : '纠正建议已进入候选队列；只有完成手工复核、审核后才允许发布。',
      );
      onSubmitted?.(response);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setPending(false);
    }
  };

  const submitCorrection = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const value = correction.trim();
    if (!value) {
      setError('请填写正确回复或纠正说明');
      return;
    }
    void send('incorrect', value);
  };

  const inactive = disabled || pending || submitted;

  return (
    <div className={`mt-2 text-xs ${className}`.trim()} data-testid={`reply-feedback-${replyId}`}>
      {!submitted && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-slate-500">这条回复有帮助吗？</span>
          <button
            type="button"
            disabled={inactive}
            onClick={() => void send('helpful')}
            className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-slate-600 transition hover:border-emerald-300 hover:text-emerald-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {pending && !showCorrection ? '提交中…' : '有帮助'}
          </button>
          <button
            type="button"
            disabled={inactive}
            aria-expanded={showCorrection}
            onClick={() => {
              setShowCorrection((value) => !value);
              setError('');
            }}
            className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-slate-600 transition hover:border-amber-300 hover:text-amber-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            需要纠正
          </button>
        </div>
      )}

      {showCorrection && !submitted && (
        <form className="mt-2 max-w-xl space-y-2" onSubmit={submitCorrection}>
          <label className="block text-slate-600" htmlFor={`reply-correction-${replyId}`}>
            正确回复或纠正说明
          </label>
          <label className="block text-slate-600" htmlFor={`reply-reason-${replyId}`}>
            问题类型
          </label>
          <select
            id={`reply-reason-${replyId}`}
            aria-label="问题类型"
            value={reason}
            disabled={pending || disabled}
            onChange={(event) => setReason(event.target.value as Exclude<AIReplyFeedbackReason, 'helpful'>)}
            className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800"
          >
            {REASONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select>
          <textarea
            id={`reply-correction-${replyId}`}
            value={correction}
            disabled={pending || disabled}
            maxLength={3000}
            rows={3}
            onChange={(event) => {
              setCorrection(event.target.value);
              setError('');
            }}
            className="w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800 outline-none transition focus:border-slate-400 disabled:bg-slate-50"
            placeholder="写出你确认过的正确说法；提交后只会生成待审核候选。"
          />
          <div className="flex items-center gap-2">
            <button
              type="submit"
              disabled={pending || disabled}
              className="rounded-md bg-slate-900 px-3 py-1.5 text-white transition hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {pending ? '提交中…' : '提交纠正'}
            </button>
            <button
              type="button"
              disabled={pending}
              onClick={() => {
                setShowCorrection(false);
                setError('');
              }}
              className="rounded-md px-2.5 py-1.5 text-slate-500 hover:bg-slate-100 disabled:opacity-50"
            >
              取消
            </button>
          </div>
        </form>
      )}

      {(success || error) && (
        <p
          className={`mt-2 ${error ? 'text-red-600' : 'text-emerald-700'}`}
          role={error ? 'alert' : 'status'}
          aria-live="polite"
        >
          {error || success}
        </p>
      )}
    </div>
  );
};

export default ReplyFeedback;
