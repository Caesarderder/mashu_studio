"""AI 看过的图片列表（#32）：解析器收集 Read / ImageView 的图片路径，实时气泡与回复下方共用一排横向缩略图。

  python3 -m unittest tests.test_viewed_images -v
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_studio import Base, studio  # noqa: E402
import live_parsers as lp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
APP_JS = ROOT / 'web' / 'app.js'
STYLE_CSS = ROOT / 'web' / 'style.css'


class ImagePathHelpers(unittest.TestCase):
    def test_image_file_path_accepts_only_absolute_image_paths(self):
        self.assertEqual(lp.image_file_path('/a/b/shot.PNG'), '/a/b/shot.PNG')
        self.assertEqual(lp.image_file_path('file:///a/b/c.jpeg'), '/a/b/c.jpeg')
        self.assertEqual(lp.image_file_path('/a/b/literal%20name.png'), '/a/b/literal%20name.png')
        self.assertEqual(lp.image_file_path('/a/b/readme.md'), '')
        self.assertEqual(lp.image_file_path('relative/x.png'), '')
        self.assertEqual(lp.image_file_path(None), '')

    def test_collect_images_dedupes_keeps_order_and_skips_errors(self):
        tools = [
            dict(name='Read', detail='a.png', state='done', img='/x/a.png'),
            dict(name='Bash', detail='ls', state='done'),
            dict(name='Read', detail='b.jpg', state='error', img='/x/b.jpg'),
            dict(name='Read', detail='a.png', state='done', img='/x/a.png'),
            dict(name='Read', detail='c.webp', state='doing', img='/x/c.webp'),
        ]
        self.assertEqual(lp.collect_images(tools), ['/x/a.png', '/x/c.webp'])

    def test_collect_images_caps_at_limit(self):
        tools = [dict(name='Read', state='done', img=f'/x/{i}.png') for i in range(lp.IMAGES_LIMIT + 5)]
        self.assertEqual(len(lp.collect_images(tools)), lp.IMAGES_LIMIT)

    def test_codex_image_view_carries_full_path(self):
        td = lp._codex_item_completed_tool({
            'type': 'ImageView', 'path': 'file:///Users/x/%E6%88%AA%E5%9B%BE.jpg', 'id': 'iv1',
        }, 1.0, 2.0)
        self.assertEqual(td['name'], 'Read')
        self.assertEqual(td['detail'], '截图.jpg')
        self.assertEqual(td['img'], '/Users/x/截图.jpg')

    def test_codex_turn_collects_image_views(self):
        entries = [
            {'timestamp': '2026-12-02T10:00:00Z', 'type': 'event_msg', 'payload': {'type': 'task_started'}},
            {'timestamp': '2026-12-02T10:00:01Z', 'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                'type': 'ImageView', 'path': '/Users/x/one.png', 'id': 'i1'}}},
            {'timestamp': '2026-12-02T10:00:02Z', 'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                'type': 'ImageView', 'path': '/Users/x/two.jpg', 'id': 'i2'}}},
            {'timestamp': '2026-12-02T10:00:03Z', 'type': 'event_msg', 'payload': {'type': 'task_complete'}},
        ]
        res = lp.parse_codex_entries(entries, now=time.time())
        self.assertEqual(res['images'], ['/Users/x/one.png', '/Users/x/two.jpg'])

    def test_empty_detail_has_images_key(self):
        self.assertEqual(lp.empty_detail()['images'], [])


class ClaudeTurnImages(Base):
    """Claude：session_detail 只收这一轮（最后一条用户文字之后）的 Read 图片。"""

    def _line(self, obj):
        return json.dumps(obj, ensure_ascii=False)

    def test_session_detail_images_are_turn_scoped(self):
        home = studio.HOME
        home.mkdir(parents=True, exist_ok=True)
        proj_root = self.tmp / 'claude-projects'
        saved = studio.CLAUDE_PROJECTS
        studio.CLAUDE_PROJECTS = proj_root
        self.addCleanup(setattr, studio, 'CLAUDE_PROJECTS', saved)
        sid = 'sid-viewed-images'
        d = proj_root / re.sub(r'[^A-Za-z0-9]', '-', str(home))
        d.mkdir(parents=True)
        ts = '2026-12-02T10:00:{:02d}Z'
        rows = [
            {'type': 'user', 'timestamp': ts.format(0), 'message': {'content': '旧的一轮'}},
            {'type': 'assistant', 'timestamp': ts.format(1), 'message': {'id': 'old', 'content': [
                {'type': 'tool_use', 'id': 'told', 'name': 'Read', 'input': {'file_path': '/Users/x/old.png'}}]}},
            {'type': 'user', 'timestamp': ts.format(2), 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'told', 'content': 'ok'}]}},
            {'type': 'user', 'timestamp': ts.format(3), 'message': {'content': '看下两张图'}},
            {'type': 'assistant', 'timestamp': ts.format(4), 'message': {'id': 'm1', 'content': [
                {'type': 'tool_use', 'id': 't1', 'name': 'Read', 'input': {'file_path': '/Users/x/a.png'}}]}},
            {'type': 'user', 'timestamp': ts.format(5), 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 't1', 'content': 'ok'}]}},
            {'type': 'assistant', 'timestamp': ts.format(6), 'message': {'id': 'm2', 'content': [
                {'type': 'tool_use', 'id': 't2', 'name': 'Read', 'input': {'file_path': '/Users/x/b.jpg'}}]}},
            {'type': 'user', 'timestamp': ts.format(7), 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 't2', 'content': 'boom', 'is_error': True}]}},
            {'type': 'assistant', 'timestamp': ts.format(8), 'message': {'id': 'm3', 'content': [
                {'type': 'tool_use', 'id': 't3', 'name': 'Read', 'input': {'file_path': '/Users/x/notes.md'}}]}},
            {'type': 'user', 'timestamp': ts.format(9), 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 't3', 'content': 'ok'}]}},
            {'type': 'assistant', 'timestamp': ts.format(10), 'message': {'id': 'm4', 'content': [
                {'type': 'tool_use', 'id': 't4', 'name': 'Read', 'input': {'file_path': '/Users/x/a.png'}}]}},
            {'type': 'user', 'timestamp': ts.format(11), 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 't4', 'content': 'ok'}]}},
            {'type': 'assistant', 'timestamp': ts.format(12), 'message': {'id': 'm5', 'content': [
                {'type': 'text', 'text': '看完了'}]}},
        ]
        (d / f'{sid}.jsonl').write_text('\n'.join(self._line(r) for r in rows) + '\n', encoding='utf-8')
        self.conn.execute("INSERT INTO cameras(role, film_id, seq_key, name, state, prompt, claude_sid, updated) "
                          "VALUES('assistant', NULL, NULL, '主脑', 'idle', '', ?, ?)", (sid, time.time()))
        self.conn.commit()
        cam = studio.camera(self.conn, self.conn.execute('SELECT MAX(id) n FROM cameras').fetchone()[0])
        det = studio.session_detail(self.conn, cam)
        # 旧一轮的 old.png 不算；b.jpg 读失败不算；notes.md 不是图片不算；a.png 重复只出现一次
        self.assertEqual(det['images'], ['/Users/x/a.png'])
        # 工具列表里的 Read 仍然是文件名，不因为带了图片路径而变
        read_tools = [t for t in det['tools'] if t['name'] == 'Read']
        self.assertTrue(all('/' not in (t.get('detail') or '') for t in read_tools))


class PersistReplyImages(Base):
    """回复入库时带上 images；旧库（没有该列的历史行）和没有图的回复都不出错。"""

    def test_migration_adds_images_column_and_post_round_trips(self):
        cols = {r[1] for r in self.conn.execute('PRAGMA table_info(messages)')}
        self.assertIn('images', cols)
        mid = studio.post(self.conn, 'assistant', 'assistant', 'reply', '看完了',
                          images=['/Users/x/a.png', '/Users/x/a.png', '/Users/x/b.jpg'])
        row = self.conn.execute('SELECT images FROM messages WHERE id=?', (mid,)).fetchone()
        self.assertEqual(json.loads(row['images']), ['/Users/x/a.png', '/Users/x/b.jpg'])
        mid2 = studio.post(self.conn, 'assistant', 'assistant', 'reply', '没有图')
        self.assertIsNone(self.conn.execute('SELECT images FROM messages WHERE id=?', (mid2,)).fetchone()['images'])

    def test_temp_images_are_copied_into_uploads(self):
        tmp_img = Path('/tmp') / f'mashu-viewed-{os.getpid()}-{id(self)}.png'
        tmp_img.write_bytes(b'\x89PNG\r\n\x1a\n')
        self.addCleanup(lambda: tmp_img.unlink(missing_ok=True))
        mid = studio.post(self.conn, 'assistant', 'assistant', 'reply', '截图', images=[str(tmp_img)])
        stored = json.loads(self.conn.execute('SELECT images FROM messages WHERE id=?', (mid,)).fetchone()['images'])
        self.assertEqual(len(stored), 1)
        self.assertNotEqual(stored[0], str(tmp_img))
        self.assertTrue(Path(stored[0]).is_file())
        self.assertIn(str(studio.HOME / 'uploads'), stored[0])
        shutil.rmtree(studio.HOME / 'uploads', ignore_errors=True)

    def test_turn_images_of_follows_provider_branch(self):
        """非 Claude 平台走 live_detail_of，Claude 走 session_detail；取不到就是空列表。"""
        saved_sd, saved_ld = studio.session_detail, studio.live_detail_of
        self.addCleanup(setattr, studio, 'session_detail', saved_sd)
        self.addCleanup(setattr, studio, 'live_detail_of', saved_ld)
        studio.session_detail = lambda conn, c: {'images': ['/x/claude.png']}
        studio.live_detail_of = lambda conn, c: {'images': ['/x/codex.png']}
        cam = dict(id=1)
        saved_prov = studio.cam_provider
        self.addCleanup(setattr, studio, 'cam_provider', saved_prov)
        studio.cam_provider = lambda conn, c: 'claude'
        self.assertEqual(studio.turn_images_of(self.conn, cam), ['/x/claude.png'])
        studio.cam_provider = lambda conn, c: 'codex'
        self.assertEqual(studio.turn_images_of(self.conn, cam), ['/x/codex.png'])
        self.assertEqual(studio.turn_images_of(self.conn, None), [])


class InterruptKeepsImages(Base):
    """打断一轮时，已经写出来的半截回复也带上这一轮读过的图（去重、保序）。"""

    def test_interrupted_partial_reply_carries_turn_images(self):
        now = time.time()
        self.conn.execute("INSERT INTO cameras(role, film_id, seq_key, name, state, prompt, claude_sid, pane, last_active, last_stop, updated) "
                          "VALUES('assistant', NULL, NULL, '主脑', 'busy', '', 'sid-int', '%9', ?, 0, ?)", (now, now))
        self.conn.commit()
        cam = studio.camera(self.conn, self.conn.execute('SELECT MAX(id) n FROM cameras').fetchone()[0])
        saved = {k: getattr(studio, k) for k in ('alive_panes', 'tmux', 'turn_progress_of', 'session_detail', 'cam_provider')}
        for k in saved:
            self.addCleanup(setattr, studio, k, saved[k])
        studio.alive_panes = lambda: {'%9'}
        studio.tmux = lambda *a, **k: ''
        studio.turn_progress_of = lambda conn, c, tail=256_000: ('看了两张图，正在比较', '')
        studio.cam_provider = lambda conn, c: 'claude'
        studio.session_detail = lambda conn, c: {'images': ['/Users/x/half.png', '/Users/x/half.png', '/Users/x/b.jpg']}
        res = studio.interrupt(self.conn, cam, by='测试')
        self.assertIn('已打断', res)
        row = self.conn.execute("SELECT text, images FROM messages WHERE kind='reply' AND text LIKE '%这一轮被打断%' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(row, '打断后应写出半截回复')
        self.assertIn('比较', row['text'])
        self.assertEqual(json.loads(row['images']), ['/Users/x/half.png', '/Users/x/b.jpg'])


class WebStripMarkup(unittest.TestCase):
    """前端：横向缩略图条的数据解析与结构（在 Node 里执行 web/app.js 的真实函数）。"""

    def run_node(self, body):
        src = APP_JS.read_text(encoding='utf-8')
        start = src.index('// 这一轮 AI 读过的图（消息')
        end = src.index('function liveHtml(l) {')
        stubs = ("const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/\"/g, '&quot;').replace(/</g, '&lt;');\n"
                 "const baseName = (p) => String(p).split('/').pop();\n"
                 "const blobUrl = (p) => 'blob:' + p;\n"
                 "function imgHtml(p, alt) { return `<a class=\"img-wrap\" data-img=\"${esc(p)}\"><img class=\"md-img\" src=\"${esc(blobUrl(p))}\" alt=\"${esc(alt || baseName(p))}\"></a>`; }\n")
        code = "'use strict';\n" + stubs + src[start:end] + "\n" + body
        proc = subprocess.run(['node', '-e', code], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)
        return proc.stdout

    def test_images_of_parses_array_and_json_string(self):
        out = self.run_node(
            "console.log(JSON.stringify([imagesOf({images: ['/a.png']}), imagesOf({images: '[\"/b.jpg\"]'}),"
            " imagesOf({images: null}), imagesOf({images: 'not json'}), imagesOf(undefined)]));")
        self.assertEqual(json.loads(out), [['/a.png'], ['/b.jpg'], [], [], []])

    def test_strip_is_empty_without_images_and_lists_all_thumbnails(self):
        out = self.run_node(
            "console.log(JSON.stringify([imgStripHtml([]), imgStripHtml(undefined),"
            " (imgStripHtml(['/a.png', '/b.jpg', ''], 'lv-imgs').match(/data-img=\"[^\"]+\"/g) || []).length,"
            " imgStripHtml(['/a.png'], 'lv-imgs').startsWith('<div class=\"img-strip lv-imgs\"')]));")
        self.assertEqual(json.loads(out), ['', '', 2, True])

    def test_legacy_encoded_thumbnail_retries_only_once(self):
        src = APP_JS.read_text(encoding='utf-8')
        start = src.index("document.addEventListener('error',")
        end = src.index("document.addEventListener('click',", start)
        out = self.run_node(r'''
let onError;
const document = { addEventListener: (_, callback) => { onError = callback; } };
''' + src[start:end] + r'''
const encoded = '/uploads/%E6%88%AA%E5%9B%BE.png';
const broken = [];
const wrap = { dataset: { img: encoded, name: baseName(encoded) },
  closest: (selector) => selector === '.img-strip', classList: { add: (name) => broken.push(name) } };
const img = { dataset: {}, classList: { contains: () => true }, closest: () => wrap };
const event = { target: img };
onError(event);
const repaired = [img.src, wrap.dataset.img, wrap.dataset.name, img.alt, broken.length];
onError(event);
console.log(JSON.stringify([repaired, broken]));
''')
        self.assertEqual(json.loads(out), [
            ['blob:/uploads/截图.png', '/uploads/截图.png', '截图.png', '截图.png', 0], ['broken'],
        ])


class WebStripStyles(unittest.TestCase):
    def test_strip_scrolls_horizontally_without_wrapping(self):
        css = STYLE_CSS.read_text(encoding='utf-8')
        m = re.search(r'\.img-strip \{([^}]*)\}', css)
        self.assertIsNotNone(m, '缺少 .img-strip 样式')
        rule = m.group(1)
        self.assertIn('overflow-x: auto', rule)
        self.assertIn('display: flex', rule)
        self.assertNotIn('flex-wrap', rule)
        self.assertRegex(css, r'\.img-strip \.img-wrap \{[^}]*width: 56px')


if __name__ == '__main__':
    unittest.main()
