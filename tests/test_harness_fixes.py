"""测试 #23 轻量修复：只读状态文件不误拦、请示字数不算图片链接、点对点抄送不唤醒子脑、需求为空有提示。"""

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import studio  # noqa: E402

S = '.mashu/features/3-x/state.json'


class ProtectedStateTest(unittest.TestCase):
    def test_reads_pass(self):
        for cmd in (f'cat {S}', f'cat {S} 2>/dev/null; ls', f'jq .stages {S}',
                    f'python3 -c "import json;print(json.load(open(\'{S}\'))[\'title\'])"',
                    f'python3 -c "import json;d=json.load(open(\'{S}\'));print(json.dumps(d))" 2>&1 | head',
                    f'grep -n status {S} >/tmp/out.txt'):
            self.assertFalse(studio.writes_protected_state(cmd), cmd)

    def test_writes_blocked(self):
        for cmd in (f'echo x > {S}', f'echo x >> {S}', f'sed -i "" s/a/b/ {S}', f'cat a | tee {S}', f'cp /tmp/a {S}',
                    f'rm {S}', f'perl -pi -e s/a/b/ {S}',
                    f'python3 -c "open(\'{S}\',\'w\').write(\'{{}}\')"',
                    f'python3 -c "import json;json.dump({{}}, open(\'{S}\',\'w\'))"',
                    f'python3 -c "from pathlib import Path;Path(\'{S}\').write_text(\'x\')"'):
            self.assertTrue(studio.writes_protected_state(cmd), cmd)
        self.assertFalse(studio.writes_protected_state('echo x > other.json'))


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-t23h-')
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-b', 'main'], cwd=self.repo, check=True, capture_output=True)
        self._home, self._ov = studio.HOME, dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, default_session_budget=30_000_000, batch_seconds=0)
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示')

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._ov)
        self.tmp.cleanup()

    def _cam(self, role, key=None, pane='%9'):
        cur = self.conn.execute(
            'INSERT INTO cameras(role, film_id, seq_key, name, stage_no, state, pane, started_at, last_active, last_stop, updated) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?)', (role, 'demo', key, role, 1, 'idle', pane, 1.0, 10.0, 20.0, time.time()))
        self.conn.commit()
        return studio.camera(self.conn, cur.lastrowid)

    def test_ask_length_ignores_image_links(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'ui', '界面', session_budget='3000万')
        crew = self._cam('crew', key)
        imgs = '\n'.join(f'![第{i}页](/Users/someone/very/long/path/to/feature/docs/screenshot-{i}-with-a-long-name.jpg?v=1)' for i in range(6))
        self.assertGreater(len(imgs), studio.ASK_MAX_CHARS)
        res = studio.send_message(self.conn, crew, 'up', f'界面改好了，请看截图\n{imgs}', msg_type='ask', options=['确认', '还要改'])
        self.assertTrue(res)
        crew2 = self._cam('crew', studio.pitch(self.conn, 'demo', 'ui2', '界面2', session_budget='3000万')[1])
        with self.assertRaises(studio.MashuError) as cm:
            studio.send_message(self.conn, crew2, 'up', '这' * (studio.ASK_MAX_CHARS + 5), msg_type='ask')
        self.assertEqual(cm.exception.code, 'ask_too_long')

    def test_peer_cc_does_not_wake_or_launch_producer(self):
        f, a, _ = studio.pitch(self.conn, 'demo', 'a', 'A', session_budget='3000万')
        _, b, _ = studio.pitch(self.conn, 'demo', 'b', 'B', session_budget='3000万')
        self.conn.execute('UPDATE cameras SET state="ended"')
        self.conn.commit()
        ca, cb = self._cam('crew', a, '%1'), self._cam('crew', b, '%2')
        studio.send_peer_message(self.conn, ca, f, studio.find_seq(self.conn, f, b), '我改完接口了', fyi=True)
        pasted = []
        with mock.patch.object(studio, 'alive_panes', return_value={'%1', '%2'}), \
                mock.patch.object(studio, 'paste', side_effect=lambda p, t: pasted.append((p, t))), \
                mock.patch.object(studio, 'create_camera') as mk:
            studio.deliver(self.conn)       # 子脑不在线：不为抄送拉起子脑
            mk.assert_not_called()
            prod = self._cam('producer', None, '%3')
            with mock.patch.object(studio, 'alive_panes', return_value={'%1', '%2', '%3'}):
                studio.deliver(self.conn)   # 子脑在线：只有抄送也不打断
                self.assertEqual(pasted, [])
                studio.post(self.conn, 'executive', 'demo', 'chat', '用户：看下进度', target='producer:demo')
                studio.deliver(self.conn)   # 有正事要送时捎带一起送
        self.assertEqual(len(pasted), 1)
        self.assertEqual(pasted[0][0], prod['pane'])
        self.assertIn('我改完接口了', pasted[0][1])
        self.assertIn('看下进度', pasted[0][1])

    def test_empty_brief_says_so(self):
        with mock.patch.object(studio, 'request_crew', return_value=(None, None)) as rc:
            studio.pitch(self.conn, 'demo', 'film', '', title='参考某工程改进', session_budget='3000万')
        prompt = rc.call_args[0][3]
        self.assertIn('没写需求', prompt)
        self.assertIn('参考某工程改进', prompt)


if __name__ == '__main__':
    unittest.main()
