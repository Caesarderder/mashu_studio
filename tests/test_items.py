"""事项账本、类型定义、接口约定 v1、审批卡同步。"""
import json
import sqlite3
import threading
import unittest
from pathlib import Path
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from items_base import ItemsCase, api, service, store, studio, sync, types

import server  # noqa: E402

WEATHER_TYPE = '''// 测试里临时加的类型：只加这个文件
{
  "type": "test.weather",
  "label": "天气记录",
  "fields": {
    "city": { "type": "string", "title": "城市" },
    "days": { "type": "array", "title": "记录", "items": { "type": "object", "properties": { "text": { "type": "string" }, "done": { "type": "boolean" } } } },
  },
  "required": ["city"],
  "blocks": [ { "kind": "facts", "fields": ["city"] }, { "kind": "checklist", "field": "days" } ],
  "progress": "days",
  "methods": { "add_day": { "label": "加一天", "handler": "append", "field": "days" },
               "tick": { "label": "打勾", "handler": "check", "field": "days" },
               "rename": { "label": "改城市", "handler": "set", "field": "city", "audience": "owner" } },
  "prompts": { "work": "记天气" },
}
'''


class LedgerRulesTest(ItemsCase):
    def test_waiting_needs_reason_and_wake(self):
        it = self.item()
        with self.assertRaises(store.ItemError):
            store.wait(self.conn, it['id'], '', dict(type='external', note='x'), actor='owner')
        with self.assertRaises(store.ItemError):
            store.wait(self.conn, it['id'], '审核结果', {}, actor='owner')
        with self.assertRaises(store.ItemError):
            store.wait(self.conn, it['id'], '审核结果', dict(type='external', note=''), actor='owner')
        out = store.wait(self.conn, it['id'], '审核结果', dict(type='time', at='2026-12-30T09:00'), actor='owner')
        self.assertEqual(out['status'], 'waiting')
        self.assertEqual(out['wake']['type'], 'time')
        back = store.update(self.conn, it['id'], actor='owner', status='working')
        self.assertEqual((back['status'], back['wake'], back['waiting_for']), ('working', None, None))

    def test_needs_you_only_from_question_or_deliverable(self):
        it = self.item()
        with self.assertRaises(store.ItemError):
            store.update(self.conn, it['id'], actor='owner', status='needs_you')
        with self.assertRaises(store.ItemError):
            store.deliver(self.conn, it['id'], '  ', actor='mashu')
        asked = store.ask(self.conn, it['id'], '走 A 还是 B？', actor='mashu', options=['A', 'B'], recommended='B')
        self.assertEqual(asked['status'], 'needs_you')
        with self.assertRaises(store.ItemError):
            store.wait(self.conn, it['id'], '别的', dict(type='external', note='x'), actor='mashu')
        answered = store.close_ask(self.conn, store.open_asks(self.conn, it['id'])[0]['id'], answer='A', actor='owner')
        self.assertEqual(answered['status'], 'planned')
        with self.assertRaises(store.ItemError):       # 同一个问题不能答两次
            store.close_ask(self.conn, 1, answer='B', actor='owner')

    def test_options_require_recommendation(self):
        it = self.item()
        with self.assertRaises(store.ItemError):
            store.ask(self.conn, it['id'], '选哪个？', actor='mashu', options=['A', 'B'])

    def test_headline_limit_is_enforced(self):
        with self.assertRaises(store.ItemError):
            self.item(headline='字' * 41)
        it = self.item(headline='字' * 40)
        with self.assertRaises(store.ItemError):
            store.update(self.conn, it['id'], actor='owner', headline='字' * 41)
        code, out = self.cli('item', 'update', str(it['num']), '--headline', '字' * 41)
        self.assertEqual(code, studio.EXIT_USAGE, out)

    def test_events_are_append_only(self):
        self.item()
        for sql in ('UPDATE item_events SET actor="x"', 'DELETE FROM item_events'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(sql)
            self.conn.rollback()

    def test_version_conflict_and_idempotency(self):
        it = self.item(key='new-1')
        self.assertEqual(self.item(key='new-1')['id'], it['id'])          # 重复提交只建一个
        with self.assertRaises(store.ItemError) as cm:
            self.item(title='另一件', key='new-1')
        self.assertEqual(cm.exception.code, 'idempotency_conflict')
        store.update(self.conn, it['id'], actor='owner', headline='一', version=1, key='u1')
        with self.assertRaises(store.ItemError) as cm:
            store.update(self.conn, it['id'], actor='owner', headline='二', version=1, key='u2')
        self.assertEqual(cm.exception.code, 'version_conflict')
        replay = store.update(self.conn, it['id'], actor='owner', headline='一', version=1, key='u1')
        self.assertEqual(replay['version'], 2)
        self.assertEqual(len(store.events(self.conn, it['id'], limit=20)[0]), 2)

    def test_concurrent_writes_one_wins(self):
        it = self.item()
        results = []

        def write(text):
            conn = studio.db()
            try:
                store.update(conn, it['id'], actor='owner', headline=text, version=1)
                results.append('ok')
            except store.ItemError as exc:
                results.append(exc.code)
            finally:
                conn.close()

        threads = [threading.Thread(target=write, args=(f't{i}',)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), ['ok'] + ['version_conflict'] * 3)

    def test_asset_rules(self):
        it = self.item()
        secret = self.base / 'studio.json'
        secret.write_text('{}')
        with self.assertRaises(store.ItemError):
            store.add_asset(self.conn, it['id'], path=secret)
        with self.assertRaises(store.ItemError):
            store.add_asset(self.conn, it['id'], url='javascript:alert(1)')
        with self.assertRaises(store.ItemError):
            store.add_asset(self.conn, it['id'], url='https://u:p@example.com/')


class TypeTest(ItemsCase):
    def test_new_type_is_just_a_file(self):
        with self.assertRaises(types.TypeError_):
            self.item(type_id='test.weather', fields=dict(city='上海'))
        folder = studio.HOME / 'item-types'
        folder.mkdir()
        (folder / 'test.weather.jsonc').write_text(WEATHER_TYPE, encoding='utf-8')
        code, out = self.cli('item', 'types')
        self.assertIn('test.weather', out)
        code, out = self.cli('item', 'add', '--type', 'test.weather', '--title', '看天气', '--field', 'city=上海')
        self.assertEqual(code, 0, out)
        it = store.get(self.conn, 1)
        code, out = self.cli('item', 'call', '1', 'add_day', '--input', '{"item": {"text": "周一晴"}}')
        self.assertEqual(code, 0, out)
        store.call(self.conn, it['id'], 'tick', dict(index=0), actor='mashu')
        with self.assertRaises(types.TypeError_):
            store.call(self.conn, it['id'], 'rename', dict(value='北京'), actor='mashu')      # 机主专用
        store.call(self.conn, it['id'], 'rename', dict(value='北京'), actor='owner')
        d = api.detail(self.conn, it['id'])
        self.assertEqual(d['type_label'], '天气记录')
        self.assertEqual([b['kind'] for b in d['blocks']], ['facts', 'checklist'])
        self.assertEqual(d['progress'], dict(done=1, total=1, label='记录'))
        self.assertEqual(d['fields']['city'], '北京')
        self.assertEqual(self.cli('item', 'type-check')[0], 0)

    def test_type_check_reports_broken_definition(self):
        folder = studio.HOME / 'item-types'
        folder.mkdir()
        (folder / 'bad.jsonc').write_text('{"type": "bad", "label": "坏的", "fields": {}, "blocks": [{"kind": "text", "field": "x"}]}')
        code, out = self.cli('item', 'type-check')
        self.assertNotEqual(code, 0)
        self.assertIn('没定义的字段', out)
        self.assertNotIn('bad', types.load()[0])

    def test_fields_are_validated(self):
        with self.assertRaises(types.TypeError_):
            self.item(type_id='game.feature', fields=dict(category='不存在的类别'))
        with self.assertRaises(types.TypeError_):
            self.item(type_id='game.feature', fields=dict(nope=1))

    def test_builtin_types(self):
        good, bad = types.load()
        self.assertEqual(bad, [])
        for t in ('task', 'builda.ticket', 'game.feature', 'acceptance', 'routine'):
            self.assertIn(t, good)


class HomeLimitTest(ItemsCase):
    def test_home_caps_and_one_question_at_a_time(self):
        for i in range(9):
            it = self.item(title=f'事{i}')
            store.ask(self.conn, it['id'], '第一个问题？', actor='mashu')
            store.ask(self.conn, it['id'], '第二个问题？', actor='mashu')
            store.focus(self.conn, it['id'], True, actor='owner')
        home = api.home(self.conn)
        self.assertEqual((len(home['needs_you']), home['needs_you_more']), (5, 4))
        self.assertEqual((len(home['focus']['items']), home['focus']['more']), (7, 2))
        card = home['needs_you'][0]
        self.assertEqual(card['ask']['question'], '第一个问题？')
        self.assertEqual(card['ask']['merged'], 2)
        self.assertLessEqual(len(card['headline']), 40)
        self.assertEqual(home['manager']['name'], '麻薯')

    def test_bot_cannot_set_focus(self):
        it = self.item()
        with self.assertRaises(store.ItemError):
            store.focus(self.conn, it['id'], True, actor='some-bot')

    def test_cli_output_is_short_by_default(self):
        it = self.item(title='短输出', headline='一句话', fields=dict(detail='很长的细节' * 50))
        code, out = self.cli('item', 'show', str(it['num']))
        self.assertEqual(code, 0, out)
        self.assertNotIn('很长的细节', out)
        code, out = self.cli('item', 'show', str(it['num']), '--full')
        self.assertIn('很长的细节', out)


class GlobalConfigTest(ItemsCase):
    def test_only_an_official_install_may_write_global_config(self):
        self.assertFalse(studio.is_official_install())                  # 数据目录指到了别处
        real = Path.home() / '.gemini' / 'config' / 'hooks.json'
        before = real.read_bytes() if real.exists() else None
        with mock.patch.object(studio, 'AGY_HOOKS', real):
            self.assertIsNone(studio.agy_hooks())
        self.assertEqual(real.read_bytes() if real.exists() else None, before)
        studio.HOME = studio.CONTENT / 'state'
        self.assertEqual(studio.is_official_install(), not (studio.CONTENT / '.git').is_file())
        studio.HOME = self.base / 'state'


class CardSyncTest(ItemsCase):
    def card(self, **kw):
        kw.setdefault('holder', 'executive')
        kind = kw.pop('kind', 'ask')
        text = kw.pop('text', '要不要今晚发？')
        key = kw.pop('key', None)
        return studio.create_report(self.conn, kind, None, 'demo', key, text, **kw)

    def items_of(self):
        sync.reconcile(self.conn)
        return store.items(self.conn, include_closed=True)

    def test_card_shows_as_one_todo_and_answering_old_page_closes_it(self):
        r = self.card(options=['发', '不发'])
        [it] = self.items_of()
        self.assertEqual(it['status'], 'needs_you')
        self.assertEqual([o['label'] for o in api.home(self.conn)['needs_you'][0]['ask']['options']], ['发', '不发'])
        self.assertEqual(len(self.items_of()), 1)                       # 重复同步不重复建
        studio.answer_report(self.conn, r['id'], None, '发')
        [it] = self.items_of()
        self.assertEqual(it['status'], 'done')
        self.assertEqual(store.open_asks(self.conn, it['id']), [])

    def test_answering_on_item_answers_the_card(self):
        r = self.card(options=['发', '不发'])
        [it] = self.items_of()
        out = service.action(self.conn, it['id'], dict(action='answer', version=it['version'], key='a1', option='不发'))
        self.assertEqual(out['item']['status'], 'done')
        r = studio.report(self.conn, r['id'])
        self.assertEqual((r['status'], r['answer']), ('answered', '不发'))
        again = service.action(self.conn, it['id'], dict(action='answer', version=it['version'], key='a1', option='不发'))
        self.assertEqual(again['item']['status'], 'done')               # 重复提交不报错、不重复批

    def test_cards_of_one_project_merge_and_queue(self):
        self.card(text='问题甲？')
        self.card(text='问题乙？')
        [it] = self.items_of()
        self.assertEqual(len(store.open_asks(self.conn, it['id'])), 2)

    def test_multi_question_card_is_asked_one_by_one(self):
        qs = studio.check_questions([dict(question='平台？', options=['手机', '网页']), dict(question='语言？', options=['中', '英'])])
        r = self.card(text='两个问题', meta=dict(questions=qs))
        [it] = self.items_of()
        first = api.detail(self.conn, it['id'])
        self.assertEqual(first['ask']['question'], '平台？')
        second = service.action(self.conn, it['id'], dict(action='answer', version=first['version'], key='q1', choice='手机'))['item']
        self.assertEqual(second['ask']['question'], '语言？')
        self.assertEqual(studio.report(self.conn, r['id'])['status'], 'open')
        done = service.action(self.conn, it['id'], dict(action='answer', version=second['version'], key='q2', choice='中'))
        self.assertEqual(done['item']['status'], 'done')
        answer = studio.report(self.conn, r['id'])['answer']
        self.assertIn('手机', answer)
        self.assertIn('中', answer)

    def test_card_attaches_to_linked_feature_item(self):
        f, key, _ = studio.pitch(self.conn, 'demo', 'login', '登录', title='登录改版')
        code, out = self.cli('item', 'add', '--title', '登录改版事项', '--feature', f'demo/{key}')
        self.assertEqual(code, 0, out)
        r = self.card(key=key, options=['继续', '停'])
        items = [i for i in self.items_of() if i['title'] == '登录改版事项']
        self.assertEqual(len(items), 1)
        self.assertIn(r['id'], [a['report_id'] for a in store.open_asks(self.conn, items[0]['id'])])
        studio.answer_report(self.conn, r['id'], None, '继续')
        sync.reconcile(self.conn)
        self.assertNotIn(store.get(self.conn, items[0]['id'])['status'], ('done', 'needs_you'))

    def test_notices_do_not_become_todos(self):
        self.card(kind='tell', text='做完了')
        self.assertEqual(self.items_of(), [])


class HttpTest(ItemsCase):
    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        old = server.Handler.token, server.Handler.port
        server.Handler.token, server.Handler.port = 'test-token', self.httpd.server_address[1]
        t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close(), t.join(),
                                 setattr(server.Handler, 'token', old[0]), setattr(server.Handler, 'port', old[1])))

    def call(self, path, body=None, token='test-token'):
        req = urllib.request.Request(f'http://127.0.0.1:{self.httpd.server_address[1]}{path}',
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'X-Mashu-Token': token})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, res.read(), res.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def get(self, path, **kw):
        code, body, _ = self.call(path, **kw)
        return code, json.loads(body) if body.startswith(b'{') else body

    def test_contract(self):
        self.assertEqual(self.call('/api/home', token='wrong')[0], 403)
        it = self.item(title='验收一下', bot_id='', status='working')
        shot = self.base / 'shot.png'
        shot.write_bytes(b'\x89PNG fake')
        page = self.base / 'page.html'
        page.write_text('<script>alert(1)</script>')
        store.deliver(self.conn, it['id'], '做好了', actor='mashu', files=[shot, page])
        code, home = self.get('/api/home')
        self.assertEqual(code, 200)
        self.assertLessEqual({'manager', 'needs_you', 'needs_you_more', 'tasks', 'done_today', 'parked', 'proposals', 'total',
                              'workers', 'groups', 'focus', 'running'}, set(home))
        self.assertIn('text', home['manager']['brief'])
        card = home['needs_you'][0]
        self.assertLessEqual({'id', 'num', 'title', 'type', 'type_label', 'group', 'status', 'headline', 'bot', 'updated_at',
                              'unseen', 'ask', 'cover', 'version', 'mark', 'workers_running', 'media_count'}, set(card))
        self.assertEqual(set(card['cover']), {'src', 'alt', 'w', 'h'})
        self.assertEqual(card['ask']['kind'], 'accept')
        self.assertTrue(card['unseen'])
        code, detail = self.get(f'/api/items/{it["id"]}')
        self.assertEqual(code, 200)
        self.assertLessEqual({'version', 'done_means', 'fields', 'blocks', 'assets', 'workers', 'events', 'events_cursor'},
                             set(detail))
        self.assertFalse(self.get('/api/home')[1]['needs_you'][0]['unseen'])
        _, body, headers = self.call(card['cover']['src'])
        self.assertEqual((body, headers['Content-Type']), (b'\x89PNG fake', 'image/png'))
        html = next(a for a in detail['assets'] if a['name'] == 'page.html')
        self.assertNotIn('text/html', self.call(html['url'])[2]['Content-Type'])
        code, listing = self.get('/api/items?status=needs_you')
        self.assertEqual([i['id'] for i in listing['items']], [it['id']])
        self.assertEqual(listing['facets']['status'], {'needs_you': 1})
        self.assertIsNone(listing['next_cursor'])
        self.assertEqual(self.get('/api/items/it_nope')[0], 404)

        body = dict(action='accept', version=detail['version'] - 1, key='h1')
        code, err = self.get(f'/api/items/{it["id"]}/action', body=body)
        self.assertEqual((code, err['code'], err['version']), (409, 'version_conflict', detail['version']))
        self.assertEqual(err['item']['version'], detail['version'])              # 409 带最新内容
        with mock.patch.object(server.Handler, 'peer_pid', lambda self: 4242), \
                mock.patch.object(studio, 'agent_depth', lambda pid=None: 1):
            self.assertEqual(self.get(f'/api/items/{it["id"]}/action', body=dict(body, version=detail['version']))[0], 403)
        body['version'] = detail['version']
        code, done = self.get(f'/api/items/{it["id"]}/action', body=body)
        self.assertEqual((code, done['ok'], done['item']['status']), (200, True, 'done'))
        code, again = self.get(f'/api/items/{it["id"]}/action', body=body)
        self.assertEqual((code, again['item']['version'], again['duplicate']), (200, done['item']['version'], True))



if __name__ == '__main__':
    unittest.main()
