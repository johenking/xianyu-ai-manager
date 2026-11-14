import React, { useState } from 'react';
import { KeyRound, Loader2 } from 'lucide-react';
import { generateInviteCodes } from '../services/api';
import { InlineNotice } from './ui/StatusControls';
import { WorkSurface } from './ui/ProtectedPage';

const InviteCodeManagement: React.FC = () => {
  const [count, setCount] = useState(1);
  const [unit, setUnit] = useState<'permanent' | 'months' | 'days'>('permanent');
  const [value, setValue] = useState(0);
  const [shopLimit, setShopLimit] = useState(1);
  const [codes, setCodes] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);

  const generate = async () => {
    if (busy) return;
    setBusy(true); setCodes([]); setNotice(null);
    try {
      const result = await generateInviteCodes({ count, validity_unit: unit, validity_value: unit === 'permanent' ? 0 : value, shop_limit: shopLimit });
      setCodes(result.codes);
      setNotice({ tone: 'success', text: `已生成 ${result.codes.length} 个兑换码；明文仅在本次显示。` });
    } catch (error) {
      setNotice({ tone: 'error', text: error instanceof Error ? error.message : '生成失败' });
    } finally { setBusy(false); }
  };

  return <WorkSurface className="space-y-4 p-5 sm:p-7">
    <div><h3 className="text-lg font-extrabold text-gray-900">兑换码生成</h3><p className="mt-1 text-sm text-gray-500">仅主监控台管理员可生成；子站只负责兑换和查询。</p></div>
    {notice ? <InlineNotice tone={notice.tone}>{notice.text}</InlineNotice> : null}
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <label className="text-sm font-bold text-gray-800">数量<input aria-label="兑换码数量" type="number" min={1} max={500} value={count} onChange={(event) => setCount(Math.max(1, Math.min(500, Number(event.target.value) || 1)))} className="ios-input mt-2 h-10 w-full rounded-xl px-3 font-normal" /></label>
      <label className="text-sm font-bold text-gray-800">有效期<select aria-label="有效期单位" value={unit} onChange={(event) => setUnit(event.target.value as typeof unit)} className="ios-input mt-2 h-10 w-full rounded-xl px-3 font-normal"><option value="permanent">永久</option><option value="months">自然月</option><option value="days">天</option></select></label>
      <label className="text-sm font-bold text-gray-800">时长<input aria-label="有效期时长" disabled={unit === 'permanent'} type="number" min={1} max={120} value={unit === 'permanent' ? 0 : value || 1} onChange={(event) => setValue(Math.max(1, Math.min(120, Number(event.target.value) || 1)))} className="ios-input mt-2 h-10 w-full rounded-xl px-3 font-normal disabled:bg-gray-100" /></label>
      <label className="text-sm font-bold text-gray-800">可绑定店铺数<input aria-label="可绑定店铺数" type="number" min={1} max={1000} value={shopLimit} onChange={(event) => setShopLimit(Math.max(1, Math.min(1000, Number(event.target.value) || 1)))} className="ios-input mt-2 h-10 w-full rounded-xl px-3 font-normal" /></label>
    </div>
    <button type="button" onClick={() => void generate()} disabled={busy} className="ios-btn-primary inline-flex h-11 items-center justify-center gap-2 rounded-xl px-5 text-sm font-extrabold">{busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <KeyRound className="h-4 w-4" />}生成兑换码</button>
    {codes.length ? <textarea aria-label="本次生成的兑换码" readOnly value={codes.join('\n')} className="ios-input min-h-32 w-full rounded-xl px-3 py-2 font-mono text-sm" /> : null}
  </WorkSurface>;
};

export default InviteCodeManagement;
