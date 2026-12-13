"""#55 自迭代闭环：分流、采纳挂功能号 / 提交号、落实判定与守护门槛、复发并回原条目与迁移、验效校准、独立复核、周卡、
规则台账与减法、回归场景。用例按方案 AC 编号；claude 一律用假的，不花钱。"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_selfiter import SelfIterBase, studio, head_sha  # noqa: E402
import selfiter  # noqa: E402
import selfiter_ledger  # noqa: E402
import selfiter_loop as loop  # noqa: E402
import selfiter_regress  # noqa: E402

DAY = 86400


def iso_at(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


def run(cwd, *args):
    return subprocess.run(list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class LoopBase(SelfIterBase):
    def setUp(self):
        super().setUp()
        selfiter.ensure_tables(self.conn)
        self.assertEqual(self.conn.execute('SELECT 1').fetchone()[0], 1)

    def item(self, title='往期建议', status='待定', area='prompt', route='主脑', priority='中', decided=None, signal=None, section='suggestion',
             scope='麻薯', **cols):
        decided_at = iso_at(decided) if decided else ''
        cur = self.conn.execute(
            'INSERT INTO self_iterate_items(run_id, day, section, area, target, title, evidence, change, priority, status, decided_at, '
            'signal, route, scope) VALUES(0,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (studio.today(), section, area, 'mashu/prompts/crew.md', title, '依据', '改法', priority, status, decided_at,
             json.dumps(signal, ensure_ascii=False) if signal else '', route, scope))
        iid = cur.lastrowid
        for k, v in cols.items():
            self.conn.execute(f'UPDATE self_iterate_items SET {k}=? WHERE id=?', (v, iid))
        self.conn.commit()
        return iid

    def row(self, iid):
        return studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE id=?', iid)

    def event(self, kind, ts, level='info', camera_id=None):
        self.conn.executescript(studio.EVENTS_SCHEMA)
        self.conn.execute('INSERT INTO events(ts, kind, level, camera_id, detail) VALUES(?,?,?,?,?)', (ts, kind, level, camera_id, '{}'))
        self.conn.commit()

    def adopt(self, iid, *extra, cam=None):
        return self.cli(cam or self.assistant_cam(), 'self-iterate', 'adopt', str(iid), *extra)


class TestLifecycle(LoopBase):
    """AC1：状态机——没有功能号 / 提交号的采纳被拒；功能合回且线上包含才算「已落实」；之后才验效。"""

    def make_repo_with_commits(self):
        repo = self.make_repo('mashu-core')
        run(repo, 'git', 'config', 'user.email', 't@t')
        run(repo, 'git', 'config', 'user.name', 't')
        first = run(repo, 'git', 'rev-parse', 'HEAD')
        (repo / 'a.txt').write_text('fix\n')
        run(repo, 'git', 'add', 'a.txt')
        run(repo, 'git', 'commit', '-qm', 'fix')
        second = run(repo, 'git', 'rev-parse', 'HEAD')
        self.addCleanup(setattr, studio, 'CONTENT', studio.CONTENT)
        studio.CONTENT = repo
        return repo, first, second

    def test_adopt_without_feature_or_commit_is_rejected(self):
        iid = self.item('补一条测试')
        with self.assertRaises(SystemExit) as cm:
            self.adopt(iid, '--signal', 'event:launch-fail | 下降')
        self.assertIn('功能号或提交号', str(cm.exception))
        self.assertEqual(self.row(iid)['status'], '待定')
        with self.assertRaises(SystemExit) as cm:                                    # 找不到的提交 / 功能
            self.adopt(iid, '--signal', 'event:launch-fail | 下降', '--commit', 'deadbeef1')
        self.assertIn('找不到提交', str(cm.exception))
        with self.assertRaises(SystemExit) as cm:
            self.adopt(iid, '--signal', 'event:launch-fail | 下降', '--feature', '#9999')
        self.assertIn('找不到功能', str(cm.exception))
        self.assertEqual(self.row(iid)['status'], '待定')

    def test_commit_lands_only_when_main_and_live_contain_it(self):
        repo, first, second = self.make_repo_with_commits()
        iid = self.item('小修', area='prompt')
        with mock.patch.object(loop, 'live_sha', return_value=first):               # 线上还是旧版本
            out = self.adopt(iid, '--signal', 'event:launch-fail | 下降', '--commit', second, '--guard-note', '人工看一周')
            self.assertIn('待落实', out)
            self.assertIn('等发布上线', out)
            self.assertIsNone(self.row(iid)['landed_at'])
            self.assertEqual(loop.refresh_landing(self.conn), [])
        with mock.patch.object(loop, 'live_sha', return_value=second):              # 发布后
            self.assertEqual(loop.refresh_landing(self.conn), [iid])
        x = self.row(iid)
        self.assertEqual((x['landed_sha'], x['commit_sha']), (second, second))
        self.assertAlmostEqual(x['landed_at'], time.time(), delta=60)
        self.assertEqual(loop.item_stage(self.conn, x), '已落实')

    def test_harness_item_needs_guard_file_before_verifying(self):
        repo, first, second = self.make_repo_with_commits()
        sig = dict(kind='event', query='slow-tick', expect='降到0')
        iid = self.item('调度器小修', area='harness', signal=sig)
        with mock.patch.object(loop, 'live_sha', return_value=''):
            self.adopt(iid, '--signal', 'event:slow-tick | 降到0', '--commit', second)
        x = self.row(iid)
        self.assertIsNotNone(x['landed_at'])                                          # 代码上线了
        self.assertEqual(loop.item_stage(self.conn, x), '待守护')                       # 但没守护不算落实
        eff = {e['id']: e for e in selfiter.effects(self.conn)}
        self.assertEqual(eff[iid]['verdict'], '待守护')
        self.assertIn('没有守护不算落实', eff[iid]['reason'])
        with self.assertRaises(SystemExit):                                           # 守护文件必须真的存在
            self.cli(self.assistant_cam(), 'self-iterate', 'link', str(iid), '--guard', 'tests/nope.py')
        (repo / 'tests').mkdir()
        (repo / 'tests' / 'test_guard.py').write_text('import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertTrue(True)\n')
        run(repo, 'git', 'add', 'tests')
        run(repo, 'git', 'commit', '-qm', 'guard')
        self.cli(self.assistant_cam(), 'self-iterate', 'link', str(iid), '--guard', 'tests/test_guard.py')
        x = self.row(iid)
        self.assertEqual(loop.item_stage(self.conn, x), '已落实')
        eff = {e['id']: e for e in selfiter.effects(self.conn)}
        self.assertNotIn(eff[iid]['verdict'], ('待守护', '待落实', '待挂号'))          # 现在才开始验效

    def test_guard_red_check_runs_guard_before_fix(self):
        """守护要能复现原问题：在修复提交的父提交上跑必须失败。"""
        repo, first, second = self.make_repo_with_commits()
        (repo / 'tests').mkdir()
        (repo / 'tests' / 'test_guard.py').write_text(
            'import unittest\nfrom pathlib import Path\nclass T(unittest.TestCase):\n'
            '    def test_fix_present(self):\n        self.assertTrue((Path(__file__).resolve().parents[1] / "a.txt").exists())\n')
        run(repo, 'git', 'add', 'tests')
        run(repo, 'git', 'commit', '-qm', 'guard')
        ok, out = loop.run_guard('tests/test_guard.py')
        self.assertTrue(ok, out)                                                      # 修复后通过
        red, why = loop.verify_guard_red('tests/test_guard.py', second)               # 修复前（first）失败 → 能复现
        self.assertTrue(red, why)
        (repo / 'tests' / 'test_trivial.py').write_text('import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n')
        run(repo, 'git', 'add', 'tests')
        run(repo, 'git', 'commit', '-qm', 'trivial')
        red, why = loop.verify_guard_red('tests/test_trivial.py', second)             # 修复前也通过：守护没拦住原问题
        self.assertFalse(red)
        self.assertIn('没拦住', why)

    def test_feature_link_waits_for_feature_done_and_land(self):
        f, key, crew = self.seed()
        num = studio.one(self.conn, 'SELECT num FROM sequences WHERE film_id=? AND key=?', f['id'], key)['num']
        iid = self.item('并进功能', area='prompt', signal=dict(kind='event', query='x', expect='下降'))
        with mock.patch.dict(selfiter._FEAT_FILM, {'麻薯': f['id']}):
            self.adopt(iid, '--signal', 'event:x | 下降', '--feature', f'#{num}', '--guard-note', '人工确认')
        self.assertEqual(self.row(iid)['feature'], f'{f["id"]}#{num}')
        self.assertEqual(loop.item_stage(self.conn, self.row(iid)), '待落实')
        self.assertIn('还没做完', loop.landing(self.conn, self.row(iid))['reason'])
        data = studio.seq_state(f, key)
        for st in data['stages']:
            st.update(status='已完成', updated_at=iso_at(time.time() - 60))
        studio.save_state(f, key, data)
        self.assertEqual(loop.refresh_landing(self.conn), [iid])
        self.assertEqual(loop.item_stage(self.conn, self.row(iid)), '已落实')

    def test_none_signal_needs_manual_confirm_and_self_events_refused(self):
        iid = self.item('无法量化的')
        with self.assertRaises(SystemExit) as cm:
            self.adopt(iid, '--signal', '无', '--commit', head_sha())
        self.assertIn('--guard-note', str(cm.exception))
        self.adopt(iid, '--signal', '无', '--commit', head_sha(), '--guard-note', '一周后看日报有没有再提')
        self.assertEqual(self.row(iid)['status'], '采纳')
        iid2 = self.item('拿自己的事件当信号')
        for bad in ('event:incident | 下降', 'event:selfiter-landed | 下降', 'audit:self-iterate-adopt | 下降', 'msg:自迭代报告 | 下降'):
            with self.subTest(sig=bad), self.assertRaises(SystemExit) as cm:
                self.adopt(iid2, '--signal', bad, '--commit', head_sha())
            self.assertIn('自迭代', str(cm.exception))
        self.assertEqual(self.row(iid2)['status'], '待定')

    def test_signal_never_hit_warns(self):
        iid = self.item('信号拼错了')
        out = self.adopt(iid, '--signal', 'event:no-such-kind-xyz | 下降', '--commit', head_sha(), '--guard-note', '人工')
        self.assertIn('一次都没命中过', out)


class TestRouting(LoopBase):
    """AC2：分流——主脑只处理 route=主脑 的；route=用户 的留给周卡；周卡是一张多题卡，末尾列主脑本周处理的，「推翻」退回待定。"""

    def test_brain_cannot_adopt_user_route_but_can_reject(self):
        user_item = self.item('改守则删一条', route='用户')
        brain_item = self.item('补测试', route='主脑')
        with self.assertRaises(SystemExit) as cm:
            self.adopt(user_item, '--signal', 'event:x | 下降', '--commit', head_sha(), '--guard-note', '人工')
        self.assertIn('route=用户', str(cm.exception))
        self.adopt(brain_item, '--signal', 'event:x | 下降', '--commit', head_sha(), '--guard-note', '人工')
        self.assertEqual(self.row(brain_item)['status'], '采纳')
        self.cli(self.assistant_cam(), 'self-iterate', 'reject', str(user_item), '--note', '事实不成立')   # 不采纳照常
        self.assertEqual(self.row(user_item)['status'], '不采纳')
        self.cli(None, 'self-iterate', 'reset', str(user_item))
        self.cli(self.assistant_cam(), 'self-iterate', 'route', str(user_item), '--route', '主脑')
        self.assertEqual(self.row(user_item)['route'], '主脑')

    def test_model_route_scope_stored_and_defaulted(self):
        rep = dict(summary='s', sessions=[], memory_candidates=[], workflow_candidates=[], followups=[],
                   suggestions=[dict(area='prompt', target='a', title='A 路由主脑', evidence='e', change='c', priority='中', route='主脑', scope='网页'),
                                dict(area='rules', target='守则.md', title='B 没写路由，守则类', evidence='e', change='删一条', priority='中'),
                                dict(area='prompt', target='x', title='C 范围乱写', evidence='e', change='c', priority='低', scope='乱写')])
        self.seed()
        self.set_result(rep)
        self.cli(None, 'self-iterate', 'run')
        by = {x['title'][0]: x for x in studio.rows(self.conn, 'SELECT * FROM self_iterate_items WHERE section="suggestion"')}
        self.assertEqual((by['A']['route'], by['A']['scope']), ('主脑', '网页'))
        self.assertEqual(by['B']['route'], '用户')                                      # 守则类默认走用户
        self.assertEqual(by['C']['scope'], '麻薯')

    def weekly_setup(self):
        u = [self.item(f'方向类 {i}', route='用户', priority='高' if i == 0 else '中') for i in range(3)]
        h1 = self.item('主脑处理的', route='主脑', status='采纳', decided=time.time() - DAY, decided_by='麻薯（主脑）')
        self.conn.execute('UPDATE self_iterate_items SET decided_by="麻薯（主脑）", note="补了测试" WHERE id=?', (h1,))
        self.conn.commit()
        return u, h1

    def test_weekly_card_is_one_multi_question_card_with_handled_list(self):
        u, h1 = self.weekly_setup()
        with mock.patch.object(studio, 'check_questions', lambda d: d, create=True):
            res = loop.make_weekly(self.conn, datetime.datetime.now())
        r = res['report']
        meta = studio.report_meta(r)
        self.assertEqual(r['holder'], 'executive')
        self.assertEqual(len(meta['questions']), 4)                                   # 3 条 + 「主脑已处理」一题
        self.assertEqual(meta['questions'][0]['recommend'], '采纳')                    # 高优先级推荐采纳
        self.assertEqual(meta['questions'][-1]['header'], '主脑本周已处理')
        self.assertIn(f'#{h1}', r['text'])                                           # 末尾列出主脑本周处理的
        self.assertIn('推翻', r['text'])
        self.assertEqual(sorted(i for i in meta['selfiter_weekly']['items'] if i), sorted(u))
        self.assertIsNone(loop.weekly_tick(self.conn, datetime.datetime.now()))           # 同一周不会再发第二张

    def test_weekly_splits_brain_decided_user_approved_and_merged(self):
        """周卡口径：主脑自己定、用户已批由主脑执行、并入的三类各算各的；用户已批的不进「可推翻」那一题。"""
        u = self.item('方向类', route='用户', priority='高')
        t = time.time() - DAY
        brain = [self.item(f'主脑自己判过时 {i}', route='主脑', status='过时', decided=t, decided_by='麻薯（主脑）', note='前提不在了')
                 for i in range(2)]
        brain.append(self.item('主脑判已覆盖', route='主脑', status='已覆盖', decided=t, decided_by='麻薯（主脑）', note='已被 #135 覆盖'))   # 条目号不是卡号
        approved = [self.item('用户批的 A', route='主脑', status='采纳', decided=t, decided_by='麻薯（主脑）', note='用户在 #2571 选 A，并进 #55'),
                    self.item('用户批的 B', route='主脑', status='采纳', decided=t, decided_by='麻薯（主脑）', note='#2593 批准，挂 #53'),
                    self.item('用户批的 C', route='主脑', status='采纳', decided=t, decided_by='麻薯（主脑，用户批复）', note='挂 #53')]
        base = self.item('并入的原条目', route='主脑', status='待定')
        merged = self.item('并入的', route='主脑', status='采纳', decided=t, decided_by='麻薯（主脑）', note='并入原条目', superseded_by=base)
        since = time.time() - 7 * DAY
        self.assertEqual(sorted(x['id'] for x in loop.handled_by_brain(self.conn, since)), sorted(brain))
        self.assertEqual(sorted(x['id'] for x in loop.executed_for_user(self.conn, since)), sorted(approved))
        with mock.patch.object(studio, 'check_questions', lambda d: d, create=True):
            res = loop.make_weekly(self.conn, datetime.datetime.now())
        self.assertEqual(sorted(res['handled']), sorted(brain))
        self.assertEqual(sorted(res['executed']), sorted(approved))
        self.assertNotIn(merged, res['handled'] + res['executed'])
        self.assertIn(f'主脑本周自己处理了 {len(brain)} 条', res['text'])
        self.assertIn(f'另有 {len(approved)} 条是你批过、主脑照办的', res['text'])
        self.assertIn('用户已批，主脑执行', res['text'])
        last = res['questions'][-1]
        self.assertEqual(last['header'], '主脑本周已处理')
        self.assertIn(f'直接处理了 {len(brain)} 条', last['question'])               # 推翻那题只数主脑自己定的
        self.assertEqual(studio.report_meta(res['report'])['selfiter_weekly']['executed'], res['executed'])

    def test_weekly_card_falls_back_to_options_without_multi_question_support(self):
        u, h1 = self.weekly_setup()
        if hasattr(studio, 'check_questions'):
            self.skipTest('主线已有多题卡')
        res = loop.make_weekly(self.conn, datetime.datetime.now())
        r = res['report']
        self.assertEqual(json.loads(r['options']), ['全部按推荐', '全部再放一周'])
        self.cli(None, 'reply', str(r['id']), '--choice', 'A')
        self.assertEqual(loop.apply_weekly(self.conn), [(u[0], '采纳'), (u[1], '再放一周'), (u[2], '再放一周')])
        self.assertEqual(self.row(u[0])['status'], '采纳')
        self.assertEqual(self.row(u[0])['decided_by'], '用户（周卡）')
        self.assertEqual(self.row(u[1])['status'], '待定')
        self.assertEqual(loop.apply_weekly(self.conn), [])                            # 同一张卡只应用一次
        n = studio.rows(self.conn, 'SELECT text FROM messages WHERE text LIKE "%周卡上采纳%"')
        self.assertTrue(n)                                                            # 通知主脑去挂功能号

    def test_weekly_answers_apply_per_question_and_overturn(self):
        u, h1 = self.weekly_setup()
        with mock.patch.object(studio, 'check_questions', lambda d: d, create=True):
            r = loop.make_weekly(self.conn, datetime.datetime.now())['report']
        m = studio.report_meta(r)
        m['answers'] = {'1': dict(question='q', answer='采纳', by_option=True), '2': dict(question='q', answer='不采纳', by_option=True),
                        '3': dict(question='q', answer='再放一周', by_option=True), '4': dict(question='q', answer='有要推翻的', by_option=True)}
        self.conn.execute('UPDATE reports SET meta=?, status="answered", answer="x" WHERE id=?', (json.dumps(m, ensure_ascii=False), r['id']))
        self.conn.commit()
        self.assertEqual(loop.apply_weekly(self.conn), [(u[0], '采纳'), (u[1], '不采纳'), (u[2], '再放一周')])
        self.assertEqual([self.row(i)['status'] for i in u], ['采纳', '不采纳', '待定'])
        self.assertTrue(studio.rows(self.conn, 'SELECT id FROM messages WHERE text LIKE "%要推翻%"'))
        # 推翻主脑的决定：回待定、改走用户分流
        out = self.cli(None, 'self-iterate', 'overturn', str(h1), '--note', '不同意')
        self.assertIn('待定', out)
        x = self.row(h1)
        self.assertEqual((x['status'], x['route']), ('待定', '用户'))
        self.assertIn('用户推翻', x['note'])
        self.assertIn('没有可推翻', self.cli(None, 'self-iterate', 'overturn', str(h1)))        # 已经是待定，不用再推翻

    def test_weekly_tick_runs_once_per_week_in_background(self):
        self.weekly_setup()
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=True, self_iterate_weekly_day='mon', self_iterate_weekly_time='00:00')
        with mock.patch.object(studio, 'check_questions', lambda d: d, create=True):
            out = loop.loop_tick(self.conn)
            self.assertIn('weekly', out)
            self.join_threads()
            self.assertEqual(len(studio.rows(self.conn, 'SELECT id FROM reports WHERE dedupe_key LIKE "selfiter-weekly-%"')), 1)
            self.assertNotIn('weekly', loop.loop_tick(self.conn))                       # 本周已发，不再起


class TestRecurrence(LoopBase):
    """AC3：复发并回原条目，不新建；「复发：」链迁移（先预览）。"""

    def test_recurrence_accumulates_on_original_item(self):
        now = time.time()
        decided = now - 3 * DAY
        for t in (decided - 0.5 * DAY, decided - 1 * DAY, decided - 1.5 * DAY, decided + 0.5 * DAY, decided + 1 * DAY, decided + 2 * DAY):
            self.event('slow-tick', t)
        sig = dict(kind='event', query='slow-tick', expect='下降')
        iid = self.item('慢拍太多', status='采纳', decided=decided, signal=sig, area='harness', feature='mashu#9', landed_at=decided,
                        guard='tests/regressions/done-not-landed', commit_sha='')
        effs = selfiter.effects(self.conn, now)
        self.assertEqual({e['id']: e['verdict'] for e in effs}[iid], '未见效')
        rid = selfiter.claim_run(self.conn, 'manual')
        run_ = selfiter.run_row(self.conn, rid)
        self.assertEqual(selfiter.recurrence_items(self.conn, run_, effs, {iid: '改法只加了提示词，调度器没拦'}), [iid])
        x = self.row(iid)
        self.assertEqual((x['status'], x['priority'], x['recur_count']), ('待定', '高', 1))
        self.assertTrue(x['title'].startswith('复发 ×1 慢拍太多'))
        self.assertIn('为什么上次没生效', x['evidence'])
        self.assertIn('改法只加了提示词', x['evidence'])
        self.assertEqual((x['feature'], x['landed_at']), ('', None))                  # 要重新挂号、重新落实
        n = studio.one(self.conn, 'SELECT COUNT(*) n FROM self_iterate_items')['n']
        # 第二次复发：次数累加，仍是同一条；两次以上转用户分流
        self.conn.execute('UPDATE self_iterate_items SET status="采纳", feature="mashu#10", landed_at=? WHERE id=?', (decided, iid))
        self.conn.commit()
        loop.absorb_recurrence(self.conn, iid, '又发生了 5 次', day=studio.today())
        x = self.row(iid)
        self.assertEqual((x['recur_count'], x['route']), (2, '用户'))
        self.assertTrue(x['title'].startswith('复发 ×2 慢拍太多'))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM self_iterate_items')['n'], n)

    def test_model_written_recurrence_title_is_merged_not_created(self):
        iid = self.item('旧问题', status='采纳', decided=time.time() - 5 * DAY, signal=dict(kind='event', query='nope', expect='下降'),
                        feature='mashu#9', landed_at=time.time() - 4 * DAY)
        rep = dict(summary='s', sessions=[], memory_candidates=[], workflow_candidates=[], followups=[],
                   suggestions=[dict(area='prompt', target='x', title=f'复发：#{iid} 旧问题又出现', evidence='会话 #3 又出现了', change='落到 harness',
                                     priority='高')])
        self.seed()
        self.set_result(rep)
        self.cli(None, 'self-iterate', 'run')
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM self_iterate_items WHERE title LIKE "复发：%"')['n'], 0)
        x = self.row(iid)
        self.assertEqual((x['status'], x['recur_count']), ('待定', 1))
        self.assertIn('会话 #3 又出现了', x['evidence'])

    def chain(self):
        a = self.item('验证码进了对话', status='采纳', decided=time.time() - 10 * DAY)
        b = self.item(f'复发：#{a} 验证码进了对话', status='采纳', decided=time.time() - 6 * DAY)
        c = self.item(f'复发：#{b} 复发：#{a} 验证码进了对话', status='不采纳', decided=time.time() - 3 * DAY)
        d = self.item(f'复发：#{c} 复发：#{b} 复发：#{a} 验证码进了对话', status='待定')
        lone = self.item('复发：#99999 找不到原条目的')
        other = self.item('别的问题')
        return a, b, c, d, lone, other

    def test_migrate_preview_and_apply(self):
        a, b, c, d, lone, other = self.chain()
        before = studio.one(self.conn, 'SELECT COUNT(*) n FROM self_iterate_items')['n']
        r = loop.migrate_recurrence(self.conn, apply=False)
        self.assertEqual((r['groups'], r['members']), (1, 3))
        self.assertEqual(r['orphans'], [lone])
        self.assertEqual(self.row(b)['status'], '采纳')                                 # 预览不改任何东西
        out = self.cli(None, 'self-iterate', 'migrate-recur')
        self.assertIn('确认后加 --apply', out)
        self.cli(None, 'self-iterate', 'migrate-recur', '--apply')
        root = self.row(a)
        self.assertEqual(root['recur_count'], 3)
        self.assertTrue(root['title'].startswith('复发 ×3 验证码进了对话'))
        self.assertEqual(root['status'], '待定')                                       # 最新一条（d）是待定
        self.assertEqual(root['priority'], '高')
        for m in (b, c, d):
            x = self.row(m)
            self.assertEqual((x['status'], x['superseded_by']), ('过时', a))
            self.assertIn(f'#{m}', root['evidence'])                                 # 证据合并
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM self_iterate_items')['n'], before)   # 条目数没变，只是状态
        self.assertEqual(loop.migrate_recurrence(self.conn, apply=True)['groups'], 0)  # 再跑一次什么都不做
        self.assertEqual(self.row(other)['status'], '待定')


class TestVerification(LoopBase):
    """AC4：验效——自产事件、样本不足、只改了提示词、新基线。"""

    def test_sample_threshold_and_observe(self):
        now = time.time()
        decided = now - 3 * DAY
        sig = selfiter.parse_signal('event:slow | 下降')
        for t in (decided - DAY, decided + DAY):                       # 前后各 1 次
            self.event('slow', t)
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now)['verdict'], '看不出')
        sig0 = selfiter.parse_signal('event:slow2 | 降到0')
        for t in (decided - 2 * DAY, decided - DAY):                   # 落实前只有 2 次，之后 0 次：说明不了降到 0
            self.event('slow2', t)
        ev = selfiter.evaluate_signal(self.conn, sig0, decided, now)
        self.assertEqual(ev['verdict'], '看不出')
        self.assertIn('不足', ev['note'])
        self.event('slow2', decided - 2.5 * DAY)                        # 第 3 次 → 降到 0 才算生效
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig0, decided, now)['verdict'], '生效')
        self.event('slow2', decided + 0.5 * DAY)                        # 之后出现 1 次，7 天内：只观察
        ev = selfiter.evaluate_signal(self.conn, sig0, decided, now)
        self.assertEqual(ev['verdict'], '待观察')
        self.assertIn('观察', ev['note'])
        self.event('slow2', decided + 1 * DAY)                          # 第 2 次才判复发
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig0, decided, now)['verdict'], '复发')

    def test_baseline_is_seven_days_by_default(self):
        now = time.time()
        decided = now - 2 * DAY
        sig = selfiter.parse_signal('event:b | 下降')
        for k in range(1, 8):                                          # 落实前 7 天每天 1 次
            self.event('b', decided - k * DAY + 3600)
        ev = selfiter.evaluate_signal(self.conn, sig, decided, now)
        self.assertEqual((ev['before_days'], ev['before']), (7, 7))
        self.assertEqual(ev['rate_before'], 1.0)
        studio.CONFIG_OVERRIDES['self_iterate_baseline_days'] = 3
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now)['before'], 3)

    def test_prompt_only_counts_new_sessions_only(self):
        """只改了提示词：落实之后只数新启动的会话；落实前就在跑的旧会话里出现的问题不算复发。"""
        f, key, crew = self.seed()
        old_cam = crew['id']
        now = time.time()
        decided = now - 3 * DAY
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (decided - DAY, old_cam))
        new_cam = studio.create_camera(self.conn, 'crew', f['id'], key, 'new')['id']
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (decided + DAY, new_cam))
        self.conn.commit()
        for k in range(3):
            self.event('prompt-miss', decided - (k + 1) * 0.5 * DAY, camera_id=old_cam)
        for k in range(3):
            self.event('prompt-miss', decided + (k + 1) * 0.4 * DAY, camera_id=old_cam)      # 旧会话后来又出现 3 次
        sig = selfiter.parse_signal('event:prompt-miss | 降到0')
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now, new_sessions_only=True)['after'], 0)
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now, new_sessions_only=True)['verdict'], '生效')
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now, new_sessions_only=False)['verdict'], '复发')
        for k in range(2):
            self.event('prompt-miss', decided + (k + 1.5) * 0.4 * DAY + DAY, camera_id=new_cam)
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now, new_sessions_only=True)['verdict'], '复发')

    def test_grace_hours_for_non_event_signals(self):
        now = time.time()
        decided = now - 2 * DAY
        sig = selfiter.parse_signal('msg:提示词类问题 | 降到0')
        for k in range(3):
            self.conn.execute('INSERT INTO messages(ts, sender, channel, kind, text) VALUES(?,?,?,?,?)',
                              (iso_at(decided - (k + 1) * 0.5 * DAY), 'crew', 'x', 'chat', f'提示词类问题 {k}'))
        self.conn.execute('INSERT INTO messages(ts, sender, channel, kind, text) VALUES(?,?,?,?,?)',
                          (iso_at(decided + 3600), 'crew', 'x', 'chat', '提示词类问题 旧会话里'))
        self.conn.commit()
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now, new_sessions_only=True)['after'], 0)   # 12 小时宽限内的不算
        self.assertEqual(selfiter.evaluate_signal(self.conn, sig, decided, now)['after'], 1)


class TestReview(LoopBase):
    """AC5：高优先级建议独立复核——只回 成立 / 不成立 / 不确定；前提不成立降级并写原因；预算有日上限。"""

    def fake_call(self, verdict, reason='数字对不上'):
        prompts = []

        def call(prompt):
            prompts.append(prompt)
            out = json.dumps(dict(type='result', subtype='success', is_error=False, result=json.dumps(dict(verdict=verdict, reason=reason), ensure_ascii=False),
                                  total_cost_usd=0.05, usage=dict(input_tokens=10, output_tokens=5)))
            return out, '', 0
        return call, prompts

    def test_premise_false_item_is_downgraded_with_reason(self):
        iid = self.item('前提可疑的高优先级', priority='高')
        self.conn.execute('UPDATE self_iterate_items SET evidence="重启 12 次", change="我的改法和推理" WHERE id=?', (iid,))
        self.conn.commit()
        call, prompts = self.fake_call('不成立', '素材里重启只有 3 次')
        res = loop.review_new_items(self.conn, 0, '素材原文：重启 3 次', call)
        self.assertEqual(res, [])                                     # run_id=0 → 本函数按 run_id 取，这里直接复核
        x = self.row(iid)
        v, why = loop.review_item(self.conn, x, '素材原文：重启 3 次', call)
        self.assertEqual(v, '不成立')
        x = self.row(iid)
        self.assertEqual(x['priority'], '中')
        self.assertIn('前提存疑', x['evidence'])
        self.assertIn('素材里重启只有 3 次', x['evidence'])
        self.assertTrue(x['review'].startswith('不成立'))
        self.assertIn('重启 12 次', prompts[-1])                       # 复核看得到标题和依据 + 素材
        self.assertNotIn('我的改法和推理', prompts[-1])                  # 看不到提建议方的改法
        self.assertTrue(studio.one(self.conn, 'SELECT id FROM usage WHERE role="self-iterate-review"'))

    def test_review_runs_after_daily_report_for_high_items_only(self):
        studio.CONFIG_OVERRIDES['self_iterate_review_enabled'] = True
        calls = []
        with mock.patch.object(loop, 'call_review', side_effect=lambda p: calls.append(p) or self.fake_call('成立')[0](p)):
            self.seed()
            self.cli(None, 'self-iterate', 'run')
        self.assertEqual(len(calls), 1)                                # REPORT 里只有 1 条高优先级
        x = studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE priority="高"')
        self.assertTrue(x['review'].startswith('成立'))
        self.assertEqual(x['priority'], '高')

    def test_unsure_keeps_priority_error_keeps_item_and_daily_cap(self):
        a = self.item('不确定的', priority='高')
        v, _ = loop.review_item(self.conn, self.row(a), 'm', self.fake_call('不确定', '素材不全')[0])
        self.assertEqual((v, self.row(a)['priority']), ('不确定', '高'))
        self.assertIn('复核·不确定', self.row(a)['evidence'])
        b = self.item('复核出错的', priority='高')

        def boom(p):
            raise FileNotFoundError('claude')
        v, why = loop.review_item(self.conn, self.row(b), 'm', boom)
        self.assertIsNone(v)
        self.assertEqual((self.row(b)['priority'], self.row(b)['review']), ('高', None))
        studio.CONFIG_OVERRIDES['self_iterate_review_daily_usd'] = 0.05                 # 今天已用 0.05 → 到上限
        v, why = loop.review_item(self.conn, self.row(b), 'm', self.fake_call('成立')[0])
        self.assertIsNone(v)
        self.assertIn('日上限', why)

    def test_parse_review_variants(self):
        self.assertEqual(loop.parse_review('{"verdict": "成立", "reason": "对得上"}'), ('成立', '对得上'))
        self.assertEqual(loop.parse_review('说明一下 ```json\n{"verdict":"不成立","reason":"x"}\n```')[0], '不成立')
        self.assertEqual(loop.parse_review('我觉得不成立')[0], '不成立')
        self.assertEqual(loop.parse_review('乱七八糟')[0], '不确定')


class TestLedgerAndSubtraction(LoopBase):
    """AC6、6b：规则台账列出每条规则并标出久没触发的；减法候选每周生成并走同一套分流；局部改规则。"""

    def write_rules(self):
        empty = self.tmp / 'prompts'
        empty.mkdir(exist_ok=True)
        self.addCleanup(setattr, studio, 'PROMPTS', studio.PROMPTS)
        studio.PROMPTS = empty                                          # 各角色提示词也进台账，测试里只看 docs/memory 里写的
        studio.MEMORY.mkdir(parents=True, exist_ok=True)
        (studio.MEMORY / '守则.md').write_text(
            '---\nname: x\n---\n# 守则\n- 重启服务前先用 `mashu-dev release --dry-run` 演练一遍，通过再发布，不要直接重启\n'
            '- 提交前只暂存自己改的文件，不用 git add -A 和全量提交，避免带上别人的改动\n'
            '- 提交前只暂存自己改的文件，不要用 git add -A 和全量提交，避免带上别人的改动\n'
            '- 短\n  - 缩进的子项不算一条\n- 汇报用中文写，先给结论再说细节，没有可测的词也要进台账\n')
        (studio.MEMORY / '用户.md').write_text('- 用户喜欢直接看到结果而不是长文档\n')

    def test_ledger_lists_each_rule_and_marks_stale(self):
        self.write_rules()
        r = selfiter_ledger.sync_rules(self.conn)
        self.assertEqual(r['total'], 5)                                # 短的、缩进的不算
        rules = studio.rows(self.conn, 'SELECT * FROM self_iterate_rules ORDER BY file, text')
        self.assertTrue(all(x['id'] and x['file'] for x in rules))
        old = time.time() - 60 * DAY
        self.conn.execute('UPDATE self_iterate_rules SET first_seen=?', (old,))
        self.conn.commit()
        selfiter_ledger.refresh_hits(self.conn)
        stale = {x['text'][:12] for x in selfiter_ledger.stale_rules(self.conn)}
        self.assertTrue(any('重启服务前先用' in t for t in stale))     # 可测（有 `mashu-dev release --dry-run`）且 30 天没出现
        self.assertFalse(any('汇报用中文' in t for t in stale))        # 没有可测的词：不判没触发
        # 有人提到它 → 触发过
        self.conn.execute('INSERT INTO messages(ts, sender, channel, kind, text) VALUES(?,?,?,?,?)',
                          (iso_at(time.time() - DAY), 'crew', 'x', 'chat', '我先跑了 mashu-dev release --dry-run'))
        self.conn.commit()
        selfiter_ledger.refresh_hits(self.conn)
        self.assertFalse(any('重启服务前先用' in x['text'] for x in selfiter_ledger.stale_rules(self.conn)))
        text = self.cli(None, 'self-iterate', 'ledger')
        self.assertIn('规则台账', text)
        self.assertIn('rules_items', text)

    def test_duplicates_and_subtraction_items_go_through_triage(self):
        self.write_rules()
        selfiter_ledger.sync_rules(self.conn)
        old = time.time() - 60 * DAY
        self.conn.execute('UPDATE self_iterate_rules SET first_seen=?', (old,))
        self.conn.commit()
        dups = selfiter_ledger.duplicate_rules(self.conn)
        self.assertEqual(len(dups), 1)
        out = selfiter_ledger.subtraction_candidates(self.conn, create=True)
        self.assertTrue(out)
        items = studio.rows(self.conn, 'SELECT * FROM self_iterate_items WHERE source="减法"')
        self.assertEqual(len(items), len(out))
        self.assertTrue(all(x['route'] == '用户' and x['status'] == '待定' and x['area'] == 'rules' for x in items))
        self.assertTrue(any('重复规则' in x['title'] for x in items))
        again = selfiter_ledger.subtraction_candidates(self.conn, create=True)         # 同一件事 60 天内不重复提
        self.assertEqual([c['title'] for c in again if c['title'] in {x['title'] for x in items}], [])

    def test_weekly_includes_subtraction_questions(self):
        self.write_rules()
        selfiter_ledger.sync_rules(self.conn)
        self.conn.execute('UPDATE self_iterate_rules SET first_seen=?', (time.time() - 60 * DAY,))
        self.conn.commit()
        with mock.patch.object(studio, 'check_questions', lambda d: d, create=True):
            res = loop.make_weekly(self.conn, datetime.datetime.now())
        self.assertTrue(res)
        self.assertIn('减法', res['text'])
        self.assertTrue(any(x['source'] == '减法' for x in studio.rows(
            self.conn, f'SELECT source FROM self_iterate_items WHERE id IN ({",".join(str(i) for i in res["items"])})')))

    def test_rules_cap_requires_replacing_an_old_rule(self):
        self.write_rules()
        studio.CONFIG_OVERRIDES['context_budget'] = dict(rules_items=2)
        selfiter_ledger.sync_rules(self.conn)
        iid = self.item('加一条守则', area='rules', route='主脑')
        self.conn.execute('UPDATE self_iterate_items SET target="docs/memory/守则.md" WHERE id=?', (iid,))
        self.conn.commit()
        with self.assertRaises(SystemExit) as cm:
            self.adopt(iid, '--signal', 'event:x | 下降', '--commit', head_sha(), '--guard', 'tests/test_studio.py')
        self.assertIn('超过上限', str(cm.exception))
        self.adopt(iid, '--signal', 'event:x | 下降', '--commit', head_sha(), '--guard', 'tests/test_studio.py', '--replaces', 'abc123')
        self.assertIn('替换规则 abc123', self.row(iid)['note'])

    def test_rule_edit_is_line_level_only(self):
        self.write_rules()
        boss = self.assistant_cam()
        p = studio.MEMORY / '守则.md'
        before = p.read_text()
        self.cli(boss, 'self-iterate', 'rule', 'add', '--file', '守则.md', '--text', '新增的一条规则，写在最后一个条目后面')
        self.assertIn('新增的一条规则', p.read_text())
        with self.assertRaises(SystemExit) as cm:                                    # 命中多行：拒绝，不猜
            self.cli(boss, 'self-iterate', 'rule', 'archive', '--file', '守则.md', '--match', '提交前只暂存')
        self.assertIn('恰好命中一行', str(cm.exception))
        self.cli(boss, 'self-iterate', 'rule', 'edit', '--file', '守则.md', '--match', '汇报用中文', '--text', '汇报用中文，先给结论')
        self.assertIn('- 汇报用中文，先给结论', p.read_text())
        self.cli(boss, 'self-iterate', 'rule', 'archive', '--file', '守则.md', '--match', '新增的一条规则')
        self.assertNotIn('新增的一条规则', p.read_text())
        self.assertIn('新增的一条规则', (studio.MEMORY / 'archive' / '规则存档.md').read_text())
        lines_before = before.splitlines()
        lines_after = p.read_text().splitlines()
        self.assertEqual(len(lines_after), len(lines_before))                          # 只动了一行，其余原样
        self.assertEqual([l for l in lines_before if '汇报用中文' not in l], [l for l in lines_after if '汇报用中文' not in l])
        crew = self.cam(self.seed()[2]['id'])
        with self.assertRaises(SystemExit):
            self.cli(crew, 'self-iterate', 'rule', 'add', '--file', '守则.md', '--text', '执行者不能改')


class TestRegressionScenes(LoopBase):
    """AC6b：tests/regressions 里至少 5 个真实事故场景，每个连跑 N 次都通过（pass^N）。"""

    def test_at_least_five_real_incident_scenes_declared(self):
        scenes = selfiter_regress.load_scenes(Path(__file__).resolve().parents[1])
        self.assertGreaterEqual(len(scenes), 5)
        ids = {s['id'] for s in scenes}
        for need in ('done-not-landed', 'duplicate-cards', 'release-health-slow', 'english-reply', 'gateway-sigterm'):
            self.assertIn(need, ids)
        for s in scenes:
            self.assertTrue(s.get('incident') and s.get('fixed_in') and (s.get('tests') or s.get('replay')), s['id'])

    def test_pass_power_n_semantics(self):
        """通过一次不算：必须每次都过；失败立即停止；场景目录自带重放脚本也能跑。"""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, root, True)
        (root / 'mashu').mkdir()
        (root / 'tests' / 'regressions' / 'flaky').mkdir(parents=True)
        (root / 'tests' / 'regressions' / 'good').mkdir(parents=True)
        counter = root / 'count'
        (root / 'tests' / 'regressions' / 'flaky' / 'replay.py').write_text(
            'import unittest\nfrom pathlib import Path\nclass T(unittest.TestCase):\n    def test_x(self):\n'
            f'        p = Path({str(counter)!r}); n = int(p.read_text()) + 1 if p.exists() else 1; p.write_text(str(n))\n'
            '        self.assertNotEqual(n, 2)\n')
        (root / 'tests' / 'regressions' / 'flaky' / 'scene.json').write_text(json.dumps(dict(id='flaky', replay='replay.py', incident='x', fixed_in='y')))
        (root / 'tests' / 'regressions' / 'good' / 'replay.py').write_text('import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n')
        (root / 'tests' / 'regressions' / 'good' / 'scene.json').write_text(json.dumps(dict(id='good', replay='replay.py', incident='x', fixed_in='y')))
        res = {r['id']: r for r in selfiter_regress.run_all(None, times=3, root=root)}
        self.assertTrue(res['good']['ok'])
        self.assertEqual(res['good']['passed'], 3)
        self.assertFalse(res['flaky']['ok'])                                         # 第 2 次失败 → 不算通过
        self.assertEqual(res['flaky']['passed'], 1)

    def test_every_declared_scene_points_at_existing_tests(self):
        """场景指向的测试没被改名 / 删掉：每个 id 都能加载成至少一个用例。
        #59：不再在子进程里把它们重跑一遍（全量里本来就跑；连跑 pass^3 用 mashu self-iterate regress，交接里记结果）。"""
        root = Path(__file__).resolve().parents[1]
        loader = unittest.TestLoader()
        for s in selfiter_regress.load_scenes(root):
            ids = list(s.get('tests') or [])
            self.assertTrue(ids or s.get('replay'), s['id'])
            for tid in ids:
                with self.subTest(scene=s['id'], test=tid):
                    suite = loader.loadTestsFromName(tid)
                    self.assertEqual(suite.countTestCases(), 1)
                    self.assertFalse(loader.errors, loader.errors)

    def test_red_scene_marks_linked_item_as_recurred(self):
        sig = dict(kind='event', query='x', expect='下降')
        iid = self.item('挂了回归场景的', status='采纳', decided=time.time() - 3 * DAY, signal=sig, area='harness', feature='mashu#9',
                        landed_at=time.time() - 2 * DAY, guard='tests/regressions/done-not-landed')
        studio.meta_set(self.conn, 'selfiter_regress_last', json.dumps(dict(at=time.time(), times=3, results=[dict(id='done-not-landed', ok=False, passed=1, runs=3, out='boom')])))
        eff = {e['id']: e for e in selfiter.effects(self.conn)}
        self.assertEqual(eff[iid]['verdict'], '复发')
        self.assertIn('守护', eff[iid]['reason'])
        with mock.patch.object(selfiter_regress, 'root_dir', return_value=Path(__file__).resolve().parents[1]):
            self.assertIn('失败', selfiter_regress.section_text(self.conn))


class TestSourcesPlaceholderAndApi(LoopBase):
    def test_sources_placeholder_returns_empty_and_failures_do_not_break_material(self):
        import selfiter_sources
        secs = selfiter_sources.sections(self.conn, 0, '')     # #56 合回后是真实现：返回 [(优先级, 文字, 最大字数)]
        self.assertIsInstance(secs, list)
        for pri, txt, cap in secs:
            self.assertIsInstance(pri, int)
            self.assertTrue(txt.startswith('## '))
            self.assertGreater(cap, 0)
        self.seed()
        with mock.patch.object(selfiter_sources, 'sections', side_effect=RuntimeError('boom')):
            text, active = selfiter.collect_material(self.conn)
        self.assertTrue(active)
        with mock.patch.object(selfiter_sources, 'sections', return_value=[(5, '## 外部来源节\n- 网页埋点：X', 2000)]):
            text, _ = selfiter.collect_material(self.conn)
        self.assertIn('网页埋点：X', text)
        self.assertIn('回归场景', text)
        self.assertIn('规则台账', text)

    def test_api_board_groups_items_by_stage_with_scope(self):
        a = self.item('待定的', scope='网页')
        b = self.item('没挂号的', status='采纳', decided=time.time(), scope='网关')
        c = self.item('等落实的', status='采纳', decided=time.time(), feature='mashu#9999')
        d = self.item('关闭的', status='不采纳', decided=time.time())
        data = selfiter.api_data(self.conn, '')
        by = {x['id']: x for x in data['board']}
        self.assertEqual(by[a]['stage'], '待定')
        self.assertEqual(by[b]['stage'], '待挂号')
        self.assertEqual(by[c]['stage'], '待落实')
        self.assertEqual(by[d]['stage'], '已关闭')
        self.assertIn('网页', data['scopes'])
        self.assertEqual(data['stage_counts']['待挂号'], 1)
        self.assertIn('ledger', data)
        self.assertIn('regress', data)
        self.assertEqual(self.cli(None, 'self-iterate', 'list', '--scope', '网页').count('#'), 1)
        self.assertIn('没挂号的', self.cli(None, 'self-iterate', 'list', '--stage', '待挂号', '--days', '3'))

    def test_unlinked_adopted_item_reported_not_verified(self):
        iid = self.item('采纳了没人落实', status='采纳', decided=time.time() + 1, signal=dict(kind='event', query='x', expect='下降'))
        effs = {e['id']: e for e in selfiter.effects(self.conn)}
        self.assertEqual(effs[iid]['verdict'], '待挂号')
        self.assertIn('没挂功能号', selfiter.effect_line(effs[iid]))
        self.assertIn('待挂号', selfiter.sec_effects(self.conn))


if __name__ == '__main__':
    unittest.main()
