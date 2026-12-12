"""响应速度的配置继承和启动参数。"""
import sys
import json
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_platforms import PlatBase
import config_file
import server
import studio


class TestResponseSpeed(PlatBase):
    def test_preset_and_session_override(self):
        self.assertEqual(config_file.normalize_preset({'id': 'old', 'name': 'old'})['speed'], '')
        pr = studio.preset_action(self.conn, 'save', dict(name='快速', cli='claude', speed='fast'))['preset']
        studio.preset_action(self.conn, 'set-roles', dict(role_presets={'crew': pr['id']}))
        f, key, cam = studio.pitch(self.conn, 'builda', 'speed', '测试')
        ch = f'builda/{key}'
        self.assertEqual(studio.session_pref(self.conn, cam, 'claude')['speed'], 'fast')
        studio.set_pref(self.conn, ch, speed='standard', defer=True)
        self.assertEqual(studio.session_pref(self.conn, cam, 'claude')['speed'], 'standard')
        studio.set_pref(self.conn, ch, speed='', defer=True)
        self.assertEqual(studio.session_pref(self.conn, cam, 'claude')['speed'], 'fast')
        self.assertEqual(studio.check_exec({'preset': pr['id']})['speed'], 'fast')
        with self.assertRaises(ValueError):
            studio.preset_action(self.conn, 'save', dict(name='无效', cli='gemini', speed='fast'))

    def test_codex_new_and_resume_arguments(self):
        f, key, cam = studio.pitch(self.conn, 'builda', 'codex-speed', '测试')
        for sid in ('', '0199aaaa-0002'):
            for speed, expected in (('', None), ('standard', 'service_tier="default"'),
                                    ('fast', 'service_tier="fast"')):
                cmd, _, _, _ = studio.codex_cmd(
                    self.conn, cam, self.repo, sid, lambda name, value: value, True,
                    exec_override={'speed': speed})
                # 受管新会话和恢复会话都必须覆盖用户关闭 hooks 的设置。
                self.assertEqual(cmd[cmd.index('--enable') + 1], 'hooks')
                tiers = [x for x in cmd if x.startswith('service_tier=')]
                self.assertEqual(tiers, [expected] if expected else [])
                self.assertEqual('features.fast_mode=true' in cmd, speed == 'fast')

    def test_provider_switch_and_running_preference(self):
        pr = studio.preset_action(self.conn, 'save', dict(name='快速 Claude', cli='claude', speed='fast'))['preset']
        studio.preset_action(self.conn, 'set-roles', dict(role_presets={'crew': pr['id']}))
        f, key, cam = studio.pitch(self.conn, 'builda', 'switch-speed', '测试')
        ch = f'builda/{key}'
        with patch.object(studio, 'platform_status', return_value={'ok': True}):
            studio.set_pref(self.conn, ch, provider='codex', defer=True)
        self.assertEqual(studio.resolve_exec(self.conn, cam)['speed'], '')
        studio.set_pref(self.conn, ch, speed='standard', defer=True)
        self.assertEqual(studio.resolve_exec(self.conn, cam)['speed'], 'standard')
        self.assertEqual(studio.session_pref(self.conn, cam, 'codex')['speed'], 'standard')
        self.assertNotEqual(studio.session_pref(self.conn, cam, 'codex'),
                            {'provider': 'codex', 'model': '', 'effort': ''})
        current = dict(cam)
        current.update(pref_applied=json.dumps({'provider': 'codex', 'model': '', 'effort': ''}, sort_keys=True),
                       claude_sid='test-session', pane='%1', state='running', last_active=2, last_stop=1)
        with patch.object(studio, 'camera_of_channel', return_value=current), \
             patch.object(studio, 'alive_panes', return_value={'%1'}), \
             patch.object(studio, 'apply_pref') as apply:
            message = studio.set_pref(self.conn, ch, speed='fast')
        self.assertIn('这一轮做完就切换', message)
        apply.assert_not_called()
        with patch.object(studio, 'cam_provider', return_value='codex'), \
             patch.object(studio, 'has_transcript', return_value=True), \
             patch.object(studio, 'launch') as launch, patch.object(studio, 'post'):
            studio.apply_pref(self.conn, current)
        launch.assert_called_once_with(self.conn, cam['id'], pane='%1', no_prompt=True)

    def test_new_session_keeps_selected_speed(self):
        f, key, cam = studio.pitch(self.conn, 'builda', 'new-speed', '测试')
        ch = f'builda/{key}'
        handler = server.Handler.__new__(server.Handler)
        with patch.object(studio, 'platform_status', return_value={'ok': True}), \
             patch.object(studio, 'fresh_session', return_value='ok'):
            handler.camera_action(self.conn, {'action': 'new-session', 'channel': ch,
                                             'exec': {'cli': 'codex', 'model': '', 'effort': '',
                                                      'speed': 'fast', 'account': ''}})
        self.assertEqual(studio.resolve_exec(self.conn, cam)['speed'], 'fast')
