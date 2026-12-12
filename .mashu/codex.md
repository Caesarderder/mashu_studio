# 麻薯电脑管家工程法典

> 子脑维护。最后更新 2026-12-12（星期六）。这个工程就是正在运行的麻薯系统本身，规则见 `.mashu/rules.md`（不重启服务、不动 `state/`、测试只用 `python3 -m unittest discover -s tests`）。
## 共同目标与验收

**目标**：麻薯 agent team（麻薯 → bot → worker，见 `.mashu/drafts/account-brain-design.md`）。眼下的重点有两个：一是让多台设备、多个账号的 bot 能可靠地互相通信；二是让「完成」由系统核对，不靠 agent 自觉。

**验收**：每个功能的 AC 写在方案里。交付后由子脑请主脑跑 `bin/mashu-dev release` 发布（网关改动另请主脑部署网关服务器），上线后子脑用 curl 核对才算上线。网页上的「重启服务」只重启当前版本，不换代码。

已结束功能的分工记录在 `.mashu/codex-archive.md`，不再注入会话。

## 在跑功能的分工（2026-12-12）

| 功能 | 隔离 | 负责的范围 | 方案 |
| --- | --- | --- | --- |
| #48 网关侧栏两段式（麻薯置顶 + Bots + 工作区） | worktree | `gateway/portal.py`（`APP_*`）、`gateway/app.py` 只改 `summarize_state`、`tests/test_gateway_sidebar.py` | `.mashu/plans/gateway-sidebar-bots.md` |
| #49 完成即核对合回（执行者「我怀念的」） | worktree | `mashu/studio.py`：所有写「已完成」的路径、`land_feature_worktree` 调用点、`worktree_tick`、`auto_archive_tick`；`mashu/prompts/crew.md`；`tests/test_done_land_guard.py` | `.mashu/plans/done-land-guard.md` |
| #50 第 1 期底座：网关邮箱 + 设备身份 + 跨设备通信（已批开工） | worktree | `gateway/store.py`、`gateway/tunnel.py`、`gateway/security.py`、`gateway/app.py`（只加邮箱、验签、审计相关）、`bin/mashu-remote`；`mashu/studio.py` 只改 `resolve_address`、`cmd_send`/`cmd_reply` 的跨设备分支、新增 `cmd_devices` 和收件落地；`docs/references/commands.md`；`tests/test_gateway_mailbox.py` | `.mashu/plans/agent-team-phase1-mailbox.md` |
| #51 卡片减量（待批开工） | worktree | `mashu/studio.py`：`create_report`、`triage_reports`、简报函数、各处发给用户的系统卡；`mashu/prompts/producer.md`、`assistant.md`；`tests/test_user_card_reduction.py`。先交分析报告，子脑认可后再改代码 | `.mashu/plans/user-card-reduction.md` |
| #52 上下文预算（待批开工） | worktree | `mashu/studio.py` 只新增 `cmd_context` 和估算函数（改 `project_codex` 前先找子脑）；`mashu/selfiter.py` 周报；`.mashu/check.sh`；`docs/references/commands.md`；`tests/test_context_budget.py` | `.mashu/plans/context-budget.md` |

**交叉点**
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

