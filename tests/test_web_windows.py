"""自由窗口（web/app.js）的布局计算，以及 /api/blob 给播放器用的分段传输。"""
import http.client
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))
import server  # noqa: E402
from test_web_layout import run_layout_harness  # noqa: E402


@unittest.skipUnless(shutil.which('node'), '没有 node')
class TestTiles(unittest.TestCase):
    def test_split_float_resize_and_remove_never_lose_a_view(self):
        res = run_layout_harness("""
        CORE_VIEWS.push('w1', 'w2', 'w3');
        const every = (l) => [...l.main, ...l.right, ...l.bottom, ...Object.values(l.tiles).flatMap((t) => t.tabs)].sort();
        const want = [...CORE_VIEWS].sort(), out = { lost: [], area: [] };
        // 每一步之后：每个视图恰好出现一次；格子铺满、不重叠；浮动窗口不在树里
        const check = (l, name) => {
          if (JSON.stringify(every(l)) !== JSON.stringify(want)) out.lost.push(name);
          const r = treeRects(l.tree).rects, sum = Object.values(r).reduce((a, x) => a + x.w * x.h, 0);
          const ids = ['main', ...Object.keys(l.tiles).filter((k) => !l.tiles[k].rect)].sort();
          if (Math.abs(sum - 1) > 0.01 || JSON.stringify(Object.keys(r).sort()) !== JSON.stringify(ids)) out.area.push(name);
          return l;
        };
        let l = check(normalizeLayout(null), '开始'); out.reset = { tree: l.tree, tiles: l.tiles, active: l.mainActive };
        l = check(layoutSplit(l, 'w1', 'main', 'right'), '右切');
        l = check(layoutSplit(l, 'w2', 't1', 'bottom'), '下切');
        l = check(layoutSplit(l, 'w3', 'main', 'left'), '左切'); out.tree = l.tree;
        const same = layoutSplit(l, 'w1', 't1', 'left'); out.alone = JSON.stringify(same.tree) === JSON.stringify(l.tree);
        l = check(layoutDock(l, 'notes', 't2'), '并进格子'); out.joined = l.tiles.t2;
        l = check(layoutFloat(l, 'w1', { x: 10, y: 10, w: 400, h: 300 }), '浮动'); out.float = Object.values(l.tiles).filter((t) => t.rect).length;
        l = check(treeResize(l, [], 1, 5), '拖过头'); out.min = Math.min(...Object.values(treeRects(l.tree).rects).map((r) => r.w));
        l = check(layoutDock(l, 'wall', 'right'), '停靠栏'); l = check(layoutSplit(l, 'chat', 'right', 'bottom'), '切停靠栏'); out.dock = l.right;
        l = check(layoutSwap(l, layoutSlotOf(l, 'chat')), '互换');
        for (const v of ['task', 'accounts', 'selfiter', 'notes', 'wall', 'w1', 'w2', 'w3', 'chat']) l = check(layoutDock(l, v, 't3' in l.tiles ? 't3' : Object.keys(l.tiles)[0]), `全拖进一格:${v}`);
        out.main = l.main.length;
        // 坏掉的存档：重复、不认识的格子、空格子、缺胳膊少腿的树，都能救回来
        l = check(normalizeLayout({ main: ['chat', 'chat'], tiles: { t1: { tabs: ['w1', 'chat'] }, t2: { tabs: [] }, bad: { tabs: ['w2'] } }, tree: { d: 'x', k: ['t1', 't1', 't9', { d: 'col', k: ['main'] }] } }), '坏存档');
        const gone = layoutRemove(l, 'w1'); out.removed = every(gone).includes('w1') || treeLeaves(normalizeLayout(gone).tree).length;
        process.stdout.write(JSON.stringify(out));
        """)
        self.assertEqual((res['lost'], res['area']), ([], []))
        self.assertEqual(res['reset'], {'tree': 'main', 'tiles': {}, 'active': 'task'})       # 默认就是原网页的一格
        self.assertEqual(res['tree']['k'][:2], ['t3', 'main'])
        self.assertEqual(res['tree']['k'][2]['d'], 'col')
        self.assertTrue(res['alone'])
        self.assertEqual(res['joined'], {'tabs': ['w2', 'notes'], 'active': 'notes'})
        self.assertEqual((res['float'], res['dock']), (1, []))
        self.assertGreater(res['min'], 0.05)
        self.assertEqual((res['main'], res['removed']), (1, 1))


class TestBlobRange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory(prefix='mashu-range-')
        cls.data = bytes(range(256)) * 4096                       # 1 MB，比一次读的块大
        cls.file = Path(cls.dir.name) / '片段 1.mp4'
        cls.file.write_bytes(cls.data)
        cls.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.patches = [patch.multiple(server.Handler, port=cls.port, token='fixture-token'), patch.object(server.studio, 'db'),
                       patch.object(server, 'viewable', return_value=True), patch.object(server, 'MAX_UPLOAD', 1000)]
        for p in cls.patches:
            p.start()
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for p in cls.patches:
            p.stop()
        cls.dir.cleanup()

    def get(self, **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            conn.request('GET', f'/api/blob?path={quote(str(self.file))}', headers={'X-Mashu-Token': 'fixture-token', **headers})
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            conn.close()

    def test_player_can_seek_and_large_media_is_streamed(self):
        n = len(self.data)
        status, h, body = self.get()                              # 超过上传上限的视频照样能播
        self.assertEqual((status, h['Accept-Ranges'], body == self.data), (200, 'bytes', True))
        for ask, lo, hi in (('bytes=0-1', 0, 1), (f'bytes={n - 5}-', n - 5, n - 1), ('bytes=-7', n - 7, n - 1), (f'bytes=300000-{n * 2}', 300000, n - 1)):
            status, r, body = self.get(Range=ask)
            self.assertEqual((status, r['Content-Range'], r['Content-Length']), (206, f'bytes {lo}-{hi}/{n}', str(hi - lo + 1)), ask)
            self.assertEqual(body, self.data[lo:hi + 1], ask)
        self.assertEqual(self.get(Range=f'bytes={n}-')[0], 416)
        for whole in ({'Range': 'bytes=0-1,5-6'}, {'Range': 'items=0-1'}, {'Range': 'bytes=-'}, {'Range': 'bytes=0-1', 'If-Range': '"old"'}):
            self.assertEqual(self.get(**whole)[0], 200, whole)    # 看不懂的、文件已经换过的：给整份
        self.assertEqual(self.get(**{'If-None-Match': h['ETag']})[0], 304)


if __name__ == '__main__':
    unittest.main()
