"""测试 #31：功能合入后自动请主脑发布 + 同版本重启不带走会话（自迭代 #110 / #111，事故小复盘 #16）。

覆盖：
- AC-1：麻薯功能（[mashu#N]）合入 main 且 HEAD ≠ 线上 sha 时，替主脑排一条带 release_sha 的请求；同一个 HEAD 只排一次；
  HEAD = 线上 sha 不排；别的项目（非 [mashu#N] 提交）不排；完成通报卡末尾有「线上仍是 …」一行。
- AC-2：同版本 10 分钟内重复重启：服务端 409（带在跑会话列表），带 force 放行并记 audit；换版本发布不受影响；
  确认拦截不被记成发布失败。
- AC-3：同版本「只重启网页服务」不动在跑的执行者：会话记录仍是 running、没有 session-end；tmux 层面 kill 掉 office 窗口
  不影响 film-* 窗口的 pane（与 start.sh restart 同一做法）。
"""

import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import sys  # noqa: E402

sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import server  # noqa: E402
import studio  # noqa: E402
from test_stable_runtime import StableRuntimeBase, _commit_all, _git  # noqa: E402


def _rows_reports(conn):
    return [dict(r) for r in studio.rows(conn, 'SELECT * FROM reports ORDER BY id')]


class RestartReleaseBase(StableRuntimeBase):
    """复用 stable-runtime 的临时麻薯仓库与隔离 home（v1 为线上版本）；重启一律 mock 掉，不起真服务。"""

    def setUp(self):
        super().setUp()
        self.restarts = []
        patcher = mock.patch.object(studio, 'schedule_server_restart', side_effect=lambda: self.restarts.append(1))
        patcher.start()
        self.addCleanup(patcher.stop)
        studio.release_runtime(self.conn, actor='executive', reason='初始发布', restart=False)

    def _commit(self, msg, name):
        (self.repo / 'mashu' / name).write_text(msg + '\n')
        return _commit_all(self.repo, msg)


class TestReleaseIntent(RestartReleaseBase):
    def test_ac1_feature_merged_requests_release_once_per_head(self):
        """AC-1：[mashu#31] 合入 main 后排一条发布请求（release_sha=HEAD）；同一个 HEAD 不重复排。"""
        v2 = self._commit('[mashu#31] 功能合入', 'f31.txt')
        self.assertEqual(studio.runtime_info()['head'], v2)
        self.assertEqual(studio.runtime_info()['sha'], self.v1)

        head = studio.release_intent_tick(self.conn)
        self.assertEqual(head, v2)
        reps = [r for r in _rows_reports(self.conn) if r['holder'] == 'assistant']
        self.assertEqual(len(reps), 1)
        meta = json.loads(reps[0]['meta'] or '{}')
        self.assertEqual(meta.get('release_sha'), v2)
        self.assertTrue(meta.get('release_request'))
        self.assertIn('#31', reps[0]['text'])
        self.assertIn(self.v1[:7], reps[0]['text'])

        # 同一个 HEAD 再拍几次：不再排
        self.assertIsNone(studio.release_intent_tick(self.conn))
        self.assertIsNone(studio.release_intent_tick(self.conn))
        self.assertEqual(len([r for r in _rows_reports(self.conn) if r['holder'] == 'assistant']), 1)

        info = studio.runtime_info()
        self.assertTrue(info['release_requested'])
        self.assertEqual(info['intent_head'], v2)

    def test_ac1_head_equal_to_live_does_not_request(self):
        """AC-1：HEAD = 线上 sha 时不排发布请求。"""
        self.assertEqual(studio.runtime_info()['head'], studio.runtime_info()['sha'])
        self.assertIsNone(studio.release_intent_tick(self.conn))
        self.assertEqual(_rows_reports(self.conn), [])

    def test_ac1_other_project_commits_do_not_request(self):
        """AC-1：别的项目（没有 [mashu#N] 标签）的提交不排；标签后面合进来的麻薯功能才排。"""
        self._commit('[cysj#12] 别的项目的改动', 'cysj.txt')
        self._commit('docs: 随手改一下说明', 'note.txt')
        self.assertIsNone(studio.release_intent_tick(self.conn))
        self.assertEqual(_rows_reports(self.conn), [])
        v4 = self._commit('[mashu#31] 麻薯功能', 'f31b.txt')
        self.assertEqual(studio.release_intent_tick(self.conn), v4)

    def test_ac1_completion_card_gets_release_line(self):
        """AC-1：功能完成通报卡末尾追加「线上仍是 …，等主脑发布；点重启只重启不换版本」。"""
        line = studio.release_pending_line()
        self.assertIn(f'线上仍是 {self.v1[:7]}', line)
        self.assertIn('只重启、不换版本', line)

    def test_ac1_release_closes_the_request(self):
        """AC-1：主脑按请求发布后，线上 sha = HEAD，runtime_info 不再显示待发布。"""
        v2 = self._commit('[mashu#31] 功能合入', 'f31c.txt')
        studio.release_intent_tick(self.conn)
        studio.release_runtime(self.conn, actor='assistant', sha=v2, restart_fn=lambda: self.restarts.append('v2'))
        info = studio.runtime_info()
        self.assertEqual(info['sha'], v2)
        self.assertFalse(info['release_requested'])
        self.assertIsNone(studio.release_intent_tick(self.conn))


class TestRepeatSameRestart(RestartReleaseBase):
    def test_ac2_repeat_within_10_minutes_is_rejected_without_force(self):
        """AC-2：同版本 10 分钟内第二次重启：不带 force 返回 repeat_same_restart（列出在跑的会话），不重启。"""
        studio.release_runtime(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same1'))
        self.assertEqual(self.restarts, ['same1'])
        # 放一个在跑的执行者：它在重启后不受影响
        cur = self.conn.execute('INSERT INTO cameras(role, film_id, seq_key, name, state, started_at, last_active, last_stop, updated) '
                                'VALUES("crew", NULL, NULL, "绿光", "running", ?, ?, 0, ?)',
                                (time.time(), time.time(), time.time()))
        self.conn.commit()
        with self.assertRaises(studio.MashuError) as ctx:
            studio.release_runtime(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same2'))
        exc = ctx.exception
        self.assertEqual(exc.code, 'repeat_same_restart')
        self.assertEqual(exc.exit_code, studio.EXIT_CONFIRM)
        self.assertTrue(exc.data.get('repeat'))
        self.assertEqual(exc.data.get('sessions_kept'), 1)
        self.assertEqual(exc.data['sessions'][0]['name'], '绿光')
        self.assertIn('版本没变', exc.message)
        self.assertEqual(self.restarts, ['same1'])   # 没有真的重启
        self.assertIsNotNone(cur)

    def test_ac2_force_passes_and_writes_audit(self):
        """AC-2：带 force 放行并记 audit（restart-repeat-allow）。"""
        studio.release_runtime(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same1'))
        studio.release_runtime(self.conn, actor='executive', same=True, force=True,
                               restart_fn=lambda: self.restarts.append('same2'))
        self.assertEqual(self.restarts, ['same1', 'same2'])
        acts = [r['action'] for r in studio.rows(self.conn, 'SELECT action FROM audit ORDER BY id')]
        self.assertIn('restart-repeat-allow', acts)

    def test_ac2_repeat_guard_window_and_version_change(self):
        """AC-2：超过 10 分钟不拦；换版本发布不受同版本重启记录影响。"""
        meta = {'last_same_restart': {'sha': self.v1, 'ts': time.time() - 601, 'at': 'x'}}
        self.assertIsNone(studio.repeat_same_restart(meta, self.v1, now=time.time()))
        meta = {'last_same_restart': {'sha': self.v1, 'ts': time.time() - 300, 'at': 'x'}}
        self.assertIsNotNone(studio.repeat_same_restart(meta, self.v1, now=time.time()))
        self.assertIsNone(studio.repeat_same_restart(meta, 'deadbeef' * 5, now=time.time()))

        studio.release_runtime(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same1'))
        v2 = self._commit('[mashu#31] 功能合入', 'f31d.txt')
        r = studio.release_runtime(self.conn, actor='assistant', sha=v2, restart_fn=lambda: self.restarts.append('v2'))
        self.assertEqual(r['sha'], v2)
        self.assertEqual(self.restarts, ['same1', 'v2'])

    def test_ac2_dry_run_and_no_restart_are_not_blocked(self):
        """AC-2：演练和只写快照（不重启）不拦。"""
        studio.release_runtime(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same1'))
        dr = studio.release_runtime(self.conn, actor='executive', same=True, dry_run=True)
        self.assertTrue(dr['dry_run'])
        nr = studio.release_runtime(self.conn, actor='executive', same=True, restart=False)
        self.assertFalse(nr['restarting'])

    def test_ac2_confirmation_block_is_not_recorded_as_release_failure(self):
        """AC-2：重复重启的确认拦截不写成「发布失败」（last_result 不是 failed，不通知子脑）。"""
        studio.release_runtime(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same1'))
        with self.assertRaises(studio.MashuError):
            studio.release_logged(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same2'))
        res = studio.read_runtime_meta().get('last_result') or {}
        self.assertNotEqual(res.get('status'), 'failed')

    def test_ac2_web_api_returns_409_then_force_passes(self):
        """AC-2：网页接口：重复重启返回 409 + 会话列表；带 force 返回 200 并真的重启。"""
        srv = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        port = srv.server_address[1]
        token = 'test-token-restart-release-intent'
        old_tok, old_port = server.Handler.token, server.Handler.port
        server.Handler.token, server.Handler.port = token, port
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def cleanup():
            srv.shutdown()
            srv.server_close()
            server.Handler.token, server.Handler.port = old_tok, old_port
        self.addCleanup(cleanup)

        def req(body):
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
            headers = {'Host': f'127.0.0.1:{port}', 'X-Mashu-Token': token, 'Content-Type': 'application/json'}
            c.request('POST', '/api/restart-server', body=json.dumps(body), headers=headers)
            resp = c.getresponse()
            raw = json.loads(resp.read().decode() or '{}')
            c.close()
            return resp.status, raw

        code, data = req({'same': True, 'reason': '网页按钮重启服务'})
        self.assertEqual(code, 200)
        self.assertEqual(data['mode'], 'same')
        code, data = req({'same': True, 'reason': '网页按钮重启服务'})
        self.assertEqual(code, 409)
        self.assertEqual(data['code'], 'repeat_same_restart')
        self.assertIn('minutes_ago', data)
        self.assertIsInstance(data['sessions'], list)
        n_before = len(self.restarts)
        code, data = req({'same': True, 'force': True, 'reason': '网页按钮重启服务'})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.restarts), n_before + 1)


class TestSessionsStayUp(RestartReleaseBase):
    def test_ac3_same_restart_leaves_running_executors_alone(self):
        """AC-3：同版本重启（只重启网页服务）不结束在跑的执行者：会话仍是 running，没有 session-end 事件。"""
        cid = self.conn.execute('INSERT INTO cameras(role, film_id, seq_key, name, state, started_at, last_active, last_stop, updated) '
                                'VALUES("crew", NULL, NULL, "快乐的事", "running", ?, ?, 0, ?)',
                                (time.time(), time.time(), time.time())).lastrowid
        self.conn.commit()
        studio.release_runtime(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('same'))
        cam = studio.camera(self.conn, cid)
        self.assertEqual(cam['state'], 'running')
        self.assertEqual(self.restarts, ['same'])
        ends = [r for r in studio.rows(self.conn, 'SELECT * FROM audit') if 'session' in str(r['action'])]
        self.assertEqual(ends, [])

    def test_ac3_office_window_kill_keeps_film_panes(self):
        """AC-3：tmux 层面：start.sh restart 只关 office 窗口；执行者所在的 film-* 窗口 pane 仍在跑。"""
        if not shutil.which('tmux'):
            self.skipTest('没有 tmux')
        start_sh = (ROOT / 'start.sh').read_text()
        self.assertIn('kill-window', start_sh)
        self.assertIn('$2=="office"', start_sh)     # 只关 office 窗口
        sock = f'mashu-t31-{time.time_ns()}'
        base = ['tmux', '-L', sock]
        self.addCleanup(subprocess.run, base + ['kill-server'], capture_output=True)
        subprocess.run(base + ['new-session', '-d', '-s', 's', '-n', 'office', 'sleep 300'], check=True)
        subprocess.run(base + ['new-window', '-d', '-t', 's:', '-n', 'film-cysj', 'sleep 300'], check=True)
        # 与 start.sh restart 同样的关法：按窗口 id 逐个关 office
        out = subprocess.run(base + ['list-windows', '-t', 's', '-F', '#{window_id} #{window_name}'],
                             capture_output=True, text=True, check=True).stdout
        for line in out.splitlines():
            wid, _, name = line.partition(' ')
            if name == 'office':
                subprocess.run(base + ['kill-window', '-t', wid], check=True)
        names = subprocess.run(base + ['list-windows', '-t', 's', '-F', '#{window_name}'],
                               capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(names, ['film-cysj'])
        dead = subprocess.run(base + ['list-panes', '-t', 's:film-cysj', '-F', '#{pane_dead}'],
                              capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(dead, '0')


if __name__ == '__main__':
    unittest.main()
