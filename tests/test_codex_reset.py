import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
import codex_reset
import reset_presence
import reset_ledger
import studio
from gateway.app import summarize_quota


class ResetSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.account = {'account': {'type': 'chatgpt', 'email': 'one@example.test'}}
        self.limits = {'accountId': 'account-1', 'rateLimitResetCredits': {'availableCount': 1, 'credits': [
            {'id': 'secret-id', 'status': 'available', 'resetType': 'codexRateLimits', 'expiresAt': 2000000000}]}}

    def snapshot(self):
        return codex_reset.public_snapshot(self.account, self.limits, 'account-1', 'one@example.test')

    def test_redacts_id_and_preserves_unknown_details(self):
        result = self.snapshot()
        self.assertEqual(result['available_count'], 1)
        self.assertNotIn('secret-id', str(result))
        self.assertEqual(result['credits'][0]['ref'], codex_reset.credit_ref('account-1', 'secret-id'))
        self.assertNotEqual(result['credits'][0]['ref'], codex_reset.credit_ref('other', 'secret-id'))
        self.limits['rateLimitResetCredits']['credits'] = None
        self.assertIsNone(self.snapshot()['credits'])

    def test_rejects_account_mismatch_and_unknown_count(self):
        self.limits['accountId'] = 'other'
        self.assertIsNone(self.snapshot())
        self.limits['accountId'] = 'account-1'
        self.limits['rateLimitResetCredits']['availableCount'] = None
        self.assertIsNone(self.snapshot())

    def test_zero_is_known(self):
        self.limits['rateLimitResetCredits'] = {'availableCount': 0, 'credits': []}
        self.assertEqual(self.snapshot()['available_count'], 0)

    def test_missing_expiry_differs_from_no_expiry(self):
        credit = self.limits['rateLimitResetCredits']['credits'][0]
        credit.pop('expiresAt')
        self.assertFalse(self.snapshot()['credits'][0]['expiry_known'])
        credit['expiresAt'] = None
        self.assertTrue(self.snapshot()['credits'][0]['expiry_known'])
        credit['expiresAt'] = float('nan')
        self.assertEqual(self.snapshot()['credits'], [])

    def test_malformed_email_is_rejected(self):
        self.account['account']['email'] = 123
        self.assertIsNone(self.snapshot())


class ResetProtocolTests(unittest.TestCase):
    def test_reads_protocol_and_cleans_up_hung_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'codex'
            script.write_text('''#!/usr/bin/env python3
import json, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg:
        print(json.dumps({"id": msg["id"], "result": {"request": msg["method"]}}), flush=True)
        if msg["id"] == 3:
            time.sleep(60)
''')
            script.chmod(0o755)
            started = time.monotonic()
            result = codex_reset.read_snapshot(tmp, executable=str(script), timeout=8)
            self.assertEqual(result, ({'request': 'account/read'}, {'request': 'account/rateLimits/read'}))
            self.assertLess(time.monotonic() - started, 8)

    def test_consume_is_bound_to_verified_account_and_specific_credit(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'codex'
            log = Path(tmp) / 'consume.json'
            script.write_text('''#!/usr/bin/env python3
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg: continue
    result = {}
    if msg['id'] == 2: result = {'account': {'type': 'chatgpt', 'email': 'one@example.test'}}
    if msg['id'] == 3: result = {'accountId': 'account-1', 'rateLimits': {'primary': {'usedPercent': 95}}, 'rateLimitResetCredits': {'availableCount': 1, 'credits': [
        {'id': 'fake-credit', 'status': 'available', 'resetType': 'codexRateLimits', 'expiresAt': 2000000000}]}}
    if msg['id'] == 4:
        open(os.path.join(os.environ['CODEX_HOME'], 'consume.json'), 'w').write(json.dumps(msg['params']))
        result = {'outcome': 'reset'}
    print(json.dumps({'id': msg['id'], 'result': result}), flush=True)
''')
            script.chmod(0o755)
            key = str(uuid.uuid4())
            kwargs = {'executable': str(script), 'timeout': 8, 'now': 1000000000}
            self.assertEqual(codex_reset.consume_verified(tmp, 'other', 'one@example.test', 'fake-credit', key, **kwargs), 'notDispatched')
            self.assertFalse(log.exists())
            self.assertEqual(codex_reset.consume_verified(tmp, 'account-1', 'one@example.test', 'other-credit', key, **kwargs), 'notDispatched')
            self.assertFalse(log.exists())
            self.assertEqual(codex_reset.consume_verified(tmp, 'account-1', 'one@example.test', 'fake-credit', key,
                                                          expected_expiry=1999999999, **kwargs), 'notDispatched')
            self.assertFalse(log.exists())
            self.assertEqual(codex_reset.consume_verified(tmp, 'account-1', 'one@example.test', 'fake-credit', key,
                                                          expected_usage={'primary': 90, 'secondary': None}, **kwargs), 'notDispatched')
            self.assertFalse(log.exists())
            self.assertEqual(codex_reset.consume_verified(tmp, 'account-1', 'one@example.test', 'fake-credit', key, **kwargs), 'reset')
            import json
            self.assertEqual(json.loads(log.read_text()), {'creditId': 'fake-credit', 'idempotencyKey': key})


class ResetCacheTests(unittest.TestCase):
    def test_limits_parallel_reads_and_discards_old_identity(self):
        cache = codex_reset.SnapshotCache(workers=1)
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def old_read():
            started.set()
            release.wait(2)
            finished.set()
            return {'available_count': 4}

        self.assertIsNone(cache.get('one', 'old', old_read))
        self.assertTrue(started.wait(2))
        self.assertIsNone(cache.get('one', 'new', lambda: {'available_count': 1}))
        self.assertIsNone(cache.get('two', 'same', lambda: self.fail('worker limit exceeded')))
        worker = next(t for t in threading.enumerate() if t.name == 'codex-reset-read')
        release.set()
        self.assertTrue(finished.wait(2))
        worker.join(2)
        with cache.lock:
            self.assertFalse(any(k[:2] == ('one', 'old') for k in cache.entries))

    def test_invalidation_discards_inflight_snapshot(self):
        cache = codex_reset.SnapshotCache(workers=1)
        started, release = threading.Event(), threading.Event()
        def read():
            started.set()
            release.wait(5)
            return {'available_count': 1}
        cache.get('one', 'identity', read)
        self.assertTrue(started.wait(2))
        worker = next(t for t in threading.enumerate() if t.name == 'codex-reset-read')
        cache.invalidate('one')
        release.set()
        worker.join(2)
        with cache.lock:
            self.assertFalse(cache.entries)

    def test_timeout_kills_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'codex'
            script.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n')
            script.chmod(0o755)
            started = time.monotonic()
            self.assertIsNone(codex_reset.read_snapshot(tmp, executable=str(script), timeout=.2))
            self.assertLess(time.monotonic() - started, 2)


class ResetGatewayTests(unittest.TestCase):
    def test_summary_keeps_only_public_credit_fields_without_quota_windows(self):
        limits = {'codex': {'accounts': [{'label': 'one@example.test', 'reset_credits': {
            'available_count': 1, 'at': 2000000000, 'credits': [{
                'id': 'private-credit-id', 'type': 'codexRateLimits', 'expiry_known': True, 'expires_at': 2000000000}]}}]}}
        item = summarize_quota(limits)['items'][0]
        self.assertEqual(item['reset_credits']['available_count'], 1)
        self.assertNotIn('private-credit-id', str(item))
        self.assertNotIn('one@example.test', str(item))


class ResetAccountIntegrationTests(unittest.TestCase):
    def test_identity_checked_before_and_after_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'auth.json').write_text('{}')
            account = {'id': 'cx-1', 'email': 'one@example.test'}
            record = {**account, 'account_ref': 'account-1'}
            identity = {'logged_in': True, 'account_id': 'account-1', 'email': 'one@example.test'}
            snap = ({'account': {'type': 'chatgpt', 'email': 'one@example.test'}},
                    {'accountId': 'account-1', 'rateLimitResetCredits': {'availableCount': 0, 'credits': []}})
            cache = mock.Mock()
            cache.get.side_effect = lambda key, fingerprint, load: load()
            pool = mock.Mock()
            pool.get.return_value = record
            with mock.patch.object(studio, '_RESET_Q', cache), mock.patch.object(studio, 'pool', return_value=pool), \
                 mock.patch.object(studio, 'codex_acct_home', return_value=home), \
                 mock.patch.object(studio.acct, 'codex_auth_info', return_value=identity), \
                 mock.patch.object(codex_reset, 'read_snapshot', return_value=snap) as read, \
                 mock.patch.object(studio, 'ACCOUNTS_THREADED', True), mock.patch.dict('os.environ', {'MASHU_NO_BG_REFRESH': ''}):
                self.assertEqual(studio.codex_acct_reset_credits(account, record)['available_count'], 0)
                pool.get.side_effect = [record, {**record, 'account_ref': 'different'}]
                self.assertIsNone(studio.codex_acct_reset_credits(account, record))
                pool.get.side_effect = None
                pool.get.return_value = {**record, 'account_ref': 'different'}
                read.reset_mock()
                self.assertIsNone(studio.codex_acct_reset_credits(account, record))
                read.assert_not_called()

    def test_details_are_bound_to_verified_account_and_hide_raw_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'auth.json').write_text('{}')
            record = {'id': 'cx-1', 'platform': 'codex', 'email': 'one@example.test', 'account_ref': 'account-1'}
            info = {'logged_in': True, 'account_id': 'account-1', 'email': 'one@example.test'}
            snap = ({'account': {'type': 'chatgpt', 'email': 'one@example.test'}},
                    {'accountId': 'account-1', 'rateLimits': {'primary': {'usedPercent': 91}},
                     'rateLimitResetCredits': {'availableCount': 1, 'credits': [
                         {'id': 'private-credit', 'status': 'available', 'resetType': 'codexRateLimits', 'expiresAt': 2000000000}]}})
            pool = mock.Mock()
            pool.get.return_value = record
            with mock.patch.object(studio, 'pool', return_value=pool), mock.patch.object(studio, 'codex_acct_home', return_value=home), \
                 mock.patch.object(studio.acct, 'codex_auth_info', return_value=info), \
                 mock.patch.object(codex_reset, 'read_snapshot', return_value=snap):
                result = studio.codex_reset_details('cx-1')
                self.assertEqual(result['usage']['primary'], 91)
                self.assertNotIn('private-credit', str(result))
                self.assertNotIn('account-1', str(result))
                pool.get.side_effect = [record, {**record, 'account_ref': 'changed'}]
                self.assertIsNone(studio.codex_reset_details('cx-1'))

    def test_post_reset_barrier_survives_restart_and_blocks_old_rollout(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'studio.db'
            conn = sqlite3.connect(db)
            try:
                reset_ledger.initialize(conn)
                token = reset_ledger.prepare(conn, 'owner', 'device', 'account-1', 'fake-credit')
                reset_ledger.claim(conn, token, 'owner', 'device', 'account-1', 'fake-credit')
                reset_ledger.finish(conn, token, 'reset')
            finally:
                conn.close()
            account = {'id': 'cx-1', 'email': 'one@example.test', 'account_ref': 'account-1'}
            with mock.patch.object(studio, 'HOME', Path(tmp)), mock.patch.object(studio, '_RESET_BARRIERS', {}), \
                 mock.patch.object(studio, '_ACCT_Q', {'cx-1': (time.time(), {'five_hour': {'used_percentage': 99}})}):
                self.assertIsNone(studio.codex_acct_quota(account, record=account))
                limits = {'rateLimits': {'primary': {'usedPercent': 10, 'windowDurationMins': 300}}}
                studio.reset_quota_barrier(account, 'reset', ({}, limits))
                self.assertEqual(studio.codex_acct_quota(account, record=account)['five_hour']['used_percentage'], 10)
                studio.reset_quota_barrier(account, 'unknown')
                self.assertIsNone(studio.codex_acct_quota(account, record=account))


class ResetPresenceTests(unittest.TestCase):
    def test_only_os_biometric_success_allows_presence(self):
        with mock.patch.object(reset_presence.sys, 'platform', 'darwin'), \
             mock.patch.object(reset_presence.subprocess, 'run') as run:
            run.return_value.returncode = 1
            self.assertFalse(reset_presence.verify('确认重置设备和账号的券'))
            run.return_value.returncode = 0
            self.assertTrue(reset_presence.verify('确认重置设备和账号的券'))
            self.assertIs(run.call_args.kwargs['stdin'], reset_presence.subprocess.DEVNULL)
            run.reset_mock()
            self.assertFalse(reset_presence.verify('无效\n内容'))
            run.assert_not_called()
            self.assertFalse(reset_presence.verify('--check'))
            self.assertTrue(reset_presence.available())
            self.assertEqual(run.call_args.kwargs['timeout'], 10)
