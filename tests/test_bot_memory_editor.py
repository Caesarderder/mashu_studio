"""#61 网页查看和修改 bot 的人格与记忆：路径限定（..、绝对路径、符号链接、别的项目的 bot）、防覆盖（打开后磁盘被改就拒绝保存）、
新建主题文件、新 bot 自动生成模板、agent 会话发来的写请求被拒。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402
import brain_memory as bm  # noqa: E402
import server  # noqa: E402


class BotMemoryEditorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='mashu-t61-')
        base = Path(cls.tmp.name)
        cls._orig_home, cls._orig_overrides = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir(parents=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, self_iterate_weekly_enabled=False, strict_checks=False)
        for d in ('proj', 'other'):
            (base / d).mkdir()
        cls.conn = studio.db()
        cls.film, _ = studio.greenlight(cls.conn, str(base / 'proj'), 'demo', '演示项目')
        cls.other, _ = studio.greenlight(cls.conn, str(base / 'other'), 'other', '别的项目')
        cls.web = studio.bot_add(cls.conn, 'demo', '网站 bot', None, '官网', '维护官网', by='测试')
        studio.bot_add(cls.conn, 'other', '别人家的 bot', None, '', '', by='测试')
        cls.foreign = studio.bot_add(cls.conn, 'other', '别人家的第二个 bot', None, '', '', by='测试')   # id 在本项目里不存在
        cls.root = cls.film['path']

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        studio.HOME = cls._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(cls._orig_overrides)
        cls.tmp.cleanup()

    def api(self, write=False, peer_pid=None, **data):
        return server.bot_memory_api(self.conn, dict(film='demo', **data), write=write, peer_pid=peer_pid)

    def test_list_read_save_roundtrip_and_new_bot_gets_template(self):
        code, d = self.api(bot=self.web['id'])          # 新 bot 还没有人格记忆：打开时按模板生成
        self.assertEqual(code, 200)
        self.assertEqual([f['name'] for f in d['files']], ['soul.md', 'memory.md'])
        self.assertEqual(d['cap'], bm.INDEX_CAP)
        p = bm.paths(self.root, self.web['id'])
        self.assertTrue(p['soul'].is_file() and p['memory'].is_file())
        _, soul = self.api(bot=self.web['id'], file='soul.md')
        new = soul['text'] + '\n- 用户在网页加的一句\n'
        code, res = self.api(write=True, bot=self.web['id'], file='soul.md', text=new, base=soul['version'])
        self.assertEqual(code, 200)
        self.assertEqual(p['soul'].read_text(), new)
        self.assertNotEqual(res['version'], soul['version'])
        self.assertEqual(res['warnings'], [])
        # 记忆索引带条数，保存后跑 lint（超上限只提醒，不拦）
        _, mem = self.api(bot=self.web['id'], file='memory.md')
        self.assertEqual(mem['items'], 0)
        many = mem['text'].replace('## 已验证经验\n', '## 已验证经验\n' + ''.join(f'- 2026-12-12 第{i}条\n' for i in range(81)))
        code, res = self.api(write=True, bot=self.web['id'], file='memory.md', text=many, base=mem['version'])
        self.assertEqual((code, res['items']), (200, 81))
        self.assertTrue(any('超过上限' in w for w in res['warnings']))

    def test_conflict_when_file_changed_on_disk(self):
        _, soul = self.api(bot='main', file='soul.md')
        p = bm.paths(self.root, 'main')['soul']
        p.write_text(soul['text'] + '\n复盘刚写的一行\n')
        disk = p.read_text()
        code, res = self.api(write=True, bot='main', file='soul.md', text='网页上的旧版本', base=soul['version'])
        self.assertEqual(code, 409)
        self.assertTrue(res['conflict'])
        self.assertEqual(p.read_text(), disk)                 # 不覆盖
        code, _ = self.api(write=True, bot='main', file='soul.md', text='没带版本')
        self.assertEqual(code, 409)
        self.assertEqual(p.read_text(), disk)

    def test_create_topic_file(self):
        code, res = self.api(write=True, bot='main', file='memory/发布-踩坑.md', text='', create=True)
        self.assertEqual(code, 200)
        f = bm.paths(self.root, 'main')['topics'] / '发布-踩坑.md'
        self.assertTrue(f.read_text().startswith('---\nkm_id: memory.brain-demo-topic-'))
        self.assertIn('memory/发布-踩坑.md', [x['name'] for x in self.api(bot='main')[1]['files']])
        code, _ = self.api(write=True, bot='main', file='memory/发布-踩坑.md', text='再建一次', create=True)
        self.assertEqual(code, 409)
        with self.assertRaises(ValueError):
            self.api(write=True, bot='main', file='soul2.md', text='x', create=True)

    def test_path_and_bot_are_confined(self):
        bad = ['../soul.md', '/etc/passwd', 'memory/../soul.md', 'memory/../../x.md', 'memory/sub/x.md', 'memory/X.md',
               'memory/.hidden.md', 'memory/a.txt', 'README.md', '']
        for name in bad:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.api(write=True, bot='main', file=name, text='x', base='0', create=name.startswith('memory/'))
        self.assertFalse((Path(self.root) / 'docs').exists() and any((Path(self.root) / 'docs').rglob('x.md')))
        for name in ('../soul.md', '/etc/passwd'):
            with self.subTest(read=name), self.assertRaises(ValueError):
                self.api(bot='main', file=name)
        self.assertFalse(studio.find_bot(self.conn, 'demo', self.foreign['id']))
        for bot in (self.foreign['id'], self.foreign['name'], 'nobody', ''):       # 别的项目的 bot、不存在的 bot
            with self.subTest(bot=bot), self.assertRaises(ValueError):
                self.api(bot=bot, file='soul.md')
        # 符号链接逃逸：主题文件、主题目录都不认
        topics = bm.paths(self.root, 'main')['topics']
        outside = Path(self.tmp.name) / 'outside.md'
        outside.write_text('机密')
        link = topics / 'leak.md'
        os.symlink(outside, link)
        try:
            with self.assertRaises(ValueError):
                self.api(bot='main', file='memory/leak.md')
            self.assertNotIn('memory/leak.md', [x['name'] for x in self.api(bot='main')[1]['files']])
        finally:
            link.unlink()

    def test_agent_session_cannot_write(self):
        _, soul = self.api(bot='main', file='soul.md')
        p = bm.paths(self.root, 'main')['soul']
        before = p.read_text()
        with mock.patch.object(studio, 'agent_depth', return_value=1):
            with self.assertRaises(PermissionError):
                self.api(write=True, peer_pid=4242, bot='main', file='soul.md', text='agent 改的', base=soul['version'])
            self.assertEqual(self.api(peer_pid=4242, bot='main', file='soul.md')[0], 200)      # 读不拦
        self.assertEqual(p.read_text(), before)
        with mock.patch.object(studio, 'agent_depth', return_value=0):
            code, _ = self.api(write=True, peer_pid=4242, bot='main', file='soul.md', text=before + '本人改的\n', base=soul['version'])
        self.assertEqual(code, 200)


if __name__ == '__main__':
    unittest.main()
