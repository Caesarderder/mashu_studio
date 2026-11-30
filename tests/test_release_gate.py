"""事故复盘 #7/#8（11-29 #21 上线 /api/state 40 秒）的改法：
#63 网页 / CLI 共用发布门禁；#64 上线后健康检查不过自动切回；#65/#68 发布审计记入口、会话、来源不明提交和检查逻辑改动；
#67 状态接口计时与变慢通知；#69 state-probe 测速命令。

全部在临时 git 仓库与临时 MASHU_HOME 中运行，不触碰真实 state/，不重启真实服务。
"""
import http.server
import json
import os
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_stable_runtime import StableRuntimeBase, _commit_all, _git
import studio
import release_health


def _slow_status(repo, seconds):
    src = (repo / 'mashu' / 'studio.py').read_text()
    src = src.replace('def status_data(conn):\n', f'def status_data(conn):\n    time.sleep({seconds})\n', 1)
    (repo / 'mashu' / 'studio.py').write_text(src)


class TestReleaseGate(StableRuntimeBase):
    def test_slow_version_rejected_from_web_entry(self):
        """#63：网页「重启服务」换版本时也跑状态接口测速，慢版本拒切，线上不变。"""
        restarts = []
        studio.release_runtime(self.conn, restart=False)
        _slow_status(self.repo, 1.5)
        _commit_all(self.repo, 'slow status v2')
        with mock.patch.dict(studio.CONFIG_OVERRIDES, {'release_status_max_seconds': 1}):
            with self.assertRaises(studio.MashuError) as ctx:
                studio.restart_auto(self.conn, entry='web', restart_fn=lambda: restarts.append(1))
        self.assertEqual(ctx.exception.code, 'check_failed')
        self.assertIn('status_data', str(ctx.exception))
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), self.v1)
        self.assertEqual(restarts, [])
        ev = self.conn.execute('SELECT detail FROM events WHERE kind="release-fail"').fetchall()
        self.assertTrue(ev and json.loads(ev[-1][0])['entry'] == 'web')

    def test_web_switch_runs_probe_but_not_unit_tests(self):
        studio.release_runtime(self.conn, restart=False)
        (self.repo / '.mashu' / 'check.sh').write_text('#!/usr/bin/env bash\necho boom >&2\nexit 1\n')
        v2 = _commit_all(self.repo, 'check fails but status fast')
        res = studio.restart_auto(self.conn, entry='web', restart_fn=lambda: None)
        self.assertEqual((res['mode'], res['sha']), ('release', v2))
        self.assertIn('单测', res['checks_skipped'])
        self.assertTrue(any(x.startswith('状态接口测速') for x in res['checks_ran']))

    def test_same_sha_restart_skips_probe(self):
        """#63：同一版本重启全免，不跑测速。"""
        studio.release_runtime(self.conn, restart=False)
        with mock.patch.object(studio, 'state_probe', side_effect=AssertionError('不该测速')) as sp:
            res = studio.restart_auto(self.conn, entry='web', restart_fn=lambda: None)
            gate = studio.release_gate(self.repo, self.v1, self.v1, full=False)
        self.assertEqual(res['mode'], 'same')
        self.assertEqual(gate['ran'], [])
        sp.assert_not_called()

    def test_audit_records_entry_session_and_shas(self):
        """#65：审计记入口、会话（external / unknown / cam#N）、新旧 sha、跳过的检查；CLI 不记成 executive。"""
        env = {k: v for k, v in os.environ.items() if k != 'MASHU_SESSION'}
        with mock.patch.dict(os.environ, env, clear=True):
            studio.release_runtime(self.conn, restart=False)
            (self.repo / 'mashu' / 'm1.txt').write_text('1\n')
            v2 = _commit_all(self.repo, 'v2')
            studio.release_runtime(self.conn, check=False, restart=False)
        a = self.conn.execute('SELECT actor, detail FROM audit WHERE action="release" ORDER BY id DESC').fetchone()
        self.assertEqual(a[0], 'external')
        self.assertIn('入口=cli 会话=external', a[1])
        self.assertIn(f'{self.v1[:7]} -> {v2[:7]}', a[1])
        self.assertIn('跳过=单测', a[1])
        with mock.patch.dict(os.environ, {'MASHU_SESSION': '99999'}):
            self.assertEqual(studio.release_identity(self.conn, 'cli')['actor'], 'unknown')
        self.assertEqual(studio.release_identity(self.conn, 'web'), dict(entry='web', session='external', actor='executive'))

    def test_trailer_hook_and_provenance(self):
        """#68：会话里的提交自动带 trailer；发布区间标出来源不明的提交和检查逻辑改动。"""
        self.assertEqual(studio.ensure_commit_trailer_hook(self.repo), 'installed')
        self.assertEqual(studio.ensure_commit_trailer_hook(self.repo), 'present')
        (self.repo / 'mashu' / 'a.txt').write_text('a\n')
        _git(self.repo, 'add', '-A')
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.email=t@x', '-c', 'user.name=T', 'commit', '-q', '-m', 'from session'],
                       env=dict(os.environ, MASHU_SESSION='12'), check=True)
        self.assertIn('Mashu-Session: cam#12', _git(self.repo, 'log', '-1', '--format=%B'))
        (self.repo / '.mashu' / 'check.sh').write_text('#!/usr/bin/env bash\necho fewer checks\n')
        env = {k: v for k, v in os.environ.items() if k != 'MASHU_SESSION'}
        with mock.patch.dict(os.environ, env, clear=True):
            v3 = _commit_all(self.repo, 'outside session')
        prov = studio.release_provenance(self.repo, self.v1, v3)
        self.assertEqual(len(prov['unknown']), 1)
        self.assertIn('outside session', prov['unknown'][0])
        self.assertTrue(any(x.startswith('.mashu/check.sh +') for x in prov['check_changes']))

        studio.release_runtime(self.conn, sha=self.v1, restart=False)
        with mock.patch.dict(os.environ, env, clear=True):
            res = studio.release_runtime(self.conn, check=False, restart=False)
        self.assertEqual(len(res['unknown_commits']), 1)
        msg = self.conn.execute('SELECT text FROM messages WHERE channel="assistant" ORDER BY id DESC').fetchone()[0]
        self.assertIn('来源不明', msg)
        self.assertIn('.mashu/check.sh', msg)

    def test_state_probe_unverified_without_real_data(self):
        """#69：拿不到真实数据标「未验证」，CLI 不算通过。"""
        empty = self.tmp / 'empty-home'
        empty.mkdir()
        r = studio.state_probe(self.repo, home=empty, limit=5)
        self.assertEqual(r['status'], 'unverified')
        import tempfile
        made = []
        real = tempfile.mkdtemp
        with mock.patch.object(tempfile, 'mkdtemp', side_effect=lambda *a, **k: made.append(real(*a, **k)) or made[-1]):
            r = studio.state_probe(self.repo, limit=60)
        self.assertEqual(r['status'], 'pass')
        time.sleep(0.5)
        self.assertTrue(made)
        self.assertFalse(any(Path(x).exists() for x in made))   # 副本用完就删

    def test_health_never_spawned_outside_real_state(self):
        """单测的临时数据目录里绝不起健康检查（它会请求固定端口、不过时重启服务，会换掉正式服务）。"""
        with mock.patch.object(studio.subprocess, 'Popen', side_effect=AssertionError('不该起子进程')):
            self.assertFalse(studio.spawn_release_health('a' * 40, 'b' * 40, {}))
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm3.txt').write_text('3\n')
        _commit_all(self.repo, 'v2')
        with mock.patch.object(studio, 'spawn_release_health', side_effect=AssertionError('默认不该健康检查')):
            res = studio.release_runtime(self.conn, check=False, restart_fn=lambda: None)
        self.assertFalse(res['health_check'])


class _Handler(http.server.BaseHTTPRequestHandler):
    state = {}

    def do_GET(self):
        time.sleep(self.state.get('delay', 0))
        body = json.dumps(dict(runtime=dict(sha=self.state['sha']), films=[1, 2], presets=[1])).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class TestReleaseHealth(StableRuntimeBase):
    def _serve(self, sha, delay):
        _Handler.state = dict(sha=sha, delay=delay)
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f'http://127.0.0.1:{srv.server_address[1]}/api/state'

    def _cfg(self, url, new, prev, limit):
        return dict(url=url, token='t', new_sha=new, prev_sha=prev, before=dict(films=2, presets=1), limit=limit,
                    wait_up=10, wait_back=5, home=str(self.home), content=str(self.repo),
                    runtime_dir=str(self.home / 'runtime'), restart_cmd=['true'])

    def test_slow_new_instance_rolls_back(self):
        """#64：新实例状态接口故意放慢 → 快照切回旧版、runtime.json 改回、记 error（where=release-health）并在主对话提示。"""
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm2.txt').write_text('2\n')
        v2 = _commit_all(self.repo, 'v2')
        health = []
        studio.release_runtime(self.conn, check=False, restart_fn=lambda: None,
                               health_fn=lambda n, p, b: health.append((n, p, b)) or True)
        self.assertEqual(health[0][:2], (v2, self.v1))
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), v2)

        url = self._serve(v2, 1.5)
        res = release_health.run(self._cfg(url, v2, self.v1, 1.0))
        self.assertFalse(res['ok'])
        self.assertTrue(res['rolled_back'])
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), self.v1)
        self.assertEqual(studio.read_runtime_meta()['sha'], self.v1)
        ev = self.conn.execute('SELECT detail FROM events WHERE kind="error" ORDER BY id DESC').fetchone()
        self.assertEqual(json.loads(ev[0])['where'], 'release-health')
        msg = self.conn.execute('SELECT text FROM messages WHERE channel="assistant" ORDER BY id DESC').fetchone()[0]
        self.assertIn('已回到旧版', msg)
        self.assertIn('数据未动', msg)

    def test_healthy_instance_passes_cold_and_cached(self):
        url = self._serve('abc', 0)
        notes = []
        res = release_health.run(self._cfg(url, 'abc', 'old', 2.0), do_rollback=lambda c: self.fail('不该回滚'),
                                 do_notify=lambda c, r: notes.append(r))
        self.assertTrue(res['ok'])
        self.assertIsNotNone(res['cold'])
        self.assertIsNotNone(res['cached'])
        self.assertEqual(len(notes), 1)

    def test_fewer_films_fails(self):
        url = self._serve('abc', 0)
        cfg = dict(self._cfg(url, 'abc', 'old', 2.0), before=dict(films=5, presets=1))
        res = release_health.check(cfg)
        self.assertFalse(res['ok'])
        self.assertIn('项目数', res['reason'])


class TestSlowState(StableRuntimeBase):
    def setUp(self):
        super().setUp()
        studio._SLOW_STATE['run'] = 0
        p = mock.patch.object(studio, 'SLOW_STATE_SECONDS', 0.2)
        p.start()
        self.addCleanup(p.stop)

    def _counts(self):
        ev = self.conn.execute('SELECT COUNT(*) FROM events WHERE kind="slow-state"').fetchone()[0]
        msg = self.conn.execute('SELECT COUNT(*) FROM messages WHERE text LIKE "[系统] 状态接口变慢%"').fetchone()[0]
        return ev, msg

    def test_slow_state_logs_and_notifies_once(self):
        """#67：注入慢函数：超时未返回先通知一次，返回后记一次 slow-state；同一版本一小时内不重复通知。"""
        slow = lambda conn: (time.sleep(0.5), dict(films=[dict(sequences=[1, 2])]))[1]
        studio.timed_status_data(self.conn, source='test', fn=slow)
        self.assertEqual(self._counts(), (1, 1))
        ev = json.loads(self.conn.execute('SELECT detail FROM events WHERE kind="slow-state"').fetchone()[0])
        self.assertEqual((ev['source'], ev['features']), ('test', 2))
        self.assertIn('sha', ev)
        studio.timed_status_data(self.conn, source='test', fn=slow)   # 连续第 2 次：仍只通知一次（每小时限一次）
        self.assertEqual(self._counts(), (2, 1))

    def test_fast_state_resets_run(self):
        studio._SLOW_STATE['run'] = 1
        studio.timed_status_data(self.conn, source='test', fn=lambda conn: dict(films=[]))
        self.assertEqual(studio._SLOW_STATE['run'], 0)
        self.assertEqual(self._counts(), (0, 0))


if __name__ == '__main__':
    unittest.main()
