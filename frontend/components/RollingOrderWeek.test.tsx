// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import React from 'react';
import { act, cleanup, render, renderHook, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getTrafficAnalytics } from '../services/api';
import type { TrafficAnalytics } from '../types';
import { rollingOrderWindow, validatedOrderDays, useRollingOrderWeek, ORDER_WEEK_REFRESH_MS } from './useRollingOrderWeek';
import BusinessInsights from './BusinessInsights';
vi.mock('../services/api', () => ({ getTrafficAnalytics: vi.fn(), getBuyerBehaviorAnalytics: vi.fn(),
  getItemPerformanceAnalytics: vi.fn(), getItemTrafficAnalytics: vi.fn(), getItemMetricStatus: vi.fn() }));
vi.mock('recharts', async () => {
  const actual = await vi.importActual<typeof import('recharts')>('recharts');
  return { ...actual, ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div> };
});
const now = '2026-09-21T11:15:00Z';
const counts = [17, 0, 43, 2, 71, 8, 498];
const response = (date = new Date(now)): TrafficAnalytics => ({
  daily: rollingOrderWindow(date).dates.map((day, i) => ({ date: day, weekday: '', order_count: counts[i], amount: counts[i] })),
  hourly: [], weekday: [], coverage: { total_orders: 639, with_ordered_at: 639, coverage_rate: 1 },
  time_coverage: { total_orders: 639, with_ordered_at: 639, coverage_rate: 1 },
  amount_coverage: { total_orders: 639, with_amount: 639, coverage_rate: 1 },
  metric_source: 'order_transactions', time_source: 'order_snapshot_ordered_at', time_semantics: 'platform_order_recorded_at',
  sufficient_data: true, insufficient_reason: null, data_requirement: { minimum_orders: 20, minimum_time_coverage: 0.8 }, recommendation: null,
});
const settle = async () => { await act(async () => {}); };
beforeEach(() => {
  vi.resetAllMocks(); vi.useFakeTimers(); vi.setSystemTime(new Date(now));
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  vi.mocked(getTrafficAnalytics).mockImplementation(async () => response(new Date()));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); });

describe('固定七日订单窗口', () => {
  it('今天固定为第七天，处理东八区午夜、跨月、跨年和闰年', () => {
    for (const [instant, start, end] of [
      ['2026-09-20T15:59:59Z', '2026-09-14', '2026-09-20'],
      ['2026-09-20T16:00:00Z', '2026-09-15', '2026-09-21'],
      ['2026-09-30T16:00:00Z', '2026-09-25', '2026-10-01'],
      ['2025-12-31T16:00:00Z', '2025-12-26', '2026-01-01'],
      ['2024-02-29T16:00:00Z', '2024-02-24', '2024-03-01'],
    ]) {
      const window = rollingOrderWindow(new Date(instant));
      expect(window.dates).toHaveLength(7); expect(window.start_date).toBe(start); expect(window.dates[6]).toBe(end);
    }
  });
  it('按照真实日期匹配数据，不按接口数组位置配对', () => {
    const payload = response(); payload.daily!.reverse();
    const days = validatedOrderDays(payload, rollingOrderWindow());
    expect(days.map((day) => day.raw)).toEqual(counts); expect(days[6].label).toBe('09-21 · 进行中');
    expect(days.filter((day) => day.label.includes('进行中'))).toHaveLength(1);
  });
  it('缺日期、重复日期、非法数量和合计不符均不伪造零', () => {
    const missing = response(); missing.daily!.pop();
    const duplicate = response(); duplicate.daily![0] = duplicate.daily![1];
    const negative = response(); negative.daily![0].order_count = -1;
    const mismatch = response(); mismatch.coverage.with_ordered_at = 640;
    const absent = response(); absent.daily = undefined;
    for (const payload of [missing, duplicate, negative, mismatch, absent]) expect(() => validatedOrderDays(payload, rollingOrderWindow())).toThrow();
  });
  it('独立请求七日，并保留后端确认的零订单日', async () => {
    const { result } = renderHook(() => useRollingOrderWeek(true, 0)); await settle();
    expect(getTrafficAnalytics).toHaveBeenCalledWith({ start_date: '2026-09-15', end_date: '2026-09-21' }, expect.any(AbortSignal));
    expect(result.current.days?.map((day) => day.raw)).toEqual(counts);
  });
  it('初次失败不画假零，后续失败保留原数据和错误提示', async () => {
    vi.mocked(getTrafficAnalytics).mockRejectedValueOnce(new Error('断网'));
    const { result } = renderHook(() => useRollingOrderWeek(true, 0)); await settle();
    expect(result.current.days).toBeNull(); expect(result.current.error).toBe('断网');
    await act(async () => { await vi.advanceTimersByTimeAsync(ORDER_WEEK_REFRESH_MS); });
    const success = result.current;
    vi.mocked(getTrafficAnalytics).mockRejectedValueOnce(new Error('超时'));
    await act(async () => { await vi.advanceTimersByTimeAsync(ORDER_WEEK_REFRESH_MS); });
    expect(result.current.days).toEqual(success.days); expect(result.current.checkedAt).toBe(success.checkedAt);
    expect(result.current.error).toBe('超时');
  });
  it('跨午夜自动滚动，不把昨天数据标成今天', async () => {
    vi.setSystemTime(new Date('2026-09-21T15:59:50Z'));
    const { result } = renderHook(() => useRollingOrderWeek(true, 0)); await settle();
    await act(async () => { await vi.advanceTimersByTimeAsync(ORDER_WEEK_REFRESH_MS); });
    expect(result.current.window.dates[6]).toBe('2026-09-22'); expect(result.current.days?.[6].label).toBe('09-22 · 进行中');
  });
  it('隐藏模块不取数，卸载取消请求且不重复并发', async () => {
    const hidden = renderHook(() => useRollingOrderWeek(false, 0)); await settle(); expect(getTrafficAnalytics).not.toHaveBeenCalled(); hidden.unmount();
    vi.mocked(getTrafficAnalytics).mockImplementation(() => new Promise(() => {}));
    const pending = renderHook(() => useRollingOrderWeek(true, 0)); await settle();
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); window.dispatchEvent(new Event('online')); });
    expect(getTrafficAnalytics).toHaveBeenCalledTimes(1);
    const signal = vi.mocked(getTrafficAnalytics).mock.calls[0][1]; pending.unmount(); expect(signal?.aborted).toBe(true);
  });
  it('页面后台暂停，回到前台立即读取', async () => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    renderHook(() => useRollingOrderWeek(true, 0)); await settle(); expect(getTrafficAnalytics).not.toHaveBeenCalled();
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); }); expect(getTrafficAnalytics).toHaveBeenCalledTimes(1);
  });
  it('单日/自定义切换不改变每日七列，小时图仍按选中范围取数', async () => {
    const view = render(<BusinessInsights range={{ start_date: '2026-09-21', end_date: '2026-09-21' }} visibleCards={new Set(['timing'])} />);
    await settle();
    expect(getTrafficAnalytics).toHaveBeenCalledWith({ start_date: '2026-09-21', end_date: '2026-09-21' }, expect.any(AbortSignal));
    expect(getTrafficAnalytics).toHaveBeenCalledWith({ start_date: '2026-09-15', end_date: '2026-09-21' }, expect.any(AbortSignal));
    expect(screen.getByTestId('rolling-seven-day-orders')).toHaveAttribute('data-start-date', '2026-09-15');
    expect(screen.getByRole('table', { name: '近七天每日订单数据' }).querySelectorAll('tr')).toHaveLength(7);
    view.rerender(<BusinessInsights range={{ start_date: '2026-08-01', end_date: '2026-08-31' }} visibleCards={new Set(['timing'])} />); await settle();
    expect(screen.getByTestId('rolling-seven-day-orders')).toHaveAttribute('data-end-date', '2026-09-21');
    expect(screen.queryByText('所选周期每日订单')).not.toBeInTheDocument();
  });
});
