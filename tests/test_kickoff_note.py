"""#38（12-03）：开工审批卡加「备注（给执行者）」；去掉功能与会话的 token 预算（网页与启动检查）。

覆盖验收标准：
- 无预算也能批准开工、拉起执行者，不出现「缺预算」卡或挂起；开工卡正文与 meta 不带预算。
- 备注随批准进执行者的开工提示（「用户开工备注」段）；空备注照常批准，提示里没有该段。
- 批量开工：每张卡的备注只进它自己的功能。
- `mashu reply --note`：只允许开工卡，其他卡报错且不结案；超过 500 字报错。
- 网页：开工卡 / 批量区有备注框，没有预算输入行，功能详情不再显示预算。
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from test_budget_stale_archive import _git_init, _git_commit  # noqa: E402


class KickoffNoteBase(unittest.TestCase):
    """夹具（别的测试复用它时不连带把下面的用例再跑一遍，#59）。"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t38-')
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _git_commit(self.repo, 'README.md', '# proj\n', 'init')
        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.base / 'state'
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, user_ask_remind_minutes=120, auto_archive_hours=24,
                                       strict_checks=False, producer_kickoff_projects=[])
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')
        # 不真的拉起执行者：只记下开工提示
        self.prompts = []
        patcher = mock.patch.object(studio, 'request_crew',
                                    side_effect=lambda conn, f, key, prompt, *a, **k: self.prompts.append((key, prompt)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        self.tmp.cleanup()

    def _producer(self):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, state, pane, started_at, last_active, last_stop, '
            'tokens_in, tokens_out, cache_read, cache_write, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('producer', 'demo', None, '麻薯', 'idle', '%2', 50.0, 100.0, 200.0, 0, 0, 0, 0, time.time()))
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def _kickoff(self, slug, title=None):
        """子脑开一个功能，等用户批准开工：返回 (state 文件, seq key, 开工卡)。"""
        f, key, _ = studio.pitch(self.conn, 'demo', slug, f'需求 {slug}', title=title or slug, by=self._producer(),
                                 plan='# 方案\n\n小改动。\n')
        r = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', key)
        self.assertIsNotNone(r)
        return f, key, r

    def _approve(self, rid, note=None):
        return studio.answer_report(self.conn, rid, None, json.loads(
            studio.one(self.conn, 'SELECT options FROM reports WHERE id=?', rid)['options'])[0], note=note)


class KickoffNoteTest(KickoffNoteBase):
    # ---------- 去预算 ----------
    def test_kickoff_without_any_budget_is_approved_and_launched(self):
        f, key, r = self._kickoff('nobudget')
        self.assertNotIn('budget', studio.seq_state(f, key))
        self.assertNotIn('token 预算', r['text'])
        self.assertNotIn('budget', json.loads(r['meta']))
        self._approve(r['id'])
        st = studio.seq_state(f, key)
        self.assertEqual(st['kickoff'], 'approved')
        self.assertNotIn('budget', st)                       # 批准不写预算，也不挡
        self.assertEqual(self.prompts[-1][0], key)           # 执行者照常拉起
        self.assertEqual(studio.one(self.conn, 'SELECT COUNT(*) n FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff" AND status="open"', key)['n'], 0)

    def test_no_budget_gate_or_card_for_legacy_feature(self):
        # 存量功能（state.json 没有 budget）也不挂起、不发「缺预算」卡
        f, key, r = self._kickoff('legacy')
        self.assertFalse(hasattr(studio, 'feature_budget_missing'))
        self.assertFalse(hasattr(studio, 'set_feature_budget'))
        self._approve(r['id'])
        self.assertEqual(studio.seq_state(f, key)['kickoff'], 'approved')

    def test_budget_fields_not_shown_on_kickoff_card_meta(self):
        # 旧开工卡 meta 里残留的 budget 不再透出给网页
        import server as _srv  # noqa: E402  (report_view 在 mashu/server.py)
        _, key, r = self._kickoff('oldcard')
        m = json.loads(r['meta'])
        m['budget'] = {'total': 1}
        self.conn.execute('UPDATE reports SET meta=? WHERE id=?', (json.dumps(m), r['id']))
        self.conn.commit()
        view = _srv.report_view(self.conn, studio.report(self.conn, r['id']))
        self.assertNotIn('budget', view['meta'])

    # ---------- 备注 ----------

    def test_note_goes_into_kickoff_prompt_and_state(self):
        f, key, r = self._kickoff('withnote')
        self._approve(r['id'], note='先别动 studio.py 的预算段，测试只跑 test_ask')
        st = studio.seq_state(f, key)
        self.assertEqual(st['kickoff_note'], '先别动 studio.py 的预算段，测试只跑 test_ask')
        prompt = self.prompts[-1][1]
        self.assertIn('用户开工备注', prompt)
        self.assertIn('先别动 studio.py 的预算段，测试只跑 test_ask', prompt)
        self.assertEqual(json.loads(studio.one(self.conn, 'SELECT meta FROM reports WHERE id=?', r['id'])['meta'])['kickoff_note'],
                         '先别动 studio.py 的预算段，测试只跑 test_ask')

    def test_empty_note_approves_without_note_section(self):
        f, key, r = self._kickoff('emptynote')
        self._approve(r['id'], note='   ')
        self.assertEqual(studio.seq_state(f, key)['kickoff'], 'approved')
        self.assertNotIn('kickoff_note', studio.seq_state(f, key))
        self.assertNotIn('用户开工备注', self.prompts[-1][1])

    def test_note_is_stripped_and_length_limited(self):
        _, _, r = self._kickoff('longnote')
        with self.assertRaises(studio.MashuError) as cm:
            self._approve(r['id'], note='字' * (studio.KICKOFF_NOTE_MAX + 1))
        self.assertEqual(cm.exception.code, 'note_too_long')
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')   # 报错不结案
        self._approve(r['id'], note='  ' + '字' * studio.KICKOFF_NOTE_MAX + '  ')   # 首尾空白不计，满 500 字可以
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'answered')

    def test_note_rejected_on_non_kickoff_card_without_closing(self):
        # 非开工卡带 --note：报错，不结案
        rid = studio.create_report(self.conn, 'ask', self._producer(), 'demo', None, '选一个方向',
                                   summary='选方向', options=['A', 'B'])
        rid = rid['id'] if isinstance(rid, dict) else rid
        with self.assertRaises(studio.MashuError) as cm:
            studio.reply_report(self.conn, rid, None, choice='A', note='随便写点')
        self.assertEqual(cm.exception.code, 'invalid_note')
        self.assertEqual(studio.report(self.conn, rid)['status'], 'open')

    def test_cli_reply_accepts_note_flag(self):
        p, sub, reply_parser, forward_parser = studio.build_parser(include_selfiter=False)
        args = reply_parser.parse_args(['7', '--choice', 'A', '--note', '先看 README'])
        self.assertEqual(args.note, '先看 README')
        self.assertEqual(args.choice, 'A')

    def test_batch_notes_stay_with_their_own_feature(self):
        f1, k1, r1 = self._kickoff('bnote1', title='批量甲')
        f2, k2, r2 = self._kickoff('bnote2', title='批量乙')
        with mock.patch.object(studio, 'platform_status', return_value={'ok': True}):
            res = studio.batch_approve_kickoff(self.conn, [
                {'report_id': r1['id'], 'exec': {'cli': 'claude', 'model': '', 'effort': 'high'}, 'note': '甲：先写测试'},
                {'report_id': r2['id'], 'exec': {'cli': 'claude', 'model': '', 'effort': 'high'}, 'note': ''},
            ])
        self.assertTrue(res['ok'])
        self.assertEqual(studio.seq_state(f1, k1).get('kickoff_note'), '甲：先写测试')
        self.assertNotIn('kickoff_note', studio.seq_state(f2, k2))
        self.assertIn('甲：先写测试', dict(self.prompts)[k1])
        self.assertNotIn('用户开工备注', dict(self.prompts)[k2])


class KickoffNoteWebTest(unittest.TestCase):
    """网页侧只做字符串级检查：开工卡有备注框、没有预算输入、功能详情没有预算行。"""

    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        cls.css = (ROOT / 'web/style.css').read_text(encoding='utf-8')

    def test_no_budget_inputs_left(self):
        for needle in ('kickBudget', 'data-kb-total', 'kick-budget', 'bk-budget', 'fmtTokCn', 'tokToWan',
                       '<span class="k">token 预算</span>', 'ke-l">${icon(\'inbox\', 13)}token 预算'):
            self.assertNotIn(needle, self.js, needle)     # 开工卡 / 批量 / 功能详情的预算行都没了（旧预算文案只留在过滤旧预览的正则里）
        self.assertNotIn('.kick-budget', self.css)

    def test_kickoff_card_has_note_box_and_it_is_sent(self):
        self.assertIn('function kickNoteHtml', self.js)
        self.assertIn('</details>${kickNoteHtml(r)}', self.js)   # 开工卡（单个）：备注框在执行配置折叠外，始终可见
        self.assertIn('kickNoteHtml(r, true)', self.js)       # 批量开工每行也有
        self.assertIn('note: kickNoteOf(rid, row)', self.js)  # 批量提交带 note
        self.assertIn('...(note ? { note } : {})', self.js)   # 单卡批准带 note
        self.assertIn('kick-note', self.css)


if __name__ == '__main__':
    unittest.main()
