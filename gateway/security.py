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
