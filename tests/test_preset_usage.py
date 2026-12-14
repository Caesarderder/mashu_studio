"""预设适用场景、派工速查与开工理由的回归测试。"""
import contextlib
import io
import json
from unittest import mock

from test_platforms import PlatBase, studio


class TestPresetUsage(PlatBase):
    def setUp(self):
        super().setUp()
        self.preset = studio.preset_action(self.conn, 'save', dict(
            name='Codex 测试预设', cli='codex', model='gpt-6-luna', effort='medium',
        ))['preset']

    def cli(self, *args):
        # 复用假 CLI 和隔离数据库，经过真实命令解析，无需再起 Python 进程。
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), mock.patch.object(studio, 'db', return_value=self.conn):
            studio.main(list(args))
        return stdout.getvalue()

    def test_usage_round_trips_through_save_and_cli(self):
        pid = self.preset['id']
        self.assertEqual(self.preset['use'], '')
        use = '批量修改\n运行测试'
        studio.preset_action(self.conn, 'save', dict(self.preset, use=use))
        studio.preset_action(self.conn, 'save', {k: v for k, v in self.preset.items() if k != 'use'})
        self.assertEqual(studio.preset_by_id(pid)['use'], use)
        self.assertEqual(next(p for p in json.loads(self.cli('preset', 'list', '--json'))['presets'] if p['id'] == pid)['use'], use)
        self.assertIn('批量修改', self.cli('preset', 'list'))
        with self.assertRaises(ValueError):
            studio.preset_action(self.conn, 'save', dict(self.preset, use='字' * 201))
        self.cli('preset', 'set-use', self.preset['name'], '字' * 200)
        self.assertEqual(studio.preset_by_id(pid)['use'], '字' * 200)
        self.cli('preset', 'set-use', pid, '')
        self.assertEqual(studio.preset_by_id(pid)['use'], '')
        self.assertEqual(studio.preset_by_id(pid)['model'], self.preset['model'])

    def test_session_roles_and_quota(self):
        producer = studio.create_camera(self.conn, 'producer', 'builda', None, '测试上下文')
        assistant = studio.create_camera(self.conn, 'assistant', None, None, '测试上下文')
        _, _, crew = studio.pitch(self.conn, 'builda', 'ctx', '测试上下文')
        limits = {'codex': {'five_hour': {'used_percentage': 97}, 'seven_day': {'used_percentage': 42}}}
        with mock.patch.object(studio, 'read_limits', return_value=limits) as cached:
            self.assertNotIn('【预设速查】', studio.session_context(self.conn, crew))
            cached.assert_not_called()
            for camera in (producer, assistant):
                context = studio.session_context(self.conn, camera)
                self.assertIn('【预设速查】', context)
                self.assertIn('周已用 42% · 已达阈值', context)

    def test_cli_feature_guidance_and_kickoff_reason(self):
        producer = studio.create_camera(self.conn, 'producer', 'builda', None, '测试派工')
        plan = self.tmp / 'plan.md'
        plan.write_text('# 摘要\n测试选择依据\n用户原话覆盖：无')
        args = ('new-feature', 'builda', 'dispatch', '--brief', '测试派工', '--plan', str(plan), '--json')
        with mock.patch.object(studio, 'caller', return_value=producer), mock.patch.object(studio, 'read_limits', return_value={}):
            default = json.loads(self.cli(*args))
            self.assertIn('--preset', default['preset_hint'])
            self.assertIn(self.preset['id'], default['preset_reference'])
            reason = '执行批量修改和回归测试'
            selected = json.loads(self.cli(*args, '--preset', self.preset['id'], '--preset-why', reason))
        self.assertNotIn('preset_hint', selected)
        feature = studio.seq_state(self.film, selected['key'])
        self.assertEqual(feature['preset_why'], reason)
        self.assertEqual(feature['exec']['preset'], self.preset['id'])
        report = studio.one(self.conn, "SELECT meta FROM reports WHERE seq_key=? AND gate='kickoff'", selected['key'])
        meta = json.loads(report['meta'])
        self.assertEqual(meta['preset_why'], reason)
        self.assertEqual(meta['preset_name'], self.preset['name'])
