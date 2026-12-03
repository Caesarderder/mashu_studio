"""用户把某项目的开工批准交给子脑（12-03 #1243）：producer_kickoff_projects 里的项目，子脑开功能即开工、不发卡；其他项目仍发开工卡给用户。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
import test_budget_stale_archive as base  # noqa: E402


class ProducerKickoffTest(base.BudgetStaleArchiveTest):
    def _kick(self, slug):
        prod = self._make_producer()
        f, key, _ = studio.pitch(self.conn, 'demo', slug, '需求', title=slug, by=prod, plan='# 方案\n预算 3000 万\n')
        r = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id=? AND seq_key=? AND gate="kickoff"', 'demo', key)
        return studio.film(self.conn, 'demo'), key, r

    def test_default_kickoff_card_goes_to_user(self):
        studio.CONFIG_OVERRIDES['producer_kickoff_projects'] = []
        f, key, r = self._kick('k-user')
        self.assertIsNotNone(r)
        self.assertEqual(r['holder'], 'executive')
        self.assertEqual(studio.seq_state(f, key).get('kickoff'), 'pending')

    def test_delegated_project_kicks_off_without_card(self):  # 机制保留，默认不放开任何项目（#1247）
        studio.CONFIG_OVERRIDES['producer_kickoff_projects'] = ['demo']
        f, key, r = self._kick('k-prod')
        self.assertIsNone(r)
        self.assertEqual(studio.seq_state(f, key).get('kickoff'), 'approved')
        a = studio.one(self.conn, "SELECT * FROM audit WHERE action='kickoff' AND seq_key=?", key)
        self.assertIn('#1243', (a or {}).get('detail') or str(a))


# 只跑本文件的用例，不重复跑父类的
for _n in [n for n in dir(base.BudgetStaleArchiveTest) if n.startswith('test_')]:
    setattr(ProducerKickoffTest, _n, None)

if __name__ == '__main__':
    unittest.main()


class DefaultEmptyTest(base.BudgetStaleArchiveTest):
    def test_default_no_project_delegated(self):
        self.assertEqual(studio.DEFAULTS['producer_kickoff_projects'], [])


for _n in [n for n in dir(base.BudgetStaleArchiveTest) if n.startswith('test_')]:
    setattr(DefaultEmptyTest, _n, None)
