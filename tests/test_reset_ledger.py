import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import reset_ledger


class ResetLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / 'ledger.sqlite')
        self.conn = sqlite3.connect(self.path)
        self.addCleanup(self.conn.close)
        reset_ledger.initialize(self.conn)
        self.binding = ('owner', 'device', 'account', 'credit-secret')

    def test_single_use_survives_reopen_and_binding_mismatch(self):
        token = reset_ledger.prepare(self.conn, *self.binding, now=100)
        self.assertIsNone(reset_ledger.claim(self.conn, token, 'other', *self.binding[1:], now=101))
        first = reset_ledger.claim(self.conn, token, *self.binding, now=101)
        self.assertTrue(first['new'])
        with closing(sqlite3.connect(self.path)) as other:
            retry = reset_ledger.claim(other, token, *self.binding, now=2000)
            self.assertEqual(reset_ledger.status(other, token, 'owner')['state'], 'running')
            self.assertIsNone(reset_ledger.status(other, token, 'other'))
        self.assertFalse(retry['new'])
        self.assertEqual(first['key'], retry['key'])
        self.assertNotIn(token, str(self.conn.execute('SELECT * FROM reset_attempts').fetchall()))

    def test_expiry_and_uncertain_result_block_another_attempt(self):
        expired = reset_ledger.prepare(self.conn, *self.binding, now=100, ttl=5)
        self.assertIsNone(reset_ledger.claim(self.conn, expired, *self.binding, now=105))
        first = reset_ledger.prepare(self.conn, *self.binding, now=100)
        second = reset_ledger.prepare(self.conn, *self.binding, now=100)
        self.assertTrue(reset_ledger.claim(self.conn, first, *self.binding, now=101)['new'])
        self.assertTrue(reset_ledger.finish(self.conn, first, 'unknown'))
        self.assertIsNone(reset_ledger.claim(self.conn, second, *self.binding, now=101))
        retry = reset_ledger.claim(self.conn, first, *self.binding, now=101)
        self.assertEqual(retry['state'], 'unknown')
        self.assertFalse(retry['new'])

    def test_definitive_outcome_releases_account(self):
        first = reset_ledger.prepare(self.conn, *self.binding)
        second = reset_ledger.prepare(self.conn, *self.binding)
        reset_ledger.claim(self.conn, first, *self.binding)
        self.assertTrue(reset_ledger.finish(self.conn, first, 'nothingToReset'))
        self.assertTrue(reset_ledger.claim(self.conn, second, *self.binding)['new'])

    def test_same_account_on_two_devices_is_serialized(self):
        other_device = ('owner', 'other-device', 'account', 'another-credit')
        first = reset_ledger.prepare(self.conn, *self.binding)
        second = reset_ledger.prepare(self.conn, *other_device)
        self.assertTrue(reset_ledger.claim(self.conn, first, *self.binding)['new'])
        with closing(sqlite3.connect(self.path)) as other:
            self.assertIsNone(reset_ledger.claim(other, second, *other_device))
