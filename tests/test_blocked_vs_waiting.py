"""#44 阻塞只给要用户动手的功能：blocker_kind=user 显示「阻塞」，wait（等主脑 / 子脑 / 别的功能 / 外部推进）显示「等待」。"""
import argparse
import contextlib
import io
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from test_scheduler import HarnessBase as Base  # noqa: E402


class TestBlockerKind(Base):
    def _block(self, key, text='', until=None, clear=False, wait=False):
        os.environ.pop('MASHU_SESSION', None)
        args = argparse.Namespace(action='block', ref=f'demo/{studio.seq_num(key)}', until_done=until, text=text,
                                  clear=clear, wait=wait, json=True)
        buf = io.StringIO()
        with mock.patch.object(studio, 'db', return_value=self.conn), contextlib.redirect_stdout(buf):
            studio.cmd_seq(args)
        return buf.getvalue()

    def _status(self, data):
        return studio.seq_status(None, [], data, [])

    def test_manual_block_default_user_then_wait_then_clear(self):
        f, key, _ = self.feature('manual')
        self._block(key, '等用户给测试账号')
        d = studio.seq_state(f, key)
        self.assertEqual(d['blocker_kind'], 'user')
        self.assertEqual(self._status(d), ('blocked', '阻塞'))
        self.assertEqual(studio.seq_detail('blocked', '阻塞', None, None, [], [], d)[0], '阻塞：等用户给测试账号')

        self._block(key, '等主脑发布后截图', wait=True)
        d = studio.seq_state(f, key)
        self.assertEqual(d['blocker_kind'], 'wait')
        self.assertEqual(self._status(d), ('wait', '等待'))
        det, since = studio.seq_detail('wait', '等待', None, None, [], [], d)
        self.assertEqual(det, '等待：等主脑发布后截图')
        self.assertIsNone(since)
        self.assertIn('等待：等主脑发布后截图', studio.status_text(f, key))

        self._block(key, clear=True)
        d = studio.seq_state(f, key)
        self.assertEqual(d['blocker'], '')
        self.assertNotIn('blocker_kind', d)
        self.assertEqual(studio.blocker_kind(d), '')
        self.assertNotIn(self._status(d)[0], ('blocked', 'wait'))

    def test_until_done_is_wait_and_clears_when_satisfied(self):
        f, k_wait, _ = self.feature('waiter')
        _, k_dep, _ = self.feature('dep')
        self._block(k_wait, '等 dep 接口', until=f'#{studio.seq_num(k_dep)}')
        d = studio.seq_state(f, k_wait)
        self.assertEqual(d['blocker_kind'], 'wait')
        self.assertEqual(self._status(d), ('wait', '等待'))
        _, since = studio.seq_detail('wait', '等待', None, None, [], [], d)
        self.assertIsInstance(since, float)                         # since 取 wait_for.at（转成时间戳）
        dep = studio.seq_state(f, k_dep)
        for st in dep['stages']:
            st['status'] = '已完成'
        studio.save_state(f, k_dep, dep)
        studio.feature_wait_tick(self.conn, force=True)
        d = studio.seq_state(f, k_wait)
        self.assertEqual(d['blocker'], '')
        self.assertNotIn('blocker_kind', d)
        self.assertNotIn('wait_for', d)

    def test_legacy_data_without_kind(self):
        self.assertEqual(self._status({'blocker': '老数据阻塞', 'stages': []}), ('blocked', '阻塞'))
        self.assertEqual(studio.blocker_kind({'blocker': '老 until-done', 'wait_for': {'targets': []}}), 'wait')
        self.assertEqual(studio.blocker_kind({'blocker': ''}), '')

    def _parked_ask(self, slug, holder):
        f, key, crew = self.feature(slug)
        cam = self.set_cam(crew['id'], state='idle', wrap_reason='')
        r = studio.create_report(self.conn, 'ask', cam, f['id'], key, f'{slug} 问题：选哪个', msg_type='ask',
                                 holder=holder, auto_supersede=False)
        self.conn.execute('UPDATE reports SET created_at=? WHERE id=?', (time.time() - 3600, r['id']))
        self.conn.commit()
        with mock.patch.object(studio, 'deliver', return_value=None, create=True):
            studio.crew_ask_park(self.conn)
        return f, key, r['id']

    def test_ask_park_kind_follows_holder(self):
        f, key, rid = self._parked_ask('askuser', 'executive')
        d = studio.seq_state(f, key)
        self.assertTrue(d['blocker'].startswith(f'等请示 #{rid} '))
        self.assertEqual(d['blocker_kind'], 'user')
        self.assertEqual(self._status(d), ('blocked', '阻塞'))

        f2, key2, rid2 = self._parked_ask('askprod', 'producer')
        d2 = studio.seq_state(f2, key2)
        self.assertTrue(d2['blocker'].startswith(f'等请示 #{rid2} '))
        self.assertEqual(d2['blocker_kind'], 'wait')
        self.assertEqual(self._status(d2), ('wait', '等待'))
        # 子脑把请示上交到用户：挂起类型跟着变成阻塞
        studio.pass_report(self.conn, rid2, None, '交给用户', auto=True, to_holder='executive')
        self.assertEqual(studio.seq_state(f2, key2)['blocker_kind'], 'user')
        # 结案后阻塞和类型一起清掉
        r2 = studio.report(self.conn, rid2)
        studio.close_report(self.conn, rid2, '选 A', 'executive')
        studio.ask_unpark(self.conn, r2, '选 A')
        d2 = studio.seq_state(f2, key2)
        self.assertEqual(d2['blocker'], '')
        self.assertNotIn('blocker_kind', d2)

    def test_auto_block_waiting_user_is_blocked(self):
        f, key, _ = self.feature('auto')
        d = studio.seq_state(f, key)
        studio.set_blocker(d, '等用户 #12', 'user')
        d['auto_block_report'] = 12
        studio.save_state(f, key, d)
        self.assertEqual(self._status(studio.seq_state(f, key)), ('blocked', '阻塞'))
        src = Path(studio.__file__).read_text(encoding='utf-8')
        self.assertIn("set_blocker(data, f'等用户 #{r[\"id\"]}', 'user')", src)

    def test_state_and_cli_text(self):
        f, k_user, c1 = self.feature('u1')
        _, k_wait, c2 = self.feature('w1')
        for c in (c1, c2):                      # 执行者收工，状态才落到阻塞 / 等待（排队 / 运行优先）
            self.conn.execute('UPDATE cameras SET state="ended", ended_reason="finished" WHERE id=?', (c['id'],))
        self.conn.commit()
        self._block(k_user, '等用户登录')
        self._block(k_wait, '等主脑发布', wait=True)
        with mock.patch.object(studio, 'db', return_value=self.conn):
            st = studio.status_data(self.conn)
        seqs = {s['key']: s for x in st['films'] for s in x['sequences']}
        self.assertEqual((seqs[k_user]['status'], seqs[k_user]['blocker_kind']), ('blocked', 'user'))
        self.assertEqual((seqs[k_wait]['status'], seqs[k_wait]['blocker_kind']), ('wait', 'wait'))
        self.assertEqual(seqs[k_wait]['status_label'], '等待')

    def test_frontend_wiring(self):
        js = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
        self.assertIn("wait: '等待'", js)
        self.assertIn("blocked: 'blocked', wait: 'wait'", js)
        self.assertIn("['need', '需要我', ['approve', 'answer', 'blocked', 'terminal']]", js)     # 需要我不含 wait（含终端确认框）
        self.assertIn("'peer', 'wait', 'close_pending']", js)                         # 执行中含 wait
        self.assertIn("s.blocker_kind !== 'wait'", js)                                # KPI 阻塞只数 user
        css = (ROOT / 'web' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('.wcard.wait', css)

    def test_prompts_and_docs(self):
        crew = (ROOT / 'mashu/prompts/crew.md').read_text(encoding='utf-8')
        self.assertIn('要用户动手用 `mashu feature block', crew)
        self.assertIn('`--wait`（等待）', crew)
        self.assertIn('feature block --wait', (ROOT / 'docs/references/commands.md').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
