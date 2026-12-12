"""#54 自迭代②少打扰：开工卡合一（批量批准 / 取消勾选 / 改配置）、问进度系统直接回贴、英文回复代译不再叫执行者重写。"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from test_kickoff_note import KickoffNoteTest as _Base  # noqa: E402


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


if __name__ == '__main__':
    unittest.main()
