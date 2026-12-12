"""#47 网关 /app 左侧栏照麻薯网页侧栏重做：
- 摘要接口新增字段（detail_since、blocker_kind）仍是白名单；
- 网关侧栏的状态键 / 文案 / 筛选分组与 web/app.js 一致（防两份实现漂移）；
- 跨设备状态胶囊合计、「需要我」跨设备平铺并标明设备、搜索 #编号 / 项目名 / 设备名；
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
console.log(JSON.stringify({{counts: counts(), html: listHtml()}}));
""")

    def test_counts_across_devices(self):
        out = self.render()
        c = {k: n for k, _, n in out['counts']}
        # 两台在线设备共 6 个会话；需要我 = 待审批 + 阻塞 + 待回复；离线设备不计
        self.assertEqual(c, {'all': 6, 'need': 3, 'busy': 1, 'idle': 1, 'done': 1})

    def test_grouped_by_device_and_project_with_two_line_cards(self):
        html = self.render(sel={'dev': 'studio', 'ch': 'mashu/12-b'})['html']
        self.assertLess(html.index('工作室'), html.index('麻薯电脑管家'))
        self.assertLess(html.index('分享给我的'), html.index('家里'))
        self.assertIn('只读', html)                                    # 别人分享来的设备标权限
        self.assertIn('离线 · 最后在线', html)                          # 离线设备保留分组头
        self.assertLess(html.index('工作室'), html.index('旧电脑'))       # 排在在线设备后面
        card = re.search(r'<div class="row seq-row active"[^>]*data-ch="mashu/12-b".*?</div></div></div>', html, re.S).group(0)
        self.assertIn('<span class="seq-num">12</span>', card)
        self.assertIn('class="t-line"', card)
        self.assertIn('class="st-detail', card)
        self.assertIn('正在改 portal.py', card)
        self.assertRegex(card, r'class="st-age">\d+天<')               # 持续时长
        self.assertIn('已完成（1）', html)                              # 已完成收进折叠
        self.assertIn('class="av"', html)                              # 主脑行照 mashu-box
        self.assertNotIn('<script', html)

    def test_need_filter_lists_across_devices_with_device_names(self):
        html = self.render('need')['html']
        for t in ('多问题选项卡', '等外部', '文档治理'):
            self.assertIn(t, html)
        for t in ('侧栏重做', '老功能', '编号一百二十'):
            self.assertNotIn(t, html)
        self.assertIn('工作室 · 麻薯电脑管家', html)
        self.assertIn('家里 · 凯撒文档', html)
        self.assertIn('家里 · 主脑', html)                               # 主脑有待回复的卡也列出
        self.assertIn('1 台设备离线', html)
        # 待审批排在阻塞前面
        self.assertLess(html.index('多问题选项卡'), html.index('等外部'))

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
        self.assertNotIn('麻薯电脑管家', html)
        self.assertIn('没有符合条件', self.render(q='zzz-不存在')['html'])
        full = self.render()['html']
        self.assertIn('侧栏重做', full)
        self.assertIn('编号一百二十', full)

    def test_detail_compaction_matches_mashu(self):
        out = run_gateway("""console.log(JSON.stringify([compactDetail('阻塞：等你登录', 0, 'blocked').text,
          compactDetail('等用户审批 上线', 0, 'approve').text, compactDetail('空闲', 0, 'idle').text,
          ageCompact(5), ageCompact(125), ageCompact(60 * 30)]));""")
        self.assertEqual(out, ['等你登录', '审批 上线', '', '5分', '2h5m', '1天'])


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
