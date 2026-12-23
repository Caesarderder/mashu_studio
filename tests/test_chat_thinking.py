import io
import pathlib
import shutil
import subprocess
import unittest
from unittest.mock import patch

from mashu import server


class ChatThinkingTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), '需要 Node.js 验证刷新顺序')
    def test_state_refresh_catches_up_after_busy_request_and_snapshot(self):
        app = (pathlib.Path(__file__).resolve().parents[1] / 'web/app.js').read_text(encoding='utf-8')
        refresh = app[app.index('let stateRefreshTimer'):app.index('function refreshMessages(')]
        script = '''
const assert = require('node:assert/strict');
let now = 10000, timers = new Map(), calls = [];
let stateLoaded = true, state = { version: 1 }, stateRequest = null, lastStateStart = 0, livePushed = true;
Date.now = () => now;
const setTimeout = (fn, ms) => {
    const key = Symbol();
    timers.set(key, {fn, at: now + ms});
    return key;
};
const clearTimeout = key => timers.delete(key);
const api = () => new Promise(resolve => calls.push(resolve));
const syncStatus = () => {}, saveChatCache = () => {}, renderAll = () => {}, refreshTasks = () => {}, pushPanes = () => {}, attachTeam = () => {}, refreshTeam = () => {}, PANE = false, PANE_EMBED = false;
const isViewVisible = () => false;
''' + refresh + '''
async function advance(ms) {
    now += ms;
    for (const [key, timer] of timers) {
        if (timer.at > now) continue;
        timers.delete(key);
        timer.fn();
    }
}
(async () => {
    // 已有请求时收到状态变化，结束后在节流窗口末尾补取。
    const first = refreshState(true);
    refreshState(false);
    calls.shift()({version: 2});
    await first;
    assert.equal(state.version, 2);
    await advance(4999);
    assert.equal(calls.length, 0);
    await advance(1);
    const stale = stateRequest;
    calls.shift()({version: 1, server: {snapshot_age: 2}});
    await stale;
    assert.equal(state.version, 2);
    // 缓存回包不会覆盖较新的页面状态，即使没有新推送也会再取一次。
    await advance(5000);
    const final = stateRequest;
    calls.shift()({version: 3});
    await final;
    assert.equal(state.version, 3);
    assert.equal(timers.size, 0);
})().catch(err => { console.error(err); process.exitCode = 1; });
'''
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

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
        events = app[app.index('async function onServerMsg('):app.index('function poll()')]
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
const PANE = false, PANE_EMBED = false, pushPanes = () => {};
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
