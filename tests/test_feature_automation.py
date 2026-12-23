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

    def test_workbench_bots_silence_the_old_self_iteration(self):
        studio.hub_bots.sync_project_bots(self.conn)
        seen = []
        with mock.patch.object(studio, 'selfiter_call', lambda fn, *a, **k: seen.append(fn)), \
                mock.patch.object(studio, 'ensure_tmux', lambda: None), mock.patch.object(studio, 'ensure_assistant', lambda c: None):
            studio._tick(self.conn)
        self.assertNotIn('maybe_run', seen)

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
