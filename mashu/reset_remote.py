"""Device-side verification of gateway reset grants over authenticated HTTPS."""
import json
import hashlib
import os
import ssl
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, HTTPRedirectHandler, HTTPSHandler, build_opener

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def registered_client():
    path = Path(os.environ.get('MASHU_REMOTE_HOME') or Path.home() / '.mashu-remote') / 'device.json'
    try:
        config = json.loads(path.read_text())
        return GatewayClient(config.get('gateway'), config.get('key'), config.get('cafile'))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


class GatewayClient:
    def __init__(self, gateway, device_key, cafile=None, timeout=15):
        if not isinstance(gateway, str) or any(ord(ch) <= 32 for ch in gateway):
            raise ValueError('untrusted gateway origin')
        parsed = urlsplit(gateway or '')
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
            raise ValueError('untrusted gateway origin')
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError('untrusted gateway origin') from exc
        if not isinstance(device_key, str) or not device_key:
            raise ValueError('device not registered')
        self.gateway = gateway.rstrip('/')
        self._device_key = device_key
        self.context = ssl.create_default_context(cafile=cafile)
        if not cafile and not self.context.get_ca_certs() and self.context.cert_store_stats().get('x509_ca', 0) == 0:
            for path in ('/etc/ssl/cert.pem', '/usr/local/etc/openssl/cert.pem', '/opt/homebrew/etc/openssl@3/cert.pem'):
                if os.path.exists(path):
                    self.context.load_verify_locations(path)
                    break
        self.opener = build_opener(HTTPSHandler(context=self.context), _NoRedirect())
        self.timeout = timeout

    def _post(self, path, payload):
        req = Request(self.gateway + path, data=json.dumps(payload).encode(), method='POST',
                      headers={'Authorization': 'Bearer ' + self._device_key, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                data = response.read(65537)
            if len(data) > 65536:
                return None
            result = json.loads(data)
            return result if isinstance(result, dict) else None
        except (OSError, ValueError, TypeError):
            return None

    def claim(self, grant, account_hash, ref, binding):
        result = self._post('/device/reset/claim', {'grant': grant, 'account_hash': account_hash, 'ref': ref, 'binding': binding})
        if result and result.get('new') is True and result.get('state') == 'running' and type(result.get('owner_id')) is int:
            return result['owner_id']
        return None

    def available(self):
        result = self._post('/device/reset/capabilities', {})
        return bool(result and result.get('ok') is True)

    def reminder(self, account_ref, credit_id, expiry):
        account_hash = hashlib.sha256(('mashu-reset-account-v1\0' + account_ref).encode()).hexdigest()
        credit_hash = hashlib.sha256(('mashu-reset-credit-v1\0' + credit_id).encode()).hexdigest()
        result = self._post('/device/reset/reminder', {'account_hash': account_hash, 'credit_hash': credit_hash, 'expires_at': expiry})
        return result.get('remind') if result and type(result.get('remind')) is bool else None

    def finish(self, grant, outcome):
        result = self._post('/device/reset/finish', {'grant': grant, 'outcome': outcome})
        return bool(result and result.get('ok') is True)

    def _local_lock(self, path, account_ref, token):
        if not isinstance(account_ref, str) or not isinstance(token, str):
            return False
        account_hash = hashlib.sha256(('mashu-reset-account-v1\0' + account_ref).encode()).hexdigest()
        attempt_hash = hashlib.sha256(token.encode()).hexdigest()
        result = self._post(path, {'account_hash': account_hash, 'attempt_hash': attempt_hash})
        return bool(result and result.get('ok') is True)

    def acquire(self, account_ref, token):
        return self._local_lock('/device/reset/local-acquire', account_ref, token)

    def release(self, account_ref, token):
        return self._local_lock('/device/reset/local-release', account_ref, token)
