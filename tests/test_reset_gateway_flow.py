import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gateway.app import Gateway
from gateway.httpd import json_response
from gateway.reset_challenges import Challenges
from gateway.reset_grants import Grants
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import codex_reset
import reset_service


class Body:
    def __init__(self, data):
        self.data = data

    def __aiter__(self):
        async def run():
            yield self.data
        return run()

    async def aclose(self):
        pass


class ResetGatewayFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_controller_cannot_authorize(self):
        user = {'id': 3, 'username': 'shared', 'role': 'member'}
        dev = {'id': 2, 'name': 'device', 'owner_id': 1}
        store = mock.Mock()
        store.device_by_name.return_value = dev
        store.device_perm.return_value = 'control'
        gw = SimpleNamespace(require=lambda _: (None, user), store=store)
        req = SimpleNamespace()
        with mock.patch('gateway.app.reset_auth.verify_owner', new=mock.AsyncMock()) as verify:
            response = await Gateway.api_reset_authorize(gw, req, 'device')
        self.assertEqual(response.status, 403)
        verify.assert_not_awaited()

    async def test_one_reauthenticated_challenge_dispatches_only_once(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        user = {'id': 1, 'username': 'owner', 'role': 'member'}
        dev = {'id': 2, 'name': 'device', 'owner_id': 1}
        details = {'account': 'cx-1', 'account_hash': 'a' * 64, 'email': 'owner@example.test',
                   'usage': {'primary': 90, 'secondary': None}}
        credit = {'ref': 'b' * 64, 'expires_at': 500, 'expiry_known': True, 'type': 'codexRateLimits'}
        challenges = Challenges(clock=lambda: 100)
        token = challenges.issue(1, 2, details, credit)
        displayed = {**details, 'reset_credits': {'available_count': 1, 'credits': [{**credit, 'challenge': 'fresh'}]}}
        req = SimpleNamespace(json=lambda: {'challenge': token, 'password': 'fake', 'totp': '000000'},
                              client_ip='127.0.0.1', query={})
        store = mock.Mock()
        store.device_by_name.return_value = dev
        store.device_perm.return_value = 'control'
        tunnel = mock.Mock()
        tunnel.request = mock.AsyncMock(return_value=(200, [], Body(json.dumps({'outcome': 'reset'}).encode())))
        hub = mock.Mock()
        hub.get.return_value = tunnel
        gw = SimpleNamespace(require=lambda _: (None, user), store=store, hub=hub,
                             cfg=SimpleNamespace(login_window_minutes=15, login_max_user_failures=5, login_max_ip_failures=20),
                             reset_challenges=challenges, reset_grants=Grants(conn, clock=lambda: 100),
                             api_reset_candidates=mock.AsyncMock(return_value=json_response({'details': displayed})),
                             _dev_tokens={2: (tunnel, 'fake-web-token')}, _ov_cache={}, _ov_good={})
        with mock.patch('gateway.app.reset_auth.verify_owner', new=mock.AsyncMock(return_value=True)):
            first = await Gateway.api_reset_authorize(gw, req, 'device')
            second = await Gateway.api_reset_authorize(gw, req, 'device')
        self.assertEqual(first.status, 200)
        self.assertEqual(json.loads(first.body)['outcome'], 'reset')
        self.assertEqual(second.status, 409)
        self.assertEqual(tunnel.request.await_count, 1)
        self.assertNotIn('fake', first.body.decode())

    async def test_gateway_to_device_uses_bound_fake_credit_once(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        user = {'id': 1, 'username': 'owner', 'role': 'member'}
        dev = {'id': 2, 'name': 'device', 'owner_id': 1}
        account = {'id': 'cx-1', 'account_ref': 'fake-acct', 'email': 'a@example.test', 'home': '/fake', 'device': 'device'}
        ref = codex_reset.credit_ref('fake-acct', 'fake-credit')
        import hashlib
        account_hash = hashlib.sha256(b'mashu-reset-account-v1\0fake-acct').hexdigest()
        details = {'account': 'cx-1', 'account_hash': account_hash, 'email': account['email'],
                   'usage': {'primary': 90, 'secondary': None}}
        credit = {'ref': ref, 'expires_at': 2000, 'expiry_known': True, 'type': 'codexRateLimits'}
        challenges = Challenges(clock=lambda: 1000)
        challenge = challenges.issue(1, 2, details, credit)
        displayed = {**details, 'reset_credits': {'available_count': 1, 'credits': [{**credit, 'challenge': 'fresh'}]}}
        limits = {'accountId': 'fake-acct', 'rateLimits': {'primary': {'usedPercent': 90}},
                  'rateLimitResetCredits': {'availableCount': 1, 'credits': [{'id': 'fake-credit', 'status': 'available',
                      'resetType': 'codexRateLimits', 'expiresAt': 2000}]}}
        read = lambda _: ({'account': {'type': 'chatgpt', 'email': account['email']}}, limits)
        consume, presence = mock.Mock(return_value='reset'), mock.Mock(return_value=True)
        service = reset_service.ResetService(str(Path(tmp.name) / 'device.db'), lambda _: account, read, presence, consume, clock=lambda: 1000)
        grants = Grants(conn, clock=lambda: 1000)

        class DeviceGateway:
            def claim(self, token, account_hash_, ref_, binding):
                result = grants.claim(token, 1, 2, account_hash_, ref_, binding)
                return 1 if result and result['new'] else None
            def finish(self, token, outcome):
                return grants.finish(token, 1, 2, outcome)

        async def dispatch(method, path, headers, payload, header_timeout):
            data = json.loads(payload)
            prepared = service.prepare(data['account'], data['ref'], actor=f"gateway:{data['owner_id']}")
            result = service.confirm_remote(prepared['token'], data['grant'], DeviceGateway())
            return 200, [], Body(json.dumps({'outcome': result}).encode())

        tunnel = mock.Mock()
        tunnel.request = mock.AsyncMock(side_effect=dispatch)
        store, hub = mock.Mock(), mock.Mock()
        store.device_by_name.return_value = dev
        store.device_perm.return_value = 'control'
        hub.get.return_value = tunnel
        req = SimpleNamespace(json=lambda: {'challenge': challenge, 'password': 'fake', 'totp': '000000'},
                              client_ip='127.0.0.1', query={})
        gw = SimpleNamespace(require=lambda _: (None, user), store=store, hub=hub,
                             cfg=SimpleNamespace(login_window_minutes=15, login_max_user_failures=5, login_max_ip_failures=20),
                             reset_challenges=challenges, reset_grants=grants,
                             api_reset_candidates=mock.AsyncMock(return_value=json_response({'details': displayed})),
                             _dev_tokens={2: (tunnel, 'fake-web-token')}, _ov_cache={}, _ov_good={})
        with mock.patch('gateway.app.reset_auth.verify_owner', new=mock.AsyncMock(return_value=True)):
            response = await Gateway.api_reset_authorize(gw, req, 'device')
        self.assertEqual(json.loads(response.body)['outcome'], 'reset')
        consume.assert_called_once()
        presence.assert_not_called()
