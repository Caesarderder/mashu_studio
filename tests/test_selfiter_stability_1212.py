"""#53 自迭代①稳定性：commits 按仓库 HEAD 缓存、发布门禁看负载与偶发失败、磁盘两档预警、tmux 放不下自愈。

全部用注入的假 load / 假计时 / 假测试结果 / 假 disk_usage / 假 tmux（#202、#156）：
不读真实负载，不连真库，不碰默认 tmux socket。
"""
import collections
import datetime
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_stable_runtime import StableRuntimeBase, _commit_all, _git
import studio


class FakeClock:
    """假时钟：sleep 只推进假时间，不真等。"""

    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def load_seq(values, ncpu=10):
    """假 load：依次返回 values 里的 1 分钟负载，用完后一直返回最后一个。"""
    it = iter(values)
    last = [values[-1]]

    def fn():
        try:
            last[0] = next(it)
        except StopIteration:
            pass
        return last[0], last[0], last[0], ncpu
    return fn


class HooksMixin:
    def _hooks(self, **kw):
        saved = dict(studio._RELEASE_HOOKS)
        self.addCleanup(lambda: studio._RELEASE_HOOKS.update(saved))
        studio._RELEASE_HOOKS.update(kw)


# ---------- 1. all_feature_commits 按 HEAD 缓存 ----------

class CommitsHeadCacheTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix='mashu-53-')).resolve()
        self.addCleanup(__import__('shutil').rmtree, self.tmp, True)
        self.repo = self.tmp / 'r'
        self.repo.mkdir()
        _git(self.repo, 'init', '-q', '-b', 'main')
        (self.repo / 'a').write_text('1')
        self.sha1 = _commit_all(self.repo, '[t#1] first')
        self.f, self.key = {'id': 'tfilm', 'path': str(self.repo)}, 'k53'
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._FEATURE_COMMITS_SIG.clear()
        studio._GIT_DISK['loaded'] = True            # 不读真实 state/cache
        self.calls = []

        def fake_entries(f, key, since=None, deep=True):
            self.calls.append(1)
            return [(self.repo, x, 's') for x in _git(self.repo, 'log', '--format=%H').split()]
        for target, val in (('seq_state', {}), ('feature_git_repos', [self.repo])):
            p = mock.patch.object(studio, target, return_value=val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(studio, 'feature_commit_entries', side_effect=fake_entries)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'MASHU_NO_BG_REFRESH': '1'})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(studio, '_git_disk_save')
        p.start()
        self.addCleanup(p.stop)

    def _expire(self):
        ck = (self.f['id'], self.key, False)
        ts, val = studio._FEATURE_COMMITS_CACHE[ck]
        studio._FEATURE_COMMITS_CACHE[ck] = (ts - studio._FEATURE_COMMITS_TTL - 5, val)

    def test_head_unchanged_second_request_does_not_call_git(self):
        first = studio.all_feature_commits(self.f, self.key, deep=False)
        self.assertEqual(first, [self.sha1])
        self.assertEqual(len(self.calls), 1)
        self._expire()                                    # TTL 过了，但 HEAD 没动
        with mock.patch.object(studio.subprocess, 'run', side_effect=AssertionError('不该起 git 子进程')):
            second = studio.all_feature_commits(self.f, self.key, deep=False)
        self.assertEqual(second, first)
        self.assertEqual(len(self.calls), 1, 'HEAD 没变，不该重算 commits')
        # 续期了：紧接着再取仍然不重算
        studio.all_feature_commits(self.f, self.key, deep=False)
        self.assertEqual(len(self.calls), 1)

    def test_head_moved_recomputes(self):
        studio.all_feature_commits(self.f, self.key, deep=False)
        (self.repo / 'b').write_text('2')
        sha2 = _commit_all(self.repo, '[t#1] second')
        self._expire()
        got = studio.all_feature_commits(self.f, self.key, deep=False)
        self.assertEqual(len(self.calls), 2)
        self.assertIn(sha2, got)

    def test_repo_head_sig_reads_branch_worktree_and_packed_refs(self):
        self.assertEqual(studio._repo_head_sig(self.repo), self.sha1)
        wt = self.tmp / 'wt'
        _git(self.repo, 'worktree', 'add', '-q', '-b', 'feat', str(wt))
        (wt / 'c').write_text('3')
        sha_w = _commit_all(wt, '[t#1] in worktree')
        self.assertEqual(studio._repo_head_sig(wt), sha_w)           # worktree：.git 是文件，分支引用在主仓库
        self.assertEqual(studio._repo_head_sig(self.repo), self.sha1)
        _git(self.repo, 'pack-refs', '--all')
        self.assertEqual(studio._repo_head_sig(wt), sha_w)           # 引用被打包进 packed-refs
        self.assertIsNone(studio._repo_head_sig(self.tmp / 'nope'))

    def test_unreadable_head_never_reuses_cache(self):
        studio.all_feature_commits(self.f, self.key, deep=False)
        self._expire()
        with mock.patch.object(studio, '_repo_head_sig', return_value=None):
            studio.all_feature_commits(self.f, self.key, deep=False)
        self.assertEqual(len(self.calls), 2)


# ---------- 2. 发布门禁看负载、偶发失败分清 ----------

class ReleaseLoadWaitTest(unittest.TestCase, HooksMixin):
    def test_load_drops_during_wait(self):
        fc = FakeClock()
        self._hooks(load=load_seq([30, 28, 12]), sleep=fc.sleep, clock=fc.clock)
        w = studio.release_load_wait()                          # 10 核 × 1.5 = 15
        self.assertTrue(w['ok'])
        self.assertEqual(fc.sleeps, [60, 60])
        self.assertEqual(w['waited'], 120)

    def test_still_high_after_ten_minutes_gives_up(self):
        fc = FakeClock()
        self._hooks(load=load_seq([30]), sleep=fc.sleep, clock=fc.clock)
        w = studio.release_load_wait()
        self.assertFalse(w['ok'])
        self.assertEqual(len(fc.sleeps), 10)                    # 每分钟看一次，最多等 10 分钟
        self.assertEqual(w['waited'], 600)

    def test_configurable_factor_and_wait(self):
        fc = FakeClock()
        self._hooks(load=load_seq([30]), sleep=fc.sleep, clock=fc.clock)
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_load_wait_minutes': 2, 'release_load_factor': 4}):
            w = studio.release_load_wait()                      # 10 核 × 4 = 40，30 不算高
        self.assertTrue(w['ok'])
        self.assertEqual(fc.sleeps, [])


class ReleaseDeferTest(StableRuntimeBase, HooksMixin):
    def _new_commit(self):
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'note.txt').write_text('v2\n')
        return _commit_all(self.repo, 'v2')

    def test_high_load_defers_without_recording_failure_and_retries_once(self):
        v2 = self._new_commit()
        fc = FakeClock()
        self._hooks(load=load_seq([40]), sleep=fc.sleep, clock=fc.clock)
        with self.assertRaises(studio.MashuError) as ctx:
            studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        self.assertEqual(ctx.exception.code, 'release_deferred')
        self.assertIn('负载高，已推迟', str(ctx.exception))
        # 不记为发布失败，也没有切换版本
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM events WHERE kind="release-fail"').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM events WHERE kind="release-deferred"').fetchone()[0], 1)
        self.assertNotEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), v2)
        dfr = studio.read_runtime_meta()[studio.RELEASE_DEFERRED_KEY]
        self.assertEqual((dfr['sha'], dfr['retried']), (v2, False))
        # 负载还高：不重试
        spawned = []
        self._hooks(load=load_seq([40]), spawn=lambda sha, why: spawned.append(sha))
        self.assertIsNone(studio.release_deferred_tick(self.conn))
        self.assertEqual(spawned, [])
        # 负载降下来：自动重试一次
        self._hooks(load=load_seq([3]), spawn=lambda sha, why: spawned.append((sha, why)))
        self.assertEqual(studio.release_deferred_tick(self.conn), 'retry')
        self.assertEqual(spawned[0][0], v2)
        self.assertIn('负载降下来后自动重试', spawned[0][1])
        # 不会第二次重试；记录保留（retried=True），好让重试再被推迟时不被重置
        self.assertIsNone(studio.release_deferred_tick(self.conn))
        self.assertEqual(len(spawned), 1)
        self.assertTrue(studio.read_runtime_meta()[studio.RELEASE_DEFERRED_KEY]['retried'])

    def test_deferred_again_after_retry_is_not_retried_again(self):
        v2 = self._new_commit()
        fc = FakeClock()
        self._hooks(load=load_seq([40]), sleep=fc.sleep, clock=fc.clock, spawn=lambda *a: None)
        with self.assertRaises(studio.MashuError):
            studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        self._hooks(load=load_seq([3]))
        self.assertEqual(studio.release_deferred_tick(self.conn), 'retry')
        self._hooks(load=load_seq([40]))
        with self.assertRaises(studio.MashuError):                 # 重试时又碰上高负载
            studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        self.assertTrue(studio.read_runtime_meta()[studio.RELEASE_DEFERRED_KEY]['retried'])
        self._hooks(load=load_seq([3]), spawn=lambda *a: self.fail('已重试过一次，不该再重试'))
        self.assertIsNone(studio.release_deferred_tick(self.conn))

    def test_repeated_defer_and_tick_cycles_spawn_exactly_once(self):
        """评审第 1 条（无限重试）：推迟 → tick 重试 → 重试又被推迟 → tick …… 反复跑多轮，只能起一次。"""
        v2 = self._new_commit()
        spawned = []
        fc = FakeClock()
        self._hooks(load=load_seq([40]), sleep=fc.sleep, clock=fc.clock)
        with self.assertRaises(studio.MashuError):
            studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        for _ in range(5):
            self._hooks(load=load_seq([3]), spawn=lambda sha, why: spawned.append(sha))
            studio.release_deferred_tick(self.conn)             # 真实 tick 的一拍
            self._hooks(load=load_seq([40]), sleep=fc.sleep, clock=fc.clock)
            with self.assertRaises(studio.MashuError):          # 重试进程又被推迟，重新写记录
                studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        self.assertEqual(spawned, [v2])
        self.assertTrue(studio.read_runtime_meta()[studio.RELEASE_DEFERRED_KEY]['retried'])

    def _tick_with_lock_held(self):
        """另一个进程（这里用另一个 fd）握着 .release.lock 时，tick 要在 3 秒内返回。返回 (tick 结果, 是否卡住)。"""
        out = []
        lf = open(self.home / '.release.lock', 'a')
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            t = threading.Thread(target=lambda: out.append(studio.release_deferred_tick(self.conn)), daemon=True)
            t.start()
            t.join(3)
            stuck = t.is_alive()
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)
            lf.close()
        if stuck:
            t.join(10)
        return (out[0] if out else None), stuck

    def test_tick_does_not_block_while_retry_holds_release_lock(self):
        """评审第 1 条（tick 被卡住）：重试进程整个门禁期间握着 .release.lock，tick 不能等它。"""
        v2 = self._new_commit()
        studio._set_runtime_meta(**{studio.RELEASE_DEFERRED_KEY: dict(sha=v2, at=time.time(), retried=True, retry_at=time.time())})
        self._hooks(load=load_seq([3]), spawn=lambda *a: self.fail('不该重试'))
        res, stuck = self._tick_with_lock_held()
        self.assertFalse(stuck, 'tick 被 .release.lock 卡住了')
        self.assertIsNone(res)
        self.assertTrue(studio.read_runtime_meta()[studio.RELEASE_DEFERRED_KEY]['retried'])     # 记录没丢

    def test_tick_does_not_block_when_marking_retry_and_retries_next_beat(self):
        v2 = self._new_commit()
        studio._set_runtime_meta(**{studio.RELEASE_DEFERRED_KEY: dict(sha=v2, at=time.time(), retried=False)})
        spawned = []
        self._hooks(load=load_seq([3]), spawn=lambda sha, why: spawned.append(sha))
        res, stuck = self._tick_with_lock_held()
        self.assertFalse(stuck, 'tick 被 .release.lock 卡住了')
        self.assertIsNone(res)
        self.assertEqual(spawned, [])                            # 没拿到锁就不起进程（否则会先起后记）
        self.assertEqual(studio.release_deferred_tick(self.conn), 'retry')    # 锁空出来下一拍照常
        self.assertEqual(spawned, [v2])

    def test_dry_run_never_waits_for_load(self):
        v2 = self._new_commit()
        self._hooks(load=load_seq([99]), sleep=lambda s: self.fail('演练不该等负载'))
        res = studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False, dry_run=True, check=False)
        self.assertTrue(res['dry_run'])

    def test_normal_load_releases(self):
        v2 = self._new_commit()
        self._hooks(load=load_seq([2]))
        res = studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False, check=False)
        self.assertEqual(res['sha'], v2)

    def test_expired_request_dropped(self):
        v2 = self._new_commit()
        studio._set_runtime_meta(**{studio.RELEASE_DEFERRED_KEY: dict(sha=v2, at=time.time() - 4 * 3600, retried=False)})
        self._hooks(load=load_seq([1]), spawn=lambda *a: self.fail('过期请求不该重试'))
        self.assertEqual(studio.release_deferred_tick(self.conn), 'dropped')


def _probe_res(status, verdict='', retest=None, seconds=6.0):
    return dict(status=status, seconds=seconds, limit=5.0, error='', code='x', sha='abc', load=[20, 20, 20], load1=20, ncpu=10,
                phases={}, verdict=verdict, baseline=dict(status='slow'), retest=retest, baseline_seconds=None, warn=False)


class ProbeRetestTest(StableRuntimeBase, HooksMixin):
    both_slow = '新旧都慢'                                  # 基线自己也慢（机器真忙）：先等负载
    recovered = '新旧都慢（偶发波动，复测已回落）'              # 基线正常、复测回落：不看 load，直接复测一次

    def test_both_slow_and_retest_recovered_waits_then_retests_once(self):   # 基线也慢才等负载
        fc = FakeClock()
        self._hooks(load=load_seq([30, 8]), sleep=fc.sleep, clock=fc.clock)
        seq = [_probe_res('slow', self.both_slow, retest=dict(status='pass', seconds=2.0)), _probe_res('pass', seconds=2.2)]
        with mock.patch.object(studio, 'state_probe', side_effect=seq) as sp:
            r = studio._probe_gate(self.repo, 'f' * 40, cur_sha='e' * 40)
        self.assertEqual(sp.call_count, 2)
        self.assertEqual(r['status'], 'pass')
        self.assertEqual(r['auto_retest']['first_seconds'], 6.0)
        self.assertEqual(fc.sleeps, [60])

    def test_retest_still_slow_fails_with_note(self):
        fc = FakeClock()
        self._hooks(load=load_seq([5]), sleep=fc.sleep, clock=fc.clock)
        seq = [_probe_res('slow', self.both_slow, retest=dict(status='pass', seconds=2.0)),
               _probe_res('slow', '新旧都慢', retest=dict(status='slow'))]
        with mock.patch.object(studio, 'state_probe', side_effect=seq):
            with self.assertRaises(studio.MashuError) as ctx:
                studio._probe_gate(self.repo, 'f' * 40, cur_sha='e' * 40)
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertIn('自动复测一次', str(ctx.exception))
        self.assertIsNotNone(ctx.exception.data['auto_retest'])

    def test_load_never_drops_defers_not_fails(self):
        fc = FakeClock()
        self._hooks(load=load_seq([50]), sleep=fc.sleep, clock=fc.clock)
        seq = [_probe_res('slow', self.both_slow, retest=dict(status='pass', seconds=2.0))]
        with mock.patch.object(studio, 'state_probe', side_effect=seq) as sp:
            with self.assertRaises(studio.MashuError) as ctx:
                studio._probe_gate(self.repo, 'f' * 40, cur_sha='e' * 40)
        self.assertEqual(ctx.exception.code, 'release_deferred')
        self.assertEqual(sp.call_count, 1)

    def test_recovered_baseline_skips_load_check_and_retests_once(self):
        # 基线已回落正常：load 再高也不推迟、不等，直接复测一次，以复测为准（且复测要先预热）
        self._hooks(load=load_seq([50]), sleep=lambda s: self.fail('基线已回落，不该等负载'))
        seq = [_probe_res('slow', self.recovered, retest=dict(status='pass', seconds=2.0)), _probe_res('pass', seconds=1.6)]
        with mock.patch.object(studio, 'state_probe', side_effect=seq) as sp:
            r = studio._probe_gate(self.repo, 'f' * 40, cur_sha='e' * 40)
        self.assertEqual(sp.call_count, 2)
        self.assertTrue(sp.call_args_list[1].kwargs.get('warm'))
        self.assertFalse(sp.call_args_list[0].kwargs.get('warm'))
        self.assertEqual(r['status'], 'pass')

    def test_recovered_retest_slow_again_fails_without_third_run(self):
        self._hooks(load=load_seq([1]))
        seq = [_probe_res('slow', self.recovered, retest=dict(status='pass', seconds=2.0)),
               _probe_res('slow', '新版独慢', retest=dict(status='slow'))]
        with mock.patch.object(studio, 'state_probe', side_effect=seq) as sp:
            with self.assertRaises(studio.MashuError) as ctx:
                studio._probe_gate(self.repo, 'f' * 40, cur_sha='e' * 40)
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertEqual(sp.call_count, 2)                 # 只复测一次，防止无限重试

    def test_cold_cache_bias_first_run_slow_then_normal_passes(self):
        """12-12 73ce6c5 误拦复现：新代码在每份新数据副本上第一次是冷缓存（6.5s），之后正常（1.6s）；线上基线一直 1.5s。
        修复前：门禁复测又拿到一份冷副本 → 再判失败；修复后：复测先预热再计时 → 通过。"""
        self._hooks(load=load_seq([7.8]), sleep=lambda s: self.fail('不该等'))
        studio.release_runtime(self.conn, actor='executive', restart=False)       # 部署线上基线（runtime 目录）
        base_dir = (self.home / 'runtime').resolve()
        seen = set()                                              # 记哪些数据副本上目标版本已经跑过（缓存变热）
        calls = []

        def fake(code_dir, ph, limit):
            is_base = Path(code_dir).resolve() == base_dir
            calls.append(('base' if is_base else 'new', str(ph)))
            if is_base:
                secs = 1.5
            else:
                secs = 1.6 if str(ph) in seen else 6.5
                seen.add(str(ph))
            return dict(status='pass' if secs <= limit else 'slow', seconds=secs, error='', load=[7.8, 6, 5], load1=7.8,
                        ncpu=10, phases={})

        with mock.patch.object(studio, '_run_probe_once', side_effect=fake), \
                mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 5}):
            r = studio._probe_gate(self.repo, 'f' * 40, cur_sha=self.v1)
        self.assertEqual(r['status'], 'pass')
        self.assertLess(r['seconds'], 2.0)
        self.assertIsNotNone(r['auto_retest'])
        self.assertEqual(r['auto_retest']['first_seconds'], 6.5)

    def test_baseline_gets_warmup_before_timing(self):
        # 对照两边都在热缓存上：基线正式计时前先跑一次预热
        studio.release_runtime(self.conn, actor='executive', restart=False)
        base_dir = (self.home / 'runtime').resolve()
        order = []

        def fake(code_dir, ph, limit):
            who = 'base' if Path(code_dir).resolve() == base_dir else 'new'
            order.append(who)
            secs = 6.0 if order.count('new') == 1 and who == 'new' else 1.0
            return dict(status='pass' if secs <= limit else 'slow', seconds=secs, error='', load=None, load1=None,
                        ncpu=10, phases={})

        with mock.patch.object(studio, '_run_probe_once', side_effect=fake):
            r = studio.state_probe(self.repo, limit=5, sha='f' * 40, baseline_code=self.home / 'runtime', baseline_sha='e' * 40,
                                   record=False)
        self.assertEqual(order, ['new', 'base', 'base', 'new'])
        self.assertEqual(r['baseline']['seconds'], 1.0)

    def test_new_version_alone_slow_still_fails_immediately(self):
        self._hooks(load=load_seq([1]))
        seq = [_probe_res('slow', '新版独慢', retest=dict(status='slow'))]
        with mock.patch.object(studio, 'state_probe', side_effect=seq) as sp:
            with self.assertRaises(studio.MashuError) as ctx:
                studio._probe_gate(self.repo, 'f' * 40, cur_sha='e' * 40)
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertEqual(sp.call_count, 1)


UT_OUT = ('FAIL: test_a (test_mod.TestX.test_a)\n' + '-' * 70 + '\nTraceback (most recent call last):\n  File "x"\nAssertionError: boom\n')


class FlakyRerunTest(StableRuntimeBase, HooksMixin):
    def _run(self, results, out=UT_OUT, load=None):
        calls = []

        def rerun(tid):
            calls.append(tid)
            return results.pop(0)
        self._hooks(rerun=rerun, load=load_seq([load or 7.5]))
        return studio.release_flaky_rerun(self.repo, out, {}), calls

    def test_stable_failure(self):
        fl, calls = self._run([False, False, False])
        self.assertEqual(calls, ['test_mod.TestX.test_a'] * 3)
        self.assertTrue(fl['stable'])
        self.assertIn('稳定失败（3/3 失败）', fl['items'][0]['verdict'])
        self.assertEqual(fl['load'][0], 7.5)                        # 记下当时的 load
        self.assertIn('两种结论都不放行', studio.flaky_text(fl))

    def test_flaky_failure(self):
        fl, _ = self._run([True, False, True])
        self.assertFalse(fl['stable'])
        self.assertIn('偶发', fl['items'][0]['verdict'])
        fl2, _ = self._run([True, True, True])
        self.assertIn('3/3 通过', fl2['items'][0]['verdict'])

    def test_more_than_two_failures_not_rerun(self):
        out = ''.join(f'FAIL: test_{n} (test_mod.TestX.test_{n})\n' for n in 'abc')
        fl, calls = self._run([False] * 9, out=out)
        self.assertIsNone(fl)
        self.assertEqual(calls, [])

    def test_scope_note_uses_changed_test_files(self):
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'tests').mkdir(exist_ok=True)
        (self.repo / 'tests' / 'test_mod.py').write_text('x = 1\n')
        v2 = _commit_all(self.repo, 'touch test')
        self._hooks(rerun=lambda tid: False, load=load_seq([1]))
        fl = studio.release_flaky_rerun(self.repo, UT_OUT, {}, repo=self.repo, target_sha=v2, cur_sha=self.v1)
        self.assertTrue(fl['items'][0]['in_scope'])
        self.assertIn('测试文件在本次改动里', studio.flaky_text(fl))

    def test_release_check_failure_carries_flaky_and_never_passes(self):
        studio.release_runtime(self.conn, restart=False)
        (self.repo / '.mashu' / 'check.sh').write_text(
            '#!/usr/bin/env bash\ncat <<"EOF"\n' + UT_OUT + 'EOF\nexit 1\n')
        v2 = _commit_all(self.repo, 'check fails')
        self._hooks(rerun=lambda tid: False, load=load_seq([1]))
        with self.assertRaises(studio.MashuError) as ctx:
            studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertIn('稳定失败', str(ctx.exception))
        self.assertEqual(ctx.exception.data['flaky']['items'][0]['failed'], 3)
        ev = json.loads(self.conn.execute('SELECT detail FROM events WHERE kind="release-fail" ORDER BY id DESC').fetchone()[0])
        self.assertEqual(ev['flaky']['items'][0]['id'], 'test_mod.TestX.test_a')
        self.assertNotEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), v2)
        # 偶发也一样不放行
        results = iter([True, False, True])
        self._hooks(rerun=lambda tid: next(results))
        with self.assertRaises(studio.MashuError) as ctx2:
            studio.release_logged(self.conn, actor='executive', entry='cli', sha=v2, restart=False)
        self.assertIn('偶发', str(ctx2.exception))
        self.assertNotEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), v2)


# ---------- 3. 磁盘预警 ----------

Usage = collections.namedtuple('Usage', 'total used free')
T0 = 0.0


class DiskGuardTest(StableRuntimeBase):
    def setUp(self):
        super().setUp()
        global T0
        T0 = time.time()
        self.free = [40.0]
        studio._DISK_HOOKS.update(usage=lambda p: Usage(500 * studio.GIB, 0, int(self.free[0] * studio.GIB)),
                                  tmpdirs=[str(self.tmp / 'systmp')])
        self.addCleanup(studio._DISK_HOOKS.update, usage=None, tmpdirs=None)
        studio._DISK['at'] = 0.0
        (self.tmp / 'systmp').mkdir()
        old = time.time() - 9 * 86400
        # 白名单：state/browser/*-shots；非白名单：uploads、browser 下的 .md
        self.old_shots = self.home / 'browser' / '20261101-shots'
        self.new_shots = self.home / 'browser' / '20261211-shots'
        for d in (self.old_shots, self.new_shots):
            d.mkdir(parents=True)
            (d / 'f.png').write_bytes(b'x' * 2048)
        os.utime(self.old_shots, (old, old))
        self.report = self.home / 'browser' / 'old.md'
        self.report.write_text('keep')
        os.utime(self.report, (old, old))
        (self.home / 'uploads').mkdir()
        (self.home / 'uploads' / 'big.bin').write_bytes(b'y' * 4096)
        os.utime(self.home / 'uploads', (old, old))
        self.tmp_old = self.tmp / 'systmp' / 'mashu-state-probe-abc'
        self.tmp_old.mkdir()
        (self.tmp_old / 'z').write_text('z')
        for q in (self.tmp_old / 'z', self.tmp_old):                          # 整棵树都放了 4 小时
            os.utime(q, (time.time() - 4 * 3600, time.time() - 4 * 3600))
        self.tmp_fresh = self.tmp / 'systmp' / 'mashu-release-check-xyz'      # 才建不久：可能正在用
        self.tmp_fresh.mkdir()
        self.tmp_other = self.tmp / 'systmp' / 'someone-elses-dir'
        self.tmp_other.mkdir()
        os.utime(self.tmp_other, (old, old))
        self.posts = []
        orig = studio.post
        p = mock.patch.object(studio, 'post', side_effect=lambda conn, *a, **k: (self.posts.append((a, k)), orig(conn, *a, **k))[1])
        p.start()
        self.addCleanup(p.stop)

    def _texts(self, channel='assistant'):
        return [a[3] for a, k in self.posts if a[1] == channel]

    def test_ok_does_nothing(self):
        self.assertEqual(studio.disk_guard_tick(self.conn, now=T0), 'ok')
        self.assertEqual(self.posts, [])
        self.assertFalse(studio.disk_launch_paused(self.conn))

    def test_warn_tier_notifies_once_per_day_and_lists_candidates_but_deletes_nothing(self):
        self.free[0] = 10.0
        self.assertEqual(studio.disk_guard_tick(self.conn, now=T0), 'warn')
        texts = self._texts()
        self.assertEqual(len(texts), 1)
        self.assertIn('10.0 GB', texts[0])
        self.assertIn('20261101-shots', texts[0])                     # 列出可清理目录和大小
        self.assertIn('uploads', texts[0])                            # 最大目录只列出，不删
        self.assertTrue(self.old_shots.exists())                      # 预警线只通报不清理
        self.assertFalse(studio.disk_launch_paused(self.conn))
        self.assertEqual(studio.disk_guard_tick(self.conn, now=T0 + 100), None)         # 10 分钟内不重复查
        self.assertEqual(studio.disk_guard_tick(self.conn, now=T0 + 700), 'warn')
        self.assertEqual(len(self._texts()), 1)                       # 同一档同一天只发一条

    def test_critical_pauses_launch_cleans_whitelist_only_and_warns_crews(self):
        studio.meta_set(self.conn, 'x', 1)
        crew = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, updated) VALUES("crew","mashu","s53","遇见","running",?)',
            (time.time(),)).lastrowid
        self.conn.commit()
        self.free[0] = 3.0
        self.assertEqual(studio.disk_guard_tick(self.conn, now=T0), 'critical')
        self.assertTrue(studio.disk_launch_paused(self.conn))
        # 只清白名单
        self.assertFalse(self.old_shots.exists())
        self.assertFalse(self.tmp_old.exists())
        self.assertTrue(self.new_shots.exists())                      # 没到 7 天
        self.assertTrue(self.report.exists())                         # 不在白名单（不是 *-shots）
        self.assertTrue((self.home / 'uploads' / 'big.bin').exists())
        self.assertTrue(self.tmp_fresh.exists())                      # 不到 1 小时
        self.assertTrue(self.tmp_other.exists())                      # 前缀不在白名单
        self.assertIn('已暂停拉起新的子脑', self._texts()[0])
        crew_msgs = [a[3] for a, k in self.posts if a[1] == 'mashu/s53']
        self.assertTrue(crew_msgs and '别写大文件' in crew_msgs[0])
        self.assertEqual(crew, self.conn.execute('SELECT id FROM cameras').fetchone()[0])

    def test_recovery_releases_pause_and_tells_main_brain(self):
        self.free[0] = 3.0
        studio.disk_guard_tick(self.conn, now=T0)
        self.assertTrue(studio.disk_launch_paused(self.conn))
        self.posts.clear()
        self.free[0] = 22.0
        self.assertEqual(studio.disk_guard_tick(self.conn, now=T0 + 700), 'ok')
        self.assertFalse(studio.disk_launch_paused(self.conn))
        self.assertTrue(any('已放开拉起新会话' in t for t in self._texts()))

    def test_launch_queue_skips_crews_when_paused_but_assistant_goes(self):
        for role, name in (('assistant', '麻薯'), ('producer', '子脑'), ('crew', '遇见')):
            self.conn.execute('INSERT INTO cameras(role, film_id, seq_key, name, state, updated) VALUES(?,?,?,?,"queued",?)',
                              (role, None if role == 'assistant' else 'mashu', 's53' if role == 'crew' else None, name, time.time()))
        self.conn.commit()
        studio.meta_set(self.conn, 'disk:tier', 'critical')
        launched = []
        with mock.patch.object(studio, 'launch', side_effect=lambda conn, cid, **k: launched.append(cid)):
            studio.launch_queue(self.conn)
        roles = [self.conn.execute('SELECT role FROM cameras WHERE id=?', (i,)).fetchone()[0] for i in launched]
        self.assertEqual(roles, ['assistant'])
        studio.meta_set(self.conn, 'disk:tier', 'ok')

    def test_whitelist_cannot_escape_state_dir(self):
        victim = self.tmp / 'victim-shots'
        victim.mkdir()
        os.utime(victim, (time.time() - 99 * 86400,) * 2)
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'disk_cleanup_whitelist': ['../victim-shots', str(victim), 'browser/*-shots']}):
            paths = [c['path'] for c in studio.disk_cleanup_candidates()]
        self.assertNotIn(str(victim), paths)
        self.assertIn(str(self.old_shots), paths)

    def test_temp_dir_with_recent_file_inside_is_not_a_candidate(self):
        """评审第 4 条：顶层目录 mtime 老不代表里面没人在写（检查 worktree 里 unittest 一直在写文件）。"""
        busy = self.tmp / 'systmp' / 'mashu-release-check-busy'
        (busy / 'wt' / 'tests').mkdir(parents=True)
        (busy / 'wt' / 'tests' / 'out.log').write_text('still running')
        for d in (busy, busy / 'wt', busy / 'wt' / 'tests'):
            os.utime(d, (time.time() - 9 * 3600,) * 2)                         # 目录本身很老，文件刚写过
        paths = [c['path'] for c in studio.disk_cleanup_candidates()]
        self.assertNotIn(str(busy), paths)
        self.assertIn(str(self.tmp_old), paths)
        studio.disk_cleanup(self.conn)
        self.assertTrue((busy / 'wt' / 'tests' / 'out.log').exists())

    def test_overbroad_whitelist_patterns_are_rejected(self):
        """评审第 4 条：* 、worktrees/*、**、一级目录带通配、最后一段裸 * 都不认。"""
        old = time.time() - 99 * 86400
        for d in (self.home / 'worktrees' / 'mashu' / 'x', self.home / 'films' / 'f1', self.home / 'cache' / 'a'):
            d.mkdir(parents=True)
            os.utime(d, (old, old))
        os.utime(self.home / 'worktrees', (old, old))
        for bad in ('*', 'worktrees/*', 'worktrees/mashu/x', '**', '*/*-shots', 'browser/*', 'browser/**/x', 'films/*', '.', 'cache'):
            self.assertFalse(studio._whitelist_pattern_ok(bad), bad)
        self.assertTrue(studio._whitelist_pattern_ok('browser/*-shots'))
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'disk_cleanup_whitelist': ['*', 'worktrees/*', 'films/*', '*/*', 'browser/*-shots']}):
            paths = [c['path'] for c in studio.disk_cleanup_candidates()]
            studio.disk_cleanup(self.conn, studio.disk_cleanup_candidates())
        self.assertEqual(paths, [str(self.old_shots), str(self.tmp_old)])
        self.assertTrue((self.home / 'worktrees' / 'mashu' / 'x').exists())
        self.assertTrue((self.home / 'films' / 'f1').exists())

    def test_big_dirs_does_not_walk_state_in_python(self):
        """评审第 4 条：_disk_big_dirs 在 tick 锁里跑，不能 Python 遍历整个 state/（用限时的 du）。"""
        with mock.patch('os.walk', side_effect=AssertionError('不该遍历')):
            big = studio._disk_big_dirs()
        self.assertIn('uploads', [n for _, n in big])

    def test_tree_scan_respects_deadline(self):
        total, newest, done = studio._tree_stats(self.home / 'browser', deadline=time.time() - 1)
        self.assertFalse(done)

    def test_symlinks_are_never_followed(self):
        target = self.tmp / 'precious'
        target.mkdir()
        (target / 'keep').write_text('1')
        link = self.home / 'browser' / '20260101-shots'
        link.symlink_to(target)
        studio.disk_cleanup(self.conn)
        self.assertTrue((target / 'keep').exists())

    def test_disabled_outside_official_state_without_hook(self):
        studio._DISK_HOOKS['usage'] = None
        self.assertFalse(studio._disk_guard_enabled())            # 单测的临时数据目录不查真实磁盘


# ---------- 4. tmux 放不下自愈 ----------

class FakeTmux:
    """假 tmux：不碰任何真实 socket。"""

    def __init__(self):
        self.panes = {}                    # pane_id -> (dead, command, window[, pane_pid[, 调度器标记 @mashu_title]])
        self.calls = []
        self.full = True                   # True：split-window 放不下
        self.killed = []
        self.newwin_fail = False

    def alive(self):
        return True

    def __call__(self, *args, input_text=None, check=True):
        self.calls.append(args)
        op = args[0]
        if op == 'list-panes':
            fmt = args[args.index('-F') + 1]
            if 'pane_dead' in fmt:
                lines = []
                for pid, v in self.panes.items():
                    d, cmd, w = v[:3]
                    ppid = v[3] if len(v) > 3 else 5000 + int(pid[1:])
                    title = v[4] if len(v) > 4 else 't'            # 默认都是调度器自己建的窗格
                    lines.append(f'{pid}\t{d}\t{cmd}\t{w}\t{ppid}\t{title}')
                return '\n'.join(lines)
            return '\n'.join(self.panes)
        if op == 'list-windows':
            return '@1\n@2'
        if op == 'kill-pane':
            pid = args[args.index('-t') + 1]
            self.panes.pop(pid, None)
            self.killed.append(pid)
            self.full = False              # 回收之后有位置了
            return ''
        if op == 'split-window':
            if self.full:
                raise RuntimeError('tmux split-window 失败：no space for new pane')
            self.panes['%99'] = ('0', 'claude', 'film-mashu')
            return '%99'
        if op == 'new-window':
            if self.newwin_fail:
                raise RuntimeError('tmux new-window 失败：no space for new pane')
            self.panes['%98'] = ('0', 'claude', 'film-mashu')
            return '%98'
        return ''


class TmuxHealTest(StableRuntimeBase):
    def setUp(self):
        super().setUp()
        self.tm = FakeTmux()
        for name, val in (('tmux', self.tm), ('tmux_alive', lambda: True), ('find_window', lambda n: '@1')):
            p = mock.patch.object(studio, name, val)
            p.start()
            self.addCleanup(p.stop)
        studio._ORPHAN_SEEN.clear()
        studio._LAUNCH_FAIL.update(sig='', streak=0, last_tick=-10, declared=False, names=[])
        studio._TICK_NO[0] = 100
        self.kids = {}                                                        # 假进程树：父进程号 -> 子进程号列表（默认谁都没有子进程）
        p = mock.patch.object(studio, '_proc_children', lambda: self.kids)
        p.start()
        self.addCleanup(p.stop)
        self.cam = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, pane, updated) VALUES("crew","mashu","s1","甲","running","%1",?)',
            (time.time(),)).lastrowid
        self.cam2 = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, updated) VALUES("crew","mashu","s2","乙","queued",?)',
            (time.time(),)).lastrowid
        self.conn.commit()
        # %1 有主；%7 是已退出会话留下的死窗格；%8 是空闲 shell；%9 是 office 里的 shell（不能动）
        self.tm.panes.update({'%1': ('0', 'claude', 'film-mashu'), '%7': ('1', 'claude', 'film-mashu'),
                              '%8': ('0', 'zsh', 'film-mashu'), '%9': ('0', 'zsh', 'office')})

    def test_orphan_needs_two_consecutive_ticks(self):
        studio.orphan_panes_scan(self.conn)
        self.assertEqual(studio.reap_confirmed_orphans(self.conn), [])        # 第一拍只记，不杀（#156）
        self.assertEqual(self.tm.killed, [])
        studio.orphan_panes_scan(self.conn)
        done = studio.reap_confirmed_orphans(self.conn)
        self.assertEqual(sorted(done), ['%7', '%8'])
        self.assertNotIn('%1', self.tm.killed)                                # 有主的不动
        self.assertNotIn('%9', self.tm.killed)                                # office 窗口不动

    def test_live_agent_under_launch_script_is_never_reaped(self):
        """评审第 2 条：pane_current_command 永远是 shell（claude 挂在 /bin/sh launch 脚本下面），
        所以「没有会话认领 + 命令是 shell」不能当孤儿；只有 pane_pid 下确实没有子进程才算。"""
        self.tm.panes['%20'] = ('0', 'sh', 'film-mashu', 7777)               # 库里误判成 ended / 交接空档，没有认领
        self.kids[7777] = [7778]                                              # 但进程树里 claude 还活着
        for _ in range(3):
            studio.orphan_panes_scan(self.conn)
        self.assertNotIn('%20', studio.reap_confirmed_orphans(self.conn))
        self.assertNotIn('%20', self.tm.killed)

    def test_user_made_pane_is_never_reaped(self):
        """评审第 2 条：用户在 mashu-studio 会话里自己开的 pane（没有调度器的 @mashu_title 标记）退回 shell 也不回收。"""
        self.tm.panes['%2327'] = ('0', 'zsh', 'film-mashu', 8888, '')
        for _ in range(3):
            studio.orphan_panes_scan(self.conn)
        self.assertNotIn('%2327', studio.reap_confirmed_orphans(self.conn))
        self.assertNotIn('%2327', self.tm.killed)

    def test_process_tree_unknown_is_not_orphan(self):
        with mock.patch.object(studio, '_proc_children', lambda: None):       # ps 失败：宁可不杀
            for _ in range(3):
                studio.orphan_panes_scan(self.conn)
        self.assertEqual(sorted(studio.reap_confirmed_orphans(self.conn)), ['%7'])   # 只剩已死的窗格

    def test_pane_claimed_just_before_kill_is_spared(self):
        studio.orphan_panes_scan(self.conn)
        studio.orphan_panes_scan(self.conn)
        self.conn.execute('UPDATE cameras SET pane="%8", state="running" WHERE id=?', (self.cam2,))
        self.conn.commit()
        self.assertEqual(studio.reap_confirmed_orphans(self.conn), ['%7'])

    def test_pane_that_gets_owner_between_ticks_is_not_killed(self):
        studio.orphan_panes_scan(self.conn)
        self.conn.execute('UPDATE cameras SET pane="%8" WHERE id=?', (self.cam2,))
        self.conn.execute('UPDATE cameras SET state="running" WHERE id=?', (self.cam2,))
        self.conn.commit()
        studio.orphan_panes_scan(self.conn)
        self.assertEqual(studio.reap_confirmed_orphans(self.conn), ['%7'])

    def test_no_space_reaps_orphans_then_places_pane(self):
        studio.orphan_panes_scan(self.conn)
        studio.orphan_panes_scan(self.conn)
        c = studio.camera(self.conn, self.cam2)
        pane, win = studio.tmux_place_pane(self.conn, c, '@1', 'film-mashu', ['-c', '/x'], ['/bin/sh', 'x'])
        self.assertEqual(pane, '%99')                                         # 清孤儿后第二次 split 成功，不用另开窗口
        self.assertFalse(any(a[0] == 'new-window' for a in self.tm.calls))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM events WHERE kind="launch-split-reaped"').fetchone()[0], 1)

    def test_no_space_without_confirmed_orphans_falls_back_to_new_window(self):
        c = studio.camera(self.conn, self.cam2)
        pane, win = studio.tmux_place_pane(self.conn, c, '@1', 'film-mashu', [], ['/bin/sh', 'x'])
        self.assertEqual(pane, '%98')
        self.assertEqual(self.tm.killed, [])

    def test_three_consecutive_failed_ticks_declare_one_incident(self):
        self.tm.panes['%7'] = ('1', 'claude', 'film-mashu')
        c = studio.camera(self.conn, self.cam2)
        err = RuntimeError('tmux new-window 失败：no space for new pane')
        posts = []
        orig = studio.post
        with mock.patch.object(studio, 'post', side_effect=lambda conn, *a, **k: (posts.append(a), orig(conn, *a, **k))[1]):
            with mock.patch.object(studio, 'launch', side_effect=err):
                for n in range(100, 106):
                    studio._TICK_NO[0] = n
                    self.assertIsNone(studio._launch_guard(self.conn, c))     # 单个失败不抛出，不拖垮整个 tick
        inc = [a for a in posts if a[1] == 'assistant']
        self.assertEqual(len(inc), 1)                                         # 连续 3 拍只发一条事故通知
        self.assertIn('连续 3 拍', inc[0][3])
        self.assertIn('窗格', inc[0][3])
        self.assertIn('乙', inc[0][3])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM events WHERE kind="incident-declared"').fetchone()[0], 1)

    def test_success_or_gap_resets_streak(self):
        c = studio.camera(self.conn, self.cam2)
        err = RuntimeError('tmux new-window 失败：no space for new pane')
        with mock.patch.object(studio, 'launch', side_effect=err):
            for n in (100, 101):
                studio._TICK_NO[0] = n
                studio._launch_guard(self.conn, c)
        with mock.patch.object(studio, 'launch', return_value='%5'):
            studio._TICK_NO[0] = 102
            self.assertTrue(studio._launch_guard(self.conn, c))
        self.assertEqual(studio._LAUNCH_FAIL['streak'], 0)
        with mock.patch.object(studio, 'launch', side_effect=err):
            for n in (110, 112, 114):                                         # 不连续的拍不算连续
                studio._TICK_NO[0] = n
                studio._launch_guard(self.conn, c)
        self.assertFalse(studio._LAUNCH_FAIL['declared'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM events WHERE kind="incident-declared"').fetchone()[0], 0)

    def test_pane_and_window_numbers_do_not_make_errors_different(self):
        a = studio._launch_error_sig(RuntimeError('can\'t find pane %12 in window @3'))
        b = studio._launch_error_sig(RuntimeError('can\'t find pane %47 in window @9'))
        self.assertEqual(a, b)


# ---------- 5. 全机只跑一份全量单测的锁 ----------

ROOT = Path(__file__).resolve().parent.parent
SLOW_TEST = (
    "import os, time, unittest\n"
    "from pathlib import Path\n"
    "class T(unittest.TestCase):\n"
    "    def test_slow(self):\n"
    "        with open(os.environ['MARK_FILE'], 'a') as fh:\n"
    "            fh.write(f'start {os.getpid()} {time.time()}\\n')\n"
    "        time.sleep(1.5)\n"
    "        with open(os.environ['MARK_FILE'], 'a') as fh:\n"
    "            fh.write(f'end {os.getpid()} {time.time()}\\n')\n"
)


class TestLockTest(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix='mashu-53-lock-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / 'tests').mkdir()
        (self.tmp / 'mashu').mkdir()
        shutil.copy2(ROOT / 'tests' / 'test_00_lock.py', self.tmp / 'tests' / 'test_00_lock.py')
        shutil.copy2(ROOT / 'mashu' / 'testlock.py', self.tmp / 'mashu' / 'testlock.py')
        (self.tmp / 'tests' / 'test_slow.py').write_text(SLOW_TEST)
        self.mark = self.tmp / 'marks.txt'
        self.env = {k: v for k, v in os.environ.items() if k not in ('MASHU_CHECK_LOCKED', 'MASHU_CHECK_LOCK')}
        self.env.update(MASHU_CHECK_LOCK=str(self.tmp / 'lock'), MARK_FILE=str(self.mark))

    def _two(self, argv):
        """同时起两份，返回 (两份的输出, [(开始, 结束)…])。"""
        procs = [subprocess.Popen(argv, cwd=str(self.tmp), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                 for _ in range(2)]
        outs = [p.communicate(timeout=60)[0] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0], outs)
        starts, ends = {}, {}
        for line in self.mark.read_text().splitlines():
            kind, pid, ts = line.split()
            (starts if kind == 'start' else ends)[pid] = float(ts)
        spans = sorted((starts[k], ends[k]) for k in starts)
        return outs, spans

    def test_two_full_discovers_second_waits_for_first(self):
        outs, spans = self._two([sys.executable, '-m', 'unittest', 'discover', '-s', str(self.tmp / 'tests')])
        self.assertEqual(len(spans), 2)
        self.assertGreaterEqual(spans[1][0], spans[0][1] - 0.05, '第二份必须等第一份结束才开始')
        waiting = [o for o in outs if '排队中' in o]
        self.assertEqual(len(waiting), 1)
        self.assertIn('前面：pid', waiting[0])                  # 打印前面是谁在跑

    def test_single_module_run_does_not_queue(self):
        outs, spans = self._two([sys.executable, '-m', 'unittest', 'discover', '-s', str(self.tmp / 'tests'), '-p', 'test_slow.py'])
        self.assertLess(spans[1][0], spans[0][1], '只跑单个模块不排队，两份可以同时跑')
        self.assertFalse(any('排队中' in o for o in outs))

    def test_mashu_dev_test_entry_takes_same_lock(self):
        argv = [str(ROOT / 'bin' / 'mashu-dev'), 'test', 'discover', '-s', str(self.tmp / 'tests'), '-p', 'test_slow.py']
        outs, spans = self._two(argv)
        self.assertGreaterEqual(spans[1][0], spans[0][1] - 0.05)
        self.assertEqual(len([o for o in outs if '排队中' in o]), 1)

    def test_lock_wrapper_does_not_requeue_children(self):
        """check.sh / mashu-dev test 持锁后，里面的 discover 看到 MASHU_CHECK_LOCKED=1 不再排队（不会自己等自己）。"""
        r = subprocess.run([sys.executable, str(ROOT / 'mashu' / 'testlock.py'), '--', sys.executable, '-m', 'unittest',
                            'discover', '-s', str(self.tmp / 'tests')],
                           cwd=str(self.tmp), env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn('排队中', r.stdout + r.stderr)

    def test_is_full_discover(self):
        import importlib
        tl = importlib.import_module('testlock')
        full = lambda *a: tl.is_full_discover(['python', *a])  # noqa: E731
        self.assertTrue(full('discover', '-s', 'tests'))
        self.assertTrue(full('discover', '-s', 'tests', '-v'))
        self.assertTrue(full())
        self.assertFalse(full('discover', '-s', 'tests', '-p', 'test_x.py'))
        self.assertFalse(full('discover', '-s', 'tests', '--pattern', 'test_x*.py'))
        self.assertFalse(full('test_x'))
        self.assertFalse(full('test_x.TestY.test_z'))



# ---------- 6. 评审第 3 条：check.sh 超时只从拿到测试锁之后算，超时杀整个进程组 ----------

class CheckScriptTimeoutTest(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix='mashu-53-chk-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.wt = self.tmp / 'wt'
        self.wt.mkdir()
        self.env = {k: v for k, v in os.environ.items() if k not in ('MASHU_CHECK_LOCKED', 'MASHU_CHECK_LOCK')}

    def _script(self, body):
        p = self.wt / 'check.sh'
        p.write_text('#!/usr/bin/env bash\n' + body)
        return p

    def test_queue_wait_does_not_count_toward_timeout(self):
        # 排了 2.5 秒队才「拿到锁」（写标记），之后只跑 1 秒；超时 2 秒：总时长 3.5 秒 > 2 秒，但不能算超时
        sh = self._script('sleep 2.5; touch "$MASHU_CHECK_STARTED_FILE"; sleep 1; echo done\n')
        rc, out, err = studio.run_check_script(sh, self.wt, self.env, timeout_s=2, queue_max_s=30)
        self.assertEqual((rc, out.strip()), (0, 'done'))

    def test_timeout_counts_from_lock_acquired(self):
        sh = self._script('touch "$MASHU_CHECK_STARTED_FILE"; sleep 30\n')
        t0 = time.time()
        with self.assertRaises(studio.CheckScriptTimeout) as ctx:
            studio.run_check_script(sh, self.wt, self.env, timeout_s=1.5, queue_max_s=30)
        self.assertEqual(ctx.exception.kind, 'run')
        self.assertLess(time.time() - t0, 15)

    def test_queue_forever_reports_queue_not_timeout(self):
        sh = self._script('sleep 30\n')                         # 一直拿不到锁
        with self.assertRaises(studio.CheckScriptTimeout) as ctx:
            studio.run_check_script(sh, self.wt, self.env, timeout_s=600, queue_max_s=1.5)
        self.assertEqual(ctx.exception.kind, 'queue')

    def test_timeout_kills_whole_process_group(self):
        """评审第 3 条：超时只杀到 bash 本身时，它起的孙进程（单测子进程）还在跑。"""
        pidfile = self.tmp / 'grandchild.pid'
        sh = self._script(f'touch "$MASHU_CHECK_STARTED_FILE"; (sleep 120 & echo $! > {pidfile}; wait) & wait\n')
        with self.assertRaises(studio.CheckScriptTimeout):
            studio.run_check_script(sh, self.wt, self.env, timeout_s=1.5, queue_max_s=30)
        pid = int(pidfile.read_text())
        for _ in range(20):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.2)
        else:
            os.kill(pid, 9)
            self.fail('超时后孙进程还活着')

    def test_testlock_writes_started_marker_after_acquire(self):
        mark, lock = self.tmp / 'started', self.tmp / 'lock'
        env = dict(self.env, MASHU_CHECK_STARTED_FILE=str(mark), MASHU_CHECK_LOCK=str(lock))
        r = subprocess.run([sys.executable, str(ROOT / 'mashu' / 'testlock.py'), '--', 'true'], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(mark.exists())
        mark.unlink()
        env['MASHU_CHECK_LOCKED'] = '1'                          # 锁已由上层持有：也要立刻写标记，否则门禁一直当作在排队
        subprocess.run([sys.executable, str(ROOT / 'mashu' / 'testlock.py'), '--', 'true'], env=env, capture_output=True, timeout=30)
        self.assertTrue(mark.exists())

    def test_gate_reports_timeout_and_queue_separately(self):
        from unittest import mock as _m
        for kind, needle in (('run', '拿到测试锁后超过'), ('queue', '没排上')):
            exc = studio.CheckScriptTimeout(kind, 77, 'out', '')
            with _m.patch.object(studio, 'run_check_script', side_effect=exc):
                with self.assertRaises(studio.MashuError) as ctx:
                    studio._run_release_check(ROOT, studio.git_head(ROOT))
            self.assertIn(needle, str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
