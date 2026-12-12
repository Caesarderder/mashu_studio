# 工程法典存档

> 从 `.mashu/codex.md` 移出的已结束分工，留作查阅，不再注入会话。2026-12-12（星期六）子脑整理。

## 共同目标与验收

**目标**：让麻薯稳定地同时跑多个项目、多个执行者，用户少操心（少排队、少重复请示、网页和终端一致）。

| 功能 | 执行者 | 交付 / 状态 | 方案 |
| --- | --- | --- | --- |
| #34 budget-removal 删除功能 token 预算机制（用户选 A） | 超快感（主目录，只读分析中；未改代码） | 删 `mashu/studio.py` 的功能 80% 通报、超额卡、缺预算拦截与挂起、简报与用量报告的预算项；`mashu/selfiter.py` 预算信号；`mashu/prompts/producer.md`、`self-iterate.md`；`docs/references/commands.md`、`docs/references/roles/producer.md`、`docs/workflows/feature-state.md`；`tests/test_budget_stale_archive.py`、`tests/test_selfiter_*.py`。保留 `state.budget` 与网页展示 | `.mashu/plans/budget-feature-removal.md` |
| #32 viewed-images-gallery AI 看过的图片列表（实时气泡 + 回复下方保留） | 我怀念的（已提交 main：`02f12d2` 功能、`d6049a5` 中断回复测试；等用户对截图确认 #1109，之后请主脑 release） | 改 `mashu/live_parsers.py`（读图路径）、`mashu/studio.py`（`keep_temp_images`、`post()` 的 images 参数、`live_replies`、`session_detail` 收集读图、`messages.images` 迁移）、`mashu/server.py`（字段透出）、`web/app.js`（`liveHtml` + 回复下方缩略图）、`web/style.css`（`.lv-imgs`）、`tests/test_viewed_images.py` | `.mashu/plans/viewed-images-gallery.md` |
| #33 selfiter-1202-harness 自迭代 12-02 调度器修补（完成通报结案、归档条件、推送范围、agy 回复丢失、状态接口慢、提交前体量检查、发布失败详情） | 隐形人（worktree `state/worktrees/mashu/33-selfiter-1202-harness`，分支 `mashu/33-selfiter-1202-harness`，进行中） | 改 `mashu/studio.py`（`_tick` 完成通报结案与归档、`_pretool` 推送拦截、`_post_camera_reply` 的 agy 回复补发（#120）、`status_data` 慢接口计时（#122）、发布检查输出（#127）；函数级见下）、`mashu/selfiter.py`、`mashu/server.py`、`mashu/prompts/crew.md`、`mashu/prompts/direct.md`、`.githooks/**`、`bin/mashu-dev`、`.mashu/check.sh`、`tests/test_selfiter_1202_harness.py` | `.mashu/plans/selfiter-1202-harness.md` |
| #27 parallel-worktree-collab 多会话并行 worktree 分流与跨 worktree 协作闭环 | 晴天娃娃（已完成并自动从 worktree 合回 `c604cf6`、`85c8f17`，待主脑发布） | 改 `mashu/studio.py`（`edit_guard` 识别 worktree + 冷却去重、`parallel_roster` 标模式、`_worktree_advice`/`pitch`/`cmd_pitch`）、`mashu/prompts/producer.md`、`mashu/prompts/direct.md`、`docs/references/roles/producer.md`、`docs/workflows/project-assets.md`、`tests/test_parallel_worktree_collab.py`；不碰 `web/**` | `.mashu/plans/parallel-worktree-collab.md` |
| #26 agy-live-ux 实时消息同步与插话注入体验改造 | 橄榄树（已上线 `85c8f3d`） | 改 `live_parsers.py`、`studio.py`、`web/app.js`（仅 `liveHtml`）、`web/style.css`（仅 `.lv-*`）、`docs/references/platforms.md`、`tests/test_agy_live_ux.py` | `.mashu/plans/agy-live-ux.md` |
| #25 侧边栏优化，网页可拖拽布局 | 原来你什么都不要（已上线 `85c8f3d`） | 去掉原右侧 `#panel`，将顶部 tab 与页面升级为可拖拽分屏/停靠布局；只改 `web/index.html`、`web/app.js`、`web/style.css`、`tests/test_web_layout.py` | 用户网页直开 |
| #18 gemini-quota 额度改读 agy /quota + 左下角用量面板重做 | 已完成并上线（4685784、2c9fec4、e35ab4c） | accounts.py `GeminiOps.quota`/`parse_agy_quota`；studio.py 只改 Gemini 体检循环里失败时保留旧值的处理，status_data 只增用量字段；web 改左下角整个 `#sideFoot`、模型池 Gemini 卡片 | `.mashu/plans/gemini-quota.md` |
| #17 stable-runtime 线上跑稳定快照（发布 = 重启服务） | 已上线（线上 13bad01，15:10 发布） | `bin/mashu` 分流器、`bin/mashu-dev`、`start.sh` 服务路径、studio.py 路径常量 + `MASHU_CONTENT` + `cmd_release`/`runtime_info`/`cmd_restart_server`、`status_data` 只加 `runtime` 字段、server.py 重启接口、web 右上角。不碰 #16 的通信命令/hook_prompt/卡片，不碰 #15 的左栏 | `.mashu/plans/stable-runtime.md` |
| #16 agent-cli 统一收发 + 收件箱分拣 + agent 友好输出 | 已上线（b1b5703…e164ae5） | 新增 `cmd_me/inbox/send/reply/forward/close`、`resolve_address`、`triage_reports`、`fail()`；旧通信命令改为别名；`reports` 加列；hook_prompt 摘要；web 卡片类型/过时；提示词瘦身。`peer` 只调用 #15 的函数，不改其表 | `.mashu/plans/agent-cli.md` |
| #15 左栏状态细化 + 点对点等待 | 已上线（2e81a8b、6522542） | 改 `seq_status`/`status_data`/`bg_tasks_of`/`cam_view_bg`/`launch_queue`（记排队原因）/`cmd_collaboration`（peer 等待）/`collaboration_context`、新表 `peer_waits`、web 左栏与对话头部 | `.mashu/plans/status-detail.md` |
| #14 模型池（预设 + 备选预设） | 已上线（1fb06e9、1694bfd） | 改 `session_pref`/`code_pref`/`choose_account`/`set_pref`/launch 取配置/defaults 动作/`pitch`、`config_file.py` 迁移、web 模型池页与各选择器 | `.mashu/plans/model-pool.md` |
| #13 caesar-docs 治理 | 很好 | 已完成（d2a859a），待用户点「重启服务」生效 | `.mashu/plans/docs-governance.md`，依据 `.mashu/drafts/caesar-docs-audit-2026-11-27.md` |
| #11 并行调度 + 法典 + 协作板 + 点对点 | — | 已完成（6e00cb8），服务 04:05 重启后已生效 | `.mashu/plans/parallel-codex.md` |
| #12 semrush | — | 已归档 | 无 |

**验收**：每个功能的 AC 写在方案里；交付后由子脑请主脑跑 `bin/mashu-dev release` 过检查发布上线（网页「重启服务」只重启不换版本），上线后子脑用 HTTP/curl 核对接口才算上线。


**待决**：
- **#37 ↔ #38 并行分工（2026-12-03 星期四）**：两边都改 `web/app.js`（卡片渲染）与 `mashu/studio.py` / `mashu/server.py` 的回复相关函数，都在各自 worktree（`--worktree`）里做，互不等待，谁后合回谁解冲突。
  - `#37`（多问题选项卡，`state/worktrees/mashu/37-ask-multi-question-cards`）负责：`cardActions` 的多题分支（`meta.questions` 渲染与「提交」）、`needRow` 的题数提示、`answer_report` 里 `answers` 段、`mashu ask --questions` / `mashu reply --answers`、`web/style.css` 的 `.q-*` 样式、`tests/test_ask_questions.py`。
  - `#38`（开工备注与去预算，`state/worktrees/mashu/38-kickoff-note-drop-budget`）负责：开工卡与批量开工的备注框、`kickBudgetHtml` 与 `kickBudgetSel`/`kickBudgetOf`/`kickBudgetInit` 的删除、功能详情「token 预算」行删除、`validate_feature_budget`/`feature_budget_missing` 放行、`answer_report` 的 `note` 参数（写 `meta.kickoff_note`）、`/api/answer` 与批量开工的 `note`、`mashu reply --note`、`tests/test_kickoff_note.py`、`.kick-note` 样式。
  - **交叉点**（先 `mashu send #37` / `mashu send #38` 协商）：`cardActions` 里开工卡分支（#37 只碰多题分支，#38 只碰 `kickoff` 那段）；`answer_report` 的参数列表（两边各加自己的参数，窄提交）；`web/app.js` 的提交请求体（#37 加 `answers`，#38 加 `note`，两边都保留对方字段）。
  - **git 纪律**：两边都不在主目录改 `web/app.js` 与 `studio.py`；合回 main 前 `git merge main`，用 `git add -p` 只暂存自己的 hunk。
  - 进度和接口变更走 `mashu send #37` / `mashu send #38` 点对点。
- **#33 ↔ #34 先后与分工（2026-12-02）**：两边都改 `mashu/studio.py` 与 `mashu/selfiter.py`，有先后依赖。
  - **顺序**：#33 先合回 main（只含 #114、#115、#119、#122、#127，不含 `3dfac6a`）。#33 的分支上 `3dfac6a` 要先 `git revert`。#34 在 #33 合回 main 之后才能开工，它要 cherry-pick `3dfac6a` 到 main 上作为基础。
  - **#34 在动代码前**：不在主目录改文件（#33 的 finish 要快进 main，主目录脏会挡住）。建议在独立 worktree 里做，基于 #33 合回后的 main。
  - `#33` 负责：`_tick` 完成通报结案与归档条件、`_pretool` 推送拦截、`status_data` 慢接口计时、发布检查输出；不再碰预算相关函数。
  - `#34` 负责：删功能预算巡检（`budget_guard` 的通报与超额卡）、超预算挂起、缺预算拦截与卡、简报与用量报告的预算项、提示词与文档里的预算要求。保留 `state.budget` 与网页展示。
  - **交叉点**：`selfiter.py` 里 #33 的 #114 信号和 #34 删预算信号可能撞在同一段；#34 cherry-pick 时冲突以「删预算」为准，#114 的改动保留。`studio.py` 的 `_tick` 与 `budget_guard` 各归一方，互不改对方函数体。
  - 进度走 `mashu send #33` / `mashu send #34` 点对点。
- **#32 ↔ #33 并行分工（2026-12-02 星期三）**：两边都改 `mashu/studio.py`，#32 在主目录、#33 在 worktree（合回时以 main 为准）。
  - `#32` 负责：`keep_temp_images`（读图路径入库前复制）、`post()` 新增可选 `images` 参数并写 `messages.images`（含迁移）、`live_replies` / `session_detail` 里收集读图路径、`interrupt` 里对读图记录的收尾；`mashu/live_parsers.py` 三家 CLI 读图解析；`web/app.js` 的 `liveHtml` 与回复下方缩略图；`web/style.css` 的 `.lv-imgs`；`mashu/server.py` 字段透出；`tests/test_viewed_images.py`。
  - `#33` 负责：`_post_camera_reply` 的 agy 回复补发（#120）、`status_data` 慢接口计时（#122）、`_tick` 完成通报结案与归档条件（#114、#115）、`_pretool` 推送拦截（#119）、发布检查输出（#127）；以及两份提示词、`.githooks`、`bin/mashu-dev`、`.mashu/check.sh`。
  - **交叉点**（先 `mashu send` 协商）：`_post_camera_reply` 函数体只归 #33。#32 需要把图片挂到回复上时，只通过 `post(..., images=...)` 传参，不改 `_post_camera_reply` 的函数体；如确需改，先 `mashu send #33`。`status_data` 只归 #33，#32 不改它（图片字段放在 live 与消息接口里）。`post()` 的签名 #32 改，#33 若要动 `post()` 先告诉 #32。
  - **进度（2026-12-02）**：#32 已窄提交到 main（`02f12d2`，已含 `post(images=…)`、`messages.images` 迁移、`keep_temp_file` 拆分、`_post_camera_reply` 里 `post` 那一行多传 `images=`、`live_sessions`/`session_detail` 的 images 字段；`status_data` 未碰），中断回复测试 `d6049a5`。#33 代码冻结，等用户对复盘的批复（#1108）；动手前先 `git merge main` 到 worktree，取得 `02f12d2`，不改 `post()` 签名。
  - **git 纪律**：#32 的改动已经在 main，不需要再暂存。#33 合回 main 前先 `git merge main` 到 worktree 解冲突，不在主目录替它改 `studio.py`。#32 之后的改动（如有）只限自己的 hunk，提交标题写 `[mashu#32]`。
  - 进度和接口变更走 `mashu send #32` / `mashu send #33` 点对点。
- **#29 ↔ #30 并行分工（2026-12-01 星期二）**：#29 已完成（代码主体 `a10f083` 已合入 main；测试修复 `759c2e4` 待合入；上线待主脑 `mashu-dev release`）。下列分界对 #30 仍有效：#29 的函数不再由 #29 改，但它们的改动以 main 上的 `a10f083` 为准，#30 改前先读最新代码。
  - `#29`（自迭代 12-01 调度器闭环，`--worktree` 隔离在 `state/worktrees/mashu/29-selfiter-1201-harness`，分支 `mashu/29-selfiter-1201-harness`，已结束）负责 `mashu/studio.py` 里的预算与用量（`refresh_running_usage`、`budget_guard`、`_pretool` 的预算/定时拦截、`pitch`/`cmd_pitch` 的历史中位数提示）、`_post_camera_reply`/`_hook_stop` 的英文回复拦截、`_tick` 里的 `feature_wait_tick`、`auto_archive_tick`、idle-nudge；另加 `mashu/selfiter.py`、`mashu/server.py`、`web/app.js` 与 `web/style.css` 的顶部轻提示、`mashu/prompts/crew.md` 与 `producer.md`、`docs/references/commands.md`。
  - `#30`（codex 不能用了，主目录）负责 Codex 的版本闸门与实测（`VERIFIED_VERSIONS` / `platform_versions`）、`mashu/platforms.py` 的 codex 相关函数（`build_codex_home`、`codex_config_text`、`codex_hooks_toml`、`codex_rate_limits` 等）、`mashu/accounts.py` 的 Codex 账号部分、studio.py 的 Codex 专用函数（`codex_home`、`codex_acct_*`、`codex_import_local`、`codex_login_home`、`codex_finish_login`、`codex_cmd`、`codex_model_info`、`codex_local_used_pct`、`record_codex_usage`）。不改上面 #29 的函数。
  - **交叉点**（先协商再改）：`refresh_running_usage` 里 Codex 用量的读取（#29 改缓存周期与文件签名，#30 若改 Codex 用量来源先 `mashu send #29`）；`_pretool` 里 Codex 的 stash/state/推送拦截（#30 只可加分支，不改 #29 已动的预算段）；`platform_status`/`VERIFIED_VERSIONS` 与 `pitch` 的模型与平台选择。
  - **git 纪律**：#30 在主目录改 `studio.py` 时，尽早做窄提交（只 `git add -p` 自己的 hunk），别让 studio.py 长期未提交；#29 合回 main 前先 `git merge main` 到自己的 worktree 解冲突，不在主目录替它改 studio.py。
  - 进度和接口变更走 `mashu send #29` / `mashu send #30` 点对点。
- **#30 ↔ #31 并行分工（2026-12-01 星期二）**：#31（重启按钮与发布意图，`--worktree` 隔离在 `state/worktrees/mashu/31-restart-release-intent`，分支 `mashu/31-restart-release-intent`）与 #30 都会改 `mashu/studio.py`，分界如下：
  - `#31` 负责：`cmd_restart_server`、`cmd_release`、`runtime_info`，`status_data` 里 runtime/上线提示那一段，发布意图上报（完成即请主脑 release 的 tick）、同版本 10 分钟内重启的 409 拦截、「只重启网页服务 / 连会话一起」的确认流程；`mashu/server.py` 的重启接口；`web/app.js` 与 `web/style.css` 的右上角重启区域与未上线提示；`mashu/prompts/producer.md` 发布那一条；`tests/test_restart_release_intent.py`。
  - `#30` 负责：`VERIFIED_VERSIONS`（0.172 已实测五项，等提交）、`platforms.py` 与 `accounts.py` 的 codex 部分、studio.py 的 codex 专用函数（`codex_*` 一组），`tests/test_platforms.py`，`docs/references/platforms.md`。不碰上面 #31 的函数。
  - **交叉点**（先 `mashu send` 协商）：`status_data` 只有 #31 改 runtime 段，#30 若要在里面加 codex 字段先告诉 #31；studio.py 的 argparse 段两边各加自己的子命令，用窄提交暂存。
  - **git 纪律**：#30 的 0.172 改动在主目录未提交，可以现在窄提交（只 `git add` 三个文件的自己 hunk）；#31 只在自己 worktree 提交，合回 main 前先 `git merge main`。
- **#25 ↔ #26 并行分工（2026-11-30 星期一）**：
  - `#25`（原来你什么都不要）负责 `web/index.html`、`web/app.js` 的顶栏 tab / `#panel` 撤除 / 拖拽分屏与停靠布局、`web/style.css` 的布局与容器响应式样式、`tests/test_web_layout.py`。**不碰** `liveHtml` / `renderLive` / `detailHtml` 实时气泡区、**不碰**右上角 `[data-restart]`（`.mashu/invariants.json` 保护）、**不碰** `mashu/*.py`。
  - `#26`（橄榄树）负责 `mashu/live_parsers.py`、`mashu/studio.py`、`docs/references/platforms.md`、`tests/test_agy_live_ux.py`；在 `web/app.js` **仅改** `liveHtml` / 实时气泡与本轮触发逻辑，在 `web/style.css` **仅改** `.live-*` / `.lv-*` 样式。**不碰** `web/index.html`、顶栏 tab / 拖拽分屏布局、右上角 `[data-restart]`。
  - **共享文件 `web/app.js`、`web/style.css` 纪律**：编辑前重读最新内容；提交时用 `git add -p` 只暂存自己的 hunk，确认 `git diff --cached` 不含对方改动再提交（严禁整文件提交把对方未提交改动串进去）。撞车先 `mashu send #<对方> "…"` 协商。
- **#17 ↔ #18 并行分工（2026-11-27 星期五）**：
  - #18 在 studio.py 里只改 Gemini 体检循环（`refresh_accounts` 一带，约 2250–2300 行）的额度失败处理，以及 `mashu account` 的 Gemini 输出。主要改动放在 `mashu/accounts.py`。
  - #17 不碰这些地方。#18 也不碰路径常量、`cmd_release`/`cmd_restart_server`、`status_data`、argparse 里的 release 段。
  - 网页：#18 只改左下角额度条的 Gemini 项和模型池页的 Gemini 卡片，#17 只改右上角。
  - #18 调用 agy 时用 `shutil.which('agy')`，不依赖 `CODE`/`BIN` 路径，这样 #17 改路径常量不会影响它。
- **#16 ↔ #17 并行分工（2026-11-27 星期五）**：
  - `cmd_restart_server` 归 #17，改成走 release。#16 第 2 步加的确认信封（不带 `--confirm` 返回退出码 4）要保留：#17 改函数体时沿用 #16 的 `confirm_or_fail`/`MashuError`，不另写一套。
  - `cmd_release` 的报错和 JSON 输出用 #16 的 `fail`/`out_ok`/退出码枚举（检查失败归 code=`check_failed`）。
  - 路径常量（`CODE`/`HOME`/`KMAP`/`PLAYBOOKS`/`BIN`）、`bin/*`、`start.sh` 归 #17。#16 不碰。
  - 通信命令、`hook_prompt`、`triage_reports`/`evaluate_stale`、`schema`/`help` 归 #16。#17 新增的 `release` 子命令要在 #16 的 schema 和 help 里登记：#17 照 #16 的格式自己补上。
  - 网页：#16 只改上报卡片，#17 只改右上角版本和重启区域。argparse 段两边各加自己的子命令，用 `git add -p` 暂存。
- **#15 返工 ↔ #16 并行分工（2026-11-27 星期五）**：
  - #15 只改左栏、对话头部的状态文字：studio.py 的 `seq_status`/`status_data`/`assistant_detail` 等 detail 文案函数，以及 web/app.js、web/style.css 中左栏和对话头部的渲染与样式。
  - #16 不碰上面这些函数和左栏渲染。#16 的网页改动只限上报卡片（类型标签、取代 / 过时标记）。
  - #16 把 `peer` 包成 `send #N` 时只调用 #15 的 `cmd_collaboration`/`peer_waits` 辅助函数，不改它们的签名和表结构；#15 返工期间也不改这些签名。
  - 两边都改 web/app.js 和 style.css：用 `git add -p` 只暂存自己的 hunk，编辑前重读文件。冲突时 `mashu peer` 对方，谈不拢交子脑。
- `mashu/studio.py` 工作区有一处未提交改动（`BROWSER_PROMPT` 加了「不要起无头 Chrome」一条），归属待确认。**不是你写的就不要暂存或提交它**。
- #13 在 studio.py 改 `skill_host`、`claude_cmd`/`agy_cmd`/`opencode_cmd`、check 流程、handoff/finish；别的功能要碰这些函数先 `mashu peer` #13。
- #13 只读 caesar 各仓库文档；caesar 工程副本同步要等 caesar #7 docs-hardening 结单或先和它确认。


## #39 ↔ #40 分工（远程网关，2026-12-04）

- `#39`（远程网关，已完成，代码在 main `991b91f`）：不再改任何文件。它的执行者「尚好的青春」已收工；如再被唤起，只做只读核对，不写代码、不跑测试写入。
- `#40`（gateway-self-register，worktree 隔离）负责：`gateway/app.py`（`/auth/register`、注册限流、`api_share_set` 对自助访客放行、麻薯名字的创建/编辑）、`gateway/store.py`（只在需要时加 `create_user` 的注册参数，不改表结构）、`gateway/portal.py`（登录页注册、角色中文名、设备名字显示）、`tests/test_remote_gateway.py`、`tests/test_remote_gateway_harness.py`（只加 #40 自己的用例类）。
- 共享文件纪律：两个测试文件里 #39 的既有用例不改；#40 只新增自己的测试类。提交时只暂存自己的 hunk（`git add -p`），不做整文件提交。
- 进度和接口变更走 `mashu send #40`；#39 已结束，无需协调。


## #38 ↔ #47 分工（2026-12-12 星期六）

- `#38`（开工卡备注与去预算）：代码已合入 main（`a016ea5`），12-12 随 `50baa69` 上线；现在只在真实网页截图给用户验收，**不再改代码**。验收若要返工，只改开工卡和批量开工备注那几段，动手前先 `mashu send #47`。
- `#47`（网关侧栏照麻薯侧栏重做，worktree，待用户批准开工）：`gateway/app.py`（`summarize_state`、`/app`）、`gateway/portal.py`（`APP_*`）；在 `web/app.js` / `web/style.css` **只加**内嵌模式（`html.embedded` 隐藏侧栏）与 `postMessage` 导航通知，不改侧栏渲染与开工卡。
- 交叉点：#38 已在 main，#47 合回前 `git merge main` 时以 main 上 #38 的开工卡段落为准，#47 只保留自己的内嵌模式和 postMessage 改动。进度走 `mashu send #38` / `mashu send #47`。

