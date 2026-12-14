"""#73 网关侧栏轻量化：bot 行最多 2 行、只有待回复 / 阻塞 / 出错才加原因行；设备名只在置顶段跨设备时写；
置顶 / 隐藏 / 新标签收进行尾 ⋯（在行内占位，不压字）；设备筛选是下拉；键盘 ↑↓ Enter ←→。断言查结构和数据，不查文案。"""
import copy
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_gateway_sidebar import DEVS2, need_node, run_gateway, sess  # noqa: E402
from gateway import portal  # noqa: E402

# DEVS2 + 一个多 bot 工作区（默认 bot 等你回、带原因；另一个 bot 空闲、有「上次：…」说明）
DEVS = copy.deepcopy(DEVS2)
DEVS[1]['projects'].append({
    'id': 'shop', 'title': '商城', 'state': 'answer', 'pending': 1, 'detail': '', 'detail_since': None, 'archived': 0,
    'sessions': [sess('2-s', 2, '下单页', 'busy', '正在写', since=1), sess('4-s', 4, '退款', 'blocked', '阻塞：等你给账号')],
    'bots': [{'id': 'main', 'name': '商城主力', 'is_default': True, 'channel': 'shop', 'state': 'answer', 'pending': 1,
              'detail': '等用户回复 选哪个支付渠道', 'ctx': 40},
             {'id': 'qa', 'name': '测试员', 'is_default': False, 'channel': 'shop@qa', 'state': 'idle', 'pending': 0,
              'detail': '上次：回归跑完了'}]})
DEVS[1]['projects'][-1]['sessions'][0]['bot'] = 'main'
DEVS[1]['projects'][-1]['sessions'][0]['ctx'] = 55
DEVS[1]['projects'][-1]['sessions'][1]['bot'] = 'main'
DEVS[1]['projects'][-1]['sessions'][1]['ctx'] = 33


def render(pinned=(), devf=None, hidden=None, hid_open=False, opened=(), devs=None, extra=''):
    return run_gateway(f"""
DEVS = {json.dumps(devs or DEVS, ensure_ascii=False)}; ME = {{username: 'a', role: 'admin'}};
DEVF = {json.dumps(devf)}; HIDDEN = cleanHidden({json.dumps(hidden or {})}); HID_OPEN = {json.dumps(hid_open)};
PINNED = cleanPinned({json.dumps(list(pinned), ensure_ascii=False)});
for (const k of {json.dumps(list(opened))}) OPEN_PJ.add(k);
{extra}
console.log(JSON.stringify({{html: listHtml(), dev: devBoardHtml()}}));""")


def row(html, dev, ch):
    """某个 bot / 主脑 / worker 行（到下一行之前）。"""
    m = re.search(r'<div class="(?:bot-head|row main-row|row seq-row)[^"]*"[^>]*? data-dev="%s" data-ch="%s"' % (re.escape(dev), re.escape(ch)), html)
    assert m, (dev, ch)
    rest = html[m.start():]
    end = min([i for i in (rest.find(x, 30) for x in ('class="row seq-row', '<details', 'class="bot-card', 'class="mashu-box',
                                                     'class="sec-h', 'class="dev-grp')) if i > 0] or [len(rest)])
    return rest[:end]


class LightRowsTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def test_bot_row_lines(self):
        html = render(opened=['home|shop'])['html']
        idle = row(html, 'studio', 'idlep')                     # 单 bot、没 worker、没占比：只有一行
        self.assertNotIn('bh-sub', idle)
        self.assertNotIn('bh-detail', idle)
        main = row(html, 'home', 'shop')                         # 等你回：第 2 行 + 原因行，原因的原文在悬停提示里
        self.assertIn('class="bh-sub"', main)
        self.assertIn('class="bd"', main)                        # 多 bot 工作区：名字和工作区不同，第二行写工作区
        self.assertRegex(main, r'class="bh-detail (em|bad)"')
        qa = row(html, 'home', 'shop@qa')                         # 空闲：「上次：…」不占行，只在 title 里
        self.assertNotIn('bh-detail', qa)
        self.assertIn('回归跑完了', re.search(r'title="([^"]*)"', qa).group(1))
        self.assertEqual(len(re.findall(r'class="bh-(?:top|sub|detail)\b', main)), 3)   # 最多 3 行
        # worker：占比只在执行中显示；原因行只在阻塞 / 待回复时出现
        busy, blocked = row(html, 'home', 'shop/2-s'), row(html, 'home', 'shop/4-s')
        self.assertIn('class="ctx', busy)
        self.assertNotIn('st-detail', busy)
        self.assertNotIn('class="ctx', blocked)
        self.assertIn('st-detail bad', blocked)

    def test_device_name_only_where_needed(self):
        pins = [{'dev': 'home', 'ch': 'shop'}, {'dev': 'studio', 'ch': 'relayp'}]
        html = render(pins)['html']
        pin_sec, bots = html[html.index('data-pin-sec'):html.index('Bots<b>')], html[html.index('Bots<b>'):]
        self.assertEqual(pin_sec.count('class="dev-tag"'), 2)            # 「全部设备」+ 置顶跨了设备：每行都写
        self.assertNotIn('dev-tag', bots)                                 # Bots 段按设备分组，行里不重复写
        html = render(pins, devf='home')['html']                          # 选了一台设备：只给别的设备的行写
        pin_sec = html[html.index('data-pin-sec'):html.index('Bots<b>')]
        self.assertNotIn('dev-tag', row(pin_sec, 'home', 'shop'))
        self.assertIn('dev-tag', row(pin_sec, 'studio', 'relayp'))
        same = render([{'dev': 'home', 'ch': 'shop'}, {'dev': 'home', 'ch': 'game'}])['html']   # 置顶都在一台设备上：不写
        self.assertNotIn('dev-tag', same)

    def test_more_menu_actions_per_row_kind(self):
        acts = lambda h: re.findall(r'data-bmore="([^"]+)" data-bdev="([^"]+)" data-bch2="([^"]+)"', h)
        html = render([{'dev': 'home', 'ch': 'shop'}, {'dev': 'old', 'ch': 'x'}, {'dev': 'gone', 'ch': 'y'}],
                      hidden={'studio': ['idlep']}, hid_open=True)['html']
        got = {(d, c): a for a, d, c in acts(html)}
        self.assertEqual(got[('home', 'shop')], 'unpin newtab')          # 置顶行
        self.assertEqual(got[('old', 'x')], 'unpin')                     # 离线的置顶行
        self.assertEqual(got[('gone', 'y')], 'remove')                   # 已失效
        self.assertEqual(got[('studio', 'mashu')], 'pin hide newtab')    # Bots 行
        self.assertEqual(got[('studio', 'idlep')], 'pin show newtab')    # 「已隐藏」栏
        self.assertEqual(got[('laptop', 'assistant')], 'pin hide newtab')   # 其他设备的主脑
        self.assertNotIn(('studio', 'assistant'), got)                   # 麻薯卡没有 ⋯
        for old in ('data-bpin', 'data-bhide', 'bot-hide'):              # 行内不再有会压字的按钮
            self.assertNotIn(old, html)
        self.assertEqual(html.count('class="bot-more'), len(acts(html)))
        self.assertTrue(all(re.search(r'<button type="button" class="bot-more[^>]*aria-haspopup="menu"', m)
                            for m in re.findall(r'<button type="button" class="bot-more[^>]*>', html)))
        # 菜单项按动作路由：置顶类走 togglePin，隐藏类走 toggleHidden
        out = run_gateway(f"""
DEVS = {json.dumps(DEVS, ensure_ascii=False)}; ME = {{username: 'a', role: 'admin'}};
const calls = []; togglePin = (d, c) => calls.push(['pin', d, c]); toggleHidden = (d, c) => calls.push(['hide', d, c]); openNewTab = (d, c) => calls.push(['tab', d, c]);
closeMore = () => {{}};
for (const a of ['pin', 'unpin', 'remove', 'hide', 'show', 'newtab']) doAct(a, 'home', 'shop');
const menu = moreMenuHtml(['unpin', 'newtab', 'bogus'], 'home', 'shop');
console.log(JSON.stringify({{calls, acts: [...menu.matchAll(/data-bact="([^"]+)"/g)].map(m => m[1])}}));""")
        self.assertEqual([c[0] for c in out['calls']], ['pin', 'pin', 'pin', 'hide', 'hide', 'tab'])
        self.assertEqual(out['acts'], ['unpin', 'newtab'])

    def test_more_button_in_flow(self):
        """bug：悬停按钮绝对定位浮在第一行右上角，压住设备名和状态。⋯ 必须是行内占位的 flex 子项。"""
        rule = re.search(r'\.bot-more\{([^}]*)\}', portal.APP_STYLE).group(1)
        self.assertNotIn('position', rule)
        self.assertIn('flex:none', rule)
        self.assertNotRegex(portal.APP_STYLE, r'\.bot-head \.bot-acts\{position:absolute')

    def test_mashu_card_second_line_only_when_needed(self):
        top = lambda h: h[:h.index('Bots<b>')]
        self.assertNotIn('st-line', top(render()['html']))                 # 空闲：一行
        devs = copy.deepcopy(DEVS)
        devs[0]['assistant'] = {'state': 'answer', 'pending': 2, 'detail': '等用户回复 选方案', 'detail_since': None}
        self.assertIn('st-line', top(render(devs=devs)['html']))          # 有待处理：第二行写原因
        self.assertIn('st-line', top(render(extra="MASHU = 'old';")['html']))   # 离线：第二行写离线说明

    def test_device_dropdown(self):
        out = render()
        opts = re.findall(r'<option value="([^"]*)"([^>]*)>', out['dev'])
        self.assertEqual([v for v, _ in opts], ['', 'studio', 'home', 'old', 'laptop'])
        self.assertIn('selected', opts[0][1])
        self.assertIn('○', out['dev'][out['dev'].index('value="old"'):].split('</option>')[0])   # 离线设备空心点
        picked = dict(re.findall(r'<option value="([^"]*)"([^>]*)>', render(devf='laptop')['dev']))
        self.assertEqual([v for v, a in picked.items() if 'selected' in a], ['laptop'])
        self.assertEqual(render(devs=DEVS[:1])['dev'], '')                 # 只有一台设备：不出下拉
        self.assertNotRegex(portal.APP_PAGE, r'id="(fsel|devboard)"')
        self.assertRegex(portal.APP_PAGE, r'<select id="dsel"[^>]*>')
        self.assertRegex(portal.APP_PAGE, r'id="botmenu" role="menu"')


class KeyboardNavTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def test_kbd_action(self):
        rows = [{'id': 'm', 'pj': '', 'open': False, 'parent': ''},
                {'id': 'a', 'pj': 'A', 'open': True, 'parent': ''},
                {'id': 'a1', 'pj': '', 'open': False, 'parent': 'A'},
                {'id': 'a2', 'pj': '', 'open': False, 'parent': 'A'},
                {'id': 'b', 'pj': 'B', 'open': False, 'parent': ''}]
        cases = [(None, 'ArrowDown'), (None, 'ArrowUp'), ('m', 'ArrowUp'), ('b', 'ArrowDown'), ('a', 'ArrowDown'),
                 ('a', 'Enter'), ('a', 'ArrowRight'), ('a', 'ArrowLeft'), ('b', 'ArrowRight'), ('b', 'ArrowLeft'),
                 ('a2', 'ArrowLeft'), ('m', 'ArrowRight'), ('m', 'ArrowLeft'), (None, 'Enter'), ('a', 'x')]
        out = run_gateway(f"""const rows = {json.dumps(rows)};
console.log(JSON.stringify({json.dumps(cases)}.map(([c, k]) => kbdAction(rows, c, k))));""")
        self.assertEqual(out, [{'go': 'm'}, {'go': 'b'}, {'go': 'm'}, {'go': 'b'}, {'go': 'a1'},
                               {'open': 'a'}, {'go': 'a1'}, {'collapse': 'A'}, {'expand': 'B'}, None,
                               {'go': 'a'}, None, None, None, None])
        self.assertIsNone(run_gateway("console.log(JSON.stringify(kbdAction([], null, 'ArrowDown')));"))


if __name__ == '__main__':
    unittest.main()
