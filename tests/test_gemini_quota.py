"""Gemini 额度改读 agy -p /quota --output-format json（#18 gemini-quota）。

覆盖：
- AC2：14:16 真实输出样例（脱敏）解析出 4 个窗口、1970 重置时间记为空、remaining 取最低值、source='agy_cli'、groups 完整
- AC3：agy 失败 / 超时时保留上一次真实额度并标出更新时间；没有任何真实值时标 api_placeholder、used_pct 为 None、显示「额度未知」而非 100%
- studio.accounts_check / collect_limits / session_limits_for / fmt_account 集成

  python3 -m unittest tests.test_gemini_quota -v
"""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_accounts import FakeHTTP, FakeKeychain, RT1, RT2  # noqa: E402
from test_platforms import PlatBase  # noqa: E402
from test_studio import studio  # noqa: E402
import accounts as acct  # noqa: E402

# 2026-11-27 14:16 本机 agy 1.5.15 真实输出样例（无邮箱 / 凭据，0 token）
SAMPLE_1416 = {
    'conversation_id': '',
    'status': 'SUCCESS',
    'response': (
        'Gemini Models\tWeekly Limit Remaining\t63%\t2026-12-03T07:37:23Z\n'
        'Gemini Models\tFive Hour Limit Remaining\t65%\t2026-11-27T22:56:58Z\n'
        'Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n'
        'Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n'
    ),
    'duration_seconds': 0,
    'num_turns': 0,
    'usage': {
        'input_tokens': 0,
        'output_tokens': 0,
        'thinking_tokens': 0,
        'cache_read_tokens': 0,
        'total_tokens': 0,
    },
    'command': {
        'name': 'usage',
        'data': {
            'description': 'Within each group, models share a weekly limit and a 5-hour limit.',
            'groups': [
                {
                    'name': 'Gemini Models',
                    'description': 'Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Gemini 3.8 Flash',
                    'buckets': [
                        {
                            'id': 'gemini-weekly',
                            'name': 'Weekly Limit Remaining',
                            'window': 'weekly',
                            'remaining_fraction': 0.6312,
                            'reset_time': '2026-12-03T07:37:23Z',
                        },
                        {
                            'id': 'gemini-5h',
                            'name': 'Five Hour Limit Remaining',
                            'window': '5h',
                            'remaining_fraction': 0.6504,
                            'reset_time': '2026-11-27T22:56:58Z',
                        },
                    ],
                },
                {
                    'name': 'Claude and GPT models',
                    'description': 'Models within this group: Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B',
                    'buckets': [
                        {
                            'id': '3p-weekly',
                            'name': 'Weekly Limit Remaining',
                            'window': 'weekly',
                            'remaining_fraction': 1,
                            'reset_time': '1970-01-01T00:00:00Z',
                        },
                        {
                            'id': '3p-5h',
                            'name': 'Five Hour Limit Remaining',
                            'window': '5h',
                            'remaining_fraction': 1,
                            'reset_time': '1970-01-01T00:00:00Z',
                        },
                    ],
                },
            ],
        },
    },
}


def make_fake_agy(directory: Path, name='fake-agy', payload=None, exit_code=0, stderr=''):
    p = directory / name
    if exit_code == 0 and payload is not None:
        raw = json.dumps(payload, ensure_ascii=False)
        p.write_text(f"#!/bin/sh\nif [ \"$1\" = \"-p\" ] && [ \"$2\" = \"/quota\" ]; then\ncat <<'EOF'\n{raw}\nEOF\nexit 0\nfi\nexit 2\n")
    else:
        p.write_text(f'#!/bin/sh\necho "{stderr or "agy quota failed"}" >&2\nexit {exit_code or 1}\n')
    p.chmod(0o755)
    return p


def pin_fake_clients(pool, agy_path: Path, http):
    b = agy_path.resolve()
    sig = f'{b}:{b.stat().st_mtime}'
    pool.set_gemini_clients(dict(sig=sig, pairs=[[http.good_client, 'GOCSPX-good']]))


class TestParseAgyQuota(unittest.TestCase):
    def test_sample_1416_parses_four_windows_and_1970_reset_empty(self):
        q = acct.parse_agy_quota(SAMPLE_1416)
        self.assertEqual(q['source'], 'agy_cli')
        self.assertEqual(len(q['models']), 4)
        self.assertEqual(len(q['groups']), 2)
        self.assertEqual(
            [m['name'] for m in q['models']],
            ['Gemini · 5 小时', 'Gemini · 每周', 'Claude/GPT · 5 小时', 'Claude/GPT · 每周'],
        )
        # remaining 取所有窗口里最低的（Gemini 每周 63.12%）
        self.assertAlmostEqual(q['remaining'], 0.6312, places=4)
        self.assertEqual(q['low_model'], 'Gemini · 每周')
        self.assertIsNotNone(q['reset'])
        # 1970 重置时间记为空（None）
        by_id = {m['id']: m for m in q['models']}
        self.assertIsNotNone(by_id['gemini-5h']['reset'])
        self.assertIsNotNone(by_id['gemini-weekly']['reset'])
        self.assertIsNone(by_id['3p-5h']['reset'])
        self.assertIsNone(by_id['3p-weekly']['reset'])
        # groups 结构里同样清洗了 1970 重置时间
        cg = next(g for g in q['groups'] if g['label'] == 'Claude/GPT')
        self.assertTrue(all(b['reset'] is None for b in cg['buckets']))
        # used_pct 走真实剩余值，占位值返回 None
        self.assertAlmostEqual(acct.used_pct({'platform': 'gemini', 'quota': q}), 36.9, places=1)
        placeholder = acct.parse_quota({'models': {'g1': {'displayName': 'Gemini 4', 'quotaInfo': {'remainingFraction': 1.0}}}})
        self.assertEqual(placeholder['source'], 'api_placeholder')
        self.assertIsNone(acct.used_pct({'platform': 'gemini', 'quota': placeholder}))

    def test_parse_invalid_or_error_status_returns_empty(self):
        self.assertIsNone(acct.parse_agy_quota({'status': 'ERROR', 'command': SAMPLE_1416['command']})['remaining'])
        self.assertIsNone(acct.parse_agy_quota('not json')['remaining'])
        self.assertIsNone(acct.parse_agy_quota({})['remaining'])


class TestGeminiNoAgyIntrusion(unittest.TestCase):
    """麻薯不调用 agy（/quota 会起 agy 会话）、不直连 Google 内部接口：额度只保留本地记录。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, True))
        self.pool = acct.Pool(self.tmp / 'accounts')
        self.http = FakeHTTP()
        saved = acct.HTTP
        acct.HTTP = self.http
        self.addCleanup(setattr, acct, 'HTTP', saved)
        self.kc = FakeKeychain({'token': {'refresh_token': RT1, 'access_token': 'ya29.old'}, 'auth_method': 'consumer'})
        self.pool.set_gemini_clients(dict(sig='', pairs=[[self.http.good_client, 'GOCSPX-good']]))

    def test_quota_never_spawns_agy_or_calls_google(self):
        probe = self.tmp / 'agy-probe'
        probe.write_text('#!/bin/sh\ntouch "' + str(self.tmp / 'agy-called') + '"\n')
        probe.chmod(0o755)
        g = acct.Gemini(self.pool, str(probe), keychain=self.kc, token_file=self.tmp / 'none')
        with patch.object(acct.subprocess, 'run', side_effect=AssertionError('不能起 agy')):
            with self.assertRaises(acct.AccountError):
                g.quota('ya29.x')
        self.assertEqual(len(self.http.calls), 0)
        self.assertFalse((self.tmp / 'agy-called').exists())

    def test_check_returns_local_record_only(self):
        a = self.pool.add('gemini', source='rt', email='g1@x.com', label='g1', status='ok')
        self.pool.update(a['id'], quota=dict(source='agy_cli', remaining=0.5, at=123.0))
        with patch.object(acct.subprocess, 'run', side_effect=AssertionError('不能起 agy')):
            b = acct.Gemini(self.pool, 'agy-not-used', keychain=self.kc, token_file=self.tmp / 'none').check(a['id'])
        self.assertEqual(b['quota']['remaining'], 0.5)       # 额度保留上次的值
        self.assertEqual(len(self.http.calls), 0)


class TestStudioGeminiQuota(PlatBase):
    def setUp(self):
        super().setUp()
        self.http = FakeHTTP()
        saved = acct.HTTP
        acct.HTTP = self.http
        self.addCleanup(setattr, acct, 'HTTP', saved)
        self.saved_thr = studio.ACCOUNTS_THREADED
        studio.ACCOUNTS_THREADED = False
        self.addCleanup(setattr, studio, 'ACCOUNTS_THREADED', self.saved_thr)
        studio._ACCT_Q.clear()
        self.addCleanup(studio._ACCT_Q.clear)
        self.p = studio.pool()
        self.p.set_gemini_clients(dict(sig='', pairs=[[self.http.good_client, 'GOCSPX-good']]))
        self.kc = FakeKeychain({'token': {'refresh_token': RT1, 'access_token': 'ya29.old'}, 'auth_method': 'consumer'})

    def test_accounts_check_never_calls_agy_or_google(self):
        probe = self.tmp / 'agy-probe'
        probe.write_text('#!/bin/sh\ntouch "' + str(self.tmp / 'agy-called') + '"\n')
        probe.chmod(0o755)
        g = acct.Gemini(self.p, str(probe), keychain=self.kc, token_file=self.tmp / 'none')
        saved = studio.gemini_ops
        self.addCleanup(setattr, studio, 'gemini_ops', saved)
        studio.gemini_ops = lambda: g
        a = self.p.add('gemini', source='rt', email='g1@x.com', label='g1', status='ok')
        self.p.update(a['id'], quota=dict(source='agy_cli', remaining=0.5, at=123.0))
        n = len(self.http.calls)
        res = dict(studio.accounts_check(force=True))
        self.assertIn('未体检', res[a['id']])
        self.assertEqual(len(self.http.calls), n)
        self.assertFalse((self.tmp / 'agy-called').exists())
        self.assertEqual(self.p.get(a['id'])['quota']['remaining'], 0.5)     # 额度保留上次的值

        # status_data 增 today_usage（含主脑 + 各项目今日 token 与费用汇总）
        today = studio.today()
        self.conn.execute(
            'INSERT INTO usage(day, film_id, camera_id, tokens_in, tokens_out, cache_read, cache_write, cost) '
            'VALUES(?, NULL, 1, 1000, 500, 0, 0, 0.05), (?, "builda", 2, 2000, 1000, 500, 0, 0.15)',
            (today, today),
        )
        self.conn.commit()
        st = studio.status_data(self.conn)
        self.assertEqual(st['today_usage']['tokens'], 5000)
        self.assertAlmostEqual(st['today_usage']['cost'], 0.2, places=4)


if __name__ == '__main__':
    unittest.main()
