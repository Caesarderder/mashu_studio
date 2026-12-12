"""git 缓存「过期先给旧值、后台刷新」（12-03 主脑指示）：
- 新鲜命中不重算；
- 过期但有旧值：立即返回旧值，计算在后台线程做，同一个键只排一次；
- 没有旧值（冷启动）：同步算；
- 旧值超过 _SWR_MAX_AGE：当没有，同步算；
- MASHU_NO_BG_REFRESH 下保持同步。"""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_studio import studio, wait_for  # noqa: E402


class SwrTests(unittest.TestCase):
    def setUp(self):
        self._saved_env = os.environ.pop('MASHU_NO_BG_REFRESH', None)
        self.addCleanup(self._restore_env)
        self.cache = {}
        self.calls = []

    def _restore_env(self):
        if self._saved_env is not None:
            os.environ['MASHU_NO_BG_REFRESH'] = self._saved_env

    def _compute(self, value, gate=None):
        def compute():
            self.calls.append(threading.current_thread().name)
            if gate is not None:
                gate.wait(5)
            return [value]
        return compute

    def test_fresh_hit_does_not_recompute(self):
        self.cache['k'] = (time.time(), ['old'])
        out = studio._cached_swr(self.cache, 'k', 120, self._compute('new'), 'test')
        self.assertEqual(out, ['old'])
        self.assertEqual(self.calls, [])

    def test_stale_value_is_served_and_refreshed_in_background(self):
        gate = threading.Event()
        self.cache['k'] = (time.time() - 500, ['old'])
        t0 = time.time()
        out = studio._cached_swr(self.cache, 'k', 120, self._compute('new', gate), 'test-bg')
        self.assertEqual(out, ['old'], '过期时先返回旧值')
        self.assertLess(time.time() - t0, 0.5, '请求线程不能等计算')
        gate.set()
        self.assertTrue(wait_for(lambda: self.cache['k'][1] == ['new'], timeout=5), '后台应刷新到新值')
        self.assertEqual(self.calls[-1], 'git-cache-refresh', '计算必须在后台线程里做')

    def test_same_key_scheduled_once_while_pending(self):
        gate = threading.Event()
        self.cache['dup'] = (time.time() - 500, ['old'])
        for _ in range(5):
            studio._cached_swr(self.cache, 'dup', 120, self._compute('new', gate), 'test-dedupe')
        gate.set()
        self.assertTrue(wait_for(lambda: self.cache['dup'][1] == ['new'], timeout=5))
        time.sleep(0.2)
        self.assertEqual(len([c for c in self.calls]), 1, '同一个键在排队或刷新中只算一次')

    def test_cold_miss_computes_synchronously(self):
        out = studio._cached_swr(self.cache, 'cold', 120, self._compute('first'), 'test-cold')
        self.assertEqual(out, ['first'])
        self.assertEqual(self.calls, [threading.current_thread().name])

    def test_too_old_value_is_not_served(self):
        self.cache['old'] = (time.time() - studio._SWR_MAX_AGE - 10, ['ancient'])
        out = studio._cached_swr(self.cache, 'old', 120, self._compute('fresh'), 'test-max-age')
        self.assertEqual(out, ['fresh'])

    def test_no_bg_env_keeps_sync_refresh(self):
        os.environ['MASHU_NO_BG_REFRESH'] = '1'
        self.addCleanup(os.environ.pop, 'MASHU_NO_BG_REFRESH', None)
        self.cache['sync'] = (time.time() - 500, ['old'])
        out = studio._cached_swr(self.cache, 'sync', 120, self._compute('new'), 'test-sync')
        self.assertEqual(out, ['new'])


if __name__ == '__main__':
    unittest.main()
