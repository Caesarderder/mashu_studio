"""#4 每日自迭代（mashu/selfiter.py）：假 claude -p 跑完整流程。用例按 AC 编号。
原 test_selfiter_v2（#19 自迭代 v2：生效信号与自动验效、事故即时小复盘、素材按优先级截断、用量异常、用户操作统计、重启按钮改成发布）#59 并入本文件。
"""
import datetime
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_studio import Base, studio  # noqa: E402
import selfiter  # noqa: E402


def head_sha():
    """采纳必须挂提交号（#55）：测试里用麻薯仓库当前 HEAD。"""
    import subprocess
    return subprocess.run(['git', '-C', str(studio.CONTENT), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()

# -p 调用走这里；交互式启动（主脑等会话）交给 Base 的假 claude
FAKE_P = """#!/usr/bin/env bash
if [ "$1" != "-p" ]; then exec "$FAKE_SI_INTERACTIVE" "$@"; fi
d="$FAKE_SI_DIR"
for a in "$@"; do printf 'ARG:%s\\n' "$a" >> "$d/args"; done
printf 'SESSION=%s\\n' "$MASHU_SESSION" >> "$d/args"
cat > "$d/stdin"
[ -n "$FAKE_SI_SLEEP" ] && sleep "$FAKE_SI_SLEEP"
# 等测试放行；最多等 60 秒（tick 若错误地同步等 claude，测试会失败而不是挂死）
[ -n "$FAKE_SI_GATE" ] && { n=0; while [ ! -e "$FAKE_SI_GATE" ] && [ $n -lt 1200 ]; do sleep 0.05; n=$((n+1)); done; [ -e "$FAKE_SI_GATE" ] || touch "$d/gate-timeout"; }
echo '[claude-code:unrecognized_model] {"model":"claude-sonnet-5-5","query_source":"sdk"}' >&2
echo 'Warning: model claude-sonnet-5-5 not in catalog, assuming 200k context'
if [ -f "$d/raw" ]; then cat "$d/raw"; else
python3 - "$d/result" "${FAKE_SI_ERROR:-}" <<'EOF'
import json, sys
err = bool(sys.argv[2])
print(json.dumps({'type': 'result', 'subtype': 'error_max_budget_usd' if err else 'success', 'is_error': err,
                  'result': '' if err else open(sys.argv[1]).read(), 'total_cost_usd': 0.0123,
                  'usage': {'input_tokens': 1000, 'output_tokens': 200, 'cache_read_input_tokens': 30,
                            'cache_creation_input_tokens': 40},
                  'modelUsage': {'claude-sonnet-5-5': {}}}))
EOF
fi
exit ${FAKE_SI_CODE:-0}
"""

REPORT = dict(
    summary='整体顺利，#4 上报绕了一圈。',
    sessions=[dict(session='#1 遇见', role='执行者', project='Builda #1', purpose='写方案', chain='子脑派 → 写文档 → 交接',
                   effect='好', comment='按时完成')],
    suggestions=[dict(area='prompt', target='mashu/prompts/crew.md「需要人的时候」', title='请示前先查项目说明',
                      evidence='上报 #1', change='加一句：请示前先读 .mashu/README.md', priority='高',
                      signal=dict(kind='audit', query='sign@executive', expect='下降')),   # #19 起采纳要有生效信号
                 dict(area='weird', target='x', title='未知类别归 other', evidence='e', change='c', priority='低'),
                 dict(area='rules', title='  ')],
    memory_candidates=[dict(target='memory/方针.md', title='重启服务由用户安排', evidence='#1', change='原文')],
    workflow_candidates=[dict(target='playbooks/quick.json', title='小改动三阶段', evidence='3 次', change='方案→实现→测试')])


class SelfIterBase(Base):
    def setUp(self):
        super().setUp()
        self.si = self.tmp / 'si'
        self.si.mkdir()
        fake = self.tmp / 'fake-claude-p'
        fake.write_text(FAKE_P)
        fake.chmod(0o755)
        env = dict(FAKE_SI_DIR=str(self.si), FAKE_SI_INTERACTIVE=studio.CONFIG_OVERRIDES['claude'])
        for k, v in env.items():
            os.environ[k] = v
            self.addCleanup(os.environ.pop, k, None)
        studio.CONFIG_OVERRIDES['claude'] = str(fake)
        # #55 闭环：复核、周卡、回归场景都会多起一次 claude / 子进程；这些旧用例只管日报本身，关掉，闭环的用例在 test_selfiter_closed_loop.py
        studio.CONFIG_OVERRIDES.update(self_iterate_review_enabled=False, self_iterate_weekly_enabled=False,
                                       self_iterate_regress_enabled=False)
        self.set_result(REPORT)
        self.addCleanup(self.join_threads)

    def join_threads(self):
        for t in selfiter.THREADS:
            t.join(30)
        selfiter.THREADS.clear()

    def setenv(self, **kw):
        for k, v in kw.items():
            os.environ[k] = v
            self.addCleanup(os.environ.pop, k, None)

    def set_result(self, rep, fenced=True):
        text = json.dumps(rep, ensure_ascii=False) if not isinstance(rep, str) else rep
        (self.si / 'result').write_text(f'好的，报告如下：\n```json\n{text}\n```\n' if fenced else text)

    def runs(self):
        selfiter.ensure_tables(self.conn)
        return studio.rows(self.conn, 'SELECT * FROM self_iterate_runs ORDER BY id')

    def seed(self):
        """造一天的活动：功能、执行者会话、回复、上报、失败的检查、用户消息、用量、往期条目。"""
        repo = self.make_repo('builda')
        f, _ = studio.greenlight(self.conn, repo, 'builda', 'Builda')
        f, key, cam = studio.pitch(self.conn, 'builda', 'export', '导出 CSV', playbook='standard')
        now = time.time()
        self.conn.execute('UPDATE cameras SET state="ended", ended_reason="wrap", started_at=?, last_active=?, '
                          'tokens_in=5000, tokens_out=700 WHERE id=?', (now - 1800, now - 60, cam['id']))
        self.conn.commit()
        cam = self.cam(cam['id'])
        studio.post(self.conn, 'crew', f'builda/{key}', 'reply', '方案写完了，交接给导演。', camera=cam)
        studio.create_report(self.conn, 'ask', cam, 'builda', key, '用哪个库导出？', summary='选导出库',
                             options=['csv', 'pandas'])
        studio.post(self.conn, 'executive', 'assistant', 'chat', '今天先把导出做完')
        data = studio.seq_state(f, key)
        (studio.seq_dir(f, key) / 'tests' / 'check-1.md').write_text('ok line\nFAIL: test_export (tests.T)\nERROR: boom\n')
        data['stages'][0].update(status='已完成', updated_at=studio.now_iso(),
                                 check_result=dict(ok=False, path='tests/check-1.md', code=1))
        studio.save_state(f, key, data)
        self.conn.execute('INSERT INTO usage(day, camera_id, role, film_id, seq_key, model, tokens_in, tokens_out, cache_read, '
                          'cache_write, cost) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                          (studio.today(), cam['id'], 'crew', 'builda', key, 'claude-opus-5-5', 5000, 700, 0, 0, 1.5))
        selfiter.ensure_tables(self.conn)
        self.conn.execute('INSERT INTO self_iterate_items(run_id, day, section, area, title, status, note) VALUES(0,?,?,?,?,?,?)',
                          (studio.today(), 'suggestion', 'prompt', '往期：交接写清生效方式', '采纳', '已改 crew.md'))
        self.conn.commit()
        return f, key, cam

    def baseline_yesterday(self):
        studio.meta_set(self.conn, 'self_iterate_since', time.time() - 2 * 86400)
        studio.CONFIG_OVERRIDES['self_iterate_time'] = '00:00'

    def assistant_cam(self):
        cur = self.conn.execute('INSERT INTO cameras(role, name, state) VALUES("assistant", "麻薯", "ended")')
        self.conn.commit()
        return self.cam(cur.lastrowid)

    def tick(self):
        studio.tick(self.conn)
        self.join_threads()


class TestSchedule(SelfIterBase):
    def test_ac1_tick_runs_in_background(self):
        self.seed()
        self.baseline_yesterday()
        before = studio.one(self.conn, 'SELECT COUNT(*) n FROM cameras WHERE role="crew"')['n']
        gate = self.tmp / 'claude-may-finish'
        self.setenv(FAKE_SI_GATE=str(gate))   # 假 claude 一直跑到测试放行（#59：原来真睡 5 秒）
        studio.tick(self.conn)
        # tick 返回时假 claude 还卡在闸门上（没放行、也没等到超时）= tick 没等 claude 跑完；
        # 不用墙钟判断：发布检查时机器负载 50+，原来的「3 秒内返回」两次误报（7beb404 发布、#63 检查）
        self.assertFalse((self.si / 'gate-timeout').exists(), 'tick 不能等 claude 跑完')
        self.assertEqual([r['status'] for r in self.runs()], ['running'])
        gate.touch()
        self.join_threads()
        r = self.runs()
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0]['status'], r[0]['trigger']), ('ok', 'tick'))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM cameras WHERE role="crew"')['n'], before)
        self.assertNotIn('selfiter', studio.alive_panes())
        # 没到点 / 关掉时不跑
        studio.CONFIG_OVERRIDES['self_iterate_time'] = '23:59'
        self.conn.execute('DELETE FROM self_iterate_runs')
        self.conn.commit()
        if datetime.datetime.now().strftime('%H:%M') < '23:59':
            self.tick()
            self.assertEqual(self.runs(), [])
        studio.CONFIG_OVERRIDES.update(self_iterate_time='00:00', self_iterate_enabled=False)
        self.tick()
        self.assertEqual(self.runs(), [])

    def test_ac2_no_rerun_same_day(self):
        self.seed()
        self.baseline_yesterday()
        for st in ('ok', 'failed', 'skipped'):
            with self.subTest(status=st):
                self.conn.execute('DELETE FROM self_iterate_runs')
                self.conn.execute('INSERT INTO self_iterate_runs(day, trigger, status, started_at) VALUES(?,?,?,?)',
                                  (studio.today(), 'tick', st, time.time()))
                self.conn.commit()
                self.tick()
                self.assertEqual(len(self.runs()), 1)
                with self.assertRaises(SystemExit) as cm:
                    self.cli(None, 'self-iterate', 'run')
                self.assertIn('今天已跑过', str(cm.exception))
        out = self.cli(None, 'self-iterate', 'run', '--force')
        self.assertIn('请示前先查项目说明', out)
        self.assertEqual([r['status'] for r in self.runs()], ['skipped', 'ok'])
        # 进行中的不能再起，--force 也不行
        self.conn.execute('INSERT INTO self_iterate_runs(day, trigger, status, started_at, pid) VALUES(?,?,?,?,?)',
                          (studio.today(), 'manual', 'running', time.time(), os.getpid()))
        self.conn.commit()
        with self.assertRaises(SystemExit) as cm:
            self.cli(None, 'self-iterate', 'run', '--force')
        self.assertIn('在跑', str(cm.exception))

    def test_ac2_reap_stale_running(self):
        self.seed()
        self.conn.execute('INSERT INTO self_iterate_runs(day, trigger, status, started_at, pid) VALUES(?,?,?,?,?)',
                          ('2026-01-01', 'tick', 'running', time.time(), 999999))
        self.conn.commit()
        selfiter.maybe_run(self.conn)
        r = self.runs()[0]
        self.assertEqual(r['status'], 'failed')
        self.assertIn('中断', r['error'])

    def test_ac3_first_tick_only_baseline(self):
        self.seed()
        studio.CONFIG_OVERRIDES['self_iterate_time'] = '00:00'
        self.assertIsNone(studio.meta_get(self.conn, 'self_iterate_since'))
        self.tick()
        self.assertIsNotNone(studio.meta_get(self.conn, 'self_iterate_since'))
        self.assertEqual(self.runs(), [])
        self.tick()                      # 今天的到点时刻早于基准时间 → 也不跑
        self.assertEqual(self.runs(), [])
        self.assertFalse((self.si / 'args').exists())

    def test_ac13_tick_survives_selfiter_error(self):
        self.seed()
        self.baseline_yesterday()
        with mock.patch.object(selfiter, 'claim_run', side_effect=Exception('炸了')):
            studio.tick(self.conn)
        with mock.patch.object(selfiter, 'maybe_run', side_effect=Exception('炸了')):
            studio.tick(self.conn)
        with mock.patch.object(selfiter, 'collect_material', side_effect=Exception('素材炸了')):
            self.tick()
        r = self.runs()
        self.assertEqual(r[-1]['status'], 'failed')
        self.assertIn('素材炸了', r[-1]['error'])
        self.assertIsNotNone(studio.active_assistant(self.conn))   # tick 后面的步骤照常跑了
        # 简报和状态接口也不受影响
        with mock.patch.object(selfiter, 'pending_count', side_effect=Exception('x')):
            self.assertIn('简报', studio.digest_text(self.conn, time.time() - 3600))
            self.assertIn('films', studio.status_data(self.conn))


class TestMaterial(SelfIterBase):
    def test_ac4_material_sections_and_cap(self):
        f, key, cam = self.seed()
        text, active = selfiter.collect_material(self.conn)
        self.assertTrue(active)
        for kw in ('## 0 概况', '## 1 会话', f'#{cam["id"]}「{cam["name"]}」', '目的：', '链路：', '效果（回复）：方案写完了',
                   '## 2 上报与处理', '选导出库', '## 3 功能与阶段', 'FAIL: test_export', 'ERROR: boom', '## 4 用户原话',
                   '今天先把导出做完', '## 5 决策', '## 6 用量', 'claude-opus-5-5', '## 7 系统事件', '## 8 复盘数据',
                   '## 9 往期建议', '往期：交接写清生效方式', '已改 crew.md', '## 10 现行规则原文', 'prompts/crew.md'):
            self.assertIn(kw, text)
        studio.CONFIG_OVERRIDES['self_iterate_max_chars'] = 1500
        text, _ = selfiter.collect_material(self.conn)
        self.assertLessEqual(len(text), 1500)
        self.assertIn('已截断', text)
        out = self.cli(None, 'self-iterate', 'material')
        self.assertIn('有活动', out)

    def test_ac5_skip_when_idle(self):
        out = self.cli(None, 'self-iterate', 'run')
        self.assertIn('skipped', out)
        r = self.runs()[0]
        self.assertEqual(r['status'], 'skipped')
        self.assertFalse((self.si / 'args').exists(), '没活动不该调用 claude')
        self.assertTrue((Path(r['archive']) / 'input.md').exists())


class TestCall(SelfIterBase):
    def test_ac6_cli_args_and_env(self):
        self.seed()
        boss = self.assistant_cam()
        self.cli(boss, 'self-iterate', 'run')
        args = (self.si / 'args').read_text().splitlines()
        argv = [x[4:] for x in args if x.startswith('ARG:')]
        self.assertEqual(argv[0], '-p')
        for a, b in (('--model', 'claude-sonnet-5-5'), ('--output-format', 'json'), ('--tools', ''), ('--max-budget-usd', '1.0')):
            self.assertEqual(argv[argv.index(a) + 1], b)
        for a in ('--no-session-persistence', '--strict-mcp-config', '--system-prompt'):
            self.assertIn(a, argv)
        self.assertIn('只输出一个 JSON 对象', (self.si / 'args').read_text())      # 提示词多行，日志里被拆成多行
        self.assertIn('SESSION=', args)
        r = self.runs()[0]
        self.assertEqual((self.si / 'stdin').read_text(), (Path(r['archive']) / 'input.md').read_text())
        studio.CONFIG_OVERRIDES.update(self_iterate_model='claude-sonnet-5-5', self_iterate_budget_usd=0.2)
        (self.si / 'args').unlink()
        self.cli(None, 'self-iterate', 'run', '--force')
        argv = [x[4:] for x in (self.si / 'args').read_text().splitlines() if x.startswith('ARG:')]
        self.assertEqual(argv[argv.index('--model') + 1], 'claude-sonnet-5-5')
        self.assertEqual(argv[argv.index('--max-budget-usd') + 1], '0.2')

    def test_ac7_warning_ignored(self):
        res, err = selfiter.parse_cli_output(
            'Warning: model not in catalog\n{"type":"result","subtype":"success","is_error":false,"result":"{}"}\n',
            '[claude-code:unrecognized_model] {"model":"claude-sonnet-5-5"}', 0)
        self.assertIsNone(err)
        self.assertEqual(res['result'], '{}')
        # 多行美化的 JSON 也认
        res, err = selfiter.parse_cli_output(json.dumps(dict(type='result', subtype='success', is_error=False, result='x'),
                                                        indent=2), '', 0)
        self.assertIsNone(err)
        # 完整流程：假 claude 带警告行 → ok
        self.seed()
        self.cli(None, 'self-iterate', 'run')
        r = self.runs()[0]
        self.assertEqual(r['status'], 'ok', r['error'])
        self.assertIn('unrecognized_model', (Path(r['archive']) / 'output.txt').read_text())
        # 报告没有围栏也能解析
        self.set_result(REPORT, fenced=False)
        self.cli(None, 'self-iterate', 'run', '--force')
        self.assertEqual(self.runs()[-1]['status'], 'ok')

    def test_ac8_failures_recorded_no_retry(self):
        self.seed()
        self.baseline_yesterday()
        cases = [('report-not-json', dict(), '报告不是合法 JSON'),
                 ('is-error', dict(FAKE_SI_ERROR='1'), 'error_max_budget_usd'),
                 ('exit-1-no-json', dict(FAKE_SI_CODE='1'), '退出码 1'),
                 ('timeout', dict(FAKE_SI_SLEEP='10'), '超时')]
        for name, env, why in cases:
            with self.subTest(case=name):
                self.conn.execute('DELETE FROM self_iterate_runs')
                self.conn.execute('DELETE FROM messages')
                self.conn.commit()
                for k in ('FAKE_SI_ERROR', 'FAKE_SI_CODE', 'FAKE_SI_SLEEP'):
                    os.environ.pop(k, None)
                self.setenv(**env)
                (self.si / 'raw').unlink(missing_ok=True)
                self.set_result('这不是 JSON', fenced=False)
                if name == 'exit-1-no-json':
                    (self.si / 'raw').write_text('Error: something broke\n')
                studio.CONFIG_OVERRIDES['self_iterate_timeout_minutes'] = 0.02 if name == 'timeout' else 15
                t0 = time.time()
                self.tick()
                self.assertLess(time.time() - t0, 8)
                r = self.runs()
                self.assertEqual(len(r), 1)
                self.assertEqual(r[0]['status'], 'failed')
                self.assertIn(why, r[0]['error'])
                self.assertTrue((Path(r[0]['archive']) / 'output.txt').exists())
                n = studio.rows(self.conn, 'SELECT * FROM messages WHERE kind="notice" AND channel="assistant" AND target="web" '
                                           'AND text LIKE "%自迭代%失败%"')
                self.assertEqual(len(n), 1)
                self.tick()                                            # 当天不自动重试
                self.assertEqual(len(self.runs()), 1)
        # 超预算的那次也记了用量
        self.assertTrue(studio.rows(self.conn, 'SELECT * FROM usage WHERE role="self-iterate"'))


class TestReport(SelfIterBase):
    def test_ac9_full_flow_store_and_adopt(self):
        self.seed()
        out = self.cli(None, 'self-iterate', 'run')
        r = self.runs()[0]
        self.assertEqual(r['status'], 'ok', r['error'])
        items = studio.rows(self.conn, 'SELECT * FROM self_iterate_items WHERE run_id=? ORDER BY id', r['id'])
        self.assertEqual([(x['section'], x['area']) for x in items],
                         [('suggestion', 'prompt'), ('suggestion', 'other'), ('memory', 'memory'), ('workflow', 'workflow')])
        self.assertTrue(all(x['status'] == '待定' for x in items))
        self.assertEqual(items[0]['change'], '加一句：请示前先读 .mashu/README.md')
        self.assertEqual(json.loads(r['report'])['sessions'][0]['effect'], '好')
        arch = Path(r['archive'])
        for name in ('input.md', 'output.txt', 'report.json', 'report.md'):
            self.assertTrue((arch / name).exists(), name)
        self.assertIn(f'#{items[0]["id"]}', (arch / 'report.md').read_text())
        u = studio.rows(self.conn, 'SELECT * FROM usage WHERE role="self-iterate"')
        self.assertEqual(len(u), 1)
        self.assertEqual((u[0]['tokens_in'], u[0]['tokens_out'], u[0]['cost'], u[0]['model']), (1000, 200, 0.0123, 'claude-sonnet-5-5'))
        self.assertEqual((r['tokens_in'], r['cache_read'], r['cache_write']), (1000, 30, 40))
        self.assertTrue(studio.rows(self.conn, 'SELECT * FROM messages WHERE target="web" AND text LIKE "%自迭代报告%好了%"'))
        self.assertIn(f'#{items[0]["id"]}', out)
        show = self.cli(None, 'self-iterate', 'show')
        self.assertIn('请示前先查项目说明', show)
        self.assertIn('整体顺利', show)
        self.assertIn('请示前先查项目说明', self.cli(None, 'self-iterate', 'show', studio.today()))
        # 采纳 / 不采纳 / 撤销
        boss = self.assistant_cam()
        self.cli(boss, 'self-iterate', 'adopt', str(items[0]['id']), str(items[2]['id']), '--note', '已改 crew.md', '--commit', head_sha())
        x = studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE id=?', items[0]['id'])
        self.assertEqual((x['status'], x['note'], x['decided_by']), ('采纳', '已改 crew.md', '麻薯（主脑）'))
        self.cli(None, 'self-iterate', 'reject', f'#{items[1]["id"]}', '--note', '没依据')
        self.assertEqual(studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE id=?', items[1]['id'])['decided_by'], '用户')
        self.cli(None, 'self-iterate', 'reset', str(items[2]['id']))
        self.assertEqual(studio.one(self.conn, 'SELECT status FROM self_iterate_items WHERE id=?', items[2]['id'])['status'], '待定')
        acts = [a['action'] for a in studio.rows(self.conn, 'SELECT action FROM audit WHERE action LIKE "self-iterate-%" ORDER BY id')]
        self.assertEqual(acts, ['self-iterate-adopt', 'self-iterate-adopt', 'self-iterate-reject', 'self-iterate-reset'])
        lst = self.cli(None, 'self-iterate', 'list', '--status', '待定')
        self.assertIn(f'#{items[2]["id"]}', lst)
        self.assertNotIn(f'#{items[0]["id"]} ', lst)
        with self.assertRaises(SystemExit):
            self.cli(None, 'self-iterate', 'adopt', '99999')

    def test_ac10_adopt_permission(self):
        f, key, crew = self.seed()
        self.cli(None, 'self-iterate', 'run')
        iid = studio.one(self.conn, 'SELECT id FROM self_iterate_items WHERE status="待定" LIMIT 1')['id']
        prod = studio.create_camera(self.conn, 'producer', 'builda', None, 'x')
        for c in (self.cam(crew['id']), prod):
            with self.subTest(role=c['role']):
                with self.assertRaises(SystemExit) as cm:
                    self.cli(c, 'self-iterate', 'adopt', str(iid))
                self.assertIn('只有主脑', str(cm.exception))
        self.assertEqual(studio.one(self.conn, 'SELECT status FROM self_iterate_items WHERE id=?', iid)['status'], '待定')
        self.cli(self.assistant_cam(), 'self-iterate', 'adopt', str(iid), '--commit', head_sha())
        self.assertEqual(studio.one(self.conn, 'SELECT status FROM self_iterate_items WHERE id=?', iid)['status'], '采纳')

    def test_ac11_api_data(self):
        self.assertEqual(selfiter.api_data(self.conn, '')['runs'], [])
        self.seed()
        self.cli(None, 'self-iterate', 'run')
        d = selfiter.api_data(self.conn, '')
        self.assertEqual(d['day'], studio.today())
        self.assertEqual([x['day'] for x in d['days']], [studio.today()])
        self.assertEqual(len(d['runs']), 1)
        self.assertNotIn('report', d['runs'][0])
        self.assertEqual(d['report']['summary'], REPORT['summary'])
        self.assertEqual(len(d['items']), 4)
        self.assertEqual(d['pending'], 4)          # seed 里的往期条目是“采纳”，不算
        self.assertEqual(studio.status_data(self.conn)['self_iterate_pending'], d['pending'])
        self.assertEqual(selfiter.api_data(self.conn, '2000-01-01')['runs'], [])

    def test_ac12_digest_line(self):
        self.assertNotIn('自迭代', studio.digest_text(self.conn, time.time() - 3600))
        self.seed()
        self.cli(None, 'self-iterate', 'run')
        self.assertIn('自迭代：4 条待定', studio.digest_text(self.conn, time.time() - 3600))


# ---------- 原 test_selfiter_v2.py ----------
DAY = 86400


def iso_at(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


class V2Base(SelfIterBase):
    def item(self, title='往期建议', status='采纳', decided=None, signal=None, section='suggestion', day=None):
        selfiter.ensure_tables(self.conn)
        decided = decided if decided is not None else time.time() - 2 * DAY
        cur = self.conn.execute('INSERT INTO self_iterate_items(run_id, day, section, area, target, title, evidence, change, '
                                'priority, status, decided_at, signal) VALUES(0,?,?,?,?,?,?,?,?,?,?,?)',
                                (day or studio.today(), section, 'harness', 'mashu/studio.py', title, '依据', '改法', '中', status,
                                 iso_at(decided) if decided else '', json.dumps(signal, ensure_ascii=False) if signal else ''))
        self.conn.commit()
        return cur.lastrowid

    def event(self, kind, ts, level='info', **detail):
        self.conn.executescript(studio.EVENTS_SCHEMA)
        self.conn.execute('INSERT INTO events(ts, kind, level, detail) VALUES(?,?,?,?)',
                          (ts, kind, level, json.dumps(detail, ensure_ascii=False)))
        self.conn.commit()

    def audit_at(self, ts, action, actor='executive', detail='入口=web 会话=external a1 -> a1：网页按钮重启服务'):
        self.conn.execute('INSERT INTO audit(ts, actor, action, detail) VALUES(?,?,?,?)', (iso_at(ts), actor, action, detail))
        self.conn.commit()


class TestSignal(V2Base):
    def test_parse_shorthand_json_none_and_reject_writes(self):
        p = selfiter.parse_signal
        self.assertEqual(p('event:launch-fail | 降到 0'), dict(kind='event', query='launch-fail', expect='降到0'))
        self.assertEqual(p('audit:restart-server@executive|下降'), dict(kind='audit', query='restart-server@executive', expect='下降'))
        self.assertEqual(p('msg:打回了结单请求')['expect'], '下降')                     # 没写趋势默认「下降」
        self.assertEqual(p('{"kind": "event", "query": "error@tick", "expect": "不再出现"}')['expect'], '不再出现')
        self.assertEqual(p({'kind': 'sql', 'query': "SELECT ts FROM events WHERE kind='a' || 'b';"})['query'],
                         "SELECT ts FROM events WHERE kind='a' || 'b'")            # SQL 里的 || 不当成趋势分隔
        self.assertEqual(p('无')['kind'], 'none')
        self.assertIsNone(p(''))
        for bad in ('restart-server', 'foo:bar', 'sql:DELETE FROM events', 'sql:SELECT 1; DROP TABLE events', {'kind': 'event'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                p(bad)

    def test_sql_signal_runs_read_only(self):
        sig = selfiter.parse_signal("sql:WITH x AS (SELECT 1) SELECT ts FROM events")
        self.assertEqual(selfiter.signal_times(self.conn, sig), [])
        with self.assertRaises(ValueError):
            selfiter.signal_times(self.conn, selfiter.parse_signal('sql:SELECT ts FROM no_such_table'))

    def test_evaluate_before_after_and_verdicts(self):
        now = time.time()
        decided = now - 2 * DAY
        for t in (decided - 3 * DAY, decided - 1.5 * DAY, decided - DAY, decided - 0.5 * DAY,
                  decided + 0.1 * DAY, decided + 0.2 * DAY, decided + 0.3 * DAY,
                  decided + 0.4 * DAY, decided + 0.5 * DAY, decided + 0.6 * DAY):
            self.conn.execute('INSERT INTO cameras(started_at) VALUES(?)', (t,))
        for k in range(6):                                       # 采纳前 3 天 6 次（2/天）
            self.event('launch-fail', decided - (k + 1) * 0.4 * DAY, level='warn')
        self.event('launch-fail', decided + 0.5 * DAY, level='warn')   # 采纳后 2 天 1 次（0.5/天）
        ev = selfiter.evaluate_signal(self.conn, selfiter.parse_signal('event:launch-fail/warn | 下降'), decided, now, before_days=3)
        self.assertEqual((ev['before'], ev['after'], ev['verdict']), (6, 1, '生效'))
        self.assertEqual((ev['rate_before'], ev['rate_after']), (2.0, 0.5))
        self.assertEqual(sum(a + b for a, b in ev['daily'].values()), 7)
        ev = selfiter.evaluate_signal(self.conn, selfiter.parse_signal('event:launch-fail | 降到0'), decided, now, before_days=3)
        self.assertEqual(ev['verdict'], '待观察')                 # 期望降到 0，之后出现 1 次：先只记观察（#55，≥2 次才判复发）
        self.event('launch-fail', decided + 1.0 * DAY, level='warn')
        ev = selfiter.evaluate_signal(self.conn, selfiter.parse_signal('event:launch-fail | 降到0'), decided, now, before_days=3)
        self.assertEqual(ev['verdict'], '待观察')               # 故障率下降，尚未归零
        self.conn.execute('DELETE FROM events WHERE ts=(SELECT MAX(ts) FROM events)')
        ev = selfiter.evaluate_signal(self.conn, selfiter.parse_signal('event:launch-fail | 降到0'), now - 2 * 3600, now)
        self.assertEqual(ev['verdict'], '待观察')                 # 落实不到半天
        ev = selfiter.evaluate_signal(self.conn, selfiter.parse_signal('event:launch-fail/error | 降到0'), decided, now)
        self.assertEqual(ev['verdict'], '看不出')                 # 前后都没有
        for k in range(-3, 2):                                   # 每天 1 次，采纳前后一样多
            self.event('steady', decided + (k + 0.5) * DAY)
        ev = selfiter.evaluate_signal(self.conn, selfiter.parse_signal('event:steady | 下降'), decided, now, before_days=3)
        self.assertEqual((ev['before'], ev['after'], ev['verdict']), (3, 2, '未见效'))

    def test_effects_flag_recurrence_including_cover_and_auto_item_once(self):
        now = time.time()
        decided = now - 2 * DAY
        for t in (decided - 0.5 * DAY, decided - 1.5 * DAY, decided + 0.3 * DAY, decided + 0.6 * DAY):   # 之后出现 2 次才判复发（#55）
            self.audit_at(t, 'restart-server')
        ok_id = self.item('拦住验证码', status='采纳', decided=decided, signal=dict(kind='audit', query='cut', expect='降到0'))
        bad_id = self.item('用户反复点重启', status='已覆盖', decided=decided,
                           signal=dict(kind='audit', query='restart-server@executive', expect='降到0'))
        none_id = self.item('没写信号的', status='采纳', decided=decided)
        effs = selfiter.effects(self.conn, now)
        self.assertEqual([e['id'] for e in effs][0], bad_id)       # 复发排最前
        by = {e['id']: e for e in effs}
        self.assertEqual(by[bad_id]['verdict'], '复发')
        self.assertEqual(by[ok_id]['verdict'], '看不出')
        self.assertEqual(by[none_id]['verdict'], '无信号')
        text = selfiter.sec_effects(self.conn, effs)
        self.assertIn('## 上次采纳的效果', text)
        self.assertIn(f'#{bad_id} [已覆盖]', text)
        self.assertIn('当时判「已覆盖」', text)
        self.assertIn(f'没写信号、看不出效果：#{none_id}', text)
        rid = selfiter.claim_run(self.conn, 'manual')
        run = selfiter.run_row(self.conn, rid)
        made = selfiter.recurrence_items(self.conn, run, effs)
        self.assertEqual(made, [bad_id])                       # #55：并回原条目，不新建「复发：」条目
        x = studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE id=?', bad_id)
        self.assertTrue(x['title'].startswith('复发 ×1 '))
        self.assertEqual((x['priority'], x['status'], x['recur_count']), ('高', '待定', 1))
        self.assertIn('复发 ×1', x['evidence'])
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM self_iterate_items WHERE title LIKE "复发：%"')['n'], 0)
        self.assertEqual(selfiter.recurrence_items(self.conn, run, effs), [])     # 同一次验效只并一次

    def test_effects_pending_feature_and_no_user_activity(self):
        """改法并进还没做完的功能 → 待落实；做完后从完工时刻开始计数。信号靠用户行为、采纳后用户没活动 → 看不出。"""
        now = time.time()
        decided = now - 2 * DAY
        if not studio.one(self.conn, "SELECT id FROM films WHERE id='builda'"):
            studio.greenlight(self.conn, self.make_repo('builda'), 'builda', 'Builda')
        f, key, _ = studio.pitch(self.conn, 'builda', 'later-fix', '以后再做')
        num = studio.one(self.conn, 'SELECT num FROM sequences WHERE film_id=? AND key=?', 'builda', key)['num']
        sig = dict(kind='audit', query='archive@executive', expect='下降')
        iid = self.item('自动归档', decided=decided, signal=sig)
        self.conn.execute('UPDATE self_iterate_items SET note=? WHERE id=?', (f'并进麻薯 #{num}（等开工）', iid))
        self.conn.commit()
        for t in (decided - 0.5 * DAY, decided - 1.5 * DAY, decided - 1.8 * DAY):
            self.audit_at(t, 'archive')
        with mock.patch.dict(selfiter._FEAT_FILM, {'麻薯': 'builda'}):
            by = {e['id']: e for e in selfiter.effects(self.conn, now)}
            self.assertEqual(by[iid]['verdict'], '待落实')
            self.assertIn('还没做完', selfiter.effect_line(by[iid]))
            data = studio.seq_state(f, key)
            for st in data['stages']:
                st.update(status='已完成', updated_at=iso_at(now - DAY))
            studio.save_state(f, key, data)
            by = {e['id']: e for e in selfiter.effects(self.conn, now)}
            self.assertEqual(by[iid]['verdict'], '看不出')             # 完工后用户没活动，0 次说明不了
            self.audit_at(now - 0.5 * DAY, 'answer')                 # 用户有别的操作、归档 0 次 → 生效
            by = {e['id']: e for e in selfiter.effects(self.conn, now)}
            self.assertEqual(by[iid]['verdict'], '生效')

    def test_adopt_requires_signal_and_signal_action(self):
        boss = self.assistant_cam()
        iid = self.item('待定的建议', status='待定', decided=0)
        with self.assertRaises(SystemExit) as cm:
            self.cli(boss, 'self-iterate', 'adopt', str(iid))
        self.assertIn('--signal', str(cm.exception))
        with self.assertRaises(SystemExit) as cm:
            self.cli(boss, 'self-iterate', 'adopt', str(iid), '--signal', 'sql:SELECT ts FROM nope')
        self.assertIn('查不了', str(cm.exception))
        self.assertEqual(studio.one(self.conn, 'SELECT status FROM self_iterate_items WHERE id=?', iid)['status'], '待定')
        with self.assertRaises(SystemExit) as cm:                           # 采纳必须挂功能号或提交号（#55）
            self.cli(boss, 'self-iterate', 'adopt', str(iid), '--signal', 'audit:restart-server@executive | 下降', '--note', '改了')
        self.assertIn('功能号或提交号', str(cm.exception))
        out = self.cli(boss, 'self-iterate', 'adopt', str(iid), '--signal', 'audit:restart-server@executive | 下降', '--note', '改了',
                       '--commit', head_sha())
        self.assertIn('信号', out)
        x = studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE id=?', iid)
        self.assertEqual(x['status'], '采纳')
        self.assertEqual(json.loads(x['signal'])['query'], 'restart-server@executive')
        self.cli(boss, 'self-iterate', 'signal', str(iid), '--signal', 'event:launch-fail | 降到0')
        x = studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE id=?', iid)
        self.assertEqual((x['status'], json.loads(x['signal'])['kind']), ('采纳', 'event'))
        mem = self.item('记忆候选', status='待定', decided=0, section='memory')
        self.cli(boss, 'self-iterate', 'adopt', str(mem))                       # 记忆 / 工作流候选不要求信号
        cov = self.item('判已覆盖', status='待定', decided=0)
        self.cli(boss, 'self-iterate', 'cover', str(cov), '--signal', '无', '--note', 'BILLING_RE 覆盖',
                 '--guard-note', '人工看一周内有没有再出现')
        self.assertEqual(json.loads(studio.one(self.conn, 'SELECT signal FROM self_iterate_items WHERE id=?', cov)['signal'])['kind'],
                         'none')
        self.assertIn(f'#{iid}', self.cli(None, 'self-iterate', 'effects'))

    def test_report_signal_parsed_and_stored(self):
        self.seed()
        rep = dict(REPORT, suggestions=[dict(REPORT['suggestions'][0], signal='event:launch-fail | 降到0'),
                                        dict(REPORT['suggestions'][1], title='复发：#9 某问题', priority='低',
                                             signal={'kind': 'bogus'})])
        self.set_result(rep)
        self.cli(None, 'self-iterate', 'run')
        r = self.runs()[0]
        self.assertEqual(r['status'], 'ok', r['error'])
        items = studio.rows(self.conn, 'SELECT * FROM self_iterate_items WHERE run_id=? ORDER BY id', r['id'])
        self.assertEqual(json.loads(items[0]['signal'])['query'], 'launch-fail')
        self.assertEqual(items[1]['signal'], '')                                 # 不合法的信号丢掉，不报错
        self.assertEqual(items[1]['priority'], '高')                             # 「复发：」强制高优先级
        self.assertEqual(items[0]['source'], '日报')
        self.assertIn('effects', json.loads(r['report']))
        self.assertIn('生效信号：event:launch-fail | 降到0', (Path(r['archive']) / 'report.md').read_text())
        self.assertIn('signal', (studio.PROMPTS / 'self-iterate.md').read_text())


class TestIncident(V2Base):
    def scan(self, now=None):
        self.conn.execute('DELETE FROM meta WHERE k="self_iterate_incident_scan"')
        self.conn.commit()
        return selfiter.scan_incidents(self.conn, now)

    def incidents(self):
        selfiter.ensure_tables(self.conn)
        return studio.rows(self.conn, 'SELECT * FROM self_iterate_incidents ORDER BY id')

    def test_triggers_and_dedupe(self):
        now = time.time()
        for k in range(4):
            self.event('error', now - 600 + k, level='error', where='tick.launch', err='boom')
        self.event('error', now - 590, level='error', where='other', err='x')     # 打断连续
        self.event('error', now - 580, level='error', where='tick.launch', err='boom')
        self.assertEqual(self.scan(now), 0)                                      # 不连续，不算
        for k in range(5):
            self.event('error', now - 500 + k, level='error', where='tick.launch', err='boom')
        self.assertEqual(self.scan(now), 1)
        self.assertEqual(self.incidents()[0]['key'], 'error:tick.launch')
        self.assertEqual(self.scan(now), 0)                                      # 6 小时内同一触发只记一次
        for k in range(3):
            self.audit_at(now - 1200 + k * 60, 'restart-server')
        self.event('release-fail', now - 100, level='warn', code='check_failed', err='检查没过')
        self.event('release-fail', now - 90, level='warn', code='health_failed', err='线上自检失败')
        self.audit_at(now - 50, 'release-rollback', actor='assistant', detail='b2 -> b1')
        self.assertEqual(self.scan(now), 3)
        keys = [x['key'] for x in self.incidents()]
        self.assertEqual(keys, ['error:tick.launch', 'release-fail', 'release-rollback', 'restart-clicks'])
        self.assertEqual(self.scan(now + 7 * 3600), 0)                           # 都已滑出 1 小时窗口
        self.assertTrue(selfiter.ts_of('2026-11-27T15:02:21-05:00'))

    def test_daily_cap(self):
        studio.CONFIG_OVERRIDES['self_iterate_incident_max_per_day'] = 1
        now = time.time()
        for k in range(3):
            self.audit_at(now - 300 + k, 'restart-server')
        self.event('release-fail', now - 100, level='warn', code='health_failed', err='x')
        self.scan(now)
        self.assertEqual(sorted(x['status'] for x in self.incidents()), ['capped', 'pending'])

    def test_decide_with_incident_word_logs_event(self):
        boss = self.assistant_cam()
        self.cli(boss, 'decide', '重启服务读到空库的事故：已回滚')
        self.cli(boss, 'decide', '普通决定')
        evs = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="incident-declared"')
        self.assertEqual(len(evs), 1)
        self.scan()
        self.assertEqual(self.incidents(), [])

    def test_incident_run_flow(self):
        self.seed()
        now = time.time()
        for k in range(3):
            self.audit_at(now - 300 + k, 'restart-server')
        self.set_result(dict(summary='用户反复点重启，是子脑提示词让用户点的。', sessions=[],
                             suggestions=[dict(area='prompt', target='mashu/prompts/producer.md', title='别让用户点重启',
                                               evidence='审计 3 次', change='删掉那句', priority='高',
                                               signal='audit:restart-server@executive | 下降')]))
        studio.CONFIG_OVERRIDES['self_iterate_time'] = '23:59'                    # 日报不到点
        studio.meta_set(self.conn, 'self_iterate_since', time.time())
        t = selfiter.maybe_run(self.conn)
        self.assertIsNotNone(t)
        self.join_threads()
        inc = self.incidents()[0]
        self.assertEqual((inc['key'], inc['status']), ('restart-clicks', 'done'))
        run = selfiter.run_row(self.conn, inc['run_id'])
        self.assertEqual((run['trigger'], run['status']), ('incident', 'ok'))
        stdin = (self.si / 'stdin').read_text()
        self.assertIn('事故小复盘素材', stdin)
        self.assertIn('用户 1 小时内点了 3 次重启', stdin)
        items = studio.rows(self.conn, 'SELECT * FROM self_iterate_items WHERE run_id=?', run['id'])
        self.assertEqual([(x['source'], x['title']) for x in items], [('事故', '别让用户点重启')])
        rep = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="assistant" AND kind="report" AND text LIKE "%事故小复盘%"')
        self.assertEqual(len(rep), 1)
        self.assertIn('别让用户点重启', rep[0]['text'])
        self.assertIn('事故复盘 1 次', selfiter.digest_line(self.conn))
        d = selfiter.api_data(self.conn, '')
        self.assertIsNone(d['run_id'])                                           # 事故复盘不顶替日报
        self.assertEqual(d['incidents'][0]['items'][0]['signal_text'], 'audit:restart-server@executive | 下降')
        self.assertIn('事故小复盘', selfiter.show_text(self.conn))
        self.assertTrue(selfiter.claim_run(self.conn, 'manual'))                 # 当天日报照样能跑

    def test_incident_failure_marks_failed(self):
        self.seed()
        selfiter.ensure_tables(self.conn)
        self.conn.execute('INSERT INTO self_iterate_incidents(key, kind, title, detail, ts) VALUES("x","error","报错","d",?)',
                          (time.time(),))
        self.conn.commit()
        self.setenv(FAKE_SI_ERROR='1')
        t = selfiter.run_pending_incident(self.conn)
        t.join(30)
        self.assertEqual(self.incidents()[0]['status'], 'failed')
        self.assertTrue(studio.rows(self.conn, 'SELECT * FROM messages WHERE text LIKE "事故小复盘%失败%"'))


class TestMaterialV2(V2Base):
    def test_assemble_priority_order_and_note(self):
        parts = [(0, '# 头', 100), (5, '## 低 会话明细\n' + 'x' * 3000, 5000), (1, '## 用户操作\n' + 'u' * 500, 1000),
                 (2, '## 事故\n' + 'e' * 2000, 3000), (6, '## 文件索引\n' + 'f' * 800, 1000)]
        text = selfiter.assemble(parts, 4000)
        self.assertLessEqual(len(text), 4000)
        self.assertIn('u' * 500, text)
        self.assertIn('e' * 2000, text)
        self.assertLess(text.index('## 低 会话明细'), text.index('## 用户操作'))    # 输出保持原顺序
        self.assertIn('截断「低 会话明细」', text)
        self.assertIn('省略「文件索引」', text)
        self.assertNotIn('f' * 800, text)

    def test_material_has_new_sections_and_docs_only_aggregates(self):
        f, key, cam = self.seed()
        text, _ = selfiter.collect_material(self.conn)
        for kw in ('## 用户操作', '## 上次采纳的效果', '## 用量异常', '## 事故复盘', '## docs 使用统计', '### 异常会话'):
            self.assertIn(kw, text)
        self.assertNotIn('无 docs 工具记录', text)                               # 不再逐会话列
        self.assertLess(text.index('## 用户操作'), text.index('## 1 会话'))

    def test_docs_anomaly_needs_code_edit(self):
        line = json.dumps
        tr = self.tmp / 't.jsonl'
        tr.write_text('\n'.join(line(dict(type='assistant', cwd=str(self.tmp), message=dict(content=[
            dict(type='tool_use', name='Edit', input=dict(file_path=str(self.tmp / 'a.py'))),
            dict(type='tool_use', name='Write', input=dict(file_path=str(self.tmp / 'docs' / 'x.md')))]))) for _ in range(2)))
        seen = selfiter.claude_docs_usage(tr, self.tmp)
        self.assertEqual(seen.get('code_edits'), 2)

    def test_usage_anomaly(self):
        f, key, cam = self.seed()
        # #83：用量异常只读结构化 state['budget']，不从 plan.md 猜数字
        st = studio.seq_state(f, key)
        st['budget'] = {'total': 1_000_000}          # 单会话预算已取消（12-02），只看合计
        studio.save_state(f, key, st)
        now = time.time()
        for i in range(6):
            cur = self.conn.execute('INSERT INTO cameras(role, name, state, film_id, started_at, last_active, tokens_in, cache_read) '
                                    'VALUES("crew", ?, "ended", "builda", ?, ?, 1000, ?)', (f'n{i}', now - 100, now - 50, 0))
        self.conn.execute('UPDATE cameras SET cache_read=5000000 WHERE id=?', (cam['id'],))
        for d, t in ((3, 1e7), (2, 1e7), (1, 1e7)):
            self.conn.execute('INSERT INTO usage(day, film_id, tokens_in) VALUES(?,?,?)',
                              ((datetime.date.today() - datetime.timedelta(days=d)).isoformat(), 'builda', t))
        self.conn.execute('INSERT INTO usage(day, film_id, tokens_in) VALUES(?,?,?)', (studio.today(), 'builda', 5e7))
        self.conn.commit()
        text = selfiter.sec_usage_anomaly(self.conn, now - DAY)
        self.assertIn(f'#{cam["id"]}「{cam["name"]}」', text)
        self.assertIn('超过 5 倍的 1 个', text)
        self.assertNotIn('预算', text)                                          # 12-02 用户定：用量报告不再对照预算
        self.assertIn('5.0 倍', text)                                            # 今天 5000 万 vs 前 3 天均 1000 万

    def test_user_ops_counts_and_cues(self):
        f, key, cam = self.seed()
        now = time.time()
        day_start = time.mktime(datetime.date.today().timetuple())
        base = max(now - 3600, day_start + 1)
        for k in range(11):
            self.audit_at(min(base + k, now), 'restart-server')
        self.audit_at(min(max(now - 60, day_start + 1), now), 'sign', detail='#1 kickoff：批准开工')
        studio.post(self.conn, 'producer', 'builda', 'reply', '做完了，请点右上角「重启服务」生效')
        rep = studio.create_report(self.conn, 'ask', cam, 'builda', key, '推不推？', summary='推送', options=['推', '不推'])
        rid = rep['id'] if isinstance(rep, dict) else rep
        self.conn.execute('UPDATE reports SET status="answered", answered_by="executive", answer="推", closed_at=?, meta=? WHERE id=?',
                          (now, json.dumps(dict(recommend='推')), rid))
        self.conn.commit()
        text = selfiter.sec_user_ops(self.conn, now - DAY, iso_at(now - DAY))
        self.assertIn('重启服务 11', text)
        self.assertIn('重启服务 11 次（全天计数）', text)
        self.assertIn('请点右上角「重启服务」', text)
        self.assertIn('点了推荐 1 张（100%）', text)
        self.assertIn('聊天 1 条', text)


class TestRestartAuto(unittest.TestCase):
    """网页按钮：落后已提交代码 → 不跑单测直接切换并重启（只拦语法错误，拦下记 release-fail）；不落后 → 只重启。"""

    def test_auto_release_or_same(self):
        from test_stable_runtime import StableRuntimeBase, _commit_all

        class T(StableRuntimeBase):
            def runTest(inner):
                restarts = []
                studio.release_runtime(inner.conn, actor='executive', restart=False)
                res = studio.restart_auto(inner.conn, actor='executive', reason='x', same=False, restart_fn=lambda: restarts.append(1))
                inner.assertEqual((res['mode'], res['ahead_before']), ('same', 0))
                (inner.repo / '.mashu' / 'check.sh').write_text('#!/usr/bin/env bash\necho boom >&2\nexit 1\n')
                failing = _commit_all(inner.repo, 'check fails')
                res = studio.restart_auto(inner.conn, actor='executive', restart_fn=lambda: restarts.append(2))
                inner.assertEqual((res['mode'], res['sha'], res['check_skipped']), ('release', failing, True))   # 重启不跑单测
                broken = inner.repo / 'mashu' / 'zz_broken.py'
                broken.write_text('def oops(:\n')
                bad = _commit_all(inner.repo, 'syntax error')
                with inner.assertRaises(studio.MashuError) as cm:
                    studio.restart_auto(inner.conn, actor='executive', restart_fn=lambda: restarts.append(3))
                inner.assertEqual(cm.exception.code, 'check_failed')
                inner.assertNotEqual(studio.runtime_info()['sha'], bad)            # 语法错不切换
                ev = studio.rows(inner.conn, 'SELECT * FROM events WHERE kind="release-fail"')
                inner.assertEqual(json.loads(ev[0]['detail'])['code'], 'check_failed')
                broken.unlink()
                good = _commit_all(inner.repo, 'good')
                res = studio.restart_auto(inner.conn, actor='executive', restart_fn=lambda: restarts.append(4))
                inner.assertEqual((res['mode'], res['sha'], res['ahead_before']), ('release', good, 2))
                inner.assertEqual(restarts, [1, 2, 4])
                with inner.assertRaises(studio.MashuError):                          # mashu release 照旧跑检查
                    (inner.repo / '.mashu' / 'check.sh').write_text('#!/usr/bin/env bash\nexit 1\n')
                    studio.release_runtime(inner.conn, actor='executive', sha=_commit_all(inner.repo, 'dev'), restart=False)
                inner.assertIn('restartServer({ same: true })', (Path(studio.__file__).parent.parent / 'web' / 'app.js').read_text())

        r = unittest.TestResult()
        T().run(r)
        self.assertEqual(r.errors + r.failures, [], [x[1] for x in r.errors + r.failures])


if __name__ == '__main__':
    unittest.main()
