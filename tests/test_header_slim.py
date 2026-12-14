"""#71 网关页面头部减重：三层压成两层细条。
- 网关顶栏吸收设备顶栏：内嵌页经 mashu:head 报「页签 / 发布摘要 / 终端命令 / 是否分屏」，网关只认那台设备自己的 iframe 和 origin，
  内容按白名单清洗；头像菜单承接 管理 / 页签切换 / ⌘K / 布局 / 终端 / 版本与重启 / 退出，点了回 mashu:cmd 给设备页执行；
- 面包屑：设备 › 项目 › 会话，上级可点；
- 发布状态压成胶囊：无待发布时不显示，待发布 / 进行中 / 失败三种，详情逐行；设备页只执行白名单命令、只认父窗口和记下的主站；
- 对话头模型条压成「预设·思考」胶囊；两行高度合计不超过 80px，嵌入时设备顶栏整条隐藏。"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_gateway_sidebar import DEVS, need_node, run_gateway  # noqa: E402

from gateway import portal  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
STYLE_CSS = (ROOT / 'web' / 'style.css').read_text(encoding='utf-8')


def js_func(src, name):
    """从源码里按花括号配对取出 function name(...) { ... } 整段。"""
    i = src.index(f'function {name}(')
    j = src.index('{', src.index(')', i))
    depth = 0
    for k in range(j, len(src)):
        depth += {'{': 1, '}': -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(name)


def node(code):
    proc = subprocess.run(['node', '-e', code], capture_output=True, text=True, timeout=20)
    if proc.returncode != 0:
        raise AssertionError(f'node 执行失败:\n{proc.stdout}\n{proc.stderr}')
    return json.loads(proc.stdout)


HEAD = {'views': [{'v': 'chat', 'label': '聊天', 'on': True, 'n': 2}, {'v': 'wall', 'label': '会话监控', 'on': False, 'n': 0}],
        'rel': {'cls': 'pend', 'text': '待发布 3', 'busy': False, 'btnText': '重启服务', 'btnTitle': 't',
                'progress': [], 'lines': [['线上', 'c6ea6d4'], ['待发', 'b0e92ba（3 个提交）']]},
        'tmux': 'tmux attach -t mashu-studio', 'split': False}


class GatewayTopBarTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def test_head_message_checked_and_cleaned(self):
        bad = dict(HEAD, tmux='tmux attach -t x; rm -rf ~', rel=dict(HEAD['rel'], cls='<script>'),
                   views=HEAD['views'] + [{'v': 'Bad View', 'label': 'x'}, 'str'])
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)};
const win = {{}}, other = {{}};
FRAMES.studio = {{ contentWindow: win }}; FRAMES.laptop = {{ contentWindow: other }};
const ok = originOf(DEVS[0].url), msg = (h) => ({{type: 'mashu:head', head: h}});
const r = (origin, source, data) => headFromMessage({{origin, source, data}});
console.log(JSON.stringify([
  r(ok, win, msg({json.dumps(HEAD, ensure_ascii=False)})),
  r('http://evil.example', win, msg({{}})),
  r(ok, {{}}, msg({{}})),
  r(ok, win, {{type: 'mashu:nav', ch: 'x'}}),
  r(ok, win, msg({json.dumps(bad, ensure_ascii=False)})),
]));""")
        good, evil, stranger, nav, cleaned = out
        self.assertEqual(good['dev'], 'studio')
        self.assertEqual(good['head'], HEAD)
        self.assertEqual((evil, stranger, nav), (None, None, None))
        h = cleaned['head']
        self.assertEqual(h['tmux'], '')                       # 不是 tmux attach 命令的一律丢掉（终端项只复制这一条）
        self.assertEqual(h['rel']['cls'], '')                 # 类名只认白名单
        self.assertEqual([v['v'] for v in h['views']], ['chat', 'wall'])

    def test_crumbs_levels_and_clickable_parents(self):
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)};
const r = [];
for (const ch of ['assistant', 'mashu', 'mashu/12-b']) {{ SEL = {{dev: 'studio', ch}}; r.push(curCrumbs()); }}
SEL = {{dev: 'studio', ch: 'mashu/12-b'}}; r.push(crumbsHtml());
console.log(JSON.stringify(r));""")
        main, proj, sess, html = out
        self.assertEqual(len(main), 2)
        self.assertEqual(len(proj), 2)
        self.assertEqual(len(sess), 3)
        self.assertEqual([c.get('ch') for c in sess], ['assistant', 'mashu', None])   # 上级可回：设备 → 主脑，项目 → bot 频道
        self.assertEqual(len(re.findall(r'<a [^>]*data-cdev="studio"', html)), 2)       # 末级（当前）不是链接
        self.assertIn('class="cb last"', html)

    def test_menu_carries_device_toolbar_and_capsule_hides_when_clear(self):
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)};
ME = {{username: 'caesar', role: 'admin'}}; SEL = {{dev: 'studio', ch: 'assistant'}};
const before = acctMenuHtml();
HEAD.studio = cleanHead({json.dumps(HEAD, ensure_ascii=False)});
const after = acctMenuHtml(), cap = relCapHtml(HEAD.studio), pop = relPopHtml(HEAD.studio);
HEAD.studio.rel.cls = '';
console.log(JSON.stringify({{before, after, cap, pop, none: relCapHtml(HEAD.studio), av: avChar()}}));""")
        for html in (out['before'], out['after']):          # 管理、退出任何时候都在
            self.assertIn('href="/?tab=mydev"', html)
            self.assertIn('id="logout"', html)
            self.assertIn('data-gact="reload"', html)        # 窄屏时 ↻ ⧉ 收进菜单
            self.assertIn('data-gact="newtab"', html)
        self.assertNotIn('data-gview', out['before'])
        a = out['after']
        self.assertEqual(re.findall(r'data-gview="(\w+)"', a), ['chat', 'wall'])
        self.assertIn('class="am-v on"', a)
        for attr in ('data-gcmd="palette"', 'data-gcmd="layout"', 'data-gterm="tmux attach -t mashu-studio"', 'data-gact="relpop"'):
            self.assertIn(attr, a)
        self.assertIn('rel-cap pend', out['cap'])
        self.assertEqual(out['none'], '')
        self.assertEqual(out['pop'].count('<dt>'), 2)
        self.assertIn('data-gcmd="restart"', out['pop'])
        self.assertEqual(out['av'], 'C')

    def test_page_skeleton(self):
        page = portal.APP_PAGE
        header = page[page.index('<header'):page.index('</header>')]
        for el in ('id="cur"', 'id="relcap"', 'id="reload"', 'id="newtab"', 'id="acct"', 'id="acctMenu"'):
            self.assertIn(el, header)
        self.assertNotIn('>退出</button>', header)          # 退出、管理收进头像菜单
        self.assertIn('id="relpop"', page)


class DeviceSideTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def test_release_summary_states(self):
        script = 'let restartBusy = false; let state = {};\n' + js_func(APP_JS, 'runtimeResultView') + js_func(APP_JS, 'releaseProgressView') + js_func(APP_JS, 'releaseSummary') + """
const base = {sha: 'c6ea6d4aaa', head: 'c6ea6d4aaa', ahead: 0};
const run = (rt) => { state = {runtime: rt, server: {}}; return releaseSummary(); };
console.log(JSON.stringify({
  none: run(base),
  pend: run({...base, head: 'b0e92baaaa', ahead: 3, release_requested: true,
             pending_release: {commits: 3, head: 'b0e92ba', live: 'c6ea6d4', request_id: 12, request_sha: 'b0e92ba'}}),
  busy: run({...base, in_progress: {kind: 'release', label: '发布 b0e92ba'}}),
  bad: run({...base, last_result: {status: 'rollback', reason: '自检失败', sha: 'b0e92ba'}}),
}));"""
        out = node(script)
        self.assertEqual(out['none']['cls'], '')
        self.assertEqual([len(out['none']['lines'])], [1])          # 只有线上版本
        self.assertEqual(out['pend']['cls'], 'pend')
        self.assertIn('3', out['pend']['text'])
        self.assertTrue(any('b0e92ba' in l[1] for l in out['pend']['lines']))
        self.assertTrue(any('12' in l[1] for l in out['pend']['lines']))     # 请求卡编号进详情
        self.assertEqual((out['busy']['cls'], out['busy']['busy']), ('busy', True))
        self.assertEqual(out['bad']['cls'], 'bad')

    def test_gw_cmd_whitelist_and_origin(self):
        script = """
const calls = [];
const GW_EMBED = 'https://mashu.example';
const window = { parent: {} };
const VIEW_META = { chat: {}, wall: {} };
const setView = (v) => calls.push('view:' + v), openPalette = () => calls.push('palette'), openLayoutPop = () => calls.push('layout');
const restartServer = (o) => calls.push('restart:' + o.same), gwHeadNotify = (f) => calls.push('head:' + f);
""" + js_func(APP_JS, 'gwCmd') + """
const ok = (m) => gwCmd({origin: GW_EMBED, source: window.parent, data: m});
ok({type: 'mashu:cmd', cmd: 'view', v: 'wall'}); ok({type: 'mashu:cmd', cmd: 'view', v: 'evil'});
ok({type: 'mashu:cmd', cmd: 'palette'}); ok({type: 'mashu:cmd', cmd: 'layout'}); ok({type: 'mashu:cmd', cmd: 'restart'});
ok({type: 'mashu:cmd', cmd: 'eval'}); ok({type: 'mashu:cmd', cmd: 'head'});
gwCmd({origin: 'https://evil.example', source: window.parent, data: {type: 'mashu:cmd', cmd: 'restart'}});
gwCmd({origin: GW_EMBED, source: {}, data: {type: 'mashu:cmd', cmd: 'restart'}});
console.log(JSON.stringify(calls));"""
        self.assertEqual(node(script), ['view:wall', 'palette', 'layout', 'restart:true', 'head:true'])

    def test_model_capsule_label(self):
        script = """
let state = {prefs: {}}; let EFF = {};
const PROV_CN = {claude: 'Claude', codex: 'Codex'};
const effectiveExec = () => EFF, featExec = () => null, execSame = () => true, roleDefaultExec = () => ({});
const shortModel = (x) => String(x || '').replace(/^claude-/, '');
""" + js_func(APP_JS, 'modelCapLabel') + """
const r = [];
EFF = {cli: 'claude', preset_name: 'Opus', model: 'opus', effort: 'high'}; r.push(modelCapLabel('c', 'crew', null));
EFF = {cli: 'codex', preset_name: '6.3 astra high', model: 'gpt', effort: 'high'}; r.push(modelCapLabel('c', 'crew', null));
EFF = {cli: 'claude', preset_name: 'Opus', model: 'claude-sonnet', effort: '', customized: true}; r.push(modelCapLabel('c', 'crew', {provider: 'claude', effort: 'low'}));
console.log(JSON.stringify(r));"""
        self.assertEqual(node(script), ['Opus·high', '6.3 astra high', 'sonnet·low'])


class LayoutBudgetTest(unittest.TestCase):
    def test_two_rows_within_80px_and_device_bar_hidden_when_embedded(self):
        gw = re.search(r'header\.gw-top\{[^}]*?height:(\d+)px', portal.APP_STYLE)
        tail = STYLE_CSS[STYLE_CSS.index('#71 头部减重'):]
        row = re.search(r'\n\.head-row \{[^}]*?height: (\d+)px', tail)
        self.assertTrue(gw and row)
        self.assertLessEqual(int(gw.group(1)) + int(row.group(1)), 80)
        self.assertRegex(tail, r'html\.embedded #tabs \{ display: none')
        # 全屏 / 横屏 / 布局收进 ⌄ 下拉；模型条只剩胶囊（完整选择在点开的弹层里）
        head = js_func(APP_JS, 'renderHeadInner')
        self.assertIn('data-layout-menu', head)
        self.assertIn('<div class="head-acts" id="headActions">${viewActs}', head)
        bar = js_func(APP_JS, 'modelBarHtml')
        self.assertIn('data-mbcap', bar)
        self.assertIn('open ? `<div class="mb-pop"', bar)


if __name__ == '__main__':
    unittest.main()
