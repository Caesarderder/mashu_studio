"""网关配置：JSON 文件 + 默认值。配置里不放任何密钥（密钥都在数据库里，且只存哈希）。"""
import json
from pathlib import Path

DEFAULTS = {
    'base_domain': 'mashu.geekcaesar.com',   # 主站域名；设备子域名 = <设备名>.<base_domain>
    'public_scheme': 'https',
    'public_port': None,                      # 对外端口不是 443 时填（例如 8443），生成链接时带上
    'listen_host': '127.0.0.1',               # 只给 Caddy 连
    'listen_port': 8780,
    'db_path': '/var/lib/mashu-gateway/gateway.db',
    'cookie_secure': True,                    # 本机测试（http）时设 false
    'preview_enabled': False,                 # #74 仅端口模式 HTTPS 可显式启用
    'session_idle_hours': 12,                 # 这么久没动静就要重登
    'session_max_days': 7,                    # 最长有效期
    'login_window_minutes': 15,
    'login_max_user_failures': 5,             # 同一用户名窗口内失败次数上限 → 临时锁定
    'login_max_ip_failures': 20,              # 同一 IP 窗口内失败次数上限
    'allow_register': True,                   # 主站是否开放自助注册（注册的账号只是访客）
    'register_window_minutes': 60,
    'register_max_per_ip': 5,                 # 同一 IP 窗口内最多成功注册几个账号
    'register_max_fail_per_ip': 30,           # 同一 IP 窗口内注册失败（重名、弱密码）次数上限
    'totp_required_roles': ['admin', 'member'],  # 哪些身份必须开二次验证：管理员和开发者；访客永远不用
    'device_timeout': 60,                     # 设备这么多秒没任何帧就判离线
    'max_body_mb': 50,                        # 上传类接口的请求体上限
    'max_api_body_mb': 4,                     # 其他接口的请求体上限
    'upload_paths': ['/api/upload', '/api/notes/asset'],
    'trusted_proxies': ['127.0.0.1', '::1'],  # 只有这些来源的 X-Forwarded-For 才认
    'audit_reads': False,                     # 是否审计设备的 GET 请求（默认只记写操作）
    'deny_paths': ['/api/reveal'],            # 远程一律拒绝（在本机打开访达）
    # 分流方式：host = 每台设备一个子域名（默认）；port = 没有域名时用公网 IP，
    # 主站在 public_port，设备依次占 device_port_base 起的端口（最多 device_port_max 台）
    'route_by': 'host',
    'device_port_base': None,
    'device_port_max': 16,
}


class Config(dict):
    __getattr__ = dict.get

    @property
    def public_suffix(self):
        port = self.get('public_port')
        default = 443 if self['public_scheme'] == 'https' else 80
        return f':{port}' if port and int(port) != default else ''

    @property
    def main_origin(self):
        return f"{self['public_scheme']}://{self['base_domain']}{self.public_suffix}"

    @property
    def port_mode(self):
        return self.get('route_by') == 'port'

    def device_port(self, slot):
        return int(self['device_port_base']) + int(slot)

    def slot_of_port(self, port):
        try:
            slot = int(port) - int(self['device_port_base'])
        except (TypeError, ValueError):
            return None
        return slot if 0 <= slot < int(self['device_port_max']) else None

    def device_origin(self, dev):
        """dev：设备记录（dict）或设备名；端口模式必须传记录（要用它的 slot）。"""
        if self.port_mode:
            return f"{self['public_scheme']}://{self['base_domain']}:{self.device_port(dev['slot'])}"
        name = dev if isinstance(dev, str) else dev['name']
        return f"{self['public_scheme']}://{name}.{self['base_domain']}{self.public_suffix}"


def load(path=None, **overrides):
    cfg = dict(DEFAULTS)
    if path:
        cfg.update(json.loads(Path(path).read_text()))
    cfg.update({k: v for k, v in overrides.items() if v is not None})
    cfg['base_domain'] = cfg['base_domain'].strip().lower().rstrip('.')
    if cfg.get('route_by') == 'port' and not (cfg.get('public_port') and cfg.get('device_port_base')):
        raise ValueError('route_by=port 需要同时设 public_port 和 device_port_base')
    if cfg['preview_enabled'] and (cfg['preview_enabled'] is not True or cfg['route_by'] != 'port'
                                   or cfg['public_scheme'] != 'https' or not cfg['cookie_secure']):
        raise ValueError('试玩要求 HTTPS 端口模式和安全 Cookie')
    return Config(cfg)
