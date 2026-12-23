"""事项相关测试的公共底座：临时数据目录 + 临时工程，不碰真实 state、不开真实 tmux 窗格。
辅助模块不以 test_ 开头，unittest discover 不会当用例收集。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))

import studio  # noqa: E402
from items import api, bots, bus, db as item_db, runtime, service, store, sync, types  # noqa: E402,F401


class ItemsCase(unittest.TestCase):
    PROJECT = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mashu-items-test-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        home, overrides = studio.HOME, dict(studio.CONFIG_OVERRIDES)

        def restore():
            studio.HOME = home
            studio.CONFIG_OVERRIDES.clear()
            studio.CONFIG_OVERRIDES.update(overrides)

        self.addCleanup(restore)
        studio.HOME = self.base / 'state'
        studio.HOME.mkdir()
        for name, value in (('AGY_HOOKS', self.base / 'agy' / 'hooks.json'), ('GEMINI_HOME', self.base / 'gemini')):
            patcher = mock.patch.object(studio, name, value)     # 全局配置指到临时目录
            patcher.start()
            self.addCleanup(patcher.stop)
        studio.CONFIG_OVERRIDES.clear()
        studio.CONFIG_OVERRIDES.update(notify=False, self_iterate_weekly_enabled=False)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in ('MASHU_SESSION', 'MASHU_ROLE', 'MASHU_FILM', 'MASHU_SEQ'):
            os.environ.pop(k, None)
        patcher = mock.patch.object(studio, 'agent_depth', lambda pid=None: 0)   # 测试本身可能跑在 agent 里
        patcher.start()
        self.addCleanup(patcher.stop)
        self.conn = studio.db()
        self.addCleanup(self.conn.close)
        self.film = None
        if self.PROJECT:
            self.repo = self.base / 'proj'
            self.repo.mkdir()
            for args in (['init', '-b', 'main'], ['config', 'user.email', 't@example.com'], ['config', 'user.name', 'T']):
                subprocess.run(['git', *args], cwd=self.repo, check=True, capture_output=True)
            (self.repo / 'README.md').write_text('# proj\n')
            subprocess.run(['git', 'add', 'README.md'], cwd=self.repo, check=True, capture_output=True)
            subprocess.run(['git', 'commit', '-m', 'init'], cwd=self.repo, check=True, capture_output=True)
            self.film, _ = studio.greenlight(self.conn, str(self.repo), 'demo', '演示项目')

    def item(self, **kw):
        kw.setdefault('title', '一件事')
        kw.setdefault('actor', store.OWNER)
        return store.create(self.conn, **kw)

    def cli(self, *argv, session=None):
        """跑一条 mashu 命令，返回 (退出码, 输出)。session = 会话行时以那个会话的身份跑。"""
        out, code = io.StringIO(), 0
        env = dict(MASHU_SESSION=str(session['id'])) if session else {}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                studio.main(list(argv))
            except SystemExit as exc:
                code = getattr(exc, 'exit_code', exc.code)
                if not getattr(exc, 'printed', True):
                    out.write(str(exc))
        return code, out.getvalue()

    def cli_json(self, *argv, session=None):
        code, out = self.cli(*argv, '--json', session=session)
        return code, json.loads(out.strip().splitlines()[-1])
