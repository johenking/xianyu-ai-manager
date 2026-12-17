import { useCallback, useEffect, useState } from 'react';
import type { DashboardInventory } from '../types';
import { getDashboardInventory } from '../services/api';

export const INVENTORY_REFRESH_MS = 30_000;
/** Refresh only while visible and online; never replace a successful count with local stock. */
export function useDashboardInventory(isAdmin: boolean) {
  const [inventory, setInventory] = useState<DashboardInventory | null>(null);
  const [revision, setRevision] = useState(0);
  const refreshInventory = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    if (!isAdmin) { setInventory(null); return undefined; }
    let disposed = false;
    let busy = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;
    const available = () => document.visibilityState === 'visible' && navigator.onLine;
    const schedule = () => {
      if (timer !== undefined) clearTimeout(timer);
      if (!disposed && available()) timer = setTimeout(load, INVENTORY_REFRESH_MS);
    };
    const load = async () => {
      if (disposed || busy || !available()) return;
      busy = true;
      controller = new AbortController();
      try {
        const result = await getDashboardInventory(controller.signal);
        if (result.source !== 'invite_fulfillment' || !['ready', 'stale', 'not_configured', 'error'].includes(result.state)
          || (result.available !== null && (!Number.isSafeInteger(result.available) || result.available < 0))
          || (['ready', 'stale'].includes(result.state) && result.available === null)
          || (result.checked_at != null && !Number.isFinite(Date.parse(result.checked_at)))) throw new Error('Invalid inventory response');
        if (!disposed && !controller.signal.aborted) {
          // A restarted API may have no cached count. Keep this page's last
          // successful bridge snapshot, but never retain it after disconnect.
          setInventory((current) => result.state === 'error' && current?.available != null
            ? { ...current, state: 'stale' }
            : result);
        }
      } catch {
        if (!disposed && !controller.signal.aborted) setInventory((current) => current?.available != null
          ? { ...current, state: 'stale' }
          : { available: null, checked_at: null, state: 'error', source: 'invite_fulfillment' });
      } finally {
        busy = false;
        schedule();
      }
    };
    const onAvailability = () => {
      if (timer !== undefined) clearTimeout(timer);
      if (available()) void load();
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
  }, [isAdmin, revision]);
  return { inventory, refreshInventory };
}
