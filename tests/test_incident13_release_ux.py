"""事故复盘 #13（#91/#92）与 #648 启动撞锁修复的回归测试：
- #648：server.py 启动先等首条 /api/state 完成（或超时）再跑首拍 scheduler，避免冷启动撞锁；STATE_LOCK_WAIT < 5s
- #91：有上线后自检时等自检出结论再发结果通知；回滚在同一张卡和项目对话追发未生效结论并把原「已发布上线」标作废；
       runtime_info 返回 head / last_result / last_same_restart / in_progress；网页按钮常显版本与上次结果、进行中禁点、10 分钟内重复同版本重启弹确认
- #92：producer.md「回复与边界」规范；子脑发给主脑的发布请求带目标 sha，该 sha（含后代提交）上线后不论入口自动结案

  python3 -m unittest tests.test_incident13_release_ux -v
"""
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stable_runtime import StableRuntimeBase, _commit_all, _git  # noqa: E402
from test_release_gate import _Handler  # noqa: E402
import http.server
import studio  # noqa: E402
import release_health  # noqa: E402
import server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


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
        self.assertIn('用户要求更新麻薯网页服务时', prod)
        self.assertIn('线上当前版本', prod)
        self.assertIn('预计时间', prod)
        self.assertIn('由主脑发布', prod)
        self.assertIn('不用点重启', prod)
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
