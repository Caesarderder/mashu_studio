"""#58 工作区 bot：bot 表与迁移、一个 bot 一个会话、bot:<名> 地址、新建 / 删除只能用户本人、删除规则、
完成通报回到所属 bot、没建过新 bot 的项目行为不变。"""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT))

import studio  # noqa: E402
import brain_memory as bm  # noqa: E402
import test_budget_stale_archive as base  # noqa: E402


class BotBase(base.BudgetStaleArchiveTest):
    def _bot_cam(self, bot, state='idle', pane='%9'):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, pane, started_at, last_active, last_stop, updated, bot) '
            'VALUES("producer",?,NULL,?,?,?,50.0,100.0,200.0,?,?)',
            (self.film['id'], f'bot-{bot}', state, pane, studio.time.time(), bot))
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def _args(self, **kw):
        a = dict(action='list', name=None, new_name=None, film='demo', scope=None, dirs=None, purpose=None, why=None, rename=None,
                 default=False, to=None, new_default=None, dry_run=False, json=True)
        a.update(kw)
        return type('A', (), a)()


class MigrationTest(BotBase):
    def test_every_film_gets_exactly_one_default_bot_and_rerun_is_noop(self):
        studio.ensure_main_bot(self.conn, 'demo')
        bs = studio.bots_of(self.conn, 'demo')
        self.assertEqual([b['id'] for b in bs], ['main'])
        self.assertTrue(bs[0]['is_default'])
        self.assertEqual(bs[0]['name'], '演示项目 默认 bot')
        self.conn.execute('DELETE FROM bots')
        self.conn.commit()
        dry = studio.migrate_bots(self.conn, dry=True)
        self.assertEqual(dry['created'], ['demo'])
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM bots')['n'], 0)       # 预览不写
        studio.migrate_bots(self.conn)
        again = studio.migrate_bots(self.conn)
        self.assertEqual(again['created'], [])
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM bots')['n'], 1)

    def test_existing_producer_session_and_features_belong_to_default_bot(self):
        old = self._make_producer()                                   # 迁移前的子脑会话：cameras.bot 为空
        f, key, _ = studio.pitch(self.conn, 'demo', 'old-feat', '需求', title='旧功能')
        self.conn.execute('UPDATE sequences SET bot=NULL WHERE key=?', (key,))
        self.conn.commit()
        self.assertEqual(studio.active_producer(self.conn, 'demo')['id'], old['id'])
        self.assertEqual(studio.seq_bot(self.conn, 'demo', key), 'main')
        self.assertEqual(studio.channel_of(old), 'demo')                # 老频道、老目标不变
        self.assertEqual(studio.target_of(old), 'producer:demo')
        self.assertEqual(studio.producer_target(self.conn, 'demo', key), 'producer:demo')

    def test_single_bot_prompt_has_no_bot_text(self):
        prod = self._make_producer()
        f = studio.film(self.conn, 'demo')
        self.assertEqual(studio.bot_roster_text(self.conn, f, studio.bot_of_cam(self.conn, prod)), '')
        self.assertNotIn('你是 bot', studio.system_prompt(self.conn, prod))
        self.assertEqual(studio.producer_prompt(f, '额外'), studio.producer_prompt(f, '额外', studio.default_bot(self.conn, 'demo')))


class BotLifecycleTest(BotBase):
    def test_add_rename_and_names_unique(self):
        b = studio.bot_add(self.conn, 'demo', '自迭代 bot', scope_dirs='mashu, tests', scope_text='自迭代闭环', purpose='跑自迭代')
        self.assertEqual(b['scope_dirs'], ['mashu', 'tests'])
        self.assertFalse(b['is_default'])
        self.assertRegex(b['id'], r'^b\d+$')                               # 中文名转不出 ascii，用 b2 这样的短名
        self.assertEqual(studio.bot_add(self.conn, 'demo', 'other bot')['id'], 'other-bot')
        self.assertEqual(studio.find_bot(self.conn, 'demo', '自迭代 bot')['id'], b['id'])
        with self.assertRaises(ValueError):
            studio.bot_add(self.conn, 'demo', '自迭代 BOT')
        w = studio.bot_add(self.conn, 'demo', 'web')
        self.assertEqual(w['id'], 'web')
        studio.bot_edit(self.conn, 'demo', 'web', name='网站 bot')
        self.assertEqual(studio.find_bot(self.conn, 'demo', 'web')['name'], '网站 bot')
        with self.assertRaises(ValueError):
            studio.bot_edit(self.conn, 'demo', 'web', name='自迭代 bot')

    def test_second_bot_has_own_session_channel_and_brain_dir(self):
        b = studio.bot_add(self.conn, 'demo', 'web', scope_text='官网', purpose='维护官网')
        cam = studio.create_camera(self.conn, 'producer', 'demo', None, 'p', bot=b['id'])
        self.assertEqual(cam['name'], 'web')
        self.assertEqual(studio.channel_of(cam), 'demo@web')
        self.assertEqual(studio.target_of(cam), 'producer:demo@web')
        self.assertEqual(studio.parse_channel('demo@web'), ('demo', None, 'web'))
        self.assertEqual(studio.split_channel('demo@web'), ('demo', None))
        main = studio.create_camera(self.conn, 'producer', 'demo', None, 'p')
        self.assertEqual(studio.active_producer(self.conn, 'demo')['id'], main['id'])
        self.assertEqual(studio.active_producer(self.conn, 'demo', 'web')['id'], cam['id'])
        self.assertEqual(studio.camera_of_channel(self.conn, 'demo@web')['id'], cam['id'])
        self.assertEqual(studio.camera_of_channel(self.conn, 'demo')['id'], main['id'])
        f = studio.film(self.conn, 'demo')
        text = studio.system_prompt(self.conn, cam)
        self.assertIn('你是 bot「web」', text)
        self.assertIn('官网', text)
        self.assertIn('bot:', text)
        self.assertTrue((Path(f['path']) / '.mashu' / 'brain' / 'bots' / 'web' / 'soul.md').is_file())
        self.assertFalse((Path(f['path']) / '.mashu' / 'brain' / 'soul.md').exists())         # 默认 bot 的人格没被动
        self.assertIn('你是 bot「演示项目 默认 bot」', studio.system_prompt(self.conn, main))      # 有多个 bot 时默认 bot 也知道名册
        self.assertEqual(studio.handoff_path(self.conn, cam), studio.film_docs(f) / 'bots' / 'web' / 'handoff.md')
        self.assertEqual(studio.handoff_path(self.conn, main), studio.film_docs(f) / 'handoff.md')

    def test_collab_context_keeps_bot_profile(self):
        """#552：首条消息的 hook 不能把非默认 bot 的人格换回默认 bot 的。"""
        b = studio.bot_add(self.conn, 'demo', 'web', scope_text='官网', purpose='维护官网')
        cam = studio.create_camera(self.conn, 'producer', 'demo', None, 'p', bot=b['id'])
        studio.system_prompt(self.conn, cam)
        self.assertNotIn('人格与守则已更新', studio.collaboration_context(self.conn, cam))

    def test_brain_memory_paths_per_bot(self):
        root = Path(tempfile.mkdtemp(prefix='mashu-bot-brain-'))
        self.assertEqual(bm.brain_dir(root, 'main'), bm.brain_dir(root))
        self.assertEqual(bm.brain_dir(root, 'web'), bm.brain_dir(root) / 'bots' / 'web')
        made = bm.ensure(root, 'demo', '演示', '网站 bot', '', '', '2026-12-12', bot_id='web', intro='我是网站 bot')
        self.assertEqual(len(made), 2)
        self.assertIn('我是网站 bot', (bm.brain_dir(root) / 'bots' / 'web' / 'soul.md').read_text())
        self.assertIn('km_id: memory.brain-demo-bot-web-soul', (bm.brain_dir(root) / 'bots' / 'web' / 'soul.md').read_text())
        self.assertEqual(bm.lint(root, 'web'), [])
        self.assertIn('你在这个项目的人格', bm.render(root, bot_id='web'))
        self.assertEqual(bm.render(root), '')                                                  # 默认 bot 的没建，互不串


class RoutingTest(BotBase):
    def setUp(self):
        super().setUp()
        self.web = studio.bot_add(self.conn, 'demo', 'web', scope_text='官网')
        self.default_cam = self._make_producer()
        self.web_cam = self._bot_cam('web')

    def test_feature_opened_by_bot_hangs_under_it_and_done_goes_back_to_it(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'site-feat', '需求', title='官网改版', by=self.web_cam, plan='# 方案\n')
        self.assertEqual(studio.seq_bot(self.conn, 'demo', key), 'web')
        # 执行者请示（up）：归 web，不归默认 bot
        crew = self._make_crew(key)
        dest = studio.resolve_address(self.conn, crew, 'up')
        self.assertEqual(dest['holder'], 'producer')
        r = studio.create_report(self.conn, 'ask', crew, 'demo', key, '这样行吗？', holder='producer', msg_type='ask')
        self.assertEqual(r['bot'], 'web')
        self.assertEqual([x['id'] for x in studio.open_reports(self.conn, 'producer', 'demo', 'web')], [r['id']])
        self.assertEqual(studio.open_reports(self.conn, 'producer', 'demo', 'main'), [])
        m = studio.one(self.conn, 'SELECT * FROM messages WHERE report_id=? AND kind="report"', r['id'])
        self.assertEqual(m['target'], 'producer:demo@web')
        self.assertEqual(m['channel'], 'demo@web')
        # 默认 bot 不能处理别人名下的上报
        with self.assertRaises(studio.MashuError) as cm:
            studio.check_holder(self.conn, studio.report(self.conn, r['id']), self.default_cam)
        self.assertEqual(cm.exception.code, 'wrong_bot')
        studio.check_holder(self.conn, studio.report(self.conn, r['id']), self.web_cam)       # 所属 bot 可以

    def test_sequence_done_report_to_owner_bot(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'site-feat', '需求', title='官网改版', by=self.web_cam, plan='# 方案\n')
        r = studio.create_report(self.conn, 'sequence-done', None, 'demo', key, '完成了', holder='producer')
        self.assertEqual(r['bot'], 'web')
        self.assertEqual(studio.report_route(self.conn, r), ('demo@web', 'producer:demo@web'))

    def test_default_bot_features_still_go_to_default(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'main-feat', '需求', title='默认的功能')
        self.assertEqual(studio.seq_bot(self.conn, 'demo', key), 'main')
        r = studio.create_report(self.conn, 'sequence-done', None, 'demo', key, '完成了', holder='producer')
        self.assertEqual(studio.report_route(self.conn, r), ('demo', 'producer:demo'))

    def test_bot_sourced_card_shows_in_its_own_channel(self):
        r = studio.create_report(self.conn, 'ask', self.web_cam, 'demo', None, '选哪个？', options=['A', 'B'], msg_type='ask')
        self.assertEqual(r['bot'], 'web')
        card = studio.one(self.conn, 'SELECT * FROM messages WHERE report_id=? AND kind="card"', r['id'])
        self.assertEqual(card['channel'], 'demo@web')

    def test_deliver_to_bot_target_creates_that_bot_session(self):
        mid = studio.post(self.conn, 'executive', 'demo@web', 'chat', '你好 web', target='producer:demo@web')
        self.conn.execute('DELETE FROM cameras WHERE id=?', (self.web_cam['id'],))
        self.conn.commit()
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            studio.deliver(self.conn)
        made = studio.one(self.conn, 'SELECT * FROM cameras WHERE role="producer" AND bot="web" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(made)
        self.assertIn('bot「web」', made['prompt'])
        self.assertIn('你好 web', made['prompt'])
        self.assertEqual(studio.one(self.conn, 'SELECT delivered FROM messages WHERE id=?', mid)['delivered'], 1)

    def test_user_chat_to_bot_channel_targets_bot(self):
        self.assertEqual(studio.bot_target('demo', 'web'), 'producer:demo@web')
        ch, tgt, f = studio.schedule_target(self.conn, 'demo@web')
        self.assertEqual((ch, tgt), ('demo@web', 'producer:demo@web'))
        self.assertEqual(studio.schedule_target(self.conn, 'demo')[:2], ('demo', 'producer:demo'))
        with self.assertRaises(ValueError):
            studio.schedule_target(self.conn, 'demo@nope')

    def test_offduty_checks_only_own_bot_reports(self):
        self.conn.execute('UPDATE cameras SET last_stop=1, last_active=0, state="idle" WHERE id IN (?,?)',
                          (self.default_cam['id'], self.web_cam['id']))
        self.conn.commit()
        f, key, _ = studio.pitch(self.conn, 'demo', 'site-feat', '需求', title='官网改版', by=self.web_cam, plan='# 方案\n')
        studio.create_report(self.conn, 'ask', self._make_crew(key), 'demo', key, '问', holder='producer', msg_type='ask')
        with mock.patch.object(studio, 'alive_panes', return_value={'%2', '%9'}), mock.patch.object(studio, 'tmux', return_value=''):
            studio.offduty_producers(self.conn)
        self.assertEqual(studio.camera(self.conn, self.default_cam['id'])['state'], 'ended')      # 默认 bot 没活，收工
        self.assertEqual(studio.camera(self.conn, self.web_cam['id'])['state'], 'idle')          # web 手上有上报，不收


class AddressTest(BotBase):
    def setUp(self):
        super().setUp()
        studio.bot_add(self.conn, 'demo', 'web', scope_text='官网')
        studio.bot_add(self.conn, 'demo', 'cli')
        self.default_cam = self._make_producer()
        self.web_cam = self._bot_cam('web')

    def test_bot_address_between_bots(self):
        dest = studio.resolve_address(self.conn, self.web_cam, 'bot:cli')
        self.assertEqual((dest['route'], dest['bot']), ('bot', 'cli'))
        res = studio.send_message(self.conn, self.web_cam, 'bot:cli', '帮我看下 cli 的参数', msg_type='fyi')
        self.assertEqual(res['route'], 'bot')
        m = studio.one(self.conn, 'SELECT * FROM messages WHERE id=?', res['message_id'])
        self.assertEqual(m['target'], 'producer:demo@cli')
        self.assertIn('来自 bot「web」', m['text'])
        self.assertIn('mashu send bot:web', m['text'])
        self.assertEqual(studio.delivery_text(self.conn, m), m['text'])                      # 不再套「主脑 · 指示」
        with self.assertRaises(studio.MashuError):
            studio.resolve_address(self.conn, self.web_cam, 'bot:web')                       # 不能发给自己
        with self.assertRaises(studio.MashuError) as cm:
            studio.resolve_address(self.conn, self.web_cam, 'bot:不存在')
        self.assertEqual(cm.exception.code, 'not_found')

    def test_user_and_assistant_can_address_bot_by_name(self):
        dest = studio.resolve_address(self.conn, None, 'bot:demo/cli')
        self.assertEqual((dest['route'], dest['bot']), ('bot', 'cli'))
        b = studio.find_bot(self.conn, 'demo', 'web')
        self.assertEqual(studio.bot_addr(b), 'bot:web')

    def test_crew_can_only_reach_own_bot(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'site-feat', '需求', title='官网', by=self.web_cam, plan='# 方案\n')
        crew = self._make_crew(key)
        ok = studio.resolve_address(self.conn, crew, 'bot:web')
        self.assertEqual((ok['route'], ok['holder']), ('report', 'producer'))
        with self.assertRaises(studio.MashuError) as cm:
            studio.resolve_address(self.conn, crew, 'bot:cli')
        self.assertEqual(cm.exception.code, 'route_denied')
        me = studio.me_data(self.conn, crew)
        self.assertEqual(me['bot']['id'], 'web')
        self.assertTrue(any('所属 bot「web」' in x for x in me['can_send']))
        me_p = studio.me_data(self.conn, self.web_cam)
        self.assertTrue(any(x.startswith('bot:cli') for x in me_p['can_send']))

    def test_remote_address_for_bots(self):
        from connector import mailbox
        a = mailbox.parse_addr('dev:mbp2/mashu/engine')
        self.assertEqual((a['kind'], a['film'], a['bot']), ('bot', 'mashu', 'engine'))
        self.assertEqual(mailbox.parse_addr('dev:mbp2/mashu')['kind'], 'producer')            # 老格式不变
        self.assertEqual(mailbox.parse_addr('dev:mbp2/mashu#3')['kind'], 'crew')
        self.assertIn('bot', mailbox.role_label('dev:mbp2/mashu/engine'))
        self.assertEqual(studio.remote_self_addr(self.web_cam, 'mbp1'), 'dev:mbp1/demo/web')
        self.assertEqual(studio.remote_self_addr(self.default_cam, 'mbp1'), 'dev:mbp1/demo')

    def test_remote_landing_goes_to_named_bot(self):
        from connector import mailbox
        rm = mailbox
        dest, why = studio._remote_dest_local(self.conn, rm, 'mbp1', 'dev:mbp1/demo/cli')
        self.assertEqual((dest['holder'], dest['bot'], why), ('producer', 'cli', ''))
        dest, why = studio._remote_dest_local(self.conn, rm, 'mbp1', 'dev:mbp1/demo/nope')
        self.assertNotIn('bot', dest)
        self.assertIn('转给默认 bot', why)


class PermissionAndDeleteTest(BotBase):
    def test_bot_cli_can_add_edit_and_read_but_cannot_create_default_or_manage_other_projects(self):
        prod = self._make_producer()
        with mock.patch.object(studio, 'caller', return_value=prod), mock.patch('builtins.print'):
            for act in ('add', 'migrate'):
                with self.assertRaises(studio.MashuError) as cm:
                    studio.cmd_bot(self._args(action=act, name='x', default=True))
                self.assertEqual(cm.exception.code, 'permission_denied', act)
            studio.cmd_bot(self._args(action='add', name='web'))
            studio.cmd_bot(self._args(action='rename', name='web', new_name='网站 bot'))
            studio.cmd_bot(self._args(action='edit', name='web', scope='官网', purpose='维护官网'))
            studio.cmd_bot(self._args(action='show', name='web'))
            with self.assertRaises(studio.MashuError):
                studio.cmd_bot(self._args(action='list', film='missing'))
        with mock.patch.object(studio, 'caller', return_value=dict(prod, film_id='another')):
            with self.assertRaises(studio.MashuError) as cm:
                studio.cmd_bot(self._args(action='edit', name='web', scope='其他'))
            self.assertEqual(cm.exception.code, 'permission_denied')
        bots = studio.bots_api(self.conn, dict(action='list', film='demo'))['bots']
        self.assertEqual([(b['id'], b['is_default']) for b in bots], [('main', True), ('web', False)])
        self.assertEqual((bots[1]['name'], bots[1]['scope_text'], bots[1]['purpose']), ('网站 bot', '官网', '维护官网'))

    def test_delete_and_replace_default_are_one_approved_mutation(self):
        from server import Handler

        prod = self._make_producer()
        studio.bot_add(self.conn, 'demo', 'web')
        f, key, _ = studio.pitch(self.conn, 'demo', 'task', '需求', title='任务')
        with mock.patch.object(studio, 'caller', return_value=prod), mock.patch('builtins.print'):
            args = self._args(action='remove', name='main', new_default='web')
            studio.cmd_bot(args)
            studio.cmd_bot(args)
        pending = studio.rows(self.conn, 'SELECT * FROM reports WHERE kind="bot-action" AND status="open"')
        self.assertEqual(len(pending), 1)
        rid = pending[0]['id']
        self.assertEqual(studio.default_bot_id(self.conn, 'demo'), 'main')
        handler = Handler.__new__(Handler)
        handler.headers = {'Sec-Fetch-Site': 'same-origin', 'Origin': f'http://localhost:{handler.port}'}
        data = dict(report_id=rid, text=studio.BOT_ACTION_OPTIONS[0])
        with mock.patch.object(handler, 'peer_pid', return_value=None):
            with self.assertRaises(studio.MashuError):
                handler.route(self.conn, '/api/answer', data)
            with self.assertRaises(studio.MashuError):
                handler.route(self.conn, '/api/bots', dict(action='set-default', film='demo', bot='web'))
            with self.assertRaises(studio.MashuError):
                handler.route(self.conn, '/api/worker-transfer', dict(film='demo', seq=key, to='web'))
        with mock.patch.object(handler, 'peer_pid', return_value=4321), mock.patch.object(studio, 'agent_depth', return_value=0):
            made = handler.route(self.conn, '/api/bots', dict(action='add', film='demo', name='support'))
        self.assertEqual(made['bot']['id'], 'support')
        # 新建 bot 会让既有卡片的工作区版本失效，重新按当前范围申请。
        with mock.patch.object(studio, 'caller', return_value=prod), mock.patch('builtins.print'):
            studio.cmd_bot(args)
        data['report_id'] = studio.one(self.conn, 'SELECT MAX(id) id FROM reports WHERE kind="bot-action"')['id']
        handler.headers['X-Mashu-Gateway'] = '1'
        handler.headers['X-Mashu-Workbench-Session'] = 'f' * 64
        with mock.patch.object(handler, 'peer_pid', return_value=4321), mock.patch.object(studio, 'agent_depth', return_value=0):
            with mock.patch('selfiter_sources.connector_status', return_value={'pid': 999}):
                with self.assertRaises(studio.MashuError):
                    handler.route(self.conn, '/api/answer', data)
            with mock.patch('selfiter_sources.connector_status', return_value={'pid': 4321}), mock.patch.object(studio, 'alive_panes', return_value=set()):
                done = handler.route(self.conn, '/api/answer', data)
                replay = handler.route(self.conn, '/api/answer', data)
        self.assertEqual((done['action_status'], replay), ('executed', done))
        self.assertEqual(studio.default_bot_id(self.conn, 'demo'), 'web')
        self.assertEqual(studio.seq_bot(self.conn, 'demo', key), 'web')
        self.assertEqual(studio.camera(self.conn, prod['id'])['state'], 'ended')
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM audit WHERE action="bot-remove"')['n'], 1)

    def test_default_approval_rechecks_state_and_rejection_preserves_default(self):
        prod = self._make_producer()
        studio.bot_add(self.conn, 'demo', 'web')
        args = self._args(action='set-default', name='web')

        def request():
            with mock.patch.object(studio, 'caller', return_value=prod), mock.patch('builtins.print'):
                studio.cmd_bot(args)
            return studio.one(self.conn, 'SELECT MAX(id) id FROM reports WHERE kind="bot-action"')['id']

        def respond(rid, option):
            r = studio.answer_report(self.conn, rid, None, studio.BOT_ACTION_OPTIONS[option], trusted_bot_action=True)
            return studio.report_meta(r)['bot_action_status']

        self.assertEqual(respond(request(), 1), 'rejected')
        rid = request()
        studio.bot_edit(self.conn, 'demo', 'web', name='新名字')
        self.assertEqual(respond(rid, 0), 'failed')
        self.assertEqual(studio.default_bot_id(self.conn, 'demo'), 'main')
        self.assertEqual(respond(request(), 0), 'executed')
        self.assertEqual(studio.default_bot_id(self.conn, 'demo'), 'web')

    def test_user_in_terminal_can_manage(self):
        with mock.patch.object(studio, 'caller', return_value=None), mock.patch.object(studio, 'agent_depth', return_value=0), \
                mock.patch('builtins.print'):
            studio.cmd_bot(self._args(action='add', name='网站 bot', scope='官网', dirs='web,site'))
            studio.cmd_bot(self._args(action='rename', name='网站 bot', new_name='官网 bot'))
        b = studio.find_bot(self.conn, 'demo', '官网 bot')
        self.assertEqual(b['scope_dirs'], ['web', 'site'])

    def test_cannot_delete_last_bot(self):
        with self.assertRaisesRegex(ValueError, '最后一个'):
            studio.bot_remove(self.conn, 'demo', 'main')
        self.assertEqual(len(studio.bots_of(self.conn, 'demo')), 1)

    def test_delete_default_needs_new_default_and_moves_features(self):
        w = studio.bot_add(self.conn, 'demo', 'web')
        f, k1, _ = studio.pitch(self.conn, 'demo', 'f1', '需求', title='默认的')
        self.conn.execute('UPDATE sequences SET bot=NULL WHERE key=?', (k1,))        # 老功能：没记 bot = 默认
        web_cam = self._bot_cam('web')
        f, k2, _ = studio.pitch(self.conn, 'demo', 'f2', '需求', title='web 的', by=web_cam, plan='# 方案\n')
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, '新的默认'):
            studio.bot_remove(self.conn, 'demo', 'main')
        res = studio.bot_remove(self.conn, 'demo', 'main', new_default='web')
        self.assertEqual(res['new_default'], 'web')
        self.assertEqual([b['id'] for b in studio.bots_of(self.conn, 'demo')], ['web'])
        self.assertTrue(studio.default_bot(self.conn, 'demo')['is_default'])
        self.assertEqual(studio.seq_bot(self.conn, 'demo', k1), 'web')                # 被删默认 bot 名下的功能转过来了
        self.assertEqual(studio.seq_bot(self.conn, 'demo', k2), 'web')
        self.assertEqual(res['moved_features'], 1)

    def test_delete_bot_moves_open_features_and_reports_and_pending_messages(self):
        studio.bot_add(self.conn, 'demo', 'web')
        studio.bot_add(self.conn, 'demo', 'cli')
        web_cam = self._bot_cam('web')
        f, k, _ = studio.pitch(self.conn, 'demo', 'f2', '需求', title='web 的', by=web_cam, plan='# 方案\n')
        r = studio.create_report(self.conn, 'ask', self._make_crew(k), 'demo', k, '问', holder='producer', msg_type='ask')
        studio.post(self.conn, 'executive', 'demo@web', 'chat', '待投递', target='producer:demo@web')
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            res = studio.bot_remove(self.conn, 'demo', 'web', to='cli')
        self.assertEqual((res['to'], res['moved_open_features'], res['moved_reports']), ('cli', 1, 2))      # 它名下的上报：执行者的请示 + 开工卡
        self.assertEqual(studio.seq_bot(self.conn, 'demo', k), 'cli')
        self.assertEqual(studio.report(self.conn, r['id'])['bot'], 'cli')
        self.assertEqual(studio.one(self.conn, 'SELECT target FROM messages WHERE text="待投递"')['target'], 'producer:demo@cli')
        self.assertEqual(studio.camera(self.conn, web_cam['id'])['state'], 'ended')
        self.assertIsNone(studio.find_bot(self.conn, 'demo', 'web'))
        self.assertEqual(studio.default_bot_id(self.conn, 'demo'), 'main')               # 删普通 bot 不改默认

    def test_set_default_keeps_old_features_with_old_default(self):
        studio.bot_add(self.conn, 'demo', 'web')
        f, k, _ = studio.pitch(self.conn, 'demo', 'f1', '需求', title='默认的')
        self.conn.execute('UPDATE sequences SET bot=NULL WHERE key=?', (k,))
        self.conn.commit()
        studio.bot_set_default(self.conn, 'demo', 'web')
        self.assertEqual(studio.seq_bot(self.conn, 'demo', k), 'main')                   # 不跟着漂
        self.assertEqual(studio.default_bot_id(self.conn, 'demo'), 'web')

    def test_web_api(self):
        r = studio.bots_api(self.conn, dict(action='add', film='demo', name='网站 bot', scope_text='官网', purpose='维护官网'))
        self.assertEqual(r['bot']['name'], '网站 bot')
        self.assertEqual(len(studio.bots_api(self.conn, dict(action='list', film='demo'))['bots']), 2)
        studio.bots_api(self.conn, dict(action='remove', film='demo', bot='网站 bot'))
        with self.assertRaises(ValueError):
            studio.bots_api(self.conn, dict(action='remove', film='demo', bot='main'))


class StateTest(BotBase):
    def test_state_lists_bots_and_feature_owner(self):
        w = studio.bot_add(self.conn, 'demo', 'web')
        web_cam = self._bot_cam('web')
        f, k, _ = studio.pitch(self.conn, 'demo', 'f2', '需求', title='web 的', by=web_cam, plan='# 方案\n')
        with mock.patch.object(studio, 'alive_panes', return_value={'%9'}):
            st = studio.status_data(self.conn)
        film = next(x for x in st['films'] if x['id'] == 'demo')
        self.assertEqual([b['id'] for b in film['bots']], ['main', 'web'])
        web = film['bots'][1]
        self.assertEqual(web['channel'], 'demo@web')
        self.assertEqual(web['seqs'], [k])
        self.assertEqual(web['producer']['id'], web_cam['id'])
        self.assertIsNone(film['producer'])                                              # 默认 bot 没会话
        self.assertEqual(next(s for s in film['sequences'] if s['key'] == k)['bot'], 'web')


class ReviewFixesTest(BotBase):
    """独立评审（review-independent.md）6 条 + #57 重叠提醒按 bot 分发。"""

    def setUp(self):
        super().setUp()
        self.web = studio.bot_add(self.conn, 'demo', 'web')
        self.default_cam = self._make_producer()

    def test_1_report_for_deleted_bot_falls_back_to_default(self):
        web_cam = self._bot_cam('web')
        studio.bot_remove(self.conn, 'demo', 'web')
        r = studio.create_report(self.conn, 'ask', None, 'demo', None, '回信', holder='producer', msg_type='ask', bot='web')
        self.assertEqual(r['bot'], 'main')                                   # 修复前是 'web'：谁都处理不了
        studio.check_holder(self.conn, studio.report(self.conn, r['id']), self.default_cam)
        # 跨设备回信：发件会话所属的 bot 已删
        dest = studio._remote_dest_sender(dict(role='producer', film_id='demo', bot='web'))
        r2 = studio.create_report(self.conn, 'tell', None, dest['film_id'], None, '回信', holder='producer', bot=dest.get('bot'))
        self.assertEqual(r2['bot'], 'main')
        self.assertEqual([x['id'] for x in studio.open_reports(self.conn, 'producer', 'demo', 'main')], [r['id'], r2['id']])

    def test_2_fresh_session_rejects_unknown_bot(self):
        n = studio.one(self.conn, 'SELECT COUNT(*) n FROM cameras')['n']
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            for ch in ('demo@..', 'demo@nope'):
                with self.assertRaises(ValueError):
                    studio.fresh_session(self.conn, ch)
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM cameras')['n'], n)       # 没白占席位
        with mock.patch.object(studio, 'alive_panes', return_value=set()):
            studio.fresh_session(self.conn, 'demo@web')                                          # 真有的 bot 照常
        self.assertEqual(studio.one(self.conn, 'SELECT bot FROM cameras ORDER BY id DESC LIMIT 1')['bot'], 'web')

    def test_3_relaunch_keeps_main_after_default_changed(self):
        old = self._make_producer()                                           # 迁移前的老会话：cameras.bot 为空
        studio.bot_set_default(self.conn, 'demo', 'web')
        created = []
        real = studio.create_camera
        with mock.patch.object(studio, 'wrote_handoff', return_value=True), \
                mock.patch.object(studio, 'alive_panes', return_value=set()), \
                mock.patch.object(studio, 'launch', return_value=None), \
                mock.patch.object(studio, 'create_camera', side_effect=lambda *a, **k: created.append(k.get('bot')) or real(*a, **k)):
            studio.relaunch(self.conn, studio.camera(self.conn, old['id']))
        self.assertEqual(created, ['main'])

    def test_4_main_review_schedule_is_explicit_and_pinned(self):
        studio.CONFIG_OVERRIDES['brain_review_enabled'] = True
        studio._BRAIN_SCHED['at'] = 0
        studio.ensure_brain_schedules(self.conn)
        by_id = {x['id']: x for x in studio.schedules_all()}
        f = studio.film(self.conn, 'demo')
        main_sid, web_sid = studio.brain_schedule_id(f), studio.brain_schedule_id(f, 'web')
        self.assertEqual(by_id[main_sid]['to'], 'demo@main')
        self.assertEqual(by_id[web_sid]['to'], 'demo@web')
        studio.bot_set_default(self.conn, 'demo', 'web')
        self.assertEqual(studio.schedule_target(self.conn, 'demo@main')[:2], ('demo', 'producer:demo'))     # main 的复盘还是 main
        self.assertEqual(studio.schedule_target(self.conn, 'demo')[:2], ('demo@web', 'producer:demo@web'))   # 只写项目名 = 默认 bot
        # 老的（to 只写项目名）复盘任务在换默认 bot 时被钉成 @main
        studio.bot_set_default(self.conn, 'demo', 'main')
        studio.schedules_save(lambda lst: [dict(x, to='demo') if x.get('id') == main_sid else x for x in lst])
        studio.bot_set_default(self.conn, 'demo', 'web')
        self.assertEqual({x['id']: x['to'] for x in studio.schedules_all()}[main_sid], 'demo@main')

    def test_5_agent_cannot_bypass_by_unsetting_session(self):
        with mock.patch.object(studio, 'caller', return_value=None), mock.patch.object(studio, 'agent_depth', return_value=1):
            for act in ('add', 'remove', 'set-default'):
                with self.assertRaises(studio.MashuError) as cm:
                    studio.cmd_bot(self._args(action=act, name='x'))
                self.assertEqual(cm.exception.code, 'permission_denied')
        self.assertEqual(len(studio.bots_of(self.conn, 'demo')), 2)
        # 网页接口：请求方进程上面有 agent CLI 就拒绝改动，读不拒
        with mock.patch.object(studio, 'agent_depth', return_value=1):
            with self.assertRaisesRegex(ValueError, 'agent'):
                studio.bots_api(self.conn, dict(action='add', film='demo', name='偷建'), peer_pid=4242)
            self.assertEqual(len(studio.bots_api(self.conn, dict(action='list', film='demo'), peer_pid=4242)['bots']), 2)
        with mock.patch.object(studio, 'agent_depth', return_value=0):
            studio.bots_api(self.conn, dict(action='add', film='demo', name='用户建的'), peer_pid=4242)
        self.assertEqual(len(studio.bots_api(self.conn, dict(action='list', film='demo'))['bots']), 3)

    def test_6_delete_cleans_schedule_and_recreate_gets_new_id(self):
        studio.CONFIG_OVERRIDES['brain_review_enabled'] = True
        studio._BRAIN_SCHED['at'] = 0
        studio.ensure_brain_schedules(self.conn)
        f = studio.film(self.conn, 'demo')
        sid = studio.brain_schedule_id(f, 'web')
        self.assertIn(sid, {x['id'] for x in studio.schedules_all()})
        self.assertTrue(studio.meta_get(self.conn, 'brain-schedule:demo:web'))
        studio.ensure_brain(f, studio.find_bot(self.conn, 'demo', 'web'))                         # 建出旧的人格文件
        studio.bot_remove(self.conn, 'demo', 'web')
        self.assertNotIn(sid, {x['id'] for x in studio.schedules_all()})
        self.assertIsNone(studio.meta_get(self.conn, 'brain-schedule:demo:web'))
        again = studio.bot_add(self.conn, 'demo', 'web')                                          # 同名重建
        self.assertNotEqual(again['id'], 'web')                                                   # 新 id，不接旧人格
        self.assertTrue((bm.brain_dir(Path(f['path']), 'web') / 'soul.md').is_file())             # 旧文件还在磁盘上（不删）
        self.assertFalse((bm.brain_dir(Path(f['path']), again['id']) / 'soul.md').exists())
        # id 不撞别的 bot 的名字
        studio.bot_add(self.conn, 'demo', 'b3')
        self.assertNotEqual(studio.bot_add(self.conn, 'demo', '中文')['id'], 'b3')

    def test_57_overlap_alert_goes_to_owner_bot(self):
        web_cam = self._bot_cam('web')
        f, k, _ = studio.pitch(self.conn, 'demo', 'site', '需求', title='官网', by=web_cam, plan='# 方案\n')
        self._make_crew(k)
        f = studio.film(self.conn, 'demo')
        studio._overlap_notify(self.conn, f, 'p', [k], '[重叠] 测试', ['a.py'])
        got = lambda cid: [x['text'] for x in studio.rows(self.conn, 'SELECT text FROM peer_inbox WHERE camera_id=?', cid)]
        self.assertEqual(got(web_cam['id']), ['[重叠] 测试'])
        self.assertEqual(got(self.default_cam['id']), [])
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (web_cam['id'],))       # bot 不在线：攒着，会话回来补上
        self.conn.commit()
        studio._overlap_notify(self.conn, f, 'p', [k], '[重叠] 第二条', ['b.py'])
        self.assertEqual(json.loads(studio.meta_get(self.conn, 'overlap_backlog:demo:web')), ['[重叠] 第二条'])


class GatewayBotsTest(unittest.TestCase):
    """网关侧栏：summarize_state 的 bots 白名单；Bots 段每个 bot 一张卡、worker 按所属 bot 分；「+ 添加 bot」可点。"""
    FILM = {'id': 'demo', 'title': '我的游戏', 'path': '/secret/path', 'reports': 0,
            'producer': {'alive': True, 'busy': False},
            'bots': [dict(id='main', name='默认 bot', is_default=True, producer=None, detail='', reports=0, token='T'),
                     dict(id='b2', name='游戏引擎 bot', is_default=False, producer={'alive': True, 'busy': True, 'detail': '改渲染'},
                          detail='改渲染', reports=0, scope_text='渲染')],
            'sequences': [dict(key='1-a', num=1, title='渲染优化', status='busy', bot='b2'),
                          dict(key='2-b', num=2, title='文档', status='idle', bot=None)]}

    def test_summary_whitelist(self):
        from gateway import app as gwapp
        st = {'films': [self.FILM], 'inbox': [dict(film_id='demo', seq_key='1-a', kind='ask', bot='b2')]}
        p = gwapp.summarize_state(st)['projects'][0]
        self.assertEqual([b['id'] for b in p['bots']], ['main', 'b2'])
        self.assertEqual([b['channel'] for b in p['bots']], ['demo', 'demo@b2'])
        b2 = p['bots'][1]
        self.assertEqual((b2['state'], b2['pending'], b2['is_default']), ('answer', 1, False))
        self.assertEqual(set(b2), {'id', 'name', 'is_default', 'channel', 'state', 'pending', 'detail', 'detail_since'})
        self.assertEqual(p['sessions'][0]['bot'] if p['sessions'][0]['key'] == '1-a' else None, 'b2')
        text = json.dumps(gwapp.summarize_state(st), ensure_ascii=False)
        for bad in ('/secret', '"T"', 'scope_text'):
            self.assertNotIn(bad, text)

    def test_sidebar_cards_per_bot(self):
        import shutil
        if not shutil.which('node'):
            self.skipTest('需要 node')
        import test_gateway_sidebar as gs
        from gateway import app as gwapp
        proj = gwapp.summarize_state({'films': [self.FILM], 'inbox': []})['projects'][0]
        dev = {'name': 'studio', 'label': '工作室', 'mine': True, 'perm': 'control', 'owner': 'admin', 'status': 'ok', 'online': True,
               'url': 'http://studio.x', 'pending': 0, 'assistant': {'state': 'idle', 'pending': 0, 'detail': '', 'detail_since': None},
               'projects': [proj]}
        out = gs.run_gateway(f"""
DEVS = {json.dumps([dev], ensure_ascii=False)}; WS_OPEN = true; WS_ITEMS = new Set(['studio|demo']); OPEN_PJ.add('studio|demo@b2'); ME = {{username: 'a', role: 'admin'}};
console.log(JSON.stringify({{html: listHtml(), title: (SEL = {{dev: 'studio', ch: 'demo@b2'}}, curTitle())}}));""")
        html = out['html']
        heads = re.findall(r'class="bot-head [^"]*"[^>]*? data-dev="studio" data-ch="([^"]+)"', html)
        self.assertEqual(sorted(heads), ['demo', 'demo@b2'])
        self.assertIn('游戏引擎 bot', html)
        self.assertIn('<span class="bot-tag">默认</span>', html)
        body = html[html.index('data-ch="demo@b2"'):]
        self.assertIn('渲染优化', body[:body.index('class="bot-card')] if 'class="bot-card' in body else body)
        self.assertEqual(len(re.findall(r'data-addbot="studio\|demo"', html)), 1)
        self.assertIn('2 bot', html)
        self.assertEqual(out['title'], '游戏引擎 bot · 我的游戏 · 工作室')


# 只跑本文件的用例，不重复跑父类的
for _cls in (BotBase, MigrationTest, BotLifecycleTest, RoutingTest, AddressTest, PermissionAndDeleteTest, StateTest, ReviewFixesTest):
    for _n in [n for n in dir(base.BudgetStaleArchiveTest) if n.startswith('test_')]:
        if _n not in _cls.__dict__:
            setattr(_cls, _n, None)

if __name__ == '__main__':
    unittest.main()
