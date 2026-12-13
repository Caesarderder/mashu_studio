"""#65 网关侧栏 bot 显示 / 隐藏：隐藏按账号存网关（和 #63 的排序分字段合并、互不覆盖）；平时藏进底部「已隐藏」栏，
搜索时照常列出并标「已隐藏」；「需要我」和待处理件数只统计自有设备。"""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import BASE, GatewayEnv  # noqa: E402
from test_gateway_sidebar import DEVS2, need_node, run_gateway  # noqa: E402

URL = '/api/my/sidebar-order'


class HiddenApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = GatewayEnv()
        cls.admin = cls.env.login_admin()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def get(self, c=None):
        return (c or self.admin).req(BASE, 'GET', URL)[1]

    def test_order_and_hidden_do_not_overwrite_each_other(self):
        c = self.env.login_admin(self.env.client())
        self.assertEqual(c.req(BASE, 'POST', URL, {'devices': ['a', 'b'], 'bots': {'a': ['x', 'y']}})[0], 200)
        self.assertEqual(c.req(BASE, 'POST', URL, {'hidden': {'a': ['y'], 'b': ['z', 'z']}})[0], 200)   # 只改隐藏：排序还在
        d = self.get(c)
        self.assertEqual((d['devices'], d['bots'], d['hidden']), (['a', 'b'], {'a': ['x', 'y']}, {'a': ['y'], 'b': ['z']}))
        self.assertEqual(c.req(BASE, 'POST', URL, {'devices': ['b', 'a']})[0], 200)                    # 只改设备顺序：bots / 隐藏都还在
        d = self.get(c)
        self.assertEqual((d['devices'], d['bots'], d['hidden']), (['b', 'a'], {'a': ['x', 'y']}, {'a': ['y'], 'b': ['z']}))
        self.assertEqual(c.req(BASE, 'POST', URL, {'hidden': {}})[0], 200)                             # 全部取消隐藏
        self.assertEqual(self.get(c)['hidden'], {})
        self.assertEqual(self.get(c)['devices'], ['b', 'a'])

    def test_auth_isolation_and_bad_input(self):
        self.assertEqual(self.env.client().req(BASE, 'POST', URL, {'hidden': {}})[0], 401)
        self.assertEqual(self.env.client().req(BASE, 'GET', URL)[0], 401)
        self.admin.req(BASE, 'POST', URL, {'hidden': {'d': ['mine']}})
        g = self.env.client()
        st, js, _, _ = g.req(BASE, 'POST', '/auth/register', {'username': 'hid-viewer', 'password': 'viewer-password-1'})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.get(g)['hidden'], {})                                                    # 看不到别人的
        self.assertEqual(g.req(BASE, 'POST', URL, {'hidden': {'d': ['theirs']}})[0], 200)
        self.assertEqual(self.get()['hidden'], {'d': ['mine']})                                        # 也写不到别人的
        for bad in ({'hidden': []}, {'hidden': {'d': 'x'}}, {'hidden': {'d': [1]}}, {'hidden': {'': ['a']}}, {'hidden': {'d': ['']}}):
            self.assertEqual(self.admin.req(BASE, 'POST', URL, bad)[0], 400, bad)
        self.assertEqual(self.get()['hidden'], {'d': ['mine']})


class HiddenSidebarTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def render(self, hidden, filt=None, q='', hid_open=False, order=None, shared_open=False):
        return run_gateway(f"""
DEVS = {json.dumps(DEVS2, ensure_ascii=False)}; ME = {{username: 'a', role: 'admin'}};
FILTER = {json.dumps(filt)}; Q = {json.dumps(q, ensure_ascii=False)}; HID_OPEN = {json.dumps(hid_open)};
if ({json.dumps(shared_open)}) SHARED_OPEN.add('laptop');
HIDDEN = cleanHidden({json.dumps(hidden)}); ORDER = cleanOrder({json.dumps(order)});
for (const d of DEVS) for (const p of d.projects || []) for (const b of projBots(p)) OPEN_PJ.add(d.name + '|' + b.channel);
console.log(JSON.stringify({{html: listHtml()}}));""")['html']

    @staticmethod
    def split(html):
        """(正常 Bots 区里的 bot 频道, 「已隐藏」栏里的 bot 频道)。"""
        sec = html[html.index('Bots<b>'):html.index('data-ws-sec')]
        i = sec.find('data-hid-sec')
        main, hid = (sec, '') if i < 0 else (sec[:i], sec[i:])
        pat = r'class="bot-head [^"]*"[^>]*? data-dev="([^"]+)" data-ch="([^"]+)"'
        return [c for _, c in re.findall(pat, main)], [c for _, c in re.findall(pat, hid)]

    def test_hide_moves_card_to_collapsed_section(self):
        base = self.render({})
        self.assertNotIn('data-hid-sec', base)                                    # N=0 不显示这一栏
        self.assertEqual(self.split(base)[0], ['mashu', 'relayp', 'idlep', 'game'])
        self.assertEqual(self.split(self.render({}, shared_open=True))[0], ['mashu', 'relayp', 'idlep', 'game', 'caesar'])
        html = self.render({'studio': ['idlep']})
        self.assertEqual(self.split(html), (['mashu', 'relayp', 'game'], []))   # 默认收起：只有标题
        self.assertIn('已隐藏（1）', html)
        self.assertRegex(html, r'<span class="gh-t">工作室</span>.*?<b[^>]*>2/3</b>')     # 组标题：可见数/总数
        self.assertIn('Bots<b>4</b>', html)
        open_ = self.render({'studio': ['idlep']}, hid_open=True)
        self.assertEqual(self.split(open_), (['mashu', 'relayp', 'game'], ['idlep']))
        self.assertIn('data-bhide="1" data-bdev="studio" data-bch2="idlep"', open_)
        hid = open_[open_.index('data-hid-sec'):]
        self.assertIn('>显示</span>', hid)
        self.assertNotIn('draggable', hid)                                         # 被藏的不参与拖拽
        self.assertNotIn('data-dkind="bot"', hid)
        # 取消隐藏：按原来的顺序位置回来（顺序里有它就在原位）
        order = {'bots': {'studio': ['idlep', 'mashu', 'relayp']}}
        self.assertEqual(self.split(self.render({'studio': ['idlep']}, order=order))[0][:2], ['mashu', 'relayp'])
        self.assertEqual(self.split(self.render({}, order=order))[0][:3], ['idlep', 'mashu', 'relayp'])

    def test_all_hidden_group_title_stays(self):
        html = self.render({'laptop': ['caesar']})
        self.assertIn('data-gdev="laptop"', html)
        self.assertRegex(html, r'<span class="gh-t">笔记本</span>.*?<b[^>]*>0/1</b>')

    def test_pending_hint_and_need_filter_and_search(self):
        html = self.render({'studio': ['relayp'], 'laptop': ['caesar']})
        m = re.search(r'已隐藏（2）<span class="hid-need"[^>]*>(\d+) 件待处理', html)
        self.assertTrue(m and int(m.group(1)) == 1, html[html.index('data-hid-sec'):][:300])
        self.assertNotRegex(self.render({'studio': ['idlep']}), r'hid-need"')       # 没待处理就不带角标
        # 「需要我」里被藏的 bot 照常列出，卡上标「已隐藏」，可以直接点开
        need = self.render({'studio': ['relayp'], 'laptop': ['caesar']}, filt='need')
        self.assertEqual(self.split(need)[0], ['mashu', 'relayp'])
        self.assertNotIn('data-hid-sec', need)
        self.assertIn('hid-tag">已隐藏', need)
        # 搜索同理
        s = self.render({'laptop': ['caesar']}, q='凯撒')
        self.assertEqual(self.split(s)[0], ['caesar'])
        self.assertIn('hid-tag">已隐藏', s)
        self.assertNotIn('draggable', s)

    def test_main_brain_card_can_be_hidden(self):
        self.assertNotIn('主脑 · 笔记本', self.render({}))
        base = self.render({}, shared_open=True)
        self.assertIn('data-bdev="laptop" data-bch2="assistant"', base)             # 其他设备的「主脑 · 设备」卡有隐藏按钮
        self.assertNotIn('data-bdev="studio" data-bch2="assistant"', base)          # 置顶的「麻薯」（studio 是麻薯所在设备）不能藏
        html = self.render({'laptop': ['assistant'], 'home': ['assistant']}, hid_open=True, shared_open=True)
        sec = html[html.index('Bots<b>'):html.index('data-ws-sec')]
        main, hid = sec[:sec.index('data-hid-sec')], sec[sec.index('data-hid-sec'):]
        self.assertNotIn('主脑 · 笔记本', main)
        self.assertNotIn('主脑 · 家中', main)
        self.assertIn('已隐藏（2）', hid)
        self.assertIn('主脑 · 笔记本', hid)
        self.assertIn('主脑 · 家中', hid)
        self.assertEqual(hid.count('>显示</span>'), 2)
        self.assertNotIn('hid-need', hid)
        # 共享主脑不计入「需要我」，搜索仍能找到并恢复。
        need = self.render({'laptop': ['assistant']}, filt='need')
        self.assertNotIn('主脑 · 笔记本', need)
        search = self.render({'laptop': ['assistant']}, q='笔记本')
        self.assertIn('主脑 · 笔记本', search)
        self.assertIn('hid-tag">已隐藏', search)
        self.assertIn('主脑 · 笔记本', self.render({}, shared_open=True))

    def test_clean_hidden(self):
        out = run_gateway("console.log(JSON.stringify([cleanHidden(null), cleanHidden({a: ['x', 'x', 1, ''], b: 'z', c: []}), cleanHidden([1])]));")
        self.assertEqual(out, [{}, {'a': ['x']}, {}])


if __name__ == '__main__':
    unittest.main()
