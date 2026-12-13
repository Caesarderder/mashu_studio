"""bin/mashu-remote：设备侧注册、安装为 launchd 守护、卸载、状态、前台运行。

  bin/mashu-remote register <设备码> [--gateway https://mashu.geekcaesar.com]
  bin/mashu-remote install [--target 127.0.0.1:8770]
  bin/mashu-remote status [--json]
  bin/mashu-remote uninstall [--forget]
  bin/mashu-remote run                 # launchd 调用的就是这个；手动调试也可以前台跑

设备密钥存在 ~/.mashu-remote/device.json（权限 0600），只在本机和网关之间用。
"""
import argparse
import asyncio
import json
import os
import plistlib
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import client, mailbox, preview

DEFAULT_GATEWAY = 'https://mashu.geekcaesar.com'
LABEL = 'com.mashu.remote-connector'
REPO = Path(__file__).resolve().parent.parent


def home():
    return Path(os.environ.get('MASHU_REMOTE_HOME') or Path.home() / '.mashu-remote')


def agents_dir():
    return Path(os.environ.get('MASHU_REMOTE_LAUNCH_AGENTS') or Path.home() / 'Library' / 'LaunchAgents')


def plist_path():
    return agents_dir() / f'{LABEL}.plist'


def launchctl(*args):
    exe = os.environ.get('MASHU_REMOTE_LAUNCHCTL') or 'launchctl'
    return subprocess.run([exe, *args], capture_output=True, text=True)


def load_device():
    f = home() / 'device.json'
    if not f.exists():
        return None
    return json.loads(f.read_text())


def save_device(data):
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    os.chmod(h, 0o700)
    f = h / 'device.json'
    tmp = h / 'device.json.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, f)
    os.chmod(f, 0o600)
    return f


def out(args, data, text):
    if getattr(args, 'json', False):
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(text)


def cmd_register(args):
    gw = (args.gateway or DEFAULT_GATEWAY).rstrip('/')
    seed = mailbox.load_or_create_key(home())      # #50 设备签名密钥：私钥只在本机，注册时把公钥登记到网关
    req = urllib.request.Request(gw + '/device/register', data=json.dumps({'code': args.code,
                                                                           'pubkey': mailbox.public_hex(seed)}).encode(),
                                 headers={'Content-Type': 'application/json', 'User-Agent': client.VERSION}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=20, context=client.ssl_context(args.cafile)
                                    if gw.startswith('https') else None) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as exc:
        try:
            msg = json.loads(exc.read()).get('error')
        except Exception:
            msg = ''
        sys.exit(f'注册失败（HTTP {exc.code}）：{msg or exc.reason}')
    except (urllib.error.URLError, OSError) as exc:
        sys.exit(f'连不上网关 {gw}：{exc}')
    old = load_device() or {}
    # gateway 用实际连通的地址（网关自报的 main_origin 可能和实际入口不一致）
    dev = {'gateway': gw, 'device': data['device'], 'key': data['key'], 'url': data.get('url', ''),
           'target': args.target or old.get('target') or '127.0.0.1:8770', 'registered_at': time.time()}
    if data.get('gateway'):
        dev['gateway_origin'] = data['gateway']      # 网关自报地址：connector 签挑战前核对（#50）
    if args.cafile:
        dev['cafile'] = args.cafile
    f = save_device(dev)
    out(args, {'ok': True, 'device': dev['device'], 'url': dev['url'], 'file': str(f)},
        f'已注册为设备 {dev["device"]}，访问地址 {dev["url"]}\n密钥已存到 {f}（0600）。\n'
        f'下一步：bin/mashu-remote install（开机自动连网关）')
    if plist_path().exists():
        # 已安装过：重启守护让新密钥生效
        _reload()


def plist_data():
    h = home()
    return {
        'Label': LABEL,
        'ProgramArguments': [sys.executable, str(REPO / 'bin' / 'mashu-remote'), 'run'],
        'EnvironmentVariables': {'MASHU_REMOTE_HOME': str(h), 'PYTHONUNBUFFERED': '1'},
        'WorkingDirectory': str(REPO),
        'RunAtLoad': True,
        'KeepAlive': True,
        'ThrottleInterval': 10,
        'ProcessType': 'Background',
        'StandardOutPath': str(h / 'connector.log'),
        'StandardErrorPath': str(h / 'connector.log'),
    }


def _domain():
    return f'gui/{os.getuid()}'


def _reload():
    p = plist_path()
    launchctl('bootout', f'{_domain()}/{LABEL}')
    r = launchctl('bootstrap', _domain(), str(p))
    if r.returncode != 0:
        r = launchctl('load', '-w', str(p))
    return r


def cmd_install(args):
    dev = load_device()
    if not dev:
        sys.exit('还没注册：先执行 bin/mashu-remote register <设备码>')
    if args.target:
        dev['target'] = args.target
        save_device(dev)
    data = plist_data()
    p = plist_path()
    if args.dry_run:
        sys.stdout.write(plistlib.dumps(data).decode())
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    home().mkdir(parents=True, exist_ok=True)
    p.write_bytes(plistlib.dumps(data))
    r = _reload()
    ok = r.returncode == 0
    out(args, {'ok': ok, 'plist': str(p), 'launchctl': (r.stdout + r.stderr).strip()},
        (f'已安装：{p}\n守护进程会开机自启、崩溃自动拉起；日志 {home() / "connector.log"}\n'
         f'查看状态：bin/mashu-remote status') if ok else f'plist 已写入 {p}，但 launchctl 失败：{(r.stdout + r.stderr).strip()}')
    if not ok:
        sys.exit(1)


def cmd_uninstall(args):
    p = plist_path()
    launchctl('bootout', f'{_domain()}/{LABEL}')
    if p.exists():
        launchctl('unload', str(p))
        p.unlink()
    removed = []
    if args.forget:
        for name in ('device.json', 'status.json', 'device_key.json', 'devices.json', 'gateway_pin.json'):
            f = home() / name
            if f.exists():
                f.unlink()
                removed.append(str(f))
    out(args, {'ok': True, 'removed': removed}, '已卸载守护进程' + ('，并删除了本机设备密钥' if removed else ''))


def status_data():
    dev = load_device()
    st = {}
    sf = home() / 'status.json'
    if sf.exists():
        try:
            st = json.loads(sf.read_text())
        except ValueError:
            st = {}
    p = plist_path()
    running = None
    if p.exists():
        r = launchctl('print', f'{_domain()}/{LABEL}')
        if r.returncode == 0:
            running = 'state = running' in r.stdout
        else:
            running = False
    return {
        'registered': bool(dev), 'device': (dev or {}).get('device'), 'gateway': (dev or {}).get('gateway'),
        'url': (dev or {}).get('url'), 'target': (dev or {}).get('target'),
        'installed': p.exists(), 'plist': str(p), 'running': running,
        'connected': bool(st.get('connected')) and bool(running), 'since': st.get('since'),
        'last_error': st.get('last_error', ''), 'status_updated': st.get('updated'), 'log': str(home() / 'connector.log'),
        'mail': bool(st.get('mail')) and bool(st.get('connected')) and bool(running), 'mail_note': st.get('mail_note', ''),
        'signing_key': mailbox.key_path(home()).exists(),
    }


def cmd_status(args):
    d = status_data()
    fmt = lambda t: time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t)) if t else '—'
    lines = [f'设备：{d["device"] or "未注册"}' + (f'（{d["url"]}）' if d['url'] else ''),
             f'网关：{d["gateway"] or "—"}   本机麻薯：{d["target"] or "—"}',
             f'守护：{"已安装" if d["installed"] else "未安装"}' + (
                 f'，{"运行中" if d["running"] else "未运行"}' if d['installed'] else ''),
             f'连接：{"已连上（" + fmt(d["since"]) + " 起）" if d["connected"] else "未连接"}' + (
                 f'；最近错误：{d["last_error"]}' if d['last_error'] and not d['connected'] else ''),
             f'跨设备消息：{"可用" if d["mail"] else ("不可用：" + d["mail_note"] if d["mail_note"] else "未连接")}',
             f'日志：{d["log"]}']
    out(args, d, '\n'.join(lines))


def cmd_preview(args):
    dev = load_device()
    if not dev:
        sys.exit('请先注册本机设备')
    try:
        registry = preview.Registry(home(), dev['key'], int(dev.get('target', ':8770').rpartition(':')[2]))
        pid = registry.change(**{k: v for k, v in vars(args).items() if k not in ('cmd', 'json')})
    except ValueError as exc:
        sys.exit(str(exc))
    result = {'id': pid, 'device': dev['device'], 'action': args.action}
    text = '已撤销试玩'
    row = registry.get(pid)
    if row:
        label = row['name'].replace('[', '［').replace(']', '］').replace('`', '｀')
        result.update(expires=row['expires'], markdown=f'[{label}](mashu-preview:{dev["device"]}/{pid})')
        text = f'已登记，发到聊天里即可打开试玩\n{result["markdown"]}'
    out(args, result, text)


def cmd_run(args):
    dev = load_device()
    if not dev:
        sys.exit('还没注册：先执行 bin/mashu-remote register <设备码>')

    def log(msg):
        print(time.strftime('%Y-%m-%d %H:%M:%S ') + msg, flush=True)

    async def main():
        c = client.Connector(dev['gateway'], dev['key'], target=args.target or dev.get('target') or '127.0.0.1:8770',
                             status_file=home() / 'status.json', cafile=dev.get('cafile'), log=log, mail_home=home(),
                             device=dev.get('device'), gateway_origin=dev.get('gateway_origin'))
        loop = asyncio.get_running_loop()
        for s in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(s, lambda: asyncio.ensure_future(c.stop()))
        log(f'[connector] 设备 {dev["device"]} → {dev["gateway"]}，转发到 {c.target_host}:{c.target_port}')
        await c.run_forever()
        c._status(connected=False, last_error='已停止')

    asyncio.run(main())


def main(argv=None):
    ap = argparse.ArgumentParser(prog='mashu-remote', description='把这台 Mac 上的麻薯接到远程网关')
    sub = ap.add_subparsers(dest='cmd', required=True)
    preview.cli(sub)
    p = sub.add_parser('register', help='用设备码注册，换取设备密钥')
    p.add_argument('code')
    p.add_argument('--gateway', default=None, help=f'网关地址，默认 {DEFAULT_GATEWAY}')
    p.add_argument('--target', default=None, help='本机麻薯地址，默认 127.0.0.1:8770')
    p.add_argument('--cafile', default=None, help='自定义根证书（一般不用）')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('install', help='安装 launchd 守护（开机自启、断线重连）')
    p.add_argument('--target', default=None)
    p.add_argument('--dry-run', action='store_true', help='只打印 plist，不写不加载')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('uninstall', help='卸载守护')
    p.add_argument('--forget', action='store_true', help='同时删除本机设备密钥')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('status', help='查看注册、守护和连接状态')
    p.add_argument('--json', action='store_true')
    p = sub.add_parser('run', help='前台运行 connector')
    p.add_argument('--target', default=None)
    args = ap.parse_args(argv)
    {'register': cmd_register, 'install': cmd_install, 'uninstall': cmd_uninstall, 'status': cmd_status,
     'preview': cmd_preview, 'run': cmd_run}[args.cmd](args)
    return 0
