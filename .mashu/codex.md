# 麻薯电脑管家工程法典

> 子脑维护。最后更新 2026-12-13（星期日）。这个工程就是正在运行的麻薯系统本身，规则见 `.mashu/rules.md`（不重启服务、不动 `state/`、测试只用 `python3 -m unittest discover -s tests`）。
## 共同目标与验收

**目标**：麻薯 agent team（麻薯 → bot → worker，见 `.mashu/drafts/account-brain-design.md`）。眼下的重点有两个：一是让多台设备、多个账号的 bot 能可靠地互相通信；二是让「完成」由系统核对，不靠 agent 自觉。

**验收**：每个功能的 AC 写在方案里。交付后由子脑请主脑跑 `bin/mashu-dev release` 发布（网关改动另请主脑部署网关服务器），上线后子脑用 curl 核对才算上线。网页上的「重启服务」只重启当前版本，不换代码。

已结束功能的分工记录在 `.mashu/codex-archive.md`，不再注入会话。

> main 正常合回（2026-12-13）：两台设备（本机、mashuHome）和 renxinyu 都往同一个 origin 推；合回前先 `git merge main`（不要 rebase），发布前检查会拦 origin 分叉（#68）。网关只由本机主脑部署。

**解冻后待办**：①文案断言改造（344 处，清单 `.mashu/features/59-test-suite-3min/docs/text-asserts.md`）以后按模块逐步做，暂不开功能；②main 冻结开关已并入 #60（D 部分，`mashu worktree freeze`）。

## 在跑功能的分工（2026-12-13）

| 功能 | 隔离 | 负责的范围 | 方案 |
| --- | --- | --- | --- |
| #74 网关内试玩设备本机网页（工作台页签与分屏，IP:9443，第一天） | worktree | `gateway/` 可信播放器、授权和网关页签同步，`connector/` 本机登记及转发，`web/app.js` 与 `web/style.css` 复用现有工作台主区、右侧与底部分屏，`deploy/` 可选配置及专项测试。新增交互独立复审通过后才合回，主脑在用户验收、批准上线后部署。 | `.mashu/plans/gateway-local-web-preview.md` |

**交叉点**
- 所有功能都在 worktree 里做，后合回的一方先 `git merge main`（不要 rebase）再解冲突。

## 通用约定
- `mashu/studio.py` 按函数分工：开工时在法典里写清要改哪些函数，别人正在改的函数不碰。`tests/**` 只加自己的测试文件或测试类。`state/**` 所有人都不改。`docs/memory/**` 只由主脑改。
- 新的 CLI 子命令、`/api/*` 接口、表结构或 `state/studio.json` 格式变化：写迁移，在 `docs/references/commands.md` 登记，进度走 `mashu send #N` 和协作板。
- 共享工作目录里只暂存自己的 hunk（`git add -p` 或 `git commit -- <路径>`），不用 `git add -A`、`git commit -a`，不 stash、reset、rebase。推送 origin 前由子脑扫一遍有没有真实密钥。
- 测试用带锁入口 `bin/mashu-dev test`（全机同时只跑一份全量）。标完成时调度器会自动合回 main，合不回去会退回「进行中」并说明原因。

## 当前并行功能
`mashu codex` 与会话上下文根据调度状态列出当前功能。

