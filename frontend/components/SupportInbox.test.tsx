// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import React from 'react';
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import SupportInbox from './SupportInbox';
import { get, post, put } from '../services/request';
vi.mock('../services/request',()=>({get:vi.fn(),post:vi.fn(),put:vi.fn(),del:vi.fn()}));
afterEach(cleanup);
beforeEach(()=>{
  vi.resetAllMocks();
  vi.mocked(get).mockImplementation(async (url:string)=>{
    if(url==='/support/channels') return [{id:1,name:'负责人手机',type:'bark',enabled:true,config:{},configured_fields:['device_key']}];
    if(url.includes('/notifications')) return url.includes('/A/') ? [{channel_id:1,ai_handoff_enabled:0,confirmed_at:1789282800}] : [];
    return [];
  });
});
it('renders independent shop selector without exposing channel secrets',async()=>{
  render(<SupportInbox accounts={[{id:'A',remark:'店铺A'},{id:'B',remark:'店铺B'}]}/>);
  await screen.findByText('负责人手机');
  expect(screen.getByLabelText('当前店铺')).toHaveValue('A');
  fireEvent.change(screen.getByLabelText('当前店铺'),{target:{value:'B'}});
  await waitFor(()=>expect(get).toHaveBeenCalledWith('/support/accounts/B/notifications'));
  expect(screen.getByText('这个店铺还没有通知方式')).toBeInTheDocument();
});
it('test acceptance is not presented as confirmed phone receipt',async()=>{
  vi.mocked(post).mockResolvedValue({id:'receipt',state:'accepted'});
  render(<SupportInbox accounts={[{id:'A'}]}/>);
  await screen.findByText('负责人手机');
  await waitFor(()=>expect(screen.getByText('测试提醒')).not.toBeDisabled());
  fireEvent.click(screen.getByText('测试提醒'));
  await screen.findByText(/手机收到后再确认/);
  fireEvent.click(screen.getByText('我已收到'));
  await waitFor(()=>expect(post).toHaveBeenCalledWith('/support/receipts/receipt/confirm',{}));
});
it('requires receipt confirmation before enabling takeover alerts',async()=>{
  vi.mocked(get).mockImplementation(async (url:string)=>{
    if(url==='/support/channels') return [{id:1,name:'负责人手机',type:'bark',enabled:true,config:{},configured_fields:['device_key']}];
    return [];
  });
  render(<SupportInbox accounts={[{id:'A'}]}/>);
  await screen.findByText('这个店铺还没有通知方式');
  expect(put).not.toHaveBeenCalled();
});
it('clears the previous store editor when switching stores',async()=>{
  render(<SupportInbox accounts={[{id:'A',remark:'店铺A'},{id:'B',remark:'店铺B'}]}/>);
  await screen.findByText('负责人手机');
  fireEvent.click(screen.getByText('编辑配置'));
  expect(screen.getByText('编辑通知方式')).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('当前店铺'),{target:{value:'B'}});
  await waitFor(()=>expect(screen.queryByText('编辑通知方式')).not.toBeInTheDocument());
});
it('offers an existing configured channel for one-click binding',async()=>{
  render(<SupportInbox accounts={[{id:'B'}]}/>);
  await screen.findByText('负责人手机');
  expect(screen.getByText('可绑定渠道（已有配置）')).toBeInTheDocument();
  fireEvent.click(screen.getByText('绑定当前店铺'));
  await waitFor(()=>expect(put).toHaveBeenCalledWith('/support/accounts/B/notifications',{channel_id:1,ai_handoff_enabled:false}));
});
