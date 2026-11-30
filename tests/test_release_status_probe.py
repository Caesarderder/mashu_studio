"""发布前状态接口耗时检查：用目标提交代码 + 真实数据副本跑一次 status_data，超过上限拒发（11-29 #21 事故）。

全部在临时 git 仓库与临时 MASHU_HOME 中运行，不触碰真实 state/，不重启真实服务。
"""
import unittest
from unittest import mock

from test_stable_runtime import StableRuntimeBase, _commit_all, _git
import studio


class TestReleaseStatusProbe(StableRuntimeBase):
    def test_slow_status_rejects_release_and_keeps_online_sha(self):
        restarts = []
        studio.release_runtime(self.conn, actor='executive', restart_fn=lambda: restarts.append('v1'))
        # 新提交里把 status_data 改慢
        src = (self.repo / 'mashu' / 'studio.py').read_text()
        src = src.replace('def status_data(conn):\n', 'def status_data(conn):\n    time.sleep(1.5)\n', 1)
        (self.repo / 'mashu' / 'studio.py').write_text(src)
        _commit_all(self.repo, 'slow status v2')
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 1}):
            with self.assertRaises(studio.MashuError) as ctx:
                studio.release_runtime(self.conn, actor='executive', restart_fn=lambda: restarts.append('v2'))
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertIn('status_data', str(ctx.exception))
        self.assertGreater(ctx.exception.data['status_seconds'], 1)
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), self.v1)
        self.assertEqual(restarts, ['v1'])

    def test_fast_status_passes_and_reports_seconds(self):
        # 上限放宽到 60s：单测按模块并行跑时机器忙，小数据也可能超过默认 5s，这里只验证放行并报出耗时
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 60}):
            res = studio._run_release_check(self.repo, self.v1)
        self.assertTrue(res['checked'])
        self.assertIsNotNone(res['status_seconds'])
        self.assertLess(res['status_seconds'], 60)

    def test_zero_limit_disables_probe(self):
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 0}):
            res = studio._run_release_check(self.repo, self.v1)
        self.assertIsNone(res['status_seconds'])


if __name__ == '__main__':
    unittest.main()
