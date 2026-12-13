import json
import shutil
import subprocess
import unittest

from gateway.app import summarize_state
from gateway.portal import APP_SCRIPT
from mashu.platforms import codex_rate_limits


def sample_state():
    def camera(cli, **status):
        return {'provider': cli, 'alive': True, **status}

    main = camera('claude', busy=True)
    return {
        'assistant': camera('claude', busy=True),
        'films': [{
            'id': 'p',
            'producer': main,
            'bots': [
                {'id': 'main', 'is_default': True, 'producer': main},
                {'id': 'dev', 'producer': camera('codex', bg=1)},
                {'id': 'idle', 'producer': camera('codex')},
            ],
            'sequences': [
                {'key': 'a', 'status': 'followup', 'crew': camera('claude')},
                {'key': 'b', 'status': 'queued', 'crew': camera('codex', state='queued')},
                {'key': 'c', 'status': 'archived', 'crew': camera('codex')},
                {'key': 'd', 'status': 'shooting', 'crew': camera('gemini')},
                {'key': 'e', 'status': 'shooting', 'crew': camera('opencode')},
                {'key': 'f', 'status': 'shooting', 'crew': camera('codex')},
            ],
        }],
        'inbox': [{'film_id': 'p', 'seq_key': 'f', 'bot': 'idle', 'kind': 'confirm'}],
    }


def codex_quota(primary, secondary=None):
    return codex_rate_limits([{'type': 'event_msg', 'payload': {
        'type': 'token_count', 'rate_limits': {'primary': primary, 'secondary': secondary},
    }}])


class FootRotatorTest(unittest.TestCase):
    def test_summary_counts_existing_run_states_by_cli(self):
        state = sample_state()
        self.assertEqual(summarize_state(state)['running_by_cli'], {'claude': 3, 'codex': 2})
        state['films'][0].pop('bots')
        state['inbox'] = []
        self.assertEqual(summarize_state(state)['running_by_cli'], {'claude': 3, 'codex': 2})
        self.assertEqual(summarize_state({})['running_by_cli'], {'claude': 0, 'codex': 0})

    def test_codex_week_only_primary_and_reversed_windows(self):
        week = {'window_minutes': 10080, 'used_percent': 2, 'resets_at': 1796178389}
        short = {'window_minutes': 360, 'used_percent': 12}
        quota = codex_quota(week)
        self.assertIsNone(quota['five_hour'])
        self.assertEqual(quota['seven_day'], {'used_percentage': 2, 'window_minutes': 10080,
                                            'resets_at': 1796178389})
        self.assertEqual(codex_quota(week, short)['five_hour']['used_percentage'], 12)
        self.assertIsNone(codex_quota({'window_minutes': 720, 'used_percent': 99})['five_hour'])
        self.assertEqual(codex_quota({'used_percent': 1})['five_hour']['window_minutes'], 300)

    @unittest.skipUnless(shutil.which('node'), '需要 node 验证轮换条的数据选择')
    def test_foot_frames_and_details_use_selected_device(self):
        summary = summarize_state(sample_state())
        code = APP_SCRIPT[APP_SCRIPT.index('const FOOT_CLIS'):APP_SCRIPT.index('function scheduleFoot(')]
        script = """
const assert = require('node:assert/strict');
const matchMedia = () => ({}), load = (k, d) => d;
const esc = String, ago = String, live = d => d.status === 'ok', devName = d => d.name;
const devF = () => null, mashuDev = () => DEVS[0];
const now = 1796170000;
const q = { at: now, items: [
  { cli: 'claude', label: 'Claude α', h5: { used: 90, resets_at: now + 7200 }, wk: { used: 99, resets_at: now - 5 } },
  { cli: 'claude', label: 'Claude β', wk: { used: 92 } },
  { cli: 'codex', label: 'Codex α', wk: { used: 2 } },
  { cli: 'gemini', label: 'Gemini α', wk: { used: 100 } },
  { cli: 'opencode', label: 'OpenCode α', cost_today: 5 },
] };
const DEVS = [
  { ...SUMMARY, name: 'first', mine: true, status: 'ok', quota: q },
  { ...SUMMARY, name: 'last', mine: true, status: 'offline', quota: q, quota_seen_at: now - 123 },
  { ...SUMMARY, name: 'shared', mine: false, status: 'ok' },
];
let SEL = null;
""" + code + """
const per = ownRunningDevices();
assert.deepEqual(per.map(d => d.name), ['first']);
const frames = footFrames(quotaDev(), per, now);
assert.deepEqual(frames.map(f => [f.cli, f.count, f.tight.label, f.tight.used]),
  [['claude', 3, '周', 92], ['codex', 2, '周', 2]]);
let html = quotaHtml(quotaDev(), per, now);
assert.match(html, /Claude α/);
assert.match(html, /Claude β/);
assert.match(html, /Codex α/);
assert.doesNotMatch(html, /99%|Gemini α|OpenCode α|shared/);
assert.deepEqual([79, 80, 94, 95].map(quotaTone), ['', 'mid', 'mid', 'hi']);
SEL = { dev: 'last' };
assert.equal(quotaDev(), DEVS[1]);
assert.match(quotaHtml(quotaDev(), per, now), /99%/);
assert.equal(footFrames(quotaDev(), per, now)[0].tight.used, 92);
quotaChoice = 'shared';
assert.deepEqual(footFrames(quotaDev(), per, now).map(f => f.tight), [null, null]);
"""
        result = subprocess.run(['node', '-e', 'const SUMMARY = ' + json.dumps(summary) + ';' + script],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
