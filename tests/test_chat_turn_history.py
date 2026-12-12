import contextlib
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from mashu import server


studio = server.studio


class ChatTurnHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        home = patch.object(studio, 'HOME', self.home)
        home.start()
        self.addCleanup(home.stop)
        self.conn = studio.db()
        self.addCleanup(self.conn.close)
        self.log = self.home / 'rollout.jsonl'
        self.start = time.time() - 180
        self.conn.execute('INSERT INTO cameras(id, role, name, claude_sid, state, started_at, last_active) '
                          'VALUES(1,"assistant","麻薯","test-chat","running",?,?)', (self.start - 1, self.start))
        studio.meta_set(self.conn, 'camprov:1', 'codex')
        studio.meta_set(self.conn, 'transcript:test-chat', str(self.log))

    def append(self, ts, kind, ptype, **data):
        with self.log.open('a') as out:
            out.write(json.dumps(dict(timestamp=ts, type=kind, payload=dict(type=ptype, **data)), ensure_ascii=False) + '\n')

    def post(self, before, text, previous=0, turn_id=None, interrupted=False):
        cam = studio.camera(self.conn, 1)
        cam['last_stop'] = before
        source = studio.reply_process_source(self.conn, cam, text, previous, turn_id=turn_id, interrupted=interrupted)
        return studio.post(self.conn, 'assistant', 'assistant', 'reply', text, camera=cam, turn_source=source)

    @contextlib.contextmanager
    def http(self):
        class Handler(server.Handler):
            token = 'test-token'

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as http:
            Handler.port = http.server_port
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                yield f'http://127.0.0.1:{http.server_port}'
            finally:
                http.shutdown()
                thread.join()

    def test_live_reply_paging_and_restart_after_rotation(self):
        start = self.start
        self.append(start, 'event_msg', 'task_started', turn_id='first')
        self.append(start + 1, 'event_msg', 'agent_message', phase='commentary', message='公开进展起点')
        self.append(start + 1, 'response_item', 'message', role='assistant', phase='commentary',
                    content=[dict(type='output_text', text='公开进展起点')])
        self.append(start + 2, 'response_item', 'reasoning', summary=[dict(text='甲' * 19000)],
                    content=[dict(text='private-reasoning')])
        self.append(start + 2, 'event_msg', 'item_completed', item=dict(type='Reasoning', summary_text=['甲' * 19000]))
        for i in range(28):
            command = 'git status --token=synthetic-secret-value' if i == 0 else 'git diff -- /private/path'
            self.append(start + 3 + i, 'response_item', 'function_call', call_id=f'call-{i}', name='exec_command',
                        arguments=json.dumps(dict(cmd=command)))
            if i == 0:
                self.append(start + 3, 'response_item', 'function_call', call_id='call-0', name='exec_command')
            output = 'Process exited with code 1' if i == 7 else 'Process exited with code 0'
            self.append(start + 3.1 + i, 'response_item', 'function_call_output', call_id=f'call-{i}', output=output)
        self.append(start + 31, 'response_item', 'reasoning', summary=[dict(text='第二段摘要')])
        self.append(start + 32, 'response_item', 'message', role='assistant', phase='commentary',
                    content=[dict(type='output_text', text='公开进展末尾')])
        info = dict(last_token_usage=dict(output_tokens=1200), total_token_usage=dict(output_tokens=1600))
        self.append(start + 33, 'event_msg', 'token_count', info=info)
        self.append(start + 34, 'event_msg', 'token_count', info=info)

        # 1. 在同一个 HTTP 接口验证实时顺序、工具状态、分页和访问权限。
        with self.http() as base:
            url = f'{base}/api/chat-process?camera=1'
            with self.assertRaises(HTTPError) as denied:
                urlopen(url, timeout=3)
            self.assertEqual(denied.exception.code, 403)
            headers = {'X-Mashu-Token': 'test-token'}
            with urlopen(Request(url, headers=headers), timeout=3) as response:
                page = json.load(response)
            self.assertEqual(page['status'], 'live')
            self.assertEqual(page['stats']['tools'], 28)
            with urlopen(Request(f'{url}&offset={page["next"]}', headers=headers), timeout=3) as response:
                tail = json.load(response)
            events = page['events'] + tail['events']
            self.assertEqual(events[0]['text'], '公开进展起点')
            self.assertEqual(events[-1]['text'], '公开进展末尾')
            self.assertEqual(''.join(e['text'] for e in events if e['kind'] == 'summary'), '甲' * 19000 + '第二段摘要')
            self.assertEqual(sum(e.get('state') == 'error' for e in events), 1)
            tool_details = [(e['name'], e['detail']) for e in events if e['kind'] == 'tool']
            self.assertEqual(tool_details[:2], [('Bash', 'git status'), ('Bash', 'git diff')])
            self.assertNotIn('synthetic-secret-value', json.dumps(events))
            self.assertNotIn('/private/path', json.dumps(events))
            self.assertNotIn('private-reasoning', json.dumps(events))

        # 2. 相同正文连续两轮仍然分别保存。日志轮转、机位归档和 HTTP 重启后可读取原轮次。
        self.append(start + 35, 'event_msg', 'task_complete', turn_id='first', last_agent_message='核对完成。')
        first = self.post(start + 36, '核对完成。', turn_id='first')
        self.assertIsNone(self.post(start + 36, '核对完成。', turn_id='first'))
        second_start = start + 40
        self.append(second_start, 'event_msg', 'task_started', turn_id='second')
        self.append(second_start + 1, 'event_msg', 'agent_message', phase='commentary', message='只属于第二轮')
        self.append(second_start + 2, 'event_msg', 'task_complete', turn_id='second', last_agent_message='核对完成。')
        second = self.post(second_start + 3, '核对完成。', previous=start + 36, turn_id='second')
        studio.capture_due_reply_process(self.conn)
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=1')
        self.conn.commit()
        self.log.rename(self.log.with_suffix('.rotated'))
        with self.http() as base:
            url = f'{base}/api/chat-process'
            with urlopen(Request(f'{url}?reply={first}', headers=headers), timeout=3) as response:
                stored = json.load(response)
            with urlopen(Request(f'{url}?reply={second}', headers=headers), timeout=3) as response:
                newer = json.load(response)
        self.assertEqual(stored['status'], 'ready')
        self.assertEqual(stored['stats']['duration'], 35)
        self.assertEqual(stored['stats']['turn_out'], 1200)
        self.assertEqual(stored['events'], page['events'])
        self.assertEqual(newer['events'], [dict(kind='progress', text='只属于第二轮', continued=False)])
        self.assertFalse(newer['stats']['has_summary'])

    def test_late_record_cancelled_turn_and_missing_history(self):
        start = time.time() - 1
        self.append(start, 'event_msg', 'task_started', turn_id='late')
        self.append(start + 0.1, 'response_item', 'function_call', call_id='late-call', name='exec_command')
        rid = self.post(start + 0.2, '完成', turn_id='late')
        self.assertEqual(studio.chat_process_page(self.conn, reply_id=rid)['status'], 'pending')
        self.append(start + 0.3, 'event_msg', 'task_complete', turn_id='late', last_agent_message='完成')
        self.append(start + 0.4, 'event_msg', 'task_started', turn_id='cancelled')
        self.append(start + 0.5, 'response_item', 'function_call', call_id='cancelled-call', name='exec_command')
        cancelled = self.post(start + 0.6, '正在校验', previous=start + 0.2, interrupted=True)
        self.append(start + 0.7, 'event_msg', 'task_started', turn_id='retry')
        self.append(start + 0.8, 'event_msg', 'task_complete', turn_id='retry', last_agent_message='完成')
        self.conn.execute('UPDATE reply_process SET retry_at=?', (start,))
        self.conn.commit()
        self.assertEqual(studio.chat_process_page(self.conn, reply_id=rid)['status'], 'ready')
        self.assertEqual(studio.chat_process_page(self.conn, reply_id=cancelled)['events'][0]['state'], 'interrupted')
        legacy = studio.post(self.conn, 'assistant', 'assistant', 'reply', '旧记录', camera=studio.camera(self.conn, 1))
        self.log.unlink()
        self.assertEqual(studio.chat_process_page(self.conn, reply_id=legacy)['events'], [])

    def test_opencode_finished_snapshot_survives_next_live_write(self):
        # 模拟插件已开始下一轮，Stop 仍引用上一轮独立快照。
        root = self.home / 'live'
        root.mkdir()
        start = self.start
        saved = root / f'1-{round(start * 1000)}.turn.json'
        saved.write_text(json.dumps(dict(turn_start=start, turn_end=start + 3, last_reply='第一轮完成', turn_out=600,
                                         process=[dict(kind='progress', text='检查目录'),
                                                  dict(kind='tool', tool=dict(name='Bash', detail='ls /private/path',
                                                                              state='done', start=start, end=start + 1)),
                                                  dict(kind='progress', text='第一轮完成', final=True)])))
        (root / '1.json').write_text(json.dumps(dict(turn_start=start + 4, last_reply='第二轮进行中', process=[])))
        studio.meta_set(self.conn, 'camprov:1', 'opencode')
        cam = studio.camera(self.conn, 1)
        cam['last_stop'] = start + 3
        source = studio.reply_process_source(self.conn, cam, '第一轮完成', 0, path=saved)
        mid = studio.post(self.conn, 'assistant', 'assistant', 'reply', '第一轮完成', camera=cam, turn_source=source)
        page = studio.chat_process_page(self.conn, reply_id=mid)
        self.assertEqual(page['status'], 'ready')
        self.assertEqual(page['events'][0]['text'], '检查目录')
        self.assertEqual(page['events'][1]['detail'], 'ls')
        self.assertEqual(len(page['events']), 2)
        self.assertFalse(saved.exists())

    def test_legacy_reply_recovers_only_matching_source(self):
        first = self.start
        self.append(first, 'event_msg', 'task_started', turn_id='legacy')
        self.append(first + 1, 'event_msg', 'agent_message', message='旧版本公开进展')
        self.append(first + 2, 'event_msg', 'task_complete', turn_id='legacy', last_agent_message='旧回复')
        cam = studio.camera(self.conn, 1)
        mid = studio.post(self.conn, 'assistant', 'assistant', 'reply', '旧回复', camera=cam)
        self.assertEqual(studio.chat_process_page(self.conn, reply_id=mid)['events'][0]['text'], '旧版本公开进展')

    def test_claude_duplicate_stop_keeps_one_reply(self):
        start = self.start
        studio.meta_set(self.conn, 'camprov:1', 'claude')
        entries = [dict(type='user', timestamp=start, message=dict(content='请检查')),
                   dict(type='assistant', timestamp=start + 1, message=dict(content=[dict(type='text', text='开始检查')])),
                   dict(type='assistant', timestamp=start + 2, message=dict(content=[dict(type='text', text='已完成')]))]
        self.log.write_text('\n'.join(json.dumps(e) for e in entries))
        payload = dict(session_id='test-chat', transcript_path=str(self.log), last_assistant_message='已完成')
        with patch.object(studio, 'db', return_value=self.conn), \
                patch.object(studio, 'hook_camera', side_effect=lambda conn, _fmt: studio.camera(conn, 1)), \
                patch.object(studio, 'turn_images_of', return_value=[]):
            studio._hook_stop(payload, False)
            studio._hook_stop(payload, False)
        replies = studio.rows(self.conn, 'SELECT id FROM messages WHERE kind="reply"')
        self.assertEqual(len(replies), 1)
        self.assertEqual(studio.chat_process_page(self.conn, reply_id=replies[0]['id'])['events'][0]['text'], '开始检查')
