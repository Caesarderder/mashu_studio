"""状态接口缓存错峰与版本检查后台刷新（12-03 主脑指示：slow-state 5.78 秒，commits 86 条整批未命中，platforms 1.27 秒）。

- _cache_stamp：同一次计算写入的条目，到期时间错开（不再同一秒整批失效）。
- cli_version：过期后先返回旧值、后台刷新，请求线程不等 --version；冷启动和测速模式仍同步。
"""
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402


class CacheStampTest(unittest.TestCase):
    def test_stamps_are_staggered_not_identical(self):
        ttl = studio._FEATURE_COMMITS_TTL
        stamps = [studio._cache_stamp(ttl) for _ in range(200)]
        spread = max(stamps) - min(stamps)
        self.assertGreater(spread, 0.2 * ttl, '同一批写入的条目应当错开到期')

    def test_stamp_never_in_future_and_within_window(self):
        now = time.time()
        for _ in range(50):
            ts = studio._cache_stamp(120)
            self.assertLessEqual(ts, time.time())
            self.assertGreaterEqual(ts, now - 0.4 * 120 - 1)

    def test_entry_stays_valid_at_least_60_percent_of_ttl(self):
        ttl = 120
        for _ in range(50):
            ts = studio._cache_stamp(ttl)
            # 命中判断是 time.time() - ts < ttl：至少有 60% 的 TTL 是有效的
            self.assertGreaterEqual(ttl - (time.time() - ts), 0.6 * ttl - 0.5)


class CliVersionRefreshTest(unittest.TestCase):
    def setUp(self):
        studio._PLAT_CACHE.clear()
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop('MASHU_NO_BG_REFRESH', None)
        self.cfg = mock.patch.object(studio, 'cfg', side_effect=lambda k: '/fake/opencode')
        self.cfg.start()

    def tearDown(self):
        self.cfg.stop()
        self.env.stop()
        studio._PLAT_CACHE.clear()
        with studio._PLAT_LOCK:
            studio._PLAT_REFRESHING.clear()

    def test_cold_start_probes_synchronously(self):
        with mock.patch.object(studio, '_cli_version_probe', return_value='1.18.31') as probe:
            self.assertEqual(studio.cli_version('opencode'), '1.18.31')
            probe.assert_called_once_with('/fake/opencode')

    def test_fresh_cache_does_not_probe(self):
        studio._PLAT_CACHE[('ver', '/fake/opencode')] = (time.time(), '1.18.31')
        with mock.patch.object(studio, '_cli_version_probe') as probe:
            self.assertEqual(studio.cli_version('opencode'), '1.18.31')
            probe.assert_not_called()

    def test_expired_cache_returns_stale_without_blocking(self):
        studio._PLAT_CACHE[('ver', '/fake/opencode')] = (time.time() - 700, '1.18.31')
        done = threading.Event()

        def slow_probe(exe):
            time.sleep(0.6)
            done.set()
            return '1.19.0'

        with mock.patch.object(studio, '_cli_version_probe', side_effect=slow_probe):
            t0 = time.time()
            got = studio.cli_version('opencode')
            took = time.time() - t0
            self.assertEqual(got, '1.18.31')          # 先给旧值
            self.assertLess(took, 0.3, '过期后请求线程不能等 --version')
            self.assertTrue(done.wait(5))
            for _ in range(100):                      # 后台刷新写回新值
                if studio._PLAT_CACHE[('ver', '/fake/opencode')][1] == '1.19.0':
                    break
                time.sleep(0.02)
        self.assertEqual(studio.cli_version('opencode'), '1.19.0')

    def test_only_one_refresh_in_flight(self):
        studio._PLAT_CACHE[('ver', '/fake/opencode')] = (time.time() - 700, '1.18.31')
        gate = threading.Event()
        calls = []

        def slow_probe(exe):
            calls.append(exe)
            gate.wait(2)
            return '1.18.31'

        with mock.patch.object(studio, '_cli_version_probe', side_effect=slow_probe):
            for _ in range(5):
                studio.cli_version('opencode')
            time.sleep(0.1)
            gate.set()
            time.sleep(0.2)
        self.assertEqual(len(calls), 1)

    def test_no_bg_refresh_mode_stays_synchronous(self):
        studio._PLAT_CACHE[('ver', '/fake/opencode')] = (time.time() - 700, '1.18.31')
        with mock.patch.dict(os.environ, {'MASHU_NO_BG_REFRESH': '1'}), \
                mock.patch.object(studio, '_cli_version_probe', return_value='1.19.0') as probe:
            self.assertEqual(studio.cli_version('opencode'), '1.19.0')
            probe.assert_called_once()

    def test_no_bg_refresh_mode_keeps_fresh_cache(self):
        studio._PLAT_CACHE[('ver', '/fake/opencode')] = (time.time(), '1.18.31')
        with mock.patch.dict(os.environ, {'MASHU_NO_BG_REFRESH': '1'}), \
                mock.patch.object(studio, '_cli_version_probe') as probe:
            self.assertEqual(studio.cli_version('opencode'), '1.18.31')
            probe.assert_not_called()


if __name__ == '__main__':
    unittest.main()
