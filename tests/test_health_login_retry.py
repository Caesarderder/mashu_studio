"""会话健康守卫（2026-12-08 caesar-games「开始懂了」「余额」空转 ~1.5 小时）：
- 登录过期（Login reached its time limit / Please run /login）：卡住后重开会话，能接回就 --resume；
  同一位置 30 分钟内最多 2 次，之后提醒用户去终端 /login，不再循环；
- 自动“继续”的粘贴会改屏幕，不能清零重试次数；只有 transcript 真有新进展才清零；重试到上限就停。
屏幕、tmux、transcript、会话启动都用替身，不碰真实 state/。"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_studio import Base, studio  # noqa: E402

LOGIN_SCREEN = '⏺ 好的，继续改第 3 章。\n  ⎿  Login reached its time limit · Please run /login\n'
API_SCREEN = '⏺ 正在处理\n  ⎿  API Error: Request timed out.\n'


class HealthLoginRetryTests(Base):
    def setUp(self):
        super().setUp()
        studio._health_tick[0] = 0.0
        studio._health_seen.clear()
        studio._health_retry.clear()
        self.addCleanup(studio._health_seen.clear)
        self.addCleanup(studio._health_retry.clear)
        self.screen = LOGIN_SCREEN
        self.tmt = 1000.0          # transcript 修改时间：测试里默认不再写入（没有新进展）
        self.alerts = []
        self.crews = []
        self.pastes = []
        self.cid = self._insert_cam()
        patches = [
            mock.patch.object(studio, 'alive_panes', side_effect=lambda: {'%7'}),
            mock.patch.object(studio, 'screen', side_effect=lambda pane: self.screen),
            mock.patch.object(studio, 'transcript_mtime', side_effect=lambda conn, c: self.tmt),
            mock.patch.object(studio, 'health_alert', side_effect=lambda conn, text: self.alerts.append(text)),
            mock.patch.object(studio, 'paste', side_effect=lambda pane, text: self.pastes.append(text)),
            mock.patch.object(studio, 'film', side_effect=lambda conn, fid: {'id': fid, 'title': '测试功能', 'producer_name': '甲'}
                              if fid else None),
            mock.patch.object(studio, 'kickoff_pending', return_value=False),
            mock.patch.object(studio, 'camera_cwd', return_value='/tmp'),
            mock.patch.object(studio, 'has_transcript', return_value=True),
            mock.patch.object(studio, 'end_camera', side_effect=self._fake_end),
            mock.patch.object(studio, 'request_crew', side_effect=self._fake_request_crew),
            mock.patch.object(studio, 'continue_prompt', side_effect=lambda f, k, extra='': 'CONT:' + extra),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    # ---------- 替身与辅助 ----------

    def _insert_cam(self, role='crew', state='running', claude_sid='sid-1'):
        now = time.time()
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, pane, claude_sid, started_at, last_active, last_stop, updated) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (role, 'f1', '69-demo', '开始懂了', state, '%7', claude_sid, now - 600, now - 300, now - 900, now - 300))
        self.conn.commit()
        return cur.lastrowid

    def _fake_end(self, conn, cid, reason, detail=None):
        conn.execute('UPDATE cameras SET state="ended", ended_reason=?, updated=? WHERE id=?', (reason, time.time(), cid))
        conn.commit()
        return studio.camera(conn, cid)

    def _fake_request_crew(self, conn, f, key, prompt, resume_sid=None, last_from=None):
        cur = conn.execute('INSERT INTO cameras(role, film_id, seq_key, name, state, prompt, resume_sid, claude_sid, updated) '
                           'VALUES("crew",?,?,?,"queued",?,?,?,?)', (f['id'], key, '新执行者', prompt, resume_sid, resume_sid,
                                                                    time.time()))
        conn.commit()
        self.crews.append(dict(film_id=f['id'], key=key, prompt=prompt, resume_sid=resume_sid))
        return studio.camera(conn, cur.lastrowid), True

    def _guard(self):
        studio._health_tick[0] = 0.0
        studio.health_guard(self.conn)

    def _stall(self, sec):
        """假装屏幕和 transcript 已经静止 sec 秒（stalled = sec）。
        “继续”会把 last_active 改成当前时间，所以每次都把它拨回去，和真实流程一样从这一刻重新计静止时间。"""
        studio._health_seen[self.cid][2] = time.time() - sec
        self.conn.execute('UPDATE cameras SET last_active=? WHERE id=?', (time.time() - 300, self.cid))
        self.conn.commit()

    def _row(self):
        return self.conn.execute('SELECT state, ended_reason, health, health_note FROM cameras WHERE id=?',
                                 (self.cid,)).fetchone()

    # ---------- 登录过期 ----------

    def test_login_expired_restarts_with_resume_and_records_event(self):
        self._guard()                  # 第一拍只记屏幕签名
        self._stall(100)
        self._guard()
        state, reason, _, _ = self._row()
        self.assertEqual((state, reason), ('ended', 'login-expired'), '登录过期要收掉旧会话')
        self.assertEqual(len(self.crews), 1, '应当重开一个执行者')
        self.assertEqual(self.crews[0]['resume_sid'], 'sid-1', '能接回就 --resume 原会话')
        self.assertTrue(self.crews[0]['prompt'].startswith('[系统] 登录已过期'), self.crews[0]['prompt'])
        self.assertEqual(self.pastes, [], '登录过期不能再粘“继续”，那只会空转')
        texts = [r[0] for r in self.conn.execute('SELECT text FROM messages WHERE kind="event"').fetchall()]
        self.assertTrue(any('登录过期' in t and '接回原对话' in t for t in texts), texts)
        self.assertEqual(self.alerts, [], '成功重开不打扰用户')

    def test_login_expired_without_transcript_restarts_fresh(self):
        with mock.patch.object(studio, 'has_transcript', return_value=False):
            self._guard()
            self._stall(100)
            self._guard()
        self.assertEqual(self.crews[0]['resume_sid'], None, '接不回原对话就开新会话')
        self.assertTrue(self.crews[0]['prompt'].startswith('CONT:[系统] 登录已过期'), self.crews[0]['prompt'])

    def test_login_expired_gives_up_after_two_restarts_and_tells_user(self):
        now = time.time()
        for _ in range(2):
            self.conn.execute('INSERT INTO cameras(role, film_id, seq_key, state, ended_reason, updated) '
                              'VALUES("crew","f1","69-demo","ended","login-expired",?)', (now,))
        self.conn.commit()
        self._guard()
        self._stall(100)
        self._guard()
        self.assertEqual(self.crews, [], '30 分钟内已重开两次，不能再重开')
        state, _, health, note = self._row()
        self.assertEqual(state, 'running', '没重开就不收掉原会话')
        self.assertEqual(health, 'apierr')
        self.assertIn('/login', note)
        self.assertEqual(len(self.alerts), 1, '提醒用户一次')
        self._stall(200)
        self._guard()
        self.assertEqual(len(self.alerts), 1, '同一状态不重复提醒')

    def test_quoted_phrase_in_prose_is_not_login_expiry(self):
        self.screen = '⏺ 我在 studio.py 里加了 LOGIN_EXPIRED_RE，它认 Login reached its time limit 这句。\n'
        self._guard()
        self._stall(100)
        self._guard()
        self.assertEqual(self.crews, [], '正文里引用这句话不算登录过期')
        self.assertEqual(self._row()[0], 'running')

    def test_login_regex_only_matches_system_error_lines(self):
        self.assertIsNotNone(studio.LOGIN_EXPIRED_RE.search('  ⎿  Login reached its time limit · Please run /login'))
        self.assertIsNotNone(studio.LOGIN_EXPIRED_RE.search('API Error: OAuth token has expired'))
        self.assertIsNone(studio.LOGIN_EXPIRED_RE.search('    LOGIN_EXPIRED_RE = re.compile("Login reached its time limit")'))

    # ---------- API 报错重试：粘贴不能清零 ----------

    def test_retry_count_survives_paste_echo_and_stops_at_max(self):
        """旧逻辑：每次粘贴“继续”都改屏幕 → 清零重试次数 → 无限空转。现在必须在上限停下。"""
        self.screen = API_SCREEN
        self._guard()
        for i in range(6):
            self._stall(100)
            if studio._health_retry.get(self.cid):
                studio._health_retry[self.cid][1] -= 200     # 让 2 分钟的重试间隔过去
            self._guard()                                    # 报错仍在、屏幕静止 → 继续一次，或已用完
            self.screen = API_SCREEN + f'[系统] 刚才调用接口出错 #{i}\n'   # 粘贴的回声改了屏幕
            self._guard()                                    # 屏幕变化：报错还挂着，不算恢复
        self.assertEqual(len(self.pastes), studio.cfg('api_retry_max'), '自动继续只能发 api_retry_max 次')
        self.assertEqual(studio._health_retry[self.cid][0], studio.cfg('api_retry_max'))
        self.assertEqual(self._row()[2], 'apierr')
        self.assertIn('用完', self._row()[3])

    def test_retry_count_cleared_only_by_transcript_progress(self):
        self.screen = API_SCREEN
        self._guard()
        self._stall(100)
        self._guard()                                        # 第一次“继续”
        self.assertEqual(studio._health_retry[self.cid][0], 1)
        retry_at = studio._health_retry[self.cid][1]
        # 粘贴后报错消失、屏幕变了，但 transcript 只有粘贴那几秒的写入：标记清掉，次数保留
        self.screen = '⏺ 收到\n'
        self.tmt = retry_at + 3
        self._guard()
        self.assertNotEqual(self._row()[2], 'apierr', '报错已从屏幕消失，显示上恢复')
        self.assertEqual(studio._health_retry[self.cid][0], 1, '没有真实进展，次数不能清')
        # transcript 在“继续”之后 30 秒以上还有写入：真有进展，次数清零
        self.screen = '⏺ 收到，继续写第 3 章\n'
        self.tmt = retry_at + 60
        self._guard()
        self.assertNotIn(self.cid, studio._health_retry, '真有进展才清零重试次数')


if __name__ == '__main__':
    unittest.main()
