#!/usr/bin/env python3
"""月内结算的真实接口验收及浏览器夹具；仅使用断网临时合成库。"""
from __future__ import annotations

import contextlib
from datetime import date, timedelta
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import traceback

PREFIX = '/api/settlements'
MONTHLY_ROUTES = {
    ('GET', PREFIX + '/monthly/workspace'),
    ('POST', PREFIX + '/monthly/preview'),
    ('POST', PREFIX + '/monthly/confirm'),
}


def helper():
    path = Path('/qa/settlement_release_check.py')
    if not path.is_file():
        path = Path(__file__).with_name('settlement_release_check.py')
    spec = importlib.util.spec_from_file_location('monthly_legacy_qa', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.SCHEMA_VERSION = '2026091601'
    module.EXPECTED_ROUTES = module.EXPECTED_ROUTES | MONTHLY_ROUTES
    module.SETTLEMENT_TABLES = tuple(sorted((*module.SETTLEMENT_TABLES, 'settlement_monthly_entries', 'settlement_monthly_previews')))
    return module


def check(ok, name):
    if not ok:
        raise AssertionError(name)


def request(client, method, path, body=None, *, status=200, headers=None):
    response = client.request(method, PREFIX + path, json=body, headers=headers)
    check(response.status_code == status, f'{method} {path}: {response.status_code}, {response.text[:600]}')
    return response.json()


def period(start):
    start = date.fromisoformat(start) if isinstance(start, str) else start
    if start.day < 29:
        end = start + timedelta(days=6)
    else:
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = next_month - timedelta(days=1)
    return start.isoformat(), end.isoformat()


def last_ended():
    today = date.today()
    first = today.replace(day=1)
    starts = [first + timedelta(days=d - 1) for d in (1, 8, 15, 22, 29) if (first + timedelta(days=d - 1)).month == first.month]
    eligible = [p for p in starts if date.fromisoformat(period(p)[1]) < today]
    if eligible:
        return period(eligible[-1])
    previous_end = first - timedelta(days=1)
    return period(previous_end.replace(day=29 if previous_end.day >= 29 else 22))


def preview_confirm(client, account, start, cumulative, *, baseline=None, key='test', exclusion=None):
    start, cutoff = period(start)
    payload = {'account_id': account, 'period_start': start, 'cutoff_date': cutoff,
               'polish_cumulative_cents': cumulative, 'exclusion': exclusion or {'mode': 'none'}}
    if baseline is not None:
        payload['baseline_override_cents'] = baseline
    preview = request(client, 'POST', '/monthly/preview', payload)
    check(preview['preview']['can_confirm'] is True and preview['confirmation_token'], '应可确认的预览缺少令牌')
    submitted = {**payload, 'confirmation_token': preview['confirmation_token'], 'idempotency_key': key}
    result = request(client, 'POST', '/monthly/confirm', submitted)
    return preview, result, submitted


def monthly_candidate(h, scratch):
    db, client, _app, _owner, _other, _unused, *_ = h._candidate_stack(scratch / 'monthly.sqlite3', include_b=True)
    completed = []
    try:
        first = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)
        if date.today().day <= 7:
            first = (first - timedelta(days=1)).replace(day=1)
        rule = h._create_rule(client)
        for account in (h.ACCOUNT_A, h.ACCOUNT_B):
            anchor = first if account == h.ACCOUNT_A else first.replace(day=8)
            h._configure_account(client, account, anchor.isoformat(), rule)
        for year, month in [(2025, 2), (2024, 2), (2026, 4), (2026, 1), (2026, 12)]:
            day = date(year, month, 1)
            expected = set()
            while day.month == month:
                expected.add(day.isoformat())
                day += timedelta(days=1)
            seen = []
            for slot in (1, 8, 15, 22, 29):
                try:
                    start = date(year, month, slot)
                except ValueError:
                    continue
                result = request(client, 'GET', '/monthly/workspace?period_start=' + start.isoformat())
                stop = date.fromisoformat(result['period']['period_end'])
                check(result['period']['period_start'] == start.isoformat(), '日期起点错位')
                check(stop.month == month, '账期跨月')
                seen.extend((start + timedelta(days=n)).isoformat() for n in range((stop - start).days + 1))
            check(len(seen) == len(set(seen)) and set(seen) == expected, '整月有重叠或遗漏')
        completed.append('大小月、平闰二月和跨年边界不重不漏')

        cumulative_values = [8000, 18000, 26000, 35000, 38000]
        monthly_fees = []
        saved = []
        for index, day in enumerate((1, 8, 15, 22, 29)):
            try:
                current = first.replace(day=day)
            except ValueError:
                continue
            start, cutoff = period(current)
            h._add_order(db, 'monthly-series-' + str(day), 180000, account_id=h.ACCOUNT_A, item_id='business', start=start)
            _, result, payload = preview_confirm(client, h.ACCOUNT_A, start, cumulative_values[index], key='series-' + str(day))
            saved.append(result)
            monthly_fees.append(result['bill']['polish_fee_cents'])
            replay = request(client, 'POST', '/monthly/confirm', payload)
            check(replay['replayed'] and replay['bill']['id'] == result['bill']['id'], '确认重试未返回原账')
            request(client, 'POST', '/monthly/confirm', {**payload, 'polish_cumulative_cents': payload['polish_cumulative_cents'] + 1}, status=409)
        check(sum(monthly_fees) == cumulative_values[len(monthly_fees) - 1], '整月费用未守恒')
        check(db.conn.execute('SELECT COUNT(*) FROM settlement_bills').fetchone()[0] == len(saved), '确认重试产生重复账单')
        completed.append('整月累计差额守恒、独立分档、确认幂等')
        first_bill = saved[0]['bill']
        protected = request(client, 'POST', f"/periods/{first_bill['id']}/void", {'bill_revision': first_bill['revision'], 'reason': '合成依赖保护检查'}, status=409)
        check(protected['detail']['code'] == 'monthly_baseline_in_use', '被引用前期仍可作废')
        completed.append('累计基准下游引用保护')

        next_first = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        h._add_order(db, 'monthly-next-month', 180000, account_id=h.ACCOUNT_A, item_id='business', start=next_first.isoformat())
        next_preview, next_bill, _ = preview_confirm(client, h.ACCOUNT_A, next_first.isoformat(), 6000, key='new-month')
        check(next_preview['preview']['polish']['baseline_cents'] == 0 and next_bill['bill']['polish_fee_cents'] == 6000, '新月没有重置基准')
        tail_bill = saved[-1]['bill']
        request(client, 'POST', f"/periods/{tail_bill['id']}/void", {'bill_revision': tail_bill['revision'], 'reason': '合成月末更正回归'})
        _, rebuilt, _ = preview_confirm(client, h.ACCOUNT_A, tail_bill['period_start'], cumulative_values[len(saved) - 1], key='rebuild-last-month')
        check(rebuilt['monthly_entry']['version'] == 2 and rebuilt['bill']['polish_fee_cents'] == monthly_fees[-1], '下月零基准错误阻断上月末更正')
        completed.append('新月基准归零、上月末更正不受下月零基准干扰')

        # B 账号从未录入月累计，第二期必须明确补基准；不能套用 A 账号数据。
        start, cutoff = period(first.replace(day=8))
        h._add_order(db, 'monthly-b-order', 150000, account_id=h.ACCOUNT_B, item_id='business', start=start)
        missing_payload = {'account_id': h.ACCOUNT_B, 'period_start': start, 'cutoff_date': cutoff,
                           'polish_cumulative_cents': 23000, 'exclusion': {'mode': 'none'}}
        missing = request(client, 'POST', '/monthly/preview', missing_payload)
        check(not missing['preview']['can_confirm'] and not missing['confirmation_token'], '缺基准被默认为零')
        request(client, 'POST', '/monthly/preview', {**missing_payload, 'cutoff_date': start}, status=400)
        request(client, 'POST', '/monthly/preview', {**missing_payload, 'baseline_override_cents': 24000}, status=400)
        good = {**missing_payload, 'baseline_override_cents': 13000}
        reviewed = request(client, 'POST', '/monthly/preview', good)
        check(reviewed['preview']['polish_fee_cents'] == 10000, '补基准差额错')
        request(client, 'POST', '/monthly/confirm', {**good, 'polish_cumulative_cents': 23001,
                'confirmation_token': reviewed['confirmation_token'], 'idempotency_key': 'changed-input'}, status=409)
        with db.lock:
            db.conn.execute("UPDATE orders SET paid_amount_fen=150001 WHERE order_id='monthly-b-order'")
            db.conn.commit()
        changed = request(client, 'POST', '/monthly/confirm', {**good, 'confirmation_token': reviewed['confirmation_token'], 'idempotency_key': 'changed-source'}, status=409)
        check(changed['detail']['code'] == 'source_changed', '订单变化没有回到核对')
        completed.append('缺基准、截止不符、累计倒退、输入和订单变化保护')

        request(client, 'POST', '/monthly/preview', good, headers={'x-release-owner': 'other'}, status=404)
        check(request(client, 'GET', '/monthly/workspace', headers={'x-release-owner': 'other'})['rows'] == [], '跨用户读取账号')
        completed.append('租户隔离')
        today = date.today()
        active_day = 29 if today.day >= 29 else 22 if today.day >= 22 else 15 if today.day >= 15 else 8 if today.day >= 8 else 1
        active_start, active_end = period(today.replace(day=active_day))
        running = request(client, 'POST', '/monthly/preview', {'account_id': h.ACCOUNT_B, 'period_start': active_start,
                          'cutoff_date': active_end, 'polish_cumulative_cents': 0, 'exclusion': {'mode': 'none'}})
        check(not running['preview']['can_confirm'] and not running['confirmation_token'], '进行中期间被确认')
        completed.append('未结束账期仅预览')
        h._integrity(db.conn)
        return {'status': 'PASS', 'checks': completed, 'month_total_polish_cents': sum(monthly_fees), 'series_periods': len(saved), 'routes': 20}
    finally:
        client.close()
        db.close()


def candidate_compat(h, db_path):
    check(not db_path.exists(), '兼容夹具已存在')
    db, client, _app, _owner, _other, _unused, *_ = h._candidate_stack(db_path, include_b=False)
    try:
        start = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1).isoformat()
        rule = h._create_rule(client)
        h._configure_account(client, h.ACCOUNT_A, start, rule, fixed_item_ids=['unrelated-a'])
        h._add_order(db, 'compat-business', 160000, account_id=h.ACCOUNT_A, item_id='business-a', start=start)
        h._add_order(db, 'compat-unrelated', 20000, account_id=h.ACCOUNT_A, item_id='unrelated-a', start=start)
        _, result, _ = preview_confirm(client, h.ACCOUNT_A, start, 10000, key='compat-monthly')
        check(result['bill']['owner_share_cents'] == 55000, '兼容夹具金额不符')
        check(db.conn.execute('SELECT COUNT(*) FROM settlement_monthly_entries').fetchone()[0] == 1, '未生成真实新版账单')
        h._integrity(db.conn)
        return {'status': 'PASS', 'new_monthly_bill': True, 'owner_share_cents': 55000, 'migration': h.SCHEMA_VERSION}
    finally:
        client.close()
        db.close()


def rpc(h, scratch):
    db, client, _app, owner, _other, _unused, *_ = h._candidate_stack(scratch / 'ui.sqlite3', include_b=True)
    start, cutoff = last_ended()
    rule = h._create_rule(client)
    for account, name, business, unrelated, suffix in [(h.ACCOUNT_A, '示例账号 A', 160000, 20000, 'a'),
                                                        (h.ACCOUNT_B, '示例账号 B', 85000, 5000, 'b')]:
        h._configure_account(client, account, start, rule, fixed_item_ids=['unrelated-' + suffix])
        h._add_order(db, 'ui-business-' + suffix, business, account_id=account, item_id='business-' + suffix, start=start)
        h._add_order(db, 'ui-unrelated-' + suffix, unrelated, account_id=account, item_id='unrelated-' + suffix, start=start)
        with db.lock:
            db.conn.execute('UPDATE cookies SET remark=? WHERE id=?', (name, account))
            db.conn.commit()
    return db, client, {'ready': True, 'owner': owner, 'start': start, 'cutoff': cutoff, 'accounts': [h.ACCOUNT_A, h.ACCOUNT_B]}


def emit(value):
    sys.stdout.write(json.dumps(value, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def main():
    mode = sys.argv[1] if len(sys.argv) == 2 else ''
    check(mode in {'candidate', 'candidate-compat', 'previous-compat', 'rpc'}, '验收模式无效')
    with tempfile.TemporaryDirectory(prefix='settlement-monthly-check-') as directory:
        scratch = Path(directory)
        captured = io.StringIO()
        try:
            with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
                h = helper()
                path = scratch / 'candidate.sqlite3' if mode in {'candidate', 'rpc'} else h._compat_db()
                h._configure_environment(path, scratch)
                h._block_network()
                if mode == 'candidate':
                    legacy = h.run_candidate(path)
                    result = {**monthly_candidate(h, scratch), 'legacy_regressions': legacy}
                elif mode == 'candidate-compat':
                    result = candidate_compat(h, path)
                elif mode == 'previous-compat':
                    result = h.run_previous_compat(path)
                else:
                    db, client, ready = rpc(h, scratch)
            if mode == 'rpc':
                emit(ready)
                try:
                    for raw in sys.stdin:
                        message = json.loads(raw)
                        action = message.get('action')
                        if action == 'close':
                            emit({'closed': True})
                            break
                        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
                            if action == 'request':
                                path = message['path']
                                check(path.startswith(PREFIX) and message['method'] in {'GET', 'POST', 'PUT'}, '非法夹具请求')
                                response = client.request(message['method'], path, json=message.get('body'))
                                output = {'status': response.status_code, 'body': response.text}
                            elif action == 'query':
                                sql = message['sql']
                                check(sql.lstrip().upper().startswith('SELECT'), '夹具查询只允许SELECT')
                                output = {'rows': [list(r) for r in db.conn.execute(sql).fetchall()]}
                            else:
                                raise ValueError('非法夹具动作')
                        emit(output)
                finally:
                    with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
                        client.close()
                        db.close()
                return 0
            emit(result)
            return 0
        except Exception as error:
            emit({'status': 'FAIL', 'mode': mode, 'error': str(error), 'traceback': traceback.format_exc()})
            return 1


if __name__ == '__main__':
    raise SystemExit(main())
