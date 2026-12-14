import copy
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
import sys
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import codex_reset
import reset_service
import reset_ledger
from gateway.reset_grants import Grants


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
        self.assertEqual(self.consume.call_count, 2)
        self.assertEqual(self.consume.call_args_list[0], self.consume.call_args_list[1])

    def test_timeout_retries_same_credit_and_key_after_recheck(self):
        self.consume.side_effect = [None, 'alreadyRedeemed']
        prepared = self.service.prepare('pool-1', self.ref)
        self.assertEqual(self.service.confirm(prepared['token']), 'alreadyRedeemed')
        self.assertEqual(self.consume.call_count, 2)
        self.assertEqual(self.consume.call_args_list[0], self.consume.call_args_list[1])

    def test_timeout_then_changed_snapshot_stays_unknown(self):
        self.consume.side_effect = [None, 'notDispatched']
        prepared = self.service.prepare('pool-1', self.ref)
        self.assertEqual(self.service.confirm(prepared['token']), 'unknown')
        self.coordinator.release.assert_not_called()

    def test_restart_recovers_only_same_authorized_attempt_before_deadline(self):
        prepared = self.service.prepare('pool-1', self.ref)
        conn = sqlite3.connect(self.service.db_path)
        try:
            attempt = reset_ledger.claim(conn, prepared['token'], 'local-owner', 'device-1', 'acct-1', 'private-id', now=1000)
            reset_ledger.finish(conn, prepared['token'], 'unknown')
        finally:
            conn.close()
        fresh = reset_service.ResetService(self.service.db_path, self.account_fn, self.read, self.presence,
                                            self.consume, clock=lambda: 1001, coordinator=self.coordinator)
        self.consume.return_value = 'alreadyRedeemed'
        self.assertEqual(fresh.recover_local(prepared['token']), 'alreadyRedeemed')
        self.assertEqual(self.consume.call_args.args[4], attempt['key'])
        self.presence.assert_not_called()

    def test_recovery_after_authorization_expires_does_not_consume(self):
        prepared = self.service.prepare('pool-1', self.ref)
        conn = sqlite3.connect(self.service.db_path)
        try:
            reset_ledger.claim(conn, prepared['token'], 'local-owner', 'device-1', 'acct-1', 'private-id', now=1000)
            reset_ledger.finish(conn, prepared['token'], 'unknown')
        finally:
            conn.close()
        fresh = reset_service.ResetService(self.service.db_path, self.account_fn, self.read, self.presence,
                                            self.consume, clock=lambda: 1120, coordinator=self.coordinator)
        self.assertIsNone(fresh.recover_local(prepared['token']))
        self.consume.assert_not_called()

    def test_without_cross_device_coordinator_is_disabled(self):
        prepared = self.service.prepare('pool-1', self.ref)
        self.service.coordinator = None
        self.assertIsNone(self.service.confirm(prepared['token']))
        self.presence.assert_not_called()
        self.consume.assert_not_called()

    def test_remote_only_runs_after_gateway_claim_and_never_prompts_local_biometric(self):
        prepared = self.service.prepare('pool-1', self.ref, actor='gateway:1')
        gateway = mock.Mock()
        gateway.claim.return_value = False
        self.assertIsNone(self.service.confirm_remote(prepared['token'], 'fake-grant', gateway))
        self.consume.assert_not_called()
        gateway.claim.return_value = 1
        self.assertEqual(self.service.confirm_remote(prepared['token'], 'fake-grant', gateway), 'reset')
        self.assertEqual(self.service.confirm_remote(prepared['token'], 'fake-grant', gateway), 'reset')
        self.presence.assert_not_called()
        self.consume.assert_called_once()
        binding = gateway.claim.call_args.args[3]
        self.assertEqual(binding['email'], 'a@example.test')
        self.assertEqual(binding['expiry'], 2000)
        gateway.finish.assert_called_once_with('fake-grant', 'reset')

    def test_missing_usage_or_expiry_refuses_prepare(self):
        self.limits['rateLimits'] = {}
        self.assertIsNone(self.service.prepare('pool-1', self.ref))
        self.limits['rateLimits'] = {'primary': {'usedPercent': 90}}
        self.limits['rateLimitResetCredits']['credits'][0].pop('expiresAt')
        self.assertIsNone(self.service.prepare('pool-1', self.ref))

    def test_gateway_grant_checks_displayed_binding_before_fake_consume(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        grants = Grants(conn, clock=lambda: 1000)
        account_hash = hashlib.sha256(b'mashu-reset-account-v1\0acct-1').hexdigest()
        binding = {'account': 'pool-1', 'account_hash': account_hash, 'email': 'a@example.test',
                   'ref': self.ref, 'expiry': 2000, 'usage': {'primary': 95, 'secondary': None}}
        grant = grants.issue(1, 2, account_hash, self.ref, 'challenge', binding)

        class Gateway:
            def claim(self, token, account, ref, shown):
                result = grants.claim(token, 1, 2, account, ref, shown)
                return 1 if result and result['new'] else None

            def finish(self, token, outcome):
                return grants.finish(token, 1, 2, outcome)

        prepared = self.service.prepare('pool-1', self.ref, actor='gateway:1')
        self.limits['rateLimits']['primary']['usedPercent'] = 96
        changed = self.service.prepare('pool-1', self.ref, actor='gateway:1')
        self.assertIsNone(self.service.confirm_remote(changed['token'], grant, Gateway()))
        self.consume.assert_not_called()
        self.assertEqual(self.service.confirm_remote(prepared['token'], grant, Gateway()), 'reset')
        self.consume.assert_called_once()
