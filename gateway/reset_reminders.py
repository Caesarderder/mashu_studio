"""Atomically deliver at most one expiry reminder across devices."""
import hashlib
import hmac
import json
import secrets
import time


def claim(conn, account_hash, credit_hash, expiry, *, now=None):
    now = time.time() if now is None else now
    if (not all(isinstance(x, str) and len(x) == 64 and all(c in '0123456789abcdef' for c in x)
                for x in (account_hash, credit_hash))
            or type(expiry) not in (int, float) or not 0 < expiry - now <= 72 * 3600):
        return False
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS reset_reminder_key (id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS reset_reminders (credit_hash TEXT PRIMARY KEY, reminded REAL NOT NULL);
    ''')
    try:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('INSERT OR IGNORE INTO reset_reminder_key VALUES (1,?)', (secrets.token_bytes(32),))
        key = conn.execute('SELECT secret FROM reset_reminder_key WHERE id=1').fetchone()[0]
        body = json.dumps([account_hash, credit_hash], separators=(',', ':')).encode()
        digest = hmac.new(key, body, hashlib.sha256).hexdigest()
        inserted = conn.execute('INSERT OR IGNORE INTO reset_reminders VALUES (?,?)', (digest, now)).rowcount
        conn.commit()
        return inserted == 1
    except Exception:
        conn.rollback()
        raise
