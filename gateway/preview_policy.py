"""试玩专用的窄 HTTP 边界，网关和设备各自执行。"""
import re

ID = re.compile(r'[0-9a-f]{32}')
REQUEST = {'range', 'if-range', 'if-none-match', 'if-modified-since', 'accept'}
RESPONSE = {'content-type', 'content-length', 'content-encoding', 'content-range',
            'accept-ranges', 'etag', 'last-modified'}


def valid_target(path):
    # 只接受 origin-form。禁止浏览器把入口解析成另一个主机或内部控制页。
    return (isinstance(path, str) and len(path) <= 8192 and path.startswith('/')
            and not path.startswith(('//', '/__preview/')) and not re.search(r'[^!-~]|[\\#]', path))


def allowed(headers, names):
    out = []
    for key, value in headers:
        if not isinstance(key, str) or key.lower() not in names or not isinstance(value, str):
            continue
        if re.search(r'[\x00-\x1f\x7f]|[^\x00-\xff]', value):
            continue
        if key.lower() == 'content-length' and not re.fullmatch('[0-9]{1,18}', value):
            continue
        out.append((key, value))
    return out
