import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from gateway.reset_grants import Grants, account_digest


class ResetGatewayGrantTests(unittest.TestCase):
    def test_owner_grant_binds_device_and_credit_and_blocks_other_device_after_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'gateway.db')
            account = account_digest('fake-openai-account')
            first_ref = hashlib.sha256(b'credit-one').hexdigest()
            second_ref = hashlib.sha256(b'credit-two').hexdigest()
            with sqlite3.connect(path) as conn:
                grants = Grants(conn, clock=lambda: 100)
                first = grants.issue(1, 1, account, first_ref)
                second = grants.issue(1, 2, account, second_ref)
                self.assertIsNone(grants.claim(first, 2, account, first_ref))
                self.assertIsNone(grants.claim(first, 1, account, second_ref))
                self.assertTrue(grants.claim(first, 1, account, first_ref)['new'])
                self.assertFalse(grants.claim(first, 1, account, first_ref)['new'])
                self.assertTrue(grants.finish(first, 1, 'unknown'))
            with sqlite3.connect(path) as conn:
                grants = Grants(conn, clock=lambda: 101)
                self.assertIsNone(grants.claim(second, 2, account, second_ref))
                self.assertEqual(grants.claim(first, 1, account, first_ref)['state'], 'unknown')

    def test_expiry_and_definitive_result(self):
        with sqlite3.connect(':memory:') as conn:
            time = [100]
            grants = Grants(conn, clock=lambda: time[0])
            account, ref = account_digest('acct'), hashlib.sha256(b'credit').hexdigest()
            expired = grants.issue(1, 1, account, ref, ttl=5)
            time[0] = 105
            self.assertIsNone(grants.claim(expired, 1, account, ref))
            first, second = grants.issue(1, 1, account, ref), grants.issue(1, 2, account, ref)
            self.assertTrue(grants.claim(first, 1, account, ref)['new'])
            self.assertTrue(grants.finish(first, 1, 'noCredit'))
            self.assertTrue(grants.claim(second, 2, account, ref)['new'])
