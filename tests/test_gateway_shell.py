"""从网关打开新版设备页：页面是完整的工作台，网关只画侧栏最上面那一行（设备 + 账号）；老设备、别人的设备照旧能用。"""
import json
import os
import pathlib
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_gateway_sidebar import DEVS, need_node, node, run_gateway  # noqa: E402
from test_remote_gateway_harness import BASE, GatewayEnv, start_connector  # noqa: E402
from test_remote_gateway_overview import FakeMashuState  # noqa: E402

from gateway import app as gwapp  # noqa: E402
from gateway import portal  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
INDEX = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
STYLE_CSS = (ROOT / 'web' / 'style.css').read_text(encoding='utf-8')

SPACES = {'workspaces': [
    {'id': 'games', 'title': '游戏公司', 'path': '/Users/x/SECRET', 'bots': [
        {'id': 'ops', 'name': '市场运营', 'state': 'idle', 'needs_you': 4, 'chats': [{'chat': '', 'channel': 'bot:ops'}]},
        {'id': 'old', 'name': '老 bot', 'state': 'idle', 'chats': [{'channel': 'proj@old'}]}]},      # 走原来频道的不重复列
    {'id': 'proj', 'title': '老项目', 'bots': [{'id': 'new', 'name': '新 bot', 'state': 'working', 'channel': 'bot:new'}]},
]}
WORKERS = {'workers': [
    {'id': 'w1', 'name': '改图', 'bot': {'id': 'ops'}, 'state': 'waiting', 'note': '等导出', 'channel': 'worker:1', 'model': 'claude', 'started_at': '2026-12-23T04:30:25-05:00', 'cwd': '/SECRET'},
    {'id': 'w2', 'name': '写文案', 'bot': {'id': 'ops'}, 'state': 'working', 'channel': 'worker:2', 'model': 'codex', 'started_at': 'x'},
    {'id': 'w3', 'name': '坏频道', 'bot': {'id': 'ops'}, 'state': 'working', 'channel': '../x'},
]}
HOME = {'needs_you': [{'id': 1}, {'id': 2}], 'needs_you_more': 3, 'proposals': [{'id': 'p'}], 'title': 'SECRET'}


class NewMashu(FakeMashuState):
    """新版设备：首页有给网关留的那一行，另有独立 bot、worker 和 Task 接口。"""

    def __init__(self, tag, team=True, shell=True, **kw):
        super().__init__(tag, **kw)
        self.team, self.shell, handler = team, shell, self.httpd.RequestHandlerClass
        base, outer = handler.do_GET, self

        def do_GET(h):
            data = {'/api/workspaces': SPACES, '/api/workers': WORKERS, '/api/home': HOME}.get(h.path)
            if h.path == '/' and outer.shell:
                outer.requests.append(('GET', h.path, {}))
                return h._send(200, f'<script>window.MASHU_TOKEN = "{outer.token}";</script><div class="gw-dock" id="gwDock"></div>'.encode(), 'text/html')
            if data and outer.team:
                outer.requests.append(('GET', h.path, dict(h.headers)))
                if h.headers.get('X-Mashu-Token') != outer.token:
                    return h._send(403, b'{}')
                return h._send(200, json.dumps(data, ensure_ascii=False).encode())
            return base(h)
        handler.do_GET = do_GET


class MergeTeamTest(unittest.TestCase):
    def merged(self, *a):
        return gwapp.merge_team(gwapp.summarize_state({'films': [{'id': 'proj', 'title': '老项目', 'sequences': [{'key': '1-a', 'num': 1, 'status': 'done'}]}]}), *a)

    def test_independent_bots_and_workers(self):
        out = self.merged(SPACES, WORKERS, HOME)
        proj, games = out['projects']
        self.assertEqual([(b['name'], b['channel'], b['state'], b['pending']) for b in games['bots']], [('市场运营', 'bot:ops', 'answer', 4)])
        self.assertEqual([(s['title'], s['channel'], s['state'], s['bot']) for s in games['sessions']],
                         [('写文案', 'worker:2', 'busy', 'ops'), ('改图', 'worker:1', 'waiting', 'ops')])
        self.assertTrue(games['hub'] and games['sessions'][1]['detail_since'] > 1e9 and games['sessions'][0]['detail_since'] is None)
        self.assertEqual(([b['channel'] for b in proj['bots']], proj['sessions'][0]['key'], 'hub' in proj), (['bot:new'], '1-a', False))      # 并进已有的项目
        self.assertEqual((out['needs'], out['pending'], out['running_by_cli']), (6, 4, {'claude': 1, 'codex': 1}))
        self.assertNotIn('SECRET', json.dumps(out, ensure_ascii=False))

    def test_garbage_is_ignored(self):
        for a in ((None, None, None), ([], 'x', 1), ({'workspaces': 'x'}, {'workers': [1, None]}, {'needs_you': 'x'}),
                  ({'workspaces': [{'bots': [{'channel': 5}, {'chats': 'x'}, {'channel': 'bot:a b'}]}]}, {'workers': [{'channel': 'worker:1', 'state': []}]}, None)):
            out = self.merged(*a)
            self.assertEqual((len(out['projects']), 'needs' in out), (1, False))


class ShellOverviewTest(unittest.TestCase):
    def setUp(self):
        self.env, self.made = GatewayEnv(), []

    def tearDown(self):
        for (c, lt, _), m in self.made:
            try:
                lt.run(c.stop(), 5)
            except Exception:
                pass
            lt.stop()
            m.stop()
        self.env.stop()

    def device(self, name, mashu):
        d, code = self.env.add_device(name)
        self.made.append((start_connector(self.env, self.env.register(code), mashu), mashu))
        self.assertTrue(self.env.wait(lambda: self.env.online(d['id'])))
        return d

    def get(self, c, path='/api/overview'):
        self.env.lt.call(self.env.gw._ov_cache.clear)
        st, js, _, _ = c.req(BASE, 'GET', path)
        self.assertEqual(st, 200, js)
        return {d['name']: d for d in js['devices']}

    def test_new_and_old_devices_side_by_side(self):
        new, old, half = NewMashu('新'), FakeMashuState('旧', token='tok-' + 'b' * 28), NewMashu('半', team=False, token='tok-' + 'c' * 28)
        for n, m in (('new', new), ('old', old), ('half', half)):
            self.device(n, m)
        admin = self.env.login_admin()
        self.assertTrue(self.env.wait(lambda: 'needs' in self.get(admin)['new']))
        for _ in range(3):
            devs = self.get(admin)
        self.assertEqual((devs['new'].get('shell'), devs['old'].get('shell'), devs['half'].get('shell')), (True, None, True))
        self.assertIn('bot:ops', json.dumps(devs['new']))
        self.assertEqual([p['title'] for p in devs['old']['projects']], ['旧 项目'])
        self.assertEqual([r[1] for r in old.requests if r[1] not in ('/', '/api/state')], [])          # 老设备不去问它没有的接口
        self.assertLessEqual(len([r for r in half.requests if r[1] == '/api/workers']), 1)              # 说了没有就歇着，不每轮都问
        self.assertNotIn('needs', devs['half'])
        self.assertNotIn(new.token, json.dumps(devs))
        self.assertTrue(all(r[0] == 'GET' for r in new.requests))

    def test_device_upgrade_is_noticed_without_reconnecting(self):
        dev = NewMashu('刚升级', shell=False)
        self.device('up', dev)
        admin = self.env.login_admin()
        self.assertIsNone(self.get(admin)['up'].get('shell'))
        dev.shell = True
        self.assertIsNone(self.get(admin)['up'].get('shell'))                       # 不是每轮都重读首页
        self.env.lt.call(self.env.gw._page_at.clear)
        self.assertTrue(self.get(admin)['up'].get('shell'))
        self.assertTrue(self.env.wait(lambda: 'bot:ops' in json.dumps(self.get(admin)['up'])))

    def test_quick_answer_does_not_wait_for_a_slow_device(self):
        slow = FakeMashuState('慢')
        slow.delay = 1.5
        self.device('slow', slow)
        admin = self.env.login_admin()
        self.assertTrue(self.get(admin, '/api/overview?quick=1')['slow'].get('loading'))
        st, js, _, _ = admin.req(BASE, 'GET', '/api/overview')
        self.assertEqual((js['devices'][0]['status'], js['devices'][0].get('loading'), slow.state_hits()), ('ok', None, 1))      # 接着用同一次取数


class DeviceSideTest(unittest.TestCase):
    def test_enter_page_flags(self):
        need_node(self)
        script = re.search(r'<script>(.*?)</script>', portal.enter_page('https://m.example'), re.S).group(1)
        out = node(f"""
const results = [];
for (const search of ['?t=x&embed=1&shell=1&soft=1', '?t=x&embed=1&shell=2', '?t=x&embed=1&shell=9&soft=1', '?t=x&embed=1']) {{
  const store = {{}}, sessionStorage = {{ setItem(k, v) {{ store[k] = v; }}, removeItem(k) {{ delete store[k]; }} }};
  const location = {{ search, hash: '#/chat/a', replace() {{}} }}, window = {{ top: {{}}, self: 1 }};
  (function () {{ {script} }})();
  results.push(JSON.parse(store['mashu.gwEmbed']));
}}
console.log(JSON.stringify(results));
""")
        o = 'https://m.example'
        self.assertEqual(out, [{'origin': o, 'shell': 1, 'soft': 1}, {'origin': o, 'shell': 2}, {'origin': o}, {'origin': o}])

    def test_page_shows_itself_in_new_gateway_and_hides_side_in_old(self):
        need_node(self)
        block = re.search(r"(const GW_EMBED = .*?\n)let gwNavSent", APP_JS, re.S).group(1)
        out = node(f"""
const results = [];
for (const [stored, PANE] of [[{{shell: 1}}, false], [{{shell: 2}}, false], [{{}}, false], [{{shell: 1}}, true]]) {{
  const cls = [], document = {{ documentElement: {{ classList: {{ add: (c) => cls.push(c) }} }} }};
  const sessionStorage = {{ getItem: () => JSON.stringify({{ origin: 'https://m.example', ...stored }}) }}, window = {{ top: {{}}, self: 1 }};
  let MASHU_NAME = '工作室';
  {block}
  results.push([cls, MASHU_NAME, !!GW_EMBED]);
}}
console.log(JSON.stringify(results));
""")
        self.assertEqual(out, [[['gw-shell', 'gw-slot'], '', True], [['gw-shell'], '', True], [['embedded'], '工作室', True], [[], '工作室', False]])

    def test_slot_is_reserved_only_when_the_gateway_draws_it(self):
        self.assertIn(gwapp.SHELL_MARK.decode(), INDEX)
        self.assertLess(INDEX.index('id="gwDock"'), INDEX.index('id="sideScroll"'))
        self.assertRegex(STYLE_CSS, r'\n\.gw-dock \{ display: none; \}')
        self.assertRegex(STYLE_CSS, r'html\.gw-slot \.gw-dock \{ display: block;')
        for sel in ('.ws-dock.dock-enter', '#view-preview'):                             # 带着滑入动画报位置，试玩画面会停在错的地方
            self.assertIn(f'html:is(.embedded, .gw-shell).has-preview {sel} {{ animation: none; }}', STYLE_CSS)
        self.assertNotRegex(STYLE_CSS, r'html\.gw-shell[^{]*#(side|tabs)\b')            # 侧栏和标签都是自己的，不藏


class PortalShellTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def test_dock_message_checked(self):
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)};
const win = {{}}; FRAMES.studio = {{ contentWindow: win }};
const r = (over, origin = 'http://studio.{BASE}', source = win) => dockFromMessage({{ origin, source, data: {{ type: 'mashu:dock', box: [0, 0, 296, 46], theme: 'dark', ...over }} }});
console.log(JSON.stringify([r({{}}), r({{ box: null, theme: '<x>' }}), r({{ box: [0, 0, 5000, 46] }}), r({{ box: [0, 0, 296, 900] }}), r({{ box: [-9, 0, 296, 46] }}),
  r({{}}, 'http://evil.example'), r({{}}, undefined, {{}}), r({{ type: 'x' }})]));
""")
        self.assertEqual(out[0], {'dev': 'studio', 'box': [0, 0, 296, 46], 'theme': 'dark'})
        self.assertEqual(out[1], {'dev': 'studio', 'box': None, 'theme': 'light'})
        self.assertEqual([x['box'] for x in out[2:5]], [None] * 3)      # 位置离谱：当作看不见，不会盖住别处
        self.assertEqual(out[5:], [None] * 3)

    def test_menu_has_devices_pins_and_account_and_escapes(self):
        devs = json.loads(json.dumps(DEVS))
        devs[0]['label'], devs[0]['needs'] = '<b>工作室', 7
        out = run_gateway(f"""
DEVS = {json.dumps(devs, ensure_ascii=False)}; ME = {{ username: 'admin', role: 'superadmin' }};
PINNED = [{{ dev: 'studio', ch: 'mashu' }}, {{ dev: 'old', ch: 'x' }}];
console.log(JSON.stringify(shellMenuHtml(DEVS[0])));
""")
        self.assertNotIn('<b>工作室', out)
        for part in ('data-gdevice="studio"', 'data-gdevice="laptop"', 'data-gdevice="old"', '我的设备', '别人的设备', '只读', '离线', 'data-cch="mashu"', 'data-gact="tree"', 'id="logout"', 'href="/?tab=mydev"', '>7<'):
            self.assertIn(part, out)
        self.assertNotIn('data-cch="x"', out)                          # 离线设备上的置顶不能点，就不列

    def test_remembers_which_devices_are_new(self):
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)}; const seen = [];
SHELL_OK = {{ laptop: 1 }}; SEL = {{ dev: 'studio', ch: 'assistant' }};
seen.push(shellOn(curDev())); markShell('studio', true); seen.push(shellOn(curDev())); markShell('laptop', false); seen.push(SHELL_OK);
console.log(JSON.stringify(seen));
""")
        self.assertEqual(out, [False, True, {'studio': 1}])

    def test_one_missed_summary_does_not_turn_everything_red(self):
        out = run_gateway("""
const ok = { name: 'a', status: 'ok', projects: [1], url: 'u' }, err = () => ({ name: 'a', status: 'error', error: '超时', url: 'u2', perm: 'read' });
const one = keepLast([], [ok], 1000), two = keepLast(one, [err()], 30000), late = keepLast(two, [err()], 62000), off = keepLast(one, [{ name: 'a', status: 'offline' }], 2000);
console.log(JSON.stringify([two[0].status, two[0].projects, two[0].url, two[0].perm, late[0].status, off[0].status]));
""")
        self.assertEqual(out, ['ok', [1], 'u2', 'read', 'error', 'offline'])

    def test_independent_channels_in_the_cross_device_list(self):
        devs = json.loads(json.dumps(DEVS))
        devs[0]['projects'].append({'id': 'games', 'title': '游戏公司', 'hub': True, 'state': 'answer', 'pending': 4, 'archived': 0,
                                    'bots': [{'id': 'ops', 'name': '市场运营', 'channel': 'bot:ops', 'state': 'answer', 'pending': 4, 'detail': ''}],
                                    'sessions': [{'key': 'w1', 'channel': 'worker:1', 'num': None, 'title': '改图', 'state': 'busy', 'pending': 0, 'detail': '', 'bot': 'ops'}]})
        out = run_gateway(f"""
DEVS = {json.dumps(devs, ensure_ascii=False)}; ME = {{ username: 'admin' }};
SEL = {{ dev: 'studio', ch: 'worker:1' }}; OPEN_PJ.add('studio|bot:ops');
console.log(JSON.stringify([botsHtml(null), pjKey(DEVS[0], 'worker:1'), curCrumbs().map((c) => c.t), curTitle(), wsHtml(matcher('游戏公司'))]));
""")
        self.assertIn('data-ch="bot:ops"', out[0])
        self.assertRegex(out[0], r'seq-row active" data-dev="studio" data-ch="worker:1"')
        self.assertIn('市场运营', out[0])
        self.assertEqual(out[1:4], ['studio|bot:ops', ['工作室', '市场运营', '改图'], '改图 · 市场运营 · 游戏公司 · 工作室'])
        self.assertNotIn('data-addbot="studio|games"', out[4])

    def test_page_opens_devices_with_shell_flags_and_keeps_controls_for_others(self):
        js, css = portal.APP_SCRIPT, portal.APP_STYLE
        self.assertIn("'embed=1&shell=' + (d.mine ? 1 : 2) + (fromClick ? '' : '&soft=1')", js)
        self.assertIn('body.shell.theirs header.gw-top{display:flex}', css)                  # 别人的设备：网关顶栏一直在
        self.assertIn("const box = on && d.mine ? dockBox(d) : null", js)
        for el in ('id="dock"', 'id="shellmenu"', 'id="tree"', 'id="acctMenu"'):
            self.assertIn(el, portal.APP_PAGE)
        self.assertNotRegex(js, r"postMessage\([^;]*(DEVS|username)")                          # 设备清单和账号不发给设备页


if __name__ == '__main__':
    unittest.main()
