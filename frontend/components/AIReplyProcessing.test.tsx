// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import React from 'react';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAIReplyProcessing } from '../services/api';
import type { AIReplyProcessingItem, AIReplyProcessingResponse } from '../services/api';
import AIReplyProcessing from './AIReplyProcessing';

vi.mock('../services/api', () => ({ getAIReplyProcessing: vi.fn() }));
afterEach(cleanup);

const item = (id: number, state: string, reason = ''): AIReplyProcessingItem => ({
  id, state, stage: state, reason, attempts: 1, question_preview: `合成提问 ${id}`,
  created_at: 1789488000, updated_at: 1789488000,
});
const response = (items: AIReplyProcessingItem[]): AIReplyProcessingResponse => ({
  enabled: true, ai_enabled: true, items, observed_at: 1789488000,
});

describe('AIReplyProcessing', () => {
  beforeEach(() => vi.resetAllMocks());

  it('shows uncertain delivery as requiring verification, never as success', async () => {
    vi.mocked(getAIReplyProcessing).mockResolvedValue(response([item(1, 'uncertain'), item(2, 'succeeded')]));
    render(<AIReplyProcessing cookieId="fixture-a" />);
    const row = await screen.findByTestId('reply-processing-1');
    expect(within(row).getByText('回执待核对')).toBeInTheDocument();
    expect(within(row).getByText(/不会自动再次发送/)).toBeInTheDocument();
    expect(screen.queryByTestId('reply-processing-2')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '全部 2' }));
    expect(screen.getByText('平台已确认')).toBeInTheDocument();
    expect(screen.getByText(/不代表买家已读/)).toBeInTheDocument();
  });

  it('distinguishes login wait and human takeover using the real backend stages', async () => {
    vi.mocked(getAIReplyProcessing).mockResolvedValue(response([
      { ...item(1, 'waiting', 'session_requires_human_action'), stage: 'waiting_login' },
      { ...item(2, 'waiting', 'chat_paused'), stage: 'manual_pause' },
    ]));
    render(<AIReplyProcessing cookieId="fixture-a" />);
    expect(await screen.findByText('等待登录恢复')).toBeInTheDocument();
    expect(screen.getByText('人工接管')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '前往账号管理' })).toHaveAttribute('href', '/?page=accounts');
    expect(screen.queryByRole('button', { name: /重发/ })).not.toBeInTheDocument();
  });

  it('does not show an earlier account while switching or when an older request completes', async () => {
    let resolveA!: (value: AIReplyProcessingResponse) => void;
    vi.mocked(getAIReplyProcessing).mockImplementation((cookie) => cookie === 'fixture-a'
      ? new Promise((resolve) => { resolveA = resolve; })
      : Promise.resolve(response([{ ...item(2, 'pending'), question_preview: '新账号提问' }])));
    const view = render(<AIReplyProcessing cookieId="fixture-a" />);
    view.rerender(<AIReplyProcessing cookieId="fixture-b" />);
    expect(await screen.findByText('新账号提问')).toBeInTheDocument();
    await act(async () => resolveA(response([{ ...item(1, 'pending'), question_preview: '旧账号提问' }])));
    expect(screen.queryByText('旧账号提问')).not.toBeInTheDocument();
    expect(screen.getByText('新账号提问')).toBeInTheDocument();
  });

  it('keeps refresh errors visible instead of claiming there are no pending replies', async () => {
    vi.mocked(getAIReplyProcessing).mockRejectedValue(new Error('暂时无法读取'));
    render(<AIReplyProcessing cookieId="fixture-a" />);
    expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法读取');
    expect(screen.queryByText(/没有需要关注/)).not.toBeInTheDocument();
  });

  it('does not fetch when no account is selected', () => {
    render(<AIReplyProcessing cookieId="" />);
    expect(getAIReplyProcessing).not.toHaveBeenCalled();
  });

  it('shows an unknown state without inventing a successful result', async () => {
    vi.mocked(getAIReplyProcessing).mockResolvedValue(response([item(1, 'unrecognized_state')]));
    render(<AIReplyProcessing cookieId="fixture-a" />);
    expect(await screen.findByText('状态待核对')).toBeInTheDocument();
    expect(screen.queryByText('平台已确认')).not.toBeInTheDocument();
  });

  it('separates exhausted generation from a platform rejection', async () => {
    vi.mocked(getAIReplyProcessing).mockResolvedValue(response([
      { ...item(1, 'failed', 'generation_failed'), stage: 'retry_exhausted', attempts: 3 },
    ]));
    render(<AIReplyProcessing cookieId="fixture-a" />);
    expect(await screen.findByText('需要核对')).toBeInTheDocument();
    expect(screen.queryByText('平台拒绝')).not.toBeInTheDocument();
    expect(screen.getByText(/自动尝试已达到上限/)).toBeInTheDocument();
  });
});
