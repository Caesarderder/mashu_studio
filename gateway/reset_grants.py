"""One-use gateway grants and durable cross-device account exclusion.

Only call issue after owner reauthentication and trusted device-side selection.
The HTTP handler must authenticate the device before claim and finish.
"""
import hashlib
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
            state TEXT NOT NULL, outcome TEXT
        );
        CREATE TABLE IF NOT EXISTS reset_account_locks (
            account_hash TEXT PRIMARY KEY, attempt_hash TEXT NOT NULL,
            owner_id INTEGER NOT NULL, device_id INTEGER NOT NULL, created REAL NOT NULL
        );
        ''')

    def issue(self, owner_id, device_id, account_hash, credit_ref, ttl=120):
        if not all(isinstance(x, str) and len(x) == 64 and all(c in '0123456789abcdef' for c in x)
                   for x in (account_hash, credit_ref)):
            raise ValueError('invalid reset binding')
        token = secrets.token_urlsafe(32)
        self.conn.execute('INSERT INTO reset_grants VALUES (?,?,?,?,?,?,?,?)',
                          (_hash(token), owner_id, device_id, account_hash, credit_ref,
                           self.clock() + ttl, 'prepared', None))
        self.conn.commit()
        return token

    def claim(self, token, device_id, account_hash, credit_ref):
        if not isinstance(token, str) or len(token) > 128:
            return None
        key = _hash(token)
        try:
            self.conn.execute('BEGIN IMMEDIATE')
            row = self.conn.execute('SELECT owner_id,device_id,account_hash,credit_ref,expires,state,outcome '
                                    'FROM reset_grants WHERE token_hash=?', (key,)).fetchone()
            if not row or tuple(row[1:4]) != (device_id, account_hash, credit_ref):
                self.conn.rollback()
                return None
            if row[5] != 'prepared':
                self.conn.commit()
                return {'new': False, 'state': row[5], 'outcome': row[6]}
            if row[4] <= self.clock():
                self.conn.rollback()
                return None
            self.conn.execute('INSERT INTO reset_account_locks VALUES (?,?,?,?,?)',
                              (account_hash, key, row[0], device_id, self.clock()))
            self.conn.execute("UPDATE reset_grants SET state='running' WHERE token_hash=?", (key,))
            self.conn.commit()
            return {'new': True, 'state': 'running', 'outcome': None}
        except sqlite3.IntegrityError:
            self.conn.rollback()
            return None
        except Exception:
            self.conn.rollback()
            raise

    def finish(self, token, device_id, outcome):
        if (not isinstance(token, str) or len(token) > 128 or
                outcome not in ('reset', 'alreadyRedeemed', 'nothingToReset', 'noCredit', 'unknown')):
            return False
        key = _hash(token)
        try:
            self.conn.execute('BEGIN IMMEDIATE')
            row = self.conn.execute('SELECT account_hash FROM reset_grants WHERE token_hash=? AND device_id=? AND state=\'running\'',
                                    (key, device_id)).fetchone()
            if not row:
                self.conn.rollback()
                return False
            state = 'unknown' if outcome == 'unknown' else 'done'
            self.conn.execute('UPDATE reset_grants SET state=?,outcome=? WHERE token_hash=?', (state, outcome, key))
            if outcome != 'unknown':
                self.conn.execute('DELETE FROM reset_account_locks WHERE account_hash=? AND attempt_hash=?', (row[0], key))
            self.conn.commit()
            return True
        except Exception:
            self.conn.rollback()
            raise
