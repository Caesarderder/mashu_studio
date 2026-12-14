"""One-use gateway grants and durable cross-device account exclusion.

Only call issue after owner reauthentication and trusted device-side selection.
The HTTP handler must authenticate the device before claim and finish.
"""
import hashlib
import json
import secrets
import sqlite3
import time


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def account_digest(account_id):
    if not isinstance(account_id, str) or not account_id:
        raise ValueError('invalid account')
    return _hash('mashu-reset-account-v1\0' + account_id)


class Grants:
    def __init__(self, conn, clock=time.time):
        self.conn, self.clock = conn, clock
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS reset_grants (
            token_hash TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, device_id INTEGER NOT NULL,
            account_hash TEXT NOT NULL, credit_ref TEXT NOT NULL, expires REAL NOT NULL,
            state TEXT NOT NULL, outcome TEXT, binding TEXT
        );
        CREATE TABLE IF NOT EXISTS reset_account_locks (
            account_hash TEXT PRIMARY KEY, attempt_hash TEXT NOT NULL,
            owner_id INTEGER NOT NULL, device_id INTEGER NOT NULL, created REAL NOT NULL, kind TEXT NOT NULL DEFAULT 'remote'
        );
        CREATE TABLE IF NOT EXISTS reset_challenge_uses (challenge_hash TEXT PRIMARY KEY, grant_hash TEXT);
        ''')
        if 'binding' not in {row[1] for row in conn.execute('PRAGMA table_info(reset_grants)')}:
            conn.execute('ALTER TABLE reset_grants ADD COLUMN binding TEXT')
        if 'kind' not in {row[1] for row in conn.execute('PRAGMA table_info(reset_account_locks)')}:
            conn.execute("ALTER TABLE reset_account_locks ADD COLUMN kind TEXT NOT NULL DEFAULT 'remote'")
        if 'grant_hash' not in {row[1] for row in conn.execute('PRAGMA table_info(reset_challenge_uses)')}:
            conn.execute('ALTER TABLE reset_challenge_uses ADD COLUMN grant_hash TEXT')

    def issue(self, owner_id, device_id, account_hash, credit_ref, challenge, binding, ttl=120):
        if not all(isinstance(x, str) and len(x) == 64 and all(c in '0123456789abcdef' for c in x)
                   for x in (account_hash, credit_ref)):
            raise ValueError('invalid reset binding')
        token = secrets.token_urlsafe(32)
        if not isinstance(challenge, str) or not challenge or len(challenge) > 4096:
            raise ValueError('invalid challenge')
        if not isinstance(binding, dict):
            raise ValueError('invalid binding')
        encoded = json.dumps(binding, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
        try:
            self.conn.execute('BEGIN IMMEDIATE')
            self.conn.execute('INSERT INTO reset_challenge_uses VALUES (?,?)', (_hash(challenge), _hash(token)))
            self.conn.execute('INSERT INTO reset_grants VALUES (?,?,?,?,?,?,?,?,?)',
                              (_hash(token), owner_id, device_id, account_hash, credit_ref,
                               self.clock() + ttl, 'prepared', None, encoded))
            self.conn.commit()
            return token
        except sqlite3.IntegrityError:
            self.conn.rollback()
            return None
        except Exception:
            self.conn.rollback()
            raise

    def status(self, challenge, owner_id, device_id):
        if not isinstance(challenge, str) or not challenge or len(challenge) > 4096:
            return None
        row = self.conn.execute('SELECT g.state,g.outcome FROM reset_challenge_uses u '
                                'JOIN reset_grants g ON g.token_hash=u.grant_hash '
                                'WHERE u.challenge_hash=? AND g.owner_id=? AND g.device_id=?',
                                (_hash(challenge), owner_id, device_id)).fetchone()
        return {'state': row[0], 'outcome': row[1]} if row else None

    def local_acquire(self, owner_id, device_id, account_hash, attempt_hash):
        if not all(isinstance(x, str) and len(x) == 64 and all(c in '0123456789abcdef' for c in x)
                   for x in (account_hash, attempt_hash)):
            return False
        try:
            self.conn.execute('INSERT INTO reset_account_locks VALUES (?,?,?,?,?,?)',
                              (account_hash, attempt_hash, owner_id, device_id, self.clock(), 'local'))
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            self.conn.rollback()
            row = self.conn.execute('SELECT attempt_hash,owner_id,device_id,kind FROM reset_account_locks WHERE account_hash=?',
                                    (account_hash,)).fetchone()
            return bool(row and tuple(row) == (attempt_hash, owner_id, device_id, 'local'))

    def local_release(self, owner_id, device_id, account_hash, attempt_hash):
        if not all(isinstance(x, str) and len(x) == 64 and all(c in '0123456789abcdef' for c in x)
                   for x in (account_hash, attempt_hash)):
            return False
        changed = self.conn.execute('DELETE FROM reset_account_locks WHERE owner_id=? AND device_id=? '
                                    "AND account_hash=? AND attempt_hash=? AND kind='local'",
                                    (owner_id, device_id, account_hash, attempt_hash)).rowcount
        self.conn.commit()
        return changed == 1

    def claim(self, token, owner_id, device_id, account_hash, credit_ref, binding):
        if not isinstance(token, str) or len(token) > 128:
            return None
        key = _hash(token)
        try:
            encoded = json.dumps(binding, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
        except (TypeError, ValueError):
            return None
        try:
            self.conn.execute('BEGIN IMMEDIATE')
            row = self.conn.execute('SELECT owner_id,device_id,account_hash,credit_ref,expires,state,outcome,binding '
                                    'FROM reset_grants WHERE token_hash=?', (key,)).fetchone()
            if not row or tuple(row[:4]) != (owner_id, device_id, account_hash, credit_ref) or row[7] != encoded:
                self.conn.rollback()
                return None
            if row[5] != 'prepared':
                self.conn.commit()
                return {'new': False, 'state': row[5], 'outcome': row[6]}
            if row[4] <= self.clock():
                self.conn.rollback()
                return None
            self.conn.execute('INSERT INTO reset_account_locks VALUES (?,?,?,?,?,?)',
                              (account_hash, key, row[0], device_id, self.clock(), 'remote'))
            self.conn.execute("UPDATE reset_grants SET state='running' WHERE token_hash=?", (key,))
            self.conn.commit()
            return {'new': True, 'state': 'running', 'outcome': None}
        except sqlite3.IntegrityError:
            self.conn.rollback()
            return None
        except Exception:
            self.conn.rollback()
            raise

    def finish(self, token, owner_id, device_id, outcome):
        if (not isinstance(token, str) or len(token) > 128 or
                outcome not in ('reset', 'alreadyRedeemed', 'nothingToReset', 'noCredit', 'notDispatched', 'cancelled', 'unknown')):
            return False
        key = _hash(token)
        try:
            self.conn.execute('BEGIN IMMEDIATE')
            row = self.conn.execute('SELECT account_hash FROM reset_grants WHERE token_hash=? AND owner_id=? AND device_id=? AND state=\'running\'',
                                    (key, owner_id, device_id)).fetchone()
            if not row:
                self.conn.rollback()
                return False
            state = 'unknown' if outcome == 'unknown' else 'done'
            self.conn.execute('UPDATE reset_grants SET state=?,outcome=? WHERE token_hash=?', (state, outcome, key))
            if outcome != 'unknown':
                self.conn.execute("DELETE FROM reset_account_locks WHERE account_hash=? AND attempt_hash=? AND kind='remote'", (row[0], key))
            self.conn.commit()
            return True
        except Exception:
            self.conn.rollback()
            raise
