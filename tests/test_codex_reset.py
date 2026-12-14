import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import codex_reset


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
            result = codex_reset.read_snapshot(tmp, executable=str(script), timeout=2)
            self.assertEqual(result, ({'request': 'account/read'}, {'request': 'account/rateLimits/read'}))
            self.assertLess(time.monotonic() - started, 2)

    def test_timeout_kills_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'codex'
            script.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n')
            script.chmod(0o755)
            started = time.monotonic()
            self.assertIsNone(codex_reset.read_snapshot(tmp, executable=str(script), timeout=.2))
            self.assertLess(time.monotonic() - started, 2)
