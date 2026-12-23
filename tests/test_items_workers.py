"""三层推进：麻薯 → 工作区 bot → worker。独立 tmux 服务器 + 假 claude，走真实的调度器一拍。"""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from items_base import ItemsCase, api, bots, bus, runtime, service, store, studio
from items import proposals

FAKE = """#!/usr/bin/env bash
printf '%s\\n' "START SESSION=$MASHU_SESSION ROLE=$MASHU_ROLE PWD=$PWD" >> "$MASHU_HOME/fake.log"
for a in "$@"; do printf 'ARG:%s\\n' "$a" >> "$MASHU_HOME/fake-$MASHU_SESSION.log"; done
while IFS= read -r line; do printf 'IN:%s\\n' "$line" >> "$MASHU_HOME/fake-$MASHU_SESSION.log"; done
"""


class _FastTime:
    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def sleep(secs):
        time.sleep(min(secs, 0.02))


class WorkersCase(ItemsCase):
    def setUp(self):
        super().setUp()
        from tmux_isolation import isolate_tmux
        isolate_tmux(self)
        fake = self.base / 'fake-claude'
        fake.write_text(FAKE)
        fake.chmod(0o755)
        studio.CONFIG_OVERRIDES.update(claude=str(fake), item_idle_grace_seconds=0, item_stall_minutes=10_000,
                                       self_iterate_enabled=False)     # 旧的每日自迭代会起后台线程
        for attr, value in (('time', _FastTime()), ('WARMUP_SECONDS', 0), ('MEMORY', self.base / 'memory'),
                            ('MEMORY_INDEX', self.base / 'memory' / 'index.md')):
            patcher = mock.patch.object(studio, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ['MASHU_NO_BG_REFRESH'] = '1'
        bots.sync_project_bots(self.conn)
        self.bot = bots.add(self.conn, '文档 bot', 'demo', purpose='维护说明文档')

    # ---- 工具 ----
    def tick(self, n=1):
        for _ in range(n):
            studio.tick(self.conn)

    def cams(self, role, state='live'):
        states = studio.ACTIVE if state == 'live' else ('ended',)
        marks = ','.join('?' * len(states))
        return studio.rows(self.conn, f'SELECT * FROM cameras WHERE role=? AND state IN ({marks}) ORDER BY id', role, *states)

    def stop_turn(self, cam, text='好'):
        with mock.patch.dict(os.environ, {'MASHU_SESSION': str(cam['id'])}), \
                mock.patch.object(studio, 'read_payload', lambda: {'session_id': cam['claude_sid'], 'last_assistant_message': text}):
            studio.main(['hook-stop'])

    def ok(self, *argv, session=None):
        code, out = self.cli(*argv, session=session)
        self.assertEqual(code, 0, out)
        return out

    def refused(self, *argv, session=None):
        code, out = self.cli(*argv, session=session)
        self.assertNotEqual(code, 0, out)
        return out

    def task_with_bot(self, title='补一段使用说明'):
        self.ok('task', 'add', '--title', title, '--bot', self.bot['id'], '--done-means', 'README 多一段用法')
        item = store.items(self.conn)[0]
        self.tick(2)                      # 派活消息 → 开 bot 会话
        [boss] = self.cams('bot')
        return item, boss

    def dispatched(self):
        item, boss = self.task_with_bot()
        self.ok('task', 'dispatch', str(item['num']), '--brief', '在 README 末尾补一段用法', session=boss)
        self.tick(2)
        [worker] = self.cams('worker')
        self.stop_turn(boss)
        return item, studio.camera(self.conn, boss['id']), worker


class ChainTest(WorkersCase):
    def test_held_workspace_says_so_and_only_the_owner_word_releases_it(self):
        item, boss = self.task_with_bot()
        bots.set_held('demo', True, dirs=[str(self.repo)])
        card = next(c for c in api.home(self.conn)['tasks'] if c['id'] == item['id'])
        self.assertEqual(card['headline'], bots.HELD_NOTE)                              # 页面上看得出，不像卡住
        self.assertTrue(card['workspace']['title'].endswith('（暂不派工）'))
        self.assertIn(bots.HELD_NOTE, studio.system_prompt(self.conn, boss))
        self.assertIn('现在不派工的工作区', bots.manager_extra(self.conn))
        code, out = self.cli('task', 'dispatch', str(item['num']), '--brief', '改 README', session=boss)
        self.assertNotEqual(code, 0, out)
        self.assertIn(bots.HELD_NOTE, out)
        self.assertEqual(self.cams('worker'), [])
        code, out = self.cli('hub', 'workspace', 'release', 'demo', session=boss)        # bot 不能自己放开
        self.assertNotEqual(code, 0, out)
        self.assertTrue(bots.held('demo'))
        self.ok('hub', 'workspace', 'release', 'demo')
        self.assertEqual((bots.held('demo'), studio.protected_dir(self.repo / 'README.md')), ('', ''))
        self.ok('task', 'dispatch', str(item['num']), '--brief', '改 README', session=boss)
        self.ok('hub', 'workspace', 'protect', 'demo')
        self.assertEqual(studio.protected_dir(self.repo / 'README.md'), str(self.repo))   # 目录记着

    def test_message_to_a_finished_worker_is_answered_not_swallowed(self):
        item, boss, worker = self.dispatched()
        self.stop_turn(worker, '做完了')
        store.close(self.conn, item['id'], 'canceled', actor=store.OWNER, comment='不做了')
        studio.end_camera(self.conn, worker['id'], 'wrap')
        studio.post(self.conn, 'executive', 'worker:1', 'chat', '改了哪个文件？', target='worker:1')
        self.tick(2)
        note = studio.one(self.conn, 'SELECT text FROM messages WHERE channel="worker:1" AND kind="notice"')
        self.assertIn('已经结束', note['text'])
        self.assertIn(self.bot['name'], note['text'])

    def test_full_bot_slots_retire_the_longest_idle_one(self):
        studio.CONFIG_OVERRIDES['item_bot_slots'] = 1
        other = bots.add(self.conn, '另一个 bot', 'demo')
        studio.post(self.conn, 'executive', bots.channel(self.bot), 'chat', '在吗', target=bots.target(self.bot))
        self.tick(2)
        first = bots.camera(self.conn, self.bot)
        studio.post(self.conn, 'executive', bots.channel(other), 'chat', '你呢', target=bots.target(other))
        self.tick(2)
        self.assertIsNone(studio.one(self.conn, 'SELECT 1 x FROM cameras WHERE role="bot" AND bot=? AND pane IS NOT NULL', other['id']))
        self.stop_turn(first)                      # 第一个说完闲下来，让出名额
        self.tick(3)
        self.assertEqual(studio.camera(self.conn, first['id'])['ended_reason'], 'offduty')
        self.assertIsNotNone(bots.camera(self.conn, other)['pane'])

    def test_archived_project_bot_still_dispatches_and_its_files_still_open(self):
        import server
        item, boss = self.task_with_bot()
        self.conn.execute('UPDATE films SET archived=1 WHERE id="demo"')
        self.conn.commit()
        self.assertTrue(server.viewable(self.conn, (self.repo / 'README.md').resolve()))
        self.ok('task', 'dispatch', str(item['num']), '--brief', '改 README', '--cwd', str(self.repo), session=boss)

    def test_protected_folder_gets_no_worker_and_no_edits(self):
        item, boss = self.task_with_bot()
        studio.CONFIG_OVERRIDES['protected_workspaces'] = {'other': dict(dirs=[str(self.repo)])}
        code, out = self.cli('task', 'dispatch', str(item['num']), '--brief', '改 README', session=boss)
        self.assertNotEqual(code, 0, out)
        self.assertIn(bots.HELD_NOTE, out)
        self.assertEqual(self.cams('worker'), [])
        self.assertIn(bots.HELD_NOTE, studio.memory_guard(self.conn, boss, 'Edit', dict(file_path=str(self.repo / 'README.md'))))
        self.assertEqual(studio.memory_guard(self.conn, boss, 'Edit', dict(file_path=str(self.base / 'other.md'))), '')

    def test_full_chain(self):
        item, boss = self.task_with_bot()
        self.assertEqual(boss['bot'], self.bot['id'])
        self.assertIn('补一段使用说明', boss['prompt'])
        prompt = studio.system_prompt(self.conn, boss)
        self.assertIn('你是工作区 bot「文档 bot」', prompt)
        self.assertIn('维护说明文档', prompt)

        self.ok('task', 'dispatch', str(item['num']), '--brief', '在 README 末尾补一段用法', session=boss)
        self.tick(2)
        [worker] = self.cams('worker')
        self.assertEqual(worker['bot'], self.bot['id'])
        self.assertEqual(studio.camera_cwd(self.conn, worker), self.repo)
        self.assertIn(f'Task #{item["num"]}', studio.system_prompt(self.conn, worker))
        self.stop_turn(boss)
        home = api.home(self.conn)
        self.assertEqual(home['workers'], dict(running=1))
        self.assertEqual((home['tasks'][0]['workers'], home['tasks'][0]['workers_running']), (dict(running=1, total=1), 1))
        self.assertEqual(home['tasks'][0]['workspace']['id'], 'demo')
        [row] = api.workers(self.conn)['workers']
        self.assertEqual((row['bot']['id'], row['item']['num'], row['state']), (self.bot['id'], item['num'], 'working'))
        self.assertIn(f'Task #{item["num"]}', api.worker(self.conn, row['id'])['messages'][0]['text'])
        self.assertEqual(api.detail(self.conn, item['id'])['steps'][0]['state'], 'now')

        shot = self.repo / 'shot.txt'
        shot.write_text('ok')
        self.ok('task', 'deliver', str(item['num']), 'README 已补用法', '--file', str(shot), session=worker)
        self.assertEqual(store.get(self.conn, item['id'])['status'], 'working')       # 先给 bot 核对
        self.stop_turn(worker)
        self.tick(2)
        self.assertEqual(self.cams('worker'), [])                                     # 做完就结束
        inbox = (studio.HOME / f'fake-{boss["id"]}.log').read_text()
        self.assertIn('README 已补用法', inbox)

        boss = studio.camera(self.conn, boss['id'])
        self.ok('task', 'deliver', str(item['num']), 'README 末尾多了一段用法', session=boss)
        done = store.get(self.conn, item['id'])
        self.assertEqual(done['status'], 'needs_you')
        self.assertEqual(api.home(self.conn)['needs_you'][0]['id'], item['id'])
        self.assertEqual([s['state'] for s in store.steps(self.conn, item['id'])], ['done'])

        self.assertNotIn('工作台邮件', json.dumps(api.messages(self.conn, 'mashu'), ensure_ascii=False))   # 内部邮件不进机主对话
        self.assertTrue(studio.one(self.conn, 'SELECT 1 x FROM messages WHERE channel="mail:mashu" AND target="assistant"'))
        out = service.action(self.conn, item['id'], dict(action='accept', version=done['version'], key='ok-1'))['item']
        self.assertEqual(out['status'], 'done')
        self.assertEqual(out['workers'], dict(running=0, total=1))

    def test_return_goes_back_to_bot_and_worker_resumes(self):
        item, boss, worker = self.dispatched()
        self.ok('task', 'deliver', str(item['num']), '初版', session=worker)
        self.stop_turn(worker)
        self.ok('task', 'deliver', str(item['num']), '请看初版', session=boss)
        self.tick(2)
        live = store.get(self.conn, item['id'])
        out = service.action(self.conn, item['id'], dict(action='return', version=live['version'], key='r1', text='少了例子'))
        self.assertEqual(out['item']['status'], 'working')
        self.tick(2)
        boss = self.cams('bot')[-1]
        self.assertIn('少了例子', (studio.HOME / f'fake-{boss["id"]}.log').read_text())
        self.ok('task', 'msg', str(item['num']), '--type', 'handoff', '补一个例子', session=boss)
        self.tick(2)
        [again] = self.cams('worker')
        self.assertEqual(again['seq_key'], worker['seq_key'])                          # 还是那个 worker
        self.ok('task', 'deliver', str(item['num']), '补了例子', session=again)

    def test_bot_question_goes_to_manager_not_owner(self):
        item, boss = self.task_with_bot()
        self.ok('task', 'ask', str(item['num']), '用中文还是英文？', '--options', '中文|英文', '--recommend', '中文', session=boss)
        self.assertNotEqual(store.get(self.conn, item['id'])['status'], 'needs_you')
        self.tick(2)
        [mashu] = self.cams('assistant')
        self.ok('task', 'ask', str(item['num']), '说明用中文还是英文？', '--options', '中文|英文', '--recommend', '中文',
                session=mashu)
        live = store.get(self.conn, item['id'])
        self.assertEqual(live['status'], 'needs_you')
        service.action(self.conn, item['id'], dict(action='answer', version=live['version'], key='q', choice='中文'))
        self.assertTrue(studio.one(self.conn, 'SELECT 1 x FROM hub_mail WHERE type="reply" AND recipient=?', self.bot['id']))


class RuleTest(WorkersCase):
    def test_only_owner_and_manager_add_tasks_and_dispatch_needs_a_listed_task(self):
        item, boss = self.task_with_bot()
        self.assertIn('propose', self.refused('task', 'add', '--title', 'bot 自己加', session=boss))
        with self.assertRaises(store.ItemError):
            store.create(self.conn, title='绕过命令行', actor=self.bot['id'])
        self.refused('task', 'dispatch', '--brief', '没带编号', session=boss)
        hidden = store.create(self.conn, title='只在记录里', actor='system', bot_id=self.bot['id'])
        self.assertFalse(hidden['listed'])
        self.assertIn('不在机主的 Task 列表', self.refused('task', 'dispatch', str(hidden['num']), '--brief', 'x', session=boss))
        self.ok('task', 'hold', str(item['num']))
        self.assertIn('先放着', self.refused('task', 'dispatch', str(item['num']), '--brief', 'x', session=boss))
        self.assertEqual([(t['held'], t['status']) for t in api.home(self.conn)['parked']], [(True, 'planned')])
        self.ok('task', 'resume', str(item['num']))
        self.ok('task', 'dispatch', str(item['num']), '--brief', 'x', session=boss)
        other = bots.add(self.conn, '别的 bot', 'company')
        cam = studio.create_camera(self.conn, 'bot', None, None, 'p', bot=other['id'])
        self.assertIn('不归你负责', self.refused('task', 'dispatch', str(item['num']), '--brief', 'x', session=cam))
        mashu = studio.create_camera(self.conn, 'assistant', None, None, 'p')
        self.assertIn('不直接派 worker', self.refused('task', 'dispatch', str(item['num']), '--brief', 'x', session=mashu))
        self.refused('hub', 'bot', 'add', '偷建的', '--workspace', 'demo', session=mashu)
        self.refused('send', 'user', '我直接找你', session=cam)

    def test_status_never_wakes(self):
        item = self.item(title='只记进展', bot_id=self.bot['id'])
        res = bus.send(self.conn, store.MANAGER, self.bot['id'], 'status', '知会一下', item=item)
        self.assertFalse(res['wakes'])
        self.tick(3)
        self.assertEqual(self.cams('bot'), [])
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM messages WHERE delivered=0')['n'], 0)
        self.assertIn('知会一下', json.dumps(api.events_page(self.conn, item['id']), ensure_ascii=False))

    def test_proposal_needs_owner(self):
        item, boss = self.task_with_bot()
        before = len(api.home(self.conn)['tasks'])
        self.ok('task', 'propose', '顺手把 CI 修了', '--why', '最近三次都红', session=boss)
        [p] = proposals.listing(self.conn)
        self.assertEqual(len(api.home(self.conn)['tasks']), before)
        mashu = studio.create_camera(self.conn, 'assistant', None, None, 'p')
        self.ok('task', 'proposal', 'ask', str(p['id']), session=mashu)
        home = api.home(self.conn)
        self.assertEqual(len(home['tasks']), before)
        self.assertEqual([x['title'] for x in home['proposals']], ['顺手把 CI 修了'])
        self.assertEqual(home['needs_you'], [])                                   # 提议单独一块，不重复
        service.decide_proposals(self.conn, dict(accept=[str(p['id'])], reject=[], key='p1'))
        titles = [t['title'] for t in api.home(self.conn)['tasks']]
        self.assertIn('顺手把 CI 修了', titles)
        self.assertEqual(proposals.listing(self.conn), [])
        again = service.decide_proposal(self.conn, p['id'], dict(action='accept'))          # 重复提交不重复建
        self.assertEqual(again['item']['title'], '顺手把 CI 修了')
        self.assertEqual(sum(t == '顺手把 CI 修了' for t in [i['title'] for i in store.items(self.conn)]), 1)

    def test_dangerous_command_needs_owner_approval(self):
        item, boss, worker = self.dispatched()
        seen = []
        with mock.patch.dict(os.environ, {'MASHU_SESSION': str(worker['id'])}), mock.patch.object(studio, 'deny', seen.append):
            studio._pretool('Bash', {'command': 'git push origin main'})
        self.assertIn('机主批准', seen[0])
        self.ok('task', 'ask', str(item['num']), '推送到 main', '--gate', 'prod', session=worker)
        live = store.get(self.conn, item['id'])
        self.assertEqual(live['status'], 'needs_you')
        service.action(self.conn, item['id'], dict(action='answer', version=live['version'], key='g', choice='批准'))
        seen.clear()
        with mock.patch.dict(os.environ, {'MASHU_SESSION': str(worker['id'])}), mock.patch.object(studio, 'deny', seen.append):
            studio._pretool('Bash', {'command': 'git push origin main'})
        self.assertEqual(seen, [])


class FailureTest(WorkersCase):
    def kill(self, cam):
        subprocess.run(['tmux', '-L', studio.CONFIG_OVERRIDES['tmux_socket'], 'kill-pane', '-t', cam['pane']], check=True)

    def states(self, item):
        return [w['state'] for w in runtime.of_item(self.conn, item['id'])]

    def test_killed_worker_is_noticed_and_bot_is_told(self):
        item, boss, worker = self.dispatched()
        self.kill(worker)
        self.tick(3)
        self.assertEqual(self.states(item), ['failed'])
        self.assertIn('进程退出了却没交代', store.get(self.conn, item['id'])['headline'])
        self.assertIn('重派', (studio.HOME / f'fake-{boss["id"]}.log').read_text())
        self.assertIn('作废', self.refused('task', 'deliver', str(item['num']), '迟到的结果', session=worker))

    def test_turn_ending_without_report_counts_and_third_time_stops(self):
        item, boss, worker = self.dispatched()
        for attempt in (1, 2, 3):
            worker = self.cams('worker')[-1]
            self.stop_turn(worker, '我先停一下')
            self.tick(2)
            self.assertEqual(self.states(item).count('failed'), attempt)
            if attempt < 3:
                boss = self.cams('bot')[-1]
                self.ok('task', 'dispatch', str(item['num']), '--brief', '再试', session=boss)
                self.tick(2)
        live = store.get(self.conn, item['id'])
        self.assertEqual(live['status'], 'needs_you')
        self.assertEqual([o['id'] for o in api.home(self.conn)['needs_you'][0]['ask']['options']], ['再试一次', '取消这件事'])
        boss = self.cams('bot')[-1]
        self.refused('task', 'dispatch', str(item['num']), '--brief', '第四次', session=boss)
        service.action(self.conn, item['id'], dict(action='answer', version=live['version'], key='b', choice='再试一次'))
        self.ok('task', 'dispatch', str(item['num']), '--brief', '换个办法', session=boss)

    def test_unhandled_report_reaches_owner_anyway(self):
        item, boss, worker = self.dispatched()
        self.ok('task', 'deliver', str(item['num']), '做完了', session=worker)
        self.stop_turn(worker)
        studio.CONFIG_OVERRIDES['item_handover_minutes'] = 0
        self.tick(2)
        boss = self.cams('bot')[-1]
        self.stop_turn(boss)                          # bot 看完什么都没做
        self.tick(2)
        self.assertEqual(store.get(self.conn, item['id'])['status'], 'needs_you')

    def test_restart_keeps_tasks_waits_and_sessions(self):
        item, boss, worker = self.dispatched()
        self.ok('task', 'add', '--title', '等审核', '--headline', '等着')
        other = store.items(self.conn, q='等审核')[0]
        store.wait(self.conn, other['id'], '审核邮件', dict(type='time', at='2020-01-01T00:00'), actor='owner')
        self.conn.close()                             # 服务重启：只有库和 tmux 还在
        self.conn = studio.db()
        self.addCleanup(self.conn.close)
        self.tick(2)
        self.assertEqual(self.states(item), ['running'])
        self.assertEqual(self.cams('worker')[0]['id'], worker['id'])
        self.assertEqual(self.cams('bot')[0]['id'], boss['id'])
        self.assertEqual(store.get(self.conn, other['id'])['status'], 'working')
        self.ok('task', 'deliver', str(item['num']), '重启后照样能交', session=worker)

    def test_stalled_task_is_handed_to_manager_once(self):
        studio.CONFIG_OVERRIDES['item_stall_minutes'] = 0
        item = self.item(title='没人管的事', bot_id='')
        self.tick(3)
        mails = studio.rows(self.conn, 'SELECT * FROM hub_mail WHERE recipient="mashu" AND type="handoff"')
        self.assertEqual(len(mails), 1)
        self.assertIn('没人管的事', mails[0]['text'])
        store.set_held(self.conn, item['id'], True, actor='owner')
        self.tick(3)
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM hub_mail WHERE type="handoff"')['n'], 1)


class CodexTest(WorkersCase):
    """bot 选 codex：bot 和它派的 worker 都用 codex 开（假 codex，不开真实会话）。"""

    def test_codex_bot_and_worker(self):
        codex = self.base / 'fake-codex'
        codex.write_text('#!/usr/bin/env bash\nif [ "$1" = --version ]; then echo "codex-cli 0.172.0"; exit 0; fi\n'
                         'printf "%s\\n" "HOME=$CODEX_HOME" "$@" >> "$MASHU_HOME/codex-$MASHU_SESSION.log"\ncat > /dev/null\n')
        codex.chmod(0o755)
        studio.CONFIG_OVERRIDES['codex'] = str(codex)
        bots.edit(self.conn, self.bot['id'], cli='codex', model='gpt-6.2-sol', effort='high')
        item, boss, worker = self.dispatched()
        for cam, marker in ((boss, '你是工作区 bot'), (worker, '你是 worker')):
            self.assertEqual(studio.cam_provider(self.conn, cam), 'codex')
            log = (studio.HOME / f'codex-{cam["id"]}.log').read_text()
            self.assertIn('codex-home', log)
            self.assertIn('gpt-6.2-sol', log)
            self.assertIn(marker, log)


class OrcaLikeTest(WorkersCase):
    def test_tmux_restart_reattaches_worker_and_bot_sessions(self):
        item, boss, worker = self.dispatched()
        subprocess.run(['tmux', '-L', studio.CONFIG_OVERRIDES['tmux_socket'], 'kill-server'], check=True)
        time.sleep(1.1)                                  # tmux 启动时间按秒记
        with mock.patch.object(studio, 'has_transcript', lambda cwd, sid: True):
            self.tick(5)
            [again] = self.cams('worker')
            self.assertEqual((again['seq_key'], again['resume_sid']), (worker['seq_key'], worker['claude_sid']))
            self.assertEqual([w['state'] for w in runtime.of_item(self.conn, item['id'])], ['running'])
            studio.post(self.conn, 'executive', f'bot:{self.bot["id"]}', 'chat', '还在吗', target=f'bot:{self.bot["id"]}')
            self.tick(2)
            self.assertEqual(self.cams('bot')[-1]['resume_sid'], boss['claude_sid'])

    def test_second_chat_is_a_separate_session_with_shared_memory(self):
        item, boss = self.task_with_bot()
        chat = bots.add_chat(self.conn, self.bot['id'], '闲聊')
        studio.post(self.conn, 'executive', chat['channel'], 'chat', '以后回答短一点', target=chat['channel'])
        self.tick(2)
        cams = self.cams('bot')
        self.assertEqual(sorted(studio.channel_of(c) for c in cams), sorted([f'bot:{self.bot["id"]}', chat['channel']]))
        second = next(c for c in cams if studio.channel_of(c) == chat['channel'])
        self.ok('hub', 'soul', 'edit', '--add', '回答短一点', '--quote', '以后回答短一点', session=second)
        self.assertIn('回答短一点', studio.collaboration_context(self.conn, studio.camera(self.conn, boss['id'])))
        mine = next(b for b in api.bot_list(self.conn)['bots'] if b['id'] == self.bot['id'])
        self.assertEqual(mine['chats'][-1]['channel'], chat['channel'])

    def test_routine_with_a_bot_wakes_it(self):
        self.ok('task', 'add', '--title', '每周看数据', '--type', 'routine', '--field', 'every=week', '--bot', self.bot['id'])
        item = store.items(self.conn)[0]
        store.wait(self.conn, item['id'], '到周一', dict(type='time', at='2020-01-01T09:00'), actor='owner')
        self.tick(3)
        self.assertEqual(store.get(self.conn, item['id'])['status'], 'working')
        self.assertTrue(self.cams('bot'))


class MigrationTest(ItemsCase):
    def test_project_bots_become_workspace_bots_and_keep_data(self):
        f = studio.film(self.conn, 'demo')
        studio.ensure_brain(f)
        src = studio.brainmem.paths(f['path'])
        src['memory'].write_text(src['memory'].read_text() + '\n- 2026-12-01 机主喜欢短句\n')
        original = src['memory'].read_text()
        created = bots.sync_project_bots(self.conn)
        self.assertEqual([(c['id'], c['workspace']) for c in created], [('demo', 'demo')])
        self.assertEqual(bots.sync_project_bots(self.conn), [])
        self.assertIn('机主喜欢短句', (bots.home('demo') / 'memory.md').read_text())
        self.assertEqual(src['memory'].read_text(), original)                          # 原文件不动
        cam = studio.create_camera(self.conn, 'producer', 'demo', None, 'p')
        prompt = studio.system_prompt(self.conn, cam)
        self.assertIn(str(bots.home('demo') / 'memory.md'), prompt)
        self.assertNotIn(str(src['memory']), prompt)
        self.assertIn('你是工作区 bot', prompt)
        self.assertEqual(studio.channel_of(cam), 'demo')                               # 频道和历史照旧
        code, out = self.cli('new-feature', 'demo', 'x', '--brief', '没挂 Task', '--plan', str(self.base / 'nope'),
                             session=cam)
        self.assertNotEqual(code, 0)
        self.assertIn('--task', out)

    def test_demo_data(self):
        code, out = self.cli('task', 'demo')
        self.assertEqual(code, 0, out)
        first = store.items(self.conn, include_closed=True)
        self.cli('task', 'demo')
        self.assertEqual(len(store.items(self.conn, include_closed=True)), len(first))
        home = api.home(self.conn)
        self.assertEqual(len(home['needs_you']), 5)
        self.assertGreater(home['needs_you_more'], 0)
        self.assertEqual(len(home['focus']['items']), 7)
        self.assertTrue(home['proposals'] and home['parked'])
        self.assertNotIn('（记录）旧版登录页下线', [t['title'] for t in home['tasks']])
        self.assertTrue(api.tree(self.conn)['workspaces'] and api.workspaces(self.conn)['workspaces'])


if __name__ == '__main__':
    unittest.main()
