import io
import pathlib
import shutil
import subprocess
import unittest
from unittest.mock import patch

from mashu import server


class ChatThinkingTests(unittest.TestCase):
    def test_event_stream_flushes_message_before_reading_live_transcripts(self):
        handler = object.__new__(server.Handler)
        handler.wfile = io.BytesIO()

        def read_live(_conn):
            self.assertIn(b'data: {"msg": 42}\n\n', handler.wfile.getvalue())
            raise BrokenPipeError

        with patch.object(handler, 'send_response'), patch.object(handler, 'send_header'), \
                patch.object(handler, 'end_headers'), patch.object(server.studio, 'db'), \
                patch.object(server.studio, 'one', side_effect=[{'m': 42}, {'a': 0}]), \
                patch.object(server.studio, 'live_replies', side_effect=read_live) as live:
            handler.events()
        live.assert_called_once()

    @unittest.skipUnless(shutil.which('node'), '需要 Node.js 验证网页交互')
    def test_metrics_and_message_refresh(self):
        app = (pathlib.Path(__file__).resolve().parents[1] / 'web/app.js').read_text(encoding='utf-8')
        metrics = app[app.index('function fmtTok('):app.index('function resetIn(')]
        events = app[app.index('function startEvents('):app.index('function poll()')]
        script = '''
const assert = require('node:assert/strict');
const current = 'assistant';
const el = {};
const $ = () => ({ querySelector: () => el });
const esc = String;
const cam = { id: 1, tokens: 0, context_pct: 0, busy: true, started_at: 900, last_stop: 990 };
const camOfChannel = () => cam;
Date.now = () => 1010000;
const live = { assistant: { turn_start: 1000 } };
const detailFor = 1;
const detailData = { turn_start: 1000, turn_out: 1200, status: {
  context_window: { used_percentage: 7, context_window_size: 256000 },
  cost: { total_duration_ms: 70000, total_api_duration_ms: 6000 },
} };
''' + metrics + r'''
// 1. 实时统计使用会话窗口、当前轮和会话累计量。
renderThinkingStats();
assert.match(el.innerHTML, /本轮耗时<\/dt><dd>10s/);
assert.match(el.innerHTML, /本轮输出<\/dt><dd>1.2k tokens/);
assert.match(el.innerHTML, /7% · 窗口 256.0k/);
assert.match(el.innerHTML, /累计 token<\/dt><dd title="0">0/);
assert.match(el.innerHTML, /API 耗时<\/dt><dd>6s/);
// 2. 空闲时用记录的停止时间，新轮刚开始时隐藏上一轮输出量。
delete live.assistant;
cam.busy = false;
cam.last_stop = 1008;
renderThinkingStats();
assert.match(el.innerHTML, /上一轮耗时<\/dt><dd>8s/);
live.assistant = { turn_start: 1008 };
renderThinkingStats();
assert.doesNotMatch(el.innerHTML, /1.2k tokens/);

// 3. 已入库的消息绕开状态刷新。有旧请求在途时，结束后自动补消息。
let eventStream, messagesRequest, lastId = 41;
const calls = [];
const TOKEN = 'test';
class EventSource { addEventListener() {} }
const window = { EventSource };
const refreshMessages = () => calls.push('messages');
const refreshState = () => calls.push('state');
''' + events + '''
(async () => {
  startEvents();
  await eventStream.onmessage({ data: JSON.stringify({ msg: 42 }) });
  assert.deepEqual(calls.splice(0), ['messages', 'state']);
  let done;
  messagesRequest = new Promise(resolve => { done = resolve; });
  const event = eventStream.onmessage({ data: JSON.stringify({ msg: 43 }) });
  assert.deepEqual(calls, []);
  lastId = 42;
  done();
  await event;
  assert.deepEqual(calls, ['messages', 'state']);
})().catch(err => { console.error(err); process.exitCode = 1; });
'''
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
