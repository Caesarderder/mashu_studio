"""#84 网关侧栏 worker 分层。"""
import json
import re
import unittest
from unittest.mock import patch

from test_gateway_sidebar import gwapp, need_node, run_gateway, sess


class SidebarWorkerSummaryTest(unittest.TestCase):
    def test_activity_whitelist_and_pending_override(self):
        now = 1_800_000_000
        sequences = [
            dict(key='active', status='idle', crew=dict(last_active=now - 90, last_stop=now - 30, pane='secret')),
            dict(key='fallback', status='idle', crew=dict(last_active=now - 60, last_stop=now + 1)),
            dict(key='invalid', status='idle', detail_since=now, crew=dict(last_active=True, last_stop=float('inf'))),
            dict(key='legacy', status='idle', detail_since=now),
            dict(key='waiting', status='wait', crew=dict(last_stop=now - 5)),
            dict(key='pending', status='wait', crew=dict(last_stop=now - 5)),
            dict(key='unknown', status='new_error', detail='错误原因'),
            dict(key='archived', status='archived'),
        ]
        with patch.object(gwapp.time, 'time', return_value=now):
            project = gwapp.summarize_state({
                'films': [{'id': 'p', 'sequences': sequences}],
                'inbox': [{'film_id': 'p', 'seq_key': 'pending', 'gate': 'prod'}],
            })['projects'][0]
        sessions = {s['key']: s for s in project['sessions']}
        self.assertEqual({k: s['last_activity'] for k, s in sessions.items() if 'last_activity' in s},
                         {'active': now - 30, 'fallback': now - 60})
        self.assertEqual((sessions['pending']['state'], sessions['pending']['pending']), ('approve', 1))
        self.assertEqual(sessions['unknown']['state'], 'unknown')
        self.assertEqual(project['archived'], 1)
        self.assertNotIn('archived', sessions)
        self.assertNotIn('secret', json.dumps(project))


class SidebarWorkerGroupsTest(unittest.TestCase):
    def setUp(self):
        need_node(self)

    def test_twenty_rows_collapse_search_selection_and_refresh(self):
        states = ['blocked', 'busy', 'busy'] + ['wait'] * 5 + ['done'] * 12
        sessions = [sess(str(i), i, f'任务 {i}', state) for i, state in enumerate(states, 1)]
        out = run_gateway(f"""
const d = {{name: 'demo', mine: true, status: 'ok'}};
const p = {{id: 'p', title: '示例', state: 'idle', sessions: {json.dumps(sessions)}}};
d.projects = [p]; DEVS = [d]; SEL = null;
const b = projBots(p)[0], snap = () => pinnedHtml(matcher(Q)) + botsHtml(matcher(Q));
const r = {{allCollapsed: snap()}};
OPEN_PJ.add('demo|p'); r.initial = snap();
OPEN_DONE.add('demo|p'); r.expanded = snap();
p.sessions[3].state = 'approve'; r.refresh = snap();
PINNED = [{{dev: 'demo', ch: 'p'}}];
SEL = {{dev: 'demo', ch: 'p/20'}}; r.pinned = snap();
Q = '#8'; r.search = snap();
Q = ''; FILTER = 'need'; r.filter = snap();
console.log(JSON.stringify(r));
""")

        def rows(html):
            return [int(n) for n in re.findall(r'data-dev="demo" data-ch="p/(\d+)"', html)]

        self.assertEqual(rows(out['allCollapsed']), [])
        initial, details = out['initial'].split('<details', 1)
        self.assertEqual(rows(initial), [1, 2, 3])
        self.assertCountEqual(rows(details), range(4, 21))
        self.assertNotRegex(details, r'^[^>]*\bopen\b')
        self.assertIn('20 worker · 2 在跑', initial)
        self.assertIn('class="wk has-run"', initial)
        for state in ('blocked', 'busy'):
            self.assertRegex(initial, rf'class="pill st-{state}"[^>]*><span class="sdot st-{state}"')
        self.assertRegex(out['expanded'], r'<details[^>]*\bopen>')
        refresh, details = out['refresh'].split('<details', 1)
        self.assertEqual(rows(refresh), [4, 1, 2, 3])
        self.assertRegex(refresh, r'class="pill st-approve"[^>]*><span class="sdot st-approve"')
        self.assertRegex(details, r'^[^>]*\bopen>')
        pinned, details = out['pinned'].split('<details', 1)
        self.assertEqual(rows(pinned), [4, 1, 2, 3, 20])
        self.assertNotIn(20, rows(details))
        self.assertIn('seq-row active', pinned)
        self.assertCountEqual(rows(out['search']), [8, 20])
        self.assertCountEqual(rows(out['filter']), [4, 1, 20])
        self.assertNotIn('<details', out['search'] + out['filter'])
        self.assertNotIn('data-dkind="worker"', out['search'] + out['filter'])

    def test_worker_drag_only_reorders_its_own_bot_and_tier(self):
        result = run_gateway(r"""
const handlers = {}, requests = [];
initDrag({addEventListener: (name, fn) => { handlers[name] = fn; }});
api = async (path, body) => { requests.push([path, body]); };
const card = {dataset: {bch: 'p'}, querySelectorAll: () => [a, b, other]};
const otherBot = {dataset: {bch: 'p@qa'}};
globalThis.Element = class {
  constructor(ch, tier, owner = card, dev = 'a') {
    this.dataset = {dkind: 'worker', dev, ch, tier}; this.owner = owner; this.classList = {add() {}};
  }
  closest(sel) { return sel === '.bot-card' ? this.owner : this; }
  getBoundingClientRect() { return {top: 0, height: 30}; }
};
const a = new Element('p/1', 'running'), b = new Element('p/2', 'running');
const other = new Element('p/3', 'other'), remote = new Element('p/4', 'running', otherBot, 'b');
const event = target => ({target, clientY: 26, preventDefault() {}, stopPropagation() {}, dataTransfer: {setData() {}}});
handlers.dragstart(event(a));
handlers.drop(event(other));
handlers.drop(event(remote));
handlers.drop(event(b));
const d = {name: 'a'};
const p = {id: 'p', title: 'demo'};
const rows = () => workerRows(d, p, {channel: 'p'}, 'running', [{key: '1', state: 'busy'}, {key: '2', state: 'busy'}]);
workerSaving.then(() => console.log(JSON.stringify({requests, html: rows()})));
""")
        self.assertEqual(result['requests'], [['/api/my/sidebar-order', {'worker_order': {
            'dev': 'a', 'ch': 'p', 'tier': 'running', 'order': ['p/2', 'p/1'],
        }}]])
        self.assertEqual(re.findall(r'data-ch="([^"]+)"', result['html']), ['p/2', 'p/1'])

    def test_recent_activity_cap_and_isolation_per_bot_and_device(self):
        out = run_gateway("""
const now = 1800000000;
Date.now = () => now * 1000;
const sess = (key, age, bot, state = 'idle') => ({key, bot, state, last_activity: now - age});
const sessions = [
  sess('edge', 1800, 'main'), sess('new', 2, 'main'), sess('cap', 30, 'main'),
  sess('second', 14, 'main'), sess('later', -1, 'main'), sess('old', 1801, 'main'),
  {key: 'legacy', state: 'idle'}, sess('wait', 1, 'main', 'wait'),
  sess('done', 1, 'main', 'done'), sess('future-error', 1, 'main', 'unknown'),
  sess('qa-edge', 1800, 'qa'), sess('qa-old', 1801, 'qa'), sess('queued', 1, 'qa', 'queued'),
];
const project = {id: 'p', title: '样例', sessions, bots: [
  {id: 'main', channel: 'p', name: '主力', is_default: true}, {id: 'qa', channel: 'p@qa', name: '测试'}
]};
DEVS = ['a', 'b'].map(name => ({name, status: 'ok', projects: [project]}));
for (const key of ['a|p', 'a|p@qa', 'b|p', 'b|p@qa']) OPEN_PJ.add(key);
OPEN_DONE.add('a|p'); SEL = {dev: 'b', ch: 'p/old'};
console.log(JSON.stringify(botsHtml(null)));
""")
        cards = re.split(r'<div class="bot-card', out)[1:]
        groups = {}
        for card in cards:
            key = re.search(r'data-dev="([^"]+)" data-bch="([^"]+)"', card).groups()
            visible, other = card.split('<details', 1)
            rows = lambda html: re.findall(r'class="row seq-row[^"]*" data-dev="[^"]+" data-ch="p/([^"]+)"', html)
            groups[key] = (rows(visible), set(rows(other)), bool(re.match(r'[^>]*\bopen>', other)))
        main_other = {'edge', 'later', 'old', 'legacy', 'wait', 'done'}
        self.assertEqual(groups, {
            ('a', 'p'): (['future-error', 'new', 'second', 'cap'], main_other, True),
            ('b', 'p'): (['future-error', 'new', 'second', 'cap', 'old'], main_other - {'old'}, False),
            ('a', 'p@qa'): (['qa-edge'], {'qa-old', 'queued'}, False),
            ('b', 'p@qa'): (['qa-edge'], {'qa-old', 'queued'}, False),
        })
