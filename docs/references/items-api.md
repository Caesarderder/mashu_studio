---
km_id: reference.mashu-items-api
km_type: reference
domain: mashu
status: active
owner: mashu
last_verified: 2026-12-23
source_of_truth:
  - mashu/items/api.py
  - mashu/items/service.py
  - mashu/server.py
validated_by:
  - tests/test_items.py
tags:
  - domain:mashu
related:
  - reference.index-docs
---

# Mashu 工作台 Task 接口 v1

两条线共用。数据层在 `mashu/items/api.py`，路由在 `mashu/server.py`。产品名「Mashu 工作台」，对话的总对接人叫「麻薯」。
界面和命令统一叫 **Task**；接口路径沿用 `/api/items`（和最初约定一致）。结构是三层：麻薯 → 工作区 bot → worker。

## 鉴权

和现有网页一样：请求头 `X-Mashu-Token`（首页注入的令牌），并校验 `Host`。附件链接放在 `<img src>` 里时用查询参数 `?token=`。
动作接口另外拒绝来自 agent 进程的请求（403）：这里代表机主本人。

## 本机看演示数据

```bash
export MASHU_HOME=/tmp/mashu-demo MASHU_TMUX=mashu-demo MASHU_TMUX_SOCKET=mashu-demo
bin/mashu-dev item demo                                   # 生成演示数据（重复执行不会重复）
/opt/homebrew/bin/python3 mashu/server.py --port 8799 --no-scheduler
# 打开 http://127.0.0.1:8799/ ；接口例子 GET /api/home
```

`MASHU_HOME` 必须单独指定，演示数据不往已有真实事项的目录里写。

## 类型

状态：`planned / working / waiting / needs_you / done / canceled`。

```ts
ItemCard = {
  id: string, num: number, title: string,
  type: string, type_label: string,
  group: string,              // 归类 id，可为 ""（未归类）；子类是 "父.子"
  status: Status,
  headline: string,           // 一句现在怎么样，≤40 字
  ask?: { id: number, question: string, options: string[], recommended: string },   // 一次只给一个
  bot: { id: string, name: string },
  progress?: { done: number, total: number },
  cover?: string,             // /api/items/<id>/assets/<n>
  updated_at: string,         // ISO 8601
  unseen: boolean,            // 上次打开详情之后有值得看的新变化
  workspace: { id: string, title: string },        // 负责 bot 所在工作区；没有时两个都是 ""
  workers: { running: number, total: number },     // 这个 Task 的 worker 摘要
  listed: boolean,            // 在不在机主的 Task 列表里（不在 = 只在「全部记录」）
  held: boolean               // 机主设了「先放着」
}
```

## 读

### `GET /api/home`

```ts
{ manager: { id: "mashu", name: "麻薯", state: "offline" | "queued" | "idle" | "busy" },
  needs_you: { items: ItemCard[], more: number },   // 最多 5；出问题的在前，同级里等得最久的在前
  focus:     { items: ItemCard[], more: number },   // 最多 7；机主定的名单里没结束的
  tasks: ItemCard[],          // 机主列表里全部没结束的 Task：等机主处理的最前，其余按机主手排顺序，放着的最后
  groups:    { id, title, parent?, counts: { [status]: number } }[],   // 只数没结束的；子类的数也计入父类
  running: number }                                  // 正在干活的 worker 数
```

麻薯的对话沿用现有接口：频道 `assistant`，`POST /api/send`、`GET /api/messages?ch=assistant`。

### `GET /api/items?group=&status=&type=&bot=&q=&listed=&cursor=`

`{ items: ItemCard[], next_cursor: string | null }`，即「全部记录」。默认不含 `done / canceled`；`status` 可逗号分隔；
`group` 含其子类；`listed=1|0` 只看在 / 不在机主列表的。每页 30。

系统、导入和审批卡生成的记录默认 `listed: false`；它们在等机主时照样出现在 `needs_you`。

### `GET /api/items/<id>`

打开即视为看过（`unseen` 归零）。`<id>` 也认事项编号。返回 `ItemCard` 加：

```ts
{ version: number, done_means: string, fields: object,
  blocks: Block[], assets: { id, name, mime, size, url }[],
  workers: WorkerRow[],       // 注意：详情里 workers 是明细数组；摘要在 workers_summary
  workers_summary: { running, total },
  steps: { id, title, who, state: "todo" | "doing" | "done" }[],     // who 例：worker:7
  helpers: { id, name }[],    // 协作的 bot
  events: Event[],            // 最近 5 条，新的在前
  events_cursor: string | null }

Event = { id, at, actor, actor_name, kind, text }

Block = { kind, title } & (
  { kind: "question", ask } | { kind: "text", text } | { kind: "facts", rows: {label, value}[] }
  | { kind: "checklist", items: {text, done}[] } | { kind: "gallery", assets: number[] }
  | { kind: "link", links: {label, url}[] } | { kind: "table", columns: string[], rows: string[][] }
  | { kind: "diagram", mermaid: string })
```

### `GET /api/workers`

谁在做、属于哪个 Task、状态、一句进展。

```ts
{ workers: WorkerRow[] }
WorkerRow = { id: string,             // "w7" = bot 派的 worker，"c12" = 旧功能流程的执行者
  kind: "worker" | "crew", bot: { id, name } | null, workspace: { id, title },
  item: { id, num, title } | null, state: "queued" | "running" | "asked" | "waiting" | "reported" | "idle",
  note: string, model: string, channel: string, started_at, ended_at? }
```

### `GET /api/tree`

`{ manager, workspaces: [{ id, title, group, has_code, bots: [{ id, name, purpose, state, channel, counts, workers: WorkerRow[] }] }] }`

和任何一个 bot 聊天：用它的 `channel`，走现有的 `POST /api/send` 和 `GET /api/messages?ch=<channel>`。
worker 的会话同样有频道 `worker:<n>`。

### `GET /api/proposals`

`{ proposals: [{ id, title, why, type, group, status: "pending" | "asked", bot: {id, name}, at }] }`
麻薯送到机主面前的那条，同时以一个问题出现在 `needs_you`（回答「加入 / 不要」）。

`blocks` 由事项类型决定；附件是 agent 写进来的内容，链接和图表按不可信内容渲染。

## 写：`POST /api/items/<id>/action`

```json
{ "action": "answer", "version": 3, "key": "每次提交一个新值", "choice": "不消耗" }
```

| action | 额外字段 | 效果 |
| --- | --- | --- |
| `answer` | `ask_id?`、`choice` 或 `text` | 回答当前问题；问题来自审批卡就直接批那张卡 |
| `accept` | `comment?` | 验收通过 → `done` |
| `return` | `comment`（必填） | 退回 → `working`，交给原来的 worker / bot |
| `comment` | `text` | 记到时间线并递给负责人 |
| `focus` / `unfocus` | | 加入 / 移出今日关注 |
| `set_status` | `status`；`waiting` 时要 `waiting_for` 和 `wake`；`canceled` 可带 `comment` | |
| `call` | `method`、`input` | 调用类型自定义方法 |
| `hold` / `resume` | | 先放着（停掉在做的 worker）/ 重新拿起来 |
| `keep` / `unlist` | | 从全部记录挑进机主列表 / 移出 |

成功返回写完后的详情（同 `GET /api/items/<id>`）。

错误体 `{ ok: false, code, error }`：409 `version_conflict`（附当前 `version`）/ `idempotency_conflict` / `already_closed`；404 `not_found`；403 `permission_denied`；其余 400。

## 其它写接口

| 接口 | 请求体 | 说明 |
| --- | --- | --- |
| `POST /api/items` | `{title, key, type?, group?, bot?, done_means?, note?}` | 机主新加一个 Task（不指定 bot 就由麻薯分派），返回详情 |
| `POST /api/items/order` | `{ids: string[], key}` | 手动排序：给到的这些按此顺序排 |
| `POST /api/proposals/<id>` | `{action: "accept" \| "reject"}` | 同意或不要一条提议 |

鉴权与动作接口相同。

## Bot 的 Soul 和记忆

- `GET /api/bots` → `{ bots: [{ id, name, purpose, channel, workspace, manager, cli, model, effort, state }] }`
- `GET /api/bots/<id>/profile` → 下面的结构；`<id>` 用 `mashu` 是麻薯，`shared` 是所有 bot 共用的机主偏好。

```ts
{ bot: string,
  files: { name: "soul.md" | "memory.md" | "memory/<主题>.md" | "preferences.md", path: string, text: string }[],
  history: { id, at, file, actor, source: "chat" | "owner" | "direct" | "guard" | "maintenance", quote, reason,
             changes: string[] /* "+…" / "-…" */, undone: boolean }[] }   // 新的在前
```

- `POST /api/bots/<id>/profile`，体 `{ action, key, ... }`，返回改完后的同一结构：

| action | 字段 |
| --- | --- |
| `save` | `file`、`text`、`base`（打开时的原文；对不上返回 409 `version_conflict`） |
| `add` | `text`（记忆一条） |
| `replace` | `old`（旧条目里的几个字）、`new` |
| `forget` | `text`（要忘掉的条目里的几个字） |
| `undo` | `change?`（不带 = 最近一次） |

含密钥、手机号、邮箱等敏感内容返回 400。和 bot 聊天里让它改 / 撤回走的是同一份历史。

## 相对最初约定的细化

- `GET /api/items` 多了 `bot=` 筛选；新增 `GET /api/items/<id>/events?cursor=` 翻更早的时间线。
- 详情多了 `pending_asks`（还排着几个问题）、`focused`、`methods: {name,label,handler}[]`，`waiting` 时有 `waiting_for`、`wake`。
- `ItemCard` 的 `group` 可为空串；`groups` 里会出现 `{id: "", title: "未归类"}`。
