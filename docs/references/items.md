---
km_id: reference.mashu-items
km_type: reference
domain: mashu
status: active
owner: mashu
last_verified: 2026-12-23
source_of_truth:
  - mashu/items/
  - mashu/prompts/manager.md
  - mashu/prompts/bot.md
  - mashu/prompts/worker.md
validated_by:
  - tests/test_items.py
  - tests/test_items_workers.py
  - tests/test_items_memory.py
  - tests/test_items_maintain.py
  - tests/test_items_import.py
  - tests/test_items_web.py
tags:
  - domain:mashu
related:
  - reference.index-docs
  - reference.mashu-items-api
---

# Mashu 工作台：Task、bot、worker

机主 → 麻薯 → 工作区 bot → worker。Task 是中心；麻薯是唯一总对接人。实现在 `mashu/items/`，`studio.py` / `server.py` 只接线。

## 硬规则（代码强制）

- Task 列表只由机主定：bot / worker 只能 `mashu task propose`，麻薯合并后问机主。
- 派 worker 必须挂在机主列表里的 Task 上；麻薯不直接派；`先放着` 的不派。
- `waiting` 写明等什么、什么叫醒；`needs_you` 只由问题或成品产生；headline ≤40 字；事件只追加。
- status 消息不叫醒任何人；bot / worker 不直接找机主。
- worker 停了没交代由系统发现；同一 Task 连续 3 次没做成停止重派，转机主。
- 改 Soul 要带机主这一轮的原话；worker 不能改任何 Soul / 记忆。
- 自动维护总开关默认关。

## 常用命令

```bash
mashu task list | show <n> [--full|--events] | add --title … --bot … --brief …
mashu task dispatch <n> --brief …        # 工作区 bot 派 worker
mashu task deliver <n> "…" --file 图      # worker → bot 核对；bot → 机主验收
mashu task wait <n> "等什么" --wake-at|--wake-item|--wake-note …
mashu hub tree | bots | bot add 名字 --workspace 工作区 | workspace add id 名字
mashu hub memory add|replace|forget|list|undo    mashu hub soul show|edit|undo|propose
mashu hub maintain status | enable-all | disable | run | check | brief | undo <记录号>
mashu import orca|workbench [--apply] [--bot 名]   # 默认只预演
```

## 新增事项类型

在 `<运行数据>/item-types/<id>.jsonc` 放一个定义文件（照 `mashu/items/types/`），`mashu task type-check` 检查，不用改代码。
归类用 `mashu task group add <id> <名字> [--parent 父] [--project 项目]`。

## 运行数据（都在 `state/`，不进 git）

`bots/<id>/`（soul.md、memory.md、memory/、skills/）、`shared/preferences.md`、`items/assets/`、`work/<编号>/`、`item-types/`、`item-groups.jsonc`。

## 升级与回退

- 升级：启动服务即建新表、把项目下的 bot 登记成工作区 bot（人格与记忆复制进家目录，原文件不动）。全是新表新列，旧表不改。
  建议升级前先备份：`sqlite3 state/studio.db ".backup state/studio.db.before-workbench"`。
- 回退：`mashu hub stop`（收掉 bot / worker 会话）→ 停服务 → 换回旧版本启动。旧版本忽略新表；历史、功能、审批卡都在原表里。
  回退期间改在项目目录里的记忆，再次升级不会覆盖家目录里已有的文件。

从停用很久的旧版本升级时，先把库里残留的旧会话标为结束、停掉旧定时任务、结掉没人要的旧上报，
否则调度器一开就会恢复它们。`studio.json` 的 `settings.feature_automation: false` 让旧功能线不再自己动
（清 worktree、自动归档、项目适配器、催办转交、发布请求、自迭代），手动操作照常；改回 `true` 即恢复。

## 本机打开

见 [事项网页接口 v1](items-api.md) 的「本机看演示数据」。
