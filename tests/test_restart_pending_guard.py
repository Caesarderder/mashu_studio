"""测试 #12：网页「重启服务」在有待发布内容时不执行（自迭代 #192 + #200）。

覆盖：
- AC-1：网页入口（entry=web，same）遇到未上线提交或未结的发布请求时返回 409 `pending_release`，不重启；
  说明里有新提交号、请求号；没有请求卡时先由 release_intent 补一张（pending_release_nudge）。
- AC-2：没有待发布内容时照常只重启，审计 restart-server 的 detail 写判断依据（线上 sha、HEAD、是否强制）。
- AC-3：带 force（确认框「仍要重启」）放行，审计标「待发布时强制重启」。
- AC-4：命令行 mashu restart-server 不受网页拦截影响；拦截不被记成发布失败。
- AC-5：主脑发布成功后，请求方子脑的卡上写「已发布上线」一行，请求的提交已包含在内时说明「你请求的 … 已包含在内」；
  同一请求只报一次；上线后不再算待办。
- 网页接口：409 带 pending_release 字段；带 force 再请求返回 200 并真的重启。
"""

import http.client
import json
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import server  # noqa: E402
import studio  # noqa: E402
from test_restart_release_intent import RestartReleaseBase, _rows_reports  # noqa: E402  基类与其他测试共用临时麻薯仓库


class TestPendingReleaseGuard(RestartReleaseBase):
    def _last_assistant_card(self):
        return [r for r in _rows_reports(self.conn) if r['holder'] == 'assistant'][-1]

    def _producer_request(self, sha):
        """子脑发给主脑的发布请求卡（release_sha 指向要上线的提交）。"""
        studio.create_report(self.conn, 'report', dict(id=None, role='producer', name='mashu-producer'), 'mashu', None,
                             f'请发布麻薯 {sha[:7]}', summary=f'请发布麻薯 {sha[:7]}',
                             meta=dict(release_sha=sha, release_request=True),
                             msg_type='report', holder='assistant', to_addr='boss')
        return self._last_assistant_card()

    def _web_restart(self, **kw):
        return studio.release_logged(self.conn, actor='executive', same=True, entry='web', reason='网页按钮重启服务',
                                     restart_fn=lambda: self.restarts.append('web'), **kw)

    def _audit_detail(self):
        r = studio.rows(self.conn, 'SELECT detail FROM audit WHERE action="restart-server" ORDER BY id DESC LIMIT 1')
        return r[0]['detail'] if r else ''

    def _card_text(self, rid):
        return studio.rows(self.conn, 'SELECT text FROM reports WHERE id=?', rid)[0]['text'] or ''

    def test_ac1_unreleased_commit_refuses_web_restart(self):
        """AC-1：main 有未上线提交、还没人请求发布：网页重启 409 pending_release，不重启，说明里提示还没人请求。"""
        v2 = self._commit('[mashu#60] 功能合入', 'p60.txt')
        with self.assertRaises(studio.MashuError) as cm:
            self._web_restart()
        exc = cm.exception
        self.assertEqual(exc.code, 'pending_release')
        self.assertEqual(self.restarts, [])
        self.assertEqual(exc.data['head'], v2)
        self.assertEqual(exc.data['live'], self.v1)
        self.assertEqual(exc.data['commits'], 1)
        self.assertIsNone(exc.data['request_id'])
        self.assertIn('还没人请求发布', exc.message)
        self.assertIn(v2[:7], exc.message)
        # 拦截不是发布失败：上次操作结果不能被记成 failed
        self.assertNotEqual((studio.read_runtime_meta().get('last_result') or {}).get('status'), 'failed')
        self.assertIsNotNone(studio.pending_release_safe(self.conn, studio.runtime_info()))

    def test_ac1_nudge_adds_request_and_409_names_it(self):
        """AC-1：网页重启前顺手补一张发布请求（同 HEAD 只补一次），说明里带请求号。"""
        v2 = self._commit('[mashu#60] 功能合入', 'p60n.txt')
        studio.pending_release_nudge(self.conn)
        card = self._last_assistant_card()
        self.assertEqual(json.loads(card['meta'] or '{}').get('release_sha'), v2)
        studio.pending_release_nudge(self.conn)      # 同一个 HEAD 再补：不再补第二张
        self.assertEqual(len([r for r in _rows_reports(self.conn) if r['holder'] == 'assistant']), 1)
        with self.assertRaises(studio.MashuError) as cm:
            self._web_restart()
        self.assertEqual(cm.exception.data['request_id'], card['id'])
        self.assertIn(f'请求 #{card["id"]}', cm.exception.message)
        self.assertEqual(self.restarts, [])

    def test_ac2_nothing_pending_restarts_and_audit_records_basis(self):
        """AC-2：没有待发布内容：照常只重启，审计写明判断依据。"""
        self._web_restart()
        self.assertEqual(self.restarts, ['web'])
        detail = self._audit_detail()
        self.assertIn('无待发布内容', detail)
        self.assertIn('是否强制：否', detail)
        self.assertIn(self.v1[:7], detail)

    def test_ac3_force_restarts_and_audit_marks_forced(self):
        """AC-3：确认框「仍要重启」带 force：放行，审计标明待发布时强制重启。"""
        self._commit('[mashu#60] 功能合入', 'p60f.txt')
        self._web_restart(force=True)
        self.assertEqual(self.restarts, ['web'])
        detail = self._audit_detail()
        self.assertIn('待发布时强制重启', detail)
        self.assertIn('是否强制：是', detail)

    def test_ac4_cli_restart_is_not_blocked(self):
        """AC-4：命令行 mashu restart-server（entry=cli）不受网页拦截影响。"""
        self._commit('[mashu#60] 功能合入', 'p60c.txt')
        studio.release_logged(self.conn, actor='executive', same=True, restart_fn=lambda: self.restarts.append('cli'))
        self.assertEqual(self.restarts, ['cli'])

    def test_ac5_release_reports_version_to_requester_once(self):
        """AC-5：子脑请求发布 v2，主脑发布 v3（v2 已包含在内）：子脑的卡写一行上线回报，同一请求只报一次，之后不再待办。"""
        v2 = self._commit('[mashu#60] 功能合入', 'p60r.txt')
        req = self._producer_request(v2)
        with self.assertRaises(studio.MashuError) as cm:
            self._web_restart()
        self.assertEqual(cm.exception.data['request_id'], req['id'])
        self.assertIn(f'请求 #{req["id"]}', cm.exception.message)

        v3 = self._commit('[mashu#61] 又一个功能', 'p61.txt')
        studio.release_logged(self.conn, actor='assistant', sha=v3, restart_fn=lambda: self.restarts.append('rel'))
        text = self._card_text(req['id'])
        self.assertEqual(text.count('已发布上线'), 1)
        self.assertIn(f'{v3[:7]} 已发布上线', text)
        self.assertIn(f'你请求的 {v2[:7]} 已包含在内', text)

        studio.on_release_verified(self.conn, v3)      # 同一个请求再报一次也不重复
        self.assertEqual(self._card_text(req['id']).count('已发布上线'), 1)
        self.assertIsNone(studio.pending_release_info(self.conn))
        self._web_restart()                            # 上线后网页重启照常执行
        self.assertEqual(self.restarts, ['rel', 'web'])


class TestPendingReleaseWebApi(RestartReleaseBase):
    def test_web_api_409_pending_then_force_passes(self):
        """网页接口：有未上线提交返回 409 pending_release（不重启、补一张请求）；带 force 再请求返回 200 并真的重启。"""
        srv = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        port = srv.server_address[1]
        token = 'test-token-restart-pending-guard'
        old_tok, old_port = server.Handler.token, server.Handler.port
        server.Handler.token, server.Handler.port = token, port
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def cleanup():
            srv.shutdown()
            srv.server_close()
            server.Handler.token, server.Handler.port = old_tok, old_port
        self.addCleanup(cleanup)

        def req(body):
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
            headers = {'Host': f'127.0.0.1:{port}', 'X-Mashu-Token': token, 'Content-Type': 'application/json'}
            c.request('POST', '/api/restart-server', body=json.dumps(body), headers=headers)
            resp = c.getresponse()
            raw = json.loads(resp.read().decode() or '{}')
            c.close()
            return resp.status, raw

        v2 = self._commit('[mashu#60] 功能合入', 'p60w.txt')
        n_restart = len(self.restarts)
        code, data = req({'same': True, 'reason': '网页按钮重启服务'})
        self.assertEqual(code, 409)
        self.assertEqual(data['code'], 'pending_release')
        self.assertEqual(data['head'], v2)
        self.assertIn('现在不用点重启', data['error'])
        self.assertEqual(len(self.restarts), n_restart)
        self.assertTrue(any(json.loads(r['meta'] or '{}').get('release_sha') == v2
                            for r in _rows_reports(self.conn) if r['holder'] == 'assistant'))

        code, data = req({'same': True, 'force': True, 'reason': '网页按钮重启服务'})
        self.assertEqual(code, 200)
        self.assertEqual(data['mode'], 'same')
        self.assertEqual(len(self.restarts), n_restart + 1)


if __name__ == '__main__':
    unittest.main()
