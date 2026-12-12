"""测试 #23：执行者按功能开 git worktree（建、share/copy、合回、冲突、清理、接入调度器）。"""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402
import worktrees as wtree  # noqa: E402
from tmux_isolation import isolate_tmux  # noqa: E402


def _run(cwd, *args):
    return subprocess.run(list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _git_init(repo: Path):
    repo.mkdir(parents=True, exist_ok=True)
    _run(repo, 'git', 'init', '-b', 'main')
    _run(repo, 'git', 'config', 'user.email', 'test@example.com')
    _run(repo, 'git', 'config', 'user.name', 'Tester')


def _commit(repo: Path, rel: str, content: str, msg: str):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    _run(repo, 'git', 'add', rel)
    _run(repo, 'git', 'commit', '-m', msg, '--', rel)
    return _run(repo, 'git', 'rev-parse', 'HEAD')


class WorktreeModuleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23-')
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _commit(self.repo, '.gitignore', 'node_modules/\n.env\n', 'init')
        _commit(self.repo, 'app.txt', 'one\n', 'app')
        (self.repo / 'node_modules' / 'pkg').mkdir(parents=True)
        (self.repo / '.env').write_text('TOKEN=x\n')
        (self.repo / '.mashu').mkdir()
        (self.repo / '.mashu' / 'check.sh').write_text('#!/bin/bash\npwd\n')
        self.wt = self.base / 'wt' / '1-a'

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_conf(self):
        self.assertIsNone(wtree.load_conf(self.repo))
        (self.repo / '.mashu' / 'worktree.json').write_text(json.dumps(dict(share=['node_modules'])))
        self.assertEqual(wtree.load_conf(self.repo)['enabled'], False)      # 只写配置不写 enabled：默认不隔离
        (self.repo / '.mashu' / 'worktree.json').write_text(json.dumps(
            dict(enabled=True, share=['node_modules', '../etc', '/abs'], copy=['.env'], setup=' echo hi ')))
        self.assertEqual(wtree.load_conf(self.repo), dict(enabled=True, share=['node_modules'], copy=['.env'], setup='echo hi'))
        (self.repo / '.mashu' / 'worktree.json').write_text('{bad')
        self.assertIsNone(wtree.load_conf(self.repo))

    def test_ensure_share_copy_and_check(self):
        conf = dict(share=['node_modules', 'app.txt'], copy=['.env'], setup='touch setup-ran')
        res = wtree.ensure(self.repo, self.wt, '1-a', conf, self.base / 'setup.log')
        self.assertTrue(res['created'])
        self.assertEqual(res['branch'], 'mashu/1-a')
        self.assertEqual(res['base'], 'main')
        self.assertTrue(wtree.is_worktree(self.wt))
        self.assertTrue((self.wt / 'node_modules').is_symlink())
        self.assertEqual((self.wt / '.env').read_text(), 'TOKEN=x\n')
        self.assertFalse((self.wt / '.env').is_symlink())
        self.assertTrue((self.wt / '.mashu' / 'check.sh').is_file())
        self.assertTrue((self.wt / 'setup-ran').exists())
        self.assertTrue(any('app.txt' in n for n in res['notes']))      # 跟踪文件不能 share
        again = wtree.ensure(self.repo, self.wt, '1-a', conf)
        self.assertFalse(again['created'])

    def test_land_fast_forward_and_rebase(self):
        wtree.ensure(self.repo, self.wt, '1-a', {})
        _commit(self.wt, 'feature.txt', 'f\n', '[demo#1] feat')
        _commit(self.repo, 'other.txt', 'o\n', 'other on main')        # main 前进了：需要 rebase
        res = wtree.land(self.repo, self.wt, 'mashu/1-a', 'main')
        self.assertEqual(res['landed'], 1)
        self.assertTrue((self.repo / 'feature.txt').exists())
        self.assertIn('[demo#1] feat', _run(self.repo, 'git', 'log', '-1', '--format=%s'))
        self.assertEqual(wtree.land(self.repo, self.wt, 'mashu/1-a', 'main')['landed'], 0)
        ok, why = wtree.remove(self.repo, self.wt, 'mashu/1-a')
        self.assertTrue(ok, why)
        self.assertFalse(self.wt.exists())
        self.assertEqual(_run(self.repo, 'git', 'branch', '--list', 'mashu/1-a'), '')

    def test_land_refuses_dirty_and_conflict(self):
        wtree.ensure(self.repo, self.wt, '1-a', {})
        (self.wt / 'app.txt').write_text('mine\n')
        with self.assertRaises(wtree.WorktreeError) as cm:
            wtree.land(self.repo, self.wt, 'mashu/1-a', 'main')
        self.assertEqual(cm.exception.code, 'dirty')
        self.assertEqual(cm.exception.files, ['app.txt'])          # porcelain 首行开头的空格不能被吃掉
        _run(self.wt, 'git', 'commit', '-am', '[demo#1] mine')
        _commit(self.repo, 'app.txt', 'theirs\n', 'theirs')
        with self.assertRaises(wtree.WorktreeError) as cm:
            wtree.land(self.repo, self.wt, 'mashu/1-a', 'main')
        self.assertEqual(cm.exception.code, 'conflict')
        self.assertEqual(cm.exception.files, ['app.txt'])
        self.assertEqual((self.repo / 'app.txt').read_text(), 'theirs\n')
        self.assertEqual(_run(self.wt, 'git', 'status', '--porcelain', '-uno'), '')     # rebase 已中止，worktree 干净

    def test_land_branch_that_already_merged_main_does_not_replay_conflicts(self):
        """12-12 #36/#37/#56：执行者已 merge main 解过冲突，main 之后又前进（别的文件），合回不能再 rebase 重放冲突。"""
        wtree.ensure(self.repo, self.wt, '1-a', {})
        _commit(self.wt, 'app.txt', 'mine\n', '[demo#1] mine')
        _commit(self.repo, 'app.txt', 'theirs\n', 'theirs on main')
        rc = subprocess.run(['git', 'merge', '--no-edit', 'main'], cwd=self.wt, capture_output=True, text=True).returncode
        self.assertNotEqual(rc, 0)                                         # 真冲突：执行者手工解
        (self.wt / 'app.txt').write_text('mine+theirs\n')
        _run(self.wt, 'git', 'commit', '-am', '[demo#1] merge main')
        _commit(self.repo, 'other.txt', 'o\n', 'main moves on')           # main 又前进了一步（不相干的文件）
        res = wtree.land(self.repo, self.wt, 'mashu/1-a', 'main')
        self.assertGreaterEqual(res['landed'], 1)
        self.assertEqual((self.repo / 'app.txt').read_text(), 'mine+theirs\n')
        self.assertTrue((self.repo / 'other.txt').exists())

    def test_land_rebase_conflict_falls_back_to_merge(self):
        """rebase 一个个重放提交时冲突、但整体合并干净（改回原样）：退回 merge 成功合回。"""
        wtree.ensure(self.repo, self.wt, '1-a', {})
        _commit(self.wt, 'app.txt', 'tmp\n', '[demo#1] step 1')
        _commit(self.wt, 'app.txt', (self.repo / 'app.txt').read_text(), '[demo#1] step 2 revert')
        _commit(self.wt, 'feature.txt', 'f\n', '[demo#1] feat')
        _commit(self.repo, 'app.txt', 'theirs\n', 'theirs on main')
        res = wtree.land(self.repo, self.wt, 'mashu/1-a', 'main')
        self.assertGreaterEqual(res['landed'], 1)
        self.assertEqual((self.repo / 'app.txt').read_text(), 'theirs\n')
        self.assertTrue((self.repo / 'feature.txt').exists())

    def test_land_refuses_root_dirty_overlap(self):
        wtree.ensure(self.repo, self.wt, '1-a', {})
        _commit(self.wt, 'app.txt', 'mine\n', '[demo#1] mine')
        (self.repo / 'app.txt').write_text('someone editing\n')
        with self.assertRaises(wtree.WorktreeError) as cm:
            wtree.land(self.repo, self.wt, 'mashu/1-a', 'main')
        self.assertEqual(cm.exception.code, 'root_dirty')
        self.assertEqual((self.repo / 'app.txt').read_text(), 'someone editing\n')

    def test_remove_keeps_dirty(self):
        wtree.ensure(self.repo, self.wt, '1-a', {})
        (self.wt / 'new.txt').write_text('x')
        ok, _ = wtree.remove(self.repo, self.wt, 'mashu/1-a')
        self.assertFalse(ok)
        self.assertTrue(self.wt.exists())


class WorktreeStudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23s-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _commit(self.repo, 'README.md', '# proj\n', 'init')
        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=False, notify=False, default_session_budget=30_000_000, strict_checks=False)
        isolate_tmux(self)      # #36：不往正式 mashu-studio 会话里开窗格
        studio._WT_SWEEP['at'] = 0.0
        self.conn = studio.db()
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

    def _enable(self):
        d = studio.film_docs(self.film)
        d.mkdir(parents=True, exist_ok=True)
        (d / 'worktree.json').write_text(json.dumps(dict(enabled=True)))

    def test_disabled_keeps_old_behavior(self):
        f, key, cam = studio.pitch(self.conn, 'demo', 'plain', '不开 worktree')
        studio.prepare_worktree(self.conn, cam)
        self.assertNotIn('worktree', studio.seq_state(f, key))
        self.assertEqual(studio.set_dir(f, key), Path(f['path']))

    def test_old_feature_not_migrated(self):
        f, key, cam = studio.pitch(self.conn, 'demo', 'old', '老功能')
        self.conn.execute('INSERT INTO cameras(role, film_id, seq_key, name, stage_no, state, updated) VALUES(?,?,?,?,?,?,?)',
                          ('crew', f['id'], key, '后来者', 1, 'queued', time.time()))
        self.conn.commit()
        later = studio.one(self.conn, 'SELECT * FROM cameras WHERE name="后来者"')
        self._enable()
        studio.prepare_worktree(self.conn, later)
        self.assertNotIn('worktree', studio.seq_state(f, key))

    def test_full_cycle_prepare_finish_land_sweep(self):
        self._enable()
        f, key, cam = studio.pitch(self.conn, 'demo', 'iso', '隔离功能', touches=['src/**'])
        studio.prepare_worktree(self.conn, cam)
        w = studio.feature_worktree(studio.seq_state(f, key))
        self.assertIsNotNone(w)
        wt = Path(w['path'])
        self.assertEqual(studio.set_dir(f, key), wt)
        self.assertTrue(str(wt).startswith(str(self.home / 'worktrees')))
        self.assertIn('隔离工作区', studio.status_text(f, key))

        tag = studio.feature_tag(f, key)
        _commit(wt, 'src/a.py', 'a = 1\n', f'{tag} feat a')
        (self.repo / 'other.txt').write_text('别的功能还没提交的改动\n')       # 主检出里别人的脏文件不挡这个功能
        self.assertFalse((self.repo / 'src' / 'a.py').exists())

        st = studio.seq_state(f, key)
        st['stages'][0]['status'] = '已完成'
        st['handoff']['docs'] = '无需回写：单测'
        studio.save_state(f, key, st)
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (time.time() - 300, cam['id']))
        self.conn.commit()
        ok, msg = studio.finish_checks(self.conn, studio.camera(self.conn, cam['id']))
        self.assertTrue(ok, msg)
        self.assertIn('合回 main', msg)
        self.assertTrue((self.repo / 'src' / 'a.py').exists())
        w = studio.feature_worktree(studio.seq_state(f, key))
        self.assertTrue(w.get('landed_at'))

        # 有存活执行者时不清理；会话结束后清理
        self.conn.execute('UPDATE cameras SET state="running" WHERE id=?', (cam['id'],))
        self.conn.commit()
        studio.worktree_tick(self.conn, now=time.time())
        self.assertTrue(wt.exists())
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (cam['id'],))
        self.conn.commit()
        studio._WT_SWEEP['at'] = 0.0
        studio.worktree_tick(self.conn, now=time.time())
        self.assertFalse(wt.exists())

    def test_finish_blocked_on_conflict(self):
        self._enable()
        f, key, cam = studio.pitch(self.conn, 'demo', 'clash', '冲突功能')
        studio.prepare_worktree(self.conn, cam)
        wt = Path(studio.feature_worktree(studio.seq_state(f, key))['path'])
        tag = studio.feature_tag(f, key)
        _commit(wt, 'README.md', '# mine\n', f'{tag} readme')
        _commit(self.repo, 'README.md', '# theirs\n', 'theirs')
        st = studio.seq_state(f, key)
        st['stages'][0]['status'] = '已完成'
        st['handoff']['docs'] = '无需回写：单测'
        studio.save_state(f, key, st)
        ok, msg = studio.finish_checks(self.conn, studio.camera(self.conn, cam['id']))
        self.assertFalse(ok)
        self.assertIn('git merge main', msg)
        self.assertIn('README.md', msg)
        self.assertFalse(studio.feature_worktree(studio.seq_state(f, key)).get('landed_at'))

    def test_producer_decides_per_feature(self):
        # 工程没有 worktree.json：子脑开功能时 --worktree 就隔离
        f, key, cam = studio.pitch(self.conn, 'demo', 'iso2', '要隔离', worktree=True)
        self.assertEqual(studio.seq_state(f, key)['worktree_mode'], 'on')
        studio.prepare_worktree(self.conn, cam)
        self.assertIsNotNone(studio.feature_worktree(studio.seq_state(f, key)))
        # 工程默认隔离，子脑对某个小功能 off：不隔离
        self._enable()
        f, key2, cam2 = studio.pitch(self.conn, 'demo', 'small', '小改动')
        self.conn.execute('DELETE FROM cameras WHERE id=?', (cam2['id'],))
        self.conn.commit()
        studio.set_worktree_mode(self.conn, f, key2, studio.seq_state(f, key2), 'off')
        cam2b = self.conn.execute('INSERT INTO cameras(role, film_id, seq_key, name, stage_no, state, updated) VALUES("crew",?,?,"x",1,"queued",?)',
                                  (f['id'], key2, time.time())).lastrowid
        self.conn.commit()
        studio.prepare_worktree(self.conn, studio.camera(self.conn, cam2b))
        self.assertNotIn('worktree', studio.seq_state(f, key2))
        # 已经在工程目录开工的功能，不能中途改成隔离
        with self.assertRaises(studio.MashuError) as cm:
            studio.set_worktree_mode(self.conn, f, key2, studio.seq_state(f, key2), 'on')
        self.assertEqual(cm.exception.code, 'already_started')

    def test_off_refused_with_unlanded_work(self):
        f, key, cam = studio.pitch(self.conn, 'demo', 'busy', '有活', worktree=True)
        studio.prepare_worktree(self.conn, cam)
        wt = Path(studio.feature_worktree(studio.seq_state(f, key))['path'])
        _commit(wt, 'w.txt', 'w\n', f'{studio.feature_tag(f, key)} w')
        with self.assertRaises(studio.MashuError) as cm:
            studio.set_worktree_mode(self.conn, f, key, studio.seq_state(f, key), 'off')
        self.assertEqual(cm.exception.code, 'worktree_busy')

    def test_recreate_when_dir_deleted(self):
        self._enable()
        f, key, cam = studio.pitch(self.conn, 'demo', 'gone', '目录被删')
        studio.prepare_worktree(self.conn, cam)
        wt = Path(studio.feature_worktree(studio.seq_state(f, key))['path'])
        _commit(wt, 'x.txt', 'x\n', f'{studio.feature_tag(f, key)} x')
        subprocess.run(['rm', '-rf', str(wt)], check=True)
        studio.prepare_worktree(self.conn, cam)
        self.assertTrue((wt / 'x.txt').exists())          # 按原分支重建，提交还在


if __name__ == '__main__':
    unittest.main()
