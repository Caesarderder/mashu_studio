"""网页归档按钮：任何未归档的会话都能归档（不再只限 done/blocked/idle/off）。"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ArchiveAnySessionTests(unittest.TestCase):
    def setUp(self):
        self.js = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')

    def test_sidebar_row_archive_button_not_limited_to_status_list(self):
        self.assertNotIn("['done', 'blocked', 'idle', 'off'].includes(k) ? `<button class=\"row-act\" data-cam=\"archive\"", self.js)
        self.assertIn("const act = s.hub ? '' : k !== 'archived' ? `<button class=\"row-act\" data-cam=\"archive\"", self.js)

    def test_session_detail_head_has_archive_button(self):
        self.assertIn('<button class="btn" data-cam="archive" data-ref="${esc(ref)}"', self.js)

    def test_backend_archive_accepts_any_state(self):
        studio = (ROOT / 'mashu' / 'studio.py').read_text(encoding='utf-8')
        self.assertIn("if action == 'archive':      # 任何状态都能归档", studio)


if __name__ == '__main__':
    unittest.main()
