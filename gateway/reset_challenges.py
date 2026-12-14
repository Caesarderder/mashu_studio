"""Short-lived, tamper-evident display snapshots for reset reauthentication."""
import base64
import hashlib
import hmac
import json
import secrets
import time


class Challenges:
    def __init__(self, clock=time.time):
        self.key, self.clock = secrets.token_bytes(32), clock

    def issue(self, owner_id, device_id, details, credit, ttl=120):
        body = {'owner': owner_id, 'device': device_id, 'account': details['account'],
                'account_hash': details['account_hash'], 'email': details['email'],
                'ref': credit['ref'], 'expiry': credit['expires_at'], 'usage': details['usage'],
                'deadline': self.clock() + ttl, 'nonce': secrets.token_hex(16)}
        payload = base64.urlsafe_b64encode(json.dumps(body, sort_keys=True, separators=(',', ':')).encode()).decode().rstrip('=')
        signature = hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()
        return payload + '.' + signature

    def verify(self, token, owner_id, device_id):
        if not isinstance(token, str) or len(token) > 4096:
            return None
        try:
            payload, signature = token.split('.')
            expected = hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return None
            body = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
            if (not isinstance(body, dict) or body.get('owner') != owner_id or body.get('device') != device_id
                    or not isinstance(body.get('deadline'), (int, float)) or body['deadline'] <= self.clock()):
                return None
            return body
        except (TypeError, ValueError, UnicodeError):
            return None
