"""feature_automation 关掉后，旧功能线不再自己动（不清 worktree、不跑适配器、不催办、不自迭代）；默认开着。"""
import unittest
from unittest import mock

from items_base import ItemsCase, studio

GATED = ('watch_stages', 'post_done_activity_guard', 'overlap_conflict_tick', 'adapters_tick', 'report_timeouts', 'release_intent_safe',
         'origin_divergence_tick', 'release_deferred_safe', 'triage_reports', 'auto_close_done_notices', 'stale_blocking_tick',
         'crew_ask_park', 'peer_wait_tick', 'feature_wait_tick', 'auto_archive_tick', 'worktree_tick', 'ensure_brain_schedules',
         'selfiter_call')


class FeatureAutomationTest(ItemsCase):
    def calls(self):
        seen = set()
        patches = [mock.patch.object(studio, n, lambda *a, _n=n, **k: seen.add(_n)) for n in GATED]
        patches += [mock.patch.object(studio, n, lambda *a, **k: None) for n in ('ensure_tmux', 'ensure_assistant', 'launch_queue')]
        patches += [mock.patch.object(studio, 'alive_panes', lambda: set()), mock.patch.object(studio.hub, 'launch_queue', lambda conn: None),
                    mock.patch.object(studio, 'digest_line', lambda *a: None, create=True)]
        for p in patches:
            p.start()
        try:
            studio._tick(self.conn)
        finally:
            for p in patches:
                p.stop()
        return seen

    def test_workbench_mode_keeps_the_daily_run_but_never_asks_the_owner(self):
        import selfiter
        import selfiter_loop
        studio.hub_bots.sync_project_bots(self.conn)
        seen = []
        with mock.patch.object(studio, 'selfiter_call', lambda fn, *a, **k: seen.append(fn)), \
                mock.patch.object(studio, 'ensure_tmux', lambda: None), mock.patch.object(studio, 'ensure_assistant', lambda c: None):
            studio._tick(self.conn)
        self.assertIn('maybe_run', seen)                                     # 每日那次照跑
        selfiter_loop.ensure_tables(self.conn) if hasattr(selfiter_loop, 'ensure_tables') else selfiter.ensure_tables(self.conn)
        studio.CONFIG_OVERRIDES.update(self_iterate_weekly_enabled=True, self_iterate_weekly_day='mon', self_iterate_weekly_time='00:00')
        with mock.patch.object(selfiter_loop, '_weekly_job', lambda now: self.fail('不该给机主发周请示卡')):
            selfiter_loop.loop_tick(self.conn)
        selfiter._tell_owner(self.conn, '自迭代报告好了：3 条建议')
        self.assertIsNone(studio.one(self.conn, 'SELECT 1 x FROM messages WHERE text LIKE "%自迭代%"'))

    def test_maintenance_tokens_show_up_in_usage(self):
        from items import maintain
        maintain._LAST.usage = dict(input_tokens=10, output_tokens=2, cache_read_input_tokens=3, model='haiku')
        maintain._count_usage(self.conn)
        row = studio.one(self.conn, 'SELECT role, model, tokens_in, tokens_out, cache_read FROM usage')
        self.assertEqual(tuple(row.values()), ('maintain', 'haiku', 10, 2, 3))

    def test_workbench_mode_shows_no_self_iteration_badge(self):
        with mock.patch.object(studio, 'selfiter_call', lambda fn, *a, default=None: 7 if fn == 'pending_count' else default), \
                mock.patch.object(studio, 'alive_panes', lambda: set()):
            self.assertEqual(studio.status_data(self.conn)['self_iterate_pending'], 7)
            studio.hub_bots.sync_project_bots(self.conn)
            self.assertEqual(studio.status_data(self.conn)['self_iterate_pending'], 0)

    def test_off_skips_every_step_that_acts_on_old_features(self):
        self.assertTrue(set(GATED) - {'selfiter_call'} <= self.calls())
        studio.CONFIG_OVERRIDES['feature_automation'] = False
        self.assertEqual(self.calls() - {'selfiter_call'}, set())


if __name__ == '__main__':
    unittest.main()
