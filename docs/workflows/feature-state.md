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
mashu feature budget --budget 4000万 [--confirm-over]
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
- token 用量只记账（12-02 用户定：不让子脑和执行者考虑预算，高效开发即可）：`feature_total_tokens` 累计功能用量（含缓存读写）供网页展示与自迭代用量异常统计；没有 `budget_guard` 巡检，不发 80% 通报、不发超预算卡，`budget_hold` 挂起已删除；开功能、开工、拉起会话、交接都不校验预算。`state.budget` 仍可由 `mashu feature budget` 或方案「token 上限」行写入，只作展示。`.mashu/rules.md` 的 `token 上限` 行同样只作展示用途。没写合计时建功能按类型补默认（开发类 5000 万、调研/文档类 2000 万，rules.md 的上限优先），同样只作展示。
- 执行者的请示（`send up --type ask`）挂满 30 分钟（`crew_ask_park_minutes`）没回复：调度器给功能标阻塞「等请示 #N 回复：…」并让执行者写 handoff 后 `finish --reason "等请示 #N 回复"` 收工（空闲还不收工，再过 `handoff_grace_minutes` 由调度器代写交接停掉）；卡被回复或结案后自动解除阻塞并拉起新会话从 handoff 续做。
- 阻塞功能的用户卡（开工、`prod`/`irreversible`、外部发布批准、`--human`）超 2 小时合并发桌面通知，并逐张记结构化 `card-stale-notify` 事件（带卡号、功能、卡类型及是否停掉空闲执行者）；只能真人处理的未过时卡不再唤起子脑，若执行者空闲且无后台任务则自动 `feature block` 并停掉执行者，用户答复后自动解除并拉起。
- 到用户手上的卡减量（#51）：
  - 外部卡按 ref 分组，不同 ref 之间不再互相取代。
  - 发给用户的卡，同来源、同内容、还开着的，30 分钟内只建一张。
  - 发给用户的 fyi/done 通报记入简报，不出卡片。
  - 同项目 10 分钟内有未答的用户卡时，新来的非必须卡并入它：meta 记 `merged_into`，route 记 `merge`，卡仍留在待处理里。开工、闸门、阶段确认、外部、`--human`、验收、上线卡不并入。
  - 用户 10 分钟内在该项目或主对话说过话、或在网页上操作过该项目时，不弹桌面通知；用户不在时，10 分钟内只弹一次。
  - 「还有 N 张卡在等你」只催阻塞卡。
  - 回放：`python3 tests/card_replay.py <studio.db 只读副本>`。
- 已完成（含子脑已放行的自动检查失败）、完成通报已结、无未结卡、无阻塞、不在等结单审核、会话已退出且 24 小时内无新用户消息的功能自动归档；归档审计区分来源 `auto|bulk|single` 与批次号（一键归档按 1 次用户操作统计）；归档前确认会话已退出；归档后被消息唤起自动取消归档并记 `archive-wake` 原因，已完成/归档功能仍有活会话或被唤起时标「收尾后追加中」（#57：只记事件和协作板一行，同一功能一天最多一条，不附范围重叠、不发子脑 / 频道消息；真冲突由 tick 里的 git merge-tree 预演另行提醒）。wf 结单待审或刚被打回时保持「等结单审核」、不自动归档，打回后通知子脑决定是否叫回执行者。
- 自迭代 12-01 调度器闭环（#29）：① 用量补记——`refresh_running_usage` 每 60 秒按 transcript `(mtime_ns, size)` 补记用量（单会话预算与中途拦截已于 12-02 取消，不再有 `budget_sess_stop` 与 PreToolUse 预算拦截）；`mashu feature budget` 第 2 次起追加必须带 `--reason` 与 `--remaining`。② 执行者 / 子脑回复剥掉代码块、行内代码、URL、路径后超 40 字符且中文占比 <20%：记 `reply-non-chinese/warn` 并注入一次中文重发指令（重发后那条不再触发）。③ `mashu feature block --until-done '#N,#M'` 写 `wait_for`，`feature_wait_tick` 在依赖全部完成 / 归档或有新提交时自动解阻塞并唤醒；执行者 `sleep` >300 秒、`watch`、cron 类排程被拦并记 `poll-detected/warn`。④ 阻塞型用户卡等满 6 小时记 `card-stale-blocking` 事件（用户离线间隔 >1 小时不计入，仅阻塞功能且活跃累计 >6 小时才是 warn），`/api/state` 返回 `stale_blocking_banner`，网页顶部给可收起的聚合提示；人工卡被转回 / 催办给子脑记 `human-card-reassigned/warn`。⑤ 用户手动 / 批量归档写 `user_archived`，被唤起后会话退出且无阻塞 / 未结卡时 `auto_archive_tick` 立即归档回去（审计与事件 `auto-rearchive`），所有归档审计带 `state_cat`。⑥ 功能未完成、无未结卡 / 阻塞 / 后台任务、回复末尾没写「需要你：<动作>」的执行者空闲 ≥10 分钟，注入一次 `idle-nudge`（同一停顿一次，同一执行者 1 小时内不再催）。

## 相关节点

[执行者手册](../references/roles/crew.md) · [上下文交接](context-handoff.md)
