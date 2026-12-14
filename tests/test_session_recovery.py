"""Windows, safety exclusions and persistent CLI upgrade deduplication."""
from contextlib import closing
import json
import os
from unittest.mock import patch

from test_studio import Base, studio


class SessionRecoveryTests(Base):
    def test_seven_exits_one_notice_and_two_recoveries_at_a_time(self):
        self.addCleanup(self.conn.close)
        f, _ = studio.greenlight(self.conn, self.make_repo('health'), 'health')
        now = 2000
        cams = [studio.pitch(self.conn, f['id'], f'job-{i}', 'fixture')[2] for i in range(8)]
        studio.ensure_tmux()
        for c in cams:
            pane = studio.tmux('new-window', '-d', '-P', '-F', '#{pane_id}', '-t', studio.session_name(), 'sh')
            self.conn.execute('UPDATE cameras SET pane=?,state="running",started_at=?,last_active=?,last_stop=? WHERE id=?',
                              (pane, now - 240, now - 20, now - 60, c['id']))
            studio.tmux('kill-pane', '-t', pane)
        self.conn.commit()
        self.assertTrue(all(studio.camera(self.conn, c['id'])['pane'] not in studio.alive_panes() for c in cams))
        for c in cams:
            lost = studio.camera(self.conn, c['id'])
            studio.recovery.record_exit(self.conn, lost, 137 if c != cams[-1] else 1, now=now)
            studio.end_camera(self.conn, c['id'], 'exited')
        groups = studio.rows(self.conn, 'SELECT reason,tmux_state FROM recovery_groups ORDER BY id')
        self.assertEqual([g['reason'] for g in groups], ['process_exit_137', 'process_exit_1'])
        self.assertEqual({g['tmux_state'] for g in groups}, {'gone_with_exit_code'})
        studio.recovery.tick(self.conn, now=now + 19)
        self.assertEqual(len(self.starting()), 0)
        studio.recovery.tick(self.conn, now=now + 20)
        self.assertEqual(len(self.starting()), 2)
        studio.recovery.tick(self.conn, now=now + 21)
        self.assertEqual(len(self.starting()), 2)
        logged = [json.loads(r['detail']) for r in studio.rows(
            self.conn, 'SELECT detail FROM events WHERE kind="session-recovery-group" ORDER BY id')]
        self.assertEqual([sum(r['counts'].values()) for r in logged], [7, 1])
        self.assertEqual(len(studio.rows(self.conn, 'SELECT id FROM messages WHERE channel="assistant" AND kind="reply"')), 2)

        for t in range(3):
            starting = self.starting()
            self.conn.executemany('UPDATE cameras SET state="running",started_at=?,last_stop=? WHERE id=?',
                                  [(now + 22 + t, now + 23 + t, j['successor']) for j in starting])
            self.conn.commit()
            studio.recovery.tick(self.conn, now=now + 24 + t)
            self.assertEqual(len(self.starting()), 2)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM recovery_jobs WHERE status="recovered"')), 6)

    def starting(self):
        return studio.rows(self.conn, 'SELECT * FROM recovery_jobs WHERE status="starting"')

    def test_recovery_respects_blockers_approval_and_expired_login(self):
        self.addCleanup(self.conn.close)
        f, _ = studio.greenlight(self.conn, self.make_repo('guard'), 'guard')
        for case in ('paused', 'approval', 'completed', 'handoff', 'login', 'manual'):
            _, key, c = studio.pitch(self.conn, f['id'], case, 'fixture')
            data = studio.seq_state(f, key)
            self.conn.execute('UPDATE cameras SET state="running",started_at=100,last_stop=120,last_active=130 WHERE id=?', (c['id'],))
            if case == 'paused':
                data['blocker'] = '暂停'
            if case == 'completed':
                for stage in data['stages']:
                    stage['status'] = '已完成'
            studio.save_state(f, key, data)
            if case == 'approval':
                self.conn.execute('INSERT INTO reports(kind,film_id,seq_key,status,gate,source_camera) VALUES(?,?,?,?,?,?)',
                                  ('gate', f['id'], key, 'open', 'prod', c['id']))
            if case == 'handoff':
                self.conn.execute('UPDATE cameras SET wrap_reason="交接" WHERE id=?', (c['id'],))
            if case == 'login':
                self.conn.execute('UPDATE cameras SET health="apierr",health_note="登录已过期" WHERE id=?', (c['id'],))
            self.conn.commit()
            if case != 'manual':
                self.assertFalse(studio.recovery.eligible(self.conn, studio.camera(self.conn, c['id'])), case)
                studio.recovery.record_exit(self.conn, studio.camera(self.conn, c['id']), 137, now=1000)
            studio.end_camera(self.conn, c['id'], 'cut' if case == 'manual' else 'exited')
        studio.recovery.tick(self.conn, now=1020)
        self.assertEqual(len(self.starting()), 0)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT id FROM reports WHERE status="open" AND gate="prod"')), 1)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM approvals')), 0)

    def test_rapid_retry_uses_backoff_and_stops_at_limit(self):
        self.addCleanup(self.conn.close)
        f, _ = studio.greenlight(self.conn, self.make_repo('retry'), 'retry')
        _, _, c = studio.pitch(self.conn, f['id'], 'job', 'fixture')
        self.conn.execute('UPDATE cameras SET state="running",started_at=100,last_stop=120,last_active=130 WHERE id=?', (c['id'],))
        studio.recovery.record_exit(self.conn, studio.camera(self.conn, c['id']), 137, now=1000)
        studio.end_camera(self.conn, c['id'], 'exited')
        now = 1020
        for attempts in range(1, 4):
            with patch.object(studio, 'crash_looping', return_value=0):
                studio.recovery.tick(self.conn, now=now)
            job, = self.starting()
            self.assertEqual(job['attempts'], attempts)
            cid = job['successor']
            self.conn.execute('UPDATE cameras SET state="running",started_at=?,last_active=?,last_stop=0 WHERE id=?',
                              (now, now + 1, cid))
            studio.recovery.record_exit(self.conn, studio.camera(self.conn, cid), 137, now=now + 2)
            studio.end_camera(self.conn, cid, 'exited')
            now += 2
            if attempts < 3:
                studio.recovery.tick(self.conn, now=now + 20)
                self.assertEqual(self.starting(), [])
                now += 20 * 2 ** attempts
        self.assertEqual(studio.one(self.conn, 'SELECT status,attempts FROM recovery_jobs'),
                         {'status': 'exhausted', 'attempts': 3})
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM recovery_groups')), 1)

    def test_platform_notice_dedupes_after_db_reopen_and_records_recovery(self):
        self.addCleanup(self.conn.close)
        cli = self.tmp / 'fake-managed'
        cli.write_text('#!/bin/sh\necho "codex-cli 0.199.0"\n')
        cli.chmod(0o755)
        studio.CONFIG_OVERRIDES.update(codex=str(cli), opencode=str(self.tmp / 'missing'))
        base_env = dict(os.environ)
        base_env.pop('MASHU_NO_BG_REFRESH', None)
        with patch.dict(os.environ, base_env, clear=True), patch.object(studio, '_PLAT_CACHE', {}), patch.object(studio, '_PLATFORM_UPGRADE_TICK', [0]):
            def prime(now, ver):
                studio._PLAT_CACHE[('ver', str(cli))] = (now, ver)
                studio._PLAT_CACHE[('ver', str(self.tmp / 'missing'))] = (now, None)

            prime(100, studio._cli_version_probe(str(cli)))
            self.assertFalse(studio.platform_status('codex')['ok'])
            studio.platform_upgrade_tick(self.conn, now=100)
            with closing(studio.db()) as reopened, patch.object(studio, '_PLATFORM_UPGRADE_TICK', [0]):
                studio.platform_upgrade_tick(reopened, now=130)
                prime(160, None)
                studio.platform_upgrade_tick(reopened, now=160)
                prime(190, '0.172.1')
                studio.platform_upgrade_tick(reopened, now=190)
                prime(220, '0.199.0')
                studio.platform_upgrade_tick(reopened, now=220)
            kinds = [r['kind'] for r in studio.rows(self.conn, 'SELECT kind FROM events WHERE kind LIKE "platform-upgrade-%"')]
            self.assertCountEqual(kinds, ['platform-upgrade-blocked', 'platform-upgrade-recovered'])
            self.assertEqual(len(studio.rows(self.conn, 'SELECT id FROM messages WHERE channel="assistant" AND kind="reply"')), 1)
            self.assertFalse(studio.cfg('platform_versions'))
