"""#168 不可回退的用户决定：仓库里的 .mashu/invariants.json 每条都要满足（合并上游后被改回去就在 check.sh 里失败）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'mashu'))
import studio  # noqa: E402


class TestInvariants(unittest.TestCase):
    def test_repo_invariants_hold(self):
        self.assertTrue((ROOT / studio.INVARIANTS_FILE).is_file(), f'缺少 {studio.INVARIANTS_FILE}')
        n, bad = studio.check_invariants(ROOT)
        self.assertGreater(n, 0)
        self.assertEqual(bad, [], '\n'.join(bad))


if __name__ == '__main__':
    unittest.main()
