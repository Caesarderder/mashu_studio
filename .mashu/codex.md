# 麻薯电脑管家工程法典

> 子脑维护。最后更新 2026-12-13（星期日）。这个工程就是正在运行的麻薯系统本身，规则见 `.mashu/rules.md`（不重启服务、不动 `state/`、测试只用 `python3 -m unittest discover -s tests`）。
## 共同目标与验收

**目标**：麻薯 agent team（麻薯 → bot → worker，见 `.mashu/drafts/account-brain-design.md`）。眼下的重点有两个：一是让多台设备、多个账号的 bot 能可靠地互相通信；二是让「完成」由系统核对，不靠 agent 自觉。

**验收**：每个功能的 AC 写在方案里。交付后由子脑请主脑跑 `bin/mashu-dev release` 发布（网关改动另请主脑部署网关服务器），上线后子脑用 curl 核对才算上线。网页上的「重启服务」只重启当前版本，不换代码。

已结束功能的分工记录在 `.mashu/codex-archive.md`，不再注入会话。

> **main 已解冻（2026-12-13 星期日）**：本机 #58–#67 与另一台设备 mashuHome 的「本机 #12–#14」已合到一起（合入 origin/main）。之后按常规合回，合回前先 `git merge main`（不要 rebase）；两台设备都往同一个 origin 推，发布前先 fetch 合入 origin。

**解冻后待办**：①文案断言改造（344 处，清单 `.mashu/features/59-test-suite-3min/docs/text-asserts.md`）以后按模块逐步做，暂不开功能；②main 冻结开关已并入 #60（D 部分，`mashu worktree freeze`）。

## 在跑功能的分工（2026-12-12）

| 功能 | 隔离 | 负责的范围 | 方案 |
| --- | --- | --- | --- |
| #55 自迭代闭环（已开工） | worktree | `mashu/selfiter.py` 全归它；`mashu/prompts/self-iterate.md`；`mashu/studio.py` 只改自迭代 CLI 转发、周卡定时、多题卡创建调用；`web/app.js`、`web/style.css` 只改自迭代页；`mashu/selfiter_sources.py` 只建占位；`tests/regressions/**` | `.mashu/plans/selfiter-closed-loop.md` |
| #56 自迭代覆盖面（已开工） | worktree | `mashu/selfiter_sources.py` 的实现；`web/app.js` 只加埋点模块；`mashu/server.py` 的 `/api/ui-events`；`mashu/studio.py` 只改新表迁移、`brain_review_prompt`、`self-iterate propose` 参数；`gateway/portal.py` 埋点、`gateway/app.py` 只新增统计函数；**不改 `mashu/selfiter.py`** | `.mashu/plans/selfiter-coverage.md` |
| #36、#37 补合回（12-02/12-03 做完却一直没合进 main） | 各自 worktree | 只把原提交（#36 e6a2b16、e9d17a7；#37 6b5c539）合上最新 main 并解冲突，不加新功能。冲突时 #38、#51、#54 已在 main 上的开工卡、`answer_report`、卡片渲染以 main 为准 | 原方案 |
| #58 工作区 bot（已开工） | worktree | `mashu/studio.py` 里 `role="producer"` 的调用点（先交清单给子脑看过再改）、新表迁移、地址解析里的 `bot:` 和 `dev:…/<bot>`、`cmd_bot`；`mashu/server.py` bot 接口；`mashu/prompts/producer.md` bot 身份段；`mashu/brain_memory.py`；`web/app.js`、`web/style.css` 侧栏 bot 层级和添加框；`gateway/app.py` 只改 `summarize_state`；`gateway/portal.py` `APP_*` | `.mashu/plans/workspace-bots.md` |
| #60 调度器四道闸（已开工） | worktree | `bin/mashu-dev` push 子命令与 pre-push hook；`mashu/studio.py` 只改挂久提醒分流、`crew_linger_guard` 等自动收工路径、`land_feature_worktree` 调用点读冻结开关、`cmd_worktree` 加 freeze、`self-iterate link` 的 --commit/--guard 跨项目；`mashu/testlock.py` 只加「谁在排队」查询；新测试文件 `tests/test_harness_guards_1212.py` | `.mashu/plans/harness-guards-1212.md` |
| #63 网关侧栏按设备分组（已开工） | worktree | `gateway/portal.py` Bots 段渲染、拖拽、点击；`gateway/app.py` 只新增按账号存侧栏顺序的接口；`web/app.js` 只改 bot 点击展开逻辑 | `.mashu/plans/gateway-bots-by-device.md` |
| #64 worker 转交（已开工） | worktree | `mashu/studio.py` 新增转交函数、CLI、流转记录迁移（复用 `seq_bot`/`producer_route`，不改其行为）；`mashu/server.py` 转交接口；`web/app.js`、`web/style.css` 只改 worker 对话头部和 worker 卡；`tests/test_worker_transfer.py` | `.mashu/plans/worker-transfer.md` |
| #65 网关 bot 显示与隐藏（已开工） | 主目录 | `gateway/portal.py` Bots 段隐藏按钮与「已隐藏」栏；`gateway/app.py`、`gateway/store.py` 侧栏偏好接口（排序与隐藏互不覆盖）；`tests/test_gateway_sidebar*.py`；`commands.md` 只追加自己的接口行 | `.mashu/plans/gateway-bot-hide.md` |
| #66 头部精简 + 模型常驻条 + 网关占比与额度（已开工） | worktree | `web/app.js`、`web/style.css` 对话头部与模型常驻条；`gateway/portal.py` 侧栏上下文占比与左下角额度；`gateway/app.py` 只改 `summarize_state` 白名单；`mashu/studio.py` 只在 `status_data` 加只读摘要 | `.mashu/plans/header-model-bar-gateway-usage.md` |
| #67 预设适用场景 + 子脑按任务选预设（已上线 46e5109） | worktree | `mashu/config_file.py` `normalize_preset`；`mashu/studio.py` 只改 `preset_action`、`cmd_preset`、`new-feature` 参数与输出、开工卡数据、子脑上下文注入；`web/app.js`、`web/style.css` 只改模型池预设编辑与开工卡预设行；`mashu/prompts/producer.md`；`tests/test_preset_usage.py` | `.mashu/plans/preset-usage-guide.md` |
| mashuHome #12 重启按钮拦截（自迭代 #192+#200，已开工） | worktree | `mashu/studio.py`：新增 `pending_release_info`、`notify_release_requesters`；`release_runtime` 的 same 分支（web 入口）加拦截；发布成功收尾处加一行通知调用（不碰 #53 的重试段）；`/api/state` 的 runtime 字段；`mashu/server.py` `/api/restart-server` 409 分支；`web/app.js`、`web/style.css` 只改 `restartServer` 与侧栏重启按钮提示；`tests/test_restart_pending_guard.py`。不得违反 `.mashu/invariants.json` web-restart-same | `.mashu/plans/restart-pending-guard.md` |
| mashuHome #13 caesar-docs 漂移修复（自迭代 #194，已开工） | 主目录 | `mashu/skill_sync.py` 新增 `fix()`；`mashu/studio.py` 只改 `cmd_skills` 与 argparse 的 `docs-sync`/`skills sync --fix`；`mashu/selfiter.py` 只改漂移节与 5 天通知；`docs/references/commands.md`；`tests/test_docs_sync_fix.py` | `.mashu/plans/docs-drift-fix.md` |
| mashuHome #14 执行者进度心跳（自迭代 #197，已开工） | 主目录 | `mashu/studio.py`：新增 `crew_heartbeat_tick`，`_tick` 调用列表只加一行，默认配置加 `crew_heartbeat_minutes`；`mashu/prompts/crew.md` 一句；`tests/test_crew_progress_heartbeat.py`。不改 `idle_nudge_tick`、`progress_reply` | `.mashu/plans/crew-progress-heartbeat.md` |

**交叉点**
- #65 ↔ #64：#65 只改 `gateway/`，#64 不碰 `gateway/`；`docs/references/commands.md` 各追加自己的行。
- #63 ↔ #64：`web/app.js` 各改各的函数（#63 bot 展开，#64 worker 头部/卡片）；网关侧栏只归 #63，#64 不改 `gateway/`。
- #58 ↔ #56：`gateway/portal.py` 里 #56 只加埋点，#58 改 Bots 段渲染；`web/app.js` 里 #56 只加埋点模块，#58 改侧栏。#58 ↔ #57：`studio.py` 启动排队循环里 #57 只改发重叠消息那几行，#58 改按 bot 拉起会话。#58 ↔ #55：互不相干（selfiter.py 归 #55）。地址解析 `resolve_address` 已在 main 上（#50），#58 只加分支。
- #55 ↔ #56：接口是 `mashu/selfiter_sources.sections(conn, since, since_iso)`。#55 先建返回空列表的占位并在 `collect_material` 调用；#56 写实现，合回时以 #56 的函数体为准。`self-iterate propose` 的参数解析由 #56 加，条目 `scope` 字段由 #55 加，改前互相 `mashu send`。
- 所有功能都在 worktree 里做，后合回的一方先 `git merge main`（不要 rebase）再解冲突。

## 通用约定
- `mashu/studio.py` 按函数分工：开工时在法典里写清要改哪些函数，别人正在改的函数不碰。`tests/**` 只加自己的测试文件或测试类。`state/**` 所有人都不改。`docs/memory/**` 只由主脑改。
- 新的 CLI 子命令、`/api/*` 接口、表结构或 `state/studio.json` 格式变化：写迁移，在 `docs/references/commands.md` 登记，进度走 `mashu send #N` 和协作板。
- 共享工作目录里只暂存自己的 hunk（`git add -p` 或 `git commit -- <路径>`），不用 `git add -A`、`git commit -a`，不 stash、reset、rebase。推送 origin 前由子脑扫一遍有没有真实密钥。
- 测试用带锁入口 `bin/mashu-dev test`（全机同时只跑一份全量）。标完成时调度器会自动合回 main，合不回去会退回「进行中」并说明原因。

## 当前并行功能
`mashu codex` 与会话上下文根据调度状态列出当前功能。

