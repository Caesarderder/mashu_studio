import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from gateway import reset_reminders


class ResetReminderTests(unittest.TestCase):
    def test_one_credit_reminded_only_once_across_connections_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'gateway.db')
            account = hashlib.sha256(b'fake-account').hexdigest()
            credit = hashlib.sha256(b'fake-credit').hexdigest()
            with closing(sqlite3.connect(path)) as conn:
                self.assertFalse(reset_reminders.claim(conn, account, credit, 100 + 73 * 3600, now=100))
                self.assertTrue(reset_reminders.claim(conn, account, credit, 100 + 72 * 3600, now=100))
            with closing(sqlite3.connect(path)) as conn:
                self.assertFalse(reset_reminders.claim(conn, account, credit, 100 + 3600, now=100))
                self.assertFalse(reset_reminders.claim(conn, account, credit, 99, now=100))
                self.assertNotIn('fake-credit', str(conn.execute('SELECT * FROM reset_reminders').fetchall()))
