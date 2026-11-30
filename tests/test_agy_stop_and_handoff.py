"""Gemini（agy）Stop 记录保护、服务重启后仍能记 stop、卡在 running 自恢复，以及交班后投递不唤醒旧会话的回归测试。

  python3 -m unittest tests.test_agy_stop_and_handoff -v
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(REPO_ROOT / 'mashu'))

import studio  # noqa: E402
from test_adapter import AdapterBase  # noqa: E402
from test_stable_runtime import StableRuntimeBase, _commit_all  # noqa: E402
from test_studio import Base, wait_for  # noqa: E402


def _write_agy_transcript(gemini_home, conv_id, entries, mtime=None):
    sg = Path(gemini_home) / 'brain' / conv_id / '.system_generated' / 'logs'
    sg.mkdir(parents=True, exist_ok=True)
    tp = sg / 'transcript.jsonl'
    tp.write_text('\n'.join(json.dumps(e, ensure_ascii=False) for e in entries) + '\n', encoding='utf-8')
    if mtime is not None:
        os.utime(tp, (mtime, mtime))
    return tp


class TestAgyHooksAfterReleaseAndRestart(StableRuntimeBase):
    """覆盖「发布校验 + 服务重启后，已在跑的 agy 会话仍能通过 hooks.json 正常记 stop」。"""

    def test_agy_hooks_refuses_temp_bin_overwrite_of_real_user_hooks(self):
        """即使未来有测试忘记隔离 AGY_HOOKS，临时目录里的 BIN 也绝不能覆写用户真实的 ~/.gemini/config/hooks.json。"""
        real_hooks = Path.home() / '.gemini' / 'config' / 'hooks.json'
        before = real_hooks.read_bytes() if real_hooks.exists() else None
        saved_hooks = studio.AGY_HOOKS
        studio.AGY_HOOKS = real_hooks
        try:
            # StableRuntimeBase 的 self.repo 就在系统临时目录下，BIN = self.repo / 'bin'
            res = studio.agy_hooks()
            self.assertIsNone(res)
            if before is None:
                self.assertFalse(real_hooks.exists())
            else:
                self.assertEqual(real_hooks.read_bytes(), before)
        finally:
            studio.AGY_HOOKS = saved_hooks

    def test_agy_stop_works_after_release_check_and_server_restart(self):
        """发布校验在临时 worktree 里跑 check.sh（即使里边调到 agy_hooks）也不得污染 hooks.json；
        重启时 ensure_agy_hooks 会修复漂移；已启动的 agy 会话触发 Stop hook 后 state=idle、last_stop>=last_active 并转发回复。"""
        # 1. 发布 v1 并写好正式（隔离后的）hooks.json
        studio.release_runtime(self.conn, actor='executive', restart=False)
        hooks_path = studio.agy_hooks()
        self.assertEqual(hooks_path, studio.AGY_HOOKS)
        expected_bin = str(self.repo / 'bin' / 'mashu')
        data1 = json.loads(hooks_path.read_text())
        stop_cmd_before = data1['mashu']['Stop'][0]['command']
        self.assertIn(expected_bin, stop_cmd_before)

        # 2. 模拟一个发布前已启动的 agy 会话（cam）
        conv_id = 'agy-conv-restart-1'
        now = time.time()
        self.conn.execute(
            'INSERT INTO cameras(id, role, film_id, seq_key, name, state, claude_sid, started_at, last_active, last_stop, updated) '
            'VALUES(?, "crew", "demo", "1-demo", "同类", "running", ?, ?, ?, ?, ?)',
            (401, conv_id, now - 600, now - 60, now - 300, now - 600),
        )
        studio.meta_set(self.conn, 'camprov:401', 'gemini')
        studio.meta_set(self.conn, f'provider:{conv_id}', 'gemini')
        self.conn.commit()
        tp = _write_agy_transcript(studio.GEMINI_HOME, conv_id, [
            {'step_index': 0, 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': '2026-11-30T08:00:00Z', 'content': '继续'},
            {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': '2026-11-30T08:01:00Z',
             'content': '重启后回合正常收尾', 'tool_calls': []},
        ])

        # 3. 构造 v2：check.sh 故意在临时 worktree 里调用 studio.agy_hooks()（复现 test_live_parsers 污染事故）
        (self.repo / '.mashu' / 'check.sh').write_text(
            '#!/usr/bin/env bash\nset -eu\n'
            'python3 -c "import sys; sys.path.insert(0, \'mashu\'); import studio; studio.agy_hooks()"\n'
        )
        (self.repo / '.mashu' / 'check.sh').chmod(0o755)
        v2 = _commit_all(self.repo, 'v2 with check.sh calling agy_hooks')

        # 4. 走完整 release_runtime（含临时 worktree 跑 check.sh + 切快照 + 模拟服务重启）
        restarts = []
        res = studio.release_runtime(self.conn, sha=v2, actor='executive', restart_fn=lambda: restarts.append(1))
        self.assertEqual(res['sha'], v2)
        self.assertEqual(len(restarts), 1)

        # 验证 hooks.json 仍然指向正式 repo/bin/mashu（没有被临时 worktree 覆盖）
        data2 = json.loads(hooks_path.read_text())
        self.assertIn(expected_bin, data2['mashu']['Stop'][0]['command'])
        self.assertNotIn('mashu-release-', data2['mashu']['Stop'][0]['command'])

        # 5. 模拟 hooks.json 曾经漂移到已删路径，服务重启启动项 ensure_agy_hooks 立即自愈
        drifted = json.loads(hooks_path.read_text())
        drifted['mashu']['Stop'][0]['command'] = (
            'if [ -n "$MASHU_SESSION" ]; then /tmp/deleted-wt/bin/mashu hook-stop --agy 2>/dev/null || echo \'{"decision":"stop"}\'; else echo \'{"decision":"stop"}\'; fi'
        )
        hooks_path.write_text(json.dumps(drifted, ensure_ascii=False, indent=2) + '\n')
        studio.ensure_agy_hooks(self.conn)
        healed = json.loads(hooks_path.read_text())
        stop_cmd = healed['mashu']['Stop'][0]['command']
        self.assertIn(expected_bin, stop_cmd)

        # 6. 模拟已在跑的 agy 进程触发 Stop hook（真正执行 hooks.json 里的命令串）
        payload = json.dumps({'conversationId': conv_id, 'transcriptPath': str(tp), 'terminationReason': 'NO_TOOL_CALL'})
        proc = self._run_cmd(['bash', '-c', stop_cmd], extra_env={'MASHU_SESSION': '401'}, stdin_text=payload)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(json.loads(proc.stdout.strip()), {'decision': 'stop'})

        # 7. 数据库里 cam 401 已恢复 idle 且 last_stop >= last_active，回复已转发
        cam = studio.camera(self.conn, 401)
        self.assertEqual(cam['state'], 'idle')
        self.assertGreaterEqual(cam['last_stop'], cam['last_active'])
        rep = studio.one(self.conn, 'SELECT text FROM messages WHERE camera_id=401 AND kind="reply"')
        self.assertIsNotNone(rep)
        self.assertIn('重启后回合正常收尾', rep['text'])


class TestReconcileStuckAgyStops(Base):
    """覆盖卡在 running（漏收 Stop hook）的 agy 会话自动恢复正确状态，且不误伤真正忙碌中的会话。"""

    def setUp(self):
        super().setUp()
        self.repo = self.make_repo('proj')
        self.film, _ = studio.greenlight(self.conn, self.repo, 'proj', '测试项目')

    def _make_agy_crew(self, slug, conv_id, last_active, last_stop, wrap_reason=None):
        _, key, _ = studio.pitch(self.conn, 'proj', slug, f'需求 {slug}')
        studio.tick(self.conn)
        c = studio.active_crew(self.conn, 'proj', key)
        studio.meta_set(self.conn, f'camprov:{c["id"]}', 'gemini')
        studio.meta_set(self.conn, f'provider:{conv_id}', 'gemini')
        pref_applied = json.dumps(studio.session_pref(self.conn, c, 'gemini'), sort_keys=True)
        self.conn.execute(
            'UPDATE cameras SET claude_sid=?, state="running", last_active=?, last_stop=?, wrap_reason=?, pref_applied=? WHERE id=?',
            (conv_id, last_active, last_stop, wrap_reason, pref_applied, c['id']),
        )
        self.conn.commit()
        return key, studio.camera(self.conn, c['id'])

    def test_reconcile_recovers_stuck_running_camera_and_triggers_wrap(self):
        now = time.time()
        key, cam = self._make_agy_crew('stuck-wrap', 'conv-stuck-296', now - 1200, now - 2400, wrap_reason='完成')
        # 标为全部阶段已完成，模拟 cam 296（mashu finish 后漏收 Stop 卡在 running）
        data = studio.seq_state(self.film, key)
        for st in data['stages']:
            st['status'] = '已完成'
        studio.save_state(self.film, key, data)

        _write_agy_transcript(studio.GEMINI_HOME, 'conv-stuck-296', [
            {'step_index': 0, 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': '2026-11-30T08:00:00Z', 'content': '做完收尾'},
            {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': '2026-11-30T08:05:00Z',
             'content': '已全部定稿并完成交付。', 'tool_calls': []},
        ], mtime=now - 120)

        with mock.patch.object(studio, 'screen', return_value='───\n>\n───\n安宁 · Gemini · 上下文 28%'):
            studio.tick(self.conn)

        after = self.cam(cam['id'])
        self.assertEqual(after['state'], 'idle')
        self.assertGreaterEqual(after['last_stop'], after['last_active'])
        # handle_wrap 也紧接着跑完：已完成且启用 linger，wrap_reason 清空
        self.assertIsNone(after['wrap_reason'])
        # 漏发的最终回复也补发到了对话，且再跑一拍不会重复发
        reps = studio.rows(self.conn, 'SELECT text FROM messages WHERE camera_id=? AND kind="reply"', cam['id'])
        self.assertEqual(len(reps), 1)
        self.assertIn('已全部定稿并完成交付', reps[0]['text'])
        ev = studio.one(self.conn, 'SELECT * FROM events WHERE kind="agy-stop-recovered" AND camera_id=?', cam['id'])
        self.assertIsNotNone(ev)

        with mock.patch.object(studio, 'screen', return_value='───\n>\n───\n安宁 · Gemini · 上下文 28%'):
            studio.tick(self.conn)
        self.assertEqual(len(studio.rows(self.conn, 'SELECT id FROM messages WHERE camera_id=? AND kind="reply"', cam['id'])), 1)

    def test_reconcile_does_not_touch_genuinely_busy_agy_sessions(self):
        now = time.time()
        # 场景 1：最后一步还有未完成的工具调用（tc != []）
        _, c_tool = self._make_agy_crew('busy-tool', 'conv-busy-tool', now - 200, 0)
        _write_agy_transcript(studio.GEMINI_HOME, 'conv-busy-tool', [
            {'step_index': 0, 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': '2026-11-30T08:00:00Z',
             'content': '', 'tool_calls': [{'name': 'run_command', 'args': {'CommandLine': '"sleep 60"'}}]},
        ], mtime=now - 120)

        # 场景 2：最后一步是刚发出的 USER_INPUT（模型正在思考）
        _, c_think = self._make_agy_crew('busy-think', 'conv-busy-think', now - 200, 0)
        _write_agy_transcript(studio.GEMINI_HOME, 'conv-busy-think', [
            {'step_index': 0, 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': '2026-11-30T08:00:00Z', 'content': '继续'},
        ], mtime=now - 120)

        # 场景 3：transcript 刚刚更新（静默不满 AGY_STOP_IDLE_SECONDS）
        _, c_fresh = self._make_agy_crew('busy-fresh', 'conv-busy-fresh', now - 200, 0)
        _write_agy_transcript(studio.GEMINI_HOME, 'conv-busy-fresh', [
            {'step_index': 0, 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': '2026-11-30T08:00:00Z',
             'content': '刚写完', 'tool_calls': []},
        ], mtime=now - 5)

        # 场景 4：终端屏幕还在转圈（Running command...）
        _, c_spin = self._make_agy_crew('busy-spin', 'conv-busy-spin', now - 200, 0)
        _write_agy_transcript(studio.GEMINI_HOME, 'conv-busy-spin', [
            {'step_index': 0, 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': '2026-11-30T08:00:00Z',
             'content': '完了', 'tool_calls': []},
        ], mtime=now - 120)

        def fake_screen(pane):
            if pane == c_spin['pane']:
                return '⢿  Running command...\n───\n> Auto mode\n───'
            return '───\n>\n───'

        with mock.patch.object(studio, 'screen', side_effect=fake_screen):
            studio.reconcile_agy_stops(self.conn, now=now)

        for c in (c_tool, c_think, c_fresh, c_spin):
            cur = self.cam(c['id'])
            self.assertEqual(cur['state'], 'running', f'{c["seq_key"]} should remain running')
            self.assertEqual(cur['last_stop'], 0)


class TestDeliveryDoesNotWakeHandedOffSession(AdapterBase):
    """覆盖 cysj #568 第 3 项：交班后的投递不唤醒旧会话，等新会话起来再投；on_idle 判过交班的会话不再收投递。"""

    def _idle(self, cam):
        self.stop_turn(self.cam(cam['id']), '已 wf handoff 交接')
        return self.cam(cam['id'])

    def test_note_after_handoff_within_sync_window_goes_to_new_session_not_old(self):
        """即使距上次 sync 不足 SYNC_SECONDS，刚空闲并已交班的会话收到新消息时，先跑 on_idle 换新会话再把消息投给新会话。"""
        # 把假适配器的 SYNC_SECONDS 改成 60，模拟 cysj 20 秒轮询间隔窗口内收到消息
        ap = self.docs / 'adapter.py'
        ap.write_text(ap.read_text().replace('SYNC_SECONDS = 0', 'SYNC_SECONDS = 60'))
        studio._adapter_mods.clear()
        studio._adapter_jobs.clear()

        key, cam = self.new('1173-handoff')
        self.launched(key)
        # 刚跑过一次 sync（进入 60 秒节流窗口）
        studio._adapter_jobs['ws'] = {'at': time.time(), 'thread': None, 'result': None}

        # 旧会话交班并结束本轮
        cam = self._idle(cam)
        old_name = cam['name']
        self.put(idle={key: dict(action='continue', note='wf handoff：开发完成', prompt='[系统] 你是新会话，负责独立 Review')})

        # 在 60 秒 sync 窗口内，子脑发来补充指令
        studio.post(self.conn, 'producer', f'ws/{key}', 'note', '新提示词说明 e20bd65', target=f'crew:ws/{key}')
        studio.tick(self.conn)

        # 旧会话必须已结束、且绝未收到这条补充指令
        old = self.cam(cam['id'])
        self.assertEqual(old['state'], 'ended')
        new = studio.active_crew(self.conn, 'ws', key)
        self.assertIsNotNone(new)
        self.assertNotEqual(new['id'], cam['id'])

        # 再跑一拍把消息投给新会话
        studio.tick(self.conn)
        log = wait_for(lambda: ('IN[' in self.logtext('crew', 'ws', key)) and self.logtext('crew', 'ws', key))
        self.assertNotIn(f'IN[{old_name}]:', log)
        self.assertIn(f'IN[{new["name"]}]:', log)
        self.assertIn('新提示词说明 e20bd65', log)

    def test_session_marked_handoff_by_on_idle_never_receives_deliveries(self):
        """on_idle 已判过交班的会话（即使当时临时变忙还没立刻结束）绝不再接收投递；空闲后立刻换新会话并由新会话收消息。"""
        key, cam = self.new('1173-marked')
        self.launched(key)
        old_name = cam['name']
        # 模拟 on_idle 在后台判了交班，但落地瞬间会话临时变忙（last_active > last_stop）
        act = dict(action='continue', note='wf handoff：待换人', prompt='[系统] 新会话接手')
        studio.apply_adapter_result(self.conn, self.film, dict(sync=None, idle=[(self.cam(cam['id']), act)], checked=[]))
        # 旧会话此时仍在 running（未立刻结束），但已记下 adapter-handoff:<cid>
        self.assertEqual(self.cam(cam['id'])['state'], 'running')
        self.assertTrue(studio.meta_get(self.conn, f'adapter-handoff:{cam["id"]}'))

        # 此时发消息给该功能：deliver 不得投给旧会话
        studio.post(self.conn, 'producer', f'ws/{key}', 'note', '等新会话收的消息', target=f'crew:ws/{key}')
        studio.deliver(self.conn)
        pending = studio.one(self.conn, 'SELECT delivered FROM messages WHERE text="等新会话收的消息"')
        self.assertEqual(pending['delivered'], 0)
        self.assertNotIn(f'IN[{old_name}]:', self.logtext('crew', 'ws', key))

        # 旧会话终于结束这一轮 → 下一拍自动换新会话并把暂存消息投给新会话
        self._idle(cam)
        studio.tick(self.conn)
        self.assertEqual(self.cam(cam['id'])['state'], 'ended')
        new = studio.active_crew(self.conn, 'ws', key)
        self.assertIsNotNone(new)
        self.assertNotEqual(new['id'], cam['id'])
        studio.tick(self.conn)
        log = wait_for(lambda: (f'IN[{new["name"]}]:' in self.logtext('crew', 'ws', key)) and self.logtext('crew', 'ws', key))
        self.assertNotIn(f'IN[{old_name}]:', log)
        self.assertIn('等新会话收的消息', log)

    def test_normal_idle_session_without_handoff_still_receives_note_immediately(self):
        """未交班的普通空闲会话收到消息时，on_idle 判 None 后立刻照常投递，不卡消息。"""
        ap = self.docs / 'adapter.py'
        ap.write_text(ap.read_text().replace('SYNC_SECONDS = 0', 'SYNC_SECONDS = 60'))
        studio._adapter_mods.clear()
        studio._adapter_jobs.clear()

        key, cam = self.new('1174-normal')
        self.launched(key)
        studio._adapter_jobs['ws'] = {'at': time.time(), 'thread': None, 'result': None}
        cam = self._idle(cam)
        self.put(idle={})

        studio.post(self.conn, 'producer', f'ws/{key}', 'note', '继续改这里', target=f'crew:ws/{key}')
        studio.tick(self.conn)
        log = wait_for(lambda: ('继续改这里' in self.logtext('crew', 'ws', key)) and self.logtext('crew', 'ws', key))
        self.assertIn(f'IN[{cam["name"]}]:', log)

    def test_wrap_reason_defers_delivery_until_relaunch(self):
        """原生 mashu finish（wrap_reason 已设）待换会话期间收到消息：不唤醒旧会话，换完新会话后再投。"""
        key, cam = self.new('plain-wrap')
        self.launched(key)
        old_name = cam['name']
        # 标记 wrap_reason（仍在这一轮末尾，还没 Stop）
        self.conn.execute('UPDATE cameras SET wrap_reason="上下文交接" WHERE id=?', (cam['id'],))
        self.conn.commit()
        studio.post(self.conn, 'producer', f'ws/{key}', 'note', '交给接班会话', target=f'crew:ws/{key}')
        studio.deliver(self.conn)
        pending = studio.one(self.conn, 'SELECT delivered FROM messages WHERE text="交给接班会话"')
        self.assertEqual(pending['delivered'], 0)
        self.assertNotIn(f'IN[{old_name}]:', self.logtext('crew', 'ws', key))

        # 旧会话本轮结束 → handle_wrap 换新会话 → 下一拍投递给新会话
        self.stop_turn(self.cam(cam['id']), '交接完成')
        studio.tick(self.conn)
        self.assertEqual(self.cam(cam['id'])['state'], 'ended')
        new = studio.active_crew(self.conn, 'ws', key)
        self.assertIsNotNone(new)
        self.assertNotEqual(new['id'], cam['id'])
        studio.tick(self.conn)
        log = wait_for(lambda: ('交给接班会话' in self.logtext('crew', 'ws', key)) and self.logtext('crew', 'ws', key))
        self.assertIn('交给接班会话', log)

    def test_threaded_recovered_stop_holds_delivery_for_on_idle(self):
        """生产异步模式（ADAPTER_THREADED=True）下，即使 last_stop 距今超过 15 秒（如兜底恢复的旧停止时间），
        首次待投递也会等异步 on_idle 跑完，交班后消息投给新会话而不唤醒旧会话。"""
        ap = self.docs / 'adapter.py'
        ap.write_text(ap.read_text().replace('SYNC_SECONDS = 0', 'SYNC_SECONDS = 60'))
        studio._adapter_mods.clear()
        studio._adapter_jobs.clear()

        key, cam = self.new('1175-threaded')
        self.launched(key)
        old_name = cam['name']
        # 模拟很久前就停下、刚被兜底恢复为 idle（last_stop = now - 300）
        now = time.time()
        self.conn.execute('UPDATE cameras SET state="idle", last_active=?, last_stop=? WHERE id=?',
                          (now - 360, now - 300, cam['id']))
        self.conn.commit()
        studio._adapter_jobs['ws'] = {'at': now, 'thread': None, 'result': None}
        self.put(idle={key: dict(action='continue', note='wf handoff：恢复后交班', prompt='[系统] 新会话接手')})

        studio.post(self.conn, 'producer', f'ws/{key}', 'note', '绝不能唤醒旧会话', target=f'crew:ws/{key}')

        saved_threaded = studio.ADAPTER_THREADED
        studio.ADAPTER_THREADED = True
        try:
            # 第一拍：adapters_tick 起异步 on_idle 线程，deliver 暂缓投递
            studio.tick(self.conn)
            pending = studio.one(self.conn, 'SELECT delivered FROM messages WHERE text="绝不能唤醒旧会话"')
            self.assertEqual(pending['delivered'], 0)
            self.assertNotIn(f'IN[{old_name}]:', self.logtext('crew', 'ws', key))

            # 等后台 on_idle 线程跑完
            wait_for(lambda: (studio._adapter_jobs.get('ws') or {}).get('result') is not None, timeout=5)
            # 第二拍：落地交班、结束旧会话、启动新会话
            studio.tick(self.conn)
            self.assertEqual(self.cam(cam['id'])['state'], 'ended')
            new = studio.active_crew(self.conn, 'ws', key)
            self.assertIsNotNone(new)
            self.assertNotEqual(new['id'], cam['id'])

            # 第三拍：投递给新会话
            studio.tick(self.conn)
            log = wait_for(lambda: (f'IN[{new["name"]}]:' in self.logtext('crew', 'ws', key)) and self.logtext('crew', 'ws', key))
            self.assertNotIn(f'IN[{old_name}]:', log)
            self.assertIn('绝不能唤醒旧会话', log)
        finally:
            studio.ADAPTER_THREADED = saved_threaded


if __name__ == '__main__':
    unittest.main()
