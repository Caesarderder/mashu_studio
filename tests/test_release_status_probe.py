"""发布前状态接口耗时检查：用目标提交代码 + 真实数据副本跑一次 status_data，超过上限拒发（11-29 #21 事故）。

全部在临时 git 仓库与临时 MASHU_HOME 中运行，不触碰真实 state/，不重启真实服务。
"""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from test_stable_runtime import StableRuntimeBase, _commit_all, _git
import studio


class TestReleaseStatusProbe(StableRuntimeBase):
    REAL_PROBE = True          # 这里测的就是真测速（临时副本里起 studio.py 跑 status_data）
    def test_slow_status_rejects_release_and_keeps_online_sha(self):
        restarts = []
        studio.release_runtime(self.conn, actor='executive', restart_fn=lambda: restarts.append('v1'))
        # 新提交里把 status_data 改慢
        src = (self.repo / 'mashu' / 'studio.py').read_text()
        src = src.replace('def status_data(conn, *, background=False):\n',
                          'def status_data(conn, *, background=False):\n    time.sleep(1.5)\n', 1)
        (self.repo / 'mashu' / 'studio.py').write_text(src)
        _commit_all(self.repo, 'slow status v2')
        # 基线（线上旧版）那一次只替身成「快」：这个用例要测的是「只有新版慢」的判定。
        # 真实测速在机器负载高时（12-09 load 119）旧版也会超过 1s，判成「新旧都慢」，那是正确的，但不是这个用例要验的。
        # 新版的两次（首测、复测）仍然是真实测速。
        real_probe = studio._run_probe_once
        base_dir = (self.home / 'runtime').resolve()

        def probe(code_dir, ph, limit):
            if Path(code_dir).resolve() == base_dir:
                return dict(status='pass', seconds=0.05, error='', load=0.0, load1=0.0, ncpu=os.cpu_count() or 1, phases={})
            return real_probe(code_dir, ph, limit)

        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 1}), \
                mock.patch.object(studio, '_run_probe_once', side_effect=probe):
            with self.assertRaises(studio.MashuError) as ctx:
                studio.release_logged(self.conn, actor='executive', entry='cli', restart_fn=lambda: restarts.append('v2'))
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertIn('status_data', str(ctx.exception))
        self.assertIn('新版独慢', str(ctx.exception))
        self.assertGreater(ctx.exception.data['status_seconds'], 1)
        self.assertEqual(ctx.exception.data['verdict'], '新版独慢')
        self.assertIsInstance(ctx.exception.data['phases'], dict)
        self.assertIn('other', ctx.exception.data['phases'])
        self.assertEqual(ctx.exception.data['baseline']['status'], 'pass')
        self.assertEqual(ctx.exception.data['retest']['status'], 'slow')
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), self.v1)
        self.assertEqual(restarts, ['v1'])
        ev = self.conn.execute('SELECT detail FROM events WHERE kind="release-fail" ORDER BY id DESC LIMIT 1').fetchone()
        self.assertIsNotNone(ev)
        detail = json.loads(ev[0])
        self.assertEqual(detail['verdict'], '新版独慢')
        self.assertIn('新版独慢', detail['err'])
        self.assertIn('load', detail)
        self.assertIn('phases', detail)
        self.assertEqual(detail['baseline']['sha'], self.v1[:12])

    def test_74_both_slow_verdict_still_rejects_without_relaxing_limit(self):
        """#74：新旧版本在同份数据上都超限时，结论写「新旧都慢」，但上限不放宽、依然拒发。"""
        studio._run_probe_once = self._fake_probe_once      # #59：测的是结论和拒发，用假测速（读注入的慢版本）；真测速见上一个用例
        src = (self.repo / 'mashu' / 'studio.py').read_text()
        src_slow = src.replace('def status_data(conn, *, background=False):\n',
                               'def status_data(conn, *, background=False):\n    time.sleep(1.2)\n', 1)
        (self.repo / 'mashu' / 'studio.py').write_text(src_slow)
        v_old = _commit_all(self.repo, 'slow v1')
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 60}):
            studio.release_runtime(self.conn, actor='executive', sha=v_old, restart=False)
        (self.repo / 'mashu' / 'note.txt').write_text('v2\n')
        v_new = _commit_all(self.repo, 'slow v2')
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 1}):
            with self.assertRaises(studio.MashuError) as ctx:
                studio.release_logged(self.conn, actor='executive', entry='cli', sha=v_new, restart=False)
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertEqual(ctx.exception.data['verdict'], '新旧都慢')
        self.assertIn('新旧都慢', str(ctx.exception))
        self.assertEqual(ctx.exception.data['baseline']['status'], 'slow')
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), v_old)
        ev = self.conn.execute('SELECT detail FROM events WHERE kind="release-fail" ORDER BY id DESC LIMIT 1').fetchone()
        detail = json.loads(ev[0])
        self.assertEqual(detail['verdict'], '新旧都慢')
        self.assertIn('新旧都慢', detail['err'])

    def test_75_probe_records_all_runs_and_warns_only_low_load_over_2s_and_2x_baseline(self):
        """#75：每次测速记 sha/耗时/负载；仅负载 < 核数、耗时 > 2s 且 > 历史基线 2 倍时打 WARN。"""
        runs = [
            # 1) 首次低负载 0.8s：无历史基线 -> info，不 WARN
            dict(status='pass', seconds=0.8, error='', load=[1.0, 1.0, 1.0], load1=1.0, ncpu=10, phases={'other': 0.8}),
            # 2) 低负载 1.9s（>2x 0.8s 但 <=2s）-> info，不 WARN
            dict(status='pass', seconds=1.9, error='', load=[1.2, 1.0, 1.0], load1=1.2, ncpu=10, phases={'other': 1.9}),
            # 3) 高负载 12.0 >= 10 核，耗时 3.5s（>2s 且 >2x）-> info，不 WARN
            dict(status='pass', seconds=3.5, error='', load=[12.0, 10.0, 8.0], load1=12.0, ncpu=10, phases={'other': 3.5}),
            # 4) 低负载 2.5s（>2s，但历史低负载中位基线 median(0.8, 1.9)=1.35s，2.5 <= 2.7）-> info，不 WARN
            dict(status='pass', seconds=2.5, error='', load=[2.0, 1.5, 1.0], load1=2.0, ncpu=10, phases={'other': 2.5}),
            # 5) 低负载 4.0s（<10 核、>2s、且 > 2 * median(0.8, 1.9, 2.5)=3.8s）-> WARN！
            dict(status='pass', seconds=4.0, error='', load=[2.0, 1.5, 1.0], load1=2.0, ncpu=10, phases={'other': 4.0}),
        ]
        results = []
        with mock.patch.object(studio, '_run_probe_once', side_effect=runs):
            for idx in range(len(runs)):
                r = studio.state_probe(self.repo, limit=60, sha=f'aaaa000{idx}' + '0' * 32)
                results.append(r)

        self.assertEqual([r['warn'] for r in results], [False, False, False, False, True])
        self.assertNotIn('WARN', studio._probe_text(results[2]))
        self.assertIn('WARN', studio._probe_text(results[4]))

        rows = self.conn.execute(
            'SELECT level, value, detail FROM events WHERE kind="state-probe" ORDER BY id'
        ).fetchall()
        self.assertEqual(len(rows), 5)
        self.assertEqual([row[0] for row in rows], ['info', 'info', 'info', 'info', 'warn'])
        for idx, (_, val, raw) in enumerate(rows):
            d = json.loads(raw)
            self.assertEqual(d['sha'], f'aaaa000{idx}0000')
            self.assertAlmostEqual(val, runs[idx]['seconds'], places=3)
            self.assertEqual(d['load'], runs[idx]['load'])
            self.assertEqual(d['ncpu'], 10)
        self.assertAlmostEqual(json.loads(rows[4][2])['baseline_seconds'], 1.9, places=3)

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
