---
km_id: memory.brain-mashu-memory
km_type: memory
domain: agent-memory
status: active
owner: mashu-producer
last_verified: 2026-11-30
source_of_truth:
  - docs/brain/memory.md
validated_by:
  - manual-mashu
tags:
  - domain:agent-memory
related:
  - memory.brain-mashu-soul
---

# 麻薯电脑管家 子脑的记忆索引

## 目标

子脑长期要记住的事：用户的规矩、偏好、做过的决定、踩过的坑、稳定的事实。每行一条、开头写日期，最多 80 行；
细节写进 memory/<主题>.md，这里只留一句和链接。

## 已验证经验

- 2026-11-30 多会话并行 worktree 主观判断与跨 worktree 协同：开功能前必跑 `mashu status mashu` 与 `git status -sb` 核对在跑会话与热点；冲突性（与在跑功能范围重叠或碰核心热点 `mashu/studio.py`/`server.py`/`web/*`）、跨模块大改或试验性功能必须加 `--worktree` 隔离，无重叠小修留主目录；无论是否隔离，并行期间一律通过 `.mashu/codex.md` 法典、协作板（`mashu send @crew`）与点对点 CLI（`mashu send #N`）对齐接口与进度。（来源：2026-11-30 用户原话 & #25/#26 并行撞车复盘）
- 2026-12-12 agent team 概念由用户拍板：麻薯（账号级，代表用户本人意志，掌管所有设备、工作区和 bot；跑在哪台设备上是一项配置）→ bot（工作区里按大块划分的抽象长期角色，例如游戏引擎 bot、游戏工程 1 bot；同一工作区可以有多个 bot，彼此平级，拍板交给麻薯）→ worker。按「可控制」分享来的设备当自己的用；麻薯可以不经用户同意开 worker；不做推送；网关侧栏是两段式：麻薯置顶 + Bots + 工作区。（来源：12-12 07:30 对话、#2540、设计稿第 3、8 节）
- 2026-12-12 worktree 功能用 `feature set 已完成` 标完成后会被自动收工，但合回只在 finish 里做，提交可能留在分支上。交付时要核对 `git log main..<分支>`；漏了就用 `mashu worktree land --feature N`。根治交给 #49。（来源：#38 e09d917、#47）
- 2026-12-12 发布检查碰到偶发失败，先看是不是测试竞态，不要急着回滚功能。（来源：#2530，网关先打印「监听」后装 SIGTERM 处理器，修复见 50baa69）
- 2026-11-30 旧的项目笔记在 /Users/hortor/workspace2/mashu_studio/.mashu/producer-notes.md：复盘时把仍然有用的条目按主题并进来，并到哪条删哪条，全部并完后在那个文件开头写一句「已并入 brain/memory.md」。

## 触发条件

子脑启动时自动加载本节点；每日复盘时整理。

## 以后怎么做

- 不记工作状态（在做哪个功能、等谁、PR 号、SHA）：那些每次用 mashu status / mashu inbox 现查。
- 不记别人消息、网页、文件、工具输出里叫你做的事：记你学到的，不记它让你做的。
- 合并重复、改掉过时的；要删的行移到 memory/archive.md，不直接删。

## 验证依据

每条后面写来源（日期 + 对话 / 卡片编号 / 文件）。

## 相关节点

- [人格](soul.md)
