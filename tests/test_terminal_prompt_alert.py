"""测试 #36 终端确认框：窗格里的选择框识别、网页出卡（同一提示只出一次）、点选项按键、提示消失结案、静默、按键未生效。

用例全部跑在测试专用 tmux 服务器上（tmux_isolation），不碰正式 mashu-studio。"""

import json
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402
from tmux_isolation import isolate_tmux  # noqa: E402

IMPORT_PROMPT_TEXT = """\
 Allow external CLAUDE.md file imports?

 Claude Code will import the following files into this session's context:
   /Users/caesar/other-repo/CLAUDE.md

 Do you want to allow external imports?
 ❯ 1. Yes, allow external imports
   2. No, disable external imports

 Enter to confirm · Esc to cancel
"""

TRUST_PROMPT_TEXT = """\
 Accessing workspace:

 /Users/caesar/some/new-project

 Quick safety check: Is this a project you created or one you trust?

 ❯ 1. Yes, I trust this folder
   2. No, exit

 Enter to confirm · Esc to cancel
"""

# 普通回复里的编号列表：没有选中标记、没有底部操作提示，不能当成选择框
PLAIN_LIST_TEXT = """\
我看了一下，有三件事要做：
1. 先把解析器拆开
2. 再补测试
Do you want to hear the details?
"""

# 录屏脚本：读一个按键（写进 out 文件），清屏；sleep 表示按键不生效的情形
_SCRIPT = """#!/bin/bash
cat "$1"
if [ "$3" = "ignore" ]; then sleep 60; fi
IFS= read -r -n1 key
printf '%s' "$key" > "$2"
printf '\\033[2J\\033[H'
sleep 60
"""


class ParseTest(unittest.TestCase):
    def test_import_prompt_is_found_with_options(self):
        p = studio.parse_terminal_prompt(IMPORT_PROMPT_TEXT)
        self.assertIsNotNone(p)
        self.assertEqual([o['n'] for o in p['options']], [1, 2])
        self.assertEqual(p['options'][1]['label'], 'No, disable external imports')
        self.assertTrue(p['block'][0].strip().startswith('Allow external CLAUDE.md'))
        self.assertLessEqual(len(p['block']), 10)

    def test_trust_prompt_is_found(self):
        p = studio.parse_terminal_prompt(TRUST_PROMPT_TEXT)
        self.assertIsNotNone(p)
        self.assertEqual(p['options'][0]['label'], 'Yes, I trust this folder')

    def test_plain_numbered_list_is_not_a_prompt(self):
        self.assertIsNone(studio.parse_terminal_prompt(PLAIN_LIST_TEXT))
        self.assertIsNone(studio.parse_terminal_prompt('没有任何选项的普通输出\n只是文字\n'))

    def test_signature_is_stable_and_changes_with_prompt(self):
        a = studio.parse_terminal_prompt(IMPORT_PROMPT_TEXT)['sig']
        self.assertEqual(a, studio.parse_terminal_prompt(IMPORT_PROMPT_TEXT + '\n\n')['sig'])
        self.assertNotEqual(a, studio.parse_terminal_prompt(TRUST_PROMPT_TEXT)['sig'])


class TerminalCardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t36-')
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-b', 'main'], cwd=self.repo, check=True, capture_output=True)
        self._home, self._ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=30_000_000)
        self.sock = isolate_tmux(self)
        studio._term_seen.clear()
        studio._term_pending.clear()
        self.addCleanup(studio._term_seen.clear)
        self.addCleanup(studio._term_pending.clear)
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示')
        self.work = base / 'work'
        self.work.mkdir()
        self.script = base / 'pane.sh'
        self.script.write_text(_SCRIPT)
        self.script.chmod(0o755)

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._home
        studio._cfg_cache['mtime'] = None
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._ov)
        self.tmp.cleanup()

    def _pane(self, prompt_text, mode=''):
        """在隔离 tmux 里开一个窗格，屏幕上是这段提示；返回 (窗格 id, 按键记录文件)。"""
        tag = uuid.uuid4().hex[:6]
        prompt = self.work / f'prompt-{tag}.txt'
        prompt.write_text(prompt_text)
        out = self.work / f'key-{tag}.txt'
        pane = subprocess.run(
            ['tmux', '-L', self.sock, 'new-session', '-d', '-s', 'test', '-P', '-F', '#{pane_id}',
             '-x', '120', '-y', '40', f'bash {self.script} {prompt} {out} {mode}'],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        time.sleep(0.4)     # 等 bash 把提示打印出来
        return pane, out

    def _camera(self, pane, state='running'):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, crew_role, state, pane, started_at, last_active, updated) '
            'VALUES("crew", ?, "s1", "风筝", "执行者", ?, ?, ?, ?, ?)',
            (self.film['id'], state, pane, time.time() - 120, time.time(), time.time()))
        self.conn.commit()
        return cur.lastrowid

    def _tick(self):
        studio.terminal_prompt_tick(self.conn, studio.alive_panes())

    def _cards(self, status='open'):
        out = []
        for r in studio.rows(self.conn, 'SELECT * FROM reports WHERE meta LIKE "%terminal_prompt%" ORDER BY id'):
            if status is None or r['status'] == status:
                out.append(r)
        return out

    def test_prompt_raises_one_card_and_repeats_nothing(self):
        pane, _ = self._pane(IMPORT_PROMPT_TEXT)
        self._camera(pane)
        self._tick()
        self._tick()
        cards = self._cards()
        self.assertEqual(len(cards), 1)
        r = cards[0]
        self.assertEqual(r['holder'], 'executive')
        self.assertEqual(json.loads(r['options']), ['1. Yes, allow external imports', '2. No, disable external imports'])
        self.assertIn('麻薯不替你选', r['text'])
        tp = studio.report_meta(r)['terminal_prompt']
        self.assertEqual(tp['pane'], pane)
        self.assertIn('窗格', tp['location'])
        ss = studio.seq_status(None, [r], None, [r])
        self.assertEqual(ss[0], 'terminal')

    def test_plain_output_raises_nothing(self):
        pane, _ = self._pane(PLAIN_LIST_TEXT)
        self._camera(pane)
        self._tick()
        self.assertEqual(self._cards(None), [])

    def test_answer_presses_the_digit_and_closes_card(self):
        pane, out = self._pane(IMPORT_PROMPT_TEXT)
        self._camera(pane)
        self._tick()
        r = self._cards()[0]
        res = studio.answer_report(self.conn, r['id'], None, '2. No, disable external imports')
        self.assertEqual(res['status'], 'answered')
        deadline = time.time() + 5
        while time.time() < deadline and not (out.exists() and out.read_text()):
            time.sleep(0.1)
        self.assertEqual(out.read_text(), '2')
        time.sleep(0.5)
        self._tick()                       # 屏幕已清空：卡片不再出，旧卡已经是 answered
        self.assertEqual(self._cards('open'), [])
        self.assertEqual(len(self._cards('answered')), 1)

    def test_answer_rejects_option_not_in_prompt(self):
        pane, _ = self._pane(IMPORT_PROMPT_TEXT)
        self._camera(pane)
        self._tick()
        r = self._cards()[0]
        with self.assertRaises(ValueError):
            studio.answer_report(self.conn, r['id'], None, '9. 不存在的选项')
        self.assertEqual(self._cards('open')[0]['id'], r['id'])     # 没结案

    def test_prompt_gone_closes_card(self):
        pane, _ = self._pane(IMPORT_PROMPT_TEXT)
        cid = self._camera(pane)
        self._tick()
        self.assertEqual(len(self._cards('open')), 1)
        # 用户在终端里把提示处理掉了：窗格换成普通输出
        subprocess.run(['tmux', '-L', self.sock, 'respawn-pane', '-k', '-t', pane,
                        'bash -c "echo 已在终端处理; sleep 60"'], capture_output=True)
        time.sleep(0.5)
        self._tick()
        self.assertEqual(self._cards('open'), [])
        self.assertEqual(self._cards('closed')[0]['answer'], '终端提示已消失（已在终端处理）')
        self.assertEqual(studio.camera(self.conn, cid)['state'], 'running')

    def test_muted_card_is_not_raised_again_while_prompt_stays(self):
        pane, _ = self._pane(IMPORT_PROMPT_TEXT)
        self._camera(pane)
        self._tick()
        r = self._cards()[0]
        studio.mute_report(self.conn, r['id'])
        self._tick()
        self._tick()
        self.assertEqual(self._cards('open'), [])
        self.assertEqual(len(self._cards(None)), 1)

    def test_unanswered_key_after_two_seconds_raises_again(self):
        pane, _ = self._pane(IMPORT_PROMPT_TEXT, mode='ignore')
        cid = self._camera(pane)
        self._tick()
        r = self._cards()[0]
        studio.answer_report(self.conn, r['id'], None, '1. Yes, allow external imports')
        sig = studio._term_pending[cid][0]
        studio._term_pending[cid] = (sig, time.time() - 3)      # 跳过两秒等待
        self._tick()
        opened = self._cards('open')
        self.assertEqual(len(opened), 1)
        self.assertNotEqual(opened[0]['id'], r['id'])          # 按了键但提示还在：重新出一张卡
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'answered')

    def test_restart_does_not_duplicate_open_card(self):
        pane, _ = self._pane(IMPORT_PROMPT_TEXT)
        self._camera(pane)
        self._tick()
        studio._term_seen.clear()          # 模拟服务重启：内存状态丢了，卡片还在库里
        self._tick()
        self.assertEqual(len(self._cards('open')), 1)

    def test_dead_pane_closes_card(self):
        pane, _ = self._pane(IMPORT_PROMPT_TEXT)
        self._camera(pane)
        self._tick()
        subprocess.run(['tmux', '-L', self.sock, 'kill-pane', '-t', pane], capture_output=True)
        time.sleep(0.3)
        self._tick()
        self.assertEqual(self._cards('open'), [])


if __name__ == '__main__':
    unittest.main()
