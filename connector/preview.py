"""设备本机登记。每次换端口生成新版本，旧票据、页面和流不能接到新服务。"""
import os
import secrets
import sqlite3
import time
from contextlib import closing

from gateway import security
from gateway.preview_policy import ID, valid_target


def valid_port(port, management):
    return (type(port) is int and 1024 <= port <= 65535
            and port not in (8770, 8780, management) and not 9443 <= port <= 9459)


class Registry:
    def __init__(self, home, key, management):
        self.path = home / 'previews.db'
        self.scope = security.token_hash(key)
        self.management = management

    def db(self):
        db = sqlite3.connect(self.path, timeout=0.2)
        db.row_factory = sqlite3.Row
        return db

    def change(self, action, *, pid=None, port=None, entry=None, name=None,
               project=None, session=None, ttl=3600):
        if action != 'revoke' and not valid_port(port, self.management):
            raise ValueError('需要 1024–65535 之间的非管理端口')
        if action == 'register':
            if not valid_target(entry) or len(entry) > 2048:
                raise ValueError('入口须为 / 开头的站内路径，中文请用 URL 编码')
            if not all(s and s.strip() and len(s) <= 120 and s.isprintable() for s in (name, project, session)):
                raise ValueError('请填写名称、项目、会话，每项最多 120 字')
            if not 1 <= ttl <= 86400:
                raise ValueError('有效期为 1–86400 秒')
            pid = secrets.token_hex(16)
        elif action not in ('update', 'revoke') or not ID.fullmatch(pid or ''):
            raise ValueError('试玩编号无效')
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        now = time.time()
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS previews(
                    id TEXT PRIMARY KEY, scope TEXT, revision TEXT, port INTEGER, entry TEXT,
                    name TEXT, project TEXT, session TEXT, expires REAL);
                CREATE TABLE IF NOT EXISTS preview_audit(at REAL, action TEXT, id TEXT);
            """)
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM previews WHERE expires<=?', (now,))
            rev = secrets.token_hex(16)
            if action == 'register':
                db.execute('INSERT INTO previews VALUES(?,?,?,?,?,?,?,?,?)',
                           (pid, self.scope, rev, port, entry, name, project, session, now + ttl))
            else:
                if action == 'update':
                    cur = db.execute('UPDATE previews SET revision=?, port=? WHERE id=? AND scope=?',
                                     (rev, port, pid, self.scope))
                else:
                    cur = db.execute('DELETE FROM previews WHERE id=? AND scope=?', (pid, self.scope))
                if not cur.rowcount:
                    raise ValueError('试玩链接已失效')
            db.execute('INSERT INTO preview_audit VALUES(?,?,?)', (now, action, pid))
        return pid

    def get(self, pid):
        if not isinstance(pid, str) or not ID.fullmatch(pid) or not self.path.is_file():
            return None
        try:
            with closing(self.db()) as db:
                row = db.execute('SELECT * FROM previews WHERE id=? AND scope=? AND expires>?',
                                 (pid, self.scope, time.time())).fetchone()
        except sqlite3.Error:
            return None
        if row and valid_port(row['port'], self.management) and valid_target(row['entry']):
            return dict(row)


def cli(parser):
    sub = parser.add_parser('preview', help='登记、换端口或撤销本机试玩').add_subparsers(dest='action', required=True)
    for action, help_text in [('register', '登记新试玩'), ('update', '更换端口'), ('revoke', '撤销试玩')]:
        p = sub.add_parser(action, help=help_text)
        if action == 'register':
            for field in ('name', 'project', 'session'):
                p.add_argument('--' + field, required=True)
            p.add_argument('--entry', default='/')
            p.add_argument('--ttl', type=int, default=3600)
        else:
            p.add_argument('pid')
        if action != 'revoke':
            p.add_argument('--port', type=int, required=True)
        p.add_argument('--json', action='store_true')
