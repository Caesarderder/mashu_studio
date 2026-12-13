"""#68：用双设备提交图验证 release 门禁和调度器分叉提醒。"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_stable_runtime import _git, studio


def _commit(repo, subject, author='Test'):
    _git(repo, '-c', 'user.name=' + author, '-c', 'user.email=test@mashu.local',
         'commit', '-q', '--allow-empty', '-m', subject)
    return _git(repo, 'rev-parse', 'HEAD')


class TestReleaseOriginDivergence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='mashu-origin-test-')
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        cls.seed, cls.origin = root / 'local', root / 'origin.git'
        cls.seed.mkdir()
        _git(cls.seed, 'init', '-q', '-b', 'main')
        (cls.seed / 'mashu').mkdir()
        (cls.seed / 'mashu/studio.py').write_text("# MASHU_CONTENT, CODE.name == 'runtime'\n")
        (cls.seed / 'mashu/server.py').write_text('# release_runtime\n')
        _git(cls.seed, 'add', 'mashu')
        cls.base = _commit(cls.seed, '共同线上版本')
        peer = root / 'peer'
        _git(root, 'clone', '-q', str(cls.seed), str(peer))
        cls.local_sha = _commit(cls.seed, '本机待发布')
        cls.remote_subject = '另一台设备已发布'
        cls.remote_sha = _commit(peer, cls.remote_subject, author='mashuHome')
        _git(root, 'clone', '-q', '--bare', str(peer), str(cls.origin))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mashu-origin-case-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo, self.home = root / 'repo', root / 'home'
        _git(root, 'clone', '-q', str(self.seed), str(self.repo))
        _git(self.repo, 'remote', 'set-url', 'origin', str(self.origin))
        self.enterContext(mock.patch.multiple(studio, CONTENT=self.repo, HOME=self.home))
        self.conn = studio.db()
        self.addCleanup(self.conn.close)
        self.gate = self.enterContext(mock.patch.object(studio, 'release_gate', return_value=dict(
            ran=[], skipped=[], status_seconds=0.1, check_skipped=False)))
        self.runtime = studio.runtime_dir()
        studio._checkout_runtime(self.repo, self.runtime, self.base)
        studio.write_runtime_meta(dict(sha=self.base))

    def test_remote_commit_blocks_release_and_keeps_current_snapshot(self):
        with self.assertRaises(studio.MashuError) as raised:
            studio.release_runtime(self.conn, restart=False)
        exc = raised.exception
        self.assertEqual(exc.code, 'origin_diverged')
        self.assertEqual(exc.data['origin_sha'], self.remote_sha)
        self.assertEqual(exc.data['origin_ahead'], 1)
        self.assertEqual(exc.data['subjects'], [self.remote_subject])
        self.assertEqual(studio.read_runtime_meta()['sha'], self.base)
        self.assertEqual(_git(self.runtime, 'rev-parse', 'HEAD'), self.base)
        self.assertEqual(_git(self.repo, 'rev-parse', 'HEAD'), self.local_sha)
        self.gate.assert_not_called()

    def merge_origin(self):
        _git(self.repo, 'fetch', '-q', 'origin', 'main')
        _git(self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@mashu.local',
             'merge', '-q', '--no-edit', 'origin/main')
        return _git(self.repo, 'rev-parse', 'HEAD')

    def test_merged_commit_passes_but_explicit_old_target_is_still_blocked(self):
        merged = self.merge_origin()
        result = studio.release_runtime(self.conn, dry_run=True, restart=False)
        self.assertEqual(result['sha'], merged)
        self.assertTrue(result['check_passed'])
        self.assertTrue(any(self.remote_sha[:7] in check for check in result['checks_ran']))
        with self.assertRaises(studio.MashuError) as raised:
            studio.release_runtime(self.conn, sha=self.local_sha, dry_run=True, restart=False)
        self.assertEqual(raised.exception.code, 'origin_diverged')

    def test_unreachable_origin_only_warns_even_with_stale_tracking_ref(self):
        _git(self.repo, 'fetch', '-q', 'origin', 'main')
        _git(self.repo, 'remote', 'set-url', 'origin', str(self.repo / 'unreachable'))
        result = studio.release_runtime(self.conn, dry_run=True, restart=False)
        self.assertTrue(result['check_passed'])
        warning, = result['checks_skipped']
        record = studio.one(self.conn, "SELECT detail FROM audit WHERE action='release-origin-warning'")
        self.assertIn(warning, record['detail'])

    def test_fetch_timeout_only_warns(self):
        with mock.patch.object(studio.devpush, '_git', side_effect=subprocess.TimeoutExpired('git', 10)) as git:
            result = studio.release_runtime(self.conn, dry_run=True, restart=False)
        self.assertEqual(git.call_args.kwargs['timeout'], 10)
        self.assertTrue(result['check_passed'])
        self.assertEqual(len(result['checks_skipped']), 1)

    def test_same_and_rollback_skip_fetch(self):
        studio.write_runtime_meta(dict(sha=self.base, prev_sha=self.local_sha))
        with mock.patch.object(studio.devpush, 'fetch_origin_main') as fetch:
            same = studio.release_runtime(self.conn, same=True, restart=False)
            rollback = studio.release_runtime(self.conn, rollback=True, restart=False)
        fetch.assert_not_called()
        self.assertEqual(same['sha'], self.base)
        self.assertEqual(rollback['sha'], self.local_sha)
        self.assertEqual(_git(self.runtime, 'rev-parse', 'HEAD'), self.local_sha)

    def test_daily_check_fetches_once_and_notifies_once_per_origin_commit(self):
        self.conn.execute("INSERT INTO films(id, title, path) VALUES('mashu', '麻薯', ?)", (str(self.repo),))
        self.conn.commit()
        start = 100000
        with mock.patch.object(studio.devpush, 'fetch_origin_main', wraps=studio.devpush.fetch_origin_main) as fetch:
            studio.origin_divergence_tick(self.conn, now=start).join()
            self.assertIsNone(studio.origin_divergence_tick(self.conn, now=start + 86399))
            fetch.assert_called_once_with(self.repo)
            studio.origin_divergence_tick(self.conn, now=start + 86400).join()
            self.assertEqual(fetch.call_count, 2)
            self.merge_origin()
            studio.origin_divergence_tick(self.conn, now=start + 2 * 86400).join()
            self.assertEqual(fetch.call_count, 3)
        self.assertEqual(studio.meta_get(self.conn, f'origin-divergence:notified:{self.remote_sha}'), '1')
        msg, = studio.rows(self.conn, "SELECT target, text FROM messages WHERE kind='memo'")
        self.assertEqual(msg['target'], 'producer:mashu')
        self.assertIn('mashuHome', msg['text'])
        self.assertIn(self.remote_subject, msg['text'])

    def test_daily_check_does_not_notify_when_main_only_leads(self):
        self.merge_origin()
        self.conn.execute("INSERT INTO films(id, title, path) VALUES('mashu', '麻薯', ?)", (str(self.repo),))
        self.conn.commit()
        studio.origin_divergence_tick(self.conn).join()
        self.assertEqual(studio.rows(self.conn, "SELECT id FROM messages WHERE kind='memo'"), [])
