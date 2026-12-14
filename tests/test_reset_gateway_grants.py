import hashlib
from contextlib import closing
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
            first_binding, second_binding = {'expiry': 500}, {'expiry': 600}
            with closing(sqlite3.connect(path)) as conn:
                grants = Grants(conn, clock=lambda: 100)
                first = grants.issue(1, 1, account, first_ref, 'challenge-one', first_binding)
                self.assertIsNone(grants.issue(1, 1, account, first_ref, 'challenge-one', first_binding))
                second = grants.issue(1, 2, account, second_ref, 'challenge-two', second_binding)
                self.assertIsNone(grants.claim(first, 2, 1, account, first_ref, first_binding))
                self.assertIsNone(grants.claim(first, 1, 2, account, first_ref, first_binding))
                self.assertIsNone(grants.claim(first, 1, 1, account, second_ref, first_binding))
                self.assertIsNone(grants.claim(first, 1, 1, account, first_ref, {'expiry': 501}))
                self.assertTrue(grants.claim(first, 1, 1, account, first_ref, first_binding)['new'])
                self.assertFalse(grants.claim(first, 1, 1, account, first_ref, first_binding)['new'])
                self.assertTrue(grants.finish(first, 1, 1, 'unknown'))
            with closing(sqlite3.connect(path)) as conn:
                grants = Grants(conn, clock=lambda: 101)
                self.assertIsNone(grants.claim(second, 1, 2, account, second_ref, second_binding))
                self.assertEqual(grants.claim(first, 1, 1, account, first_ref, first_binding)['state'], 'unknown')

    def test_expiry_and_definitive_result(self):
        with closing(sqlite3.connect(':memory:')) as conn:
            time = [100]
            grants = Grants(conn, clock=lambda: time[0])
            account, ref = account_digest('acct'), hashlib.sha256(b'credit').hexdigest()
            binding = {'expiry': None}
            expired = grants.issue(1, 1, account, ref, 'expired', binding, ttl=5)
            time[0] = 105
            self.assertIsNone(grants.claim(expired, 1, 1, account, ref, binding))
            first, second = grants.issue(1, 1, account, ref, 'first', binding), grants.issue(1, 2, account, ref, 'second', binding)
            self.assertTrue(grants.claim(first, 1, 1, account, ref, binding)['new'])
            self.assertFalse(grants.local_acquire(1, 2, account, hashlib.sha256(b'local').hexdigest()))
            self.assertFalse(grants.local_release(1, 1, account, hashlib.sha256(first.encode()).hexdigest()))
            self.assertTrue(grants.finish(first, 1, 1, 'noCredit'))
            self.assertTrue(grants.claim(second, 1, 2, account, ref, binding)['new'])

    def test_local_lock_excludes_other_device_and_survives_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'gateway.db')
            account = account_digest('acct')
            attempt = hashlib.sha256(b'local-attempt').hexdigest()
            other = hashlib.sha256(b'other').hexdigest()
            with closing(sqlite3.connect(path)) as conn:
                grants = Grants(conn)
                self.assertTrue(grants.local_acquire(1, 1, account, attempt))
                self.assertTrue(grants.local_acquire(1, 1, account, attempt))
                self.assertFalse(grants.local_acquire(1, 2, account, other))
            with closing(sqlite3.connect(path)) as conn:
                grants = Grants(conn)
                self.assertFalse(grants.local_release(1, 2, account, attempt))
                self.assertTrue(grants.local_release(1, 1, account, attempt))
