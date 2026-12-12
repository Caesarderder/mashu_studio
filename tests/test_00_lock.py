"""全机只跑一份全量单测（#53）：这个模块排在所有 test_*.py 最前面，全量 discover 在导入阶段就会走到这里，
没拿到全机锁就排队等（前面是谁在跑会打印出来）。只跑单个模块（-p / 指定模块名）不排队。
锁的实现见 mashu/testlock.py；测试见 test_selfiter_stability_1212.py 的 TestLockTest。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import testlock  # noqa: E402

if testlock.is_full_discover(sys.argv):
    testlock.acquire(' '.join(sys.argv))
    try:
        import os
        os.nice(10)           # 全量测试降优先级，别和网页服务抢 CPU
    except (OSError, AttributeError):
        pass


class TestLockHeld(unittest.TestCase):
    def test_full_discover_holds_lock(self):
        """全量 discover 跑到这里时一定已经持有全机锁（没有 -p 的时候）；单模块运行不要求。"""
        if testlock.is_full_discover(sys.argv):
            import os
            self.assertEqual(os.environ.get('MASHU_CHECK_LOCKED'), '1')
