#!/usr/bin/env python3
"""以合成数据库和实际前端构建验证结算逐字输入；真实 iPhone 键盘不由模拟冒充。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import mimetypes
from pathlib import Path
import re
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'outputs/settlement-mobile-20260915'
ORIGIN = 'https://settlement.local.test'


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--static-dir', type=Path, required=True)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    parser.add_argument('--baseline-only', action='store_true')
    parser.add_argument('--label', default='ui')
    args = parser.parse_args()
    static = args.static_dir.resolve()
    assert (static / 'index.html').is_file()
    assets = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    def static_hashes():
        return {name: hashlib.sha256((static / name).read_bytes()).hexdigest() for name in ['index.html'] + assets}
    evidence = ROOT / (args.label + '-' + datetime.now(timezone.utc).strftime('%H%M%S'))
    evidence.mkdir(parents=True, exist_ok=False)
    from playwright.sync_api import sync_playwright, expect
    legacy = load(PROJECT / 'ops/verify_settlement_workspace_ui.py', 'mobile_fixture')
    dashboard = load(PROJECT / 'ops/verify_item_knowledge_restore_ui.py', 'mobile_dashboard')
    remote = legacy.RemoteFixture(evidence)
    generator = remote.fixture_generator()
    report = {'status': 'FAIL', 'browser': args.browser, 'synthetic_data_only': True,
              'real_iphone_keyboard_tested': False, 'production_mounts': False,
              'fixture_network': 'none', 'fixture_image_id': remote.image_id,
              'static_dir': str(static), 'static_hashes': static_hashes(), 'checks': {}}
    requests, errors, transfers, external = [], [], [], []
    dropped = False
    browser = context = page = None
    try:
        fixture = next(generator)
        client, db = fixture['client'], fixture['db']

        def request(method, path, data=None):
            response = client.request(method, path, content=json.dumps(data) if data is not None else None)
            assert response.status_code == 200, (path, response.status_code, response.text[:300])
            return response.json()

        if args.baseline_only:
            # 旧版只需准备可收款账单，随后在真实输入事件中重现失焦。
            accounts = request('GET', '/api/settlements/bootstrap')['accounts']
            for account in accounts:
                is_a = account['account_name'].endswith('A')
                payload = {'period_start': fixture['start'], 'polish_fee_cents': 10000 if is_a else 5000,
                           'exclusion': {'mode': 'manual', 'manual_amount_cents': 20000 if is_a else 5000, 'manual_note': '合成验收'}}
                preview = request('POST', f"/api/settlements/accounts/{account['account_id']}/periods/preview", payload)['preview']
                bill = request('POST', '/api/settlements/periods', {**payload, 'account_id': account['account_id'],
                               'source_revision': preview['source']['source_revision'], 'source_fingerprint': preview['source']['source_fingerprint']})['bill']
                request('POST', f"/api/settlements/periods/{bill['id']}/confirm", {'bill_revision': bill['revision'],
                        'source_revision': bill['source']['source_revision'], 'source_fingerprint': bill['source']['source_fingerprint']})

        def route_request(route):
            nonlocal dropped
            incoming = route.request
            url = urlsplit(incoming.url)
            path = url.path
            if url.netloc != 'settlement.local.test':
                external.append(url.netloc)
                route.abort('blockedbyclient')
                return
            if path.startswith('/api/settlements'):
                response = client.request(incoming.method, path + ('?' + url.query if url.query else ''), content=incoming.post_data)
                requests.append({'method': incoming.method, 'path': path, 'status': response.status_code})
                if path.endswith('/transfers') and incoming.method == 'POST':
                    transfers.append(json.loads(incoming.post_data))
                    if response.status_code == 200 and not dropped:
                        dropped = True
                        route.abort('failed')
                        return
                route.fulfill(status=response.status_code, content_type='application/json', body=response.content)
                return
            if path == '/verify':
                route.fulfill(json={'authenticated': True, 'user_id': fixture['owner'], 'username': '合成手机验收', 'is_admin': False})
                return
            if path == '/api/dashboard/summary':
                route.fulfill(json=dashboard._dashboard_summary())
                return
            if path == '/analytics/orders/valid':
                route.fulfill(json={'orders': []})
                return
            if path in ('/cookies/details', '/cards'):
                route.fulfill(json=[])
                return
            relative = 'index.html' if path in ('/', '/login') else path.removeprefix('/static/').lstrip('/')
            asset = (static / relative).resolve()
            if not asset.is_relative_to(static) or not asset.is_file():
                route.fulfill(status=404, body='Not found')
                return
            kind = 'application/javascript' if asset.suffix == '.js' else mimetypes.guess_type(asset.name)[0] or 'application/octet-stream'
            route.fulfill(status=200, content_type=kind, body=asset.read_bytes())

        with sync_playwright() as engine:
            browser = getattr(engine, args.browser).launch(headless=True)
            context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN', accept_downloads=True,
                                          has_touch=True, device_scale_factor=1)
            context.route('**/*', route_request)
            context.add_init_script("localStorage.setItem('auth_token','synthetic-mobile-verification');")
            page = context.new_page()
            page.set_default_timeout(15000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(ORIGIN, wait_until='domcontentloaded')
            page.get_by_role('button', name='结算中心', exact=True).click()
            expect(page.get_by_text('示例账号 A', exact=True).first).to_be_visible()

            def frames():
                page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')

            def measure():
                return page.evaluate('''() => ({viewport:innerWidth, document:document.documentElement.scrollWidth,
                  fields:[...document.querySelectorAll('input:not([type=checkbox]),select,textarea')]
                    .filter(e=>e.getClientRects().length && !e.disabled).map(e=>({label:e.getAttribute('aria-label')||e.placeholder,
                      font:parseFloat(getComputedStyle(e).fontSize),height:e.getBoundingClientRect().height,
                      left:e.getBoundingClientRect().left,right:e.getBoundingClientRect().right})),
                  tables:[...document.querySelectorAll('table')].filter(e=>e.getClientRects().length)
                    .map(e=>({width:e.getBoundingClientRect().width, parent:e.parentElement.clientWidth}))})''')

            def type_text(field, value):
                field.click()
                page.keyboard.press('ControlOrMeta+A')
                page.keyboard.press('Backspace')
                frames()
                # 每个字符都直接送当前键盘焦点，不使用会自动重新聚焦的 locator.press。
                for char in value:
                    page.keyboard.insert_text(char)
                    frames()
                    assert field.evaluate('(e)=>document.activeElement===e'), '逐字输入后失去焦点'
                expect(field).to_have_value(value)
                assert field.evaluate('(e)=>e.selectionStart===e.value.length'), '输入光标异常'

            page.set_viewport_size({'width': 390, 'height': 844})
            frames()
            if args.baseline_only:
                report['before_metrics'] = measure()
                page.get_by_role('button', name='登记合并转款', exact=True).first.click()
                target = page.get_by_label('本次实际转款', exact=True)
                expect(target).to_be_visible()
                frames()
                target.click()
                page.keyboard.type('123.45', delay=70)
                frames()
                report['baseline_observation'] = target.evaluate('''e=>({value:e.value,font:parseFloat(getComputedStyle(e).fontSize),
                   focused:document.activeElement===e, active:document.activeElement?.getAttribute('aria-label')})''')
                observed = report['baseline_observation']
                assert observed['value'] != '123.45' or not observed['focused'], '此浏览器未复现旧版失焦'
                page.screenshot(path=str(evidence / 'baseline-transfer-focus.png'), animations='disabled')
                report['status'] = 'BASELINE_REPRODUCED'
            else:
                first = page.get_by_label('示例账号 A 擦亮费', exact=True)
                expect(first).to_have_value('')
                expect(page.get_by_label('选择账号 示例账号 A', exact=True)).to_be_disabled()
                # 编辑输入发生的同时，资料待补筛选资格应保持，不丢失节点。
                page.get_by_label('筛选本期结算状态', exact=True).select_option('missing')
                first.evaluate('(e)=>window.__editedField=e')
                type_text(first, '0')
                assert first.evaluate('(e)=>e===window.__editedField')
                expect(page.get_by_label('选择账号 示例账号 A', exact=True)).to_be_enabled()
                report['checks']['missing_filter_keeps_edited_row'] = True
                page.get_by_label('筛选本期结算状态', exact=True).select_option('all')
                for account, fee, unrelated in [('A', '100.00', '200.00'), ('B', '50.00', '50.00')]:
                    type_text(page.get_by_label(f'示例账号 {account} 擦亮费', exact=True), fee)
                    page.get_by_label(f'示例账号 {account} 无关收入方式', exact=True).select_option('manual')
                    type_text(page.get_by_label(f'示例账号 {account} 手工无关净收入', exact=True), unrelated)
                    type_text(page.get_by_label(f'示例账号 {account} 无关收入备注', exact=True), '本期核对：合成商品收入')
                note = page.get_by_label('示例账号 A 无关收入备注', exact=True)
                note.click()
                note.evaluate('(e)=>e.setSelectionRange(2,2)')
                page.keyboard.insert_text('人工')
                frames()
                assert note.evaluate('(e)=>e.selectionStart===4 && document.activeElement===e')
                report['checks']['sequential_decimal_chinese_and_caret'] = True
                note.evaluate('(e)=>window.__rotationField=e')
                metrics = {}
                for width, height in [(320, 740), (360, 800), (375, 812), (390, 844), (430, 932), (844, 390), (1024, 800), (1440, 1000)]:
                    page.set_viewport_size({'width': width, 'height': height})
                    frames()
                    value = measure()
                    assert value['document'] <= width + 1, value
                    if width < 1024:
                        assert all(f['font'] >= 16 and f['height'] >= 43 for f in value['fields']), value
                        assert all(f['left'] >= -1 and f['right'] <= width + 1 for f in value['fields']), value
                        assert all(t['width'] <= t['parent'] + 1 for t in value['tables']), value
                    assert note.evaluate('(e)=>e===window.__rotationField && e.value.includes("人工")')
                    metrics[str(width)] = value
                report['viewports'] = metrics
                report['checks']['rotation_preserves_input_node'] = True
                page.screenshot(path=str(evidence / 'desktop-current.png'), full_page=True, animations='disabled')
                page.set_viewport_size({'width': 390, 'height': 844})
                page.evaluate('window.scrollTo({top:0,behavior:"instant"})')
                frames()
                page.screenshot(path=str(evidence / 'mobile-current.png'), full_page=True, animations='disabled')
                for account in ('A', 'B'):
                    page.get_by_label(f'选择账号 示例账号 {account}', exact=True).check()
                page.get_by_role('button', name=re.compile(r'预览并保存\s*2\s*草稿')).click()
                page.get_by_role('button', name='开始核对', exact=True).click()
                review = page.get_by_role('dialog', name='最终金额核对', exact=True)
                expect(review).to_be_visible()
                assert db.execute("SELECT COUNT(*) FROM settlement_bills WHERE status='confirmed'").fetchone()[0] == 0
                page.screenshot(path=str(evidence / 'mobile-final-review.png'), animations='disabled')
                review.get_by_role('button', name=re.compile(r'确认以上.*2.*账单')).click()
                expect(review.get_by_text('已确认', exact=True)).to_have_count(2)
                review.get_by_role('button', name='关闭核对单', exact=True).click()
                trigger = page.get_by_role('button', name='登记合并转款', exact=True).first
                trigger.scroll_into_view_if_needed()
                frames()
                before_scroll = page.evaluate('({x:scrollX,y:scrollY})')
                trigger.click()
                transfer = page.get_by_role('dialog', name='登记合并转款', exact=True)
                amount = transfer.get_by_label('本次实际转款', exact=True)
                expect(amount).to_be_visible()
                frames()
                type_text(amount, '600.00')
                type_text(transfer.get_by_label('合并转款备注', exact=True), '合成到账备注')
                expect(transfer.get_by_label('示例账号 A 本次分配')).to_have_value('550.00')
                expect(transfer.get_by_label('示例账号 B 本次分配')).to_have_value('50.00')
                report['checks']['transfer_typing_keeps_focus'] = True
                # 模拟仅可见视口缩小的浏览器事件，明确区别于真实系统软键盘。
                page.evaluate('''() => {
                  const v=window.visualViewport;
                  window.__mobileViewportDescriptors={};
                  for (const [key,value] of Object.entries({height:420,offsetTop:12,scale:1})) {
                    window.__mobileViewportDescriptors[key]=Object.getOwnPropertyDescriptor(v,key);
                    Object.defineProperty(v,key,{value,configurable:true});
                  }
                  v.dispatchEvent(new Event('resize'));
                }''')
                frames()
                overlay = page.locator('[data-settlement-modal-overlay]')
                assert overlay.evaluate('e=>Math.abs(e.getBoundingClientRect().height-420)<=1')
                allocation = transfer.get_by_label('示例账号 B 本次分配')
                allocation.evaluate('e=>e.focus({preventScroll:true})')
                frames()
                assert allocation.evaluate('''e=>{
                  const body=e.closest('.settlement-modal-body').getBoundingClientRect(), r=e.getBoundingClientRect();
                  return r.top>=body.top && r.bottom<=body.bottom;
                }'''), '可见视口单独缩小时未显示当前输入'
                before_pinch = overlay.get_attribute('style')
                page.evaluate('''() => {
                  Object.defineProperty(visualViewport,'scale',{value:1.5,configurable:true});
                  Object.defineProperty(visualViewport,'height',{value:280,configurable:true});
                  visualViewport.dispatchEvent(new Event('resize'));
                }''')
                frames()
                assert overlay.get_attribute('style') == before_pinch, '主动缩放时不应强制重排'
                page.evaluate('''() => {
                  for (const [key,value] of Object.entries(window.__mobileViewportDescriptors)) {
                    if(value) Object.defineProperty(visualViewport,key,value); else delete visualViewport[key];
                  }
                  delete window.__mobileViewportDescriptors;
                  visualViewport.dispatchEvent(new Event('resize'));
                }''')
                frames()
                report['checks']['simulated_visual_viewport_and_pinch'] = True
                for width, height in [(320, 640), (390, 440), (844, 390), (390, 844)]:
                    page.set_viewport_size({'width': width, 'height': height})
                    frames()
                    assert measure()['document'] <= width + 1
                    field = transfer.get_by_label('示例账号 B 本次分配')
                    field.click()
                    frames()
                    assert field.evaluate('(e)=>e.getBoundingClientRect().top>=0 && e.getBoundingClientRect().bottom<=innerHeight'), '缩短视口后输入不可见'
                page.screenshot(path=str(evidence / 'mobile-transfer.png'), animations='disabled')
                transfer.get_by_role('button', name='确认登记转款', exact=True).click()
                retry = transfer.get_by_role('button', name='重试同一笔转款', exact=True)
                expect(retry).to_be_visible()
                expect(amount).to_be_disabled()
                retry.click()
                expect(transfer).not_to_be_visible()
                assert len(transfers) == 2 and transfers[0] == transfers[1], '未知结果未原样重试'
                assert db.execute('SELECT COUNT(*) FROM settlement_receipts').fetchone()[0] == 2
                summary = request('GET', '/api/settlements/partners/summary')['items'][0]
                assert (summary['confirmed_owner_share_cents'], summary['received_cents'], summary['outstanding_cents']) == (87000, 60000, 27000)
                report['checks']['review_and_transfer_idempotency'] = True
                report['scroll_after_transfer'] = {'before': before_scroll, 'after': page.evaluate('({x:scrollX,y:scrollY})')}
                page.get_by_role('tab', name='历史账单', exact=True).click()
                expect(page.get_by_role('button', name='详情', exact=True).first).to_be_visible()
                history_metrics = {}
                for width, height in [(320, 740), (390, 844), (844, 390), (1024, 800), (1440, 1000)]:
                    page.set_viewport_size({'width': width, 'height': height})
                    frames()
                    value = measure()
                    assert value['document'] <= width + 1, value
                    assert all(t['width'] <= t['parent'] + 1 for t in value['tables']), value
                    history_metrics[str(width)] = value
                report['history_viewports'] = history_metrics
                page.set_viewport_size({'width': 390, 'height': 844})
                frames()
                page.screenshot(path=str(evidence / 'mobile-history.png'), full_page=True, animations='disabled')
                page.get_by_role('button', name='详情', exact=True).first.click()
                expect(page.get_by_label('本次收款金额', exact=True)).to_be_visible()
                type_text(page.get_by_label('本次收款金额', exact=True), '12.34')
                page.get_by_role('button', name='关闭弹窗', exact=True).click()
                alert = page.get_by_role('alertdialog')
                expect(alert).to_be_visible()
                alert.get_by_role('button', name='取消', exact=True).click()
                expect(page.get_by_role('dialog', name='结算账单详情', exact=True)).to_be_visible()
                with page.expect_download() as download:
                    page.get_by_role('button', name='导出 CSV', exact=True).click()
                download.value.save_as(str(evidence / 'example-bill.csv'))
                assert '监控台营收(元)' in (evidence / 'example-bill.csv').read_text(encoding='utf-8-sig')
                page.get_by_label('本次收款金额', exact=True).fill('')
                page.get_by_role('button', name='关闭弹窗', exact=True).click()
                expect(page.get_by_role('dialog')).to_have_count(0)
                assert not page.locator('#root').evaluate('(e)=>e.inert')
                page.get_by_role('tab', name='合作与规则', exact=True).click()
                expect(page.get_by_label('示例账号 A 首次账期起始日')).to_be_visible()
                rule_metrics = {}
                for width, height in [(320, 740), (390, 844), (844, 390), (1024, 800), (1440, 1000)]:
                    page.set_viewport_size({'width': width, 'height': height})
                    frames()
                    value = measure()
                    assert value['document'] <= width + 1, value
                    assert all(f['left'] >= -1 and f['right'] <= width + 1 for f in value['fields']), value
                    if width < 1024:
                        assert all(f['font'] >= 16 for f in value['fields']), value
                    rule_metrics[str(width)] = value
                report['rules_viewports'] = rule_metrics
                page.set_viewport_size({'width': 390, 'height': 844})
                frames()
                page.screenshot(path=str(evidence / 'mobile-rules.png'), full_page=True, animations='disabled')
                page.get_by_role('button', name='新增模板', exact=True).click()
                expect(page.get_by_role('dialog', name='新增分成模板')).to_be_visible()
                type_text(page.get_by_placeholder('例如：标准四六 / 超额三七', exact=True), '手机输入测试模板')
                assert all(f['font'] >= 16 for f in measure()['fields'])
                page.screenshot(path=str(evidence / 'mobile-rule-template.png'), animations='disabled')
                report['checks']['history_csv_unsaved_nested_dialog_and_rules'] = True
                assert not errors, errors
                assert not external, external
                assert not [r for r in requests if r['status'] >= 400], requests
                report.update(status='PASS', owner_receivable_cents=87000, received_cents=60000, outstanding_cents=27000)
    except Exception as error:
        report.update(error_type=type(error).__name__, error=str(error))
        if page is not None:
            try:
                page.screenshot(path=str(evidence / 'failure.png'), full_page=True, timeout=5000)
                (evidence / 'failure-page.txt').write_text(page.locator('body').inner_text(timeout=5000))
            except Exception:
                pass
    finally:
        if context:
            try:
                context.close()
            except Exception:
                pass
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        try:
            generator.close()
        except Exception:
            pass
        report.update(requests=requests, page_errors=errors, blocked_external=external,
                      screenshots=sorted(p.name for p in evidence.glob('*.png')))
        if report['static_hashes'] != static_hashes():
            report.update(status='FAIL', error='浏览器验收期间构建文件发生变化')
        (evidence / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps({'status': report['status'], 'evidence': str(evidence), 'error': report.get('error')}, ensure_ascii=False), flush=True)
    return 0 if report['status'] in ('PASS', 'BASELINE_REPRODUCED') else 1


if __name__ == '__main__':
    raise SystemExit(main())
