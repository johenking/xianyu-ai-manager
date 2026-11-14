#!/usr/bin/env python3
"""用真实构建页面和合成只读接口验收回复处理、账号跳转及商品档案双向搬运。"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import mimetypes
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, urlparse


async def verify(static: Path, output: Path, knowledge):
    from playwright.async_api import async_playwright
    fixture = knowledge.SyntheticKnowledgeFixture()
    requests, unexpected, errors = [], [], []
    now = time.time()
    statuses = [
        ('waiting', 'waiting_login', 'session_requires_human_action', '有额度，不知道具体数值，怎么买？'),
        ('uncertain', 'transport_unknown', 'ack_unknown', '这条回复是否已经发出？'),
        ('failed', 'retry_exhausted', 'generation_failed', '刚才没有收到回复'),
        ('waiting', 'waiting_pause', 'chat_paused', '我需要人工处理'),
        ('succeeded', 'delivered', '', '买家已确认有额度'),
        ('superseded', 'superseded', 'newer_generation', '已经被下一条消息接续'),
    ]
    rows = [dict(id=index + 1, state=state, stage=stage, reason=reason, question_preview=question,
                 attempts=3 if stage == 'retry_exhausted' else 1,
                 created_at=now - index * 25, updated_at=now - index * 10,
                 expires_at=now + 600, next_attempt_at=0)
            for index, (state, stage, reason, question) in enumerate(statuses)]

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=['--disable-background-networking', '--disable-component-update'])
        context = await browser.new_context(viewport={'width': 1440, 'height': 1100}, device_scale_factor=1)
        page = await context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
        await page.add_init_script("localStorage.setItem('auth_token','synthetic-token');")

        async def handler(route):
            request = route.request
            url = urlparse(request.url)
            if url.netloc != 'reply-repair-ui.test':
                unexpected.append({'host': url.netloc, 'path': url.path})
                await route.abort()
                return
            path, method = url.path, request.method
            if knowledge._is_api_path(path) or path.startswith(('/keywords-with-item-id/', '/delivery-rules', '/default-replies', '/ai-reply-settings')):
                if method != 'GET':
                    unexpected.append({'method': method, 'path': path})
                    await route.fulfill(status=405, json={'detail': '此验收只读'})
                    return
                if path == '/api/ai-replies/processing':
                    account = parse_qs(url.query).get('cookie_id', [''])[0]
                    body = {'enabled': True, 'ai_enabled': True, 'items': rows if account == knowledge.ACCOUNT_A else [], 'observed_at': now}
                    status = 200
                elif path.startswith('/keywords-with-item-id/') or path == '/delivery-rules':
                    body, status = [], 200
                elif path == '/default-replies':
                    body, status = {}, 200
                elif path == '/ai-reply-settings':
                    body, status = {account: {'ai_enabled': True} for account in [knowledge.ACCOUNT_A, knowledge.ACCOUNT_B]}, 200
                elif path.startswith('/api/accounts/') and path.endswith('/session-status'):
                    body, status = {'success': True, 'data': {'state': 'success', 'message': '合成验证状态', 'reauth_required': False}}, 200
                else:
                    matched = fixture.handle(method, path, knowledge._parse_body(request.post_data))
                    status, body = matched if matched is not None else (501, {'detail': '未定义的合成接口'})
                requests.append({'method': method, 'path': path, 'status': status})
                (output / 'requests.json').write_text(json.dumps(requests, ensure_ascii=False, indent=2) + '\n')
                if status >= 400:
                    unexpected.append(requests[-1])
                await route.fulfill(status=status, json=body)
                return
            relative = path.lstrip('/')
            candidate = static / (relative[7:] if relative.startswith('static/') else relative) if relative else static / 'index.html'
            if not candidate.exists() and path == '/':
                candidate = static / 'index.html'
            if candidate.is_file() and candidate.resolve().is_relative_to(static.resolve()):
                await route.fulfill(status=200, body=candidate.read_bytes(), content_type=mimetypes.guess_type(candidate.name)[0] or 'application/octet-stream')
            else:
                unexpected.append({'asset': path})
                await route.fulfill(status=404, body='not found')

        await context.route('**/*', handler)
        await page.goto('http://reply-repair-ui.test/', wait_until='networkidle')
        await page.get_by_role('button', name='关键词管理', exact=True).click()
        await page.get_by_text('暂无关键词', exact=True).wait_for()
        assert not any(item['path'] == '/api/ai-replies/processing' for item in requests)
        await page.get_by_role('button', name='回复处理', exact=True).click()
        await page.get_by_text('回复处理情况', exact=True).wait_for()
        await page.get_by_text('等待登录恢复', exact=True).wait_for()
        assert await page.get_by_text('回执待核对', exact=True).count() == 1
        assert await page.get_by_text('人工接管', exact=True).count() == 1
        assert await page.get_by_text('需要核对', exact=True).count() == 1
        assert await page.get_by_text('平台已确认', exact=True).count() == 0
        assert await page.get_by_role('button', name='编辑默认回复', exact=True).count() == 0
        assert await page.get_by_role('button', name='添加关键词', exact=True).count() == 0
        assert await page.get_by_role('button', name='重发', exact=True).count() == 0
        desktop = await knowledge._layout_metrics(page)
        knowledge._assert_no_horizontal_overflow(desktop)
        await page.screenshot(path=str(output / 'reply-desktop.png'), full_page=True)
        await page.get_by_role('button', name='全部 6', exact=True).click()
        await page.get_by_text('平台已确认', exact=True).wait_for()
        assert await page.get_by_text('平台已确认本轮发送成功，不代表买家已读。', exact=True).count() == 1
        await page.get_by_role('combobox').select_option(knowledge.ACCOUNT_B)
        await page.get_by_text('启用后尚无可展示的回复处理记录。', exact=True).wait_for()
        assert await page.get_by_text('这条回复是否已经发出？', exact=True).count() == 0
        await page.get_by_role('combobox').select_option(knowledge.ACCOUNT_A)
        await page.get_by_text('等待登录恢复', exact=True).wait_for()
        await page.set_viewport_size({'width': 390, 'height': 844})
        await page.wait_for_function("document.querySelector('aside').getBoundingClientRect().right <= 1")
        mobile = await knowledge._layout_metrics(page)
        knowledge._assert_no_horizontal_overflow(mobile)
        await page.screenshot(path=str(output / 'reply-mobile.png'), full_page=True)
        await page.get_by_role('link', name='前往账号管理', exact=True).click()
        await page.get_by_role('heading', name='账号管理', exact=True).wait_for()
        assert parse_qs(urlparse(page.url).query).get('page') == ['accounts']
        await page.wait_for_load_state('networkidle')
        await page.screenshot(path=str(output / 'account-navigation.png'), full_page=True)
        assert not errors, '真实页面出现错误'
        assert not unexpected, '页面请求存在未覆盖接口或失败资源'
        await context.close()
        await browser.close()
    return {'status': 'PASS', 'desktop': desktop, 'mobile': mobile, 'requests': requests,
            'page_errors': errors, 'unexpected_requests': unexpected,
            'login_navigation': True, 'account_switch_isolated': True, 'synthetic_only': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--static-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--reply-only', action='store_true')
    options = parser.parse_args()
    options.output.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location('repair_knowledge_ui', Path(__file__).with_name('verify_item_knowledge_restore_ui.py'))
    knowledge = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = knowledge
    spec.loader.exec_module(knowledge)
    result = asyncio.run(verify(options.static_dir.resolve(), options.output, knowledge))
    (options.output / 'reply-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    if options.reply_only:
        print(json.dumps({'status': 'PASS', 'reply_ui': result}, ensure_ascii=False), flush=True)
        return
    knowledge.OUTPUT_ROOT = options.output / 'knowledge'
    old_args = sys.argv
    try:
        sys.argv = [old_args[0], '--static-dir', str(options.static_dir.resolve())]
        knowledge.main()
    finally:
        sys.argv = old_args
    print(json.dumps({'status': 'PASS', 'reply_ui': result, 'knowledge_ui_result': str(knowledge.OUTPUT_ROOT / 'result.json')}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
