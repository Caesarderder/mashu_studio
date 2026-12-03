"""#1267：并行提交拦截的两处误报——Claude 持久 cwd 不带 cd 的提交按真实 cwd 判仓库；合并进行中不拦。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from test_budget_stale_archive import _git_init, _git_commit  # noqa: E402
from test_selfiter_1130_fixes import SelfIter1130Base  # noqa: E402


class TestCommitGuard1267(SelfIter1130Base):
    def _two_crews(self):
        f, _, c1 = studio.pitch(self.conn, 'demo', 'd1', '本仓功能1')
        _, _, c2 = studio.pitch(self.conn, 'demo', 'd2', '本仓功能2')
        self.conn.execute('UPDATE cameras SET state="running" WHERE id IN (?,?)', (c1['id'], c2['id']))
        self.conn.commit()
        return f, studio.camera(self.conn, c1['id'])

    def test_bare_commit_blocked_but_allowed_during_merge(self):
        f, c1 = self._two_crews()
        cmd = 'git commit -m "[demo#1] merge"'
        self.assertIsNotNone(studio.parallel_commit_guard(self.conn, c1, f, cmd, str(self.repo)))
        (self.repo / '.git' / 'MERGE_HEAD').write_text('0' * 40 + '\n')
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, cmd, str(self.repo)))
        (self.repo / '.git' / 'MERGE_HEAD').unlink()
        (self.repo / '.git' / 'CHERRY_PICK_HEAD').write_text('0' * 40 + '\n')
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, cmd, str(self.repo)))

    def test_independent_clone_cwd_not_counted_as_project_repo(self):
        f, c1 = self._two_crews()
        clone = self.base / 'elsewhere' / 'clone'
        _git_init(clone)
        _git_commit(clone, 'a.txt', 'a\n', 'init')
        self.assertIsNone(studio.parallel_commit_guard(self.conn, c1, f, 'git commit -m "x"', str(clone)))

    def test_claude_hook_passes_payload_cwd_as_workdir(self):
        seen = []
        payload = {'tool_name': 'Bash', 'tool_input': {'command': 'git commit -m x'}, 'cwd': '/tmp/somewhere'}
        with mock.patch.object(studio, 'read_payload', return_value=payload), \
                mock.patch.object(studio, 'hook_fmt', return_value='claude'), \
                mock.patch.object(studio, '_pretool', side_effect=lambda t, ti: seen.append(ti)):
            studio.cmd_hook_pretool(SimpleNamespace(agy=False))
        self.assertEqual(seen[0]['workdir'], '/tmp/somewhere')
        self.assertEqual(seen[0]['command'], 'git commit -m x')


if __name__ == '__main__':
    unittest.main()
