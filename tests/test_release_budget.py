"""回放发布日志和门禁决定，不启动新服务或触碰真实工作区。"""
import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import studio

# 事故 42 日志节选，保留运行器的舍入值和精确值。
SLOW = """Ran 1318 tests（113 个模块，并发上限 4，nice 10）
慢用例（单个超过 5 秒，11 个）：test_stable_runtime.TestStableRuntime.test_legacy_snapshot_fallback_reads_workspace_docs_and_start_sh_auto_upgrades 12.5s
全量单测耗时 183 秒（上限 180 秒；load 27.6，10 核）
WARN 全量单测 183 秒，超过 180 秒规定：交付前先把慢用例提速，或者看看负载是不是太高
OK
全量单测耗时 183.147 秒，超过 180 秒，未达标"""


class ReleaseBudget(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(contextlib.ExitStack())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))

        def worktree(*_):
            wt = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=self.root))) / 'wt'
            (wt / '.mashu').mkdir(parents=True)
            (wt / '.mashu/check.sh').touch()
            return contextlib.nullcontext(wt)

        stack.enter_context(mock.patch.object(studio, 'HOME', self.root))
        stack.enter_context(mock.patch.object(studio, '_temp_worktree',
                                             side_effect=worktree))
        stack.enter_context(mock.patch.object(studio, '_invariants_gate', return_value=0))
        stack.enter_context(mock.patch.object(studio, '_timed_release_probe',
                                             return_value={'status': 'pass', 'seconds': 1.1}))
        self.event = stack.enter_context(mock.patch.object(studio, 'log_event'))
        self.exec = stack.enter_context(mock.patch.object(studio, 'run_check_script'))

    def run_gate(self, result):
        def fake(sh, wt, env, *args, **kw):
            code, status, out = result
            if status:
                Path(env['MASHU_CHECK_METRICS_FILE']).write_text(json.dumps(dict(
                    suite_seconds=183.147 if status == 'over_budget' else 17, status=status,
                    reported_at=studio.time.time(), queue_seconds=0.1)))
            return code, out, ''
        self.exec.side_effect = fake
        return studio.release_gate(self.root, 'a' * 40, 'b' * 40, full=True, wait_load=False)

    def test_incident_summary(self):
        for out in (SLOW, 'OK\n全量单测耗时 183.147 秒，超过 180 秒，未达标'):
            msg, _, _, _ = studio.release_fail_detail('a' * 40, out, '发布前检查未通过')
            self.assertIn('耗时超限', msg.splitlines()[0])
            self.assertIn('183.147', msg.splitlines()[0])
            if out == SLOW:
                self.assertIn('27.6', msg.splitlines()[0])
        self.assertEqual(studio.slow_test_count(SLOW), 11)

    def test_failure_reaches_event_and_notification(self):
        with mock.patch.object(studio, 'release_flaky_rerun', return_value=None), \
                mock.patch.object(studio, 'runtime_info', return_value={'sha': 'b' * 40}), \
                mock.patch.object(studio, 'release_request_reports', return_value=[]), \
                mock.patch.object(studio, 'notify_release') as notify:
            for result, kind, text in [
                ((1, 'failed', 'FAIL: test_x (test_mod.Test)'), 'tests', 'test_mod.Test.test_x'),
                ((1, 'over_budget', SLOW), 'over_budget', '183.147 秒 > 180 秒'),
                ((1, 'failed', 'opaque error\ntoken=fixture-secret'), 'unknown', 'opaque error'),
            ]:
                with self.subTest(kind=kind):
                    self.event.reset_mock()
                    notify.reset_mock()
                    with mock.patch.object(studio, 'release_runtime', side_effect=lambda *_: self.run_gate(result)):
                        with self.assertRaises(studio.MashuError):
                            studio._release_logged(mock.sentinel.conn)
                    notify.assert_called_once()
                    self.assertIn(text, notify.call_args.args[3])
                    self.assertNotIn('fixture-secret', notify.call_args.args[3])
                    self.assertIn(studio.CHECK_REASONS[kind], notify.call_args.args[3].splitlines()[0])
                    self.event.assert_called_once()
                    self.assertEqual(self.event.call_args.args[1], 'release-fail')
                    detail = self.event.call_args.kwargs
                    self.assertEqual(detail['category'], kind)
                    if kind == 'tests':
                        self.assertEqual(detail['failed_ids'], [text])
                    if kind == 'over_budget':
                        self.assertEqual(detail['slow_count'], 11)
                        self.assertEqual(detail['suite_seconds'], 183.147)

    def test_slow_success_does_not_mask_following_failure(self):
        warning = 'OK\nWARN 全量单测通过，用时 183.147 秒，超过参考时间 180 秒'
        self.run_gate((0, 'over_budget', warning))
        self.assertEqual(self.exec.call_count, 1)
        with self.assertRaises(studio.MashuError) as err:
            self.run_gate((1, 'over_budget', warning + '\nPermissionError: docs'))
        self.assertEqual(err.exception.data['category'], 'environment')

    def test_failure_priority(self):
        for out, rc, kind in [('FAIL: test_x (test_mod.Test)\n' + SLOW, 1, 'tests'),
                              ('', 124, 'timeout'), ('Killed', 137, 'killed'), ('', -9, 'killed'),
                              ('ModuleNotFoundError: no module', 1, 'environment'), ('other', 1, 'unknown')]:
            self.assertEqual(studio.release_failure_kind(out, rc), kind)
