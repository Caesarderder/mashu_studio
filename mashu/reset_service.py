"""Local reset confirmation orchestration. Does not accept raw credit IDs from clients."""
import datetime
import hashlib
from contextlib import closing
import sqlite3
import threading
import time

import codex_reset
import reset_ledger


class ResetService:
    def __init__(self, db_path, account, read, presence, consume, clock=time.time, on_result=None, coordinator=None, on_start=None, recovery_account=None):
        self.db_path, self.account, self.read = db_path, account, read
        self.presence, self.consume, self.clock = presence, consume, clock
        self.on_result = on_result
        self.on_start = on_start
        self.recovery_account = recovery_account or account
        self.coordinator = coordinator
        self.lock = threading.Lock()
        self.pending, self.busy = {}, set()

    def db(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        reset_ledger.initialize(conn)
        return conn

    def _consume_with_retry(self, account, pending, key):
        args = (account['home'], account['account_ref'], account['email'], pending['credit_id'], key)
        kwargs = {'expected_expiry': pending['expiry'], 'expected_usage': pending['usage']}
        try:
            outcome = self.consume(*args, **kwargs)
        except Exception:
            outcome = None
        if outcome is None:
            # The protocol helper re-reads identity and this exact credit before sending.
            # Reuse the persisted idempotency key; never select a replacement credit.
            try:
                retried = self.consume(*args, **kwargs)
            except Exception:
                retried = None
            return None if retried == 'notDispatched' else retried
        return outcome

    def prepare(self, account_id, selected_ref, actor='local-owner'):
        if actor != 'local-owner' and (not isinstance(actor, str) or not actor.startswith('gateway:') or not actor[8:].isdigit()):
            return None
        account = self.account(account_id)
        if not account:
            return None
        snapshot = self.read(account['home'])
        if not snapshot:
            return None
        identity, limits = snapshot
        public = codex_reset.public_snapshot(identity, limits, account['account_ref'], account['email'])
        rows = ((limits.get('rateLimitResetCredits') or {}).get('credits') if isinstance(limits, dict) else None)
        if (not public or public['available_count'] < 1 or not isinstance(rows, list)
                or not isinstance(selected_ref, str) or len(selected_ref) != 64):
            return None
        matches = [c for c in rows if isinstance(c, dict) and codex_reset.credit_ref(account['account_ref'], c.get('id')) == selected_ref]
        if len(matches) != 1:
            return None
        credit = matches[0]
        expiry = credit.get('expiresAt')
        now = self.clock()
        if (credit.get('status') != 'available' or credit.get('resetType') != 'codexRateLimits'
                or 'expiresAt' not in credit or (expiry is not None and
                    (type(expiry) not in (int, float) or not now < expiry <= 253402300799))):
            return None
        windows = (limits.get('rateLimits') or {})
        if not isinstance(windows, dict):
            return None
        usage = {}
        for name in ('primary', 'secondary'):
            window = windows.get(name)
            used = window.get('usedPercent') if isinstance(window, dict) else None
            usage[name] = used if type(used) in (int, float) and 0 <= used <= 100 else None
        if all(value is None for value in usage.values()):
            return None
        expiry_text = ('无到期时间' if expiry is None else
                       datetime.datetime.fromtimestamp(expiry, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))
        device = account['device']
        label = account['email']
        if any(not isinstance(s, str) or not s or len(s) > 100 or any(ord(c) < 32 for c in s) for s in (device, label)):
            return None
        pct = lambda value: f'{value}%' if value is not None else '未知'  # noqa: E731
        reason = (f'设备 {device}，账号 {label}，使用一张 Codex 额度重置券（{expiry_text}），'
                  f'当前用量：主要 {pct(usage["primary"])}、次要 {pct(usage["secondary"])}。此操作不可撤销。')
        if len(reason) > 400:
            return None
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v['deadline'] > now}
            if len(self.pending) >= 64:
                return None
            with closing(self.db()) as conn:
                binding = {'account_id': account_id, 'email': label, 'expiry': expiry, 'usage': usage}
                token = reset_ledger.prepare(conn, actor, device, account['account_ref'], credit['id'], now=now, binding=binding)
            self.pending[token] = {'account': dict(account), 'credit_id': credit['id'], 'ref': selected_ref, 'expiry': expiry, 'usage': usage,
                                   'deadline': now + 120, 'reason': reason, 'actor': actor}
        return {'token': token, 'device': device, 'account': label, 'expires_at': expiry,
                'usage': usage, 'scope': 'Codex 额度重置', 'irreversible': True}

    def confirm(self, token):
        # Cross-device exclusion is mandatory; a per-device SQLite lock alone is insufficient.
        coordinator = self.coordinator
        if not coordinator or not isinstance(token, str) or len(token) > 128:
            return None
        with self.lock:
            pending = self.pending.get(token)
            if not pending or token in self.busy:
                return None
            if pending['actor'] != 'local-owner':
                return None
            if 'outcome' in pending:
                return pending['outcome']
            if pending['deadline'] <= self.clock():
                return None
            self.busy.add(token)
        try:
            if not self.presence(pending['reason']):
                return None
            previous = pending['account']
            current = self.account(previous['id'])
            if not current or any(current.get(k) != previous.get(k) for k in ('account_ref', 'email', 'home', 'device')):
                return None
            if not coordinator.acquire(previous['account_ref'], token):
                return None
            with closing(self.db()) as conn:
                attempt = reset_ledger.claim(conn, token, pending['actor'], previous['device'], previous['account_ref'],
                                             pending['credit_id'], now=self.clock())
            if not attempt:
                coordinator.release(previous['account_ref'], token)
                return None
            if not attempt['new']:
                return attempt['outcome'] or 'unknown'
            if self.on_start:
                self.on_start(previous)
            outcome = self._consume_with_retry(previous, pending, attempt['key'])
            with closing(self.db()) as conn:
                saved = reset_ledger.finish(conn, token, outcome or 'unknown')
            if outcome and saved:
                coordinator.release(previous['account_ref'], token)
            if self.on_result:
                try:
                    self.on_result(previous, outcome or 'unknown')
                except Exception:
                    pass
            result = outcome or 'unknown'
            with self.lock:
                pending['outcome'] = result
            return result
        finally:
            with self.lock:
                self.busy.discard(token)

    def status(self, token):
        with closing(self.db()) as conn:
            return reset_ledger.status(conn, token, 'local-owner', now=self.clock())

    def recover_local(self, token):
        coordinator = self.coordinator
        if not coordinator or not isinstance(token, str) or len(token) > 128:
            return None
        with self.lock:
            if token in self.busy:
                return None
            self.busy.add(token)
        try:
            with closing(self.db()) as conn:
                saved = reset_ledger.recovery(conn, token, 'local-owner', now=self.clock())
            if not saved:
                return None
            binding = saved['binding']
            account = self.recovery_account(binding.get('account_id'))
            if (not account or account.get('account_ref') != saved['account'] or account.get('email') != binding.get('email')
                    or account.get('device') != saved['device'] or not isinstance(binding.get('usage'), dict)):
                return None
            if not coordinator.acquire(saved['account'], token):
                return None
            with closing(self.db()) as conn:
                if not reset_ledger.recovery(conn, token, 'local-owner', now=self.clock()):
                    return None
            pending = {'credit_id': saved['credit_id'], 'expiry': binding.get('expiry'), 'usage': binding['usage']}
            if self.on_start:
                self.on_start(account)
            outcome = self._consume_with_retry(account, pending, saved['key'])
            if outcome not in ('reset', 'alreadyRedeemed', 'nothingToReset', 'noCredit'):
                return 'unknown'
            with closing(self.db()) as conn:
                resolved = reset_ledger.resolve(conn, token, outcome)
            if not resolved:
                return 'unknown'
            coordinator.release(saved['account'], token)
            if self.on_result:
                try:
                    self.on_result(account, outcome)
                except Exception:
                    pass
            with self.lock:
                if token in self.pending:
                    self.pending[token]['outcome'] = outcome
            return outcome
        finally:
            with self.lock:
                self.busy.discard(token)

    def confirm_remote(self, token, grant, gateway):
        """The gateway independently verifies one owner grant before any consume."""
        if (not gateway or not isinstance(token, str) or len(token) > 128
                or not isinstance(grant, str) or not grant or len(grant) > 128):
            return None
        with self.lock:
            pending = self.pending.get(token)
            if not pending or token in self.busy:
                return None
            if not pending['actor'].startswith('gateway:'):
                return None
            if 'outcome' in pending:
                return pending['outcome']
            if pending['deadline'] <= self.clock():
                return None
            self.busy.add(token)
        try:
            previous = pending['account']
            current = self.account(previous['id'])
            if not current or any(current.get(k) != previous.get(k) for k in ('account_ref', 'email', 'home', 'device')):
                return None
            account_hash = hashlib.sha256(('mashu-reset-account-v1\0' + previous['account_ref']).encode()).hexdigest()
            binding = {'account': previous['id'], 'account_hash': account_hash, 'email': previous['email'],
                       'ref': pending['ref'], 'expiry': pending['expiry'], 'usage': pending['usage']}
            owner_id = gateway.claim(grant, account_hash, pending['ref'], binding)
            if type(owner_id) is not int or pending['actor'] != f'gateway:{owner_id}':
                return None
            with closing(self.db()) as conn:
                attempt = reset_ledger.claim(conn, token, pending['actor'], previous['device'], previous['account_ref'],
                                             pending['credit_id'], now=self.clock())
            if not attempt:
                gateway.finish(grant, 'cancelled')
                return None
            if not attempt['new']:
                return attempt['outcome'] or 'unknown'
            if self.on_start:
                self.on_start(previous)
            outcome = self._consume_with_retry(previous, pending, attempt['key'])
            with closing(self.db()) as conn:
                saved = reset_ledger.finish(conn, token, outcome or 'unknown')
            if saved:
                gateway.finish(grant, outcome or 'unknown')
            if self.on_result:
                try:
                    self.on_result(previous, outcome or 'unknown')
                except Exception:
                    pass
            result = outcome or 'unknown'
            with self.lock:
                pending['outcome'] = result
            return result
        finally:
            with self.lock:
                self.busy.discard(token)
