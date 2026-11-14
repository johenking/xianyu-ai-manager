"""Upgrade a recorded early quality schema without losing existing evidence."""

import sqlite3

from schema_migrations import MIGRATIONS, MigrationRunner
from services.ai_conversation_state import migrate as migrate_state
from services.ai_reply_feedback import migrate as migrate_feedback


def test_early_1402_database_receives_new_fields_in_a_new_migration(tmp_path, monkeypatch):
    for name in ('ACCOUNT_CREDENTIAL_KEY_FILE', 'AI_PROVIDER_KEY_FILE', 'SYSTEM_SECRET_KEY_FILE'):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    connection = sqlite3.connect(':memory:')
    try:
        connection.executescript('''
            CREATE TABLE users(id INTEGER PRIMARY KEY);
            CREATE TABLE cookies(id TEXT PRIMARY KEY, user_id INTEGER);
            CREATE TABLE ai_faq_entries(id INTEGER PRIMARY KEY);
            CREATE TABLE schema_migrations(version TEXT PRIMARY KEY, name TEXT,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        ''')
        migrate_state(connection.cursor())
        migrate_feedback(connection.cursor())
        for column in ('review_confirmation_hash', 'review_confirmation_by_user_id', 'review_confirmation_at'):
            connection.execute(f'ALTER TABLE ai_reply_feedback_candidates DROP COLUMN {column}')
        connection.execute('ALTER TABLE ai_conversation_sessions DROP COLUMN pending_question_generation')
        connection.executemany('INSERT INTO schema_migrations(version,name) VALUES(?,?)', [
            (migration.version, migration.name) for migration in MIGRATIONS
            if migration.version <= '2026091402'
        ])
        connection.execute('''INSERT INTO ai_conversation_sessions
            (cookie_id,chat_id,buyer_id,item_id,latest_event_id,generation,updated_at)
            VALUES('migration-shop','migration-chat','migration-buyer','migration-item','old-event',3,1)''')
        connection.commit()
        runner = MigrationRunner(connection, str(tmp_path / 'rehearsal.db'), backup_enabled=False)
        assert runner.run() == ['2026091403', '2026091501', '2026091502']
        candidate_columns = {row[1] for row in connection.execute('PRAGMA table_info(ai_reply_feedback_candidates)')}
        assert {'review_confirmation_hash', 'review_confirmation_by_user_id', 'review_confirmation_at'} <= candidate_columns
        assert connection.execute('SELECT generation,pending_question_generation FROM ai_conversation_sessions').fetchone() == (3, 0)
        assert runner.run() == []
        assert connection.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    finally:
        connection.close()
