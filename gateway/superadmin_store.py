"""服务端唯一超管绑定、确认状态与部署交接。"""
import contextlib

from . import security as sec

SCHEMA = """
CREATE TABLE IF NOT EXISTS gateway_account_identity(
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  identity TEXT NOT NULL UNIQUE
);
CREATE TRIGGER IF NOT EXISTS gateway_account_identity_create AFTER INSERT ON users BEGIN
  INSERT INTO gateway_account_identity VALUES (NEW.id, lower(hex(randomblob(16))));
END;
INSERT OR IGNORE INTO gateway_account_identity
  SELECT id, lower(hex(randomblob(16))) FROM users;
CREATE TABLE IF NOT EXISTS gateway_superadmin(
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  identity TEXT NOT NULL REFERENCES gateway_account_identity(identity) ON DELETE RESTRICT
);
CREATE TRIGGER IF NOT EXISTS gateway_superadmin_protect BEFORE UPDATE OF role, disabled, guest_link_id ON users
WHEN (NEW.role!='admin' OR NEW.disabled OR NEW.guest_link_id IS NOT NULL) AND EXISTS (
  SELECT 1 FROM gateway_superadmin b JOIN gateway_account_identity i USING(identity) WHERE i.user_id=OLD.id
) BEGIN
  SELECT RAISE(ABORT, 'superadmin_account_protected');
END;
CREATE TABLE IF NOT EXISTS gateway_superadmin_revision(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL);
INSERT OR IGNORE INTO gateway_superadmin_revision VALUES(1,0);
CREATE TABLE IF NOT EXISTS gateway_admin_confirmation(
  hash TEXT PRIMARY KEY, session_hash TEXT NOT NULL, action TEXT NOT NULL, digest TEXT NOT NULL,
  version INTEGER NOT NULL, expires REAL NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS gateway_admin_confirmation_expires ON gateway_admin_confirmation(expires);
CREATE TABLE IF NOT EXISTS gateway_superadmin_proof(
  hash TEXT PRIMARY KEY, identity TEXT NOT NULL, session_hash TEXT NOT NULL,
  version INTEGER NOT NULL, expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS gateway_link_scope(
  link_id INTEGER NOT NULL, device_id INTEGER NOT NULL, owner_id INTEGER NOT NULL,
  PRIMARY KEY(link_id, device_id)
);
CREATE TABLE IF NOT EXISTS gateway_link_guest_share(
  user_id INTEGER NOT NULL, device_id INTEGER NOT NULL, owner_id INTEGER NOT NULL,
  PRIMARY KEY(user_id, device_id)
);
"""

# 设备心跳、会话活动和 TOTP 计数不改变确认内容。其余授权写入使待确认请求失效，
# 包括修改后又改回原值、删除后复用整数编号，以及外部 CLI 写入。
POLICY_COLUMNS = {
    'users': 'username,pw_hash,role,disabled,guest_link_id,note,totp_secret,totp_enabled',
    'devices': 'name,label,disabled,owner_id,key_hash,pubkey',
    'grants': '',
    'device_codes': '',
    'guest_links': '',
    'gateway_link_scope': '',
    'gateway_link_guest_share': '',
    'gateway_superadmin': '',
}


class StoreError(ValueError):
    pass


class SuperadminStore:
    def migrate_superadmin(self):
        self.conn.executescript(SCHEMA)
        for table, columns in POLICY_COLUMNS.items():
            for op in ('INSERT', 'UPDATE', 'DELETE'):
                fields = f' OF {columns}' if op == 'UPDATE' and columns else ''
                self.x(f'CREATE TRIGGER IF NOT EXISTS gw_revision_{table}_{op} '
                       f'AFTER {op}{fields} ON {table} BEGIN '
                       'UPDATE gateway_superadmin_revision SET version=version+1 WHERE id=1; END;')

    @contextlib.contextmanager
    def write_transaction(self):
        self.x('BEGIN IMMEDIATE')
        try:
            yield
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def policy_version(self):
        return self.one('SELECT version FROM gateway_superadmin_revision WHERE id=1')['version']

    def is_superadmin(self, user):
        return bool(user and user['role'] == 'admin' and not user['disabled'] and not user['guest_link_id']
                    and self.superadmin_id() == user['id'])

    def superadmin_id(self):
        row = self.one('SELECT user_id FROM gateway_superadmin JOIN gateway_account_identity USING(identity)')
        return row['user_id'] if row else None

    def effective_role(self, user):
        return 'superadmin' if self.is_superadmin(user) else user['role']

    def deployment_proof(self, user, session_hash):
        row = self.one('SELECT identity FROM gateway_account_identity WHERE user_id=?', (user['id'],))
        proof = sec.new_token()
        self.x('DELETE FROM gateway_superadmin_proof WHERE expires<=? OR identity=?',
               (self.clock(), row['identity']))
        self.x('INSERT INTO gateway_superadmin_proof VALUES (?,?,?,?,?)',
               (sec.token_hash(proof), row['identity'], session_hash, self.policy_version(), self.clock() + 300))
        return proof, row['identity']

    def bind_superadmin(self, identity, proof, idle):
        with self.write_transaction():
            if self.superadmin_id() is not None:
                raise StoreError('已有超级管理员，请先走撤销流程')
            row = self.one('SELECT * FROM gateway_superadmin_proof WHERE hash=?', (sec.token_hash(proof),))
            if not row or row['identity'] != identity or row['expires'] <= self.clock() or row['version'] != self.policy_version():
                raise StoreError('账号标识或部署核对码已失效')
            session = self.session_by_hash(row['session_hash'], idle)
            account = self.one('SELECT user_id FROM gateway_account_identity WHERE identity=?', (identity,))
            user = self.user(account['user_id']) if account else None
            if (not session or session['kind'] != 'main' or not user or user['id'] != session['user_id']
                    or user['role'] != 'admin' or user['guest_link_id'] or not self.user_active(user)):
                raise StoreError('请由本人重新登录网关核对账号')
            self.x('INSERT INTO gateway_superadmin VALUES (1,?)', (identity,))
            self.x('UPDATE users SET totp_pending=NULL WHERE id=?', (user['id'],))
            self.x('DELETE FROM gateway_superadmin_proof')
            self.kill_user_sessions(user['id'])
            self.audit('superadmin_bind', user='deployment', detail=f"{user['username']} #{user['id']}", status=200)
        return user['username']

    def revoke_superadmin(self, identity):
        with self.write_transaction():
            row = self.one('SELECT identity, user_id FROM gateway_superadmin JOIN gateway_account_identity USING(identity)')
            if not row or row['identity'] != identity:
                raise StoreError('账号标识与当前超级管理员不符')
            user = self.user(row['user_id'])
            self.x('DELETE FROM gateway_superadmin')
            self.x('DELETE FROM gateway_superadmin_proof')
            self.x('DELETE FROM gateway_admin_confirmation')
            self.kill_user_sessions(user['id'])
            self.audit('superadmin_revoke', user='deployment', detail=f"{user['username']} #{user['id']}", status=200)
        return user['username']

    def invalidate_device_access(self, did, uid=None):
        if uid is None:
            self.x('DELETE FROM sessions WHERE device_id=?', (did,))
            self.x('DELETE FROM tickets WHERE device_id=?', (did,))
        else:
            self.x('DELETE FROM sessions WHERE device_id=? AND user_id=?', (did, uid))
            self.x('DELETE FROM tickets WHERE device_id=? AND session_hash IN '
                   '(SELECT id_hash FROM sessions WHERE user_id=?)', (did, uid))

    def clear_device_links(self, did):
        for link in self.guest_links():
            ids = self.link_devices(link)
            if did in ids:
                ids.remove(did)
                if ids:
                    self.x('UPDATE guest_links SET devices=? WHERE id=?', (self.encode_link_devices(ids), link['id']))
                else:
                    self.x("UPDATE guest_links SET devices='[]' WHERE id=?", (link['id'],))
                    self.revoke_guest_link(link['id'])
        self.x('DELETE FROM gateway_link_scope WHERE device_id=?', (did,))
        self.x('DELETE FROM gateway_link_guest_share WHERE device_id=?', (did,))

    def unlink_device(self, did):
        self.x('DELETE FROM device_codes WHERE device_id=?', (did,))
        self.x('UPDATE devices SET key_hash=NULL, pubkey=NULL, sig_required=0, last_seen=NULL, '
               'connection_epoch=connection_epoch+1 WHERE id=?', (did,))
        self.invalidate_device_access(did)

    def transfer_device(self, did, previous, target, keep_shares):
        self.clear_device_links(did)
        if keep_shares:
            self.x('DELETE FROM grants WHERE device_id=? AND (user_id IN (?,?) OR user_id IN '
                   '(SELECT id FROM users WHERE guest_link_id IS NOT NULL))', (did, previous, target))
        else:
            self.x('DELETE FROM grants WHERE device_id=?', (did,))
        self.x('UPDATE devices SET owner_id=? WHERE id=?', (target, did))
        self.x('DELETE FROM mailbox WHERE from_device=? OR to_device=?', (did, did))
        self.x('DELETE FROM mail_threads WHERE from_device=? OR to_device=?', (did, did))
        self.unlink_device(did)
