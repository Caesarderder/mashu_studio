"""agy（Gemini）实时消息同步与插话注入体验改造回归测试（#26）。

  python3 -m unittest tests.test_agy_live_ux -v
"""
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_studio import Base, studio  # noqa: E402
import live_parsers as lp  # noqa: E402

FIX = Path(__file__).resolve().parent / 'fixtures'
CODE_ROOT = Path(__file__).resolve().parent.parent


class TestAgyLiveParsersUx(unittest.TestCase):
    def test_run_command_prefers_tool_summary_and_strips_leading_cd(self):
        # 1. 有 toolSummary（包括被二次 JSON 引号包裹）时优先展示 toolSummary
        self.assertEqual(
            lp.agy_tool_info({
                'name': 'run_command',
                'args': {
                    'CommandLine': '"/Users/hortor/workspace2/very/long/path && pytest -q"',
                    'toolSummary': '"Check current test slot occupancy and flow lines"',
                },
            }),
            ('Bash', 'Check current test slot occupancy and flow lines'),
        )
        # 2. 无 toolSummary 时剥离前导 cd <path> && / cd <path>;
        self.assertEqual(
            lp.agy_tool_info({
                'name': 'run_command',
                'args': {'CommandLine': 'cd /Users/hortor/workspace2/mashu_studio && git status -sb'},
            }),
            ('Bash', 'git status -sb'),
        )
        self.assertEqual(
            lp.agy_tool_info({
                'name': 'run_command',
                'args': {'CommandLine': 'cd "/Users/hortor/my repo"; python3 -m unittest -q'},
            }),
            ('Bash', 'python3 -m unittest -q'),
        )
        self.assertEqual(
            lp.agy_tool_info({
                'name': 'run_command',
                'args': {'CommandLine': "cd '/tmp/a b' && cd sub && ls -la"},
            }),
            ('Bash', 'ls -la'),
        )
        # 3. 仅有 cd 时不置空
        self.assertEqual(
            lp.agy_tool_info({
                'name': 'run_command',
                'args': {'CommandLine': 'cd /tmp/only-dir'},
            }),
            ('Bash', 'cd /tmp/only-dir'),
        )
        # 4. 其他工具保持不变
        self.assertEqual(lp.agy_tool_info({'name': 'read_file', 'args': {'Path': '/a/b/studio.py'}}), ('Read', 'studio.py'))
        self.assertEqual(lp.agy_tool_info({'name': 'edit_file', 'args': {'Path': '/a/b/app.js'}}), ('Edit', 'app.js'))
        self.assertEqual(lp.agy_tool_info({'name': 'grep_search', 'args': {'Query': 'liveHtml'}}), ('Grep', 'liveHtml'))

    def test_thinking_preview_and_turn_input_extraction(self):
        thinking = (
            "## Phase 1\n\n"
            "First I checked `mashu/studio.py` and found `deliver()`.\n\n"
            "```python\nprint('ignore code')\n```\n\n"
            "**Next step**: route running Gemini cameras to `PreInvocation` injection. "
            "Then verify `live_replies()` exposes thinking preview and pending inputs."
        )
        entries = [
            {
                'step_index': 0,
                'source': 'USER_EXPLICIT',
                'type': 'USER_INPUT',
                'status': 'DONE',
                'created_at': '2026-11-30T22:06:00Z',
                'content': (
                    '<USER_REQUEST>\n'
                    '继续 #26 26-agy-live-ux\n\n'
                    '[系统] 这是重启：换你接手，先按状态文件弄清现状再继续。\n'
                    '</USER_REQUEST>\n'
                    '<ADDITIONAL_METADATA>\nThe current local time is: 2026-11-30.\n</ADDITIONAL_METADATA>'
                ),
            },
            {
                'step_index': 1,
                'source': 'MODEL',
                'type': 'PLANNER_RESPONSE',
                'status': 'DONE',
                'created_at': '2026-11-30T22:06:02Z',
                'model': 'gemini-4-neon-high',
                'output_tokens': 200,
                'thinking': thinking,
                'content': '',
                'tool_calls': [
                    {'name': 'run_command', 'args': {'CommandLine': 'cd /repo && git status', 'toolSummary': 'Inspect repo git status'}},
                ],
            },
        ]
        d = lp.parse_agy_entries(entries, now=1796076400.0)
        self.assertEqual(d['turn_input'], '这是重启：换你接手，先按状态文件弄清现状再继续。')
        self.assertTrue(d['thinking_preview'])
        self.assertLessEqual(len(d['thinking_preview']), 180)
        self.assertNotIn('\n', d['thinking_preview'])
        self.assertNotIn('**', d['thinking_preview'])
        self.assertNotIn('```', d['thinking_preview'])
        self.assertIn('Next step', d['thinking_preview'])
        self.assertEqual(d['tool'], 'Bash · Inspect repo git status')

        # 真实夹具：run_command 应显示 toolSummary，而非长命令行
        raw_entries = [json.loads(l) for l in (FIX / 'agy_transcript.jsonl').read_text().splitlines() if l.strip()]
        head = [e for e in raw_entries if e['step_index'] <= 13]
        df = lp.parse_agy_entries(head, now=1795681410.0)
        self.assertEqual(df['tools'][4]['detail'], 'Check feature files, git status, and run tests')
        self.assertEqual(df['tools'][5]['detail'], 'List mashu, web, tests, and docs directories')
        self.assertEqual(df['turn_input'], '这是重启：换你接手，先按状态文件弄清现状再继续。')


class TestAgyMidTurnInjectionAndLiveReplies(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(studio._LIVE_CACHE.clear)
        self.repo = self.make_repo('builda')
        studio.greenlight(self.conn, self.repo, 'builda', '测试项目')
        saved_g = studio.GEMINI_HOME
        studio.GEMINI_HOME = self.tmp / 'gemini-cli'
        self.addCleanup(setattr, studio, 'GEMINI_HOME', saved_g)

    def _make_crew(self, slug, prov='gemini', sid='conv-agy-live', running=True):
        f, key, _ = studio.pitch(self.conn, 'builda', slug, f'需求 {slug}')
        studio.tick(self.conn)
        crew = studio.active_crew(self.conn, 'builda', key)
        studio.meta_set(self.conn, f'camprov:{crew["id"]}', prov)
        if sid:
            studio.meta_set(self.conn, f'provider:{sid}', prov)
        now = time.time()
        started = now - studio.WARMUP_SECONDS - 10
        if running:
            last_active, last_stop, state = now - 5, now - 60, 'running'
        else:
            last_active, last_stop, state = now - 30, now - 10, 'idle'
        self.conn.execute(
            'UPDATE cameras SET claude_sid=?, state=?, started_at=?, last_active=?, last_stop=? WHERE id=?',
            (sid, state, started, last_active, last_stop, crew['id']),
        )
        self.conn.commit()
        return key, studio.camera(self.conn, crew['id'])

    def _run_hook_prompt_agy(self, cam, payload):
        buf = io.StringIO()
        args = types.SimpleNamespace(agy=True, codex=False, opencode=False)
        old_env = os.environ.get('MASHU_SESSION')
        os.environ['MASHU_SESSION'] = str(cam['id'])
        try:
            with mock.patch.object(studio, 'read_payload', return_value=payload), \
                    mock.patch.object(studio, 'agent_depth', return_value=1), \
                    mock.patch('sys.stdout', buf):
                studio.cmd_hook_prompt(args)
        finally:
            if old_env is None:
                os.environ.pop('MASHU_SESSION', None)
            else:
                os.environ['MASHU_SESSION'] = old_env
        return buf.getvalue().strip()

    def _write_agy_transcript(self, sid, entries):
        sg = studio.GEMINI_HOME / 'brain' / sid / '.system_generated'
        (sg / 'logs').mkdir(parents=True, exist_ok=True)
        (sg / 'logs' / 'transcript.jsonl').write_text(
            '\n'.join(json.dumps(e, ensure_ascii=False) for e in entries) + '\n'
        )

    def test_running_agy_skips_paste_and_preinvocation_injects_then_idle_fallback(self):
        key, cam = self._make_crew('mid-inject', prov='gemini', sid='conv-mid-1', running=True)
        tgt = studio.target_of(cam)
        ch = studio.channel_of(cam)

        # 1. 运行中 agy 收到用户实时插话 + 子脑补充指令：deliver() 不应 paste，消息保持 delivered=0
        studio.post(self.conn, 'executive', ch, 'chat', '先停一下，别跑全量了，只跑单测。', target=tgt)
        studio.post(self.conn, 'producer', ch, 'note', '顺便检查一下 live_replies 缓存', target=tgt)
        with mock.patch.object(studio, 'paste') as m_paste:
            studio.deliver(self.conn)
            m_paste.assert_not_called()
        undel = studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', tgt)
        self.assertEqual(len(undel), 2)

        # 2. PreInvocation (invocationNum > 0) 原位消费，输出合法 injectSteps 并标 delivered=1
        out = self._run_hook_prompt_agy(cam, {'conversationId': 'conv-mid-1', 'invocationNum': 3})
        self.assertTrue(out)
        data = json.loads(out)
        self.assertIn('injectSteps', data)
        self.assertEqual(len(data['injectSteps']), 1)
        injected = data['injectSteps'][0]['systemMessage']['systemMessage']
        self.assertIn('先停一下，别跑全量了，只跑单测。', injected)
        self.assertIn('顺便检查一下 live_replies 缓存', injected)
        self.assertIn('1–2 句', injected)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', tgt)), 0)
        self.assertEqual(studio.camera(self.conn, cam['id'])['last_from'], 'producer')

        # 再次调用 PreInvocation (invocationNum=4) 不重复输出
        out2 = self._run_hook_prompt_agy(cam, {'conversationId': 'conv-mid-1', 'invocationNum': 4})
        self.assertEqual(out2, '')

        # 3. 再来一条插话，但未触发 PreInvocation 而是 Stop 变 idle -> 下一拍 deliver() 照常 paste 兜底不丢消息
        studio.post(self.conn, 'executive', ch, 'chat', '补一句：记得更新文档', target=tgt)
        with mock.patch.object(studio, 'paste') as m_paste:
            studio.deliver(self.conn)
            m_paste.assert_not_called()
        now = time.time()
        self.conn.execute('UPDATE cameras SET state="idle", last_stop=? WHERE id=?', (now + 5, cam['id']))
        self.conn.commit()
        with mock.patch.object(studio, 'paste') as m_paste:
            studio.deliver(self.conn)
            m_paste.assert_called_once()
            self.assertIn('补一句：记得更新文档', m_paste.call_args[0][1])
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', tgt)), 0)

    def test_preinvocation_inv0_merges_context_and_pending_into_single_json(self):
        key, cam = self._make_crew('inv0-merge', prov='gemini', sid='conv-inv0', running=True)
        tgt = studio.target_of(cam)
        ch = studio.channel_of(cam)
        studio.post(self.conn, 'executive', ch, 'chat', '刚补充的要求', target=tgt)
        out = self._run_hook_prompt_agy(cam, {
            'conversationId': 'conv-inv0',
            'invocationNum': 0,
            'lastUserInput': '继续 #1 inv0-merge',
        })
        # 必须是单段合法 JSON，不能拼接出两段 JSON
        data = json.loads(out)
        steps = data.get('injectSteps') or []
        self.assertEqual(len(steps), 2)
        self.assertIn('[麻薯电脑秘书 · 状态文件]', steps[0]['systemMessage']['systemMessage'])
        self.assertIn('刚补充的要求', steps[1]['systemMessage']['systemMessage'])

    def test_agy_wrap_reason_and_low_priority_guards(self):
        key, cam = self._make_crew('guards', prov='gemini', sid='conv-guard', running=True)
        tgt = studio.target_of(cam)
        ch = studio.channel_of(cam)

        # 仅有 piggyback_only 时不消费
        studio.post(self.conn, 'system', ch, 'notice', '[点对点 #1 → #2] fyi', target=tgt)
        self.assertEqual(self._run_hook_prompt_agy(cam, {'conversationId': 'conv-guard', 'invocationNum': 2}), '')
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', tgt)), 1)

        # 机位正在交接（wrap_reason 非空）时，不吞掉新来的用户消息
        studio.post(self.conn, 'executive', ch, 'chat', '留给新会话的消息', target=tgt)
        self.conn.execute('UPDATE cameras SET wrap_reason="handoff" WHERE id=?', (cam['id'],))
        self.conn.commit()
        self.assertEqual(self._run_hook_prompt_agy(cam, {'conversationId': 'conv-guard', 'invocationNum': 3}), '')
        self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', tgt)), 2)

    def test_non_agy_providers_still_paste_immediately_when_running(self):
        for prov in ('claude', 'codex', 'opencode'):
            key, cam = self._make_crew(f'run-{prov}', prov=prov, sid=f'sid-{prov}', running=True)
            tgt = studio.target_of(cam)
            ch = studio.channel_of(cam)
            studio.post(self.conn, 'executive', ch, 'chat', f'给 {prov} 的插话', target=tgt)
            with mock.patch.object(studio, 'paste') as m_paste:
                studio.deliver(self.conn)
                m_paste.assert_called_once()
                self.assertIn(f'给 {prov} 的插话', m_paste.call_args[0][1])
            self.assertEqual(len(studio.rows(self.conn, 'SELECT * FROM messages WHERE target=? AND delivered=0', tgt)), 0)

    def test_live_replies_thinking_pending_and_no_stale_received_message(self):
        key, cam = self._make_crew('live-ux', prov='gemini', sid='conv-live-ux', running=True)
        tgt = studio.target_of(cam)
        ch = studio.channel_of(cam)

        now = time.time()
        iso_old = datetime.datetime.fromtimestamp(now - 17 * 3600).astimezone().isoformat(timespec='seconds')
        iso_turn = datetime.datetime.fromtimestamp(now - 20).astimezone().isoformat(timespec='seconds')
        iso_step = datetime.datetime.fromtimestamp(now - 10).astimezone().isoformat(timespec='seconds')

        # 17 小时前的旧用户消息（已投递）
        self.conn.execute(
            'INSERT INTO messages(ts, sender, channel, film_id, seq_key, target, kind, text, delivered) VALUES(?,?,?,?,?,?,?,?,1)',
            (iso_old, 'executive', ch, 'builda', key, tgt, 'chat', '继续啊，下一步是啥，继续推进'),
        )
        # 20 秒前的工单答复 #633 拉起新一轮（已投递）
        self.conn.execute(
            'INSERT INTO messages(ts, sender, channel, film_id, seq_key, target, kind, text, delivered) VALUES(?,?,?,?,?,?,?,?,1)',
            (iso_turn, 'producer', ch, 'builda', key, tgt, 'answer', '[请示 #633 已答复] 改用方案 A 继续推进'),
        )
        # 刚发的一条用户实时插话（待 PreInvocation 注入，delivered=0）
        studio.post(self.conn, 'executive', ch, 'chat', '记得顺便修一下暗色主题对比度', target=tgt)
        self.conn.execute('UPDATE cameras SET last_active=?, last_stop=? WHERE id=?', (now - 15, now - 3600, cam['id']))
        self.conn.commit()

        self._write_agy_transcript('conv-live-ux', [
            {
                'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
                'created_at': iso_turn,
                'content': '<USER_REQUEST>\n[请示 #633 已答复] 改用方案 A 继续推进\n</USER_REQUEST>',
            },
            {
                'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
                'created_at': iso_step, 'model': 'gemini-4-neon-high', 'output_tokens': 180,
                'thinking': 'Analyzing deliver() and PreInvocation hooks. Next I will patch studio.py and verify unit tests.',
                'content': '',
                'tool_calls': [
                    {'name': 'run_command', 'args': {'CommandLine': 'cd /repo && pytest', 'toolSummary': 'Run unit test suite'}},
                ],
            },
        ])

        lv = studio.live_replies(self.conn)[ch]
        self.assertEqual(lv['provider'], 'gemini')
        self.assertIn('Analyzing deliver()', lv['thinking_preview'])
        self.assertEqual(lv['tool'], 'Bash · Run unit test suite')
        self.assertEqual(lv['turn_trigger'], '[请示 #633 已答复] 改用方案 A 继续推进')
        self.assertNotIn('继续啊', lv['turn_trigger'])
        self.assertEqual(len(lv['pending_inputs']), 1)
        self.assertEqual(lv['pending_inputs'][0]['text'], '记得顺便修一下暗色主题对比度')
        self.assertIsNotNone(lv['turn_start'])

        # PreInvocation 消费插话后：pending_inputs 消失，turn_trigger 切换为刚读入的新插话
        self._run_hook_prompt_agy(cam, {'conversationId': 'conv-live-ux', 'invocationNum': 2})
        lv2 = studio.live_replies(self.conn)[ch]
        self.assertNotIn('pending_inputs', lv2)
        self.assertEqual(lv2['turn_trigger'], '记得顺便修一下暗色主题对比度')

    def test_turn_trigger_empty_when_only_17h_old_message_and_no_turn_input(self):
        key, cam = self._make_crew('no-stale', prov='claude', sid='', running=True)
        tgt = studio.target_of(cam)
        ch = studio.channel_of(cam)
        now = time.time()
        iso_old = datetime.datetime.fromtimestamp(now - 17 * 3600).astimezone().isoformat(timespec='seconds')
        self.conn.execute(
            'INSERT INTO messages(ts, sender, channel, film_id, seq_key, target, kind, text, delivered) VALUES(?,?,?,?,?,?,?,?,1)',
            (iso_old, 'executive', ch, 'builda', key, tgt, 'chat', '十七小时前的陈年旧消息'),
        )
        self.conn.execute('UPDATE cameras SET started_at=?, last_active=?, last_stop=0 WHERE id=?', (now - 10, now - 5, cam['id']))
        self.conn.commit()
        lv = studio.live_replies(self.conn)[ch]
        self.assertEqual(lv['turn_trigger'], '')

    def test_frontend_live_html_logic_via_node(self):
        if not shutil.which('node'):
            self.skipTest('node not installed')
        app_js = (CODE_ROOT / 'web' / 'app.js').read_text()
        start_idx = app_js.index('function msgTsSec(')
        end_idx = app_js.index('function healthBanner(')
        snippet = app_js[start_idx:end_idx]
        now_sec = int(time.time())
        old_iso = datetime.datetime.fromtimestamp(now_sec - 17 * 3600).astimezone().isoformat(timespec='seconds')
        cur_iso = datetime.datetime.fromtimestamp(now_sec - 5).astimezone().isoformat(timespec='seconds')
        script = f"""
const current = 'builda/f1';
let detailOn = false;
let detailData = null, detailFor = null;
const camOfChannel = () => null;
const liveTools = {{}};
let mockMsgs = [];
const channelMessages = () => mockMsgs;
const whoOf = () => ['子脑'];
const avOf = () => '';
const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const md = (s) => '<p>' + esc(s) + '</p>';
const icon = (n) => '<i class="ic-' + n + '"></i>';
const opened = new Set();
const detailsOpen = (k) => opened.has(k) ? 'open' : '';
const liveText = () => '正在用 Bash · Run tests';
const toolName = (s) => s;
const healthBanner = () => '';
const chatFull = () => false, isHubCh = () => false;
const fmtDur = (s) => `${{Math.round(s)}}s`;
const firstLine = (t, n = 90) => {{
  const l = String(t || '').split('\\n').map((x) => x.replace(/^[#>*\\-\\s]+/, '').trim()).find(Boolean) || '';
  return l.length > n ? l.slice(0, n) + '…' : l;
}};
{snippet}

// 1. 17 小时前的旧用户消息，本轮无 turn_trigger -> 绝不渲染「收到：」
mockMsgs = [{{ sender: 'executive', kind: 'chat', ts: {json.dumps(old_iso)}, text: '继续啊，下一步是啥，继续推进' }}];
const h1 = liveHtml({{ role: 'crew', name: '橄榄树', film_id: 'builda', text: '', tool: 'Bash · Run tests',
  thinking_preview: '正在核对 PreInvocation 注入逻辑', turn_trigger: '', turn_start: {now_sec - 10},
  pending_inputs: [{{ id: 1, sender: 'executive', text: '先停一下看日志', wait_sec: 25 }}] }});
if (h1.includes('继续啊')) throw new Error('stale 17h message leaked into liveHtml: ' + h1);
if (h1.includes('lv-got')) throw new Error('unexpected lv-got rendered: ' + h1);
if (!h1.includes('当前思路') || !h1.includes('正在核对 PreInvocation 注入逻辑')) throw new Error('missing thinking_preview');
if (!h1.includes('待下步读入') || !h1.includes('先停一下看日志') || !h1.includes('已等 25s')) throw new Error('missing pending_inputs');
if (!/<details class="chat-fold live-process"[^>]+>/.test(h1) || /<details[^>]+ open>/.test(h1)) throw new Error('work process must be closed by default');
if (h1.indexOf('先停一下看日志') > h1.indexOf('<details') || h1.indexOf('当前思路') < h1.indexOf('<details')) throw new Error('pending input stays visible and process belongs in the disclosure');

// 2. 有后端 turn_trigger -> 准确展示本轮触发，且有 l.text 时思考降为次级行
opened.add('live:builda/f1');
const h2 = liveHtml({{ role: 'crew', name: '橄榄树', film_id: 'builda',
  text: '开始读 a.txt。\\n\\n收到插话，已改读 b.txt。', progress_text: '收到插话，已改读 b.txt。', tool: '',
  thinking_preview: '已读完 a.txt 准备切换', turn_trigger: '[请示 #633 已答复] 改用方案 A', turn_start: {now_sec - 10} }});
if (!h2.includes('收到：[请示 #633 已答复] 改用方案 A')) throw new Error('missing turn_trigger in h2');
if (!h2.includes('lv-think sub') || !h2.includes('lv-text')) throw new Error('missing sub thinking or text in h2');
const foldAt = h2.indexOf('<details');
if (!/<details[^>]+ open>/.test(h2) || h2.indexOf('lv-text') < foldAt) throw new Error('full progress belongs in the open disclosure');
const collapsed = h2.slice(0, foldAt);
if (!collapsed.includes('已改读 b.txt') || collapsed.includes('开始读 a.txt')) throw new Error('only latest progress is visible outside the disclosure');

// 3. 本地本轮新发的用户消息（>= turn_start - 15）在无 turn_trigger 时允许兜底展示
mockMsgs.push({{ sender: 'executive', kind: 'chat', ts: {json.dumps(cur_iso)}, text: '本轮刚发的最新消息' }});
const h3 = liveHtml({{ role: 'crew', name: '橄榄树', film_id: 'builda', text: '', tool: '', turn_trigger: '', turn_start: {now_sec - 10} }});
if (!h3.includes('收到：本轮刚发的最新消息')) throw new Error('missing fresh local fallback in h3');
console.log('OK');
"""
        r = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        self.assertEqual(r.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
