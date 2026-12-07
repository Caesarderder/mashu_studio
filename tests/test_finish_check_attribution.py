"""测试 #43：收尾自动检查失败只追究本功能。

覆盖：
- 出错全部落在别的功能的文件上 → 放行结单、不发复核卡、通报对方（活着的执行者收 peer_inbox，否则子脑收 tell 卡），记 check-attributed 事件
- 有任何一条落在本功能文件上 → 照旧发复核卡（非严格）/ 拦下（严格）
- 输出无路径、路径无人声明也无人提交 → 照旧拦
- 没声明改动范围 → 无法归因，照旧拦
- 按最近提交的功能标签归因（文件没声明范围）
- docs 失败与其他失败同样归因（#43 主脑 12-07）；子工程输出的相对路径拼上子工程前缀
- 未提交、无人声明、无标签的文件 = 无主半成品：放行并通报子脑
- 两份真实收尾检查输出的回放（caesar_games 78 / 70）
- MASHU_FEATURE_PATHS 注入项目 check.sh
"""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from test_worktrees import _commit, _git_init  # noqa: E402


class FinishCheckAttributionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t43-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _commit(self.repo, 'README.md', '# proj\n', 'init')
        _commit(self.repo, 'src/mine/a.py', 'a = 1\n', 'mine')
        _commit(self.repo, 'src/other/a.py', 'o = 1\n', 'other')
        _commit(self.repo, 'tests/test_other.py', 'import unittest\n', 'other test')
        self.repo_real = self.repo.resolve()

        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=30_000_000, strict_checks=False)
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')
        self.f, self.key, self.cam = studio.pitch(self.conn, 'demo', 'mine', '我的功能', touches=['src/mine/**'])
        self.f, self.other, self.other_cam = studio.pitch(
            self.conn, 'demo', 'other', '别的功能', touches=['src/other/**', 'tests/test_other.py'])
        self.f = studio.film(self.conn, self.film['id'])

    def tearDown(self):
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        self.tmp.cleanup()

    def _write_check(self, body):
        chk = studio.film_docs(self.f) / 'check.sh'
        chk.parent.mkdir(parents=True, exist_ok=True)
        chk.write_text('#!/usr/bin/env bash\n' + body)
        chk.chmod(0o755)

    def _finish(self, strict=False):
        studio.CONFIG_OVERRIDES['strict_checks'] = strict
        st = studio.seq_state(self.f, self.key)
        st['stages'][0]['status'] = '已完成'
        st['handoff']['docs'] = '无需回写：单测'
        studio.save_state(self.f, self.key, st)
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (time.time() - 300, self.cam['id']))
        self.conn.commit()
        cam = studio.camera(self.conn, self.cam['id'])
        return studio.finish_checks(self.conn, cam)

    def _review_cards(self):
        return studio.rows(self.conn, 'SELECT * FROM reports WHERE film_id=? AND seq_key=? AND kind="sequence-done"',
                           self.f['id'], self.key)

    def _events(self, kind):
        return studio.rows(self.conn, 'SELECT * FROM events WHERE kind=?', kind)

    # ---- 1. 全在别的功能上：放行、通报、不发卡 ----

    def test_failure_only_in_other_feature_passes_and_notifies_owner(self):
        self._write_check(
            'echo "FAIL: test_a (tests.test_other.T.test_a)"\n'
            'echo "  File \\"src/other/a.py\\", line 3, in test_a"\n'
            'exit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertIsNone(self._finish_state().get('check_review'))
        self.assertEqual(self._review_cards(), [])
        ck = self._finish_state()['stages'][0]['check_result']
        self.assertEqual(ck['waived_by'], '自动归因')
        self.assertFalse(studio.seq_check_failed(self._finish_state()))

        ev = self._events('check-attributed')
        self.assertEqual(len(ev), 1)
        self.assertIn('src/other/a.py', ev[0]['detail'])
        self.assertEqual(self._events('check-own-fail'), [])

        # 对方没有在跑：通报给子脑（tell 卡，挂在对方功能上）
        tell = studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND kind="tell"', self.other)
        self.assertEqual(len(tell), 1)
        self.assertIn('收尾自动检查失败', tell[0]['text'])
        self.assertIn('src/other/a.py', tell[0]['text'])

    def test_live_owner_gets_peer_inbox_instead_of_tell(self):
        self._write_check('echo "  File \\"src/other/a.py\\", line 3"\nexit 1\n')
        self.conn.execute('UPDATE cameras SET state="running", pane="%9" WHERE id=?', (self.other_cam['id'],))
        self.conn.commit()
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        inbox = studio.rows(self.conn, 'SELECT * FROM peer_inbox WHERE camera_id=?', self.other_cam['id'])
        self.assertEqual(len(inbox), 1)
        self.assertIn('收尾通报', inbox[0]['text'])
        self.assertEqual(studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND kind="tell"', self.other), [])

    def test_absolute_path_in_other_feature_is_attributed(self):
        self._write_check(f'echo "  File \\"{self.repo_real}/src/other/a.py\\", line 3"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)

    def test_attributed_still_passes_in_strict_mode(self):
        self._write_check('echo "  File \\"src/other/a.py\\", line 3"\nexit 1\n')
        ok, msg = self._finish(strict=True)
        self.assertTrue(ok, msg)

    # ---- 2. 有一条落在本功能文件上：照旧拦 ----

    def test_any_own_file_in_failure_keeps_review_card(self):
        self._write_check(
            'echo "  File \\"src/other/a.py\\", line 3"\n'
            'echo "  File \\"src/mine/a.py\\", line 9"\n'
            'exit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(self._finish_state()['check_review']['status'], 'pending')
        self.assertEqual(len(self._review_cards()), 1)
        own = self._events('check-own-fail')
        self.assertEqual(len(own), 1)
        self.assertIn('own-file', own[0]['detail'])
        self.assertEqual(self._events('check-attributed'), [])

    def test_own_file_in_failure_blocks_under_strict(self):
        self._write_check('echo "  File \\"src/mine/a.py\\", line 9"\nexit 1\n')
        ok, msg = self._finish(strict=True)
        self.assertFalse(ok)
        self.assertIn('自动检查没通过', msg)

    # ---- 3. 归不了因：照旧拦 ----

    def test_failure_without_path_is_not_attributed(self):
        self._write_check('echo "ERROR 麻薯单测失败"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(len(self._review_cards()), 1)
        own = self._events('check-own-fail')
        self.assertEqual(len(own), 1)
        self.assertIn('no-path', own[0]['detail'])

    def test_nonexistent_path_is_not_attributed(self):
        # 输出里的路径在仓库里找不到（不存在、也没有提交）：不能证明不是本功能的
        self._write_check('echo "  File \\"src/loose/x.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(len(self._review_cards()), 1)
        self.assertIn('unknown-file', self._events('check-own-fail')[0]['detail'])

    def test_untracked_unowned_file_passes_and_notifies_producer(self):
        # #43 主脑 12-07 规则：未提交、没人声明范围、没有功能标签 → 无主半成品，放行并通报子脑
        (self.repo / 'src/loose').mkdir(parents=True)
        (self.repo / 'src/loose/x.py').write_text('x = 1\n')
        self._write_check('echo "  File \\"src/loose/x.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(self._review_cards(), [])
        self.assertIn('"unowned": ["src/loose/x.py"]', self._events('check-attributed')[0]['detail'])
        tell = studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND kind="tell"', self.key)
        self.assertEqual(len(tell), 1)
        self.assertIn('无主文件', tell[0]['text'])
        self.assertIn('src/loose/x.py', tell[0]['text'])

    def test_feature_without_scope_is_not_attributed(self):
        f2, k2, c2 = studio.pitch(self.conn, 'demo', 'noscope', '没声明范围的功能')
        f2 = studio.film(self.conn, self.film['id'])
        self._write_check('echo "  File \\"src/other/a.py\\", line 3"\nexit 1\n')
        st = studio.seq_state(f2, k2)
        st['stages'][0]['status'] = '已完成'
        st['handoff']['docs'] = '无需回写：单测'
        studio.save_state(f2, k2, st)
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (time.time() - 300, c2['id']))
        self.conn.commit()
        ok, msg = studio.finish_checks(self.conn, studio.camera(self.conn, c2['id']))
        self.assertTrue(ok, msg)
        self.assertIn('no-scope', self._events('check-own-fail')[-1]['detail'])
        self.assertEqual(self._events('check-attributed'), [])

    # ---- 4. 按提交的功能标签归因 ----

    def test_file_committed_by_other_feature_tag_is_attributed(self):
        tag = studio.feature_tag(self.f, self.other)
        _commit(self.repo, 'src/loose/x.py', 'x = 1\n', f'{tag} loose')
        self._write_check('echo "  File \\"src/loose/x.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertEqual(self._review_cards(), [])

    # ---- 5. docs 失败与其他失败一视同仁归因（#43 主脑 12-07） ----

    def test_docs_failure_only_in_other_feature_is_attributed(self):
        self._write_check('exit 0\n')
        with mock.patch.object(studio, 'run_check', return_value=dict(
                ok=False, docs_failed=True, unconfigured=False, tail='docs bad', path='tests/x.md', code=1,
                out=f'ERROR {self.repo_real}/src/other：docs/a.md: missing opening frontmatter fence')):
            ok, msg = self._finish(strict=False)
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertEqual(self._review_cards(), [])

    def test_docs_failure_with_own_file_still_blocks(self):
        self._write_check('exit 0\n')
        with mock.patch.object(studio, 'run_check', return_value=dict(
                ok=False, docs_failed=True, unconfigured=False, tail='docs bad', path='tests/x.md', code=1,
                out='ERROR knowledge-map validation failed:\n- src/mine/a.md: missing opening frontmatter fence')):
            ok, msg = self._finish(strict=False)
        self.assertFalse(ok)
        self.assertIn('自动检查没通过', msg)
        self.assertEqual(self._events('check-own-fail')[0]['detail'].count('own-file'), 1)

    # ---- 7. #43 主脑 12-07 回放：两份真实收尾检查输出（caesar_games） ----

    def _replay(self, out, docs_failed, strict=False):
        with mock.patch.object(studio, 'run_check', return_value=dict(
                ok=False, docs_failed=docs_failed, unconfigured=False, tail=out.splitlines()[-1], path='tests/check-stage1-replay.md',
                code=1, out=out)):
            return self._finish(strict=strict)

    def _docs_replay_out(self):
        """caesar_games 阶段 1 检查 20261206-222208：xianxia_caveman 的 docs 缺 frontmatter（docs 失败，reason=docs-failed）。"""
        r = self.repo_real
        return '\n'.join([
            'OK workspace docs',
            'SKIP caesar_assets npm check（不在本功能范围）',
            'SKIP gate_nine（已停用）',
            'OK tidemark_camp docs',
            'SKIP windup_roll_call（已停用）',
            'ERROR xianxia_caveman docs',
            'ERROR knowledge-map validation failed:',
            '- docs/quality/playtest-human-2026-12-06-ch4-r2.md: missing opening frontmatter fence',
            '- docs/quality/playtest-human-2026-12-06-ch4.md: missing opening frontmatter fence',
            '- docs/quality/playtest-human-2026-12-06-ch5.md: missing opening frontmatter fence',
            'OK xianxia_caveman npm check',
            'docs validate 通过：' + str(r),
            f'ERROR {r}/xianxia_caveman：docs/quality/playtest-human-2026-12-06-ch4-r2.md: missing opening frontmatter fence',
            f'ERROR {r}/xianxia_caveman：docs/quality/playtest-human-2026-12-06-ch4.md: missing opening frontmatter fence',
            f'ERROR {r}/xianxia_caveman：docs/quality/playtest-human-2026-12-06-ch5.md: missing opening frontmatter fence',
            'docs validate 通过：' + str(r) + '/xianxia_caveman/engine',
        ])

    def _npm_replay_out(self):
        """caesar_games 阶段 1 检查 20261206-154011：xianxia_caveman 的 npm check 报 tsc 错（docs 通过，reason 原为 no-path）。"""
        return '\n'.join([
            'OK workspace docs',
            'SKIP caesar_assets npm check（不在本功能范围）',
            'SKIP gate_nine（已停用）',
            'OK shadiao_studio npm check',
            'OK xianxia_caveman docs',
            'ERROR xianxia_caveman npm check',
            "tests/v2-free-edges.test.ts(123,5): error TS2540: Cannot assign to 'units' because it is a read-only property.",
            'docs validate 通过：' + str(self.repo_real) + '/xianxia_caveman',
        ])

    def test_replay_docs_failure_on_untracked_diaries_passes(self):
        # 78 的日记是别人写到一半的（未提交、无人声明）→ 无主半成品，放行并通报子脑
        (self.repo / 'xianxia_caveman/docs/quality').mkdir(parents=True)
        for name in ('ch4-r2', 'ch4', 'ch5'):
            (self.repo / f'xianxia_caveman/docs/quality/playtest-human-2026-12-06-{name}.md').write_text('no frontmatter\n')
        ok, msg = self._replay(self._docs_replay_out(), docs_failed=True)
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertEqual(self._review_cards(), [])
        ev = self._events('check-attributed')
        self.assertEqual(len(ev), 1)
        self.assertIn('"unowned"', ev[0]['detail'])
        self.assertIn('xianxia_caveman/docs/quality/playtest-human-2026-12-06-ch4.md', ev[0]['detail'])
        self.assertEqual(self._events('check-own-fail'), [])

    def test_replay_docs_failure_on_other_feature_committed_diaries_passes(self):
        # ch4、ch5 已被别的功能（按提交标签）提交：归到那个功能并通报它；ch4-r2 仍是无主的未提交文件
        tag = studio.feature_tag(self.f, self.other)
        _commit(self.repo, 'xianxia_caveman/docs/quality/playtest-human-2026-12-06-ch5.md', 'no frontmatter\n', f'{tag} ch5 diary')
        _commit(self.repo, 'xianxia_caveman/docs/quality/playtest-human-2026-12-06-ch4.md', 'no frontmatter\n', f'{tag} ch4 diary')
        (self.repo / 'xianxia_caveman/docs/quality/playtest-human-2026-12-06-ch4-r2.md').write_text('no frontmatter\n')
        ok, msg = self._replay(self._docs_replay_out(), docs_failed=True)
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        inbox = studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND kind="tell"', self.other)
        self.assertEqual(len(inbox), 1)
        self.assertIn('xianxia_caveman/docs/quality/playtest-human-2026-12-06-ch5.md', inbox[0]['text'])
        self.assertNotIn('ch4-r2', inbox[0]['text'])

    def test_replay_npm_tsc_error_untracked_passes(self):
        (self.repo / 'xianxia_caveman/tests').mkdir(parents=True)
        (self.repo / 'xianxia_caveman/tests/v2-free-edges.test.ts').write_text('x\n')
        ok, msg = self._replay(self._npm_replay_out(), docs_failed=False)
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertEqual(self._review_cards(), [])
        self.assertIn('xianxia_caveman/tests/v2-free-edges.test.ts', self._events('check-attributed')[0]['detail'])

    def test_replay_npm_tsc_error_on_other_feature_tag_passes(self):
        tag = studio.feature_tag(self.f, self.other)
        (self.repo / 'xianxia_caveman/tests').mkdir(parents=True)
        (self.repo / 'xianxia_caveman/tests/v2-free-edges.test.ts').write_text('x\n')
        _commit(self.repo, 'xianxia_caveman/tests/v2-free-edges.test.ts', 'x\n', f'{tag} edges')
        (self.repo / 'xianxia_caveman/tests/v2-free-edges.test.ts').write_text('y\n')     # 之后又被改动、未提交：仍按提交标签归别的功能
        ok, msg = self._replay(self._npm_replay_out(), docs_failed=False)
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertEqual(self._review_cards(), [])

    def test_replay_npm_tsc_error_on_own_scope_still_blocks(self):
        # 本功能声明了 xianxia_caveman/tests/**：子工程相对路径拼上前缀后命中自己的范围 → 照旧拦
        st = studio.seq_state(self.f, self.key)
        st.setdefault('claims', {})['touches'] = ['xianxia_caveman/tests/**']
        studio.save_state(self.f, self.key, st)
        self.f = studio.film(self.conn, self.film['id'])
        (self.repo / 'xianxia_caveman/tests').mkdir(parents=True)
        (self.repo / 'xianxia_caveman/tests/v2-free-edges.test.ts').write_text('x\n')
        ok, msg = self._replay(self._npm_replay_out(), docs_failed=False)
        self.assertTrue(ok, msg)
        self.assertEqual(len(self._review_cards()), 1)
        own = self._events('check-own-fail')
        self.assertEqual(len(own), 1)
        self.assertIn('own-file', own[0]['detail'])
        self.assertEqual(self._events('check-attributed'), [])

    # ---- 6. 注入 MASHU_FEATURE_PATHS ----

    def test_feature_paths_env_injected_into_check_sh(self):
        dump = self.base / 'env.txt'
        self._write_check(f'printf "%s" "$MASHU_FEATURE_PATHS" > "{dump}"\nexit 0\n')
        (self.repo / 'src/mine/b.py').write_text('b = 1\n')      # 未提交改动也算本功能改过的文件
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        val = dump.read_text()
        self.assertIn('src/mine/**', val)
        self.assertIn('src/mine/b.py', val)
        self.assertNotIn('src/other', val)

    def _finish_state(self):
        return studio.seq_state(self.f, self.key)


if __name__ == '__main__':
    unittest.main()
