"""#51 到用户手上的卡减量：重复刷卡合并、通报进简报、同轮合并、对话中不弹通知、催办只催阻塞卡；
开工 / 验收 / 上线 / 不可逆 / --human / 外部卡必须照样单独到用户手上（AC3），被合并的卡查得到（AC4）。"""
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
from test_selfiter_1201_harness import Base  # noqa: E402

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


if __name__ == '__main__':
    unittest.main()
