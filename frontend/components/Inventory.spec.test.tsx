// @vitest-environment jsdom
import React from 'react';
import {act,cleanup,render,screen} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
import {getDashboardInventory} from '../services/api';
import {useDashboardInventory,INVENTORY_REFRESH_MS} from './useDashboardInventory';
vi.mock('../services/api',()=>({getDashboardInventory:vi.fn()}));
const Probe=({admin=true}:{admin?:boolean})=>{const {inventory}=useDashboardInventory(admin);return <output data-testid="inventory">{JSON.stringify(inventory)}</output>;};
const value=()=>JSON.parse(screen.getByTestId('inventory').textContent||'null');
beforeEach(()=>{vi.resetAllMocks();vi.useFakeTimers();Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'});Object.defineProperty(navigator,'onLine',{configurable:true,value:true});vi.mocked(getDashboardInventory).mockResolvedValue({available:12,checked_at:'2026-09-21T01:00:00Z',state:'ready',source:'invite_fulfillment'});});
afterEach(()=>{cleanup();vi.useRealTimers();});
it('polls after 30 seconds',async()=>{render(<Probe/>);await act(async()=>{});expect(value().available).toBe(12);await act(async()=>{await vi.advanceTimersByTimeAsync(INVENTORY_REFRESH_MS);});expect(getDashboardInventory).toHaveBeenCalledTimes(2);});
it('retains last value and timestamp on transport failure',async()=>{vi.mocked(getDashboardInventory).mockRejectedValueOnce(new Error('first'));render(<Probe/>);await act(async()=>{});expect(value()).toMatchObject({state:'error',available:null});await act(async()=>{await vi.advanceTimersByTimeAsync(30_000);});const prior=value();vi.mocked(getDashboardInventory).mockRejectedValueOnce(new Error('broken'));await act(async()=>{await vi.advanceTimersByTimeAsync(30_000);});expect(value()).toEqual({...prior,state:'stale'});});
it('does not request while hidden and aborts on unmount',async()=>{Object.defineProperty(document,'visibilityState',{configurable:true,value:'hidden'});const view=render(<Probe/>);await act(async()=>{await vi.advanceTimersByTimeAsync(60_000);});expect(getDashboardInventory).not.toHaveBeenCalled();Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'});await act(async()=>document.dispatchEvent(new Event('visibilitychange')));expect(getDashboardInventory).toHaveBeenCalledTimes(1);const signal=vi.mocked(getDashboardInventory).mock.calls[0][0];view.unmount();expect(signal?.aborted).toBe(true);});
it('rejects malformed timestamps and fractional stock',async()=>{vi.mocked(getDashboardInventory).mockResolvedValueOnce({available:1.5,checked_at:'bad',state:'ready',source:'invite_fulfillment'});render(<Probe/>);await act(async()=>{});expect(value()).toMatchObject({state:'error',available:null});});
it('never overlaps pending requests',async()=>{vi.mocked(getDashboardInventory).mockImplementation(()=>new Promise(()=>{}));render(<Probe/>);await act(async()=>{await vi.advanceTimersByTimeAsync(120_000);window.dispatchEvent(new Event('online'));});expect(getDashboardInventory).toHaveBeenCalledTimes(1);});
