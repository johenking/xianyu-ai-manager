// @vitest-environment jsdom
import React from 'react';
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { getDashboardInventory } from '../services/api';
import { useDashboardInventory, INVENTORY_REFRESH_MS } from './useDashboardInventory';

vi.mock('../services/api', () => ({ getDashboardInventory: vi.fn() }));
const successful = {
  available: 12,
  checked_at: '2026-09-21T01:00:00Z',
  state: 'ready' as const,
  source: 'invite_fulfillment' as const,
};
const Probe = () => {
  const { inventory } = useDashboardInventory(true);
  return <output data-testid="inventory">{JSON.stringify(inventory)}</output>;
};
const current = () => JSON.parse(screen.getByTestId('inventory').textContent || 'null');

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers();
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  vi.mocked(getDashboardInventory).mockResolvedValue(successful);
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

it('keeps the last successful value when the API returns an error envelope after losing its cache', async () => {
  render(<Probe />);
  await act(async () => {});
  expect(current()).toEqual(successful);
  vi.mocked(getDashboardInventory).mockResolvedValueOnce({
    available: null, checked_at: null, state: 'error', source: 'invite_fulfillment',
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(INVENTORY_REFRESH_MS); });
  expect(current()).toEqual({ ...successful, state: 'stale' });
});

it('shows no count on a first error envelope', async () => {
  vi.mocked(getDashboardInventory).mockResolvedValueOnce({
    available: null, checked_at: null, state: 'error', source: 'invite_fulfillment',
  });
  render(<Probe />);
  await act(async () => {});
  expect(current()).toMatchObject({ available: null, state: 'error' });
});

it('clears previous stock when the bridge is explicitly disconnected', async () => {
  render(<Probe />);
  await act(async () => {});
  vi.mocked(getDashboardInventory).mockResolvedValueOnce({
    available: null, checked_at: null, state: 'not_configured', source: 'invite_fulfillment',
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(INVENTORY_REFRESH_MS); });
  expect(current()).toMatchObject({ available: null, state: 'not_configured' });
});
