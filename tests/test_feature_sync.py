"""跨设备功能重号（11-29 caesar-games #495）：另一台机器开的功能随 git 拉到 .mashu/features/，本机数据库不认识，
new-feature 只按数据库取号又开了一个同号功能。改法：取号看 max(数据库, 文件夹)；发现文件夹里有、数据库没有的功能就登记并通知主脑；同号不同 key 告警。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
import studio  # noqa: E402


class FeatureSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-fsync-')
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=self.repo, check=True)
        self._orig_home = studio.HOME
        self._orig_overrides = dict(studio.CONFIG_OVERRIDES)
        studio.HOME = base / 'state'
        studio.HOME.mkdir()
        studio.CONFIG_OVERRIDES.update(notify=False)
        studio._FEATURE_DIR_SEEN.clear()
        self.conn = studio.db()
        self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')
        self.prod = dict(role='producer', name='麻薯', id=0)

    def tearDown(self):
        self.conn.close()
        studio.HOME = self._orig_home
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(self._orig_overrides)
        studio._FEATURE_DIR_SEEN.clear()
        self.tmp.cleanup()

    def _remote_feature(self, key, title, summary='另一台机器上开的'):
        d = studio.film_docs(self.film) / 'features' / key
        d.mkdir(parents=True)
        (d / 'state.json').write_text(json.dumps(dict(key=key, title=title, summary=summary, stages=[]), ensure_ascii=False))
        return d

    def _seqs(self):
        return {r['key']: dict(r) for r in studio.rows(self.conn, 'SELECT * FROM sequences WHERE film_id="demo"')}

    def _sys_msgs(self, like):
        return [r['text'] for r in studio.rows(self.conn, 'SELECT text FROM messages WHERE channel="assistant" AND text LIKE ?', f'%{like}%')]

    def test_new_feature_number_skips_folders_from_other_machine(self):
        f, k1, _ = studio.pitch(self.conn, 'demo', 'local-a', '本机第一个', by=self.prod)
        self.assertEqual(studio.seq_num(k1), 1)
        self._remote_feature('2-remote-x', '远端功能 X', '远端摘要 X')
        self._remote_feature('3-remote-y', '远端功能 Y')
        _, k4, _ = studio.pitch(self.conn, 'demo', 'local-b', '本机第二个', by=self.prod)
        self.assertEqual(studio.seq_num(k4), 4)                      # 不是 2
        seqs = self._seqs()
        self.assertEqual((seqs['2-remote-x']['num'], seqs['2-remote-x']['title'], seqs['2-remote-x']['brief']),
                         (2, '远端功能 X', '远端摘要 X'))
        self.assertIn('3-remote-y', seqs)
        msgs = self._sys_msgs('本机数据库没有的功能')
        self.assertEqual(len(msgs), 1)
        self.assertIn('#2 远端功能 X', msgs[0])
        self.assertFalse(studio.rows(self.conn, 'SELECT id FROM cameras WHERE seq_key IN ("2-remote-x","3-remote-y")'))  # 不派执行者

    def test_folder_without_state_still_reserves_number(self):
        (studio.film_docs(self.film) / 'features' / '9-half-pulled').mkdir(parents=True)
        self.assertEqual(studio.next_feature_num(self.conn, self.film), 10)
        studio.sync_feature_dirs(self.conn, self.film, force=True)
        self.assertNotIn('9-half-pulled', self._seqs())             # 没有 state.json 不登记

    def test_tick_path_imports_once_and_rescans_only_on_change(self):
        studio.ensure_film_docs(self.film)
        (studio.film_docs(self.film) / 'features').mkdir(parents=True, exist_ok=True)
        studio.sync_all_feature_dirs(self.conn)
        self._remote_feature('5-later', '后拉来的')
        self.assertEqual(studio.sync_feature_dirs(self.conn, self.film, force=True), ['5-later'])
        self.assertEqual(studio.sync_feature_dirs(self.conn, self.film), [])      # 目录没变：不重扫
        self.assertEqual(studio.sync_feature_dirs(self.conn, self.film, force=True), [])   # 已登记：不重复
        self.assertEqual(len(self._sys_msgs('本机数据库没有的功能')), 1)

    def test_same_number_different_key_warns_once(self):
        _, k1, _ = studio.pitch(self.conn, 'demo', 'local-a', '本机 #1', by=self.prod)
        self._remote_feature('1-remote-dup', '远端也叫 #1')
        studio.sync_feature_dirs(self.conn, self.film, force=True)
        studio.sync_feature_dirs(self.conn, self.film, force=True)
        warns = self._sys_msgs('都是 #1')
        self.assertEqual(len(warns), 1)
        self.assertIn(k1, warns[0])
        self.assertIn('1-remote-dup', warns[0])
        ev = studio.rows(self.conn, 'SELECT detail FROM events WHERE kind="seq-num-conflict"')
        self.assertEqual(len(ev), 1)
        self.assertEqual(json.loads(ev[0]['detail'])['num'], 1)


if __name__ == '__main__':
    unittest.main()
