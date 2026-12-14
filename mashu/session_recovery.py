"""Persistent, bounded recovery of unexpected local tmux session exits."""
import time

import studio

WINDOW = 20
PARALLEL = 2
MAX_ATTEMPTS = 3
STABLE = 120
QUEUE_TIMEOUT = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_groups(
    id INTEGER PRIMARY KEY, signature TEXT NOT NULL, reason TEXT NOT NULL,
    tmux_state TEXT NOT NULL, opened REAL NOT NULL, announced INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS recovery_jobs(
    camera_id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL,
    lost_id INTEGER NOT NULL, next_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    successor INTEGER, status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS recovery_jobs_active ON recovery_jobs(status, next_at);
CREATE INDEX IF NOT EXISTS recovery_jobs_group ON recovery_jobs(group_id);
CREATE INDEX IF NOT EXISTS recovery_jobs_successor ON recovery_jobs(successor);
CREATE INDEX IF NOT EXISTS recovery_groups_pending ON recovery_groups(announced, opened);
"""


def eligible(conn, c):
    f = studio.film(conn, c['film_id'])
    if not f or studio.is_film_paused(conn, f['id']):
        return False
    bot = studio.cam_bot(c)
    if c['wrap_reason'] or c['ended_reason'] in ('cut', 'offduty', 'wrap', 'handoff', 'handoff-forced', 'login-expired'):
        return False
    if c['role'] == 'crew':
        key = c['seq_key']
        data = studio.seq_state(f, key)
        if (not data or studio.seq_done(data) or studio.seq_close_pending(data) or data.get('blocker')
                or studio.kickoff_pending(f, key) or studio.seq_flag(conn, f, key, 'archive', data)):
            return False
        if studio.one(conn, """SELECT 1 FROM reports WHERE status='open' AND film_id=? AND seq_key=?
                                AND (msg_type IN ('ask','approve','blocked') OR kind IN ('ask','gate','confirm'))""",
                      f['id'], key):
            return False
    else:
        if not studio.find_bot(conn, f['id'], bot or studio.MAIN_BOT):
            return False
        if any(r['status'] == 'open' and (r.get('gate') or r.get('msg_type') in ('ask', 'approve'))
               and (r['source_camera'] == c['id'] or r['holder'] in ('executive', 'assistant'))
               for r in studio.open_reports(conn, film_id=f['id'], bot=bot or studio.MAIN_BOT)):
            return False
    if studio.one(conn, 'SELECT 1 FROM peer_waits WHERE from_camera=? AND cleared_at IS NULL', c['id']):
        return False
    note = c['health_note'] or ''
    return not (studio.AUTH_ERROR_RE.search(note) or studio.LOGIN_EXPIRED_RE.search(note)
                or c['health'] == 'apierr' and any(
                    s in note for s in ('鉴权失败', '登录已过期', '余额 / 额度不足', '重试用完')))


def record_exit(conn, c, exit_code, *, mass_missing=False, now=None):
    """Persist safe categories only. Unknown exits are independent unless tmux went away together."""
    now = time.time() if now is None else now
    blocked = (c['last_active'] <= c['last_stop'] or exit_code in (0, 130) or not eligible(conn, c))
    parent = studio.one(conn, 'SELECT * FROM recovery_jobs WHERE successor=? AND status="starting"', c['id'])
    if parent:
        if not blocked and now - (c['started_at'] or now) < STABLE:
            retry(conn, parent, c['id'], now)
            return
        finish(conn, parent, 'skipped' if blocked else 'recovered')
        if blocked:
            return

    if exit_code in (0, 130):
        return
    prov = studio.cam_provider(conn, c)
    tmux_state = 'gone_with_exit_code' if exit_code is not None else 'pane_missing'
    reason = 'tmux_multiple_panes_missing' if mass_missing and exit_code is None else (
        f'process_exit_{exit_code}' if exit_code is not None else 'unknown_exit')
    # An ordinary nonzero code alone cannot establish a common cause.
    shared = reason == 'tmux_multiple_panes_missing' or exit_code in (129, 137, 139, 143)
    signature = reason if reason == 'tmux_multiple_panes_missing' else f'{prov}:{reason}'
    if not shared:
        signature += f':{c["id"]}'
    group = studio.one(conn, 'SELECT id FROM recovery_groups WHERE signature=? AND opened>? AND announced=0 '
                            'ORDER BY id DESC LIMIT 1', signature, now - WINDOW)
    if group:
        group_id = group['id']
    else:
        group_id = conn.execute('INSERT INTO recovery_groups(signature, reason, tmux_state, opened) VALUES(?,?,?,?)',
                                (signature, reason, tmux_state, now)).lastrowid
    conn.execute('INSERT OR IGNORE INTO recovery_jobs(camera_id, group_id, lost_id, next_at, status) VALUES(?,?,?,?,?)',
                 (c['id'], group_id, c['id'], now + WINDOW, 'skipped' if blocked else 'pending'))
    conn.commit()


def finish(conn, job, status):
    conn.execute('UPDATE recovery_jobs SET status=? WHERE camera_id=?', (status, job['camera_id']))
    conn.commit()
    c = studio.camera(conn, job['camera_id'])
    studio.log_event(conn, 'session-recovery-result', c, group=job['group_id'], status=status, attempts=job['attempts'])


def retry(conn, job, lost_id, now):
    if job['attempts'] >= MAX_ATTEMPTS:
        finish(conn, job, 'exhausted')
        return
    conn.execute('UPDATE recovery_jobs SET status="pending", successor=NULL, lost_id=?, next_at=? WHERE camera_id=?',
                 (lost_id, now + WINDOW * 2 ** job['attempts'], job['camera_id']))
    conn.commit()


def _start(conn, c, original):
    f = studio.film(conn, c['film_id'])
    sid = original['claude_sid'] if studio.can_resume(conn, original) else None
    tip = '[系统] 会话意外退出，先核对当前状态和已有审批，再从断点继续已获批准的工作。无需回复这条提示。'
    if c['role'] == 'crew':
        prompt = tip if sid else studio.continue_prompt(f, c['seq_key'], tip)
    else:
        prompt = tip if sid else studio.producer_prompt(f, tip, studio.bot_of_cam(conn, c))
    return studio.create_camera(conn, c['role'], f['id'], c['seq_key'], prompt,
                                resume_sid=sid, last_from='health-recovery', quiet=True, bot=studio.cam_bot(c), commit=False)


def tick(conn, now=None):
    now = time.time() if now is None else now
    slots = PARALLEL
    for job in studio.rows(conn, 'SELECT * FROM recovery_jobs WHERE status="starting"'):
        c = studio.camera(conn, job['successor'])
        if c and c['state'] == 'queued' and now - c['updated'] >= QUEUE_TIMEOUT:
            studio.end_camera(conn, c['id'], 'recovery-timeout')
            finish(conn, job, 'exhausted')
        elif not c or c['state'] == 'ended':
            reason = (c or {}).get('ended_reason')
            if reason in ('exited', 'recovery-launch-failed'):
                retry(conn, job, c['id'], now)
            else:
                finish(conn, job, 'skipped')
        elif c['started_at'] and (c['last_stop'] > c['started_at'] or now - c['started_at'] >= STABLE):
            finish(conn, job, 'recovered')
        else:
            slots -= 1
    for job in studio.rows(conn, 'SELECT * FROM recovery_jobs WHERE status="pending" AND next_at<=? '
                                 'ORDER BY next_at, camera_id', now):
        if slots <= 0:
            break
        c = studio.camera(conn, job['lost_id'])
        if not c or not eligible(conn, c):
            finish(conn, job, 'skipped')
            continue
        bot = studio.cam_bot(c)
        last = studio.last_camera(conn, c['role'], c['film_id'], c['seq_key'], bot=bot)
        if last['id'] != c['id'] or c['ended_reason'] not in ('exited', 'recovery-launch-failed'):
            finish(conn, job, 'skipped')
            continue
        if studio.crash_looping(conn, c['role'], c['film_id'], c['seq_key'], bot=bot):
            finish(conn, job, 'exhausted')
            continue
        if not studio.platform_status(studio.cam_provider(conn, c))['ok']:
            finish(conn, job, 'skipped')
            continue
        with conn:
            claimed = conn.execute('UPDATE recovery_jobs SET attempts=attempts+1, next_at=? '
                                   'WHERE camera_id=? AND status="pending"',
                                   (now + WINDOW * 2 ** (job['attempts'] + 1), job['camera_id'])).rowcount
            if not claimed:
                continue
            job['attempts'] += 1
            last = studio.last_camera(conn, c['role'], c['film_id'], c['seq_key'], bot=bot)
            if last['id'] != c['id']:
                finish(conn, job, 'skipped')
                continue
            try:
                successor = _start(conn, c, studio.camera(conn, job['camera_id']) or c)
            except (OSError, RuntimeError, ValueError):
                retry(conn, job, c['id'], now)
                continue
            conn.execute('UPDATE recovery_jobs SET successor=?, status="starting" WHERE camera_id=?',
                         (successor['id'], job['camera_id']))
        slots -= 1

    for group in studio.rows(conn, 'SELECT * FROM recovery_groups WHERE announced=0 AND opened<=?', now - WINDOW):
        counts = {r['status']: r['n'] for r in studio.rows(
            conn, 'SELECT status,COUNT(*) AS n FROM recovery_jobs WHERE group_id=? GROUP BY status', group['id'])}
        n = sum(counts.values())
        reason = group['reason']
        label = {'tmux_multiple_panes_missing': 'tmux 多个窗格同时消失', 'unknown_exit': '原因待确认'}.get(reason)
        if not label:
            label = f'进程退出码 {reason.removeprefix("process_exit_")}'
        text = (f'{n} 个会话退出（{label}）。排队或启动中 {counts.get("pending", 0) + counts.get("starting", 0)} 个，'
                f'已恢复 {counts.get("recovered", 0)} 个，需人工处理 {counts.get("skipped", 0) + counts.get("exhausted", 0)} 个。')
        with conn:
            marked = conn.execute('UPDATE recovery_groups SET announced=1 WHERE id=? AND announced=0',
                                  (group['id'],)).rowcount
            if not marked:
                continue
            studio.post(conn, 'assistant', 'assistant', 'reply', '⚠️ ' + text, commit=False)
        studio.mac_notify('麻薯 · 会话异常', text)
        studio.log_event(conn, 'session-recovery-group', value=n, group=group['id'], reason=reason,
                         tmux_state=group['tmux_state'], counts=counts)


def launch_allowed(conn, c):
    if c['last_from'] != 'health-recovery':
        return True
    current = studio.camera(conn, c['id'])
    if not current or current['state'] != 'queued':
        return False
    job = studio.one(conn, 'SELECT * FROM recovery_jobs WHERE successor=? AND status="starting"', c['id'])
    lost = studio.camera(conn, job['lost_id']) if job else None
    if not lost or not eligible(conn, lost) or not eligible(conn, current):
        studio.end_camera(conn, c['id'], 'recovery-cancelled')
        if job:
            finish(conn, job, 'skipped')
        return False
    return True


def pending_crew(conn, film_id, key):
    return studio.one(conn, 'SELECT c.* FROM recovery_jobs r JOIN cameras c ON c.id=r.lost_id '
                            'WHERE r.status="pending" AND c.role="crew" AND c.film_id=? AND c.seq_key=? '
                            'ORDER BY c.id DESC LIMIT 1', film_id, key)


def cancel(conn, lost_id):
    jobs = studio.rows(conn, 'SELECT * FROM recovery_jobs WHERE lost_id=? AND status="pending"', lost_id)
    for job in jobs:
        finish(conn, job, 'skipped')
