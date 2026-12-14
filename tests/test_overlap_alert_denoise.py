"""#57 并行「改动范围重叠」提醒去噪：只在 git 真冲突时提醒、合成一条、不刷项目频道。

AC-1 今天场景重放：多个 worktree 功能同时声明改 mashu/studio.py（改不同函数）→ 频道零条重叠消息，协作板每个功能开工一行，真冲突检查不出提醒
AC-2 两个分支改同一行 → 两个执行者各一条点对点提醒 + 子脑收件箱一条（写清文件、行号、提交号）；HEAD 不变 / 同一组冲突不再提醒
AC-3 收尾后追加中：同一功能一天最多一条事件，不附范围重叠
AC-4 主目录里两个会话改同一个文件 → 写入提醒照常；旧开关 overlap_legacy_alerts 恢复旧行为
另测：功能与 main 之间的冲突、主目录未提交改动与 worktree 分支的冲突、tick 间隔、状态接口调用链不含预演
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
import worktrees as wtree  # noqa: E402
from test_parallel_worktree_collab import ParallelWorktreeCollabBase  # noqa: E402
from test_worktrees import _commit  # noqa: E402


def _body(n=10, patch=None):
    """n 个互相隔开的函数块；patch={序号: 返回值} 改其中几个。"""
    patch = patch or {}
    return ''.join(f'def f{i}():\n    return {patch.get(i, i)}\n\n\n\n' for i in range(1, n + 1))


class OverlapBase(ParallelWorktreeCollabBase):
    def setUp(self):
        super().setUp()
        _commit(self.repo, 'mashu/studio.py', _body(), 'studio')
        studio.CONFIG_OVERRIDES['overlap_check_minutes'] = 15

    def _wt_feature(self, slug, touches=('mashu/studio.py',)):
        f, key, cam = studio.pitch(self.conn, 'demo', slug, f'{slug} 任务', touches=list(touches), worktree=True)
        studio.prepare_worktree(self.conn, cam)
        cam = self._set_running(cam)
        wt = Path(studio.feature_worktree(studio.seq_state(f, key))['path'])
        return f, key, cam, wt

    def _count(self, sql, *a):
        return studio.one(self.conn, sql, *a)['n']

    def _inbox(self, cam):
        return [r['text'] for r in studio.rows(self.conn, 'SELECT * FROM peer_inbox WHERE camera_id=?', cam['id'])]


class TestKickoffAndReplay(OverlapBase):
    def test_replay_many_features_no_channel_noise(self):
        """AC-1：4 个功能各在 worktree 里改 studio.py 的不同函数，开工零条频道消息，协作板每个后到的功能一行。"""
        studio.CONFIG_OVERRIDES['stages'] = 9
        feats = []
        for i in range(4):
            f, key, cam = studio.pitch(self.conn, 'demo', f'feat{i}', f'任务{i}', touches=['mashu/studio.py'], worktree=True)
            studio.prepare_worktree(self.conn, cam)
            feats.append((key, cam))

        def fake_launch(conn, cid):
            conn.execute('UPDATE cameras SET state="running", pane=? WHERE id=?', (f'%{cid}', cid))
            conn.commit()

        with mock.patch.object(studio, 'launch', side_effect=fake_launch):
            studio.launch_queue(self.conn)
        self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE target="producer:demo" AND text LIKE "%重叠%"'), 0)
        self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE text LIKE "%并行，改动范围重叠%"'), 0)
        board, _ = studio.board_page(self.film, None, 50)
        kick = [e for e in board if e['author'] == '调度器' and '开工' in e['text']]
        self.assertEqual(len(kick), 3)
        self.assertIn('mashu/studio.py', kick[-1]['text'])
        self.assertIn('分工见法典', kick[-1]['text'])
        # 每人在自己的 worktree 里改不同的函数并提交 → 预演无冲突，不提醒
        for i, (key, _) in enumerate(feats):
            wt = Path(studio.feature_worktree(studio.seq_state(self.film, key))['path'])
            _commit(wt, 'mashu/studio.py', _body(patch={1 + i * 2: 100 + i}), f'改 f{1 + i * 2}')
        self._make_producer()
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 0)
        self.assertEqual(self._count('SELECT COUNT(*) n FROM events WHERE kind="overlap-conflict"'), 0)
        self.assertEqual(self._count('SELECT COUNT(*) n FROM peer_inbox'), 0)

    def test_legacy_switch_restores_old_alert(self):
        studio.CONFIG_OVERRIDES['stages'] = 9
        studio.CONFIG_OVERRIDES['overlap_legacy_alerts'] = True
        cams = []
        for i in range(2):
            f, key, cam = studio.pitch(self.conn, 'demo', f'old{i}', f'任务{i}', touches=['mashu/studio.py'])
            cams.append(cam)

        def fake_launch(conn, cid):
            conn.execute('UPDATE cameras SET state="running", pane=? WHERE id=?', (f'%{cid}', cid))
            conn.commit()

        with mock.patch.object(studio, 'launch', side_effect=fake_launch):
            studio.launch_queue(self.conn)
        self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE target="producer:demo" AND text LIKE "%改动范围重叠%"'), 1)
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 0)       # 旧开关下不跑预演


class TestRealConflict(OverlapBase):
    def _two_conflicting(self):
        fa, ka, ca, wa = self._wt_feature('fa')
        fb, kb, cb, wb = self._wt_feature('fb')
        self.prod = self._make_producer()
        _commit(wa, 'mashu/studio.py', _body(patch={3: 111}), 'A 改 f3')
        _commit(wb, 'mashu/studio.py', _body(patch={3: 222}), 'B 改 f3')
        return ka, ca, wa, kb, cb, wb

    def test_same_lines_alert_once_to_both_and_producer(self):
        """AC-2：改同一行 → 两个执行者各一条、子脑一条，写清文件/行号/提交号；HEAD 不变与同一组冲突不再提醒；不进频道。"""
        ka, ca, wa, kb, cb, wb = self._two_conflicting()
        n_msgs = self._count('SELECT COUNT(*) n FROM messages')
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 1)
        for cam in (ca, cb):
            box = self._inbox(cam)
            self.assertEqual(len(box), 1)
            self.assertIn('真冲突预警', box[0])
            self.assertIn('mashu/studio.py', box[0])
            self.assertRegex(box[0], r'第 \d+-\d+ 行')
            self.assertRegex(box[0], r'最后改于 [0-9a-f]{7,}')
        prod_box = self._inbox(self.prod)
        self.assertEqual(len(prod_box), 1)
        self.assertIn('mashu/studio.py', prod_box[0])
        self.assertEqual(self._count('SELECT COUNT(*) n FROM messages'), n_msgs)          # 频道 / 子脑消息流没新增
        self.assertEqual(self._count('SELECT COUNT(*) n FROM events WHERE kind="overlap-conflict"'), 1)
        # HEAD 不变：再跑不重算不再发
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 0)
        # A 又提交了别处的新改动（同一组冲突文件）：不再提醒
        _commit(wa, 'mashu/studio.py', _body(patch={3: 111, 8: 888}), 'A 再改 f8')
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 0)
        self.assertEqual(len(self._inbox(ca)), 1)
        # 冲突解决（B 改到别的函数）后再冲突才会重新提醒
        _commit(wb, 'mashu/studio.py', _body(patch={3: 111, 5: 555}), 'B 对齐 A')
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 0)
        _commit(wb, 'mashu/studio.py', _body(patch={3: 333, 5: 555}), 'B 又改 f3')
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 1)
        self.assertEqual(len(self._inbox(ca)), 2)

    def test_interval_gate_and_no_commit_no_alert(self):
        """每 15 分钟一次；还没提交的功能不提醒。"""
        fa, ka, ca, wa = self._wt_feature('ga')
        fb, kb, cb, wb = self._wt_feature('gb')
        self._make_producer()
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 0)       # 都没提交
        _commit(wa, 'mashu/studio.py', _body(patch={3: 1}), 'A')
        self.assertEqual(studio.overlap_conflict_tick(self.conn), 0)                   # 15 分钟内不重跑（上一拍刚跑过）
        _commit(wb, 'mashu/studio.py', _body(patch={3: 2}), 'B')
        self.assertEqual(studio.overlap_conflict_tick(self.conn), 0)                   # 仍在间隔内
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 1)       # 到点（force 模拟）才报

    def test_branch_vs_main_conflict_notifies_only_crew_and_producer(self):
        """功能与 main 之间：main 先前进改了同一行 → 只提醒这个功能的执行者和子脑。"""
        fa, ka, ca, wa = self._wt_feature('ma')
        self.prod = self._make_producer()
        _commit(wa, 'mashu/studio.py', _body(patch={4: 41}), 'A 改 f4')
        _commit(self.repo, 'mashu/studio.py', _body(patch={4: 99}), 'main 改 f4')
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 1)
        box = self._inbox(ca)
        self.assertEqual(len(box), 1)
        self.assertIn('main', box[0])
        self.assertEqual(len(self._inbox(self.prod)), 1)

    def test_dirty_main_checkout_vs_worktree_branch(self):
        """一个在主目录（未提交改动）、一个在 worktree：用主目录未提交的 diff 和分支对比。"""
        fa, ka, ca, wa = self._wt_feature('wa')
        _, km, cm = studio.pitch(self.conn, 'demo', 'inmain', '主目录任务', touches=['mashu/studio.py'])
        cm = self._set_running(cm)
        self.prod = self._make_producer()
        _commit(wa, 'mashu/studio.py', _body(patch={6: 61}), 'A 改 f6')
        (self.repo / 'mashu/studio.py').write_text(_body(patch={6: 66}))                # 主目录未提交
        self.assertEqual(studio.overlap_conflict_tick(self.conn, force=True), 1)
        self.assertEqual(len(self._inbox(ca)), 1)
        self.assertEqual(len(self._inbox(cm)), 1)
        self.assertEqual((self.repo / 'mashu/studio.py').read_text(), _body(patch={6: 66}))   # 预演没动主目录

    def test_not_in_state_call_chain(self):
        """AC-5：真冲突预演只在 tick 里，不在 /api/state 调用链。"""
        calls = []
        with mock.patch.object(studio, 'overlap_conflict_tick', side_effect=lambda *a, **k: calls.append(1)), \
             mock.patch.object(wtree, 'merge_conflicts', side_effect=lambda *a, **k: calls.append(2)):
            studio.status_data(self.conn)
        self.assertEqual(calls, [])


class TestPostDoneOncePerDay(OverlapBase):
    def test_once_a_day_and_no_overlap_attached(self):
        """同一功能一天只更新原功能频道通报，不另推协作板或重叠会话。"""
        f, k1, c1 = studio.pitch(self.conn, 'demo', 'pd1', '做完的', touches=['mashu/studio.py'])
        _, k2, c2 = studio.pitch(self.conn, 'demo', 'pd2', '在跑的', touches=['mashu/studio.py'])
        self._set_running(c1)
        self._set_running(c2)
        st = studio.seq_state(f, k1)
        st['stages'][0]['status'] = '已完成'
        studio.save_state(f, k1, st)
        self.assertTrue(studio.notify_post_done_activity(self.conn, f, k1, reason='用户发消息', actor='executive', cam=c1))
        self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE text LIKE "%收尾后追加%"'), 1)
        self.assertEqual(self._count('SELECT COUNT(*) n FROM peer_inbox'), 0)
        ev = studio.one(self.conn, 'SELECT * FROM events WHERE kind="post-done-followup"')
        self.assertEqual(json.loads(ev['detail'])['overlaps'], [])
        board, _ = studio.board_page(f, None, 20)
        self.assertFalse(any('收尾后追加中' in e['text'] for e in board))
        # 同一天再唤起（不同会话）不再记
        c1b = dict(c1, id=c1['id'] + 1000)
        self.assertFalse(studio.notify_post_done_activity(self.conn, f, k1, reason='又被唤起', actor='x', cam=c1b))
        self.assertEqual(self._count('SELECT COUNT(*) n FROM events WHERE kind="post-done-followup"'), 1)
        self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE text LIKE "%收尾后追加%"'), 1)
        # 换一天可以再记一次
        mk = f'post_done_notified:{f["id"]}/{k1}'
        prev = json.loads(studio.meta_get(self.conn, mk))
        prev['day'] = '2000-01-01'
        studio.meta_set(self.conn, mk, json.dumps(prev))
        self.assertTrue(studio.notify_post_done_activity(self.conn, f, k1, reason='隔天', actor='x', cam=c1b))


class TestSharedCheckoutEditReminder(OverlapBase):
    def test_main_dir_same_file_still_reminds(self):
        """AC-4：主目录里两个会话改同一个文件，写入提醒照常；其中一方在 worktree 则不发。"""
        f, ka, ca = studio.pitch(self.conn, 'demo', 'ra', 'A', touches=['src/shared.py'])
        _, kb, cb = studio.pitch(self.conn, 'demo', 'rb', 'B', touches=['src/shared.py'])
        ca, cb = self._set_running(ca), self._set_running(cb)
        self.assertIsNone(studio.edit_guard(self.conn, cb, f, self.repo / 'src/shared.py'))
        board, _ = studio.board_page(f, None, 20)
        self.assertEqual(len([e for e in board if e['author'] == '写入提醒']), 1)


if __name__ == '__main__':
    unittest.main()
