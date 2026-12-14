import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import reset_remote


class ResetRemoteTests(unittest.TestCase):
    def test_only_https_origin_and_no_redirects(self):
        for origin in ('http://example.test', 'https://user:pass@example.test', 'https://example.test/path',
                       'https://example.test/?q=1', 'https://example.test\n.evil'):
            with self.assertRaises(ValueError):
                reset_remote.GatewayClient(origin, 'fake-device-key')
        self.assertIsNone(reset_remote._NoRedirect().redirect_request(None, None, 302, '', {}, 'https://other.test'))

    def test_claim_accepts_only_new_grant(self):
        client = reset_remote.GatewayClient('https://example.test', 'fake-device-key')
        client._post = mock.Mock(return_value={'new': True, 'state': 'running', 'owner_id': 4})
        self.assertEqual(client.claim('fake-grant', 'a' * 64, 'b' * 64, {'expiry': 123}), 4)
        client._post.return_value = {'new': False, 'state': 'running'}
        self.assertIsNone(client.claim('fake-grant', 'a' * 64, 'b' * 64, {'expiry': 123}))
        client._post.return_value = {'ok': False}
        self.assertFalse(client.finish('fake-grant', 'reset'))
