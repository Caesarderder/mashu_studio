import json
import pathlib
import shutil
import subprocess
import unittest


ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = ROOT / 'web' / 'app.js'
STYLE_CSS = ROOT / 'web' / 'style.css'

START = '// ---------- 待你处理卡片：待办条与卡号链接（纯函数，测试见 tests/test_web_pending_bar.py）----------'
END = '// ---------- 待你处理卡片结束 ----------'

# 测试桩：区域里只用到 MAIN 与 esc，其余是纯函数
STUBS = """
const MAIN = 'assistant';
function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
"""


def run_node(script_body):
    """在 Node 里截取 web/app.js 中的待办条纯函数区域并执行。"""
    src = APP_JS.read_text(encoding='utf-8')
    start = src.index(START)
    end = src.index(END)
    snippet = src[start:end]
    code = "'use strict';\n" + STUBS + snippet + "\n" + script_body
    proc = subprocess.run(['node', '-e', code], capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f'node 执行失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}')
    return json.loads(proc.stdout)


PENDING = [
    {'id': 1073, 'film_id': 'cysj', 'seq_key': '34-x', 'summary': '确认卡一'},
    {'id': 1080, 'film_id': None, 'seq_key': None, 'summary': '确认卡二'},
    {'id': 1103, 'film_id': 'caesar', 'seq_key': None, 'summary': '功能级卡'},
]


def harness(html, pending=PENDING):
    """对 html 调用 linkCardRefs，返回结果字符串。"""
    body = f"""
const list = {json.dumps(pending, ensure_ascii=False)};
const html = {json.dumps(html, ensure_ascii=False)};
const out = linkCardRefs(html, pendingCardMap(list));
console.log(JSON.stringify({{ out }}));
"""
    return run_node(body)['out']


class PendingCardTargetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('node'):
            raise unittest.SkipTest('需要 node 运行待办条纯函数测试')

    def test_seq_card_goes_to_sequence_channel_with_raised_focus(self):
        out = run_node("""
console.log(JSON.stringify(pendingCardTarget({ id: 1073, film_id: 'cysj', seq_key: '34-x' })));
""")
        self.assertEqual(out, {'ch': 'cysj/34-x', 'focus': 'raised-1073'})

    def test_film_card_goes_to_film_channel_with_card_focus(self):
        out = run_node("""
console.log(JSON.stringify(pendingCardTarget({ id: 1103, film_id: 'caesar', seq_key: null })));
""")
        self.assertEqual(out, {'ch': 'caesar', 'focus': 'card-1103'})

    def test_main_card_goes_to_main_channel(self):
        out = run_node("""
console.log(JSON.stringify(pendingCardTarget({ id: 1080, film_id: null, seq_key: null })));
""")
        self.assertEqual(out, {'ch': 'assistant', 'focus': 'card-1080'})


    def test_merged_card_jumps_to_open_head_else_itself(self):
        """cysj #2800：被并入的卡点卡号跳到头卡；头卡已不在待处理里就跳它自己。"""
        out = run_node("""
const head = { id: 2789, film_id: 'cysj', seq_key: null };
const m = { id: 2790, film_id: 'cysj', seq_key: null, merged_into: 2789 };
console.log(JSON.stringify([pendingCardTarget(m, pendingCardMap([head, m])), pendingCardTarget(m, pendingCardMap([m]))]));
""")
        self.assertEqual(out, [{'ch': 'cysj', 'focus': 'card-2789'}, {'ch': 'cysj', 'focus': 'card-2790'}])

class LinkCardRefsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('node'):
            raise unittest.SkipTest('需要 node 运行待办条纯函数测试')

    def test_pending_ids_become_links_and_others_stay_plain(self):
        out = harness('<p>两张确认卡还等你：#1073、#1080；#1999 不在待办里</p>')
        self.assertIn('<a class="card-ref" data-go="cysj/34-x" data-focus="raised-1073"', out)
        self.assertIn('data-go="assistant" data-focus="card-1080"', out)
        self.assertIn('>#1073</a>、', out)
        self.assertIn('；#1999 不在待办里', out)
        self.assertEqual(out.count('class="card-ref"'), 2)

    def test_ids_inside_code_pre_and_links_are_untouched(self):
        html = '<code>#1073</code><pre><code>#1080</code></pre><a class="md-a" href="x">#1073</a><button>#1080</button>'
        self.assertEqual(harness(html), html)

    def test_entities_and_longer_numbers_are_not_touched(self):
        html = '&#1073; 1073x #10735 abc#1073'
        self.assertEqual(harness(html), html)

    def test_no_pending_cards_returns_html_unchanged(self):
        html = '<p>#1073 还在</p>'
        self.assertEqual(harness(html, pending=[]), html)

    def test_link_text_and_title_escape_summary(self):
        out = harness('<p>#1080</p>', pending=[{'id': 1080, 'film_id': None, 'seq_key': None, 'summary': '<b>x</b>"'}])
        self.assertIn('title="待你处理：&lt;b&gt;x&lt;/b&gt;&quot;"', out)
        self.assertNotIn('<b>x</b>', out)

    def test_leading_hash_at_start_of_text_is_linked(self):
        out = harness('#1080 是卡')
        self.assertTrue(out.startswith('<a class="card-ref"'))


class StaticWebTests(unittest.TestCase):
    def test_pending_bar_item_shows_card_number_and_seq_aware_target(self):
        src = APP_JS.read_text(encoding='utf-8')
        self.assertIn('<span class="pb-id">#${r.id}</span>', src)
        self.assertIn('const t = pendingCardTarget(r);', src)
        self.assertIn('mdCardRefs(text, m.sender)', src)

    def test_css_has_card_ref_and_pb_id_rules(self):
        css = STYLE_CSS.read_text(encoding='utf-8')
        self.assertIn('.card-ref {', css)
        self.assertIn('.pb-id {', css)


if __name__ == '__main__':
    unittest.main()
