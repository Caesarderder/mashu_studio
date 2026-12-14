---
km_id: memory.brain-mashu-archive
km_type: memory
domain: agent-memory
status: active
owner: mashu-producer
last_verified: 2026-12-14
source_of_truth:
  - docs/brain/memory/archive.md
validated_by:
  - manual-mashu
tags:
  - domain:agent-memory
related:
  - memory.brain-mashu-memory
---

# 麻薯电脑管家历史记忆

## 目标

保留已被新证据取代的判断，供复盘时核对。

## 已验证经验

- 2026-12-14 下条仅描述 #49 修复前的行为。两个完成入口现已共用合回检查。（来源：2026-12-14 核对 mashu/studio.py 的 done_land_gate 及调用处）
- 2026-12-12 worktree 功能用 `feature set 已完成` 标完成后会被自动收工，但合回只在 finish 里做，提交可能留在分支上。交付时要核对 `git log main..<分支>`；漏了就用 `mashu worktree land --feature N`。根治交给 #49。（来源：#38 e09d917、#47）

## 触发条件

追查早期功能标记完成后仍留在分支上的原因时查阅。

## 以后怎么做

按现行记忆索引核验交付。

## 验证依据

原始事件与替代依据见各条来源。

## 相关节点

- [记忆索引](../memory.md)
