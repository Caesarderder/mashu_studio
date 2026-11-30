"""定时任务（#23，借鉴 Orca automations）的纯函数部分：时间表达式解析、到点判断、任务规范化。

when 支持：
    hourly                    每小时整点
    daily HH:MM               每天
    weekdays HH:MM            周一到周五
    weekly <周几> HH:MM       每周一次，周几写 mon..sun 或 周一..周日 / 一..日
    5 段 cron                 分 时 日 月 周（周 0 或 7 = 周日），支持 * , - /
存放：定义在主配置 settings.schedules（列表）；运行记录在数据库 meta 的 schedule:<id>。
"""
import datetime
import re

DOW_NAMES = {
    'sun': 0, 'mon': 1, 'tue': 2, 'wed': 3, 'thu': 4, 'fri': 5, 'sat': 6,
    '周日': 0, '周天': 0, '周一': 1, '周二': 2, '周三': 3, '周四': 4, '周五': 5, '周六': 6,
    '日': 0, '天': 0, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6,
}
FIELDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
DEFAULT_GRACE = 30
MAX_HISTORY = 20


def _hm(s):
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', s.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError(f'时间要写成 HH:MM（收到：{s}）')
    return int(m.group(1)), int(m.group(2))


def _field(expr, lo, hi):
    out = set()
    for part in expr.split(','):
        step = 1
        if '/' in part:
            part, st = part.split('/', 1)
            if not st.isdigit() or int(st) < 1:
                raise ValueError(f'步长不对：{expr}')
            step = int(st)
        if part == '*':
            a, b = lo, hi
        elif '-' in part:
            x, y = part.split('-', 1)
            if not (x.isdigit() and y.isdigit()):
                raise ValueError(f'范围不对：{expr}')
            a, b = int(x), int(y)
        elif part.isdigit():
            a = b = int(part)
        else:
            raise ValueError(f'看不懂：{expr}')
        if a < lo or b > hi or a > b:
            raise ValueError(f'超出范围 {lo}-{hi}：{expr}')
        out.update(range(a, b + 1, step))
    return out


def to_cron(when):
    """把各种写法统一成 5 段 cron 字符串；写错抛 ValueError。"""
    w = ' '.join(str(when or '').split())
    if not w:
        raise ValueError('when 不能为空')
    low = w.lower()
    if low == 'hourly':
        return '0 * * * *'
    parts = w.split(' ')
    head = parts[0].lower()
    if head == 'daily' and len(parts) == 2:
        h, m = _hm(parts[1])
        return f'{m} {h} * * *'
    if head == 'weekdays' and len(parts) == 2:
        h, m = _hm(parts[1])
        return f'{m} {h} * * 1-5'
    if head == 'weekly' and len(parts) == 3:
        d = DOW_NAMES.get(parts[1].lower(), DOW_NAMES.get(parts[1]))
        if d is None:
            raise ValueError(f'周几写 mon..sun 或 周一..周日（收到：{parts[1]}）')
        h, m = _hm(parts[2])
        return f'{m} {h} * * {d}'
    if len(parts) == 5:
        parse_cron(w)
        return w
    raise ValueError(f'看不懂的时间：{w}（支持 hourly / daily HH:MM / weekdays HH:MM / weekly mon HH:MM / 5 段 cron）')


def parse_cron(expr):
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError('cron 要 5 段：分 时 日 月 周')
    sets = [_field(p, lo, hi) for p, (lo, hi) in zip(parts, FIELDS)]
    if 7 in sets[4]:
        sets[4] = (sets[4] - {7}) | {0}
    return dict(minute=sets[0], hour=sets[1], dom=sets[2], month=sets[3], dow=sets[4],
                dom_any=parts[2] == '*', dow_any=parts[4] == '*')


def matches(spec, dt):
    if dt.minute not in spec['minute'] or dt.hour not in spec['hour'] or dt.month not in spec['month']:
        return False
    dow = (dt.weekday() + 1) % 7          # Python 周一=0 → cron 周日=0
    dom_ok, dow_ok = dt.day in spec['dom'], dow in spec['dow']
    if spec['dom_any'] or spec['dow_any']:
        return dom_ok and dow_ok
    return dom_ok or dow_ok               # 两个都限定时按 cron 惯例取「或」


def latest_due(spec, now, since):
    """(since, now] 之间最后一个到点的分钟；没有返回 None。最多回看 8 天。"""
    t = now.replace(second=0, microsecond=0)
    floor = max(since, now - datetime.timedelta(days=8))
    while t > floor:
        if matches(spec, t):
            return t
        t -= datetime.timedelta(minutes=1)
    return None


def next_due(spec, now):
    """now 之后下一次到点（最多看 400 天）；cron 永远不会到点时返回 None。"""
    t = now.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    end = now + datetime.timedelta(days=400)
    # 先按小时跳，命中小时再逐分钟，免得一年 50 万次循环
    while t < end:
        if t.month in spec['month'] and t.hour in spec['hour']:
            dow = (t.weekday() + 1) % 7
            day_ok = ((t.day in spec['dom']) and (dow in spec['dow'])) if (spec['dom_any'] or spec['dow_any']) \
                else ((t.day in spec['dom']) or (dow in spec['dow']))
            if day_ok:
                for mi in sorted(spec['minute']):
                    if mi >= t.minute:
                        return t.replace(minute=mi)
        t = (t + datetime.timedelta(hours=1)).replace(minute=0)
    return None


def normalize(item):
    """校验并规范一个定时任务；不合法抛 ValueError。"""
    if not isinstance(item, dict):
        raise ValueError('定时任务要是对象')
    sid = str(item.get('id') or '').strip()
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,40}', sid):
        raise ValueError(f'id 只能用小写字母、数字和 -（收到：{sid}）')
    name = str(item.get('name') or sid).strip()[:60]
    cron = to_cron(item.get('when'))
    to = str(item.get('to') or '').strip()
    if not to:
        raise ValueError('to 不能为空：boss / <项目id> / <项目id>/<功能>')
    prompt = str(item.get('prompt') or '').strip()
    if not prompt:
        raise ValueError('prompt 不能为空')
    try:
        grace = int(item.get('grace_minutes', DEFAULT_GRACE))
    except (TypeError, ValueError):
        raise ValueError('grace_minutes 要是整数')
    return dict(id=sid, name=name, when=' '.join(str(item.get('when')).split()), cron=cron, to=to, prompt=prompt[:4000],
                precheck=str(item.get('precheck') or '').strip()[:1000], enabled=bool(item.get('enabled', False)),
                grace_minutes=max(1, min(grace, 24 * 60)), created_at=item.get('created_at') or '',
                enabled_at=item.get('enabled_at') or '')


def add_history(state, entry):
    hist = [entry] + list(state.get('history') or [])
    state['history'] = hist[:MAX_HISTORY]
    return state
