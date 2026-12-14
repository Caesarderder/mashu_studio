"""Reauthenticate only the owner of the selected device for a reset attempt."""
import asyncio

from . import security


async def verify_owner(store, user_id, device_id, password, code, *, window=900, user_limit=5, ip_limit=20, ip=''):
    if not isinstance(password, str) or not 0 < len(password) <= 256 or not isinstance(code, str) or not isinstance(ip, str) or not ip:
        return False
    user = store.user(user_id)
    device = store.device(device_id)
    if (not user or not store.user_active(user) or user.get('role') == 'guest' or not device
            or device.get('disabled') or device.get('owner_id') != user_id
            or store.device_perm(user, device) != 'control'):
        return False
    uk, ik = 'reset-u:' + str(user_id), 'reset-ip:' + ip
    if store.failures(uk, window)['n'] >= user_limit or store.failures(ik, window)['n'] >= ip_limit:
        return False
    attempt = store.record_failure(uk, ik)
    loop = asyncio.get_running_loop()
    good = await loop.run_in_executor(None, security.verify_password, password, user.get('pw_hash'))
    if not good:
        return False
    # Credentials and device ownership may change while scrypt is running.
    fresh = store.user(user_id)
    current_device = store.device(device_id)
    if (not fresh or not store.user_active(fresh) or fresh.get('role') == 'guest'
            or fresh.get('pw_hash') != user.get('pw_hash') or fresh.get('role') != user.get('role')
            or fresh.get('totp_enabled') != user.get('totp_enabled') or not current_device
            or current_device.get('disabled') or current_device.get('owner_id') != user_id
            or store.device_perm(fresh, current_device) != 'control'):
        return False
    if fresh.get('totp_enabled') and not store.totp_check(fresh, code):
        return False
    store.forget_failures(attempt)
    store.clear_failures(uk)
    return True
