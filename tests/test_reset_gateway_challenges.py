import unittest

from gateway.reset_challenges import Challenges


class ResetGatewayChallengeTests(unittest.TestCase):
    def test_binding_expiry_and_tampering(self):
        now = [100]
        challenges = Challenges(clock=lambda: now[0])
        details = {'account': 'cx-1', 'account_hash': 'a' * 64, 'email': 'a@example.test',
                   'usage': {'primary': 90, 'secondary': None}}
        credit = {'ref': 'b' * 64, 'expires_at': 500}
        token = challenges.issue(1, 2, details, credit)
        self.assertEqual(challenges.verify(token, 1, 2)['ref'], credit['ref'])
        self.assertIsNone(challenges.verify(token, 3, 2))
        self.assertIsNone(challenges.verify(token, 1, 3))
        self.assertIsNone(challenges.verify(token + 'x', 1, 2))
        now[0] = 220
        self.assertIsNone(challenges.verify(token, 1, 2))
