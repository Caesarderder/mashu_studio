"""测试 #21：token 预算强制、存量无预算拦截、阻塞卡 2 小时通知、挂久分流、
嵌套仓库提交/检查失败不静默结单、并行同仓提交拦截、自动归档、开工卡批量批准。"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402


def _git_init(repo: Path):
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', 'init', '-b', 'main'], cwd=repo, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=repo, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.name', 'Tester'], cwd=repo, check=True, capture_output=True)


def _git_commit(repo: Path, rel: str, content: str, msg: str):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    subprocess.run(['git', 'add', rel], cwd=repo, check=True, capture_output=True)
    subprocess.run(['git', 'commit', '-m', msg, '--', rel], cwd=repo, check=True, capture_output=True)
    return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class BudgetStaleArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t21-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _git_commit(self.repo, 'README.md', '# proj\n', 'init')

        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(
            notify=False,
            default_session_budget=30_000_000,
            user_ask_remind_minutes=120,
            auto_archive_hours=24,
            strict_checks=False,
        )
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')

    def tearDown(self):
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        self.tmp.cleanup()

    def _make_crew(self, key, state='idle', name='风筝', tokens=0, last_active=100.0, last_stop=200.0):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, stage_no, state, pane, started_at, last_active, last_stop, '
            'tokens_in, tokens_out, cache_read, cache_write, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('crew', self.film['id'], key, name, 1, state, '%1', 50.0, last_active, last_stop, tokens, 0, 0, 0, time.time()),
        )
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def _make_producer(self, state='idle', tokens=0):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, pane, started_at, last_active, last_stop, '
            'tokens_in, tokens_out, cache_read, cache_write, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('producer', self.film['id'], None, '麻薯', state, '%2', 50.0, 100.0, 200.0, tokens, 0, 0, 0, time.time()),
        )
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def _make_assistant(self, state='idle', tokens=0):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, pane, started_at, last_active, last_stop, '
            'tokens_in, tokens_out, cache_read, cache_write, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('assistant', None, None, '麻薯', state, '%0', 50.0, 100.0, 200.0, tokens, 0, 0, 0, time.time()),
        )
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    # ---------- 1. Token 预算解析、默认值、到线提醒与 1.5 倍告警 ----------

    def test_budget_parse_and_defaults(self):
        plan = '# 方案\n\n## 预算\n- 功能合计 token ≤ 4000 万，单会话 ≤ 2500 万（含缓存读写）。\n'
        parsed = studio.parse_plan_budget(plan)
        self.assertEqual(parsed['total'], 40_000_000)
        self.assertEqual(parsed['session'], 25_000_000)

        # 默认值：无预算行 → total=None, session=3000万
        b_def = studio.normalize_budget(plan='# 方案\n只做一点小改动。\n')
        self.assertIsNone(b_def['total'])
        self.assertEqual(b_def['session'], 30_000_000)

        # CLI 参数覆盖方案解析值
        b_cli = studio.normalize_budget(plan=plan, budget='60M', session_budget='2000万')
        self.assertEqual(b_cli['total'], 60_000_000)
        self.assertEqual(b_cli['session'], 20_000_000)

        # pitch 带方案自动写入 state.budget，且开工卡 meta 携带 budget
        prod = self._make_producer()
        f, key, cam = studio.pitch(self.conn, 'demo', 'feat-b', '测试预算', title='测试预算', by=prod, plan=plan)
        self.assertIsNone(cam)
        st = studio.seq_state(f, key)
        self.assertEqual(st['budget']['total'], 40_000_000)
        self.assertEqual(st['budget']['session'], 25_000_000)
        r = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id=? AND seq_key=? AND gate="kickoff"', 'demo', key)
        self.assertIsNotNone(r)
        self.assertEqual(json.loads(r['meta'])['budget']['total'], 40_000_000)
        self.assertIn('token 预算', r['text'])

    def test_budget_guard_1x_once_and_15x_card_and_brains(self):
        f, key, cam = studio.pitch(self.conn, 'demo', 'bg', '预算巡检', budget='4000万', session_budget='2000万')
        self.conn.execute('UPDATE cameras SET state="running", tokens_in=15000000, cache_read=6000000 WHERE id=?', (cam['id'],))
        self.conn.commit()
        # 21M >= 20M (1.0x) → 发一次提醒，不发子脑卡
        studio.budget_guard(self.conn)
        msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND kind="notice"', f'crew:demo/{key}')
        self.assertEqual(len(msgs), 1)
        self.assertIn('已达预算', msgs[0]['text'])
        self.assertIn('finish --reason 上下文交接', msgs[0]['text'])
        reps = studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND holder="producer"', key)
        self.assertEqual(len(reps), 0)

        # 再次巡检不重复发 1.0x 提醒
        studio.budget_guard(self.conn)
        msgs2 = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND kind="notice"', f'crew:demo/{key}')
        self.assertEqual(len(msgs2), 1)

        # 达到 1.5x (31M >= 30M) → 给子脑发一张卡，不强杀
        self.conn.execute('UPDATE cameras SET tokens_in=25000000, cache_read=6000000 WHERE id=?', (cam['id'],))
        self.conn.commit()
        studio.budget_guard(self.conn)
        reps = studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND holder="producer"', key)
        self.assertEqual(len(reps), 1)
        self.assertIn('1.5 倍', reps[0]['summary'])
        self.assertEqual(studio.camera(self.conn, cam['id'])['state'], 'running')

        # 再次巡检不重复发 1.5x 卡
        studio.budget_guard(self.conn)
        reps2 = studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND holder="producer"', key)
        self.assertEqual(len(reps2), 1)

        # 功能合计超过 40M → 给子脑发合计超预算卡
        self.conn.execute('UPDATE cameras SET tokens_in=35000000, cache_read=6000000 WHERE id=?', (cam['id'],))
        self.conn.commit()
        studio.budget_guard(self.conn)
        reps3 = studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND holder="producer"', key)
        self.assertEqual(len(reps3), 2)
        self.assertTrue(any('合计 token 超预算' in r['summary'] for r in reps3))

        # 子脑和主脑同样适用单会话默认 3000 万提醒（不看上下文比例）
        prod = self._make_producer(state='running', tokens=31_000_000)
        asst = self._make_assistant(state='running', tokens=32_000_000)
        studio.budget_guard(self.conn)
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND kind="notice"')
        a_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="assistant" AND kind="notice"')
        self.assertEqual(len(p_msgs), 1)
        self.assertIn('不看上下文比例', p_msgs[0]['text'])
        self.assertEqual(len(a_msgs), 1)
        self.assertIn('换会话', a_msgs[0]['text'])

    def test_legacy_feature_missing_budget_requires_fill_before_launch(self):
        # 构造存量功能：state.json 没有 budget 字段，且累计已用 1.6 亿
        key = '9-legacy'
        d = studio.seq_dir(self.film, key)
        (d / 'docs').mkdir(parents=True, exist_ok=True)
        st = studio.new_seq_state(key, '存量功能', '老需求')
        studio.save_state(self.film, key, st)
        self.conn.execute('INSERT INTO sequences(film_id, key, num, slug, title, brief, branch, created_at) VALUES(?,?,?,?,?,?,?,?)',
                          ('demo', key, 9, 'legacy', '存量功能', '老需求', '', studio.now_iso()))
        self.conn.execute('INSERT INTO usage(day, camera_id, role, film_id, seq_key, model, tokens_in, tokens_out, cache_read, cache_write, cost) '
                          'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                          (studio.today(), 99, 'crew', 'demo', key, 'claude', 160_000_000, 0, 0, 0, 0))
        self.conn.commit()

        # 1) request_crew 拒绝静默放行，并发卡给子脑
        with self.assertRaisesRegex(ValueError, '尚未设置结构化 token 预算'):
            studio.request_crew(self.conn, self.film, key, '继续')
        reps = studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND status="open" AND holder="producer"', key)
        self.assertEqual(len(reps), 1)
        self.assertIn('缺少 token 预算', reps[0]['summary'])

        # 2) deliver 不静默卡死也不默认放行
        studio.post(self.conn, 'executive', f'demo/{key}', 'chat', '继续吧', target=f'crew:demo/{key}')
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            studio.deliver(self.conn)
        self.assertIsNone(studio.active_crew(self.conn, 'demo', key))

        # 3) 子脑补写预算后，缺预算卡自动结案，且可以正常拉起执行者
        studio.set_feature_budget(self.conn, self.film, key, budget='2亿', session_budget='3000万', confirm_over=True)
        open_reps = studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND status="open"', key)
        self.assertEqual(len(open_reps), 0)
        cam, created = studio.request_crew(self.conn, self.film, key, '继续')
        self.assertTrue(created)
        self.assertIsNotNone(cam)

    # ---------- 2. 阻塞卡 2 小时桌面通知 & 挂久按类型分流 ----------

    def test_stale_blocking_cards_notify_merge_dedupe_and_skip_paused_or_nonblocking(self):
        now = 1_800_000_000.0
        old = now - 3 * 3600
        # 1) 开工卡（阻塞，超 2 小时）
        r1 = studio.create_report(self.conn, 'gate', None, 'demo', None, '申请开工 #1', summary='批准开工 #1',
                                  options=['批准开工', '先别'], gate='kickoff', holder='executive')
        # 2) --human 卡（阻塞，超 2 小时）
        r2 = studio.create_report(self.conn, 'ask', None, 'demo', None, '请提供 2FA', summary='需要真人输入 2FA',
                                  holder='executive', need='executive', meta={'human': True})
        # 3) 非阻塞普通请示（不提醒）
        r3 = studio.create_report(self.conn, 'ask', None, 'demo', None, '随便聊聊选哪个配色', summary='配色讨论',
                                  holder='executive')
        # 4) 告知类（不提醒）
        r4 = studio.create_report(self.conn, 'tell', None, 'demo', None, '进度汇报', summary='进度汇报', holder='digest')
        # 5) 已暂停项目的阻塞卡（不提醒）
        repo2 = self.base / 'paused_proj'
        _git_init(repo2)
        studio.greenlight(self.conn, str(repo2), 'p2', '已暂停项目')
        f2_conf = json.loads(studio.film_file('p2').read_text())
        f2_conf['paused'] = True
        studio.film_file('p2').write_text(json.dumps(f2_conf, ensure_ascii=False))
        r5 = studio.create_report(self.conn, 'gate', None, 'p2', None, '暂停项目的开工卡', summary='暂停项目开工',
                                  options=['批准开工', '先别'], gate='kickoff', holder='executive')

        for rid in (r1['id'], r2['id'], r3['id'], r4['id'], r5['id']):
            self.conn.execute('UPDATE reports SET created_at=?, holder_since=? WHERE id=?', (old, old, rid))
        self.conn.commit()

        with mock.patch.object(studio, 'mac_notify') as m_notify:
            ids = studio.notify_stale_blocking_cards(self.conn, now=now)
        # 合并发送一次，仅包含 r1 和 r2
        self.assertEqual(ids, [r1['id'], r2['id']])
        self.assertEqual(m_notify.call_count, 1)
        body = m_notify.call_args[0][1]
        self.assertIn(f'#{r1["id"]}', body)
        self.assertIn(f'#{r2["id"]}', body)
        self.assertNotIn(f'#{r3["id"]}', body)
        self.assertNotIn(f'#{r5["id"]}', body)
        # 记事件 card-stale-notify
        ev = studio.one(self.conn, 'SELECT * FROM events WHERE kind="card-stale-notify" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(ev)
        # 再次调用去重，不再发
        with mock.patch.object(studio, 'mac_notify') as m_notify2:
            ids2 = studio.notify_stale_blocking_cards(self.conn, now=now + 60)
        self.assertEqual(ids2, [])
        self.assertEqual(m_notify2.call_count, 0)

    def test_triage_human_only_split_autostop_and_resume_on_reply(self):
        now = 1_800_000_000.0
        old = now - 3 * 3600
        f, key, cam = studio.pitch(self.conn, 'demo', 'human-wait', '真人卡分流测试', session_budget='3000万')
        self.conn.execute('UPDATE cameras SET state="idle", pane="%1", last_active=?, last_stop=? WHERE id=?',
                          (old - 10, old, cam['id']))
        self.conn.commit()
        cam = studio.camera(self.conn, cam['id'])

        # 1) 执行者发起的 --human 卡挂超 2 小时，执行者空闲且无后台任务 → 不唤子脑，自动 block + stop
        r_human = studio.create_report(self.conn, 'ask', cam, 'demo', key, '请帮我登录后台完成 2FA',
                                       summary='需要用户 2FA', holder='executive', need='executive', meta={'human': True})
        self.conn.execute('UPDATE reports SET created_at=?, holder_since=? WHERE id=?', (old, old, r_human['id']))
        self.conn.commit()

        with mock.patch.object(studio, 'mac_notify'), \
             mock.patch.object(studio, 'bg_tasks_of', return_value=[]), \
             mock.patch.object(studio, 'alive_panes', return_value=set()):
            res = studio.triage_reports(self.conn, notify_remind=True, now=now)

        self.assertEqual(res['reminded'], 0)
        self.assertEqual(res['auto_stopped'], 1)
        # 没有唤起子脑
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%挂久提醒%"')
        self.assertEqual(len(p_msgs), 0)
        # 功能已标阻塞、执行者已停止
        st = studio.seq_state(f, key)
        self.assertEqual(st['blocker'], f'等用户 #{r_human["id"]}')
        self.assertEqual(studio.camera(self.conn, cam['id'])['state'], 'ended')

        # 2) 用户答复后，自动 clear blocker 并用 note 拉起（或向执行者投递批复）
        studio.answer_report(self.conn, r_human['id'], None, '已登录完成')
        st2 = studio.seq_state(f, key)
        self.assertEqual(st2['blocker'], '')
        pending_crew_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', f'crew:demo/{key}')
        self.assertTrue(len(pending_crew_msgs) >= 1)

        # 3) 执行者有后台任务在跑时不自动停止
        f3, k3, c3 = studio.pitch(self.conn, 'demo', 'human-bg', '后台任务不自动停', session_budget='3000万')
        self.conn.execute('UPDATE cameras SET state="idle", pane="%3", last_active=?, last_stop=? WHERE id=?',
                          (old - 10, old, c3['id']))
        self.conn.commit()
        c3 = studio.camera(self.conn, c3['id'])
        r_bg = studio.create_report(self.conn, 'ask', c3, 'demo', k3, '请确认上线 2FA',
                                    summary='上线 2FA', holder='executive', need='executive', meta={'human': True})
        self.conn.execute('UPDATE reports SET created_at=?, holder_since=? WHERE id=?', (old, old, r_bg['id']))
        self.conn.commit()
        with mock.patch.object(studio, 'mac_notify'), \
             mock.patch.object(studio, 'bg_tasks_of', return_value=[{'desc': 'build', 'state': 'running'}]):
            res_bg = studio.triage_reports(self.conn, notify_remind=True, now=now)
        self.assertEqual(res_bg['auto_stopped'], 0)
        self.assertEqual(studio.camera(self.conn, c3['id'])['state'], 'idle')

        # 4) 已过时的真人卡（例如已批准/不再等开工的开工卡）仍唤起子脑换卡/结案
        r_stale_kick = studio.create_report(self.conn, 'gate', None, 'demo', key, '旧开工申请',
                                            summary='旧开工申请', options=['批准开工', '先别'],
                                            gate='kickoff', holder='executive')
        self.conn.execute('UPDATE reports SET created_at=?, holder_since=? WHERE id=?', (old, old, r_stale_kick['id']))
        self.conn.commit()
        with mock.patch.object(studio, 'mac_notify'):
            res_stale = studio.triage_reports(self.conn, notify_remind=True, now=now)
        self.assertEqual(res_stale['reminded'], 1)

        # 5) 普通非真人卡挂超 2 小时 → 照常提醒子脑，末尾带 feature block + stop 提示
        r_norm = studio.create_report(self.conn, 'ask', None, 'demo', None, '方案细节选哪边？',
                                      summary='方案细节请示', holder='executive')
        self.conn.execute('UPDATE reports SET created_at=?, holder_since=? WHERE id=?', (old, old, r_norm['id']))
        self.conn.commit()
        with mock.patch.object(studio, 'mac_notify'):
            res2 = studio.triage_reports(self.conn, notify_remind=True, now=now)
        self.assertEqual(res2['reminded'], 1)
        p_msgs2 = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%先 feature block 并 stop 空闲执行者%"')
        self.assertEqual(len(p_msgs2), 1)

    # ---------- 3. 嵌套仓库提交计数 & 自动检查失败不静默结单 ----------

    def test_nested_repo_commit_count_and_check_fail_review(self):
        # 在工作区内建一个嵌套 git 仓库，并复制一个同提交的 submodule 风格目录验证 SHA 去重
        sub1 = self.repo / 'engine'
        _git_init(sub1)
        sha1 = _git_commit(sub1, 'a.ts', 'export const a = 1;\n', '[demo#1] feat: a')
        sha2 = _git_commit(sub1, 'b.ts', 'export const b = 2;\n', '[demo#1] feat: b')
        # 另一个子目录克隆同一份提交（模拟多个游戏子模块指向同一引擎提交）
        sub2 = self.repo / 'game_a' / 'engine'
        subprocess.run(['git', 'clone', str(sub1), str(sub2)], check=True, capture_output=True)

        f, key, cam = studio.pitch(self.conn, 'demo', 'nested', '嵌套仓库测试', touches=['engine/**'], session_budget='3000万')
        commits = studio.feature_commits(f, key)
        self.assertEqual(len(commits), 2)
        self.assertEqual({c[0] for c in commits}, {sha1, sha2})

        # 配置失败的 .mashu/check.sh，验证 finish_checks 不静默结单
        chk = studio.film_docs(f) / 'check.sh'
        chk.parent.mkdir(parents=True, exist_ok=True)
        chk.write_text('#!/usr/bin/env bash\necho "TS2305: missing export"\nexit 1\n')
        chk.chmod(0o755)

        st = studio.seq_state(f, key)
        st['stages'][0]['status'] = '已完成'
        st['handoff']['docs'] = '无需回写：纯单测'
        studio.save_state(f, key, st)
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (time.time() - 300, cam['id']))
        self.conn.commit()
        cam = studio.camera(self.conn, cam['id'])

        ok, msg = studio.finish_checks(self.conn, cam)
        self.assertTrue(ok)
        self.assertIn('本阶段提交 2 个', msg)
        self.assertIn('未静默结单', msg)
        st_after = studio.seq_state(f, key)
        self.assertEqual(st_after['check_review']['status'], 'pending')
        self.assertEqual(len(st_after['stages'][0]['commits']), 2)

        # 发给子脑的复核卡标 ⚠，且不能空原因放行
        rev = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND kind="sequence-done" AND holder="producer"', key)
        self.assertIsNotNone(rev)
        self.assertIn('⚠', rev['summary'])
        self.assertIn('TS2305', rev['text'])

        prod = self._make_producer()
        with self.assertRaises(studio.MashuError) as cm:
            studio.answer_report(self.conn, rev['id'], prod, '放行结单')
        self.assertEqual(cm.exception.code, 'missing_reason')

        # 写原因放行后，状态文件与 status_text 显示放行人和原因
        studio.answer_report(self.conn, rev['id'], prod, '放行结单', extra_note='失败项属于其他在跑功能的临时改动')
        st_rel = studio.seq_state(f, key)
        self.assertEqual(st_rel['check_review']['status'], 'approved')
        self.assertIn('失败项属于其他在跑功能', st_rel['check_review']['reason'])
        txt = studio.status_text(f, key)
        self.assertIn('自动检查放行', txt)
        self.assertIn('失败项属于其他在跑功能', txt)

    # ---------- 4. 并行同仓提交拦截 ----------

    def test_parallel_commit_guard(self):
        f, k1, c1 = studio.pitch(self.conn, 'demo', 'p1', '功能1', session_budget='3000万')
        self.conn.execute('UPDATE cameras SET state="running" WHERE id=?', (c1['id'],))
        self.conn.commit()
        c1 = studio.camera(self.conn, c1['id'])

        # 单会话时不拦
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "[demo#1] single"'))

        # 同仓出现第二个活跃执行者时：不带路径的 commit 被拦，带 -- <路径> 放行
        _, k2, c2 = studio.pitch(self.conn, 'demo', 'p2', '功能2', session_budget='3000万')
        self.conn.execute('UPDATE cameras SET state="running" WHERE id=?', (c2['id'],))
        self.conn.commit()

        denied = studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "[demo#1] bare"')
        self.assertIsNotNone(denied)
        self.assertIn('-- <你改的文件', denied)
        # 带 -- <路径> 放行
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "[demo#1] scoped" -- README.md'))
        # 空的 -- 仍拦截
        self.assertIsNotNone(studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "[demo#1] empty" --'))

    # ---------- 5. 自动归档条件 & 发话取消归档 & 一键归档 ----------

    def test_auto_archive_and_unarchive_on_user_chat_and_archive_all(self):
        f, key, cam = studio.pitch(self.conn, 'demo', 'arch', '自动归档测试', session_budget='3000万')
        studio.end_camera(self.conn, cam['id'], 'wrap', '完成')
        old_ts = time.time() - 30 * 3600
        old_iso = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(old_ts))
        st = studio.seq_state(f, key)
        st['stages'][0]['status'] = '已完成'
        st['stages'][0]['updated_at'] = old_iso
        st['updated_at'] = old_iso
        studio.save_state(f, key, st)
        # save_state 会重写 updated_at，这里改为 30 小时前以模拟历史完成
        sp = studio.state_path(f, key)
        raw = json.loads(sp.read_text())
        raw['updated_at'] = old_iso
        raw['stages'][0]['updated_at'] = old_iso
        sp.write_text(json.dumps(raw, ensure_ascii=False, indent=2))

        # 还没有完成通报 → 不归档
        self.assertEqual(studio.auto_archive_tick(self.conn), [])

        # 有未结的完成通报 → 不归档
        sd = studio.create_report(self.conn, 'sequence-done', None, 'demo', key, '已完成', summary='已完成', holder='digest')
        self.assertEqual(studio.auto_archive_tick(self.conn), [])

        # 完成通报已结，但 24 小时内有新的用户消息 → 不归档
        studio.close_report(self.conn, sd['id'], '', 'digest', status='closed')
        studio.post(self.conn, 'executive', f'demo/{key}', 'chat', '我刚问一句')
        self.assertEqual(studio.auto_archive_tick(self.conn), [])

        # 用户消息也在 24 小时前，但存在阻塞 → 不归档
        self.conn.execute('UPDATE messages SET ts=? WHERE channel=?', (old_iso, f'demo/{key}'))
        self.conn.commit()
        raw['blocker'] = '等确认'
        sp.write_text(json.dumps(raw, ensure_ascii=False, indent=2))
        self.assertEqual(studio.auto_archive_tick(self.conn), [])

        # 清除阻塞，满足全部 4 个条件 → 自动归档
        raw['blocker'] = ''
        sp.write_text(json.dumps(raw, ensure_ascii=False, indent=2))
        archived = studio.auto_archive_tick(self.conn)
        self.assertEqual(archived, [f'demo/{key}'])
        self.assertTrue(studio.seq_flag(self.conn, f, key, 'archive', studio.seq_state(f, key)))

        # 用户在该频道发消息 → 自动取消归档
        studio.user_chat(self.conn, f'demo/{key}', '再补一个小点', f'crew:demo/{key}')
        self.assertFalse(studio.seq_flag(self.conn, f, key, 'archive', studio.seq_state(f, key)))

        # 一键归档全部已完成
        res_txt = studio.archive_all_done(self.conn, 'demo')
        self.assertIn('已归档 1 个', res_txt)
        self.assertTrue(studio.seq_flag(self.conn, f, key, 'archive', studio.seq_state(f, key)))

    # ---------- 6. 开工卡批量批准逐张记审计 ----------

    def test_batch_approve_kickoff_records_audit_per_card(self):
        prod = self._make_producer()
        _, k1, _ = studio.pitch(self.conn, 'demo', 'bk1', '批量1', title='功能甲', by=prod, plan='# 方案\n预算 3000 万\n')
        _, k2, _ = studio.pitch(self.conn, 'demo', 'bk2', '批量2', title='功能乙', by=prod, plan='# 方案\n预算 5000 万\n')
        r1 = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', k1)
        r2 = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', k2)

        with mock.patch.object(studio, 'platform_status', return_value={'ok': True}):
            res = studio.batch_approve_kickoff(self.conn, [
                {'report_id': r1['id'], 'exec': {'cli': 'claude', 'model': '', 'effort': 'high'},
                 'budget': {'total': 35_000_000, 'session': 25_000_000}},
                {'report_id': r2['id'], 'exec': {'cli': 'claude', 'model': '', 'effort': 'medium'},
                 'budget': {'total': 60_000_000, 'session': 30_000_000}},
            ])
        self.assertTrue(res['ok'])
        self.assertEqual(len(res['approved']), 2)
        # 两张卡均已批准、各自写入预算与执行配置、各自创建执行者、各自记录审计
        for key, exp_tot in ((k1, 35_000_000), (k2, 60_000_000)):
            st = studio.seq_state(self.film, key)
            self.assertEqual(st['kickoff'], 'approved')
            self.assertEqual(st['budget']['total'], exp_tot)
            self.assertIsNotNone(studio.active_crew(self.conn, 'demo', key))
            aud_actions = {a['action'] for a in studio.rows(self.conn, 'SELECT action FROM audit WHERE film_id="demo" AND seq_key=?', key)}
            self.assertTrue({'sign', 'kickoff', 'kickoff-exec', 'kickoff-budget'}.issubset(aud_actions))


if __name__ == '__main__':
    unittest.main()
