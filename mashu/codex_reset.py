"""Codex reset-credit protocol helpers. Never purchase or redeem during reads."""
import json
import hashlib
import hmac
import math
import os
import secrets
import selectors
import subprocess
import threading
import time
import uuid

_CREDIT_REF_KEY = secrets.token_bytes(32)
_UNSET = object()
_REJECTED = object()


def credit_ref(account_id, credit_id):
    """An opaque process-local selector; never expose the backend credit ID."""
    if not isinstance(account_id, str) or not isinstance(credit_id, str) or not credit_id:
        return None
    msg = json.dumps([account_id, credit_id], separators=(',', ':'), ensure_ascii=True).encode()
    return hmac.new(_CREDIT_REF_KEY, msg, hashlib.sha256).hexdigest()


def read_snapshot(home, executable='codex', timeout=12):
    """Read account and quota in one app-server session; errors are deliberately opaque."""
    messages = [
        {'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'mashu', 'title': '麻薯', 'version': '1'}, 'capabilities': None}},
        {'id': 2, 'method': 'account/read', 'params': {'refreshToken': False}},
        {'id': 3, 'method': 'account/rateLimits/read', 'params': {'excludeResetCreditDetails': False}},
    ]
    responses = _exchange(home, executable, timeout, messages)
    return (responses[2], responses[3]) if responses else None


def _exchange(home, executable, timeout, messages, gate=None):
    env = dict(os.environ, CODEX_HOME=str(home))
    try:
        proc = subprocess.Popen([executable, 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env)
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                deadline = time.monotonic() + timeout
                pending = b''
                responses = {}
                for request in messages:
                    if request['id'] == 4 and (not gate or not gate(responses[2].get('result'), responses[3].get('result'))):
                        return _REJECTED
                    proc.stdin.write((json.dumps(request) + '\n').encode())
                    proc.stdin.flush()
                    while request['id'] not in responses:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not sel.select(remaining):
                            proc.kill()
                            return None
                        data = os.read(proc.stdout.fileno(), 65536)
                        if not data:
                            return None
                        pending += data
                        while b'\n' in pending:
                            line, pending = pending.split(b'\n', 1)
                            try:
                                msg = json.loads(line)
                            except ValueError:
                                continue
                            if isinstance(msg, dict) and msg.get('id') in (1, 2, 3, 4):
                                responses[msg['id']] = msg
                    if 'error' in responses[request['id']]:
                        proc.kill()
                        return None
                    if request['id'] == 1:
                        proc.stdin.write(b'{"method":"initialized"}\n')
                        proc.stdin.flush()
                return {i: message.get('result') for i, message in responses.items()}
        finally:
            # A server can close stdout or ignore SIGTERM while remaining alive.
            # Always reap it without allowing Popen's context manager to wait forever.
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
    except (OSError, subprocess.SubprocessError):
        return None


def consume_verified(home, expected_account_id, expected_email, credit_id, idempotency_key,
                     executable='codex', timeout=20, now=None, expected_expiry=_UNSET, expected_usage=_UNSET):
    """Recheck identity and one selected credit before sending one idempotent consume.

    None means no definitive result. Callers must persist the key before invoking and
    must not automatically use another credit on an uncertain result.
    """
    if not isinstance(credit_id, str) or not credit_id:
        return None
    try:
        uuid.UUID(idempotency_key)
    except (TypeError, ValueError, AttributeError):
        return None
    messages = [
        {'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'mashu', 'title': '麻薯', 'version': '1'}, 'capabilities': None}},
        {'id': 2, 'method': 'account/read', 'params': {'refreshToken': False}},
        {'id': 3, 'method': 'account/rateLimits/read', 'params': {'excludeResetCreditDetails': False}},
        {'id': 4, 'method': 'account/rateLimitResetCredit/consume',
         'params': {'creditId': credit_id, 'idempotencyKey': idempotency_key}},
    ]

    def gate(account, limits):
        public = public_snapshot(account, limits, expected_account_id, expected_email)
        if not public or public['available_count'] < 1:
            return False
        details = limits['rateLimitResetCredits'].get('credits')
        if not isinstance(details, list):
            return False
        matches = [c for c in details if isinstance(c, dict) and c.get('id') == credit_id]
        if len(matches) != 1:
            return False
        credit = matches[0]
        expiry = credit.get('expiresAt')
        current = time.time() if now is None else now
        if expected_usage is not _UNSET:
            windows = limits.get('rateLimits') or {}
            if not isinstance(windows, dict):
                return False
            actual = {}
            for name in ('primary', 'secondary'):
                window = windows.get(name)
                used = window.get('usedPercent') if isinstance(window, dict) else None
                actual[name] = used if type(used) in (int, float) and 0 <= used <= 100 else None
            if actual != expected_usage:
                return False
        return (credit.get('status') == 'available' and credit.get('resetType') == 'codexRateLimits'
                and 'expiresAt' in credit and (expected_expiry is _UNSET or expiry == expected_expiry) and (expiry is None or
                     (type(expiry) in (int, float) and current < expiry <= 8640000000000)))

    responses = _exchange(home, executable, timeout, messages, gate=gate)
    if responses is _REJECTED:
        return 'notDispatched'
    result = responses.get(4) if responses else None
    outcome = result.get('outcome') if isinstance(result, dict) else None
    return outcome if outcome in ('reset', 'alreadyRedeemed', 'nothingToReset', 'noCredit') else None


def public_snapshot(account, limits, expected_account_id, expected_email):
    """Validate identity and expose only non-sensitive reset-credit fields."""
    if not isinstance(account, dict) or not isinstance(limits, dict):
        return None
    identity = account.get('account')
    if not isinstance(identity, dict) or identity.get('type') != 'chatgpt':
        return None
    if not expected_account_id or limits.get('accountId') != expected_account_id:
        return None
    email = identity.get('email')
    if not isinstance(email, str) or not isinstance(expected_email, str) or not expected_email or email.casefold() != expected_email.casefold():
        return None
    summary = limits.get('rateLimitResetCredits')
    if not isinstance(summary, dict):
        return None
    count = summary.get('availableCount')
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return None
    details = summary.get('credits')
    if details is not None and not isinstance(details, list):
        return None
    credits = None if details is None else []
    for c in details or []:
        if not isinstance(c, dict) or c.get('status') != 'available':
            continue
        expires = c.get('expiresAt')
        if expires is not None and (isinstance(expires, bool) or not isinstance(expires, (int, float)) or not 0 <= expires <= 253402300799 or not math.isfinite(expires)):
            continue
        credits.append({'type': c.get('resetType') if c.get('resetType') == 'codexRateLimits' else 'unknown',
                        'expires_at': expires, 'expiry_known': 'expiresAt' in c,
                        'ref': credit_ref(expected_account_id, c.get('id'))})
    return {'available_count': count, 'credits': credits, 'at': time.time()}


class SnapshotCache:
    """Bounded nonblocking reads; callers include login fingerprint in the key."""
    def __init__(self, ttl=60, workers=2):
        self.ttl, self.workers = ttl, workers
        self.lock = threading.Lock()
        self.entries, self.pending, self.current, self.generation = {}, set(), {}, {}

    def get(self, account_key, fingerprint, load):
        with self.lock:
            generation = self.generation.get(account_key, 0)
            key = (account_key, fingerprint, generation)
            self.current[account_key] = (fingerprint, generation)
            for old in list(self.entries):
                if old[0] == account_key and old != key:
                    del self.entries[old]
            entry = self.entries.get(key)
            if (entry is None or time.monotonic() - entry[0] >= self.ttl) and key not in self.pending and len(self.pending) < self.workers:
                self.pending.add(key)
                try:
                    threading.Thread(target=self._refresh, args=(key, load), daemon=True, name='codex-reset-read').start()
                except RuntimeError:
                    self.pending.discard(key)
            return entry[1] if entry else None

    def _refresh(self, key, load):
        try:
            value = load()
        except Exception:
            value = None
        with self.lock:
            if self.current.get(key[0]) == (key[1], key[2]):
                self.entries[key] = (time.monotonic(), value)
            self.pending.discard(key)

    def invalidate(self, account_key):
        with self.lock:
            self.generation[account_key] = self.generation.get(account_key, 0) + 1
            self.current.pop(account_key, None)
            for key in list(self.entries):
                if key[0] == account_key:
                    del self.entries[key]
