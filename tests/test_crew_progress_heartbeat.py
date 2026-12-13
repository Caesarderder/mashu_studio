"""执行者进度心跳：连续干活超 crew_heartbeat_minutes 分钟、频道没有它的发言也没有系统进度贴，调度器替它贴一条「进行中」（#197）。"""
import datetime
import json
from pathlib import Path
import sys
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'mashu'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import studio  # noqa: E402
from test_studio import Base  # noqa: E402

PANE = '%hb'
MIN = 60


def iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


class CrewHeartbeatTests(Base):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo('demo')
        studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')
        _, self.key, cam = studio.pitch(self.conn, 'demo', 'hb', '实现 hb', title='心跳')
        studio.tick(self.conn)
        self.cam_id = cam['id']
        self.t0 = time.time()
        self.clock = [self.t0]
        self.orig_cfg = studio.cfg
        self.provider = 'claude'
        self.transcript = None
        self.patches = [
            mock.patch.object(studio.time, 'time', side_effect=lambda: self.clock[0]),
            mock.patch.object(studio, 'now_iso', side_effect=lambda: iso(self.clock[0])),
            mock.patch.object(studio, 'cam_provider', side_effect=lambda conn, c: self.provider),
            mock.patch.object(studio, 'transcript_file', side_effect=lambda conn, c: self.transcript),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.conn.execute('UPDATE cameras SET state="running", pane=?, last_active=?, last_stop=0 WHERE id=?',
                          (PANE, self.t0, self.cam_id))
        self.conn.commit()

    def crew(self):
        return self.cam(self.cam_id)

    def at(self, minutes):
        self.clock[0] = self.t0 + minutes * MIN

    def tick(self, minutes):
        self.at(minutes)
        studio.crew_heartbeat_tick(self.conn, alive={PANE})

    def beats(self):
        return studio.rows(self.conn, 'SELECT * FROM messages WHERE channel=? AND text LIKE "[系统 · 进行中]%" ORDER BY id',
                           studio.channel_of(self.crew()))

    def say(self, minutes, text='进展一句'):
        self.at(minutes)
        studio.post(self.conn, 'crew', studio.channel_of(self.crew()), 'reply', text, camera=self.crew())

    def test_posts_once_per_ten_minute_window(self):
        self.tick(9.5)
        self.assertEqual(self.beats(), [])
        self.tick(10.5)
        self.assertEqual(len(self.beats()), 1)
        self.tick(15)
        self.assertEqual(len(self.beats()), 1)
        self.tick(21)
        self.assertEqual(len(self.beats()), 2)

    def test_beat_text_has_elapsed_and_stage(self):
        orig = studio.seq_state
        staged = mock.patch.object(studio, 'seq_state',
                                   side_effect=lambda f, k: dict(orig(f, k) or {}, stages=[{'id': 2, 'name': '实现', 'status': '进行中'}]))
        with staged:
            self.tick(11)
        text = self.beats()[0]['text']
        self.assertTrue(text.startswith('[系统 · 进行中] 已连续工作 11 分钟'), text)
        self.assertIn('阶段 2「实现」进行中', text)
        self.assertIn('最近提交', text)

    def test_own_speech_in_window_suppresses(self):
        self.say(3)
        self.tick(11)          # 窗口 [1, 11] 分钟里有它的发言
        self.assertEqual(self.beats(), [])
        self.tick(14)          # 窗口 [4, 14] 分钟里没有了
        self.assertEqual(len(self.beats()), 1)

    def test_system_progress_post_suppresses(self):
        self.at(5)
        studio.post(self.conn, 'system', studio.channel_of(self.crew()), 'notice', '[系统 · 进度] demo 进度')
        self.tick(11)
        self.assertEqual(self.beats(), [])

    def test_idle_or_short_turn_not_posted(self):
        self.tick(9)
        self.assertEqual(self.beats(), [])
        self.conn.execute('UPDATE cameras SET state="idle", last_stop=?, last_active=? WHERE id=?',
                          (self.t0 + 1, self.t0, self.cam_id))
        self.conn.commit()
        self.tick(20)
        self.assertEqual(self.beats(), [])

    def test_zero_config_disables(self):
        with mock.patch.object(studio, 'cfg', side_effect=lambda k: 0 if k == 'crew_heartbeat_minutes' else self.orig_cfg(k)):
            self.tick(30)
        self.assertEqual(self.beats(), [])

    def test_posts_to_channel_only(self):
        self.tick(11)
        beats = self.beats()
        self.assertEqual(len(beats), 1)
        self.assertEqual(beats[0]['target'], 'web')
        self.assertEqual(beats[0]['sender'], 'system')
        self.assertEqual(studio.rows(self.conn, 'SELECT id FROM messages WHERE target LIKE "crew:%" AND text LIKE "[系统 · 进行中]%"'), [])

    def test_no_transcript_omits_tools_segment(self):
        self.tick(11)
        self.assertNotIn('最近在做', self.beats()[0]['text'])

    def test_recent_tools_from_transcript_last_three_this_turn(self):
        path = self.tmp / 'session.jsonl'
        def tool(name, inp):
            return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': name + str(len(inp)), 'name': name, 'input': inp}]}}
        entries = [
            {'type': 'user', 'message': {'content': '旧的一轮'}},
            tool('Bash', {'command': 'old-cmd'}),
            {'type': 'user', 'message': {'content': '新任务'}},
            tool('Bash', {'command': 'pytest -q'}),
            tool('Edit', {'file_path': '/x/y/a.py'}),
            tool('Read', {'file_path': '/x/y/b.py'}),
            tool('Grep', {'pattern': 'foo'}),
        ]
        path.write_text('\n'.join(json.dumps(e, ensure_ascii=False) for e in entries) + '\n')
        self.transcript = path
        self.conn.execute('UPDATE cameras SET claude_sid="s-hb" WHERE id=?', (self.cam_id,))
        self.conn.commit()
        self.tick(11)
        text = self.beats()[0]['text']
        self.assertIn('最近在做：Edit · a.py；Read · b.py；Grep · foo', text)
        self.assertNotIn('old-cmd', text)
        self.assertNotIn('pytest', text)

    def test_unreadable_transcript_still_posts(self):
        self.transcript = self.tmp / 'missing.jsonl'
        self.conn.execute('UPDATE cameras SET claude_sid="s-hb" WHERE id=?', (self.cam_id,))
        self.conn.commit()
        self.tick(11)
        self.assertEqual(len(self.beats()), 1)
        self.assertNotIn('最近在做', self.beats()[0]['text'])
