// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../services/api';
import Dashboard, { getShanghaiClock } from './Dashboard';
import Editor, { DEFAULT_DASHBOARD_LAYOUT, normalizeDashboardLayout } from './DashboardLayoutEditor';
import type { DashboardLayout, DashboardSummary } from '../types';
vi.mock('../services/api', () => ({
 getDashboardSummary:vi.fn(), getValidOrders:vi.fn(), getDashboardInventory:vi.fn(),
 getDashboardLayout:vi.fn(),saveDashboardLayout:vi.fn(),getGlobalDashboardSummary:vi.fn(),getAdminAgentSummary:vi.fn(),
 getTrafficAnalytics:vi.fn(),getBuyerBehaviorAnalytics:vi.fn(),getItemPerformanceAnalytics:vi.fn(),getItemTrafficAnalytics:vi.fn(),getItemMetricStatus:vi.fn(),
}));
vi.mock('./DashboardCharts', () => ({
 HeroTrend:({points}:{points:unknown[]})=><div data-testid="trend-points">{points.length}</div>,
 DashboardProductPerformance:()=> <div>商品表现内容</div>, DashboardPriceDistribution:()=> <div>可选价格分布</div>,
 DashboardAccountContribution:()=> <div>账号贡献内容</div>,
}));
vi.mock('./BusinessInsights',()=>({default:()=> <div>时段或可选分析</div>}));
vi.mock('./SiteOverview',()=>({default:()=> <div>全站经营内容</div>}));
vi.mock('@number-flow/react',()=>({default:({value,'aria-label':label}:{value:number;'aria-label'?:string})=><span aria-label={label}>{value}</span>}));
const summary:DashboardSummary={success:true,scope:'user',range:{start_date:'2026-09-15',end_date:'2026-09-21',previous_start_date:'2026-09-08',previous_end_date:'2026-09-14'},stats:{total_cookies:1,active_cookies:1,total_users:1,total_cards:9999,total_keywords:0,total_orders:2},current:{revenue_stats:{total_amount:20,total_orders:2},daily_stats:[{date:'2026-09-21',amount:20,order_count:2}],item_stats:[],status_stats:[{status:'pending_ship',count:2,amount:20}]},previous:{revenue_stats:{total_amount:0,total_orders:0},daily_stats:[],item_stats:[]},item_names:{}};
const order=()=>Array.from(screen.getByTestId('dashboard-cards').children).map((n)=>n.getAttribute('data-dashboard-card'));
let stored:DashboardLayout;
beforeEach(()=>{vi.resetAllMocks();stored=DEFAULT_DASHBOARD_LAYOUT(false);
 Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'});Object.defineProperty(navigator,'onLine',{configurable:true,value:true});
 vi.mocked(api.getDashboardSummary).mockResolvedValue(summary);vi.mocked(api.getValidOrders).mockResolvedValue([]);
 vi.mocked(api.getDashboardLayout).mockImplementation(async()=>JSON.parse(JSON.stringify(stored)));
 vi.mocked(api.saveDashboardLayout).mockImplementation(async(value)=>{stored=JSON.parse(JSON.stringify(value));return stored;});
 vi.mocked(api.getDashboardInventory).mockResolvedValue({available:12,checked_at:'2026-09-21T01:00:00Z',state:'ready',source:'invite_fulfillment'});
});
afterEach(()=>{cleanup();vi.restoreAllMocks();});
describe('user-owned dashboard layout',()=>{
 it('defaults to today and retains the explicitly selected seven-day range',async()=>{
  vi.mocked(api.getDashboardSummary).mockResolvedValueOnce({ ...summary,
   range:{start_date:'2026-09-21',end_date:'2026-09-21',previous_start_date:'2026-09-20',previous_end_date:'2026-09-20'},
   trend_granularity:'hour',current:{...summary.current,hourly_stats:[{hour:10,order_count:2,amount:20}]}
  });
  render(<Dashboard/>);await screen.findByRole('button',{name:'编辑看板'});
  expect(api.getDashboardSummary).toHaveBeenNthCalledWith(1,{range:'today'},expect.any(AbortSignal));
  expect(screen.getByRole('button',{name:'今天'})).toHaveAttribute('aria-pressed','true');
  expect(order()).toEqual(['overview','timing','product_performance','action_queue','orders']);
  fireEvent.click(screen.getByRole('button',{name:'近7天'}));
  await waitFor(()=>expect(api.getDashboardSummary).toHaveBeenLastCalledWith({range:'7days'},expect.any(AbortSignal)));
  await waitFor(()=>expect(screen.getByTestId('trend-points')).toHaveTextContent('7'));
 });
 it('preserves independent reordered cards after save and remount (refresh)',async()=>{
  const view=render(<Dashboard/>);fireEvent.click(await screen.findByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'上移订单时段'}));
  expect(order()[0]).toBe('timing');
  fireEvent.click(screen.getByRole('button',{name:'保存布局'}));await screen.findByText('已保存');
  expect(order()[0]).toBe('timing');expect(stored.cards[0].id).toBe('timing');
  view.unmount();render(<Dashboard/>);await screen.findByRole('button',{name:'编辑看板'});
  await waitFor(()=>expect(order()[0]).toBe('timing'));
 });
 it('drag-drop preserves order after save',async()=>{
  render(<Dashboard/>);fireEvent.click(await screen.findByRole('button',{name:'编辑看板'}));
  const row=(label:string)=>screen.getByRole('button',{name:'上移'+label}).closest('[role="listitem"]')!;
  fireEvent.dragStart(row('参与统计的订单'));fireEvent.dragOver(row('运营概览'));fireEvent.drop(row('运营概览'));
  expect(order()[0]).toBe('orders');fireEvent.click(screen.getByRole('button',{name:'保存布局'}));
  await screen.findByText('已保存');expect(stored.cards[0].id).toBe('orders');expect(order()[0]).toBe('orders');
 });
 it('hides overview and trend together while preserving the external editor',async()=>{
  render(<Dashboard/>);fireEvent.click(await screen.findByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'隐藏运营概览'}));expect(order()).not.toContain('overview');expect(order()).not.toContain('daily_trend');expect(screen.queryByTestId('trend-points')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button',{name:'完成编辑'}));fireEvent.click(screen.getByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'显示运营概览'}));expect(order()).toContain('overview');
 });
 it('does not overwrite an edit with a delayed GET',async()=>{
  let resolve!:(value:DashboardLayout)=>void;vi.mocked(api.getDashboardLayout).mockImplementationOnce(()=>new Promise(r=>{resolve=r;}));
  render(<Dashboard/>);fireEvent.click(await screen.findByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'上移订单时段'}));
  await act(async()=>resolve(DEFAULT_DASHBOARD_LAYOUT(false)));expect(order()[0]).toBe('timing');
 });
 it('failed save retains the unsaved layout and allows retry',async()=>{
  vi.mocked(api.saveDashboardLayout).mockRejectedValueOnce(new Error('offline'));
  render(<Dashboard/>);fireEvent.click(await screen.findByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'上移订单时段'}));fireEvent.click(screen.getByRole('button',{name:'保存布局'}));
  await screen.findByText('保存失败，请重试');expect(order()[0]).toBe('timing');
  fireEvent.click(screen.getByRole('button',{name:'保存布局'}));await screen.findByText('已保存');expect(order()[0]).toBe('timing');
 });
 it('refuses an old server response that resets order without discarding local edits',async()=>{
  vi.mocked(api.saveDashboardLayout).mockResolvedValueOnce(DEFAULT_DASHBOARD_LAYOUT(false));
  render(<Dashboard/>);fireEvent.click(await screen.findByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'上移订单时段'}));fireEvent.click(screen.getByRole('button',{name:'保存布局'}));
  await screen.findByText('服务器未保留排版，当前改动仍在，请重试');
  expect(order()[0]).toBe('timing');expect(screen.queryByText('已保存')).not.toBeInTheDocument();
 });
 it('restores defaults only on explicit reset and persists them',async()=>{
  stored.cards.reverse();render(<Dashboard/>);fireEvent.click(await screen.findByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'恢复默认'}));expect(order()[0]).toBe('overview');
  fireEvent.click(screen.getByRole('button',{name:'保存布局'}));await screen.findByText('已保存');expect(stored).toEqual(DEFAULT_DASHBOARD_LAYOUT(false));
 });
 it('never requests inventory for an ordinary user',async()=>{render(<Dashboard/>);await screen.findByRole('button',{name:'编辑看板'});expect(api.getDashboardInventory).not.toHaveBeenCalled();expect(screen.queryByText('兑换中心可用卡密')).not.toBeInTheDocument();});
 it('shows bridge inventory, never local cards, for administrators',async()=>{render(<Dashboard isAdmin/>);await screen.findByLabelText('兑换中心可用卡密 12');expect(screen.queryByText('9999')).not.toBeInTheDocument();});
 it('uses east-eight date across UTC midnight',()=>{expect(getShanghaiClock(new Date('2026-09-20T16:00:00Z'))).toEqual({date:'2026-09-21',hour:0});});
 it('normalizes malformed data without changing valid submitted order',()=>{
  const layout=DEFAULT_DASHBOARD_LAYOUT(false);layout.cards.reverse();expect(normalizeDashboardLayout(layout,false)).toEqual(layout);
  expect(normalizeDashboardLayout({version:1,cards:[{id:'__proto__',visible:true}]},false)).toEqual(DEFAULT_DASHBOARD_LAYOUT(false));
 });
 it('keyboard buttons cross the hidden admin-only row correctly',()=>{
  const changed=vi.fn();render(<Editor layout={DEFAULT_DASHBOARD_LAYOUT(false)} isAdmin={false} saving={false} status="" onChange={changed} onSave={()=>{}} onReset={()=>{}}/>);
  fireEvent.click(screen.getByRole('button',{name:'下移参与统计的订单'}));
  const visible=changed.mock.calls[0][0].cards.filter((x:{id:string})=>x.id!=='site_overview'&&x.id!=='daily_trend').map((x:{id:string})=>x.id);
  expect(visible.indexOf('orders')).toBeGreaterThan(visible.indexOf('buyer_behavior'));
 });
 it('contains date controls, four metrics and trend inside one overview',async()=>{
  render(<Dashboard/>);await screen.findByTestId('trend-points');
  const hero=screen.getByLabelText('运营概览');
  expect(hero).toContainElement(screen.getByRole('button',{name:'今天'}));
  expect(hero).toContainElement(screen.getByLabelText('今日营收 ¥20.00'));
  expect(hero).toContainElement(screen.getByTestId('trend-points'));
  expect(document.querySelectorAll('[data-overview-whole]')).toHaveLength(1);
  expect(document.querySelector('[data-dashboard-card="daily_trend"]')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'编辑看板'}));
  expect(screen.queryByRole('button',{name:'上移近七日趋势'})).not.toBeInTheDocument();
 });
 it('projects legacy trend-only visibility into the whole overview without automatic PUT',async()=>{
  stored.cards=stored.cards.map(c=>({...c,visible:c.id==='daily_trend'}));
  render(<Dashboard/>);await screen.findByTestId('trend-points');
  expect(order()).toEqual(['overview']);expect(api.saveDashboardLayout).not.toHaveBeenCalled();
 });
 it('moves and saves the whole overview including its embedded chart',async()=>{
  render(<Dashboard/>);await screen.findByTestId('trend-points');
  fireEvent.click(screen.getByRole('button',{name:'编辑看板'}));
  fireEvent.click(screen.getByRole('button',{name:'下移运营概览'}));
  fireEvent.click(screen.getByRole('button',{name:'保存布局'}));await screen.findByText('已保存');
  expect(order()[1]).toBe('overview');
  expect(screen.getByLabelText('运营概览')).toContainElement(screen.getByTestId('trend-points'));
  expect(stored.cards.find(c=>c.id==='daily_trend')?.visible).toBe(false);
 });

});
