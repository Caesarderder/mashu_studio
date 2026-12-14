"""验证 .mashu/check.sh 的并发上限、全机排队锁与 nice 10 降优先级。"""
import fcntl
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECK_SH = ROOT / '.mashu' / 'check.sh'


class TestCheckSh(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='mashu-checksh-test-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / '.mashu').mkdir()
        (self.tmp / 'tests').mkdir()
        shutil.copy2(CHECK_SH, self.tmp / '.mashu' / 'check.sh')
        (self.tmp / 'mashu').mkdir()
        shutil.copy2(ROOT / 'mashu' / 'testlock.py', self.tmp / 'mashu' / 'testlock.py')     # check.sh 的锁在这里（#53）
        shutil.copy2(ROOT / 'mashu' / 'check_result.py', self.tmp / 'mashu' / 'check_result.py')
        self.lock = self.tmp / 'check.lock'

    def _env(self, **extra):
        env = dict(os.environ)
        env.pop('MASHU_CHECK_LOCKED', None)
        env.pop('MASHU_TEST_SERIAL', None)
        env.pop('MASHU_TEST_JOBS', None)
        env.update(
            MASHU_CHECK_LOCK=str(self.lock),
            MASHU_STATE_PROBE='skip',
            MASHU_DOCS_MANAGED='1',
        )
        env.update(extra)
        return env

    def test_concurrency_cap_and_nice_priority(self):
        """MASHU_TEST_JOBS=2 限制最大并发 ≤ 2，且测试子进程 nice >= 10。"""
        marker_dir = self.tmp / 'active'
        marker_dir.mkdir()
        log_file = self.tmp / 'obs.log'
        tpl = (
            "import os, time, unittest\n"
            "from pathlib import Path\n"
            "class T(unittest.TestCase):\n"
            "    def test_run(self):\n"
            "        d = Path({d!r})\n"
            "        f = d / f'{{os.getpid()}}-{i}'\n"
            "        f.write_text('1')\n"
            "        try:\n"
            "            cur = len(list(d.iterdir()))\n"
            "            nice_val = os.getpriority(os.PRIO_PROCESS, 0)\n"
            "            with open({log!r}, 'a') as fp:\n"
            "                fp.write(f'{{cur}} {{nice_val}}\\n')\n"
            "            time.sleep(0.15)\n"
            "        finally:\n"
            "            f.unlink(missing_ok=True)\n"
        )
        for i in range(5):
            (self.tmp / 'tests' / f'test_m{i}.py').write_text(
                tpl.format(d=str(marker_dir), log=str(log_file), i=i)
            )

        r = subprocess.run(
            ['bash', str(self.tmp / '.mashu' / 'check.sh')],
            cwd=str(self.tmp),
            env=self._env(MASHU_TEST_JOBS='2'),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('Ran 5 tests（5 个模块，并发上限 2，nice 10）', r.stdout)
        lines = [ln.split() for ln in log_file.read_text().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 5)
        max_active = max(int(a) for a, _ in lines)
        min_nice = min(int(n) for _, n in lines)
        self.assertLessEqual(max_active, 2)
        self.assertGreaterEqual(min_nice, 10)

    def test_flock_queues_and_prints_waiting_notice(self):
        """锁被占用时打印「另一份检查在跑，排队中」，释放锁后继续跑完。"""
        (self.tmp / 'tests' / 'test_one.py').write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"
        )
        fd = os.open(str(self.lock), os.O_CREAT | os.O_RDWR, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX)

        def release_later():
            time.sleep(0.4)
            os.close(fd)

        t = threading.Thread(target=release_later)
        t.start()
        t0 = time.monotonic()
        try:
            r = subprocess.run(
                ['bash', str(self.tmp / '.mashu' / 'check.sh')],
                cwd=str(self.tmp),
                env=self._env(MASHU_TEST_JOBS='1'),
                capture_output=True, text=True, timeout=30,
            )
        finally:
            t.join()
        elapsed = time.monotonic() - t0
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('另一份检查在跑，排队中', r.stdout)
        self.assertIn('Ran 1 tests', r.stdout)
        self.assertGreaterEqual(elapsed, 0.35)

    def test_slow_suite_warns_but_failure_still_blocks_release(self):
        import json
        import re
        # 仅在隔离副本将提示线设为零，真实走发布脚本，无需等待三分钟。
        runner = self.tmp / 'mashu' / 'testlock.py'
        runner.write_text(re.sub(r'(?m)^SUITE_BUDGET = [0-9]+', 'SUITE_BUDGET = 0', runner.read_text()))
        metrics = self.tmp / 'metrics.json'
        for ok, expected in [(True, 'over_budget'), (False, 'failed')]:
            with self.subTest(ok=ok):
                metrics.unlink(missing_ok=True)
                (self.tmp / 'tests' / 'test_case.py').write_text(
                    f"import unittest\nclass T(unittest.TestCase):\n    def test_result(self): self.assertTrue({ok})\n")
                result = subprocess.run(['bash', '.mashu/check.sh'], cwd=self.tmp,
                                        env=self._env(MASHU_CHECK_METRICS_FILE=str(metrics)),
                                        capture_output=True, text=True, timeout=30)
                record = json.loads(metrics.read_text())
                self.assertEqual(record['status'], expected)
                self.assertGreater(record['suite_seconds'], 0)
                self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)

    def test_default_jobs_formula(self):
        """未设 MASHU_TEST_JOBS 时默认并发为 min(4, 核数/2)。"""
        (self.tmp / 'tests' / 'test_one.py').write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"
        )
        expected = min(4, max(1, (os.cpu_count() or 2) // 2))
        r = subprocess.run(
            ['bash', str(self.tmp / '.mashu' / 'check.sh')],
            cwd=str(self.tmp),
            env=self._env(),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f'并发上限 {expected}，nice 10', r.stdout)


class TestSuiteHygiene(unittest.TestCase):
    """#59 防反弹：用例不能被继承后重复跑（12-12 KickoffNoteTest 被 4 个类继承，同样 11 个用例多跑 45 次）。
    复用夹具请继承不带 test_ 方法的基类。静态检查，不导入测试模块。"""

    def test_no_test_methods_inherited_into_other_test_classes(self):
        import ast
        tests_dir = ROOT / 'tests'
        with_tests, alias = {}, {}
        for p in sorted(tests_dir.glob('test*.py')):
            mod = p.stem
            tree = ast.parse(p.read_text())
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and any(isinstance(b, ast.FunctionDef) and b.name.startswith('test')
                                                          for b in node.body):
                    with_tests[(mod, node.name)] = True
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('test'):
                    for a in node.names:
                        alias[(mod, a.asname or a.name)] = (node.module, a.name)
        bad = []
        for p in sorted(tests_dir.glob('test*.py')):
            mod = p.stem
            for node in ast.parse(p.read_text()).body:
                if not isinstance(node, ast.ClassDef):
                    continue
                for b in node.bases:
                    if isinstance(b, ast.Name):
                        target = alias.get((mod, b.id), (mod, b.id))
                        if target in with_tests:
                            bad.append(f'{mod}.{node.name} 继承了带用例的 {target[0]}.{target[1]}')
        self.assertEqual(bad, [], '这些类会把父类的用例再跑一遍；把夹具拆成不带 test_ 方法的基类')


if __name__ == '__main__':
    unittest.main()
