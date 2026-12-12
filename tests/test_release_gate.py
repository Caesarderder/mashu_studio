"""事故复盘 #7/#8（11-29 #21 上线 /api/state 40 秒）的改法：
#63 网页 / CLI 共用发布门禁；#64 上线后健康检查不过自动切回；#65/#68 发布审计记入口、会话、来源不明提交和检查逻辑改动；
#67 状态接口计时与变慢通知；#69 state-probe 测速命令。

全部在临时 git 仓库与临时 MASHU_HOME 中运行，不触碰真实 state/，不重启真实服务。

原 test_incident13_release_ux（事故复盘 #13：#91 上线后自检与回滚通知、#92 发布请求自动结案、#648 启动撞锁、#96/#97 诊断字段）#59 并入本文件。
"""
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stable_runtime import StableRuntimeBase, _commit_all, _git  # noqa: E402
import studio  # noqa: E402
import release_health  # noqa: E402
import server  # noqa: E402
ROOT = Path(__file__).resolve().parent.parent


def _slow_status(repo, seconds):
    src = (repo / 'mashu' / 'studio.py').read_text()
    src = src.replace('def status_data(conn, *, background=False):\n',
                      f'def status_data(conn, *, background=False):\n    time.sleep({seconds})\n', 1)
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

    def test_same_sha_release_summary_says_unchanged(self):
        studio.release_runtime(self.conn, restart=False)
        res = studio.release_runtime(self.conn, check=False, restart_fn=lambda: None,
                                     health_fn=lambda *a: self.fail('同版本不该健康检查'))
        self.assertTrue(res['unchanged'])
        text = studio._release_summary(res)
        self.assertIn('版本没变', text)
        self.assertNotIn('已发布', text)
        (self.repo / 'mashu' / 'm4.txt').write_text('4\n')
        _commit_all(self.repo, 'v2')
        res = studio.release_runtime(self.conn, check=False, restart=False)
        self.assertFalse(res['unchanged'])
        self.assertIn('已发布', studio._release_summary(res))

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

    def test_provenance_counts_lines_by_enclosing_function(self):
        """检查逻辑的增删行按实际所在函数算：紧跟在 _assert_compiles 后面新增的函数不能算到它头上。"""
        src = (self.repo / 'mashu' / 'studio.py').read_text()
        anchor = 'def release_runtime('
        self.assertIn(anchor, src)
        block = 'def zz_new_helper():\n' + ''.join(f'    x{i} = {i}\n' for i in range(20)) + '    return 1\n\n\n'
        src = src.replace(anchor, block + anchor, 1)
        (self.repo / 'mashu' / 'studio.py').write_text(src)
        v2 = _commit_all(self.repo, 'add helper before release_runtime')
        prov = studio.release_provenance(self.repo, self.v1, v2)
        self.assertEqual(prov['check_changes'], [])

        src = src.replace('    """发布已提交快照到 state/runtime/', '    _probe_marker = 1\n    """发布已提交快照到 state/runtime/', 1)
        (self.repo / 'mashu' / 'studio.py').write_text(src)
        v3 = _commit_all(self.repo, 'touch release_runtime')
        prov = studio.release_provenance(self.repo, v2, v3)
        self.assertEqual(prov['check_changes'], ['release_runtime +1/-0'])

    def test_state_probe_unverified_without_real_data(self):
        """#69：拿不到真实数据标「未验证」，CLI 不算通过。"""
        self.real_probe()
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
    """可编排的假实例：script 里每个请求取一个动作；取完就重复最后一个。
    ('ok', started, delay) 以 sha 应答；('drop',) 不回任何内容直接断开（客户端看到 Remote end closed）。"""
    state = {}

    def do_GET(self):
        st = self.state
        act = st['script'].pop(0) if len(st['script']) > 1 else st['script'][0]
        st.setdefault('seen', []).append(act[0])
        if act[0] == 'drop':
            self.close_connection = True
            return
        _, started, delay = act
        time.sleep(delay)
        body = json.dumps(dict(runtime=dict(sha=st['sha']), server=dict(started=started, pid=4242),
                               films=[1, 2], presets=[1])).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class TestReleaseHealth(StableRuntimeBase):
    SW = 1_000_000.0
    # #59：假实例的慢应答和判定上限按比例缩小（原来 1.5 秒 / 1.0 秒），慢快之间的余量不变
    SLOW, LIMIT = 0.6, 0.4

    @staticmethod
    def _nap(secs):
        time.sleep(min(secs, 0.05))        # 重试间隔（产品里 1 秒）缩短；截止时间仍按真实时钟算

    def _serve(self, sha, script):
        _Handler.state = dict(sha=sha, script=list(script))
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        srv.daemon_threads, srv.block_on_close = True, False       # 收尾不等还在 sleep 的慢应答线程
        threading.Thread(target=srv.serve_forever, kwargs=dict(poll_interval=0.05), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _cfg(self, port, new, prev, limit, **kw):
        return dict(dict(port=port, token='t', new_sha=new, prev_sha=prev, before=dict(films=2, presets=1), limit=limit,
                         wait_up=10, wait_back=5, switched_at=self.SW, home=str(self.home), content=str(self.repo),
                         runtime_dir=str(self.home / 'runtime'), restart_cmd=['true']), **kw)

    def _switch_to_v2(self):
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm2.txt').write_text('2\n')
        v2 = _commit_all(self.repo, 'v2')
        health = []
        studio.release_runtime(self.conn, check=False, restart_fn=lambda: None,
                               health_fn=lambda n, p, b: health.append((n, p, b)) or True)
        self.assertEqual(health[0][:2], (v2, self.v1))
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), v2)
        return v2

    def test_cold_start_gets_wider_limit_than_steady_state(self):
        """11-30 21:43 a526fab：冷启动那次 5.04s 被 5s 线误判。冷启动默认用 2 倍上限，缓存后仍按原上限。"""
        self.assertEqual(release_health.cold_limit(dict(limit=5.0)), 10.0)
        self.assertEqual(release_health.cold_limit(dict(limit=1.0)), 10.0)
        self.assertEqual(release_health.cold_limit(dict(limit=8.0, cold_limit=12)), 12.0)
        port = self._serve('s2', [('ok', self.SW + 1, self.SLOW), ('ok', self.SW + 1, 0.05)])
        res = release_health.check(self._cfg(port, 's2', 's1', self.LIMIT), sleep=self._nap)
        self.assertTrue(res['ok'], res)
        port = self._serve('s2', [('ok', self.SW + 1, 0.05), ('ok', self.SW + 1, self.SLOW)])
        res = release_health.check(self._cfg(port, 's2', 's1', self.LIMIT), sleep=self._nap)
        self.assertFalse(res['ok'])
        self.assertEqual(res['step'], '缓存后')

    def test_slow_new_instance_rolls_back_with_record_and_quarantine(self):
        """#64/#71/#73：新实例状态接口故意放慢 → 写结构化记录、新版本进隔离清单、快照切回、记 error（where=release-health）、
        主对话提示附记录路径；之后网页按钮保持当前版本，release 拒发。"""
        v2 = self._switch_to_v2()
        port = self._serve(v2, [('ok', self.SW + 1, self.SLOW)])
        res = release_health.run(self._cfg(port, v2, self.v1, self.LIMIT, cold_limit=self.LIMIT), sleep=self._nap)
        self.assertFalse(res['ok'])
        self.assertTrue(res['rolled_back'])
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), self.v1)
        meta = studio.read_runtime_meta()
        self.assertEqual(meta['sha'], self.v1)
        self.assertIn(v2, meta['quarantine'])
        rec = json.loads(Path(res['record']).read_text())
        for k in ('new_sha', 'prev_sha', 'rollback_to', 'step', 'reason', 'attempts', 'old_pid', 'new_pid',
                  'new_started', 'listen_pid'):
            self.assertIn(k, rec)
        self.assertEqual((rec['new_sha'], rec['step'], rec['new_pid'], rec['new_started']), (v2, '冷启动', 4242, self.SW + 1))
        self.assertTrue(all({'start', 'secs'} <= set(a) for a in rec['attempts']))
        ev = self.conn.execute('SELECT detail FROM events WHERE kind="error" ORDER BY id DESC').fetchone()
        self.assertEqual(json.loads(ev[0])['where'], 'release-health')
        msg = self.conn.execute('SELECT text FROM messages WHERE channel="assistant" ORDER BY id DESC').fetchone()[0]
        self.assertIn('已回到旧版', msg)
        self.assertIn('数据未动', msg)
        self.assertIn(res['record'], msg)

        res = studio.restart_auto(self.conn, entry='web', restart_fn=lambda: None)          # 网页按钮：保持当前版本并说明
        self.assertEqual((res['mode'], res['quarantined']), ('same', v2))
        self.assertIn('隔离', res['note'])
        with self.assertRaises(studio.MashuError) as ctx:                                    # release：拒发
            studio.release_runtime(self.conn, restart=False)
        self.assertEqual(ctx.exception.code, 'quarantined')
        self.assertEqual(_git(self.home / 'runtime', 'rev-parse', 'HEAD'), self.v1)

    def test_rollback_goes_to_last_healthy_sha(self):
        """#73：回滚目标取 last_healthy_sha，不是上一个切换前版本。"""
        meta = dict(studio.read_runtime_meta())
        studio.write_runtime_meta(dict(meta, last_healthy_sha='h' * 40))
        v2 = self._switch_to_v2()
        self.assertEqual(studio.read_runtime_meta()['last_healthy_sha'], 'h' * 40)   # 切换时保留
        seen = []
        res = release_health.run(self._cfg(self._serve(v2, [('ok', self.SW + 1, self.SLOW)]), v2, self.v1, self.LIMIT,
                                           rollback_to='h' * 40),
                                 do_rollback=lambda c: seen.append(release_health.rollback_target(c)),
                                 do_notify=lambda c, r: None, sleep=self._nap)
        self.assertEqual(seen, ['h' * 40])
        self.assertTrue(res['rolled_back'])

    def test_old_instance_answers_new_sha_then_disconnects(self):
        """#72 集成：旧进程被杀前以新 sha 应答随后断开，新进程再起来：不判失败，并记 last_healthy_sha。"""
        v2 = self._switch_to_v2()
        port = self._serve(v2, [('ok', self.SW - 3600, 0), ('drop',), ('drop',), ('ok', self.SW + 1, 0.2), ('ok', self.SW + 1, 0)])
        res = release_health.run(self._cfg(port, v2, self.v1, 2.0), do_rollback=lambda c: self.fail('不该回滚'),
                                 do_notify=lambda c, r: None, sleep=self._nap)
        self.assertTrue(res['ok'], res)
        self.assertEqual(_Handler.state['seen'][:4], ['ok', 'drop', 'drop', 'ok'])
        self.assertGreaterEqual(res['cold'], 0.2)
        self.assertEqual(studio.read_runtime_meta()['last_healthy_sha'], v2)

    def test_cached_request_disconnect_is_retried(self):
        """#72 集成：缓存后那次请求断连，在 wait_up 内重试，不判失败。"""
        port = self._serve('abc', [('ok', self.SW + 1, 0), ('drop',), ('ok', self.SW + 1, 0)])
        res = release_health.run(self._cfg(port, 'abc', 'old', 2.0), do_rollback=lambda c: self.fail('不该回滚'),
                                 do_notify=lambda c, r: None, sleep=self._nap)
        self.assertTrue(res['ok'], res)
        self.assertIsNotNone(res['cached'])
        self.assertIn('ConnectionError', [a.get('error') for a in res['attempts']])

    def test_guard_refuses_official_port_with_other_home(self):
        """#72：目标是正式端口、数据目录不是 <仓库>/state → 直接报错，不请求、不回滚。"""
        cfg = self._cfg(release_health.OFFICIAL_PORT, 'abc', 'old', 2.0)
        with self.assertRaises(release_health.GuardError):
            release_health.run(cfg, fetch=lambda *a: self.fail('不该请求'), do_rollback=lambda c: self.fail('不该回滚'),
                               do_notify=lambda c, r: self.fail('不该通知'))
        with self.assertRaises(release_health.GuardError):
            release_health.rollback(cfg)
        r = subprocess.run([sys.executable, '-c', studio._HEALTH_SRC, json.dumps(cfg)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn('拒绝', r.stderr)

    def test_old_instance_answers_new_sha_unit(self):
        sw = 1000.0
        old = dict(runtime=dict(sha='new'), server=dict(started=sw - 3600), films=[1, 2], presets=[1])
        new = dict(runtime=dict(sha='new'), server=dict(started=sw + 1), films=[1, 2], presets=[1])
        seq = [(200, old, 0.17), ConnectionError('Remote end closed'), ConnectionError('refused'),
               (200, new, 2.0), ConnectionError('Remote end closed'), (200, new, 0.3)]

        def fetch(url, token, timeout):
            x = seq.pop(0)
            if isinstance(x, Exception):
                raise x
            return x
        cfg = dict(url='u', token='t', new_sha='new', prev_sha='old', before=dict(films=2, presets=1), limit=5,
                   wait_up=90, switched_at=sw)
        res = release_health.check(cfg, fetch=fetch, sleep=lambda s: None)
        self.assertTrue(res['ok'], res)
        self.assertEqual((res['cold'], res['cached']), (2.0, 0.3))
        self.assertEqual(seq, [])

    def test_only_old_instance_until_deadline_fails(self):
        sw = 1000.0
        old = dict(runtime=dict(sha='new'), server=dict(started=sw - 1), films=[1, 2], presets=[1])
        t = [0.0]

        def clock():
            t[0] += 1
            return t[0]
        cfg = dict(url='u', token='t', new_sha='new', prev_sha='old', before={}, limit=5, wait_up=10, switched_at=sw)
        res = release_health.check(cfg, fetch=lambda *a: (200, old, 0.1), sleep=lambda s: None, clock=clock)
        self.assertFalse(res['ok'])
        self.assertIn('旧实例', res['reason'])

    def test_fewer_films_fails(self):
        port = self._serve('abc', [('ok', self.SW + 1, 0)])
        cfg = dict(self._cfg(port, 'abc', 'old', 2.0), before=dict(films=5, presets=1))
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
        msg = self.conn.execute('SELECT COUNT(*) FROM messages WHERE text LIKE "[系统] 网页状态接口变慢%"').fetchone()[0]
        return ev, msg

    def test_slow_state_logs_and_notifies_once(self):
        """#67：网页来源注入慢函数：超时未返回先通知一次，返回后记一次 slow-state；同一版本一小时内不重复通知。"""
        slow = lambda conn: (time.sleep(0.5), dict(films=[dict(sequences=[1, 2])]))[1]
        studio.timed_status_data(self.conn, source='api', fn=slow)
        self.assertEqual(self._counts(), (1, 1))
        ev = json.loads(self.conn.execute('SELECT detail FROM events WHERE kind="slow-state"').fetchone()[0])
        self.assertEqual((ev['source'], ev['features']), ('api', 2))
        self.assertIn('sha', ev)
        studio.timed_status_data(self.conn, source='api', fn=slow)   # 连续第 2 次：仍只通知一次（每小时限一次）
        self.assertEqual(self._counts(), (2, 1))
        msg = self.conn.execute('SELECT text FROM messages WHERE text LIKE "[系统] 网页状态接口变慢%"').fetchone()[0]
        self.assertIn('负载', msg)

    def test_cli_slow_state_only_logs(self):
        """CLI 来源（新进程、缓存冷）慢了只记日志：不通知、不计连续次数、看门线程也不报。"""
        slow = lambda conn: (time.sleep(0.5), dict(films=[]))[1]
        for _ in range(3):
            studio.timed_status_data(self.conn, source='cli', fn=slow)
        self.assertEqual(self._counts(), (3, 0))
        self.assertEqual(studio._SLOW_STATE['run'], 0)
        ev = json.loads(self.conn.execute('SELECT detail FROM events WHERE kind="slow-state"').fetchone()[0])
        self.assertEqual((ev['source'], ev['notify']), ('cli', False))

    def test_fast_state_resets_run(self):
        studio._SLOW_STATE['run'] = 1
        studio.timed_status_data(self.conn, source='api', fn=lambda conn: dict(films=[]))
        self.assertEqual(studio._SLOW_STATE['run'], 0)
        self.assertEqual(self._counts(), (0, 0))


class TestGitDiskCache(StableRuntimeBase):
    def setUp(self):
        super().setUp()
        for c in (studio._GIT_REPOS_CACHE, studio._FEATURE_COMMITS_CACHE):
            c.clear()
        studio._GIT_DISK['loaded'] = False
        self.addCleanup(studio._GIT_REPOS_CACHE.clear)
        self.addCleanup(studio._FEATURE_COMMITS_CACHE.clear)
        self.addCleanup(studio._GIT_DISK.update, loaded=False)

    def test_status_cache_persists_for_new_process_but_deep_is_fresh(self):
        f = dict(id='demo', path=str(self.repo))
        with mock.patch.object(studio, 'seq_state', return_value={}), \
                mock.patch.object(studio, 'set_dir', return_value=self.repo), \
                mock.patch.object(studio, 'claims_of', return_value=[]), \
                mock.patch.object(studio, 'feature_commits', return_value=[['a' * 40, 'x']]) as fc:
            self.assertEqual(studio.all_feature_commits(f, 'k', deep=False), ['a' * 40])
            self.assertTrue(studio._git_cache_file().is_file())
            # 模拟新进程：清空内存缓存，从磁盘读
            studio._FEATURE_COMMITS_CACHE.clear()
            studio._GIT_REPOS_CACHE.clear()
            studio._GIT_DISK['loaded'] = False
            self.assertEqual(studio.all_feature_commits(f, 'k', deep=False), ['a' * 40])
            self.assertEqual(fc.call_count, 1)
            # 全量版每次都现查，不吃缓存
            studio.all_feature_commits(f, 'k', deep=True)
            studio.all_feature_commits(f, 'k', deep=True)
            self.assertEqual(fc.call_count, 3)
        disk = json.loads(studio._git_cache_file().read_text())
        self.assertTrue(all(json.loads(k)[-1] is False for k in disk['commits']))
        # 仓库列表（Path）也能存、能读回成 Path，且新进程不再重新扫描
        studio._GIT_REPOS_CACHE.clear()
        studio._GIT_DISK['loaded'] = False
        with mock.patch.object(studio, 'set_dir', return_value=self.repo), \
                mock.patch.object(studio, 'claims_of', return_value=[]):
            repos = studio.feature_git_repos(f, 'k', deep=False)
            self.assertTrue(repos and all(isinstance(x, Path) for x in repos))
            studio._GIT_REPOS_CACHE.clear()
            studio._GIT_DISK['loaded'] = False
            with mock.patch.object(studio, '_feature_git_repos', side_effect=AssertionError('该吃磁盘缓存')):
                again = studio.feature_git_repos(f, 'k', deep=False)
            self.assertEqual(again, repos)
            self.assertTrue(all(isinstance(x, Path) for x in again))
        disk = json.loads(studio._git_cache_file().read_text())
        # 坏文件不影响
        studio._git_cache_file().write_text('{bad json')
        studio._GIT_DISK['loaded'] = False
        studio._git_disk_load()
        studio._git_cache_file().write_text(json.dumps(disk))
        # 过期的不读
        disk['commits'] = {k: [time.time() - 3600, v] for k, (ts, v) in disk['commits'].items()}
        studio._git_cache_file().write_text(json.dumps(disk))
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._GIT_DISK['loaded'] = False
        studio._git_disk_load()
        self.assertEqual(studio._FEATURE_COMMITS_CACHE, {})


# ---------- 原 test_incident13_release_ux.py ----------
class TestIncident13ReleaseUX(StableRuntimeBase):
    SW = 1_000_000.0

    def _sched(self, kw):
        """起一个调度线程，测试结束必须停掉：否则它会在之后拿真实 state 跑 tick（12-03 22:35 事故）。"""
        stop = threading.Event()
        self.addCleanup(stop.set)
        return threading.Thread(target=server.scheduler, args=(60.0,), kwargs=dict(kw, stop=stop), daemon=True)

    def _serve(self, sha, script):
        _Handler.state = dict(sha=sha, script=list(script))
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _cfg(self, port, new, prev, limit, **kw):
        return dict(dict(port=port, token='t', new_sha=new, prev_sha=prev, before=dict(films=2, presets=1), limit=limit,
                         wait_up=10, wait_back=5, switched_at=self.SW, home=str(self.home), content=str(self.repo),
                         runtime_dir=str(self.home / 'runtime'), restart_cmd=['true']), **kw)

    def _seed_mashu_producer(self):
        studio.greenlight(self.conn, self.repo, 'mashu', '麻薯电脑管家')
        cur = self.conn.execute('INSERT INTO cameras(role, name, state, film_id) VALUES("producer","麻薯","idle","mashu")')
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def test_648_scheduler_waits_for_first_state_before_tick(self):
        """#648：scheduler 等 FIRST_STATE_READY 后再跑首拍，不与冷启动 /api/state 争抢 Handler.lock。"""
        self.assertLess(server.STATE_LOCK_WAIT, 5.0)
        server.FIRST_STATE_READY.clear()
        self.addCleanup(server.FIRST_STATE_READY.set)
        ticked = threading.Event()
        stop = threading.Event()

        def fake_tick(_conn):
            ticked.set()
            stop.wait(2.0)

        with mock.patch.object(studio, 'tick', side_effect=fake_tick), \
                mock.patch.object(studio, 'db', return_value=self.conn):
            th = self._sched(dict(boot_wait=5.0, after_state_wait=0.05))
            th.start()
            # 首条 /api/state 尚未完成时，scheduler 不该提前抢锁跑首拍
            self.assertFalse(ticked.wait(0.25))
            # 模拟首条 /api/state 完成并发出信号
            server.FIRST_STATE_READY.set()
            self.assertTrue(ticked.wait(1.0))
            stop.set()

    def test_648_scheduler_runs_after_boot_timeout_without_http(self):
        """#648：无人访问 /api/state 时，超时后 scheduler 照常启动首拍。"""
        server.FIRST_STATE_READY.clear()
        self.addCleanup(server.FIRST_STATE_READY.set)
        ticked = threading.Event()
        with mock.patch.object(studio, 'tick', side_effect=lambda _c: ticked.set()), \
                mock.patch.object(studio, 'db', return_value=self.conn):
            th = self._sched(dict(boot_wait=0.15, after_state_wait=0.0))
            th.start()
            self.assertTrue(ticked.wait(1.0))

    def test_91_release_waits_for_health_then_notifies_and_closes(self):
        """#91 + #92：带上线自检发布时不提前发「已发布上线」；自检通过后才发结果并自动结掉目标 sha 发布请求卡。"""
        prod = self._seed_mashu_producer()
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm_ok.txt').write_text('ok\n')
        v2 = _commit_all(self.repo, 'feat: test ok release')

        sent = studio.send_message(self.conn, prod, 'boss', f'请发布 {v2[:7]}', msg_type='done',
                                   summary=f'请发布 {v2[:7]}', release_sha=v2[:7])
        rid = sent['id']
        meta = studio.report_meta(studio.report(self.conn, rid))
        self.assertEqual(meta['release_sha'], v2)
        self.assertTrue(meta['release_request'])

        # 1) release_logged 启动了上线自检（health_fn 返回 True）→ 暂不通知，也不结案，runtime_info 标 checking
        res = studio.release_logged(self.conn, check=False, restart_fn=lambda: None,
                                    health_fn=lambda n, p, b: True)
        self.assertTrue(res['health_check'])
        self.assertEqual(studio.report(self.conn, rid)['status'], 'open')
        self.assertNotIn('已发布上线', studio.report(self.conn, rid)['text'])
        rt = studio.runtime_info()
        self.assertEqual(rt['head'], v2)
        self.assertEqual(rt['last_result']['status'], 'checking')
        self.assertTrue(rt['in_progress'])

        # 2) release_health 自检通过 → mark_healthy 写成功结果、NOTIFY_SNIPPET 通知并自动结掉 #rid
        port = self._serve(v2, [('ok', self.SW + 1, 0.05), ('ok', self.SW + 1, 0.02)])
        hres = release_health.run(self._cfg(port, v2, self.v1, 2.0))
        self.assertTrue(hres['ok'], hres)
        r_after = studio.report(self.conn, rid)
        self.assertEqual(r_after['status'], 'closed')
        self.assertIn('已发布上线', r_after['text'])
        self.assertIn('上线自检通过', r_after['text'])
        rt2 = studio.runtime_info()
        self.assertEqual(rt2['last_result']['status'], 'ok')
        self.assertEqual(rt2['last_result']['kind'], 'release')
        self.assertIsNone(rt2['in_progress'])
        self.assertTrue(studio.one(self.conn, 'SELECT 1 x FROM messages WHERE channel="mashu" AND text LIKE "%已发布上线%"'))

    def test_91_rollback_notifies_same_card_and_invalidates_prior_ok(self):
        """#91：自动回滚后在同一张卡和项目对话追发「已回滚、线上仍是、原因、这些改动没生效」；若已有「已发布上线」则标作废。"""
        prod = self._seed_mashu_producer()
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm_bad.txt').write_text('bad\n')
        v2 = _commit_all(self.repo, 'feat: slow v2')
        sent = studio.send_message(self.conn, prod, 'boss', f'请发布 {v2[:7]}', msg_type='done',
                                   summary=f'请发布 {v2[:7]}', release_sha=v2)
        rid = sent['id']

        studio.release_logged(self.conn, check=False, restart_fn=lambda: None,
                              health_fn=lambda n, p, b: True)
        # 故意放慢冷启动触发自动回滚
        port = self._serve(v2, [('ok', self.SW + 1, 1.2)])
        hres = release_health.run(self._cfg(port, v2, self.v1, 0.5, cold_limit=0.5))
        self.assertFalse(hres['ok'])
        self.assertTrue(hres['rolled_back'])

        r_after = studio.report(self.conn, rid)
        self.assertEqual(r_after['status'], 'open')   # 没上线成功，请求卡不应被结掉
        self.assertIn(f'{v2[:7]} 已回滚，线上仍是 {self.v1[:7]}', r_after['text'])
        self.assertIn('原因：', r_after['text'])
        self.assertIn('这些改动没生效', r_after['text'])
        self.assertIn('feat: slow v2', r_after['text'])
        self.assertTrue(studio.one(self.conn, 'SELECT 1 x FROM messages WHERE channel="mashu" AND text LIKE "%已回滚%"'))
        rt = studio.runtime_info()
        self.assertEqual(rt['last_result']['status'], 'rollback')
        self.assertEqual(rt['last_result']['rollback_to'], self.v1)
        self.assertTrue(rt['quarantined_head'])

        # 另测：若一张卡此前曾写过「已发布上线」，之后手动回滚 → 原「已发布上线」标【已作废】并在同卡追发回滚
        (self.repo / 'mashu' / 'm_v3.txt').write_text('v3\n')
        v3 = _commit_all(self.repo, 'feat: v3 manual rollback')
        s3 = studio.send_message(self.conn, prod, 'boss', f'请发布 {v3[:7]}', msg_type='done',
                                 summary=f'请发布 {v3[:7]}', release_sha=v3)
        rid3 = s3['id']
        studio.release_logged(self.conn, check=False, restart=False)   # 无自检直接发「已发布上线」
        self.assertIn('已发布上线', studio.report(self.conn, rid3)['text'])
        studio.release_logged(self.conn, rollback=True, restart=False, reason='线上接口异常手动回滚')
        txt3 = studio.report(self.conn, rid3)['text']
        self.assertIn('发布结果]【已作废】', txt3)
        self.assertIn(f'{v3[:7]} 已回滚，线上仍是 {self.v1[:7]}', txt3)
        self.assertIn('原「已发布上线」通知已作废', txt3)

    def test_92_ancestor_release_auto_closes_and_same_restart_records_ts(self):
        """#92：目标 sha 的后续提交（祖先包含目标 sha）从任意入口上线后自动结案；同版本重启记录 last_same_restart。"""
        prod = self._seed_mashu_producer()
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm_a.txt').write_text('a\n')
        v2 = _commit_all(self.repo, 'feat: v2')
        # 不传 --release-sha 时也能从正文提取目标 sha
        sent = studio.send_message(self.conn, prod, 'boss', f'合并提交：{v2[:7]}，请发布', msg_type='done',
                                   summary=f'请发布 {v2[:7]}')
        rid = sent['id']
        self.assertEqual(studio.report_meta(studio.report(self.conn, rid)).get('release_sha'), v2)

        # 再在 v2 之上补一个提交 v3（v2 是 v3 的祖先），以 web 入口无自检方式上线 v3 → 自动结掉 v2 的请求卡
        (self.repo / 'mashu' / 'm_b.txt').write_text('b\n')
        v3 = _commit_all(self.repo, 'fix: v3 on top of v2')
        studio.release_logged(self.conn, check=False, entry='web', restart=False)
        self.assertEqual(studio.report(self.conn, rid)['status'], 'closed')

        # 同版本重启记录 last_same_restart 与 last_result
        studio.release_logged(self.conn, same=True, entry='web', restart=False, reason='网页按钮重启服务')
        rt = studio.runtime_info()
        self.assertEqual(rt['last_same_restart']['sha'], v3)
        self.assertGreater(rt['last_same_restart']['ts'], 0)
        self.assertEqual(rt['last_result']['kind'], 'restart')
        self.assertEqual(rt['last_result']['status'], 'ok')

    def test_91_92_prompt_and_web_assets_and_invariants(self):
        """#91/#92：producer.md 规范齐全；web/app.js 含版本/上次结果/禁点/10 分钟重复重启确认且满足 invariants。"""
        prod = (ROOT / 'mashu' / 'prompts' / 'producer.md').read_text()
        self.assertIn('用户要更新麻薯网页服务', prod)
        self.assertIn('线上版本', prod)
        self.assertIn('预计时间', prod)
        self.assertIn('由主脑发布', prod)
        self.assertIn('不点重启', prod)
        self.assertIn('--release-sha', prod)

        js = (ROOT / 'web' / 'app.js').read_text()
        self.assertIn('main 有未上线提交 ${headSha}', js)     # #110：提示改为 main 未上线提交（#31）
        self.assertIn('runtimeResultView', js)
        self.assertIn("data.code === 'repeat_same_restart'", js)   # #110：10 分钟重复重启改由服务端 409 拦（#31），不再前端判断
        self.assertIn('刚重启过', js)
        self.assertIn('重启不会带上新代码', js)
        self.assertIn('force: true', js)
        # 仍严格满足 .mashu/invariants.json
        n, bad = studio.check_invariants(ROOT)
        self.assertGreater(n, 0)
        self.assertEqual(bad, [])

    def test_96_verified_requires_live_sha_match_and_checking_summary(self):
        """#96：自检中只显示「检查中」；on_release_verified 核对运行中 sha 等于目标才发成功通知并结案。"""
        prod = self._seed_mashu_producer()
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm_96.txt').write_text('96\n')
        v2 = _commit_all(self.repo, 'feat: check live sha')
        sent = studio.send_message(self.conn, prod, 'boss', f'请发布 {v2[:7]}', msg_type='done',
                                   summary=f'请发布 {v2[:7]}', release_sha=v2)
        rid = sent['id']
        res = studio.release_logged(self.conn, check=False, restart_fn=lambda: None,
                                    health_fn=lambda n, p, b: True)
        summ = studio._release_summary(res)
        self.assertIn('检查中', summ)
        self.assertNotIn('已发布上线', summ)
        # 若回读到的线上 sha 不是 v2（例如已回滚到 v1），on_release_verified 不应误发成功或结案
        with mock.patch.object(studio, 'runtime_info', return_value=dict(sha=self.v1)):
            self.assertEqual(studio.on_release_verified(self.conn, v2, cold=1.0, cached=0.2), [])
        self.assertEqual(studio.report(self.conn, rid)['status'], 'open')
        self.assertNotIn('已发布上线', studio.report(self.conn, rid)['text'])

    def test_97_health_and_probe_share_release_fail_warn_with_diag_fields(self):
        """#97：自检与测速超时分支走同一个 record_release_failure，写 release-fail/warn 带全套诊断字段与文件路径。"""
        prod = self._seed_mashu_producer()
        studio.release_runtime(self.conn, restart=False)
        (self.repo / 'mashu' / 'm_97a.txt').write_text('97a\n')
        v2 = _commit_all(self.repo, 'feat: slow health diag')
        studio.send_message(self.conn, prod, 'boss', f'请发布 {v2[:7]}', msg_type='done',
                            summary=f'请发布 {v2[:7]}', release_sha=v2)
        studio.release_logged(self.conn, check=False, restart_fn=lambda: None,
                              health_fn=lambda n, p, b: True)

        # 1) 上线后自检冷启动超时回滚：假实例返回 lock_wait / lock_holder / first_tick
        class _DiagHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(0.7)
                body = json.dumps(dict(
                    runtime=dict(sha=v2),
                    server=dict(started=TestIncident13ReleaseUX.SW + 1, pid=5151,
                                lock_wait=0.42, lock_holder='scheduler:first-tick',
                                first_tick=dict(start=100.0, end=101.2, secs=1.2)),
                    films=[1, 2], presets=[1],
                )).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _DiagHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]

        hres = release_health.run(self._cfg(port, v2, self.v1, 0.5, cold_limit=0.5))
        self.assertFalse(hres['ok'])
        self.assertTrue(hres['rolled_back'])
        row = self.conn.execute('SELECT level, detail FROM events WHERE kind="release-fail" ORDER BY id DESC LIMIT 1').fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], 'warn')
        ev = json.loads(row[1])
        self.assertEqual(ev['source'], 'release-health')
        self.assertEqual(ev['target_sha'], v2)
        self.assertEqual(ev['rollback_sha'], self.v1)
        self.assertTrue(ev['cold_secs'])
        self.assertEqual((ev['limit'], ev['cold_limit']), (0.5, 0.5))
        self.assertIsInstance(ev['load'], list)
        self.assertEqual(ev['lock_wait'], 0.42)
        self.assertEqual(ev['lock_holder'], 'scheduler:first-tick')
        self.assertEqual(ev['first_tick'], dict(start=100.0, end=101.2, secs=1.2))
        self.assertTrue(ev['diag_path'] and Path(ev['diag_path']).is_file())

        # 2) 发布前测速超限拦截：同样走 record_release_failure，写 release-fail/warn 和诊断文件
        (self.repo / 'mashu' / 'm_97b.txt').write_text('97b\n')
        v3 = _commit_all(self.repo, 'feat: slow probe diag')
        slow_probe = dict(status='slow', seconds=6.2, limit=5.0, error='超过上限',
                          load=[8.5, 6.0, 5.0], ncpu=10, phases=dict(all_feature_commits=5.1),
                          verdict='新版独慢', baseline=dict(sha=self.v1[:12], status='pass', seconds=2.0),
                          retest=dict(status='slow', seconds=6.1))
        with mock.patch.object(studio, 'state_probe', return_value=slow_probe):
            with self.assertRaises(studio.MashuError):
                studio.release_logged(self.conn, check=False, sha=v3, entry='cli', restart=False)
        row2 = self.conn.execute('SELECT level, detail FROM events WHERE kind="release-fail" ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(row2[0], 'warn')
        ev2 = json.loads(row2[1])
        self.assertEqual(ev2['source'], 'probe')
        self.assertEqual(ev2['target_sha'], v3)
        self.assertEqual(ev2['rollback_sha'], self.v1)
        self.assertEqual(ev2['status_seconds'], 6.2)
        self.assertEqual(ev2['limit'], 5.0)
        self.assertTrue(ev2['diag_path'] and Path(ev2['diag_path']).is_file())

    def test_97_server_reports_lock_wait_holder_and_first_tick(self):
        """#97：server.py 在 /api/state 的 server 字段返回 Handler.lock 等待时长、持有者与首拍 tick 起止时间。"""
        import urllib.request
        server.FIRST_STATE_READY.clear()
        server.LAST_STATE.clear()
        server.FIRST_TICK.update(start=None, end=None, secs=None)
        server.LOCK_STATE.update(holder=None, acquired_at=None)
        old_tok, old_port = server.Handler.token, server.Handler.port
        server.Handler.token = 'tok-test'
        self.addCleanup(setattr, server.Handler, 'token', old_tok)
        self.addCleanup(setattr, server.Handler, 'port', old_port)
        self.addCleanup(server.FIRST_STATE_READY.set)
        self.addCleanup(server.LAST_STATE.clear)

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        server.Handler.port = port

        # 1) 人为持锁 0.15s，请求 /api/state，应记录 lock_wait 与 lock_holder
        held = threading.Event()
        def hold_briefly():
            with server._hold_lock('scheduler:first-tick'):
                held.set()
                time.sleep(0.15)

        t = threading.Thread(target=hold_briefly, daemon=True)
        t.start()
        self.assertTrue(held.wait(1.0))
        with mock.patch.object(studio, 'timed_status_data', return_value=dict(films=[], inbox=[], runtime=dict(sha=self.v1))):
            req = urllib.request.Request(f'http://127.0.0.1:{port}/api/state', headers={'X-Mashu-Token': 'tok-test'})
            with urllib.request.urlopen(req, timeout=5) as r:
                body = json.loads(r.read().decode())
        t.join(timeout=2.0)
        self.assertGreaterEqual(body['server']['lock_wait'], 0.08)
        self.assertEqual(body['server']['lock_holder'], 'scheduler:first-tick')
        self.assertIn('first_tick', body['server'])

        # 2) scheduler 首拍跑完后 FIRST_TICK 记下起止时间和耗时
        ticked = threading.Event()
        with mock.patch.object(studio, 'tick', side_effect=lambda _c: (time.sleep(0.05), ticked.set())), \
                mock.patch.object(studio, 'db', return_value=self.conn):
            th = self._sched(dict(boot_wait=0.5, after_state_wait=0.0))
            th.start()
            self.assertTrue(ticked.wait(2.0))
            time.sleep(0.1)
        self.assertIsNotNone(server.FIRST_TICK['start'])
        self.assertIsNotNone(server.FIRST_TICK['end'])
        self.assertGreaterEqual(server.FIRST_TICK['secs'], 0.04)


if __name__ == '__main__':
    unittest.main()
