"""网关命令行（服务器上用）。

  python3 -m gateway serve --config /etc/mashu-gateway/gateway.json
  python3 -m gateway init-admin <用户名> --config …        # 首次部署：建管理员（交互输入密码），打印 TOTP 密钥
  python3 -m gateway device-add <设备名> [--label …] [--owner 用户名] --config …   # 不开网页也能加设备，打印设备码
  python3 -m gateway device-code <设备名> --config …        # 重新生成设备码
  python3 -m gateway users --config …                       # 列账号
  python3 -m gateway passwd <用户名> --config …             # 重置密码（同时踢下线）
  python3 -m gateway reset-totp <用户名> --config …         # 重置二次验证（管理员下次登录需重新绑定）
"""
import argparse
import asyncio
import getpass
import json
import stat
import os
import signal
import sys

from . import config as cfgmod, security as sec
from .app import Gateway
from .httpd import Server
from .store import Store, StoreError

STOP_GRACE = 3        # 收到 SIGTERM 后给在途普通请求的收尾秒数；隧道、SSE、空闲连接立刻断（整体 <5 秒退出）


def _password(args, prompt='密码'):
    pw = os.environ.get('MASHU_GW_PASSWORD') if getattr(args, 'password_env', False) else None
    if pw:
        return pw
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip('\n')
    a = getpass.getpass(f'{prompt}：')
    b = getpass.getpass('再输一次：')
    if a != b:
        sys.exit('两次不一致')
    return a


def build_gateway(cfg, store=None):
    feature = cfg.get('mashu_orca')
    if feature is None or (isinstance(feature, dict) and feature.get('enabled') is False):
        return Gateway(cfg, store=store)
    from mashu_orca.production import PortGateway
    return PortGateway(cfg, store=store)


def production_overlay(cfg, path):
    """The service reads one root-owned feature file without rewriting the main configuration."""
    if path != '/etc/mashu-gateway/gateway.json':
        return
    try:
        fd = os.open('/etc/mashu-gateway/mashu_orca.json', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(fd)
        if (cfg.get('mashu_orca') is not None or st.st_uid or not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1 or st.st_mode & 0o022 or st.st_size > 4096):
            raise PermissionError('invalid mashu_orca overlay')
        cfg['mashu_orca'] = json.load(f)


async def serve(cfg):
    gw = build_gateway(cfg)
    srv = await Server(gw, cfg.listen_host, int(cfg.listen_port)).start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(s, stop.set)
        except NotImplementedError:
            pass
    # 先装好信号处理再报「监听」：外部（systemd、测试）以这行为就绪信号，之后的 SIGTERM 都走优雅退出
    print(f'mashu-gateway 监听 {cfg.listen_host}:{srv.port}，主站 {cfg.main_origin}', flush=True)
    await stop.wait()
    print('mashu-gateway 收到停止信号，断开隧道和长连接后退出', flush=True)
    await srv.close(grace=STOP_GRACE, on_close=gw.hub.close_all)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m gateway', description='麻薯远程网关')
    ap.add_argument('--config', default=os.environ.get('MASHU_GW_CONFIG'))
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('serve')
    p = sub.add_parser('init-admin')
    p.add_argument('username')
    p.add_argument('--password-env', action='store_true', help='从环境变量 MASHU_GW_PASSWORD 读密码')
    p.add_argument('--no-totp', action='store_true', help='不在这里发 TOTP 密钥，首次网页登录时自己扫码开启')
    p = sub.add_parser('device-add')
    p.add_argument('name')
    p.add_argument('--label', default='')
    p.add_argument('--owner', default=None, help='设备主人的用户名（默认第一个管理员）')
    p = sub.add_parser('device-code')
    p.add_argument('name')
    sub.add_parser('users')
    p = sub.add_parser('passwd')
    p.add_argument('username')
    p.add_argument('--password-env', action='store_true')
    p = sub.add_parser('reset-totp')
    p.add_argument('username')
    p = sub.add_parser('superadmin-bind', help='用本人网关会话生成的核对码绑定唯一超级管理员')
    p.add_argument('identity', help='本人在网页核对所得的不可复用账号标识')
    p = sub.add_parser('superadmin-revoke', help='撤销绑定并注销该账号的全部会话')
    p.add_argument('identity')
    args = ap.parse_args(argv)
    cfg = cfgmod.load(args.config)
    if args.cmd == 'serve':
        production_overlay(cfg, args.config)
        asyncio.run(serve(cfg))
        return 0
    store = Store(cfg.db_path)
    gw_cmd = f'--gateway {cfg.main_origin}'
    try:
        if args.cmd == 'init-admin':
            if store.admin_count():
                sys.exit('已经有管理员了；要加账号请登录网页，忘记密码用 passwd')
            u = store.create_user(args.username, _password(args), 'admin', note='init-admin')
            if args.no_totp:
                print(f'已创建管理员 {u["username"]}。第一次登录 {cfg.main_origin} 时会要求在网页上扫码开启二次验证。')
                return 0
            secret = sec.new_totp_secret()
            store.totp_force(u['id'], secret)
            print(f'已创建管理员 {u["username"]}。')
            print('二次验证（TOTP）已开启，在验证器 App 里「手动输入密钥」：')
            print(f'  {" ".join(secret[i:i + 4] for i in range(0, len(secret), 4))}')
            print(f'  或 otpauth 链接：{sec.totp_uri(secret, u["username"] + "@" + cfg.base_domain)}')
            print(f'然后打开 {cfg.main_origin} 登录。')
        elif args.cmd == 'device-add':
            owner = store.user_by_name(args.owner) if args.owner else store.one(
                "SELECT * FROM users WHERE role='admin' ORDER BY id LIMIT 1")
            if not owner:
                sys.exit('没有这个主人账号（先 init-admin）')
            d = store.create_device(args.name, args.label, owner_id=owner['id'],
                                    max_slots=cfg.device_port_max if cfg.port_mode else None)
            code = store.new_device_code(d['id'])
            print(f'设备 {d["name"]} → {cfg.device_origin(d)}')
            print(f'在那台 Mac 的麻薯目录执行（1 小时内有效）：\n  bin/mashu-remote register {code} {gw_cmd} && bin/mashu-remote install')
        elif args.cmd == 'device-code':
            d = store.device_by_name(args.name)
            if not d:
                sys.exit('没有这台设备')
            code = store.new_device_code(d['id'])
            print(f'  bin/mashu-remote register {code} {gw_cmd} && bin/mashu-remote install')
        elif args.cmd == 'users':
            for u in store.users():
                role = store.effective_role(u)
                print(f'{u["id"]:>4}  {u["username"]:<20} {role:<10} totp={u["totp_enabled"]} disabled={u["disabled"]}')
        elif args.cmd == 'passwd':
            u = store.user_by_name(args.username)
            if not u:
                sys.exit('没有这个用户')
            if store.is_superadmin(u):
                sys.exit('超级管理员受保护，请先按恢复流程撤销绑定')
            password = _password(args, '新密码')
            with store.write_transaction():
                latest = store.user_by_name(args.username)
                if not latest or latest['pw_hash'] != u['pw_hash'] or store.is_superadmin(latest):
                    raise StoreError('账号或权限已变更，请重新核对')
                store.set_password(latest['id'], password)
                store.kill_user_sessions(latest['id'])
            print('已重置，旧登录已全部失效')
        elif args.cmd == 'reset-totp':
            u = store.user_by_name(args.username)
            if not u:
                sys.exit('没有这个用户')
            with store.write_transaction():
                u = store.user_by_name(args.username)
                if not u or store.is_superadmin(u):
                    raise StoreError('账号不存在或超级管理员受保护，请核对恢复流程')
                store.totp_disable(u['id'])
                store.kill_user_sessions(u['id'])
            print('已重置二次验证；管理员下次登录后需要重新绑定')
        elif args.cmd == 'superadmin-bind':
            proof = getpass.getpass('本人会话生成的核对码：') if sys.stdin.isatty() else sys.stdin.readline().strip()
            name = store.bind_superadmin(args.identity, proof, float(cfg.session_idle_hours) * 3600)
            print(f'已绑定 {name}，请本人重新登录网关')
        elif args.cmd == 'superadmin-revoke':
            name = store.revoke_superadmin(args.identity)
            print(f'已撤销 {name} 的超级管理员权限及全部登录')
    except StoreError as exc:
        sys.exit(str(exc))
    return 0


if __name__ == '__main__':
    sys.exit(main())
