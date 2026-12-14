import json
from unittest import mock

from test_studio import Base, studio


class TestUserDirectionSync(Base):
    def setUp(self):
        super().setUp()
        database = mock.patch.object(studio, 'db', return_value=self.conn)
        database.start()
        self.addCleanup(database.stop)
        project = self.tmp / 'demo'
        project.mkdir()
        studio.greenlight(self.conn, project, 'demo', 'Demo')
        self.producer = studio.create_camera(self.conn, 'producer', 'demo', None, '派工')
        self.project, self.key, self.crew = studio.pitch(self.conn, 'demo', 'home', '首页')
        self.ref = 'demo/' + self.key
        self.quote = '首页改成麻薯陪伴式虚拟形象'
        studio.user_chat(self.conn, self.ref, self.quote, 'crew:' + self.ref)

    def test_crew_reports_own_decision(self):
        self.cli(self.crew, 'decide', self.quote)
        decision = studio.one(self.conn, "SELECT * FROM decisions WHERE actor='crew'")
        self.assertEqual((decision['film_id'], decision['seq_key'], decision['status'], decision['summary']),
                         ('demo', self.key, '已执行', self.quote))
        rules = (studio.PROMPTS / 'crew.md').read_text()
        for command in ('mashu decide', '--type fyi', '按子脑指令|按用户原话'):
            self.assertIn(command, rules)

    def test_producer_recovery_without_handoff(self):
        studio.record_decision(self.conn, self.crew, 'demo', self.key, '保留陪伴入口')
        studio.post(self.conn, 'executive', self.ref, 'chat', '怎么样了')
        context = studio.session_context(self.conn, self.producer)
        self.assertIn(self.quote, context)
        self.assertIn('保留陪伴入口', context)
        self.assertNotIn('怎么样了', context)
        for index in range(6):
            studio.post(self.conn, 'executive', self.ref, 'chat', f'方案{index}' + '字' * 500)
        section = studio.user_direction_context(self.conn, self.project)
        self.assertLessEqual(len(section), 1500)
        self.assertNotIn('方案0', section)
        self.assertIn('方案5', section)
        studio.meta_set(self.conn, 'archive:' + self.ref, studio.done_stamp(studio.seq_state(self.project, self.key)))
        self.assertFalse(studio.user_direction_context(self.conn, self.project))

    def test_plan_gates_and_delivery(self):
        plan = self.tmp / 'plan.md'
        studio.record_decision(self.conn, self.crew, 'demo', self.key, '取消旧布局')
        for command in [('note', self.ref), ('new-feature', 'demo', 'next', '--brief', '下一版')]:
            with self.subTest(command=command):
                args = (*command, '--plan', str(plan), '--json')
                plan.write_text('旧方案\n用户原话覆盖：  \n下一节')
                with self.assertRaises(studio.CliExit) as error:
                    self.cli(self.producer, *args)
                self.assertEqual(error.exception.payload['code'], 'usage_error')
                self.assertIn(self.quote, str(error.exception))
                self.assertIn('取消旧布局', str(error.exception))
        self.assertIsNone(studio.meta_get(self.conn, 'plan_at:' + self.ref))
        plan.write_text('新版首页\n用户原话覆盖：首页改虚拟形象，取消旧布局')
        with mock.patch.object(studio, 'now_iso', return_value='2099-01-01T00:00:00+00:00'):
            result = json.loads(self.cli(self.producer, 'note', self.ref, '--plan', str(plan), '--json'))
        self.assertIn(self.quote, str(result))
        self.assertIn(plan.read_text(), studio.one(self.conn, 'SELECT text FROM messages WHERE id=?', result['message_id'])['text'])
        plan.write_text('用户原话覆盖：无')
        created = json.loads(self.cli(self.producer, 'new-feature', 'demo', 'next', '--brief', '下一版', '--plan', str(plan), '--json'))
        self.assertNotIn(self.quote, str(created))
        self.assertTrue(studio.meta_get(self.conn, 'plan_at:demo/' + created['key']))
