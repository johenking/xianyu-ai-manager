#!/usr/bin/env python3
"""从当前1601生产原件叠加已验收可靠性修复与本轮持久恢复接线。"""
from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / 'outputs/delivery-ai-reliability-20260916/completion-20260916'
PRIOR = ROOT / 'outputs/delivery-ai-reliability-20260916/candidate'


def sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def replace_once(text: str, before: str, after: str) -> str:
    if text.count(before) != 1:
        raise RuntimeError(f'精确接线位置不唯一: {before[:90]!r}')
    return text.replace(before, after, 1)


def edit_method(text: str, name: str, transform) -> str:
    nodes = [n for n in ast.walk(ast.parse(text)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    if len(nodes) != 1:
        raise RuntimeError('函数位置不唯一: ' + name)
    node = nodes[0]
    lines = text.splitlines(keepends=True)
    old = ''.join(lines[node.lineno - 1:node.end_lineno])
    new = transform(old)
    lines[node.lineno - 1:node.end_lineno] = [new]
    result = ''.join(lines)
    ast.parse(result)
    return result


def listener(text: str) -> str:
    def entry(method: str) -> str:
        hook = '''        if quality_event is not None and str(getattr(quality_event, 'mode', '') or '') == 'on':
            from services.ai_reply_recovery_runtime import durable_reply_entry
            if await durable_reply_entry(
                self, message_data=message_data, websocket=websocket,
                send_user_name=send_user_name, send_user_id=send_user_id,
                send_message=send_message, item_id=item_id, chat_id=chat_id,
                msg_time=msg_time, image_refs=image_refs, order_id=order_id,
                quality_event=quality_event,
            ):
                return
'''
        marker = "        reply = None\n        reply_source = ''\n"
        return replace_once(method, marker, hook + marker)
    text = edit_method(text, '_process_chat_message_reply', entry)

    def send(method: str) -> str:
        indent = '            ' if method.lstrip().startswith('async def send_image_msg') else '        '
        marker = indent + 'stability_policy = self._chat_stability_policy()\n'
        hook = (
            indent + 'from services.ai_reply_recovery_runtime import active_reply_context, send_durable_message\n'
            + indent + 'recovery_context = active_reply_context(self, cid, toid, item_id, quality_event_id)\n'
            + indent + 'if recovery_context is not None:\n'
            + indent + '    return await send_durable_message(\n'
            + indent + '        self, recovery_context, ws, body, policy=stability_policy,\n'
            + indent + '        respect_pause=bool(respect_pause),\n'
            + indent + '    )\n'
        )
        return replace_once(method, marker, marker + hook)
    text = edit_method(text, 'send_msg', send)
    text = edit_method(text, 'send_image_msg', send)
    def inbound_failure(method: str) -> str:
        before = """                    logger.warning(
                        '【{}】会话质量入站记录失败，继续既有回复链: error_type={}',
                        self.cookie_id,
                        type(exc).__name__,
                    )
"""
        after = """                    logger.warning(
                        '【{}】聊天入站持久化失败，停止本次自动回复: error_type={}',
                        self.cookie_id,
                        type(exc).__name__,
                    )
                    return
"""
        return replace_once(method, before, after)
    text = edit_method(text, 'handle_message', inbound_failure)
    return text


def conversation_state(text: str) -> str:
    def inbound(method: str) -> str:
        method = replace_once(method,
            '        refs = tuple(str(value) for value in (image_refs or ()) if str(value).strip())\n',
            '        raw_image_refs = tuple(image_refs or ())\n'
            '        refs = tuple(str(value) for value in raw_image_refs if str(value).strip())\n')
        hook = '''            # 与新入站和代次同一事务，避免崩溃留下“入站有记录但没有恢复任务”。
            # duplicate 分支已提前返回，绝不回填发布前聊天。
            if supplied_metadata.get('message_kind') == 'customer_chat':
                from services.ai_reply_recovery import enqueue_txn
                owner_row = self.conn.execute(
                    'SELECT user_id FROM cookies WHERE id=?', (str(cookie_id),),
                ).fetchone()
                if not owner_row or int(owner_row[0] or 0) <= 0:
                    raise RuntimeError('recovery_account_owner_unavailable')
                enqueue_txn(
                    self.conn.cursor(), owner_id=int(owner_row[0]), cookie_id=str(cookie_id),
                    event_id=normalized_event, quality_event_id=normalized_event,
                    generation=generation,
                    payload={
                        'message': str(content or ''), 'chat_id': str(chat_id),
                        'buyer_id': str(buyer_id), 'item_id': str(item_id),
                        'image_refs': raw_image_refs, 'order_id': str(order_id or ''),
                        'order_scope': 'exact' if order_id else '',
                        'msg_time': time.strftime('%Y-%m-%d %H:%M:%S'),
                    },
                )

'''
        return replace_once(method, '        logger.info(\n            "AI_CONVERSATION_EVENT', hook + '        logger.info(\n            "AI_CONVERSATION_EVENT')
    return edit_method(text, 'record_inbound', inbound)


def application_runtime(text: str) -> str:
    text = replace_once(text, '    await auto_rate_scheduler.start()\n',
        '    await auto_rate_scheduler.start()\n'
        '    from services.ai_reply_recovery_runtime import runtime_for\n'
        '    await runtime_for(db_manager).start()\n')
    return replace_once(text, 'async def stop_runtime() -> None:\n',
        'async def stop_runtime() -> None:\n'
        '    from services.ai_reply_recovery_runtime import runtime_for\n'
        '    await runtime_for(db_manager).stop()\n')


def schema(text: str) -> str:
    hook = '''def _ai_reply_recovery_v1(cursor: sqlite3.Cursor, db_path: str) -> None:
    # 只添加新聊天恢复账本，不回填旧消息，也不导入旧额度/资格迁移。
    from services.ai_reply_recovery import migrate
    migrate(cursor, db_path)


MIGRATIONS = (*MIGRATIONS, Migration('2026091602', 'ai_reply_recovery_v1', _ai_reply_recovery_v1))


'''
    return replace_once(text, 'class MigrationRunner:\n', hook + 'class MigrationRunner:\n')


def run(sync_maintenance: bool) -> None:
    baseline = json.loads((UNIT / 'production-baseline.json').read_text())
    prior = json.loads((PRIOR / 'manifest.json').read_text())
    assert baseline['database_report']['schema'] == '2026091601'
    assert baseline['hashes']['static/index.html'] == baseline['frontend_release_record']['index_sha256']
    for name, value in prior['production_expected_hashes'].items():
        assert baseline['hashes'][name] == value, '四份可靠性基底已变化: ' + name
    sources = {}
    for name, value in prior['overlay_hashes'].items():
        data = (PRIOR / 'source' / name).read_bytes()
        assert sha(data) == value
        sources[name] = data
    transforms = {'XianyuAutoAsync.py': listener, 'services/ai_conversation_state.py': conversation_state,
                  'application_runtime.py': application_runtime, 'schema_migrations.py': schema}
    for name, transform in transforms.items():
        source = sources.get(name, (UNIT / 'production' / name).read_bytes())
        sources[name] = transform(source.decode()).encode()
    for name in ['services/ai_reply_recovery.py', 'services/ai_reply_recovery_runtime.py']:
        sources[name] = (ROOT / name).read_bytes()
    output = UNIT / 'source'
    delta = []
    for name, data in sources.items():
        compile(ast.parse(data), name, 'exec')
        path = output / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
        old_path = UNIT / 'production' / name
        before = old_path.read_text() if old_path.exists() else ''
        delta.extend(difflib.unified_diff(before.splitlines(keepends=True), data.decode().splitlines(keepends=True),
                                        fromfile='a/' + name, tofile='b/' + name))
    (UNIT / 'production-completion.patch').write_text(''.join(delta))
    if sync_maintenance:
        original = UNIT / 'maintenance-before'; original.mkdir(exist_ok=True)
        for name, transform in transforms.items():
            path = ROOT / name
            old = path.read_bytes()
            backup = original / name; backup.parent.mkdir(parents=True, exist_ok=True)
            if backup.exists():
                # 已接线后不重复插入，必须仍等于从改前原件派生的结果。
                expected = transform(backup.read_text()).encode()
                assert old == expected, '维护源接线后被其他任务修改: ' + name
            else:
                backup.write_bytes(old)
                path.write_text(transform(old.decode()))
    hashes = {name: sha(data) for name, data in sources.items()}
    (UNIT / 'source-hashes.json').write_text(json.dumps(hashes, indent=2) + '\n')
    print(json.dumps({'status': 'SOURCE_ASSEMBLED', 'files': len(hashes), 'schema': '2026091602',
                      'frontend_changed': False, 'synced_maintenance': sync_maintenance}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sync-maintenance', action='store_true')
    run(parser.parse_args().sync_maintenance)
