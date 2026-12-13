"""测试 #194：caesar-docs 漂移自动修复（docs-sync --fix）与 5 天漂移提醒。

守护：缺失 → 补软链；该是软链却是副本 → 原件先备份再改软链；本地改过 → 不覆盖，只出 diff 与报告；
工作树 / 子模块 / 自管项目（zeus）→ 不动；单条出错不影响其他条目；预览不写任何文件；
漂移条目集合连续 5 天没变 → 主脑只收到一条 fyi，集合变了才可能再发。
"""

import json
import os
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

from test_studio import Base, studio

import selfiter
import skill_sync

DAY = 86400
T0 = 1_800_000_000


def copy_source(dst):
    shutil.copytree(skill_sync.SOURCE, dst, ignore=shutil.ignore_patterns(*skill_sync.IGNORED, '*.pyc'))
    return dst


class DocsSyncFixTests(Base):
    def setUp(self):
        super().setUp()
        self.user = self.tmp / 'user'
        self.home = self.tmp / 'home'
        self.report = self.tmp / 'report' / 'drift-report.md'
        env = mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.user / '.config')})
        env.start()
        self.addCleanup(env.stop)

    def fix(self, projects=(), apply=True, **kw):
        return skill_sync.fix(self.home, self.user, [], list(projects), apply=apply, report=self.report,
                              stamp='T1', **kw)

    def codex(self):
        return self.user / '.codex' / 'skills' / skill_sync.NAME

    def claude(self):
        return self.user / '.claude' / 'skills' / skill_sync.NAME

    def gemini(self):
        return self.user / '.gemini' / 'skills' / skill_sync.NAME

    def test_missing_becomes_link_and_identical_copy_is_backed_up_then_linked(self):
        copy_source(self.codex())
        result = self.fix()
        self.assertEqual(result['errors'], [])
        self.assertTrue(self.claude().is_symlink())
        self.assertEqual(self.claude().resolve(), skill_sync.SOURCE.resolve())
        self.assertTrue(self.codex().is_symlink())
        self.assertEqual(self.codex().resolve(), skill_sync.SOURCE.resolve())
        backed_up = list((self.home / 'backup' / skill_sync.NAME / 'T1').glob('caesar-docs-*/caesar-docs/SKILL.md'))
        self.assertEqual(len(backed_up), 1)
        self.assertEqual(backed_up[0].read_text(), (skill_sync.SOURCE / 'SKILL.md').read_text())
        self.assertTrue(any('原件备份' in line for line in result['fixed']))

    def test_local_changes_are_reported_and_never_overwritten(self):
        copy_source(self.gemini())
        (self.gemini() / 'SKILL.md').write_text((skill_sync.SOURCE / 'SKILL.md').read_text() + '\n本地改动一行\n')
        result = self.fix()
        self.assertEqual(result['errors'], [])
        self.assertFalse(self.gemini().is_symlink())
        self.assertIn('本地改动一行', (self.gemini() / 'SKILL.md').read_text())
        [drift] = [item for item in result['drift'] if item['path'] == str(self.gemini())]
        self.assertGreaterEqual(drift['add'], 1)
        self.assertEqual(drift['project'], '用户级')
        self.assertIn('本地改动一行', Path(drift['diff']).read_text())
        text = self.report.read_text()
        self.assertIn(str(self.gemini()), text)
        self.assertIn(drift['diff'], text)
        self.assertIn('保留本地版并上交来源', text)

    def test_preview_writes_nothing(self):
        copy_source(self.codex())
        (self.gemini().parent).mkdir(parents=True)
        copy_source(self.gemini())
        (self.gemini() / 'SKILL.md').write_text('本地改过\n')
        result = self.fix(apply=False)
        self.assertFalse(result['applied'])
        self.assertIsNone(result['report'])
        self.assertTrue(any('补软链' in line for line in result['fixed']))
        self.assertFalse(self.claude().exists() or self.claude().is_symlink())
        self.assertFalse(self.codex().is_symlink())
        self.assertFalse(self.report.exists())
        self.assertFalse((self.home / 'drift-diffs').exists())
        self.assertFalse((self.home / 'backup').exists())
        self.assertIsNone(result['drift'][0]['diff'])

    def test_self_managed_and_worktree_projects_are_left_alone(self):
        zeus = self.tmp / 'zeus'
        zeus_copy = zeus / '.agents' / 'skills' / skill_sync.NAME
        copy_source(zeus_copy)
        (zeus_copy / 'SKILL.md').write_text('zeus 自己改的\n')
        skill_sync.lock_path(zeus).write_text(json.dumps({'version': 1, 'skills': {skill_sync.NAME: {
            'files': {'SKILL.md': 'stale'}}}}))
        wt_root = self.tmp / 'wtproj'
        wt = wt_root / 'wt'
        (wt / '.agents' / 'skills' / skill_sync.NAME).mkdir(parents=True)
        (wt / '.git').write_text('gitdir: /elsewhere/.git/worktrees/wt\n')
        (wt / '.agents' / 'skills' / skill_sync.NAME / 'SKILL.md').write_text('branch copy\n')
        skill_sync.lock_path(wt).write_text(json.dumps({'version': 1, 'skills': {}}))
        projects = [{'id': 'zeus', 'path': zeus}, {'id': 'wtproj', 'path': wt_root}]
        result = self.fix(projects, self_managed_ids=['zeus'])
        self.assertEqual(result['errors'], [])
        self.assertEqual((zeus_copy / 'SKILL.md').read_text(), 'zeus 自己改的\n')
        self.assertEqual((wt / '.agents' / 'skills' / skill_sync.NAME / 'SKILL.md').read_text(), 'branch copy\n')
        self.assertFalse(any(str(zeus_copy) in item['path'] for item in result['drift']))
        self.assertTrue(any('项目自管，不动' in s and str(zeus_copy) in s for s in result['skipped']))
        self.assertTrue(any('工作树' in s for s in result['skipped']))

    def test_git_tracked_copy_without_lock_is_left_alone_and_not_drift(self):
        """xnergy #545：仓库跟踪的旧版副本（无麻薯锁文件）跳过不报漂移；同仓库未跟踪的副本照常报。"""
        import subprocess
        self.tmp.mkdir(parents=True, exist_ok=True)
        root = self.tmp.resolve() / 'xn'
        repo = root / 'web'
        tracked = repo / 'app' / '.agents' / 'skills' / skill_sync.NAME
        loose = repo / 'tool' / '.agents' / 'skills' / skill_sync.NAME
        for path in (tracked, loose):
            copy_source(path)
            (path / 'SKILL.md').write_text('仓库里的旧版\n')
        git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run([*git, 'init', '-q'], check=True)
        subprocess.run([*git, 'add', 'app'], check=True)
        subprocess.run([*git, 'commit', '-qm', 'x'], check=True)
        result = self.fix([{'id': 'xn', 'path': root}])
        self.assertEqual(result['errors'], [])
        self.assertEqual((tracked / 'SKILL.md').read_text(), '仓库里的旧版\n')
        self.assertFalse(any(item['path'] == str(tracked) for item in result['drift']))
        self.assertTrue(any(skill_sync.TRACKED in s and str(tracked) in s for s in result['skipped']))
        self.assertTrue(any(item['path'] == str(loose) for item in result['drift']))
        rows = {row['path']: row['status'] for row in skill_sync.inventory(self.home, self.user, [], [{'id': 'xn', 'path': root}])}
        self.assertEqual(rows[str(tracked)], skill_sync.TRACKED)
        self.assertIn(skill_sync.TRACKED, skill_sync.PINNED)

    def test_user_link_into_self_managed_project_is_not_touched(self):
        zeus = self.tmp / 'zeus'
        codex_skills = zeus / 'codex-skills' / skill_sync.NAME
        copy_source(codex_skills)
        (codex_skills / 'SKILL.md').write_text('zeus 的副本\n')
        self.gemini().parent.mkdir(parents=True)
        self.gemini().symlink_to(codex_skills)
        result = self.fix([{'id': 'zeus', 'path': zeus}], self_managed_ids=['zeus'])
        self.assertTrue(self.gemini().is_symlink())
        self.assertEqual(self.gemini().resolve(), codex_skills.resolve())
        self.assertTrue(any('项目自管，不动' in s and str(self.gemini()) in s for s in result['skipped']))

    def test_broken_link_is_relinked_with_old_target_recorded(self):
        gone = self.tmp / 'gone'
        self.codex().parent.mkdir(parents=True)
        self.codex().symlink_to(gone)
        result = self.fix()
        self.assertEqual(result['errors'], [])
        self.assertEqual(self.codex().resolve(), skill_sync.SOURCE.resolve())
        records = list((self.home / 'backup' / skill_sync.NAME / 'T1').glob('*.link'))
        self.assertEqual(len(records), 1)
        self.assertIn(str(gone), records[0].read_text())

    def test_one_failing_target_does_not_stop_the_others(self):
        real_link = skill_sync.link_skill

        def flaky(target, source=skill_sync.SOURCE, backup=None):
            if '.gemini' in str(target):
                raise OSError('模拟失败')
            return real_link(target, source, backup)

        with mock.patch.object(skill_sync, 'link_skill', side_effect=flaky):
            result = self.fix()
        self.assertTrue(any(str(self.gemini()) in e and '模拟失败' in e for e in result['errors']))
        self.assertTrue(self.claude().is_symlink())
        self.assertTrue(self.codex().is_symlink())

    def test_default_self_managed_list_is_zeus(self):
        self.assertEqual(studio.DEFAULTS['skills_self_managed'], ['zeus'])


class DriftWatchTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)')
        self.create = mock.patch.object(studio, 'create_report').start()
        self.addCleanup(mock.patch.stopall)

    def rows(self, *paths):
        return [dict(path=p, status='本地改过', project=None) for p in paths]

    def test_notice_once_after_five_quiet_days_and_again_only_after_set_changes(self):
        a, b = '/x/a', '/x/b'
        selfiter.drift_watch(self.conn, self.rows(a), now=T0)
        selfiter.drift_watch(self.conn, self.rows(a), now=T0 + 4 * DAY)
        self.assertEqual(self.create.call_count, 0)
        selfiter.drift_watch(self.conn, self.rows(a), now=T0 + 5 * DAY)
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(self.create.call_args.kwargs['holder'], 'assistant')
        self.assertEqual(self.create.call_args.kwargs['msg_type'], 'fyi')
        self.assertIn('mashu docs-sync --fix', self.create.call_args.args[5])
        selfiter.drift_watch(self.conn, self.rows(a), now=T0 + 6 * DAY)
        self.assertEqual(self.create.call_count, 1)
        first = selfiter.drift_watch(self.conn, self.rows(a, b), now=T0 + 6 * DAY)
        self.assertEqual(first[a], T0)           # 首次出现时间保留
        self.assertEqual(first[b], T0 + 6 * DAY)
        selfiter.drift_watch(self.conn, self.rows(a, b), now=T0 + 10 * DAY)
        self.assertEqual(self.create.call_count, 1)  # 集合在 6 天时变了，还没满 5 天
        selfiter.drift_watch(self.conn, self.rows(a, b), now=T0 + 11 * DAY)
        self.assertEqual(self.create.call_count, 2)
        selfiter.drift_watch(self.conn, [], now=T0 + 12 * DAY)
        self.assertEqual(self.create.call_count, 2)
        selfiter.drift_watch(self.conn, self.rows(a, b), now=T0 + 13 * DAY)
        selfiter.drift_watch(self.conn, self.rows(a, b), now=T0 + 18 * DAY)
        self.assertEqual(self.create.call_count, 3)   # 清空后同样的集合重新计时，可以再发一次


if __name__ == '__main__':
    sys.exit(unittest.main())
