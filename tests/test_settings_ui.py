import json
import shutil
import unittest
from pathlib import Path

from test_gateway_sidebar import DEVS2, run_gateway, node


@unittest.skipUnless(shutil.which('node'), '需要 Node.js 渲染页面')
class SettingsUiTest(unittest.TestCase):
    def test_shared_devices(self):
        # 1. 共享设备即使可控制，也排在离线自有设备之后。
        result = run_gateway("""
DEVS = %s;
const shared = DEVS.pop();
shared.perm = 'control';
DEVS.unshift(shared);
const initial = listHtml();
SHARED_OPEN.add(shared.name);
const expanded = listHtml();
// 2. 搜索和单设备筛选不能把共享待办带回「需要我」。
FILTER = 'need';
const need = listHtml(), countsById = Object.fromEntries(counts().map(([k, _, n]) => [k, n]));
DEVF = shared.name;
Q = '#5';
console.log(JSON.stringify({initial, expanded, need, countsById, filtered: listHtml(), count: counts()[1][2]}));
""" % json.dumps(DEVS2))
        self.assertGreater(result['initial'].index('data-gdev="laptop"'), result['initial'].index('data-gdev="old"'))
        self.assertNotIn('凯撒文档', result['initial'])
        self.assertIn('凯撒文档', result['expanded'])
        self.assertNotIn('class="badge"', result['expanded'].split('data-gdev="laptop"')[1])
        self.assertEqual(result['countsById']['need'], 1)
        self.assertEqual(result['countsById']['all'], 7)
        self.assertIn('多问题选项卡', result['need'])
        self.assertNotIn('笔记本', result['need'])
        self.assertNotIn('文档治理', result['filtered'])
        self.assertEqual(result['count'], 0)

    def test_running_model(self):
        js = (Path(__file__).resolve().parents[1] / 'web/app.js').read_text()
        bar = js[js.index('function modelBarHtml('):js.index('function sessModelPill(')]
        result = node(bar + """
const effectiveExec = () => ({cli:'codex', model:'planned'}), esc = String;
const icon = () => '', ctxMeterHtml = () => '', detailsOpen = () => '', sessModelPill = () => '';
const cam = {alive:true, provider:'claude', model:'running'};
console.log(JSON.stringify([modelBarHtml('assistant','assistant',cam), modelBarHtml('assistant','assistant',null)]));
""")
        self.assertIn('running', result[0])
        self.assertNotIn('planned', result[0])
        self.assertIn('planned', result[1])

    def test_project_column_and_account_switch(self):
        result = run_gateway("""
const elements = {}, saved = {};
document.querySelector = key => elements[key] ||= {};
localStorage.getItem = key => saved[key];
localStorage.setItem = (key, value) => saved[key] = value;
DEVS = %s;
ME = {username:'alice'};
SEL = {dev:'studio', ch:'mashu/37-a'};
wideTree = true;
renderTree();
const project = elements['#sessions'].innerHTML;
wideTree = false;
renderTree();
const narrow = elements['#sessions'].innerHTML;
store(ukey('mg_sel'), SEL);
OPEN_PJ.add('studio|mashu');
saveSets();
ME = {username:'bob'};
loadUserPrefs();
const other = [SEL, OPEN_PJ.size];
ME = {username:'alice'};
loadUserPrefs();
console.log(JSON.stringify({project, narrow, other, restored:[SEL.ch, OPEN_PJ.size]}));
""" % json.dumps(DEVS2))
        self.assertIn('多问题选项卡', result['project'])
        self.assertIn('侧栏重做', result['project'])
        self.assertNotIn('闲着的', result['project'])
        self.assertNotIn('关卡编辑器', result['project'])
        self.assertEqual(result['narrow'], '')
        self.assertEqual(result['other'], [None, 0])
        self.assertEqual(result['restored'], ['mashu/37-a', 1])
