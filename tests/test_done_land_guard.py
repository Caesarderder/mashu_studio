"""测试 #49：功能标完成时先把 worktree 合回 main，合不回去不算完成、不自动收工、不归档；巡检兜底给子脑发卡。

完成路径：mashu feature set（cmd_seq）、mashu finish（finish_checks）、适配器 done（apply_idle_action）、
调度器自动收工（handle_wrap / crew_linger_guard）；兜底：worktree_tick；归档：auto_archive_tick / archive_all_done。
"""

import argparse
import contextlib
import io
import json
import os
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


def _run(cwd, *args):
    return subprocess.run(list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, rel: str, content: str, msg: str):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    _run(repo, 'git', 'add', rel)
    _run(repo, 'git', 'commit', '-m', msg, '--', rel)
    return _run(repo, 'git', 'rev-parse', 'HEAD')


class DoneLandGuardBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t49-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        self.repo.mkdir(parents=True)
        _run(self.repo, 'git', 'init', '-b', 'main')
        _run(self.repo, 'git', 'config', 'user.email', 'test@example.com')
        _run(self.repo, 'git', 'config', 'user.name', 'Tester')
        _commit(self.repo, 'README.md', '# proj\n', 'init')
        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        self._orig_session = os.environ.pop('MASHU_SESSION', None)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, notify=False, strict_checks=False, crew_linger_minutes=0)
        studio._WT_SWEEP['at'] = 0.0
        studio._LAND_JOBS.clear()
        studio._ARCHIVE_UNLANDED_CACHE.clear()
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')

    def tearDown(self):
        studio.land_jobs_join(30)
        studio._LAND_JOBS.clear()
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        if self._orig_session is not None:
            os.environ['MASHU_SESSION'] = self._orig_session
        self.tmp.cleanup()

    # ---- 工具 ----
    def feature(self, slug, worktree=True):
        f, key, cam = studio.pitch(self.conn, 'demo', slug, f'功能 {slug}', worktree=worktree)
        studio.prepare_worktree(self.conn, cam)
        data = studio.seq_state(f, key)
        data['handoff']['docs'] = '无需回写：单测'
        data['stages'][0]['status'] = '进行中'
        studio.save_state(f, key, data)
        w = studio.feature_worktree(data)
        return f, key, cam, (Path(w['path']) if w else None)

    def drain(self, fn, *args, rounds=5):
        """调度拍里的合回在后台线程（跟进 6）：跑一拍 → 等后台合完 → 再跑，直到没有在跑的合回。"""
        for _ in range(rounds):
            fn(*args)
            if not studio._LAND_JOBS:
                return
            studio.land_jobs_join(30)

    def idle(self, cam):
        self.conn.execute('UPDATE cameras SET state="idle", pane="%9", last_active=100, last_stop=200, wrap_reason=NULL, '
                          'started_at=? WHERE id=?', (time.time() - 300, cam['id']))
        self.conn.commit()
        return studio.camera(self.conn, cam['id'])

    def set_done(self, key, stage=1):
        """走 mashu feature set <stage> 已完成。返回 (成功?, 输出或错误)。"""
        args = argparse.Namespace(action='set', ref=f'demo/{studio.seq_num(key)}', stage=stage, status='已完成', note='', json=False)
        buf = io.StringIO()
        try:
            with mock.patch.object(studio, 'db', return_value=self.conn), contextlib.redirect_stdout(buf):
                studio.cmd_seq(args)
        except studio.MashuError as e:
            return False, f'{e}'
        return True, buf.getvalue()

    def mark_done_raw(self, f, key):
        """绕过入口直接写已完成（模拟上线前的老数据 / 漏网的路径）。"""
        data = studio.seq_state(f, key)
        for st in data['stages']:
            st['status'] = '已完成'
        studio.save_state(f, key, data)

    def stage_status(self, f, key, n=1):
        return studio.seq_state(f, key)['stages'][n - 1]['status']

    def land_cards(self, key):
        return studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND holder="producer" AND kind="tell" '
                                      'AND summary LIKE "%没合回%" OR seq_key=? AND holder="producer" AND summary LIKE "%合回%失败%"',
                           key, key)

    def on_main(self, rel):
        return bool(_run(self.repo, 'git', 'ls-tree', '--name-only', 'main', rel))


class TestFeatureSetPath(DoneLandGuardBase):
    def test_feature_set_lands_then_auto_wrap(self):
        """AC1：feature set 已完成 → 自动合回 main，成功后自动收工照常。"""
        f, key, cam, wt = self.feature('ok')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        ok, out = self.set_done(key)
        self.assertTrue(ok, out)
        self.assertIn('合回 main', out)
        self.assertTrue(self.on_main('src/a.py'))
        self.assertEqual(self.stage_status(f, key), '已完成')
        self.assertTrue(studio.feature_worktree(studio.seq_state(f, key)).get('landed_at'))
        self.assertTrue(studio.rows(self.conn, 'SELECT 1 FROM events WHERE kind="done-land"'))
        c = self.idle(cam)
        studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'ended')

    def test_dirty_worktree_keeps_in_progress_and_cards_producer_once(self):
        """AC2：worktree 有未提交改动 → 状态仍「进行中」，执行者收到原因 + 修法，子脑一张卡，不自动收工。"""
        f, key, cam, wt = self.feature('dirty')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        (wt / 'src' / 'b.py').write_text('b = 2\n')
        ok, err = self.set_done(key)
        self.assertFalse(ok)
        self.assertIn('没标成完成', err)
        self.assertIn('未提交', err)
        self.assertIn('git commit', err)
        self.assertEqual(self.stage_status(f, key), '进行中')
        self.assertFalse(self.on_main('src/a.py'))
        self.assertEqual(len(self.land_cards(key)), 1)
        c = self.idle(cam)
        studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'idle')
        # 同一 HEAD、同一原因再试：不重复发卡
        self.assertFalse(self.set_done(key)[0])
        self.assertEqual(len(self.land_cards(key)), 1)
        # 提交后再标：合回成功
        _run(wt, 'git', 'add', 'src/b.py')
        _run(wt, 'git', 'commit', '-m', 'b', '--', 'src/b.py')
        ok, out = self.set_done(key)
        self.assertTrue(ok, out)
        self.assertTrue(self.on_main('src/b.py'))

    def test_conflict_keeps_in_progress(self):
        f, key, cam, wt = self.feature('clash')
        _commit(wt, 'README.md', '# mine\n', f'{studio.feature_tag(f, key)} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        ok, err = self.set_done(key)
        self.assertFalse(ok)
        self.assertIn('git merge main', err)
        self.assertIn('README.md', err)
        self.assertEqual(self.stage_status(f, key), '进行中')
        self.assertEqual(len(self.land_cards(key)), 1)

    def test_root_checkout_blocked(self):
        """主检出有别人的未提交改动挡住快进 → 不强合，按主检出被挡处理，交给子脑。"""
        f, key, cam, wt = self.feature('rootdirty')
        _commit(wt, 'README.md', '# feature\n', f'{studio.feature_tag(f, key)} readme')
        (self.repo / 'README.md').write_text('# 别人正在改\n')
        ok, err = self.set_done(key)
        self.assertFalse(ok)
        self.assertIn('主检出', err)
        self.assertEqual(self.stage_status(f, key), '进行中')
        self.assertEqual((self.repo / 'README.md').read_text(), '# 别人正在改\n')
        cards = self.land_cards(key)
        self.assertEqual(len(cards), 1)
        self.assertIn('mashu worktree land', cards[0]['text'])

    def test_no_worktree_unchanged(self):
        """AC5：没有 worktree 的功能照旧。"""
        f, key, cam, wt = self.feature('plain', worktree=False)
        self.assertIsNone(wt)
        ok, out = self.set_done(key)
        self.assertTrue(ok, out)
        self.assertEqual(self.stage_status(f, key), '已完成')
        self.assertEqual(studio.done_land_gate(self.conn, f, key, studio.seq_state(f, key)), (True, ''))

    def test_multi_stage_only_lands_when_all_done(self):
        f, key, cam, wt = self.feature('multi')
        data = studio.seq_state(f, key)
        data['stages'].append(dict(data['stages'][0], id=2, status='未开始'))
        studio.save_state(f, key, data)
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        data = studio.seq_state(f, key)
        data['stages'][0]['status'] = '已完成'
        self.assertEqual(studio.done_land_gate(self.conn, f, key, data), (True, ''))
        self.assertFalse(self.on_main('src/a.py'))


class TestFinishAndAdapterPaths(DoneLandGuardBase):
    def test_finish_conflict_reverts_stage(self):
        """AC3：mashu finish 合回失败 → 本阶段退回「进行中」、子脑收卡（以前停在「已完成」会被自动收工）。"""
        f, key, cam, wt = self.feature('finish')
        _commit(wt, 'README.md', '# mine\n', f'{studio.feature_tag(f, key)} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        self.mark_done_raw(f, key)
        c = self.idle(cam)
        ok, msg = studio.finish_checks(self.conn, c)
        self.assertFalse(ok)
        self.assertIn('git merge main', msg)
        self.assertEqual(self.stage_status(f, key), '进行中')
        self.assertEqual(len(self.land_cards(key)), 1)

    def test_finish_relands_commits_made_after_landing(self):
        f, key, cam, wt = self.feature('again')
        tag = studio.feature_tag(f, key)
        _commit(wt, 'src/a.py', 'a = 1\n', f'{tag} a')
        self.assertTrue(self.set_done(key)[0])
        _commit(wt, 'src/b.py', 'b = 1\n', f'{tag} b')       # 标完成后又改了
        ok, msg = studio.finish_checks(self.conn, self.idle(cam))
        self.assertTrue(ok, msg)
        self.assertTrue(self.on_main('src/b.py'))

    def test_adapter_done_lands_or_stays_in_progress(self):
        f, key, cam, wt = self.feature('adapter')
        (wt / 'x.txt').write_text('未提交\n')
        c = self.idle(cam)
        studio.apply_idle_action(self.conn, f, c, dict(action='done', note='工单已结'))
        self.assertEqual(self.stage_status(f, key), '进行中')
        self.assertEqual(len(self.land_cards(key)), 1)
        self.assertTrue(studio.rows(self.conn, 'SELECT 1 FROM messages WHERE text LIKE "%没算完成%"'))

        f2, key2, cam2, wt2 = self.feature('adapter-ok')
        _commit(wt2, 'src/z.py', 'z = 1\n', f'{studio.feature_tag(f2, key2)} z')
        studio.apply_idle_action(self.conn, f2, self.idle(cam2), dict(action='done', note='工单已结'))
        self.assertEqual(self.stage_status(f2, key2), '已完成')
        self.assertTrue(self.on_main('src/z.py'))


class TestAutoWrapPaths(DoneLandGuardBase):
    def test_linger_guard_lands_legacy_done_before_wrap(self):
        """老数据 / 漏网路径：状态已写「已完成」但没合回 → 自动收工前合回，成功才收工。"""
        f, key, cam, wt = self.feature('legacy')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        self.mark_done_raw(f, key)
        c = self.idle(cam)
        studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'idle')     # 第一拍只起后台合回，不收工
        self.drain(studio.crew_linger_guard, self.conn)
        self.assertTrue(self.on_main('src/a.py'))
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'ended')

    def test_linger_guard_land_fail_keeps_crew_and_tells_it(self):
        f, key, cam, wt = self.feature('legacy-bad')
        _commit(wt, 'README.md', '# mine\n', f'{studio.feature_tag(f, key)} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        self.mark_done_raw(f, key)
        c = self.idle(cam)
        self.drain(studio.crew_linger_guard, self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'idle')
        self.assertEqual(self.stage_status(f, key), '进行中')
        msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=?', f'crew:demo/{key}')
        self.assertTrue(any('合回没成功' in m['text'] for m in msgs))
        self.assertEqual(len(self.land_cards(key)), 1)
        studio.crew_linger_guard(self.conn)          # 已退回进行中：下一轮不再重复处理
        self.assertEqual(len(self.land_cards(key)), 1)

    def test_handle_wrap_land_fail_does_not_end_session(self):
        f, key, cam, wt = self.feature('wrap-bad')
        _commit(wt, 'README.md', '# mine\n', f'{studio.feature_tag(f, key)} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        self.mark_done_raw(f, key)
        self.idle(cam)
        self.conn.execute('UPDATE cameras SET wrap_reason="完成" WHERE id=?', (cam['id'],))
        self.conn.commit()
        self.drain(lambda: studio.handle_wrap(self.conn, studio.camera(self.conn, cam['id'])))
        c = studio.camera(self.conn, cam['id'])
        self.assertEqual(c['state'], 'idle')
        self.assertIsNone(c['wrap_reason'])
        self.assertEqual(self.stage_status(f, key), '进行中')


class TestPatrolAndArchive(DoneLandGuardBase):
    def _ended(self, cam):
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (cam['id'],))
        self.conn.commit()

    def _tick(self):
        studio._WT_SWEEP['at'] = 0.0
        studio.worktree_tick(self.conn, now=time.time())

    def test_patrol_cards_once_per_head_and_keeps_worktree(self):
        """AC4：已完成但有没合回的提交 → 子脑一张卡，同一 HEAD 不重复；worktree 不清理。"""
        f, key, cam, wt = self.feature('patrol')
        tag = studio.feature_tag(f, key)
        _commit(wt, 'src/a.py', 'a = 1\n', f'{tag} a')
        _commit(wt, 'src/b.py', 'b = 1\n', f'{tag} b')
        self.mark_done_raw(f, key)
        self._ended(cam)
        self._tick()
        cards = self.land_cards(key)
        self.assertEqual(len(cards), 1)
        self.assertIn('2 个提交没合回', cards[0]['summary'])
        self.assertTrue(wt.exists())
        self._tick()
        self.assertEqual(len(self.land_cards(key)), 1)
        _commit(wt, 'src/c.py', 'c = 1\n', f'{tag} c')        # HEAD 变了：再提醒一次
        self._tick()
        self.assertEqual(len(self.land_cards(key)), 2)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT 1 FROM events WHERE kind="unlanded-done"')), 2)

    def test_patrol_keeps_landed_worktree_with_new_commits(self):
        f, key, cam, wt = self.feature('relanded')
        tag = studio.feature_tag(f, key)
        _commit(wt, 'src/a.py', 'a = 1\n', f'{tag} a')
        self.assertTrue(self.set_done(key)[0])
        _commit(wt, 'src/b.py', 'b = 1\n', f'{tag} b')
        self._ended(cam)
        self._tick()
        self.assertTrue(wt.exists())                         # 以前已合回就直接清，新提交只剩分支
        self.assertEqual(len(self.land_cards(key)), 1)

    def test_patrol_skips_live_crew_and_sweeps_landed(self):
        f, key, cam, wt = self.feature('sweep')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        self.mark_done_raw(f, key)
        self.idle(cam)
        self._tick()
        self.assertEqual(len(self.land_cards(key)), 0)       # 执行者还在：留给收工时合回
        self.assertTrue(self.set_done(key)[0])
        self._ended(cam)
        self._tick()
        self.assertFalse(wt.exists())

    def test_auto_archive_skips_unlanded_until_landed(self):
        f, key, cam, wt = self.feature('arch')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        self.mark_done_raw(f, key)
        self._ended(cam)
        with mock.patch.object(studio, 'auto_archive_eligible', return_value=True):
            self.assertEqual(studio.auto_archive_tick(self.conn), [])
            self.assertEqual(studio.auto_archive_tick(self.conn), [])
            ev = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="archive-skip-unlanded"')
            self.assertEqual(len(ev), 1)                     # 理由写进事件，同一 HEAD 只记一次
            self.assertIn('没合回', json.loads(ev[0]['detail'])['msg'])
            self.assertEqual(studio.archive_all_done(self.conn, 'demo'), '没有可归档的已完成功能')   # 一键归档也跳过
            self.assertFalse(studio.meta_get(self.conn, f'archive:demo/{key}'))
            studio.land_feature_worktree(f, key, studio.seq_state(f, key))
            self.assertEqual(studio.auto_archive_tick(self.conn), [f'demo/{key}'])

    def test_closed_feature_not_landed(self):
        """整单跳过（已关闭）的功能不合回、不提醒。"""
        f, key, cam, wt = self.feature('closed')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        data = studio.seq_state(f, key)
        data['stages'][0]['status'] = '跳过'
        studio.save_state(f, key, data)
        self.assertEqual(studio.done_land_gate(self.conn, f, key, studio.seq_state(f, key)), (True, ''))
        self._ended(cam)
        self._tick()
        self.assertFalse(self.on_main('src/a.py'))
        self.assertEqual(len(self.land_cards(key)), 0)



class TestReviewFollowups(DoneLandGuardBase):
    """#49 独立评审 6 条跟进项（.mashu/features/49-done-land-guard/docs/review-followups.md）。"""

    def _branch(self, name, rel, content):
        wt = self.base / f'wt-{name}'
        _run(self.repo, 'git', 'worktree', 'add', '-b', name, str(wt), 'main')
        _commit(wt, rel, content, f'{name} {rel}')
        return wt

    # ---- 1. 合回加跨进程锁、撞 index.lock 退避重试 ----
    def test_1_concurrent_lands_both_succeed(self):
        import threading
        wts = [self._branch(f'b{i}', f'src/f{i}.py', f'x = {i}\n') for i in range(4)]
        errs, threads = [], []

        def go(i, wt):
            try:
                studio.wtree.land(self.repo, wt, f'b{i}', 'main')
            except Exception as e:      # noqa: BLE001
                errs.append(e)
        for i, wt in enumerate(wts):
            threads.append(threading.Thread(target=go, args=(i, wt)))
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errs, [])
        for i in range(4):
            self.assertTrue(self.on_main(f'src/f{i}.py'))

    def test_1_concurrent_lands_across_processes(self):
        wts = [self._branch(f'p{i}', f'src/p{i}.py', f'y = {i}\n') for i in range(3)]
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import worktrees as w; '
                'w.land(sys.argv[2], sys.argv[3], sys.argv[4], "main")')
        procs = [subprocess.Popen([sys.executable, '-c', code, str(ROOT / 'mashu'), str(self.repo), str(wt), f'p{i}'],
                                  stderr=subprocess.PIPE, text=True) for i, wt in enumerate(wts)]
        for pr in procs:
            _, err = pr.communicate(timeout=120)
            self.assertEqual(pr.returncode, 0, err)
        for i in range(3):
            self.assertTrue(self.on_main(f'src/p{i}.py'))

    def test_1_index_lock_retried_with_backoff(self):
        import threading
        wt = self._branch('lk', 'src/lk.py', 'z = 1\n')
        lock = self.repo / '.git' / 'index.lock'
        lock.write_text('')
        threading.Timer(1.2, lambda: lock.unlink(missing_ok=True)).start()      # 有人在主目录提交，1 秒多后提交完
        res = studio.wtree.land(self.repo, wt, 'lk', 'main')
        self.assertEqual(res['landed'], 1)
        self.assertTrue(self.on_main('src/lk.py'))

    def test_1_land_waits_for_lock_held_by_other_process(self):
        """另一个进程正在合回（拿着锁）：这边等它放锁再合，不并发改主检出。"""
        wt = self._branch('hold', 'src/hold.py', 'h = 1\n')
        code = ('import sys, time; sys.path.insert(0, sys.argv[1]); import worktrees as w\n'
                'with w.land_lock(sys.argv[2]):\n    print("locked", flush=True); time.sleep(1.5)')
        pr = subprocess.Popen([sys.executable, '-c', code, str(ROOT / 'mashu'), str(self.repo)], stdout=subprocess.PIPE, text=True)
        self.assertEqual(pr.stdout.readline().strip(), 'locked')
        t0 = time.time()
        studio.wtree.land(self.repo, wt, 'hold', 'main')
        self.assertGreater(time.time() - t0, 1.0)
        pr.wait(10)
        self.assertTrue(self.on_main('src/hold.py'))

    def test_1_land_lock_wait_times_out_as_locked(self):
        wt = self._branch('lw', 'src/lw.py', 'w = 1\n')
        with studio.wtree.land_lock(self.repo):
            with self.assertRaises(studio.wtree.WorktreeError) as cm:
                studio.wtree.land(self.repo, wt, 'lw', 'main', lock_wait=0.3)
        self.assertEqual(cm.exception.code, 'locked')
        self.assertFalse(self.on_main('src/lw.py'))

    # ---- 2. 适配器 done：先合回再收工；合不回去原会话接着修，卡片文字对得上 ----
    def test_2_adapter_land_fail_keeps_session_and_tells_it(self):
        f, key, cam, wt = self.feature('adp-bad')
        _commit(wt, 'README.md', '# mine\n', f'{studio.feature_tag(f, key)} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        c = self.idle(cam)
        studio.apply_idle_action(self.conn, f, c, dict(action='done', note='工单已结'))
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'idle')        # 没收工
        self.assertEqual(self.stage_status(f, key), '进行中')
        msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=?', f'crew:demo/{key}')
        self.assertTrue(any('合回没成功' in m['text'] and 'git merge main' in m['text'] for m in msgs))
        card = self.land_cards(key)[0]
        self.assertIn('原执行者会话接着修', card['text'])
        self.assertFalse(studio.meta_get(self.conn, f'adapter-handoff:{c["id"]}'))

    def test_2_dead_pane_wrap_fail_relaunches_executor(self):
        """_tick 里窗格已死的分支：handle_wrap 起后台合回 → 会话标退出 → 合回失败由 land_jobs_reap 取结果，
        卡片写「会话已退出、会带给重新拉起的执行者」，修法投到执行者频道（投递时拉起新会话）。"""
        f, key, cam, wt = self.feature('dead')
        _commit(wt, 'README.md', '# mine\n', f'{studio.feature_tag(f, key)} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        self.mark_done_raw(f, key)
        self.idle(cam)
        self.conn.execute('UPDATE cameras SET wrap_reason="完成" WHERE id=?', (cam['id'],))
        self.conn.commit()
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            studio.handle_wrap(self.conn, studio.camera(self.conn, cam['id']))     # _tick 窗格已死分支的顺序
            studio.end_camera(self.conn, cam['id'], 'exited')
            self.drain(studio.crew_linger_guard, self.conn)
        self.assertEqual(self.stage_status(f, key), '进行中')
        card = self.land_cards(key)[0]
        self.assertIn('会话已退出', card['text'])
        msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', f'crew:demo/{key}')
        self.assertTrue(any('合回没成功' in m['text'] for m in msgs))
        self.assertEqual(studio._LAND_JOBS, {})

    # ---- 3. 上下文用尽 / 强制收工：照常收工，换新会话修 ----
    def test_3_ctx_wrap_land_fail_still_wraps_and_hands_to_new_session(self):
        f, key, cam, wt = self.feature('ctx')
        _commit(wt, 'README.md', '# mine\n', f'{studio.feature_tag(f, key)} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        self.mark_done_raw(f, key)
        self.idle(cam)
        self.conn.execute('UPDATE cameras SET wrap_reason="上下文交接", context_warned=1 WHERE id=?', (cam['id'],))
        self.conn.commit()
        self.drain(lambda: studio.handle_wrap(self.conn, studio.camera(self.conn, cam['id'])))
        c = studio.camera(self.conn, cam['id'])
        self.assertEqual(c['state'], 'ended')
        self.assertFalse(studio.can_resume(self.conn, c))          # 不会 --resume 这个耗尽的会话
        self.assertEqual(self.stage_status(f, key), '进行中')
        self.assertIn('新拉起的执行者', self.land_cards(key)[0]['text'])
        msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', f'crew:demo/{key}')
        self.assertTrue(any('合回没成功' in m['text'] for m in msgs))

    # ---- 4. squash / cherry-pick 合入的不算没合回 ----
    def test_4_squash_and_cherry_pick_count_as_landed(self):
        f, key, cam, wt = self.feature('squash')
        tag = studio.feature_tag(f, key)
        _commit(wt, 'src/a.py', 'a = 1\n', f'{tag} a')
        _commit(wt, 'src/b.py', 'b = 1\n', f'{tag} b')
        self.mark_done_raw(f, key)
        data = studio.seq_state(f, key)
        branch = studio.feature_worktree(data)['branch']
        self.assertEqual(studio.worktree_unlanded(f, data), 2)
        _run(self.repo, 'git', 'merge', '--squash', branch)
        _run(self.repo, 'git', 'commit', '-m', 'squash')
        self.assertEqual(studio.worktree_unlanded(f, data), 0)
        self._ended(cam)
        with mock.patch.object(studio, 'auto_archive_eligible', return_value=True):
            self.assertEqual(studio.auto_archive_tick(self.conn), [f'demo/{key}'])
        self._tick()
        self.assertEqual(len(self.land_cards(key)), 0)

        f2, key2, cam2, wt2 = self.feature('cherry')
        sha = _commit(wt2, 'src/c.py', 'c = 1\n', f'{studio.feature_tag(f2, key2)} c')
        _run(self.repo, 'git', 'cherry-pick', sha)
        self.assertEqual(studio.worktree_unlanded(f2, studio.seq_state(f2, key2)), 0)

    def _ended(self, cam):
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (cam['id'],))
        self.conn.commit()

    def _tick(self):
        studio._WT_SWEEP['at'] = 0.0
        studio.worktree_tick(self.conn, now=time.time())

    # ---- 5. 自动归档巡检限频 ----
    def test_5_auto_archive_unlanded_check_rate_limited(self):
        f, key, cam, wt = self.feature('rate')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        self.mark_done_raw(f, key)
        self._ended(cam)
        real = studio.worktree_unlanded
        with mock.patch.object(studio, 'auto_archive_eligible', return_value=True), \
                mock.patch.object(studio, 'worktree_unlanded', side_effect=real) as spy:
            for _ in range(5):
                self.assertEqual(studio.auto_archive_tick(self.conn), [])
            self.assertEqual(spy.call_count, 1)                    # 10 分钟内只查一次
            ck = ('demo', key)
            t, stamp, n = studio._ARCHIVE_UNLANDED_CACHE[ck]
            studio._ARCHIVE_UNLANDED_CACHE[ck] = (t - studio.ARCHIVE_UNLANDED_TTL - 1, stamp, n)
            self.assertEqual(studio.auto_archive_tick(self.conn), [])
            self.assertEqual(spy.call_count, 2)                    # 过期重查
            studio.land_feature_worktree(f, key, studio.seq_state(f, key))
            self.assertEqual(studio.auto_archive_tick(self.conn), [f'demo/{key}'])   # 合回过（landed_at 变了）立刻重查
            self.assertEqual(spy.call_count, 3)

    # ---- 6. 调度拍里的合回放后台线程，不卡整拍；异常兜住 ----
    def test_6_wrap_landing_runs_in_background(self):
        import threading
        f, key, cam, wt = self.feature('bg')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        self.mark_done_raw(f, key)
        c = self.idle(cam)
        gate = threading.Event()
        real = studio.wtree.land

        def slow_land(*a, **kw):
            gate.wait(30)
            return real(*a, **kw)
        with mock.patch.object(studio.wtree, 'land', side_effect=slow_land):
            t0 = time.time()
            studio.crew_linger_guard(self.conn)
            studio.crew_linger_guard(self.conn)
            self.assertLess(time.time() - t0, 5)                    # 没等合回
            self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'idle')
            self.assertEqual(len(studio._LAND_JOBS), 1)             # 两拍只起一个后台合回
            gate.set()
            self.drain(studio.crew_linger_guard, self.conn)
        self.assertTrue(self.on_main('src/a.py'))
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'ended')

    def test_6_unexpected_land_exception_is_contained(self):
        f, key, cam, wt = self.feature('boom')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        self.mark_done_raw(f, key)
        c = self.idle(cam)
        with mock.patch.object(studio.wtree, 'land', side_effect=RuntimeError('磁盘满了')):
            self.drain(studio.crew_linger_guard, self.conn)          # 不抛
            ok, err = self.set_done(key)                             # CLI 同步路径也兜住
        self.assertFalse(ok)
        self.assertIn('磁盘满了', err)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'idle')
        self.assertEqual(self.stage_status(f, key), '进行中')
        self.assertTrue(any('磁盘满了' in r['text'] for r in self.land_cards(key)))

if __name__ == '__main__':
    unittest.main()
