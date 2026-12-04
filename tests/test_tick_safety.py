"""调度一拍的安全阀（12-03 22:35 事故）：
- 真实 state 配测试 tmux socket 时拒绝调度，不写库；
- 一拍里多数在跑会话的窗格同时查不到：跳过这一拍，连续 3 拍才认账。
全部在临时目录与测试 socket 中运行，不触碰真实 state/。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_studio import Base, studio  # noqa: E402


class TickSafetyTests(Base):
    def _insert_running(self, n):
        self.ids = []
        for i in range(n):
            cur = self.conn.execute('INSERT INTO cameras(role, name, state, pane) VALUES("crew", ?, "running", ?)',
                                    (f'c{i}', f'%{900 + i}'))
            self.ids.append(cur.lastrowid)
        self.conn.commit()

    def _states(self):
        """只看测试自己插入的机位（tick 本身可能会补建助手机位）。"""
        q = ','.join('?' * len(self.ids))
        return [r[0] for r in self.conn.execute(f'SELECT state FROM cameras WHERE id IN ({q}) ORDER BY id', self.ids).fetchall()]

    def test_mass_gone_skipped_for_two_ticks_then_accepted(self):
        self._insert_running(3)
        studio._MASS_GONE_SKIPS[0] = 0
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            studio.tick(self.conn)
            self.assertEqual(self._states(), ['running'] * 3, '第一拍多数消失：不能标退出')
            studio.tick(self.conn)
            self.assertEqual(self._states(), ['running'] * 3, '第二拍仍跳过')
            studio.tick(self.conn)
        self.assertEqual(self._states(), ['ended'] * 3, '连续 3 拍都消失才认账')
        self.assertEqual(studio._MASS_GONE_SKIPS[0], 0)
        kinds = [r[0] for r in self.conn.execute('SELECT kind FROM events').fetchall()]
        self.assertIn('tick-skip-mass-exit', kinds)

    def test_minority_gone_is_reaped_normally(self):
        self._insert_running(4)
        studio._MASS_GONE_SKIPS[0] = 0
        alive = {'%900', '%901', '%902'}          # 只有 1 个消失，属于真退出
        with mock.patch.object(studio, 'alive_panes', return_value=alive):
            studio.tick(self.conn)
        # 只有窗格真的不在了的那个按「exited」收掉；仍在窗格里的不能因为它被判退出。
        # （其余机位会被别的守卫按 wrap 收掉，那是合成数据没有会话文件的副作用，与本安全阀无关。）
        rows = self.conn.execute('SELECT pane, state, ended_reason FROM cameras WHERE id IN (%s) ORDER BY id'
                                 % ','.join('?' * len(self.ids)), self.ids).fetchall()
        self.assertEqual(rows[3][2], 'exited')
        self.assertFalse(any(r[2] == 'exited' for r in rows[:3]), '仍在窗格里的机位不得按退出收掉')

    def test_refuses_test_socket_on_real_state(self):
        self._insert_running(2)
        real = (studio.CONTENT / 'state')
        saved = studio.HOME
        studio.HOME = real
        self.addCleanup(setattr, studio, 'HOME', saved)
        with self.assertRaisesRegex(RuntimeError, '拒绝调度'):
            studio.tick(self.conn)
        studio.HOME = saved
        self.assertEqual(self._states(), ['running', 'running'], '拒跑时不得改库')


class AliveSeqPaneTests(Base):
    def test_finds_live_pane_of_same_feature_only(self):
        studio.ensure_tmux()
        pane = studio.tmux('new-window', '-d', '-t', f'{studio.session_name()}:', '-n', 'film-x',
                           '-P', '-F', '#{pane_id}', '--', 'sleep', '300')
        studio.tmux('set-option', '-p', '-t', pane, '@mashu_seq', '65-xianxia-f5', check=False)
        studio.tmux('set-option', '-p', '-t', pane, '@mashu_film', 'caesar-games', check=False)
        self.assertEqual(studio.alive_seq_pane('65-xianxia-f5', 'caesar-games'), pane)
        self.assertIsNone(studio.alive_seq_pane('65-xianxia-f5', 'mashu'), '同编号不同项目不算同一功能')
        self.assertIsNone(studio.alive_seq_pane('66-other-feature', 'caesar-games'))
        self.assertIsNone(studio.alive_seq_pane(''))


if __name__ == '__main__':
    unittest.main()
