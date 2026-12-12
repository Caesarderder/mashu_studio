"""密码哈希、TOTP、随机令牌。只用标准库。

密码用 scrypt（hashlib 自带，抗 GPU / 内存困难）；方案原写 argon2，但服务器部署要额外装包，这里换成同类的 scrypt。
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
MIN_PASSWORD = 1      # 用户 12-04 要求不设位数下限，只要求非空


def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}'


def verify_password(password, stored):
    try:
        algo, n, r, p, salt, want = (stored or '').split('$')
        if algo != 'scrypt':
            return False
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(want) // 2)
        return hmac.compare_digest(dk.hex(), want)
    except (ValueError, TypeError):
        return False


# 用户不存在时也跑一次哈希，避免靠响应时间猜用户名
_DUMMY = None


def burn_password_check(password):
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password('dummy-password-for-timing')
    verify_password(password, _DUMMY)


def password_problem(password):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        return '密码不能为空'
    if len(password) > 256:
        return '密码太长'
    return ''


def new_token(nbytes=32):
    return secrets.token_urlsafe(nbytes)


def token_hash(token):
    return hashlib.sha256((token or '').encode()).hexdigest()


# ---- TOTP（RFC 6238，SHA1，6 位，30 秒）----

def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')


def _b32(secret):
    s = secret.strip().replace(' ', '').upper()
    return base64.b32decode(s + '=' * (-len(s) % 8))


def hotp(secret, counter, digits=6):
    mac = hmac.new(_b32(secret), struct.pack('!Q', counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack('!I', mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def totp(secret, at=None, step=30, digits=6):
    return hotp(secret, int((time.time() if at is None else at) // step), digits)


def totp_verify(secret, code, at=None, window=1, step=30, last_counter=None):
    """校验 TOTP，允许前后 window 个时间片。返回命中的计数器（防重放用），不对返回 None。
    last_counter：上次成功用过的计数器，≤ 它的码不再接受。"""
    code = (code or '').strip().replace(' ', '')
    if not code.isdigit() or not secret:
        return None
    now = int((time.time() if at is None else at) // step)
    for c in range(now - window, now + window + 1):
        if last_counter is not None and c <= last_counter:
            continue
        if hmac.compare_digest(hotp(secret, c, len(code)), code):
            return c
    return None


def totp_uri(secret, account, issuer='Mashu'):
    return (f'otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}'
            f'&algorithm=SHA1&digits=6&period=30')


# ---- 设备身份：Ed25519（RFC 8032，纯 Python，只用标准库）----
# 设备注册 / 首次连接时登记公钥；之后每次建隧道都要用私钥回答网关的一次性挑战（#50）。
# 私钥只在设备本机（~/.mashu-remote/device_key.json，0600），网关只存公钥。

_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _padd(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _pmul(s, pt):
    acc = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            acc = _padd(acc, pt)
        pt = _padd(pt, pt)
        s >>= 1
    return acc


def _peq(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _recover_x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _compress(pt):
    zi = pow(pt[2], _P - 2, _P)
    x, y = pt[0] * zi % _P, pt[1] * zi % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, 'little')


def _decompress(s):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, 'little')
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


def _h(data):
    return int.from_bytes(hashlib.sha512(data).digest(), 'little') % _Q


def _expand(seed):
    if len(seed) != 32:
        raise ValueError('Ed25519 私钥种子必须 32 字节')
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], 'little')
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def ed25519_new_seed():
    return secrets.token_bytes(32)


def ed25519_public(seed):
    a, _ = _expand(seed)
    return _compress(_pmul(a, _G))


def ed25519_sign(seed, msg):
    a, prefix = _expand(seed)
    pub = _compress(_pmul(a, _G))
    r = _h(prefix + msg)
    rs = _compress(_pmul(r, _G))
    s = (r + _h(rs + pub + msg) * a) % _Q
    return rs + int.to_bytes(s, 32, 'little')


_IDENTITY = (0, 1, 1, 0)


def _small_order(pt):
    """8·P 是单位元：P 落在 8 阶小子群里（含单位元本身）。这种公钥配 R=单位元、S=0 的签名能对任意内容验过。"""
    return _peq(_pmul(8, pt), _IDENTITY)


def ed25519_pub_ok(pub):
    """能当设备公钥：32 字节、能解成曲线上的点、不是小阶点（#50 安全审查第 4 条）。"""
    try:
        if len(pub) != 32:
            return False
        A = _decompress(pub)
        return A is not None and not _small_order(A)
    except (TypeError, ValueError):
        return False


def ed25519_verify(pub, msg, sig):
    """验签；任何格式问题都返回 False，不抛异常。小阶公钥一律不认。"""
    try:
        if len(pub) != 32 or len(sig) != 64:
            return False
        A = _decompress(pub)
        R = _decompress(sig[:32])
        if A is None or R is None or _small_order(A):
            return False
        s = int.from_bytes(sig[32:], 'little')
        if s >= _Q:
            return False
        k = _h(sig[:32] + pub + msg)
        return _peq(_pmul(s, _G), _padd(R, _pmul(k, A)))
    except (TypeError, ValueError):
        return False


DEVICE_AUTH_TAG = 'mashu-device-auth/v1'


def device_auth_message(gateway, account, device, nonce):
    """隧道挑战要签的内容：绑定网关地址、账号、设备名和一次性随机数（防止把签名拿到别的网关 / 别的设备重放）。"""
    return '\n'.join([DEVICE_AUTH_TAG, str(gateway), str(account), str(device), str(nonce)]).encode()


def body_hash(text):
    """审计只存正文哈希。"""
    return hashlib.sha256((text or '').encode()).hexdigest()
