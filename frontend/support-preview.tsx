import React from 'react';
import {createRoot} from 'react-dom/client';
import SupportInbox from './components/SupportInbox';
import './index.css';
const channels=[{id:1,name:'小林的手机',type:'bark',enabled:true,config:{},configured_fields:['device_key']},{id:2,name:'小陈的工作飞书',type:'feishu',enabled:true,config:{},configured_fields:['webhook_url']}];
const task={id:'abcdef0123456789abcdef0123456789',state:'pending',cookie_id:'A',reason:'status_unverified',question:'这笔订单什么时候发货？',created_at:1789282800,evidence:{order_status:'待核实',refresh:'timeout'},receipts:[{channel_id:1,state:'accepted'}]};
window.fetch=async(url,init)=>{
 const u=String(url); let data:any=[];
 if(u==='/support/channels') data=channels;
 else if(u.includes('/notifications'))data=[{channel_id:1,ai_handoff_enabled:1,confirmed_at:1789282800}];
 else if(u.includes('/tasks?'))data=[task];
 else if(u.includes('/tasks/')) {if(init?.method==='POST')task.state=JSON.parse(String(init.body)).action==='claim'?'claimed':'closed';data=task;}
 else if(u.endsWith('/test'))data={id:'receipt',state:'accepted'};
 return new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}});
};
createRoot(document.getElementById('root')!).render(<main className="max-w-5xl mx-auto p-4 sm:p-8 bg-gray-50 min-h-screen"><p className="mb-3 text-sm text-gray-500">隔离测试数据 · 不发送真实通知</p><SupportInbox accounts={[{id:'A',remark:'小林的店铺'},{id:'B',remark:'小陈的店铺'}]}/></main>);
