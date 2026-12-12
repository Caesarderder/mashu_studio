"""事故复盘 #7/#8（11-29 #21 上线 /api/state 40 秒）的改法：
#63 网页 / CLI 共用发布门禁；#64 上线后健康检查不过自动切回；#65/#68 发布审计记入口、会话、来源不明提交和检查逻辑改动；
#67 状态接口计时与变慢通知；#69 state-probe 测速命令。

全部在临时 git 仓库与临时 MASHU_HOME 中运行，不触碰真实 state/，不重启真实服务。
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

from test_stable_runtime import StableRuntimeBase, _commit_all, _git
import studio
import release_health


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
        port = self._serve('s2', [('ok', self.SW + 1, 1.5), ('ok', self.SW + 1, 0.05)])
        res = release_health.check(self._cfg(port, 's2', 's1', 1.0))
        self.assertTrue(res['ok'], res)
        port = self._serve('s2', [('ok', self.SW + 1, 0.05), ('ok', self.SW + 1, 1.5)])
        res = release_health.check(self._cfg(port, 's2', 's1', 1.0))
        self.assertFalse(res['ok'])
        self.assertEqual(res['step'], '缓存后')

    def test_slow_new_instance_rolls_back_with_record_and_quarantine(self):
        """#64/#71/#73：新实例状态接口故意放慢 → 写结构化记录、新版本进隔离清单、快照切回、记 error（where=release-health）、
        主对话提示附记录路径；之后网页按钮保持当前版本，release 拒发。"""
        v2 = self._switch_to_v2()
        port = self._serve(v2, [('ok', self.SW + 1, 1.5)])
        res = release_health.run(self._cfg(port, v2, self.v1, 1.0, cold_limit=1.0))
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
        res = release_health.run(self._cfg(self._serve(v2, [('ok', self.SW + 1, 1.5)]), v2, self.v1, 1.0,
                                           rollback_to='h' * 40),
                                 do_rollback=lambda c: seen.append(release_health.rollback_target(c)),
                                 do_notify=lambda c, r: None)
        self.assertEqual(seen, ['h' * 40])
        self.assertTrue(res['rolled_back'])

    def test_old_instance_answers_new_sha_then_disconnects(self):
        """#72 集成：旧进程被杀前以新 sha 应答随后断开，新进程再起来：不判失败，并记 last_healthy_sha。"""
        v2 = self._switch_to_v2()
        port = self._serve(v2, [('ok', self.SW - 3600, 0), ('drop',), ('drop',), ('ok', self.SW + 1, 0.2), ('ok', self.SW + 1, 0)])
        res = release_health.run(self._cfg(port, v2, self.v1, 2.0), do_rollback=lambda c: self.fail('不该回滚'),
                                 do_notify=lambda c, r: None)
        self.assertTrue(res['ok'], res)
        self.assertEqual(_Handler.state['seen'][:4], ['ok', 'drop', 'drop', 'ok'])
        self.assertGreaterEqual(res['cold'], 0.2)
        self.assertEqual(studio.read_runtime_meta()['last_healthy_sha'], v2)

    def test_cached_request_disconnect_is_retried(self):
        """#72 集成：缓存后那次请求断连，在 wait_up 内重试，不判失败。"""
        port = self._serve('abc', [('ok', self.SW + 1, 0), ('drop',), ('ok', self.SW + 1, 0)])
        res = release_health.run(self._cfg(port, 'abc', 'old', 2.0), do_rollback=lambda c: self.fail('不该回滚'),
                                 do_notify=lambda c, r: None)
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


if __name__ == '__main__':
    unittest.main()
