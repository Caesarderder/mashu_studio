"""发布尝试及部署回执。独立于 runtime.json，可跨重启读取。"""
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import re
import time
import uuid

try:
    from . import check_result
except ImportError:
    import check_result

CURRENT = ContextVar('release_attempt', default=None)
REQUESTED_AT = ContextVar('release_requested_at', default=None)
COMPONENTS = ('device', 'gateway', 'push')
ACTIVE = {'waiting', 'running', 'verifying'}


def _file(home):
    return Path(home) / 'release-progress.json'


def _read(home):
    return {key: row for key, row in check_result.read(_file(home)).items()
            if isinstance(row, dict) and isinstance(row.get('started'), (int, float))
            and isinstance(row.get('features'), list) and isinstance(row.get('events'), dict)
            and isinstance(row.get('history'), list) and isinstance(row.get('pid'), int)
            and row.get('attempt') == key and isinstance(row.get('sha'), str)}


def _modify(home, fn):
    path = _file(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with check_result.locked(path.with_suffix('.lock')):
            data = _read(home)
            result = fn(data)
            for key in sorted(data, key=lambda k: data[k]['started'], reverse=True)[80:]:
                del data[key]
            check_result.write(path, data)
            return result
    except (OSError, ValueError, KeyError):
        # 记录故障不能改变发布权限或操作结果。
        return None


def begin(home, workspace, sha, features, gateway_required, *, clock=time.time):
    attempt = uuid.uuid4().hex
    now = clock()
    data = dict(attempt=attempt, workspace=str(workspace), sha=sha, features=features or ['mashu'],
                started=now, pid=os.getpid(), events={}, history=[])

    def add(all_attempts):
        all_attempts[attempt] = data
        for phase in COMPONENTS:
            status = 'not_applicable' if phase == 'gateway' and gateway_required is False else 'unverified'
            _event(data, phase, status, now)
        return attempt

    return _modify(home, add)


def _event(record, phase, status, at, *, seconds=None, reason=None):
    previous = record['events'].get(phase) or {}
    event = dict(phase=phase, status=status, at=at)
    if seconds is None and previous.get('status') in ACTIVE and status not in ACTIVE:
        seconds = at - previous['at']
    if seconds is not None:
        event['seconds'] = round(max(0, seconds), 3)
    if reason:
        event['reason'] = reason[:240]
    record['events'][phase] = event
    record['history'] = [*record['history'][-39:], event]


def mark(phase, status, *, seconds=None, reason=None, clock=time.time):
    current = CURRENT.get()
    if not current:
        return
    home, attempt = current

    def update(all_attempts):
        row = all_attempts.get(attempt)
        if row:
            _event(row, phase, status, clock(), seconds=seconds, reason=reason)

    _modify(home, update)


@contextmanager
def phase(name):
    mark(name, 'running')
    try:
        yield
    except BaseException:
        mark(name, 'failed', reason='阶段未通过，详见检查记录')
        raise
    else:
        mark(name, 'completed')


def receipt(home, sha, component, status, *, attempt=None, reason=None, seconds=None, clock=time.time):
    """外部回执只更新其启动时绑定的尝试和完整提交。"""
    if component not in COMPONENTS or not attempt or not re.fullmatch('[0-9a-f]{40,64}', sha or ''):
        return False

    def update(data):
        row = data.get(attempt)
        if not row or row['sha'] != sha:
            return False
        _event(row, component, status, clock(), reason=reason, seconds=seconds)
        return True

    return bool(_modify(home, update))


def deployed_attempt(home, sha):
    meta = check_result.read(Path(home) / 'runtime.json')
    return meta.get('release_attempt') if meta.get('sha') == sha else None


def latest(home, *, alive=None):
    if alive is None:
        def alive(pid):
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False
    by_feature = {}
    records = _read(home).values()
    for row in sorted(records, key=lambda item: item['started'], reverse=True):
        for feature in row['features']:
            if not isinstance(feature, str):
                continue
            if feature in by_feature:
                continue
            events = dict(row['events'])
            if 'total' not in events and not alive(row['pid']):
                events['total'] = dict(phase='total', status='cancelled', reason='发布进程已退出')
            by_feature[feature] = dict(feature=feature, sha=row['sha'], attempt=row['attempt'],
                                       started=row['started'], events=events)
    return list(by_feature.values())[:12]
