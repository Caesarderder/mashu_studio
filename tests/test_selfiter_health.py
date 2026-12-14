"""Regression examples for recurrence exposure and result-backed docs validation."""
from pathlib import Path
import json
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest

from test_studio import studio
import selfiter


DAY = 86400


class HealthEffectsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript(studio.SCHEMA + studio.EVENTS_SCHEMA)
        self.change = 100 * DAY
        self.before, self.after = self.change - DAY, self.change + DAY
        self.now = self.change + 2 * DAY
        self.event('session-end', self.change - 3 * DAY, reason='cut', stop_reason='manual_stop')
        self.sessions(self.change - 3 * DAY, 1)

    def event(self, name, at, project='sandbox', **detail):
        self.db.execute('INSERT INTO events(kind,ts,film_id,detail) VALUES(?,?,?,?)',
                        (name, at, project, json.dumps(detail)))

    def sessions(self, at, count, project='sandbox'):
        self.db.executemany('INSERT INTO cameras(started_at,film_id) VALUES(?,?)',
                            [(at, project)] * count)

    def faults(self, at, count):
        for _ in range(count):
            self.event('session-end', at, reason='exited', stop_reason='lost', exit_code=137)

    def effect(self):
        return selfiter.evaluate_signal(self.db, selfiter.parse_signal('event:session-end | 下降'),
                                        self.change, self.now, before_days=2, project='sandbox')

    def test_same_rate_at_double_volume_then_real_recurrence(self):
        self.sessions(self.before, 10)
        self.sessions(self.after, 20)
        self.sessions(self.after, 100, project='other')
        self.faults(self.before, 3)
        self.faults(self.after, 6)
        self.event('session-end', self.after, project='other', stop_reason='lost')
        self.event('session-end', self.after, reason='exited', stop_reason='lost', exit_code=0)
        result = self.effect()
        self.assertEqual((result['verdict'], result['before'], result['after']), ('持平', 3, 6))
        self.assertEqual((result['exposure_before'], result['exposure_after']), (10, 20))
        self.assertEqual((result['exposure_rate_before'], result['exposure_rate_after']), (30, 30))
        self.faults(self.after, 3)
        self.assertEqual(self.effect()['verdict'], '复发')

    def test_zero_traffic_is_insufficient_but_active_window_with_zero_faults_improved(self):
        self.sessions(self.before, 10)
        self.faults(self.before, 3)
        self.assertEqual(self.effect()['verdict'], '看不出')
        self.sessions(self.after, 10)
        result = self.effect()
        self.assertEqual(result['verdict'], '生效')
        self.assertEqual(result['exposure_rate_after'], 0)
        self.db.execute('DELETE FROM events WHERE ts<?', (self.change - 2 * DAY,))
        self.assertEqual(self.effect()['verdict'], '看不出')

    def test_release_gate_protection_is_separate_from_health_failure(self):
        self.event('release-fail', self.change - 3 * DAY, project=None, code='check_failed')
        before, after = self.before, self.after
        for at in (self.change - 3 * DAY, before, before + 1, before + 2, after, after + 1, after + 2):
            self.db.execute('INSERT INTO audit(ts,action) VALUES(?,"release")', (selfiter.iso(at),))
        for _ in range(3):
            self.event('release-fail', before, project=None, code='health_failed', source='release-health')
            self.event('release-fail', after, project=None, code='check_failed', source='release')
        effect = selfiter.evaluate_signal(self.db, selfiter.parse_signal('event:release-fail | 下降'),
                                          self.change, self.now, before_days=2)
        self.assertEqual(effect['verdict'], '看不出')
        self.assertEqual(effect['category_counts'], {'protection': 3, 'fault': 3})
        self.assertEqual((effect['exposure_rate_before'], effect['exposure_rate_after']), (1, 0))
        self.assertTrue(effect['suggestion'])


class DocsEvidenceTests(unittest.TestCase):
    def test_result_backed_claude_validation_with_real_validator_output(self):
        script = Path(studio.CODE) / 'skills/caesar-docs/scripts/caesar_docs.py'
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'docs').mkdir()
            tr = root / 't.jsonl'
            # Capture stdout produced by the bundled validator. Do not depend on the working map.
            check = subprocess.run(['python3', str(script), 'validate'], cwd=studio.CODE, capture_output=True, text=True, check=True)
            entries = []
            for call_id, command, output, failed in (
                    ('real', 'npm run verify', check.stdout, False),
                    ('no-proof', 'npm run verify', 'all unit tests passed', False),
                    ('skipped', 'bash .mashu/check.sh', 'docs validation skipped', False),
                    ('bad', 'python3 scripts/caesar_docs.py validate', 'ERROR knowledge-map validation failed:', True),
                    ('echo', 'echo "python3 scripts/caesar_docs.py validate"', check.stdout, False),
                    ('pending', 'npm run verify', None, False)):
                entries.append(dict(type='assistant', message=dict(content=[
                    dict(type='tool_use', id=call_id, name='Bash', input=dict(command=command))])))
                if output is not None:
                    entries.append(dict(type='user', message=dict(content=[
                        dict(type='tool_result', tool_use_id=call_id, content=output, is_error=failed)])))
            tr.write_text('\n'.join(json.dumps(e) for e in entries))
            self.assertEqual(selfiter.claude_docs_usage(tr, root)['validation'],
                             {'passed': 1, 'failed': 1, 'skipped': 1, 'unknown': 2})

    def test_codex_requires_matching_exit_status_and_validation_output(self):
        with TemporaryDirectory() as tmp:
            tr = Path(tmp) / 'rollout.jsonl'
            done = 'knowledge map valid: 3 managed nodes; 0 legacy documents (content not validated)'
            trace = []
            for call, output in (('real', {'metadata': {'exit_code': 0}, 'output': done}),
                                 ('no_status', {'output': done})):
                trace.extend([
                    dict(type='function_call', name='exec_command', call_id=call,
                         arguments=json.dumps({'cmd': 'bash .mashu/check.sh'})),
                    dict(type='function_call_output', call_id=call, output=json.dumps(output))])
            tr.write_text('\n'.join(json.dumps(dict(type='response_item', payload=e)) for e in trace))
            result = selfiter.codex_docs_usage(tr, Path(tmp))
            self.assertEqual(result['validation'], {'passed': 1, 'unknown': 1})
