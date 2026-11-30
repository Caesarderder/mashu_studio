"""测试 #23 改动审阅：feature_diff（worktree / 提交两种来源）与网页 parseDiff / diffMessage。"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402


def _run(cwd, *args):
    return subprocess.run(list(args), cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo, rel, content, msg):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    _run(repo, 'git', 'add', rel)
    _run(repo, 'git', 'commit', '-m', msg, '--', rel)


class FeatureDiffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23d-')
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        _run(self.repo, 'git', 'init', '-b', 'main')
        _run(self.repo, 'git', 'config', 'user.email', 't@example.com')
        _run(self.repo, 'git', 'config', 'user.name', 'T')
        _commit(self.repo, 'a.txt', 'one\ntwo\n', 'init')
        self._home, self._ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=30_000_000)
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示')

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._ov)
        self.tmp.cleanup()

    def test_commits_mode(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'c', '提交来源', session_budget='3000万')
        tag = studio.feature_tag(f, key)
        _commit(self.repo, 'a.txt', 'one\nTWO\n', f'{tag} 改第二行')
        _commit(self.repo, 'b.txt', 'new\n', 'unrelated')
        d = studio.feature_diff(f, key)
        self.assertEqual(d['mode'], 'commits')
        self.assertEqual(len(d['sections']), 1)
        self.assertIn('+TWO', d['sections'][0]['diff'])
        self.assertNotIn('b.txt', d['sections'][0]['diff'])
        self.assertTrue(d['sections'][0]['sha'])

    def test_worktree_mode_includes_uncommitted_and_truncates(self):
        d = studio.film_docs(self.film)
        d.mkdir(parents=True, exist_ok=True)
        (d / 'worktree.json').write_text(json.dumps(dict(enabled=True)))
        f, key, cam = studio.pitch(self.conn, 'demo', 'w', 'worktree 来源', session_budget='3000万')
        studio.prepare_worktree(self.conn, cam)
        wt = Path(studio.feature_worktree(studio.seq_state(f, key))['path'])
        _commit(wt, 'a.txt', 'one\nTWO\n', f'{studio.feature_tag(f, key)} x')
        (wt / 'a.txt').write_text('one\nTWO\nthree\n')
        (wt / 'fresh.txt').write_text('x\n')
        res = studio.feature_diff(f, key)
        self.assertEqual(res['mode'], 'worktree')
        self.assertIn('+TWO', res['sections'][0]['diff'])
        self.assertIn('+three', res['sections'][0]['diff'])
        self.assertEqual(res['untracked'], ['fresh.txt'])
        small = studio.feature_diff(f, key, max_bytes=20)
        self.assertTrue(small['truncated'])
        self.assertLessEqual(len(small['sections'][0]['diff']), 20)


@unittest.skipUnless(shutil.which('node'), '需要 node')
class ParseDiffJsTest(unittest.TestCase):
    def test_parse_and_message(self):
        src = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
        snippet = src[src.index('function parseDiff('):src.index('function saveDiffNotes(')]
        msg_fn = src[src.index('function diffMessage('):src.index("document.addEventListener('click', async (ev) => {\n  const open = ev.target.closest('[data-diff]');")]
        diff = '\n'.join([
            'diff --git a/x.py b/x.py', 'index 1..2 100644', '--- a/x.py', '+++ b/x.py',
            '@@ -1,3 +1,3 @@', ' keep', '-old', '+new', '+++ tricky added line', ' tail',
            'diff --git a/y.bin b/y.bin', 'Binary files a/y.bin and b/y.bin differ',
        ])
        script = ("'use strict';\n" + snippet + msg_fn +
                  "let diffData = {mode: 'commits'};\n"
                  "const files = parseDiff(process.argv[1]);\n"
                  "const msg = diffMessage([{file: 'x.py', ln: 'n2', side: 'add', code: 'new', text: '别这样\\n换个名字', sha: 'abcdef1234'}]);\n"
                  "process.stdout.write(JSON.stringify({files, keys: files[0].hunks[0].lines.map(lnKey), msg}));")
        out = json.loads(subprocess.run(['node', '-e', script, diff], capture_output=True, text=True, check=True).stdout)
        f0, f1 = out['files']
        self.assertEqual(f0['name'], 'x.py')
        self.assertEqual((f0['add'], f0['del']), (2, 1))
        self.assertEqual(out['keys'], ['n1', 'o2', 'n2', 'n3', 'n4'])
        self.assertEqual(f0['hunks'][0]['lines'][3]['s'], '++ tricky added line')
        self.assertTrue(f1['bin'])
        self.assertIn('`x.py:2`', out['msg'])
        self.assertIn('提交 abcdef12', out['msg'])
        self.assertIn('\n   换个名字', out['msg'])


if __name__ == '__main__':
    unittest.main()
