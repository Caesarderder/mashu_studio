"""Codex reset-credit protocol helpers. Never purchase or redeem during reads."""
import json
import math
import os
import selectors
import subprocess
import time


def read_snapshot(home, executable='codex', timeout=12):
    """Read account and quota in one app-server session; errors are deliberately opaque."""
    messages = [
        {'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'mashu', 'title': '麻薯', 'version': '1'}, 'capabilities': None}},
        {'id': 2, 'method': 'account/read', 'params': {'refreshToken': False}},
        {'id': 3, 'method': 'account/rateLimits/read', 'params': {'excludeResetCreditDetails': False}},
    ]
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
                            if isinstance(msg, dict) and msg.get('id') in (1, 2, 3):
                                responses[msg['id']] = msg
                    if 'error' in responses[request['id']]:
                        proc.kill()
                        return None
                    if request['id'] == 1:
                        proc.stdin.write(b'{"method":"initialized"}\n')
                        proc.stdin.flush()
                return responses[2].get('result'), responses[3].get('result')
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
        if expires is not None and (isinstance(expires, bool) or not isinstance(expires, (int, float)) or not math.isfinite(expires)):
            continue
        credits.append({'type': c.get('resetType') if c.get('resetType') == 'codexRateLimits' else 'unknown',
                        'expires_at': expires, 'expiry_known': 'expiresAt' in c})
    return {'available_count': count, 'credits': credits, 'at': time.time()}
