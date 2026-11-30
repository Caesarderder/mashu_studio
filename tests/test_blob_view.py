"""测试 #24 图片打不开：/api/blob 的可见范围（viewable）。

报告里的截图两类被挡：项目 .cache 目录（点开头目录）、agent 截图草稿目录 ~/.gemini/antigravity-cli/brain（不在允许根里）。
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))

import server  # noqa: E402


class BlobViewable(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='blobview-')).resolve()
        self.home = self.tmp / 'fakehome'
        self.proj = self.tmp / 'proj'
        self.proj.mkdir(parents=True)
        films = [{'path': str(self.proj)}]
        self.p_films = mock.patch.object(server.studio, 'films', return_value=films)
        self.p_films.start()
        self.p_home = mock.patch('pathlib.Path.home', return_value=self.home)
        self.p_home.start()

    def tearDown(self):
        self.p_films.stop()
        self.p_home.stop()

    def _file(self, rel):
        p = self.tmp / rel if not Path(rel).is_absolute() else Path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'x')
        return p.resolve()

    def test_project_cache_image_is_viewable(self):
        p = self._file('proj/tidemark_camp/.cache/builda/place-yield.png')
        self.assertTrue(server.viewable(None, p))

    def test_secret_dot_dirs_stay_blocked(self):
        self.assertFalse(server.viewable(None, self._file('proj/.ssh/id_rsa')))
        self.assertFalse(server.viewable(None, self._file('proj/.git/config')))
        self.assertFalse(server.viewable(None, self._file('proj/.env')))
        self.assertFalse(server.viewable(None, self._file('proj/.cache/key.pem')))

    def test_agent_shot_images_viewable_other_files_not(self):
        brain = self.home / '.gemini' / 'antigravity-cli' / 'brain' / 'sess' / 'scratch'
        brain.mkdir(parents=True)
        self.assertTrue(server.viewable(None, self._file(str(brain / '844x390-build.png'))))
        self.assertFalse(server.viewable(None, self._file(str(brain / 'notes.txt'))))



if __name__ == '__main__':
    unittest.main()
