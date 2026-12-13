"""会话鉴权告警只识别终端报错，不能把工具输出或回复当成模型故障。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import studio


class HealthAuthTests(unittest.TestCase):
    def setUp(self):
        self.camera = dict(id=11, pane='%11', started_at=1, last_active=10, last_stop=0,
                           health=None, health_note=None, film_id='demo', seq_key='5-ui', name='遇见')
        mocks = patch.multiple(studio, _health_tick=[0], _health_seen={}, _health_retry={})
        mocks.start()
        self.addCleanup(mocks.stop)
        for name in ('rows', 'alive_panes', 'screen', 'transcript_mtime', 'camera_title',
                     'set_health', 'health_alert', 'paste'):
            mock = patch.object(studio, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.rows.return_value = [self.camera]
        self.alive_panes.return_value = {'%11'}
        self.transcript_mtime.return_value = 10

    def test_tool_and_reply_do_not_alert_or_retry(self):
        self.screen.return_value = (
            '  └ Failed to authenticate. API Error: 401 Invalid credentials\n'
            '• 截图助手返回了 401 Invalid credentials，我会继续做本地渲染测试。\n'
            '  日志里有 API Error: 401，正在检查。\n◦ Working (8m 10s • esc to interrupt)')
        with patch.object(studio.time, 'time', side_effect=[200, 260]), patch.object(studio, 'cfg', return_value=15):
            studio.health_guard(None)
            studio.health_guard(None)
        self.set_health.assert_not_called()
        self.health_alert.assert_not_called()
        self.paste.assert_not_called()

    def test_real_auth_error_stops_retry_and_clears_on_progress(self):
        for line in ('  ⎿  API Error: 401 Invalid credentials', 'API Error: 401 Invalid credentials', '401 Invalid credentials',
                     'Failed to authenticate. API Error: 401 Invalid credentials',
                     '■ unexpected status 401 Unauthorized: invalid token'):
            with self.subTest(line=line):
                self.screen.return_value = line
                self.camera['health'] = None
                with patch.object(studio.time, 'time', return_value=studio._health_tick[0] + 100):
                    studio.health_guard(None)
                self.assertEqual(self.set_health.call_args.args[2], 'apierr')
                self.camera['health'] = 'apierr'
                self.screen.return_value = '• 已继续处理'
                with patch.object(studio.time, 'time', return_value=studio._health_tick[0] + 20), patch.object(studio, 'event'):
                    studio.health_guard(None)
                self.set_health.assert_called_with(None, self.camera, None)
        self.paste.assert_not_called()
