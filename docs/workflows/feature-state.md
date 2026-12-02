---
km_id: workflow.feature-state
km_type: workflow
domain: mashu
status: active
owner: mashu
last_verified: 2026-11-30
source_of_truth:
  - mashu/studio.py
validated_by:
  - manual-code-review
tags:
  - domain:mashu
related:
  - reference.index-docs
  - reference.role-crew
  - workflow.context-handoff
---

# 功能状态文件、验收标准与改动范围

## 目标

每个功能的事实都落在 `.mashu/features/<编号-名称>/`，换哪个会话都能接上。

编号跨设备不撞：`new-feature` 取号用「本机数据库和 `.mashu/features/` 文件夹两边的最大编号 + 1」。另一台机器开的功能随 git 拉过来后，调度器（features 目录有变化时）和 `mashu status` 会按它的 `state.json` 登记进本机（key、编号、slug、标题、摘要），不派执行者，并通知主脑；同一编号对应多个 key 时记 `seq-num-conflict` 并告警。

## 输入

- `state.json`：状态文件，记录各阶段状态和交接镜像，是**事实来源**。只能用 `mashu feature …` 改。带 `workdir`（相对工程根目录的子目录）时，执行者在那个子目录里启动，这个子目录也自动算进改动范围；带 `adapter` 的是项目适配器自己的字段。
- `acceptance.json`：验收标准，每条只有通过 / 不通过。只能用 `mashu ac …` 改；条目在方案阶段定，之后只能改状态。
- `handoff.md`：交接文档（见 [上下文交接](context-handoff.md)），旧版本在 `handoffs/`。
- `docs/`：`requirement.md`、`design.md`、`review.md`、`release.md`。
- `tests/`：测试结果、自动检查输出。

## 步骤

收到“继续 …”时系统会附上状态摘要（和 handoff.md）。先读摘要，再按状态行动：进行中 → 接着做；待确认 → 先问；已完成 → 交接。发现项目说明缺了或错了，顺手补上，只写事实。

```
mashu feature status
mashu feature set <阶段号> <未开始|进行中|待确认|已完成|跳过> [--note "…"]
mashu handoff --now "做到哪" --next "下一步" [--open "未决事项"] [--files "改了哪些文件、提交"] [--evidence "命令和结果"] [--risk "…"] [--docs "回写节点或无需修改的理由"]
mashu feature handoff --progress … --next …      # 旧写法，效果同上
mashu feature block --text "阻塞原因"            # 解除：mashu feature block --clear
mashu feature budget --budget 4000万 --session-budget 8000万 [--confirm-over]
mashu ac add "WHEN … THE system SHALL …"         # 任何阶段都能加
mashu ac pass AC-1 --evidence "命令和结果"  /  mashu ac fail AC-1 --evidence "…"  /  mashu ac list
mashu claim "src/export/**" "tests/export/**" [--add]
mashu sync "接口已提交，等待联调"
mashu peer 12 "请确认导出接口"                   # 默认记为等待对方回复；只通知加 --fyi
```

左栏与 `/api/state` 的会话状态在原有大类（空闲 / 执行中 / 阻塞 / 待回复 / 待审批 / 等待后台任务 / 已完成 / 已归档）基础上新增「等会话回复」（`peer`）、「收尾后追加中」（`followup`，已完成/归档但仍有活会话或被唤起）与「等结单审核」（`close_pending`，外部 wf 结单待审或刚被打回），每个会话和子脑/主脑都会附带一行状态详情（等谁审批/回复、等哪个会话、排队原因、后台任务简述、阻塞原因、待重启服务、上次回复首句等）。

## 停止条件

全部阶段已完成 → `mashu finish` 后执行者收工。

- 功能标签下既有 `docs/` 外的提交又没有文档改动时，在 `handoff --docs` 写一句无需回写的理由即可。
- 本功能删除其他功能提交过的 Markdown 一级到三级标题时，完成检查会报告原功能编号。恢复小节，或在获得用户确认后通过 `--docs '允许删除 #N「标题」及其依据'` 说明。
- 带 check 的阶段在工程脚本之外校验涉及的知识地图，并按 `workdir` / `touches` 遍历嵌套 git 仓库和 submodule 统计提交（按 SHA 去重）。自动检查失败时不静默结单，发标 ⚠ 的复核卡给子脑，放行须写原因并记入状态文件。以该仓库首个功能提交之前的版本为基线，原有错误只提示。项目可在 `.mashu/docs-governance.json` 写 `{"validate":"warn"}` 改为只提示，cysj 默认使用该模式。
- 同一 git 仓库存在 ≥2 个活跃执行者时，PreToolUse hook 拦截不带 `-- <路径>` 的 `git commit`，避免共享暂存区串提交（仅检查与当前仓库相关的活跃执行者并复用 `state/cache/feature-git.json` 缓存）。
- token 预算（含缓存读写）由调度器巡检强制：`new-feature` / 网页开功能与所有拉起会话路径（`request_crew` / `deliver` / 交班 / `relaunch` / `fresh_session`）共用 `validate_feature_budget` 校验结构化 `state.budget`（缺合计预算时开功能写入明确的默认合计预算并在开工卡展示；存量缺项拉起前由子脑补写或确认超额）。单会话到线发一次交接提醒（执行者、子脑、主脑均适用，不看上下文比例），执行者到 1.5 倍或功能合计超预算给子脑发卡（不强杀）；自迭代用量异常只读结构化 `state.budget` 并复用 `feature_total_tokens` 累计口径。
- 功能合计预算：累计到 80% 给子脑发一次通报；超 100% 且子脑没对这个上限 `--confirm-over` 时，执行者下次交接（finish 换会话或强制交接）照常写 handoff，但不自动拉起接班会话，功能标阻塞「功能累计 token 超预算…」并确保子脑手上有追加预算的卡；`mashu feature budget --budget <新合计>` 或 `--confirm-over` 后自动解除并拉起续做。状态文件没写合计时，用工程 `.mashu/rules.md` 里固定格式的一行 `token 上限：N 万（合计）`（也认 亿 / 千万 / M 等）作为本项目所有功能的默认合计。
- 执行者的请示（`send up --type ask`）挂满 30 分钟（`crew_ask_park_minutes`）没回复：调度器给功能标阻塞「等请示 #N 回复：…」并让执行者写 handoff 后 `finish --reason "等请示 #N 回复"` 收工（空闲还不收工，再过 `handoff_grace_minutes` 由调度器代写交接停掉）；卡被回复或结案后自动解除阻塞并拉起新会话从 handoff 续做。
- 阻塞功能的用户卡（开工、`prod`/`irreversible`、外部发布批准、`--human`）超 2 小时合并发桌面通知，并逐张记结构化 `card-stale-notify` 事件（带卡号、功能、卡类型及是否停掉空闲执行者）；只能真人处理的未过时卡不再唤起子脑，若执行者空闲且无后台任务则自动 `feature block` 并停掉执行者，用户答复后自动解除并拉起。
- 已完成（含子脑已放行的自动检查失败）、完成通报已结、无未结卡、无阻塞、不在等结单审核、会话已退出且 24 小时内无新用户消息的功能自动归档；归档审计区分来源 `auto|bulk|single` 与批次号（一键归档按 1 次用户操作统计）；归档前确认会话已退出；归档后被消息唤起自动取消归档并记 `archive-wake` 原因，已完成/归档功能仍有活会话或被唤起时标「收尾后追加中」并通知子脑及声明范围重叠的执行者。wf 结单待审或刚被打回时保持「等结单审核」、不自动归档，打回后通知子脑决定是否叫回执行者。
- 自迭代 12-01 调度器闭环（#29）：① 单会话预算——`refresh_running_usage` 每 60 秒按 transcript `(mtime_ns, size)` 补记用量；执行者到 80% 提醒一次，到 100% 打标 `budget_sess_stop`，PreToolUse 只放行 `mashu handoff/finish/send/ask/tell/feature status|set|block` 与 git 提交类命令（子脑调高单会话预算后自动放行；OpenCode 回合结束才上报用量，拦不住，开工卡和 `new-feature` 输出会标明）；`mashu feature budget` 第 2 次起追加必须带 `--reason` 与 `--remaining`；`new-feature` 在单会话预算低于该平台近 14 天执行者会话 token 中位数（样本 ≥3）时提示。② 执行者 / 子脑回复剥掉代码块、行内代码、URL、路径后超 40 字符且中文占比 <20%：记 `reply-non-chinese/warn` 并注入一次中文重发指令（重发后那条不再触发）。③ `mashu feature block --until-done '#N,#M'` 写 `wait_for`，`feature_wait_tick` 在依赖全部完成 / 归档或有新提交时自动解阻塞并唤醒；执行者 `sleep` >300 秒、`watch`、cron 类排程被拦并记 `poll-detected/warn`。④ 阻塞型用户卡等满 6 小时记 `card-stale-blocking` 事件（用户离线间隔 >1 小时不计入，仅阻塞功能且活跃累计 >6 小时才是 warn），`/api/state` 返回 `stale_blocking_banner`，网页顶部给可收起的聚合提示；人工卡被转回 / 催办给子脑记 `human-card-reassigned/warn`。⑤ 用户手动 / 批量归档写 `user_archived`，被唤起后会话退出且无阻塞 / 未结卡时 `auto_archive_tick` 立即归档回去（审计与事件 `auto-rearchive`），所有归档审计带 `state_cat`。⑥ 功能未完成、无未结卡 / 阻塞 / 后台任务、回复末尾没写「需要你：<动作>」的执行者空闲 ≥10 分钟，注入一次 `idle-nudge`（同一停顿一次，同一执行者 1 小时内不再催）。

## 相关节点

[执行者手册](../references/roles/crew.md) · [上下文交接](context-handoff.md)
