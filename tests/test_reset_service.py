import copy
import tempfile
import unittest
from pathlib import Path
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import codex_reset
import reset_service


class ResetServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.account = {'id': 'pool-1', 'account_ref': 'acct-1', 'email': 'a@example.test',
                        'home': '/fake', 'device': 'device-1'}
        self.identity = {'account': {'type': 'chatgpt', 'email': 'a@example.test'}}
        self.limits = {'accountId': 'acct-1', 'rateLimits': {'primary': {'usedPercent': 95}},
                       'rateLimitResetCredits': {'availableCount': 1, 'credits': [
                           {'id': 'private-id', 'status': 'available', 'resetType': 'codexRateLimits', 'expiresAt': 2000}]}}
        self.account_fn = mock.Mock(side_effect=lambda _: dict(self.account))
        self.read = mock.Mock(side_effect=lambda _: (copy.deepcopy(self.identity), copy.deepcopy(self.limits)))
        self.presence = mock.Mock(return_value=True)
        self.consume = mock.Mock(return_value='reset')
        self.coordinator = mock.Mock()
        self.coordinator.acquire.return_value = True
        self.service = reset_service.ResetService(str(Path(self.tmp.name) / 'db'), self.account_fn,
                                                   self.read, self.presence, self.consume, clock=lambda: 1000,
                                                   coordinator=self.coordinator)
        self.ref = codex_reset.credit_ref('acct-1', 'private-id')

    def test_one_presence_and_one_consume_bound_to_account_credit_and_expiry(self):
        prepared = self.service.prepare('pool-1', self.ref)
        self.assertNotIn('private-id', str(prepared))
        self.assertEqual(self.service.confirm(prepared['token']), 'reset')
        self.assertEqual(self.service.confirm(prepared['token']), 'reset')
        self.presence.assert_called_once()
        self.consume.assert_called_once()
        self.assertEqual(self.consume.call_args.args[3], 'private-id')
        self.assertEqual(self.consume.call_args.kwargs['expected_expiry'], 2000)
        self.coordinator.release.assert_called_once()

    def test_cancel_and_identity_change_do_not_consume(self):
        first = self.service.prepare('pool-1', self.ref)
        self.presence.return_value = False
        self.assertIsNone(self.service.confirm(first['token']))
        self.consume.assert_not_called()
        self.presence.return_value = True
        self.account['account_ref'] = 'other'
        self.assertIsNone(self.service.confirm(first['token']))
        self.consume.assert_not_called()

    def test_unknown_result_blocks_other_authorization(self):
        first = self.service.prepare('pool-1', self.ref)
        second = self.service.prepare('pool-1', self.ref)
        self.consume.return_value = None
        self.assertEqual(self.service.confirm(first['token']), 'unknown')
        self.coordinator.release.assert_not_called()
        self.assertIsNone(self.service.confirm(second['token']))
        self.consume.assert_called_once()

    def test_without_cross_device_coordinator_is_disabled(self):
        prepared = self.service.prepare('pool-1', self.ref)
        self.service.coordinator = None
        self.assertIsNone(self.service.confirm(prepared['token']))
        self.presence.assert_not_called()
        self.consume.assert_not_called()

    def test_missing_usage_or_expiry_refuses_prepare(self):
        self.limits['rateLimits'] = {}
        self.assertIsNone(self.service.prepare('pool-1', self.ref))
        self.limits['rateLimits'] = {'primary': {'usedPercent': 90}}
        self.limits['rateLimitResetCredits']['credits'][0].pop('expiresAt')
        self.assertIsNone(self.service.prepare('pool-1', self.ref))
