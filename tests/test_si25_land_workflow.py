"""隔离仓库里的开工、合回和放行检查。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time
from unittest import mock

import test_done_land_guard as fixture

studio = fixture.studio


class WorkflowTest(fixture.DoneLandGuardBase):
    def test_parallel_pitch_reuses_one_feature_and_card(self):
        cur = self.conn.execute(
            'INSERT INTO cameras(role,film_id,name,state,updated) VALUES("producer","demo","子脑","idle",?)',
            (time.time(),))
        self.conn.commit()
        by = studio.camera(self.conn, cur.lastrowid)
        ready = threading.Barrier(2)

        def retry(slug):
            conn = studio.db()
            try:
                ready.wait(timeout=5)
                return studio.pitch(conn, 'demo', slug, '更新入口', by=by, plan='v1',
                                    request_ref='T-9', touches=['README.md'])[1]
            finally:
                conn.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.map(retry, ('first', 'second'))
        self.assertEqual(first, second)
        self.assertEqual(len(studio.sequences(self.conn, self.film)), 1)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT id FROM reports WHERE gate="kickoff"')), 1)
        _, changed, _ = studio.pitch(self.conn, 'demo', 'first', '更新入口', by=by, plan='v2',
                                      request_ref='T-9', touches=['README.md'])
        self.assertNotEqual(changed, first)
        _, scoped, _ = studio.pitch(self.conn, 'demo', 'first', '更新入口', by=by, plan='v1',
                                     request_ref='T-9', touches=['README.md', 'second.txt'])
        self.assertNotEqual(scoped, first)
        original = studio.one(self.conn, 'SELECT id FROM reports WHERE seq_key=? AND gate="kickoff"', first)
        plan = studio.seq_dir(self.film, first) / 'docs' / 'plan.md'
        plan.write_text('v1 amended')
        with self.assertRaises(studio.MashuError):
            studio.answer_report(self.conn, original['id'], None, '批准开工')
        self.assertIsNone(studio.active_crew(self.conn, 'demo', first))
        plan.write_text('v1')
        self.mark_done_raw(self.film, first)
        _, fresh, _ = studio.pitch(self.conn, 'demo', 'first', '更新入口', by=by, plan='v1',
                                    request_ref='T-9', touches=['README.md'])
        self.assertNotEqual(fresh, first)

    def test_wait_uses_active_windows_and_falls_back_without_evidence(self):
        from datetime import datetime, timedelta, timezone

        tz = timezone(timedelta(hours=8))
        night = datetime(2026, 12, 14, 2, tzinfo=tz).timestamp()
        start = night - 9 * 3600
        self.assertEqual(studio.user_wait_seconds([], start, night), 9 * 3600)
        self.assertEqual(studio.user_wait_seconds([start, start + 1800], start, night), 5400)
        card = studio.create_report(self.conn, 'gate', None, 'demo', None, '等待测试批准', gate='prod', holder='executive')
        self.conn.execute('DELETE FROM audit WHERE actor="executive"')
        self.conn.execute('UPDATE reports SET created_at=?,holder_since=? WHERE id=?', (start, start, card['id']))
        self.conn.commit()
        self.assertIsNone(studio.user_ask_nudge(self.conn, now=night))
        daytime = night + 7 * 3600
        self.assertIsNotNone(studio.user_ask_nudge(self.conn, now=daytime))
        self.assertIsNone(studio.user_ask_nudge(self.conn, now=daytime + 60))
        self.assertEqual(studio.report(self.conn, card['id'])['status'], 'open')

    def _protected(self):
        fixture._commit(self.repo, '.mashu/check.sh', 'test "$(cat candidate.txt)" = checked\n', 'fixture check')
        f, key, cam = studio.pitch(self.conn, 'demo', 'pinned', '按已验证提交合回', require_land_approval=True)
        studio.prepare_worktree(self.conn, cam)
        data = studio.seq_state(f, key)
        wt = Path(studio.feature_worktree(data)['path'])
        fixture._commit(wt, 'candidate.txt', 'checked\n', 'feature change')
        # 用项目已有检查入口执行实际脚本，检查输入来自隔离 worktree。
        return f, key, cam, wt, data

    def test_land_rejects_pending_untrusted_rejected_expired_and_changed(self):
        f, key, _, wt, data = self._protected()
        self.assertFalse(self.set_done(key)[0])
        card = studio.request_feature_land(self.conn, f, key, data)
        self.assertEqual(card['id'], studio.request_feature_land(self.conn, f, key, data)['id'])
        with self.assertRaises(studio.MashuError):
            studio.answer_report(self.conn, card['id'], None, '批准合回')
        self.assertFalse(studio.land_feature_worktree(f, key, data)[0])
        studio.answer_report(self.conn, card['id'], None, '驳回合回', trusted_land=True)
        self.assertFalse(studio.land_feature_worktree(f, key, data)[0])
        card = studio.request_feature_land(self.conn, f, key, data)
        studio.answer_report(self.conn, card['id'], None, '批准合回', trusted_land=True)
        self.conn.execute('UPDATE approvals SET expires_at=0 WHERE report_id=?', (card['id'],))
        self.conn.commit()
        self.assertFalse(studio.land_feature_worktree(f, key, data)[0])
        card = studio.request_feature_land(self.conn, f, key, data)
        studio.answer_report(self.conn, card['id'], None, '批准合回', trusted_land=True)
        fixture._commit(wt, 'after.txt', 'different\n', 'after approval')
        self.assertFalse(studio.land_feature_worktree(f, key, data)[0])
        self.assertFalse(self.on_main('candidate.txt'))

    def test_automatic_land_checks_target_baseline_and_uses_approved_head(self):
        f, key, _, wt, data = self._protected()
        card = studio.request_feature_land(self.conn, f, key, data)
        studio.answer_report(self.conn, card['id'], None, '批准合回', trusted_land=True)
        fixture._commit(self.repo, 'main.txt', 'advance\n', 'advance main')
        self.mark_done_raw(f, key)
        self.assertIsNone(studio.done_land_gate(self.conn, f, key, studio.seq_state(f, key), background=True)[0])
        studio.land_jobs_join()
        self.assertFalse(studio.done_land_gate(self.conn, f, key, studio.seq_state(f, key), background=True)[0])
        self.assertFalse(self.on_main('candidate.txt'))
        fixture._run(wt, 'git', 'merge', '--no-edit', 'main')
        data = studio.seq_state(f, key)
        card = studio.request_feature_land(self.conn, f, key, data)
        studio.answer_report(self.conn, card['id'], None, '批准合回', trusted_land=True)
        approved_head = studio.git_head(wt)
        ok, info = self.set_done(key)
        self.assertTrue(ok, info)
        self.assertEqual(studio.git_head(self.repo), approved_head)

    def test_waivers_keep_failure_and_recurrence_and_do_not_reapply(self):
        f, key, _, _ = self.feature('waiver', worktree=False)
        head = studio.git_head(self.repo)
        result = dict(path='tests/failure.md', out='FAIL: test_example (test_x.TestExample.test_example)')
        failure_id = studio.record_check_failure(self.conn, f, key, 1, result, head)
        check = dict(failure_id=failure_id)
        failure = studio._waiver_failure(self.conn, f, key, 1, check)
        studio._grant_check_waiver(self.conn, failure, '项目子脑', '已核对 fixture')
        self.assertTrue(studio._consume_check_waiver(self.conn, f, key, 1, check))
        self.assertFalse(studio._consume_check_waiver(self.conn, f, key, 1, check))
        other = studio.record_check_failure(self.conn, f, key, 1, result, head)
        self.assertFalse(studio._consume_check_waiver(self.conn, f, key, 1, dict(failure_id=other)))
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM events WHERE kind="check-failure-repeated"')['n'], 1)

    def test_scoped_commit_checks_worktree_overlap_and_redacts_audit(self):
        f, key, cam, _ = self.feature('alice', worktree=False)
        _, other, bob, _ = self.feature('bob', worktree=False)
        cam, bob = self.idle(cam), self.idle(bob)
        shared = self.repo / 'README.md'
        studio.edit_guard(self.conn, cam, f, shared)
        studio.edit_guard(self.conn, bob, f, shared)
        shared.write_text('parallel\n')
        fixture._run(self.repo, 'git', 'add', '--', 'README.md')
        unrelated = self.repo / 'other.txt'
        unrelated.write_text('independent\n')
        fixture._run(self.repo, 'git', 'add', '--', 'other.txt')
        self.assertIsNone(studio.parallel_commit_guard(self.conn, cam, f, 'git commit -m mine -- other.txt'))
        self.assertIsNotNone(studio.parallel_commit_guard(self.conn, cam, f, 'git commit -m private-token -- README.md'))
        with (
            mock.patch.object(studio, 'db', return_value=self.conn),
            mock.patch.object(studio, 'env_camera', return_value=cam),
            mock.patch.object(studio, 'deny') as denied,
        ):
            studio._pretool('Bash', dict(command='git commit -m private-token -- README.md', workdir=str(self.repo)))
        denied.assert_called_once()
        self.assertNotIn('private-token', studio.one(self.conn, 'SELECT detail FROM audit WHERE action="blocked-git"')['detail'])
        fixture._commit(self.repo, 'README.md', 'committed by second\n', f'[demo#{studio.seq_num(other)}] apply')
        shared.write_text('edit after baseline moved\n')
        self.assertIsNotNone(studio.parallel_commit_guard(self.conn, cam, f, 'git commit -m mine -- README.md'))

    def test_append_completion_reuses_original_pure_notice(self):
        f, key, cam, _ = self.feature('append', worktree=False)
        self.mark_done_raw(f, key)
        self.assertTrue(studio.notify_post_done_activity(self.conn, f, key, reason='补充 #42', actor='executive', cam=cam))
        self.assertFalse(studio.notify_post_done_activity(self.conn, f, key, reason='再看 #43', actor='executive', cam=cam))
        notices = studio.rows(self.conn, 'SELECT text FROM messages WHERE seq_key=? AND text LIKE "%接手人%"', key)
        self.assertEqual(len(notices), 1)
        for value in (cam['name'], '#42', '#43'):
            self.assertIn(value, notices[0]['text'])
        first = studio.create_report(self.conn, 'sequence-done', None, f['id'], key, '初次完成', holder='digest')
        second = studio.send_message(self.conn, cam, 'up', '追加完成', msg_type='done')['report']
        self.assertEqual(second['id'], first['id'])
        self.assertEqual(second['text'], '追加完成')
        task = studio.create_report(self.conn, 'ask', cam, f['id'], key, '普通问题', holder='executive')
        blocked = studio.create_report(self.conn, 'ask', cam, f['id'], key, '等待真人解锁', holder='executive', msg_type='blocked')
        self.assertNotEqual(task['id'], blocked['id'])
        self.assertFalse(studio.report_meta(blocked).get('merged_into'))
        self.assertTrue(studio.is_blocking_user_card(blocked))
