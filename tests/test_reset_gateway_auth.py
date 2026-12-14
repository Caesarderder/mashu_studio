import unittest
from unittest import mock

from gateway import reset_auth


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
