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

# 事项网页接口 v1

两条线共用。数据层在 `mashu/items/api.py`，路由在 `mashu/server.py`。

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
  unseen: boolean             // 上次打开详情之后有值得看的新变化
}
```

## 读

### `GET /api/home`

```ts
{ manager: { id: "mashu", name: "麻薯", state: "offline" | "queued" | "idle" | "busy" },
  needs_you: { items: ItemCard[], more: number },   // 最多 5；出问题的在前，同级里等得最久的在前
  focus:     { items: ItemCard[], more: number },   // 最多 7；机主定的名单里没结束的
  groups:    { id, title, parent?, counts: { [status]: number } }[],   // 只数没结束的；子类的数也计入父类
  running: number }                                  // 正在干活的 worker 数
```

麻薯的对话沿用现有接口：频道 `assistant`，`POST /api/send`、`GET /api/messages?ch=assistant`。

### `GET /api/items?group=&status=&type=&bot=&q=&cursor=`

`{ items: ItemCard[], next_cursor: string | null }`。默认不含 `done / canceled`；`status` 可逗号分隔；`group` 含其子类。每页 30。

### `GET /api/items/<id>`

打开即视为看过（`unseen` 归零）。`<id>` 也认事项编号。返回 `ItemCard` 加：

```ts
{ version: number, done_means: string, fields: object,
  blocks: Block[], assets: { id, name, mime, size, url }[],
  workers: { id, kind: "worker" | "crew", bot, state, model, channel, started_at, ended_at?, reason? }[],
  events: Event[],            // 最近 5 条，新的在前
  events_cursor: string | null }

Event = { id, at, actor, actor_name, kind, text }

Block = { kind, title } & (
  { kind: "question", ask } | { kind: "text", text } | { kind: "facts", rows: {label, value}[] }
  | { kind: "checklist", items: {text, done}[] } | { kind: "gallery", assets: number[] }
  | { kind: "link", links: {label, url}[] } | { kind: "table", columns: string[], rows: string[][] }
  | { kind: "diagram", mermaid: string })
```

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

成功返回写完后的详情（同 `GET /api/items/<id>`）。

错误体 `{ ok: false, code, error }`：409 `version_conflict`（附当前 `version`）/ `idempotency_conflict` / `already_closed`；404 `not_found`；403 `permission_denied`；其余 400。

## 相对最初约定的细化（新增，不改原字段）

- `GET /api/items` 多了 `bot=` 筛选；新增 `GET /api/items/<id>/events?cursor=` 翻更早的时间线。
- 详情多了 `pending_asks`（还排着几个问题）、`focused`、`methods: {name,label,handler}[]`，`waiting` 时有 `waiting_for`、`wake`。
- `ItemCard` 的 `group` 可为空串；`groups` 里会出现 `{id: "", title: "未归类"}`。
