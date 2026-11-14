#!/usr/bin/env python3
"""Exercise the captured production support code after additive migrations.

All rows, credentials and key files are synthetic and live in a temporary
directory. No production database, running service or trading API is touched.
This verifies the supplied source snapshot, never an arbitrary older image.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def rehearse(baseline_source: Path, expected_hash: str) -> dict:
    source_hash = hashlib.sha256(baseline_source.read_bytes()).hexdigest()
    if source_hash != expected_hash:
        raise ValueError('baseline_source_hash_mismatch')
    result = {'baseline_support_sha256': source_hash,
              'observed_at_utc': datetime.now(timezone.utc).isoformat(),
              'database_kind': 'synthetic', 'production_writes': False}
    with tempfile.TemporaryDirectory(prefix='xianyu-quality-rollback-') as directory:
        root = Path(directory)
        environment = {'DB_PATH': ':memory:', 'SQL_LOG_ENABLED': 'false'}
        for name in ('ACCOUNT_CREDENTIAL_KEY_FILE', 'AI_PROVIDER_KEY_FILE', 'SYSTEM_SECRET_KEY_FILE'):
            environment[name] = str(root / name.lower())
        with patch.dict(os.environ, environment):
            from loguru import logger
            logger.remove()
            import schema_migrations as schema
            from db_manager import DBManager

            spec = importlib.util.spec_from_file_location('quality_rollback_baseline', baseline_source)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            pre_upgrade = tuple(m for m in schema.MIGRATIONS if m.version <= '2026091302')
            path = root / 'isolated.db'
            with patch.object(schema, 'MIGRATIONS', pre_upgrade):
                db = DBManager(str(path))
            try:
                owner = db.get_user_by_username('admin')['id']
                db.save_cookie('rollback-fixture-shop', 'unb=fixture; cookie2=fixture', owner)
                baseline = module.SupportService(db)
                key = ('rollback-fixture-shop', 'fixture-chat', 'fixture-buyer', 'fixture-item')
                facts = {'quota_status': 'has', 'quota_amount': 500, 'source': 'synthetic_statement'}
                baseline.save_context(key, selected='fixture-order', question='发货了吗', buyer_facts=facts)
                assert schema.get_schema_version(db.conn) == '2026091302'
                assert len(db.conn.execute('PRAGMA table_info(support_context)').fetchall()) == 14
            finally:
                db.close()

            db = DBManager(str(path))
            try:
                result['upgraded_schema'] = schema.get_schema_version(db.conn)
                required = {'ai_conversation_sessions', 'ai_conversation_facts', 'ai_reply_feedback',
                            'ai_reply_feedback_candidates', 'ai_reply_feedback_evaluations', 'ai_reply_feedback_versions'}
                tables = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                assert required <= tables
                baseline = module.SupportService(db)
                assert baseline.context(key)['buyer_facts'] == facts
                # The rollback's real 14-column writer is executed on the new schema.
                baseline.save_context(key, selected='fixture-order', question='现在进度呢', buyer_facts=facts)
                assert baseline.context(key)['question'] == '现在进度呢'
                with db.conn:
                    db.conn.execute('''INSERT INTO ai_conversations
                        (cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state)
                        VALUES(?,?,?,?,'user','旧代码回退后仍可记录','buyer','received')''', key)
                assert db.conn.execute('SELECT COUNT(*) FROM ai_conversations WHERE cookie_id=?', (key[0],)).fetchone()[0] == 1
                assert schema.MigrationRunner(db.conn, str(path), backup_enabled=False).run() == []
                result['legacy_support_read_write'] = 'passed'
                result['legacy_conversation_insert'] = 'passed'
                result['repeat_migration'] = 'no_pending_migrations'
                result['new_tables_present'] = sorted(required)
                result['integrity'] = db.conn.execute('PRAGMA integrity_check').fetchone()[0]
                result['foreign_key_violations'] = len(db.conn.execute('PRAGMA foreign_key_check').fetchall())
                assert result['integrity'] == 'ok' and result['foreign_key_violations'] == 0
                try:
                    db.conn.execute('INSERT INTO support_context VALUES(?,?,?,?,?,?,?,?,?)', (*key, '', '[]', '', 0, 1))
                except sqlite3.OperationalError:
                    result['older_nine_value_writer'] = 'incompatible_not_a_rollback_target'
                else:
                    raise AssertionError('nine_value_insert_unexpectedly_succeeded')
            finally:
                db.close()
    result['passed'] = True
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-source', type=Path, required=True)
    parser.add_argument('--baseline-report', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    baseline = json.loads(args.baseline_report.read_text(encoding='utf-8'))
    result = rehearse(args.baseline_source, baseline['source_sha256']['support_handoff.py'])
    result['baseline_image'] = baseline['runtime']['image']
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    args.output.chmod(0o600)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
