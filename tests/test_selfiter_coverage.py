"""#56 自迭代覆盖面：网页使用埋点（白名单、隐私、限流、保留期）、bot 提建议（self-iterate propose）、
网关 / agent team / 用户纠正素材节、网关统计接口与页面埋点。用例按方案 AC 编号。"""
import http.server
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_studio import Base, studio  # noqa: E402
import selfiter  # noqa: E402
import selfiter_sources as ss  # noqa: E402
import server  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class _Fixture(Base):
    def setUp(self):
        super().setUp()
        ss._RATE.update(sec=0, n=0)
        ss._PURGE['at'] = 0.0
        selfiter.ensure_tables(self.conn)
        ss.ensure_ui_table(self.conn)

    def ui_rows(self, **where):
        sql, a = 'SELECT * FROM ui_events', []
        if where:
            sql += ' WHERE ' + ' AND '.join(f'{k}=?' for k in where)
            a = list(where.values())
        return studio.rows(self.conn, sql + ' ORDER BY id', *a)

    def project(self, name='demo'):
        f, _ = studio.greenlight(self.conn, self.make_repo(name), name, name)
        return f


class IngestTest(_Fixture):
    """AC1：网页埋点只收白名单、不含输入内容、限流有效、保留 30 天。"""

    def test_whitelist_and_no_input_content(self):
        res = ss.ingest_ui_events(self.conn, {'events': [
            {'type': 'view', 'name': 'chat', 'page': 'chat', 'text': '我的密码是 hunter2', 'input': 'secret'},
            {'type': 'click', 'name': 'data:answer:ok', 'value': 1},
            {'type': 'keystroke', 'name': 'abc'},                       # 不在白名单的类型
            {'type': 'click', 'name': '我的密码是 hunter2'},              # 名字不合格（含中文 / 空格）
            {'type': 'click', 'name': 'x' * 200},                        # 太长
            {'type': 'slow', 'name': '/api/blob/12345678abcdef?path=/Users/a/secret.txt', 'value': 3500},
            {'type': 'slow', 'name': 'https://evil.example/x'},          # 不是 /api/ 路径
            'not-a-dict'], }, user_agent='Mozilla/5.0 (iPhone; CPU iPhone OS)')
        self.assertEqual(res, {'accepted': 3, 'dropped': 5})
        rows = self.ui_rows()
        self.assertEqual([(r['type'], r['name']) for r in rows],
                         [('view', 'chat'), ('click', 'data:answer:ok'), ('slow', '/api/blob/:h')])
        self.assertEqual({r['ua'] for r in rows}, {'mobile'})
        dump = json.dumps(rows, ensure_ascii=False)
        self.assertNotIn('hunter2', dump)
        self.assertNotIn('secret', dump)
        self.assertEqual(set(rows[0]), {'id', 'ts', 'type', 'name', 'page', 'value', 'ua'})   # 表里没有任何放文字的列

    def test_error_text_is_trimmed_and_urls_lose_query(self):
        ss.ingest_ui_events(self.conn, {'events': [
            {'type': 'error', 'name': 'TypeError: x is undefined @ app.js:123 https://h/x?token=SECRET&a=1 ' + 'z' * 500, 'value': 1}]})
        name = self.ui_rows()[0]['name']
        self.assertLessEqual(len(name), 200)
        self.assertNotIn('SECRET', name)
        self.assertIn('app.js:123', name)

    def test_remote_flag_and_value_clamped(self):
        ss.ingest_ui_events(self.conn, {'events': [{'type': 'search', 'name': 'sidebar', 'value': 1e30, 'remote': True},
                                                   {'type': 'search', 'name': 'sidebar', 'value': -5}]}, user_agent='Mozilla/5.0')
        a, b = self.ui_rows()
        self.assertEqual(a['ua'], 'desktop-remote')
        self.assertEqual((a['value'], b['value']), (1e7, 0))

    def test_rate_limit_and_batch_cap(self):
        now = 1_000_000.0
        for _ in range(ss.MAX_REQ_PER_SEC):
            ss.ingest_ui_events(self.conn, {'events': []}, now=now)
        with self.assertRaises(ss.RateLimited):
            ss.ingest_ui_events(self.conn, {'events': []}, now=now + 0.5)
        ss.ingest_ui_events(self.conn, {'events': []}, now=now + 1.2)      # 下一秒恢复
        res = ss.ingest_ui_events(self.conn, {'events': [{'type': 'click', 'name': f'b{i}'} for i in range(200)]}, now=now + 2)
        self.assertEqual(res['accepted'], ss.MAX_EVENTS)

    def test_bad_payload_rejected(self):
        with self.assertRaises(ValueError):
            ss.ingest_ui_events(self.conn, {'events': 'x'})
        with self.assertRaises(ValueError):
            ss.ingest_ui_events(self.conn, [])

    def test_retention_30_days(self):
        old = time.time() - 31 * 86400
        self.conn.execute('INSERT INTO ui_events(ts, type, name, page, value, ua) VALUES(?,?,?,?,?,?)', (old, 'click', 'old', '', 0, 'desktop'))
        self.conn.commit()
        ss.ingest_ui_events(self.conn, {'events': [{'type': 'click', 'name': 'new'}]})
        self.assertEqual([r['name'] for r in self.ui_rows()], ['new'])

    def test_db_connection_creates_table(self):
        self.assertTrue(studio.one(self.conn, 'SELECT name FROM sqlite_master WHERE name="ui_events"'))


class ApiTest(_Fixture):
    """AC1/AC5：/api/ui-events 要令牌、限流 429、超大 413；埋点接口不进 status_data。"""

    def setUp(self):
        super().setUp()
        old_tok, old_port = server.Handler.token, server.Handler.port
        server.Handler.token = 'tok-ui'
        self.addCleanup(setattr, server.Handler, 'token', old_tok)
        self.addCleanup(setattr, server.Handler, 'port', old_port)
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = server.Handler.port = srv.server_address[1]

    def post(self, body, token='tok-ui'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/ui-events', data=data, method='POST',
                                     headers={'X-Mashu-Token': token, 'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0 Mobile'})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b'{}')

    def test_accepts_with_token_and_writes_rows(self):
        st, js = self.post({'events': [{'type': 'view', 'name': 'selfiter', 'page': 'selfiter'}, {'type': 'click', 'name': 'id:attachBtn'}]})
        self.assertEqual((st, js['accepted']), (200, 2))
        self.assertEqual([r['name'] for r in self.ui_rows()], ['selfiter', 'id:attachBtn'])

    def test_forbidden_without_token(self):
        st, _ = self.post({'events': [{'type': 'view', 'name': 'chat'}]}, token='wrong')
        self.assertEqual(st, 403)
        self.assertEqual(self.ui_rows(), [])

    def test_rate_limit_429_and_oversize_413(self):
        class _SameSecond:            # #59：限流按整秒计数，高负载下这几次请求可能跨秒导致偶发失败；固定在同一秒里发完
            def __getattr__(self, name):
                return getattr(time, name)

            @staticmethod
            def time():
                return 1_800_000_000.5
        with mock.patch.object(ss, 'time', _SameSecond()):
            codes = [self.post({'events': []})[0] for _ in range(ss.MAX_REQ_PER_SEC + 3)]
        self.assertEqual(codes.count(429), 3)
        ss._RATE.update(sec=0, n=0)
        st, _ = self.post(b'{"events":[' + b'{"type":"click","name":"a"},' * 5000 + b'{"type":"click","name":"a"}]}')
        self.assertEqual(st, 413)

    def test_bad_json_is_400(self):
        st, _ = self.post(b'not json')
        self.assertEqual(st, 400)

    def test_status_data_does_not_touch_ui_events(self):
        src = (ROOT / 'mashu' / 'studio.py').read_text()
        body = src[src.index('def status_data('):]
        body = body[:body.index('\ndef ', 10)]
        self.assertNotIn('ui_events', body)
        self.assertNotIn('selfiter_sources', body)


class ProposeTest(_Fixture):
    """AC3：bot 复盘提示词带提建议的步骤；mashu self-iterate propose 写入条目，scope 正确。"""

    def producer(self, film):
        cur = self.conn.execute('INSERT INTO cameras(role, film_id, name, state) VALUES("producer", ?, "子脑甲", "running")', (film['id'],))
        self.conn.commit()
        return self.cam(cur.lastrowid)

    def cli_out(self, cam, *argv):
        import contextlib
        import io
        buf = io.StringIO()
        old = os.environ.get('MASHU_SESSION')
        if cam:
            os.environ['MASHU_SESSION'] = str(cam['id'])
        else:
            os.environ.pop('MASHU_SESSION', None)
        try:
            with contextlib.redirect_stdout(buf):
                studio.main(list(argv))
        finally:
            if old is None:
                os.environ.pop('MASHU_SESSION', None)
            else:
                os.environ['MASHU_SESSION'] = old
        return buf.getvalue()

    ARGS = ('self-iterate', 'propose', '--title', '请示前先读项目说明', '--evidence', '#12 #15 两次问了 README 里有的东西',
            '--change', '在 producer.md 加一句', '--signal', '无')

    def test_prompt_has_propose_step(self):
        f = self.project()
        prompt = studio.brain_review_prompt(f)
        self.assertIn('mashu self-iterate propose', prompt)
        self.assertIn('--scope "bot:demo"', prompt)
        self.assertIn('最多 3 条', prompt)
        self.assertIn('--scope 麻薯', prompt)

    def test_old_schedules_get_the_new_prompt(self):
        f = self.project()
        old = '【每日记忆复盘】旧模板 …'
        sid = studio.brain_schedule_id(f)
        studio.CONFIG_OVERRIDES['brain_review_enabled'] = True
        studio.meta_set(self.conn, f'brain-schedule:{f["id"]}', studio.now_iso())
        with mock.patch.object(studio, 'schedules_all', return_value=[studio.sched.normalize(dict(
                id=sid, name='x', when='daily 03:30', to=f['id'], prompt=old, enabled=False))]), \
                mock.patch.object(studio, 'schedules_save') as save:
            studio._BRAIN_SCHED['at'] = 0.0
            studio.ensure_brain_schedules(self.conn)
        lst = [{'id': sid, 'prompt': old}]
        save.call_args[0][0](lst)
        self.assertIn('self-iterate propose', lst[0]['prompt'])

    def test_producer_proposes_with_default_scope(self):
        f = self.project()
        cam = self.producer(f)
        out = self.cli_out(cam, *self.ARGS)
        self.assertIn('已记入自迭代', out)
        x = studio.one(self.conn, 'SELECT * FROM self_iterate_items ORDER BY id DESC LIMIT 1')
        self.assertEqual((x['scope'], x['source'], x['status'], x['section']), ('bot:demo', 'bot:bot:demo', '待定', 'suggestion'))
        self.assertEqual(x['title'], '请示前先读项目说明')
        self.assertEqual(selfiter.pending_count(self.conn), 1)
        self.assertTrue(studio.one(self.conn, 'SELECT 1 x FROM audit WHERE action="self-iterate-propose"'))

    def test_explicit_scope_and_attached_to_todays_run(self):
        f = self.project()
        cam = self.producer(f)
        self.conn.execute('INSERT INTO self_iterate_runs(day, trigger, status) VALUES(?,?,?)', (studio.today(), 'auto', 'ok'))
        self.conn.commit()
        rid = studio.one(self.conn, 'SELECT id FROM self_iterate_runs')['id']
        self.cli_out(cam, *self.ARGS, '--scope', '麻薯', '--area', 'rules', '--priority', '高')
        x = studio.one(self.conn, 'SELECT * FROM self_iterate_items ORDER BY id DESC LIMIT 1')
        self.assertEqual((x['scope'], x['area'], x['run_id'], x['priority']), ('麻薯', 'rules', rid, '高'))
        self.assertIn(x['id'], [i['id'] for i in selfiter.api_data(self.conn)['items']])        # 网页「自迭代」页看得到

    def test_signal_is_stored_and_validated(self):
        f = self.project()
        cam = self.producer(f)
        self.cli_out(cam, 'self-iterate', 'propose', '--title', 't', '--evidence', 'e', '--change', 'c',
                     '--signal', 'audit:restart-server@executive | 下降')
        x = studio.one(self.conn, 'SELECT signal FROM self_iterate_items ORDER BY id DESC LIMIT 1')
        self.assertEqual(json.loads(x['signal'])['kind'], 'audit')
        with self.assertRaises(SystemExit):
            self.cli_out(cam, 'self-iterate', 'propose', '--title', 't2', '--evidence', 'e', '--change', 'c', '--signal', 'bogus:thing')

    def test_requires_evidence_change_and_valid_area(self):
        f = self.project()
        cam = self.producer(f)
        for argv in (('--title', 't', '--change', 'c'), ('--title', 't', '--evidence', 'e'), ('--evidence', 'e', '--change', 'c')):
            with self.assertRaisesRegex(SystemExit, '都要写'):
                self.cli_out(cam, 'self-iterate', 'propose', *argv)
        with self.assertRaisesRegex(SystemExit, '--area'):
            self.cli_out(cam, 'self-iterate', 'propose', '--title', 't', '--evidence', 'e', '--change', 'c', '--area', 'nope')

    def test_non_producer_needs_scope(self):
        with self.assertRaisesRegex(SystemExit, '--scope'):
            self.cli_out(None, *self.ARGS)
        self.cli_out(None, *self.ARGS, '--scope', 'bot:demo/x')
        self.assertEqual(studio.one(self.conn, 'SELECT scope FROM self_iterate_items')['scope'], 'bot:demo/x')

    def test_max_three_per_scope_per_day_and_no_duplicates(self):
        f = self.project()
        cam = self.producer(f)
        for i in range(3):
            self.cli_out(cam, 'self-iterate', 'propose', '--title', f'建议{i}', '--evidence', 'e', '--change', 'c')
        with self.assertRaisesRegex(SystemExit, '最多 3 条'):
            self.cli_out(cam, 'self-iterate', 'propose', '--title', '建议9', '--evidence', 'e', '--change', 'c')
        with self.assertRaisesRegex(SystemExit, '最多 3 条|不重复'):
            self.cli_out(cam, 'self-iterate', 'propose', '--title', '建议0', '--evidence', 'e', '--change', 'c')
        self.cli_out(cam, 'self-iterate', 'propose', '--title', '别的范围', '--evidence', 'e', '--change', 'c', '--scope', '麻薯')

    def test_json_output_and_existing_actions_still_work(self):
        out = self.cli_out(None, 'self-iterate', 'list')
        self.assertIn('没有条目', out)
        p, sub, _, _ = studio.build_parser(include_selfiter=True)
        self.assertIn('propose', next(a for a in sub.choices['self-iterate']._actions if a.dest == 'action').choices)


class SectionsTest(_Fixture):
    """AC2/AC4：各节在有数据时能生成、数字可抽查；某一节失败只写一行；网关拿不到数据不报错。"""

    def seed_ui(self):
        now = time.time()
        ev = [('view', 'chat', 3), ('view', 'selfiter', 1), ('click', 'data:answer:ok', 5), ('click', 'id:attachBtn', 2),
              ('error', 'TypeError: x is undefined @ app.js:9', 2), ('slow', '/api/state', 1), ('repeat', 'id:attachBtn', 1),
              ('search', 'sidebar', 1)]
        for typ, name, n in ev:
            for _ in range(n):
                self.conn.execute('INSERT INTO ui_events(ts, type, name, page, value, ua) VALUES(?,?,?,?,?,?)',
                                  (now - 60, typ, name, 'chat', {'slow': 3200, 'repeat': 4, 'search': 7}.get(typ, 0), 'desktop'))
        # 上一时段 + 30 天内只有早先用过的操作
        self.conn.execute('INSERT INTO ui_events(ts, type, name, page, value, ua) VALUES(?,?,?,?,?,?)',
                          (now - 86400 * 3, 'click', 'id:oldBtn', '', 0, 'desktop'))
        self.conn.execute('INSERT INTO ui_events(ts, type, name, page, value, ua) VALUES(?,?,?,?,?,?)',
                          (now - 86400 - 60, 'error', 'TypeError: x is undefined @ app.js:9', '', 1, 'desktop'))
        self.conn.commit()

    def test_web_usage_section(self):
        self.seed_ui()
        text = ss.sec_web_usage(self.conn, time.time() - 86400)
        self.assertIn('click:data:answer:ok 5', text)
        self.assertIn('view:chat 3', text)
        self.assertIn('id:oldBtn', text)                       # 近 30 天用过、这个时段没人用
        self.assertIn('TypeError: x is undefined @ app.js:9 2次（上期 1次）', text)
        self.assertIn('/api/state 1次', text)
        self.assertIn('平均 3.2 秒', text)
        self.assertIn('id:attachBtn ×1（最多连点 4 下）', text)
        self.assertIn('1 次，中位 7 秒', text)

    def test_web_usage_empty_is_not_an_error(self):
        self.assertIn('无数据', ss.sec_web_usage(self.conn, time.time() - 86400))

    def test_gateway_section_numbers(self):
        stats = dict(login_fail=4, login_locked=1, login_totp_fail=2, device_connect_fail=0, proxy_denied=3, proxy_blocked=1, open_denied=0,
                     device=dict(name='mac', online_events=5, offline_events=4), devices_total=3, devices_online_now=2,
                     denied_top=[['login_fail', 4], ['proxy_denied', 3]], ui={'click:portal:ch': 9}, mailbox=dict(queued=2, expired=1))
        with mock.patch.object(ss, 'connector_status', return_value=dict(connected=True, reconnects=7, last_error='')):
            text = ss.sec_gateway(self.conn, time.time() - 86400, fetch=lambda since: stats)
        for s in ('失败 4', '被锁定 1', '上线 5 次、下线 4 次', '在线 2/3', '重连 7 次', '排队 2，过期 1', 'login_fail 4，proxy_denied 3', 'click:portal:ch 9'):
            self.assertIn(s, text)
        self.assertNotIn('Bearer', text)

    def test_gateway_unreachable_or_not_registered_is_not_an_error(self):
        def boom(since):
            raise OSError('网关返回 404（可能还没部署带统计接口的版本）')

        def none(since):
            raise LookupError('本机没有接入远程网关')
        self.assertIn('无数据：网关返回 404', ss.sec_gateway(self.conn, 0, fetch=boom))
        self.assertIn('无数据：本机没有接入远程网关', ss.sec_gateway(self.conn, 0, fetch=none))
        with mock.patch.dict(os.environ, {'MASHU_REMOTE_HOME': str(self.tmp / 'nowhere')}):
            self.assertIn('无数据', ss.sec_gateway(self.conn, 0))

    def test_fetch_gateway_stats_sends_device_key_only(self):
        home = self.tmp / 'remote'
        home.mkdir()
        (home / 'device.json').write_text(json.dumps({'gateway': 'https://gw.example', 'key': 'devkey123', 'device': 'mac'}))
        seen = {}

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"login_fail": 1}'

        def opener(req, timeout):
            seen.update(url=req.full_url, auth=req.get_header('Authorization'), timeout=timeout)
            return R()
        with mock.patch.dict(os.environ, {'MASHU_REMOTE_HOME': str(home)}):
            self.assertEqual(ss.fetch_gateway_stats(1000, opener=opener), {'login_fail': 1})
        self.assertEqual(seen['url'], 'https://gw.example/device/stats?since=1000')
        self.assertEqual(seen['auth'], 'Bearer devkey123')

    def test_agent_team_section(self):
        f = self.project('demo')
        now = time.time()
        # 一个功能：开工 → 完成 → 合回；完成后被唤起一次；标完成未合回一次；评审退回一次；一张到用户手上的卡
        f2, key, cam = studio.pitch(self.conn, 'demo', 'feat', '功能', playbook='standard')
        start = now - 5 * 3600
        self.conn.execute('INSERT INTO audit(ts, actor, action, film_id, seq_key, detail) VALUES(?,?,?,?,?,?)',
                          (ss._iso(start), '用户', 'kickoff', 'demo', key, ''))
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (start, cam['id']))
        self.conn.execute('INSERT INTO reports(kind, film_id, seq_key, text, status, created_at) VALUES("sequence-done",?,?,"完成","closed",?)',
                          ('demo', key, now - 3600))
        self.conn.execute('INSERT INTO reports(kind, film_id, seq_key, text, status, holder, created_at) VALUES("ask",?,?,"问",?,"executive",?)',
                          ('demo', key, 'open', now - 7200))
        self.conn.commit()
        for kind, ago in (('done-land', 1800), ('archive-wake', 900), ('unlanded-done', 600), ('close-review-bounced', 500), ('card-stale-notify', 400)):
            self.conn.execute('INSERT INTO events(ts, kind, level, film_id, seq_key, detail) VALUES(?,?,?,?,?,"{}")', (now - ago, kind, 'info', 'demo', key))
        self.conn.commit()
        studio.post(self.conn, 'crew', f'demo/{key}', 'note', '给另一个会话的话', camera=cam)
        text = ss.sec_agent_team(self.conn, now - 86400)
        self.assertIn('项目 demo', text)
        self.assertIn('完成 1 个功能（上期 0）', text)
        self.assertIn('开工→完成中位 4.0 小时', text)
        self.assertIn('开工→合回 main 中位 4.5 小时', text)
        self.assertIn('会话 1 个/1 个功能', text)
        self.assertIn('返工（完成 / 归档后又被唤起）1（上期 0）', text)
        self.assertIn('标完成未合回 1（上期 0）', text)
        self.assertIn('独立评审退回 1/通过 0', text)
        self.assertIn('到用户手上 1（上期 0）', text)
        self.assertIn('过期提醒 1', text)

    def test_agent_team_empty(self):
        self.project('demo')
        self.assertIn('近 7 天没有 agent 活动', ss.sec_agent_team(self.conn, time.time() - 86400))

    def test_user_corrections_section(self):
        f = self.project('demo')
        for text in ('不对，我说的是导出 CSV 而不是 JSON', '今天天气不错', '导出 CSV 而不是 JSON，不是这样', '帮我看看进度'):
            studio.post(self.conn, 'executive', 'assistant', 'chat', text)
        r = self.conn.execute('INSERT INTO reports(kind, film_id, seq_key, text, status, answer, answered_by, created_at, closed_at) '
                              'VALUES("confirm","demo","k","c","closed","还要改：第二页间距",?,?,?)', ('executive', time.time() - 100, time.time() - 10))
        self.conn.execute('INSERT INTO decisions(ts, actor, actor_name, film_id, seq_key, summary, status, review_note, reviewed_at) '
                          'VALUES(?,?,?,?,?,?,?,?,?)', (studio.now_iso(), 'assistant', '主脑', 'demo', 'k', '代批了发布', '已推翻', '不该代批', studio.now_iso()))
        self.conn.commit()
        text = ss.sec_user_corrections(self.conn, ss._iso(time.time() - 86400))
        self.assertIn('带纠正口吻的原话（2 条', text)
        self.assertIn('「不对」不对，我说的是导出 CSV', text)
        self.assertNotIn('今天天气不错', text)
        self.assertIn('选「还要改」/ 驳回的卡（1 张）', text)
        self.assertIn('还要改：第二页间距', text)
        self.assertIn('用户推翻的主脑 / 子脑代答（1 条）', text)
        self.assertIn('不该代批', text)
        self.assertIn('同一件事说了第二遍（1 处', text)

    def test_correction_words_are_configurable(self):
        studio.CONFIG_OVERRIDES['selfiter_correction_words'] = ['重来']
        studio.post(self.conn, 'executive', 'assistant', 'chat', '不对，整个重来')
        text = ss.sec_user_corrections(self.conn, ss._iso(time.time() - 86400))
        self.assertIn('「重来」', text)
        self.assertNotIn('「不对」', text)

    def test_sections_interface_and_failure_isolation(self):
        self.project('demo')
        since = time.time() - 86400
        secs = ss.sections(self.conn, since, ss._iso(since))
        self.assertEqual(len(secs), 4)
        for pri, text, cap in secs:
            self.assertIsInstance(pri, int)
            self.assertTrue(text.startswith('## '))
            self.assertIsInstance(cap, int)
        with mock.patch.object(ss, 'sec_web_usage', side_effect=RuntimeError('库坏了')):
            secs = ss.sections(self.conn, since, ss._iso(since))
        failed = [t for _, t, _ in secs if '本节取数失败：RuntimeError: 库坏了' in t]
        self.assertEqual(len(failed), 1)
        self.assertEqual(len(secs), 4)                          # 其余节照常


class GatewayStatsTest(unittest.TestCase):
    """AC3/AC4（网关侧）：/device/stats 只认设备密钥、只给汇总数字；/auth/ui-events 只收白名单名字、不带账号 / IP。"""

    def setUp(self):
        from test_remote_gateway_harness import BASE, GatewayEnv
        self.BASE = BASE
        self.env = GatewayEnv()
        self.addCleanup(self.env.stop)
        self.dev, code = self.env.add_device('mac')
        self.key = self.env.register(code)
        self.c = self.env.login_admin()

    def stats(self, key=None, since=0):
        h = {'Authorization': f'Bearer {key}'} if key else {}
        st, js, _, _ = self.env.client().req(self.BASE, 'GET', f'/device/stats?since={since}', headers=h, origin=False)
        return st, js

    def test_requires_device_key(self):
        self.assertEqual(self.stats()[0], 401)
        self.assertEqual(self.stats('wrong-key')[0], 401)
        st, js = self.stats(self.key)
        self.assertEqual(st, 200)
        self.assertEqual(js['device']['name'], 'mac')
        self.assertEqual(js['devices_total'], 1)

    def test_counts_failures_and_never_leaks_accounts(self):
        cl = self.env.client()
        for _ in range(2):
            cl.req(self.BASE, 'POST', '/auth/login', {'username': 'admin', 'password': 'wrong-password-xx'})
        st, js = self.stats(self.key)
        self.assertGreaterEqual(js['login_fail'], 2)
        self.assertIn('login_fail', [a for a, _ in js['denied_top']])
        dump = json.dumps(js)
        for secret in ('admin', 'wrong-password', '127.0.0.1', self.key):
            self.assertNotIn(secret, dump)

    def test_ui_events_login_required_whitelist_and_anonymous(self):
        st, _, _, _ = self.env.client().req(self.BASE, 'POST', '/auth/ui-events', {'events': [{'type': 'click', 'name': 'portal:ch'}]})
        self.assertEqual(st, 401)
        st, js, _, _ = self.c.req(self.BASE, 'POST', '/auth/ui-events', {'events': [
            {'type': 'click', 'name': 'portal:ch'}, {'type': 'click', 'name': 'portal:ch'}, {'type': 'view', 'name': 'x y'},
            {'type': 'text', 'name': 'abc'}, {'type': 'error', 'name': 'portal-js:app.js:3'}]})
        self.assertEqual((st, js['accepted']), (200, 3))
        rows = self.env.lt.call(self.env.store.q, 'SELECT * FROM audit WHERE action="ui"')
        self.assertEqual(len(rows), 3)
        self.assertEqual({(r['user'], r['ip'], r['device']) for r in rows}, {('', '', '')})       # 不带账号、IP、设备
        st, js = self.stats(self.key)
        self.assertEqual(js['ui'], {'click:portal:ch': 2, 'error:portal-js:app.js:3': 1})

    def test_ui_events_rate_limited_and_hidden_from_audit_page(self):
        codes = [self.c.req(self.BASE, 'POST', '/auth/ui-events', {'events': []})[0] for _ in range(8)]
        self.assertIn(429, codes)
        self.c.req(self.BASE, 'POST', '/auth/ui-events', {'events': [{'type': 'click', 'name': 'a'}]})
        st, js, _, _ = self.c.req(self.BASE, 'GET', '/api/admin/audit')
        self.assertEqual(st, 200)
        self.assertNotIn('ui', {r['action'] for r in js['audit']})


class WebAssetTest(unittest.TestCase):
    """前端埋点模块：不读输入内容；初始化挂在 setView；按页面隐藏 / 30 秒发送。"""

    def test_tracker_never_reads_content(self):
        js = (ROOT / 'web' / 'app.js').read_text()
        mod = js[js.index('const uiTrack = (() => {'):js.index("function toast(")]
        for forbidden in ('textContent', 'innerText', 'innerHTML', 'ev.target.value', 'ev.data'):
            self.assertNotIn(forbidden, mod)
        self.assertIn('/api/ui-events', mod)
        self.assertIn('keepalive: true', mod)
        self.assertIn("uiTrack('view', v);", js[js.index('function setView('):js.index('function setView(') + 200])

    def test_portal_tracker_posts_names_only(self):
        from gateway import portal
        s = portal.APP_SCRIPT
        mod = s[s.index('统一界面的使用埋点'):]
        self.assertIn('/auth/ui-events', mod)
        for forbidden in ('textContent', 'innerText', '.value', 'username', 'ME.'):
            self.assertNotIn(forbidden, mod)


if __name__ == '__main__':
    unittest.main()
