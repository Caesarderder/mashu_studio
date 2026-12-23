"""麻薯后台：事项账本、独立 Bot、派工、自动维护、一次性导入。

    store.py    事项账本（事件只追加、带版本号、幂等键、附件）
    types.py    事项类型（JSONC 定义文件，加类型不改代码）
    api.py      网页接口 v1 的数据（ItemCard / home / 详情 / 动作）
    service.py  动作的副作用：批复转给审批卡、叫醒 bot 或 worker
    sync.py     审批卡 / 功能 ↔ 事项
    bots.py     独立 bot：注册表、家目录、从项目 bot 迁移
    bus.py      bot 与麻薯之间的消息（status 不叫醒任何人）
    runtime.py  bot / worker 会话、派工、没报告就停的发现
    maintain.py 每日整理、事项自查、简报
    importers.py 从 Orca / Workbench 一次性导入

studio.py 启动时把自己绑进来（host.studio），本包不直接 import studio：
命令行下 studio 是 __main__，再 import 一次会得到第二份模块。
"""
from . import host


def bind(studio_module):
    host.studio = studio_module
