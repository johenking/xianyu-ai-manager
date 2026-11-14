import React, { useCallback, useEffect, useState } from 'react';
import { Bell, RefreshCw } from 'lucide-react';
import { del, get, post, put } from '../services/request';
import { InlineNotice } from './ui/StatusControls';
import { WorkSurface } from './ui/ProtectedPage';

type Account = { id: string; remark?: string };
type Channel = { id: number; name: string; type: string; enabled: boolean; config: Record<string, string | number>; configured_fields: string[] };
type Binding = { channel_id: number; ai_handoff_enabled: number; confirmed_at: number | null };
type Task = { id: string; cookie_id?: string; state: string; reason: string; question: string; created_at: number; evidence?: unknown; resolution?: string; receipts?: {channel_id: number; state: string}[] };
const fields: Record<string, [string, string][]> = {
  bark: [['server_url','推送服务地址（默认 api.day.app）'],['device_key','手机设备密钥']],
  feishu: [['webhook_url','飞书机器人 Webhook']],
  dingtalk: [['webhook_url','钉钉机器人 Webhook'],['secret','签名密钥（如已启用）']],
  telegram: [['bot_token','机器人 Token'],['chat_id','接收会话 ID']],
  email: [['smtp_server','SMTP 服务器'],['smtp_port','SMTP 端口'],['email_user','发件邮箱'],['email_password','邮箱授权码'],['recipient_email','接收邮箱']],
};
const names: Record<string,string> = { bark:'手机推送（Bark）',feishu:'飞书',dingtalk:'钉钉',telegram:'Telegram',email:'邮箱' };
const reasons: Record<string,string> = { buyer_requested:'买家要求人工',selection_failed:'订单待确认',status_unverified:'状态待核实',ownership_mismatch:'订单归属待核实',repeated_question:'反复追问',action_requested:'售后操作',fulfillment_unverified:'履约进度待核实' };
const states: Record<string,string> = { pending:'待处理',claimed:'处理中',closed:'已关闭',sending:'发送中／待确认',accepted:'渠道已受理',failed:'发送失败',ambiguous:'发送结果未确认' };
const button = 'min-h-11 rounded-xl border border-gray-200 px-4 py-2 text-sm font-semibold disabled:opacity-50';
const input = 'mt-1 w-full min-h-11 rounded-xl border border-gray-200 px-3 py-2 bg-white';

export default function SupportInbox({ accounts }: { accounts: Account[] }) {
  const [cookie, setCookie] = useState(accounts[0]?.id || '');
  const [channels,setChannels] = useState<Channel[]>([]);
  const [bindings,setBindings] = useState<Binding[]>([]);
  const [tasks,setTasks] = useState<Task[]>([]);
  const [detail,setDetail] = useState<Task | null>(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const [editing,setEditing] = useState<Channel | null>(null);
  const [showEditor,setShowEditor] = useState(false);
  const [type,setType] = useState('bark');
  const [name,setName] = useState('');
  const [config,setConfig] = useState<Record<string,string | number>>({});
  const [receipt,setReceipt] = useState<{id: string; state: string} | null>(null);
  const [resolution,setResolution] = useState('');
  const reload = useCallback(async () => {
    if (!cookie) return;
    const [c,b,t] = await Promise.all([
      get<Channel[]>('/support/channels'),get<Binding[]>(`/support/accounts/${encodeURIComponent(cookie)}/notifications`),
      get<Task[]>('/support/tasks',{cookie_id:cookie}),
    ]);
    setChannels(c); setBindings(b); setTasks(t);
  },[cookie]);
  const act = async (fn: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(true);setError('');
    try { await fn(); await reload(); } catch (e) { setError(e instanceof Error ? e.message : '操作失败，请重试'); }
    finally { setBusy(false); }
  };
  useEffect(() => {
    let current=true; setBusy(true);setError('');setDetail(null);setResolution('');
    (async () => {
      await reload();
      const linked = /^#support=([a-f0-9]{32})$/.exec(location.hash)?.[1];
      if (linked) {
        const task = await get<Task>(`/support/tasks/${linked}`);
        if (!current) return;
        if (task.cookie_id && task.cookie_id !== cookie) { setCookie(task.cookie_id); return; }
        setDetail(task);
        history.replaceState(null, '', location.pathname + location.search);
      }
    })().catch(e => { if(current) setError(e.message); }).finally(()=>{ if(current) setBusy(false); });
    return ()=>{ current=false; };
  },[reload]);
  const visibleChannels = channels.filter(channel => bindings.some(binding => binding.channel_id === channel.id));
  const availableChannels = channels.filter(channel => !bindings.some(binding => binding.channel_id === channel.id));
  const resetEditor = () => { setEditing(null); setShowEditor(false); setName(''); setConfig({}); };
  const handleStoreChange = (next: string) => { setCookie(next); resetEditor(); setReceipt(null); setDetail(null); };
  return <WorkSurface className="p-4 sm:p-6 space-y-5">
    <header className="flex items-start justify-between gap-3"><div><p className="text-xs font-bold uppercase tracking-[0.16em] text-gray-400">运营分流</p><h3 className="mt-1 font-bold text-xl flex items-center gap-2"><Bell className="w-5 h-5"/>通知与人工待办</h3><p className="text-sm text-gray-500 mt-1">先选店铺，再配置这个店铺的接收方式。</p></div><button aria-label="刷新通知与待办" className={button} disabled={busy} onClick={()=>void act(reload)}><RefreshCw className="w-4 h-4"/></button></header>
    {error && <InlineNotice tone="error">{error}</InlineNotice>}
    <section className="rounded-2xl border border-gray-100 bg-gray-50/80 p-4 sm:p-5"><div className="flex items-center gap-3"><span className="flex h-8 w-8 items-center justify-center rounded-lg bg-gray-900 text-sm font-bold text-white">1</span><div><p className="text-xs font-bold text-gray-400">第一步</p><h4 className="font-bold text-gray-900">选择店铺</h4></div></div><label className="mt-4 block text-sm font-semibold text-gray-700">要配置哪个店铺？<select aria-label="当前店铺" className={input} value={cookie} disabled={busy} onChange={e=>handleStoreChange(e.target.value)}>{accounts.map(a=><option key={a.id} value={a.id}>{a.remark || a.id}</option>)}</select></label><p className="mt-2 text-xs text-gray-500">下面的通知方式只作用于当前选中的店铺。</p></section>
    <section className="rounded-2xl border border-gray-100 bg-white"><div className="flex flex-col gap-3 border-b border-gray-100 p-4 sm:flex-row sm:items-center sm:justify-between sm:p-5"><div className="flex items-center gap-3"><span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FFE815] text-sm font-bold text-gray-900">2</span><div><p className="text-xs font-bold text-gray-400">第二步</p><h4 className="font-bold text-gray-900">选择通知方式</h4></div></div><button className={button} onClick={()=>{setEditing(null);setName('');setConfig({});setType('bark');setShowEditor(true);}}>＋ 创建新的通知方式</button></div>
      <div className="divide-y divide-gray-100 px-4 sm:px-5">{!visibleChannels.length && <div className="py-8 text-center"><p className="font-semibold text-gray-800">这个店铺还没有通知方式</p><p className="mt-1 text-sm text-gray-500">从下方“可绑定渠道”选择已有配置，或创建新的通知方式。</p></div>}{visibleChannels.map(c=>{const binding=bindings.find(b=>b.channel_id===c.id);return <div key={c.id} className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between"><div><p className="font-bold text-gray-900">{c.name}</p><p className="mt-1 text-xs text-gray-500">{names[c.type]||c.type} · {c.enabled?'已启用':'已停用'} · {binding?.confirmed_at?'已确认收件':'先测试并确认收件'}</p></div><div className="flex flex-wrap items-center gap-2"><button className={button} disabled={busy} onClick={()=>{setEditing(c);setShowEditor(true);setName(c.name);setType(c.type);setConfig(c.config);setReceipt(null);}}>编辑配置</button><button className={button} disabled={busy||!c.enabled} onClick={()=>void act(async()=>{setReceipt(await post(`/support/channels/${c.id}/test`,{}));})}>测试提醒</button><button className={button} disabled={busy} onClick={()=>void act(()=>del(`/support/accounts/${encodeURIComponent(cookie)}/notifications/${c.id}`))}>解绑当前店铺</button><label className="inline-flex min-h-11 items-center gap-2 text-sm"><input type="checkbox" disabled={busy||!c.enabled||!binding?.confirmed_at} checked={!!binding?.ai_handoff_enabled} onChange={e=>void act(()=>put(`/support/accounts/${encodeURIComponent(cookie)}/notifications`,{channel_id:c.id,ai_handoff_enabled:e.target.checked}))}/>接管提醒</label></div></div>;})}{!!availableChannels.length && <div className="border-t border-gray-100 py-4"><p className="mb-3 text-xs font-bold uppercase tracking-wide text-gray-400">可绑定渠道（已有配置）</p><div className="space-y-2">{availableChannels.map(c=><div key={c.id} className="flex flex-col gap-2 rounded-xl border border-dashed border-gray-200 p-3 sm:flex-row sm:items-center sm:justify-between"><div><p className="font-semibold text-gray-800">{c.name}</p><p className="text-xs text-gray-500">{names[c.type]||c.type} · {c.enabled?'已启用':'已停用'} · 配置已保存</p></div><button className={button} disabled={busy||!c.enabled} onClick={()=>void act(()=>put(`/support/accounts/${encodeURIComponent(cookie)}/notifications`,{channel_id:c.id,ai_handoff_enabled:false}))}>绑定当前店铺</button></div>)}</div></div>}</div>
    </section>
    {receipt && <div className="rounded-xl border border-blue-100 bg-blue-50 p-3 text-sm flex flex-wrap gap-3 items-center"><span>{states[receipt.state]||receipt.state}。手机收到后再确认。</span><button className={button} disabled={busy||receipt.state!=='accepted'} onClick={()=>void act(async()=>{await post(`/support/receipts/${receipt.id}/confirm`,{});setReceipt(null);})}>我已收到</button></div>}
    {showEditor && <section className="rounded-2xl border border-gray-100 bg-gray-50/70 p-4 sm:p-5"><div className="flex items-center justify-between gap-3"><div><p className="text-xs font-bold text-gray-400">配置当前店铺的接收端</p><h4 className="mt-1 font-bold text-gray-900">{editing?'编辑通知方式':'添加通知方式'}</h4></div><button className={button} type="button" onClick={resetEditor}>取消</button></div><form className="mt-4 space-y-3" onSubmit={e=>{e.preventDefault();void act(async()=>{const data={name,type,config};if(editing) await put(`/support/channels/${editing.id}`,{...data,enabled:editing.enabled});else {const created=await post<{id:number}>('/support/channels',data);if(created?.id) await put(`/support/accounts/${encodeURIComponent(cookie)}/notifications`,{channel_id:created.id,ai_handoff_enabled:false});}resetEditor();});}}><p className="text-xs text-gray-500">密钥只写入服务器，不会回显。推荐手机推送（Bark）作为个人接收端。</p><label className="block text-sm">接收端名称<input className={input} value={name} maxLength={80} required onChange={e=>setName(e.target.value)}/></label><label className="block text-sm">通知方式<select className={input} value={type} disabled={!!editing} onChange={e=>{setType(e.target.value);setConfig({});}}>{Object.entries(names).map(([key,v])=><option key={key} value={key}>{v}</option>)}</select></label>{(fields[type]||[]).map(([key,label])=><label key={key} className="block text-sm">{label}<input className={input} type={/key|token|secret|password|webhook/.test(key)?'password':'text'} value={config[key]??''} placeholder={editing?.configured_fields.includes(key)?'已配置；留空保留':''} autoComplete="off" onChange={e=>setConfig({...config,[key]:e.target.value})}/></label>)}{editing&&<label className="flex gap-2 text-sm"><input type="checkbox" checked={editing.enabled} onChange={e=>setEditing({...editing,enabled:e.target.checked})}/>启用此渠道</label>}<button className="min-h-11 rounded-xl bg-gray-900 px-5 py-2 text-sm font-bold text-white disabled:opacity-50" disabled={busy||!name.trim()} type="submit">保存并绑定当前店铺</button></form></section>}
    <section className="rounded-2xl border border-gray-100 bg-white"><div className="border-b border-gray-100 p-4 sm:p-5"><p className="text-xs font-bold text-gray-400">第三步</p><h4 className="mt-1 font-bold text-gray-900">处理人工待办</h4></div><div className="px-4 sm:px-5">{!tasks.length&&<p className="py-6 text-sm text-gray-500">当前店铺暂无人工待办。</p>}<div className="divide-y divide-gray-100">{tasks.map(t=><button key={t.id} disabled={busy} className="w-full py-4 text-left hover:bg-gray-50" onClick={()=>void act(async()=>{setDetail(await get<Task>(`/support/tasks/${t.id}`));setResolution('');})}><span className="text-xs text-gray-500">{states[t.state]} · {new Date(t.created_at*1000).toLocaleString()}</span><p className="mt-1 font-semibold">{reasons[t.reason]||t.reason}</p><p className="mt-1 text-sm text-gray-600 break-words">{t.question}</p></button>)}</div>{detail&&<div className="my-4 rounded-xl bg-gray-50 p-4 space-y-3"><h5 className="font-bold">待办详情</h5><p className="break-words text-sm">{detail.question}</p><pre className="whitespace-pre-wrap break-all text-xs">{JSON.stringify(detail.evidence,null,2)}</pre><p className="text-xs">通知：{detail.receipts?.map(r=>`${states[r.state]}（渠道 ${r.channel_id}）`).join('；')||'未配置接管提醒渠道'}</p>{detail.state!=='closed'&&<><label className="block text-sm">处理结果<textarea className={input} value={resolution} onChange={e=>setResolution(e.target.value)} maxLength={600}/></label><div className="flex flex-wrap gap-2"><button className={button} disabled={busy} onClick={()=>void act(async()=>setDetail(await post(`/support/tasks/${detail.id}`,{action:'claim'})))}>领取处理</button><button className={button} disabled={busy||!resolution.trim()} onClick={()=>void act(async()=>setDetail(await post(`/support/tasks/${detail.id}`,{action:'close',resolution})))}>关闭待办并恢复会话</button></div></>}</div>}</div></section>
  </WorkSurface>;
}
