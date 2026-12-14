"""Read-only classification and exposure-aware comparisons for structured signals."""
from collections import Counter
from datetime import datetime
import json

DAY = 86400

PROTECTIONS = {
    'blocked-git', 'blocked-poll', 'poll-detected', 'card-human-autostop', 'card-merged',
    'card-unmerged', 'card-quiet', 'release-deferred', 'release-deferred-retry',
    'platform-upgrade-blocked', 'tick-skip-mass-exit',
}
REMINDERS = {'card-quiet-flush', 'human-card-crew-idle', 'platform-upgrade-recovered'}
SESSION_SIGNALS = {'session-end', 'session-recovery-group', 'launch-fail', 'error',
                   'card-stale-blocking', 'human-card-reassigned', 'incident-declared'}
RELEASE_PROTECTIONS = {'pending_release', 'repeat_same_restart', 'quarantined', 'check_failed',
                       'release_deferred', 'origin_diverged', 'invariant_violated', 'permission_denied',
                       'invalid_sha', 'usage_error', 'no_previous_release'}
LABELS = {'protection': '主动拦截', 'reminder': '正常提醒', 'fault': '实际故障',
          'miss': '漏报', 'unknown': '需人工核实'}


def classify(kind, level, detail):
    explicit = detail.get('signal_class')
    if isinstance(explicit, str) and explicit in LABELS:
        return explicit
    if kind == 'release-fail':
        code = detail.get('code')
        if code in RELEASE_PROTECTIONS:
            return 'protection'
        return 'fault' if code == 'health_failed' else 'unknown'
    if kind in PROTECTIONS:
        return 'protection'
    if kind in REMINDERS:
        return 'reminder'
    if kind == 'card-stale-blocking':
        return 'fault' if level == 'warn' and detail.get('blocking_feature') else 'reminder'
    if kind == 'human-card-reassigned':
        return 'reminder' if detail.get('via') == 'stale-remind' else 'unknown'
    if kind == 'incident-declared':
        return 'fault' if detail.get('where') == 'tmux-launch' else 'unknown'
    if kind == 'session-end':
        if detail.get('stop_reason') == 'lost' and detail.get('exit_code') not in (0, 130):
            return 'fault'
        return 'protection'
    if kind in ('session-recovery-group', 'launch-fail') or (kind == 'error' and level == 'error'):
        return 'fault'
    return 'unknown'


def advice(sig):
    name, _, where = sig['query'].partition('@')
    name = name.partition('/')[0].strip()
    if sig['kind'] == 'event':
        if name == 'release-fail' and not where and not sig.get('category'):
            return '发布失败混有门禁拦截。上线后回滚可用 event:release-fail@release-health | 下降'
        if name == 'incident-declared' and not where and not sig.get('category'):
            return '事故声明需要核实实际故障。例：event:error/error@release-health | 下降'
        if name in PROTECTIONS | REMINDERS | {'human-card-reassigned', 'card-stale-blocking'}:
            return '卡片与保护动作需要核对实际漏报或超时。例：event:card-stale-blocking/warn | 下降，统计已阻塞功能的超时'
    if sig['kind'] == 'audit' and name in PROTECTIONS:
        return '此信号记录拦截动作。请改用该动作本应阻止的实际故障'
    if sig['kind'] == 'msg' and any(x in name for x in ('催办', '提醒', '事故', '拦截')):
        return '消息关键词可能命中正常通知。请使用带事件类别的结构化信号'
    if sig['kind'] == 'sql' and "release-fail" in sig['query'] and "health_failed" not in sig['query']:
        return '发布失败需按原因收窄。上线后回滚可筛选 code=health_failed'
    return ''


def compare(conn, sig, times, start, decided, skip, now, *, min_n, project=None):
    name = sig['query'].partition('@')[0].partition('/')[0].strip()
    exposure = sig.get('exposure') or (
        'releases' if name == 'release-fail' else 'sessions'
        if name in SESSION_SIGNALS | PROTECTIONS | REMINDERS else '')
    limit = min(decided - start, now - skip)
    if not exposure:
        return None
    # Each side covers the same duration. The pre-change window stays next to the change.
    b0, a0 = decided - max(0, limit), now - max(0, limit)
    windows = ((b0, decided), (a0, now))
    project = sig.get('project') or project
    if exposure == 'releases' and project not in (None, '', 'mashu'):
        return dict(verdict='看不出', note='没有该项目的发布分母')
    if exposure == 'sessions':
        scope_sql = ' AND film_id=?' if project else ''
        scope = (project,) if project else ()
        table, column = 'cameras', 'started_at'
        select = 'SELECT started_at FROM cameras WHERE started_at IS NOT NULL' + scope_sql
    else:
        scope_sql, scope = ' AND action="release"', ()
        table, column = 'audit', 'ts'
        select = 'SELECT ts FROM audit WHERE action="release"'
    format_time = (lambda t: t) if exposure == 'sessions' else _iso
    first = conn.execute(f'SELECT MIN({column}) FROM {table} WHERE {column} IS NOT NULL' + scope_sql, scope).fetchone()[0]
    event_project = project if project and exposure != 'releases' else None
    event_first = conn.execute('SELECT MIN(ts) FROM events WHERE kind=?'
                               + (' AND film_id=?' if event_project else ''),
                               (name, event_project) if event_project else (name,)).fetchone()[0]
    denominators = [
        conn.execute(f'SELECT COUNT(*) FROM ({select}) WHERE {column}>=? AND {column}<?',
                     (*scope, format_time(lo), format_time(hi))).fetchone()[0]
        for lo, hi in windows]
    # Include releases observed at the exact end in neither interval, as with session starts.
    faults = [sum(lo <= t < hi for t in times) for lo, hi in windows]
    scale = 100 if exposure == 'sessions' else 1
    rates = [round(scale * f / n, 4) if n else None for f, n in zip(faults, denominators)]
    words = '每百会话' if exposure == 'sessions' else '每次发布'
    result = dict(exposure=exposure, exposure_before=denominators[0], exposure_after=denominators[1],
                  exposure_rate_before=rates[0], exposure_rate_after=rates[1], window_before_start=b0,
                  window_before_end=decided, window_after_start=a0, window_after_end=now,
                  window_days=round(max(0, limit) / DAY, 2), window_before_count=faults[0],
                  window_after_count=faults[1], project=project or '')
    values = [f'{f}/{n}（{words} {r:g} 次）' if r is not None else f'{f}/{n}'
              for f, n, r in zip(faults, denominators, rates)]
    result['exposure_text'] = (f'{project or "全局"} · 等长窗口 {result["window_days"]:g} 天 · '
                               f'{_iso(b0)[:10]} {values[0]} → {_iso(a0)[:10]} {values[1]}')
    if limit < DAY / 2:
        verdict, note = '待观察', '可比窗口不足半天'
    elif first is None or first > format_time(b0) or event_first is None or event_first > b0:
        verdict, note = '看不出', '事件与业务量的采集起点无法覆盖可比窗口'
    elif min(denominators) < min_n:
        verdict, note = '看不出', f'可比窗口业务量不足（至少各 {min_n}）'
    else:
        before, after = faults
        # Compare integers to avoid rounding away real changes in large volumes.
        old, new = before * denominators[1], after * denominators[0]
        if before >= min_n and not after:
            verdict, note = '生效', '近期有业务且故障归零'
        elif after == 1 and sig['expect'] in ('降到0', '不再出现'):
            verdict, note = '待观察', '观察到 1 次故障'
        elif not before and not after:
            verdict, note = '看不出', '两个窗口均未记录故障'
        elif new == old:
            verdict, note = '持平', '业务量归一后的故障率持平'
        elif new > old and after >= (2 if sig['expect'] != '下降' else min_n):
            verdict, note = '复发', '业务量归一后的故障率上升'
        elif new < old and before >= min_n:
            if sig['expect'] == '下降':
                verdict, note = '生效', '业务量归一后的故障率下降'
            else:
                verdict, note = '待观察', '故障率下降，仍有故障发生'
        else:
            verdict, note = '看不出', f'故障样本不足（门槛 {min_n}）'
    return dict(result, verdict=verdict, note=note)


def _iso(t):
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec='seconds')


def event_details(conn, sql, args, start, end):
    _, _, where = sql.partition(' FROM events')
    sql = 'SELECT ts,kind,level,detail,film_id FROM events' + where + ' AND ts>=? AND ts<=?'
    for ts, kind, level, raw, project in conn.execute(sql, [*args, start, end]):
        try:
            detail = json.loads(raw or '{}')
        except (ValueError, TypeError):
            detail = {}
        yield ts, kind, level, detail if isinstance(detail, dict) else {}, project


def select_events(events, project, category):
    counts = Counter()
    times = []
    for ts, kind, level, detail, film in events:
        if project and (film or ('mashu' if kind == 'release-fail' else None)) != project:
            continue
        group = classify(kind, level, detail)
        counts[group] += 1
        if group == category:
            times.append(ts)
    return times, dict(counts)
