"""网关数据：账号、设备、授权、会话、访客链接、登录失败记录、审计。SQLite，单进程单连接（asyncio 线程里同步调用）。

令牌（会话、设备密钥、设备码、访客链接、跳转票据）只存 sha256，明文只在生成时返回一次。
"""
import json
import re
import sqlite3
import time

from . import security as sec
from .superadmin_store import StoreError, SuperadminStore

ROLES = ('admin', 'member', 'guest')
PERMS = ('read', 'control')
DEVICE_NAME_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$')
USERNAME_RE = re.compile(r'^[A-Za-z0-9_.@-]{2,64}$')
RESERVED_DEVICE_NAMES = {'www', 'api', 'admin', 'gateway', 'mashu', 'login', 'static', 'mail'}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, pw_hash TEXT NOT NULL,
  role TEXT NOT NULL, totp_secret TEXT, totp_enabled INTEGER NOT NULL DEFAULT 0, totp_pending TEXT,
  totp_last INTEGER, disabled INTEGER NOT NULL DEFAULT 0, guest_link_id INTEGER, created REAL NOT NULL, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS devices(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, label TEXT DEFAULT '', key_hash TEXT,
  created REAL NOT NULL, last_seen REAL, disabled INTEGER NOT NULL DEFAULT 0, owner_id INTEGER);
CREATE TABLE IF NOT EXISTS device_codes(
  code_hash TEXT PRIMARY KEY, device_id INTEGER NOT NULL, expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS grants(
  user_id INTEGER NOT NULL, device_id INTEGER NOT NULL, perm TEXT NOT NULL, PRIMARY KEY(user_id, device_id));
CREATE TABLE IF NOT EXISTS guest_links(
  id INTEGER PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, label TEXT DEFAULT '', perm TEXT NOT NULL,
  devices TEXT NOT NULL, expires REAL NOT NULL, max_uses INTEGER NOT NULL, uses INTEGER NOT NULL DEFAULT 0,
  revoked INTEGER NOT NULL DEFAULT 0, created_by INTEGER, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  id_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, device_id INTEGER, parent TEXT,
  created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL, ip TEXT DEFAULT '', ua TEXT DEFAULT '',
  assist_mfa_at REAL);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS sessions_parent ON sessions(parent);
CREATE TABLE IF NOT EXISTS tickets(
  hash TEXT PRIMARY KEY, session_hash TEXT NOT NULL, device_id INTEGER NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS login_failures(key TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS login_failures_key ON login_failures(key, ts);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, user TEXT DEFAULT '', ip TEXT DEFAULT '', device TEXT DEFAULT '',
  action TEXT NOT NULL, detail TEXT DEFAULT '', status INTEGER);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
CREATE TABLE IF NOT EXISTS mailbox(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, to_device INTEGER NOT NULL, msg_id TEXT NOT NULL, from_device INTEGER,
  type TEXT NOT NULL, item TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, UNIQUE(to_device, msg_id));
CREATE INDEX IF NOT EXISTS mailbox_to ON mailbox(to_device, seq);
CREATE INDEX IF NOT EXISTS mailbox_exp ON mailbox(expires);
CREATE TABLE IF NOT EXISTS mail_threads(
  msg_id TEXT PRIMARY KEY, from_device INTEGER NOT NULL, to_device INTEGER NOT NULL, type TEXT NOT NULL,
  from_addr TEXT DEFAULT '', to_addr TEXT DEFAULT '', created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS mail_threads_created ON mail_threads(created);
CREATE TABLE IF NOT EXISTS gateway_audit(
  id INTEGER PRIMARY KEY, at REAL NOT NULL, type TEXT NOT NULL, account TEXT DEFAULT '', from_device TEXT DEFAULT '',
  to_device TEXT DEFAULT '', caller_kind TEXT DEFAULT '', msg_id TEXT DEFAULT '', purpose TEXT DEFAULT '',
  decision TEXT NOT NULL, reason TEXT DEFAULT '', body_hash TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS gateway_audit_at ON gateway_audit(at);
CREATE TABLE IF NOT EXISTS sidebar_order(user_id INTEGER PRIMARY KEY, data TEXT NOT NULL, updated REAL NOT NULL);
"""

MAIL_THREAD_DAYS = 7          # 消息记录（去重、回信授权）留 7 天；正文不在这里
GATEWAY_AUDIT_DAYS = 90


def _row(r):
    return dict(r) if r is not None else None


class Store(SuperadminStore):
    def __init__(self, path, clock=time.time):
        self.path = str(path)
        self.clock = clock
        self.conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if self.path != ':memory:':
            self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.migrate_superadmin()

    def _migrate(self):
        cols = {r['name'] for r in self.q('PRAGMA table_info(sessions)')}
        if 'assist_mfa_at' not in cols:
            self.x('ALTER TABLE sessions ADD COLUMN assist_mfa_at REAL')
        self.x('CREATE TRIGGER IF NOT EXISTS assist_clear_mfa AFTER UPDATE OF '
               'pw_hash,totp_secret,totp_enabled,disabled,role,guest_link_id ON users '
               'BEGIN UPDATE sessions SET assist_mfa_at=NULL WHERE user_id=NEW.id; END')
        with self.write_transaction():
            session_cols = {r['name'] for r in self.q('PRAGMA table_info(sessions)')}
            if 'assist_revoked' not in session_cols:
                self.x('ALTER TABLE sessions ADD COLUMN assist_revoked INTEGER NOT NULL DEFAULT 0')
                # Older rows can still be logged in after changing their own credentials.
                self.x("UPDATE sessions SET assist_revoked=1 WHERE kind='main' AND EXISTS ("
                       "SELECT 1 FROM audit JOIN users ON audit.user=users.username COLLATE NOCASE "
                       "WHERE users.id=sessions.user_id AND audit.ts>=sessions.created "
                       "AND audit.action IN ('password_change','totp_enable','totp_disable'))")
            self.x('CREATE TRIGGER IF NOT EXISTS assist_revoke_login AFTER UPDATE OF '
                   'pw_hash,totp_secret,totp_enabled,disabled,role,guest_link_id ON users '
                   'BEGIN UPDATE sessions SET assist_revoked=1 WHERE user_id=NEW.id; END')
        cols = {r['name'] for r in self.q('PRAGMA table_info(devices)')}
        if 'owner_id' not in cols:
            self.x('ALTER TABLE devices ADD COLUMN owner_id INTEGER')
        if 'slot' not in cols:
            # 端口模式下设备占的端口序号（主站端口之外，从 device_port_base 起）；旧设备按 id 依次编号
            self.x('ALTER TABLE devices ADD COLUMN slot INTEGER')
            for i, r in enumerate(self.q('SELECT id FROM devices ORDER BY id')):
                self.x('UPDATE devices SET slot=? WHERE id=?', (i, r['id']))
        if 'pubkey' not in cols:
            # #50 设备身份：Ed25519 公钥（hex）；登记后 sig_required=1，建隧道必须签名
            self.x('ALTER TABLE devices ADD COLUMN pubkey TEXT')
            self.x('ALTER TABLE devices ADD COLUMN sig_required INTEGER NOT NULL DEFAULT 0')
        if 'connection_epoch' not in cols:
            self.x('ALTER TABLE devices ADD COLUMN connection_epoch INTEGER NOT NULL DEFAULT 0')
        # 旧数据没有主人：归第一个管理员
        if self.one('SELECT 1 FROM devices WHERE owner_id IS NULL LIMIT 1'):
            admin = self.one("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1")
            if admin:
                self.x('UPDATE devices SET owner_id=? WHERE owner_id IS NULL', (admin['id'],))

    def q(self, sql, args=()):
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        return _row(self.conn.execute(sql, args).fetchone())

    def x(self, sql, args=()):
        return self.conn.execute(sql, args)

    # ---- 用户 ----
    def create_user(self, username, password, role='member', guest_link_id=None, note=''):
        username = (username or '').strip()
        if not USERNAME_RE.match(username):
            raise StoreError('用户名只能用 2–64 位字母、数字和 _ . @ -')
        if role not in ROLES:
            raise StoreError('角色不对')
        problem = sec.password_problem(password)
        if problem:
            raise StoreError(problem)
        if self.user_by_name(username):
            raise StoreError('用户名已存在')
        cur = self.x('INSERT INTO users(username, pw_hash, role, guest_link_id, created, note) VALUES(?,?,?,?,?,?)',
                     (username, sec.hash_password(password), role, guest_link_id, self.clock(), note))
        return self.user(cur.lastrowid)

    def user(self, uid):
        return self.one('SELECT * FROM users WHERE id=?', (uid,))

    def user_by_name(self, username):
        return self.one('SELECT * FROM users WHERE username=?', ((username or '').strip(),))

    def users(self):
        return self.q('SELECT * FROM users ORDER BY id')

    def set_password(self, uid, password, *, verified_self=False):
        if not verified_self and uid == self.superadmin_id():
            raise StoreError('超级管理员账号受保护')
        problem = sec.password_problem(password)
        if problem:
            raise StoreError(problem)
        self.x('UPDATE users SET pw_hash=? WHERE id=?', (sec.hash_password(password), uid))

    def update_user(self, uid, role=None, disabled=None, note=None):
        u = self.user(uid)
        if not u:
            raise StoreError('没有这个用户')
        if self.is_superadmin(u):
            raise StoreError('超级管理员账号受保护')
        if u['guest_link_id'] and role not in (None, 'guest'):
            raise StoreError('限时访客必须沿用访客身份')
        if role is not None:
            if role not in ROLES:
                raise StoreError('角色不对')
            if u['role'] == 'admin' and role != 'admin' and self.admin_count() <= 1:
                raise StoreError('至少保留一个管理员')
            self.x('UPDATE users SET role=? WHERE id=?', (role, uid))
        if disabled is not None:
            if disabled and u['role'] == 'admin' and self.admin_count() <= 1:
                raise StoreError('不能停用最后一个管理员')
            self.x('UPDATE users SET disabled=? WHERE id=?', (1 if disabled else 0, uid))
            if disabled:
                self.kill_user_sessions(uid)
        if note is not None:
            self.x('UPDATE users SET note=? WHERE id=?', (str(note)[:200], uid))
        return self.user(uid)

    def delete_user(self, uid):
        u = self.user(uid)
        if not u:
            raise StoreError('没有这个用户')
        if self.is_superadmin(u):
            raise StoreError('超级管理员账号受保护')
        if u['role'] == 'admin' and self.admin_count() <= 1:
            raise StoreError('不能删除最后一个管理员')
        self.kill_user_sessions(uid)
        for d in self.devices_owned(uid):         # 账号删了，它名下的设备一起删（设备密钥随之失效）
            self.delete_device(d['id'])
        self.x('DELETE FROM grants WHERE user_id=?', (uid,))
        self.x('DELETE FROM gateway_link_guest_share WHERE user_id=?', (uid,))
        self.x('DELETE FROM sidebar_order WHERE user_id=?', (uid,))
        self.x('UPDATE guest_links SET revoked=1 WHERE created_by=?', (uid,))
        self.x('DELETE FROM users WHERE id=?', (uid,))

    def sidebar_order(self, uid):
        r = self.one('SELECT data FROM sidebar_order WHERE user_id=?', (uid,))
        try:
            d = json.loads(r['data']) if r else {}
        except ValueError:
            d = {}
        return d if isinstance(d, dict) else {}

    def set_sidebar_order(self, uid, data):
        self.x('INSERT INTO sidebar_order(user_id, data, updated) VALUES(?,?,?) '
               'ON CONFLICT(user_id) DO UPDATE SET data=excluded.data, updated=excluded.updated',
               (uid, json.dumps(data, ensure_ascii=False, separators=(',', ':')), self.clock()))

    def admin_count(self):
        return self.one("SELECT COUNT(*) n FROM users WHERE role='admin' AND disabled=0")['n']

    # ---- TOTP ----
    def totp_begin(self, uid):
        secret = sec.new_totp_secret()
        self.x('UPDATE users SET totp_pending=? WHERE id=?', (secret, uid))
        return secret

    def totp_confirm(self, uid, code):
        u = self.user(uid)
        if self.is_superadmin(u) and u['totp_enabled']:
            raise StoreError('超级管理员二次验证已启用')
        if not u or not u['totp_pending']:
            raise StoreError('先生成二次验证密钥')
        c = sec.totp_verify(u['totp_pending'], code, at=self.clock())
        if c is None:
            raise StoreError('验证码不对')
        self.x('UPDATE users SET totp_secret=totp_pending, totp_pending=NULL, totp_enabled=1, totp_last=? WHERE id=?', (c, uid))

    def totp_force(self, uid, secret):
        """初始化命令用：直接启用给定密钥。"""
        if uid == self.superadmin_id():
            raise StoreError('超级管理员账号受保护')
        self.x('UPDATE users SET totp_secret=?, totp_pending=NULL, totp_enabled=1, totp_last=NULL WHERE id=?', (secret, uid))

    def totp_disable(self, uid):
        if uid == self.superadmin_id():
            raise StoreError('超级管理员账号受保护')
        self.x('UPDATE users SET totp_secret=NULL, totp_pending=NULL, totp_enabled=0, totp_last=NULL WHERE id=?', (uid,))

    def totp_check(self, u, code):
        """校验并记下计数器（同一个码不能用两次）。
        按库里最新的 totp_last 判断，并用条件更新占位：并发的两次登录拿着同一个码，只有一次能成功。"""
        cur = self.user(u['id'])
        if not cur or not cur['totp_enabled']:
            return False
        c = sec.totp_verify(cur['totp_secret'], code, at=self.clock(), last_counter=cur['totp_last'])
        if c is None:
            return False
        n = self.x('UPDATE users SET totp_last=? WHERE id=? AND (totp_last IS NULL OR totp_last<?)', (c, u['id'], c)).rowcount
        return n == 1

    # ---- 登录限速 ----
    def record_failure(self, *keys):
        """记一次失败；返回这几行的 rowid（先占位后核对时，成功了再用 forget_failures 撤掉）。"""
        now = self.clock()
        return [self.x('INSERT INTO login_failures(key, ts) VALUES(?,?)', (k, now)).lastrowid for k in keys]

    def forget_failures(self, rowids):
        for rid in rowids or []:
            self.x('DELETE FROM login_failures WHERE rowid=?', (rid,))

    def failures(self, key, window):
        return self.one('SELECT COUNT(*) n, MIN(ts) first FROM login_failures WHERE key=? AND ts>?',
                        (key, self.clock() - window))

    def clear_failures(self, key):
        self.x('DELETE FROM login_failures WHERE key=?', (key,))

    # ---- 设备 ----
    def create_device(self, name, label='', owner_id=None, max_slots=None):
        name = (name or '').strip().lower()
        if not DEVICE_NAME_RE.match(name):
            raise StoreError('设备名只能用小写字母、数字和 -（1–32 位，不以 - 开头结尾），会作为子域名')
        if name in RESERVED_DEVICE_NAMES:
            raise StoreError('这个设备名保留不用')
        if self.device_by_name(name):
            raise StoreError('设备名已存在')
        owner = self.user(owner_id) if owner_id is not None else None
        if not owner or owner['role'] == 'guest':
            raise StoreError('设备必须属于一个正式账号')
        used = {r['slot'] for r in self.q('SELECT slot FROM devices WHERE slot IS NOT NULL')}
        slot = next(i for i in range(len(used) + 1) if i not in used)
        if max_slots is not None and slot >= int(max_slots):
            raise StoreError(f'设备数已满（最多 {int(max_slots)} 台，可以先删掉不用的设备）')
        cur = self.x('INSERT INTO devices(name, label, created, owner_id, slot) VALUES(?,?,?,?,?)',
                     (name, (label or '')[:60], self.clock(), owner['id'], slot))
        return self.device(cur.lastrowid)

    def device(self, did):
        return self.one('SELECT * FROM devices WHERE id=?', (did,))

    def device_by_slot(self, slot):
        return self.one('SELECT * FROM devices WHERE slot=?', (slot,))

    def device_by_name(self, name):
        return self.one('SELECT * FROM devices WHERE name=?', ((name or '').lower(),))

    def devices(self):
        return self.q('SELECT d.*, u.username owner FROM devices d LEFT JOIN users u ON u.id=d.owner_id ORDER BY d.name')

    def devices_owned(self, uid):
        return self.q('SELECT d.*, u.username owner FROM devices d LEFT JOIN users u ON u.id=d.owner_id '
                      'WHERE d.owner_id=? ORDER BY d.name', (uid,))

    def shares(self, did):
        return self.q('SELECT g.user_id, g.perm, u.username, u.role, u.disabled, u.guest_link_id, '
                      'l.expires, l.revoked FROM grants g JOIN users u ON u.id=g.user_id '
                      'LEFT JOIN guest_links l ON l.id=u.guest_link_id WHERE g.device_id=? ORDER BY u.username', (did,))

    def update_device(self, did, label=None, disabled=None):
        if label is not None:
            self.x('UPDATE devices SET label=? WHERE id=?', (str(label)[:60], did))
        if disabled is not None:
            value = 1 if disabled else 0
            self.x('UPDATE devices SET disabled=?, connection_epoch=connection_epoch+(disabled!=?) WHERE id=?',
                   (value, value, did))
        return self.device(did)

    def delete_device(self, did):
        self.clear_device_links(did)
        self.x('DELETE FROM grants WHERE device_id=?', (did,))
        self.x('DELETE FROM device_codes WHERE device_id=?', (did,))
        self.x('DELETE FROM sessions WHERE device_id=?', (did,))
        self.x('DELETE FROM tickets WHERE device_id=?', (did,))
        self.x('DELETE FROM mailbox WHERE from_device=? OR to_device=?', (did, did))
        self.x('DELETE FROM mail_threads WHERE from_device=? OR to_device=?', (did, did))
        self.x('DELETE FROM devices WHERE id=?', (did,))

    def new_device_code(self, did, ttl=3600):
        code = 'mdc_' + sec.new_token(18)
        self.x('DELETE FROM device_codes WHERE device_id=?', (did,))
        self.x('INSERT INTO device_codes(code_hash, device_id, expires) VALUES(?,?,?)',
               (sec.token_hash(code), did, self.clock() + ttl))
        return code

    def redeem_device_code(self, code, pubkey=None):
        """设备码换设备密钥（一次性）。返回 (device, key)；旧密钥作废。
        带公钥（新 connector）就登记并要求以后签名；不带（老 connector 重新注册）就清掉旧公钥，免得再也连不上。"""
        row = self.one('SELECT * FROM device_codes WHERE code_hash=?', (sec.token_hash(code),))
        if not row or row['used'] or row['expires'] < self.clock():
            raise StoreError('设备码无效或已过期')
        dev = self.device(row['device_id'])
        if not dev or dev['disabled']:
            raise StoreError('设备已删除或停用')
        key = 'mdk_' + sec.new_token(32)
        self.set_device_pubkey(dev['id'], pubkey)
        self.x('UPDATE device_codes SET used=1 WHERE code_hash=?', (row['code_hash'],))
        self.x('UPDATE devices SET key_hash=?, connection_epoch=connection_epoch+1 WHERE id=?', (sec.token_hash(key), dev['id']))
        self.invalidate_device_access(dev['id'])
        return self.device(dev['id']), key

    def set_device_pubkey(self, did, pubkey):
        """登记（或清掉）设备公钥。pubkey 是 64 位 hex；登记后这台设备建隧道必须签名。"""
        if pubkey:
            pk = str(pubkey).strip().lower()
            if len(pk) != 64 or any(c not in '0123456789abcdef' for c in pk):
                raise StoreError('设备公钥格式不对')
            if not sec.ed25519_pub_ok(bytes.fromhex(pk)):
                raise StoreError('设备公钥无效（不在曲线上或是小阶点）')
            self.x('UPDATE devices SET pubkey=?, sig_required=1 WHERE id=?', (pk, did))
        else:
            self.x('UPDATE devices SET pubkey=NULL, sig_required=0 WHERE id=?', (did,))

    def device_by_key(self, key):
        if not key:
            return None
        d = self.one('SELECT * FROM devices WHERE key_hash=?', (sec.token_hash(key),))
        return d if d and not d['disabled'] else None

    def touch_device(self, did):
        self.x('UPDATE devices SET last_seen=? WHERE id=?', (self.clock(), did))

    # ---- 授权 ----
    def set_grant(self, uid, did, perm):
        if perm not in PERMS:
            raise StoreError('权限只能是 read 或 control')
        if not self.user(uid) or not self.device(did):
            raise StoreError('用户或设备不存在')
        self.x('INSERT INTO grants(user_id, device_id, perm) VALUES(?,?,?) '
               'ON CONFLICT(user_id, device_id) DO UPDATE SET perm=excluded.perm', (uid, did, perm))

    def delete_grant(self, uid, did):
        self.x('DELETE FROM grants WHERE user_id=? AND device_id=?', (uid, did))
        self.x('DELETE FROM gateway_link_guest_share WHERE user_id=? AND device_id=?', (uid, did))

    def grants(self, uid=None):
        sql = ('SELECT g.user_id, g.device_id, g.perm, u.username, d.name device FROM grants g '
               'JOIN users u ON u.id=g.user_id JOIN devices d ON d.id=g.device_id')
        if uid is not None:
            return self.q(sql + ' WHERE g.user_id=? ORDER BY d.name', (uid,))
        return self.q(sql + ' ORDER BY u.username, d.name')

    def user_active(self, u):
        """账号此刻能不能用：未停用；访客还要求链接未撤销、未过期。"""
        if not u or u['disabled']:
            return False
        if u['guest_link_id']:       # 限时账号始终随原链接失效
            link = self.guest_link(u['guest_link_id'])
            if not link or link['revoked'] or link['expires'] <= self.clock():
                return False
        return True

    def device_perm(self, u, dev, *, browser=True):
        """统一计算访问权限。服务端设备连接沿用实际所有权与分享。"""
        if not dev or dev['disabled'] or not self.user_active(u):
            return None
        if (dev['owner_id'] == u['id'] and u['role'] != 'guest' and not u['guest_link_id']
                or browser and self.is_superadmin(u)):
            return 'control'
        g = self.one('SELECT perm FROM grants WHERE user_id=? AND device_id=?', (u['id'], dev['id']))
        if not g:
            return None
        perm = g['perm']
        if u['guest_link_id']:
            link = self.guest_link(u['guest_link_id'])
            scoped = self.one('SELECT owner_id FROM gateway_link_guest_share WHERE user_id=? AND device_id=?',
                              (u['id'], dev['id']))
            if not self.link_covers(link, dev) and not (scoped and scoped['owner_id'] == dev['owner_id']):
                return None
            if link['perm'] == 'read':
                perm = 'read'
        return perm

    # ---- 访客链接 ----
    def create_guest_link(self, created_by, device_ids, perm='read', ttl_hours=24, max_uses=1, label='', *, across_owners=False):
        if perm not in PERMS:
            raise StoreError('权限只能是 read 或 control')
        devices = {}
        for did in device_ids or []:
            dev = self.device(int(did))
            if not dev:
                raise StoreError(f'设备 {did} 不存在')
            devices[dev['id']] = dev['owner_id']
        if not devices:
            raise StoreError('至少选一台设备')
        ttl_hours = float(ttl_hours)
        max_uses = int(max_uses)
        if not (0 < ttl_hours <= 24 * 90):
            raise StoreError('有效期 1 小时到 90 天')
        if not (0 < max_uses <= 100):
            raise StoreError('使用次数 1–100')
        token = 'mgl_' + sec.new_token(24)
        cur = self.x('INSERT INTO guest_links(token_hash, label, perm, devices, expires, max_uses, created_by, created) '
                     'VALUES(?,?,?,?,?,?,?,?)', (sec.token_hash(token), (label or '')[:60], perm, self.encode_link_devices(devices),
                                                 self.clock() + ttl_hours * 3600, max_uses, created_by, self.clock()))
        if across_owners:
            for did, owner_id in devices.items():
                self.x('INSERT INTO gateway_link_scope VALUES(?,?,?)', (cur.lastrowid, did, owner_id))
        return self.guest_link(cur.lastrowid), token

    @staticmethod
    def encode_link_devices(ids):
        return json.dumps(list(ids))

    @staticmethod
    def link_devices(link):
        return json.loads(link['devices'] or '[]')

    def link_covers(self, link, dev):
        if dev['id'] not in self.link_devices(link):
            return False
        scope = self.one('SELECT owner_id FROM gateway_link_scope WHERE link_id=? AND device_id=?', (link['id'], dev['id']))
        return dev['owner_id'] == (scope['owner_id'] if scope else link['created_by'])

    def set_temporary_share(self, user, device, perm):
        link = self.guest_link(user['guest_link_id'])
        if not link or (link['perm'] == 'read' and perm != 'read'):
            raise StoreError('权限不能超过原访客链接')
        self.set_grant(user['id'], device['id'], perm)
        self.x('INSERT OR REPLACE INTO gateway_link_guest_share VALUES(?,?,?)',
               (user['id'], device['id'], device['owner_id']))

    def guest_link(self, lid):
        return self.one('SELECT * FROM guest_links WHERE id=?', (lid,))

    def guest_link_by_token(self, token):
        return self.one('SELECT * FROM guest_links WHERE token_hash=?', (sec.token_hash(token),))

    def guest_links(self):
        return self.q('SELECT * FROM guest_links ORDER BY id DESC')

    def guest_link_usable(self, link):
        return (bool(link) and not link['revoked'] and link['expires'] > self.clock()
                and link['uses'] < link['max_uses'] and bool(self.link_devices(link)))

    def redeem_guest_link(self, token, username, password):
        link = self.guest_link_by_token(token)
        if not self.guest_link_usable(link):
            raise StoreError('访客链接无效、已过期或已用完')
        u = self.create_user(username, password, role='guest', guest_link_id=link['id'], note=f'访客链接 #{link["id"]}')
        for did in self.link_devices(link):
            dev = self.device(did)
            if dev and self.link_covers(link, dev):
                self.set_grant(u['id'], did, link['perm'])
        self.x('UPDATE guest_links SET uses=uses+1 WHERE id=?', (link['id'],))
        return u

    def revoke_guest_link(self, lid):
        self.x('UPDATE guest_links SET revoked=1 WHERE id=?', (lid,))
        for u in self.q('SELECT id FROM users WHERE guest_link_id=?', (lid,)):
            self.kill_user_sessions(u['id'])

    # ---- 会话 ----
    def create_session(self, uid, ttl, kind='main', device_id=None, parent=None, ip='', ua='', *, assist_mfa=False):
        token = sec.new_token(32)
        now = self.clock()
        mfa_at = now if assist_mfa and kind == 'main' and device_id is None and parent is None else None
        self.x('INSERT INTO sessions(id_hash, user_id, kind, device_id, parent, created, last_seen, expires, ip, ua, assist_mfa_at) '
               'VALUES(?,?,?,?,?,?,?,?,?,?,?)', (sec.token_hash(token), uid, kind, device_id, parent, now, now, now + ttl,
                                                 ip[:64], (ua or '')[:200], mfa_at))
        return token

    def session(self, token, idle):
        """有效会话（含父会话校验）返回行，否则 None；过期的顺手删掉。"""
        if not token:
            return None
        return self.session_by_hash(sec.token_hash(token), idle)

    def session_by_hash(self, h, idle):
        s = self.one('SELECT * FROM sessions WHERE id_hash=?', (h,))
        if not s:
            return None
        now = self.clock()
        if s['expires'] < now or s['last_seen'] + idle < now:
            self.kill_session_hash(h)
            return None
        if s['parent']:
            p = self.one('SELECT * FROM sessions WHERE id_hash=?', (s['parent'],))
            if not p or p['expires'] < now or p['last_seen'] + idle < now:
                self.kill_session_hash(h)
                return None
        if now - s['last_seen'] > 60:
            self.x('UPDATE sessions SET last_seen=? WHERE id_hash=?', (now, h))
            if s['parent']:
                self.x('UPDATE sessions SET last_seen=? WHERE id_hash=? AND last_seen<?', (now, s['parent'], now - 60))
        return s

    def kill_session_hash(self, h):
        self.x('DELETE FROM sessions WHERE id_hash=? OR parent=?', (h, h))
        self.x('DELETE FROM tickets WHERE session_hash=?', (h,))

    def kill_user_sessions(self, uid):
        for s in self.q('SELECT id_hash FROM sessions WHERE user_id=?', (uid,)):
            self.kill_session_hash(s['id_hash'])

    def sessions_of(self, uid):
        return self.q("SELECT id_hash, kind, device_id, created, last_seen, expires, ip, ua FROM sessions "
                      "WHERE user_id=? ORDER BY last_seen DESC", (uid,))

    def new_ticket(self, session_hash, did, ttl=60):
        t = 'mgt_' + sec.new_token(24)
        self.x('INSERT INTO tickets(hash, session_hash, device_id, expires) VALUES(?,?,?,?)',
               (sec.token_hash(t), session_hash, did, self.clock() + ttl))
        return t

    def take_ticket(self, ticket):
        h = sec.token_hash(ticket or '')
        row = self.one('SELECT * FROM tickets WHERE hash=?', (h,))
        self.x('DELETE FROM tickets WHERE hash=? OR expires<?', (h, self.clock()))
        if not row or row['expires'] < self.clock():
            return None
        return row

    def gc(self):
        now = self.clock()
        self.x('DELETE FROM sessions WHERE expires<?', (now,))
        self.x('DELETE FROM sessions WHERE parent IS NOT NULL AND parent NOT IN (SELECT id_hash FROM sessions)')
        self.x('DELETE FROM tickets WHERE expires<?', (now,))
        self.x('DELETE FROM login_failures WHERE ts<?', (now - 86400,))
        self.x('DELETE FROM device_codes WHERE expires<?', (now - 86400,))
        self.x('DELETE FROM gateway_admin_confirmation WHERE expires<=?', (now,))
        self.x('DELETE FROM gateway_superadmin_proof WHERE expires<=?', (now,))
        self.x('DELETE FROM audit WHERE ts<?', (now - 90 * 86400,))
        self.x('DELETE FROM gateway_audit WHERE at<?', (now - GATEWAY_AUDIT_DAYS * 86400,))
        self.x('DELETE FROM mail_threads WHERE created<?', (now - MAIL_THREAD_DAYS * 86400,))

    # ---- 审计 ----
    def audit(self, action, user='', ip='', device='', detail='', status=None):
        self.x('INSERT INTO audit(ts, user, ip, device, action, detail, status) VALUES(?,?,?,?,?,?,?)',
               (self.clock(), user or '', ip or '', device or '', action, (detail or '')[:300], status))

    def audit_log(self, limit=200, before=None):
        if before:
            return self.q('SELECT * FROM audit WHERE id<? ORDER BY id DESC LIMIT ?', (int(before), int(limit)))
        return self.q('SELECT * FROM audit ORDER BY id DESC LIMIT ?', (int(limit),))


    # ---- 设备邮箱（#50）：只存、转发，设备确认后删除；正文不进审计 ----
    def gateway_audit(self, type_, decision, account='', from_device='', to_device='', caller_kind='', msg_id='',
                      purpose='', reason='', body_hash=''):
        self.x('INSERT INTO gateway_audit(at, type, account, from_device, to_device, caller_kind, msg_id, purpose, decision, '
               'reason, body_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               (self.clock(), type_, account or '', from_device or '', to_device or '', caller_kind or '', msg_id or '',
                (purpose or '')[:60], decision, (reason or '')[:300], body_hash or ''))

    def gateway_audit_log(self, limit=200):
        return self.q('SELECT * FROM gateway_audit ORDER BY id DESC LIMIT ?', (int(limit),))

    def mail_thread(self, msg_id):
        return self.one('SELECT * FROM mail_threads WHERE msg_id=?', (msg_id,))

    def mail_put(self, to_device, from_device, msg_id, type_, item, ttl, audit, thread=None):
        """存进收件设备的邮箱，同一事务里记审计（审计写不进去就整条不收）和消息记录。返回 seq。"""
        now = self.clock()
        c = self.conn
        c.execute('BEGIN IMMEDIATE')
        try:
            cur = c.execute('INSERT INTO mailbox(to_device, msg_id, from_device, type, item, created, expires) '
                            'VALUES(?,?,?,?,?,?,?)', (to_device, msg_id, from_device, type_,
                                                      json.dumps(item, ensure_ascii=False), now, now + ttl))
            if thread:
                c.execute('INSERT OR IGNORE INTO mail_threads(msg_id, from_device, to_device, type, from_addr, to_addr, '
                          'created) VALUES(?,?,?,?,?,?,?)', (msg_id, from_device, to_device, type_,
                                                             thread.get('from_addr', ''), thread.get('to_addr', ''), now))
            self.gateway_audit(**audit)
            c.execute('COMMIT')
        except BaseException:
            c.execute('ROLLBACK')
            raise
        return cur.lastrowid

    def mail_pending(self, did, limit=50, after=0):
        return self.q('SELECT seq, msg_id, from_device, to_device, type, item, created, expires FROM mailbox '
                      'WHERE to_device=? AND seq>? AND expires>? ORDER BY seq LIMIT ?',
                      (did, int(after or 0), self.clock(), int(limit)))

    def mail_queued_from(self, to_device, from_device):
        r = self.one('SELECT COUNT(*) n FROM mailbox WHERE to_device=? AND from_device=? AND expires>?',
                     (to_device, from_device, self.clock()))
        return r['n'] if r else 0

    def mail_ack(self, did, seqs):
        rows = []
        for s in seqs:
            r = self.one('SELECT seq, msg_id, from_device, type FROM mailbox WHERE to_device=? AND seq=?', (did, int(s)))
            if r:
                self.x('DELETE FROM mailbox WHERE seq=?', (r['seq'],))
                rows.append(r)
        return rows

    def mail_counts(self):
        """device_id → 在排队的条数（网关 /app 设备行显示「离线 · N 条消息在排队」）。"""
        return {r['to_device']: r['n'] for r in self.q('SELECT to_device, COUNT(*) n FROM mailbox WHERE expires>? '
                                                        'GROUP BY to_device', (self.clock(),))}

    def mail_expired(self, limit=200):
        return self.q('SELECT * FROM mailbox WHERE expires<=? ORDER BY seq LIMIT ?', (self.clock(), int(limit)))

    def mail_drop(self, seq):
        return self.x('DELETE FROM mailbox WHERE seq=?', (int(seq),)).rowcount
