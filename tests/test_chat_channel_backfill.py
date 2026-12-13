"""#62 老会话在网页上显示「还没有消息」：按频道分页补拉。
别的频道写超过 3000 条后，旧频道仍要能靠 /api/messages?ch= 拉到；before/limit/more 分页正确；查询走 (channel, id) 索引。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402
import server  # noqa: E402

OLD, BUSY = 'cysj/24-old', 'cysj/99-busy'


class ChannelBackfillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='mashu-t62-')
        cls._orig_home, cls._orig_overrides = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = Path(cls.tmp.name)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, self_iterate_weekly_enabled=False, strict_checks=False)
        cls.conn = studio.db()
        ins = 'INSERT INTO messages(ts, sender, channel, kind, text) VALUES(?,?,?,?,?)'
        cls.conn.executemany(ins, [('t', 'crew', OLD, 'say', f'old-{i}') for i in range(50)])
        cls.conn.executemany(ins, [('t', 'crew', BUSY, 'say', f'busy-{i}') for i in range(3200)])
        cls.conn.commit()

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        studio.HOME = cls._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(cls._orig_overrides)
        cls.tmp.cleanup()

    def page(self, ch=OLD, before='', limit=''):
        return server.channel_messages_page(self.conn, ch, before, limit)

    def test_old_channel_is_reachable_after_tail_pushed_it_out(self):
        tail = studio.rows(self.conn, 'SELECT channel FROM messages ORDER BY id DESC LIMIT 3000')
        self.assertFalse([r for r in tail if r['channel'] == OLD])      # 前提：全局最新 3000 条里确实没有它
        d = self.page(limit='500')
        self.assertEqual([m['text'] for m in d['messages']], [f'old-{i}' for i in range(50)])
        self.assertFalse(d['more'])

    def test_before_limit_more_paginate_without_gaps(self):
        got, before, pages = [], '', 0
        while True:
            d = self.page(before=before, limit='20')
            pages += 1
            ids = [m['id'] for m in d['messages']]
            self.assertEqual(ids, sorted(ids))
            got = ids + got
            if not d['more']:
                break
            before = str(ids[0])
        self.assertEqual((pages, len(got), len(set(got))), (3, 50, 50))
        self.assertTrue(all(m['channel'] == OLD for m in self.page(limit='500')['messages']))

    def test_defaults_and_caps(self):
        self.assertEqual(len(self.page(BUSY)['messages']), server.CHANNEL_PAGE_DEFAULT)
        self.assertTrue(self.page(BUSY)['more'])
        self.assertEqual(len(self.page(BUSY, limit='99999')['messages']), server.CHANNEL_PAGE_MAX)
        self.assertEqual(self.page('nope'), {'messages': [], 'more': False})

    def test_query_uses_channel_id_index(self):
        plan = ' '.join(r[3] for r in self.conn.execute(
            'EXPLAIN QUERY PLAN SELECT id FROM messages WHERE channel=? AND id<? ORDER BY id DESC LIMIT ?', (OLD, 10**9, 201)))
        self.assertIn('messages_channel_id', plan)


if __name__ == '__main__':
    unittest.main()
