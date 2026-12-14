"""网关管理操作的服务端确认、限速与审计。"""
import asyncio
import hmac
import json
import sqlite3

from . import security as sec
from .httpd import HTTPError, json_response
from .store import StoreError

HEADER = 'x-mashu-confirmation'
NO_STORE = [('Cache-Control', 'no-store')]
USER_ROUTES = {
    'api_user_create': 'user_create', 'api_user_update': 'user_update',
    'api_user_delete': 'user_delete', 'api_user_kick': 'user_kick',
}
DEVICE_ROUTES = {
    'api_device_create': 'device_create', 'api_device_update': 'device_update',
    'api_device_code': 'device_code', 'api_device_delete': 'device_delete',
    'api_device_transfer': 'device_transfer', 'api_device_unlink': 'device_unlink',
    'api_share_set': 'share_set', 'api_share_delete': 'share_delete',
}
LINK_ROUTES = {'api_link_create': 'guest_link_create', 'api_link_revoke': 'guest_link_revoke'}
ACTIONS = {**USER_ROUTES, **DEVICE_ROUTES, **LINK_ROUTES, 'api_admin_password': 'password_change',
           'api_admin_totp_setup': 'totp_setup'}
SUPER_ONLY = {'api_device_transfer', 'api_device_unlink'}
LABELS = {
    'user_create': '创建账号', 'user_update': '修改账号', 'user_delete': '删除账号', 'user_kick': '撤销全部会话',
    'device_create': '添加设备', 'device_update': '修改设备', 'device_code': '生成新的绑定命令',
    'device_delete': '删除设备', 'device_transfer': '转移主人', 'device_unlink': '解绑连接器',
    'share_set': '设置分享', 'share_delete': '撤销分享', 'guest_link_create': '创建访客链接',
    'guest_link_revoke': '撤销访客链接', 'password_change': '修改自己的密码', 'totp_setup': '设置本人二次验证',
}
ROLE_NAMES = {'admin': '管理员', 'member': '开发者', 'guest': '访客', 'superadmin': '超级管理员'}
PERM_NAMES = {'read': '只读', 'control': '可控制'}


class AdminActions:
    def __init__(self, gateway):
        self.g = gateway
        self.db = gateway.store
        self.confirmation_key = sec.new_token().encode()

    def _log(self, req, me, action, result, status, reason='', detail=None):
        info = {'操作者编号': me['id'], '动作': LABELS.get(action, action), '结果': result}
        if detail:
            info.update(detail)
        if reason:
            info['原因'] = reason
        device = detail.get('设备名', '') if detail else ''
        self.db.x('INSERT INTO audit(ts,user,ip,device,action,detail,status) VALUES(?,?,?,?,?,?,?)',
                  (self.g.clock(), me['username'], req.client_ip, device, 'superadmin_action',
                   json.dumps(info, ensure_ascii=False), status))

    def _reject(self, req, me, action, code, message, status, detail=None):
        self._log(req, me, action, '拒绝', status, message, detail)
        return json_response({'error': message, 'code': code}, status, NO_STORE)

    def _detail(self, fn, args, data, me):
        """供确认与审计共用。只选公开身份、状态和变化摘要。"""
        info = {}
        target = None
        device = None
        if fn == 'api_user_create':
            info['账号'] = str(data.get('username') or '')[:64]
            info['角色'] = ROLE_NAMES.get(str(data.get('role') or 'member'), '无效角色')
            info['凭据'] = '设置初始密码'
        elif fn in USER_ROUTES or fn in ('api_admin_password', 'api_admin_totp_setup'):
            target = self.db.user(int(args[0])) if args else me
        elif fn in DEVICE_ROUTES and args:
            device = self.db.device(int(args[0]))
        if fn == 'api_device_create':
            info['设备名'] = str(data.get('name') or '')[:32]
            info['显示名'] = str(data.get('label') or '')[:60]
            info['影响'] = '生成一次性绑定命令'
        if target:
            info['账号'] = f"{target['username']}（#{target['id']}）"
            if fn == 'api_user_update':
                changes = {}
                if 'role' in data:
                    changes['角色'] = [ROLE_NAMES[self.db.effective_role(target)],
                                       ROLE_NAMES.get(str(data['role']), '无效角色')]
                if 'disabled' in data:
                    changes['状态'] = ['停用' if target['disabled'] else '启用', '停用' if data['disabled'] else '启用']
                if 'note' in data:
                    changes['备注'] = '更新'
                if data.get('password') or data.get('reset_totp'):
                    changes['凭据'] = '重置' + '、'.join(label for key, label in
                                          (('password', '密码'), ('reset_totp', '二次验证')) if data.get(key))
                info['变更'] = changes
                if {'role', 'disabled', 'password', 'reset_totp'} & data.keys():
                    info['影响'] = '角色变更、停用或凭据重置会撤销该账号的登录及设备会话'
            elif fn == 'api_user_delete':
                info['名下设备'] = [d['name'] for d in self.db.devices_owned(target['id'])]
                info['影响'] = '删除名下设备的网关登记，撤销会话、分享及该账号发出的访客链接。本机资料保留。'
            elif fn == 'api_user_kick':
                info['影响'] = '撤销登录、设备会话及待使用的进入票据'
            elif fn == 'api_admin_password':
                info['影响'] = '更新密码并撤销其他登录及所有已打开的设备会话'
            elif fn == 'api_admin_totp_setup':
                info['影响'] = '生成二次验证密钥，输入验证器验证码后开启'
        if device:
            did = device['id']
            owner = self.db.user(device['owner_id'])
            info.update({'设备名': device['name'], '设备编号': did,
                         '设备主人': owner['username'] if owner else '无'})
            if fn == 'api_device_update':
                changes = {}
                if 'label' in data:
                    changes['显示名'] = [device['label'], str(data['label'])[:60]]
                if 'disabled' in data:
                    changes['状态'] = ['停用' if device['disabled'] else '启用',
                                       '停用' if data['disabled'] else '启用']
                info['变更'] = changes
                if data.get('disabled'):
                    info['影响'] = '断开连接器，撤销设备会话与进入票据'
            elif fn in ('api_share_set', 'api_share_delete'):
                recipient = (self.db.user_by_name(str(data.get('username') or '')) if fn == 'api_share_set'
                             else self.db.user(data.get('user_id')) if type(data.get('user_id')) is int else None)
                if recipient:
                    grant = self.db.one('SELECT perm FROM grants WHERE user_id=? AND device_id=?',
                                        (recipient['id'], did))
                    info['接收账号'] = f"{recipient['username']}（#{recipient['id']}）"
                    info['分享权限'] = [PERM_NAMES.get(grant['perm'], '无') if grant else '无',
                                        PERM_NAMES.get(str(data.get('perm') or 'read'), '无效权限')
                                        if fn == 'api_share_set' else '无']
                    if recipient['guest_link_id']:
                        link = self.db.guest_link(recipient['guest_link_id'])
                        if link:
                            info['访客限制'] = {'链接编号': link['id'], '到期时间': link['expires'],
                                               '权限上限': PERM_NAMES.get(link['perm'], '无')}
                info['影响'] = '权限变更后，此账号需重新打开该设备'
            elif fn == 'api_device_code':
                info['影响'] = '旧绑定命令作废。新命令被使用时，旧连接器及设备会话失效。'
            elif fn == 'api_device_unlink':
                info['影响'] = '保留设备登记、主人、分享和本机资料，撤销旧连接器密钥、绑定命令及在线会话。'
            elif fn in ('api_device_transfer', 'api_device_delete'):
                info['现有分享'] = [f"{g['username']}（{PERM_NAMES.get(g['perm'], '无')}）"
                                   for g in self.db.shares(did)]
                info['受影响的访客链接'] = [link['id'] for link in self.db.guest_links()
                                          if not link['revoked'] and did in self.db.link_devices(link)]
                info['影响'] = '断开连接器并撤销设备会话、旧绑定命令及该设备的访客链接访问。本机资料保留。'
                if fn == 'api_device_transfer':
                    recipient = self.db.user_by_name(str(data.get('username') or ''))
                    info['新主人'] = recipient['username'] if recipient else '账号不存在'
                    info['旧主人'] = '撤销所有权及分享权限'
                    info['其他分享'] = '保留正式分享' if data.get('keep_shares') is True else '全部撤销'
                    info['重新连接'] = '转移后由新主人或超级管理员生成绑定命令'
        if fn == 'api_link_create':
            ids = data.get('devices')
            if isinstance(ids, list):
                info['设备'] = [d['name'] for i in ids if type(i) in (int, str) and str(i).isdigit()
                              and len(str(i)) <= 18 and (d := self.db.device(int(i)))]
            info['权限'] = PERM_NAMES.get(str(data.get('perm') or 'read'), '无效权限')
            for key, title, default in (('ttl_hours', '有效小时', 24), ('max_uses', '使用次数', 1)):
                value = data.get(key) or default
                info[title] = str(value)[:32]
            info['影响'] = '创建限时访客授权，到期或撤销后失效'
        if fn == 'api_link_revoke':
            link = self.db.guest_link(int(args[0]))
            if link:
                info['访客链接编号'] = link['id']
                info['状态'] = ['已撤销' if link['revoked'] else '有效', '已撤销']
                info['影响'] = '该链接下访客的全部登录及设备会话立即失效'
        return info

    async def _verify(self, req, me, data):
        key = 'confirm:' + str(me['id'])
        window = float(self.g.cfg.login_window_minutes) * 60
        if self.db.failures(key, window)['n'] >= int(self.g.cfg.login_max_user_failures):
            return None, 'rate_limited'
        pending = self.db.record_failure(key)
        password = data.get('password')
        ok = isinstance(password, str) and 0 < len(password) <= 256 and await asyncio.to_thread(
            sec.verify_password, password, me['pw_hash'])
        return pending, 'ok' if ok else 'invalid_credentials'

    def _verify_current(self, req, session, me, data, result, *, allow_restricted=False):
        current, user = self.g.main_session(req)
        if (not current or current['id_hash'] != session['id_hash'] or not user
                or user['pw_hash'] != me['pw_hash'] or user['totp_secret'] != me['totp_secret']
                or user['totp_enabled'] != me['totp_enabled'] or (self.g.must_totp(user) and not allow_restricted)):
            return 'session_changed'
        if result == 'ok' and user['totp_enabled']:
            code = data.get('totp')
            if not isinstance(code, str) or len(code) != 6 or not self.db.totp_check(user, code):
                return 'invalid_credentials'
        return result

    async def deployment_proof(self, req):
        session, user = self.g.require(req, admin=True)
        if self.db.superadmin_id() is not None:
            return json_response({'error': '已经绑定超级管理员', 'code': 'already_bound'}, 409, NO_STORE)
        data = req.json()
        pending, result = await self._verify(req, user, data)
        with self.db.write_transaction():
            if self.db.superadmin_id() is not None:
                return json_response({'error': '已经绑定超级管理员', 'code': 'already_bound'}, 409, NO_STORE)
            result = self._verify_current(req, session, user, data, result)
            latest = self.db.user(user['id'])
            if result != 'ok' or not latest or latest['role'] != 'admin' or latest['guest_link_id']:
                self.db.audit('superadmin_proof', user=user['username'], ip=req.client_ip, status=403)
                return json_response({'error': '请重新验证管理员身份', 'code': result}, 403, NO_STORE)
            self.db.forget_failures(pending)
            proof, identity = self.db.deployment_proof(user, session['id_hash'])
            self.db.audit('superadmin_proof', user=user['username'], ip=req.client_ip, status=200)
        return json_response({'proof': proof, 'identity': identity, 'username': user['username'], 'expires_in': 300},
                             headers=NO_STORE)

    def _run(self, fn, req, args):
        """同步执行业务；失败回滚业务，确认消费与审计继续提交。"""
        self.db.x('SAVEPOINT gateway_admin_change')
        try:
            response = fn(req, *args)
        except (StoreError, HTTPError, sqlite3.IntegrityError, ValueError, TypeError, OverflowError) as exc:
            message = str(exc) if isinstance(exc, (StoreError, HTTPError)) else '管理操作参数无效或状态已变更'
            response = json_response({'error': message, 'code': 'action_rejected'}, getattr(exc, 'status', 400))
        if response.status >= 400:
            self.db.x('ROLLBACK TO gateway_admin_change')
            req.gateway_device_drops.clear()
        self.db.x('RELEASE gateway_admin_change')
        return response

    async def dispatch(self, fn, req, args):
        name = fn.__name__
        action = ACTIONS[name]
        session, me = self.g.require(req, allow_restricted=name == 'api_admin_totp_setup')
        req.gateway_device_drops = set()
        if name in USER_ROUTES and me['role'] != 'admin':
            return self._reject(req, me, action, 'admin_required', '只有管理员可以操作', 403,
                                {'目标编号': int(args[0])} if args else None)
        if not self.db.is_superadmin(me):
            if name in SUPER_ONLY or (name in USER_ROUTES and args and int(args[0]) == self.db.superadmin_id()):
                return self._reject(req, me, action, 'superadmin_required', '此操作仅限超级管理员', 403,
                                    {'目标编号': int(args[0])} if args else None)
            with self.db.write_transaction():
                current, latest = self.g.require(req, admin=name in USER_ROUTES)
                # CLI 可以在不同进程绑定；进入事务后重新核对，防止绑定与普通管理请求交错。
                if ((name in USER_ROUTES and args and int(args[0]) == self.db.superadmin_id())
                        or current['id_hash'] != session['id_hash'] or self.db.is_superadmin(latest)):
                    return self._reject(req, me, action, 'confirmation_required', '权限已变更，请重新登录', 403)
                response = self._run(fn, req, args)
        else:
            response = await self._confirmed(fn, req, args, session, me, action)
        if req.gateway_device_drops:
            await self.g.drop_managed_devices(req.gateway_device_drops)
        return response

    async def _confirmed(self, fn, req, args, session, me, action):
        phase = req.h.get(HEADER)
        route = req.method + ' ' + req.path
        if phase not in ('prepare', 'apply', 'cancel'):
            return self._reject(req, me, action, 'confirmation_required', '请先核对变更并重新验证身份', 428,
                                {'目标编号': int(args[0])} if args else None)
        if req.query_string:
            return self._reject(req, me, action, 'invalid_confirmation', '确认操作不能带查询参数', 400)
        data = req.json()
        changes = data if phase == 'prepare' else data.get('changes')
        if phase != 'cancel' and not isinstance(changes, dict):
            return self._reject(req, me, action, 'invalid_confirmation', '确认参数无效', 400)
        encoded = json.dumps(changes, sort_keys=True, ensure_ascii=True).encode()
        digest = hmac.digest(self.confirmation_key, encoded, 'sha256').hex()
        if phase == 'prepare':
            with self.db.write_transaction():
                current, user = self.g.main_session(req)
                if not current or current['id_hash'] != session['id_hash'] or not self.db.is_superadmin(user):
                    return self._reject(req, me, action, 'session_changed', '账号权限已变更，请重新登录', 403)
                detail = self._detail(fn.__name__, args, changes, me)
                token = sec.new_token()
                # 每个会话只保留最近的确认单，减少陈旧确认和持久化占用。
                self.db.x('DELETE FROM gateway_admin_confirmation WHERE session_hash=?', (session['id_hash'],))
                self.db.x('INSERT INTO gateway_admin_confirmation VALUES (?,?,?,?,?,?,?)',
                          (sec.token_hash(token), session['id_hash'], route, digest, self.db.policy_version(),
                           self.g.clock() + 120, json.dumps(detail, ensure_ascii=False)))
            return json_response({'confirmation': token, 'action': LABELS[action], 'actor': me['username'],
                                  'detail': detail, 'need_totp': bool(me['totp_enabled']), 'expires_in': 120},
                                 headers=NO_STORE)
        token = data.get('confirmation')
        key = sec.token_hash(token) if isinstance(token, str) and len(token) <= 128 else ''
        row = self.db.one('SELECT * FROM gateway_admin_confirmation WHERE hash=? AND session_hash=? AND action=?',
                          (key, session['id_hash'], route))
        detail = json.loads(row['detail']) if row else None
        if not row or row['expires'] <= self.g.clock():
            return self._reject(req, me, action, 'confirmation_invalid', '确认已失效，请重新发起', 409, detail)
        pending, result = await self._verify(req, me, data) if phase == 'apply' else (None, '')
        with self.db.write_transaction():
            used = self.db.x('DELETE FROM gateway_admin_confirmation WHERE hash=?', (key,)).rowcount
            if not used or row['expires'] <= self.g.clock():
                return self._reject(req, me, action, 'confirmation_invalid', '确认已失效，请重新发起', 409, detail)
            if phase == 'cancel':
                self._log(req, me, action, '取消', 200, detail=detail)
                return json_response({'ok': True}, headers=NO_STORE)
            if row['version'] != self.db.policy_version() or not hmac.compare_digest(row['digest'], digest):
                self._log(req, me, action, '拒绝', 409, '对象或参数已变更', detail)
                if pending:
                    self.db.forget_failures(pending)
                return json_response({'error': '对象或参数已变更，请重新核对', 'code': 'confirmation_conflict'}, 409, NO_STORE)
            result = self._verify_current(req, session, me, data, result, allow_restricted=action == 'totp_setup')
            if result != 'ok' or not self.db.is_superadmin(self.db.user(me['id'])):
                code = result if result != 'ok' else 'session_changed'
                return self._reject(req, me, action, code, '身份验证失败或尝试次数过多，请重新确认', 403, detail)
            self.db.forget_failures(pending)
            req.body = json.dumps(changes).encode()
            response = self._run(fn, req, args)
            response.headers.extend(NO_STORE)
            error = json.loads(response.body).get('error', '变更未提交') if response.status >= 400 else ''
            self._log(req, me, action, '成功' if response.status < 400 else '拒绝', response.status, error, detail)
            return response
