"""#52 上下文预算：mashu context 按来源拆分系统提示（和 system_prompt 一致）、预算可配置、超标警告指到文件、
check.sh 的文件检查、自迭代报告里的「上下文预算」一节、hook 注入统计。"""
import contextlib
import inspect
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
import context_budget as cb  # noqa: E402
import studio  # noqa: E402
import selfiter  # noqa: E402


def _lines(n, prefix='第'):
    return '\n'.join(f'{prefix} {i} 行' for i in range(n)) + '\n'


class TokenAndFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='mashu-t52-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_tokens(self):
        self.assertEqual(cb.tokens(''), 0)
        self.assertEqual(cb.tokens('中文'), 2)
        self.assertEqual(cb.tokens('abcd'), 1)
        self.assertEqual(cb.tokens('中文abcde，'), 2 + 2 + 1)    # 全角逗号按中文算，5 个英文字符向上取整 2

    def test_budget_override(self):
        b = cb.budget({'codex_lines': '7', 'bogus': 1, 'soul_lines': 'x'})
        self.assertEqual(b['codex_lines'], 7)
        self.assertEqual(b['soul_lines'], 40)            # 非法值回落默认
        self.assertNotIn('bogus', b)
        self.assertEqual(cb.budget(None), cb.DEFAULT_BUDGET)

    def _project(self, soul=10, mem=10, codex=10, rules=10):
        root = self.tmp / 'proj'
        brain = root / '.mashu' / 'brain'
        brain.mkdir(parents=True)
        (brain / 'soul.md').write_text('---\nkm_id: x\n---\n\n' + _lines(soul))
        (brain / 'memory.md').write_text('# 记忆\n\n## 已验证经验\n' + ''.join(f'- 2026-12-01 条目 {i}\n' for i in range(mem))
                                         + '\n## 以后怎么做\n- 规则不算条目\n')
        (root / '.mashu' / 'codex.md').write_text(_lines(codex))
        memdir = self.tmp / 'memory'
        memdir.mkdir()
        (memdir / '守则.md').write_text('# 守则\n\n' + ''.join(f'- 守则 {i}\n  - 子项不算\n' for i in range(rules)))
        return root, memdir

    def test_file_checks_within_budget(self):
        root, memdir = self._project()
        xs = {x['kind']: x for x in cb.file_checks(root, memdir)}
        self.assertEqual(set(xs), {'soul', 'memory', 'codex', 'rules'})
        self.assertEqual(xs['soul']['value'], 10)        # frontmatter 不算
        self.assertEqual(xs['memory']['value'], 10)      # 只数「已验证经验」
        self.assertEqual(xs['rules']['value'], 10)       # 子项不算
        self.assertFalse(any(x['over'] for x in xs.values()))

    def test_file_checks_over_budget_points_to_file(self):
        root, memdir = self._project(soul=41, mem=81, codex=121, rules=51)
        xs = {x['kind']: x for x in cb.file_checks(root, memdir)}
        for kind in ('soul', 'memory', 'codex', 'rules'):
            self.assertTrue(xs[kind]['over'], kind)
            self.assertIn(xs[kind]['path'], xs[kind]['reason'])
        self.assertIn('41 行，超过上限 40 行', xs['soul']['reason'])
        self.assertIn('81 条，超过上限 80 条', xs['memory']['reason'])
        self.assertIn('121 行，超过上限 120 行', xs['codex']['reason'])
        self.assertIn('51 条，超过上限 50 条', xs['rules']['reason'])
        # 预算可配置：调高后不再超标
        self.assertFalse(any(x['over'] for x in cb.file_checks(root, memdir, cb.budget(dict(
            soul_lines=50, memory_items=90, codex_lines=200, rules_items=60)))))

    def test_check_script_warns_but_exits_zero(self):
        root, memdir = self._project(codex=130)
        prompts = self.tmp / 'prompts'
        prompts.mkdir()
        (prompts / 'crew.md').write_text('中' * 9000)      # crew 常驻按文件估算 > 8000 token
        p = subprocess.run([sys.executable, str(ROOT / 'mashu' / 'context_budget.py'), '--root', str(root), '--memory', str(memdir),
                            '--prompts', str(prompts)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('WARN 上下文预算：工程法典 codex.md 130 行', p.stdout)
        self.assertIn(str(root / '.mashu' / 'codex.md'), p.stdout)
        self.assertIn('WARN 上下文预算：crew 常驻提示约', p.stdout)
        self.assertIn(str(prompts / 'crew.md'), p.stdout)

    def test_check_sh_runs_budget_lint(self):
        text = (ROOT / '.mashu' / 'check.sh').read_text()
        self.assertIn('mashu/context_budget.py', text)
        self.assertIn('|| true', text.split('mashu/context_budget.py --root')[1].splitlines()[0])   # 只警告、不拦


FAKE_CLAUDE = '#!/usr/bin/env bash\nwhile IFS= read -r line; do :; done\n'


class ContextStudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='mashu-t52s-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for name, val in (('HOME', self.tmp / 'home'), ('MEMORY', self.tmp / 'memory'),
                          ('CLAUDE_PROJECTS', self.tmp / 'claude-projects'),
                          ('AGY_HOOKS', self.tmp / 'gemini-config' / 'hooks.json'), ('GEMINI_HOME', self.tmp / 'gemini-cli')):
            self.addCleanup(setattr, studio, name, getattr(studio, name))
            setattr(studio, name, val)
        studio.MEMORY.mkdir()
        (studio.MEMORY / '人格.md').write_text('---\nkm_id: memory.p\n---\n\n# 人格\n\n我是麻薯。\n')
        (studio.MEMORY / '守则.md').write_text('# 守则\n\n- 第一条\n- 第二条\n')
        self.socket = f'mashu-t52-{os.getpid()}-{id(self)}'
        fake = self.tmp / 'fake-claude'
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(0o755)
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(tmux_socket=self.socket, tmux_session='t', claude=str(fake), notify=False, stages=2,
                                       producer_desks=2)
        self.addCleanup(studio.CONFIG_OVERRIDES.clear)
        self.addCleanup(lambda: subprocess.run(['tmux', '-L', self.socket, 'kill-server'], capture_output=True))
        self.repo = self.tmp / 'proj'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-b', 'main'], cwd=self.repo, check=True, capture_output=True)
        self.conn = studio.db()
        self.addCleanup(self.conn.close)
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示')
        docs = studio.film_docs(self.film)
        (docs / 'rules.md').write_text('# 项目规则\n\n- 只用 unittest\n')
        (docs / 'codex.md').write_text('# 工程法典\n\n## 分工\n| a | b |\n')

    def cam(self, role, seq=None):
        cur = self.conn.execute('INSERT INTO cameras(role, film_id, name, seq_key, stage_no, state, updated) VALUES(?,?,?,?,?,"idle",?)',
                                (role, None if role == 'assistant' else 'demo', '小桃', seq, 1 if seq else None, time.time()))
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def assert_matches(self, cam):
        parts = studio.context_parts(self.conn, cam)
        self.assertEqual(''.join(p['text'] for p in parts), studio.system_prompt(self.conn, cam))
        return {p['key']: p for p in parts}

    def test_parts_equal_system_prompt_all_roles(self):
        # 子脑：没有人格 / 记忆文件时 context 不替它建
        prod = self.cam('producer')
        keys = {p['key'] for p in studio.context_parts(self.conn, prod)}
        self.assertNotIn('soul', keys)
        self.assertFalse(studio.brainmem.paths(self.repo)['soul'].exists())
        studio.ensure_brain(self.film)
        got = self.assert_matches(prod)
        for k in ('cli', 'template', 'persona', 'rules_mem', 'soul', 'memory', 'brain_manual', 'project_rules', 'codex', 'roster'):
            self.assertIn(k, got)
        self.assertIn('codex.md', got['codex']['path'])
        # 只有人格、没有记忆；只有记忆、没有人格
        mem = studio.brainmem.paths(self.repo)['memory']
        saved = mem.read_text()
        mem.unlink()
        with mock.patch.object(studio, 'ensure_brain'):        # system_prompt 会补建缺的文件，这里要量缺文件的情形
            self.assertNotIn('memory', self.assert_matches(prod))
            mem.write_text(saved)
            studio.brainmem.paths(self.repo)['soul'].unlink()
            self.assertNotIn('soul', self.assert_matches(prod))
        # 主脑
        got = self.assert_matches(self.cam('assistant'))
        self.assertIn('persona', got)
        self.assertNotIn('codex', got)
        # 执行者：直接做 / 分阶段
        _, key, _ = studio.pitch(self.conn, 'demo', 'quick-fix', '改个错字')
        got = self.assert_matches(self.cam('crew', key))
        self.assertEqual(got['workflow']['label'], '工作流（direct.md）')
        _, key2, _ = studio.pitch(self.conn, 'demo', 'big-one', '大功能', playbook='standard')
        got = self.assert_matches(self.cam('crew', key2))
        self.assertIn('阶段表', got['workflow']['label'])

    def test_report_over_budget_and_config(self):
        _, key, _ = studio.pitch(self.conn, 'demo', 'quick-fix', '改个错字')
        self.cam('crew', key)
        self.cam('producer')
        rep = studio.context_report(self.conn, 'demo', hooks=False)
        self.assertEqual({e['role'] for e in rep['entries']}, {'crew', 'producer'})
        self.assertEqual(rep['over'], [])
        crew = next(e for e in rep['entries'] if e['role'] == 'crew')
        self.assertEqual(crew['chars'], len(studio.system_prompt(self.conn, studio.context_camera(self.conn, self.film, 'crew'))))
        # 预算可配置：调低后超标，原因指到具体文件
        studio.CONFIG_OVERRIDES['context_budget'] = dict(resident_tokens=100, codex_lines=2)
        rep = studio.context_report(self.conn, 'demo', hooks=False)
        reasons = [o['reason'] for o in rep['over']]
        self.assertTrue(any('常驻系统提示约' in r and 'crew.md' in r for r in reasons), reasons)
        codex = str(studio.film_docs(self.film) / 'codex.md')
        self.assertTrue(any('工程法典 codex.md 4 行，超过上限 2 行' in r and codex in r for r in reasons), reasons)
        text = studio.context_text(rep)
        self.assertIn('⚠ 超标', text)
        self.assertIn('超标 3 项', text)
        # CLI：--json 输出同一份数据
        args = mock.Mock(project='demo', role='crew', days=7, brief=True, no_hooks=True, json=True)
        buf = io.StringIO()
        with mock.patch.object(studio, 'db', return_value=self.conn), contextlib.redirect_stdout(buf):
            studio.cmd_context(args)
        data = json.loads(buf.getvalue())
        self.assertEqual([e['role'] for e in data['entries']], ['crew'])
        self.assertGreater(data['entries'][0]['tokens'], 100)

    def test_hook_stats_from_transcript(self):
        prod = self.cam('producer')
        self.conn.execute('UPDATE cameras SET claude_sid="sid-1", last_active=? WHERE id=?', (time.time(), prod['id']))
        self.conn.commit()
        d = studio.CLAUDE_PROJECTS / studio.re.sub(r'[^A-Za-z0-9]', '-', self.film['path'])
        d.mkdir(parents=True)
        att = lambda a: json.dumps({'type': 'attachment', 'attachment': a}, ensure_ascii=False)  # noqa: E731
        (d / 'sid-1.jsonl').write_text('\n'.join([
            att({'type': 'hook_success', 'hookEvent': 'SessionStart', 'content': '启' * 300}),
            att({'type': 'instructions', 'files': [{'path': '/x/CLAUDE.md', 'type': 'Project', 'content': '规则' * 50}]}),
            att({'type': 'hook_success', 'hookEvent': 'UserPromptSubmit', 'content': '协' * 100}),
            att({'type': 'hook_success', 'hookEvent': 'UserPromptSubmit', 'content': '协' * 300}),
            '{"type":"user","message":"不是附件"}', 'not json']) + '\n')
        h = studio.context_hook_stats(self.conn, self.film, 'producer')
        self.assertEqual(h['sessions'], 1)
        self.assertEqual(h['turn'], dict(n=2, avg=200, max=300))
        self.assertEqual(h['start'], dict(n=1, avg=300, max=300))
        self.assertEqual(h['platform'][0]['path'], '/x/CLAUDE.md')
        self.assertEqual(h['platform'][0]['chars'], 100)
        text = studio.context_text(studio.context_report(self.conn, 'demo', roles=['producer']))
        self.assertIn('hook 每轮注入（近 7 天 1 个会话 2 轮）：平均 200 字，最大 300 字', text)
        self.assertIn('平台自动加载（不在系统提示里，另算）：/x/CLAUDE.md', text)

    def test_not_in_state_api(self):
        src = inspect.getsource(studio.status_data)
        self.assertNotIn('context_report', src)
        self.assertNotIn('context_parts', src)


class SelfIterateSectionTest(unittest.TestCase):
    FAKE = dict(limits=dict(cb.DEFAULT_BUDGET), over=[dict(project='g', role='crew', reason='x')], checks=[
        dict(kind='codex', project='g', over=True, reason='工程法典 codex.md 125 行，超过上限 120 行（/g/.mashu/codex.md）：移走')],
        entries=[dict(project='g', role='crew', camera=dict(id=1, name='a', seq='1-x'), chars=38000, tokens=20000,
                      over=['常驻超标'], parts=[dict(label='工程法典（codex.md）', tokens=12000), dict(label='项目规则（rules.md）', tokens=4800)],
                      hooks=dict(sessions=3, turn=dict(n=9, avg=2000, max=4800))),
                 dict(project='g', role='producer', camera=None, parts=[], over=[])])

    def test_section_and_report_md(self):
        with mock.patch.object(studio, 'context_report', return_value=self.FAKE):
            sec = selfiter.context_section(None)
        self.assertTrue(sec.startswith('## 上下文预算'))
        self.assertIn('超标 1 项', sec)
        self.assertIn('⚠ g · 执行者：38000 字 ≈ 20000 token；最大：工程法典（codex.md） 12000、项目规则（rules.md） 4800', sec)
        self.assertIn('hook 每轮平均 2000 字、最大 4800 字', sec)
        self.assertIn('⚠ g · 工程法典 codex.md 125 行', sec)
        run = dict(day='2026-12-12', id=7)
        rep = dict(summary='s', sessions=[], context_budget=sec)
        md = selfiter.report_md(run, rep, [])
        self.assertIn('## 上下文预算', md)
        self.assertIn('g · 执行者', md)

    def test_section_never_breaks_run(self):
        with mock.patch.object(studio, 'context_report', side_effect=RuntimeError('坏了')):
            sec = selfiter.context_section(None)
        self.assertIn('没算出来', sec)

    def test_material_includes_section(self):
        src = inspect.getsource(selfiter.collect_material)
        self.assertIn('context_section(conn)', src)
        self.assertIn("rep['context_budget'] = ctx", inspect.getsource(selfiter.execute))


if __name__ == '__main__':
    unittest.main()
