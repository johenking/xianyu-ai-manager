// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { submitAIReplyFeedback } from '../services/api';
import ReplyFeedback from './ReplyFeedback';

vi.mock('../services/api', () => ({
  submitAIReplyFeedback: vi.fn(),
}));

afterEach(cleanup);

describe('ReplyFeedback', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(submitAIReplyFeedback).mockResolvedValue({
      feedback: { id: 31, verdict: 'helpful' },
      candidate: { id: 7, state: 'proposed', candidate_kind: 'excellent_example' },
      created: true,
    } as never);
  });

  it('submits a helpful verdict against the concrete reply id', async () => {
    const onSubmitted = vi.fn();
    render(<ReplyFeedback replyId={42} onSubmitted={onSubmitted} />);

    fireEvent.click(screen.getByRole('button', { name: '有帮助' }));

    await waitFor(() => expect(submitAIReplyFeedback).toHaveBeenCalledWith({
      reply_id: 42,
      verdict: 'helpful',
      reason_category: 'helpful',
      correction_text: '',
      note: '',
    }));
    expect(await screen.findByText(/进入待审优秀案例/)).toBeInTheDocument();
    expect(onSubmitted).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: '有帮助' })).toBeNull();
  });

  it('requires a correction and explains that submission is not automatic publication', async () => {
    vi.mocked(submitAIReplyFeedback).mockResolvedValueOnce({
      feedback: { id: 32, verdict: 'incorrect' },
      candidate: { id: 8, state: 'proposed' },
      created: true,
    } as never);
    render(<ReplyFeedback replyId={43} />);

    fireEvent.click(screen.getByRole('button', { name: '需要纠正' }));
    fireEvent.click(screen.getByRole('button', { name: '提交纠正' }));
    expect(screen.getByRole('alert')).toHaveTextContent('请填写正确回复或纠正说明');
    expect(submitAIReplyFeedback).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('正确回复或纠正说明'), {
      target: { value: '  只要不是团队版且不是免费版就可以使用  ' },
    });
    fireEvent.change(screen.getByLabelText('问题类型'), { target: { value: 'factual_error' } });
    fireEvent.click(screen.getByRole('button', { name: '提交纠正' }));

    await waitFor(() => expect(submitAIReplyFeedback).toHaveBeenCalledWith({
      reply_id: 43,
      verdict: 'incorrect',
      reason_category: 'factual_error',
      correction_text: '只要不是团队版且不是免费版就可以使用',
      note: '',
    }));
    expect(await screen.findByText(/只有完成手工复核、审核后才允许发布/)).toBeInTheDocument();
  });

  it('keeps the form available after a request error', async () => {
    vi.mocked(submitAIReplyFeedback).mockRejectedValueOnce(new Error('这条回复尚未确认送达'));
    render(<ReplyFeedback replyId={44} />);

    fireEvent.click(screen.getByRole('button', { name: '有帮助' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('这条回复尚未确认送达');
    expect(screen.getByRole('button', { name: '有帮助' })).toBeEnabled();
  });
});
