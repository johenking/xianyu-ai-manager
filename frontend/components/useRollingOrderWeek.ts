import { useCallback, useEffect, useRef, useState } from 'react';
import { getTrafficAnalytics } from '../services/api';
import type { TrafficAnalytics } from '../types';

const DAY_MS = 86_400_000;
export const ORDER_WEEK_REFRESH_MS = 30_000;

/** 日期仅按东八区推导，不使用顶部用户选中的统计区间。 */
export const rollingOrderWindow = (now: Date = new Date()) => {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now);
  const value = (type: Intl.DateTimeFormatPartTypes) => parts.find((part) => part.type === type)!.value;
  const end_date = `${value('year')}-${value('month')}-${value('day')}`;
  const end = Date.parse(`${end_date}T00:00:00Z`);
  const dates = Array.from({ length: 7 }, (_, index) => new Date(end - (6 - index) * DAY_MS).toISOString().slice(0, 10));
  return { start_date: dates[0], end_date, dates };
};

type OrderWindow = ReturnType<typeof rollingOrderWindow>;
export type OrderDay = { date: string; label: string; raw: number };

/** 服务端已补齐七个日桶；缺少日期或非法计数表示未读全，不能冒充零订单。 */
export const validatedOrderDays = (response: TrafficAnalytics, window: OrderWindow): OrderDay[] => {
  if (!Array.isArray(response.daily) || response.daily.length !== 7) throw new Error('近七天订单数据不完整，请重试');
  const rows = new Map<string, number>();
  for (const entry of response.daily) {
    if (!window.dates.includes(entry.date) || rows.has(entry.date)
      || !Number.isSafeInteger(entry.order_count) || entry.order_count < 0) {
      throw new Error('近七天订单数据校验失败，请重试');
    }
    rows.set(entry.date, entry.order_count);
  }
  const total = [...rows.values()].reduce((sum, count) => sum + count, 0);
  if (!response.coverage || total !== response.coverage.with_ordered_at) throw new Error('近七天订单合计不一致，请重试');
  return window.dates.map((date, index) => ({ date, label: `${date.slice(5)}${index === 6 ? ' · 进行中' : ''}`, raw: rows.get(date)! }));
};

type WeekState = {
  window: OrderWindow; days: OrderDay[] | null; loading: boolean; error: string;
  checkedAt: string | null; coverage: TrafficAnalytics['coverage'] | null;
};

export function useRollingOrderWeek(enabled: boolean, refreshSignal: number) {
  const [state, setState] = useState<WeekState>(() => ({
    window: rollingOrderWindow(), days: null, loading: enabled, error: '', checkedAt: null, coverage: null,
  }));
  const [revision, setRevision] = useState(0);
  const retry = useCallback(() => setRevision((value) => value + 1), []);
  const latest = useRef(state);
  latest.current = state;
  useEffect(() => {
    if (!enabled) return undefined;
    let disposed = false;
    let busy = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;
    const canRead = () => document.visibilityState === 'visible' && navigator.onLine;
    const load = async () => {
      if (disposed || busy || !canRead()) return;
      busy = true;
      const window = rollingOrderWindow();
      const sameWindow = latest.current.window.end_date === window.end_date;
      setState((old) => sameWindow ? { ...old, loading: old.days === null } : {
        window, days: null, loading: true, error: '', checkedAt: null, coverage: null,
      });
      controller = new AbortController();
      try {
        const response = await getTrafficAnalytics({ start_date: window.start_date, end_date: window.end_date }, controller.signal);
        const days = validatedOrderDays(response, window);
        if (!disposed && !controller.signal.aborted) setState({
          window, days, loading: false, error: '', checkedAt: new Date().toISOString(), coverage: response.coverage,
        });
      } catch (reason) {
        if (!disposed && !controller.signal.aborted) setState((old) => ({
          ...old, loading: false, error: reason instanceof Error ? reason.message : '近七天订单暂时不可用',
        }));
      } finally {
        busy = false;
        if (!disposed && canRead()) timer = setTimeout(load, ORDER_WEEK_REFRESH_MS);
      }
    };
    const onAvailability = () => {
      if (timer !== undefined) clearTimeout(timer);
      if (canRead()) void load();
    };
    void load();
    document.addEventListener('visibilitychange', onAvailability);
    window.addEventListener('online', onAvailability);
    window.addEventListener('offline', onAvailability);
    return () => {
      disposed = true; controller?.abort();
      if (timer !== undefined) clearTimeout(timer);
      document.removeEventListener('visibilitychange', onAvailability);
      window.removeEventListener('online', onAvailability);
      window.removeEventListener('offline', onAvailability);
    };
  }, [enabled, refreshSignal, revision]);
  return { ...state, retry };
}
