"""#51 到用户手上的卡减量：重复刷卡合并、通报进简报、同轮合并、对话中不弹通知、催办只催阻塞卡；
开工 / 验收 / 上线 / 不可逆 / --human / 外部卡必须照样单独到用户手上（AC3），被合并的卡查得到（AC4）。
原 test_selfiter_less_interrupt_1212（#54 少打扰：开工卡合一、问进度系统直接回贴、英文回复代译不再叫执行者重写、静默合并、提醒只给阻塞）#59 并入本文件。
"""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))
import studio  # noqa: E402
import card_replay  # noqa: E402
from test_scheduler import HarnessBase as Base  # noqa: E402
from test_kickoff_note import KickoffNoteBase as _Base  # noqa: E402


PRODUCER = dict(id=None, role='producer', name='麻薯')


class CardBase(Base):
    def setUp(self):
        super().setUp()
        self.notified = []
        p = mock.patch.object(studio, 'mac_notify', side_effect=lambda t, x: self.notified.append(x))
        p.start()
        self.addCleanup(p.stop)

    def away(self):
        """模拟用户不在：清掉建项目、开功能时留下的用户操作记录。"""
        self.conn.execute('DELETE FROM audit')
        self.conn.commit()

    def user_card(self, text, key=None, **kw):
        kw.setdefault('options', ['A', 'B'])
        return studio.create_report(self.conn, kw.pop('kind', 'ask'), kw.pop('source', PRODUCER), 'demo', key, text,
                                    holder='executive', **kw)

    def card_msgs(self, rid):
        return studio.rows(self.conn, 'SELECT * FROM messages WHERE kind="card" AND report_id=?', rid)

    def user_said(self, channel='demo', ago=0):
        ts = studio.datetime.datetime.fromtimestamp(time.time() - ago).astimezone().isoformat(timespec='seconds')
        self.conn.execute('INSERT INTO messages(ts, sender, channel, kind, text, delivered) VALUES(?,?,?,?,?,1)',
                          (ts, 'executive', channel, 'chat', '做一下这个'))
        self.conn.commit()


class TestRepeatCards(CardBase):
    def test_external_cards_same_feature_do_not_pingpong(self):
        """回归 #1277：同一功能下两张不同 ref 的外部卡，过去会互相取代、每轮同步重建一张，一天刷出 245 张。"""
        f, key, _ = self.feature('ext')
        sync = dict(cards=[dict(ref='#1277/req/1', key=key, title='#1277/req/1 发布批准：批次 A', options=['批准', '不批准']),
                           dict(ref='#1277/req/2', key=key, title='#1277/req/2 提问：槽位', options=['是', '否'])])
        for _ in range(5):
            studio.apply_adapter_result(self.conn, f, dict(sync=sync))
        cards = studio.rows(self.conn, 'SELECT * FROM reports WHERE meta LIKE \'%"external": 1%\'')
        self.assertEqual(len(cards), 2)
        self.assertEqual({r['status'] for r in cards}, {'open'})
        self.assertEqual({r['holder'] for r in cards}, {'executive'})

    def test_same_ref_external_card_still_supersedes(self):
        self.assertEqual(studio._report_supersede_group('system', None, dict(external=1, ref='#1/req/1')),
                         studio._report_supersede_group('system', None, dict(external=1, ref='#1/req/1')))
        self.assertNotEqual(studio._report_supersede_group('system', None, dict(external=1, ref='#1/req/1')),
                            studio._report_supersede_group('system', None, dict(external=1, ref='#1/req/2')))
        self.assertNotEqual(studio._report_supersede_group('system', None, dict(external=1, ref='#1/req/1')),
                            studio._report_supersede_group('system', None, {}))

    def test_identical_user_card_within_30min_returns_existing(self):
        a = self.user_card('磁盘只剩 3G，清哪些？')
        b = self.user_card('磁盘只剩 3G，清哪些？')
        self.assertEqual(a['id'], b['id'])
        self.assertTrue(b.get('_deduped'))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM reports')['n'], 1)


    def test_resend_with_human_or_new_options_not_deduped(self):
        """评审 #51 发现 2：同文改成 --human 或换了选项重发是在纠正上一张，不能被 30 分钟去重吞掉。"""
        a = self.user_card('测试服用完了吗？')
        b = self.user_card('测试服用完了吗？', meta={'human': True})
        self.assertNotEqual(a['id'], b['id'])
        c = self.user_card('测试服用完了吗？', options=['用完了', '还在用', '不知道'])
        self.assertNotEqual(a['id'], c['id'])
        d = self.user_card('测试服用完了吗？', gate='irreversible')
        self.assertNotEqual(a['id'], d['id'])

class TestNotifyToDigest(CardBase):
    def test_fyi_to_user_goes_to_digest(self):
        r = studio.create_report(self.conn, 'tell', PRODUCER, 'demo', None, '#3 已上线 abc123', holder='executive',
                                 msg_type='fyi')
        self.assertEqual(r['holder'], 'digest')
        self.assertEqual(self.card_msgs(r['id']), [])
        self.assertEqual(self.notified, [])
        self.assertNotIn(r['id'], [x['id'] for x in studio.open_reports(self.conn, 'executive')])
        self.assertIn('#3 已上线', studio.digest_text(self.conn, 0))       # AC4：降级的通报在简报里查得到

    def test_forward_notify_to_user_goes_to_digest(self):
        r = studio.create_report(self.conn, 'sequence-done', None, 'demo', None, '功能完成', holder='producer')
        out = studio.pass_report(self.conn, r['id'], None, '', auto=True, to_holder='executive')
        self.assertEqual(out['holder'], 'digest')
        self.assertEqual(self.card_msgs(r['id']), [])

    def test_ask_to_user_not_digest(self):
        r = self.user_card('受众定 8–15 岁还是全年龄？')
        self.assertEqual(r['holder'], 'executive')
        self.assertEqual(len(self.card_msgs(r['id'])), 1)


class TestMergeAndMustKeep(CardBase):
    def setUp(self):
        super().setUp()
        self.away()

    def test_same_round_cards_merge_into_head(self):
        head = self.user_card('关卡做多大？')
        second = self.user_card('角色等级加不加属性？')
        self.assertEqual(studio.report_meta(studio.report(self.conn, second['id'])).get('merged_into'), head['id'])
        self.assertIn(second['id'], studio.report_meta(studio.report(self.conn, head['id']))['merged'])
        route = json.loads(studio.report(self.conn, second['id'])['route'])
        self.assertEqual(route[-1]['action'], 'merge')
        self.assertEqual(self.card_msgs(second['id']), [])
        self.assertEqual(len(self.notified), 1)                       # 只推了头卡
        # 合并不是丢：仍在用户待处理里，可以照常回答；简报里标出并入了哪张（AC4）
        self.assertIn(second['id'], [x['id'] for x in studio.open_reports(self.conn, 'executive')])
        self.assertIn(f'已并入 #{head["id"]}', studio.digest_text(self.conn, 0))
        studio.answer_report(self.conn, second['id'], None, 'A')
        self.assertEqual(studio.report(self.conn, second['id'])['status'], 'answered')

    def test_late_forwarded_card_not_merged_into_old_head(self):
        """评审 #51 发现 1：头卡挂了 3 小时，转交来的卡 created_at 也是 3 小时前，不能并进那张旧头卡。"""
        head = self.user_card('关卡做多大？')
        old = time.time() - 3 * 3600
        self.conn.execute('UPDATE reports SET holder_since=?, created_at=? WHERE id=?', (old, old, head['id']))
        r = studio.create_report(self.conn, 'ask', PRODUCER, 'demo', None, '角色等级加不加属性？', holder='producer',
                                 options=['A', 'B'])
        self.conn.execute('UPDATE reports SET created_at=? WHERE id=?', (old + 60, r['id']))
        self.conn.commit()
        studio.pass_report(self.conn, r['id'], None, '', to_holder='executive')
        self.assertIsNone(studio.report_meta(studio.report(self.conn, r['id'])).get('merged_into'))
        self.assertEqual(len(self.card_msgs(r['id'])), 1)

    def test_no_merge_after_head_answered_or_other_project(self):
        head = self.user_card('关卡做多大？')
        studio.answer_report(self.conn, head['id'], None, 'A')
        nxt = self.user_card('角色等级加不加属性？')
        self.assertIsNone(studio.report_meta(studio.report(self.conn, nxt['id'])).get('merged_into'))
        self.assertEqual(len(self.card_msgs(nxt['id'])), 1)

    def test_different_source_or_kind_or_questions_not_merged(self):
        """cysj #2800：子脑的多题请示被并进了别的来源发来的发布批准卡，对话里出不来卡。来源、kind 不同或带 questions 都不合并。"""
        head = self.user_card('关卡做多大？')
        other = self.user_card('工单清理：这几张怎么处理？', source=dict(id=None, role='assistant', name='主脑'))
        kind2 = self.user_card('补一句：要不要多语言？', kind='tell')
        multi = self.user_card('两个问题一起答', meta=dict(questions=[dict(question='q1', options=['A', 'B'])]))
        for r in (other, kind2, multi):
            with self.subTest(summary=r['summary']):
                self.assertIsNone(studio.report_meta(studio.report(self.conn, r['id'])).get('merged_into'))
        self.assertEqual(len(self.card_msgs(other['id'])), 1)
        self.assertEqual(len(self.card_msgs(multi['id'])), 1)
        self.assertNotIn('merged', studio.report_meta(studio.report(self.conn, head['id'])))

    def test_answering_head_reissues_merged_card(self):
        """守护（cysj #2800）：头卡答掉后，并在它下面没答的卡要单独出卡，能在对话里答。"""
        head = self.user_card('关卡做多大？')
        second = self.user_card('角色等级加不加属性？')
        self.assertEqual(self.card_msgs(second['id']), [])
        studio.answer_report(self.conn, head['id'], None, 'A')
        row = studio.report(self.conn, second['id'])
        self.assertEqual(row['status'], 'open')
        self.assertIsNone(studio.report_meta(row).get('merged_into'))
        self.assertEqual(len(self.card_msgs(second['id'])), 1)
        studio.answer_report(self.conn, second['id'], None, 'B')
        self.assertEqual(studio.report(self.conn, second['id'])['status'], 'answered')

    def test_orphan_merged_card_reissued_by_sweep(self):
        """头卡从别的路径结掉（没走 close_report）：定时巡检兜底，被合并卡重新单独出卡；头卡还开着的不动。"""
        head = self.user_card('关卡做多大？')
        second = self.user_card('角色等级加不加属性？')
        self.assertEqual(studio.release_merged(self.conn), [])
        self.conn.execute('UPDATE reports SET status="closed" WHERE id=?', (head['id'],))
        self.conn.commit()
        self.assertEqual(studio.release_merged(self.conn), [second['id']])
        self.assertEqual(len(self.card_msgs(second['id'])), 1)
        self.assertEqual(studio.release_merged(self.conn), [])

    def test_must_cards_always_reach_user_separately(self):
        """AC3：开工、验收、上线、不可逆、生产、--human、外部卡，哪怕同轮已有未答卡，也单独出卡、单独推送。"""
        f, key, _ = self.feature('must')
        self.away()
        self.user_card('先问一个普通问题？')
        must = [
            self.user_card('申请开工 #9', key=key, kind='gate', gate='kickoff', options=['批准开工', '先别']),
            self.user_card('验收：看截图确认', options=['确认', '还要改（写清哪页哪里）']),
            self.user_card('上线 #9 到线上', options=['批准', '不批准']),
            self.user_card('删除旧数据表', key=key, kind='gate', gate='irreversible', options=['审批', '驳回']),
            self.user_card('合并到受保护分支', key=key, kind='gate', gate='prod', options=['审批', '驳回']),
            self.user_card('需要你插一下 U 盾', meta=dict(human=True), options=['已插', '做不了']),
            self.user_card('#5/req/1 提问：槽位', source=None, meta=dict(external=1, ref='#5/req/1'), need='executive'),
        ]
        self.assertEqual(len(self.notified), 1)        # 用户不在：10 分钟内合并成一次通知
        quiet = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="card-quiet"')
        self.assertEqual(len(quiet), len(must))
        for r in must:
            row = studio.report(self.conn, r['id'])
            with self.subTest(summary=row['summary']):
                self.assertEqual((row['status'], row['holder']), ('open', 'executive'))
                self.assertIsNone(studio.report_meta(row).get('merged_into'))
                self.assertEqual(len(self.card_msgs(r['id'])), 1)
                self.assertTrue(studio.is_must_user_card(row))


class TestQuietInDialog(CardBase):
    def setUp(self):
        super().setUp()
        self.away()

    def test_web_action_on_project_counts_as_in_dialog(self):
        studio.audit(self.conn, 'executive', 'sign', 'demo', None, '答卡')
        self.assertTrue(studio.user_in_dialog(self.conn, 'demo'))
        self.away()
        studio.audit(self.conn, 'executive', 'sign', 'other', None, '答卡')
        self.assertFalse(studio.user_in_dialog(self.conn, 'demo'))

    def test_push_again_after_window(self):
        self.user_card('受众定哪个？')
        studio.meta_set(self.conn, 'card_push_at', time.time() - studio.CARD_MERGE_SECONDS - 5)
        self.conn.execute('UPDATE reports SET holder_since=holder_since-? ', (studio.CARD_MERGE_SECONDS + 5,))
        self.conn.commit()
        self.user_card('价格定多少？')
        self.assertEqual(len(self.notified), 2)

    def test_no_popup_when_user_just_spoke_but_card_still_in_inbox(self):
        self.user_said('demo/1-x', ago=60)
        r = self.user_card('受众定哪个？')
        self.assertEqual(self.notified, [])
        self.assertEqual(len(self.card_msgs(r['id'])), 1)
        self.assertIn(r['id'], [x['id'] for x in studio.open_reports(self.conn, 'executive')])

    def test_main_chat_counts_as_in_dialog(self):
        self.user_said('assistant', ago=30)
        self.assertTrue(studio.user_in_dialog(self.conn, 'demo'))

    def test_popup_when_user_away(self):
        self.user_said('demo', ago=studio.USER_ACTIVE_SECONDS + 120)
        self.user_said('other', ago=10)
        self.assertFalse(studio.user_in_dialog(self.conn, 'demo'))
        self.user_card('受众定哪个？')
        self.assertEqual(len(self.notified), 1)


class TestNudgeOnlyBlocking(CardBase):
    def _age(self, rid, hours=3):
        self.conn.execute('UPDATE reports SET holder_since=?, created_at=? WHERE id=?',
                          (time.time() - hours * 3600, time.time() - hours * 3600, rid))
        self.conn.commit()

    def _nudge(self):
        noon = studio.datetime.datetime.now(studio.datetime.timezone(studio.datetime.timedelta(hours=8))).replace(hour=12)
        t = noon.timestamp()
        while t < time.time():          # 取一个晚于现在的北京时间中午，避开 23:00–08:00 免打扰
            t += 86400
        return studio.user_ask_nudge(self.conn, t)

    def test_plain_ask_not_nudged_before_six_hours(self):
        # #54 评审跟进：普通请示 6 小时内不催，挂满 6 小时并进合并催办（见 test_selfiter_less_interrupt_1212.PlainNudgeTest）
        rid = self.user_card('受众定哪个？')['id']
        noon = studio.datetime.datetime.now(studio.datetime.timezone(studio.datetime.timedelta(hours=8))).replace(hour=12)
        t = noon.timestamp()
        while t < time.time():
            t += 86400
        self.conn.execute('UPDATE reports SET holder_since=?, created_at=? WHERE id=?', (t - 3 * 3600, t - 3 * 3600, rid))
        self.conn.commit()
        self.assertIsNone(studio.user_ask_nudge(self.conn, t))

    def test_blocking_card_nudged(self):
        self._age(self.user_card('需要你插 U 盾', meta=dict(human=True), options=['已插', '做不了'])['id'])
        self.assertIn('还有 1 张卡在等你', self._nudge() or '')


class TestReplayCategories(unittest.TestCase):
    def test_categories(self):
        c = card_replay.category
        self.assertEqual(c(dict(status='superseded', kind='ask')), 'repeat')
        self.assertEqual(c(dict(status='closed', kind='tell', msg_type='fyi')), 'notify')
        self.assertEqual(c(dict(status='answered', kind='gate', gate='kickoff', msg_type='approve')), 'kickoff')
        self.assertEqual(c(dict(status='answered', kind='ask', msg_type='ask', summary='#1/req/2 发布批准：x',
                                meta='{"external": 1}')), 'release')
        self.assertEqual(c(dict(status='answered', kind='ask', msg_type='ask', summary='看截图验收')), 'accept')
        self.assertEqual(c(dict(status='answered', kind='ask', msg_type='ask', summary='玩法怎么改')), 'direction')
        for cat in ('kickoff', 'accept', 'release', 'irreversible', 'human'):
            self.assertIn(cat, card_replay.MUST)


# ---------- 原 test_selfiter_less_interrupt_1212.py ----------
class _Fixture(_Base):
    """复用 #38 的夹具（假 request_crew、临时项目）；只跑本文件自己的用例。"""
    def _notices(self, like):
        return studio.rows(self.conn, 'SELECT * FROM messages WHERE kind="notice" AND text LIKE ?', like)

    def _cam(self, key, **cols):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, pane, started_at, last_active, last_stop, '
            'tokens_in, tokens_out, cache_read, cache_write, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('crew', 'demo', key, '测试执行者', cols.get('state', 'running'), '%9', 1.0, 100.0, 50.0, 0, 0, 0, 0, 1.0))
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)


class BatchKickoffTest(_Fixture):
    def test_two_pending_one_batch_approves_both(self):
        f1, k1, r1 = self._kickoff('b1', '甲')
        f2, k2, r2 = self._kickoff('b2', '乙')
        with mock.patch.object(studio, 'platform_status', return_value={'ok': True}):
            res = studio.batch_approve_kickoff(self.conn, [{'report_id': r1['id']}, {'report_id': r2['id']}])
        self.assertTrue(res['ok'])
        self.assertEqual({a['report_id'] for a in res['approved']}, {r1['id'], r2['id']})
        for key in (k1, k2):
            self.assertEqual(studio.seq_state(self.film, key)['kickoff'], 'approved')
            acts = {a['action'] for a in studio.rows(self.conn, 'SELECT action FROM audit WHERE film_id="demo" AND seq_key=?', key)}
            self.assertTrue({'sign', 'kickoff'} <= acts)      # 审计仍逐功能各写一条
        self.assertEqual({k for k, _ in self.prompts}, {k1, k2})

    def test_unchecked_card_is_not_started(self):
        # 网页只提交勾选的卡：没勾的那张保持待批、不开工
        f1, k1, r1 = self._kickoff('c1', '甲')
        f2, k2, r2 = self._kickoff('c2', '乙')
        with mock.patch.object(studio, 'platform_status', return_value={'ok': True}):
            studio.batch_approve_kickoff(self.conn, [{'report_id': r1['id']}])
        self.assertEqual(studio.seq_state(self.film, k1)['kickoff'], 'approved')
        self.assertEqual(studio.seq_state(self.film, k2)['kickoff'], 'pending')
        self.assertEqual(studio.report(self.conn, r2['id'])['status'], 'open')
        self.assertEqual([k for k, _ in self.prompts], [k1])

    def test_changed_exec_config_is_used(self):
        f1, k1, r1 = self._kickoff('d1', '甲')
        f2, k2, r2 = self._kickoff('d2', '乙')
        with mock.patch.object(studio, 'platform_status', return_value={'ok': True}):
            studio.batch_approve_kickoff(self.conn, [
                {'report_id': r1['id'], 'exec': {'cli': 'claude', 'model': 'opus', 'effort': 'high'}},
                {'report_id': r2['id']}])
        ex = studio.seq_state(self.film, k1)['exec']
        self.assertEqual((ex['model'], ex['effort']), ('opus', 'high'))
        self.assertEqual(studio.seq_state(self.film, k2)['exec']['model'], studio.kickoff_exec(self.conn, self.film, k2)['model'])

    def test_single_card_one_click_uses_recommended_exec(self):
        # 单张：只点「批准开工」一次，不用先改执行配置，默认配置照样开工
        f, key, r = self._kickoff('s1')
        self._approve(r['id'])
        self.assertEqual(studio.seq_state(f, key)['kickoff'], 'approved')
        self.assertIsNotNone(studio.seq_state(f, key).get('exec'))

    def test_web_all_approve_button(self):
        js = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        self.assertIn('全部批准（', js)
        self.assertIn('function bkLabel', js)


class ProgressAskTest(_Fixture):
    def test_matcher_is_configurable_and_short_only(self):
        for t in ('继续', '怎么样了？', '进度', '到哪了', '继续啊', 'status'):
            self.assertTrue(studio.is_progress_ask(t), t)
        self.assertFalse(studio.is_progress_ask('继续把登录页的按钮颜色改成蓝色，然后补上测试用例并提交'))
        self.assertFalse(studio.is_progress_ask('帮我加一个导出功能'))
        self.assertFalse(studio.is_progress_ask(''))
        studio.CONFIG_OVERRIDES['progress_ask_patterns'] = ['冲鸭']
        self.assertTrue(studio.is_progress_ask('冲鸭'))
        self.assertFalse(studio.is_progress_ask('继续'))

    def test_short_ask_gets_immediate_system_reply_without_waking_anyone(self):
        f, key, r = self._kickoff('p1', '进度功能')
        self._approve(r['id'])
        self._cam(key)
        ch = f'demo/{key}'
        with mock.patch.object(studio, 'request_crew') as rc, mock.patch.object(studio, 'wake_session', create=True) as wk:
            studio.user_chat(self.conn, ch, '怎么样了', f'crew:demo/{key}')
        rc.assert_not_called()
        wk.assert_not_called()
        msgs = self._notices('[系统 · 进度]%')
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['target'], 'web')           # 不投递给任何会话
        self.assertIn('执行者「测试执行者」运行中', msgs[0]['text'])
        # 原消息照常投递
        chat = studio.one(self.conn, 'SELECT * FROM messages WHERE kind="chat" AND text="怎么样了"')
        self.assertEqual(chat['target'], f'crew:demo/{key}')

    def test_long_message_gets_no_reply(self):
        f, key, r = self._kickoff('p2')
        self._approve(r['id'])
        studio.user_chat(self.conn, f'demo/{key}', '继续把登录页的按钮颜色改成蓝色，然后补上测试用例并提交', f'crew:demo/{key}')
        self.assertEqual(self._notices('[系统 · 进度]%'), [])

    def test_project_channel_lists_active_features(self):
        f, k1, r1 = self._kickoff('q1', '甲')
        _, k2, r2 = self._kickoff('q2', '乙')
        studio.user_chat(self.conn, 'demo', '进度', 'producer:demo')
        m = self._notices('[系统 · 进度]%')
        self.assertEqual(len(m), 1)
        self.assertIn('等用户批准开工', m[0]['text'])
        self.assertEqual(m[0]['text'].count('\n- '), 2)


class NonChineseReplyTest(_Fixture):
    EN = 'I have finished the implementation of the feature and all of the tests are passing now, please review the change when you can.'
    EN_LONG = (EN + ' ') * 4

    def _post(self, key, text):
        cam = self._cam(key, state='idle')
        studio._post_camera_reply(self.conn, cam, text)
        return cam

    def _has_resend(self):
        return studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE text LIKE "%请用中文重发%"')['n']

    def test_short_english_annotated_not_resent(self):
        f, key, r = self._kickoff('e1')
        self._post(key, self.EN)
        self.assertEqual(self._has_resend(), 0)
        self.assertEqual(len(self._notices('%原文英文%')), 1)
        ev = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="reply-non-chinese"')
        self.assertEqual(len(ev), 1)
        # 注意标注消息不投递给会话
        self.assertEqual(self._notices('%原文英文%')[0]['target'], 'web')

    def test_long_english_translated_when_cmd_configured(self):
        f, key, r = self._kickoff('e2')
        studio.CONFIG_OVERRIDES['reply_translate_cmd'] = 'cat'
        with mock.patch.object(studio.subprocess, 'run',
                               return_value=mock.Mock(returncode=0, stdout='我已经完成了这个功能，测试全部通过，请你验收。')) as run:
            self._post(key, self.EN_LONG)
        run.assert_called_once()
        self.assertEqual(len(self._notices('[系统翻译]%')), 1)
        self.assertIn('我已经完成了', self._notices('[系统翻译]%')[0]['text'])
        self.assertEqual(self._has_resend(), 0)

    def test_long_english_without_translator_falls_back_to_annotation(self):
        f, key, r = self._kickoff('e3')
        with mock.patch.object(studio.subprocess, 'run') as run:
            self._post(key, self.EN_LONG)
        run.assert_not_called()                      # 没配翻译命令：不花钱、不调用
        self.assertEqual(len(self._notices('%原文英文%')), 1)
        self.assertEqual(self._notices('[系统翻译]%'), [])

    def test_translator_failure_falls_back(self):
        f, key, r = self._kickoff('e4')
        studio.CONFIG_OVERRIDES['reply_translate_cmd'] = 'false'
        with mock.patch.object(studio.subprocess, 'run', return_value=mock.Mock(returncode=1, stdout='')):
            self._post(key, self.EN_LONG)
        self.assertEqual(len(self._notices('%原文英文%')), 1)

    def test_mixed_chinese_english_is_not_flagged(self):
        f, key, r = self._kickoff('e5')
        self._post(key, '已完成，改了 `studio.py` 里的 budget_guard，测试全部通过，请你看一下 the result 是否符合预期，谢谢。')
        self.assertEqual(self._notices('%原文英文%'), [])
        self.assertEqual(studio.rows(self.conn, 'SELECT * FROM events WHERE kind="reply-non-chinese"'), [])




class QuietFlushTest(CardBase):
    """评审跟进①：10 分钟限流压住的通知，窗口结束后补发一条合并通知。"""
    def _noon(self, plus=0):
        noon = studio.datetime.datetime.now(studio.datetime.timezone(studio.datetime.timedelta(hours=8))).replace(hour=12)
        t = noon.timestamp()
        while t < time.time() + plus:
            t += 86400
        return t + plus

    def test_suppressed_cards_get_one_merged_notice_after_window(self):
        self.away()
        r1 = self.user_card('受众定哪个？')
        # 后两张是必须单独到用户手上的卡（--human、不可逆）：不并入头卡，只是通知被 10 分钟限流压住
        r2 = self.user_card('需要你插 U 盾', meta=dict(human=True), options=['已插', '做不了'])
        r3 = self.user_card('删除旧数据表', kind='gate', gate='irreversible', options=['审批', '驳回'])
        self.assertEqual(len(self.notified), 1)                       # 只弹了第一张
        self.assertIsNone(studio.flush_quiet_cards(self.conn))        # 窗口还没结束：不补发
        t = self._noon()
        studio.meta_set(self.conn, 'card_push_at', t - studio.CARD_MERGE_SECONDS - 5)
        text = studio.flush_quiet_cards(self.conn, t)
        self.assertIn('这段时间又来了 2 张卡', text)
        self.assertIn(f'#{r2["id"]}', text)
        self.assertIn(f'#{r3["id"]}', text)
        self.assertNotIn(f'#{r1["id"]}', text)
        self.assertEqual(len(self.notified), 2)
        self.assertEqual(studio.flush_quiet_cards(self.conn, t + 1), None)     # 补发过不重复
        ev = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="card-quiet-flush"')
        self.assertEqual(len(ev), 1)

    def test_answered_cards_are_not_included(self):
        self.away()
        self.user_card('受众定哪个？')
        r2 = self.user_card('需要你插 U 盾', meta=dict(human=True), options=['已插', '做不了'])
        studio.close_report(self.conn, r2['id'], 'x', 'executive')
        t = self._noon()
        studio.meta_set(self.conn, 'card_push_at', t - studio.CARD_MERGE_SECONDS - 5)
        self.assertIsNone(studio.flush_quiet_cards(self.conn, t))
        self.assertEqual(len(self.notified), 1)


class PlainNudgeTest(CardBase):
    """评审跟进②：普通请示 / 审批挂满 6 小时并进一条合并催办，每天最多一次；阻塞卡催办不变。"""
    def _age(self, rid, hours):
        base = self._t()           # 以「评估时刻」（未来的北京时间中午）为基准算挂了多久
        self.conn.execute('UPDATE reports SET holder_since=?, created_at=? WHERE id=?',
                          (base - hours * 3600, base - hours * 3600, rid))
        self.conn.commit()

    def _t(self, plus=0):
        noon = studio.datetime.datetime.now(studio.datetime.timezone(studio.datetime.timedelta(hours=8))).replace(hour=12)
        t = noon.timestamp()
        while t < time.time():
            t += 86400
        return t + plus

    def test_plain_ask_nudged_after_six_hours_once_a_day(self):
        old = self.user_card('受众定哪个？'); new = self.user_card('价格定多少？')
        self._age(old['id'], 30); self._age(new['id'], 3)
        t = self._t()
        text = studio.user_ask_nudge(self.conn, t)
        self.assertIn('1 张普通请示', text)
        self.assertIn(f'#{old["id"]}', text)
        self.assertNotIn(f'#{new["id"]}', text)                       # 没满 6 小时的不催
        self.assertIsNone(studio.user_ask_nudge(self.conn, t + 3600))  # 一天内不再催
        self.assertIsNotNone(studio.user_ask_nudge(self.conn, t + 86400 + 60))   # 隔天又催

    def test_not_nudged_before_six_hours(self):
        self._age(self.user_card('受众定哪个？')['id'], 5)
        self.assertIsNone(studio.user_ask_nudge(self.conn, self._t()))

    def test_merged_with_blocking_nudge_in_one_message(self):
        plain = self.user_card('受众定哪个？')
        block = self.user_card('需要你插 U 盾', meta=dict(human=True), options=['已插', '做不了'])
        self._age(plain['id'], 10); self._age(block['id'], 3)
        before = studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE sender="assistant" AND kind="reply"')['n']
        text = studio.user_ask_nudge(self.conn, self._t())
        self.assertIn('还有 1 张卡在等你', text)
        self.assertIn('另有 1 张普通请示', text)
        after = studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE sender="assistant" AND kind="reply"')['n']
        self.assertEqual(after - before, 1)                           # 合并成一条消息

    def test_blocking_nudge_unchanged_and_configurable(self):
        block = self.user_card('需要你插 U 盾', meta=dict(human=True), options=['已插', '做不了'])
        self._age(block['id'], 3)
        t = self._t()
        self.assertIn('还有 1 张卡在等你', studio.user_ask_nudge(self.conn, t))
        self.assertIsNone(studio.user_ask_nudge(self.conn, t + 60))    # 同一批 6 小时内不重复
        studio.CONFIG_OVERRIDES['user_ask_plain_nudge_hours'] = 1
        plain = self.user_card('受众定哪个？'); self._age(plain['id'], 2)
        self.assertIn('1 张普通请示', studio.user_ask_nudge(self.conn, t + 120) or '')


if __name__ == '__main__':
    unittest.main()
