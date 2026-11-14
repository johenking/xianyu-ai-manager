// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { AIFaqEntry } from '../services/api';
import { copyAIFaqEntries, getAccountDetails, getAIFaqEntries, importAIFaqEntriesFrom } from '../services/api';
import FaqTransferModal from './FaqTransferModal';
import ToastViewport, { clearToasts } from './ui/Toast';
import ConfirmDialogHost, { clearConfirmDialogs } from './ui/ConfirmDialog';

vi.mock('../services/api', () => ({
  getAccountDetails: vi.fn(),
  getAIFaqEntries: vi.fn(),
  copyAIFaqEntries: vi.fn(),
  importAIFaqEntriesFrom: vi.fn(),
}));

const answered: AIFaqEntry = {
  id: 11, cookie_id: 'account-1', item_id: '', question: '这个怎么用', phrasings: ['这个怎么用啊'], intent: 'tech',
  answers: { '*': '按聊天记录里的步骤操作就可以了' }, status: 'draft', source: 'mined',
  evidence: { question_count: 12, answer_count: 3, chat_count: 9 }, hit_count: 0,
};
const unanswered: AIFaqEntry = {
  id: 12, cookie_id: 'account-1', item_id: '', question: '还有额度吗', phrasings: [], intent: 'availability',
  answers: {}, status: 'draft', source: 'mined', evidence: { question_count: 5, answer_count: 0, chat_count: 5 }, hit_count: 0,
};
const sourceEntries: AIFaqEntry[] = [
  { ...answered, id: 21, cookie_id: 'account-2', question: '什么时候发货', answers: { '*': '已收到付款，系统会自动发货' }, status: 'published' },
  { ...unanswered, id: 22, cookie_id: 'account-2', question: '在吗' },
];

const renderModal = (props: Partial<React.ComponentProps<typeof FaqTransferModal>> = {}) => render(
  <>
    <ToastViewport />
    <ConfirmDialogHost />
    <FaqTransferModal cookieId="account-1" selectedEntries={[answered]} onClose={() => undefined} {...props} />
  </>
);

describe('FaqTransferModal', () => {
  beforeEach(() => {
    vi.mocked(getAccountDetails).mockResolvedValue([
      { id: 'account-1', remark: '陈潇轩很专业', enabled: true },
      { id: 'account-2', remark: '寻艺服务', enabled: true },
      { id: 'account-3', nickname: '强子', enabled: false },
    ] as any);
    vi.mocked(getAIFaqEntries).mockResolvedValue({ cookie_id: 'account-2', status: '', entries: sourceEntries, total: 2 });
    vi.mocked(copyAIFaqEntries).mockResolvedValue({
      message: '已复制为草稿 1 条，目标已有同题条目 1 条未覆盖', copied: 1, skipped: 1, published: 0, source_missing: 0,
      targets: { 'account-2': { copied: 1, skipped: 0 }, 'account-3': { copied: 0, skipped: 1 } },
    } as any);
    vi.mocked(importAIFaqEntriesFrom).mockResolvedValue({
      message: '已导入为草稿 1 条', copied: 1, skipped: 0, published: 0, source_missing: 0, targets: { 'account-1': { copied: 1, skipped: 0 } },
    } as any);
  });

  afterEach(() => {
    clearConfirmDialogs();
    clearToasts();
    cleanup();
    vi.clearAllMocks();
  });

  it('lists only other accounts as targets and keeps the copy button disabled until one is chosen', async () => {
    renderModal();

    expect(await screen.findByRole('checkbox', { name: '目标账号 寻艺服务' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: '目标账号 强子' })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: '目标账号 陈潇轩很专业' })).toBeNull();
    expect(screen.getByText(/当前账号 · 陈潇轩很专业/)).toBeInTheDocument();
    const button = screen.getByRole('button', { name: '复制到 0 个账号' });
    expect(button).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: '目标账号 寻艺服务' }));
    expect(screen.getByRole('button', { name: '复制到 1 个账号' })).toBeEnabled();
  });

  it('copies selected entries to the chosen accounts and reports per-target skipped counts', async () => {
    const onDone = vi.fn();
    renderModal({ onDone });

    fireEvent.click(await screen.findByRole('checkbox', { name: '目标账号 寻艺服务' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '目标账号 强子' }));
    fireEvent.click(screen.getByRole('button', { name: '复制到 2 个账号' }));

    await waitFor(() => expect(copyAIFaqEntries).toHaveBeenCalledWith('account-1', {
      entry_ids: [11], target_cookie_ids: ['account-2', 'account-3'], publish: false,
    }));
    expect(await screen.findByText('寻艺服务：复制 1 条')).toBeInTheDocument();
    expect(screen.getByText('强子：复制 0 条，跳过 1 条（目标已有同题条目，未覆盖）')).toBeInTheDocument();
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('publish-after-copy needs a confirmation and is impossible when a selected entry has no answer', async () => {
    const { unmount } = renderModal({ selectedEntries: [answered, unanswered] });
    await screen.findByRole('checkbox', { name: '目标账号 寻艺服务' });
    expect(screen.getByRole('checkbox', { name: '复制后直接发布' })).toBeDisabled();
    expect(screen.getByText('已选条目里有 1 条答案为空，先补答案才能直接发布')).toBeInTheDocument();
    unmount();

    renderModal({ selectedEntries: [answered] });
    fireEvent.click(await screen.findByRole('checkbox', { name: '目标账号 寻艺服务' }));
    const publishBox = screen.getByRole('checkbox', { name: '复制后直接发布' });
    expect(publishBox).toBeEnabled();
    fireEvent.click(publishBox);
    fireEvent.click(screen.getByRole('button', { name: '复制并发布到 1 个账号' }));
    const dialog = await screen.findByRole('alertdialog', { name: '复制并直接发布' });
    fireEvent.click(within(dialog).getByRole('button', { name: '复制并发布' }));
    await waitFor(() => expect(copyAIFaqEntries).toHaveBeenCalledWith('account-1', {
      entry_ids: [11], target_cookie_ids: ['account-2'], publish: true,
    }));
  });

  it('import tab loads the source account entries and imports the ticked ones into the current account', async () => {
    const onDone = vi.fn();
    renderModal({ initialTab: 'import', onDone });

    fireEvent.click(await screen.findByRole('radio', { name: '来源账号 寻艺服务' }));
    await waitFor(() => expect(getAIFaqEntries).toHaveBeenCalledWith('account-2', ''));
    expect(await screen.findByRole('checkbox', { name: '导入条目 什么时候发货' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '导入 0 条' })).toBeDisabled();

    fireEvent.click(screen.getByRole('checkbox', { name: '导入条目 什么时候发货' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '导入条目 在吗' }));
    expect(screen.getByRole('checkbox', { name: '导入后直接发布' })).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: '导入条目 在吗' }));
    expect(screen.getByRole('checkbox', { name: '导入后直接发布' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '导入 1 条' }));

    await waitFor(() => expect(importAIFaqEntriesFrom).toHaveBeenCalledWith('account-1', {
      source_cookie_id: 'account-2', entry_ids: [21], publish: false,
    }));
    expect(await screen.findAllByText('已导入为草稿 1 条')).not.toHaveLength(0); // 内联提示 + Toast 各一条
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('keeps the modal open and shows the error when the backend refuses', async () => {
    vi.mocked(copyAIFaqEntries).mockRejectedValueOnce(new Error('无权限访问该Cookie'));
    const onDone = vi.fn();
    renderModal({ onDone });

    fireEvent.click(await screen.findByRole('checkbox', { name: '目标账号 寻艺服务' }));
    fireEvent.click(screen.getByRole('button', { name: '复制到 1 个账号' }));

    expect(await screen.findAllByText('无权限访问该Cookie')).not.toHaveLength(0);
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: 'FAQ 搬运' })).toBeInTheDocument();
  });
});
