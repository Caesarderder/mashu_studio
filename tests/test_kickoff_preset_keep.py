"""#69（12-13）：开工卡上是什么执行配置，用户不改直接批准，执行者就按什么启动。

线上三次（#2887、#2898、#2901）卡上是 p-7 / p-1，批出来却是 p-9。这里拦两类后端问题：
- 开工卡 meta.exec 要带上速度（旧卡缺 speed，网页拿它和预设比对时判成「自定义」，批准时把预设丢了）；
- 网页对没改过的卡不再带执行配置，后端按卡上 meta.exec 开工：带不带 speed、卡上是预设 / 自定义 / 没写，都要原样落进 state.exec。
网页的真实点击路径见 handoff 的截图证据（WebKit 点「批准开工」）。
"""
import json

from test_kickoff_note import KickoffNoteBase, studio


class KickoffPresetKeepTest(KickoffNoteBase):
    def setUp(self):
        super().setUp()
        save = lambda **kw: studio.preset_action(self.conn, 'save', kw)['preset']  # noqa: E731
        self.opus = save(name='Opus', cli='claude', model='opus', effort='high', speed='standard')
        self.sonnet = save(name='Sonnet', cli='claude', model='sonnet', effort='medium', speed='standard')

    def _card(self, slug, exec_cfg=None, drop=()):
        """子脑带执行配置开功能；drop 里的字段从卡片 meta.exec 去掉（模拟线上旧卡），'exec' 表示卡上没写。"""
        f, key, _ = studio.pitch(self.conn, 'demo', slug, f'需求 {slug}', by=self._producer(), plan='# 方案\n\n小改动。\n',
                                 exec_cfg=studio.check_exec(exec_cfg) if exec_cfg else None)
        r = studio.one(self.conn, 'SELECT * FROM reports WHERE film_id="demo" AND seq_key=? AND gate="kickoff"', key)
        m = json.loads(r['meta'])
        for k in drop:
            (m if k == 'exec' else m['exec']).pop(k, None)
        self.conn.execute('UPDATE reports SET meta=? WHERE id=?', (json.dumps(m, ensure_ascii=False), r['id']))
        self.conn.commit()
        return f, key, r['id'], m.get('exec')

    def _approve(self, rid, exec_cfg=None):
        opts = json.loads(studio.one(self.conn, 'SELECT options FROM reports WHERE id=?', rid)['options'])
        return studio.answer_report(self.conn, rid, None, opts[0], exec_cfg=exec_cfg)

    def test_card_meta_carries_full_preset_exec(self):
        _, _, _, card = self._card('meta', {'preset': self.opus['id']})
        self.assertEqual(card, dict(cli='claude', model='opus', effort='high', speed='standard', preset=self.opus['id']))

    def test_untouched_approval_keeps_card_exec(self):
        cases = {
            'preset': ({'preset': self.opus['id']}, (), dict(cli='claude', model='opus', effort='high', speed='standard', preset=self.opus['id'])),
            'old-card-no-speed': ({'preset': self.sonnet['id']}, ('speed',),
                                  dict(cli='claude', model='sonnet', effort='medium', speed='standard', preset=self.sonnet['id'])),
            'custom': ({'cli': 'claude', 'model': 'opus', 'effort': 'low', 'speed': 'fast'}, (),
                       dict(cli='claude', model='opus', effort='low', speed='fast')),
        }
        for slug, (ex, drop, want) in cases.items():
            with self.subTest(slug):
                f, key, rid, _ = self._card(slug, ex, drop)
                self._approve(rid)
                self.assertEqual(studio.seq_state(f, key)['exec'], want)
                ev = studio.one(self.conn, 'SELECT detail FROM events WHERE kind="kickoff-exec-in" AND seq_key=? ORDER BY id DESC', key)
                self.assertEqual(json.loads(ev['detail'])['source'], 'card')

    def test_card_without_exec_falls_back_to_role_default(self):
        f, key, rid, card = self._card('noexec', drop=('exec',))
        self.assertIsNone(card)
        self._approve(rid)
        st = studio.seq_state(f, key)
        self.assertEqual(st['kickoff'], 'approved')
        self.assertNotIn('exec', st)          # 不写死，启动时按角色默认预设解析

    def test_posted_exec_without_speed_keeps_preset(self):
        # 用户在卡上选了预设，网页带回的配置缺 speed：按预设补齐，预设标记不丢
        f, key, rid, _ = self._card('edited', {'preset': self.opus['id']})
        self._approve(rid, {'preset': self.sonnet['id'], 'cli': 'claude', 'model': 'sonnet', 'effort': 'medium'})
        self.assertEqual(studio.seq_state(f, key)['exec'],
                         dict(cli='claude', model='sonnet', effort='medium', speed='standard', preset=self.sonnet['id']))
        ev = studio.one(self.conn, 'SELECT detail FROM events WHERE kind="kickoff-exec-in" AND seq_key=? ORDER BY id DESC', key)
        self.assertEqual(json.loads(ev['detail'])['source'], 'edited')
