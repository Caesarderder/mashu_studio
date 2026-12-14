"""调度器 / harness 修补的测试（#59 由按日期、批次命名的 6 个文件合并而来，用例名不变）：
- 原 test_selfiter_1130_fixes：11-30 自迭代批改（并行提交拦截性能、wf 收尾评审、预算校验、卡片过期通知、自迭代取代、归档审计、用量异常、收尾后追加）
- 原 test_selfiter_1201_quickfixes：12-01 快修（预算报告、tick 慢、宽范围声明、收尾后追加去重）
- 原 test_selfiter_1201_harness：12-01 调度器闭环（英文回复、依赖等待与轮询拦截、阻塞卡超时、归档回去、停顿提示）；HarnessBase 被别的测试复用
- 原 test_selfiter_1202_harness：12-02 修补（完成通报自动结案、暂停归档、推送范围、状态计时、发布失败详情）
- 原 test_harness_fixes：#23 轻量修复（只读状态文件、请示字数、点对点抄送、需求为空）
- 原 test_commit_guard_1267：#1267 并行提交拦截误报
"""
import argparse
import contextlib
import datetime
import fcntl
import inspect
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))
import studio  # noqa: E402
import selfiter  # noqa: E402
from test_budget_stale_archive import _git_init, _git_commit  # noqa: E402
from test_worktrees import _commit as _wt_commit, _git_init as _wt_git_init  # noqa: E402


# ---------- 原 test_selfiter_1130_fixes.py ----------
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
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, 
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
        n_arch = studio.one(self.conn, 'SELECT COUNT(*) n FROM audit WHERE action="archive"')['n']
        studio.archive_all_done(self.conn, 'demo')
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM audit WHERE action="archive"')['n'], n_arch)   # 一个都没归档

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
        # 12-03：功能不再有 token 预算；缺预算不写默认、不发「缺预算」卡，开工卡正文也不带预算行
        prod = studio.create_camera(self.conn, 'producer', 'demo', None, 'hi')
        f, key, cam = studio.pitch(self.conn, 'demo', 'no-budget-line', '小需求', title='默认预算测试',
                                   by=prod, plan='# 方案\n不写预算行。\n')
        self.assertIsNone(cam)
        st = studio.seq_state(f, key)
        self.assertNotIn('budget', st)
        self.assertFalse(hasattr(studio, 'validate_feature_budget'))
        self.assertFalse(hasattr(studio, 'feature_budget_missing'))
        r = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', key)
        self.assertNotIn('token 预算', r['text'])
        self.assertNotIn('budget', json.loads(r['meta']))

        # 2) 网页直开（by=None）同样写入完整结构化预算（不会出现 mashu #22-#24 的 total=None）
        _, wk, _ = studio.pitch(self.conn, 'demo', 'web-feat', '网页新功能')
        wst = studio.seq_state(f, wk)
        self.assertNotIn('budget', wst)     # 12-03 起功能不再有 token 预算，网页直开也不写

        # 3) 12-02 / 12-03 起预算不拦截拉起路径：没有预算的功能照常拉起，不发缺预算卡
        self.assertFalse(hasattr(studio, 'validate_feature_budget'))
        self.assertFalse(hasattr(studio, 'ensure_crew_budget'))
        self.assertFalse(hasattr(studio, 'notify_budget_missing'))
        old_c = studio.active_crew(self.conn, 'demo', wk)
        studio.end_camera(self.conn, old_c['id'], 'cut')
        cam_new, created = studio.request_crew(self.conn, f, wk, '继续')
        self.assertTrue(created)
        self.assertIsNotNone(cam_new)
        studio.end_camera(self.conn, cam_new['id'], 'cut')
        self.assertEqual(studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND summary LIKE "%缺少 token 预算%"', wk), [])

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
        for t in (now - 2.6 * day, now - 2.2 * day, now - 2.0 * day):          # #55 样本门槛：落实前至少 3 次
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
        studio.archive_all_done(self.conn, 'demo')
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
        self.assertNotIn('预算', text)     # 12-02：用量报告不再列预算，方案里的数字不会被当成预算

    def test_plan_containing_2_hours_not_parsed_as_budget(self):
        _, key, _ = self._make_legacy_feature('f2h', '# 方案\n\n- token 预算阻塞卡超 2 小时发通知\n', cam_tokens=10_000_000)
        text = selfiter.sec_usage_anomaly(self.conn, time.time() - 3600)
        self.assertNotIn('预算', text)     # 12-02：用量报告不再列预算，方案里的数字不会被当成预算

    def test_usage_anomaly_has_no_budget_comparison(self):
        f, key, _ = self._make_legacy_feature('fback', '# 方案\n不含预算\n', cam_tokens=8_000_000, usage_tokens=12_000_000)
        # 累计用量 = 历史 usage (12M) + 进行中会话 (8M) = 20M（与 feature_total_tokens 同源）
        self.assertEqual(studio.feature_total_tokens(self.conn, 'demo', key), 20_000_000)
        after_txt = selfiter.sec_usage_anomaly(self.conn, time.time() - 3600)
        self.assertNotIn('预算', after_txt)     # 12-02：用量报告不再对照预算；12-03 功能预算也已取消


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
            n_arch = studio.one(self.conn, 'SELECT COUNT(*) n FROM audit WHERE action="archive"')['n']
            studio.archive_all_done(self.conn, 'demo')
            self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM audit WHERE action="archive"')['n'], n_arch)

        # 追加说明沿用功能频道通报，不打扰声明范围重叠的执行者 c2。
        studio.user_chat(self.conn, f'demo/{k1}', '顺便改成横屏', f'crew:demo/{k1}')
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%收尾后追加中%"')
        self.assertEqual(len(p_msgs), 0)
        self.assertEqual(studio.rows(self.conn, 'SELECT * FROM peer_inbox WHERE camera_id=?', c2['id']), [])
        ev_f = studio.one(self.conn, 'SELECT * FROM events WHERE kind="post-done-followup" AND seq_key=?', k1)
        self.assertIsNotNone(ev_f)
        self.assertEqual(json.loads(ev_f['detail'])['overlaps'], [])
        board, _ = studio.board_page(f, None, 20)
        self.assertFalse(any('收尾后追加中' in e['text'] for e in board))
        notified = studio.rows(self.conn, 'SELECT channel FROM messages WHERE text LIKE "%收尾后追加中%"')
        self.assertEqual(notified, [{'channel': f'demo/{k1}'}])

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

    def test_linger_guard_keeps_done_crew_with_background_tasks(self):
        """收尾后追加的会话起了后台任务：crew_linger_guard 不收场（12-08 caesar #76 子代理被杀，#2163）；任务跑完照常收工，归档照旧放掉。"""
        f, k, c = studio.pitch(self.conn, 'demo', 'linger-bg', '完成后后台试玩不被收场', touches=['src/b.py'])
        self.conn.execute('UPDATE cameras SET state="idle", pane="%8", last_active=100, last_stop=200 WHERE id=?', (c['id'],))
        self.conn.commit()
        st = studio.seq_state(f, k)
        st['stages'][0]['status'] = '已完成'
        studio.save_state(f, k, st)
        with mock.patch.object(studio, 'bg_tasks_of', return_value=[{'desc': '新手试玩', 'state': 'running'}]):
            studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'idle')
        with mock.patch.object(studio, 'bg_tasks_of', return_value=[]):
            studio.crew_linger_guard(self.conn)
        self.assertEqual(studio.camera(self.conn, c['id'])['state'], 'ended')


# ---------- 原 test_selfiter_1201_quickfixes.py ----------
class SelfIter1201Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-1201-')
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
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, 
            notify=False,
            default_session_budget=80_000_000,
            default_feature_budget=0,
            user_ask_remind_minutes=120,
            auto_archive_hours=24,
            strict_checks=False,
            tick_slow_seconds=5,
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
        self.tmp.cleanup()


class TestBudgetReportNoSupersedeCrew(SelfIter1201Base):
    """#99：超预算系统卡只取代同功能旧系统预算卡，绝不顶掉执行者待答的请示或界面确认卡。"""

    def test_budget_card_does_not_supersede_crew_ask(self):
        f, key, crew = studio.pitch(self.conn, 'demo', 'f-budget', '预算不顶执行者卡',
                                    budget=10_000_000)
        # 1) 执行者发出一张界面确认 / 请示卡
        r_crew = studio.create_report(
            self.conn, 'ask', crew, 'demo', key,
            '界面改好了，截图见 ui.md，请确认？',
            summary='界面确认卡', options=['确认', '再调'], holder='producer',
        )
        # 2) 触发 1.5x 单会话预算系统卡与功能合计超预算系统卡
        r_b15 = studio.create_report(
            self.conn, 'ask', None, 'demo', key,
            '单会话 token 超预算 1.5 倍',
            summary='单会话超预算', options=['要求立即交接', '允许继续本会话'], holder='producer',
            dedupe_key=f'budget-15x:{crew["id"]}',
        )
        r_btot = studio.create_report(
            self.conn, 'ask', None, 'demo', key,
            '功能合计 token 超预算',
            summary='功能合计超预算', options=['追加预算继续', '暂停功能'], holder='producer',
            dedupe_key=f'budget-total:demo/{key}:10000000:',
        )
        # 执行者卡仍为 open，未被系统预算卡顶掉；系统预算卡之间仍可互相取代（#591->#592）
        self.assertEqual(studio.report(self.conn, r_crew['id'])['status'], 'open')
        self.assertEqual(studio.report(self.conn, r_b15['id'])['status'], 'superseded')
        self.assertEqual(studio.report(self.conn, r_btot['id'])['status'], 'open')
        self.assertNotIn(r_crew['id'], r_b15.get('_superseded') or [])
        self.assertNotIn(r_crew['id'], r_btot.get('_superseded') or [])
        self.assertIn(r_b15['id'], r_btot.get('_superseded') or [])

        # 3) 执行者再发一张新请示：只取代自己的旧请示，不顶掉未结的系统预算卡
        r_crew2 = studio.create_report(
            self.conn, 'ask', crew, 'demo', key,
            '补充确认第二版界面？',
            summary='界面确认卡 v2', options=['确认', '再调'], holder='producer',
        )
        self.assertEqual(studio.report(self.conn, r_crew['id'])['status'], 'superseded')
        self.assertEqual(studio.report(self.conn, r_btot['id'])['status'], 'open')
        self.assertEqual(studio.report(self.conn, r_crew2['id'])['status'], 'open')


class TestTickSlowAndIncidentWhere(SelfIter1201Base):
    """#101：auto_meta 不在预算卡里深扫 git 嵌套仓；tick-slow 附分步耗时与锁状态；incident 按 where 分类。"""

    def test_auto_meta_skips_git_for_budget_and_uses_shallow_for_ask(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'f-meta', '测试 auto_meta')
        with mock.patch.object(studio, 'all_feature_commits', side_effect=AssertionError('不应调用')):
            m = studio.auto_meta(self.conn, f, key, 'ask', None,
                                 source_role='system', dedupe_key=f'budget-total:demo/{key}:1000')
            self.assertNotIn('diff', m)
        calls = []
        with mock.patch.object(studio, 'all_feature_commits',
                               side_effect=lambda *a, **kw: (calls.append(kw.get('deep')), [])[1]):
            studio.auto_meta(self.conn, f, key, 'ask', None, source_role='crew', dedupe_key=None)
        self.assertEqual(calls, [False])

    def test_tick_slow_logs_steps_and_check_lock_state(self):
        lock_file = self.base / 'check.lock'
        lock_file.write_text('')
        with open(lock_file, 'wb') as fp:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                self.assertTrue(studio._check_lock_busy(str(lock_file)))
            finally:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        self.assertFalse(studio._check_lock_busy(str(lock_file)))

        studio.CONFIG_OVERRIDES['tick_slow_seconds'] = 0.01

        def slow_tick(conn, steps=None):
            time.sleep(0.06)
            if steps is not None:
                steps['budget_guard'] = 0.06
                steps['deliver'] = 0.01

        with mock.patch.object(studio, '_tick', side_effect=slow_tick):
            studio.tick(self.conn)
        ev = studio.one(self.conn, 'SELECT * FROM events WHERE kind="tick-slow" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(ev)
        detail = json.loads(ev['detail'])
        self.assertIn('steps', detail)
        self.assertIn('budget_guard', detail['steps'])
        self.assertIn('check_running', detail)

    def test_incident_events_carry_where_by_category(self):
        now = time.time()
        now_iso = selfiter.iso(now - 60)
        # 1) release-fail -> where='release'
        studio.log_event(self.conn, 'release-fail', level='warn', code='health_failed', err='boom')
        # 2) 经核实的启动故障进入事故，普通声明不进入
        studio.log_event(self.conn, 'incident-declared', level='warn', text='手工登记事故')
        studio.log_event(self.conn, 'incident-declared', level='warn', where='tmux-launch', text='启动失败')
        # 3) restart-clicks -> where='restart-clicks'
        for i in range(3):
            self.conn.execute(
                'INSERT INTO audit(ts, actor, action, film_id, seq_key, detail) VALUES(?,?,?,?,?,?)',
                (now_iso, 'executive', 'restart-server', None, None, f'入口=web 第{i}次'),
            )
        self.conn.commit()
        self.conn.execute('DELETE FROM meta WHERE k="self_iterate_incident_scan"')
        self.conn.commit()
        selfiter.scan_incidents(self.conn, now)
        evs = studio.rows(self.conn, 'SELECT detail FROM events WHERE kind="incident" ORDER BY id')
        by_key = {json.loads(e['detail'])['key']: json.loads(e['detail']).get('where') for e in evs}
        self.assertEqual(by_key.get('release-fail'), 'release')
        self.assertEqual(by_key.get('incident:tmux-launch'), 'incident')
        self.assertNotIn('decide', by_key)
        self.assertEqual(by_key.get('restart-clicks'), 'restart-clicks')


class TestBroadTouchesAndApprovedCheck(SelfIter1201Base):
    """#107：整仓宽泛 touches 不误报；#106：已放行自动检查在素材显式标明且无新提交不重跑。"""

    def test_broad_repo_glob_does_not_trigger_false_overlap_warning(self):
        f, k_broad, c_broad = studio.pitch(self.conn, 'demo', 'broad', '整仓老功能', touches=['tidemark_camp/**'])
        _, k_hud, c_hud = studio.pitch(self.conn, 'demo', 'hud', 'HUD 分路', touches=['tidemark_camp/src/v5/hud/**'])
        self.conn.execute('UPDATE cameras SET state="running", pane="%1" WHERE id=?', (c_broad['id'],))
        self.conn.execute('UPDATE cameras SET state="running", pane="%2" WHERE id=?', (c_hud['id'],))
        self.conn.commit()

        # 落在自己更具体 touches 内，对方仅靠 tidemark_camp/** 宽泛命中 -> 不发卡，归入 broad_only
        w, b = studio._stage_commit_shared_check(self.conn, f, 'tidemark_camp/src/v5/hud/logic.ts', k_hud)
        self.assertEqual(w, [])
        self.assertEqual(b, [k_broad])

        # 改到自己未声明的越界文件 -> 照常报警
        w2, b2 = studio._stage_commit_shared_check(self.conn, f, 'tidemark_camp/src/v5/world/map.ts', k_hud)
        self.assertEqual(w2, [k_broad])
        self.assertEqual(b2, [])

        # 若对方同样声明了具体路径 -> 照常报警
        _, k_exact, c_exact = studio.pitch(self.conn, 'demo', 'exact', '具体重叠', touches=['tidemark_camp/src/v5/hud/logic.ts'])
        self.conn.execute('UPDATE cameras SET state="running", pane="%3" WHERE id=?', (c_exact['id'],))
        self.conn.commit()
        w3, b3 = studio._stage_commit_shared_check(self.conn, f, 'tidemark_camp/src/v5/hud/logic.ts', k_hud)
        self.assertEqual(w3, [k_exact])
        self.assertEqual(b3, [k_broad])

    def test_approved_check_review_shown_in_selfiter_and_not_rerun_without_new_commits(self):
        f, key, crew = studio.pitch(self.conn, 'demo', 'f-check', '测试已放行检查', touches=['src/**'])
        st = studio.seq_state(f, key)
        st['stages'][0]['status'] = '已完成'
        st['stages'][0]['updated_at'] = studio.now_iso()
        st['stages'][0]['check_result'] = dict(
            ok=False, unconfigured=False,
            evidence='tests/check-stage1-20261201-015913.md',
            at=studio.now_iso(),
        )
        st['check_review'] = dict(
            status='approved', by='麻薯（子脑）',
            reason='失败项全在并行功能 #38', stage=1,
            evidence='tests/check-stage1-20261201-015913.md',
            at=studio.now_iso(),
        )
        studio.save_state(f, key, st)

        # 1) 自迭代素材应显式写出「失败（子脑已放行：...）」和 evidence 路径
        txt = selfiter.sec_features(self.conn, time.time() - 3600)
        self.assertIn('失败（子脑已放行：失败项全在并行功能 #38）', txt)
        self.assertIn('tests/check-stage1-20261201-015913.md', txt)

        # 2) 无新代码提交且工作区干净时，二次 finish_checks 沿用已放行结论、不重跑 run_check
        with mock.patch.object(studio, 'run_check', side_effect=AssertionError('不应重复跑检查')):
            ok, msg = studio.finish_checks(self.conn, crew)
        self.assertTrue(ok)
        self.assertIn('沿用子脑已放行结论', msg)


class TestPostDoneFollowupDedupe(SelfIter1201Base):
    """#102：同一功能单次唤起周期内连续触发多个入口，post-done-followup 只记一次。"""

    def test_single_wakeup_cycle_logs_once(self):
        f, k1, c1 = studio.pitch(self.conn, 'demo', 'done-dedupe', '测试收尾后追加去重', touches=['a.py'])
        self.conn.execute('UPDATE cameras SET state="running", pane="%1", last_active=200, last_stop=100 WHERE id=?', (c1['id'],))
        self.conn.commit()
        st = studio.seq_state(f, k1)
        st['stages'][0]['status'] = '已完成'
        studio.save_state(f, k1, st)

        # 模拟单次唤起连续经过 4 个入口（用户发消息 cam=None -> 拉起执行者 -> 消息唤起 -> 巡检活跃会话）
        with mock.patch.object(studio, 'alive_panes', return_value={'%1'}):
            self.assertTrue(studio.notify_post_done_activity(self.conn, f, k1, reason='用户发消息：改一下', actor='executive', cam=None))
            self.assertFalse(studio.notify_post_done_activity(self.conn, f, k1, reason='拉起执行者（executive）', actor='executive', cam=c1))
            self.assertFalse(studio.notify_post_done_activity(self.conn, f, k1, reason='消息唤起（executive）：改一下', actor='executive', cam=c1))
            self.assertFalse(studio.notify_post_done_activity(self.conn, f, k1, reason='已完成/归档功能仍有活跃会话在运行', actor=c1['name'], cam=c1))

        evs = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="post-done-followup" AND seq_key=?', k1)
        self.assertEqual(len(evs), 1)
        # 原功能频道通报原地更新，子脑不另收一条消息。
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%收尾后追加中%"')
        self.assertEqual(len(p_msgs), 0)


# ---------- 原 test_selfiter_1201_harness.py ----------
class HarnessBase(unittest.TestCase):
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
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, notify=False, default_session_budget=80_000_000, default_feature_budget=0,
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


class TestSessionBudget(HarnessBase):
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
        _, key, crew = self.feature(slug, budget=100_000_000)
        cam = self.set_cam(crew['id'], state='running', pane='%9', tokens_in=int(100_000_000 * ratio))
        return key, cam

    def test_session_budget_removed_no_session_reminder_or_block(self):
        # 12-02 用户定：预算不再提醒、不拦工具调用、不挂起（用量到 90% 也照常干活，没有 80% 提醒）
        key, cam = self._crew_at(0.9)
        self.assertFalse(hasattr(studio, 'budget_guard'))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM events WHERE kind LIKE "budget-sess%"')['n'], 0)
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE instr(text, "单会话") > 0')['n'], 0)
        self.assertFalse(studio.meta_get(self.conn, f'budget_sess_stop:{cam["id"]}'))
        for tool, ti in (('Bash', {'command': 'ls -la'}), ('Edit', {'file_path': 'a.py'}), ('Read', {'file_path': 'a.py'})):
            self.assertEqual(self.pretool(cam, tool, ti), '', (tool, ti))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM reports WHERE instr(summary, "预算 80%") > 0')['n'], 0)
        # 12-03：功能预算也取消了，旧的 feature budget 命令只给说明、不写状态
        self.assertFalse(hasattr(studio, 'set_feature_budget'))

    def test_producer_prompt_has_no_token_budget_nudge(self):
        # 12-02 用户定：子脑派执行者不再考虑 token 预算
        text = (ROOT / 'mashu/prompts/producer.md').read_text()
        self.assertNotIn('token 预算', text)
        self.assertNotIn('--budget', text)

class TestReplyLanguage(HarnessBase):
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

    def test_annotates_instead_of_resend(self):
        # #54：英文回复不再唤起会话重发，系统在频道里标注（短句）/ 代译（见 test_selfiter_less_interrupt_1212）
        _, key, crew = self.feature('lang')
        cam = self.set_cam(crew['id'], state='idle')
        studio._post_camera_reply(self.conn, cam, self.EN)
        resend = lambda: studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE text LIKE "%请用中文重发%"')['n']  # noqa: E731
        self.assertEqual(resend(), 0)
        ev = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="reply-non-chinese"')
        self.assertEqual([e['level'] for e in ev], ['warn'])
        studio._post_camera_reply(self.conn, cam, '做完了，测试通过，请你验收一下这次的改动结果。' * 2)
        studio._post_camera_reply(self.conn, cam, '（无）')
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM events WHERE kind="reply-non-chinese"')), 1)
        # 主脑不管
        asst = dict(cam, role='assistant')
        studio.guard_reply_language(self.conn, asst, self.EN)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM events WHERE kind="reply-non-chinese"')), 1)


class TestPollGuardAndWait(HarnessBase):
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


class TestStaleBlocking(HarnessBase):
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


class TestRearchive(HarnessBase):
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


class TestIdleNudge(HarnessBase):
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


# ---------- 原 test_selfiter_1202_harness.py ----------
class SelfIter1202Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t1202-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        _wt_git_init(self.repo)
        _wt_commit(self.repo, 'README.md', '# proj\n', 'init')
        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, 
            notify=False, default_session_budget=80_000_000, default_feature_budget=0,
            hotspot_lease_minutes=15, strict_checks=False,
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

    def new_feature(self, slug='feat-a', brief='测试功能'):
        f, key, cam = studio.pitch(self.conn, 'demo', slug, brief)
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (cam['id'],))
        self.conn.commit()
        return studio.film(self.conn, f['id']), key, cam

    def mark_done(self, f, key):
        data = studio.seq_state(f, key) or {}
        for st in data.get('stages') or []:
            st['status'] = '已完成'
        if not data.get('stages'):
            data['stages'] = [dict(id=1, title='做', status='已完成', updated_at=studio.now_iso(), note='')]
        studio.save_state(f, key, data)
        return studio.seq_state(f, key)


class TestCompletionNoticeAutoClose(SelfIter1202Base):
    """#114：完成通报自动结案。"""

    def _done_notice(self, f, key):
        return studio.create_report(self.conn, 'sequence-done', None, f['id'], key, '功能已全部完成')

    def test_ac1_closes_after_two_hours_quiet(self):
        f, key, _ = self.new_feature()
        self.mark_done(f, key)
        r = self._done_notice(f, key)
        created = r['created_at']
        self.assertEqual(studio.auto_close_done_notices(self.conn, now=created + 3600), [])
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')
        closed = studio.auto_close_done_notices(self.conn, now=created + 2 * 3600 + 1)
        self.assertEqual(closed, [r['id']])
        row = studio.report(self.conn, r['id'])
        self.assertEqual(row['status'], 'closed')
        self.assertEqual(row['answered_by'], '调度器')
        self.assertEqual(row['answer'], '完成通报已知会')

    def test_open_request_blocks_auto_close(self):
        f, key, _ = self.new_feature('feat-req')
        self.mark_done(f, key)
        r = self._done_notice(f, key)
        studio.create_report(self.conn, 'ask', None, f['id'], key, '要不要导出？', options=['A', 'B'],
                             holder='executive', msg_type='ask')
        self.assertEqual(studio.auto_close_done_notices(self.conn, now=r['created_at'] + 3 * 3600), [])
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')

    def test_active_session_blocks_auto_close(self):
        f, key, cam = self.new_feature('feat-live')
        self.mark_done(f, key)
        r = self._done_notice(f, key)
        self.conn.execute('UPDATE cameras SET state="running", pane=?, last_active=? WHERE id=?',
                          ('%99', r['created_at'], cam['id']))
        self.conn.commit()
        self.assertEqual(studio.auto_close_done_notices(self.conn, now=r['created_at'] + 3 * 3600), [])
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')

    def test_self_iterate_signals_count_only_asks_and_approvals(self):
        from selfiter import migrate_known_items, ensure_tables
        ensure_tables(self.conn)
        sig = ("{\"kind\": \"sql\", \"query\": \"SELECT created_at FROM reports WHERE holder='executive' AND "
               "(answered_by='executive' OR status='open') AND COALESCE(closed_at, 1)-created_at>6*3600\", \"expect\": \"下降\"}")
        self.conn.execute('INSERT INTO self_iterate_items(id, title, signal, status) VALUES (29, "x", ?, "采纳")', (sig,))
        self.conn.execute('INSERT INTO self_iterate_items(id, title, signal, status) VALUES (57, "代批", ?, "采纳")',
                          ('msg:代批|不再出现',))
        self.conn.commit()
        migrate_known_items(self.conn)
        new29 = studio.one(self.conn, 'SELECT signal FROM self_iterate_items WHERE id=29')['signal']
        self.assertIn("kind IN ('ask','gate','confirm')", new29)
        new57 = studio.one(self.conn, 'SELECT signal FROM self_iterate_items WHERE id=57')['signal']
        self.assertIn('card-human-autostop/info', new57)


class TestPausedArchive(SelfIter1202Base):
    """#115：阻塞且原因含「暂停 / 并入 / 不做 / 停止」的功能，空闲 24 小时自动归档并留原因。"""

    def test_ac2_paused_blocked_feature_archives_after_24h(self):
        f, key, _ = self.new_feature('feat-pause')
        data = studio.seq_state(f, key)
        data['blocker'] = '暂停：等开工指令'
        studio.save_state(f, key, data)
        data = studio.seq_state(f, key)
        now = time.time()
        self.assertFalse(studio.auto_archive_eligible(self.conn, f, key, data, now=now + 3600))
        self.assertTrue(studio.auto_archive_eligible(self.conn, f, key, data, now=now + 25 * 3600))

    def test_plain_blocker_not_auto_archived(self):
        f, key, _ = self.new_feature('feat-wait')
        data = studio.seq_state(f, key)
        data['blocker'] = '等用户确认方案'
        studio.save_state(f, key, data)
        data = studio.seq_state(f, key)
        self.assertFalse(studio.auto_archive_eligible(self.conn, f, key, data, now=time.time() + 25 * 3600))

    def test_active_session_blocks_paused_archive(self):
        f, key, cam = self.new_feature('feat-busy')
        data = studio.seq_state(f, key)
        data['blocker'] = '并入 #5，不做了'
        studio.save_state(f, key, data)
        self.conn.execute('UPDATE cameras SET state="running", pane=? WHERE id=?', ('%98', cam['id']))
        self.conn.commit()
        data = studio.seq_state(f, key)
        self.assertFalse(studio.auto_archive_eligible(self.conn, f, key, data, now=time.time() + 25 * 3600))

    def test_tick_archives_and_leaves_reason_in_channel(self):
        f, key, _ = self.new_feature('feat-tick')
        data = studio.seq_state(f, key)
        data['blocker'] = '停止：客户取消'
        studio.save_state(f, key, data)
        with mock.patch.object(studio.time, 'time', return_value=time.time() + 25 * 3600):
            studio.auto_archive_tick(self.conn, now=time.time() + 25 * 3600)
        self.assertTrue(studio.seq_flag(self.conn, f, key, 'archive', studio.seq_state(f, key)))
        msg = studio.one(self.conn, 'SELECT text FROM messages WHERE channel=? AND text LIKE "%自动归档%" ORDER BY id DESC LIMIT 1',
                         f'{f["id"]}/{key}')
        self.assertIsNotNone(msg)
        self.assertIn('停止：客户取消', msg['text'])


class TestPushScope(SelfIter1202Base):
    """#119：受保护分支推送按批复范围核对。"""

    def setUp(self):
        super().setUp()
        self.origin = self.base / 'origin.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(self.origin)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'remote', 'add', 'origin', str(self.origin)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'push', '-q', 'origin', 'HEAD:main'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'branch', '-q', '-u', 'origin/main'], check=False)
        self.f, self.key, _ = self.new_feature('feat-push')
        self.tag = studio.feature_tag(self.f, self.key)

    def _head(self):
        return subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], capture_output=True,
                              text=True, check=True).stdout.strip()

    def test_ac4_bare_push_beyond_approval_is_refused_and_sha_push_allowed(self):
        approved = self._head()
        _wt_commit(self.repo, 'a.py', 'a = 1\n', f'{self.tag} 批复内的提交')
        approved_sha = approved
        _wt_commit(self.repo, 'b.py', 'b = 1\n', 'someone else commit')   # 批复以外、不属于本功能
        head = self._head()
        bare = studio.push_scope_verdict(self.f, approved_sha, 'git push origin main', str(self.repo))
        self.assertIn('裸 git push', bare)
        self.assertIn(f'git push origin {approved_sha[:8]}:main', bare)
        self.assertIn('someone else commit', bare)
        self.assertEqual(studio.push_scope_verdict(self.f, approved_sha, f'git push origin {approved_sha[:8]}:main',
                                                   str(self.repo)), '')
        self.assertEqual(studio.push_scope_verdict(self.f, head, 'git push origin HEAD:main', str(self.repo)), '')
        self.assertEqual(studio.push_scope_verdict(self.f, approved_sha, 'git push', str(self.repo)) != '', True)

    def test_approval_card_lists_commits_and_marks_foreign(self):
        approved = self._head()
        _wt_commit(self.repo, 'c.py', 'c = 1\n', f'{self.tag} 本功能提交')
        _wt_commit(self.repo, 'd.py', 'd = 1\n', '别人的提交')
        lines = studio.push_range_lines(self.f, self.key, str(self.repo))
        self.assertEqual(len(lines), 2)
        self.assertTrue(any(self.tag in ln and '不属于' not in ln for ln in lines))
        self.assertTrue(any('别人的提交' in ln and '不属于申请人功能' in ln for ln in lines))
        self.assertTrue(all(ln.startswith('- ') for ln in lines))
        self.assertNotEqual(approved, self._head())

    def test_pushing_the_approved_head_is_allowed(self):
        head = self._head()
        self.assertEqual(studio.push_scope_verdict(self.f, head, 'git push', str(self.repo)), '')


class TestStateTiming(SelfIter1202Base):
    """#122：状态接口计时。"""

    def setUp(self):
        super().setUp()
        studio._SLOW_STATE.update(run=0)
        studio._SLOW_STATE.pop('warm', None)
        self.addCleanup(studio._SLOW_STATE.pop, 'warm', None)
        self.addCleanup(studio._SLOW_STATE.update, run=0)

    def _slow_fn(self, secs):
        def fn(conn):
            time.sleep(secs)
            return {'films': []}
        return fn

    def _count(self, sql):
        return studio.one(self.conn, sql)['n']

    def test_ac6_cold_first_call_excluded_and_warm_slow_logged_and_notified_once(self):
        with mock.patch.object(studio, 'SLOW_STATE_SECONDS', 0.05), \
                mock.patch.object(studio, 'runtime_info', return_value={'sha': 'abc1234'}):
            studio._SLOW_STATE.pop('warm', None)
            studio._SLOW_STATE['run'] = 0
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM events WHERE kind="slow-state" AND level="warn"'), 0)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE channel="assistant" AND text LIKE "%状态接口变慢%"'), 0)
            for _ in range(2):
                studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM events WHERE kind="slow-state" AND level="warn"'), 2)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE channel="assistant" AND text LIKE "%状态接口变慢%"'), 1)
            # 同一版本一小时内不再重复通知
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE channel="assistant" AND text LIKE "%状态接口变慢%"'), 1)

    def test_warn_event_carries_value_sha_and_feature_count(self):
        with mock.patch.object(studio, 'SLOW_STATE_SECONDS', 0.05), \
                mock.patch.object(studio, 'read_runtime_meta', return_value={'sha': 'feedbee'}):
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.0), conn_factory=studio.db)
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
        ev = studio.one(self.conn, 'SELECT value, detail FROM events WHERE kind="slow-state" AND level="warn" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(ev)
        self.assertGreater(float(ev['value']), 0.05)
        self.assertIn('feedbee', ev['detail'])
        self.assertIn('features', ev['detail'])


class TestReleaseFailureDetail(unittest.TestCase):
    """#127：发布检查失败输出完整列出每个失败用例的名字和断言。"""

    SAMPLE = (
        '======================================================================\n'
        'FAIL: test_prompts_size (tests.test_parallel_worktree_collab.TestPromptsAndDocsAC1.test_prompts_size)\n'
        '----------------------------------------------------------------------\n'
        'Traceback (most recent call last):\n'
        '  File "tests/test_parallel_worktree_collab.py", line 132, in test_prompts_size\n'
        '    self.assertLessEqual(total, 6920, f"四份核心提示词总字数 {total} 超限 6920")\n'
        'AssertionError: 6951 not less than or equal to 6920 : 四份核心提示词总字数 6951 超限 6920\n'
        '\n'
        '======================================================================\n'
        'FAIL: test_other_thing (tests.test_b.Y.test_other_thing)\n'
        '----------------------------------------------------------------------\n'
        'Traceback (most recent call last):\n'
        '  File "tests/test_b.py", line 9, in test_other_thing\n'
        '    self.assertEqual(a, b)\n'
        "AssertionError: 'foo' != 'bar' 这里是一段很长很长的断言说明，用来确认发布失败详情不会被截断到二百个字符以内，"\
        "包括中文和英文混排的 expected/actual 对比结果：'foo' != 'bar'，并且还有第二行说明\n"
        '\n'
        '----------------------------------------------------------------------\n'
        'Ran 2 tests in 0.1s\n'
        '\n'
        'FAILED (failures=2)\n'
    )

    def test_ac8_both_failing_cases_with_full_assertions(self):
        fails = studio.release_failures(self.SAMPLE)
        self.assertEqual(len(fails), 2)
        self.assertIn('test_prompts_size', fails[0])
        self.assertIn('四份核心提示词总字数 6951 超限 6920', fails[0])
        self.assertIn('test_other_thing', fails[1])
        self.assertIn('并且还有第二行说明', fails[1])     # 长断言不截断
        self.assertNotIn('Ran 2 tests', ' '.join(fails))

    def test_detail_text_lists_both_names_and_messages(self):
        text, fails, _log, _tail = studio.release_fail_detail('a' * 40, self.SAMPLE, '发布前检查未通过（aaaaaaa）')
        self.assertIn('test_prompts_size', text)
        self.assertIn('超限 6920', text)
        self.assertIn('test_other_thing', text)
        self.assertIn('并且还有第二行说明', text)
        self.assertEqual(len(fails), 2)

    def test_check_sh_prints_every_failed_block_untruncated(self):
        """check.sh 的失败输出（#59 起在 mashu/testlock.py 的 _fail_blocks）：每个失败块全文，不带 Ran 行。"""
        sys.path.insert(0, str(ROOT / 'mashu'))
        import testlock
        blocks = testlock._fail_blocks(self.SAMPLE)
        self.assertEqual(len(blocks), 2)
        joined = '\n'.join(blocks)
        self.assertIn('四份核心提示词总字数 6951 超限 6920', joined)
        self.assertIn('并且还有第二行说明', joined)
        self.assertNotIn('Ran 2 tests', joined)


# ---------- 原 test_harness_fixes.py ----------
S = '.mashu/features/3-x/state.json'


class ProtectedStateTest(unittest.TestCase):
    def test_reads_pass(self):
        for cmd in (f'cat {S}', f'cat {S} 2>/dev/null; ls', f'jq .stages {S}',
                    f'python3 -c "import json;print(json.load(open(\'{S}\'))[\'title\'])"',
                    f'python3 -c "import json;d=json.load(open(\'{S}\'));print(json.dumps(d))" 2>&1 | head',
                    f'grep -n status {S} >/tmp/out.txt'):
            self.assertFalse(studio.writes_protected_state(cmd), cmd)

    def test_writes_blocked(self):
        for cmd in (f'echo x > {S}', f'echo x >> {S}', f'sed -i "" s/a/b/ {S}', f'cat a | tee {S}', f'cp /tmp/a {S}',
                    f'rm {S}', f'perl -pi -e s/a/b/ {S}',
                    f'python3 -c "open(\'{S}\',\'w\').write(\'{{}}\')"',
                    f'python3 -c "import json;json.dump({{}}, open(\'{S}\',\'w\'))"',
                    f'python3 -c "from pathlib import Path;Path(\'{S}\').write_text(\'x\')"'):
            self.assertTrue(studio.writes_protected_state(cmd), cmd)
        self.assertFalse(studio.writes_protected_state('echo x > other.json'))


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23h-')
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-b', 'main'], cwd=self.repo, check=True, capture_output=True)
        self._home, self._ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=30_000_000, batch_seconds=0)
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示')

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._ov)
        self.tmp.cleanup()

    def _cam(self, role, key=None, pane='%9'):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, stage_no, state, pane, started_at, last_active, last_stop, updated) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?)', (role, 'demo', key, role, 1, 'idle', pane, 1.0, 10.0, 20.0, time.time()))
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def test_ask_length_ignores_image_links(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'ui', '界面')
        crew = self._cam('crew', key)
        imgs = '\n'.join(f'![第{i}页](/Users/someone/very/long/path/to/feature/docs/screenshot-{i}-with-a-long-name.jpg?v=1)' for i in range(6))
        self.assertGreater(len(imgs), studio.ASK_MAX_CHARS)
        res = studio.send_message(self.conn, crew, 'up', f'界面改好了，请看截图\n{imgs}', msg_type='ask', options=['确认', '还要改'])
        self.assertTrue(res)
        crew2 = self._cam('crew', studio.pitch(self.conn, 'demo', 'ui2', '界面2')[1])
        with self.assertRaises(studio.MashuError) as cm:
            studio.send_message(self.conn, crew2, 'up', '这' * (studio.ASK_MAX_CHARS + 5), msg_type='ask')
        self.assertEqual(cm.exception.code, 'ask_too_long')

    def test_peer_cc_does_not_wake_or_launch_producer(self):
        f, a, _ = studio.pitch(self.conn, 'demo', 'a', 'A')
        _, b, _ = studio.pitch(self.conn, 'demo', 'b', 'B')
        self.conn.execute('UPDATE cameras SET state="ended"')
        self.conn.commit()
        ca, cb = self._cam('crew', a, '%1'), self._cam('crew', b, '%2')
        studio.send_peer_message(self.conn, ca, f, studio.find_seq(self.conn, f, b), '我改完接口了', fyi=True)
        pasted = []
        with mock.patch.object(studio, 'alive_panes', return_value={'%1', '%2'}), \
                mock.patch.object(studio, 'paste', side_effect=lambda p, t: pasted.append((p, t))), \
                mock.patch.object(studio, 'create_camera') as mk:
            studio.deliver(self.conn)       # 子脑不在线：不为抄送拉起子脑
            mk.assert_not_called()
            prod = self._cam('producer', None, '%3')
            with mock.patch.object(studio, 'alive_panes', return_value={'%1', '%2', '%3'}):
                studio.deliver(self.conn)   # 子脑在线：只有抄送也不打断
                self.assertEqual(pasted, [])
                studio.post(self.conn, 'executive', 'demo', 'chat', '用户：看下进度', target='producer:demo')
                studio.deliver(self.conn)   # 有正事要送时捎带一起送
        self.assertEqual(len(pasted), 1)
        self.assertEqual(pasted[0][0], prod['pane'])
        self.assertIn('我改完接口了', pasted[0][1])
        self.assertIn('看下进度', pasted[0][1])

    def test_empty_brief_says_so(self):
        with mock.patch.object(studio, 'request_crew', return_value=(None, None)) as rc:
            studio.pitch(self.conn, 'demo', 'film', '', title='参考某工程改进')
        prompt = rc.call_args[0][3]
        self.assertIn('没写需求', prompt)
        self.assertIn('参考某工程改进', prompt)


# ---------- 原 test_commit_guard_1267.py ----------
class TestCommitGuard1267(SelfIter1130Base):
    def _two_crews(self):
        f, _, c1 = studio.pitch(self.conn, 'demo', 'd1', '本仓功能1')
        _, _, c2 = studio.pitch(self.conn, 'demo', 'd2', '本仓功能2')
        self.conn.execute('UPDATE cameras SET state="running" WHERE id IN (?,?)', (c1['id'], c2['id']))
        self.conn.commit()
        return f, studio.camera(self.conn, c1['id'])

    def test_bare_commit_blocked_but_allowed_during_merge(self):
        f, c1 = self._two_crews()
        cmd = 'git commit -m "[demo#1] merge"'
        self.assertIsNotNone(studio.parallel_commit_guard(self.conn, c1, f, cmd, str(self.repo)))
        (self.repo / '.git' / 'MERGE_HEAD').write_text('0' * 40 + '\n')
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, cmd, str(self.repo)))
        (self.repo / '.git' / 'MERGE_HEAD').unlink()
        (self.repo / '.git' / 'CHERRY_PICK_HEAD').write_text('0' * 40 + '\n')
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, cmd, str(self.repo)))

    def test_independent_clone_cwd_not_counted_as_project_repo(self):
        f, c1 = self._two_crews()
        clone = self.base / 'elsewhere' / 'clone'
        _git_init(clone)
        _git_commit(clone, 'a.txt', 'a\n', 'init')
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "x"', str(clone)))

    def test_claude_hook_passes_payload_cwd_as_workdir(self):
        seen = []
        payload = {'tool_name': 'Bash', 'tool_input': {'command': 'git commit -m x'}, 'cwd': '/tmp/somewhere'}
        with mock.patch.object(studio, 'read_payload', return_value=payload), \
                mock.patch.object(studio, 'hook_fmt', return_value='claude'), \
                mock.patch.object(studio, '_pretool', side_effect=lambda t, ti: seen.append(ti)):
            studio.cmd_hook_pretool(SimpleNamespace(agy=False))
        self.assertEqual(seen[0]['workdir'], '/tmp/somewhere')
        self.assertEqual(seen[0]['command'], 'git commit -m x')


if __name__ == '__main__':
    unittest.main()
