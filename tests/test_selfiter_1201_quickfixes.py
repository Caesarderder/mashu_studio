"""测试 2026-12-01 自迭代快修（#99/#101/#102去重/#106/#107）。"""
import fcntl
import json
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
        studio.log_event(self.conn, 'release-fail', level='warn', code='check_failed', err='boom')
        # 2) decide -> where='manual'
        studio.log_event(self.conn, 'incident-declared', level='warn', text='手工登记事故')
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
        self.assertEqual(by_key.get('decide'), 'manual')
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
        # #57：收尾后追加中只写协作板和事件，不再发子脑 / 项目频道消息
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND text LIKE "%收尾后追加中%"')
        self.assertEqual(len(p_msgs), 0)


if __name__ == '__main__':
    unittest.main()
