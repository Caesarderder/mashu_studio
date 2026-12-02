"""自迭代 12-01 调度器闭环（#29）：#98 预算实时拦截、#104 英文回复拦截、#105 依赖等待与轮询拦截、
#100 阻塞卡超 6 小时事件与聚合提示、#102 用户归档后自动归档回去、#103 停顿提示。"""
import argparse
import contextlib
import inspect
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
import selfiter  # noqa: E402
from test_budget_stale_archive import _git_init, _git_commit  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-29-')
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _git_commit(self.repo, 'README.md', '# proj\n', 'init')
        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.base / 'state'
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio._GIT_REPOS_CACHE.clear()
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._GIT_DISK['loaded'] = False
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=80_000_000, default_feature_budget=0,
                                       user_ask_remind_minutes=120, auto_archive_hours=24, strict_checks=False)
        self.conn = studio.db()
        selfiter.ensure_tables(self.conn)
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        self.tmp.cleanup()

    def feature(self, slug, **kw):
        f, key, crew = studio.pitch(self.conn, 'demo', slug, f'{slug} 需求', **kw)
        return f, key, crew

    def set_cam(self, cid, **cols):
        sets = ', '.join(f'{k}=?' for k in cols)
        self.conn.execute(f'UPDATE cameras SET {sets} WHERE id=?', (*cols.values(), cid))
        self.conn.commit()
        return studio.camera(self.conn, cid)

    def pretool(self, cam, tool, ti):
        """以执行者身份跑 PreToolUse，返回被拒绝时的输出（放行为空串）。"""
        os.environ['MASHU_SESSION'] = str(cam['id'])
        studio._HOOK.update(agy=False, fmt='claude', denied=False)
        buf = io.StringIO()
        with mock.patch.object(studio, 'db', return_value=self.conn), contextlib.redirect_stdout(buf):
            studio._pretool(tool, ti)
        return buf.getvalue()


class TestSessionBudget(Base):
    """#98：60 秒刷新、未变 transcript 不重读；80% 提醒；100% 拦截；追加预算要理由；历史中位数提示。"""

    def test_refresh_default_is_60s_and_unchanged_transcript_not_reread(self):
        self.assertEqual(inspect.signature(studio.refresh_running_usage).parameters['every'].default, 60)
        _, key, crew = self.feature('usage')
        cam = self.set_cam(crew['id'], state='running', claude_sid='sid1', started_at=time.time() - 1000, last_stop=0)
        tr = self.base / 'sid1.jsonl'
        tr.write_text('{}\n')
        studio._USAGE_AT.clear()
        studio._USAGE_FILE_SIG.clear()
        calls = []
        with mock.patch.object(studio, 'CLAUDE_PROJECTS', self.base), \
                mock.patch.object(studio, 'camera_cwd', return_value='x'), \
                mock.patch.object(studio.re, 'sub', side_effect=lambda a, b, c: ''), \
                mock.patch.object(studio, 'read_transcript', side_effect=lambda p: calls.append(p) or []), \
                mock.patch.object(studio, 'record_usage'):
            studio.refresh_running_usage(self.conn)
            self.assertEqual(len(calls), 1)
            studio._USAGE_AT.clear()
            studio.refresh_running_usage(self.conn)       # 文件没变：跳过
            self.assertEqual(len(calls), 1)
            tr.write_text('{}\n{}\n')
            studio._USAGE_AT.clear()
            studio.refresh_running_usage(self.conn)       # 变了：重读
            self.assertEqual(len(calls), 2)
        self.assertEqual(cam['id'], crew['id'])

    def _crew_at(self, ratio, slug='budget'):
        _, key, crew = self.feature(slug, budget=100_000_000, session_budget=10_000_000)
        cam = self.set_cam(crew['id'], state='running', pane='%9', tokens_in=int(10_000_000 * ratio))
        return key, cam

    def test_80_percent_reminder_once_and_100_percent_stop(self):
        key, cam = self._crew_at(0.85)
        studio.budget_guard(self.conn)
        studio.budget_guard(self.conn)
        n = studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE instr(text, "预算的 80%") > 0 AND kind="notice"')['n']
        self.assertEqual(n, 1)
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM events WHERE kind="budget-sess-80"')['n'], 1)
        self.assertFalse(studio.meta_get(self.conn, f'budget_sess_stop:{cam["id"]}'))
        self.assertEqual(self.pretool(cam, 'Bash', {'command': 'ls'}), '')          # 80% 不拦

        cam = self.set_cam(cam['id'], tokens_in=10_500_000)
        studio.budget_guard(self.conn)
        self.assertTrue(studio.meta_get(self.conn, f'budget_sess_stop:{cam["id"]}'))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM events WHERE kind="budget-sess-stop"')['n'], 1)
        # 继续开新工具回合：拦
        for tool, ti in (('Bash', {'command': 'ls -la'}), ('Edit', {'file_path': 'a.py'}), ('Read', {'file_path': 'a.py'}),
                         ('Bash', {'command': 'python3 build.py && mashu finish --reason x; rm -rf x'})):
            self.assertIn('单会话预算', self.pretool(cam, tool, ti), (tool, ti))
        # 收尾命令放行
        for cmd in ('mashu handoff --now "做到一半\n多行" --next "继续"', '/x/bin/mashu finish --reason "上下文交接"',
                    'mashu send up "需要追加" --type ask', 'mashu feature status', 'mashu feature set 1 已完成',
                    'git status && git commit -m "x" -- a.py'):
            self.assertEqual(self.pretool(cam, 'Bash', {'command': cmd}), '', cmd)
        # 子脑调高单会话预算：自动放行
        f = studio.film(self.conn, 'demo')
        studio.set_feature_budget(self.conn, f, key, session_budget='2000万')
        self.assertEqual(self.pretool(cam, 'Bash', {'command': 'ls'}), '')

    def test_opencode_cannot_be_stopped_midturn(self):
        key, cam = self._crew_at(1.2, slug='oc')
        studio.meta_set(self.conn, f'camprov:{cam["id"]}', 'opencode')
        studio.budget_guard(self.conn)
        self.assertFalse(studio.meta_get(self.conn, f'budget_sess_stop:{cam["id"]}'))
        self.assertEqual(self.pretool(cam, 'Bash', {'command': 'ls'}), '')
        self.assertIn('无法在单轮中途强制拦截预算', studio.session_budget_hint(self.conn, dict(cli='opencode'), dict(session=1)))

    def test_second_append_requires_reason_and_remaining(self):
        f, key, _ = self.feature('append', budget=50_000_000, session_budget=10_000_000)
        studio.set_feature_budget(self.conn, f, key, budget='6000万')               # 第 1 次追加：不要理由
        with self.assertRaises(ValueError) as cm:
            studio.set_feature_budget(self.conn, f, key, budget='7000万')
        self.assertIn('--reason', str(cm.exception))
        with self.assertRaises(ValueError):
            studio.set_feature_budget(self.conn, f, key, budget='7000万', reason='做得比预期多')
        with self.assertRaises(ValueError):
            studio.set_feature_budget(self.conn, f, key, confirm_over=True, remaining='还剩两个页面')
        b = studio.set_feature_budget(self.conn, f, key, budget='7000万', reason='多了两个页面', remaining='还剩测试')
        self.assertEqual(b['total'], 70_000_000)
        self.assertEqual(len(b['appends']), 2)
        # CLI 返回结构化错误
        args = argparse.Namespace(action='budget', ref=f'demo/{studio.seq_num(key)}', budget='8000万', session_budget=None,
                                  confirm_over=False, reason=None, remaining=None, json=True)
        os.environ.pop('MASHU_SESSION', None)
        with mock.patch.object(studio, 'db', return_value=self.conn), self.assertRaises(studio.MashuError) as cm:
            studio.cmd_seq(args)
        self.assertEqual(cm.exception.code, 'reason_required')

    def test_pitch_hint_when_below_history_median(self):
        for i in range(4):
            studio.log_event(self.conn, 'session-end', dict(id=900 + i, role='crew', film_id='demo', seq_key='1-x'),
                             tokens=20_000_000 + i * 1_000_000, model='claude-opus-5-5', prov='claude')
        studio.log_event(self.conn, 'session-end', dict(id=950, role='crew'), tokens=1_000_000, model='gemini-3-pro')
        med, n = studio.session_token_median(self.conn, 'claude')
        self.assertEqual(n, 4)
        self.assertGreater(med, 20_000_000)
        hint = studio.session_budget_hint(self.conn, dict(cli='claude'), dict(session=10_000_000))
        self.assertIn('低于', hint)
        self.assertEqual(studio.session_budget_hint(self.conn, dict(cli='claude'), dict(session=30_000_000)), '')
        # 样本不足不提示
        self.assertEqual(studio.session_budget_hint(self.conn, dict(cli='gemini'), dict(session=1)), '')
        self.assertIn('Claude 与 Gemini 的 token 量级差别很大', (ROOT / 'mashu/prompts/producer.md').read_text())


class TestReplyLanguage(Base):
    """#104：英文正文触发一次中文重发提醒；代码块 / 报错 / 中文 / （无）不误报；同轮不重复。"""

    EN = 'I have finished the implementation of the feature and all of the tests are passing now, please review the change when you can.'

    def test_detection(self):
        self.assertIsNotNone(studio.reply_non_chinese(self.EN))
        self.assertIsNone(studio.reply_non_chinese('（无）'))
        self.assertIsNone(studio.reply_non_chinese('ok'))
        self.assertIsNone(studio.reply_non_chinese('已完成，改了 `studio.py` 里的 budget_guard，测试全部通过，请你看一下结果是否符合预期。'))
        code = '做好了，结果如下：\n```\n' + 'Traceback (most recent call last):\n  File "x.py", line 1\nValueError: ' + 'x' * 200 + '\n```\n请看。'
        self.assertIsNone(studio.reply_non_chinese(code))
        self.assertIsNone(studio.reply_non_chinese('参考 https://example.com/a/b/c/d/e/f/g/h/i/j/k 和 /Users/x/work/a/b/c/d/e/f/g/h/i/j.md 说明'))
        # 英文正文 + 夹带代码块：剥掉代码后仍判英文
        self.assertIsNotNone(studio.reply_non_chinese(self.EN + '\n```\nls\n```'))

    def test_inject_once_and_no_loop(self):
        _, key, crew = self.feature('lang')
        cam = self.set_cam(crew['id'], state='idle')
        studio._post_camera_reply(self.conn, cam, self.EN)
        resend = lambda: studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE kind="notice" AND text LIKE "%请用中文重发%"')['n']  # noqa: E731
        self.assertEqual(resend(), 1)
        ev = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="reply-non-chinese"')
        self.assertEqual([e['level'] for e in ev], ['warn'])
        studio._post_camera_reply(self.conn, cam, self.EN)       # 重发后仍是英文：不再提醒（防死循环），只记事件
        self.assertEqual(resend(), 1)
        studio._post_camera_reply(self.conn, cam, '做完了，测试通过，请你验收一下这次的改动结果。' * 2)
        studio._post_camera_reply(self.conn, cam, '（无）')
        self.assertEqual(resend(), 1)
        # 主脑不管
        asst = dict(cam, role='assistant')
        studio.guard_reply_language(self.conn, asst, self.EN)
        self.assertEqual(resend(), 1)


class TestPollGuardAndWait(Base):
    """#105：sleep / watch / 定时工具拦截；--until-done 依赖唤醒。"""

    def test_poll_guard_rules(self):
        g = studio.poll_guard
        self.assertTrue(g('Bash', {'command': 'sleep 600'}))
        self.assertTrue(g('Bash', {'command': 'echo a && sleep 10m && echo b'}))
        self.assertTrue(g('Bash', {'command': 'sleep 200; sleep 200'}))
        self.assertTrue(g('Bash', {'command': 'watch -n 5 ls'}))
        self.assertTrue(g('CronCreate', {'cron': '*/5 * * * *', 'prompt': 'x'}))
        self.assertTrue(g('schedule', {'DurationSeconds': 600}))
        self.assertTrue(g('ScheduleWakeup', {'delaySeconds': 1200}))
        self.assertIsNone(g('Bash', {'command': 'sleep 5'}))
        self.assertIsNone(g('Bash', {'command': 'git log --grep=watch && echo sleep 600'}))
        self.assertIsNone(g('schedule', {'DurationSeconds': 120}))
        self.assertIsNone(g('Read', {'file_path': 'a'}))

    def test_pretool_blocks_crew_polling_only(self):
        _, key, crew = self.feature('poll')
        cam = self.set_cam(crew['id'], state='running')
        out = self.pretool(cam, 'Bash', {'command': 'sleep 600'})
        self.assertIn('--until-done', out)
        self.assertEqual(self.pretool(cam, 'Bash', {'command': 'sleep 5'}), '')
        self.assertIn('--until-done', self.pretool(cam, 'CronCreate', {'cron': '0 * * * *'}))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM events WHERE kind="poll-detected" AND level="warn"')['n'], 2)

    def _block(self, key, until, text='等依赖'):
        os.environ.pop('MASHU_SESSION', None)
        args = argparse.Namespace(action='block', ref=f'demo/{studio.seq_num(key)}', until_done=until, text=text, clear=False, json=True)
        buf = io.StringIO()
        with mock.patch.object(studio, 'db', return_value=self.conn), contextlib.redirect_stdout(buf):
            studio.cmd_seq(args)

    def test_until_done_wakes_on_done_or_new_commit(self):
        f, k_wait, c_wait = self.feature('waiter')
        _, k_dep, _ = self.feature('dep')
        _, k_dep2, _ = self.feature('dep2')
        n1, n2 = studio.seq_num(k_dep), studio.seq_num(k_dep2)
        self._block(k_wait, f'#{n1},#{n2}')
        data = studio.seq_state(f, k_wait)
        self.assertTrue(data['blocker'])
        self.assertEqual([t['key'] for t in data['wait_for']['targets']], [k_dep, k_dep2])
        studio.feature_wait_tick(self.conn, force=True)
        self.assertTrue(studio.seq_state(f, k_wait)['blocker'])               # 都没动：继续等
        # dep 完成
        d = studio.seq_state(f, k_dep)
        for st in d['stages']:
            st['status'] = '已完成'
        studio.save_state(f, k_dep, d)
        studio.feature_wait_tick(self.conn, force=True)
        self.assertTrue(studio.seq_state(f, k_wait)['blocker'])               # dep2 还没满足
        # dep2 有新提交（标签 [demo#N]）
        _git_commit(self.repo, 'x.txt', 'x', f'[demo#{n2}] 新提交')
        studio.feature_wait_tick(self.conn, force=True)
        after = studio.seq_state(f, k_wait)
        self.assertEqual(after['blocker'], '')
        self.assertNotIn('wait_for', after)
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM audit WHERE action="wait-done"')['n'], 1)
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM events WHERE kind="feature-wait-done"')['n'], 1)
        wake = studio.one(self.conn, 'SELECT * FROM messages WHERE kind="note" AND text LIKE "%阻塞已解除%"')
        self.assertTrue(wake)
        self.assertEqual(wake['target'], f'crew:demo/{k_wait}')

    def test_until_done_rejects_bad_targets(self):
        f, k_wait, _ = self.feature('waiter2')
        _, k_dep, _ = self.feature('dep3')
        with self.assertRaises(studio.MashuError) as cm:
            self._block(k_wait, '#999')
        self.assertEqual(cm.exception.code, 'usage_error')
        with self.assertRaises(studio.MashuError):
            self._block(k_wait, f'#{studio.seq_num(k_wait)}')
        d = studio.seq_state(f, k_dep)
        for st in d['stages']:
            st['status'] = '已完成'
        studio.save_state(f, k_dep, d)
        with self.assertRaises(studio.MashuError) as cm:
            self._block(k_wait, f'#{studio.seq_num(k_dep)}')
        self.assertEqual(cm.exception.code, 'already_satisfied')

    def test_docs_synced(self):
        self.assertIn('--until-done', (ROOT / 'mashu/prompts/crew.md').read_text())
        self.assertIn('--until-done', (ROOT / 'docs/references/commands.md').read_text())
        self.assertIn('部分完成', (ROOT / 'mashu/prompts/crew.md').read_text())


class TestStaleBlocking(Base):
    """#100：用户离线时段不计入活跃等待；阻塞且活跃 >6h 才 warn；/api/state 透出聚合提示。"""

    def test_active_seconds_ignores_offline_gaps(self):
        t0 = 1_000_000.0
        h = 3600
        # 0 点活动一次、10 点活动一次：中间离线，只各算 1 小时
        self.assertEqual(studio.user_active_seconds([t0, t0 + 10 * h], t0, t0 + 12 * h), 2 * h)
        # 每 30 分钟活动一次连续 8 小时：全程在线
        stamps = [t0 + i * 1800 for i in range(17)]
        self.assertAlmostEqual(studio.user_active_seconds(stamps, t0, t0 + 8 * h) / h, 8.0, places=2)
        self.assertEqual(studio.user_active_seconds([], t0, t0 + 8 * h), 0)

    def _kickoff_card(self, slug, age_h):
        f, key, _ = self.feature(slug)
        data = studio.seq_state(f, key)
        r = studio.create_report(self.conn, 'ask', None, 'demo', key, '要你确认发布方案', summary=f'{slug} 要你确认',
                                 options=['确认', '先别'], gate='preview', holder='executive')
        t = time.time() - age_h * 3600
        self.conn.execute('UPDATE reports SET created_at=?, holder_since=? WHERE id=?', (t, t, r['id']))
        self.conn.execute(f'UPDATE cameras SET state="exited", wrap_reason="done" WHERE seq_key=?', (key,))
        self.conn.commit()
        return f, key, r['id']

    def _user_active(self, times):
        for t in times:
            self.conn.execute('INSERT INTO audit(ts, actor, action, film_id, seq_key, detail) VALUES(?,?,?,?,?,?)',
                              (studio.datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec='seconds'),
                               'executive', 'chat', None, None, ''))
        self.conn.commit()

    def test_event_level_depends_on_user_active_time(self):
        f, key, rid = self._kickoff_card('stale1', 8)
        now = time.time()
        # 用户这 8 小时里只在线一小时：event 仅 info，不是 warn
        self._user_active([now - 2 * 3600])
        items = studio.stale_blocking_tick(self.conn, now=now, force=True)
        self.assertEqual(len(items), 1)
        evs = studio.rows(self.conn, 'SELECT level, detail FROM events WHERE kind="card-stale-blocking"')
        self.assertEqual([e['level'] for e in evs], ['info'])
        d = json.loads(evs[0]['detail'])
        self.assertEqual(d['report_id'], rid)
        self.assertEqual(d['card_kind'], 'gate:preview')
        self.assertTrue(d['crew_stopped'])
        self.assertIn('演示项目', d['blocking_feature'])
        self.assertLess(d['user_active_hours'], 2)
        # 用户之后持续活跃满 7 小时：升级成 warn（只升级一次）
        self._user_active([now - h * 1800 for h in range(0, 16)])
        studio.stale_blocking_tick(self.conn, now=now + 600, force=True)
        studio.stale_blocking_tick(self.conn, now=now + 1200, force=True)
        levels = [e['level'] for e in studio.rows(self.conn, 'SELECT level FROM events WHERE kind="card-stale-blocking" ORDER BY id')]
        self.assertEqual(levels, ['info', 'warn'])

    def test_banner_in_state_only_blocking_and_open(self):
        f, key, rid = self._kickoff_card('stale2', 7)
        _, k2, rid2 = self._kickoff_card('fresh', 1)           # 才 1 小时：不进
        studio.stale_blocking_tick(self.conn, force=True)
        st = studio.status_data(self.conn)
        ban = st['stale_blocking_banner']
        self.assertEqual([b['report_id'] for b in ban], [rid])
        self.assertEqual(ban[0]['seq_key'], key)
        self.assertTrue(ban[0]['crew_stopped'])
        studio.close_report(self.conn, rid, '好', 'executive')      # 结案后立刻不再显示（不等下一拍）
        self.assertEqual(studio.status_data(self.conn)['stale_blocking_banner'], [])

    def test_frontend_banner_hooks(self):
        js = (ROOT / 'web/app.js').read_text()
        self.assertIn('stale_blocking_banner', js)
        self.assertIn('data-stale-dismiss', js)
        self.assertIn('data-restart', js)
        self.assertIn('.stale-banner', (ROOT / 'web/style.css').read_text())

    def test_selfiter_align_signals_and_human_event(self):
        for i in (29, 57):
            self.conn.execute('INSERT INTO self_iterate_items(id, day, section, title, signal) VALUES(?,?,?,?,?)',
                              (i, '2026-11-30', 'suggestion', f'条目{i}', json.dumps(dict(kind='msg', query='关键词', expect='下降'))))
        self.conn.commit()
        done = selfiter.align_signals(self.conn)
        self.assertEqual({d[0] for d in done}, {29, 57})
        sig = selfiter.load_signal(studio.one(self.conn, 'SELECT signal FROM self_iterate_items WHERE id=57')['signal'])
        self.assertEqual((sig['kind'], sig['query']), ('event', 'human-card-reassigned/warn'))
        self.assertEqual(selfiter.align_signals(self.conn), [])         # 幂等
        # 人工卡被催办给子脑 → human-card-reassigned/warn
        f, key, _ = self.feature('humanc')
        r = studio.create_report(self.conn, 'ask', None, 'demo', key, '要真人登录', summary='登录', options=['好了'],
                                 holder='producer', meta=dict(human=True))
        studio.pass_report(self.conn, r['id'], None, '上交', auto=True, to_holder='assistant')
        ev = studio.one(self.conn, 'SELECT level FROM events WHERE kind="human-card-reassigned"')
        self.assertEqual(ev['level'], 'warn')


class TestRearchive(Base):
    """#102：用户亲手归档的功能被唤起、收工无阻塞后自动归档回去；首次完成仍按 24 小时；归档日志带 state_cat。"""

    def _done_feature(self, slug):
        f, key, crew = self.feature(slug)
        self.conn.execute('UPDATE cameras SET state="exited", wrap_reason="done" WHERE seq_key=?', (key,))
        self.conn.commit()
        d = studio.seq_state(f, key)
        for st in d['stages']:
            st['status'] = '已完成'
            st['updated_at'] = studio.now_iso()
        studio.save_state(f, key, d)
        sd = studio.create_report(self.conn, 'sequence-done', None, 'demo', key, '完成', summary='完成')
        studio.close_report(self.conn, sd['id'], '好', 'executive')
        return f, key

    def test_user_archive_then_wake_then_rearchive_without_24h(self):
        f, key = self._done_feature('rearch')
        self.assertEqual(studio.web_seq_action(self.conn, f, key, 'archive'), '已归档')
        data = studio.seq_state(f, key)
        self.assertTrue(data['user_archived'])
        self.assertTrue(studio.seq_flag(self.conn, f, key, 'archive', data))
        a = studio.one(self.conn, 'SELECT detail FROM audit WHERE action="archive" ORDER BY id DESC')
        self.assertIn('state_cat=done_recent', a['detail'])
        # 被消息唤起：取消归档
        studio.unarchive_feature(self.conn, f, key, reason='消息唤起', actor='producer', trigger='deliver:note')
        self.assertFalse(studio.seq_flag(self.conn, f, key, 'archive', studio.seq_state(f, key)))
        # 会话还在：不归档
        self.conn.execute('UPDATE cameras SET state="running", wrap_reason=NULL WHERE seq_key=?', (key,))
        self.conn.commit()
        self.assertEqual(studio.auto_archive_tick(self.conn), [])
        # 会话退出、无阻塞无未结卡：立刻归档回去（没等 24 小时）
        self.conn.execute('UPDATE cameras SET state="exited", wrap_reason="done" WHERE seq_key=?', (key,))
        self.conn.commit()
        self.assertEqual(studio.auto_archive_tick(self.conn), [f'demo/{key}'])
        self.assertTrue(studio.seq_flag(self.conn, f, key, 'archive', studio.seq_state(f, key)))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM audit WHERE action="auto-rearchive"')['n'], 1)
        ev = studio.one(self.conn, 'SELECT detail FROM events WHERE kind="auto-rearchive"')
        self.assertIn('done_recent', ev['detail'])
        self.assertEqual(studio.auto_archive_tick(self.conn), [])

    def test_rearchive_blocked_by_open_card_and_plain_done_still_waits_24h(self):
        f, key = self._done_feature('rearch2')
        studio.web_seq_action(self.conn, f, key, 'archive')
        studio.unarchive_feature(self.conn, f, key, reason='消息唤起', actor='producer', trigger='deliver:note')
        studio.create_report(self.conn, 'ask', None, 'demo', key, '还有问题', summary='问', options=['好'], holder='producer')
        self.assertEqual(studio.auto_archive_tick(self.conn), [])
        # 没被用户归档过的普通完成功能：不到 24 小时不归档
        f2, k2 = self._done_feature('plain')
        self.assertNotIn(f'demo/{k2}', studio.auto_archive_tick(self.conn))
        # 用户手动取消归档：不再自动归档回去
        studio.web_seq_action(self.conn, f, key, 'unarchive')
        self.assertFalse(studio.seq_state(f, key).get('user_archived'))
        self.assertFalse(studio.meta_get(self.conn, f'rearchive_pending:demo/{key}'))

    def test_state_cat(self):
        f, key, _ = self.feature('cat')
        self.assertEqual(studio.feature_state_cat(self.conn, f, key), 'rejected_kickoff' if studio.kickoff_pending(f, key) else 'in_progress')
        d = studio.seq_state(f, key)
        d['blocker'] = '等人'
        d['kickoff'] = 'approved'
        self.assertEqual(studio.feature_state_cat(self.conn, f, key, d), 'blocked')


class TestIdleNudge(Base):
    """#103：无故停顿注入一次提示；已写需要你 / 已完成 / 有卡 / 有阻塞 / 用户在对话时不触发。"""

    def _idle(self, slug, reply, **cols):
        f, key, crew = self.feature(slug)
        cam = self.set_cam(crew['id'], state='idle', pane='%5', last_active=time.time() - 800, last_stop=time.time() - 700,
                           last_from='system', **cols)
        studio.post(self.conn, 'crew', f'demo/{key}', 'reply', reply, camera=cam)
        return f, key, cam

    def tick(self):
        studio.idle_nudge_tick(self.conn, alive={'%5'})
        return studio.one(self.conn, 'SELECT COUNT(*) n FROM events WHERE kind="idle-nudge"')['n']

    def test_nudges_once_for_unfinished_silent_stop(self):
        f, key, cam = self._idle('nudge', '第一步做完了。下一步：接着改 B 模块。需要你：不需要')
        self.assertEqual(self.tick(), 1)
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE kind="notice" AND text LIKE "%无故%" OR text LIKE "%下一步若在已批范围内%"')['n'], 1)
        self.assertEqual(self.tick(), 1)                       # 同一停顿不重复
        self.set_cam(cam['id'], last_stop=time.time() - 650)    # 又一次停顿：冷却期内也不催
        self.assertEqual(self.tick(), 1)

    def test_no_nudge_when_waiting_or_done_or_blocked(self):
        _, _, cam = self._idle('wait', '做完了界面。需要你：看一下截图并确认')
        self.assertEqual(self.tick(), 0)
        f, key, cam2 = self._idle('card', '改好了，下一步继续')
        studio.create_report(self.conn, 'ask', cam2, 'demo', key, '问', summary='问', options=['好'], holder='producer')
        self.assertEqual(self.tick(), 0)
        f, key, cam3 = self._idle('blk', '先停一下')
        d = studio.seq_state(f, key)
        d['blocker'] = '等 #3'
        studio.save_state(f, key, d)
        self.assertEqual(self.tick(), 0)
        f, key, cam4 = self._idle('done', '全部完成')
        d = studio.seq_state(f, key)
        for st in d['stages']:
            st['status'] = '已完成'
        studio.save_state(f, key, d)
        self.assertEqual(self.tick(), 0)
        f, key, cam5 = self._idle('user', '好的，我继续')
        self.set_cam(cam5['id'], last_from='executive')
        self.assertEqual(self.tick(), 0)
        self.assertIn('部分完成', (ROOT / 'mashu/prompts/crew.md').read_text())

    def test_reply_waiting_detector(self):
        self.assertTrue(studio.reply_waits_for_others('需要你：试玩一下'))
        self.assertTrue(studio.reply_waits_for_others('请你确认后我再继续'))
        self.assertFalse(studio.reply_waits_for_others('下一步：继续。需要你：不需要'))
        self.assertFalse(studio.reply_waits_for_others('下一步：继续。需要你：无'))


if __name__ == '__main__':
    unittest.main()
