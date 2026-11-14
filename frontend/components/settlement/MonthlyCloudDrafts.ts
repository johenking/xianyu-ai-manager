import { getCloudDrafts, saveCloudDraft } from '../../services/api/settlementDrafts';
import type { MonthlyCloudDraft, MonthlyDraftData, MonthlyDraftList, MonthlyDraftSave } from '../../services/api/settlementDrafts';

export type DraftPhase = 'saved' | 'pending' | 'saving' | 'error' | 'conflict';
type Document = { desired: MonthlyDraftData; revision: number; phase: DraftPhase; request: MonthlyDraftSave | null; error: string; known: boolean; code?: string };
type Backup = { version: 1; revision: number; desired: MonthlyDraftData; pending: boolean; request: MonthlyDraftSave | null };
const fields = ['cumulative', 'baselineOverride', 'exclusionMode', 'manualAmount', 'manualNote', 'itemIds', 'orderIds'] as const;
export const draftData = (value: MonthlyDraftData): MonthlyDraftData => Object.fromEntries(fields.map((key) => [key, Array.isArray(value[key]) ? [...value[key]] : value[key]])) as MonthlyDraftData;
const same = (a: MonthlyDraftData, b: MonthlyDraftData) => JSON.stringify(draftData(a)) === JSON.stringify(draftData(b));
const meaningful = (d: MonthlyDraftData) => Boolean(d.cumulative || d.baselineOverride || d.manualAmount || d.manualNote || d.itemIds.length || d.orderIds.length || d.exclusionMode !== 'none');
const valid = (d: unknown): d is MonthlyDraftData => {
  if (!d || typeof d !== 'object') return false;
  const x = d as MonthlyDraftData;
  return ['cumulative', 'baselineOverride', 'manualAmount', 'manualNote', 'exclusionMode'].every(k => typeof x[k as keyof MonthlyDraftData] === 'string')
    && ['none', 'auto', 'manual'].includes(x.exclusionMode)
    && Array.isArray(x.itemIds) && Array.isArray(x.orderIds) && [...x.itemIds, ...x.orderIds].every(id => typeof id === 'string');
};
const authToken = () => { try { return localStorage.getItem('auth_token'); } catch { return null; } };
const saveId = () => typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `draft-${Date.now()}-${Math.random().toString(36).slice(2)}`;

/** One authenticated user + one period. Writes are serialized, revision-checked,
 * and replay the identical request after an unknown network result. Local data
 * is an outbox only; it must never silently supersede a newer cloud revision. */
export class MonthlyCloudDrafts {
  readonly docs = new Map<string, Document>();
  pendingPrevious: MonthlyDraftList['pending_previous'] = [];
  loadError = '';
  private timer: ReturnType<typeof setTimeout> | undefined;
  private running: Promise<boolean> | null = null;
  private stopped = false;
  private readonly token = authToken();
  constructor(readonly userId: number, readonly periodStart: string, readonly cutoffDate: string,
    private readonly initial: Record<string, MonthlyDraftData>, private notify: () => void,
    private readonly transport = { get: getCloudDrafts, save: saveCloudDraft }) {}

  private key(id: string) { return `settlement:monthly-cloud:v1:${this.userId}:${this.periodStart}:${id}`; }
  private backup(id: string): Backup | null {
    try {
      const b = JSON.parse(localStorage.getItem(this.key(id)) || 'null') as Backup | null;
      if (!b || b.version !== 1 || !valid(b.desired) || !Number.isSafeInteger(b.revision) || b.revision < 0) return null;
      if (b.request && (b.request.period_start !== this.periodStart || b.request.cutoff_date !== this.cutoffDate || !valid(b.request.data) || typeof b.request.save_id !== 'string')) return null;
      return b;
    } catch { return null; }
  }
  private persist(id: string, d: Document) {
    try { localStorage.setItem(this.key(id), JSON.stringify({ version: 1, revision: d.revision, desired: d.desired, pending: d.phase !== 'saved', request: d.request } satisfies Backup)); }
    catch { /* Cloud saving still works; beforeunload warns while unacknowledged. */ }
  }
  private allowed() { return !this.stopped && authToken() === this.token; }
  private checkList(value: MonthlyDraftList) {
    if (!value?.success || value.owner_user_id !== this.userId || value.period_start !== this.periodStart || !Array.isArray(value.items)) throw new Error('云端填写响应与当前用户或账期不一致');
    for (const r of value.items) this.checkRecord(r, r.account_id);
  }
  private checkRecord(r: MonthlyCloudDraft, id: string) {
    if (r?.owner_user_id !== this.userId || r.account_id !== id || r.period_start !== this.periodStart || r.cutoff_date !== this.cutoffDate || !Number.isSafeInteger(r.revision) || r.revision < 1 || !valid(r.data)) throw new Error('云端填写记录校验失败');
  }
  private values(): Record<string, MonthlyDraftData> { return Object.fromEntries([...this.docs].map(([id, d]) => [id, draftData(d.desired)])); }

  async load(legacy: Record<string, MonthlyDraftData> = {}): Promise<Record<string, MonthlyDraftData>> {
    let result: MonthlyDraftList | null = null;
    try {
      if (!this.allowed()) throw new Error('登录身份已变化，请重新进入结算中心');
      result = await this.transport.get(this.periodStart);
      if (!this.allowed()) return {};
      this.checkList(result); this.loadError = '';
      this.pendingPrevious = result.pending_previous || [];
    } catch (error) {
      result = null;
      this.loadError = error instanceof Error ? error.message : '云端填写读取失败';
    }
    if (!this.allowed()) return {};
    for (const [id, initial] of Object.entries(this.initial)) {
      const cloud = result?.items.find(r => r.account_id === id);
      const b = this.backup(id);
      const local = valid(legacy[id]) ? draftData(legacy[id]) : null;
      let desired = draftData(cloud?.data || initial);
      let revision = cloud?.revision || 0;
      let phase: DraftPhase = result ? 'saved' : 'error';
      let request: MonthlyDraftSave | null = null;
      let error = result ? '' : this.loadError;
      if (!result) {
        desired = draftData(b?.desired || local || initial); revision = b?.revision || 0; request = b?.request || null;
      } else if (b?.pending) {
        desired = draftData(b.desired); request = b.request;
        const acknowledged = request && cloud?.save_id === request.save_id && same(cloud.data, request.data);
        if (acknowledged) request = null;
        if (cloud && same(desired, cloud.data)) { phase = 'saved'; request = null; }
        else if (acknowledged || b.revision === revision) phase = 'pending';
        else { phase = 'conflict'; error = '云端已有另一份更新，本机填写已保留，请选择保留哪份。'; revision = b.revision; }
      } else if (!b && local && meaningful(local)) {
        desired = local;
        if (cloud && !same(local, cloud.data)) { phase = 'conflict'; error = '发现旧浏览器填写与云端不同，尚未覆盖任一份。'; }
        else if (!cloud) phase = 'pending';
      }
      const doc = { desired, revision, phase, request, error, known: !!result };
      this.docs.set(id, doc);
      if (result || b || (local && meaningful(local))) this.persist(id, doc);
    }
    this.notify(); this.schedule(); return this.values();
  }

  observe(edits: Record<string, MonthlyDraftData>) {
    if (!this.allowed()) return;
    let changed = false;
    for (const [id, d] of this.docs) {
      if (!edits[id] || same(d.desired, edits[id])) continue;
      d.desired = draftData(edits[id]);
      if (d.phase !== 'conflict' && d.phase !== 'saving') d.phase = d.known ? 'pending' : 'error';
      this.persist(id, d); changed = true;
    }
    if (changed) { this.notify(); this.schedule(); }
  }
  private schedule() {
    clearTimeout(this.timer);
    if (this.allowed() && [...this.docs.values()].some(d => d.phase === 'pending')) this.timer = setTimeout(() => { void this.flush(); }, 600);
  }
  hasPending() { return !!this.loadError || [...this.docs.values()].some(d => d.phase !== 'saved'); }
  status() {
    if (this.loadError) return '云端读取失败；未同步填写仅在本机保留';
    if ([...this.docs.values()].some(d => d.phase === 'conflict')) return '填写版本冲突，请选择保留哪份';
    if ([...this.docs.values()].some(d => d.phase === 'error')) return '保存失败；填写已留在本机，请重试同步';
    if ([...this.docs.values()].some(d => d.phase === 'pending' || d.phase === 'saving')) return '正在保存到云端…';
    return '已同步云端 · 保存不等于确认账单';
  }
  async flush(): Promise<boolean> {
    clearTimeout(this.timer);
    if (this.running) return this.running;
    if (!this.allowed()) return !this.hasPending();
    this.running = this.drain();
    try { return await this.running; } finally { this.running = null; }
  }
  private async drain(): Promise<boolean> {
    // Failed initial reads never imply revision zero. Recover the cloud version
    // before deciding whether the local outbox can be applied or must conflict.
    if (this.loadError) return false;
    for (const [id, d] of this.docs) {
      if (d.phase === 'conflict') continue;
      let writes = 0;
      while (d.phase !== 'saved' && this.allowed() && writes++ < 20) {
        if (!d.known) return false;
        const request = d.request || { period_start: this.periodStart, cutoff_date: this.cutoffDate,
          expected_revision: d.revision, save_id: saveId(), data: draftData(d.desired) };
        d.request = request; d.phase = 'saving'; d.error = ''; this.persist(id, d); this.notify();
        try {
          const response = await this.transport.save(id, request);
          if (!this.allowed()) return false;
          this.checkRecord(response.draft, id);
          if (response.draft.save_id !== request.save_id || !same(response.draft.data, request.data)) throw new Error('云端保存回执不匹配，请重试同一保存请求');
          d.revision = response.draft.revision; d.request = null;
          d.phase = same(d.desired, request.data) ? 'saved' : 'pending';
          this.persist(id, d); this.notify();
        } catch (error) {
          const e = error as { status?: number; code?: string; message?: string };
          // A validation rejection is a known non-write. Let corrected input
          // create a new request; retain the exact request only for unknown results.
          if (e.status === 400 || e.status === 422) d.request = null;
          d.phase = e.status === 409 ? 'conflict' : 'error';
          d.code = e.code;
          d.error = e.message || '云端保存失败，原请求已保留，可安全重试';
          this.persist(id, d); this.notify(); break;
        }
      }
    }
    this.schedule(); return !this.hasPending();
  }
  async resolve(id: string, choice: 'cloud' | 'local'): Promise<MonthlyDraftData> {
    if (!this.allowed()) throw new Error('登录身份已变化，请重新进入结算中心');
    const result = await this.transport.get(this.periodStart); this.checkList(result);
    if (!this.allowed()) throw new Error('登录身份已变化，请重新进入结算中心');
    const d = this.docs.get(id); if (!d) throw new Error('账号已不在当前填写列表');
    const record = result.items.find(r => r.account_id === id);
    // Only an explicit user choice may replace an acknowledged cloud revision.
    if (choice === 'cloud') d.desired = draftData(record?.data || this.initial[id]);
    d.revision = record?.revision || 0; d.request = null; d.known = true; d.error = '';
    d.phase = choice === 'cloud' ? 'saved' : 'pending';
    this.persist(id, d); this.notify(); this.schedule(); return draftData(d.desired);
  }
  dispose() { this.stopped = true; clearTimeout(this.timer); this.notify = () => {}; }
}
