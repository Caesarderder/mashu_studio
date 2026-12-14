"""#70 网关侧栏 bot 置顶：置顶按账号存网关（sidebar-order 的 pinned 字段，和 devices / bots / hidden 按字段合并、互不覆盖）；
置顶段在麻薯卡和 Bots 段之间，跨设备、不受设备筛选影响；钉住的 bot 从 Bots 设备分组里移走；置顶与隐藏互斥。"""
import copy
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import BASE, GatewayEnv  # noqa: E402
from test_gateway_sidebar import DEVS2, need_node, run_gateway, sess  # noqa: E402

URL = '/api/my/sidebar-order'


class PinnedApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = GatewayEnv()
        cls.admin = cls.env.login_admin()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def get(self, c=None):
        return (c or self.admin).req(BASE, 'GET', URL)[1]

    def post(self, body, c=None):
        return (c or self.admin).req(BASE, 'POST', URL, body)[0]

    def test_pinned_merges_with_other_fields(self):
        c = self.env.client()                                                             # 单独一个账号，不和别的用例串
        st, js, _, _ = c.req(BASE, 'POST', '/auth/register', {'username': 'pin-merge', 'password': 'merge-password-1'})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.get(c)['pinned'], [])                                       # 没存过也返回这个字段
        self.assertEqual(self.post({'devices': ['a'], 'bots': {'a': ['x']}, 'hidden': {'a': ['y']}}, c), 200)
        pins = [{'dev': 'b', 'ch': 'p2'}, {'dev': 'a', 'ch': 'p1'}, {'dev': 'b', 'ch': 'p2'}]
        self.assertEqual(self.post({'pinned': pins}, c), 200)                             # 只改置顶：其他三个字段都还在
        d = self.get(c)
        self.assertEqual(d['pinned'], [{'dev': 'b', 'ch': 'p2'}, {'dev': 'a', 'ch': 'p1'}])  # 保序、去重
        self.assertEqual((d['devices'], d['bots'], d['hidden']), (['a'], {'a': ['x']}, {'a': ['y']}))
        self.assertEqual(self.post({'hidden': {}, 'devices': ['b', 'a']}, c), 200)        # 只改隐藏 / 排序：置顶还在
        d = self.get(c)
        self.assertEqual((d['pinned'][0], d['hidden'], d['devices']), ({'dev': 'b', 'ch': 'p2'}, {}, ['b', 'a']))
        self.assertEqual(self.post({'pinned': [], 'hidden': {'b': ['p2']}}, c), 200)      # 互斥切换：两个字段同一个请求写
        d = self.get(c)
        self.assertEqual((d['pinned'], d['hidden']), ([], {'b': ['p2']}))
        extra = {'dev': 'a', 'ch': 'p1', 'junk': 1}                                       # 多余字段不落库
        self.assertEqual(self.post({'pinned': [extra]}, c), 200)
        self.assertEqual(self.get(c)['pinned'], [{'dev': 'a', 'ch': 'p1'}])

    def test_auth_isolation_and_bad_input(self):
        self.assertEqual(self.env.client().req(BASE, 'POST', URL, {'pinned': []})[0], 401)
        self.assertEqual(self.post({'pinned': [{'dev': 'd', 'ch': 'mine'}]}), 200)
        g = self.env.client()
        st, js, _, _ = g.req(BASE, 'POST', '/auth/register', {'username': 'pin-viewer', 'password': 'viewer-password-1'})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.get(g)['pinned'], [])                                       # 看不到别人的
        self.assertEqual(self.post({'pinned': [{'dev': 'd', 'ch': 'theirs'}]}, g), 200)
        self.assertEqual(self.get()['pinned'], [{'dev': 'd', 'ch': 'mine'}])               # 也写不到别人的
        ok50 = [{'dev': 'd', 'ch': f'c{i}'} for i in range(50)]
        bads = ({'pinned': {}}, {'pinned': ['d|x']}, {'pinned': [{'dev': 'd'}]}, {'pinned': [{'dev': '', 'ch': 'x'}]},
                {'pinned': [{'dev': 'd', 'ch': 1}]}, {'pinned': [{'dev': 'x' * 65, 'ch': 'x'}]},
                {'pinned': [{'dev': 'd', 'ch': 'x' * 201}]}, {'pinned': ok50 + [{'dev': 'd', 'ch': 'c50'}]})
        for bad in bads:
            self.assertEqual(self.post(bad), 400, str(bad)[:80])
        self.assertEqual(self.get()['pinned'], [{'dev': 'd', 'ch': 'mine'}])               # 坏请求不动原数据
        self.assertEqual(self.post({'pinned': ok50}), 200)                                # 上限 50 项
        self.assertEqual(len(self.get()['pinned']), 50)


# 渲染夹具：DEVS2 再加一个多 bot 的工作区（置顶卡要带上工作区名）
DEVS3 = copy.deepcopy(DEVS2)
DEVS3[1]['projects'].append({
    'id': 'shop', 'title': '商城', 'state': 'idle', 'pending': 0, 'detail': '', 'detail_since': None, 'archived': 0,
    'sessions': [sess('2-s', 2, '下单页', 'busy', '正在写', since=1)],
    'bots': [{'id': 'main', 'name': '商城主力', 'is_default': True, 'channel': 'shop', 'state': 'idle', 'pending': 0},
             {'id': 'qa', 'name': '测试员', 'is_default': False, 'channel': 'shop@qa', 'state': 'busy', 'pending': 0}]})
DEVS3[1]['projects'][1]['sessions'][0]['bot'] = 'qa'


class PinnedSidebarTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def run_js(self, pinned, tail, devs=None, filt=None, q='', devf=None, hidden=None, opened=(), pin_last=None):
        return run_gateway(f"""
DEVS = {json.dumps(devs or DEVS3, ensure_ascii=False)}; ME = {{username: 'a', role: 'admin'}};
FILTER = {json.dumps(filt)}; Q = {json.dumps(q, ensure_ascii=False)}; DEVF = {json.dumps(devf)};
HIDDEN = cleanHidden({json.dumps(hidden or {})}); PINNED = cleanPinned({json.dumps(pinned, ensure_ascii=False)});
PIN_LAST = {json.dumps(pin_last or {}, ensure_ascii=False)};
for (const k of {json.dumps(list(opened))}) OPEN_PJ.add(k);
{tail}""")

    def render(self, pinned, **kw):
        return self.run_js(pinned, 'console.log(JSON.stringify({html: listHtml()}));', **kw)['html']

    @staticmethod
    def sections(html):
        """(置顶段里的卡 [(设备, 频道)…], Bots 段里的卡 [(设备, 频道)…])；主脑卡也算（频道 assistant）。"""
        i, j = html.find('data-pin-sec'), html.index('Bots<b>')
        pin, bots = (html[i:j] if i >= 0 else ''), html[j:html.index('data-ws-sec')]
        card = r'class="(?:bot-head|row main-row)[^"]*"[^>]*? data-dev="([^"]+)" data-ch="([^"]+)"'
        return re.findall(card, pin), re.findall(card, bots)

    def test_pinned_section_and_moved_out_of_bots(self):
        base = self.render([])
        self.assertNotIn('data-pin-sec', base)                                    # 没有置顶：整段不画
        self.assertIn('data-bmore="pin hide newtab" data-bdev="studio" data-bch2="relayp"', base)  # Bots 行的 ⋯ 里能置顶
        self.assertIn('data-bmore="pin hide newtab" data-bdev="laptop" data-bch2="assistant"', base)  # 「主脑 · 设备」也能钉
        pins = [{'dev': 'laptop', 'ch': 'caesar'}, {'dev': 'home', 'ch': 'shop@qa'}, {'dev': 'studio', 'ch': 'relayp'},
                {'dev': 'laptop', 'ch': 'assistant'}]
        html = self.render(pins)
        pin, bots = self.sections(html)
        self.assertEqual(pin, [('laptop', 'caesar'), ('home', 'shop@qa'), ('studio', 'relayp'), ('laptop', 'assistant')])  # 按 PINNED 顺序
        self.assertTrue(not set(pin) & set(bots), bots)                           # 原分组里没有了
        self.assertIn(('studio', 'mashu'), bots)
        sec = html[html.index('data-pin-sec'):html.index('Bots<b>')]
        self.assertEqual(sec.count('data-dkind="pin"'), 4)                        # 置顶段自成一套拖拽
        self.assertEqual(sec.count('draggable="true"'), 4)
        self.assertEqual(re.findall(r'data-bmore="([^"]+)"', sec), ['unpin newtab'] * 4)   # 置顶行的 ⋯ 只有取消置顶和新标签
        qa = sec[sec.index('data-bch="shop@qa"'):]
        self.assertIn('dev-tag">家中<', qa[:2000])                               # 名字后带设备名
        self.assertIn('class="bd">商城<', qa[:2000])                              # 多 bot 工作区带工作区名
        # 取消置顶后回到 Bots 原来的位置（排序没动）
        order = {'bots': {'studio': ['relayp', 'mashu', 'idlep']}}
        back = self.run_js([], f'ORDER = cleanOrder({json.dumps(order)}); console.log(JSON.stringify(listHtml()));')
        self.assertEqual([c for d, c in self.sections(back)[1] if d == 'studio'][:3], ['relayp', 'mashu', 'idlep'])
        moved = self.run_js(pins, f'ORDER = cleanOrder({json.dumps(order)}); console.log(JSON.stringify(listHtml()));')
        self.assertEqual([c for d, c in self.sections(moved)[1] if d == 'studio'][:2], ['mashu', 'idlep'])

    def test_device_filter_does_not_touch_pinned(self):
        pins = [{'dev': 'laptop', 'ch': 'caesar'}, {'dev': 'studio', 'ch': 'relayp'}]
        pin, bots = self.sections(self.render(pins, devf='home'))
        self.assertEqual(pin, [('laptop', 'caesar'), ('studio', 'relayp')])
        self.assertEqual({d for d, _ in bots}, {'home'})

    def test_all_pinned_group_stays(self):
        html = self.render([{'dev': 'home', 'ch': 'game'}, {'dev': 'home', 'ch': 'shop'}, {'dev': 'home', 'ch': 'shop@qa'}])
        self.assertIn('data-gdev="home"', html)                                  # 组标题照常保留
        self.assertIn('pin-all', html[html.index('data-gdev="home"'):html.index('data-gdev="home"') + 1500])
        self.assertNotIn('pin-all', self.render([{'dev': 'home', 'ch': 'game'}]))      # 还有没钉的就不写

    def test_filter_search_and_pending(self):
        pins = [{'dev': 'laptop', 'ch': 'caesar'}, {'dev': 'studio', 'ch': 'idlep'}, {'dev': 'laptop', 'ch': 'assistant'}]
        need = self.render(pins, filt='need')
        pin, bots = self.sections(need)
        self.assertEqual(pin, [('laptop', 'caesar'), ('laptop', 'assistant')])   # 「需要我」：置顶段照常过滤，等你回的不漏
        self.assertNotIn(('laptop', 'caesar'), bots)
        self.assertNotIn('draggable', need[need.index('data-pin-sec'):need.index('Bots<b>')])   # 筛选时不能拖
        self.assertRegex(need, re.compile(r'data-bch="caesar".*?seq-row', re.S))                   # 命中的 worker 平铺出来
        s = self.render(pins, q='空项目')
        self.assertEqual(self.sections(s)[0], [('studio', 'idlep')])
        self.assertNotIn('data-pin-sec', self.render(pins, q='没有这个'))
        # 置顶卡的待处理角标照常显示
        devs = copy.deepcopy(DEVS3)
        devs[0]['projects'][2]['pending'] = 3
        self.assertIn('title="3 件待处理"', self.render([{'dev': 'studio', 'ch': 'relayp'}], devs=devs).split('Bots<b>')[0])

    def test_expand_workers_in_pinned(self):
        pins = [{'dev': 'studio', 'ch': 'mashu'}]
        shut = self.render(pins)
        self.assertNotIn('seq-row', shut[shut.index('data-pin-sec'):shut.index('Bots<b>')])   # 默认收起
        opened = self.render(pins, opened=['studio|mashu'])
        sec = opened[opened.index('data-pin-sec'):opened.index('Bots<b>')]
        self.assertEqual(len(re.findall(r'class="row seq-row', sec.split('<details')[0])), 2)   # 展开：两个没完成的 worker + 已完成折叠
        self.assertIn('data-done="studio|mashu"', sec)
        self.assertIn('data-pj="studio|mashu"', sec)

    def test_offline_and_gone(self):
        pins = [{'dev': 'old', 'ch': 'proj1'}, {'dev': 'studio', 'ch': 'deleted'}, {'dev': 'gonedev', 'ch': 'x'}]
        last = {'old\nproj1': {'name': '旧项目', 'proj': '', 'dname': '旧电脑'}}
        html = self.render(pins, pin_last=last)
        sec = html[html.index('data-pin-sec'):html.index('Bots<b>')]
        self.assertIn('pin-off', sec)                                             # 离线：灰卡，留最后一次的名字
        self.assertIn('>旧项目<', sec)
        self.assertRegex(sec, r'pin-off.*?data-ch="proj1"')                       # 照样能点开（看离线说明）
        self.assertEqual(sec.count('class="pin-gone"'), 2)                       # bot 没了 / 设备没了：已失效，不自动删
        self.assertIn('data-bmore="remove" data-bdev="gonedev" data-bch2="x"', sec)    # ⋯ 里「从置顶移除」
        self.assertEqual(self.sections(html)[0], [('old', 'proj1')])
        self.assertNotIn('data-pin-sec', self.render(pins, filt='need'))         # 筛选时离线 / 失效的不列
        # 麻薯那台（studio）的主脑本来就在最上面，钉了也不重复画
        self.assertNotIn('data-pin-sec', self.render([{'dev': 'studio', 'ch': 'assistant'}]))

    def test_pin_hide_mutually_exclusive_and_saved_together(self):
        out = self.run_js([{'dev': 'laptop', 'ch': 'caesar'}], """
const CALLS = []; api = async (p, b) => { CALLS.push(JSON.parse(JSON.stringify(b))); return {}; }; setTimeout = fn => { fn(); return 0; };
const fake = () => ({querySelector: () => null, classList: {toggle() {}}});
document.querySelector = fake; document.querySelectorAll = () => [];   // 侧栏重画写到假元素上
const snap = () => ({pinned: JSON.parse(JSON.stringify(PINNED)), hidden: JSON.parse(JSON.stringify(HIDDEN))});
const r = [];
togglePin('studio', 'idlep'); r.push(snap());                  // 钉一个被隐藏的：从隐藏里拿出来
toggleHidden('laptop', 'caesar'); r.push(snap());              // 隐藏一个置顶的：从置顶里去掉
togglePin('studio', 'idlep'); r.push(snap());                  // 取消置顶
console.log(JSON.stringify({r, calls: CALLS}));""", hidden={'studio': ['idlep', 'relayp']})
        r = out['r']
        self.assertEqual(r[0], {'pinned': [{'dev': 'laptop', 'ch': 'caesar'}, {'dev': 'studio', 'ch': 'idlep'}], 'hidden': {'studio': ['relayp']}})
        self.assertEqual(r[1], {'pinned': [{'dev': 'studio', 'ch': 'idlep'}], 'hidden': {'studio': ['relayp'], 'laptop': ['caesar']}})
        self.assertEqual(r[2]['pinned'], [])
        self.assertEqual(out['calls'], [r[0], r[1], r[2]])                       # 每次都是两个字段一起写

    def test_pin_order_helpers(self):
        out = run_gateway(r"""
const keys = [pinKey('a', 'x'), pinKey('b', 'x'), pinKey('a', 'p@q')];
const moved = moveOrder(keys, keys[2], keys[0], false, keys);
console.log(JSON.stringify([pinsFromKeys(moved), cleanPinned([{dev: 'a', ch: 'x'}, {dev: 'a', ch: 'x'}, {dev: '', ch: 'y'}, 'z', null]),
  cleanPinned(Array.from({length: 60}, (_, i) => ({dev: 'd', ch: 'c' + i}))).length]));""")
        self.assertEqual(out[0], [{'dev': 'a', 'ch': 'p@q'}, {'dev': 'a', 'ch': 'x'}, {'dev': 'b', 'ch': 'x'}])
        self.assertEqual(out[1:], [[{'dev': 'a', 'ch': 'x'}], 50])


if __name__ == '__main__':
    unittest.main()
