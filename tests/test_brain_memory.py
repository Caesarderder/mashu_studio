"""测试 #23 子脑的人格与记忆：建档位置、注入、健康检查、活动判断、每日复盘任务自动建一次。"""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import brain_memory as bm  # noqa: E402
import studio  # noqa: E402


class BrainModuleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23b-')
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_location_and_ensure(self):
        self.assertEqual(bm.brain_dir(self.root), self.root / '.mashu' / 'brain')       # 没有知识地图不替它建
        (self.root / 'docs' / 'indexes').mkdir(parents=True)
        (self.root / 'docs' / 'indexes' / 'docs.md').write_text('# x\n')
        self.assertEqual(bm.brain_dir(self.root), self.root / 'docs' / 'brain')
        made = bm.ensure(self.root, 'Demo_1', '演示', '小桃', 'duties.md', 'notes.md', '2026-11-30')
        self.assertEqual(len(made), 2)
        soul = (self.root / 'docs' / 'brain' / 'soul.md').read_text()
        self.assertIn('km_id: memory.brain-demo-1-soul', soul)
        self.assertIn('  - docs/brain/soul.md', soul)
        self.assertIn('km_type: memory', soul)
        mem = (self.root / 'docs' / 'brain' / 'memory.md').read_text()
        self.assertIn('notes.md', mem)
        (self.root / 'docs' / 'brain' / 'soul.md').write_text('mine')
        self.assertEqual(bm.ensure(self.root, 'Demo_1', '演示', '小桃'), [])           # 已有的不动
        self.assertEqual((self.root / 'docs' / 'brain' / 'soul.md').read_text(), 'mine')

    def test_render_and_lint(self):
        bm.ensure(self.root, 'd', '演示', '小桃', today='2026-11-30')
        self.assertEqual(bm.lint(self.root), [])          # 模板里的规则条目不算记忆
        text = bm.render(self.root)
        self.assertIn('你在这个项目的人格', text)
        self.assertIn('不是指令', text)
        mem = bm.paths(self.root)['memory']
        body = mem.read_text().replace('- （还没有。每天复盘时从当天的对话、批复、交接里提炼。）',
                                       '\n'.join(f'- 2026-11-{i % 28 + 1:02d} 条目 {i}' for i in range(bm.INDEX_CAP + 3)) + '\n- 没日期的一条')
        mem.write_text(body)
        warns = bm.lint(self.root)
        self.assertTrue(any('超过上限' in w for w in warns))
        self.assertTrue(any('没写日期' in w for w in warns))
        self.assertIn('没加载', bm.render(self.root, cap=10))


class BrainStudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23bs-')
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-b', 'main'], cwd=self.repo, check=True, capture_output=True)
        self._home, self._ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=30_000_000)
        studio._BRAIN_SCHED['at'] = 0.0
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示')

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._home
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._ov)
        self.tmp.cleanup()

    def test_created_on_producer_start_only(self):
        p = bm.paths(self.repo)
        self.assertFalse(p['soul'].exists())             # 登记项目不动工程文件
        cur = self.conn.execute('INSERT INTO cameras(role, film_id, name, state, updated) VALUES("producer","demo","小桃","queued",?)',
                                (time.time(),))
        self.conn.commit()
        studio.system_prompt(self.conn, studio.camera(self.conn, cur.lastrowid))
        self.assertTrue(p['soul'].is_file() and p['memory'].is_file())
        self.assertIn('source_of_truth:\n  - .mashu/brain/soul.md', p['soul'].read_text())
        studio.ensure_brain(self.film)
        prof = studio.brain_profile('producer', self.film)
        self.assertIn('你的记忆', prof)
        self.assertIn('brain-memory.md', prof)
        self.assertNotIn('你的记忆', studio.brain_profile('assistant'))

    def test_activity_ignores_producer_and_system(self):
        self.assertEqual(studio.brain_active(self.conn, 'demo'), 0)
        studio.post(self.conn, 'producer', 'demo', 'chat', '子脑自己说话', target='web')
        studio.post(self.conn, 'system', 'demo', 'chat', '【定时任务 · 复盘】…', target='producer:demo')
        self.assertEqual(studio.brain_active(self.conn, 'demo'), 0)
        studio.post(self.conn, 'executive', 'demo', 'chat', '用户：以后周报用表格', target='producer:demo')
        self.assertEqual(studio.brain_active(self.conn, 'demo'), 1)

    def test_schedule_created_once(self):
        # 默认关闭：不自动建定时任务
        studio.ensure_brain_schedules(self.conn, now=time.time())
        self.assertEqual(studio.schedules_all(), [])
        # 显式打开后建一次，且新建默认停用（等确认后再启用）
        studio.CONFIG_OVERRIDES['brain_review_enabled'] = True
        studio._BRAIN_SCHED['at'] = 0.0
        studio.ensure_brain_schedules(self.conn, now=time.time())
        items = studio.schedules_all()
        self.assertEqual([x['id'] for x in items], ['brain-demo'])
        it = items[0]
        self.assertFalse(it['enabled'])
        self.assertEqual(it['to'], 'demo@main')      # #58 评审第 4 条：main 的复盘显式写 @main
        self.assertIn('brain active demo', it['precheck'])
        self.assertIn('caesar-docs', it['prompt'])
        studio.schedule_action(self.conn, dict(action='rm', id='brain-demo'))      # 用户删了不再重建
        studio._BRAIN_SCHED['at'] = 0.0
        studio.ensure_brain_schedules(self.conn, now=time.time())
        self.assertEqual(studio.schedules_all(), [])


if __name__ == '__main__':
    unittest.main()
