---
km_id: memory.brain-mashu-model-allocation
km_type: memory
domain: agent-memory
status: active
owner: mashu-producer
last_verified: 2026-12-13
source_of_truth:
  - docs/brain/memory/model-allocation.md
validated_by:
  - manual-mashu
tags:
  - domain:agent-memory
related:
  - memory.brain-mashu-memory
---

# Claude / Codex 分工（2026-12-13 定）

## 目标

记下用户在 2026-12-13 拍板的两家模型分工、拍板时的依据，以及派工时怎么选预设，方便以后复核或调整。

## 已验证经验

- **订阅**：Claude 200 美元的 Ultra（10-30 起改名，原 Max 20x）；ChatGPT 100 美元的 Pro 100，Codex 内部记作 `prolite`。
  - Codex 的 Pro 没有 5 小时窗口，只有周上限，生图和 Codex 共用一份额度。
  - Ultra 账号验证后官方说没有 5 小时窗口，但用户的额度条上仍显示 5 小时窗口，原因待确认。
- **拍板时的用量**（麻薯 usage 表，11-29 到 12-13）：Claude 本周用掉 87%，约 74% 是执行者用 Opus；Codex 本周 0%，12-02 之后一次没用过。
- **调研结论**：来源都是 2026-12 的网页，会变，下结论前要重新核实。
  - 编码能力：6.3 astra（12-11 发布）在 Terminal-Bench 上和 Opus 5.5、Fable 5.2 持平、略高，单个任务更便宜。这是 OpenAI 自己公布的数据。
  - 前端：Arena WebDev 前端榜前三都是 Claude。用户原以为「GPT 审美好」，没有数据支持。
  - 只有 OpenAI 能生图（GPT Image 2.6）。中文写作两家都不领先。
- **分工**（用户 12-13 #2958 细化，以此为准）：
  - 普通任务：`p-5` Sonnet / `p-9` Codex 6.2 sol（执行者默认是 p-9）。
  - 严谨、创造性、底层、基础通用架构：`p-1` Opus / `p-7` Codex 6.3 astra；最难的题用 `p-8` astra high，或者少用的 `p-10` Fable。
  - 高 token 消耗的文本活、重要性低的活：`p-6` Haiku / `p-11` Codex 6.1 terra。
  - 用途写在每个预设的「适用场景」里，用户可以在模型池页修改。用户在开工卡上手动改的预设，照用户的来。
- **派工**：开功能时按任务类型带上 `--preset` 和 `--preset-why`；某家额度达到阈值（默认 95%）时，优先选另一家合适的预设。

## 触发条件

派工选模型时，或用户问两家怎么分工、额度时。

## 以后怎么做

- 每周看一眼两家的周额度，目标是两边都用到 70%–90%，而不是一边满、一边闲。
- 新型号或价格变了，先核实再改这里和预设的适用场景。

## 验证依据

用户 12-13 原话「OK，没问题，就按你说的来吧」；功能 #67；决策记录「模型池新增 p-7~p-10」。

## 相关节点

- [记忆索引](../memory.md)
