"""#60 调度器四道闸 + 自迭代跨项目挂号（12-12）。

A 推送只推线上版本（自迭代 #128）：mashu-dev push 的核对、pre-push 钩子。
B 挂久人工卡分流（#141 复发核查）：人工卡挂满 2 小时、执行者空闲 → 阻塞 + 停执行者，不叫子脑；有后台任务不停；用户答复后解除并叫醒；
  执行者空着却没被停时记 human-card-crew-idle（#141 真正的问题信号）。
C 等测试锁 / 有未提交改动的会话不收工（12-12 #36 事故复现）。
D main 冻结开关（原 #49 跟进）：冻结时标完成不合回、子脑一条提示、白名单照常合、解冻列清单、land 拒绝、执行者不能开关、法典冻结行。
E self-iterate link 跨项目：--commit <项目>:<sha>、--guard <项目>:<路径>。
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
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
import devpush  # noqa: E402
import testlock  # noqa: E402
from test_done_land_guard import DoneLandGuardBase, _commit, _run  # noqa: E402
from tmux_isolation import isolate_tmux  # noqa: E402


class GuardBase(DoneLandGuardBase):
    def setUp(self):
        super().setUp()
        self._lock_env = os.environ.get('MASHU_CHECK_LOCK')
        os.environ['MASHU_CHECK_LOCK'] = str(self.base / 'check.lock')
        studio._BUSY_CACHE.clear()
        isolate_tmux(self)              # 查窗格进程树时别碰到正式 tmux 里的同号窗格

    def tearDown(self):
        if self._lock_env is None:
            os.environ.pop('MASHU_CHECK_LOCK', None)
        else:
            os.environ['MASHU_CHECK_LOCK'] = self._lock_env
        studio._BUSY_CACHE.clear()
        super().tearDown()

    def freeze(self, op, cam=None, **kw):
        args = argparse.Namespace(action='freeze', op=op, project='demo', reason=kw.get('reason'), allow=kw.get('allow'),
                                  feature=None, json=False, force_frozen=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            studio.worktree_freeze_cmd(self.conn, cam, args)
        return buf.getvalue()

    def producer_cards(self, key, like):
        return studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key IS ? AND holder="producer" AND summary LIKE ?', key, f'%{like}%')


# ---------------- D main 冻结开关 ----------------

class TestFreezeSwitch(GuardBase):
    def test_frozen_set_done_and_finish_do_not_land_and_tell_producer_once(self):
        """修复前：冻结只写在法典里，feature set 已完成 / finish 照样合回 main（12-12 #55、#53 两次）。"""
        self.freeze('on', reason='等 #36 安全评审')
        f, key, cam, wt = self.feature('a')
        _commit(wt, 'src/a.py', 'a = 1\n', f'{studio.feature_tag(f, key)} a')
        ok, out = self.set_done(key)
        self.assertTrue(ok, out)
        self.assertFalse(self.on_main('src/a.py'))
        self.assertEqual(self.stage_status(f, key), '已完成')
        data = studio.seq_state(f, key)
        self.assertTrue(studio.feature_worktree(data).get('frozen_pending'))
        self.assertEqual(studio.done_text(data), '已完成·等解冻合回')
        # finish 再走一遍：仍不合回，子脑只收一条
        ok2, msg = studio.finish_checks(self.conn, self.idle(cam))
        self.assertTrue(ok2, msg)
        self.assertFalse(self.on_main('src/a.py'))
        self.assertEqual(len(self.producer_cards(key, '等解冻合回')), 1)
        self.assertFalse(self.land_cards(key))            # 不算合回失败
        # 自动收工照常（只标完成），巡检不发「没合回」卡
        studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, cam['id'])['state'], 'ended')
        studio._WT_SWEEP['at'] = 0.0
        studio.worktree_tick(self.conn)
        self.assertFalse(self.producer_cards(key, '没合回'))

    def test_allow_list_lands_normally(self):
        self.freeze('on', reason='只放 #2', allow=['2'])
        f1, k1, _, wt1 = self.feature('held')
        f2, k2, _, wt2 = self.feature('allowed')
        self.assertEqual(studio.seq_num(k2), 2)
        _commit(wt1, 'src/h.py', 'h = 1\n', f'{studio.feature_tag(f1, k1)} h')
        _commit(wt2, 'src/w.py', 'w = 1\n', f'{studio.feature_tag(f2, k2)} w')
        self.assertTrue(self.set_done(k1)[0])
        self.assertTrue(self.set_done(k2)[0])
        self.assertFalse(self.on_main('src/h.py'))
        self.assertTrue(self.on_main('src/w.py'))

    def test_unfreeze_lists_pending_and_land_refused_while_frozen(self):
        self.freeze('on', reason='发布前冻结')
        f, key, _, wt = self.feature('later')
        _commit(wt, 'src/l.py', 'l = 1\n', f'{studio.feature_tag(f, key)} l')
        self.assertTrue(self.set_done(key)[0])
        land = argparse.Namespace(action='land', op=None, project='demo', feature=key, json=False, force_frozen=False, reason=None)
        with mock.patch.object(studio, 'db', return_value=self.conn), mock.patch.object(studio, 'caller', return_value=None):
            with self.assertRaises(studio.MashuError) as cm:
                studio.cmd_worktree(land)
            self.assertEqual(cm.exception.code, 'frozen')
            self.assertFalse(self.on_main('src/l.py'))
            out = self.freeze('off')
            self.assertIn(f'#{studio.seq_num(key)}', out)
            self.assertIn(f'worktree land --feature {key}', out)
            self.assertTrue(self.producer_cards(None, '等合回'))
            self.assertFalse(self.on_main('src/l.py'))       # 解冻不自动批量合
            with contextlib.redirect_stdout(io.StringIO()):
                studio.cmd_worktree(land)
        self.assertTrue(self.on_main('src/l.py'))
        self.assertFalse(studio.feature_worktree(studio.seq_state(f, key)).get('frozen_pending'))

    def test_force_frozen_lands_and_records_event(self):
        self.freeze('on', reason='冻结')
        f, key, _, wt = self.feature('force')
        _commit(wt, 'src/x.py', 'x = 1\n', f'{studio.feature_tag(f, key)} x')
        self.assertTrue(self.set_done(key)[0])
        land = argparse.Namespace(action='land', op=None, project='demo', feature=key, json=False, force_frozen=True, reason='安全修复')
        with mock.patch.object(studio, 'db', return_value=self.conn), mock.patch.object(studio, 'caller', return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            studio.cmd_worktree(land)
        self.assertTrue(self.on_main('src/x.py'))
        self.assertTrue(studio.rows(self.conn, 'SELECT 1 FROM events WHERE kind="freeze-force-land"'))

    def test_background_land_queued_before_freeze_does_not_merge(self):
        """评审第 3 条：后台合回线程排队等锁期间开了冻结 → 拿到锁后放弃，按冻结记，不退回进行中。"""
        f, key, cam, wt = self.feature('race')
        _commit(wt, 'src/r.py', 'r = 1\n', f'{studio.feature_tag(f, key)} r')
        self.mark_done_raw(f, key)
        data = studio.seq_state(f, key)
        with studio.wtree.land_lock(Path(self.repo).resolve()):         # 别的功能正在合回：后台线程排队等锁
            with mock.patch.object(studio, 'freeze_blocks', return_value=None):
                self.assertEqual(studio.done_land_gate(self.conn, f, key, data, source='自动收工', background=True), (None, '合回进行中'))
            self.freeze('on', reason='中途冻结')
        studio.land_jobs_join(30)
        ok, info = studio.done_land_gate(self.conn, f, key, studio.seq_state(f, key), source='自动收工', background=True)
        self.assertTrue(ok, info)
        self.assertFalse(self.on_main('src/r.py'))
        self.assertEqual(self.stage_status(f, key), '已完成')
        self.assertEqual(studio.done_text(studio.seq_state(f, key)), '已完成·等解冻合回')

    def test_executor_cannot_toggle_freeze_and_codex_line_generated(self):
        f, key, cam, _ = self.feature('crew')
        with self.assertRaises(studio.MashuError) as cm:
            self.freeze('on', cam=studio.camera(self.conn, cam['id']), reason='我想冻结')
        self.assertEqual(cm.exception.code, 'permission_denied')
        self.assertIsNone(studio.freeze_state('demo'))
        self.freeze('on', reason='等安全评审', allow=['36'])
        codex = studio.project_codex(self.film)
        self.assertIn('main 冻结', codex)
        self.assertIn('#36', codex)
        self.freeze('off')
        self.assertNotIn('main 冻结', studio.project_codex(self.film))


# ---------------- C 等测试锁 / 有未提交改动不收工 ----------------

class TestLingerBusy(GuardBase):
    def _done_feature(self):
        f, key, cam, wt = self.feature('busy')
        _commit(wt, 'src/b.py', 'b = 1\n', f'{studio.feature_tag(f, key)} b')
        self.assertTrue(self.set_done(key)[0])
        return f, key, self.idle(cam), wt

    def _queue_entry(self, **info):
        qd = Path(testlock.queue_dir())
        qd.mkdir(parents=True, exist_ok=True)
        rec = dict(pid=os.getpid(), cwd='/', cmd='python3 -m unittest', since=time.time())
        rec.update(info)
        (qd / f'{os.getpid()}.json').write_text(json.dumps(rec))

    def test_36_scene_queued_for_test_lock_with_dirty_worktree_not_wrapped(self):
        """12-12 #36：功能已完成（收尾后追加），执行者在全机测试锁上排队，worktree 有未提交改动 → 修复前被当空闲收工。"""
        f, key, c, wt = self._done_feature()
        (wt / 'src' / 'b.py').write_text('b = 2  # 评审修复，还没提交\n')
        self._queue_entry(session=str(c['id']))
        studio.crew_linger_guard(self.conn)
        self.assertNotEqual(studio.camera(self.conn, c['id'])['state'], 'ended')
        self.assertTrue(studio.rows(self.conn, 'SELECT 1 FROM events WHERE kind="linger-hold"'))

    def test_dirty_worktree_alone_holds_and_tells_producer_once(self):
        f, key, c, wt = self._done_feature()
        (wt / 'src' / 'new.py').write_text('x = 1\n')
        for _ in range(2):
            studio._BUSY_CACHE.clear()
            studio.crew_linger_guard(self.conn)
        self.assertNotEqual(studio.camera(self.conn, c['id'])['state'], 'ended')
        self.assertEqual(len(self.producer_cards(key, '未提交改动')), 1)

    def test_queue_matched_by_worktree_cwd_and_released_after(self):
        f, key, c, wt = self._done_feature()
        self._queue_entry(cwd=str(wt), session='')
        self.assertEqual(studio.crew_testing(self.conn, c, studio.seq_state(f, key)), '在排队等测试锁')
        studio.crew_linger_guard(self.conn)
        self.assertNotEqual(studio.camera(self.conn, c['id'])['state'], 'ended')
        for p in Path(testlock.queue_dir()).glob('*.json'):
            p.unlink()
        studio._BUSY_CACHE.clear()
        studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'ended')

    def test_dead_queue_entry_ignored(self):
        f, key, c, _ = self._done_feature()
        qd = Path(testlock.queue_dir())
        qd.mkdir(parents=True, exist_ok=True)
        (qd / '999999.json').write_text(json.dumps(dict(pid=999999, cwd='/', session=str(c['id']))))
        self.assertEqual(testlock.waiting_and_running(), [])
        self.assertFalse((qd / '999999.json').exists())

    def test_testlock_registers_queue_while_waiting(self):
        """acquire 排队时写登记、拿到锁后删掉（真实跨进程：子进程持锁）。"""
        lock = os.environ['MASHU_CHECK_LOCK']
        holder = subprocess.Popen([sys.executable, '-c', 'import sys,time;sys.path.insert(0,sys.argv[1]);import testlock;'
                                   'testlock.acquire("hold");print("ok",flush=True);time.sleep(1.5)', str(ROOT / 'mashu')],
                                  stdout=subprocess.PIPE, text=True, env=dict(os.environ, MASHU_CHECK_LOCKED=''))
        self.assertEqual(holder.stdout.readline().strip(), 'ok')
        seen = []
        env_locked = os.environ.pop('MASHU_CHECK_LOCKED', None)
        try:
            fd = testlock.acquire('me', say=lambda t: seen.append(testlock.waiting_and_running()), lock=lock, poll=0.05)
        finally:
            if env_locked is not None:
                os.environ['MASHU_CHECK_LOCKED'] = env_locked
        holder.wait(10)
        holder.stdout.close()
        self.assertTrue(any(any(i['state'] == 'queued' and i['pid'] == os.getpid() for i in s) for s in seen))
        self.assertFalse(list(Path(testlock.queue_dir(lock)).glob('*.json')))
        if fd:
            os.close(fd)
            testlock._HELD.remove(fd)
        os.environ.pop('MASHU_CHECK_LOCKED', None)
        if env_locked is not None:
            os.environ['MASHU_CHECK_LOCKED'] = env_locked

    def test_hold_expires_after_cap_and_tells_producer(self):
        """评审第 2 条：扣留有上限，到点照常收工并告诉子脑；未提交改动也提醒执行者自己。"""
        f, key, c, wt = self._done_feature()
        (wt / 'src' / 'left.py').write_text('x = 1\n')
        studio.crew_linger_guard(self.conn)
        self.assertNotEqual(studio.camera(self.conn, c['id'])['state'], 'ended')
        self.assertTrue(studio.rows(self.conn, 'SELECT 1 FROM messages WHERE target=? AND text LIKE "%没提交%"', f'crew:demo/{key}'))
        studio.meta_set(self.conn, f'linger-hold-since:{c["id"]}', repr(time.time() - studio.LINGER_HOLD_MAX - 60))
        studio._BUSY_CACHE.clear()
        studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'ended')
        self.assertEqual(len(self.producer_cards(key, '扣留超时')), 1)

    def test_stale_holder_file_not_counted(self):
        """评审第 7 条：holder 文件留着、pid 还活着（被复用），但锁没人拿 → 不算在跑测试。"""
        lock = os.environ['MASHU_CHECK_LOCK']
        Path(lock).touch()
        Path(testlock.holder_path(lock)).write_text(json.dumps(dict(pid=os.getpid(), cwd='/', session='1', since=time.time())))
        self.assertEqual(testlock.waiting_and_running(), [])


# ---------------- B 人工卡挂久分流 ----------------

class TestHumanCardTriage(GuardBase):
    def _card(self, cam, **meta):
        c = studio.camera(self.conn, cam['id'])
        r = studio.create_report(self.conn, 'ask', c, 'demo', c['seq_key'], '请用户本人在网页确认', summary='等用户本人确认',
                                 meta=dict(meta or dict(human=1)))
        self.conn.execute('UPDATE reports SET holder="executive", holder_since=? WHERE id=?', (time.time() - 3 * 3600, r['id']))
        self.conn.commit()
        return studio.one(self.conn, 'SELECT * FROM reports WHERE id=?', r['id'])

    def _producer_wakes(self):
        return studio.rows(self.conn, 'SELECT * FROM messages WHERE target LIKE "producer:%" AND text LIKE "%挂久提醒%"')

    def test_human_card_two_hours_idle_crew_blocked_and_stopped_no_producer(self):
        f, key, cam, _ = self.feature('human', worktree=False)
        c = self.idle(cam)
        r = self._card(c)
        with mock.patch.object(studio, 'bg_tasks_of', return_value=0):
            res = studio.triage_reports(self.conn)
        self.assertEqual(res['auto_stopped'], 1)
        data = studio.seq_state(f, key)
        self.assertIn(f'等用户 #{r["id"]}', data['blocker'])
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'ended')
        self.assertFalse(self._producer_wakes())
        self.assertFalse(studio.rows(self.conn, 'SELECT 1 FROM events WHERE kind="human-card-crew-idle"'))
        # 用户答复：解除阻塞并叫醒执行者
        studio._resume_after_user_reply(self.conn, studio.one(self.conn, 'SELECT * FROM reports WHERE id=?', r['id']), '可以')
        self.assertFalse(studio.seq_state(f, key).get('blocker'))
        self.assertTrue(studio.rows(self.conn, 'SELECT 1 FROM messages WHERE target=? AND kind="note"', f'crew:demo/{key}'))

    def test_bg_task_keeps_crew_and_logs_problem_signal_once(self):
        f, key, cam, _ = self.feature('bg', worktree=False)
        c = self.idle(cam)
        self._card(c)
        with mock.patch.object(studio, 'bg_tasks_of', return_value=1):
            studio.triage_reports(self.conn)
            studio.triage_reports(self.conn)
        self.assertNotEqual(studio.camera(self.conn, c['id'])['state'], 'ended')
        self.assertFalse(studio.seq_state(f, key).get('blocker'))
        self.assertFalse(self._producer_wakes())
        self.assertEqual(len(studio.rows(self.conn, 'SELECT 1 FROM events WHERE kind="human-card-crew-idle"')), 1)

    def test_plain_card_still_reminds_producer(self):
        f, key, cam, _ = self.feature('plain', worktree=False)
        c = self.idle(cam)
        r = studio.create_report(self.conn, 'ask', c, 'demo', key, '选 A 还是 B', summary='选方案', options=['A', 'B'])
        self.conn.execute('UPDATE reports SET holder="executive", holder_since=? WHERE id=?', (time.time() - 3 * 3600, r['id']))
        self.conn.commit()
        with mock.patch.object(studio, 'bg_tasks_of', return_value=0):
            studio.triage_reports(self.conn)
        self.assertTrue(self._producer_wakes())
        self.assertNotEqual(studio.camera(self.conn, c['id'])['state'], 'ended')


# ---------------- A 推送只推线上版本 ----------------

class TestDevPush(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='mashu-t60push-')
        cls.base = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.n = getattr(self, 'n', 0)
        d = Path(tempfile.mkdtemp(dir=self.base))
        self.origin, self.repo, self.home = d / 'origin.git', d / 'repo', d / 'state'
        _run(d, 'git', 'init', '-q', '--bare', '-b', 'main', str(self.origin))
        self.repo.mkdir()
        _run(self.repo, 'git', 'init', '-q', '-b', 'main')
        _run(self.repo, 'git', 'config', 'user.email', 't@example.com')
        _run(self.repo, 'git', 'config', 'user.name', 'T')
        self.v1 = _commit(self.repo, 'a.txt', '1\n', 'v1')
        _run(self.repo, 'git', 'remote', 'add', 'origin', str(self.origin))
        _run(self.repo, 'git', 'push', '-q', 'origin', 'main')
        self.v2 = _commit(self.repo, 'a.txt', '2\n', 'v2 已发布')
        self.v3 = _commit(self.repo, 'a.txt', '3\n', 'v3 没发布')
        self.home.mkdir()
        (self.home / 'runtime.json').write_text(json.dumps(dict(sha=self.v2, prev_sha=self.v1), indent=2))
        self._env = os.environ.get('MASHU_HOME')
        os.environ['MASHU_HOME'] = str(self.home)

    def tearDown(self):
        if self._env is None:
            os.environ.pop('MASHU_HOME', None)
        else:
            os.environ['MASHU_HOME'] = self._env

    def remote_main(self):
        return _run(self.origin, 'git', 'rev-parse', 'main')

    def test_server_started_before_release_counts_as_not_serving(self):
        """评审第 5 条：runtime.sha 读的是磁盘，旧进程也会答新 sha；进程启动早于发布时间就当没在跑这个版本。"""
        import datetime
        rel = datetime.datetime.now().astimezone().isoformat(timespec='seconds')
        (self.home / 'runtime.json').write_text(json.dumps(dict(sha=self.v2, released_at=rel), indent=2))
        self.assertTrue(devpush.process_older_than_release(dict(server=dict(started=time.time() - 600)), self.home))
        self.assertFalse(devpush.process_older_than_release(dict(server=dict(started=time.time() + 1)), self.home))
        self.assertFalse(devpush.process_older_than_release(dict(), self.home))

    def test_check_rejects_when_served_sha_differs(self):
        ok, why, _ = devpush.check(self.repo, self.v2, served=self.v3)
        self.assertFalse(ok)
        ok, why, _ = devpush.check(self.repo, self.v2, served='')
        self.assertFalse(ok)

    def test_check_rejects_non_fast_forward(self):
        other = self.base / f'other-{id(self)}'
        _run(self.base, 'git', 'clone', '-q', str(self.origin), str(other))
        _run(other, 'git', 'config', 'user.email', 't@example.com')
        _run(other, 'git', 'config', 'user.name', 'T')
        _commit(other, 'b.txt', 'x\n', '别的设备推的')
        _run(other, 'git', 'push', '-q', 'origin', 'main')
        ok, why, _ = devpush.check(self.repo, self.v2, served=self.v2)
        self.assertFalse(ok)
        self.assertIn('快进', why)

    def test_check_ok_then_push_only_live_sha(self):
        ok, why, rsha = devpush.check(self.repo, self.v2, served=self.v2)
        self.assertTrue(ok, why)
        self.assertEqual(rsha, self.v1)
        self.assertEqual(devpush.live_sha(self.home), self.v2)
        self.assertEqual(devpush.install_hook(self.repo), 'installed')
        _run(self.repo, 'git', 'push', '-q', 'origin', f'{self.v2}:refs/heads/main')
        self.assertEqual(self.remote_main(), self.v2)

    def test_pre_push_hook_blocks_main_beyond_live_but_not_branches_and_chains(self):
        hooks = devpush.hooks_dir(self.repo)
        hooks.mkdir(parents=True, exist_ok=True)
        marker = self.repo.parent / 'chained.log'
        (hooks / 'pre-push').write_text(f'#!/bin/sh\ncat >/dev/null\necho called >> "{marker}"\nexit 0\n')
        (hooks / 'pre-push').chmod(0o755)
        self.assertEqual(devpush.install_hook(self.repo), 'chained')
        self.assertEqual(devpush.install_hook(self.repo), 'present')
        r = subprocess.run(['git', '-C', str(self.repo), 'push', 'origin', 'main'], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('拒绝推送 main', r.stderr)
        self.assertEqual(self.remote_main(), self.v1)
        self.assertTrue(marker.exists())                        # 原钩子被链式调用
        _run(self.repo, 'git', 'push', '-q', 'origin', 'main:refs/heads/feature-x')     # 分支推送不受影响
        _run(self.repo, 'git', 'push', '-q', 'origin', f'{self.v2}:refs/heads/main')
        self.assertEqual(self.remote_main(), self.v2)


# ---------------- E 自迭代跨项目挂号 ----------------

class TestSelfIterCrossProject(GuardBase):
    def setUp(self):
        super().setUp()
        import selfiter_loop
        self.L = selfiter_loop
        self.other = self.base / 'caesar_games'
        self.other.mkdir()
        _run(self.other, 'git', 'init', '-q', '-b', 'main')
        _run(self.other, 'git', 'config', 'user.email', 't@example.com')
        _run(self.other, 'git', 'config', 'user.name', 'T')
        self.sha = _commit(self.other, '.mashu/tools/check_lifecycle.py', 'print(1)\n', '#184 生命周期检查')
        studio.greenlight(self.conn, str(self.other), 'caesar-games', '凯撒游戏')

    def test_commit_and_guard_with_project_prefix(self):
        full = self.L.commit_exists(f'caesar_games:{self.sha[:7]}')
        self.assertEqual(full, f'caesar-games:{self.sha}')
        self.assertIsNone(self.L.commit_exists(f'caesar-games:{"0" * 7}'))
        with self.assertRaises(ValueError):
            self.L.commit_exists('nosuch:abcdef1')
        x = dict(guard='caesar_games:.mashu/tools/check_lifecycle.py', area='harness')
        self.assertEqual(self.L.guard_path(x), '.mashu/tools/check_lifecycle.py')
        self.assertEqual(self.L.guard_root(x).resolve(), self.other.resolve())
        self.assertTrue(self.L.guard_ok(x))
        self.assertFalse(self.L.guard_ok(dict(guard='.mashu/tools/check_lifecycle.py', area='harness')))   # 不带前缀按麻薯仓库查
        res = self.L.landing(self.conn, dict(commit_sha=full))
        self.assertTrue(res['landed'], res)
        self.assertEqual(res['sha'], self.sha)

    def test_link_args_accept_and_reject(self):
        import selfiter
        args = argparse.Namespace(feature=None, commit=f'caesar_games:{self.sha[:8]}', guard='caesar_games:.mashu/tools/check_lifecycle.py',
                                  guard_note=None, scope=None, route=None)
        cols = selfiter._link_args(self.conn, args, {})
        self.assertEqual(cols['commit_sha'], f'caesar-games:{self.sha}')
        self.assertEqual(cols['guard'], 'caesar-games:.mashu/tools/check_lifecycle.py')
        bad = argparse.Namespace(feature=None, commit='nosuch:abcdef1', guard=None, guard_note=None, scope=None, route=None)
        with self.assertRaises(SystemExit):
            selfiter._link_args(self.conn, bad, {})
        bad2 = argparse.Namespace(feature=None, commit=None, guard='caesar-games:no/such.py', guard_note=None, scope=None, route=None)
        with self.assertRaises(SystemExit):
            selfiter._link_args(self.conn, bad2, {})


if __name__ == '__main__':
    unittest.main()
