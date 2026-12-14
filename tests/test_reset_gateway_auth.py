import unittest
from types import SimpleNamespace
from unittest import mock

from gateway import reset_auth
from gateway.app import Gateway, policy_paths, reset_candidate_view, reset_details_allowed, sensitive_device_file, shared_quota


class ResetGatewayAuthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = {'id': 1, 'role': 'member', 'pw_hash': 'hash', 'totp_enabled': True}
        self.device = {'id': 2, 'owner_id': 1, 'disabled': False}
        self.store = mock.Mock()
        self.store.user.return_value = self.user
        self.store.device.return_value = self.device
        self.store.user_active.return_value = True
        self.store.device_perm.return_value = 'control'
        self.store.failures.return_value = {'n': 0}
        self.store.totp_check.return_value = True

    async def test_shared_controller_is_never_owner(self):
        self.device['owner_id'] = 3
        with mock.patch.object(reset_auth.security, 'verify_password') as password:
            self.assertFalse(await reset_auth.verify_owner(self.store, 1, 2, 'fake', '000000', ip='127.0.0.1'))
            password.assert_not_called()

    def test_sensitive_detail_is_owner_only_and_path_normalized(self):
        self.assertTrue(reset_details_allowed(self.user, self.device))
        self.assertFalse(reset_details_allowed({**self.user, 'id': 3}, self.device))
        self.assertFalse(reset_details_allowed({**self.user, 'role': 'guest'}, self.device))
        self.assertFalse(reset_details_allowed({}, {}))
        self.assertIn('/api/reset/details', policy_paths('/api/reset/details;ignored?account=x'))
        self.assertTrue(sensitive_device_file('/Users/example/.mashu-remote/device.json'))

    def test_candidate_view_is_whitelisted(self):
        details = {'account': 'cx-1', 'email': 'a@example.test', 'account_hash': 'a' * 64,
                   'private': 'secret', 'usage': {'primary': 90, 'other': 'secret'},
                   'reset_credits': {'available_count': 1, 'credits': [{'ref': 'b' * 64, 'id': 'secret',
                       'type': 'codexRateLimits', 'expires_at': 2000000000, 'expiry_known': True}]}}
        view = reset_candidate_view(details, 'cx-1')
        self.assertNotIn('secret', str(view))
        self.assertEqual(view['reset_credits']['credits'][0]['ref'], 'b' * 64)

    async def test_shared_control_cannot_fetch_device_details(self):
        shared = {**self.user, 'id': 3, 'username': 'shared'}
        self.store.device_by_name.return_value = self.device
        gateway = SimpleNamespace(store=self.store, _device_session=lambda req, dev: ({'id': 'session'}, shared, 'control'))
        req = SimpleNamespace(path='/api/reset/details', target='/api/reset/details?account=cx-1', method='GET')
        response = await Gateway.device_request(gateway, req, 'device')
        self.assertEqual(response.status, 403)

    def test_shared_summary_has_no_account_or_credit_selector(self):
        quota = {'items': [{'account': 'cx-1', 'reset_credits': {'credits': [{'ref': 'secret-ref', 'expires_at': 42}]}}]}
        view = shared_quota(quota)
        self.assertNotIn('secret-ref', str(view))
        self.assertNotIn('cx-1', str(view))
        self.assertIn('secret-ref', str(quota))

    async def test_owner_password_and_totp_are_both_required(self):
        with mock.patch.object(reset_auth.security, 'verify_password', return_value=True):
            self.store.totp_check.return_value = False
            self.assertFalse(await reset_auth.verify_owner(self.store, 1, 2, 'fake', '000000', ip='127.0.0.1'))
            self.store.totp_check.return_value = True
            self.assertTrue(await reset_auth.verify_owner(self.store, 1, 2, 'fake', '111111', ip='127.0.0.1'))

    async def test_owner_change_during_password_check_is_rejected(self):
        self.store.device.side_effect = [dict(self.device), {**self.device, 'owner_id': 3}]
        with mock.patch.object(reset_auth.security, 'verify_password', return_value=True):
            self.assertFalse(await reset_auth.verify_owner(self.store, 1, 2, 'fake', '000000', ip='127.0.0.1'))
