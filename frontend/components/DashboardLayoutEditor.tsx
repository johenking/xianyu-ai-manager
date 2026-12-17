import React, { useMemo, useState } from 'react';
import { ChevronDown, ChevronUp, Eye, EyeOff, GripVertical, RotateCcw, Save, Settings2 } from 'lucide-react';
import type { DashboardCardId, DashboardLayout } from '../types';

export const DASHBOARD_CARD_LABELS: Record<DashboardCardId, string> = {
  overview: '运营概览',
  daily_trend: '近七日趋势',
  timing: '订单时段',
  product_performance: '商品表现',
  action_queue: '待处理订单',
  orders: '参与统计的订单',
  site_overview: '全站经营',
  buyer_behavior: '买家行为',
  account_contribution: '账号贡献',
  item_traffic: '商品流量',
};

export const DEFAULT_DASHBOARD_LAYOUT = (isAdmin: boolean): DashboardLayout => {
  const visible = new Set<DashboardCardId>([
    'overview', 'timing', 'product_performance', 'action_queue', 'orders',
  ]);
  if (isAdmin) visible.add('site_overview');
  return {
    version: 1,
    cards: (Object.keys(DASHBOARD_CARD_LABELS) as DashboardCardId[]).map((id) => ({
      id,
      visible: visible.has(id),
    })),
  };
};

interface DashboardLayoutEditorProps {
  layout: DashboardLayout;
  isAdmin: boolean;
  saving: boolean;
  status: string;
  onChange: (layout: DashboardLayout) => void;
  onSave: () => void;
  onReset: () => void;
}

const DashboardLayoutEditor: React.FC<DashboardLayoutEditorProps> = ({
  layout, isAdmin, saving, status, onChange, onSave, onReset,
}) => {
  const [dragging, setDragging] = useState<DashboardCardId | null>(null);
  const cards = useMemo(() => layout.cards.filter((card) => card.id !== 'daily_trend' && (isAdmin || card.id !== 'site_overview')), [isAdmin, layout.cards]);
  const move = (id: DashboardCardId, delta: number) => {
    if (saving) return;
    const index = layout.cards.findIndex((card) => card.id === id);
    const visibleIndex = cards.findIndex((card) => card.id === id);
    const neighbor = cards[visibleIndex + delta];
    const nextIndex = neighbor ? layout.cards.findIndex((card) => card.id === neighbor.id) : -1;
    if (index < 0 || nextIndex < 0) return;
    const next = [...layout.cards];
    [next[index], next[nextIndex]] = [next[nextIndex], next[index]];
    onChange({ ...layout, cards: next });
  };
  const toggle = (id: DashboardCardId) => onChange({
    ...layout,
    cards: layout.cards.map((card) => card.id === id ? { ...card, visible: !card.visible } : card),
  });
  const moveTo = (id: DashboardCardId, targetId: DashboardCardId) => {
    if (saving || id === targetId) return;
    const next = [...layout.cards];
    const from = next.findIndex((card) => card.id === id);
    const to = next.findIndex((card) => card.id === targetId);
    if (from < 0 || to < 0) return;
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    onChange({ ...layout, cards: next });
  };

  return (
    <section className="rounded-2xl border border-gray-200 bg-white p-4 shadow-sm" aria-label="看板布局编辑器">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Settings2 className="h-4 w-4 text-gray-500" />
          <h3 className="text-sm font-extrabold text-gray-900">自定义看板</h3>
          <span className="text-xs text-gray-400">拖拽或按钮排序；概览内指标与趋势为一个整体</span>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-gray-500" role="status" aria-live="polite">{status}</span>
          <button type="button" onClick={onReset} disabled={saving} className="inline-flex min-h-11 items-center gap-1 rounded-lg px-3 text-xs font-bold text-gray-600 hover:bg-gray-100">
            <RotateCcw className="h-3.5 w-3.5" />恢复默认
          </button>
          <button type="button" onClick={onSave} disabled={saving} className="inline-flex min-h-11 items-center gap-1 rounded-lg bg-gray-900 px-3 text-xs font-bold text-white disabled:opacity-50">
            <Save className="h-3.5 w-3.5" />{saving ? '保存中' : '保存布局'}
          </button>
        </div>
      </div>
      <div className="mt-3 grid gap-2 sm:grid-cols-2" role="list">
        {cards.map((card, index) => (
          <div
            key={card.id}
            role="listitem"
            draggable={!saving}
            onDragStart={(event) => { event.dataTransfer?.setData('text/plain', card.id); setDragging(card.id); }}
            onDragEnd={() => setDragging(null)}
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => { event.preventDefault(); if (dragging) moveTo(dragging, card.id); setDragging(null); }}
            className={`flex min-h-12 items-center gap-2 rounded-xl border px-2 py-2 ${dragging === card.id ? 'border-gray-900 bg-gray-50' : 'border-gray-100'}`}
          >
            <GripVertical className="h-4 w-4 shrink-0 text-gray-300" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate text-sm font-semibold text-gray-800">{DASHBOARD_CARD_LABELS[card.id]}</span>
            <button type="button" onClick={() => toggle(card.id)} disabled={saving} aria-pressed={card.visible} className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-md p-2 text-gray-500 hover:bg-gray-100" aria-label={`${card.visible ? '隐藏' : '显示'}${DASHBOARD_CARD_LABELS[card.id]}`}>
              {card.visible ? <Eye className="h-4 w-4" /> : <EyeOff className="h-4 w-4" />}
            </button>
            <button type="button" onClick={() => move(card.id, -1)} disabled={saving || index === 0} className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-md p-2 text-gray-500 hover:bg-gray-100 disabled:opacity-30" aria-label={`上移${DASHBOARD_CARD_LABELS[card.id]}`}>
              <ChevronUp className="h-4 w-4" />
            </button>
            <button type="button" onClick={() => move(card.id, 1)} disabled={saving || index === cards.length - 1} className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-md p-2 text-gray-500 hover:bg-gray-100 disabled:opacity-30" aria-label={`下移${DASHBOARD_CARD_LABELS[card.id]}`}>
              <ChevronDown className="h-4 w-4" />
            </button>
          </div>
        ))}
      </div>
    </section>
  );
};

export default DashboardLayoutEditor;


/** Reject malformed layouts locally too; unknown backend records fall back safely. */
export const normalizeDashboardLayout = (value: unknown, isAdmin: boolean): DashboardLayout => {
  const defaults = DEFAULT_DASHBOARD_LAYOUT(isAdmin);
  if (!value || typeof value !== 'object') return defaults;
  const input = value as Partial<DashboardLayout>;
  if (input.version !== 1 || !Array.isArray(input.cards) || input.cards.length > defaults.cards.length) return defaults;
  const seen = new Set<DashboardCardId>();
  const cards: DashboardLayout['cards'] = [];
  for (const card of input.cards) {
    if (!card || typeof card.id !== 'string' || !Object.prototype.hasOwnProperty.call(DASHBOARD_CARD_LABELS, card.id)
      || typeof card.visible !== 'boolean' || seen.has(card.id)) return defaults;
    seen.add(card.id);
    cards.push({ id: card.id, visible: card.id === 'site_overview' && !isAdmin ? false : card.visible });
  }
  const complete = [...cards, ...defaults.cards.filter((card) => !seen.has(card.id))];
  // Read compatibility only; never auto-save or reset other user preferences.
  const overviewVisible = complete.some((card) => (card.id === 'overview' || card.id === 'daily_trend') && card.visible);
  return { version: 1, cards: complete.map((card) => card.id === 'overview'
    ? { ...card, visible: overviewVisible }
    : card.id === 'daily_trend' ? { ...card, visible: false } : card) };
};
