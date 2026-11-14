import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    'ai_reply_audit', Path(__file__).resolve().parents[1] / 'tools' / 'ai_reply_audit.py',
)
audit_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_module)


class AIReplyAuditTests(unittest.TestCase):
    def test_readonly_audit_outputs_counts_without_raw_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'audit.db'
            conn = sqlite3.connect(path)
            conn.executescript('''
                CREATE TABLE ai_conversations (
                    id INTEGER PRIMARY KEY, cookie_id TEXT, chat_id TEXT, role TEXT,
                    content TEXT, intent TEXT, order_id TEXT, source TEXT,
                    delivery_state TEXT, created_at TEXT
                );
                CREATE TABLE orders (status_synced_at TEXT, status_source TEXT);
            ''')
            conn.executemany(
                "INSERT INTO ai_conversations VALUES (?, 'private-account', 'private-chat', ?, ?, ?, 'private-order', ?, ?, datetime('now'))",
                [
                    (1, 'user', '订单号1234567890123456789在哪里', 'shipping', 'buyer', 'received'),
                    (2, 'assistant', audit_module.FIXED_MULTI, 'shipping', 'assistant_generated', 'ambiguous'),
                ],
            )
            conn.commit()
            conn.close()
            report = audit_module.audit(str(path), 24)
            rendered = json.dumps(report, ensure_ascii=False)
            self.assertEqual(report['row_count'], 2)
            self.assertEqual(report['reply_classes']['multiple_order_clarify'], 1)
            self.assertNotIn('private-account', rendered)
            self.assertNotIn('private-chat', rendered)
            self.assertNotIn('1234567890123456789', rendered)
            self.assertNotIn(audit_module.FIXED_MULTI, rendered)
