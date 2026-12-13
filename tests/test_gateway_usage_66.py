"""#66 网关侧栏会话上下文占比 + 左下角所选设备的 AI 额度：
设备 /api/state 的 context_pct / limits 经 summarize_state 白名单透传，只有百分比、刷新时间和 CLI / 账号显示名，不带邮箱、令牌、key；
设备离线时左下角保留最后一次数据。"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gateway import app as gwapp  # noqa: E402
from gateway import portal  # noqa: E402

NOW = int(time.time())
LIMITS = {
    'claude': {'five_hour': {'used_percentage': 42.4, 'resets_at': NOW + 3600, 'secret': 'x'},
               'seven_day': {'used_percentage': 80, 'resets_at': NOW + 86400}, 'at': NOW, 'token': 'TOKEN-1'},
    'codex': {'accounts': [
        {'id': 'a1', 'label': 'boss@example.com', 'email': 'boss@example.com', 'status': 'ok', 'api_key': 'KEY-1',
         'quota': {'five_hour': {'used_percentage': 10, 'resets_at': (NOW + 600) * 1000}, 'seven_day': {'used_percentage': 55}}},
        {'id': 'a2', 'label': '备用号', 'status': 'ok', 'quota': {'five_hour': {'used_percentage': 3}}},
        {'id': 'a3', 'label': '停用号', 'status': 'ok', 'disabled': True, 'quota': {'five_hour': {'used_percentage': 99}}},
        {'id': 'a4', 'label': 'API 号', 'kind': 'api', 'status': 'ok', 'quota': {'billing': 'usage'}}]},
    'gemini': {'source': 'api_placeholder', 'remaining': 0.5},
    'opencode': {'today': 1.234, 'week': 5.0},
}
CTX_STATE = {
    'assistant': {'alive': True, 'context_pct': 0.31}, 'limits': LIMITS,
    'films': [{'id': 'p', 'title': 'P', 'producer': {'alive': True, 'context_pct': 0.66},
               'bots': [{'id': 'main', 'name': 'P', 'is_default': True, 'producer': {'alive': True, 'context_pct': 0.66}},
                        {'id': 'b2', 'name': 'B2', 'producer': {'alive': False, 'context_pct': 0.9}}],
               'sequences': [{'key': 'a', 'status': 'shooting', 'crew': {'alive': True, 'context_pct': 0.8}},
                             {'key': 'b', 'status': 'idle', 'crew': None, 'last': {'context_pct': 0.5}},
                             {'key': 'c', 'status': 'idle', 'crew': {'alive': True, 'context_pct': None}}]}]}


class ContextPctTest(unittest.TestCase):
    def test_ctx_only_for_running_sessions(self):
        out = gwapp.summarize_state(CTX_STATE)
        self.assertEqual(out['assistant']['ctx'], 31)
        self.assertNotIn('ctx', gwapp.summarize_state({'assistant': {'alive': False, 'context_pct': 0.3}})['assistant'])
        p = out['projects'][0]
        self.assertEqual(p['ctx'], 66)
        self.assertEqual({b['id']: b.get('ctx') for b in p['bots']}, {'main': 66, 'b2': None})   # 没在跑的 bot 不给数
        self.assertEqual({s['key']: s.get('ctx') for s in p['sessions']}, {'a': 80, 'b': None, 'c': None})

    def test_garbage_is_ignored(self):
        for bad in ('x', True, None, [1]):
            self.assertIsNone(gwapp._ctx({'alive': True, 'context_pct': bad}))
        self.assertEqual(gwapp._ctx({'alive': True, 'context_pct': 7}), 100)       # 超 100% 封顶


class QuotaSummaryTest(unittest.TestCase):
    def test_whitelist_has_no_secrets(self):
        q = gwapp.summarize_state(CTX_STATE)['quota']
        text = json.dumps(q, ensure_ascii=False)
        for bad in ('boss@example.com', '@', 'TOKEN-1', 'KEY-1', 'secret', 'token', 'api_key', 'email'):
            self.assertNotIn(bad, text)
        by = {i['label']: i for i in q['items']}
        self.assertEqual(by['Claude']['h5'], {'used': 42, 'resets_at': NOW + 3600})
        self.assertEqual(by['Claude']['wk']['used'], 80)
        # 多个 Codex 号：邮箱样的标签换成「账号 N」，停用的、按量的号不显示
        self.assertEqual(sorted(k for k in by if k.startswith('Codex')), ['Codex · 备用号', 'Codex · 账号 1'])
        self.assertEqual(by['Codex · 账号 1']['h5']['resets_at'], NOW + 600)            # 毫秒时间戳折成秒
        self.assertNotIn('Gemini', by)                                                   # 占位值不是真额度
        self.assertEqual((by['OpenCode']['cost_today'], by['OpenCode']['cost_week']), (1.23, 5.0))
        self.assertEqual(q['at'], NOW)

    def test_missing_limits(self):
        for st in (None, {}, {'limits': None}, {'limits': {'claude': {'waiting': True}}}):
            self.assertEqual(gwapp.summarize_state(st)['quota']['items'], [])


class OfflineLastQuotaTest(unittest.TestCase):
    """设备离线 / 取数失败时，左下角显示最后一次拿到的额度和时间。"""
    def make(self):
        gw = gwapp.Gateway.__new__(gwapp.Gateway)
        gw.clock = lambda: 1700000000.0
        gw._quota_last = {}
        gw._ov_cache, gw._ov_inflight = {}, {}
        online = {'v': True}
        gw.hub = type('H', (), {'online': lambda self, did: online['v']})()

        async def fetch(d):
            if online['v']:
                return CTX_STATE
            raise gwapp.TunnelError('设备离线')
        gw._fetch_state = fetch
        return gw, online

    def test_last_quota_kept_when_offline(self):
        gw, online = self.make()
        d = {'id': 7}
        ok = asyncio.run(gw.device_summary(d))
        self.assertEqual(ok['status'], 'ok')
        self.assertTrue(ok['quota']['items'])
        online['v'] = False
        off = asyncio.run(gw.device_summary(d))
        self.assertEqual(off['status'], 'offline')
        self.assertEqual(off['quota'], ok['quota'])
        self.assertEqual(off['quota_seen_at'], 1700000000)
        self.assertEqual(asyncio.run(gw.device_summary({'id': 8}))['status'], 'offline')     # 从没取到过的设备没有额度字段
        self.assertNotIn('quota', asyncio.run(gw.device_summary({'id': 8})))


class PortalMarkupTest(unittest.TestCase):
    def test_portal_shows_ctx_and_quota_footer(self):
        page = portal.APP_PAGE
        self.assertIn('id="quota"', page)
        for fn in ('function ctxChip(', 'function quotaHtml(', 'function quotaDev('):
            self.assertIn(fn, page)
        for field in ('b.ctx', 's.ctx', 'a.ctx', 'd.quota', 'quota_seen_at'):
            self.assertIn(field, page)

    @unittest.skipUnless(shutil.which('node'), '需要 node 渲染左下角额度')
    def test_quota_footer_follows_selected_device_and_keeps_last_data_offline(self):
        src = portal.APP_SCRIPT
        code = src[src.index('function quotaDev('):src.index('function curTitle(')]
        script = """
const assert = require('node:assert/strict');
const esc = s => String(s ?? ''); const devName = d => d.label || d.name; const ago = t => t ? '3 分钟前' : '从未';
const mashuDev = () => null; const live = d => d.status === 'ok'; const devF = () => null;
let SEL = null, DEVS = [];
""" + code + """
const now = Math.floor(Date.now() / 1000);
const q = { at: now, items: [{ cli: 'claude', label: 'Claude', h5: { used: 90, resets_at: now + 7200 }, wk: { used: 20, resets_at: now - 5 } },
  { cli: 'opencode', label: 'OpenCode', cost_today: 1.5, cost_week: 3 }] };
DEVS = [{ name: 'a', status: 'ok', quota: q }, { name: 'b', status: 'ok', quota: { at: now, items: [{ cli: 'codex', label: 'Codex', h5: { used: 5 } }] } },
        { name: 'c', status: 'offline', quota: q, quota_seen_at: now - 600 }, { name: 'd', status: 'ok' }];
SEL = { dev: 'a' };
let h = quotaHtml();
assert.match(h, /AI 额度 · <b[^>]*>a</); assert.match(h, /gq-r hi/); assert.match(h, /90%/);
assert.ok(!h.includes('20%'));
assert.match(h, /今日 \\$1\\.50/);
SEL = { dev: 'b' };
h = quotaHtml(); assert.match(h, /Codex/); assert.ok(!h.includes('Claude'));
SEL = { dev: 'c' };
h = quotaHtml(); assert.match(h, /最后数据 3 分钟前/); assert.match(h, /20%/);
SEL = { dev: 'd' }; assert.equal(quotaHtml(), '');
"""
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), '需要 node 渲染侧栏占比')
    def test_ctx_chip_levels(self):
        src = portal.APP_SCRIPT
        code = src[src.index('function ctxChip('):src.index('function seqHtml(')]
        script = 'const assert = require("node:assert/strict");' + code + """
assert.equal(ctxChip(undefined), ''); assert.equal(ctxChip(null), '');
assert.match(ctxChip(30), /class="ctx "[^>]*>30%/); assert.match(ctxChip(61), /ctx mid/); assert.match(ctxChip(80), /ctx hi/);
"""
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


class FootRunningTest(unittest.TestCase):
    """用户 12-13：左下角第一行数当前账号自己在线设备上在跑的 agent（主脑 + bot + worker），箭头收起后只留这一行。"""

    @unittest.skipUnless(shutil.which('node'), '需要 node 渲染左下角')
    def test_running_count_and_fold(self):
        src = portal.APP_SCRIPT
        code = src[src.index('let QUOTA_FOLD'):src.index('// 左下角额度（#66）')]
        script = """
const assert = require('node:assert/strict');
const esc = s => String(s ?? ''); const devName = d => d.name; const live = d => d.status === 'ok';
const load = (k, d) => d; const sdot = k => `<i class="${k}"></i>`;
const RUN = ['busy', 'followup', 'relay', 'queued', 'waiting', 'peer'];
const projBots = p => p.bots || [];
let QH = '<div>Q</div>'; const quotaHtml = () => QH;
let DEVS = [];
""" + code + """
DEVS = [{ name: 'a', mine: true, status: 'ok', assistant: { state: 'busy' },
          projects: [{ bots: [{ state: 'busy' }, { state: 'idle' }], sessions: [{ state: 'queued' }, { state: 'done' }] }] },
        { name: 'b', mine: true, status: 'offline', projects: [{ sessions: [{ state: 'busy' }] }] },
        { name: 'c', mine: false, status: 'ok', projects: [{ sessions: [{ state: 'busy' }] }] }];
let h = footHtml();
assert.match(h, /<b>3<\/b> 个 agent 在跑/); assert.match(h, /data-qfold/); assert.match(h, /<div>Q<\/div>/);
QUOTA_FOLD = true; h = footHtml();
assert.match(h, /<b>3<\/b> 个 agent 在跑/); assert.ok(!h.includes('<div>Q</div>')); assert.match(h, /AI 额度<svg class="gq-ar up"/);
QH = ''; h = footHtml(); assert.ok(!h.includes('data-qfold')); assert.match(h, /个 agent 在跑/);
DEVS = []; assert.equal(footHtml(), '');
"""
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
