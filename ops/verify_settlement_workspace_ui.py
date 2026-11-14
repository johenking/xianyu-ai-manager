#!/usr/bin/env python3
"""用真实临时结算接口验证快速工作台，浏览器的外部请求全部拦截。"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import importlib.util
import io
import json
import mimetypes
from pathlib import Path
import re
import select
import shlex
import subprocess
import tempfile
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://settlement.local.test'


class RemoteResponse:
    def __init__(self, value):
        self.status_code = value['status']
        self.text = value['body']
        self.content = self.text.encode()

    def json(self):
        return json.loads(self.text)


class RemoteRows:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class RemoteFixture:
    """经单个SSH管道调用无网络、无生产挂载容器内的TestClient。"""
    def __init__(self, evidence):
        spec = importlib.util.spec_from_file_location('workspace_driver', PROJECT / 'ops/settlement_workspace_prepare.py')
        driver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(driver)
        state = json.loads((driver.EVIDENCE / 'active-release.json').read_text())
        log_rows = (Path(state['root']) / 'cloud-build.log').read_text().splitlines()
        build = json.loads(log_rows[-1])
        assert build['status'] == 'PASS'
        self.image_id = build['image_id']
        script = (PROJECT / 'ops/settlement_ui_fixture_rpc.py').read_text()
        command = ['sudo', '-n', 'docker', 'run', '--rm', '-i', '--network', 'none', '--cpus', '0.75', '--memory', '768m',
                   '--pids-limit', '128', '--name', 'settlement-workspace-' + evidence.name,
                   '--mount', 'type=bind,source=' + state['remote_root'] + '/qa,target=/qa,readonly',
                   '-e', 'PYTHONPATH=/app', '-e', 'PYTHONDONTWRITEBYTECODE=1', '--entrypoint', 'python3',
                   self.image_id, '-u', '-c', script]
        self.error_log = (evidence / 'fixture-rpc.log').open('w')
        self.process = subprocess.Popen(driver.ssh_command() + [shlex.join(command)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self.error_log, text=True, bufsize=1)
        self.conn = self
        self.client = self

    def receive(self):
        if not select.select([self.process.stdout], [], [], 40)[0]:
            raise RuntimeError('隔离验收接口响应超时')
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError('隔离验收进程退出，请检查fixture-rpc.log')
        response = json.loads(line)
        if 'error_type' in response:
            raise RuntimeError('隔离验收错误：' + response['error_type'])
        return response

    def exchange(self, value):
        self.process.stdin.write(json.dumps(value) + '\n')
        self.process.stdin.flush()
        return self.receive()

    def request(self, method, path, content=None, headers=None):
        return RemoteResponse(self.exchange({'action': 'request', 'method': method, 'path': path,
                                              'body': json.loads(content) if content else None}))

    def get(self, path):
        return self.request('GET', path)

    def execute(self, sql):
        return RemoteRows(self.exchange({'action': 'query', 'sql': sql})['rows'])

    def fixture_generator(self):
        try:
            ready = self.receive()
            assert ready['ready'] is True
            yield {'db': self, 'client': self, 'start': ready['start'], 'owner': ready['owner']}
        finally:
            if self.process.poll() is None:
                self.process.stdin.close()
                try:
                    self.process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.process.terminate()
            self.error_log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--static-dir', required=True, type=Path)
    parser.add_argument('--remote-fixture', action='store_true')
    args = parser.parse_args()
    static = args.static_dir.resolve()
    assert (static / 'index.html').is_file()
    evidence = PROJECT / 'outputs/settlement-workspace-20260915' / datetime.now(timezone.utc).strftime('ui-%Y%m%dT%H%M%SZ')
    evidence.mkdir(parents=True, exist_ok=False)
    import pytest
    from loguru import logger
    from playwright.sync_api import sync_playwright, expect

    logger.remove()
    fixture_module = None
    if not args.remote_fixture:
        spec = importlib.util.spec_from_file_location('workspace_fixture', PROJECT / 'tests/test_settlement_integration.py')
        fixture_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture_module)
    report = {'status': 'FAIL', 'synthetic_data_only': True, 'external_requests_blocked': True}
    responses = []
    page_errors = []
    transfers = []
    drop_first_transfer = True
    with tempfile.TemporaryDirectory(prefix='settlement-workspace-ui-') as temporary, pytest.MonkeyPatch.context() as patch:
        patch.setenv('PYTHONDONTWRITEBYTECODE', '1')
        if args.remote_fixture:
            remote = RemoteFixture(evidence)
            generator = remote.fixture_generator()
            report.update(fixture_image_id=remote.image_id, fixture_network='none', production_mounts=False)
        else:
            generator = fixture_module.stack.__wrapped__(Path(temporary), patch)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            fixture = next(generator)
        client, db = fixture['client'], fixture['db']
        if not args.remote_fixture:
            with db.lock, db.conn:
                db.conn.execute("UPDATE cookies SET remark='示例账号 A' WHERE id='integration-a'")
                db.conn.execute("UPDATE cookies SET remark='示例账号 B' WHERE id='integration-b'")
            fixture_module.add_order(fixture, 'workspace-a-business', 160000)
            fixture_module.add_order(fixture, 'workspace-a-unrelated', 20000, item='unrelated')
            fixture_module.add_order(fixture, 'workspace-b-business', 85000, account='integration-b')
            fixture_module.add_order(fixture, 'workspace-b-unrelated', 5000, account='integration-b', item='unrelated')

        def route_request(route):
            nonlocal drop_first_transfer
            request = route.request
            url = urlsplit(request.url)
            path = url.path
            if url.netloc != 'settlement.local.test':
                route.abort('blockedbyclient')
                return
            if path.startswith('/api/settlements'):
                response = client.request(request.method, path + ('?' + url.query if url.query else ''),
                                          content=request.post_data, headers={'Content-Type': 'application/json'})
                responses.append({'method': request.method, 'path': path, 'status': response.status_code})
                if path == '/api/settlements/transfers' and request.method == 'POST':
                    transfers.append(json.loads(request.post_data))
                    # 实际写入成功后丢弃第一份响应，验证界面重试不会再记一笔。
                    if drop_first_transfer and response.status_code == 200:
                        drop_first_transfer = False
                        route.abort('failed')
                        return
                route.fulfill(status=response.status_code, content_type='application/json', body=response.content)
                return
            if path == '/verify':
                route.fulfill(json={'authenticated': True, 'user_id': fixture['owner'], 'username': '验收演示', 'is_admin': False})
                return
            if path.startswith('/api/') or path.startswith('/analytics/'):
                route.fulfill(status=503, json={'detail': '离线验收只连接结算数据'})
                return
            relative = 'index.html' if path in ('/', '/login') else path.removeprefix('/static/').lstrip('/')
            asset = (static / relative).resolve()
            if not asset.is_relative_to(static) or not asset.is_file():
                route.fulfill(status=404, body='Not found')
                return
            content_type = 'application/javascript' if asset.suffix == '.js' else mimetypes.guess_type(asset.name)[0] or 'application/octet-stream'
            route.fulfill(status=200, content_type=content_type, body=asset.read_bytes())

        page = None
        browser = None
        try:
            with sync_playwright() as engine:
                browser = engine.chromium.launch(headless=True, args=['--disable-background-networking', '--disable-component-update'])
                context = browser.new_context(viewport={'width': 1440, 'height': 1000}, device_scale_factor=1, locale='zh-CN', accept_downloads=True)
                context.route('**/*', route_request)
                context.add_init_script("localStorage.setItem('auth_token','synthetic-workspace-verification');")
                page = context.new_page()
                page.on('pageerror', lambda error: page_errors.append(str(error)))
                page.goto(ORIGIN, wait_until='domcontentloaded')
                page.get_by_role('button', name='结算中心', exact=True).click()
                first_fee = page.get_by_label('示例账号 A 擦亮费')
                expect(first_fee).to_have_value('')
                expect(page.get_by_label('选择账号 示例账号 A')).to_be_disabled()
                for account, fee, unrelated in [('A', '100', '200'), ('B', '50', '50')]:
                    page.get_by_label(f'示例账号 {account} 擦亮费').fill(fee)
                    page.get_by_label(f'示例账号 {account} 无关收入方式').select_option('manual')
                    page.get_by_label(f'示例账号 {account} 手工无关净收入').fill(unrelated)
                    page.get_by_label(f'示例账号 {account} 无关收入备注').fill('合成验收：本期无关商品')
                first_fee.fill('50')
                first_row = page.get_by_role('row').filter(has=page.get_by_text('示例账号 A', exact=True))
                expect(first_row).to_contain_text('565.00')
                first_fee.fill('100')
                expect(first_row).to_contain_text('550.00')
                for account in ('A', 'B'):
                    page.get_by_label(f'选择账号 示例账号 {account}').check()
                page.screenshot(path=str(evidence / 'desktop-workspace.png'), full_page=True, animations='disabled')
                widths = page.evaluate('({viewport:innerWidth,document:document.documentElement.scrollWidth})')
                assert widths['document'] <= widths['viewport'], widths
                page.get_by_role('button', name=re.compile(r'预览并保存\s*2\s*草稿')).click()
                page.get_by_role('button', name='开始核对', exact=True).click()
                review = page.get_by_role('dialog', name='最终金额核对', exact=True)
                expect(review).to_be_visible()
                assert db.conn.execute("SELECT COUNT(*) FROM settlement_bills WHERE status='draft'").fetchone()[0] == 2
                assert db.conn.execute("SELECT COUNT(*) FROM settlement_bills WHERE status='confirmed'").fetchone()[0] == 0
                page.screenshot(path=str(evidence / 'desktop-review.png'), animations='disabled')
                review.get_by_role('button', name=re.compile(r'确认以上.*2.*账单')).click()
                # 最终核对单是明确确认动作，逐张API结果在同一清单中反馈。
                expect(review.get_by_text('已确认', exact=True)).to_have_count(2)
                confirmed = client.get('/api/settlements/periods?status=confirmed').json()['items']
                assert sorted(bill['owner_share_cents'] for bill in confirmed) == [32000, 55000]
                assert db.conn.execute('SELECT COUNT(*) FROM settlement_receipts').fetchone()[0] == 0
                review.get_by_role('button', name='关闭核对单', exact=True).click()
                page.get_by_role('button', name='登记合并转款', exact=True).first.click()
                transfer = page.get_by_role('dialog', name='登记合并转款', exact=True)
                expect(transfer.get_by_label('本次实际转款')).to_be_visible()
                transfer.get_by_label('本次实际转款').fill('600')
                expect(transfer.get_by_label('示例账号 A 本次分配')).to_have_value('550.00')
                expect(transfer.get_by_label('示例账号 B 本次分配')).to_have_value('50.00')
                page.screenshot(path=str(evidence / 'desktop-allocation.png'), animations='disabled')
                transfer.get_by_role('button', name='确认登记转款', exact=True).click()
                retry = transfer.get_by_role('button', name=re.compile(r'(原样重试|重试同一笔).*转款'))
                expect(retry).to_be_visible()
                assert db.conn.execute('SELECT COUNT(*) FROM settlement_receipts').fetchone()[0] == 2
                retry.click()
                expect(transfer).not_to_be_visible()
                assert len(transfers) == 2 and transfers[0] == transfers[1]
                assert db.conn.execute('SELECT COUNT(*) FROM settlement_receipts').fetchone()[0] == 2
                summary = client.get('/api/settlements/partners/summary').json()['items'][0]
                assert (summary['confirmed_owner_share_cents'], summary['received_cents'], summary['outstanding_cents']) == (87000, 60000, 27000)
                page.screenshot(path=str(evidence / 'desktop-collected.png'), full_page=True, animations='disabled')
                page.get_by_role('tab', name='历史账单', exact=True).click()
                page.get_by_role('button', name='详情', exact=True).first.click()
                expect(page.get_by_text('分次收款', exact=True)).to_be_visible()
                with page.expect_download() as download:
                    page.get_by_role('button', name='导出 CSV', exact=True).click()
                download.value.save_as(str(evidence / 'example-bill.csv'))
                assert '监控台营收(元)' in (evidence / 'example-bill.csv').read_text(encoding='utf-8-sig')
                page.get_by_role('button', name='关闭弹窗', exact=True).click()
                page.get_by_role('tab', name='本期结算', exact=True).click()
                expect(page.get_by_text('示例账号 A', exact=True).first).to_be_visible()
                page.set_viewport_size({'width': 390, 'height': 844})
                page.evaluate('window.scrollTo(0,0)')
                page.wait_for_function("document.querySelector('aside').getBoundingClientRect().right <= 1", timeout=5000)
                mobile_widths = page.evaluate('({viewport:innerWidth,document:document.documentElement.scrollWidth})')
                assert mobile_widths['document'] <= mobile_widths['viewport'], mobile_widths
                page.screenshot(path=str(evidence / 'mobile-workspace.png'), full_page=True, animations='disabled')
                page.get_by_role('button', name='登记合并转款', exact=True).first.click()
                expect(page.get_by_label('本次实际转款')).to_be_visible()
                page.get_by_label('本次实际转款').fill('270')
                page.screenshot(path=str(evidence / 'mobile-allocation.png'), animations='disabled')
                mobile_dialog_widths = page.evaluate('({viewport:innerWidth,document:document.documentElement.scrollWidth})')
                assert mobile_dialog_widths['document'] <= mobile_dialog_widths['viewport'], mobile_dialog_widths
                assert not page_errors, page_errors
                assert not [entry for entry in responses if entry['status'] >= 400], responses
                report.update(status='PASS', desktop_widths=widths, mobile_widths=mobile_widths,
                              mobile_dialog_widths=mobile_dialog_widths, inline_preview=True,
                              reviewed_before_confirmation=True, atomic_transfer=True,
                              ambiguous_response_replayed_once=True, csv_yuan=True,
                              owner_receivable_cents=87000, received_cents=60000, outstanding_cents=27000)
                context.close()
                browser.close()
        except Exception as error:
            report['error_type'] = type(error).__name__
            report['error'] = str(error)
            if page is not None:
                try:
                    page.screenshot(path=str(evidence / 'failure.png'), full_page=True, timeout=5000)
                    (evidence / 'failure-page.txt').write_text(page.locator('body').inner_text(timeout=5000))
                except Exception:
                    pass
        finally:
            report.update(requests=responses, page_errors=page_errors)
            (evidence / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
            try:
                next(generator)
            except StopIteration:
                pass
            print(json.dumps({'status': report['status'], 'evidence': str(evidence)}, ensure_ascii=False))
    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
