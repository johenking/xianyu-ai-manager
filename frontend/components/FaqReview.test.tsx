// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { AIFaqEntry } from '../services/api';
import { batchAIFaqEntries, getAccountDetails, getAIFaqEntries, publishAIFaqEntry, rejectAIFaqEntry, updateAIFaqEntry } from '../services/api';
import FaqReview, { hasNonEmptyAnswer } from './FaqReview';
import ConfirmDialogHost, { clearConfirmDialogs } from './ui/ConfirmDialog';

vi.mock('../services/api', () => ({
  getAIFaqEntries: vi.fn(),
  importAIFaqEntries: vi.fn(),
  updateAIFaqEntry: vi.fn(),
  publishAIFaqEntry: vi.fn(),
  rejectAIFaqEntry: vi.fn(),
  // 任务书 9：批量与搬运（既有 7 条用例不碰这些）
  batchAIFaqEntries: vi.fn(),
  copyAIFaqEntries: vi.fn(),
  importAIFaqEntriesFrom: vi.fn(),
  getAccountDetails: vi.fn(),
}));

const usageEntry: AIFaqEntry = {
  id: 11,
  cookie_id: 'account-1',
  item_id: '',
  question: '这个怎么用',
  phrasings: ['这个怎么用啊', '请问这个怎么用'],
  intent: 'tech',
  answers: { presale: '拍下后系统自动发货，按步骤操作即可', shipped_in_use: '打开发货消息里的链接激活即可', '*': '按聊天记录里的步骤操作就可以了' },
  status: 'draft',
  source: 'mined',
  evidence: { question_count: 12, answer_count: 3, chat_count: 9 },
  hit_count: 4,
};

const needsAnswerEntry: AIFaqEntry = {
  id: 12,
  cookie_id: 'account-1',
  item_id: '',
  question: '还有额度吗',
  phrasings: ['还有吗'],
  intent: 'availability',
  answers: {},
  status: 'draft',
  source: 'mined',
  evidence: { question_count: 5, answer_count: 0, chat_count: 5 },
  hit_count: 0,
};

afterEach(cleanup);

describe('FaqReview', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getAIFaqEntries).mockResolvedValue({
      cookie_id: 'account-1',
      status: 'draft',
      entries: [usageEntry, needsAnswerEntry],
      total: 2,
    });
    vi.mocked(updateAIFaqEntry).mockResolvedValue({ message: 'ok' } as never);
    vi.mocked(publishAIFaqEntry).mockResolvedValue({ message: 'ok', status: 'published' } as never);
    vi.mocked(rejectAIFaqEntry).mockResolvedValue({ message: 'ok', status: 'rejected' } as never);
  });

  it('renders draft entries with stage-labelled answers, evidence and hit counts', async () => {
    const onCountChange = vi.fn();
    render(<FaqReview cookieId="account-1" onCountChange={onCountChange} />);

    expect(await screen.findByText('这个怎么用')).toBeInTheDocument();
    expect(getAIFaqEntries).toHaveBeenCalledWith('account-1', 'draft');
    expect(onCountChange).toHaveBeenCalledWith(2);
    expect(screen.getByText('证据 12 问 / 3 答 / 9 会话')).toBeInTheDocument();
    expect(screen.getByText('命中 4')).toBeInTheDocument();
    expect(screen.getByText('售前咨询（未查到本商品订单）：')).toBeInTheDocument();
    expect(screen.getByText('已发货/使用中：')).toBeInTheDocument();
    expect(screen.getByText('通用（所有阶段）：')).toBeInTheDocument();
    expect(screen.getByText('其它问法：这个怎么用啊 ｜ 请问这个怎么用')).toBeInTheDocument();
    expect(screen.getByText('待补答案')).toBeInTheDocument();
    expect(screen.getByText('共 2 条 · 有答案 1 · 待补答案 1')).toBeInTheDocument();
  });

  it('switching the status tab reloads with that status', async () => {
    render(<FaqReview cookieId="account-1" />);
    await screen.findByText('这个怎么用');

    fireEvent.click(screen.getByRole('tab', { name: '已发布' }));
    await waitFor(() => expect(getAIFaqEntries).toHaveBeenLastCalledWith('account-1', 'published'));
  });

  it('saves edited question, phrasings, per-stage answers and intent', async () => {
    render(<FaqReview cookieId="account-1" />);
    await screen.findByText('这个怎么用');

    fireEvent.click(screen.getByRole('button', { name: '编辑 这个怎么用' }));
    fireEvent.change(screen.getByLabelText('规范问法'), { target: { value: '这个如何使用' } });
    fireEvent.change(screen.getByLabelText('其它问法'), { target: { value: '怎么用\n\n如何用 ' } });
    fireEvent.change(screen.getByLabelText('意图'), { target: { value: 'default' } });
    fireEvent.change(screen.getByLabelText('答案：已付款待发货'), { target: { value: '已收到付款，系统会自动发货' } });
    fireEvent.change(screen.getByLabelText('答案：售前咨询（未查到本商品订单）'), { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(updateAIFaqEntry).toHaveBeenCalledWith('account-1', 11, {
      question: '这个如何使用',
      phrasings: ['怎么用', '如何用'],
      answers: {
        shipped_in_use: '打开发货消息里的链接激活即可',
        '*': '按聊天记录里的步骤操作就可以了',
        paid_pending_ship: '已收到付款，系统会自动发货',
      },
      intent: 'default',
    }));
    await waitFor(() => expect(getAIFaqEntries).toHaveBeenCalledTimes(2));
  });

  it('disables publishing when every answer is empty', async () => {
    render(<FaqReview cookieId="account-1" />);
    await screen.findByText('还有额度吗');

    const publishNeeds = screen.getByRole('button', { name: '发布 还有额度吗' });
    const publishUsage = screen.getByRole('button', { name: '发布 这个怎么用' });
    expect(publishNeeds).toBeDisabled();
    expect(publishNeeds).toHaveAttribute('title', '答案为空，不能发布');
    expect(publishUsage).toBeEnabled();
    fireEvent.click(publishNeeds);
    expect(publishAIFaqEntry).not.toHaveBeenCalled();
    expect(hasNonEmptyAnswer({})).toBe(false);
    expect(hasNonEmptyAnswer({ '*': '   ' })).toBe(false);
    expect(hasNonEmptyAnswer({ presale: '有货' })).toBe(true);
  });

  it('publishes an entry with answers and reloads', async () => {
    render(<FaqReview cookieId="account-1" />);
    await screen.findByText('这个怎么用');

    fireEvent.click(screen.getByRole('button', { name: '发布 这个怎么用' }));
    await waitFor(() => expect(publishAIFaqEntry).toHaveBeenCalledWith('account-1', 11));
    expect(await screen.findByText('已发布，运行时立即生效（60 秒内）')).toBeInTheDocument();
    await waitFor(() => expect(getAIFaqEntries).toHaveBeenCalledTimes(2));
  });

  it('rejects an entry and reloads', async () => {
    render(<FaqReview cookieId="account-1" />);
    await screen.findByText('还有额度吗');

    const row = screen.getByTestId('faq-entry-12');
    fireEvent.click(within(row).getByRole('button', { name: '拒绝 还有额度吗' }));
    await waitFor(() => expect(rejectAIFaqEntry).toHaveBeenCalledWith('account-1', 12));
    expect(await screen.findByText('条目已拒绝')).toBeInTheDocument();
    await waitFor(() => expect(getAIFaqEntries).toHaveBeenCalledTimes(2));
  });

  it('shows the load error with a retry button instead of an empty list', async () => {
    vi.mocked(getAIFaqEntries).mockRejectedValueOnce(new Error('网络错误'));
    render(<FaqReview cookieId="account-1" />);

    expect(await screen.findByText('FAQ 条目加载失败')).toBeInTheDocument();
    expect(screen.getByText('网络错误')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('这个怎么用')).toBeInTheDocument();
  });

  // ---- 任务书 9：多选 + 批量 + 搬运入口（只追加，不改上面 7 条）----
  describe('batch toolbar', () => {
    afterEach(() => {
      clearConfirmDialogs();
    });

    it('tracks the selection, offers select-all and keeps batch buttons disabled with nothing selected', async () => {
      render(<FaqReview cookieId="account-1" />);
      await screen.findByText('这个怎么用');

      expect(screen.getByText('已选 0 条')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '批量发布' })).toBeDisabled();
      expect(screen.getByRole('button', { name: '批量拒绝' })).toBeDisabled();
      expect(screen.getByRole('button', { name: '复制到其他账号…' })).toBeDisabled();
      expect(screen.getByRole('button', { name: '从其他账号导入…' })).toBeEnabled();

      fireEvent.click(screen.getByRole('checkbox', { name: '选择 这个怎么用' }));
      expect(screen.getByText('已选 1 条')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '批量发布' })).toBeEnabled();
      fireEvent.click(screen.getByRole('checkbox', { name: '全选本页' }));
      expect(screen.getByText('已选 2 条')).toBeInTheDocument();
      expect(screen.getByRole('checkbox', { name: '选择 还有额度吗' })).toBeChecked();
      fireEvent.click(screen.getByRole('checkbox', { name: '全选本页' }));
      expect(screen.getByText('已选 0 条')).toBeInTheDocument();
    });

    it('batch publish asks for confirmation, warns about empty answers, then calls the batch API and reloads', async () => {
      vi.mocked(batchAIFaqEntries).mockResolvedValue({
        message: '已发布 1 条，答案为空跳过 1 条', action: 'publish', updated: 1, skipped_empty_answers: 1, not_found: 0,
      } as never);
      render(<><ConfirmDialogHost /><FaqReview cookieId="account-1" /></>);
      await screen.findByText('这个怎么用');

      fireEvent.click(screen.getByRole('checkbox', { name: '全选本页' }));
      fireEvent.click(screen.getByRole('button', { name: '批量发布' }));
      const dialog = await screen.findByRole('alertdialog', { name: '批量发布' });
      expect(within(dialog).getByText(/其中 1 条答案为空会自动跳过/)).toBeInTheDocument();
      fireEvent.click(within(dialog).getByRole('button', { name: '发布' }));

      await waitFor(() => expect(batchAIFaqEntries).toHaveBeenCalledWith('account-1', {
        entry_ids: [11, 12], action: 'publish', value: undefined,
      }));
      expect(await screen.findByText('已发布 1 条，答案为空跳过 1 条')).toBeInTheDocument();
      await waitFor(() => expect(getAIFaqEntries).toHaveBeenCalledTimes(2));
      expect(publishAIFaqEntry).not.toHaveBeenCalled();
    });

    it('batch fill of the fallback answer sends set_answer_star with the typed text', async () => {
      vi.mocked(batchAIFaqEntries).mockResolvedValue({
        message: '已为 1 条补上通用答案', action: 'set_answer_star', updated: 1, not_found: 0,
      } as never);
      render(<FaqReview cookieId="account-1" />);
      await screen.findByText('还有额度吗');

      fireEvent.click(screen.getByRole('checkbox', { name: '选择 还有额度吗' }));
      fireEvent.click(screen.getByRole('button', { name: '批量补通用答案' }));
      fireEvent.click(screen.getByRole('button', { name: '应用到已选 1 条' }));
      expect(await screen.findByText('通用答案不能为空')).toBeInTheDocument();
      expect(batchAIFaqEntries).not.toHaveBeenCalled();

      fireEvent.change(screen.getByLabelText('通用答案'), { target: { value: '  目前还有额度，可以直接拍  ' } });
      fireEvent.click(screen.getByRole('button', { name: '应用到已选 1 条' }));
      await waitFor(() => expect(batchAIFaqEntries).toHaveBeenCalledWith('account-1', {
        entry_ids: [12], action: 'set_answer_star', value: '目前还有额度，可以直接拍',
      }));
      expect(await screen.findByText('已为 1 条补上通用答案')).toBeInTheDocument();
      await waitFor(() => expect(getAIFaqEntries).toHaveBeenCalledTimes(2));
    });

    it('opens the transfer modal from the toolbar with the selected entries', async () => {
      vi.mocked(getAccountDetails).mockResolvedValue([] as never);
      render(<FaqReview cookieId="account-1" />);
      await screen.findByText('这个怎么用');

      fireEvent.click(screen.getByRole('checkbox', { name: '选择 这个怎么用' }));
      fireEvent.click(screen.getByRole('button', { name: '复制到其他账号…' }));
      expect(await screen.findByRole('heading', { name: 'FAQ 搬运' })).toBeInTheDocument();
      expect(screen.getByText(/已选 1 条问答/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: '关闭' }));
      await waitFor(() => expect(screen.queryByRole('heading', { name: 'FAQ 搬运' })).toBeNull());
    });
  });
});
