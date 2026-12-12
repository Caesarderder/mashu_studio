"""测试 #43：收尾自动检查失败只追究本功能。

覆盖：
- 出错全部落在别的功能的文件上 → 放行结单、不发复核卡、通报对方（活着的执行者收 peer_inbox，否则子脑收 tell 卡），记 check-attributed 事件
- 有任何一条落在本功能文件上 → 照旧发复核卡（非严格）/ 拦下（严格）
- 输出无路径、路径无人声明也无人提交 → 照旧拦
- 没声明改动范围 → 无法归因，照旧拦
- 按最近提交的功能标签归因（文件没声明范围）
- docs 失败与其他失败同样归因（#43 主脑 12-07）；子工程输出的相对路径拼上子工程前缀
- 未提交、无人声明、无标签的文件 = 无主半成品：放行并通报子脑；改动晚于本会话开始且有本会话写入记录 → 拦；拿不到记录 → 放行并标「可能是本会话写的」（#43 主脑 #2072）
- owners 只收真声明了该路径的功能：字面路径优先；只有通配且并列 → 归属不清，不通报任何人；空范围 / 纯通配不算声明（#43 主脑 #2072）
- owners 只算进行中的功能（阶段未全部完成/关闭的）；归属超过 ATTRIBUTE_NOTIFY_MAX（3）个功能时只给子脑发一张汇总（#43 主脑 #2112）
- events 5145 回放（ReplayEvents5145Test）：临时库 + 临时仓库，真实声明范围与完成状态，断言通报条数 ≤ 1、通报对象只含进行中的功能
- 两份真实收尾检查输出的回放（caesar_games 78 / 70）
- MASHU_FEATURE_PATHS 注入项目 check.sh
"""

import json
import os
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
        # 本功能声明了 xianxia_caveman/tests/**，并且本功能的会话写过这个未提交文件：子工程相对路径拼上前缀后命中自己的范围 → 照旧拦
        # （#43 12-10：只有宽范围、没有写入记录的未提交文件不再算本功能的，见 test_broad_claim_untracked_file_nobody_wrote_is_unowned）
        st = studio.seq_state(self.f, self.key)
        st.setdefault('claims', {})['touches'] = ['xianxia_caveman/tests/**']
        studio.save_state(self.f, self.key, st)
        self.f = studio.film(self.conn, self.film['id'])
        (self.repo / 'xianxia_caveman/tests').mkdir(parents=True)
        wrote = self.repo / 'xianxia_caveman/tests/v2-free-edges.test.ts'
        wrote.write_text('x\n')
        studio.record_edit(self.conn, studio.camera(self.conn, self.cam['id']), str(wrote))
        ok, msg = self._replay(self._npm_replay_out(), docs_failed=False)
        self.assertTrue(ok, msg)
        self.assertEqual(len(self._review_cards()), 1)
        own = self._events('check-own-fail')
        self.assertEqual(len(own), 1)
        self.assertIn('own-file', own[0]['detail'])
        self.assertEqual(self._events('check-attributed'), [])

    # ---- 7b. #43 12-10 误判修复：未提交改动的归属看「谁声明得更具体」和「谁的会话写过」 ----

    def _set_touches(self, key, touches):
        st = studio.seq_state(self.f, key)
        st.setdefault('claims', {})['touches'] = touches
        studio.save_state(self.f, key, st)
        self.f = studio.film(self.conn, self.film['id'])

    def test_dirty_file_claimed_more_narrowly_by_live_other_is_attributed(self):
        # 回放 #69（12-10 03:56）：我声明 src/**，#79 声明 src/hub/**（更具体），#79 已完成但会话还活着，
        # 它未提交的 src/hub/ui.ts 被检查抓到 → 归 #79：放行、通报它的活着的会话，不拦我
        self._set_touches(self.key, ['src/**'])
        f2, k2, c2 = studio.pitch(self.conn, 'demo', 'hub', '江湖', touches=['src/hub/**'])
        st2 = studio.seq_state(f2, k2)
        st2['stages'][0]['status'] = '已完成'
        st2['handoff']['docs'] = '无需回写：单测'
        studio.save_state(f2, k2, st2)
        self.conn.execute('UPDATE cameras SET state="running", pane="%8" WHERE id=?', (c2['id'],))
        self.conn.commit()
        (self.repo / 'src/hub').mkdir(parents=True, exist_ok=True)
        (self.repo / 'src/hub/ui.py').write_text('why = 1\nwhy = 2\n')      # 未提交：#79 写到一半
        self._write_check('echo "  File \\"src/hub/ui.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertEqual(self._review_cards(), [])
        ev = self._events('check-attributed')
        self.assertEqual(len(ev), 1)
        self.assertIn(k2, ev[0]['detail'])
        self.assertEqual(self._events('check-own-fail'), [])
        inbox = studio.rows(self.conn, 'SELECT * FROM peer_inbox WHERE camera_id=?', c2['id'])
        self.assertEqual(len(inbox), 1)

    def test_dirty_file_under_broad_claim_nobody_wrote_is_unowned(self):
        # 回放 #78（12-10 17:45）：我声明 tests/**（宽），工作区 tests/ 里一个未提交的临时文件没人声明、
        # 也不是本功能的会话写的 → 无主半成品：放行，通报子脑确认归属，不拦我
        self._set_touches(self.key, ['tests/**'])
        (self.repo / 'tests').mkdir(parents=True, exist_ok=True)
        (self.repo / 'tests/zz-probe.test.py').write_text('x = 1\n')
        self._write_check('echo "  File \\"tests/zz-probe.test.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertIn('判为非本功能失败', msg)
        self.assertEqual(self._review_cards(), [])
        self.assertIn('"unowned": ["tests/zz-probe.test.py"]', self._events('check-attributed')[0]['detail'])

    def test_dirty_file_under_broad_claim_recorded_by_feature_is_own(self):
        # 同样的宽范围，但本功能交接前的会话写过它（写入记录按功能合并，换了会话也认）→ 本功能的，照旧拦
        self._set_touches(self.key, ['tests/**'])
        (self.repo / 'tests').mkdir(parents=True, exist_ok=True)
        p = self.repo / 'tests/zz-mine.test.py'
        p.write_text('x = 1\n')
        cur = self.conn.execute('INSERT INTO cameras(role, film_id, seq_key, name, state) VALUES("crew", ?, ?, "交接前", "ended")',
                                (self.f['id'], self.key))
        self.conn.commit()
        studio.record_edit(self.conn, studio.camera(self.conn, cur.lastrowid), str(p))
        self._write_check('echo "  File \\"tests/zz-mine.test.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(len(self._review_cards()), 1)
        self.assertIn('own-file', self._events('check-own-fail')[0]['detail'])

    def test_feature_edit_records_merge_every_session_of_the_feature(self):
        p = self.repo / 'src/mine/handoff.py'
        p.write_text('h = 1\n')
        studio.record_edit(self.conn, studio.camera(self.conn, self.cam['id']), str(p))
        recs = studio.feature_edit_records(self.conn, self.f, self.key)
        self.assertIn(str(p.resolve()), recs)
        self.assertIsNone(studio.feature_edit_records(self.conn, self.f, self.other))   # 别的功能没有任何写入记录
        self.assertTrue(studio._recorded_here('src/mine/handoff.py', [self.repo.resolve()], recs))
        self.assertFalse(studio._recorded_here('src/mine/other.py', [self.repo.resolve()], recs))

    def test_claim_spec_prefers_literal_then_longer_prefix(self):
        rel = 'x/src/v2/jianghu/ui.ts'
        self.assertGreater(studio._claim_spec(rel, ['x/src/v2/jianghu/**']), studio._claim_spec(rel, ['x/src/v2/**']))
        self.assertGreater(studio._claim_spec(rel, ['x/src/v2/jianghu/ui.ts']), studio._claim_spec(rel, ['x/src/v2/jianghu/**']))
        self.assertEqual(studio._claim_spec(rel, ['**']), (0, 0))
        self.assertEqual(studio._claim_spec(rel, ['x/other/**']), (0, 0))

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

    # ---- 8. #43 主脑 #2072 误发修复：owners 只收真声明了该路径的功能 ----

    def _others_tells(self, *keys):
        """发给这些功能的收尾通报（子脑 tell 卡 + 活着的执行者 peer_inbox）。"""
        tells = studio.rows(self.conn, 'SELECT * FROM reports WHERE kind="tell" AND text LIKE "%收尾自动检查%"')
        tells = [r for r in tells if r['seq_key'] in keys]
        inbox = []
        for k in keys:
            cam = studio.active_crew(self.conn, self.f['id'], k)
            if cam:
                inbox += studio.rows(self.conn, 'SELECT * FROM peer_inbox WHERE camera_id=?', cam['id'])
        return tells, inbox

    def test_path_nobody_declares_is_never_reported_to_other_features(self):
        # 没有任何功能声明、也没标签、已提交：归不了 → 照旧拦，且不通报给任何别的功能
        _commit(self.repo, 'src/nobody/a.py', 'n = 1\n', 'nobody commit')
        self._write_check('echo "  File \\"src/nobody/a.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(len(self._review_cards()), 1)
        self.assertIn('unknown-file', self._events('check-own-fail')[0]['detail'])
        self.assertEqual(self._events('check-attributed'), [])
        self.assertEqual(self._others_tells(self.other), ([], []))

    def test_undeclared_untracked_path_is_not_reported_to_other_features(self):
        # 未提交、没人声明：只能算无主，通报只能发给子脑（挂在本功能上），不能发给别的功能
        (self.repo / 'src/nobody').mkdir(parents=True, exist_ok=True)
        (self.repo / 'src/nobody/b.py').write_text('b = 1\n')
        self._write_check('echo "  File \\"src/nobody/b.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(self._others_tells(self.other), ([], []))
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND kind="tell"', self.key)), 1)

    def test_broad_glob_claims_tied_between_features_are_not_reported(self):
        # 两个功能都只用通配（src/**、src/*）声明了同一个文件：归属不清，不能把通报同时发给它们
        self.f3, k3, c3 = studio.pitch(self.conn, 'demo', 'third', '第三个功能', touches=['src/**'])
        self.f4, k4, c4 = studio.pitch(self.conn, 'demo', 'fourth', '第四个功能', touches=['src/*'])
        self.f = studio.film(self.conn, self.film['id'])
        _commit(self.repo, 'src/shared/c.py', 'c = 1\n', 'shared commit')
        self._write_check('echo "  File \\"src/shared/c.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(self._events('check-attributed'), [])
        self.assertEqual(len(self._review_cards()), 1)
        self.assertEqual(self._others_tells(k3, k4, self.other), ([], []))

    def test_wildcard_only_scope_declares_nothing(self):
        self.assertEqual(studio._claim_rank('x/a.py', ['**']), 0)
        self.assertEqual(studio._claim_rank('x/a.py', ['*']), 0)
        self.assertEqual(studio._claim_rank('x/a.py', ['']), 0)
        self.assertEqual(studio._claim_rank('x/a.py', ['x/**']), 1)
        self.assertEqual(studio._claim_rank('x/a.py', ['x/a.py']), 2)
        self.assertEqual(studio._claim_rank('x/a.py', ['x']), 2)

    # ---- 9. #43 主脑 #2072 堵洞：无主未提交文件若是本会话写的，拦下 ----

    def _write_unowned(self, rel='src/loose/x.py'):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('x = 1\n')
        return p

    def test_unowned_file_written_this_session_with_record_is_blocked(self):
        p = self._write_unowned()
        self._write_check(f'echo "  File \\"src/loose/x.py\\", line 2"\nexit 1\n')
        # 本会话写过它（Edit/Write 放行时记下）；文件改动时间晚于会话开始（_finish 把会话开始设在 5 分钟前）
        studio.record_edit(self.conn, studio.camera(self.conn, self.cam['id']), str(p))
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        self.assertEqual(len(self._review_cards()), 1)
        own = self._events('check-own-fail')
        self.assertEqual(len(own), 1)
        self.assertIn('own-file', own[0]['detail'])
        self.assertEqual(self._events('check-attributed'), [])

    def test_unowned_file_fresh_without_record_passes_and_is_flagged_maybe_this_session(self):
        self._write_unowned()
        self._write_check('echo "  File \\"src/loose/x.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()             # 拿不到写入记录：照旧放行
        self.assertTrue(ok, msg)
        self.assertEqual(self._review_cards(), [])
        ev = self._events('check-attributed')
        self.assertEqual(len(ev), 1)
        self.assertIn('"maybe": ["src/loose/x.py"]', ev[0]['detail'])
        tell = studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND kind="tell"', self.key)
        self.assertEqual(len(tell), 1)
        self.assertIn('可能是本会话写的', tell[0]['text'])
        self.assertIn('src/loose/x.py', tell[0]['text'])

    def test_unowned_file_older_than_session_is_not_flagged(self):
        p = self._write_unowned()
        old = time.time() - 3600               # 会话开始于 5 分钟前，这个文件改于 1 小时前：不是本会话写的
        os.utime(p, (old, old))
        self._write_check('echo "  File \\"src/loose/x.py\\", line 2"\nexit 1\n')
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        ev = self._events('check-attributed')
        self.assertEqual(len(ev), 1)
        self.assertIn('"unowned": ["src/loose/x.py"]', ev[0]['detail'])
        self.assertNotIn('"maybe"', ev[0]['detail'])
        tell = studio.rows(self.conn, 'SELECT * FROM reports WHERE seq_key=? AND kind="tell"', self.key)
        self.assertNotIn('可能是本会话写的', tell[0]['text'])

    def _finish_state(self):
        return studio.seq_state(self.f, self.key)


# ---- 10. #43 主脑 #2112 回放：events 5145（09:40 那次误发，32 张通报卡）----
# 声明范围取自真实库（只留命中这四条失败路径的模式，其余模式与本次结果无关）；done=True 为阶段已全部完成/关闭。
# 误发根因：others 把已完成未归档的功能也当成归属者，web/app.js 字面声明并列命中 21 个功能，逐个发卡。
REPLAY_5145_PATHS = ['tests/test_agent_cli.py', 'web/app.js',
                     'tests/test_incident13_release_ux.py', 'tests/test_parallel_worktree_collab.py']
REPLAY_5145_FEATURES = [
    ('1-cysj-takeover', True, ['web/**', 'tests/**']),
    ('11-parallel-codex', True, ['web/app.js', 'tests/**']),
    ('13-docs-governance', True, ['tests/**']),
    ('14-model-pool', True, ['web/**']),
    ('15-status-detail', True, ['web/app.js']),
    ('16-agent-cli', True, ['web/*', 'tests/test_agent_cli.py']),
    ('17-stable-runtime', True, ['web/*']),
    ('18-gemini-quota', True, ['web/*']),
    ('19-self-iterate-v2', True, ['web/app.js', 'tests/*']),
    ('2-more-clis', True, ['web/**', 'tests/**']),
    ('21-budget-stale-archive', True, ['web/*', 'tests/*']),
    ('22-film', True, ['web/app.js']),
    ('23-film', True, ['web/app.js']),
    ('25-film', True, ['web/**']),
    ('26-agy-live-ux', True, ['web/app.js']),
    ('27-parallel-worktree-collab', True, ['tests/test_parallel_worktree_collab.py']),
    ('29-selfiter-1201-harness', True, ['web/app.js']),
    ('3-quota-all', True, ['web/app.js', 'tests/**']),
    ('31-restart-release-intent', False, ['web/app.js']),
    ('32-viewed-images-gallery', True, ['web/app.js']),
    ('35-pending-cards-bar', True, ['web/app.js']),
    ('36-terminal-prompt-alert', True, ['web/app.js']),
    ('37-ask-multi-question-cards', True, ['web/app.js']),
    ('38-kickoff-note-drop-budget', False, ['web/app.js']),
    ('39-remote-gateway', True, ['web/app.js']),
    ('4-account-pool', True, ['web/*']),
    ('42-mobile-web-adapt', True, ['web/app.js']),
    ('44-blocked-vs-waiting', False, ['web/app.js']),
    ('5-session-launch-picker', False, ['web/app.js', 'tests/*']),
    ('7-one-config-file', True, ['web/app.js']),
    ('8-live-sync-other-clis', True, ['web/app.js']),
    ('9-codex-api-account', True, ['web/app.js', 'tests/**']),
]
REPLAY_5145_ACTIVE = {'5-session-launch-picker', '31-restart-release-intent', '38-kickoff-note-drop-budget',
                      '44-blocked-vs-waiting'}


class ReplayEvents5145Test(unittest.TestCase):
    """events 5145 的回放：临时库 + 临时仓库，不读写真实库。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t43-replay-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _commit(self.repo, 'README.md', '# proj\n', 'init')
        for rel in REPLAY_5145_PATHS:
            _commit(self.repo, rel, 'x = 1\n', 'seed ' + rel)
        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=30_000_000, strict_checks=False)
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')
        self.f, self.key, self.cam = studio.pitch(self.conn, 'demo', 'mine', '我的功能', touches=['src/mine/**'])
        self.actual = {}
        for fixture_key, done, pats in REPLAY_5145_FEATURES:
            f, key, _ = studio.pitch(self.conn, 'demo', 'r' + fixture_key.split('-', 1)[0], fixture_key, touches=pats)
            self.actual[fixture_key] = key
            if done:
                st = studio.seq_state(f, key)
                st['stages'][0]['status'] = '已完成'
                studio.save_state(f, key, st)
        self.f = studio.film(self.conn, self.film['id'])
        self.active = {self.actual[k] for k in REPLAY_5145_ACTIVE}
        self.done = {self.actual[k] for k, d, _ in REPLAY_5145_FEATURES if d}

    def tearDown(self):
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        self.tmp.cleanup()

    def _write_check(self, paths):
        chk = studio.film_docs(self.f) / 'check.sh'
        chk.parent.mkdir(parents=True, exist_ok=True)
        body = ''.join(f'echo "  File \\"{p}\\", line 2"\n' for p in paths) + 'exit 1\n'
        chk.write_text('#!/usr/bin/env bash\n' + body)
        chk.chmod(0o755)

    def _finish(self):
        studio.CONFIG_OVERRIDES['strict_checks'] = False
        st = studio.seq_state(self.f, self.key)
        st['stages'][0]['status'] = '已完成'
        st['handoff']['docs'] = '无需回写：单测'
        studio.save_state(self.f, self.key, st)
        self.conn.execute('UPDATE cameras SET started_at=? WHERE id=?', (time.time() - 300, self.cam['id']))
        self.conn.commit()
        return studio.finish_checks(self.conn, studio.camera(self.conn, self.cam['id']))

    def _verdict(self, paths):
        out = ''.join(f'  File "{p}", line 2\n' for p in paths)
        res = dict(out=out, path='replay', code=1, tail='')
        return studio._check_failure_attribution(self.conn, self.f, self.key, studio.seq_state(self.f, self.key),
                                                 res, cam=self.cam)

    def _tells(self):
        return studio.rows(self.conn, 'SELECT * FROM reports WHERE kind="tell" AND text LIKE "%收尾%"')

    def test_5145_replay_owners_are_only_active_features(self):
        verdict = self._verdict(REPLAY_5145_PATHS)
        self.assertTrue(verdict['attributed'], verdict['reason'])
        self.assertEqual(set(verdict['owners']), self.active)
        self.assertTrue(set(verdict['owners']).isdisjoint(self.done))
        self.assertGreater(len(verdict['owners']), studio.ATTRIBUTE_NOTIFY_MAX)

    def test_5145_replay_at_most_one_notification_and_only_active_targets(self):
        self._write_check(REPLAY_5145_PATHS)
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        tells = self._tells()
        self.assertLessEqual(len(tells), 1)                       # 通报条数 ≤ 1（只给子脑一张汇总）
        self.assertEqual(len(tells), 1)
        self.assertEqual(tells[0]['seq_key'], self.key)           # 挂在本功能上，不挂到别的功能上
        self.assertIn(f'共 {len(self.active)} 个功能', tells[0]['text'])
        self.assertEqual(studio.rows(self.conn, 'SELECT * FROM peer_inbox'), [])
        ev = studio.rows(self.conn, 'SELECT * FROM events WHERE kind="check-attributed"')
        self.assertEqual(len(ev), 1)
        self.assertEqual(set(json.loads(ev[0]['detail'])['owners']), self.active)

    def test_archived_feature_is_not_an_owner(self):
        # 归档标记当前有效（stamp 与状态文件一致）的功能不算归属方；归档后只剩 3 个进行中的功能，逐个通报
        arch = self.actual['31-restart-release-intent']
        data = studio.seq_state(self.f, arch)
        studio.meta_set(self.conn, f'archive:{self.f["id"]}/{arch}', studio.done_stamp(data))
        self.assertFalse(studio.seq_in_progress(self.conn, self.f, arch))
        verdict = self._verdict(REPLAY_5145_PATHS)
        self.assertNotIn(arch, verdict['owners'])
        self.assertEqual(set(verdict['owners']), self.active - {arch})
        self.assertLessEqual(len(verdict['owners']), studio.ATTRIBUTE_NOTIFY_MAX)

    def test_seq_in_progress_predicate(self):
        active = self.actual['31-restart-release-intent']
        done = self.actual['1-cysj-takeover']
        self.assertTrue(studio.seq_in_progress(self.conn, self.f, active))
        self.assertFalse(studio.seq_in_progress(self.conn, self.f, done))
        self.assertFalse(studio.seq_in_progress(self.conn, self.f, 'no-such-feature'))
        # 全部阶段跳过（已关闭）也不算进行中
        st = studio.seq_state(self.f, active)
        st['stages'][0]['status'] = '跳过'
        studio.save_state(self.f, active, st)
        self.assertFalse(studio.seq_in_progress(self.conn, self.f, active))

    def test_three_or_fewer_active_owners_each_get_one_notification(self):
        _commit(self.repo, 'src/two/a.py', 'a = 1\n', 'two commit')
        _, k1, _ = studio.pitch(self.conn, 'demo', 'pa', '甲', touches=['src/two/a.py'])
        _, k2, _ = studio.pitch(self.conn, 'demo', 'pb', '乙', touches=['src/two/a.py'])
        self.f = studio.film(self.conn, self.film['id'])
        self._write_check(['src/two/a.py'])
        ok, msg = self._finish()
        self.assertTrue(ok, msg)
        tells = self._tells()
        self.assertEqual(sorted(t['seq_key'] for t in tells), sorted([k1, k2]))   # 每人一张，不发汇总
        self.assertTrue(all('共' not in t['text'] for t in tells))


if __name__ == '__main__':
    unittest.main()
