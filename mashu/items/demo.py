"""演示数据：给网页那条线接接口用。覆盖全部状态、五种类型、各种区块，数量超过首页上限（能看到「还有 N 件」）。

只往空的数据目录里写（已经有非演示的 Task 就拒绝），重复执行不会重复。
"""
import struct
import zlib
from pathlib import Path

from . import bots, db as dbm, host, proposals, store


def _png(path, top, bottom, width=320, height=180):
    """不靠任何第三方库画一张渐变图当封面。"""
    raw = bytearray()
    for y in range(height):
        t = y / (height - 1)
        colour = bytes(int(a + (b - a) * t) for a, b in zip(top, bottom))
        raw += b'\x00' + colour * width

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)

    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(bytes(raw))) + chunk(b'IEND', b''))
    return path


def _checks(*pairs):
    return [dict(text=t, done=d) for t, d in pairs]


def generate(conn, *, force=False):
    other = dbm.one(conn, 'SELECT COUNT(*) n FROM items WHERE source IS NOT "demo" AND merge_key IS NOT "proposals"')['n']
    if other and not force:
        store.fail('rule', f'这个数据目录里已经有 {other} 个真实 Task；演示数据请用单独的 MASHU_HOME（或加 --force）')
    bots.manager(conn)
    if not any(g['id'] == 'studio.demo' for g in store.groups()):
        store.add_group('studio.demo', '演示游戏', parent='studio')
    for ws_id, title, group in (('demo-builda', '演示-Builda 工作区', 'builda'), ('demo-game', '演示-游戏工作区', 'studio.demo')):
        if not bots.workspace(conn, ws_id):
            bots.add_workspace(conn, ws_id, title, group=group)
    team = {}
    for bot_id, name, ws, purpose in (('demo-builda', '演示-Builda', 'demo-builda', '跟 Builda 工单，派 worker 开发'),
                                      ('demo-game', '演示-游戏', 'demo-game', '演示游戏的功能与成品'),
                                      ('demo-ops', '演示-市场运营', 'company', '活动、商店页和例行事务')):
        team[bot_id] = bots.get(conn, bot_id) or bots.add(conn, name, ws, purpose=purpose, bot_id=bot_id, source='demo')
    art = Path(host.studio.HOME) / 'items' / 'demo-art'
    art.mkdir(parents=True, exist_ok=True)

    def make(slug, **kw):
        return store.create(conn, actor=kw.pop('actor', store.MANAGER), source='demo', source_key=slug, listed=kw.pop('listed', True),
                            **kw)

    def fresh(item):
        return item['version'] == 1

    a = make('jump', title='二段跳手感', type_id='game.feature', group='studio.demo', bot_id='demo-game', status='working',
             fields=dict(goal='跳起后还能再补一次，落点可控', category='玩法', playtest='https://example.com/demo/jump',
                         checks=_checks(('二段跳高度是首跳的 70%', True), ('落地有缓冲动画', False)),
                         numbers=dict(columns=['参数', '旧', '新'], rows=[['首跳高度', '3.0', '3.2'], ['二段高度', '—', '2.2']]),
                         flow='flowchart LR\n  按下跳 --> 在地面?\n  在地面? -->|是| 首跳\n  在地面? -->|否| 二段跳'))
    if fresh(a):
        store.add_step(conn, a['id'], '做二段跳判定', actor='demo-game', who='worker', state='done')
        store.add_step(conn, a['id'], '调手感和落地动画', actor='demo-game', who='worker', state='doing')
        store.ask(conn, a['id'], '二段跳要不要消耗体力？', actor=store.MANAGER, options=['不消耗', '消耗'], recommended='不消耗',
                  headline='手感做到一半，体力规则要你定')

    b = make('icon', title='新版应用图标', type_id='acceptance', group='studio.demo', bot_id='demo-game', status='working',
             fields=dict(summary='换了配色，缩小后仍能认出角色', where='https://example.com/demo/icon',
                         checks=_checks(('48px 下能认出', False), ('和商店截图风格一致', False))))
    if fresh(b):
        store.deliver(conn, b['id'], '图标三版，推荐第二版', actor='demo-game',
                      files=[_png(art / 'icon.png', (255, 170, 80), (180, 60, 120))],
                      links=['试玩包=https://example.com/demo/icon.apk'])

    c = make('publish', title='发布脚本偶发失败', type_id='builda.ticket', group='builda', bot_id='demo-builda', status='working',
             fields=dict(source='https://example.com/wf/101', solution='拆掉并行上传，失败重试一次', focus='是否今晚发',
                         stage='本地测试', criteria=_checks(('连续 20 次不失败', False))))
    if fresh(c):
        store.ask(conn, c['id'], '连续 3 次没做成，接下来怎么办？', actor='system', kind='problem',
                  options=['换个思路再试', '先放下'], recommended='换个思路再试', headline='worker 连续 3 次没交回结果')

    for slug, title, q, options in (('price', '内购定价', '首充礼包定 6 元还是 12 元？', ['6 元', '12 元']),
                                    ('name', '关卡命名', '第二章叫「潮汐」还是「回声」？', ['潮汐', '回声']),
                                    ('store', '商店页文案', '主标题用哪一版？', ['A 版', 'B 版']),
                                    ('event', '冬至活动排期', '活动从哪天开始？', ['12-24', '12-28'])):
        x = make(slug, title=title, group='company', bot_id='demo-ops', status='working')
        if fresh(x):
            store.ask(conn, x['id'], q, actor=store.MANAGER, options=options, recommended=options[0])

    for n, (slug, title, headline, group, bot_id) in enumerate((
            ('cli', 'CLI 登录提示改版', '已改完一半，正在补测试', 'builda', 'demo-builda'),
            ('perf', '首屏加载提速', '定位到两张大图，在压缩', 'studio.demo', 'demo-game'),
            ('faq', '客服常见问题整理', '已收集 30 条', 'company', 'demo-ops'),
            ('sfx', '金币音效', '等挑中一版', 'studio.demo', 'demo-game'),
            ('docs', '接入文档补示例', '写到第 3 节', 'builda', 'demo-builda'))):
        make(slug, title=title, headline=headline, group=group, bot_id=bot_id, status='working',
             fields=dict(checks=_checks(('摸清现状', True), ('动手改', n % 2 == 0), ('验证', False))))

    w = make('review', title='商店审核回复', group='company', bot_id='demo-ops', status='working')
    if fresh(w):
        store.wait(conn, w['id'], '应用商店审核结果', dict(type='external', note='审核邮件到了由运营 bot 记一笔'), actor='demo-ops')
    make('later', title='成就系统', type_id='game.feature', group='studio.demo', bot_id='demo-game', headline='排在二段跳之后')
    make('weekly', title='周一看数据', type_id='routine', group='company', bot_id='demo-ops', headline='每周一上午',
         fields=dict(note='看留存和付费，异常就提出来', every='week'))
    d = make('done', title='修复存档丢失', group='studio.demo', bot_id='demo-game', status='working')
    if fresh(d):
        store.close(conn, d['id'], 'done', actor=store.OWNER, comment='已验收并上线')
    shelved = make('shelved', title='多语言支持', group='studio.demo', bot_id='demo-game', headline='等首发之后再说')
    if fresh(shelved):
        store.set_held(conn, shelved['id'], True, actor=store.OWNER)
    make('history', title='（记录）旧版登录页下线', group='builda', bot_id='demo-builda', listed=False)

    if not dbm.one(conn, 'SELECT 1 x FROM item_proposals'):
        p = proposals.propose(conn, 'demo-game', '把新手引导重做一版', why='试玩里 3 个人卡在第二步', group='studio.demo')
        proposals.ask_owner(conn, p['id'], actor=store.MANAGER)
        proposals.propose(conn, 'demo-ops', '整理节日活动素材库', why='每次活动都在重找素材', group='company')

    for i in store.items(conn):
        if i['source'] == 'demo' and i['source_key'] in ('jump', 'icon', 'cli', 'perf', 'faq', 'sfx', 'docs', 'review') \
                and not i['focused_at']:
            store.focus(conn, i['id'], True, actor=store.OWNER)
    return dict(items=dbm.one(conn, 'SELECT COUNT(*) n FROM items WHERE source="demo"')['n'], bots=sorted(team))
