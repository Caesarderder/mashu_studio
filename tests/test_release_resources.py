"""#77 回归：进程间共享、尝试隔离以及批处理排队。"""
from pathlib import Path
import os
import select
import socket
import subprocess
import sys
import tempfile
import unittest

MODULES = Path(__file__).resolve().parent.parent / 'mashu'
sys.path.insert(0, str(MODULES))
import check_result
import heavy_tasks
import release_progress


class TestFullSuiteSharing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='m77-', dir='/tmp')
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.repo = cls.root / 'checkout'
        cls.repo.mkdir()
        (cls.repo / 'tests').mkdir()
        (cls.repo / '.gitignore').write_text('__pycache__/\n')
        (cls.repo / 'tests' / 'test_stub.py').write_text('# fixture\n')
        for args in (['init', '-q'], ['add', '.gitignore', 'tests'],
                     ['-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture']):
            subprocess.run(['git', '-C', str(cls.repo), *args], check=True, capture_output=True)

    def test_overlapping_callers_share_failure_and_next_call_runs_again(self):
        with socket.socket(socket.AF_UNIX) as server:
            path = str(self.root / 'sync')
            server.bind(path)
            server.listen()
            server.settimeout(12)
            pid_env = {'PATH': os.defpath, 'HOME': str(self.root), 'PYTHONDONTWRITEBYTECODE': '1',
                       'MASHU_CHECK_LOCK': str(self.root / 'check.lock'), 'SYNC': path}
            worker = '''
import os, socket, sys
sys.path.insert(0, sys.argv[1])
import testlock
def run(*args, say, **kwargs):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(os.environ['SYNC'])
        conn.recv(1)
    say('failure-detail')
    return 1
testlock.suite = run
sys.exit(testlock.run_suite())
'''

            def spawn():
                proc = subprocess.Popen([sys.executable, '-B', '-c', worker, str(MODULES)], cwd=self.repo,
                                        env=pid_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.addCleanup(proc.stdout.close)
                self.addCleanup(proc.wait, 5)
                self.addCleanup(proc.kill)
                return proc

            first = spawn()
            with server.accept()[0] as gate:
                second = spawn()
                self.assertTrue(select.select([second.stdout], [], [], 12)[0])
                second.stdout.readline()
                gate.send(b'1')
            self.assertIn('failure-detail', first.communicate(timeout=12)[0])
            self.assertIn('failure-detail', second.communicate(timeout=12)[0])
            self.assertEqual((first.returncode, second.returncode), (1, 1))
            third = spawn()
            with server.accept()[0] as gate:
                gate.send(b'1')
            self.assertEqual(third.wait(12), 1)

    def test_abandoned_attempt_can_be_replaced(self):
        fingerprint = dict(key='abandoned', sha='a' * 40)
        with check_result.Group(self.root / 'lease', fingerprint) as first:
            self.assertTrue(first.claim())
            with check_result.Group(self.root / 'lease', fingerprint) as follower:
                self.assertFalse(follower.claim())
                first.lease.close()
                self.assertIsNone(follower.result(lambda: None))
        with check_result.Group(self.root / 'lease', fingerprint) as retry:
            self.assertTrue(retry.claim())
            self.assertNotEqual(first.path, retry.path)

    def test_identity_changes_with_mode_environment_and_tree_dirtiness(self):
        script = ('import sys; sys.path.insert(0,sys.argv[1]); import check_result; '
                  'print(check_result.identity("tests", sys.argv[2] == "serial"))')
        env = {'PATH': os.defpath, 'HOME': str(self.root)}

        def fingerprint(mode, **overrides):
            return subprocess.check_output([sys.executable, '-B', '-c', script, str(MODULES), mode],
                                           cwd=self.repo, env=dict(env, **overrides), text=True).strip()

        parallel = fingerprint('parallel')
        self.assertNotEqual(parallel, 'None')
        self.assertNotEqual(parallel, fingerprint('serial'))
        self.assertNotEqual(parallel, fingerprint('parallel', TZ='UTC'))
        cache = self.repo / 'tests' / '__pycache__'
        cache.mkdir()
        (cache / 'test_stub.cpython-313.pyc').touch()
        self.addCleanup((cache / 'test_stub.cpython-313.pyc').unlink)
        self.assertEqual(fingerprint('parallel'), parallel)
        dirty = self.repo / 'tests' / 'private_fixture.py'
        dirty.touch()
        try:
            self.assertEqual(fingerprint('parallel'), 'None')
        finally:
            dirty.unlink()


class TestReleaseProgress(unittest.TestCase):
    def test_late_device_receipt_stays_on_its_attempt_and_gateway_is_independent(self):
        with tempfile.TemporaryDirectory() as home:
            old, new = 'a' * 40, 'b' * 40
            first = release_progress.begin(home, '/work', old, ['mashu/#10'], True, clock=lambda: 1)
            second = release_progress.begin(home, '/work', new, ['mashu/#10', 'mashu/#20'], True, clock=lambda: 2)
            self.assertTrue(release_progress.receipt(home, old, 'device', 'completed', attempt=first))
            self.assertFalse(release_progress.receipt(home, old, 'device', 'failed', attempt=second))
            release_progress.receipt(home, new, 'device', 'completed', attempt=second, seconds=1.2)
            release_progress.receipt(home, new, 'push', 'failed', attempt=second, reason='主线分叉')
            rows = release_progress.latest(home)
            self.assertEqual([row['sha'] for row in rows], [new, new])
            stages = rows[0]['events']
            self.assertEqual(stages['device']['seconds'], 1.2)
            self.assertEqual(stages['gateway']['status'], 'unverified')
            self.assertEqual(stages['push']['status'], 'failed')

    def test_heavy_slot_prefers_release_until_batch_ages_and_cleans_up_after_failure(self):
        waiting = {'media': dict(kind='verify', urgent=False, queued_at=0, state='queued'),
                   'release': dict(kind='release', urgent=False, queued_at=1, state='queued')}
        self.assertEqual(heavy_tasks._next(waiting, 119), 'release')
        self.assertEqual(heavy_tasks._next(waiting, 120), 'media')
        with tempfile.TemporaryDirectory() as home:
            with self.assertRaises(ValueError), heavy_tasks.slot(home, 'verify', '#77'):
                self.assertEqual(heavy_tasks.snapshot(home)[0]['state'], 'running')
                raise ValueError('fixture')
            self.assertEqual(heavy_tasks.snapshot(home), [])
