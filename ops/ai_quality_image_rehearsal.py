#!/usr/bin/env python3
"""Read/write a synthetic upgraded database using candidate and rollback images.

Run only in a network-disabled disposable container, with /review mounted from
a newly created review directory. No production data volume is used.
"""

import json
import os
from pathlib import Path


def main():
    phase = os.environ['QUALITY_REHEARSAL_PHASE']
    if phase not in {'candidate', 'rollback'}:
        raise ValueError('invalid rehearsal phase')
    path = Path(os.environ['DB_PATH'])
    if path != Path('/review/data/rehearsal.sqlite3'):
        raise ValueError('an isolated review database is required')
    if phase == 'rollback' and not path.is_file():
        raise ValueError('candidate database must exist before rollback')
    from db_manager import DBManager
    from support_handoff import SupportService

    db = DBManager(str(path))
    try:
        version = db.conn.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0]
        assert version == '2026091403'
        assert len(list(db.conn.execute('PRAGMA table_info(support_context)'))) == 14
        account = 'image-rehearsal-shop'
        key = (account, 'image-rehearsal-chat', 'image-rehearsal-buyer', 'image-rehearsal-item')
        service = SupportService(db)
        if phase == 'candidate':
            owner = db.conn.execute('SELECT id FROM users ORDER BY id LIMIT 1').fetchone()[0]
            db.save_cookie(account, 'unb=image-rehearsal; cookie2=synthetic', owner)
            service.save_context(key, question='candidate question', buyer_facts={'review_amount': 700})
        else:
            row = db.conn.execute('SELECT question,buyer_facts FROM support_context WHERE cookie_id=?', (account,)).fetchone()
            assert row[0] == 'candidate question'
            assert json.loads(row[1]) == {'review_amount': 700}
            service.save_context(key, question='rollback code read and write', buyer_facts=json.loads(row[1]))
        with db.conn:
            db.conn.execute('''INSERT INTO ai_conversations
                (cookie_id,chat_id,user_id,item_id,role,content,source,delivery_state)
                VALUES(?,?,?,?,'buyer',?,'buyer','received')''', (*key, phase))
        row_count = db.conn.execute('SELECT COUNT(*) FROM ai_conversations WHERE cookie_id=?', (account,)).fetchone()[0]
        assert row_count == (1 if phase == 'candidate' else 2)
        assert db.conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert db.conn.execute('PRAGMA foreign_key_check').fetchall() == []
        print(json.dumps({'phase': phase, 'passed': True, 'schema': version,
                          'source_image_reads_upgraded_database': True,
                          'conversation_rows': row_count, 'production_data_used': False}))
    finally:
        db.close()


if __name__ == '__main__':
    main()
