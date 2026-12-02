"""测试：自迭代 12-02 调度器修补（#114 #115 #119 #122 #127）。

- #114：完成通报满 2 小时无未结请求、无活动会话后自动结案；有未结请求或活动会话时不结；自迭代挂久信号 SQL 只统计请示与申请审批
- #115：阻塞且原因含「暂停 / 并入 / 不做 / 停止」、空闲满 24 小时、无活动会话的功能自动归档，频道留下原因；超预算卡不给「归档」
- #119：受保护分支推送按批复范围核对：裸 push 超出批复被拒，`<sha>:<分支>` 放行，待推送清单标出非本功能提交
- #122：状态接口计时：冷启动第一次不计入；运行中超过阈值记 slow-state/warn；连续 2 次通知主脑，同一版本每小时最多一次
- #127：发布检查失败时，每个失败用例的名字与断言全文都完整列出（不截断）
"""

import re
import shutil
import sqlite3
import subprocess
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


class SelfIter1202Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t1202-')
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
        studio.CONFIG_OVERRIDES.update(
            notify=False, default_session_budget=80_000_000, default_feature_budget=0,
            hotspot_lease_minutes=15, strict_checks=False,
        )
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

    def new_feature(self, slug='feat-a', brief='测试功能'):
        f, key, cam = studio.pitch(self.conn, 'demo', slug, brief)
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (cam['id'],))
        self.conn.commit()
        return studio.film(self.conn, f['id']), key, cam

    def mark_done(self, f, key):
        data = studio.seq_state(f, key) or {}
        for st in data.get('stages') or []:
            st['status'] = '已完成'
        if not data.get('stages'):
            data['stages'] = [dict(id=1, title='做', status='已完成', updated_at=studio.now_iso(), note='')]
        studio.save_state(f, key, data)
        return studio.seq_state(f, key)


class TestCompletionNoticeAutoClose(SelfIter1202Base):
    """#114：完成通报自动结案。"""

    def _done_notice(self, f, key):
        return studio.create_report(self.conn, 'sequence-done', None, f['id'], key, '功能已全部完成')

    def test_ac1_closes_after_two_hours_quiet(self):
        f, key, _ = self.new_feature()
        self.mark_done(f, key)
        r = self._done_notice(f, key)
        created = r['created_at']
        self.assertEqual(studio.auto_close_done_notices(self.conn, now=created + 3600), [])
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')
        closed = studio.auto_close_done_notices(self.conn, now=created + 2 * 3600 + 1)
        self.assertEqual(closed, [r['id']])
        row = studio.report(self.conn, r['id'])
        self.assertEqual(row['status'], 'closed')
        self.assertEqual(row['answered_by'], '调度器')
        self.assertEqual(row['answer'], '完成通报已知会')

    def test_open_request_blocks_auto_close(self):
        f, key, _ = self.new_feature('feat-req')
        self.mark_done(f, key)
        r = self._done_notice(f, key)
        studio.create_report(self.conn, 'ask', None, f['id'], key, '要不要导出？', options=['A', 'B'],
                             holder='executive', msg_type='ask')
        self.assertEqual(studio.auto_close_done_notices(self.conn, now=r['created_at'] + 3 * 3600), [])
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')

    def test_active_session_blocks_auto_close(self):
        f, key, cam = self.new_feature('feat-live')
        self.mark_done(f, key)
        r = self._done_notice(f, key)
        self.conn.execute('UPDATE cameras SET state="running", pane=?, last_active=? WHERE id=?',
                          ('%99', r['created_at'], cam['id']))
        self.conn.commit()
        self.assertEqual(studio.auto_close_done_notices(self.conn, now=r['created_at'] + 3 * 3600), [])
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')

    def test_self_iterate_signals_count_only_asks_and_approvals(self):
        from selfiter import migrate_known_items, ensure_tables
        ensure_tables(self.conn)
        sig = ("{\"kind\": \"sql\", \"query\": \"SELECT created_at FROM reports WHERE holder='executive' AND "
               "(answered_by='executive' OR status='open') AND COALESCE(closed_at, 1)-created_at>6*3600\", \"expect\": \"下降\"}")
        self.conn.execute('INSERT INTO self_iterate_items(id, title, signal, status) VALUES (29, "x", ?, "采纳")', (sig,))
        self.conn.execute('INSERT INTO self_iterate_items(id, title, signal, status) VALUES (57, "代批", ?, "采纳")',
                          ('msg:代批|不再出现',))
        self.conn.commit()
        migrate_known_items(self.conn)
        new29 = studio.one(self.conn, 'SELECT signal FROM self_iterate_items WHERE id=29')['signal']
        self.assertIn("kind IN ('ask','gate','confirm')", new29)
        new57 = studio.one(self.conn, 'SELECT signal FROM self_iterate_items WHERE id=57')['signal']
        self.assertIn('card-human-autostop/info', new57)


class TestPausedArchive(SelfIter1202Base):
    """#115：阻塞且原因含「暂停 / 并入 / 不做 / 停止」的功能，空闲 24 小时自动归档并留原因。"""

    def test_ac2_paused_blocked_feature_archives_after_24h(self):
        f, key, _ = self.new_feature('feat-pause')
        data = studio.seq_state(f, key)
        data['blocker'] = '暂停：等开工指令'
        studio.save_state(f, key, data)
        data = studio.seq_state(f, key)
        now = time.time()
        self.assertFalse(studio.auto_archive_eligible(self.conn, f, key, data, now=now + 3600))
        self.assertTrue(studio.auto_archive_eligible(self.conn, f, key, data, now=now + 25 * 3600))

    def test_plain_blocker_not_auto_archived(self):
        f, key, _ = self.new_feature('feat-wait')
        data = studio.seq_state(f, key)
        data['blocker'] = '等用户确认方案'
        studio.save_state(f, key, data)
        data = studio.seq_state(f, key)
        self.assertFalse(studio.auto_archive_eligible(self.conn, f, key, data, now=time.time() + 25 * 3600))

    def test_active_session_blocks_paused_archive(self):
        f, key, cam = self.new_feature('feat-busy')
        data = studio.seq_state(f, key)
        data['blocker'] = '并入 #5，不做了'
        studio.save_state(f, key, data)
        self.conn.execute('UPDATE cameras SET state="running", pane=? WHERE id=?', ('%98', cam['id']))
        self.conn.commit()
        data = studio.seq_state(f, key)
        self.assertFalse(studio.auto_archive_eligible(self.conn, f, key, data, now=time.time() + 25 * 3600))

    def test_tick_archives_and_leaves_reason_in_channel(self):
        f, key, _ = self.new_feature('feat-tick')
        data = studio.seq_state(f, key)
        data['blocker'] = '停止：客户取消'
        studio.save_state(f, key, data)
        with mock.patch.object(studio.time, 'time', return_value=time.time() + 25 * 3600):
            studio.auto_archive_tick(self.conn, now=time.time() + 25 * 3600)
        self.assertTrue(studio.seq_flag(self.conn, f, key, 'archive', studio.seq_state(f, key)))
        msg = studio.one(self.conn, 'SELECT text FROM messages WHERE channel=? AND text LIKE "%自动归档%" ORDER BY id DESC LIMIT 1',
                         f'{f["id"]}/{key}')
        self.assertIsNotNone(msg)
        self.assertIn('停止：客户取消', msg['text'])


class TestBudgetHoldCardArchiveOption(SelfIter1202Base):
    """#115：超预算挂起卡在功能已完成或已并入时不再给「归档」选项。"""

    def _over_budget_card(self, slug, blocker=None, done=False):
        f, key, cam = self.new_feature(slug)
        data = studio.seq_state(f, key)
        data['budget'] = {'total': 1000}
        if blocker:
            data['blocker'] = blocker
        if done:
            for st in data.get('stages') or []:
                st['status'] = '已完成'
            data['stages'] = data.get('stages') or [dict(id=1, title='做', status='已完成', updated_at=studio.now_iso(), note='')]
        studio.save_state(f, key, data)
        self.conn.execute('UPDATE cameras SET tokens_in=5000, state="ended" WHERE id=?', (cam['id'],))
        self.conn.commit()
        f = studio.film(self.conn, f['id'])
        c = studio.camera(self.conn, cam['id'])
        with mock.patch.object(studio, 'wrote_handoff', return_value=True), \
                mock.patch.object(studio, 'end_camera'), mock.patch.object(studio, 'notice'):
            held = studio.budget_hold_on_handoff(self.conn, c, f)
        self.assertTrue(held)
        card = studio.one(self.conn, 'SELECT text FROM reports WHERE dedupe_key LIKE "budget-hold:%" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(card)
        return card['text']

    def test_open_feature_keeps_archive_option(self):
        text = self._over_budget_card('feat-over-open')
        self.assertIn('不做了就 `mashu stop` / 归档', text)

    def test_done_feature_drops_archive_option(self):
        text = self._over_budget_card('feat-over-done', done=True)
        self.assertNotIn('归档', text)
        self.assertIn('--confirm-over', text)

    def test_merged_feature_drops_archive_option(self):
        text = self._over_budget_card('feat-over-merged', blocker='并入 #5')
        self.assertNotIn('归档', text)


class TestPushScope(SelfIter1202Base):
    """#119：受保护分支推送按批复范围核对。"""

    def setUp(self):
        super().setUp()
        self.origin = self.base / 'origin.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(self.origin)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'remote', 'add', 'origin', str(self.origin)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'push', '-q', 'origin', 'HEAD:main'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'branch', '-q', '-u', 'origin/main'], check=False)
        self.f, self.key, _ = self.new_feature('feat-push')
        self.tag = studio.feature_tag(self.f, self.key)

    def _head(self):
        return subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'], capture_output=True,
                              text=True, check=True).stdout.strip()

    def test_ac4_bare_push_beyond_approval_is_refused_and_sha_push_allowed(self):
        approved = self._head()
        _commit(self.repo, 'a.py', 'a = 1\n', f'{self.tag} 批复内的提交')
        approved_sha = approved
        _commit(self.repo, 'b.py', 'b = 1\n', 'someone else commit')   # 批复以外、不属于本功能
        head = self._head()
        bare = studio.push_scope_verdict(self.f, approved_sha, 'git push origin main', str(self.repo))
        self.assertIn('裸 git push', bare)
        self.assertIn(f'git push origin {approved_sha[:8]}:main', bare)
        self.assertIn('someone else commit', bare)
        self.assertEqual(studio.push_scope_verdict(self.f, approved_sha, f'git push origin {approved_sha[:8]}:main',
                                                   str(self.repo)), '')
        self.assertEqual(studio.push_scope_verdict(self.f, head, 'git push origin HEAD:main', str(self.repo)), '')
        self.assertEqual(studio.push_scope_verdict(self.f, approved_sha, 'git push', str(self.repo)) != '', True)

    def test_approval_card_lists_commits_and_marks_foreign(self):
        approved = self._head()
        _commit(self.repo, 'c.py', 'c = 1\n', f'{self.tag} 本功能提交')
        _commit(self.repo, 'd.py', 'd = 1\n', '别人的提交')
        lines = studio.push_range_lines(self.f, self.key, str(self.repo))
        self.assertEqual(len(lines), 2)
        self.assertTrue(any(self.tag in ln and '不属于' not in ln for ln in lines))
        self.assertTrue(any('别人的提交' in ln and '不属于申请人功能' in ln for ln in lines))
        self.assertTrue(all(ln.startswith('- ') for ln in lines))
        self.assertNotEqual(approved, self._head())

    def test_pushing_the_approved_head_is_allowed(self):
        head = self._head()
        self.assertEqual(studio.push_scope_verdict(self.f, head, 'git push', str(self.repo)), '')


class TestStateTiming(SelfIter1202Base):
    """#122：状态接口计时。"""

    def setUp(self):
        super().setUp()
        studio._SLOW_STATE.update(run=0)
        studio._SLOW_STATE.pop('warm', None)
        self.addCleanup(studio._SLOW_STATE.pop, 'warm', None)
        self.addCleanup(studio._SLOW_STATE.update, run=0)

    def _slow_fn(self, secs):
        def fn(conn):
            time.sleep(secs)
            return {'films': []}
        return fn

    def _count(self, sql):
        return studio.one(self.conn, sql)['n']

    def test_ac6_cold_first_call_excluded_and_warm_slow_logged_and_notified_once(self):
        with mock.patch.object(studio, 'SLOW_STATE_SECONDS', 0.05), \
                mock.patch.object(studio, 'runtime_info', return_value={'sha': 'abc1234'}):
            studio._SLOW_STATE.pop('warm', None)
            studio._SLOW_STATE['run'] = 0
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM events WHERE kind="slow-state" AND level="warn"'), 0)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE channel="assistant" AND text LIKE "%状态接口变慢%"'), 0)
            for _ in range(2):
                studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM events WHERE kind="slow-state" AND level="warn"'), 2)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE channel="assistant" AND text LIKE "%状态接口变慢%"'), 1)
            # 同一版本一小时内不再重复通知
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
            self.assertEqual(self._count('SELECT COUNT(*) n FROM messages WHERE channel="assistant" AND text LIKE "%状态接口变慢%"'), 1)

    def test_warn_event_carries_value_sha_and_feature_count(self):
        with mock.patch.object(studio, 'SLOW_STATE_SECONDS', 0.05), \
                mock.patch.object(studio, 'runtime_info', return_value={'sha': 'feedbee'}):
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.0), conn_factory=studio.db)
            studio.timed_status_data(self.conn, 'api', fn=self._slow_fn(0.2), conn_factory=studio.db)
        ev = studio.one(self.conn, 'SELECT value, detail FROM events WHERE kind="slow-state" AND level="warn" ORDER BY id DESC LIMIT 1')
        self.assertIsNotNone(ev)
        self.assertGreater(float(ev['value']), 0.05)
        self.assertIn('feedbee', ev['detail'])
        self.assertIn('features', ev['detail'])


class TestReleaseFailureDetail(unittest.TestCase):
    """#127：发布检查失败输出完整列出每个失败用例的名字和断言。"""

    SAMPLE = (
        '======================================================================\n'
        'FAIL: test_prompts_size (tests.test_parallel_worktree_collab.TestPromptsAndDocsAC1.test_prompts_size)\n'
        '----------------------------------------------------------------------\n'
        'Traceback (most recent call last):\n'
        '  File "tests/test_parallel_worktree_collab.py", line 132, in test_prompts_size\n'
        '    self.assertLessEqual(total, 6920, f"四份核心提示词总字数 {total} 超限 6920")\n'
        'AssertionError: 6951 not less than or equal to 6920 : 四份核心提示词总字数 6951 超限 6920\n'
        '\n'
        '======================================================================\n'
        'FAIL: test_other_thing (tests.test_b.Y.test_other_thing)\n'
        '----------------------------------------------------------------------\n'
        'Traceback (most recent call last):\n'
        '  File "tests/test_b.py", line 9, in test_other_thing\n'
        '    self.assertEqual(a, b)\n'
        "AssertionError: 'foo' != 'bar' 这里是一段很长很长的断言说明，用来确认发布失败详情不会被截断到二百个字符以内，"\
        "包括中文和英文混排的 expected/actual 对比结果：'foo' != 'bar'，并且还有第二行说明\n"
        '\n'
        '----------------------------------------------------------------------\n'
        'Ran 2 tests in 0.1s\n'
        '\n'
        'FAILED (failures=2)\n'
    )

    def test_ac8_both_failing_cases_with_full_assertions(self):
        fails = studio.release_failures(self.SAMPLE)
        self.assertEqual(len(fails), 2)
        self.assertIn('test_prompts_size', fails[0])
        self.assertIn('四份核心提示词总字数 6951 超限 6920', fails[0])
        self.assertIn('test_other_thing', fails[1])
        self.assertIn('并且还有第二行说明', fails[1])     # 长断言不截断
        self.assertNotIn('Ran 2 tests', ' '.join(fails))

    def test_detail_text_lists_both_names_and_messages(self):
        text, fails, _log, _tail = studio.release_fail_detail('a' * 40, self.SAMPLE, '发布前检查未通过（aaaaaaa）')
        self.assertIn('test_prompts_size', text)
        self.assertIn('超限 6920', text)
        self.assertIn('test_other_thing', text)
        self.assertIn('并且还有第二行说明', text)
        self.assertEqual(len(fails), 2)

    def test_check_sh_prints_every_failed_block_untruncated(self):
        src = (ROOT / '.mashu' / 'check.sh').read_text()
        m = re.search(r'def fail_blocks\(out\):.*?(?=\n\nif failed:)', src, flags=re.S)
        self.assertIsNotNone(m, 'check.sh 里找不到 fail_blocks')
        ns = {'re': re}
        exec(m.group(0), ns)
        big = self.SAMPLE + ('\nx' * 0)
        blocks = ns['fail_blocks'](big)
        self.assertEqual(len(blocks), 2)
        joined = '\n'.join(blocks)
        self.assertIn('四份核心提示词总字数 6951 超限 6920', joined)
        self.assertIn('并且还有第二行说明', joined)
        self.assertNotIn('Ran 2 tests', joined)


if __name__ == '__main__':
    unittest.main()
