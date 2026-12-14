"""Persistent, single-use authorizations for reset credits; contains private IDs."""
import hashlib
import secrets
import sqlite3
import time
import uuid


def initialize(conn):
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS reset_attempts (
        token_hash TEXT PRIMARY KEY, actor TEXT NOT NULL, device TEXT NOT NULL,
        account TEXT NOT NULL, credit_id TEXT NOT NULL, expires REAL NOT NULL,
        idempotency_key TEXT NOT NULL UNIQUE, state TEXT NOT NULL,
        outcome TEXT, created REAL NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS reset_attempt_active_account
        ON reset_attempts(account) WHERE state IN ('running', 'unknown');
    ''')


def _hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def prepare(conn, actor, device, account, credit_id, *, now=None, ttl=120):
    if not all(isinstance(x, str) and x for x in (actor, device, account, credit_id)):
        raise ValueError('invalid reset authorization')
    now = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    conn.execute('INSERT INTO reset_attempts VALUES (?,?,?,?,?,?,?,?,?,?)',
                 (_hash(token), actor, device, account, credit_id, now + ttl, str(uuid.uuid4()), 'prepared', None, now))
    conn.commit()
    return token


def claim(conn, token, actor, device, account, credit_id, *, now=None):
    """Atomically consume authorization. A duplicate returns the original attempt."""
    now = time.time() if now is None else now
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT actor,device,account,credit_id,expires,idempotency_key,state,outcome '
                           'FROM reset_attempts WHERE token_hash=?', (_hash(token),)).fetchone()
        if not row or tuple(row[:4]) != (actor, device, account, credit_id):
            conn.rollback()
            return None
        if row[6] != 'prepared':
            conn.commit()
            return {'key': row[5], 'state': row[6], 'outcome': row[7], 'new': False}
        if row[4] <= now:
            conn.rollback()
            return None
        conn.execute("UPDATE reset_attempts SET state='running' WHERE token_hash=?", (_hash(token),))
        conn.commit()
        return {'key': row[5], 'state': 'running', 'outcome': None, 'new': True}
    except sqlite3.IntegrityError:
        conn.rollback()
        return None
    except Exception:
        conn.rollback()
        raise


def finish(conn, token, outcome):
    if outcome not in ('reset', 'alreadyRedeemed', 'nothingToReset', 'noCredit', 'unknown'):
        raise ValueError('invalid reset outcome')
    state = 'unknown' if outcome == 'unknown' else 'done'
    changed = conn.execute("UPDATE reset_attempts SET state=?, outcome=? WHERE token_hash=? AND state='running'",
                           (state, outcome, _hash(token))).rowcount
    conn.commit()
    return changed == 1
