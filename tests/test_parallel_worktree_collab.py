"""测试 #27：多会话并行 worktree 分流与跨 worktree 协作闭环。

覆盖 AC-1 ~ AC-5：
- AC-1：producer.md / direct.md 常驻提示词字数与约束、docs/references/roles/producer.md 与 docs/workflows/project-assets.md
- AC-2：edit_guard 识别 worktree 路径、补记 claims.extra、不误加 take_hotspot 硬锁、跨 worktree 重叠提醒文案、受保护文件照常拦截
- AC-3：协作板写入提醒按 (film, seq, rel, owner) 15 分钟冷却去重防刷屏，换文件或过冷却期恢复，不冲掉 @crew 消息
- AC-4：parallel_roster 清晰标注 [主目录] 与 [worktree: mashu/<key>]，兼容既有状态标记
- AC-5：_worktree_advice / cmd_pitch / pitch 防漏判提醒（文本 + JSON + 开工审批卡工作区行），无重叠小功能不误报，网页直开并发通知子脑
"""

import argparse
import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from test_worktrees import _commit, _git_init  # noqa: E402


class ParallelWorktreeCollabBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t27-')
        self.base = Path(self.tmp.name)
        self.home = self.base / 'state'
        self.repo = self.base / 'proj'
        _git_init(self.repo)
        _commit(self.repo, 'README.md', '# proj\n', 'init')
        _commit(self.repo, 'src/shared.py', 'x = 1\n', 'shared')
        _commit(self.repo, 'src/feat_b.py', 'y = 1\n', 'feat_b')
        _commit(self.repo, 'web/style.css', 'body {}\n', 'css')
        _commit(self.repo, 'web/app.js', 'console.log(1)\n', 'js')

        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = self.home
        studio.HOME.mkdir(parents=True, exist_ok=True)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(
            notify=False,
            default_session_budget=80_000_000,
            default_feature_budget=0,
            hotspot_lease_minutes=15,
            strict_checks=False,
        )
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')

    def tearDown(self):
        try:
            self.conn.close()
        except Exception:
            pass
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        self.tmp.cleanup()

    def _set_running(self, cam):
        self.conn.execute('UPDATE cameras SET state="running", pane=? WHERE id=?', (f'%{cam["id"]}', cam['id']))
        self.conn.commit()
        return studio.camera(self.conn, cam['id'])

    def _make_producer(self):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, name, state, updated) VALUES("producer","demo","麻薯","idle",?)',
            (time.time(),),
        )
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def _run_cmd_pitch(self, producer, slug, brief, *, touches=None, worktree=False, as_json=False, title=None):
        plan_file = self.base / f'plan-{slug}.md'
        plan_file.write_text('# 方案\n\n- token 预算：单会话 8000 万，合计 1.6 亿\n')
        ns = argparse.Namespace(
            film='demo',
            slug=slug,
            brief=brief,
            title=title or slug,
            plan=str(plan_file),
            playbook=None,
            workflow=False,
            touches=touches,
            account=None,
            workdir=None,
            preset=None,
            cli=None,
            model=None,
            effort=None,
            cli_account=None,
            budget='1.6亿',
            session_budget='8000万',
            worktree=worktree,
            json=as_json,
        )
        buf = io.StringIO()
        with mock.patch.object(studio, 'db', return_value=self.conn), \
             mock.patch.object(studio, 'caller', return_value=producer), \
             redirect_stdout(buf):
            studio.cmd_pitch(ns)
        return buf.getvalue()


class TestPromptsAndDocsAC1(unittest.TestCase):
    """AC-1：提示词与知识地图约束。"""

    def test_prompts_and_docs_rules_and_size_limit(self):
        pdir = ROOT / 'mashu' / 'prompts'
        prod = (pdir / 'producer.md').read_text()
        direct = (pdir / 'direct.md').read_text()

        self.assertIn('--worktree', prod)
        self.assertIn('无重叠小功能留主目录', prod)
        self.assertIn('.mashu/codex.md', prod)
        self.assertIn('mashu send #N', prod)

        self.assertIn('主目录与 worktree', direct)
        self.assertIn('mashu codex', direct)
        self.assertIn('mashu send @crew', direct)
        self.assertIn('mashu send #<编号>', direct)
        self.assertIn('避免合回冲突', direct)

        total = sum(len((pdir / name).read_text()) for name in ('crew.md', 'direct.md', 'producer.md', 'assistant.md'))
        self.assertLessEqual(total, 6920, f'四份核心提示词总字数 {total} 超限 6920')

        prod_doc = (ROOT / 'docs' / 'references' / 'roles' / 'producer.md').read_text()
        assets_doc = (ROOT / 'docs' / 'workflows' / 'project-assets.md').read_text()
        self.assertIn('last_verified: 2026-11-30', prod_doc)
        self.assertIn('last_verified: 2026-11-30', assets_doc)
        self.assertIn('--worktree', prod_doc)
        self.assertIn('无重叠小功能留主目录', prod_doc)
        self.assertIn('分级判断清单', assets_doc)
        self.assertIn('跨 worktree 协同', assets_doc)
        self.assertIn('claims.extra', assets_doc)


class TestWorktreeEditGuardAndCooldown(ParallelWorktreeCollabBase):
    """AC-2 & AC-3：worktree 内 edit_guard 识别、不误锁、补记 claims.extra、受保护文件拦截与冷却去重。"""

    def test_ac2_worktree_edit_guard_claims_hotspot_overlap_and_protected(self):
        (studio.film_docs(self.film) / 'hotspots.txt').write_text('src/shared.py\n')

        # 会话 A：主目录运行，声明 src/shared.py
        f, ka, ca = studio.pitch(self.conn, 'demo', 'main-a', '主目录任务', touches=['src/shared.py'])
        ca = self._set_running(ca)

        # 会话 B：独立 worktree 运行，声明 src/feat_b.py
        _, kb, cb = studio.pitch(self.conn, 'demo', 'wt-b', '隔离任务', touches=['src/feat_b.py'], worktree=True)
        studio.prepare_worktree(self.conn, cb)
        cb = self._set_running(cb)
        wt_b = Path(studio.feature_worktree(studio.seq_state(f, kb))['path'])
        self.assertTrue(wt_b.is_dir())

        # 会话 C：主目录运行，用于对比验证主目录热点锁依然生效
        _, kc, cc = studio.pitch(self.conn, 'demo', 'main-c', '主目录任务C', touches=['docs/**'])
        cc = self._set_running(cc)

        # 1) A 在主目录编辑热点 src/shared.py 拿到租约；C 在主目录编辑同热点被拦截
        self.assertIsNone(studio.edit_guard(self.conn, ca, f, self.repo / 'src/shared.py'))
        denied_c = studio.edit_guard(self.conn, cc, f, self.repo / 'src/shared.py')
        self.assertIsNotNone(denied_c)
        self.assertIn(f'#{studio.seq_num(ka)} 正持有', denied_c)

        # 2) B 在 worktree 内编辑同一热点 src/shared.py：不被 take_hotspot 硬锁阻塞
        self.assertIsNone(studio.edit_guard(self.conn, cb, f, wt_b / 'src/shared.py'))

        # 且自动补记进 B 的 claims.extra
        extra_b = studio.seq_state(f, kb)['claims'].get('extra') or []
        self.assertIn('src/shared.py', extra_b)

        # 且在协作板写入一条带跨 worktree 对齐建议的提醒
        entries, _ = studio.board_page(f, None, 20)
        reminds = [e for e in entries if e['author'] == '写入提醒']
        self.assertEqual(len(reminds), 1)
        self.assertIn(f'#{studio.seq_num(kb)}（worktree）正在编辑 src/shared.py', reminds[0]['text'])
        self.assertIn(f'mashu send #{studio.seq_num(ka)}', reminds[0]['text'])
        self.assertIn('避免合回冲突', reminds[0]['text'])

        # 3) B 在 worktree 内编辑非重叠声明外文件 README.md：补记 claims.extra，不发冗余写入提醒
        self.assertIsNone(studio.edit_guard(self.conn, cb, f, wt_b / 'README.md'))
        self.assertIn('README.md', studio.seq_state(f, kb)['claims'].get('extra') or [])
        entries_after, _ = studio.board_page(f, None, 20)
        self.assertEqual(len([e for e in entries_after if e['author'] == '写入提醒']), 1)

        # 4) 反向：主目录 A 编辑与 worktree B 声明范围重叠的文件 src/feat_b.py → 提醒标注对方为（worktree）
        self.assertIsNone(studio.edit_guard(self.conn, ca, f, self.repo / 'src/feat_b.py'))
        entries_rev, _ = studio.board_page(f, None, 20)
        reminds_rev = [e for e in entries_rev if e['author'] == '写入提醒']
        self.assertEqual(len(reminds_rev), 2)
        self.assertIn(f'#{studio.seq_num(kb)}（worktree）', reminds_rev[-1]['text'])
        self.assertIn(f'mashu send #{studio.seq_num(kb)}', reminds_rev[-1]['text'])

        # 5) worktree 内和主目录里的受保护文件（.mashu/codex.md、state.json、acceptance.json）均照常被拦截
        (wt_b / '.mashu').mkdir(parents=True, exist_ok=True)
        self.assertIn('工程法典', studio.edit_guard(self.conn, cb, f, wt_b / '.mashu/codex.md'))
        self.assertIn('工程法典', studio.edit_guard(self.conn, cb, f, self.repo / '.mashu/codex.md'))
        self.assertIn('state.json', studio.edit_guard(self.conn, cb, f, wt_b / '.mashu/state.json'))
        self.assertIn('state.json', studio.edit_guard(self.conn, cb, f, studio.state_path(f, kb)))
        self.assertIn('acceptance.json', studio.edit_guard(self.conn, cb, f, studio.seq_dir(f, kb) / 'acceptance.json'))

    def test_ac2_nested_state_worktree_prefers_worktree_root(self):
        """类似麻薯自身仓库：HOME 位于 repo/state 内时，edit_guard 优先按 worktree 根求相对路径，不误记 state/worktrees/...。"""
        orig_home = studio.HOME
        nested_home = self.repo / 'state'
        nested_home.mkdir(parents=True, exist_ok=True)
        studio.HOME = nested_home
        try:
            f, kb, cb = studio.pitch(self.conn, 'demo', 'nested-wt', '嵌套 state worktree', touches=['src/feat_b.py'], worktree=True)
            studio.prepare_worktree(self.conn, cb)
            cb = self._set_running(cb)
            wt_b = Path(studio.feature_worktree(studio.seq_state(f, kb))['path'])
            self.assertIn(self.repo.resolve(), wt_b.resolve().parents)

            # 改声明范围内的 src/feat_b.py：不应误记成 state/worktrees/... 写入 claims.extra
            self.assertIsNone(studio.edit_guard(self.conn, cb, f, wt_b / 'src/feat_b.py'))
            self.assertEqual(studio.seq_state(f, kb)['claims'].get('extra') or [], [])

            # 改声明范围外的 README.md：记入的是 README.md 而非 state/worktrees/.../README.md
            self.assertIsNone(studio.edit_guard(self.conn, cb, f, wt_b / 'README.md'))
            self.assertEqual(studio.seq_state(f, kb)['claims'].get('extra'), ['README.md'])
        finally:
            studio.HOME = orig_home

    def test_ac3_board_edit_remind_cooldown_dedup_and_preserves_crew_messages(self):
        f, ka, ca = studio.pitch(self.conn, 'demo', 'web-a', '布局', touches=['web/**'])
        _, kb, cb = studio.pitch(self.conn, 'demo', 'web-b', '气泡', touches=['web/**'])
        ca = self._set_running(ca)
        cb = self._set_running(cb)

        base_t = 1_800_000_000.0
        with mock.patch.object(studio.time, 'time', return_value=base_t):
            # 1) 冷却期内连续 6 次编辑同一重叠文件 web/style.css → 只写 1 条提醒
            for i in range(6):
                self.assertIsNone(studio.edit_guard(self.conn, cb, f, self.repo / 'web/style.css'))

        entries, _ = studio.board_page(f, None, 20)
        style_reminds = [e for e in entries if e['author'] == '写入提醒' and 'web/style.css' in e['text']]
        self.assertEqual(len(style_reminds), 1)
        self.assertIn('请按法典分区编辑', style_reminds[0]['text'])

        # 2) @crew 真实同步消息不会被重复提醒冲掉（collaboration_context 每次只取 8 条）
        studio.board_post(f, f'#{studio.seq_num(kb)}', '实时气泡样式只改 .lv-*，不碰顶栏布局', cb['id'])
        with mock.patch.object(studio.time, 'time', return_value=base_t + 60):
            for _ in range(10):
                studio.edit_guard(self.conn, cb, f, self.repo / 'web/style.css')
        ctx_a = studio.collaboration_context(self.conn, ca)
        self.assertIn('实时气泡样式只改 .lv-*', ctx_a)
        self.assertEqual(ctx_a.count('写入提醒'), 1)

        # 3) 换另一个重叠文件 web/app.js → 冷却期独立，立刻写入 1 条
        with mock.patch.object(studio.time, 'time', return_value=base_t + 120):
            studio.edit_guard(self.conn, cb, f, self.repo / 'web/app.js')
            studio.edit_guard(self.conn, cb, f, self.repo / 'web/app.js')
        entries2, _ = studio.board_page(f, None, 20)
        app_reminds = [e for e in entries2 if e['author'] == '写入提醒' and 'web/app.js' in e['text']]
        self.assertEqual(len(app_reminds), 1)

        # 4) 超过 15 分钟冷却窗口后，编辑 web/style.css 恢复写入 1 条（共 2 条）
        with mock.patch.object(studio.time, 'time', return_value=base_t + studio.EDIT_REMIND_COOLDOWN + 1):
            studio.edit_guard(self.conn, cb, f, self.repo / 'web/style.css')
        entries3, _ = studio.board_page(f, None, 20)
        style_reminds3 = [e for e in entries3 if e['author'] == '写入提醒' and 'web/style.css' in e['text']]
        self.assertEqual(len(style_reminds3), 2)


class TestRosterAndPitchAdvice(ParallelWorktreeCollabBase):
    """AC-4 & AC-5：parallel_roster 工作区模式标注、new-feature 防漏判提醒与网页直开并发通知。"""

    def test_ac4_parallel_roster_marks_main_and_worktree_modes(self):
        f, ka, ca = studio.pitch(self.conn, 'demo', 'main-feat', '主目录功能', title='主目录功能')
        ca = self._set_running(ca)

        _, kb, cb = studio.pitch(self.conn, 'demo', 'wt-feat', '隔离功能', title='隔离功能', worktree=True)
        studio.prepare_worktree(self.conn, cb)
        cb = self._set_running(cb)

        # 给 ka 加上已完成状态验证「收尾后追加中」与 [主目录] 共存
        st_a = studio.seq_state(f, ka)
        st_a['stages'][0]['status'] = '已完成'
        studio.save_state(f, ka, st_a)

        roster = studio.parallel_roster(self.conn, f)
        self.assertIn(f'#{studio.seq_num(ka)} 主目录功能 · {ca["name"]}（收尾后追加中） [主目录]', roster)
        self.assertIn(f'#{studio.seq_num(kb)} 隔离功能 · {cb["name"]} [worktree: mashu/{kb}]', roster)

    def test_ac5_cmd_pitch_worktree_advice_overlap_hotspot_no_false_positive_and_web_notice(self):
        prod = self._make_producer()
        (studio.film_docs(self.film) / 'hotspots.txt').write_text('*.md\nmashu/studio.py\n')

        # 0) 项目尚无其他活跃执行者时：即便命中热点也不报 worktree_advice
        out_solo = self._run_cmd_pitch(prod, 'solo-hot', '单独改热点', touches=['mashu/studio.py'], as_json=True)
        res_solo = json.loads(out_solo)
        self.assertIsNone(res_solo['worktree_advice'])

        # 启动一个在跑功能 #2（touches=['src/core/**']）
        f, k_run, c_run = studio.pitch(self.conn, 'demo', 'active-core', '在跑核心', title='在跑核心', touches=['src/core/**'])
        c_run = self._set_running(c_run)
        run_num = studio.seq_num(k_run)

        # 1) 范围重叠且未传 --worktree：文本与 JSON 均带 worktree_advice 与 mashu worktree on，开工卡含工作区说明
        txt_ov = self._run_cmd_pitch(prod, 'ov-text', '改核心接口', touches=['src/core/api.py'], as_json=False)
        self.assertIn('防漏判提醒', txt_ov)
        self.assertIn(f'#{run_num}', txt_ov)
        self.assertIn('mashu worktree on --feature', txt_ov)

        out_ov = self._run_cmd_pitch(prod, 'ov-json', '改核心接口JSON', touches=['src/core/api.py'], as_json=True)
        res_ov = json.loads(out_ov)
        adv_ov = res_ov['worktree_advice']
        self.assertIsNotNone(adv_ov)
        self.assertTrue(adv_ov['should_consider'])
        self.assertEqual(adv_ov['command'], f'mashu worktree on --feature {res_ov["key"]}')
        self.assertTrue(any('范围重叠' in r for r in adv_ov['reasons']))
        self.assertEqual([p['num'] for p in adv_ov['peers']], [run_num])

        card_ov = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', res_ov['key'])
        self.assertIn(f'工作区：主工作区（与 #{run_num} 存在范围重叠，开工前可按需隔离）', card_ov['text'])

        # 2) 命中热点且项目已有活跃会话（即使未直接重叠）→ 触发 worktree_advice
        out_hot = self._run_cmd_pitch(prod, 'hit-hot', '改热点', touches=['mashu/studio.py'], as_json=True)
        res_hot = json.loads(out_hot)
        self.assertIsNotNone(res_hot['worktree_advice'])
        self.assertTrue(any('热点文件' in r for r in res_hot['worktree_advice']['reasons']))
        card_hot = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', res_hot['key'])
        self.assertIn('工作区：主工作区（', card_hot['text'])
        self.assertIn('开工前可按需隔离', card_hot['text'])

        # 3) 显式传 --worktree → 不误报 worktree_advice，开工审批卡写明独立 worktree
        out_wt = self._run_cmd_pitch(prod, 'with-wt', '已隔离改核心', touches=['src/core/api.py'], worktree=True, as_json=True)
        res_wt = json.loads(out_wt)
        self.assertIsNone(res_wt['worktree_advice'])
        card_wt = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', res_wt['key'])
        self.assertIn(f'工作区：独立 worktree（`mashu/{res_wt["key"]}`）', card_wt['text'])

        # 4) 无重叠小功能（touches 不重叠且不命中 *.md / mashu/studio.py）→ 不误报 worktree_advice
        txt_small = self._run_cmd_pitch(prod, 'small-ok', '独立小修', touches=['tests/test_minor.py'], as_json=False)
        self.assertNotIn('mashu worktree on', txt_small)
        out_small = self._run_cmd_pitch(prod, 'small-json', '独立小修JSON', touches=['tests/test_minor.py'], as_json=True)
        res_small = json.loads(out_small)
        self.assertIsNone(res_small['worktree_advice'])
        card_small = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', res_small['key'])
        self.assertIn('工作区：主工作区\n', card_small['text'])

        # 5) 未声明 --touches 且项目已有在跑会话 → 给出防漏判提醒
        out_unclaimed = self._run_cmd_pitch(prod, 'no-touch', '没声明范围', touches=None, as_json=True)
        res_unclaimed = json.loads(out_unclaimed)
        self.assertIsNotNone(res_unclaimed['worktree_advice'])
        self.assertTrue(any('尚未声明改动范围' in r for r in res_unclaimed['worktree_advice']['reasons']))

        # 6) 网页直开（by=None）且项目已有活跃执行者 → 向 producer:demo 发送并发通知
        before_cnt = len(studio.rows(self.conn, 'SELECT id FROM messages WHERE target="producer:demo" AND kind="notice"'))
        _, k_web, _ = studio.pitch(self.conn, 'demo', 'web-direct', '网页直开并发任务', title='网页直开任务')
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND kind="notice" ORDER BY id')
        self.assertEqual(len(p_msgs), before_cnt + 1)
        latest = p_msgs[-1]['text']
        self.assertIn(f'#{studio.seq_num(k_web)}', latest)
        self.assertIn(f'#{run_num}', latest)
        self.assertIn('.mashu/codex.md', latest)
        self.assertIn('--worktree', latest)

    def test_ac5_web_direct_without_other_active_crews_does_not_notify_producer(self):
        _, k1, _ = studio.pitch(self.conn, 'demo', 'web-solo', '网页首开功能', title='网页首开')
        self.assertTrue(k1)
        p_msgs = studio.rows(self.conn, 'SELECT * FROM messages WHERE target="producer:demo" AND kind="notice"')
        self.assertEqual(len(p_msgs), 0)


if __name__ == '__main__':
    unittest.main()
