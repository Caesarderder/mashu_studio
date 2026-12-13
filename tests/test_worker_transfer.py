"""#64 worker 在 bot 之间转交：同一个 worker 接着干，之后的通报 / 请示 / send up 去新 bot；未结上报随转；
权限（用户、bot 转自己名下的；worker 自己转、跨工作区、不存在的 bot 被拒）；留流转记录；没转过的行为不变。"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402


class TransferBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t64-')
        base = Path(self.tmp.name)
        self._orig_home, self._orig_ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir(parents=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, notify=False)
        (base / 'proj').mkdir()
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(base / 'proj'), 'demo', '演示项目')
        self.qa = studio.bot_add(self.conn, 'demo', 'QA')
        self.pm = studio.bot_add(self.conn, 'demo', 'PM')
        self.qa_cam = self._cam('producer', None, 'qa-bot', '%3', bot='qa')
        self.pm_cam = self._cam('producer', None, 'pm-bot', '%4', bot='pm')
        _, self.key, _ = studio.pitch(self.conn, 'demo', 'bug-1', '需求', title='登录坏了', by=self.qa_cam, plan='# 方案\n')
        self.crew = self._cam('crew', self.key, '风筝', '%1')

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_ov)
        self.tmp.cleanup()

    def _cam(self, role, key, name, pane, bot=None, state='idle'):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, stage_no, state, pane, started_at, last_active, last_stop, updated, bot) '
            'VALUES(?,?,?,?,1,?,?,50.0,100.0,200.0,?,?)', (role, 'demo', key, name, state, pane, time.time(), bot))
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def _msgs(self, **where):
        sql = 'SELECT * FROM messages WHERE ' + ' AND '.join(f'{k}=?' for k in where)
        return studio.rows(self.conn, sql, *where.values())


class TransferEffectTest(TransferBase):
    def test_user_transfer_moves_worker_reports_and_notifies(self):
        self.assertEqual(studio.seq_bot(self.conn, 'demo', self.key), 'qa')
        r = studio.create_report(self.conn, 'ask', self.crew, 'demo', self.key, '这样行吗？', holder='producer', msg_type='ask')
        self.assertEqual(r['bot'], 'qa')
        before = studio.camera(self.conn, self.crew['id'])
        res = studio.worker_transfer(self.conn, 'demo', f'#{studio.seq_num(self.key)}', 'bot:PM', '问题已确认，请排期')
        self.assertEqual((res['from_bot'], res['to_bot']), ('qa', 'pm'))
        # 归属、未结上报、还没投递的请示消息都到了 PM
        self.assertEqual(studio.seq_bot(self.conn, 'demo', self.key), 'pm')
        self.assertEqual(studio.report(self.conn, r['id'])['bot'], 'pm')
        self.assertEqual(self._msgs(report_id=r['id'], kind='report')[0]['target'], 'producer:demo@pm')
        # 流转记录
        tr = studio.transfers_of(self.conn, 'demo', self.key)
        self.assertEqual([(t['from_bot'], t['to_bot'], t['note']) for t in tr], [('qa', 'pm', '问题已确认，请排期')])
        # PM 收到承接消息（带交接说明），QA 在线收到通报，worker 在跑收到「你现在归 PM」
        pm_msgs = [m for m in self._msgs(target='producer:demo@pm') if m['kind'] == 'notice']
        self.assertTrue(pm_msgs and '问题已确认，请排期' in pm_msgs[-1]['text'])
        self.assertTrue(self._msgs(target='producer:demo@qa', kind='notice'))
        self.assertTrue(self._msgs(target=f'crew:demo/{self.key}', kind='notice'))
        # 不打断：同一个会话，状态没动
        after = studio.camera(self.conn, self.crew['id'])
        self.assertEqual((after['id'], after['state'], after['claude_sid']), (before['id'], before['state'], before['claude_sid']))

    def test_after_transfer_up_and_done_go_to_new_bot(self):
        studio.worker_transfer(self.conn, 'demo', self.key, 'PM')
        dest = studio.resolve_address(self.conn, self.crew, 'up')
        self.assertEqual(dest['holder'], 'producer')
        r = studio.create_report(self.conn, 'ask', self.crew, 'demo', self.key, '新问题', holder='producer', msg_type='ask')
        self.assertEqual(r['bot'], 'pm')
        self.assertEqual(self._msgs(report_id=r['id'], kind='report')[0]['target'], 'producer:demo@pm')
        done = studio.create_report(self.conn, 'sequence-done', None, 'demo', self.key, '完成了', holder='producer')
        self.assertEqual(studio.report_route(self.conn, done), ('demo@pm', 'producer:demo@pm'))

    def test_idle_worker_gets_no_wakeup_and_prompt_mentions_new_owner(self):
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (self.crew['id'],))
        self.conn.commit()
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            studio.worker_transfer(self.conn, 'demo', self.key, 'pm', '排期')
        self.assertFalse(self._msgs(target=f'crew:demo/{self.key}'))                    # 不为一条通报叫醒 worker
        crew = self._cam('crew', self.key, '新风筝', '%7')
        txt = studio.system_prompt(self.conn, crew)
        self.assertIn('你现在归 bot「PM」管', txt)

    def test_untouched_worker_prompt_unchanged(self):
        self.assertNotIn('你现在归 bot', studio.system_prompt(self.conn, self.crew))

    def test_state_shows_new_bot_and_flow(self):
        studio.worker_transfer(self.conn, 'demo', self.key, 'pm', '排期')
        studio.worker_transfer(self.conn, 'demo', self.key, 'qa', '再看看')
        with mock.patch.object(studio, 'alive_panes', return_value={'%1', '%3', '%4'}):
            st = studio.status_data(self.conn)
        film = next(x for x in st['films'] if x['id'] == 'demo')
        s = next(x for x in film['sequences'] if x['key'] == self.key)
        self.assertEqual(s['bot'], 'qa')
        self.assertEqual([(t['from_bot'], t['to_bot']) for t in s['transfers']], [('qa', 'pm'), ('pm', 'qa')])
        self.assertEqual(next(b for b in film['bots'] if b['id'] == 'qa')['seqs'], [self.key])


class TransferPermissionTest(TransferBase):
    def test_bot_can_transfer_own_worker_but_not_others(self):
        res = studio.worker_transfer(self.conn, 'demo', self.key, 'PM', '', by_cam=self.qa_cam)
        self.assertEqual(res['to_bot'], 'pm')
        with self.assertRaisesRegex(ValueError, '只能转自己名下'):
            studio.worker_transfer(self.conn, 'demo', self.key, 'QA', '', by_cam=self.qa_cam)        # 现在是 PM 的了

    def test_worker_cannot_transfer_itself(self):
        with self.assertRaisesRegex(ValueError, '不能自己转'):
            studio.worker_transfer(self.conn, 'demo', self.key, 'PM', '', by_cam=self.crew)
        self.assertEqual(studio.seq_bot(self.conn, 'demo', self.key), 'qa')

    def test_rejects_unknown_other_workspace_deleted_and_same_bot(self):
        for to, why in (('nobody', '没有 bot'), ('bot:other/PM', '跨工作区'), ('dev:laptop/demo', '跨工作区'), ('QA', '已经在')):
            with self.assertRaisesRegex(ValueError, why):
                studio.worker_transfer(self.conn, 'demo', self.key, to, '')
        studio.bot_remove(self.conn, 'demo', 'PM', to='QA')
        with self.assertRaisesRegex(ValueError, '没有 bot'):
            studio.worker_transfer(self.conn, 'demo', self.key, 'PM', '')
        self.assertEqual(studio.transfers_of(self.conn, 'demo', self.key), [])

    def test_web_api_user_only(self):
        with mock.patch.object(studio, 'agent_depth', return_value=1):
            with self.assertRaisesRegex(ValueError, '只给用户本人'):
                studio.worker_transfer_api(self.conn, dict(film='demo', seq=self.key, to='PM'), peer_pid=123)
        r = studio.worker_transfer_api(self.conn, dict(film='demo', seq=self.key, to='PM', note='x'))
        self.assertEqual(r['to_name'], 'PM')

    def test_cli_roles(self):
        def args(**kw):
            a = dict(action='transfer', ref=f'#{studio.seq_num(self.key)}', to='bot:PM', note='n', film=None, json=True)
            a.update(kw)
            return type('A', (), a)()
        with mock.patch.object(studio, 'caller', return_value=self.crew):
            with self.assertRaises(studio.MashuError):
                studio.cmd_worker(args())
        with mock.patch.object(studio, 'caller', return_value=None), mock.patch.object(studio, 'agent_depth', return_value=1):
            with self.assertRaises(studio.MashuError) as cm:               # 去掉 MASHU_SESSION 的 agent 也算 agent
                studio.cmd_worker(args())
            self.assertEqual(cm.exception.code, 'permission_denied')
        with mock.patch.object(studio, 'caller', return_value=self.qa_cam), mock.patch('builtins.print'):
            studio.cmd_worker(args())
        self.assertEqual(studio.seq_bot(self.conn, 'demo', self.key), 'pm')


if __name__ == '__main__':
    unittest.main()
