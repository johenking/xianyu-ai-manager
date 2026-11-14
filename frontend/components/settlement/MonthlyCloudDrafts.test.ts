// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MonthlyCloudDrafts } from './MonthlyCloudDrafts';
import type { MonthlyCloudDraft, MonthlyDraftData, MonthlyDraftList, MonthlyDraftSave } from '../../services/api/settlementDrafts';
import { ApiRequestError } from '../../services/request';

const data = (cumulative = ''): MonthlyDraftData => ({ cumulative, baselineOverride: '', exclusionMode: 'none', manualAmount: '', manualNote: '', itemIds: [], orderIds: [] });
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));
const clients: MonthlyCloudDrafts[] = [];
function server() {
  const records = new Map<string, MonthlyCloudDraft>();
  const get = vi.fn(async (period_start: string): Promise<MonthlyDraftList> => ({ success: true, owner_user_id: 7, period_start, items: clone([...records.values()].filter(r => r.period_start === period_start)), pending_previous: [] }));
  const save = vi.fn(async (account_id: string, request: MonthlyDraftSave) => {
    const key = `${request.period_start}:${account_id}`; const old = records.get(key);
    if (old?.save_id === request.save_id) return { success: true as const, draft: clone(old), replayed: true };
    if ((old?.revision || 0) !== request.expected_revision) throw new ApiRequestError('另一设备已更新', { status: 409, code: 'draft_revision_conflict' });
    const draft: MonthlyCloudDraft = { version: 1, owner_user_id: 7, account_id, period_start: request.period_start, cutoff_date: request.cutoff_date, revision: request.expected_revision + 1, previous_revision: request.expected_revision, save_id: request.save_id, updated_at: 1, data: clone(request.data) };
    records.set(key, draft); return { success: true as const, draft: clone(draft), replayed: false };
  });
  return { get, save, records };
}
function client(s: ReturnType<typeof server>, start = '2026-09-15', end = '2026-09-21') {
  const c = new MonthlyCloudDrafts(7, start, end, { a: data() }, vi.fn(), s); clients.push(c); return c;
}
beforeEach(() => { localStorage.clear(); sessionStorage.clear(); localStorage.setItem('auth_token', 'synthetic-user-seven'); });
afterEach(() => { clients.splice(0).forEach(c => c.dispose()); vi.useRealTimers(); });

describe('MonthlyCloudDrafts', () => {
  it('saves automatically after a short debounce and restores on a clean device', async () => {
    vi.useFakeTimers(); const s = server(); const a = client(s); await a.load();
    expect(s.save).not.toHaveBeenCalled();
    a.observe({ a: data('300') }); await vi.advanceTimersByTimeAsync(601);
    expect(s.save).toHaveBeenCalledTimes(1); expect(a.status()).toContain('已同步云端');
    a.dispose(); localStorage.clear(); localStorage.setItem('auth_token', 'synthetic-user-seven');
    const b = client(s); expect((await b.load()).a.cumulative).toBe('300');
    expect(s.save).toHaveBeenCalledTimes(1);
  });
  it('migrates old local filling only when cloud is empty', async () => {
    const s = server(); const c = client(s); expect((await c.load({ a: data('300') })).a.cumulative).toBe('300');
    expect(await c.flush()).toBe(true); expect(s.records.get('2026-09-15:a')?.data.cumulative).toBe('300');
  });
  it('does not overwrite a newer cloud record with an old acknowledged browser cache', async () => {
    const s = server(); const a = client(s); await a.load(); a.observe({ a: data('300') }); await a.flush(); a.dispose();
    await s.save('a', { period_start: '2026-09-15', cutoff_date: '2026-09-21', expected_revision: 1, save_id: 'remote', data: data('450') });
    const b = client(s); expect((await b.load({ a: data('300') })).a.cumulative).toBe('450');
    expect(b.hasPending()).toBe(false);
  });
  it('serializes rapid edits while a previous save is in flight', async () => {
    const s = server(); const save = s.save.getMockImplementation()!; let release!: () => void;
    const gate = new Promise<void>(r => { release = r; });
    s.save.mockImplementationOnce(async (id, request) => { await gate; return save(id, request); });
    const c = client(s); await c.load(); c.observe({ a: data('300') }); const pending = c.flush();
    c.observe({ a: data('450') }); release(); expect(await pending).toBe(true);
    expect(s.save).toHaveBeenCalledTimes(2); expect(s.records.get('2026-09-15:a')?.data.cumulative).toBe('450');
    expect(s.save.mock.calls[1][1].expected_revision).toBe(1);
  });
  it('recovers an acknowledged save with a lost response after remount without duplicating it', async () => {
    const s = server(); const save = s.save.getMockImplementation()!;
    s.save.mockImplementationOnce(async (id, request) => { await save(id, request); throw new Error('lost response'); });
    const a = client(s); await a.load(); a.observe({ a: data('300') }); expect(await a.flush()).toBe(false); a.dispose();
    const b = client(s); expect((await b.load()).a.cumulative).toBe('300'); expect(await b.flush()).toBe(true);
    expect(s.save).toHaveBeenCalledTimes(1); expect(s.records.get('2026-09-15:a')?.revision).toBe(1);
  });
  it('retries the exact request after an unknown error, then applies newer edits', async () => {
    const s = server(); s.save.mockRejectedValueOnce(new Error('offline'));
    const c = client(s); await c.load(); c.observe({ a: data('300') }); expect(await c.flush()).toBe(false);
    c.observe({ a: data('450') }); expect(await c.flush()).toBe(true);
    expect(s.save.mock.calls[0][1]).toEqual(s.save.mock.calls[1][1]);
    expect(s.save.mock.calls[2][1].data.cumulative).toBe('450');
  });
  it('saves corrected input after a definite validation rejection instead of replaying the rejected body', async () => {
    const s = server(); s.save.mockRejectedValueOnce(new ApiRequestError('字段超长', { status: 422, code: 'draft_input_invalid' }));
    const c = client(s); await c.load(); c.observe({ a: data('x'.repeat(41)) });
    expect(await c.flush()).toBe(false); expect(c.docs.get('a')?.request).toBeNull();
    c.observe({ a: data('300') }); expect(await c.flush()).toBe(true);
    expect(s.save.mock.calls[1][1].data.cumulative).toBe('300');
    expect(s.save.mock.calls[1][1].save_id).not.toBe(s.save.mock.calls[0][1].save_id);
    expect(s.save.mock.calls[1][1].expected_revision).toBe(0);
  });
  it('rejects a stale device, keeps its input, and resolves explicitly to cloud', async () => {
    const s = server(); const a = client(s), b = client(s); await a.load(); await b.load();
    a.observe({ a: data('300') }); await a.flush(); b.observe({ a: data('450') });
    expect(await b.flush()).toBe(false); expect(b.docs.get('a')?.phase).toBe('conflict');
    expect(b.docs.get('a')?.desired.cumulative).toBe('450'); expect(s.records.get('2026-09-15:a')?.data.cumulative).toBe('300');
    expect((await b.resolve('a', 'cloud')).cumulative).toBe('300'); expect(await b.flush()).toBe(true);
  });
  it('an explicit local conflict choice still uses the latest revision', async () => {
    const s = server(); const a = client(s), b = client(s); await a.load(); await b.load();
    a.observe({ a: data('300') }); await a.flush(); b.observe({ a: data('450') }); await b.flush();
    await b.resolve('a', 'local'); expect(await b.flush()).toBe(true);
    expect(s.records.get('2026-09-15:a')?.revision).toBe(2); expect(s.records.get('2026-09-15:a')?.data.cumulative).toBe('450');
  });
  it('failed cloud reads cannot turn into blind revision-zero writes', async () => {
    const s = server(); s.get.mockRejectedValueOnce(new Error('read offline'));
    const c = client(s); await c.load(); c.observe({ a: data('300') }); expect(await c.flush()).toBe(false);
    expect(s.save).not.toHaveBeenCalled(); await c.load(); expect(await c.flush()).toBe(true);
  });
  it('does not accept a response belonging to another user', async () => {
    const s = server(); s.get.mockResolvedValueOnce({ success: true, owner_user_id: 8, period_start: '2026-09-15', items: [], pending_previous: [] });
    const c = client(s); await c.load(); c.observe({ a: data('300') }); expect(await c.flush()).toBe(false); expect(s.save).not.toHaveBeenCalled();
  });
  it('does not send pending old-user data after login changes', async () => {
    const s = server(); const c = client(s); await c.load(); c.observe({ a: data('300') });
    localStorage.setItem('auth_token', 'synthetic-other-user'); expect(await c.flush()).toBe(false); expect(s.save).not.toHaveBeenCalled();
  });
  it('keeps period inputs independent and does not carry the old cumulative into the new input', async () => {
    const s = server(); const a = client(s); await a.load(); a.observe({ a: data('300') }); await a.flush();
    const b = client(s, '2026-09-22', '2026-09-28'); expect((await b.load()).a.cumulative).toBe('');
    b.observe({ a: data('450') }); await b.flush(); expect(s.records.size).toBe(2);
  });
});
