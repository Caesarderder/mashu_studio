"""测试 2026-11-30 自迭代批改（#76/#77/#78/#79/#80/#83/#84/#85/#86）与 #622 parallel_commit_guard 性能修复。"""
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
import selfiter  # noqa: E402
from test_budget_stale_archive import _git_init, _git_commit  # noqa: E402


def _iso_at(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


class SelfIter1130Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-1130-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _git_commit(self.repo, 'README.md', '# proj\n', 'init')

        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio._GIT_REPOS_CACHE.clear()
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._GIT_DISK['loaded'] = False
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(
            notify=False,
            default_session_budget=80_000_000,
            default_feature_budget=0,
            user_ask_remind_minutes=120,
            auto_archive_hours=24,
            strict_checks=False,
        )
        self.conn = studio.db()
        selfiter.ensure_tables(self.conn)
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')

    def tearDown(self):
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        studio._GIT_REPOS_CACHE.clear()
        studio._FEATURE_COMMITS_CACHE.clear()
        studio._GIT_DISK['loaded'] = False
        self.tmp.cleanup()

    def _make_done_old(self, f, key, hours_ago=30):
        old_ts = time.time() - hours_ago * 3600
        old_iso = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(old_ts))
        st = studio.seq_state(f, key)
        st['stages'][0]['status'] = '已完成'
        st['stages'][0]['updated_at'] = old_iso
        st['updated_at'] = old_iso
        sp = studio.state_path(f, key)
        sp.write_text(json.dumps(st, ensure_ascii=False, indent=2))
        return old_ts, old_iso


class TestParallelCommitGuardPerf(SelfIter1130Base):
    """#622：parallel_commit_guard 不遍历无关项目，只查相关执行者并复用 feature_git_repos 缓存（deep=False）。"""

    def test_skips_unrelated_projects_and_uses_shallow_disk_cache(self):
        other_repo = self.base / 'other_proj'
        _git_init(other_repo)
        _git_commit(other_repo, 'a.txt', 'a\n', 'init')
        f_other, _ = studio.greenlight(self.conn, str(other_repo), 'other', '其他项目')

        # 在 unrelated 项目里放 2 个活跃执行者
        _, ok1, oc1 = studio.pitch(self.conn, 'other', 'o1', '无关功能1')
        _, ok2, oc2 = studio.pitch(self.conn, 'other', 'o2', '无关功能2')
        self.conn.execute('UPDATE cameras SET state="running" WHERE id IN (?,?)', (oc1['id'], oc2['id']))
        self.conn.commit()

        # 当前项目只有 1 个执行者
        f, k1, c1 = studio.pitch(self.conn, 'demo', 'd1', '本仓功能1')
        self.conn.execute('UPDATE cameras SET state="running" WHERE id=?', (c1['id'],))
        self.conn.commit()
        c1 = studio.camera(self.conn, c1['id'])

        calls = []
        orig = studio.feature_git_repos

        def spy(f_arg, key_arg, deep=True):
            calls.append((f_arg['id'], key_arg, deep))
            return orig(f_arg, key_arg, deep=deep)

        with mock.patch.object(studio, 'feature_git_repos', side_effect=spy):
            t0 = time.monotonic()
            denied = studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "[demo#1] single"')
            elapsed = time.monotonic() - t0
        self.assertIsNone(denied)
        self.assertLess(elapsed, 1.5)
        # 绝不扫描无关项目 other，且只用 deep=False
        self.assertTrue(all(fid == 'demo' for fid, _, _ in calls))
        self.assertTrue(all(deep is False for _, _, deep in calls))
        # 缓存文件已写入 state/cache/feature-git.json
        cache_file = self.home / 'cache' / 'feature-git.json'
        self.assertTrue(cache_file.is_file())

        # 同仓第二个活跃执行者出现：拦裸 commit，放行带路径 commit
        _, k2, c2 = studio.pitch(self.conn, 'demo', 'd2', '本仓功能2')
        self.conn.execute('UPDATE cameras SET state="running" WHERE id=?', (c2['id'],))
        self.conn.commit()
        calls.clear()
        with mock.patch.object(studio, 'feature_git_repos', side_effect=spy):
            denied2 = studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "[demo#1] bare"')
        self.assertIsNotNone(denied2)
        self.assertTrue(all(fid == 'demo' and deep is False for fid, _, deep in calls))
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "[demo#1] ok" -- README.md'))


class TestWfCloseReview(SelfIter1130Base):
    """#76：wf 结单待审或刚被打回时保持「等结单审核」、不自动归档、打回通知子脑。"""

    def test_close_pending_bounce_notify_producer_and_approve(self):
        f, key, cam = studio.pitch(self.conn, 'demo', '1089-wf', '工单结单测试')
        st = studio.seq_state(f, key)
        st['adapter'] = {'kind': 'wf', 'ticket': 1089}
        studio.save_state(f, key, st)
        self.conn.execute('UPDATE cameras SET state="idle", pane="%1", last_active=100, last_stop=200 WHERE id=?', (cam['id'],))
        self.conn.commit()
        cam = studio.camera(self.conn, cam['id'])

        # 1) 适配器 on_idle 返回「已提交结单请求（等主脑审查）」→ 状态保持「等结单审核」
        studio.apply_idle_action(self.conn, f, cam, dict(
            action='done', note='#1089 已提交结单请求（等主脑审查），执行者自动收工，功能标为完成'))
        st_after = studio.seq_state(f, key)
        self.assertTrue(studio.seq_close_pending(st_after))
        self.assertEqual(st_after['close_review']['status'], 'pending')

        data = studio.status_data(self.conn)
        seq_v = next(s for s in data['films'][0]['sequences'] if s['key'] == key)
        self.assertEqual((seq_v['status'], seq_v['status_label']), ('close_pending', '等结单审核'))

        # 超过 24h 且已有 sequence-done 也不自动归档，一键归档也跳过
        self._make_done_old(f, key, hours_ago=30)
        sd = studio.create_report(self.conn, 'sequence-done', None, 'demo', key, '完成', summary='完成', holder='digest')
        studio.close_report(self.conn, sd['id'], '', 'digest', status='closed')
        self.assertEqual(studio.auto_archive_tick(self.conn), [])
        self.assertIn('没有可归档', studio.archive_all_done(self.conn, 'demo'))

        # 2) 主脑打回结单请求 → 通知子脑、不盲目拉起执行者、保持等结单审核、记录 close-review-bounced
        studio.apply_adapter_result(self.conn, f, dict(sync=dict(messages=[
            dict(key=key, text='[工单 #1089] 主脑打回了结单请求 #1089/req/25：服务未上线')
        ])))
        st_b = studio.seq_state(f, key)
        self.assertEqual((st_b['close_review']['status'], st_b['close_review']['bounces']), ('bounced', 1))
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%结单打回%"')
        self.assertEqual(len(p_msgs), 1)
        self.assertIn('等结单审核', p_msgs[0]['text'])
        crew_wake = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND text LIKE "%打回了结单请求%"', f'crew:demo/{key}')
        self.assertEqual(len(crew_wake), 0)
        ev_b = studio.one(self.conn, 'SELECT * FROM events WHERE kind="close-review-bounced" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(ev_b)
        self.assertEqual(json.loads(ev_b['detail'])['bounces'], 1)

        # 第二次打回提醒子脑不要盲目重提第三次
        studio.apply_adapter_result(self.conn, f, dict(sync=dict(messages=[
            dict(key=key, text='[工单 #1089] 主脑打回了结单请求 #1089/req/27：仍有未决请求')
        ])))
        p_msgs2 = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%连续被打回 2 次%"')
        self.assertEqual(len(p_msgs2), 1)

        # 3) 主脑正式结单 → 清除等结单审核，恢复可归档
        studio.apply_adapter_result(self.conn, f, dict(sync=dict(messages=[
            dict(key=None, text='#1089 主脑已结单（#1089/req/28）：验收通过')
        ])))
        st_ok = studio.seq_state(f, key)
        self.assertFalse(studio.seq_close_pending(st_ok))
        self.assertEqual(st_ok['close_review']['status'], 'approved')
        self._make_done_old(f, key, hours_ago=30)
        self.assertEqual(studio.auto_archive_tick(self.conn), [f'demo/{key}'])


class TestUnifiedBudgetValidation(SelfIter1130Base):
    """#77：new-feature/pitch 与所有拉起会话路径共用 validate_feature_budget；信号阈值动态读 default_session_budget。"""

    def test_pitch_sets_default_total_and_all_launch_paths_enforce_same_validator(self):
        # 1) 缺 --budget 开功能时写入明确的默认合计预算并在开工卡上展示
        prod = studio.create_camera(self.conn, 'producer', 'demo', None, 'hi')
        f, key, cam = studio.pitch(self.conn, 'demo', 'no-budget-line', '小需求', title='默认预算测试',
                                   by=prod, plan='# 方案\n不写预算行。\n')
        self.assertIsNone(cam)
        st = studio.seq_state(f, key)
        self.assertNotIn('session', st['budget'])   # 单会话预算已取消（12-02）
        self.assertEqual(st['budget']['total'], studio.DEFAULT_BUDGET_BY_KIND['doc'])   # #175：「小需求」算调研/文档类，默认 2000 万
        self.assertTrue(st['budget'].get('default_total'))
        self.assertTrue(studio.validate_feature_budget(st)[0])
        r = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', key)
        self.assertIn('2000 万（默认）', r['text'])

        # 2) 网页直开（by=None）同样写入完整结构化预算（不会出现 mashu #22-#24 的 total=None）
        _, wk, _ = studio.pitch(self.conn, 'demo', 'web-feat', '网页新功能')
        wst = studio.seq_state(f, wk)
        self.assertEqual(wst['budget']['total'], studio.DEFAULT_BUDGET_BY_KIND['doc'])
        self.assertTrue(studio.validate_feature_budget(wst)[0])

        # 3) 模拟旧功能 total=None（如历史网页开的 #22-#24）→ 统一校验拦截所有拉起路径
        wst['budget'] = {'total': None}
        studio.save_state(f, wk, wst)
        ok, why = studio.validate_feature_budget(wst)
        self.assertFalse(ok)
        self.assertIn('合计', why)

        # 结束已有执行者后，验证 request_crew / fresh_session / relaunch / apply_idle_action(continue) 全部拦截
        old_c = studio.active_crew(self.conn, 'demo', wk)
        studio.end_camera(self.conn, old_c['id'], 'cut')
        with self.assertRaises(ValueError):
            studio.request_crew(self.conn, f, wk, '继续')
        with self.assertRaises(ValueError):
            studio.fresh_session(self.conn, f'demo/{wk}')

        # relaunch 不绕过
        fake_c = dict(old_c, state='idle', wrap_reason='上下文交接')
        with mock.patch.object(studio, 'wrote_handoff', return_value=True):
            self.assertIsNone(studio.relaunch(self.conn, fake_c))
        self.assertIsNone(studio.active_crew(self.conn, 'demo', wk))

        # apply_idle_action(continue) 不绕过
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, stage_no, state, pane, started_at, last_active, last_stop, updated) '
            'VALUES("crew","demo",?,"雨天",1,"idle","%9",10,100,200,?)', (wk, time.time()))
        self.conn.commit()
        live_c = studio.camera(self.conn, cur.lastrowid)
        studio.apply_idle_action(self.conn, f, live_c, dict(action='continue', note='交班', prompt='下一棒'))
        self.assertIsNone(studio.active_crew(self.conn, 'demo', wk))

    def test_signal_reads_default_session_budget_dynamically_and_migrates_28_45_60(self):
        now = time.time()
        self.conn.executescript(studio.EVENTS_SCHEMA)
        # 5000 万 token 的会话：阈值 3000 万时命中，阈值 8000 万时不命中
        self.conn.execute('INSERT INTO events(ts, kind, level, role, detail) VALUES(?,?,?,?,?)',
                          (now - 3600, 'session-end', 'info', 'crew', json.dumps({'tokens': 50_000_000})))
        self.conn.execute('INSERT INTO events(ts, kind, level, role, detail) VALUES(?,?,?,?,?)',
                          (now - 1800, 'session-end', 'info', 'crew', json.dumps({'tokens': 95_000_000})))
        self.conn.commit()
        sig = selfiter.parse_signal(
            "sql:SELECT ts FROM events WHERE kind='session-end' AND role='crew' "
            "AND json_extract(detail,'$.tokens')>{{default_session_budget}} | 下降"
        )
        studio.CONFIG_OVERRIDES['default_session_budget'] = 80_000_000
        self.assertEqual(len(selfiter.signal_times(self.conn, sig)), 1)
        studio.CONFIG_OVERRIDES['default_session_budget'] = 30_000_000
        self.assertEqual(len(selfiter.signal_times(self.conn, sig)), 2)

        # 验证安全迁移把精确匹配的 #28/#45/#60 信号从 >30000000 迁成 >{{default_session_budget}}
        old_sig = json.dumps(dict(
            kind='sql',
            query="SELECT ts FROM events WHERE kind='session-end' AND role='crew' AND json_extract(detail,'$.tokens')>30000000",
            expect='下降',
        ), ensure_ascii=False)
        for iid, title in ((28, '执行者因计费余额耗尽静默停滞，且开工审批没有预算上限'),
                           (45, '复发：#28 超 3000 万 token 的会话翻倍'),
                           (60, '复发：#28 超 3000 万 token 的会话仍在出现')):
            self.conn.execute(
                'INSERT INTO self_iterate_items(id, run_id, day, section, area, target, title, evidence, change, priority, status, signal) '
                'VALUES(?,0,?,?,?,?,?,?,?,?,?,?)',
                (iid, studio.today(), 'suggestion', 'harness', 'studio.py', title, 'e', 'c', '高', '采纳', old_sig),
            )
        self.conn.commit()
        selfiter.migrate_known_items(self.conn)
        for iid in (28, 45, 60):
            s = studio.one(self.conn, 'SELECT signal FROM self_iterate_items WHERE id=?', iid)['signal']
            self.assertIn('{{default_session_budget}}', s)
            self.assertNotIn('30000000', s)


class TestCardStaleNotifyEvent(SelfIter1130Base):
    """#78：每次 2 小时阻塞提醒写 card-stale-notify 事件（卡号、功能、卡类型），停空闲执行者也记进去；验效分类。"""

    def test_stale_notify_records_per_card_fields_and_autostop_and_audit(self):
        now = 1_800_000_000.0
        old = now - 3 * 3600
        f, key, cam = studio.pitch(self.conn, 'demo', 'stale-ev', '阻塞事件测试')
        self.conn.execute('UPDATE cameras SET state="idle", pane="%1", last_active=?, last_stop=? WHERE id=?',
                          (old - 10, old, cam['id']))
        self.conn.commit()
        cam = studio.camera(self.conn, cam['id'])

        r_human = studio.create_report(self.conn, 'ask', cam, 'demo', key, '请完成 2FA',
                                       summary='需要真人 2FA', holder='executive', need='executive', meta={'human': True})
        r_muted = studio.create_report(self.conn, 'gate', None, 'demo', None, '静默的卡',
                                       summary='稍后看的卡', options=['批准', '取消'], gate='kickoff', holder='executive')
        r_miss = studio.create_report(self.conn, 'gate', None, 'demo', None, '假装漏提醒',
                                      summary='漏提醒的卡', options=['批准', '取消'], gate='kickoff', holder='executive')
        for rid in (r_human['id'], r_muted['id'], r_miss['id']):
            self.conn.execute('UPDATE reports SET created_at=?, holder_since=? WHERE id=?', (old, old, rid))
        self.conn.execute('UPDATE reports SET status="muted", closed_at=? WHERE id=?', (now, r_muted['id']))
        # r_miss 先设为已结案且未记事件，模拟漏提醒场景
        self.conn.execute('UPDATE reports SET status="answered", closed_at=? WHERE id=?', (now, r_miss['id']))
        self.conn.commit()

        with mock.patch.object(studio, 'mac_notify'), \
             mock.patch.object(studio, 'bg_tasks_of', return_value=[]), \
             mock.patch.object(studio, 'alive_panes', return_value=set()):
            res = studio.triage_reports(self.conn, notify_remind=True, now=now)
        self.assertEqual(res['auto_stopped'], 1)

        ev = studio.one(self.conn, 'SELECT * FROM events WHERE kind="card-stale-notify" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(ev)
        self.assertEqual((ev['film_id'], ev['seq_key']), ('demo', key))
        det = json.loads(ev['detail'])
        self.assertEqual(det['card_id'], r_human['id'])
        self.assertEqual(det['feature'], f'demo/{key}')
        self.assertEqual(det['card_type'], 'human')
        self.assertTrue(det['auto_stopped'])
        self.assertEqual(det['stopped_crew'], cam['name'])

        # 验效分类：r_human=notified，r_muted=deferred，r_miss=missed
        audit = selfiter.stale_card_audit(self.conn, old - 60, now=now)
        self.assertIn(r_human['id'], audit['notified'])
        self.assertIn(r_muted['id'], audit['deferred'])
        self.assertIn(r_miss['id'], audit['missed'])


class TestSelfIterSupersededBy(SelfIter1130Base):
    """#79：往期条目支持 superseded_by，被接替条目从接替条目落实时间起算（#40→#47，#61 关联）。"""

    def test_superseded_by_uses_target_decided_time_and_cli(self):
        now = time.time()
        day = 86400
        sig_40 = json.dumps(dict(
            kind='sql',
            query="SELECT ts FROM messages WHERE sender='executive' AND trim(text) GLOB '[0-9][0-9][0-9][0-9][0-9][0-9]'",
            expect='降到0',
        ), ensure_ascii=False)
        sig_47 = json.dumps(dict(
            kind='sql',
            query="SELECT ts FROM messages WHERE sender='executive' AND length(trim(text))<=40 AND text GLOB '*[0-9][0-9][0-9][0-9][0-9][0-9]*'",
            expect='降到0',
        ), ensure_ascii=False)
        # 1) 通用条目 #100 / #101：未关联前 #100 判复发；经 CLI supersede 关联后从 #101 落实时间起算 → 生效
        t_old, t_new = now - 3 * day, now - 1.5 * day
        for iid, status, dt, sig, title in (
            (100, '已覆盖', t_old, sig_40, '旧条目：纯 6 位验证码拦截'),
            (101, '采纳', t_new, sig_47, '新条目：入口拦截 40 字内验证码'),
        ):
            self.conn.execute(
                'INSERT INTO self_iterate_items(id, run_id, day, section, area, target, title, evidence, change, priority, status, decided_at, signal) '
                'VALUES(?,0,?,?,?,?,?,?,?,?,?,?,?)',
                (iid, studio.today(), 'suggestion', 'harness', 'studio.py', title, 'e', 'c', '高', status, _iso_at(dt), sig),
            )
        # 2 天前（#100 之后、#101 之前）出现过 2 次 6 位验证码；#101 之后 0 次；用户有正常活动
        for t in (now - 2.2 * day, now - 2.0 * day):
            self.conn.execute('INSERT INTO messages(ts, sender, channel, kind, text) VALUES(?,?,?,?,?)',
                              (_iso_at(t), 'executive', 'demo', 'chat', '123456'))
        self.conn.execute('INSERT INTO messages(ts, sender, channel, kind, text) VALUES(?,?,?,?,?)',
                          (_iso_at(now - 0.3 * day), 'executive', 'demo', 'chat', '正常聊天'))
        self.conn.commit()

        before = {e['id']: e for e in selfiter.effects(self.conn, now)}
        self.assertEqual(before[100]['verdict'], '复发')

        # CLI supersede 关联 #100 → #101
        import argparse
        ns = argparse.Namespace(action='supersede', ids=['100'], superseded_by='101', signal=None, note=None,
                                status=None, force=False, days=14, hours=None)
        selfiter.cmd(ns)
        after = {e['id']: e for e in selfiter.effects(self.conn, now)}
        self.assertEqual(after[100]['superseded_by'], 101)
        self.assertEqual(after[100]['verdict'], '生效')
        self.assertEqual(after[100]['after'], 0)
        self.assertIn('由 #101 接替', selfiter.effect_line(after[100]))
        self.assertIn('由 #101 接替', selfiter.item_line(studio.one(self.conn, 'SELECT * FROM self_iterate_items WHERE id=100')))

        # 2) 历史 #40/#61 → #47 自动迁移同样生效
        t40, t47, t61 = now - 3 * day, now - 1.5 * day, now - 0.8 * day
        for iid, status, dt, sig, title in (
            (40, '已覆盖', t40, sig_40, '复发：2FA 验证码和 refresh token 直接在聊天里发给执行者'),
            (47, '采纳', t47, sig_47, '复发：#40 2FA 验证码又直接发进对话，聊天入口没有任何拦截'),
            (61, '已覆盖', t61, sig_47, '复发：#40 聊天里的纯 6 位验证码，现由 #47 覆盖'),
        ):
            self.conn.execute(
                'INSERT INTO self_iterate_items(id, run_id, day, section, area, target, title, evidence, change, priority, status, decided_at, signal) '
                'VALUES(?,0,?,?,?,?,?,?,?,?,?,?,?)',
                (iid, studio.today(), 'suggestion', 'harness', 'studio.py', title, 'e', 'c', '高', status, _iso_at(dt), sig),
            )
        self.conn.commit()
        after_m = {e['id']: e for e in selfiter.effects(self.conn, now)}
        self.assertEqual(after_m[40]['superseded_by'], 47)
        self.assertEqual(after_m[61]['superseded_by'], 47)
        self.assertEqual(after_m[40]['verdict'], '生效')
        self.assertEqual(after_m[40]['after'], 0)
        self.assertIn('由 #47 接替', selfiter.effect_line(after_m[40]))


class TestArchiveAuditWakeAndWaivedCheck(SelfIter1130Base):
    """#80：归档审计来源+批次号、一键归档按 1 次统计、归档后被唤起记原因、子脑放行的检查失败进自动归档。"""

    def test_archive_sources_bulk_counts_as_one_wake_reason_and_waived_auto_archive(self):
        # 1) 三个已完成功能：两个一键批量归档，一个单点归档
        f, k1, c1 = studio.pitch(self.conn, 'demo', 'a1', '功能1')
        _, k2, c2 = studio.pitch(self.conn, 'demo', 'a2', '功能2')
        _, k3, c3 = studio.pitch(self.conn, 'demo', 'a3', '功能3')
        for c, k in ((c1, k1), (c2, k2), (c3, k3)):
            studio.end_camera(self.conn, c['id'], 'wrap', '完成')
            self._make_done_old(f, k, hours_ago=2)

        # 单点归档 k3
        studio.web_seq_action(self.conn, f, k3, 'archive', {})
        a_single = studio.one(self.conn, 'SELECT detail FROM audit WHERE action="archive" AND seq_key=?', k3)['detail']
        self.assertIn('来源=single', a_single)
        self.assertIn('批次=single-', a_single)

        # 一键批量归档 k1、k2 → 共享同一个 bulk 批次号
        res = studio.archive_all_done(self.conn, 'demo')
        self.assertIn('已归档 2 个', res)
        bulks = studio.rows(self.conn, 'SELECT detail FROM audit WHERE action="archive" AND seq_key IN (?,?)', k1, k2)
        self.assertEqual(len(bulks), 2)
        self.assertTrue(all('来源=bulk' in b['detail'] for b in bulks))
        b1 = selfiter._ARCHIVE_BATCH_RE.search(bulks[0]['detail']).group(1)
        b2 = selfiter._ARCHIVE_BATCH_RE.search(bulks[1]['detail']).group(1)
        self.assertEqual(b1, b2)

        # 统计口径：2 个批量 + 1 个单点 = 2 次用户操作（不是 3 次！）
        ops_txt = selfiter.sec_user_ops(self.conn, time.time() - 3600, _iso_at(time.time() - 3600))
        self.assertIn('归档 2（单点 1、批量 1 次共 2 个）', ops_txt)
        sig_ts = selfiter.signal_times(self.conn, selfiter.parse_signal('audit:archive@executive | 下降'))
        self.assertEqual(len(sig_ts), 2)

        # 2) 归档后被消息唤起 → 取消归档并记录原因（archive-wake 事件 + unarchive 审计）
        studio.user_chat(self.conn, f'demo/{k3}', '帮我补一个边界情况', f'crew:demo/{k3}')
        self.assertFalse(studio.seq_flag(self.conn, f, k3, 'archive', studio.seq_state(f, k3)))
        ev_w = studio.one(self.conn, 'SELECT * FROM events WHERE kind="archive-wake" AND seq_key=?', k3)
        self.assertIsNotNone(ev_w)
        self.assertIn('帮我补一个边界情况', json.loads(ev_w['detail'])['reason'])
        au_w = studio.one(self.conn, 'SELECT detail FROM audit WHERE action="unarchive" AND seq_key=?', k3)
        self.assertIn('原因=用户发消息', au_w['detail'])

        # 3) 子脑放行的检查失败 → 进入自动归档条件，且审计带来源=auto 与批次号
        _, k4, c4 = studio.pitch(self.conn, 'demo', 'waived', '检查失败已放行')
        studio.end_camera(self.conn, c4['id'], 'wrap', '完成')
        st4 = studio.seq_state(f, k4)
        st4['stages'][0]['check_result'] = {'ok': False, 'evidence': 'tests/c.md', 'waived_by': '麻薯（子脑）', 'waived_reason': '无关偶发'}
        st4['check_review'] = {'status': 'approved', 'by': '麻薯（子脑）', 'reason': '无关偶发', 'stage': 1}
        studio.save_state(f, k4, st4)
        self._make_done_old(f, k4, hours_ago=30)
        archived = studio.auto_archive_tick(self.conn)
        self.assertEqual(archived, [f'demo/{k4}'])
        au_auto = studio.one(self.conn, 'SELECT detail FROM audit WHERE action="auto-archive" AND seq_key=?', k4)['detail']
        self.assertIn('来源=auto', au_auto)
        self.assertIn('批次=auto-', au_auto)


class TestUsageAnomalyStructuredBudget(SelfIter1130Base):
    """#83：用量异常预算只读结构化字段，用量复用 budget_guard 累计；三个专项单测。"""

    def _make_legacy_feature(self, slug, plan_content, cam_tokens=5_000_000, usage_tokens=0):
        f, key, cam = studio.pitch(self.conn, 'demo', slug, f'需求 {slug}')
        # 故意移除结构化 budget 模拟存量功能，并写入带迷惑数字的 plan.md
        st = studio.seq_state(f, key)
        st.pop('budget', None)
        studio.save_state(f, key, st)
        (studio.seq_dir(f, key) / 'docs' / 'plan.md').write_text(plan_content)
        now = time.time()
        self.conn.execute('UPDATE cameras SET state="running", started_at=?, last_active=?, tokens_in=?, cache_read=0 WHERE id=?',
                          (now - 300, now - 10, cam_tokens, cam['id']))
        if usage_tokens:
            self.conn.execute('INSERT INTO usage(day, camera_id, role, film_id, seq_key, tokens_in) VALUES(?,?,?,?,?,?)',
                              (studio.today(), 999, 'crew', 'demo', key, usage_tokens))
        self.conn.commit()
        return f, key, cam

    def test_plan_containing_hash_157_not_parsed_as_budget(self):
        _, key, _ = self._make_legacy_feature('f157', '# 方案\n\n- token 预算参考主脑自迭代 #157\n', cam_tokens=12_000_000)
        text = selfiter.sec_usage_anomaly(self.conn, time.time() - 3600)
        num = studio.seq_num(key)
        self.assertIn('未写预算的功能', text)
        self.assertIn(f'demo #{num}', text)
        self.assertNotIn('预算 157', text)

    def test_plan_containing_2_hours_not_parsed_as_budget(self):
        _, key, _ = self._make_legacy_feature('f2h', '# 方案\n\n- token 预算阻塞卡超 2 小时发通知\n', cam_tokens=10_000_000)
        text = selfiter.sec_usage_anomaly(self.conn, time.time() - 3600)
        num = studio.seq_num(key)
        self.assertIn('未写预算的功能', text)
        self.assertIn(f'demo #{num}', text)
        self.assertNotIn('预算 2（', text)
        self.assertNotIn('预算 2/', text)

    def test_backfill_budget_via_feature_budget_and_reuse_budget_guard_total(self):
        f, key, _ = self._make_legacy_feature('fback', '# 方案\n不含预算\n', cam_tokens=8_000_000, usage_tokens=12_000_000)
        num = studio.seq_num(key)
        # 补写前：未写预算；累计用量 = 历史 usage (12M) + 进行中会话 (8M) = 20M（与 feature_total_tokens 同源）
        self.assertEqual(studio.feature_total_tokens(self.conn, 'demo', key), 20_000_000)
        before_txt = selfiter.sec_usage_anomaly(self.conn, time.time() - 3600)
        self.assertIn('未写预算的功能', before_txt)
        self.assertIn(f'demo #{num} 2000 万', before_txt)

        # 事后用 set_feature_budget（mashu feature budget 内核）补写预算 → 立即读到结构化预算
        studio.set_feature_budget(self.conn, f, key, budget='5000万')
        after_txt = selfiter.sec_usage_anomaly(self.conn, time.time() - 3600)
        self.assertNotIn('未写预算的功能', after_txt)
        self.assertIn(f'demo #{num}：预算 5000 万（合计）；实际合计 2000 万', after_txt)   # 单会话预算已取消（12-02）
        self.assertIn('未超', after_txt)


class TestPostDoneFollowupAndExitBeforeArchive(SelfIter1130Base):
    """#86：已完成/归档功能有活会话或被唤起标「收尾后追加中」并通知子脑和范围重叠执行者；归档前确认会话已退出。"""

    def test_done_with_live_crew_shows_followup_and_notifies_producer_and_overlapping_crew(self):
        f, k1, c1 = studio.pitch(self.conn, 'demo', 'f1', '功能1', touches=['src/world/**'])
        _, k2, c2 = studio.pitch(self.conn, 'demo', 'f2', '功能2', touches=['src/world/camp.ts'])
        self.conn.execute('UPDATE cameras SET state="running", pane="%1", last_active=200, last_stop=100 WHERE id=?', (c1['id'],))
        self.conn.execute('UPDATE cameras SET state="running", pane="%2", last_active=200, last_stop=100 WHERE id=?', (c2['id'],))
        self.conn.commit()

        # k1 标为已完成，但 c1 会话仍活着 → status_data / parallel_roster 显示「收尾后追加中」
        st1 = studio.seq_state(f, k1)
        st1['stages'][0]['status'] = '已完成'
        studio.save_state(f, k1, st1)

        with mock.patch.object(studio, 'alive_panes', return_value={'%1', '%2'}):
            sd = studio.status_data(self.conn)
            s1 = next(s for s in sd['films'][0]['sequences'] if s['key'] == k1)
            self.assertEqual((s1['status'], s1['status_label']), ('followup', '收尾后追加中'))
            roster = studio.parallel_roster(self.conn, f)
            self.assertIn('收尾后追加中', roster)

            # 自动归档不会归档仍有活跃会话的功能；一键归档跳过忙碌会话
            self._make_done_old(f, k1, hours_ago=30)
            rep_d = studio.create_report(self.conn, 'sequence-done', None, 'demo', k1, '完成', summary='完成', holder='digest')
            studio.close_report(self.conn, rep_d['id'], '', 'digest', status='closed')
            self.assertEqual(studio.auto_archive_tick(self.conn), [])
            self.assertIn('没有可归档', studio.archive_all_done(self.conn, 'demo'))

        # 用户给已完成功能 k1 发消息 → 通知子脑和范围重叠的执行者 c2（peer_inbox + 频道 + 协作板）
        studio.user_chat(self.conn, f'demo/{k1}', '顺便改成横屏', f'crew:demo/{k1}')
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%收尾后追加中%"')
        self.assertEqual(len(p_msgs), 1)
        self.assertIn(f'#{studio.seq_num(k2)}', p_msgs[0]['text'])
        peer_in = studio.rows(self.conn, 'SELECT * FROM peer_inbox WHERE camera_id=?', c2['id'])
        self.assertEqual(len(peer_in), 1)
        self.assertIn('收尾后追加提醒', peer_in[0]['text'])
        ev_f = studio.one(self.conn, 'SELECT * FROM events WHERE kind="post-done-followup" AND seq_key=?', k1)
        self.assertIsNotNone(ev_f)
        self.assertEqual(json.loads(ev_f['detail'])['overlaps'], [k2])

        # 手动归档 k1 前确认会话已退出（c1 状态变为 ended 后才归档）
        studio.web_seq_action(self.conn, f, k1, 'archive', {})
        self.assertEqual(studio.camera(self.conn, c1['id'])['state'], 'ended')
        self.assertIsNone(studio.active_crew(self.conn, 'demo', k1))
        self.assertTrue(studio.seq_flag(self.conn, f, k1, 'archive', studio.seq_state(f, k1)))

    def test_done_idle_linger_does_not_false_followup_and_default_linger_is_zero(self):
        """默认 crew_linger_minutes=0 完成后直接收工；即使显式开启 linger，纯 idle 待命也不误报「收尾后追加中」。"""
        self.assertEqual(studio.DEFAULTS['crew_linger_minutes'], 0)
        f, k1, c1 = studio.pitch(self.conn, 'demo', 'linger-check', '验证默认不留存与不误报', touches=['src/a.py'])
        self.conn.execute('UPDATE cameras SET state="idle", pane="%9", last_active=100, last_stop=200 WHERE id=?', (c1['id'],))
        self.conn.commit()
        st1 = studio.seq_state(f, k1)
        st1['stages'][0]['status'] = '已完成'
        studio.save_state(f, k1, st1)

        # 显式开启 linger 且会话纯 idle（last_stop >= last_active，无后台任务）→ 显示「已完成」而非「收尾后追加中」
        with mock.patch.object(studio, 'alive_panes', return_value={'%9'}):
            sd = studio.status_data(self.conn)
            s1 = next(s for s in sd['films'][0]['sequences'] if s['key'] == k1)
            self.assertEqual((s1['status'], s1['status_label']), ('done', '已完成'))
            self.assertNotIn('收尾后追加中', studio.parallel_roster(self.conn, f))

            # 一旦被唤起变 busy（last_active > last_stop）→ 立刻显示「收尾后追加中」
            self.conn.execute('UPDATE cameras SET state="running", last_active=300, last_stop=200 WHERE id=?', (c1['id'],))
            self.conn.commit()
            sd2 = studio.status_data(self.conn)
            s1_busy = next(s for s in sd2['films'][0]['sequences'] if s['key'] == k1)
            self.assertEqual((s1_busy['status'], s1_busy['status_label']), ('followup', '收尾后追加中'))
            self.assertIn('收尾后追加中', studio.parallel_roster(self.conn, f))

        # 默认 crew_linger_minutes=0：handle_wrap 直接结束会话（ended），不发「先留 30 分钟」
        self.conn.execute('UPDATE cameras SET state="idle", last_active=300, last_stop=400, wrap_reason="完成" WHERE id=?', (c1['id'],))
        self.conn.commit()
        old_ov = studio.CONFIG_OVERRIDES.pop('crew_linger_minutes', None)
        try:
            studio.handle_wrap(self.conn, studio.camera(self.conn, c1['id']))
        finally:
            if old_ov is not None:
                studio.CONFIG_OVERRIDES['crew_linger_minutes'] = old_ov
        self.assertEqual(studio.camera(self.conn, c1['id'])['state'], 'ended')
        linger_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE channel=? AND text LIKE "%先留%"', f'demo/{k1}')
        self.assertEqual(linger_msgs, [])


class TestPromptRules1130(unittest.TestCase):
    """#76/#84/#85：提示词规则落位与角色手册不重复。"""

    def test_prompts_contain_1130_rules(self):
        crew = (ROOT / 'mashu' / 'prompts' / 'crew.md').read_text()
        prod = (ROOT / 'mashu' / 'prompts' / 'producer.md').read_text()
        self.assertIn('提结单前清掉本单未决请求并核对服务上线表', crew)
        self.assertIn('同一单被打回两次不提第三次', crew)
        self.assertIn('「测试通过」「已合入」「已上线」', crew)
        self.assertIn('下一步在已批范围内且不需要审批或真人操作时直接做', crew)
        self.assertIn('下一步：…', crew)
        self.assertIn('需要你：', crew)
        self.assertIn('用户让依次推进时', prod)
        self.assertIn('面向终端用户的游戏或产品', prod)
        self.assertIn('目标受众、发布平台及限制、联机和商业化形态', prod)
        self.assertIn('调研原型可先做但标明前提未定', prod)


if __name__ == '__main__':
    unittest.main()
