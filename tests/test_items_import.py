"""从 Orca / Task Workbench 导入：预演不写、重复不重复、来源只读、剔除清单、每个 bot 归各自的工作区。"""
import hashlib
import json
import sqlite3
import unittest
from pathlib import Path

from items_base import ItemsCase, api, bots, store, studio
from items import importers


def digest(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(root).rglob('*')) if p.is_file()}


class OrcaImportTest(ItemsCase):
    def setUp(self):
        super().setUp()
        self.root = self.base / 'orca-bots'
        self.make_bot('one', 'w_demo', 'codex',
                      soul='# 文档\n\n你负责演示项目的文档。\n\n跑 `orca bot item list` 看事项。\n\n```sh\norca orchestration send --to x\n```\n',
                      memory='- 2026-12-01 机主喜欢短句\n- 2026-12-02 用 ORCA_WORKTREE 找目录\n- 2026-12-03 密码是 hunter2hunter2\n',
                      topics={'style.md': '# 风格\n\n先结论后细节。', 'journal/2026-12-01.md': '今天整理了目录。'},
                      skills={'release-notes': '---\ndescription: 写发布说明\n---\n\n按模板写。\n', 'mashu-home': '旧插件\n',
                              'orca-cli': 'orca 用法\n'})
        self.make_bot('boss', '麻薯', 'claude', soul='# 麻薯\n\n说话简短。\n', memory='- 2026-12-05 称呼机主老板\n')
        self.make_bot('game', 'cg_仙诀', 'claude', soul='# 仙诀\n\n管仙诀这款游戏。\n', memory='')
        self.items = self.base / 'items.json'
        self.items.write_text(json.dumps([
            dict(uid='u-1', number=7, title='补接入文档', description='把 orca 里的步骤改掉\n保留正文', doneMeans='文档可跟着做',
                 status='needs_you', _bot='w_demo', createdAt=1700000000000, links=[dict(url='https://example.com/pr/1')]),
            dict(uid='u-2', number=8, title='旧的完成事项', status='done', _bot='w_demo'),
            dict(uid='u-3', number=9, title='等审核', status='waiting', wait=dict(note='等商店审核'), _bot='cg_仙诀'),
        ], ensure_ascii=False), encoding='utf-8')

    def make_bot(self, folder, name, agent, *, soul, memory, topics=None, skills=None):
        d = self.root / folder
        (d / 'memory').mkdir(parents=True)
        (d / 'skills').mkdir()
        (d / 'bot.json').write_text(json.dumps(dict(id=folder, name=name, agent=agent), ensure_ascii=False))
        (d / 'SOUL.md').write_text(soul, encoding='utf-8')
        (d / 'MEMORY.md').write_text(memory, encoding='utf-8')
        (d / 'AGENTS.md').write_text('orca 生成的说明')
        for rel, text in (topics or {}).items():
            (d / 'memory' / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / 'memory' / rel).write_text(text, encoding='utf-8')
        for skill, text in (skills or {}).items():
            (d / 'skills' / skill).mkdir()
            (d / 'skills' / skill / 'SKILL.md').write_text(text, encoding='utf-8')

    def run_import(self, *extra):
        return self.cli('import', 'orca', '--root', str(self.root), '--items-json', str(self.items), *extra)

    def test_preview_writes_nothing_and_lists_removals(self):
        before = digest(self.root)
        code, out = self.run_import()
        self.assertEqual(code, 0, out)
        self.assertIn('预演', out)
        for text in ('w_demo', '工作区 demo', '麻薯本人', 'game-', 'Orca 专属', '敏感内容（密码或口令）', 'skills/mashu-home', 'AGENTS.md'):
            self.assertIn(text, out)
        self.assertNotIn('hunter2', out)                       # 清单里不带敏感内容
        self.assertIn('Task：3 条', out)
        self.assertEqual([b['id'] for b in bots.listing(self.conn)], ['mashu'])
        self.assertEqual(store.items(self.conn, include_closed=True), [])
        self.assertEqual(digest(self.root), before)

    def test_apply_once_each_bot_keeps_its_own_and_rerun_is_noop(self):
        before = digest(self.root)
        code, out = self.run_import('--apply')
        self.assertEqual(code, 0, out)
        team = {b['name']: b for b in bots.listing(self.conn)}
        self.assertEqual(team['w_demo']['workspace'], 'demo')
        self.assertEqual(team['w_demo']['cli'], 'codex')
        self.assertEqual(bots.workspace(self.conn, team['cg_仙诀']['workspace'])['title'], '仙诀')
        home = bots.home(team['w_demo']['id'])
        soul, mem = (home / 'soul.md').read_text(), (home / 'memory.md').read_text()
        self.assertIn('你负责演示项目的文档', soul)
        self.assertNotIn('orca', soul.lower())
        self.assertIn('机主喜欢短句', mem)
        self.assertNotIn('ORCA_', mem)
        self.assertNotIn('hunter2', mem)
        self.assertIn('先结论后细节', (home / 'memory' / 'style.md').read_text())
        self.assertTrue((home / 'memory' / 'journal-2026-12-01.md').is_file())
        self.assertEqual(sorted(p.name for p in (home / 'skills').iterdir()), ['release-notes'])
        self.assertIn('称呼机主老板', (bots.home('mashu') / 'memory.md').read_text())
        self.assertNotIn('称呼机主老板', mem)                    # 各归各的

        found = {i['title']: i for i in store.items(self.conn, include_closed=True)}
        self.assertEqual(len(found), 3)
        self.assertTrue(all(not i['listed'] for i in found.values()))
        self.assertEqual(found['旧的完成事项']['status'], 'done')
        self.assertEqual(found['补接入文档']['status'], 'planned')              # 旧的待办不变成现在的待办
        self.assertEqual(found['补接入文档']['bot_id'], team['w_demo']['id'])
        self.assertIn('把 orca 里的步骤改掉', found['补接入文档']['fields']['detail'])      # 事项是历史，内容原样保留
        self.assertEqual(api.home(self.conn)['tasks'], [])
        self.assertEqual(api.home(self.conn)['needs_you'], [])

        counts = (len(store.items(self.conn, include_closed=True)), len(bots.listing(self.conn)),
                  studio.one(self.conn, 'SELECT COUNT(*) n FROM item_events')['n'])
        code, out = self.run_import('--apply')
        self.assertEqual(code, 0, out)
        self.assertEqual((len(store.items(self.conn, include_closed=True)), len(bots.listing(self.conn)),
                          studio.one(self.conn, 'SELECT COUNT(*) n FROM item_events')['n']), counts)
        self.assertEqual(digest(self.root), before)

    def test_single_bot(self):
        code, out = self.run_import('--apply', '--bot', 'cg_仙诀')
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(b['name'] for b in bots.listing(self.conn)), ['cg_仙诀', '麻薯'])
        self.assertEqual([i['title'] for i in store.items(self.conn, include_closed=True)], ['等审核'])
        self.assertNotEqual(self.run_import('--bot', '没有这个')[0], 0)


class WorkbenchImportTest(ItemsCase):
    def setUp(self):
        super().setUp()
        self.path = self.base / 'tasks.sqlite'
        db = sqlite3.connect(self.path)
        db.executescript('''
          CREATE TABLE tasks(seq INTEGER PRIMARY KEY, id TEXT, type TEXT, revision INTEGER, data TEXT);
          CREATE TABLE orca_items(uid TEXT, task_id TEXT, item_version INTEGER, snapshot TEXT, checked_at TEXT);
          CREATE TABLE task_progress(seq INTEGER PRIMARY KEY, task_id TEXT, entry TEXT, recorded_at TEXT);
          CREATE TABLE task_focus(day TEXT, task_id TEXT);
          CREATE TABLE task_visuals(task_id TEXT, data TEXT);
        ''')
        db.execute('INSERT INTO orca_items VALUES("u-9","#2",1,?,"x")', (json.dumps(dict(uid='u-9', number=9, status='done', title='t', owner=None, version=1)),))
        rows = [('101', 'builda.issue@2', dict(title='发布偶发失败', source='https://example.com/wf/1', solution='重试一次',
                                              acceptanceCriteria=['连跑 20 次'], nextAction=dict(action='改脚本', owner='builda'))),
                ('#2', 'base.task@1', dict(title='基础任务', description='说明', status='完成', assignee=None, followers=[])),
                ('old-3', 'builda.records@1', dict(title='取消的记录', disposition='已取消', doneMeans='不做了')),
                ('x-4', 'somebody.custom@1', dict(title='自定义类型', 奇怪字段='内容不能丢'))]
        for i, (tid, ttype, data) in enumerate(rows, 1):
            db.execute('INSERT INTO tasks VALUES(?,?,?,1,?)', (i, tid, ttype, json.dumps(data, ensure_ascii=False)))
        db.execute('INSERT INTO task_progress VALUES(1,"101",?,"2026-12-20T10:00:00Z")',
                   (json.dumps(dict(workstream='Builda', result='定位到并行上传'), ensure_ascii=False),))
        db.execute('INSERT INTO task_focus VALUES("2026-12-23","101")')
        db.execute('INSERT INTO task_visuals VALUES("101",?)', (json.dumps([dict(kind='mermaid', source='flowchart LR\n a-->b')]),))
        db.commit()
        db.close()

    def test_preview_then_apply_once(self):
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        code, out = self.cli('import', 'workbench', '--db', str(self.path))
        self.assertEqual(code, 0, out)
        self.assertIn('Task：4 条（新 4', out)
        self.assertEqual(store.items(self.conn, include_closed=True), [])
        code, out = self.cli('import', 'workbench', '--db', str(self.path), '--apply')
        self.assertEqual(code, 0, out)
        found = {i['title']: i for i in store.items(self.conn, include_closed=True)}
        self.assertEqual({t: i['status'] for t, i in found.items()},
                         {'发布偶发失败': 'planned', '基础任务': 'done', '取消的记录': 'canceled', '自定义类型': 'planned'})
        ticket = found['发布偶发失败']
        self.assertEqual((ticket['type'], ticket['fields']['solution'], ticket['fields']['criteria'][0]['text']),
                         ('builda.ticket', '重试一次', '连跑 20 次'))
        self.assertIn('a-->b', ticket['fields']['diagram'])
        self.assertIn('改脚本', ticket['fields']['detail'])
        self.assertIn('内容不能丢', found['自定义类型']['fields']['detail'])
        # 今日关注且没做完的进机主列表，但先放着：不会自己推进
        self.assertTrue(ticket['focused_at'])
        self.assertEqual((ticket['listed'], ticket['held']), (1, 1))
        self.assertTrue(all(not i['listed'] for t, i in found.items() if t != '发布偶发失败'))
        self.assertEqual(api.home(self.conn)['tasks'], [])
        self.assertEqual([c['title'] for c in api.home(self.conn)['parked']], ['发布偶发失败'])
        events = json.dumps(api.events_page(self.conn, ticket['id']), ensure_ascii=False)
        self.assertIn('定位到并行上传', events)
        self.assertEqual(self.cli('task', 'type-check')[0], 0)
        self.cli('import', 'workbench', '--db', str(self.path), '--apply')
        self.assertEqual(len(store.items(self.conn, include_closed=True)), 4)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)


class FeatureImportTest(ItemsCase):
    def test_old_features_become_records_only(self):
        studio.pitch(self.conn, 'demo', 'old-thing', '把旧事情做完', title='旧功能')
        code, out = self.cli('import', 'features')
        self.assertEqual(code, 0, out)
        self.assertIn('Task：1 条（新 1', out)
        self.assertEqual(store.items(self.conn, include_closed=True), [])
        self.assertEqual(self.cli('import', 'features', '--apply')[0], 0)
        self.cli('import', 'features', '--apply')
        [item] = store.items(self.conn, include_closed=True)
        self.assertEqual((item['title'], item['status'], item['listed'], item['seq_key']), ('旧功能', 'planned', 0, None))
        self.assertIn('把旧事情做完', item['fields']['detail'])


class MergeTest(ItemsCase):
    """两个来源里是同一件事：只出一个 Task，工单字段、旧正文、链接都在，先导哪个结果一样。"""

    def sources(self):
        items = self.base / 'items.json'
        items.write_text(json.dumps([dict(uid='u-1', number=1, title='旧标题', description='旧事项里的正文', status='needs_you',
                                          links=[dict(url='https://example.com/pr/9')], _bot='w_demo')], ensure_ascii=False))
        root = self.base / 'bots'
        (root / 'one').mkdir(parents=True)
        (root / 'one' / 'bot.json').write_text(json.dumps(dict(name='w_demo', agent='claude')))
        path = self.base / 'tasks.sqlite'
        db = sqlite3.connect(path)
        db.executescript("""CREATE TABLE tasks(seq INTEGER PRIMARY KEY, id TEXT, type TEXT, revision INTEGER, data TEXT);
            CREATE TABLE orca_items(uid TEXT, task_id TEXT, item_version INTEGER, snapshot TEXT, checked_at TEXT);""")
        db.execute('INSERT INTO tasks VALUES(1,"T-1","builda.issue@2",1,?)',
                   (json.dumps(dict(title='工单标题', solution='改重试', acceptanceCriteria=['跑通']), ensure_ascii=False),))
        db.execute('INSERT INTO orca_items VALUES("u-1","T-1",1,?,"x")', (json.dumps(dict(uid='u-1', status='needs_you')),))
        db.commit()
        db.close()
        return (['import', 'orca', '--root', str(root), '--items-json', str(items), '--apply'],
                ['import', 'workbench', '--db', str(path), '--apply'])

    def check(self, order):
        cmds = self.sources()
        for i in order:
            code, out = self.cli(*cmds[i])
            self.assertEqual(code, 0, out)
        [item] = store.items(self.conn, include_closed=True)
        self.assertEqual(item['type'], 'builda.ticket')
        self.assertEqual((item['fields']['solution'], item['fields']['criteria'][0]['text']), ('改重试', '跑通'))
        self.assertIn('旧事项里的正文', item['fields']['detail'])
        blocks = json.dumps(api.detail(self.conn, item['id'])['blocks'], ensure_ascii=False)
        self.assertIn('https://example.com/pr/9', blocks + json.dumps(api.detail(self.conn, item['id'])['assets']))
        for i in order:
            self.cli(*cmds[i])
        self.assertEqual(len(store.items(self.conn, include_closed=True)), 1)

    def test_orca_first(self):
        self.check([0, 1])

    def test_workbench_first(self):
        self.check([1, 0])


if __name__ == '__main__':
    unittest.main()
