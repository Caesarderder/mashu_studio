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
    'session_idle_hours': 12,                 # 这么久没动静就要重登
    'session_max_days': 7,                    # 最长有效期
    'login_window_minutes': 15,
    'login_max_user_failures': 5,             # 同一用户名窗口内失败次数上限 → 临时锁定
    'login_max_ip_failures': 20,              # 同一 IP 窗口内失败次数上限
    'device_timeout': 60,                     # 设备这么多秒没任何帧就判离线
    'max_body_mb': 50,                        # 上传类接口的请求体上限
    'max_api_body_mb': 4,                     # 其他接口的请求体上限
    'upload_paths': ['/api/upload', '/api/notes/asset'],
    'trusted_proxies': ['127.0.0.1', '::1'],  # 只有这些来源的 X-Forwarded-For 才认
    'audit_reads': False,                     # 是否审计设备的 GET 请求（默认只记写操作）
    'deny_paths': ['/api/reveal'],            # 远程一律拒绝（在本机打开访达）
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

    def device_origin(self, name):
        return f"{self['public_scheme']}://{name}.{self['base_domain']}{self.public_suffix}"


def load(path=None, **overrides):
    cfg = dict(DEFAULTS)
    if path:
        cfg.update(json.loads(Path(path).read_text()))
    cfg.update({k: v for k, v in overrides.items() if v is not None})
    cfg['base_domain'] = cfg['base_domain'].strip().lower().rstrip('.')
    return Config(cfg)
