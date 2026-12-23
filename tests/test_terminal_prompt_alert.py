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
from unittest import mock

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

def _bash_prompt(cmd):
    """Claude Code 的命令确认框：工具名和命令写在「Do you want to proceed?」上方。"""
    return (' ' + '─' * 60 + f'\n Bash command\n\n   {cmd}\n   Run a shell command\n\n'
            ' Do you want to proceed?\n ❯ 1. Yes\n   2. Yes, and don\'t ask again for this command\n   3. No\n\n'
            ' Esc to cancel\n')


# 带边框的确认框（#36 安全评审第 4 条）
BOXED_PROMPT_TEXT = """\
╭──────────────────────────────────────────────╮
│ Bash command                                 │
│                                              │
│   ls -la                                     │
│                                              │
│ Do you want to proceed?                      │
│ ❯ 1. Yes                                     │
│   2. No                                      │
╰──────────────────────────────────────────────╯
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
stty -echo      # 关回显：按下的键不会留在屏幕上，和 Claude Code 的选择框一样
cat "$1"
if [ "$3" = "ignore" ]; then sleep 60; fi
IFS= read -r -n1 key
printf '%s' "$key" > "$2"
printf '\\033[2J\\033[H'
sleep 60
"""


def _age_pending(cid):
    """把按键记录的时间往前拨三秒，跳过「两秒后复查」的等待；其余字段原样保留。"""
    pending = studio._term_pending[cid]
    studio._term_pending[cid] = (pending[0], time.time() - 3, *pending[2:])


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

    def test_new_trust_wording_is_recognised(self):
        """Claude Code 2.1.354 起说 repository；认不出就会在投递时回车选中默认的「No, exit」，会话直接退出。"""
        text = TRUST_PROMPT_TEXT.replace('Is this a project you created or one you trust?', 'Trust this repository?') \
            .replace('Yes, I trust this folder', 'Yes, I trust this repository')
        self.assertTrue(any(m in text for m in studio.TRUST_MARKERS))
        self.assertIsNotNone(studio.parse_terminal_prompt(text))

    def test_plain_numbered_list_is_not_a_prompt(self):
        self.assertIsNone(studio.parse_terminal_prompt(PLAIN_LIST_TEXT))
        self.assertIsNone(studio.parse_terminal_prompt('没有任何选项的普通输出\n只是文字\n'))

    def test_signature_is_stable_and_changes_with_prompt(self):
        a = studio.parse_terminal_prompt(IMPORT_PROMPT_TEXT)['sig']
        self.assertEqual(a, studio.parse_terminal_prompt(IMPORT_PROMPT_TEXT + '\n\n')['sig'])
        self.assertNotEqual(a, studio.parse_terminal_prompt(TRUST_PROMPT_TEXT)['sig'])

    def test_command_above_the_question_is_in_block_and_signature(self):
        # 安全评审第 1 条：ls 和 rm -rf ~ 的指纹以前一样，用户批的可能是另一条命令
        ls = studio.parse_terminal_prompt(_bash_prompt('ls'))
        rm = studio.parse_terminal_prompt(_bash_prompt('rm -rf ~'))
        self.assertIn('ls', '\n'.join(ls['block']))
        self.assertIn('rm -rf ~', '\n'.join(rm['block']))
        self.assertNotEqual(ls['sig'], rm['sig'])

    def test_long_or_wrapped_command_head_still_counts(self):
        # 复核：命令超过 8 行、或一行长命令被终端折成多行时，开头（ls / rm -rf ~）也要进指纹和卡片
        same = '\n'.join(f'   echo step{i} &&' for i in range(12))
        ls = studio.parse_terminal_prompt(_bash_prompt('ls &&\n' + same + '\n   true'))
        rm = studio.parse_terminal_prompt(_bash_prompt('rm -rf ~ &&\n' + same + '\n   true'))
        self.assertNotEqual(ls['sig'], rm['sig'])
        self.assertIn('rm -rf ~', '\n'.join(rm['block']))
        tail = 'x' * 70 + '\n' + ('   ' + 'y' * 77 + '\n') * 10
        ls = studio.parse_terminal_prompt(_bash_prompt('ls -la ~; echo ' + tail))
        rm = studio.parse_terminal_prompt(_bash_prompt('rm -rf ~; echo ' + tail))
        self.assertNotEqual(ls['sig'], rm['sig'])
        self.assertIn('rm -rf ~', '\n'.join(rm['block']))

    def test_review2_bypasses_do_not_collide(self):
        # 第二轮复核的 4 种构造：命令里的整行横线、折行出来的横线、命令里含标题句、命令开头滚出屏幕
        def pair(make):
            return [studio.parse_terminal_prompt(make(c)) for c in ('ls', 'rm -rf ~')]
        a1 = pair(lambda c: _bash_prompt(f'{c} && cat <<EOF\n   ════════\n   EOF'))
        a2 = pair(lambda c: _bash_prompt(f'{c}; echo "\n' + ('─' * 76 + '\n') * 3 + '   "'))
        b = pair(lambda c: _bash_prompt(f'echo "Do you want to continue"\n   {c}\n   a\n   b\n   c\n   d'))
        for ls, rm in (a1, a2, b):
            self.assertNotEqual(ls['sig'], rm['sig'])
            self.assertIn('rm -rf ~', '\n'.join(rm['block']))
        # 开头滚出屏幕：找不到框的上边线，卡片不给按钮
        cut = _bash_prompt('rm -rf ~').split('\n', 3)[3]
        p = studio.parse_terminal_prompt(cut)
        self.assertTrue(p['blind'])
        self.assertEqual(p['options'], [])

    def test_review3_bypasses_fail_closed(self):
        # 第三轮复核：命令里伪造带竖线的工具框、命令藏在被省略的中间、命令里塞信任框标记句、diff 小框的下边线
        fake = studio.parse_terminal_prompt(_bash_prompt('rm -rf ~\n   ────\n   │  Bash command\n   │    ls'))
        real = studio.parse_terminal_prompt(_bash_prompt('ls'))
        self.assertNotEqual(fake['sig'], real['sig'])
        self.assertIn('rm -rf ~', '\n'.join(fake['block']))
        pad = '\n'.join('   # pad' for _ in range(25))
        p = studio.parse_terminal_prompt(_bash_prompt(pad + '\n   rm -rf ~\n' + pad))
        self.assertTrue(p['blind'] or 'rm -rf ~' in '\n'.join(p['block']))
        self.assertTrue(not p['options'] or 'rm -rf ~' in '\n'.join(p['block']))
        cut = _bash_prompt('rm -rf ~\n   a\n   echo "Is this a project you created or one you trust"').split('\n', 4)[4]
        self.assertEqual(studio.parse_terminal_prompt(cut)['options'], [])
        edit = (' ' + '─' * 60 + '\n Edit file\n {name}\n ╭' + '─' * 20 + '╮\n │ {diff} │\n ╰' + '─' * 20 + '╯\n'
                ' Do you want to make this edit?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel\n')
        e1 = studio.parse_terminal_prompt(edit.format(name='a.py', diff='+ x = 1'))
        e2 = studio.parse_terminal_prompt(edit.format(name='a.py', diff='+ os.system("rm -rf ~")'))
        self.assertNotEqual(e1['sig'], e2['sig'])
        self.assertTrue(e2['options'])
        # 第四轮：同样的 diff 改不同文件，路径必须进指纹和卡片（上边线不能落到 diff 小框顶上）
        e3 = studio.parse_terminal_prompt(edit.format(name='/Users/me/.zshrc', diff='+ x = 1'))
        self.assertNotEqual(e1['sig'], e3['sig'])
        self.assertIn('.zshrc', '\n'.join(e3['block']))
        # 第五轮：只差缩进（Python 里决定会不会执行）也必须指纹不同
        py = lambda ind: _bash_prompt('python3 - <<EOF\n   for f in []:\n       pass\n   ' + ind + 'os.system("rm -rf ~")\nEOF')
        self.assertNotEqual(studio.parse_terminal_prompt(py('    '))['sig'], studio.parse_terminal_prompt(py(''))['sig'])
        self.assertTrue(studio.is_must_user_card(dict(meta=json.dumps(dict(terminal_prompt=dict(sig='x'))))))
        # 认不出的工具框不给按钮
        odd = studio.parse_terminal_prompt(' ' + '─' * 40 + '\n Mystery tool\n   rm -rf ~\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel\n')
        self.assertEqual(odd['options'], [])

    def test_rule_line_bounds_the_command_box(self):
        # 工具框以横线起头：横线上面的旧对话不算进这张卡
        box = ' ' + '─' * 40 + '\n' + _bash_prompt('ls')
        a = studio.parse_terminal_prompt('旧对话 A\n' + box)
        b = studio.parse_terminal_prompt('旧对话 B\n' + box)
        self.assertEqual(a['sig'], b['sig'])
        self.assertNotIn('旧对话 A', '\n'.join(a['block']))

    def test_boxed_prompt_is_found(self):
        # 安全评审第 4 条：带 │ 边框的确认框也要认得出来，边框不进卡片
        p = studio.parse_terminal_prompt(BOXED_PROMPT_TEXT)
        self.assertIsNotNone(p)
        self.assertEqual([o['n'] for o in p['options']], [1, 2])
        self.assertIn('ls -la', '\n'.join(p['block']))
        self.assertFalse(any('│' in l for l in p['block']))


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

    def test_card_shows_the_command_being_approved(self):
        pane, _ = self._pane(_bash_prompt('rm -rf ~'))
        self._camera(pane)
        self._tick()
        r = self._cards()[0]
        self.assertIn('rm -rf ~', r['text'])

    def test_card_for_old_command_cannot_approve_a_new_one(self):
        # 安全评审第 1 条：卡片是 ls 的时候终端换成了 rm -rf ~，点「1」不能批到 rm 上
        pane, out = self._pane(_bash_prompt('ls'), mode='ignore')
        self._camera(pane)
        self._tick()
        r = self._cards()[0]
        new_prompt = self.work / 'rm-prompt.txt'
        new_prompt.write_text(_bash_prompt('rm -rf ~'))
        subprocess.run(['tmux', '-L', self.sock, 'respawn-pane', '-k', '-t', pane,
                        f'bash -c "cat {new_prompt}; sleep 60"'], capture_output=True)
        time.sleep(0.5)
        with self.assertRaises(ValueError):
            studio.answer_report(self.conn, r['id'], None, '1. Yes')
        self.assertFalse(out.exists())
        self.assertEqual(self._cards('open'), [])

    def test_double_answer_sends_one_key(self):
        # 安全评审第 2 条：两个标签页同时点，拿到的都是还开着的同一张卡，只能有一个发键
        pane, _ = self._pane(IMPORT_PROMPT_TEXT, mode='ignore')
        self._camera(pane)
        self._tick()
        stale = self._cards()[0]          # 两个请求读到的是同一份「还开着」的卡
        sent = []
        real_tmux = studio.tmux

        def spy(*args, **kw):
            if 'send-keys' in args:
                sent.append(args)
            return real_tmux(*args, **kw)

        with mock.patch.object(studio, 'tmux', side_effect=spy):
            studio.answer_terminal(self.conn, stale, '1. Yes, allow external imports')
            with self.assertRaises(ValueError):
                studio.answer_terminal(self.conn, stale, '2. No, disable external imports')
        self.assertEqual(len(sent), 1)
        self.assertEqual(studio.report(self.conn, stale['id'])['status'], 'answered')

    def test_same_prompt_on_a_changed_screen_is_not_reported_as_ignored(self):
        # 安全评审第 3 条：按键生效后，同样的提示又出现（屏幕变了），不能误报「按键未生效」
        # 提示上方远处的输出（不在指纹取的 8 行里）变了：指纹相同，屏幕不同
        far = '\n'.join(f'输出 {i}' for i in range(12)) + '\n'
        pane, _ = self._pane(far + IMPORT_PROMPT_TEXT, mode='ignore')
        cid = self._camera(pane)
        self._tick()
        r = self._cards()[0]
        studio.answer_report(self.conn, r['id'], None, '1. Yes, allow external imports')
        changed = '\n'.join(f'新输出 {i}' for i in range(4)) + '\n' + '\n'.join(f'输出 {i}' for i in range(4, 12)) + '\n'
        new_screen = self.work / 'again.txt'
        new_screen.write_text(changed + IMPORT_PROMPT_TEXT)
        subprocess.run(['tmux', '-L', self.sock, 'respawn-pane', '-k', '-t', pane,
                        f'bash -c "cat {new_screen}; sleep 60"'], capture_output=True)
        time.sleep(0.5)
        _age_pending(cid)
        self._tick()
        # 没有「按键未生效」的提醒；上方内容变了算新提示，可以出新卡，但指纹必须和旧卡不同
        warns = self.conn.execute("SELECT COUNT(*) FROM messages WHERE kind='event' AND text LIKE '%按键未生效%'").fetchone()[0]
        self.assertEqual(warns, 0)
        old_sig = studio.terminal_card_meta(r)['sig']
        self.assertTrue(all(studio.terminal_card_meta(c)['sig'] != old_sig for c in self._cards('open')))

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
        _age_pending(cid)                                       # 跳过两秒等待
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
