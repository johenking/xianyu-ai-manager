// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAccountDetails, getAIReplyProcessing, getCards, getDefaultReplies, getReplyRules, getShippingRules } from '../services/api';
import Keywords from './Keywords';

vi.mock('../services/api', () => ({
  getAccountDetails: vi.fn(), getReplyRules: vi.fn(), getShippingRules: vi.fn(), getCards: vi.fn(),
  getDefaultReplies: vi.fn(), getDefaultReply: vi.fn(), getAIReplyProcessing: vi.fn(),
  updateReplyRule: vi.fn(), deleteReplyRule: vi.fn(), updateShippingRule: vi.fn(), deleteShippingRule: vi.fn(),
  updateDefaultReply: vi.fn(), deleteDefaultReply: vi.fn(), clearDefaultReplyRecords: vi.fn(),
}));
afterEach(cleanup);

describe('关键词管理的回复处理入口', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(getAccountDetails).mockResolvedValue([
      { id: 'fixture-a', nickname: '合成账号甲', enabled: true, auto_confirm: false },
      { id: 'fixture-b', nickname: '合成账号乙', enabled: true, auto_confirm: false },
    ]);
    vi.mocked(getReplyRules).mockResolvedValue([]);
    vi.mocked(getShippingRules).mockResolvedValue([]);
    vi.mocked(getCards).mockResolvedValue([]);
    vi.mocked(getDefaultReplies).mockResolvedValue({});
    vi.mocked(getAIReplyProcessing).mockResolvedValue({ enabled: true, ai_enabled: true, items: [], observed_at: 1789488000 });
  });

  it('仅打开回复处理页签才读取记录，并保留账号选择', async () => {
    render(<Keywords />);
    await screen.findByText('暂无关键词');
    expect(getAIReplyProcessing).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '回复处理' }));
    expect(await screen.findByText('回复处理情况')).toBeInTheDocument();
    await waitFor(() => expect(getAIReplyProcessing).toHaveBeenCalledWith('fixture-a', 30));
    expect(screen.queryByRole('button', { name: '编辑默认回复' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '添加关键词' })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'fixture-b' } });
    await waitFor(() => expect(getAIReplyProcessing).toHaveBeenLastCalledWith('fixture-b', 30));
  });

  it('切回原页签仍提供原关键词编辑入口', async () => {
    render(<Keywords />);
    await screen.findByText('暂无关键词');
    fireEvent.click(screen.getByRole('button', { name: '回复处理' }));
    await screen.findByText('回复处理情况');
    fireEvent.click(screen.getByRole('button', { name: /关键词回复/ }));
    expect(await screen.findByRole('button', { name: '添加关键词' })).toBeInTheDocument();
    expect(screen.queryByText('回复处理情况')).not.toBeInTheDocument();
  });
});
