import json
import pathlib
import shutil
import subprocess
import unittest


ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = ROOT / 'web' / 'app.js'
INDEX_HTML = ROOT / 'web' / 'index.html'
STYLE_CSS = ROOT / 'web' / 'style.css'


def run_layout_harness(script_body):
    """在 Node.js 里直接截取并执行 web/app.js 中的真实布局状态机代码。"""
    src = APP_JS.read_text(encoding='utf-8')
    start = src.index('// ---------- 工作台可拖拽布局状态机 ----------')
    end = src.index('// ---------- 工作台可拖拽布局状态机结束 ----------')
    snippet = src[start:end]
    code = "'use strict';\n" + snippet + "\n" + script_body
    proc = subprocess.run(['node', '-e', code], capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise AssertionError(f'node 执行失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}')
    return json.loads(proc.stdout)


class WebDraggableLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('node'):
            raise unittest.SkipTest('需要 node 运行前端布局状态机测试')

    def test_app_js_syntax(self):
        proc = subprocess.run(['node', '--check', str(APP_JS)], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, f'web/app.js 语法错误:\n{proc.stderr}')

    def test_old_info_panel_removed_and_dock_skeleton_present(self):
        html = INDEX_HTML.read_text(encoding='utf-8')
        self.assertNotIn('id="panel"', html)
        self.assertNotIn('id="panelGrip"', html)
        for must in (
            'id="sideGrip"',
            'id="tabsBar"',
            'id="wsStage"',
            'id="mainViews"',
            'id="dockRight"',
            'id="rightGrip"',
            'id="dockBottom"',
            'id="bottomGrip"',
            'id="dropOverlay"',
        ):
            self.assertIn(must, html)
        css = STYLE_CSS.read_text(encoding='utf-8')
        self.assertIn('container: notes / inline-size;', css)
        self.assertIn('container: pane / inline-size;', css)
        self.assertIn('container: side / inline-size;', css)

    def test_normalize_preserves_unique_core_views_and_bounds(self):
        res = run_layout_harness("""
        const d = normalizeLayout(null);
        const dup = normalizeLayout({
          main: ['chat', 'chat', 'bogus'],
          right: ['notes', 'chat'],
          bottom: ['wall'],
          rightWidth: 99999,
          bottomHeight: 10,
          sideWidth: 50,
        });
        const emptyMain = normalizeLayout({ main: [], right: ['notes', 'chat'], rightActive: 'notes' });
        process.stdout.write(JSON.stringify({ d, dup, emptyMain }));
        """)
        self.assertEqual(res['d']['main'], ['task', 'chat', 'notes', 'wall', 'accounts', 'selfiter'])
        self.assertEqual(res['d']['right'], [])
        self.assertEqual(res['d']['bottom'], [])
        self.assertEqual(res['d']['mainActive'], 'task')       # 打开默认就是 Task

        # 去重补全，全部 6 个核心视图不重不漏；旧布局里没有 Task，补在第一个
        all_dup = res['dup']['main'] + res['dup']['right'] + res['dup']['bottom']
        self.assertEqual(sorted(all_dup), sorted(['task', 'chat', 'notes', 'wall', 'accounts', 'selfiter']))
        self.assertEqual(len(all_dup), 6)
        self.assertEqual(res['dup']['main'][0], 'task')
        self.assertEqual(res['dup']['rightWidth'], 1200)
        self.assertEqual(res['dup']['bottomHeight'], 160)
        self.assertEqual(res['dup']['sideWidth'], 200)

        # main 绝不为空
        self.assertGreaterEqual(len(res['emptyMain']['main']), 1)
        self.assertIn(res['emptyMain']['mainActive'], res['emptyMain']['main'])

    def test_dock_undock_reorder_swap_and_toggle(self):
        res = run_layout_harness("""
        let l = layoutActivate(layoutReset(), 'chat');
        // 1) 把笔记拖到右侧栏
        l = layoutDock(l, 'notes', 'right');
        const step1 = { main: l.main, mainActive: l.mainActive, right: l.right, rightActive: l.rightActive, vis: [...layoutVisibleViews(l)].sort() };

        // 2) 再把会话监控拖到右侧栏，并切回笔记
        l = layoutDock(l, 'wall', 'right');
        const step2 = { right: l.right, rightActive: l.rightActive, vis: [...layoutVisibleViews(l)].sort() };

        // 3) 激活隐藏在右侧栏非活跃槽的笔记 -> 应切右侧激活态而不动主区
        l = layoutActivate(l, 'notes');
        const step3 = { mainActive: l.mainActive, rightActive: l.rightActive, rightCollapsed: l.rightCollapsed };

        // 4) 与主区互换位置 -> 主区变 notes，右侧变 chat
        l = layoutSwap(l, 'right');
        const step4 = { main: l.main, mainActive: l.mainActive, right: l.right, rightActive: l.rightActive };

        // 5) 在顶部重排顺序
        l = layoutDock(l, 'selfiter', 'main', 0);
        const step5 = { main: l.main, mainActive: l.mainActive };

        // 6) 把 chat 从右侧放回顶部（不抢主区焦点）
        l = layoutUndock(l, 'chat', false);
        const step6 = { main: l.main, mainActive: l.mainActive, right: l.right, rightActive: l.rightActive };

        // 7) 把所有视图都尽量拖到右侧，确保拖最后一个 main 时自动与右侧互换，main 永不为空
        l = layoutReset();
        l = layoutDock(l, 'task', 'right');
        l = layoutDock(l, 'notes', 'right');
        l = layoutDock(l, 'wall', 'right');
        l = layoutDock(l, 'accounts', 'right');
        l = layoutDock(l, 'selfiter', 'right');
        // 此时 main 只有 ['chat']，再把 chat 拖去 right -> 应把 rightActive('selfiter') 换回 main
        l = layoutDock(l, 'chat', 'right');
        const step7 = { main: l.main, mainActive: l.mainActive, right: l.right, rightActive: l.rightActive };

        // 8) 空右侧栏按 ⌘\\ (layoutToggleDock) -> 智能拉出笔记停靠右侧；再按一次收起
        let t = layoutActivate(layoutReset(), 'chat');
        t = layoutToggleDock(t, 'right');
        const step8a = { right: t.right, rightActive: t.rightActive, rightCollapsed: t.rightCollapsed, mainActive: t.mainActive };
        t = layoutToggleDock(t, 'right');
        const step8b = { right: t.right, rightCollapsed: t.rightCollapsed, vis: [...layoutVisibleViews(t)].sort() };

        process.stdout.write(JSON.stringify({ step1, step2, step3, step4, step5, step6, step7, step8a, step8b }));
        """)
        self.assertEqual(res['step1']['right'], ['notes'])
        self.assertEqual(res['step1']['rightActive'], 'notes')
        self.assertEqual(res['step1']['mainActive'], 'chat')
        self.assertEqual(res['step1']['vis'], ['chat', 'notes'])

        self.assertEqual(res['step2']['right'], ['notes', 'wall'])
        self.assertEqual(res['step2']['rightActive'], 'wall')
        self.assertEqual(res['step2']['vis'], ['chat', 'wall'])

        self.assertEqual(res['step3']['mainActive'], 'chat')
        self.assertEqual(res['step3']['rightActive'], 'notes')
        self.assertFalse(res['step3']['rightCollapsed'])

        self.assertEqual(res['step4']['mainActive'], 'notes')
        self.assertEqual(res['step4']['rightActive'], 'chat')
        self.assertIn('notes', res['step4']['main'])
        self.assertIn('chat', res['step4']['right'])

        self.assertEqual(res['step5']['main'][0], 'selfiter')
        self.assertEqual(res['step5']['mainActive'], 'selfiter')

        self.assertIn('chat', res['step6']['main'])
        self.assertEqual(res['step6']['mainActive'], 'selfiter')
        self.assertEqual(res['step6']['right'], ['wall'])

        self.assertEqual(res['step7']['main'], ['selfiter'])
        self.assertEqual(res['step7']['mainActive'], 'selfiter')
        self.assertIn('chat', res['step7']['right'])
        self.assertEqual(res['step7']['rightActive'], 'chat')

        self.assertEqual(res['step8a']['right'], ['notes'])
        self.assertEqual(res['step8a']['rightActive'], 'notes')
        self.assertFalse(res['step8a']['rightCollapsed'])
        self.assertEqual(res['step8b']['right'], ['notes'])
        self.assertTrue(res['step8b']['rightCollapsed'])
        self.assertEqual(res['step8b']['vis'], ['chat'])


if __name__ == '__main__':
    unittest.main()


class WebMobileAdaptTests(unittest.TestCase):
    """#42 手机端适配：抽屉入口、标签滑动、聊天头部精简、输入框安全区、气泡宽度。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding='utf-8')
        cls.css = STYLE_CSS.read_text(encoding='utf-8')
        cls.js = APP_JS.read_text(encoding='utf-8')
        cls.mobile = cls.css[cls.css.index('手机端适配（#42'):]

    def test_viewport_covers_safe_area_and_keyboard(self):
        self.assertIn('viewport-fit=cover', self.html)
        self.assertIn('interactive-widget=resizes-content', self.html)

    def test_drawer_entry_and_view_nav_present(self):
        for must in ('id="mMenu"', 'data-drawer-open', 'id="drawerMask"', 'data-drawer-close'):
            self.assertIn(must, self.html)
        # 桌面默认隐藏，手机才出现
        self.assertIn('.tabs .m-menu, .drawer-head, .drawer-mask { display: none; }', self.css)
        self.assertIn('body.drawer-open .side', self.mobile)
        for must in ('function openDrawer', 'function closeDrawer', 'data-drawer-view'):
            self.assertIn(must, self.js)

    def test_page_tabs_replace_drawer_selector_and_drawer_closes_on_session_pick(self):
        self.assertNotIn('id="drawerNav"', self.html)
        for view in ('chat', 'notes', 'wall', 'accounts', 'selfiter'):
            self.assertIn(f'data-view="{view}"', self.html)
        self.assertIn("ev.target.closest('#side [data-go]')", self.js)

    def test_tabs_swipeable_on_mobile(self):
        self.assertIn('touch-action: pan-x', self.mobile)
        self.assertIn('scroll-snap-type: x proximity', self.mobile)
        self.assertIn('if (isMobile()) return;   // 手机上标签不拖拽', self.js)
        self.assertIn('bar.scrollTo({ left:', self.js)

    def test_chat_head_keeps_name_and_dot_and_model_bar_is_persistent(self):
        # #66：头部只留名字 + 状态点；模型设置挪到头部下面的常驻条，不再是折叠的 <details>
        self.assertIn('data-head-more', self.js)
        self.assertIn('id="modelBar"', self.html)
        self.assertNotIn('class="sess-prefs"', self.js)
        pill = self.js.split('function sessModelPill(', 1)[1].split('function sessCtl(', 1)[0]
        for pref in ('preset', 'provider', 'effort'):
            self.assertIn(f'data-pref="{pref}"', pill)
        head = self.js.split('function renderHeadInner(', 1)[1].split('// ---------- 消息 ----------', 1)[0]
        self.assertNotIn('bot-tag', head)          # 头部不再带「默认」标签
        self.assertEqual(head.count('modelBarHtml('), 3)          # 主脑 / bot / worker 对话都有常驻条
        self.assertIn('data-projmode="wf"', head.split('id="headActions"', 1)[1])    # 对话 / 工作流切换在 ⌄ 菜单里
        self.assertIn('.chat-head .head-acts { display: none; }', self.css)
        self.assertIn('.chat-head.more-open .head-acts', self.mobile)

    @unittest.skipUnless(shutil.which('node'), '需要 Node.js 渲染模型条')
    def test_model_bar_context_meter(self):
        # 常驻条的上下文占比：在跑显示进度条 + 百分比并随占比变色，没在跑显示「—」
        start = self.js.index('function ctxLvl(p)')
        end = self.js.index('\n', start)
        meter = self.js[self.js.index('function ctxMeterHtml('):self.js.index('function modelBarHtml(')]
        script = """
const assert = require('node:assert/strict');
const esc = (x) => String(x ?? ''); const pct = (p) => Math.round(p * 100) + '%';
""" + self.js[start:end] + meter + """
const off = ctxMeterHtml(null);
assert.match(off, /mb-v">—</); assert.ok(!off.includes('mb-meter'));
assert.ok(!ctxMeterHtml({ alive: true, context_pct: null }).includes('mb-meter'));
const ok = ctxMeterHtml({ alive: true, context_pct: 0.42 });
assert.match(ok, /width:42%/); assert.match(ok, />42%</); assert.ok(!/ (mid|hi)"/.test(ok));
assert.match(ctxMeterHtml({ alive: true, context_pct: 0.65 }), /mb-ctx mid/);
const hi = ctxMeterHtml({ alive: true, context_pct: 0.8 });
assert.match(hi, /mb-ctx hi/); assert.match(hi, /i class="hi" style="width:80%"/);
"""
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), '需要 Node.js 验证页头折叠')
    def test_fold_remembers_click_before_native_toggle(self):
        start = self.js.index('const openDetails = new Set();')
        end = self.js.index('function goLink(', start)
        script = '''
const assert = require('node:assert/strict');
const events = {};
const document = { addEventListener: (name, fn) => { events[name] = fn; } };
''' + self.js[start:end] + '''
const key = 'chat-fold:demo';
const fold = { open: false, dataset: { dkey: key }, matches: () => false };
const target = { closest: (selector) => selector.includes('.chat-fold > summary')
    ? { parentElement: fold } : null };

// 下一次重画可能发生在浏览器通知 toggle 之前，必须已经记住这次点击。
events.click({ target });
assert.equal(detailsOpen(key), 'open');
fold.open = true;
events.click({ target });
assert.equal(detailsOpen(key), '');
'''
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_composer_safe_area_and_bubbles(self):
        self.assertIn('env(safe-area-inset-bottom)', self.mobile)
        self.assertIn('font-size: 16px', self.mobile)
        self.assertIn('.bubble pre, .bubble .md-table { max-width: 100%; overflow-x: auto; }', self.mobile)

    def test_mobile_rules_stay_inside_media_query(self):
        head = self.mobile[:self.mobile.index('@media (max-width: 760px) {')]
        rules = [ln for ln in head.splitlines() if ln.strip() and not ln.strip().startswith('/*') and not ln.startswith('手机')]
        self.assertEqual(len(rules), 1, rules)   # 媒体查询之前只有「默认隐藏」一行，桌面样式不受影响

    @unittest.skipUnless(shutil.which('node'), '需要 node 执行侧栏渲染')
    def test_drawer_sessions_and_archive_counts(self):
        src = self.js
        states = src[src.index('const ST = {'):src.index('function pill(k)')]
        side = src[src.index('function renderStatusBoard()'):src.index('  setH(\'#sideFoot\', sideFootHtml());')]
        detail = src[src.index('// ---------- bot（#58）'):src.index('function seqLabel(')]      # bot 辅助函数 + seqOf
        target = src[src.index('function pendingCardTarget('):src.index('function pendingCardMap(')]
        code = '\n'.join((r"""
        const MAIN = 'assistant', MASHU_NAME = '麻薯';
        const nodes = new Map();
        const $ = (key) => {
          if (!nodes.has(key)) nodes.set(key, {});
          return nodes.get(key);
        };
        const esc = String;
        const icon = () => '', sdot = icon, deviceAvatar = icon, ctxChip = icon, segBar = icon;
        const applyTheme = () => {}, detailsOpen = icon, liveKey = () => 'busy';
        const pill = (key) => ST[key];
        const liveBusy = () => false, detailTone = icon, unreadBadge = icon, unreadList = () => [];
        const compactSideDetail = () => ({ text: '', full: '' });
        const acctsOf = () => null, isMobile = () => mobile;
        const filmOf = (id) => state.films.find((f) => f.id === id);
        const archives = Array.from({ length: 50 }, (_, i) => ({
          key: `past-${i + 1}`, title: `历史功能 ${i + 1}`, status: 'archived', archived_at: i + 1,
        }));
        const state = { inbox: [], films: [
          { id: 'project', title: '麻薯工作', sequences: [{ key: 'current', title: '当前功能', status: 'done', seen: true }] },
          { id: 'idle', title: '空闲项目', sequences: archives },
        ] };
        let mobile = true, current = 'project/current', query = '', candidates = null, collapsed = {};
        """, states, detail, target, side, '}', r"""
        // 1. 默认折叠空闲项目，但两个宽度共用的计数包含该项目的归档。
        const capture = () => {
          renderSide();
          return { title: $('#drawerSessionTitle').innerHTML, filter: $('#drawerFilter').innerHTML, board: $('#statusBoard').innerHTML,
                   list: $('#slate').innerHTML, quick: $('#drawerSessions').innerHTML };
        };
        const initial = capture();
        mobile = false;
        const desktop = capture();
        mobile = true;
        query = '历史功能 50';
        const search = capture();
        query = '';
        const cleared = capture();

        // 2. 当前会话与待办合并，审批卡优先定位，阻塞进入功能对话。
        state.films[0].sequences.push({ key: 'blocked', title: '阻塞功能', status: 'blocked' });
        state.inbox.push({ id: 9, film_id: 'project', seq_key: 'current' },
                         { id: 10, film_id: 'project', seq_key: 'current', gate: 'preview' },
                         { id: 11, film_id: 'idle' });
        const pending = capture();
        sideFilter = 'done';
        const filtered = capture();
        process.stdout.write(JSON.stringify({ initial, desktop, search, cleared, pending, filtered }));
        """))
        proc = subprocess.run(['node', '-e', code], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        initial = result['initial']
        self.assertIn('<option value="all">全部 1</option>', initial['filter'])
        self.assertIn('全部<b>1</b>', result['desktop']['board'])
        self.assertIn('已归档（50）', initial['list'])
        self.assertIn('已归档（50）', result['desktop']['list'])
        self.assertRegex(initial['list'], r'data-toggle="idle"[^>]+aria-expanded="false"')
        self.assertNotIn('data-go="idle/past-50"', initial['list'])
        self.assertIn('data-go="idle/past-50"', result['search']['list'])
        self.assertNotIn('data-go="idle/past-49"', result['search']['list'])
        self.assertEqual(initial['list'], result['cleared']['list'])
        self.assertEqual(initial['title'], '当前会话')
        self.assertTrue(initial['quick'].startswith('<button class="drawer-session active"'))
        self.assertNotIn('<h2>需要我</h2>', initial['quick'])
        quick = result['pending']['quick']
        self.assertEqual(quick.count('data-go="project/current"'), 1)
        self.assertIn('data-go="project/current" data-focus="raised-10"', quick)
        self.assertIn('data-go="idle" data-focus="card-11"', quick)
        self.assertIn('data-go="project/blocked"', quick)
        self.assertNotIn('data-go="project/blocked"', result['filtered']['list'])
        self.assertNotIn('已归档（50）', result['filtered']['list'])
