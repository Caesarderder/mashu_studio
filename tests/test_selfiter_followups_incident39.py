"""#53 跟进（事故 #39，自迭代 #241–#243）的守护测试：每条都在修复前的代码上能复现原问题。

#241 all_feature_commits 按 main HEAD 增量计算并落盘，发布切换后预热 —— CommitIndexIncrementalTest
#242 同一个 sha 只因测速失败重发时复用上次全量测试结果          —— ReleaseCheckReuseTest
#243 release-fail 事件结构化写出 phases/baseline/retest/load/缓存命中数 —— ReleaseFailEventFieldsTest
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_stable_runtime import StableRuntimeBase, _commit_all, _git
import studio


class CommitIndexIncrementalTest(unittest.TestCase):
    """#241：事故 #39 里 all_feature_commits 占 5 秒——main 每前进一次，每个功能都对全部历史重跑一遍 git log --grep。"""
    N = 25                      # 功能数

    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix='mashu-241-tmpl-')).resolve()
        cls.tmpl = cls.base / 'tmpl'
        cls.tmpl.mkdir()
        _git(cls.tmpl, 'init', '-q', '-b', 'main')
        for i in range(1, cls.N + 1):                               # 每个功能一个带标签的提交，中间夹杂无标签提交
            (cls.tmpl / f'f{i}').write_text('x')
            _commit_all(cls.tmpl, f'[tfilm#{i}] feature {i}')
            (cls.tmpl / 'noise').write_text(str(i))
            _commit_all(cls.tmpl, f'noise {i}')
        cls.keys = [f'{i}-feat' for i in range(1, cls.N + 1)]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='mashu-241-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / 'repo'
        subprocess.run(['git', 'clone', '-q', '--local', str(self.tmpl), str(self.repo)], check=True, capture_output=True)
        self.f = {'id': 'tfilm', 'path': str(self.repo)}
        for d in self._caches():
            d.clear()
        self.addCleanup(self._clear)
        studio._GIT_DISK['loaded'] = True
        for target, kw in (('HOME', None),):
            p = mock.patch.object(studio, 'HOME', self.tmp / 'state')
            p.start()
            self.addCleanup(p.stop)
        for target, val in (('seq_state', {}), ('feature_git_repos', [self.repo])):
            p = mock.patch.object(studio, target, return_value=val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'MASHU_NO_BG_REFRESH': '1'})
        p.start()
        self.addCleanup(p.stop)

    def _caches(self):
        return (studio._FEATURE_COMMITS_CACHE, studio._FEATURE_COMMITS_SIG, getattr(studio, '_COMMIT_INDEX', {}))   # 旧代码没有索引，也要能跑出「原问题」

    def _clear(self):
        for d in self._caches():
            d.clear()
        studio._GIT_DISK['loaded'] = False

    def _all(self):
        return {k: studio.all_feature_commits(self.f, k, deep=False) for k in self.keys}

    def _count_git(self):
        calls = []
        real = subprocess.run

        def spy(args, *a, **kw):
            if isinstance(args, (list, tuple)) and args and args[0] == 'git':
                calls.append(list(args))
            return real(args, *a, **kw)
        p = mock.patch.object(studio.subprocess, 'run', side_effect=spy)
        p.start()
        self.addCleanup(p.stop)
        return calls

    def test_main_advance_costs_constant_git_calls_not_one_scan_per_feature(self):
        first = self._all()
        self.assertTrue(all(len(v) == 1 for v in first.values()))
        (self.repo / 'new').write_text('n')
        sha_new = _commit_all(self.repo, '[tfilm#5] follow-up on feature 5')       # main 前进一个提交
        studio._FEATURE_COMMITS_CACHE.clear()                                       # HEAD 变了，所有功能的 commits 缓存都作废
        studio._FEATURE_COMMITS_SIG.clear()
        calls = self._count_git()
        second = self._all()
        self.assertLessEqual(len(calls), 3, f'git 调用次数应与功能数无关，实际 {len(calls)} 次：{calls[:3]}')
        self.assertEqual(second['5-feat'][0], sha_new)
        self.assertEqual(len(second['5-feat']), 2)
        for k in self.keys:
            if k != '5-feat':
                self.assertEqual(second[k], first[k])

    def test_unchanged_head_costs_no_git_even_for_fresh_feature_caches(self):
        self._all()
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._FEATURE_COMMITS_SIG.clear()
        calls = self._count_git()
        self._all()
        self.assertEqual(calls, [], 'HEAD 没动，索引命中，不该起 git')

    def test_rewritten_history_rebuilds_instead_of_serving_stale(self):
        self._all()
        _git(self.repo, 'reset', '-q', '--hard', 'HEAD~2')                          # 回退：旧 HEAD 不是新 HEAD 的祖先
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._FEATURE_COMMITS_SIG.clear()
        got = self._all()
        self.assertEqual(got[f'{self.N}-feat'], [])                                 # 最后一个功能的提交被回退掉
        self.assertEqual(len(got['1-feat']), 1)

    def test_index_survives_new_process_and_matches_per_feature_git_log(self):
        self._all()
        for d in self._caches():
            d.clear()                                                               # 模拟新进程：内存全空
        studio._GIT_DISK['loaded'] = True
        calls = self._count_git()
        got = self._all()
        self.assertEqual(calls, [], '索引落盘了，新进程不用再扫历史')
        want = _git(self.repo, 'log', '-F', '--grep=[tfilm#7]', '--format=%H').split()
        self.assertEqual(got['7-feat'], want)

    def test_first_request_after_release_switch_hits_cache(self):
        """发布切换后：main 已前进，发布流程预热（落盘），新服务进程第一次请求不起 git。"""
        self._all()
        (self.repo / 'new').write_text('n')
        sha_new = _commit_all(self.repo, '[tfilm#9] landed right before release')
        f = self.f
        with mock.patch.object(studio, 'films', return_value=[f]), \
                mock.patch.object(studio, 'sequences', return_value=[{'key': k} for k in self.keys]):
            self.assertEqual(getattr(studio, 'prewarm_feature_commits', lambda conn: 0)(object()), self.N)
        for d in self._caches():
            d.clear()                                                               # 新服务进程
        studio._GIT_DISK['loaded'] = False                                          # 从 state/cache 读
        calls = self._count_git()
        got = self._all()
        self.assertEqual(calls, [], f'预热后第一次请求应命中缓存，实际起了 {len(calls)} 次 git')
        self.assertEqual(got['9-feat'][0], sha_new)

    def test_commit_index_tick_follows_head_in_background(self):
        self._all()
        (self.repo / 'new').write_text('n')
        _commit_all(self.repo, '[tfilm#3] more')
        calls = self._count_git()
        self.assertEqual(getattr(studio, 'commit_index_tick', lambda force=False: 0)(force=True), 1)
        self.assertLessEqual(len(calls), 2)
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._FEATURE_COMMITS_SIG.clear()
        calls.clear()
        self._all()
        self.assertEqual(calls, [], 'tick 已经追上 HEAD，请求线程不再起 git')


def _probe_ok(secs=1.0):
    return dict(status='pass', seconds=secs, error='', load=[1.0, 1.0, 1.0], load1=1.0, ncpu=10, phases={'other': secs}, cache={})


class ReleaseCheckReuseTest(StableRuntimeBase):
    """#242：12-12 73ce6c5 发布两次都是单测通过、测速失败，第二次又白跑了十几分钟全量。"""

    def setUp(self):
        super().setUp()
        studio.release_runtime(self.conn, restart=False)              # 线上先有一个基线版本
        self.count = self.tmp / 'check-count'
        self.count.write_text('')
        self.mode = self.tmp / 'check-mode'
        self.mode.write_text('pass')
        (self.repo / '.mashu').mkdir(exist_ok=True)
        (self.repo / '.mashu' / 'check.sh').write_text(
            f'#!/usr/bin/env bash\necho run >> {self.count}\n[ "$(cat {self.mode})" = pass ]\n')
        (self.repo / 'mashu' / 'note.txt').write_text('v2\n')
        self.v2 = _commit_all(self.repo, 'v2 with counting check')
        self.probes = []

    def _checks(self):
        return len(self.count.read_text().split())

    def _release(self, sha, probe_fails):
        def gate(code_dir, target_sha, cur_sha=None):
            self.probes.append(target_sha)
            if probe_fails:
                studio.fail('check_failed', '测速超限', exit_code=studio.EXIT_RULE, data={'sha': target_sha, 'step': '发布前测速'})
            return _probe_ok()
        with mock.patch.object(studio, '_probe_gate', side_effect=gate):
            return studio.release_logged(self.conn, actor='executive', entry='cli', sha=sha, restart=False)

    def test_same_sha_retry_cannot_reuse_sha_only_pass(self):
        with self.assertRaises(studio.MashuError):
            self._release(self.v2, probe_fails=True)
        self.assertEqual(self._checks(), 1)
        res = self._release(self.v2, probe_fails=False)
        self.assertEqual(self._checks(), 2, '缺少环境指纹，不能按 SHA 沿用上次检查')
        self.assertEqual(self.probes, [self.v2, self.v2], '测速每次都要重跑')
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), self.v2)
        self.assertFalse(any('沿用' in x for x in res['checks_ran']))

    def test_new_sha_reruns_full_check(self):
        with self.assertRaises(studio.MashuError):
            self._release(self.v2, probe_fails=True)
        (self.repo / 'mashu' / 'note.txt').write_text('v3\n')
        v3 = _commit_all(self.repo, 'v3')
        self._release(v3, probe_fails=False)
        self.assertEqual(self._checks(), 2)

    def test_previous_check_failure_reruns_full_check(self):
        self.mode.write_text('fail')
        with self.assertRaises(studio.MashuError) as ctx:
            self._release(self.v2, probe_fails=False)
        self.assertEqual(ctx.exception.data.get('returncode'), 1)
        self.assertEqual(self.probes, [], '单测没过，不该走到测速')
        self.mode.write_text('pass')
        self._release(self.v2, probe_fails=False)
        self.assertEqual(self._checks(), 2, '上次单测失败，必须重跑全量')

    def test_expired_pass_reruns_full_check(self):
        with self.assertRaises(studio.MashuError):
            self._release(self.v2, probe_fails=True)
        studio.release_check_remember(self.v2, 1.0)  # 模拟旧版持久化记录
        d = studio._check_pass_read()
        d[self.v2]['ts'] -= 13 * 3600
        studio._check_pass_file().write_text(json.dumps(d))
        self._release(self.v2, probe_fails=False)
        self.assertEqual(self._checks(), 2)


class ReleaseFailEventFieldsTest(StableRuntimeBase):
    """#243：release-fail 事件要能直接看出慢在哪——分段耗时、线上基线、复测、负载、缓存命中数，类型固定。"""

    def _fail_event(self):
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'note.txt').write_text('v2\n')
        v2 = _commit_all(self.repo, 'v2')
        base_dir = (self.home / 'runtime').resolve()
        cache = {'commits': dict(hit=3, miss=60, miss_secs=4.9), 'repos': dict(hit=80, miss=2, miss_secs=0.1)}

        def fake(code_dir, ph, limit):
            if Path(code_dir).resolve() == base_dir:
                return dict(_probe_ok(1.5), phases={'all_feature_commits': 0.001, 'other': 1.4}, cache={'commits': dict(hit=90, miss=0, miss_secs=0.0)})
            return dict(status='slow', seconds=7.2, error='', load=[10.9, 10.3, 8.9], load1=10.9, ncpu=10,
                        phases={'all_feature_commits': 5.4, 'other': 1.0}, cache=cache)

        with mock.patch.object(studio, '_run_probe_once', side_effect=fake), \
                mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 5}), \
                mock.patch.object(studio, '_release_load_enabled', return_value=False):
            with self.assertRaises(studio.MashuError):
                studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        row = self.conn.execute('SELECT detail FROM events WHERE kind="release-fail" ORDER BY id DESC LIMIT 1').fetchone()
        return json.loads(row[0])

    def test_event_detail_has_all_structured_fields_with_right_types(self):
        d = self._fail_event()
        self.assertIsInstance(d['phases'], dict)
        self.assertGreater(d['phases']['all_feature_commits'], 5)
        self.assertIsInstance(d['load'], list)
        self.assertEqual(len(d['load']), 3)
        self.assertIsInstance(d['ncpu'], int)
        for k in ('baseline', 'retest'):
            self.assertIsInstance(d[k], dict, k)
            self.assertIsInstance(d[k]['seconds'], (int, float), k)
            self.assertIsInstance(d[k]['phases'], dict, k)
            self.assertIsInstance(d[k]['load'], list, k)
        self.assertIsInstance(d['cache'], dict)
        self.assertEqual(d['cache']['commits'], dict(hit=3, miss=60, miss_secs=4.9))
        self.assertEqual((d['cache_hit'], d['cache_miss']), (83, 62))
        self.assertEqual(d['baseline']['cache']['commits']['hit'], 90)           # 基线的命中数也在，一眼能对比

    def test_real_probe_reports_cache_counters(self):
        """测速子进程真的把缓存命中数打出来（线上旧版本没有插桩时留空，不报错）。"""
        self.real_probe()        # #59：StableRuntimeBase 默认假测速，这里测的就是真测速子进程
        r = studio.state_probe(self.repo, limit=120, record=False)
        self.assertEqual(r['status'], 'pass', r)
        self.assertIsInstance(r['cache'], dict)
        self.assertIn('other', r['phases'])


if __name__ == '__main__':
    unittest.main()
