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



## 2026-12-12 下午移出（8d0c620 已上线的 #48–#54、#57 分工）

| #50 第 1 期底座：网关邮箱 + 设备身份 + 跨设备通信（代码已完成，等独立安全审查，未合回） | worktree | `gateway/store.py`、`gateway/tunnel.py`、`gateway/security.py`、`gateway/app.py`（只加邮箱、验签、审计相关）、`bin/mashu-remote`；`mashu/studio.py` 只改 `resolve_address`、`cmd_send`/`cmd_reply` 的跨设备分支、新增 `cmd_devices` 和收件落地；`docs/references/commands.md`；`tests/test_gateway_mailbox.py` | `.mashu/plans/agent-team-phase1-mailbox.md` |
| #51 卡片减量（已开工） | worktree | `mashu/studio.py`：`create_report`、`triage_reports`、简报函数、各处发给用户的系统卡；`mashu/prompts/producer.md`、`assistant.md`；`tests/test_user_card_reduction.py`。先交分析报告，子脑认可后再改代码 | `.mashu/plans/user-card-reduction.md` |
| #53 自迭代①稳定性（已开工） | worktree | `mashu/studio.py`：`all_feature_commits`、`cmd_release`、tick 里新增磁盘检查、拉起会话的 tmux 段、`health_guard`；`mashu/release_health.py`；`tests/test_selfiter_stability_1212.py` | `.mashu/plans/selfiter-stability-1212.md` |
| #54 自迭代②少打扰（已开工） | worktree | `mashu/studio.py`：`kickoff_*`、`kickoff_card_exec`、开工卡创建处、用户消息进频道的处理、英文回复检测；`mashu/server.py` 批量开工接口；`web/app.js`、`web/style.css` 只改开工卡与批量开工那段；`tests/test_selfiter_less_interrupt_1212.py` | `.mashu/plans/selfiter-less-interrupt-1212.md` |
| #49 跟进修（评审 6 条） | worktree | `mashu/worktrees.py` 合回段；`mashu/studio.py` 只改 #49 动过的函数：`done_land_gate`、`_wrap_land_blocked`、`landing_due`、`worktree_unlanded`、`archive_blocked_unlanded`、`auto_archive_tick`、`crew_linger_guard`、`handle_wrap`、适配器 done 段、`_tick` 中 pane 已死分支；`tests/test_done_land_guard.py` | `.mashu/features/49-done-land-guard/docs/review-followups.md` |
| #57 重叠提醒去噪（已开工） | worktree | `mashu/studio.py`：`scope_conflicts`、启动排队循环里发重叠消息的那几行、收尾后追加中提醒、`edit_guard` 写入提醒、tick 新增真冲突检查（只在 tick 调用列表加一行）；`mashu/worktrees.py` 加 merge-tree 封装；`tests/test_overlap_alert_denoise.py` | `.mashu/plans/overlap-alert-denoise.md` |
- #54 不碰 `create_report`、`triage_reports`、简报函数（归 #51），也不碰 `cmd_send`、`resolve_address`（归 #50）；#53 不碰开工卡和消息处理。`health_guard` 只归 #53。#49 跟进修只碰自己那行列的函数；`_tick` 里 #49 只改 pane 已死分支，#53 只加磁盘检查和 tmux 段。
- 12-12：#48（c834f88、fec3268）、#49（f6c396b、1cced84）、#52（55b32f4）已由子脑合回 main。#50 合回前必须先 `git merge main`：`gateway/app.py` 以 main 上 #48 的 `summarize_state` 为准；`studio.py` 的 argparse 段保留 #52 的 `context` 子命令。
- `mashu/studio.py`：#49 管完成、归档那几处，#50 管地址和 send / reply，互不改对方的函数。两边都会在 argparse 里加东西时，只暂存自己的 hunk。
- `mashu/studio.py` 的 argparse 段和 `docs/references/commands.md`：#50（`devices`）、#52（`context`）各加自己的子命令，只暂存自己的 hunk。#51 动 `create_report` 时，#49 发给子脑的卡和 #50 收件落地都会调用它：签名只加参数、不改含义，改前 `mashu send #49 #50`。


## 2026-12-12 下午移出：旧的模块分工表、接口变更记录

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

## 2026-12-13 归档（#36–#72、mashuHome #12–#14，均已完成/上线）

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
| #68 发布前检查 origin 分叉（已上线 db17c06） | worktree | `mashu/studio.py` 只改 `release_runtime` 门禁段、`_tick` 加一行调用与新分叉检查函数；`mashu/devpush.py` 只抽共用不改行为；`tests/test_release_origin_divergence.py`；`docs/references/commands.md` | `.mashu/plans/release-origin-divergence.md` |
| #69 开工卡预设被换 bug（已上线 9b332fd） | worktree | `web/app.js` 只改开工卡执行配置的渲染、读取和批准（`kickExecHtml`/`presetSelectOpts`/`kickExecOf`/`answer`/批量开工）；`mashu/studio.py` 只改 `check_exec` 与开工卡 `meta.exec` 生成；`tests/test_kickoff_preset_keep.py` | `.mashu/plans/kickoff-preset-swap-bug.md` |
| #70 网关 bot 置顶（已上线 b0e92ba，网关已部署） | worktree | `gateway/portal.py` 侧栏置顶段、Bots 段剔除已置顶、置顶按钮；`gateway/app.py` 只改 `api_sidebar_order(_set)` 加 `pinned`；`tests/test_gateway_sidebar_pin.py`；`commands.md` 只改 sidebar-order 那行 | `.mashu/plans/gateway-bot-pin.md` |
| #71 网关头部减重（已上线 49e8049，网关已部署） | worktree | `gateway/portal.py` 顶栏、头像菜单、嵌入通信；`web/app.js`、`web/style.css` 嵌入模式隐藏设备顶栏、发布状态胶囊、对话头模型胶囊与按钮收纳；`tests/test_header_slim.py`；不碰侧栏与左下额度 | `.mashu/plans/gateway-header-slim.md` |
| #72 网关左下角轮换条（已上线 28c0ecb，网关已部署） | worktree | `gateway/portal.py` 只改左下 foot 区；`gateway/app.py` 只改 `summarize_state` 白名单；`mashu/studio.py` 只在 `status_data` 加 `running_by_cli`；`mashu/platforms.py` 只改 `codex_rate_limits`；`tests/test_gateway_foot_rotator.py` | `.mashu/plans/gateway-foot-rotator.md` |

**当时的交叉点**
- #71 ↔ #72：`gateway/portal.py` 里 #71 只改顶栏与嵌入通信，#72 只改左下 foot 区；后合回的先 `git merge main`。
- #65 ↔ #64：#65 只改 `gateway/`，#64 不碰 `gateway/`；`docs/references/commands.md` 各追加自己的行。
- #63 ↔ #64：`web/app.js` 各改各的函数（#63 bot 展开，#64 worker 头部/卡片）；网关侧栏只归 #63，#64 不改 `gateway/`。
- #58 ↔ #56：`gateway/portal.py` 里 #56 只加埋点，#58 改 Bots 段渲染；`web/app.js` 里 #56 只加埋点模块，#58 改侧栏。#58 ↔ #57：`studio.py` 启动排队循环里 #57 只改发重叠消息那几行，#58 改按 bot 拉起会话。#58 ↔ #55：互不相干（selfiter.py 归 #55）。地址解析 `resolve_address` 已在 main 上（#50），#58 只加分支。
- #55 ↔ #56：接口是 `mashu/selfiter_sources.sections(conn, since, since_iso)`。#55 先建返回空列表的占位并在 `collect_material` 调用；#56 写实现，合回时以 #56 的函数体为准。`self-iterate propose` 的参数解析由 #56 加，条目 `scope` 字段由 #55 加，改前互相 `mashu send`。

## 网关侧栏优化（已上线）

| 功能 | 隔离 | 负责的范围 | 方案 |
| --- | --- | --- | --- |
| #73 网关侧栏 UI/UX 优化（已完成） | worktree | `gateway/portal.py` 只改侧栏（筛选、麻薯卡、置顶/Bots/工作区行、⋯ 菜单、键盘）；不碰顶栏（#71）与左下轮换条（#72）；`tests/test_gateway_sidebar_polish.py` | `.mashu/plans/gateway-sidebar-polish.md` |
