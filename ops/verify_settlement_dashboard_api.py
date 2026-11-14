#!/usr/bin/env python3
"""用实际冻结页面及断网真实结算 API 验证月内结算，不接触真实账本。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import mimetypes
from pathlib import Path
import re
import select
import shlex
import subprocess
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[1]
TASK = PROJECT / 'outputs/settlement-dashboard-20260916'
ORIGIN = 'https://settlement-monthly.local.test'


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RemoteFixture:
    """一个 SSH 管道只连接一个断网、无生产挂载的合成数据库容器。"""
    def __init__(self, evidence, state):
        spec = importlib.util.spec_from_file_location('monthly_ui_connection', PROJECT / 'ops/settlement_workspace_prepare.py')
        driver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(driver)
        root = Path(state['root'])
        # 本地 build 收据是远端阶段的摘要，固定 image_id 来自真实 BUILD。
        build = json.loads((root / 'BUILD.json').read_text())
        assert build['status'] == 'PASS'
        self.image_id = build['image_id']
        command = ['sudo', '-n', 'docker', 'run', '--rm', '-i', '--pull=never', '--network', 'none', '--cpus', '0.75', '--memory', '768m',
                   '--pids-limit', '128', '--name', 'monthly-ui-' + evidence.name,
                   '--mount', 'type=bind,source=' + state['remote_root'] + '/qa,target=/qa,readonly',
                   '-e', 'PYTHONPATH=/qa:/app', '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LOGURU_LEVEL=ERROR',
                   '--entrypoint', 'python3', self.image_id, '-u', '/qa/monthly_check.py', 'rpc']
        self.errors = (evidence / 'fixture-rpc.log').open('w')
        self.process = subprocess.Popen(driver.ssh_command() + [shlex.join(command)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self.errors, text=True, bufsize=1)
        self.ready = self.receive()
        assert self.ready.get('ready') is True, self.ready

    def receive(self):
        if not select.select([self.process.stdout], [], [], 60)[0]:
            raise RuntimeError('隔离结算 API 没有在限定时间内响应')
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError('隔离夹具退出，请看 fixture-rpc.log')
        result = json.loads(line)
        if result.get('status') == 'FAIL':
            raise RuntimeError(str(result))
        return result

    def exchange(self, request):
        self.process.stdin.write(json.dumps(request, ensure_ascii=False) + '\n')
        self.process.stdin.flush()
        return self.receive()

    def query(self, sql):
        return self.exchange({'action': 'query', 'sql': sql})['rows']

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=10)
        self.errors.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--static-dir', type=Path, required=True)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    args = parser.parse_args()
    static = args.static_dir.resolve()
    assert (static / 'index.html').is_file()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    evidence = TASK / 'release-api' / (args.browser + '-' + stamp)
    evidence.mkdir(parents=True, exist_ok=False)
    state = json.loads((TASK / 'release-current.json').read_text())
    release_root = Path(state['root'])
    manifest = json.loads((release_root / 'release.json').read_text())
    generation = json.loads((static / '.asset-generations.json').read_text())['generations'][0]
    static_hashes = {name: digest(static / name) for name in ['index.html', *generation]}
    for name, expected in static_hashes.items():
        assert manifest['files'][name] == expected, '页面不是最终发布候选：' + name

    report = {'status': 'FAIL', 'browser': args.browser, 'recorded_utc': datetime.now(timezone.utc).isoformat(),
              'release_hash': digest(release_root / 'release.json'), 'static_hashes': static_hashes,
              'synthetic_data_only': True, 'fixture_network': 'none', 'production_mounts': False,
              'real_iphone_keyboard': 'not_tested'}
    responses, external, page_errors, confirms, transfers = [], [], [], [], []
    lost = {'confirm': False, 'partial': False, 'remainder': False}
    page = browser = context = fixture = None
    try:
        fixture = RemoteFixture(evidence, state)
        report.update(fixture_image_id=fixture.image_id, period_start=fixture.ready['start'], cutoff=fixture.ready['cutoff'])
        from playwright.sync_api import expect, sync_playwright

        def route_request(route):
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != urlsplit(ORIGIN).netloc:
                external.append(url.netloc)
                route.abort('blockedbyclient')
                return
            path = url.path
            if path.startswith('/api/settlements'):
                body = json.loads(request.post_data) if request.post_data else None
                response = fixture.exchange({'action': 'request', 'method': request.method,
                                             'path': path + ('?' + url.query if url.query else ''), 'body': body})
                responses.append({'method': request.method, 'path': path, 'status': response['status']})
                if request.method == 'POST' and path.endswith('/monthly/confirm'):
                    confirms.append(body)
                    if not lost['confirm'] and response['status'] == 200:
                        lost['confirm'] = True
                        route.abort('failed')
                        return
                if request.method == 'POST' and path.endswith('/transfers'):
                    transfers.append(body)
                    failure = 'partial' if body['amount_cents'] == 60000 else 'remainder'
                    if not lost[failure] and response['status'] == 200:
                        lost[failure] = True
                        route.abort('failed')
                        return
                route.fulfill(status=response['status'], content_type='application/json', body=response['body'])
                return
            if path == '/cookies/details':
                route.fulfill(json=[]); return
            if path == '/verify':
                route.fulfill(json={'authenticated': True, 'user_id': fixture.ready['owner'], 'username': '合成结算验收', 'is_admin': False})
                return
            if path.startswith('/api/') or path.startswith('/analytics/'):
                route.fulfill(status=503, json={'detail': '隔离验收只连接结算数据'})
                return
            relative = 'index.html' if path in ('/', '/login') else path.removeprefix('/static/').lstrip('/')
            asset = (static / relative).resolve()
            if not asset.is_relative_to(static) or not asset.is_file():
                route.fulfill(status=404, body='Not found')
                return
            content_type = 'application/javascript' if asset.suffix == '.js' else mimetypes.guess_type(asset.name)[0] or 'application/octet-stream'
            route.fulfill(status=200, content_type=content_type, body=asset.read_bytes())

        with sync_playwright() as engine:
            browser = getattr(engine, args.browser).launch(headless=True)
            context = browser.new_context(viewport={'width': 390, 'height': 844}, locale='zh-CN', accept_downloads=True)
            context.route('**/*', route_request)
            context.add_init_script("localStorage.setItem('auth_token','synthetic-monthly-verification');")
            page = context.new_page()
            page.set_default_timeout(20000)
            page.on('pageerror', lambda error: page_errors.append(str(error)))
            page.on('dialog', lambda dialog: dialog.accept())

            def open_workspace(reload=False):
                viewport = page.viewport_size
                page.set_viewport_size({'width': 1440, 'height': 900})
                if reload:
                    page.reload(wait_until='domcontentloaded')
                else:
                    page.goto(ORIGIN, wait_until='domcontentloaded')
                page.get_by_role('button', name='结算中心', exact=True).click()
                expect(page.locator('section[aria-label="月结算工作台"]')).to_be_visible()
                page.set_viewport_size(viewport)

            open_workspace()
            assert page.locator('.monthly-partner-inline input,.monthly-partner-inline select').count() == 0
            dashboard = page.locator('.settlement-dashboard')
            expect(dashboard.locator('.sd-metric')).to_have_count(4)
            expect(dashboard.locator('.sd-charts > article')).to_have_count(3)
            assert page.locator('.monthly-workspace .sticky').count() == 0
            expect(dashboard.locator('.sd-status').get_by_role('button',name='核对本期',exact=True)).to_be_disabled()
            assert page.get_by_role('button', name=re.compile('保存.*草稿')).count() == 0
            assert fixture.query('SELECT COUNT(*) FROM settlement_bills')[0][0] == 0

            def open_editor(name):
                page.get_by_role('button', name='编辑 ' + name + ' 结算', exact=True).click()
                dialog = page.get_by_role('dialog', name=name + ' · 编辑结算', exact=True)
                expect(dialog).to_be_visible()
                expect(dialog.get_by_role('button', name='调整无关收入', exact=True)).to_have_attribute('aria-expanded', 'false')
                assert dialog.get_by_role('checkbox').count() == 0
                return dialog

            def close_editor(dialog):
                dialog.get_by_role('button', name='保留并关闭', exact=True).click()
                expect(dialog).not_to_be_visible()

            a_dialog = open_editor('示例账号 A')
            first = a_dialog.get_by_label('示例账号 A 本月累计擦亮费', exact=True)
            expect(first).to_have_value('')
            has_baseline = a_dialog.get_by_label('示例账号 A 上期累计基准', exact=True).count() > 0
            a_value, b_value = ('238.60', '100.00') if has_baseline else ('100.00', '50.00')
            if has_baseline:
                a_dialog.get_by_label('示例账号 A 上期累计基准', exact=True).fill('138.60')
            first.click()
            first.press_sequentially(a_value, delay=45)
            expect(first).to_have_value(a_value)
            assert first.evaluate('(e)=>document.activeElement===e')
            first.evaluate('(e)=>window.__monthlyFocusedNode=e')
            page.set_viewport_size({'width': 844, 'height': 390})
            assert first.evaluate('(e)=>e===window.__monthlyFocusedNode'), '旋转时输入节点被重建'
            expect(first).to_have_value(a_value)
            page.set_viewport_size({'width': 390, 'height': 844})
            close_editor(a_dialog)
            b_dialog = open_editor('示例账号 B')
            if has_baseline:
                b_dialog.get_by_label('示例账号 B 上期累计基准', exact=True).fill('50.00')
            b_dialog.get_by_label('示例账号 B 本月累计擦亮费', exact=True).fill(b_value)
            layout = []
            for width in (320, 360, 375, 390, 430, 844, 1024, 1440):
                page.set_viewport_size({'width': width, 'height': 900})
                page.wait_for_function('() => Math.abs(document.querySelector(".settlement-modal-overlay").getBoundingClientRect().width-innerWidth)<1')
                metrics = page.evaluate("() => ({width:innerWidth, scroll:document.documentElement.scrollWidth,\n                    fields:[...document.querySelectorAll('.monthly-account-editor input:not([type=checkbox])')].filter(e=>e.getClientRects().length).map(e=>({font:parseFloat(getComputedStyle(e).fontSize),height:e.getBoundingClientRect().height}))})")
                assert metrics['scroll'] <= width + 1, metrics
                assert metrics['fields'], '未检查到实际弹窗输入框'
                if width <= 430:
                    assert all(v['font'] >= 16 and v['height'] >= 43.5 for v in metrics['fields']), metrics
                layout.append(metrics)
            close_editor(b_dialog)
            page.screenshot(path=str(evidence / 'desktop-filled.png'), full_page=True, animations='disabled')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.screenshot(path=str(evidence / 'mobile-filled.png'), full_page=True, animations='disabled')
            open_workspace(reload=True)
            a_dialog = open_editor('示例账号 A')
            expect(a_dialog.get_by_label('示例账号 A 本月累计擦亮费', exact=True)).to_have_value(a_value)
            close_editor(a_dialog)
            b_dialog = open_editor('示例账号 B')
            expect(b_dialog.get_by_label('示例账号 B 本月累计擦亮费', exact=True)).to_have_value(b_value)
            close_editor(b_dialog)
            report['input_refresh_and_rotation_preserved'] = True
            page.get_by_role('button', name='核对本期', exact=True).click()
            review = page.get_by_role('dialog', name='本期核对单', exact=True)
            expect(review).to_be_visible()
            expect(review.get_by_label('核对单合作人合计')).to_contain_text('870.00')
            assert fixture.query('SELECT COUNT(*) FROM settlement_bills')[0][0] == 0, '核对阶段创建了账单'
            page.screenshot(path=str(evidence / 'mobile-review.png'), full_page=True, animations='disabled')
            review.get_by_role('button', name='确认以上 2 张账单', exact=True).click()
            expect(review.get_by_role('button', name='重试结果不明 1 项', exact=True)).to_be_visible()
            assert fixture.query("SELECT COUNT(*) FROM settlement_bills WHERE status='confirmed'")[0][0] == 2
            original_confirm = confirms[0]
            open_workspace(reload=True)
            review = page.get_by_role('dialog', name='本期核对单', exact=True)
            expect(review).to_be_visible()
            review.get_by_role('button', name='重试结果不明 1 项', exact=True).click()
            expect(review.get_by_text('已确认', exact=True)).to_be_visible()
            assert confirms[-1] == original_confirm, '刷新后没有原样重试确认'
            assert fixture.query('SELECT COUNT(*) FROM settlement_bills')[0][0] == 2
            review.get_by_role('button', name='关闭核对单', exact=True).click()
            receive = page.get_by_role('button', name='收到 release-check-partner 的钱', exact=True)
            expect(receive).to_be_enabled()
            expect(dashboard.locator('[aria-label="已确认金额"] .sd-value')).to_have_text('¥870.00')
            expect(dashboard.locator('[aria-label="待结算金额"] .sd-value')).to_have_text('¥0.00')
            expect(dashboard.locator('[aria-label="历史欠款"] .sd-value')).to_have_text('¥0.00')
            report['confirm_response_loss_refresh_idempotent'] = True

            for amount, expected_remaining, expected_receipts in [('600.00', 27000, 2), ('270.00', 0, 3)]:
                receive.click()
                dialog = page.get_by_role('dialog', name='收到钱了', exact=True)
                expect(dialog).to_be_visible()
                field = dialog.get_by_label('本次实际转款', exact=True)
                expect(field).to_have_value('870.00' if amount == '600.00' else '270.00')
                field.fill(amount)
                note = dialog.get_by_label('合并转款备注', exact=True)
                note.click()
                note.press_sequentially('合成到账核对', delay=50)
                expect(note).to_have_value('合成到账核对')
                assert dialog.locator('details').evaluate_all('(nodes)=>nodes.every(n=>!n.open)'), '分配表默认展开'
                dialog.get_by_role('button', name='确认收到', exact=True).click()
                expect(dialog.get_by_role('button', name='重试同一笔收款', exact=True)).to_be_visible()
                original_transfer = transfers[-1]
                assert fixture.query('SELECT COUNT(*) FROM settlement_receipts')[0][0] == expected_receipts
                open_workspace(reload=True)
                # 即使已收齐余额归零，也必须能恢复原收款，而不是让禁用按钮封死重试。
                recovery = page.get_by_role('button', name=re.compile('恢复.*收款|继续.*收款|核对.*收款|查看.*收款|重试.*收款'))
                if recovery.count():
                    recovery.first.click()
                else:
                    receive.click()
                dialog = page.get_by_role('dialog', name='收到钱了', exact=True)
                expect(dialog).to_be_visible()
                retry = dialog.get_by_role('button', name='重试同一笔收款', exact=True)
                expect(retry).to_be_enabled()
                retry.click()
                expect(dialog).not_to_be_visible()
                assert transfers[-1] == original_transfer, '刷新后没有原样重试收款'
                assert fixture.query('SELECT COUNT(*) FROM settlement_receipts')[0][0] == expected_receipts
                response = fixture.exchange({'action': 'request', 'method': 'GET', 'path': '/api/settlements/partners/summary'})
                summary = json.loads(response['body'])['items'][0]
                assert summary['outstanding_cents'] == expected_remaining, summary
                if expected_remaining:
                    page.screenshot(path=str(evidence / 'mobile-partial-receipt.png'), full_page=True, animations='disabled')
            report['partial_and_full_receipt_refresh_idempotent'] = True
            assert lost == {'confirm': True, 'partial': True, 'remainder': True}, lost
            page.get_by_role('tab', name='历史账单', exact=True).click()
            expect(page.get_by_role('region', name='历史账单', exact=True)).to_contain_text('550.00')
            page.get_by_role('button', name='详情', exact=True).first.click()
            details = page.get_by_role('dialog', name='结算账单详情', exact=True)
            expect(details).to_contain_text('本月累计擦亮费')
            with page.expect_download() as download_info:
                details.get_by_role('button', name='导出 CSV', exact=True).click()
            download = download_info.value
            download.save_as(str(evidence / 'synthetic-bill.csv'))
            csv = (evidence / 'synthetic-bill.csv').read_text(encoding='utf-8-sig')
            assert '监控台营收(元)' in csv and '我方应收(元)' in csv, csv[:500]
            page.screenshot(path=str(evidence / 'mobile-history-detail.png'), full_page=True, animations='disabled')
            assert not page_errors, page_errors
            assert not external, external
            assert not any(r['path'].endswith('/periods/preview') for r in responses), '主工作台仍调用旧七天预览'
            assert all(r['status'] == 200 for r in responses), responses
            assert {name: digest(static / name) for name in static_hashes} == static_hashes
            report.update(status='PASS', layout=layout, amount_checks={'receivable': 87000, 'first_received': 60000,
                           'remaining_after_partial': 27000, 'final_remaining': 0}, legacy_history_and_csv=True)
            context.close()
            context = None
            browser.close()
            browser = None
    except Exception as error:
        report.update(error_type=type(error).__name__, error=str(error))
        if page is not None:
            try:
                page.screenshot(path=str(evidence / 'failure.png'), full_page=True, timeout=5000)
                (evidence / 'failure-page.txt').write_text(page.locator('body').inner_text(timeout=5000))
            except Exception:
                pass
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if fixture is not None:
            fixture.close()
        report.update(responses=responses, page_errors=page_errors, external_hosts=external, expected_lost_responses=lost,
                      confirmation_requests=confirms, transfer_requests=transfers)
        (evidence / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps({'status': report['status'], 'evidence': str(evidence), 'error': report.get('error')}, ensure_ascii=False))
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
