import json
import pathlib
import shutil
import subprocess
import unittest


ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = ROOT / 'web' / 'app.js'
STYLE_CSS = ROOT / 'web' / 'style.css'


def run_md_harness(cases):
    """在 Node.js 里直接加载 web/app.js 的真实渲染工具段并执行测试。"""
    src = APP_JS.read_text(encoding='utf-8')
    start_icons = src.index('const ICONS = {')
    end_md = src.index('function hue(name)')
    snippet = src[start_icons:end_md]

    script = (
        "'use strict';\n"
        "const TOKEN = 'test-token';\n"
        + snippet
        + "\nconst cases = JSON.parse(process.argv[1]);\n"
        "const out = cases.map((c) => {\n"
        "  if (c.fn === 'md') return md(c.input);\n"
        "  if (c.fn === 'parseLocalTarget') return parseLocalTarget(c.input);\n"
        "  if (c.fn === 'resolveRelPath') return resolveRelPath(c.base, c.rel);\n"
        "  if (c.fn === 'bareImages') return bareImages(c.input);\n"
        "  throw new Error('unknown fn: ' + c.fn);\n"
        "});\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run(
        ['node', '-e', script, json.dumps(cases)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise AssertionError(f'node 执行失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}')
    return json.loads(proc.stdout)


class WebMarkdownLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('node'):
            raise unittest.SkipTest('需要 node 运行前端 Markdown 渲染测试')

    def test_app_js_syntax(self):
        proc = subprocess.run(['node', '--check', str(APP_JS)], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, f'web/app.js 语法错误:\n{proc.stderr}')

    def test_file_url_and_screenshot_message(self):
        msg = (
            '### 一、核心产出文档\n\n'
            '- **评审报告**：[review-2026-11-29.md](file:///Users/hortor/workspace2/caesar_games/caesar_engine/docs/engine/review-2026-11-29.md)\n'
            '- **架构与路线图同步**：'
            '[architecture.md](file:///Users/hortor/workspace2/caesar_games/caesar_engine/docs/engine/architecture.md)、'
            '[roadmap.md](file:///Users/hortor/workspace2/caesar_games/caesar_engine/docs/engine/roadmap.md)、'
            '[review-2026-11-29.md §8](file:///Users/hortor/workspace2/caesar_games/caesar_engine/docs/engine/review-2026-11-29.md#L557-L570)\n'
        )
        [html] = run_md_harness([{'fn': 'md', 'input': msg}])
        self.assertNotIn('(file:///', html)
        self.assertNotIn('[review-2026-11-29.md]', html)
        self.assertEqual(html.count('class="md-file"'), 4)
        self.assertIn(
            'data-reveal="/Users/hortor/workspace2/caesar_games/caesar_engine/docs/engine/review-2026-11-29.md"',
            html,
        )
        # 带 #L557-L570 的链接：data-reveal 剥离行号避免 404，title 保留行号
        self.assertNotIn('review-2026-11-29.md#L557-L570"', html.replace('title="', 'TITLE=').split('TITLE=')[0])
        self.assertIn('review-2026-11-29.md#L557-L570', html)
        self.assertIn('<span class="md-file-t">review-2026-11-29.md §8</span>', html)

    def test_percent_encoded_and_hash_in_filename(self):
        cases = [
            {
                'fn': 'parseLocalTarget',
                'input': 'file:///Users/hortor/dir/App-%E6%B8%B8%E6%88%8F%EF%BC%88%231216%EF%BC%89-%E6%B5%8B%E8%AF%95%E6%8A%A5%E5%91%8A.zip',
            },
            {
                'fn': 'parseLocalTarget',
                'input': 'file:///Users/hortor/dir/App-%231216.md#L10-L20',
            },
            {
                'fn': 'parseLocalTarget',
                'input': '/Users/hortor/dir/App-游戏管家（#1216）-测试报告.zip',
            },
            {
                'fn': 'parseLocalTarget',
                'input': 'file://localhost/Users/hortor/docs/notes.md#section-1.2',
            },
            {
                'fn': 'parseLocalTarget',
                'input': '~/docs/plan.md#L42',
            },
            {
                'fn': 'parseLocalTarget',
                'input': 'https://example.com/a.md',
            },
        ]
        res = run_md_harness(cases)
        self.assertEqual(res[0], {'path': '/Users/hortor/dir/App-游戏（#1216）-测试报告.zip', 'hash': ''})
        self.assertEqual(res[1], {'path': '/Users/hortor/dir/App-#1216.md', 'hash': '#L10-L20'})
        self.assertEqual(res[2], {'path': '/Users/hortor/dir/App-游戏管家（#1216）-测试报告.zip', 'hash': ''})
        self.assertEqual(res[3], {'path': '/Users/hortor/docs/notes.md', 'hash': '#section-1.2'})
        self.assertEqual(res[4], {'path': '~/docs/plan.md', 'hash': '#L42'})
        self.assertIsNone(res[5])

    def test_inline_code_bold_http_relative_and_xss(self):
        cases = [
            # 行内代码中的链接不能被转换成 <a>
            {'fn': 'md', 'input': '示例：`[notes.md](file:///tmp/notes.md)` 与 `[site](https://example.com)`'},
            # 链接文字内带行内代码与加粗
            {'fn': 'md', 'input': '修改 [`app.js`](file:///Users/hortor/web/app.js) 和 [**文档**](https://example.com/a_(b)?x=1&y=2 "A & B")'},
            # 相对文档链接（带锚点）
            {'fn': 'md', 'input': '见 [上报流程](../workflows/report-flow.md#gate)'},
            # file:// 图片与非链接中文括号文本
            {'fn': 'md', 'input': '![图](file:///tmp/shot.png) 和 [状态](进行中)'},
            # 尖括号自动链接与文件夹链接
            {'fn': 'md', 'input': '<https://example.com/doc> 和 [web 目录](file:///Users/hortor/web/)'},
            # XSS 防护：禁止 javascript:/data:，标签必须保持转义
            {'fn': 'md', 'input': '[bad](javascript:alert(1)) [<img src=x onerror=1>](https://example.com)'},
        ]
        res = run_md_harness(cases)
        # 1. 行内代码保持原样
        self.assertIn('<code>[notes.md](file:///tmp/notes.md)</code>', res[0])
        self.assertNotIn('<a ', res[0])
        # 2. 链接内 code 与 bold，以及带括号和 title 的 URL
        self.assertIn('<span class="md-file-t"><code>app.js</code></span>', res[1])
        self.assertIn('class="md-a"', res[1])
        self.assertIn('href="https://example.com/a_(b)?x=1&amp;y=2"', res[1])
        self.assertIn('title="A &amp; B"', res[1])
        self.assertIn('><b>文档</b></a>', res[1])
        # 3. 相对文档链接剥离 #gate 作为 data-md-link
        self.assertIn('class="md-link"', res[2])
        self.assertIn('data-md-link="../workflows/report-flow.md"', res[2])
        self.assertIn('title="../workflows/report-flow.md#gate"', res[2])
        # 4. file:// 图片渲染为 img-wrap，中文 [状态](进行中) 不误伤
        self.assertIn('class="img-wrap"', res[3])
        self.assertIn('data-img="/tmp/shot.png"', res[3])
        self.assertIn('[状态](进行中)', res[3])
        # 5. 尖括号自动链接与目录链接
        self.assertIn('href="https://example.com/doc"', res[4])
        self.assertIn('<span class="md-file" data-reveal="/Users/hortor/web/"', res[4])
        # 6. XSS 防护：javascript: 保持纯文本、HTML 标签保持转义
        self.assertIn('[bad](javascript:alert(1))', res[5])
        self.assertNotIn('href="javascript:', res[5])
        self.assertEqual(res[5].count('<a '), 1)
        self.assertIn('&lt;img src=x onerror=1&gt;', res[5])
        self.assertNotIn('<img ', res[5])

    def test_table_and_nested_brackets_and_autolink_file(self):
        md_text = (
            '| 文档 | 链接 |\n'
            '| --- | --- |\n'
            '| 评审 [v1] | [review [2026].md](file:///Users/hortor/docs/review.md#L10-L20) |\n'
            '| 自动链接 | <file:///Users/hortor/docs/index.md> |\n'
        )
        [html] = run_md_harness([{'fn': 'md', 'input': md_text}])
        self.assertIn('<div class="md-table">', html)
        self.assertEqual(html.count('class="md-file"'), 2)
        self.assertIn('<span class="md-file-t">review [2026].md</span>', html)
        self.assertIn('data-reveal="/Users/hortor/docs/review.md"', html)
        self.assertIn('data-reveal="/Users/hortor/docs/index.md"', html)

    def test_bare_images_and_resolve_rel_path(self):
        cases = [
            {'fn': 'bareImages', 'input': '![a](file:///tmp/one.png) 另外 /tmp/one.png 和 /tmp/two.png'},
            {'fn': 'resolveRelPath', 'base': '/a/b/docs/indexes/', 'rel': '../workflows/report-flow.md'},
            {'fn': 'resolveRelPath', 'base': 'docs/indexes/', 'rel': '../workflows/report-flow.md'},
        ]
        res = run_md_harness(cases)
        self.assertEqual(res[0], ['/tmp/two.png'])
        self.assertEqual(res[1], '/a/b/docs/workflows/report-flow.md')
        self.assertEqual(res[2], 'docs/workflows/report-flow.md')

    def test_style_css_defines_link_classes(self):
        css = STYLE_CSS.read_text(encoding='utf-8')
        for token in ('.md-a, .md-link', '.md-file', '.md-file .md-file-ic', '.md-file .md-file-t', '.msg.me .bubble .md-a'):
            self.assertIn(token, css)


if __name__ == '__main__':
    unittest.main()
