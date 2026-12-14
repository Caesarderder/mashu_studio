import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import codex_reset
import studio
from gateway.app import summarize_quota


class ResetSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.account = {'account': {'type': 'chatgpt', 'email': 'one@example.test'}}
        self.limits = {'accountId': 'account-1', 'rateLimitResetCredits': {'availableCount': 1, 'credits': [
            {'id': 'secret-id', 'status': 'available', 'resetType': 'codexRateLimits', 'expiresAt': 2000000000}]}}

    def snapshot(self):
        return codex_reset.public_snapshot(self.account, self.limits, 'account-1', 'one@example.test')

    def test_redacts_id_and_preserves_unknown_details(self):
        result = self.snapshot()
        self.assertEqual(result['available_count'], 1)
        self.assertNotIn('secret-id', str(result))
        self.limits['rateLimitResetCredits']['credits'] = None
        self.assertIsNone(self.snapshot()['credits'])

    def test_rejects_account_mismatch_and_unknown_count(self):
        self.limits['accountId'] = 'other'
        self.assertIsNone(self.snapshot())
        self.limits['accountId'] = 'account-1'
        self.limits['rateLimitResetCredits']['availableCount'] = None
        self.assertIsNone(self.snapshot())

    def test_zero_is_known(self):
        self.limits['rateLimitResetCredits'] = {'availableCount': 0, 'credits': []}
        self.assertEqual(self.snapshot()['available_count'], 0)

    def test_missing_expiry_differs_from_no_expiry(self):
        credit = self.limits['rateLimitResetCredits']['credits'][0]
        credit.pop('expiresAt')
        self.assertFalse(self.snapshot()['credits'][0]['expiry_known'])
        credit['expiresAt'] = None
        self.assertTrue(self.snapshot()['credits'][0]['expiry_known'])
        credit['expiresAt'] = float('nan')
        self.assertEqual(self.snapshot()['credits'], [])

    def test_malformed_email_is_rejected(self):
        self.account['account']['email'] = 123
        self.assertIsNone(self.snapshot())


class ResetProtocolTests(unittest.TestCase):
    def test_reads_protocol_and_cleans_up_hung_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'codex'
            script.write_text('''#!/usr/bin/env python3
import json, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg:
        print(json.dumps({"id": msg["id"], "result": {"request": msg["method"]}}), flush=True)
        if msg["id"] == 3:
            time.sleep(60)
''')
            script.chmod(0o755)
            started = time.monotonic()
            result = codex_reset.read_snapshot(tmp, executable=str(script), timeout=8)
            self.assertEqual(result, ({'request': 'account/read'}, {'request': 'account/rateLimits/read'}))
            self.assertLess(time.monotonic() - started, 8)


class ResetCacheTests(unittest.TestCase):
    def test_limits_parallel_reads_and_discards_old_identity(self):
        cache = codex_reset.SnapshotCache(workers=1)
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def old_read():
            started.set()
            release.wait(2)
            finished.set()
            return {'available_count': 4}

        self.assertIsNone(cache.get('one', 'old', old_read))
        self.assertTrue(started.wait(2))
        self.assertIsNone(cache.get('one', 'new', lambda: {'available_count': 1}))
        self.assertIsNone(cache.get('two', 'same', lambda: self.fail('worker limit exceeded')))
        worker = next(t for t in threading.enumerate() if t.name == 'codex-reset-read')
        release.set()
        self.assertTrue(finished.wait(2))
        worker.join(2)
        with cache.lock:
            self.assertNotIn(('one', 'old'), cache.entries)

    def test_timeout_kills_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'codex'
            script.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n')
            script.chmod(0o755)
            started = time.monotonic()
            self.assertIsNone(codex_reset.read_snapshot(tmp, executable=str(script), timeout=.2))
            self.assertLess(time.monotonic() - started, 2)


class ResetGatewayTests(unittest.TestCase):
    def test_summary_keeps_only_public_credit_fields_without_quota_windows(self):
        limits = {'codex': {'accounts': [{'label': 'one@example.test', 'reset_credits': {
            'available_count': 1, 'at': 2000000000, 'credits': [{
                'id': 'private-credit-id', 'type': 'codexRateLimits', 'expiry_known': True, 'expires_at': 2000000000}]}}]}}
        item = summarize_quota(limits)['items'][0]
        self.assertEqual(item['reset_credits']['available_count'], 1)
        self.assertNotIn('private-credit-id', str(item))
        self.assertNotIn('one@example.test', str(item))


class ResetAccountIntegrationTests(unittest.TestCase):
    def test_identity_checked_before_and_after_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'auth.json').write_text('{}')
            account = {'id': 'cx-1', 'email': 'one@example.test'}
            record = {**account, 'account_ref': 'account-1'}
            identity = {'logged_in': True, 'account_id': 'account-1', 'email': 'one@example.test'}
            snap = ({'account': {'type': 'chatgpt', 'email': 'one@example.test'}},
                    {'accountId': 'account-1', 'rateLimitResetCredits': {'availableCount': 0, 'credits': []}})
            cache = mock.Mock()
            cache.get.side_effect = lambda key, fingerprint, load: load()
            pool = mock.Mock()
            pool.get.return_value = record
            with mock.patch.object(studio, '_RESET_Q', cache), mock.patch.object(studio, 'pool', return_value=pool), \
                 mock.patch.object(studio, 'codex_acct_home', return_value=home), \
                 mock.patch.object(studio.acct, 'codex_auth_info', return_value=identity), \
                 mock.patch.object(codex_reset, 'read_snapshot', return_value=snap) as read, \
                 mock.patch.object(studio, 'ACCOUNTS_THREADED', True), mock.patch.dict('os.environ', {'MASHU_NO_BG_REFRESH': ''}):
                self.assertEqual(studio.codex_acct_reset_credits(account, record)['available_count'], 0)
                pool.get.side_effect = [record, {**record, 'account_ref': 'different'}]
                self.assertIsNone(studio.codex_acct_reset_credits(account, record))
                pool.get.side_effect = None
                pool.get.return_value = {**record, 'account_ref': 'different'}
                read.reset_mock()
                self.assertIsNone(studio.codex_acct_reset_credits(account, record))
                read.assert_not_called()
