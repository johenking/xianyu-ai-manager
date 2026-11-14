import React, { useEffect, useId, useLayoutEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';

import './SettlementModal.css';

export interface SettlementModalProps {
  title: string;
  subtitle?: string;
  onClose: () => void;
  children: React.ReactNode;
  footer?: React.ReactNode;
  maxWidth?: string;
}

type BackgroundSnapshot = {
  element: HTMLElement;
  hadInert: boolean;
  ariaHidden: string | null;
  pointerEvents: string;
  pointerEventsPriority: string;
};

type ScrollLockSnapshot = {
  x: number;
  y: number;
  bodyPosition: string;
  bodyTop: string;
  bodyLeft: string;
  bodyRight: string;
  bodyWidth: string;
  bodyOverflow: string;
  htmlOverflow: string;
};

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'area[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  'iframe',
  'object',
  'embed',
  '[contenteditable="true"]',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

const TEXT_ENTRY_SELECTOR = [
  'input:not([type="hidden"]):not([type="button"]):not([type="submit"]):not([type="reset"]):not([type="checkbox"]):not([type="radio"])',
  'textarea',
  'select',
  '[contenteditable="true"]',
].join(',');

const settlementModalStack: HTMLElement[] = [];
let scrollLockDepth = 0;
let scrollLockSnapshot: ScrollLockSnapshot | null = null;
let backgroundIsolationDepth = 0;
let backgroundIsolationObserver: MutationObserver | null = null;
const backgroundSnapshots = new Map<HTMLElement, BackgroundSnapshot>();

const safeFocus = (element: HTMLElement | null) => {
  if (!element?.isConnected) return;
  try {
    element.focus({ preventScroll: true });
  } catch {
    element.focus();
  }
};

const isFocusable = (element: HTMLElement): boolean => {
  if (!element.isConnected || element.tabIndex < 0) return false;
  if (element.matches(':disabled') || element.getAttribute('aria-disabled') === 'true') return false;
  if (element.closest('[hidden], [aria-hidden="true"], [inert]')) return false;
  if (element.getClientRects().length === 0) return false;

  let current: HTMLElement | null = element;
  while (current) {
    const style = window.getComputedStyle(current);
    if (
      style.display === 'none'
      || style.visibility === 'hidden'
      || style.visibility === 'collapse'
      || style.pointerEvents === 'none'
    ) return false;
    current = current.parentElement;
  }
  return true;
};

const focusableElements = (panel: HTMLElement): HTMLElement[] =>
  Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(isFocusable);

const connectedSettlementModals = (): HTMLElement[] => {
  const connected = settlementModalStack.filter((element) => element.isConnected);
  if (connected.length !== settlementModalStack.length) {
    settlementModalStack.splice(0, settlementModalStack.length, ...connected);
  }
  return connected;
};

const syncSettlementModalLayers = () => {
  const connected = connectedSettlementModals();
  const top = connected[connected.length - 1] || null;

  connected.forEach((element) => {
    const suspended = element !== top;
    if (suspended) {
      element.dataset.settlementModalSuspended = 'true';
      element.setAttribute('inert', '');
      element.setAttribute('aria-hidden', 'true');
      element.style.pointerEvents = 'none';
      return;
    }

    if (element.dataset.settlementModalSuspended === 'true') {
      delete element.dataset.settlementModalSuspended;
      element.removeAttribute('inert');
      element.removeAttribute('aria-hidden');
      element.style.removeProperty('pointer-events');
    }
  });
};

const isTopMostSettlementModal = (element: HTMLElement | null): boolean => {
  if (!element?.isConnected) return false;
  const connected = connectedSettlementModals();
  return connected[connected.length - 1] === element;
};

const blockingConfirmDialog = (): HTMLElement | null => {
  const dialogs = Array.from(document.querySelectorAll<HTMLElement>('[role="alertdialog"][aria-modal="true"]'));
  return dialogs[dialogs.length - 1] || null;
};

const hasBlockingConfirmDialog = (): boolean => Boolean(blockingConfirmDialog());

const nodeContainsBlockingConfirmDialog = (node: Node): boolean => {
  if (!(node instanceof Element)) return false;
  if (node.matches('[role="alertdialog"][aria-modal="true"]')) return true;
  return Boolean(node.querySelector('[role="alertdialog"][aria-modal="true"]'));
};

const acquireScrollLock = () => {
  scrollLockDepth += 1;
  if (scrollLockDepth > 1) return;

  const { body, documentElement } = document;
  scrollLockSnapshot = {
    x: window.scrollX,
    y: window.scrollY,
    bodyPosition: body.style.position,
    bodyTop: body.style.top,
    bodyLeft: body.style.left,
    bodyRight: body.style.right,
    bodyWidth: body.style.width,
    bodyOverflow: body.style.overflow,
    htmlOverflow: documentElement.style.overflow,
  };

  body.style.position = 'fixed';
  body.style.top = `${-scrollLockSnapshot.y}px`;
  body.style.left = `${-scrollLockSnapshot.x}px`;
  body.style.right = '0';
  body.style.width = '100%';
  body.style.overflow = 'hidden';
  documentElement.style.overflow = 'hidden';
};

const releaseScrollLock = () => {
  if (scrollLockDepth === 0) return;
  scrollLockDepth -= 1;
  if (scrollLockDepth > 0 || !scrollLockSnapshot) return;

  const snapshot = scrollLockSnapshot;
  scrollLockSnapshot = null;
  const { body, documentElement } = document;
  body.style.position = snapshot.bodyPosition;
  body.style.top = snapshot.bodyTop;
  body.style.left = snapshot.bodyLeft;
  body.style.right = snapshot.bodyRight;
  body.style.width = snapshot.bodyWidth;
  body.style.overflow = snapshot.bodyOverflow;
  documentElement.style.overflow = snapshot.htmlOverflow;

  // fixed-body 锁滚动在部分 iOS 版本会把页面视觉位置归零，只在确实变化时恢复一次。
  if (window.scrollX !== snapshot.x || window.scrollY !== snapshot.y) {
    const previousScrollBehavior = documentElement.style.getPropertyValue('scroll-behavior');
    const previousScrollBehaviorPriority = documentElement.style.getPropertyPriority('scroll-behavior');
    documentElement.style.setProperty('scroll-behavior', 'auto', 'important');
    try {
      window.scrollTo(snapshot.x, snapshot.y);
    } finally {
      if (previousScrollBehavior) {
        documentElement.style.setProperty('scroll-behavior', previousScrollBehavior, previousScrollBehaviorPriority);
      } else {
        documentElement.style.removeProperty('scroll-behavior');
      }
    }
  }
};

const requestFrame = (callback: FrameRequestCallback): number => {
  if (typeof window.requestAnimationFrame === 'function') return window.requestAnimationFrame(callback);
  return window.setTimeout(() => callback(performance.now()), 16);
};

const cancelFrame = (handle: number) => {
  if (typeof window.cancelAnimationFrame === 'function') window.cancelAnimationFrame(handle);
  else window.clearTimeout(handle);
};

const shouldLeaveBodyChildInteractive = (element: HTMLElement): boolean => {
  if (element.hasAttribute('data-settlement-modal-overlay')) return true;
  return element.matches('[role="alertdialog"][aria-modal="true"]');
};

const isolateBodyChild = (element: HTMLElement) => {
  if (shouldLeaveBodyChildInteractive(element)) return;
  if (!backgroundSnapshots.has(element)) {
    backgroundSnapshots.set(element, {
      element,
      hadInert: element.hasAttribute('inert'),
      ariaHidden: element.getAttribute('aria-hidden'),
      pointerEvents: element.style.getPropertyValue('pointer-events'),
      pointerEventsPriority: element.style.getPropertyPriority('pointer-events'),
    });
  }
  element.setAttribute('inert', '');
  element.setAttribute('aria-hidden', 'true');
  element.style.setProperty('pointer-events', 'none', 'important');
};

const acquireBackgroundIsolation = () => {
  backgroundIsolationDepth += 1;
  if (backgroundIsolationDepth > 1) return;

  Array.from(document.body.children).forEach((child) => {
    if (child instanceof HTMLElement) isolateBodyChild(child);
  });

  backgroundIsolationObserver = new MutationObserver((records) => {
    records.forEach((record) => {
      record.addedNodes.forEach((node) => {
        if (node instanceof HTMLElement && node.parentElement === document.body) isolateBodyChild(node);
      });
    });
  });
  backgroundIsolationObserver.observe(document.body, { childList: true });
};

const releaseBackgroundIsolation = () => {
  if (backgroundIsolationDepth === 0) return;
  backgroundIsolationDepth -= 1;
  if (backgroundIsolationDepth > 0) return;

  backgroundIsolationObserver?.disconnect();
  backgroundIsolationObserver = null;
  backgroundSnapshots.forEach(({ element, hadInert, ariaHidden, pointerEvents, pointerEventsPriority }) => {
    if (hadInert) element.setAttribute('inert', '');
    else element.removeAttribute('inert');
    if (ariaHidden == null) element.removeAttribute('aria-hidden');
    else element.setAttribute('aria-hidden', ariaHidden);
    if (pointerEvents) element.style.setProperty('pointer-events', pointerEvents, pointerEventsPriority);
    else element.style.removeProperty('pointer-events');
  });
  backgroundSnapshots.clear();
};

export const SettlementModal: React.FC<SettlementModalProps> = ({
  title,
  subtitle,
  onClose,
  children,
  footer,
  maxWidth = 'max-w-4xl',
}) => {
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const titleRef = useRef<HTMLHeadingElement | null>(null);
  const onCloseRef = useRef(onClose);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const lastFocusedInsideRef = useRef<HTMLElement | null>(null);
  const titleId = useId();
  const subtitleId = useId();

  // 只更新 callback ref，不把函数 identity 带进 modal 的挂载/清理生命周期。
  useLayoutEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useLayoutEffect(() => {
    const overlay = overlayRef.current;
    const panel = panelRef.current;
    if (!overlay || !panel) return undefined;

    previousFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    settlementModalStack.push(overlay);
    syncSettlementModalLayers();
    acquireScrollLock();
    acquireBackgroundIsolation();

    const initialFocus = closeButtonRef.current || titleRef.current;
    lastFocusedInsideRef.current = initialFocus;
    if (!hasBlockingConfirmDialog()) safeFocus(initialFocus);

    const restoreInsideFocus = () => {
      const lastFocused = lastFocusedInsideRef.current;
      safeFocus(lastFocused && isFocusable(lastFocused) ? lastFocused : closeButtonRef.current || titleRef.current);
    };

    const handleFocusIn = (event: FocusEvent) => {
      const target = event.target instanceof HTMLElement ? event.target : null;
      if (!target) return;

      const confirmDialog = blockingConfirmDialog();
      if (confirmDialog) {
        // React 可能在 MutationObserver 回调前完成“插入确认框 → 聚焦 → 移除确认框”。
        // focusin 是更直接的证据：只要焦点真实进入过上层，就记住需要在其消失后恢复下层焦点。
        blockingConfirmWasPresent = true;
        if (confirmDialog.contains(target)) return;
      }
      if (overlay.contains(target)) {
        lastFocusedInsideRef.current = target;
        return;
      }
      if (!isTopMostSettlementModal(overlay) || confirmDialog) return;
      restoreInsideFocus();
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (!isTopMostSettlementModal(overlay)) return;

      const confirmDialog = blockingConfirmDialog();
      if (confirmDialog) {
        // ConfirmDialog 位于本弹窗上层；补足其焦点圈，但 Escape 仍交给上层自己的关闭逻辑。
        if (event.key === 'Escape' && (event.isComposing || event.keyCode === 229)) {
          event.stopImmediatePropagation();
          return;
        }
        if (event.key !== 'Tab') return;
        const confirmFocusable = focusableElements(confirmDialog);
        if (!confirmFocusable.length) return;
        const first = confirmFocusable[0];
        const last = confirmFocusable[confirmFocusable.length - 1];
        const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        if (!active || !confirmDialog.contains(active)) {
          event.preventDefault();
          safeFocus(event.shiftKey ? last : first);
        } else if (event.shiftKey && active === first) {
          event.preventDefault();
          safeFocus(last);
        } else if (!event.shiftKey && active === last) {
          event.preventDefault();
          safeFocus(first);
        }
        return;
      }

      if (event.key === 'Escape') {
        if (event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        event.stopPropagation();
        onCloseRef.current();
        return;
      }

      if (event.key !== 'Tab') return;
      const focusable = focusableElements(panel);
      if (!focusable.length) {
        event.preventDefault();
        safeFocus(closeButtonRef.current || titleRef.current);
        return;
      }

      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      if (!active || !panel.contains(active)) {
        event.preventDefault();
        safeFocus(event.shiftKey ? last : first);
      } else if (event.shiftKey && active === first) {
        event.preventDefault();
        safeFocus(last);
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        safeFocus(first);
      }
    };

    let blockingConfirmWasPresent = hasBlockingConfirmDialog();
    const layerObserver = new MutationObserver((records) => {
      const blockingConfirmIsPresent = hasBlockingConfirmDialog();
      const removedBlockingConfirm = records.some((record) =>
        Array.from(record.removedNodes).some(nodeContainsBlockingConfirmDialog),
      );
      if (
        (blockingConfirmWasPresent || removedBlockingConfirm)
        && !blockingConfirmIsPresent
        && isTopMostSettlementModal(overlay)
        && (!(document.activeElement instanceof HTMLElement) || !overlay.contains(document.activeElement))
      ) {
        restoreInsideFocus();
      }
      blockingConfirmWasPresent = blockingConfirmIsPresent;
    });
    layerObserver.observe(document.body, { childList: true });

    document.addEventListener('focusin', handleFocusIn, true);
    document.addEventListener('keydown', handleKeyDown, true);

    return () => {
      document.removeEventListener('focusin', handleFocusIn, true);
      document.removeEventListener('keydown', handleKeyDown, true);
      layerObserver.disconnect();
      releaseBackgroundIsolation();

      const stackIndex = settlementModalStack.lastIndexOf(overlay);
      if (stackIndex >= 0) settlementModalStack.splice(stackIndex, 1);
      syncSettlementModalLayers();
      releaseScrollLock();

      if (!hasBlockingConfirmDialog()) {
        const remainingTop = connectedSettlementModals().at(-1) || null;
        if (!remainingTop || (previousFocusRef.current && remainingTop.contains(previousFocusRef.current))) {
          safeFocus(previousFocusRef.current);
        }
      }
    };
  }, []);

  useEffect(() => {
    const overlay = overlayRef.current;
    const body = bodyRef.current;
    if (!overlay || !body) return undefined;

    let frame = 0;

    const ensureFocusedInputVisible = () => {
      if (!isTopMostSettlementModal(overlay) || hasBlockingConfirmDialog()) return;
      const viewport = window.visualViewport;
      if (viewport && Math.abs(viewport.scale - 1) > 0.01) return;

      const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      if (!active || !body.contains(active) || !active.matches(TEXT_ENTRY_SELECTOR)) return;

      const bodyRect = body.getBoundingClientRect();
      const activeRect = active.getBoundingClientRect();
      const margin = 12;
      let delta = 0;
      if (activeRect.bottom > bodyRect.bottom - margin) {
        delta = activeRect.bottom - (bodyRect.bottom - margin);
      } else if (activeRect.top < bodyRect.top + margin) {
        delta = activeRect.top - (bodyRect.top + margin);
      }
      if (Math.abs(delta) < 1) return;

      const maxScroll = Math.max(0, body.scrollHeight - body.clientHeight);
      const next = Math.max(0, Math.min(maxScroll, body.scrollTop + delta));
      if (next !== body.scrollTop) body.scrollTop = next;
    };

    const updateViewport = () => {
      frame = 0;
      const viewport = window.visualViewport;
      if (viewport && Math.abs(viewport.scale - 1) <= 0.01) {
        overlay.style.setProperty('--settlement-modal-vv-top', `${Math.max(0, viewport.offsetTop)}px`);
        overlay.style.setProperty('--settlement-modal-vv-left', `${Math.max(0, viewport.offsetLeft)}px`);
        overlay.style.setProperty('--settlement-modal-vv-width', `${Math.max(0, viewport.width)}px`);
        overlay.style.setProperty('--settlement-modal-vv-height', `${Math.max(0, viewport.height)}px`);
      }
      ensureFocusedInputVisible();
    };

    const scheduleViewportUpdate = () => {
      if (frame) cancelFrame(frame);
      frame = requestFrame(updateViewport);
    };

    const handleFocusIn = (event: FocusEvent) => {
      if (event.target instanceof HTMLElement && body.contains(event.target) && event.target.matches(TEXT_ENTRY_SELECTOR)) {
        scheduleViewportUpdate();
      }
    };

    const viewport = window.visualViewport;
    viewport?.addEventListener('resize', scheduleViewportUpdate);
    viewport?.addEventListener('scroll', scheduleViewportUpdate);
    window.addEventListener('resize', scheduleViewportUpdate);
    document.addEventListener('focusin', handleFocusIn, true);
    scheduleViewportUpdate();

    return () => {
      if (frame) cancelFrame(frame);
      viewport?.removeEventListener('resize', scheduleViewportUpdate);
      viewport?.removeEventListener('scroll', scheduleViewportUpdate);
      window.removeEventListener('resize', scheduleViewportUpdate);
      document.removeEventListener('focusin', handleFocusIn, true);
    };
  }, []);

  const requestClose = () => onCloseRef.current();

  return createPortal(
    <div
      ref={overlayRef}
      data-settlement-modal-overlay="true"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={subtitle ? subtitleId : undefined}
      className="settlement-modal-overlay"
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
    >
      <div ref={panelRef} className={`settlement-modal-panel ${maxWidth}`}>
        <div className="settlement-modal-header">
          <div className="min-w-0">
            <h3 ref={titleRef} id={titleId} tabIndex={-1} className="text-lg font-extrabold text-gray-950 sm:text-xl">
              {title}
            </h3>
            {subtitle ? <p id={subtitleId} className="mt-1 text-xs leading-5 text-gray-500 sm:text-sm">{subtitle}</p> : null}
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            onClick={requestClose}
            aria-label="关闭弹窗"
            className="settlement-modal-close"
          >
            <X className="h-5 w-5" />
          </button>
        </div>
        <div ref={bodyRef} className="settlement-modal-body">{children}</div>
        {footer ? <div className="settlement-modal-footer">{footer}</div> : null}
      </div>
    </div>,
    document.body,
  );
};

export default SettlementModal;
