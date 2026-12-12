"""状态接口慢请求插桩：分段耗时、git 缓存命中/未命中写进 slow-state 事件（#1180 后续，主脑 12-03 指示）。

只验证插桩本身：快请求不记、慢请求带 trace、看门线程 pending 事件、线程局部在结束后清空。
不改变 status_data 的返回结构。
"""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402


class StateTraceUnitTest(unittest.TestCase):
    def test_marks_sum_and_unmarked_residual(self):
        tr = studio._StateTrace()
        time.sleep(0.02)
        tr.mark('tmux')
        time.sleep(0.02)
        tr.mark('films')
        s = tr.summary(total=tr.segs['tmux'] + tr.segs['films'] + 0.5)
        self.assertEqual(set(s['segs']), {'tmux', 'films', 'unmarked'})
        self.assertGreater(s['segs']['tmux'], 0)
        self.assertAlmostEqual(s['segs']['unmarked'], 0.5, places=2)
        self.assertEqual(s['last_mark'], 'films')

    def test_cache_hit_and_miss_counts(self):
        tr = studio._StateTrace()
        tr.cache_add('commits', True)
        tr.cache_add('commits', True)
        tr.cache_add('commits', False, 1.25)
        tr.cache_add('repos', False, 0.5)
        s = tr.summary()
        self.assertEqual(s['cache']['commits'], dict(hit=2, miss=1, miss_secs=1.25))
        self.assertEqual(s['cache']['repos'], dict(hit=0, miss=1, miss_secs=0.5))

    def test_helpers_are_noops_without_active_trace(self):
        studio._STATE_TRACE.cur = None
        studio._trace_mark('x')            # 不抛错
        studio._trace_cache('commits', True)

    def test_where_names_last_completed_phase(self):
        tr = studio._StateTrace()
        tr.mark('db')
        self.assertIn('db', tr.where())


class StateTraceEventTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t-slowstate-')
        base = Path(self.tmp.name)
        self._home, self._ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False)
        studio._SLOW_STATE.update(run=0)
        studio._SLOW_STATE.pop('warm', None)
        self.addCleanup(studio._SLOW_STATE.pop, 'warm', None)
        self.addCleanup(studio._SLOW_STATE.update, run=0)
        self.conn = studio.db()
        self.patches = [mock.patch.object(studio, 'runtime_info', return_value={'sha': 'abcdef1234567'})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.conn.close()
        studio.HOME = self._home
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._ov)
        self.tmp.cleanup()

    def _slow_events(self):
        rows = self.conn.execute('SELECT level, value, detail FROM events WHERE kind="slow-state" ORDER BY id').fetchall()
        return [dict(level=r[0], value=r[1], **json.loads(r[2] or '{}')) for r in rows]

    def test_fast_request_logs_nothing(self):
        tr = studio._StateTrace()
        tr.mark('db')
        studio.record_state_timing(self.conn, 0.2, 'cli', features=3, trace=tr)
        self.assertEqual(self._slow_events(), [])

    def test_slow_request_carries_segments_and_cache(self):
        tr = studio._StateTrace()
        tr.mark('tmux')
        tr.mark('films')
        tr.cache_add('commits', False, 4.1)
        tr.cache_add('commits', True)
        studio.record_state_timing(self.conn, 6.0, 'cli', features=129, trace=tr)
        evs = self._slow_events()
        self.assertEqual(len(evs), 1)
        ev = evs[0]
        self.assertEqual(ev['level'], 'warn')
        self.assertEqual(ev['features'], 129)
        self.assertIn('tmux', ev['trace']['segs'])
        self.assertIn('films', ev['trace']['segs'])
        self.assertIn('unmarked', ev['trace']['segs'])
        self.assertEqual(ev['trace']['cache']['commits'], dict(hit=1, miss=1, miss_secs=4.1))
        self.assertEqual(ev['trace']['last_mark'], 'films')

    def test_timed_status_data_records_trace_and_clears_thread_local(self):
        def fake_status(conn):
            time.sleep(0.01)
            studio._trace_mark('tmux')
            studio._trace_cache('commits', False, 0.02)
            time.sleep(0.03)          # 最后一个标记之后的耗时记为 unmarked
            return {'films': []}

        with mock.patch.object(studio, 'SLOW_STATE_SECONDS', 0.01):
            studio.timed_status_data(self.conn, source='cli', fn=fake_status)
        self.assertIsNone(getattr(studio._STATE_TRACE, 'cur', None))
        ev = self._slow_events()[-1]
        self.assertEqual(ev['trace']['cache']['commits']['miss'], 1)
        self.assertIn('tmux', ev['trace']['segs'])
        self.assertGreater(ev['trace']['segs']['unmarked'], 0)

    def test_hanging_request_writes_pending_event_before_return(self):
        """看门线程：网页来源超过阈值还没返回时，先写 slow-state-pending（带到当时为止的分段），不改 slow-state 计数。"""
        studio._SLOW_STATE['warm'] = True

        def slow_fn(conn):
            studio._trace_mark('tmux')
            time.sleep(0.3)
            return {'films': []}

        with mock.patch.object(studio, 'SLOW_STATE_SECONDS', 0.01):
            studio.timed_status_data(self.conn, source='api', fn=slow_fn, conn_factory=studio.db)
        pend = []
        for _ in range(100):
            pend = self.conn.execute('SELECT detail FROM events WHERE kind="slow-state-pending"').fetchall()
            if pend:
                break
            time.sleep(0.02)
        self.assertEqual(len(pend), 1)
        detail = json.loads(pend[0][0])
        self.assertIn('tmux', detail['trace']['segs'])
        self.assertEqual(len(self._slow_events()), 1)      # 完成事件照旧只有一条 slow-state
        self.assertEqual(self._slow_events()[0]['level'], 'warn')

    def test_status_data_marks_real_phases(self):
        """真实 status_data 跑一遍：分段标记都在，且不改变返回结构（有 films、runtime 等键）。"""
        repo = Path(self.tmp.name) / 'proj'
        repo.mkdir()
        subprocess.run(['git', 'init', '-b', 'main'], cwd=repo, check=True, capture_output=True)
        studio.greenlight(self.conn, str(repo), 'demo', '演示')
        tr = studio._StateTrace()
        studio._STATE_TRACE.cur = tr
        try:
            d = studio.status_data(self.conn)
        finally:
            studio._STATE_TRACE.cur = None
        for name in ('tmux', 'live', 'db', 'films', 'cams_asst', 'presets', 'platforms', 'banner'):
            self.assertIn(name, tr.segs)
        self.assertIn('films', d)
        self.assertIn('runtime', d)


if __name__ == '__main__':
    unittest.main()
