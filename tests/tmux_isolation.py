"""测试用 tmux 隔离（#36）：每个用例一台独立 tmux 服务器（专用 socket + 专用会话名），用例结束 kill-server。

正式麻薯跑在默认 socket 的 mashu-studio 会话里；测试如果不隔离，调度器会在那里开窗格（desk 窗口残留）。
辅助模块不以 test_ 开头，unittest discover 不会把它当用例收集。"""

import contextlib
import os
import subprocess
import uuid


def _kill_and_forget(sock):
    """杀掉测试服务器，并删掉它的 socket 文件：tmux 退出后不一定自己删，以前每个用例留下一个死 socket（#36 安全评审第 5 条）。
    socket 目录是 tmux 固定的 /tmp/tmux-<uid>（可用 TMUX_TMPDIR 覆盖）；文件名带进程号和随机串，只删本用例自己的。"""
    subprocess.run(['tmux', '-L', sock, 'kill-server'], capture_output=True)
    base = os.environ.get('TMUX_TMPDIR') or '/tmp'
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(base, f'tmux-{os.getuid()}', sock))


def isolate_tmux(case):
    """把 studio 的 tmux 指到测试专用 socket / 会话名；返回 socket 名。"""
    import studio

    sock = f'mashu-test-{os.getpid()}-{uuid.uuid4().hex[:8]}'
    keys = ('tmux_socket', 'tmux_session')
    saved = {k: studio.CONFIG_OVERRIDES[k] for k in keys if k in studio.CONFIG_OVERRIDES}

    def restore():
        # 只还原本函数改过的两个键：外层用例已设的值原样放回去
        for k in keys:
            studio.CONFIG_OVERRIDES.pop(k, None)
        studio.CONFIG_OVERRIDES.update(saved)

    studio.CONFIG_OVERRIDES.update(tmux_socket=sock, tmux_session='test')
    case.addCleanup(restore)
    case.addCleanup(_kill_and_forget, sock)
    return sock
