"""本包的表和事务。全部是新表（不改旧表）：回退到旧版本时旧代码直接忽略它们。"""
import contextlib
import datetime
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
  id TEXT PRIMARY KEY, num INTEGER NOT NULL UNIQUE, type TEXT NOT NULL, title TEXT NOT NULL,
  headline TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, grp TEXT NOT NULL DEFAULT '',
  bot_id TEXT NOT NULL DEFAULT '', project TEXT NOT NULL DEFAULT '', fields TEXT NOT NULL DEFAULT '{}',
  done_means TEXT NOT NULL DEFAULT '', waiting_for TEXT, wake TEXT, resume_status TEXT,
  focused_at REAL, version INTEGER NOT NULL DEFAULT 1, notable INTEGER NOT NULL DEFAULT 0,
  seen INTEGER NOT NULL DEFAULT 0, merge_key TEXT, source TEXT, source_key TEXT,
  film_id TEXT, seq_key TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL, closed_at REAL);
CREATE UNIQUE INDEX IF NOT EXISTS items_source ON items(source, source_key) WHERE source_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS items_status ON items(status, updated_at);
CREATE TABLE IF NOT EXISTS item_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL, ts REAL NOT NULL, actor TEXT NOT NULL,
  kind TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS item_events_item ON item_events(item_id, id);
CREATE TRIGGER IF NOT EXISTS item_events_no_update BEFORE UPDATE ON item_events
  BEGIN SELECT RAISE(ABORT, 'item_events 只追加'); END;
CREATE TRIGGER IF NOT EXISTS item_events_no_delete BEFORE DELETE ON item_events
  BEGIN SELECT RAISE(ABORT, 'item_events 只追加'); END;
CREATE TABLE IF NOT EXISTS item_asks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL, kind TEXT NOT NULL, question TEXT NOT NULL,
  options TEXT NOT NULL DEFAULT '[]', recommended TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
  answer TEXT, asked_by TEXT NOT NULL DEFAULT '', reply_to TEXT NOT NULL DEFAULT '', report_id INTEGER UNIQUE,
  meta TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, closed_at REAL);
CREATE INDEX IF NOT EXISTS item_asks_open ON item_asks(item_id, status);
CREATE TABLE IF NOT EXISTS item_assets(
  id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '', mime TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0,
  sha TEXT NOT NULL DEFAULT '', added_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS item_assets_item ON item_assets(item_id);
CREATE TABLE IF NOT EXISTS item_receipts(key TEXT PRIMARY KEY, signature TEXT NOT NULL, response TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS hub_bots(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT '', cli TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '', is_manager INTEGER NOT NULL DEFAULT 0,
  legacy_film TEXT, legacy_bot TEXT, source TEXT NOT NULL DEFAULT 'user', created_at TEXT NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS hub_bots_legacy ON hub_bots(legacy_film, legacy_bot) WHERE legacy_film IS NOT NULL;
CREATE TABLE IF NOT EXISTS hub_bot_projects(bot_id TEXT NOT NULL, film_id TEXT NOT NULL, PRIMARY KEY(bot_id, film_id));
CREATE TABLE IF NOT EXISTS hub_mail(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, sender TEXT NOT NULL, recipient TEXT NOT NULL,
  type TEXT NOT NULL, item_id TEXT, text TEXT NOT NULL, message_id INTEGER, key TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS hub_dispatches(
  id TEXT PRIMARY KEY, item_id TEXT NOT NULL, bot_id TEXT NOT NULL, camera_id INTEGER, brief TEXT NOT NULL,
  cwd TEXT NOT NULL, cli TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', effort TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, ended_at REAL, stopped_seen REAL);
CREATE INDEX IF NOT EXISTS hub_dispatches_item ON hub_dispatches(item_id, created_at);
CREATE TABLE IF NOT EXISTS maintain_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, day TEXT NOT NULL, bot_id TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL, status TEXT NOT NULL, tokens INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '{}',
  before TEXT, after TEXT, undone_at REAL);
"""

TABLES = ('items', 'item_events', 'item_asks', 'item_assets', 'item_receipts', 'hub_bots', 'hub_bot_projects',
          'hub_mail', 'hub_dispatches', 'maintain_runs')


def init(conn):
    conn.executescript(SCHEMA)


@contextlib.contextmanager
def tx(conn):
    """写事务。已经在事务里就用 savepoint，嵌套调用不会提前提交外层。"""
    if conn.in_transaction:
        conn.execute('SAVEPOINT items_tx')
        try:
            yield
        except BaseException:
            conn.execute('ROLLBACK TO items_tx')
            conn.execute('RELEASE items_tx')
            raise
        conn.execute('RELEASE items_tx')
        return
    conn.execute('BEGIN IMMEDIATE')
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def one(conn, sql, *args):
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def rows(conn, sql, *args):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def now():
    return time.time()


def iso(ts):
    if not ts:
        return None
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


def has_table(conn, name):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


Error = sqlite3.Error
