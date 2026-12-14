import sys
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
