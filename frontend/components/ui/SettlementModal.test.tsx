// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React, { useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ConfirmDialogHost, { clearConfirmDialogs, confirmDialog } from './ConfirmDialog';
import SettlementModal from './SettlementModal';

type MutableVisualViewport = EventTarget & {
  width: number;
  height: number;
  offsetLeft: number;
  offsetTop: number;
  pageLeft: number;
  pageTop: number;
  scale: number;
};

const makeVisualViewport = (overrides: Partial<MutableVisualViewport> = {}): MutableVisualViewport => {
  const viewport = new EventTarget() as MutableVisualViewport;
  Object.assign(viewport, {
    width: 390,
    height: 700,
    offsetLeft: 0,
    offsetTop: 0,
    pageLeft: 0,
    pageTop: 0,
    scale: 1,
    ...overrides,
  });
  return viewport;
};

const setVisualViewport = (value: MutableVisualViewport | undefined) => {
  Object.defineProperty(window, 'visualViewport', {
    configurable: true,
    value,
  });
};

const nextFrame = async () => {
  await act(async () => {
    await new Promise((resolve) => window.setTimeout(resolve, 24));
  });
};

const visibleRect = {
  x: 0,
  y: 0,
  top: 0,
  left: 0,
  right: 100,
  bottom: 40,
  width: 100,
  height: 40,
  toJSON: () => ({}),
} as DOMRect;

const visibleRectList = {
  0: visibleRect,
  length: 1,
  item: (index: number) => (index === 0 ? visibleRect : null),
} as unknown as DOMRectList;

describe('SettlementModal', () => {
  let originalVisualViewport: PropertyDescriptor | undefined;
  let originalScrollX: PropertyDescriptor | undefined;
  let originalScrollY: PropertyDescriptor | undefined;

  beforeEach(() => {
    originalVisualViewport = Object.getOwnPropertyDescriptor(window, 'visualViewport');
    originalScrollX = Object.getOwnPropertyDescriptor(window, 'scrollX');
    originalScrollY = Object.getOwnPropertyDescriptor(window, 'scrollY');
    // JSDOM 没有布局盒；测试显式提供“可见节点”几何，生产代码仍严格排除无布局节点。
    vi.spyOn(HTMLElement.prototype, 'getClientRects').mockReturnValue(visibleRectList);
  });

  afterEach(() => {
    clearConfirmDialogs();
    cleanup();
    vi.restoreAllMocks();
    if (originalVisualViewport) Object.defineProperty(window, 'visualViewport', originalVisualViewport);
    else delete (window as unknown as { visualViewport?: VisualViewport }).visualViewport;
    if (originalScrollX) Object.defineProperty(window, 'scrollX', originalScrollX);
    else delete (window as unknown as { scrollX?: number }).scrollX;
    if (originalScrollY) Object.defineProperty(window, 'scrollY', originalScrollY);
    else delete (window as unknown as { scrollY?: number }).scrollY;
    document.body.replaceChildren();
    document.body.removeAttribute('style');
    document.documentElement.style.overflow = '';
    document.documentElement.style.scrollBehavior = '';
  });

  it('keeps focus and a middle caret stable while controlled input rerenders create new close callbacks', async () => {
    const onClose = vi.fn();

    const TypingHarness: React.FC = () => {
      const [value, setValue] = useState('1234');
      return (
        <SettlementModal title="输入核对" onClose={() => onClose()}>
          <input aria-label="核对金额" value={value} onChange={(event) => setValue(event.target.value)} />
        </SettlementModal>
      );
    };

    render(<TypingHarness />);
    const input = screen.getByLabelText('核对金额') as HTMLInputElement;
    input.focus();
    input.setSelectionRange(2, 2);

    fireEvent.change(input, {
      target: { value: '12X34', selectionStart: 3, selectionEnd: 3 },
    });
    await nextFrame();

    expect(document.activeElement).toBe(input);
    expect(input).toHaveValue('12X34');
    expect(input.selectionStart).toBe(3);

    fireEvent.change(input, {
      target: { value: '12XY34', selectionStart: 4, selectionEnd: 4 },
    });
    await nextFrame();

    expect(document.activeElement).toBe(input);
    expect(input.selectionStart).toBe(4);
    expect(onClose).not.toHaveBeenCalled();
  });

  it('uses the latest close guard without refocusing when callback identity changes', async () => {
    const onClose = vi.fn();
    const view = (busy: boolean, version: string) => (
      <SettlementModal
        title="最新关闭守卫"
        onClose={() => {
          if (!busy) onClose(version);
        }}
      >
        <input aria-label="保持焦点" defaultValue="abc" />
      </SettlementModal>
    );
    const rendered = render(view(true, 'busy'));
    const input = screen.getByLabelText('保持焦点');
    input.focus();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();

    rendered.rerender(view(false, 'unlocked'));
    await nextFrame();
    expect(document.activeElement).toBe(input);

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledWith('unlocked');
  });

  it('ignores Escape during IME composition and traps Tab among visible interactable controls', () => {
    const onClose = vi.fn();
    render(
      <SettlementModal
        title="键盘边界"
        onClose={onClose}
        footer={<button type="button">页脚操作</button>}
      >
        <button type="button" style={{ display: 'none' }}>隐藏操作</button>
        <div style={{ display: 'none' }}><button type="button">祖先隐藏操作</button></div>
        <input aria-label="可见输入" />
      </SettlementModal>,
    );

    const dialog = screen.getByRole('dialog', { name: '键盘边界' });
    const close = within(dialog).getByRole('button', { name: '关闭弹窗' });
    const footer = within(dialog).getByRole('button', { name: '页脚操作' });
    expect(document.activeElement).toBe(close);

    fireEvent.keyDown(document, { key: 'Escape', isComposing: true });
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(document, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(footer);
    fireEvent.keyDown(document, { key: 'Tab' });
    expect(document.activeElement).toBe(close);
  });

  it('lets only the top-most settlement modal handle Escape', () => {
    const closeLower = vi.fn();
    const closeUpper = vi.fn();
    render(
      <>
        <SettlementModal title="下层弹窗" onClose={closeLower}><button type="button">下层按钮</button></SettlementModal>
        <SettlementModal title="上层弹窗" onClose={closeUpper}><button type="button">上层按钮</button></SettlementModal>
      </>,
    );

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(closeUpper).toHaveBeenCalledTimes(1);
    expect(closeLower).not.toHaveBeenCalled();
  });

  it('keeps global background isolation correct when a lower modal unmounts before the upper modal', () => {
    const Layers: React.FC<{ showLower: boolean }> = ({ showLower }) => (
      <>
        {showLower ? <SettlementModal key="lower" title="下层" onClose={vi.fn()}><button type="button">下层操作</button></SettlementModal> : null}
        <SettlementModal key="upper" title="上层" onClose={vi.fn()}><button type="button">上层操作</button></SettlementModal>
      </>
    );
    const rendered = render(<Layers showLower />);
    const rootContainer = rendered.container;
    const upperDialog = screen.getByRole('dialog', { name: '上层' });
    const upperClose = within(upperDialog).getByRole('button', { name: '关闭弹窗' });
    expect(rootContainer).toHaveAttribute('inert');
    expect(rootContainer).toHaveAttribute('aria-hidden', 'true');
    expect(document.activeElement).toBe(upperClose);

    rendered.rerender(<Layers showLower={false} />);

    expect(rootContainer).toHaveAttribute('inert');
    expect(rootContainer).toHaveAttribute('aria-hidden', 'true');
    expect(document.activeElement).toBe(upperClose);

    rendered.unmount();
    expect(rootContainer).not.toHaveAttribute('inert');
    expect(rootContainer).not.toHaveAttribute('aria-hidden');
  });

  it('locks and restores background state and focus when VisualViewport is unavailable', () => {
    setVisualViewport(undefined);
    const opener = document.createElement('button');
    opener.textContent = '打开结算';
    document.body.appendChild(opener);
    opener.focus();
    document.body.style.position = 'relative';
    document.documentElement.style.overflow = 'clip';
    document.documentElement.style.scrollBehavior = 'smooth';
    Object.defineProperty(window, 'scrollX', { configurable: true, value: 0 });
    Object.defineProperty(window, 'scrollY', { configurable: true, value: 120 });
    const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {
      expect(document.documentElement.style.scrollBehavior).toBe('auto');
    });

    const rendered = render(<SettlementModal title="无 VisualViewport" onClose={vi.fn()}><input /></SettlementModal>);
    const overlay = screen.getByRole('dialog', { name: '无 VisualViewport' });

    expect(overlay.style.getPropertyValue('--settlement-modal-vv-height')).toBe('');
    expect(document.body.style.position).toBe('fixed');
    expect(document.documentElement.style.overflow).toBe('hidden');
    expect(opener).toHaveAttribute('inert');
    expect(opener).toHaveAttribute('aria-hidden', 'true');

    Object.defineProperty(window, 'scrollY', { configurable: true, value: 0 });
    rendered.unmount();

    expect(document.body.style.position).toBe('relative');
    expect(document.documentElement.style.overflow).toBe('clip');
    expect(document.documentElement.style.scrollBehavior).toBe('smooth');
    expect(scrollTo).toHaveBeenCalledWith(0, 120);
    expect(opener).not.toHaveAttribute('inert');
    expect(opener).not.toHaveAttribute('aria-hidden');
    expect(document.activeElement).toBe(opener);
  });

  it('tracks VisualViewport through RAF but keeps the last scale-1 layout during pinch zoom', async () => {
    const viewport = makeVisualViewport({ width: 390, height: 620, offsetTop: 18 });
    setVisualViewport(viewport);
    render(<SettlementModal title="移动视口" onClose={vi.fn()}><input /></SettlementModal>);
    const overlay = screen.getByRole('dialog', { name: '移动视口' });

    await waitFor(() => expect(overlay.style.getPropertyValue('--settlement-modal-vv-height')).toBe('620px'));
    expect(overlay.style.getPropertyValue('--settlement-modal-vv-top')).toBe('18px');

    viewport.height = 430;
    viewport.offsetTop = 24;
    viewport.dispatchEvent(new Event('resize'));
    await waitFor(() => expect(overlay.style.getPropertyValue('--settlement-modal-vv-height')).toBe('430px'));
    expect(overlay.style.getPropertyValue('--settlement-modal-vv-top')).toBe('24px');

    viewport.scale = 1.5;
    viewport.height = 260;
    viewport.offsetTop = 80;
    viewport.dispatchEvent(new Event('resize'));
    await nextFrame();

    expect(overlay.style.getPropertyValue('--settlement-modal-vv-height')).toBe('430px');
    expect(overlay.style.getPropertyValue('--settlement-modal-vv-top')).toBe('24px');
  });

  it('scrolls only modal content by a bounded amount when the focused input is covered', async () => {
    const viewport = makeVisualViewport({ height: 420 });
    setVisualViewport(viewport);
    const windowScroll = vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
    render(<SettlementModal title="键盘遮挡" onClose={vi.fn()}><input aria-label="底部输入" /></SettlementModal>);

    const body = document.querySelector<HTMLElement>('.settlement-modal-body');
    const input = screen.getByLabelText('底部输入');
    expect(body).not.toBeNull();
    if (!body) return;

    Object.defineProperty(body, 'scrollHeight', { configurable: true, value: 900 });
    Object.defineProperty(body, 'clientHeight', { configurable: true, value: 200 });
    body.scrollTop = 100;
    vi.spyOn(body, 'getBoundingClientRect').mockReturnValue({
      x: 0, y: 100, top: 100, left: 0, right: 380, bottom: 300, width: 380, height: 200, toJSON: () => ({}),
    } as DOMRect);
    vi.spyOn(input, 'getBoundingClientRect').mockReturnValue({
      x: 20, y: 278, top: 278, left: 20, right: 300, bottom: 330, width: 280, height: 52, toJSON: () => ({}),
    } as DOMRect);

    input.focus();
    viewport.dispatchEvent(new Event('resize'));
    await waitFor(() => expect(body.scrollTop).toBe(142));
    expect(windowScroll).not.toHaveBeenCalled();
  });

  it('keeps the settlement modal underneath ConfirmDialog and restores its last focus afterward', async () => {
    const onClose = vi.fn();
    render(
      <>
        <SettlementModal title="结算详情" onClose={onClose}>
          <input aria-label="结算备注" />
        </SettlementModal>
        <ConfirmDialogHost />
      </>,
    );

    const input = screen.getByLabelText('结算备注');
    const inputFocus = vi.spyOn(input, 'focus');
    input.focus();
    inputFocus.mockClear();
    let result: Promise<boolean>;
    act(() => {
      result = confirmDialog({ title: '确认冻结账单', confirmText: '冻结' });
    });

    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
    const cancel = screen.getByRole('button', { name: '取消' });
    const confirm = screen.getByRole('button', { name: '冻结' });
    expect(document.activeElement).toBe(cancel);

    fireEvent.keyDown(document, { key: 'Escape', isComposing: true });
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(document, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(confirm);
    fireEvent.keyDown(document, { key: 'Tab' });
    expect(document.activeElement).toBe(cancel);

    fireEvent.keyDown(document, { key: 'Escape' });
    await expect(result!).resolves.toBe(false);
    expect(onClose).not.toHaveBeenCalled();
    await waitFor(() => expect(document.activeElement).toBe(input));
    expect(inputFocus).toHaveBeenCalledWith({ preventScroll: true });

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
