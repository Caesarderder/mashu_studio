"""Local reset confirmation orchestration. Does not accept raw credit IDs from clients."""
import datetime
from contextlib import closing
import sqlite3
import threading
import time

import codex_reset
import reset_ledger


class ResetService:
    def __init__(self, db_path, account, read, presence, consume, clock=time.time, on_result=None, coordinator=None):
        self.db_path, self.account, self.read = db_path, account, read
        self.presence, self.consume, self.clock = presence, consume, clock
        self.on_result = on_result
        self.coordinator = coordinator
        self.lock = threading.Lock()
        self.pending, self.busy = {}, set()

    def db(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        reset_ledger.initialize(conn)
        return conn

    def prepare(self, account_id, selected_ref):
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
                token = reset_ledger.prepare(conn, 'local-owner', device, account['account_ref'], credit['id'], now=now)
            self.pending[token] = {'account': dict(account), 'credit_id': credit['id'], 'expiry': expiry,
                                   'deadline': now + 120, 'reason': reason}
        return {'token': token, 'device': device, 'account': label, 'expires_at': expiry,
                'usage': usage, 'scope': 'Codex 额度重置', 'irreversible': True}

    def confirm(self, token):
        # Cross-device exclusion is mandatory; a per-device SQLite lock alone is insufficient.
        if not self.coordinator or not isinstance(token, str) or len(token) > 128:
            return None
        with self.lock:
            pending = self.pending.get(token)
            if not pending or token in self.busy:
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
            if not self.coordinator.acquire(previous['account_ref'], token):
                return None
            with closing(self.db()) as conn:
                attempt = reset_ledger.claim(conn, token, 'local-owner', previous['device'], previous['account_ref'],
                                             pending['credit_id'], now=self.clock())
            if not attempt:
                self.coordinator.release(previous['account_ref'], token)
                return None
            if not attempt['new']:
                return attempt['outcome'] or 'unknown'
            try:
                outcome = self.consume(previous['home'], previous['account_ref'], previous['email'],
                                       pending['credit_id'], attempt['key'], expected_expiry=pending['expiry'])
            except Exception:
                outcome = None
            with closing(self.db()) as conn:
                saved = reset_ledger.finish(conn, token, outcome or 'unknown')
            if outcome and saved:
                self.coordinator.release(previous['account_ref'], token)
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
