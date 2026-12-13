# 麻薯电脑管家工程法典

> 子脑维护。最后更新 2026-12-12（星期六）。这个工程就是正在运行的麻薯系统本身，规则见 `.mashu/rules.md`（不重启服务、不动 `state/`、测试只用 `python3 -m unittest discover -s tests`）。
## 共同目标与验收

**目标**：麻薯 agent team（麻薯 → bot → worker，见 `.mashu/drafts/account-brain-design.md`）。眼下的重点有两个：一是让多台设备、多个账号的 bot 能可靠地互相通信；二是让「完成」由系统核对，不靠 agent 自觉。

**验收**：每个功能的 AC 写在方案里。交付后由子脑请主脑跑 `bin/mashu-dev release` 发布（网关改动另请主脑部署网关服务器），上线后子脑用 curl 核对才算上线。网页上的「重启服务」只重启当前版本，不换代码。

已结束功能的分工记录在 `.mashu/codex-archive.md`，不再注入会话。

> **main 冻结（2026-12-12 星期六 10:10 起，主脑定）：这批发布上线前，只合 #53 评审修复。其他功能做完先停在自己的 worktree 里，不要 land，也不要 mashu finish 触发合回；子脑也不再手动合回。上线后由子脑解除。**

## 在跑功能的分工（2026-12-12）

| 功能 | 隔离 | 负责的范围 | 方案 |
| --- | --- | --- | --- |
| #50 第 1 期底座：网关邮箱 + 设备身份 + 跨设备通信（代码已完成，等独立安全审查，未合回） | worktree | `gateway/store.py`、`gateway/tunnel.py`、`gateway/security.py`、`gateway/app.py`（只加邮箱、验签、审计相关）、`bin/mashu-remote`；`mashu/studio.py` 只改 `resolve_address`、`cmd_send`/`cmd_reply` 的跨设备分支、新增 `cmd_devices` 和收件落地；`docs/references/commands.md`；`tests/test_gateway_mailbox.py` | `.mashu/plans/agent-team-phase1-mailbox.md` |
| #51 卡片减量（已开工） | worktree | `mashu/studio.py`：`create_report`、`triage_reports`、简报函数、各处发给用户的系统卡；`mashu/prompts/producer.md`、`assistant.md`；`tests/test_user_card_reduction.py`。先交分析报告，子脑认可后再改代码 | `.mashu/plans/user-card-reduction.md` |
| #53 自迭代①稳定性（已开工） | worktree | `mashu/studio.py`：`all_feature_commits`、`cmd_release`、tick 里新增磁盘检查、拉起会话的 tmux 段、`health_guard`；`mashu/release_health.py`；`tests/test_selfiter_stability_1212.py` | `.mashu/plans/selfiter-stability-1212.md` |
| #54 自迭代②少打扰（已开工） | worktree | `mashu/studio.py`：`kickoff_*`、`kickoff_card_exec`、开工卡创建处、用户消息进频道的处理、英文回复检测；`mashu/server.py` 批量开工接口；`web/app.js`、`web/style.css` 只改开工卡与批量开工那段；`tests/test_selfiter_less_interrupt_1212.py` | `.mashu/plans/selfiter-less-interrupt-1212.md` |
| #49 跟进修（评审 6 条） | worktree | `mashu/worktrees.py` 合回段；`mashu/studio.py` 只改 #49 动过的函数：`done_land_gate`、`_wrap_land_blocked`、`landing_due`、`worktree_unlanded`、`archive_blocked_unlanded`、`auto_archive_tick`、`crew_linger_guard`、`handle_wrap`、适配器 done 段、`_tick` 中 pane 已死分支；`tests/test_done_land_guard.py` | `.mashu/features/49-done-land-guard/docs/review-followups.md` |
| #55 自迭代闭环（已开工） | worktree | `mashu/selfiter.py` 全归它；`mashu/prompts/self-iterate.md`；`mashu/studio.py` 只改自迭代 CLI 转发、周卡定时、多题卡创建调用；`web/app.js`、`web/style.css` 只改自迭代页；`mashu/selfiter_sources.py` 只建占位；`tests/regressions/**` | `.mashu/plans/selfiter-closed-loop.md` |
| #56 自迭代覆盖面（已开工） | worktree | `mashu/selfiter_sources.py` 的实现；`web/app.js` 只加埋点模块；`mashu/server.py` 的 `/api/ui-events`；`mashu/studio.py` 只改新表迁移、`brain_review_prompt`、`self-iterate propose` 参数；`gateway/portal.py` 埋点、`gateway/app.py` 只新增统计函数；**不改 `mashu/selfiter.py`** | `.mashu/plans/selfiter-coverage.md` |
| #36、#37 补合回（12-02/12-03 做完却一直没合进 main） | 各自 worktree | 只把原提交（#36 e6a2b16、e9d17a7；#37 6b5c539）合上最新 main 并解冲突，不加新功能。冲突时 #38、#51、#54 已在 main 上的开工卡、`answer_report`、卡片渲染以 main 为准 | 原方案 |
| #57 重叠提醒去噪（已开工） | worktree | `mashu/studio.py`：`scope_conflicts`、启动排队循环里发重叠消息的那几行、收尾后追加中提醒、`edit_guard` 写入提醒、tick 新增真冲突检查（只在 tick 调用列表加一行）；`mashu/worktrees.py` 加 merge-tree 封装；`tests/test_overlap_alert_denoise.py` | `.mashu/plans/overlap-alert-denoise.md` |
| #58 工作区 bot（已开工） | worktree | `mashu/studio.py` 里 `role="producer"` 的调用点（先交清单给子脑看过再改）、新表迁移、地址解析里的 `bot:` 和 `dev:…/<bot>`、`cmd_bot`；`mashu/server.py` bot 接口；`mashu/prompts/producer.md` bot 身份段；`mashu/brain_memory.py`；`web/app.js`、`web/style.css` 侧栏 bot 层级和添加框；`gateway/app.py` 只改 `summarize_state`；`gateway/portal.py` `APP_*` | `.mashu/plans/workspace-bots.md` |

| 本机 #12 重启按钮拦截（自迭代 #192+#200，等开工） | worktree | `mashu/studio.py`：新增 `pending_release_info`、`notify_release_requesters`；`release_runtime` 的 same 分支（web 入口）加拦截；发布成功收尾处加一行通知调用（不碰 #53 的重试段）；`/api/state` 的 runtime 字段；`mashu/server.py` `/api/restart-server` 409 分支；`web/app.js`、`web/style.css` 只改 `restartServer` 与侧栏重启按钮提示；`tests/test_restart_pending_guard.py`。不得违反 `.mashu/invariants.json` web-restart-same | `.mashu/plans/restart-pending-guard.md` |
| 本机 #13 caesar-docs 漂移修复（自迭代 #194，等开工） | worktree | `mashu/skill_sync.py` 新增 `fix()`；`mashu/studio.py` 只改 `cmd_skills` 与 argparse 的 `docs-sync`/`skills sync --fix`；`mashu/selfiter.py` 只改漂移节与 5 天通知；`docs/references/commands.md`；`tests/test_docs_sync_fix.py` | `.mashu/plans/docs-drift-fix.md` |
| 本机 #14 执行者进度心跳（自迭代 #197，等开工） | worktree | `mashu/studio.py`：新增 `crew_heartbeat_tick`，`_tick` 调用列表只加一行，默认配置加 `crew_heartbeat_minutes`；`mashu/prompts/crew.md` 一句；`tests/test_crew_progress_heartbeat.py`。不改 `idle_nudge_tick`、`progress_reply` | `.mashu/plans/crew-progress-heartbeat.md` |

**交叉点**
- #58 ↔ #56：`gateway/portal.py` 里 #56 只加埋点，#58 改 Bots 段渲染；`web/app.js` 里 #56 只加埋点模块，#58 改侧栏。#58 ↔ #57：`studio.py` 启动排队循环里 #57 只改发重叠消息那几行，#58 改按 bot 拉起会话。#58 ↔ #55：互不相干（selfiter.py 归 #55）。地址解析 `resolve_address` 已在 main 上（#50），#58 只加分支。
- #55 ↔ #56：接口是 `mashu/selfiter_sources.sections(conn, since, since_iso)`。#55 先建返回空列表的占位并在 `collect_material` 调用；#56 写实现，合回时以 #56 的函数体为准。`self-iterate propose` 的参数解析由 #56 加，条目 `scope` 字段由 #55 加，改前互相 `mashu send`。
- #54 不碰 `create_report`、`triage_reports`、简报函数（归 #51），也不碰 `cmd_send`、`resolve_address`（归 #50）；#53 不碰开工卡和消息处理。`health_guard` 只归 #53。#49 跟进修只碰自己那行列的函数；`_tick` 里 #49 只改 pane 已死分支，#53 只加磁盘检查和 tmux 段。
- 12-12：#48（c834f88、fec3268）、#49（f6c396b、1cced84）、#52（55b32f4）已由子脑合回 main。#50 合回前必须先 `git merge main`：`gateway/app.py` 以 main 上 #48 的 `summarize_state` 为准；`studio.py` 的 argparse 段保留 #52 的 `context` 子命令。
- `gateway/app.py`：#48 只改 `summarize_state`，#50 不碰它；#50 新增的路由和帧处理 #48 不碰。
- `mashu/studio.py`：#49 管完成、归档那几处，#50 管地址和 send / reply，互不改对方的函数。两边都会在 argparse 里加东西时，只暂存自己的 hunk。
- `mashu/studio.py` 的 argparse 段和 `docs/references/commands.md`：#50（`devices`）、#52（`context`）各加自己的子命令，只暂存自己的 hunk。#51 动 `create_report` 时，#49 发给子脑的卡和 #50 收件落地都会调用它：签名只加参数、不改含义，改前 `mashu send #49 #50`。
- 所有功能都在 worktree 里做，后合回的一方先 `git merge main` 再解冲突。进度和接口变化走 `mashu send #48` / `#49` / `#50`。

## 模块分工与接口

### 区域

| 区域 | 说明 | 默认主人 |
| --- | --- | --- |
| `mashu/studio.py` | 调度器核心（8000+ 行），几乎每个功能都会改 | 按函数分：开工时用 `mashu sync` 写清要改哪些函数，别人正在改的函数不碰 |
| `mashu/accounts.py`、`mashu/config_file.py` | 账号池、主配置 `state/studio.json` 的读写与迁移 | 当前无人 |
| `mashu/prompts/**` | 主脑 / 子脑 / 执行者提示词模板 | 当前无人；改了要在 sync 里写清影响哪些角色 |
| `server.py` | 网页后端 / API | 当前无人 |
| `web/**`（app.js、style.css、index.html） | 网页前端，静态文件刷新即生效 | 当前无人 |
| `docs/**` | 麻薯文档；`docs/memory/**` 只由主脑改 | 改哪一篇在 sync 里说一句 |
| `tests/**` | 每个功能只加自己的测试文件或测试类，不改别人的用例 | 各功能自己 |
| `state/**` | 正式运行状态 | **所有人都不改** |

### 接口约定
- 新的 CLI 子命令、hook 注入段、`/api/*` 接口：在下面「接口变更记录」写一行（调用方、参数、返回、验证命令）。
- 改了数据库表结构或 `state/studio.json` 格式，要写迁移，并在 sync 里说明。
- `collaboration_context` / `project_codex` / `parallel_roster` 由 #11 定义，别的功能要改先 `mashu peer` #11（#11 已结单，现归子脑）。

## 共享文件

编辑前重读，只改约定区域。共享文件用 `git add -p` 暂存自己的改动，提交前看 `git diff --cached`，提交标题带功能标签，比如 `[mashu#12]`。子脑直接小修时标题写清改了什么，同样只提交自己的 hunk。
- 同一工作目录、同一条 main 分支，**git 暂存区是共用的**：暂存和提交连着做；整文件提交优先用 `git commit -- <路径>`；不用 `git add -A`、`git commit -a`；不 `stash`、`checkout`、`reset`、`rebase`。
- 推送 origin 前由子脑扫一遍要推的改动有没有真实密钥。
- 热点被占用时先做其他部分，用 `mashu peer` 协商，谈不拢 `mashu tell` 交子脑裁决。

## 接口变更记录

| 时间 | 功能 | 变更 |
| --- | --- | --- |
| 2026-11-27 | #11 | 新增 `mashu sync "…"`（写协作板 `.mashu/board.jsonl`，其他会话下一轮注入）、`mashu peer <编号> "…"`（点对点，子脑抄送）、`mashu codex [note]`（查看 / 记录法典）；启动不再因范围重叠排队，热点改为写入时短租约（6e00cb8） |
| 2026-11-27 | #13 | `mashu skills status [--json]`：列出 caesar-docs 各安装位置的版本和指纹；`mashu skills sync [--apply]`：默认只预览，`--apply` 才写（用户级、麻薯级做成软链接，工程副本按锁文件同步）。`mashu handoff --docs "…"` 写入 `handoff.docs`，结单时核验 docs 回写。SessionStart 只注入 docs 入口和索引的路径。实现在 `mashu/skill_sync.py`、`mashu/docs_governance.py`（d2a859a） |
| 2026-11-27 | #15 | 新表 `peer_waits`、配置 `peer_wait_minutes=30`；`mashu peer <编号> "…" [--fyi]`（默认记为等待对方回复）；`/api/state` 每个 sequence 加 `detail`/`detail_since`/`waits`/`waited_by` 和 `peer` 状态，子脑 / 主脑加 `detail`/`detail_since`（`assistant_detail`），`cam_view_bg` 加 `bg_tasks`（保留 `bg`）（2e81a8b） |
| 2026-12-02 | 预算 | 取消单会话 token 预算（用户 12-02 定）：`budget_guard` 只看功能合计 80%/超额；`_pretool` 不再因会话预算拦工具调用；`pitch`/`set_feature_budget`/`normalize_budget` 不再有 session 字段；`--session-budget` 保留忽略（f6ff0ae） |
| 2026-11-27 | 子脑 | `hook_camera(conn, fmt)`：prompt / stop / session / notify 这几个 hook 改用它，嵌套子会话（平台和 camprov 不一致，或进程链上有两层以上 agent CLI）不认机位；pretool 安全拦截仍用 `env_camera`（2f15519） |

## 当前并行功能
`mashu codex` 与会话上下文根据调度状态列出当前功能。

