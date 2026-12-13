"""#47 网关 /app 左侧栏照麻薯网页侧栏重做（#48 起左侧改成 麻薯置顶 / Bots / 工作区 三段，见 BotsSidebarTest）：
- 摘要接口新增字段（detail_since、blocker_kind）仍是白名单；
- 网关侧栏的状态键 / 文案 / 筛选分组与 web/app.js 一致（防两份实现漂移）；
- 跨设备状态胶囊合计、「需要我」只汇总自有设备、搜索 #编号 / 项目名 / 设备名；
- 选中同步：只认当前设备 iframe 且 origin 是该设备地址的 postMessage；
- 内嵌模式：进入页只在 embed=1 且确在框架里时记下主站 origin；麻薯页据此隐藏侧栏、只向主站 origin 发通知。"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import BASE, GatewayEnv, start_connector  # noqa: E402

from gateway import app as gwapp  # noqa: E402
from gateway import portal  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
STYLE_CSS = (ROOT / 'web' / 'style.css').read_text(encoding='utf-8')
MAIN = f'http://{BASE}'


def need_node(t):
    if not shutil.which('node'):
        raise unittest.SkipTest('需要 node 运行网关侧栏脚本测试')


def node(code):
    proc = subprocess.run(['node', '-e', code], capture_output=True, text=True, timeout=20)
    if proc.returncode != 0:
        raise AssertionError(f'node 执行失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}')
    return json.loads(proc.stdout)


def js_const(src, name, closer):
    m = re.search(r'const ' + name + r' = (.*?' + re.escape(closer) + ')', src, re.S)
    assert m, name
    return m.group(1)


# 网关 APP_SCRIPT 在 node 里跑：给最小的 DOM / 存储桩，脚本只在 DOMContentLoaded 里碰页面
GW_STUBS = """
const document = { addEventListener() {}, querySelector() { return null; }, hidden: false };
const localStorage = { getItem() { return null; }, setItem() {} };
const window = { addEventListener() {} };
"""


def run_gateway(body):
    return node("'use strict';\n" + GW_STUBS + portal.APP_SCRIPT + '\n' + body)


def sess(key, num, title, state, detail='', since=None, pending=0):
    return {'key': key, 'num': num, 'title': title, 'state': state, 'pending': pending, 'detail': detail,
            'detail_since': since, 'blocker_kind': None}


DEVS = [
    {'name': 'studio', 'label': '工作室', 'mine': True, 'perm': 'control', 'owner': 'admin', 'status': 'ok', 'online': True,
     'url': f'http://studio.{BASE}', 'pending': 2,
     'assistant': {'state': 'idle', 'pending': 0, 'detail': '空闲', 'detail_since': None},
     'projects': [{'id': 'mashu', 'title': '麻薯电脑管家', 'state': 'busy', 'pending': 2, 'detail': '', 'detail_since': None,
                   'archived': 0, 'sessions': [
                       sess('37-a', 37, '多问题选项卡', 'approve', '等用户审批 上线', pending=1),
                       sess('12-b', 12, '侧栏重做', 'busy', '正在改 portal.py', since=1),
                       sess('8-c', 8, '老功能', 'done', '已完成'),
                       sess('9-d', 9, '等外部', 'blocked', '阻塞：等你登录', pending=1)]}]},
    {'name': 'laptop', 'label': '家里', 'mine': False, 'perm': 'read', 'owner': 'bob', 'status': 'ok', 'online': True,
     'url': f'http://laptop.{BASE}', 'pending': 1,
     'assistant': {'state': 'answer', 'pending': 1, 'detail': '等用户回复', 'detail_since': None},
     'projects': [{'id': 'caesar', 'title': '凯撒文档', 'state': 'idle', 'pending': 0, 'detail': '', 'detail_since': None,
                   'archived': 3, 'sessions': [
                       sess('5-x', 5, '文档治理', 'answer', '等用户回复'),
                       sess('120-y', 120, '编号一百二十', 'idle', '空闲')]}]},
    {'name': 'old', 'label': '旧电脑', 'mine': True, 'perm': 'control', 'owner': 'admin', 'status': 'offline',
     'online': False, 'url': f'http://old.{BASE}', 'last_seen': 1},
]


class SummaryFieldsTest(unittest.TestCase):
    def test_new_fields_whitelisted_and_defaulted(self):
        st = {'assistant': {'alive': True}, 'assistant_detail': '空闲', 'assistant_detail_since': 1700000000,
              'films': [{'id': 'p', 'title': 'P', 'detail': '等 #3', 'detail_since': 1700000100,
                         'producer': {'alive': True, 'detail_since': 1}, 'path': '/secret',
                         'sequences': [
                             {'key': 'a', 'num': 1, 'status': 'blocked', 'detail': '阻塞：登录', 'detail_since': 1700000200,
                              'blocker_kind': 'user', 'blocker': 'SECRET-BLOCKER', 'handoff': {'x': 1}},
                             {'key': 'b', 'num': 2, 'status': 'wait', 'detail_since': 'bad', 'blocker_kind': '<script>'},
                             {'key': 'c', 'num': 3, 'status': 'idle', 'detail_since': True}]}]}
        out = gwapp.summarize_state(st)
        self.assertEqual(out['assistant']['detail_since'], 1700000000)
        p = out['projects'][0]
        self.assertEqual(p['detail_since'], 1700000100)
        s = {x['key']: x for x in p['sessions']}
        self.assertEqual((s['a']['detail_since'], s['a']['blocker_kind']), (1700000200, 'user'))
        self.assertEqual((s['b']['detail_since'], s['b']['blocker_kind']), (None, None))
        self.assertIsNone(s['c']['detail_since'])
        self.assertEqual(set(s['a']), {'key', 'num', 'title', 'state', 'pending', 'detail', 'detail_since', 'blocker_kind'})
        text = json.dumps(out, ensure_ascii=False)
        for bad in ('SECRET-BLOCKER', '/secret', 'handoff', '<script>'):
            self.assertNotIn(bad, text)

    def test_old_device_without_fields(self):
        out = gwapp.summarize_state({'films': [{'id': 'p', 'sequences': [{'key': 'k', 'status': 'idle'}]}]})
        self.assertIsNone(out['assistant']['detail_since'])
        self.assertIsNone(out['projects'][0]['detail_since'])
        self.assertIsNone(out['projects'][0]['sessions'][0]['blocker_kind'])
        # 子脑的时长没有挂在项目上时，从 producer 取
        out = gwapp.summarize_state({'films': [{'id': 'p', 'producer': {'detail_since': 1700000000}, 'sequences': []}]})
        self.assertEqual(out['projects'][0]['detail_since'], 1700000000)


class ConsistencyTest(unittest.TestCase):
    """网关侧栏是独立页面里的一份精简实现：状态键、文案、筛选分组、排序必须和麻薯网页一致。"""

    def setUp(self):
        need_node(self)

    def test_js_tables_match_mashu_web(self):
        tables = [('ST', '\n};'), ('ST_TIP', '};'), ('FILTERS', ']]];'), ('ST_RANK', '};')]
        code = 'const out = {};\n'
        for name, closer in tables:
            code += (f'out.web_{name} = {js_const(APP_JS, name, closer).rstrip(";")};\n'
                     f'out.gw_{name} = {js_const(portal.APP_SCRIPT, name, closer).rstrip(";")};\n')
        code += f'out.web_SEQ_ST = {js_const(APP_JS, "SEQ_ST", "};").rstrip(";")};\n'
        code += 'console.log(JSON.stringify(out));'
        out = node(code)
        for name, _ in tables:
            self.assertEqual(out['gw_' + name], out['web_' + name], name)
        # 网关后端把设备状态归成侧栏状态键的那张表，也要和麻薯网页一致
        self.assertEqual(gwapp.SEQ_ST, out['web_SEQ_ST'])
        # 后端排序表另含 stuck / apierr（网页里按 9 排在最后，网关摘要把它们和阻塞放一起），其余键必须一致
        self.assertEqual({k: v for k, v in gwapp.ST_RANK.items() if k in out['web_ST_RANK']}, out['web_ST_RANK'])


class SidebarRenderTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def render(self, filt=None, q='', sel=None):
        return run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)};
FILTER = {json.dumps(filt)}; Q = {json.dumps(q, ensure_ascii=False)}; SEL = {json.dumps(sel)};
for (const d of DEVS) for (const p of d.projects || []) for (const b of projBots(p)) OPEN_PJ.add(d.name + '|' + b.channel);   // #63：默认收起，这里先全展开
console.log(JSON.stringify({{counts: counts(), html: listHtml()}}));
""")

    def test_counts_across_devices(self):
        out = self.render()
        c = {k: n for k, _, n in out['counts']}
        # 两台在线设备共 6 个会话；需要我 = 自有设备待审批 + 阻塞；离线设备不计
        self.assertEqual(c, {'all': 6, 'need': 2, 'busy': 1, 'idle': 1, 'done': 1})

    def test_search(self):
        html = self.render(q='#12')['html']
        self.assertIn('侧栏重做', html)
        self.assertNotIn('编号一百二十', html)                           # #12 精确匹配，不命中 #120
        self.assertNotIn('多问题选项卡', html)
        html = self.render(q='凯撒')['html']
        self.assertIn('文档治理', html)
        self.assertNotIn('侧栏重做', html)
        html = self.render(q='家里')['html']                           # 设备名：整台设备列出
        self.assertIn('文档治理', html)
        self.assertIn('编号一百二十', html)
        self.assertNotIn('侧栏重做', html)
        self.assertIn('没有符合条件', self.render(q='zzz-不存在')['html'])
        full = self.render()['html']
        self.assertIn('侧栏重做', full)
        self.assertNotIn('编号一百二十', full)

    def test_detail_compaction_matches_mashu(self):
        out = run_gateway("""console.log(JSON.stringify([compactDetail('阻塞：等你登录', 0, 'blocked').text,
          compactDetail('等用户审批 上线', 0, 'approve').text, compactDetail('空闲', 0, 'idle').text,
          ageCompact(5), ageCompact(125), ageCompact(60 * 30)]));""")
        self.assertEqual(out, ['等你登录', '审批 上线', '', '5分', '2h5m', '1天'])


DEVS2 = [
    {'name': 'studio', 'label': '工作室', 'mine': True, 'perm': 'control', 'owner': 'admin', 'status': 'ok', 'online': True,
     'url': f'http://studio.{BASE}', 'pending': 2,
     'assistant': {'state': 'idle', 'pending': 0, 'detail': '空闲', 'detail_since': None},
     'projects': [
         {'id': 'mashu', 'title': '麻薯电脑管家', 'state': 'busy', 'pending': 0, 'detail': '在等 #37', 'detail_since': 1,
          'archived': 2, 'sessions': [
              sess('37-a', 37, '多问题选项卡', 'approve', '等用户审批 上线', pending=1),
              sess('12-b', 12, '侧栏重做', 'busy', '正在改 portal.py', since=1),
              sess('8-c', 8, '老功能', 'done', '已完成')]},
         {'id': 'idlep', 'title': '空项目', 'state': 'rest', 'pending': 0, 'detail': '', 'detail_since': None,
          'archived': 0, 'sessions': []},
         {'id': 'relayp', 'title': '中转项目', 'state': 'answer', 'pending': 1, 'detail': '等用户回复 选方案', 'detail_since': None,
          'archived': 0, 'sessions': [sess('3-r', 3, '闲着的', 'idle', '空闲')]}]},
    {'name': 'home', 'label': '家中', 'mine': True, 'perm': 'control', 'owner': 'admin', 'status': 'ok', 'online': True,
     'url': f'http://home.{BASE}', 'pending': 0,
     'assistant': {'state': 'idle', 'pending': 0, 'detail': '', 'detail_since': None},
     'projects': [{'id': 'game', 'title': '小游戏', 'state': 'idle', 'pending': 0, 'detail': '', 'detail_since': None,
                   'archived': 0, 'sessions': [sess('1-g', 1, '关卡编辑器', 'busy', '正在画地图')]}]},
    {'name': 'old', 'label': '旧电脑', 'mine': True, 'perm': 'control', 'owner': 'admin', 'status': 'offline',
     'online': False, 'url': f'http://old.{BASE}', 'last_seen': 1},
    {'name': 'laptop', 'label': '笔记本', 'mine': False, 'perm': 'read', 'owner': 'bob', 'status': 'ok', 'online': True,
     'url': f'http://laptop.{BASE}', 'pending': 1,
     'assistant': {'state': 'answer', 'pending': 1, 'detail': '等用户回复', 'detail_since': None},
     'projects': [{'id': 'caesar', 'title': '凯撒文档', 'state': 'idle', 'pending': 0, 'detail': '', 'detail_since': None,
                   'archived': 3, 'sessions': [
                       sess('5-x', 5, '文档治理', 'answer', '等用户回复'),
                       sess('120-y', 120, '编号一百二十', 'idle', '空闲')]}]},
]

MEM_STUBS = """
const document = { addEventListener() {}, querySelector() { return null; }, hidden: false };
const __mem = {};
const localStorage = { getItem(k) { return k in __mem ? __mem[k] : null; }, setItem(k, v) { __mem[k] = String(v); } };
const window = { addEventListener() {} };
"""


class BotSummaryTest(unittest.TestCase):
    def test_bot_detail_from_producer_and_still_whitelisted(self):
        st = {'films': [{'id': 'p', 'title': 'P', 'path': '/secret/path', 'token': 'TKN',
                         'producer': {'alive': True, 'busy': True, 'detail': '等 #3 回复', 'detail_since': 1700000000,
                                      'session_id': 'SID-SECRET', 'cwd': '/secret/cwd'},
                         'sequences': []}]}
        p = gwapp.summarize_state(st)['projects'][0]
        self.assertEqual((p['detail'], p['detail_since']), ('等 #3 回复', 1700000000))
        self.assertEqual(set(p), {'id', 'title', 'state', 'pending', 'detail', 'detail_since', 'sessions', 'archived'})
        text = json.dumps(gwapp.summarize_state(st), ensure_ascii=False)
        for bad in ('/secret', 'TKN', 'SID-SECRET'):
            self.assertNotIn(bad, text)
        # 项目上自己有说明时以项目为准
        st['films'][0]['detail'] = '项目说明'
        self.assertEqual(gwapp.summarize_state(st)['projects'][0]['detail'], '项目说明')


class BotsSidebarTest(unittest.TestCase):
    """#48：左侧 麻薯置顶 / Bots（下挂 worker）/ 工作区 三段；设备筛选、状态胶囊、搜索可叠加。"""

    def setUp(self):
        need_node(self)

    def render(self, filt=None, q='', sel=None, devf=None, mashu=None, ws_open=False, ws_items=(), opened=None, me=None, order=None, shared_open=False):
        return run_gateway(f"""
DEVS = {json.dumps(DEVS2, ensure_ascii=False)};
FILTER = {json.dumps(filt)}; Q = {json.dumps(q, ensure_ascii=False)}; SEL = {json.dumps(sel)};
if ({json.dumps(shared_open)}) SHARED_OPEN.add('laptop');
if ({json.dumps(devf)}) {{
  const elements = {{}};
  document.querySelector = key => elements[key] ||= {{}};
  setDevF({json.dumps(devf)});
}}
MASHU = {json.dumps(mashu)}; WS_OPEN = {json.dumps(ws_open)};
WS_ITEMS = new Set({json.dumps(list(ws_items))}); ORDER = cleanOrder({json.dumps(order)});
for (const d of DEVS) for (const p of d.projects || []) for (const b of projBots(p)) {{ const k = d.name + '|' + b.channel; if ({json.dumps(opened)} === null || {json.dumps(opened)}.includes(k)) OPEN_PJ.add(k); }}
ME = {json.dumps(me or {'username': 'admin', 'role': 'admin'})};
console.log(JSON.stringify({{counts: Object.fromEntries(counts().map(([k, _, n]) => [k, n])), html: listHtml(),
  dev: devBoardHtml(), title: curTitle(), mashu: (mashuDev() || {{}}).name || null}}));
""")

    @staticmethod
    def bots(html):
        """Bots 段里 bot 卡的顺序（data-ch = 项目 id）。"""
        sec = html[html.index('Bots<b>'):html.index('data-ws-sec')]
        return re.findall(r'class="bot-head [^"]*"[^>]*? data-dev="([^"]+)" data-ch="([^"]+)"', sec)

    def test_three_sections_order_and_default(self):
        out = self.render()
        html = out['html']
        self.assertLess(html.index('mashu-top'), html.index('Bots<b>'))
        self.assertLess(html.index('Bots<b>'), html.index('data-ws-sec'))
        self.assertIn('Bots<b>5</b>', html)
        # 麻薯置顶卡：没选过就用第一台在线的自己设备；界面叫「麻薯」，下拉只列自己的设备（含离线）
        self.assertEqual(out['mashu'], 'studio')
        top = html[:html.index('Bots<b>')]
        self.assertIn('data-dev="studio" data-ch="assistant" data-mashu="1"', top)
        self.assertIn('<span class="t">麻薯</span>', top)
        self.assertNotIn('主脑', re.sub(r'title="[^"]*"', '', top))
        opts = re.findall(r'<option value="([^"]+)"', top)
        self.assertEqual(opts, ['studio', 'home', 'old'])
        self.assertIn('旧电脑（离线）', top)
        # 自有设备在前，分享设备默认只显示组标题。
        own = [('studio', 'mashu'), ('studio', 'relayp'), ('studio', 'idlep'), ('home', 'game')]
        self.assertEqual(self.bots(html), own)
        self.assertEqual(re.findall(r'data-gdev="([^"]+)"', html), ['studio', 'home', 'old', 'laptop'])
        self.assertIn('data-gtoggle="laptop" role="button" aria-expanded="false"', html)
        self.assertNotIn('主脑 · 笔记本', html)
        html = self.render(shared_open=True)['html']
        self.assertIn('data-gtoggle="laptop" role="button" aria-expanded="true"', html)
        self.assertEqual(self.bots(html), own + [('laptop', 'caesar')])
        # 组标题带设备名和 bot 数；bot 卡副标题不再重复设备名；worker 卡挂在 bot 下面（两行卡，与 #47 一致）
        self.assertRegex(html, r'<span class="gh-t">工作室</span><b>3</b>')
        self.assertIn('<span class="bd"></span><span class="tag" title="来自 bob">分享来的 · 只读</span>', html)
        self.assertIn('<span class="bt">凯撒文档</span>', html)
        card = html[html.index('data-ch="mashu"'):html.index('data-ch="relayp"')]
        for t in ('多问题选项卡', '侧栏重做', 'class="t-line"', 'class="st-detail', '已完成（1）', '3 worker · 1 在跑'):
            self.assertIn(t, card)
        idle = html[html.index('data-ch="idlep"'):]
        self.assertIn('没有 worker', idle[:1500])
        # 其他设备的主脑归到 Bots 段末尾（标「主脑 · 设备名」），离线自有设备也在共享设备前
        self.assertLess(html.index('data-ch="idlep"'), html.index('主脑 · 笔记本'))          # 主脑排在自己那组的组尾
        self.assertLess(html.index('data-ch="caesar"'), html.index('主脑 · 笔记本'))
        self.assertLess(html.index('主脑 · 家中'), html.index('离线 · 最后在线'))
        self.assertNotIn('主脑 · 工作室', html)
        # 工作区段默认折叠，只显示标题和数量
        self.assertIn('工作区<b>5</b>', html)
        self.assertNotIn('class="ws-row"', html)
        # 设备筛选：全部 + 每台设备，离线的变灰
        self.assertIn('全部设备', out['dev'])
        self.assertRegex(out['dev'], r'class="fcap dcap\s+off" data-dfilter="old"')
        self.assertNotIn('<script', html)

    def test_group_order_user_order_and_collapse(self):
        gd = lambda out: re.findall(r'data-gdev="([^"]+)"', out['html'])
        self.assertEqual(gd(self.render()), ['studio', 'home', 'old', 'laptop'])
        # 用户排过：组按用户顺序（同组离线排末尾）；没排进去的设备排在已排的后面
        out = self.render(shared_open=True, order={'devices': ['laptop', 'home', 'studio'], 'bots': {'studio': ['idlep', 'mashu']}})
        self.assertEqual(gd(out), ['home', 'studio', 'old', 'laptop'])
        # 组内：用户排过的在前，新 bot（relayp）排在末尾；同组离线设备再排也在最后
        self.assertEqual(self.bots(out['html']), [('home', 'game'), ('studio', 'idlep'), ('studio', 'mashu'),
                                                  ('studio', 'relayp'), ('laptop', 'caesar')])
        self.assertEqual(gd(self.render(order={'devices': ['old', 'home']})), ['home', 'studio', 'old', 'laptop'])
        # 顺序里已不存在的设备 / bot 自动忽略；坏数据当没排过
        out = self.render(order={'devices': ['gone', 'home'], 'bots': {'studio': ['nope', 'idlep']}})
        self.assertEqual(gd(out), ['home', 'studio', 'old', 'laptop'])
        self.assertEqual(self.bots(out['html'])[1:4], [('studio', 'idlep'), ('studio', 'mashu'), ('studio', 'relayp')])
        self.assertEqual(gd(self.render(order={'devices': 'x', 'bots': [1]})), ['studio', 'home', 'old', 'laptop'])
        # 折叠整组：组标题还在，组内 bot 不画；搜索 / 筛选时强制展开并关掉拖拽
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS2, ensure_ascii=False)}; ME = {{username: 'a', role: 'admin'}}; GRP_CLOSED.add('studio');
const closed = listHtml(); Q = '工作室'; const searching = listHtml();
console.log(JSON.stringify({{closed, searching}}));""")
        self.assertIn('data-gtoggle="studio" role="button" aria-expanded="false"', out['closed'])
        self.assertEqual(self.bots(out['closed']), [('home', 'game')])
        self.assertIn('data-ch="mashu"', out['searching'])
        self.assertNotIn('draggable', out['searching'])
        self.assertNotIn('data-gtoggle', out['searching'])
        self.assertIn('draggable="true"', out['closed'])

    def test_move_order_and_no_cross_device(self):
        out = run_gateway("""console.log(JSON.stringify([
  moveOrder(['a', 'b', 'c'], 'a', 'c', true, []), moveOrder(['a', 'b', 'c'], 'c', 'a', false, []),
  moveOrder(['a', 'b'], 'a', 'b', false, ['x', 'a']), moveOrder(['a', 'b'], 'a', 'zz', true, []), moveOrder(['a', 'b'], 'q', 'a', true, [])]));""")
        self.assertEqual(out, [['b', 'c', 'a'], ['c', 'a', 'b'], ['a', 'b', 'x'], None, None])
        # 拖放目标：bot 只认同一设备的 bot 卡（不能拖进别的设备组）
        src = portal.APP_SCRIPT
        self.assertIn("t.dataset.dev !== DRAG.dev", src)

    def test_click_bot_does_not_expand_workers(self):
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS2, ensure_ascii=False)}; ME = {{username: 'a', role: 'admin'}};
const d = DEVS.find(x => x.name === 'studio'), r = {{}};
SEL = null; revealWorker(d, null); r.none = [...OPEN_PJ];
SEL = {{dev: 'studio', ch: 'mashu'}}; revealWorker(d, null); r.bot = [...OPEN_PJ];                  // 点 bot 卡：不展开
SEL = {{dev: 'studio', ch: 'mashu/12-b'}}; revealWorker(d, {{dev: 'studio', ch: 'mashu'}}); r.worker = [...OPEN_PJ];   // 跳到 worker：所属 bot 展开
OPEN_PJ.clear(); revealWorker(d, {{dev: 'studio', ch: 'mashu/12-b'}}); r.same = [...OPEN_PJ];       // 同一个选中项重复进来：不再替用户展开
console.log(JSON.stringify(r));""")
        self.assertEqual(out, {'none': [], 'bot': [], 'worker': ['studio|mashu'], 'same': []})
        self.assertNotIn('CLOSED_PJ', portal.APP_SCRIPT)

    def test_mashu_device_pick(self):
        out = self.render(mashu='home')
        self.assertEqual(out['mashu'], 'home')
        self.assertIn('data-dev="home" data-ch="assistant" data-mashu="1"', out['html'])
        self.assertIn('主脑 · 工作室', out['html'])                    # 原来那台的主脑归到 Bots 段
        self.assertNotIn('主脑 · 家中', out['html'])
        self.assertEqual(self.render(mashu='laptop')['mashu'], 'studio')   # 不是自己的设备：不能当麻薯
        self.assertEqual(self.render(mashu='gone')['mashu'], 'studio')
        out = self.render(mashu='old')                                    # 选了离线设备：卡片如实显示离线
        self.assertIn('旧电脑 离线 · 最后在线', out['html'][:out['html'].index('Bots<b>')])

    def test_offline_queued_messages(self):
        """#50 邮箱：离线且 queued>0 显示「N 条消息在排队」；没有字段 / 0 / 非数字 / 在线时都不显示、不报错。"""
        def run(extra):
            devs = json.loads(json.dumps(DEVS2, ensure_ascii=False))
            for d in devs:
                if d['name'] == 'old':
                    d.update(extra)
                if d['name'] == 'studio':
                    d['queued'] = 5           # 在线设备不显示
            return run_gateway(f"DEVS = {json.dumps(devs, ensure_ascii=False)}; ME = {{username: 'a', role: 'admin'}};"
                               "console.log(JSON.stringify([listHtml(), devBoardHtml()]));")
        html, board = run({'queued': 3})
        self.assertIn('离线 · 3 条消息在排队 · 最后在线', html)
        self.assertIn('离线 · 3 条消息在排队', board)
        self.assertNotIn('5 条消息', html)
        for extra in ({}, {'queued': 0}, {'queued': 'x'}, {'queued': None}, {'queued': -2}):
            html, board = run(extra)
            self.assertNotIn('条消息在排队', html + board)
            self.assertIn('离线 · 最后在线', html)

    def test_guest_without_own_device(self):
        html, expanded, need = run_gateway(f"""
DEVS = {json.dumps([d for d in DEVS2 if not d['mine']], ensure_ascii=False)}; ME = {{username: 'g', role: 'guest'}};
const initial = listHtml();
SHARED_OPEN.add('laptop');
const expanded = listHtml();
FILTER = 'need';
console.log(JSON.stringify([initial, expanded, listHtml()]));""")
        self.assertNotIn('data-ch="caesar"', html)
        self.assertNotIn('主脑 · 笔记本', html)
        self.assertNotIn('笔记本', need)
        top = html[:html.index('Bots<b>')]
        self.assertIn('访客没有自己的麻薯', top)
        self.assertNotIn('data-ch', top)
        self.assertIn('主脑 · 笔记本', expanded)
        self.assertIn('data-ch="caesar"', expanded)

    def test_device_filter(self):
        out = self.render(devf='laptop')
        self.assertEqual(self.bots(out['html']), [('laptop', 'caesar')])
        self.assertEqual(out['counts'], {'all': 2, 'need': 0, 'busy': 0, 'idle': 1, 'done': 0})
        self.assertIn('mashu-top', out['html'])                          # 麻薯置顶不受设备筛选影响
        self.assertIn('工作区<b>1</b>', out['html'])
        self.assertRegex(out['dev'], r'class="fcap dcap on\s*" data-dfilter="laptop"')
        out = self.render(devf='old', ws_open=True)
        self.assertEqual(self.bots(out['html']), [])
        self.assertIn('离线 · 最后在线', out['html'])
        self.assertIn('旧电脑 离线，看不到它的工作区', out['html'])
        self.assertEqual(self.render(devf='gone')['counts']['all'], 7)    # 选过的设备没了：当「全部」

    def test_need_filter_and_stacking(self):
        out = self.render('need')
        html = out['html']
        self.assertEqual(out['counts']['need'], 1)                       # 与各设备网页一致：只数 worker
        self.assertEqual(self.bots(html), [('studio', 'mashu'), ('studio', 'relayp')])
        for t in ('多问题选项卡', '另有 1 台设备离线'):
            self.assertIn(t, html)
        for t in ('文档治理', '主脑 · 笔记本', '侧栏重做', '老功能', '闲着的', '编号一百二十', '关卡编辑器', '主脑 · 家中', 'data-ch="idlep"'):
            self.assertNotIn(t, html)
        # 筛选时 bot 自动展开（即使用户收起过），不显示折叠箭头
        self.assertIn('多问题选项卡', self.render('need', opened=[])['html'])
        # 叠加设备筛选 / 搜索
        out = self.render('need', devf='studio')
        self.assertEqual(self.bots(out['html']), [('studio', 'mashu'), ('studio', 'relayp')])
        self.assertEqual(out['counts']['need'], 1)
        self.assertEqual(self.bots(self.render('need', q='#5')['html']), [])
        self.assertEqual(self.bots(self.render(q='#5')['html']), [('laptop', 'caesar')])
        self.assertEqual(self.bots(self.render('busy', devf='home')['html']), [('home', 'game')])

    def test_search(self):
        html = self.render(q='凯撒')['html']
        self.assertEqual(self.bots(html), [('laptop', 'caesar')])
        self.assertIn('编号一百二十', html)
        self.assertIn('class="ws-row"', html)                           # 搜到工作区时工作区段自动展开
        html = self.render(q='#12')['html']
        self.assertEqual(self.bots(html), [('studio', 'mashu')])
        self.assertIn('侧栏重做', html)
        self.assertNotIn('编号一百二十', html)
        html = self.render(q='家中')['html']                             # 设备名：这台设备的 bot 和主脑全列出
        self.assertEqual(self.bots(html), [('home', 'game')])
        self.assertIn('主脑 · 家中', html)
        self.assertIn('没有符合条件的 bot 或 worker', self.render(q='zzz-不存在')['html'])

    def test_workspaces(self):
        html = self.render(ws_open=True, ws_items=['laptop|caesar'])['html']
        ws = html[html.index('data-ws-sec'):]
        rows = re.findall(r'class="ws-row" data-ws="([^"]+)"', ws)
        self.assertEqual(rows, ['studio|mashu', 'studio|idlep', 'studio|relayp', 'home|game', 'laptop|caesar'])
        self.assertEqual(ws.count('+ 添加 bot'), 5)
        self.assertEqual(len(re.findall(r'class="add-bot" data-addbot="[^"|]+\|[^"]+"', ws)), 5)      # #58：「+ 添加 bot」可点，带设备|工作区
        self.assertNotIn('aria-disabled', ws)
        self.assertNotIn('第 2 期支持', ws)
        self.assertIn('分享来的 · 只读', ws)
        self.assertIn('旧电脑 离线，看不到它的工作区', ws)
        # 展开的工作区下面是它的 bot，点了打开子脑
        self.assertIn('<div class="ws-b"><div class="row " data-dev="laptop" data-ch="caesar"', ws)
        self.assertEqual(ws.count('class="ws-b"'), 1)

    def test_highlight_and_collapse(self):
        out = self.render(sel={'dev': 'studio', 'ch': 'assistant'})
        self.assertIn('class="row main-row active" data-dev="studio" data-ch="assistant" data-mashu="1"', out['html'])
        self.assertEqual(out['title'], '麻薯 · 工作室')
        out = self.render(sel={'dev': 'studio', 'ch': 'mashu'})
        self.assertIn('class="bot-head active" draggable="true" data-dev="studio" data-ch="mashu"', out['html'])
        self.assertEqual(out['title'], '麻薯电脑管家 · 工作室')
        out = self.render(sel={'dev': 'studio', 'ch': 'mashu/12-b'})
        self.assertIn('class="row seq-row active" data-dev="studio" data-ch="mashu/12-b"', out['html'])
        self.assertIn('class="bot-card cur open"', out['html'])
        self.assertEqual(out['title'], '#12 侧栏重做 · 麻薯电脑管家 · 工作室')
        out = self.render(sel={'dev': 'home', 'ch': 'assistant'})
        self.assertIn('class="row main-row active" data-dev="home" data-ch="assistant"', out['html'])
        self.assertEqual(out['title'], '主脑 · 家中')
        # 默认全部收起（#63）：选中某个 worker 时它所属的 bot 才展开；收起时 worker 不显示，bot 本身还在
        html = self.render(opened=[])['html']
        self.assertIn('data-ch="mashu"', html)
        self.assertNotIn('侧栏重做', html)
        self.assertNotIn('class="bot-card cur open"', html)
        self.assertIn('data-pj="studio|mashu" title="展开 worker"', html)
        html = self.render(opened=['studio|mashu'])['html']
        self.assertIn('侧栏重做', html)
        self.assertNotIn('文档治理', html)

    def test_prefs_per_user(self):
        out = node("'use strict';\n" + MEM_STUBS + portal.APP_SCRIPT + f"""
DEVS = {json.dumps(DEVS2, ensure_ascii=False)};
ME = {{username: 'alice'}}; loadUserPrefs(); store(ukey('mg_mashu'), 'home'); store(ukey('mg_devf'), 'laptop');
const r = [];
ME = {{username: 'bob'}}; loadUserPrefs(); r.push([MASHU, DEVF, mashuDev().name]);
ME = {{username: 'alice'}}; loadUserPrefs(); r.push([MASHU, DEVF, mashuDev().name]);
console.log(JSON.stringify(r));""")
        self.assertEqual(out, [[None, None, 'studio'], ['home', 'laptop', 'home']])

    def test_page_skeleton(self):
        for el in ('id="q"', 'id="dsel"', 'id="fsel"', 'id="devboard"', 'id="board"', 'id="list"'):
            self.assertIn(el, portal.APP_PAGE)
        self.assertIn('搜索 bot、工作区、设备、worker 或 #编号', portal.APP_PAGE)


class NavMessageTest(unittest.TestCase):
    """内嵌页切会话时外壳高亮跟随；伪造 origin、别的窗口、格式不对的消息一律忽略。"""

    def setUp(self):
        need_node(self)

    def test_origin_and_source_checked(self):
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)};
const win = {{}}, other = {{}};
FRAMES.studio = {{ contentWindow: win }}; FRAMES.laptop = {{ contentWindow: other }};
SEL = {{dev: 'studio', ch: 'assistant'}};
const ok = 'http://studio.{BASE}';
const r = (origin, source, data) => navFromMessage({{origin, source, data}});
console.log(JSON.stringify([
  r(ok, win, {{type: 'mashu:nav', ch: 'mashu/12-b'}}),
  r('http://evil.example', win, {{type: 'mashu:nav', ch: 'mashu/12-b'}}),
  r('http://laptop.{BASE}', win, {{type: 'mashu:nav', ch: 'mashu/12-b'}}),
  r(ok, other, {{type: 'mashu:nav', ch: 'mashu/12-b'}}),
  r(ok, win, {{type: 'other', ch: 'x'}}),
  r(ok, win, {{type: 'mashu:nav', ch: 42}}),
  r(ok, win, {{type: 'mashu:nav', ch: 'x'.repeat(500)}}),
  r(ok, win, 'mashu:nav'),
  r(ok, win, {{type: 'mashu:nav', ch: 'assistant'}}),
]));
""")
        self.assertEqual(out, ['mashu/12-b', None, None, None, None, None, None, None, None])


class EmbedModeTest(unittest.TestCase):
    def test_enter_page_only_marks_embed_inside_frame(self):
        need_node(self)
        page = portal.enter_page('https://mashu.example')
        script = re.search(r'<script>(.*?)</script>', page, re.S).group(1)
        out = node(f"""
const results = [];
for (const [search, framed] of [['?t=x&embed=1', true], ['?t=x&embed=1', false], ['?t=x', true]]) {{
  const store = {{ 'mashu.gwEmbed': 'stale' }};
  const sessionStorage = {{ setItem(k, v) {{ store[k] = v; }}, removeItem(k) {{ delete store[k]; }} }};
  let went = null;
  const location = {{ search, hash: '#/chat/p%2Fk', replace(u) {{ went = u; }} }};
  const top = {{}}, window = {{ top: framed ? top : null }}; window.self = framed ? {{}} : window; if (!framed) window.top = window;
  (function () {{ {script} }})();
  results.push([store['mashu.gwEmbed'] || null, went]);
}}
console.log(JSON.stringify(results));
""")
        self.assertEqual(out[0], [json.dumps({'origin': 'https://mashu.example'}, separators=(',', ':')), '/#/chat/p%2Fk'])
        self.assertEqual(out[1], [None, '/#/chat/p%2Fk'])         # 新标签直接打开：清掉标记
        self.assertEqual(out[2], [None, '/#/chat/p%2Fk'])         # 没带 embed=1：不进内嵌模式
        self.assertNotIn('</script><x>', portal.enter_page('</script><x>'))

    def test_mashu_page_embed_block(self):
        need_node(self)
        block = re.search(r'(const GW_EMBED = .*?\nfunction gwNavNotify\(\) \{.*?\n\})', APP_JS, re.S).group(1)
        out = node(f"""
const results = [];
for (const [framed, stored] of [[true, {{origin: 'https://mashu.example'}}], [false, {{origin: 'https://mashu.example'}}],
                                [true, null], [true, {{origin: 'javascript:alert(1)'}}]]) {{
  const cls = new Set(), sent = [];
  const document = {{ documentElement: {{ classList: {{ add: (c) => cls.add(c) }} }} }};
  const sessionStorage = {{ getItem: () => (stored ? JSON.stringify(stored) : null) }};
  const parent = {{ postMessage: (m, o) => sent.push([m, o]) }};
  const window = framed ? {{ top: {{}}, self: {{}}, parent }} : {{ parent }};
  if (!framed) {{ window.top = window; window.self = window; }}
  let current = 'mashu/12-b';
  {block}
  gwNavNotify(); gwNavNotify(); current = 'assistant'; gwNavNotify();
  results.push([GW_EMBED, [...cls], sent]);
}}
console.log(JSON.stringify(results));
""")
        origin = 'https://mashu.example'
        self.assertEqual(out[0], [origin, ['embedded'], [[{'type': 'mashu:nav', 'ch': 'mashu/12-b'}, origin],
                                                         [{'type': 'mashu:nav', 'ch': 'assistant'}, origin]]])
        self.assertEqual(out[1], ['', [], []])        # 顶层打开：不进内嵌模式、不发消息
        self.assertEqual(out[2], ['', [], []])
        self.assertEqual(out[3], ['', [], []])        # origin 格式不对：不发

    def test_css_hides_sidebar_only_when_embedded(self):
        rule = re.search(r'^html\.embedded [^{]+\{[^}]+\}', STYLE_CSS, re.M).group(0)
        for sel in ('#side', '#sideGrip', '#mMenu', '#sideToggle', '#drawerMask'):
            self.assertIn(f'html.embedded {sel}', rule)
        self.assertIn('display: none', rule)
        self.assertIn('gwNavNotify();', APP_JS[APP_JS.index('function go(ch'):APP_JS.index('function flashTo(')])


class EmbedFlowE2ETest(unittest.TestCase):
    """真网关 + 假设备：/app 带新侧栏骨架；进入页写入主站 origin。"""

    def setUp(self):
        from test_remote_gateway_overview import FakeMashuState
        self.env = GatewayEnv()
        self.m = FakeMashuState('工作室')
        self.d, code = self.env.add_device('studio')
        self.conn = start_connector(self.env, self.env.register(code), self.m)
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d['id'])))
        self.admin = self.env.login_admin()

    def tearDown(self):
        c, lt, _ = self.conn
        try:
            lt.run(c.stop(), 5)
        except Exception:
            pass
        lt.stop()
        self.env.stop()
        self.m.stop()

    def test_app_page_and_enter_page(self):
        st, _, data, _ = self.env.client().req(BASE, 'GET', '/app')
        html = data.decode()
        for el in ('id="q"', 'id="board"', 'id="fsel"', 'id="list"', 'id="stage"'):
            self.assertIn(el, html)
        st, js, _, _ = self.admin.req(BASE, 'POST', '/api/devices/studio/open', {})
        path = js['url'].split(f'studio.{BASE}', 1)[1]
        st, _, body, _ = self.admin.req(f'studio.{BASE}', 'GET', path + '&embed=1')
        self.assertEqual(st, 200)
        self.assertIn(f'{{origin: "{MAIN}"}}', body.decode())
        st, js, _, _ = self.admin.req(BASE, 'GET', '/api/overview')
        s = js['devices'][0]['projects'][0]['sessions'][0]
        self.assertIn('detail_since', s)
        self.assertIn('blocker_kind', s)


if __name__ == '__main__':
    unittest.main()
