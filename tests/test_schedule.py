"""测试 #23 定时任务：时间表达式、到点判断、precheck 跳过、漏跑宽限、权限、投递。"""

import datetime
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import schedules as sched  # noqa: E402
import studio  # noqa: E402
from tmux_isolation import isolate_tmux  # noqa: E402

D = datetime.datetime


class ParseTest(unittest.TestCase):
    def test_to_cron(self):
        self.assertEqual(sched.to_cron('hourly'), '0 * * * *')
        self.assertEqual(sched.to_cron('daily 9:05'), '5 9 * * *')
        self.assertEqual(sched.to_cron('weekdays 18:30'), '30 18 * * 1-5')
        self.assertEqual(sched.to_cron('weekly 周日 08:00'), '0 8 * * 0')
        self.assertEqual(sched.to_cron('weekly Mon 08:00'), '0 8 * * 1')
        self.assertEqual(sched.to_cron('*/15 9-18 * * 1-5'), '*/15 9-18 * * 1-5')
        for bad in ('', 'daily 25:00', 'weekly xx 08:00', '61 * * * *', 'sometimes', '* * * *'):
            with self.assertRaises(ValueError, msg=bad):
                sched.to_cron(bad)

    def test_matches_and_due(self):
        wd = sched.parse_cron(sched.to_cron('weekdays 09:00'))
        mon9 = D(2026, 11, 30, 9, 0)            # 2026-11-30 是周一
        self.assertTrue(sched.matches(wd, mon9))
        self.assertFalse(sched.matches(wd, D(2026, 12, 5, 9, 0)))       # 周六
        self.assertEqual(sched.latest_due(wd, D(2026, 11, 30, 9, 10), D(2026, 11, 30, 8, 0)), mon9)
        self.assertIsNone(sched.latest_due(wd, D(2026, 11, 30, 9, 10), mon9))     # 已跑过的不再算
        self.assertEqual(sched.next_due(wd, D(2026, 12, 4, 9, 0)), D(2026, 12, 7, 9, 0))   # 周五 9:00 之后 → 下周一
        sun = sched.parse_cron('0 8 * * 7')
        self.assertTrue(sched.matches(sun, D(2026, 12, 6, 8, 0)))
        both = sched.parse_cron('0 0 1 * 1')     # 日和周都限定：取「或」
        self.assertTrue(sched.matches(both, D(2026, 12, 1, 0, 0)))
        self.assertTrue(sched.matches(both, D(2026, 12, 7, 0, 0)))
        self.assertIsNone(sched.next_due(sched.parse_cron('0 0 31 2 *'), D(2026, 1, 1)))

    def test_normalize(self):
        it = sched.normalize(dict(id='a-1', when='daily 09:00', to='boss', prompt=' 做事 ', grace_minutes='5'))
        self.assertEqual((it['cron'], it['prompt'], it['enabled'], it['grace_minutes']), ('0 9 * * *', '做事', False, 5))
        for bad in (dict(id='A', when='hourly', to='boss', prompt='x'), dict(id='a', when='hourly', to='', prompt='x'),
                    dict(id='a', when='hourly', to='boss', prompt='')):
            with self.assertRaises(ValueError):
                sched.normalize(bad)


class TickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23s-')
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-b', 'main'], cwd=self.repo, check=True, capture_output=True)
        self._home, self._ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, notify=False, default_session_budget=30_000_000)
        isolate_tmux(self)      # #36：不往正式 mashu-studio 会话里开窗格
        studio._SCHED.update(at=0.0, pending={})
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示')

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._home
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._ov)
        self.tmp.cleanup()

    def _msgs(self):
        return studio.rows(self.conn, 'SELECT * FROM messages WHERE text LIKE "【定时任务%" ORDER BY id')

    def _tick(self, dt):
        studio._SCHED['at'] = 0.0
        studio.schedules_tick(self.conn, now=dt.timestamp(), wait_precheck=True)
        studio.schedules_tick(self.conn, now=dt.timestamp() + 1)     # 收 precheck 结果

    def test_add_defaults_disabled_then_fires_once(self):
        res = studio.schedule_action(self.conn, dict(action='add', id='morning', name='早上', when='daily 09:00', to='demo', prompt='看看'))
        self.assertIn('停用中', res['result'])
        self._tick(D(2026, 11, 30, 9, 1))
        self.assertEqual(self._msgs(), [])
        # 启用时间设在 8:00，9:01 tick 应该投一次
        studio.schedule_action(self.conn, dict(action='enable', id='morning'))
        studio.schedules_save(lambda lst: [dict(x, enabled_at='2026-11-30T08:00:00') for x in lst])
        self._tick(D(2026, 11, 30, 9, 1))
        self._tick(D(2026, 11, 30, 9, 2))
        msgs = self._msgs()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['target'], 'producer:demo')
        self.assertIn('【定时任务 · 早上】看看', msgs[0]['text'])
        view = studio.schedule_action(self.conn, dict(action='list'))['schedules'][0]
        self.assertEqual(view['last_status'], 'sent')
        self.assertTrue(view['next'].endswith('T09:00'), view['next'])     # next 按真实当前时间算

    def test_missed_beyond_grace(self):
        studio.schedule_action(self.conn, dict(action='add', id='late', when='daily 09:00', to='boss', prompt='x', grace_minutes=10, enabled=True))
        studio.schedules_save(lambda lst: [dict(x, enabled_at='2026-11-30T08:00:00') for x in lst])
        self._tick(D(2026, 11, 30, 10, 0))      # 服务停到 10 点：超过 10 分钟宽限
        self.assertEqual(self._msgs(), [])
        st = studio.schedule_state(self.conn, 'late')
        self.assertEqual(st['last_status'], 'missed')

    def test_precheck_skip_and_pass(self):
        studio.schedule_action(self.conn, dict(action='add', id='pc', when='hourly', to='demo', prompt='p', precheck='test -f go.flag', enabled=True))
        studio.schedules_save(lambda lst: [dict(x, enabled_at='2026-11-30T08:30:00') for x in lst])
        self._tick(D(2026, 11, 30, 9, 0))
        self.assertEqual(self._msgs(), [])
        self.assertEqual(studio.schedule_state(self.conn, 'pc')['last_status'], 'skipped_precheck')
        (self.repo / 'go.flag').write_text('1')          # precheck 在项目目录里跑
        self._tick(D(2026, 11, 30, 10, 0))
        self.assertEqual(len(self._msgs()), 1)

    def test_permissions_and_run(self):
        prod = dict(role='producer', film_id='demo')
        with self.assertRaises(PermissionError):
            studio.schedule_action(self.conn, dict(action='add', id='x', when='hourly', to='boss', prompt='p'), prod)
        with self.assertRaises(PermissionError):
            studio.schedule_action(self.conn, dict(action='list'), dict(role='crew', film_id='demo'))
        studio.schedule_action(self.conn, dict(action='add', id='mine', when='hourly', to='demo', prompt='p'), prod)
        with self.assertRaises(ValueError):
            studio.schedule_action(self.conn, dict(action='add', id='bad', when='hourly', to='nope', prompt='p'))
        studio.schedule_action(self.conn, dict(action='run', id='mine'))
        self.assertEqual(len(self._msgs()), 1)
        studio.schedule_action(self.conn, dict(action='rm', id='mine'))
        self.assertEqual(studio.schedule_action(self.conn, dict(action='list'))['schedules'], [])


if __name__ == '__main__':
    unittest.main()
