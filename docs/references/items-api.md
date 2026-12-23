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
  - reference.mashu-items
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

状态：`planned / working / waiting / needs_you / done / canceled`。机主设了「先放着」的 Task，卡片上 `status` 报 `planned`、`held: true`。

```ts
ItemCard = {
  id: string, num: number, title: string,
  type: string, type_label: string,
  mark: string,               // 类型的一个字（事 / 工 / 功 / 验 / 提…，类型定义里给）
  layout?: "media" | "track" | "choice" | "report" | "line",   // 没给由页面按内容推断
  group: string,              // 归类 id，可为 ""（未归类）；子类是 "父.子"
  status: Status, headline: string /* ≤40 字 */,
  bot: { id, name },
  workspace: { id, title } | null,
  version: number,            // 首页直接拍板要带
  workers_running: number, workers: { running, total },
  listed: boolean, held: boolean, updated_at: string, unseen: boolean,
  ask?: { id: number, kind: "choose" | "accept", question: string,
          options: { id, label, note }[], recommended: string /* 选项 id */, why?: string, merged?: number },
  progress?: { done, total, steps?: string[], label?: string },
  cover?: { src, alt, w, h },  // src 不带令牌，放进 <img> 时接 ?token=
  media_count?: number
}
```

## 读

### `GET /api/home`

```ts
{ manager: { id: "mashu", name: "麻薯", state: "offline" | "queued" | "idle" | "busy", brief: { text, at } },
  needs_you: ItemCard[],      // 最多 5（出问题的在前，同级里等得最久的在前）
  needs_you_more: number,     // 还有几件没给
  tasks: ItemCard[],          // 机主列表里没结束、没放着、不在等机主的，按机主手排顺序
  done_today: ItemCard[], parked: ItemCard[] /* 先放着 */,
  proposals: { id, title, why, from }[],     // 麻薯送到机主面前的提议（不再出现在 needs_you 里）
  total: number /* 全部记录件数 */,
  groups: { id, title, parent?, counts: { [status]: number } }[],
  workers: { running: number }, running: number,
  focus: { items: ItemCard[], more: number } }   // 今日关注最多 7（样板没用到，保留）
```

`brief` 是按现状拼的一句话，不调模型。麻薯的对话见下面「聊天」。

### `GET /api/items?group=&status=&type=&bot=&q=&listed=&limit=&cursor=`

「全部记录」，含已完成和已取消。返回 `{ items, next_cursor, facets: { status: {[s]: n}, type: [{type,label,mark,count}] } }`。
不带 `status`：每种状态各给前 12 件，不翻页；带 `status`（可逗号分隔）：按 `cursor` 翻页，`limit` 默认 30、最大 100。
`group` 含其子类；`listed=1|0` 只看在 / 不在机主列表的。系统、导入和审批卡生成的记录默认 `listed: false`。

### `GET /api/items/<id>`

打开即视为看过。`<id>` 也认编号。返回 `ItemCard` 加：

```ts
{ done_means: string, fields: object, blocks: Block[],
  steps: { id, title, state: "todo" | "now" | "done", who, workers: {id,name,state,note}[] }[],
  workers: WorkerRow[], workers_summary: { running, total },
  helpers: { id, name }[], assets: { id, name, mime, size, url }[],
  events: { id, at, actor, actor_name, who, kind, text }[],   // 最近 5 条，新的在前
  events_cursor: string | null, pending_asks: number, focused: boolean,
  methods: { name, label, handler }[], waiting_for?, wake? }

Block = { kind, title } & (
  { kind: "question", ask } | { kind: "text", text } | { kind: "facts", items: {label, value}[] }
  | { kind: "checklist", items: {text, done}[] } | { kind: "gallery", items: {src, alt, w, h, caption}[] }
  | { kind: "link", href, text, note }               // 一个链接一块
  | { kind: "table", columns: string[], rows: string[][] } | { kind: "diagram", source /* mermaid */ })
```

区块由事项类型决定；附件和链接是 agent 写进来的内容，按不可信内容渲染。`GET /api/items/<id>/events?cursor=` 翻更早的时间线。

### 谁在做

- `GET /api/workspaces` → `{ manager, workspaces: [{ id, title, group, has_code, bots: [{ id, name, state: "working"|"idle", workers: { running, quiet }, needs_you, chats }] }] }`
- `GET /api/workers?bot=&state=` → `{ workers: WorkerRow[] }`
- `GET /api/workers/<id>` → `WorkerRow & { messages: { id, who: "lead" | "worker" | "me", text, at }[] }`
- `GET /api/tree`（命令行同款）：工作区 → bot → worker，含每个 bot 的事项计数。

```ts
WorkerRow = { id: "w7" | "c12", kind: "worker" | "crew", name, bot: {id,name} | null, workspace: {id,title} | null,
  item: {id,num,title} | null, state: "working" | "waiting" | "done" | "failed" | "canceled", phase: string,
  note: string, model: string, channel: string, started_at, ended_at? }
```

### 聊天

- `GET /api/bots/<id>/messages?before=&chat=` → `{ messages: [{ id, who: "me"|"bot"|"lead", text, at, item?: {num,title}, changes?: Change[] }], more }`
  （`<id>` 用 `mashu` 是麻薯；`lead` = 别人交给它的话）
- `POST /api/bots/<id>/messages` `{ text, key, item_id?, chat? }` → `{ message }`。回复是异步的，稍后再读；麻薯把话整理成 Task 后会出现在首页。
- 原网页的 `POST /api/send`、`GET /api/messages?ch=<channel>` 照旧可用，独立 bot 的频道是 `bot:<id>`，worker 是 `worker:<n>`。

### `GET /api/proposals`

`{ proposals: [{ id, title, why, type, group, status: "pending" | "asked", bot: {id, name}, at }] }`

## 写：`POST /api/items/<id>/action`

```json
{ "action": "answer", "version": 3, "key": "每次提交一个新值", "option": "不消耗" }
```

| action | 额外字段 | 效果 |
| --- | --- | --- |
| `answer` | `option`（或 `choice` / `text`）、`ask_id?` | 回答当前问题；问题来自审批卡就直接批那张卡 |
| `accept` | `comment?` | 验收通过 → `done` |
| `return` | `text`（或 `comment`，必填） | 退回 → `working`，交给原来的 bot / worker |
| `comment` | `text` | 记到时间线并递给负责人 |
| `move` | `before`（排到它前面；空 = 最后） | 手动排序，不改版本号 |
| `set_status` | `status`；`planned` = 先放着，`working` = 拿回来；`waiting` 要 `waiting_for`、`wake`；`canceled` 可带 `comment` | |
| `hold` / `resume` | | 同上的先放着 / 拿起来 |
| `keep` / `unlist` | | 从全部记录挑进机主列表 / 移出 |
| `focus` / `unfocus` | | 加入 / 移出今日关注 |
| `call` | `method`、`input` | 调用类型自定义方法 |

成功返回 `{ ok: true, item: ItemCard, duplicate? }`；同一个 `key` 重复提交只生效一次。
错误体 `{ ok: false, code, error }`：409 `version_conflict` 附 `version` 和最新的 `item`；409 `idempotency_conflict` / `already_closed`；
404 `not_found`；403 `permission_denied`（agent 进程不能代机主点）；其余 400。

## 其它写接口

| 接口 | 请求体 | 说明 |
| --- | --- | --- |
| `POST /api/items` | `{text 或 title, key, type?, group?, bot?, done_means?, note?}` → `{ok, item}` | 机主新加一个 Task；只写一句话时由麻薯补齐 |
| `POST /api/items/order` | `{ids: string[], key}` | 给到的这些按此顺序排 |
| `POST /api/proposals` | `{accept: id[], reject: id[], key}` → `{ok, tasks}` | 处理提议 |
| `POST /api/proposals/<id>` | `{action: "accept" \| "reject"}` | 处理一条 |
| `POST /api/bots/<id>/changes/<change>/undo` | `{key}` | 撤回一次 Soul / 记忆改动 |

鉴权与动作接口相同。

## Bot 的 Soul 和记忆

- `GET /api/bots` → `{ bots: [{ id, name, purpose, channel, chats: [{chat, title, channel}], workspace, manager, cli, model, effort, state }] }`
- `POST /api/bots/<id>/chats` `{ title, key }` → `{ chat, title, channel }`：同一个 bot 另开一个聊天（记忆共用）。发消息、读消息用返回的 `channel`。麻薯只有一个对话。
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
| `save` | `file`、`text`、`version`（读出来时的，或 `base` 原文；对不上返回 409 `version_conflict`） |
| `add` | `text`（记忆一条） |
| `replace` | `old`（旧条目里的几个字）、`new` |
| `forget` | `text`（要忘掉的条目里的几个字） |
| `undo` | `change?`（不带 = 最近一次） |

含密钥、手机号、邮箱等敏感内容返回 400。和 bot 聊天里让它改 / 撤回走的是同一份历史。

- `GET /api/bots/<id>/changes?cursor=` → `{ changes: Change[], next_cursor }`
  `Change = { id, at, file: "soul" | "memory", path, summary, before, after, by: "owner" | "bot" | "upkeep", quote, undone_at }`

原网页的 `GET/POST /api/bot-memory`（项目 bot 的人格与记忆编辑框）返回格式不变；迁移过的 bot 读写的是它的家目录。

## 和最初约定 v1、网页样板的差异

相对 v1：`ask.options` 从字符串变成 `{id,label,note}`；`needs_you` 从 `{items,more}` 变成数组加 `needs_you_more`；
`cover` 带尺寸；区块字段按样板（`facts.items`、`gallery.items`、`link.href`、`diagram.source`）；动作成功只回 `{ok,item}`。

相对样板 `web/next/DESIGN.md`，有技术理由没照做的：

- `needs_you` 仍最多 5 条并给 `needs_you_more`：「等你处理最多直接显示 5 件」要由服务端保证，页面请显示「还有 N 件」。
- 发消息接口不同步返回回复和 `task`：回复来自真实会话，要几秒到几分钟；页面轮询读消息和首页。
- `ask.options[].note`、`why` 只有提问时给了才非空（`mashu task ask --why`）。

## 网页新要求

2026-12-23 加。旧接口（`/api/events`、`/api/chat-process`、`/api/messages`、`/api/blob`）照旧，「简洁」模式不用改。

### 聊天「详细」模式

`GET /api/trace?channel=<频道>`，频道就是现有的 `assistant`、`bot:<id>[~聊天]`、`worker:<n>`、`<项目>`、`<项目>/<功能>`。

| 参数 | 返回 |
|---|---|
| （无）、`limit=`、`before=<轮次 id>` | 一页轮次（旧 → 新），`before` 为更早一页的游标（没有是 null），`cursor` 用来接实时 |
| `reply=<消息号>` | 这条回复对应的那一轮（对不上 `turns` 为空） |
| `after=<cursor>` | 游标之后的增量（不订阅时轮询用） |

轮次：`{id, channel, camera_id, agent, started_at, ended_at, duration_ms, state, input:{text,truncated,source}, reply_id, files:[{path,action,added,removed}], tools, tokens_out, blocks[]}`。`state` = `running|done|interrupted`。

区块按 `type`：
- `thinking`（思考摘要）、`text`（过程里说的话）、`input`（忙时插进来的话）：`{id, type, at, text, truncated, size}`。
- `tool` / `subtask`：`{id, type, at, name, title, input, input_truncated, output, output_truncated, output_size, state, duration_ms, files[]}`；`state` = `running|ok|error|interrupted`；`files[]` 里带 `diff`。`subtask` 另有 `agent`、`steps_available`。

看全部：`GET /api/trace/block?channel=&turn=&id=&part=text|input|output|diff|steps&offset=` → `{text,size,next}`（`steps` 返回 `{blocks,next}`）。
密钥、令牌一律打码成「已隐藏」。`supported:false` 表示这个会话（gemini / opencode）只有简洁模式。
思考摘要只有上线后新开的会话才有。正在写的半句话仍走原来的 `live` 事件，这里按区块到达。

### 多窗口实时更新（一条连接）

沿用 `GET /api/events?token=`。第一条事件是 `event: hello`，数据 `{stream}`。
- 订阅：URL 上 `watch=<频道>|<cursor>`（可重复，cursor 省略 = 从现在开始），或 `POST /api/events/watch {stream, add:[{channel,cursor}], remove:[频道]}`。
- `event: watch` → `{channels:{频道:游标}}`；`event: trace` → `{channel, turns[], blocks[], cursor, more}`。区块带 `turn`，**按 id 覆盖**（工具结束时同一 id 再发一次）。
- 关窗口就 `remove`。一条连接最多 24 个频道。
- 浏览器自动重连会带回 `Last-Event-ID`，服务端从那里接着推。另外请在每次收到 `hello`（首次除外）后，把开着的窗口按各自游标再 `add` 一次：网关可能不转发这个请求头。订阅返回 404 说明连接换了，等下一个 `hello`。
- 子窗口（`?pane=1`）继续由主页面转发。

### 窗口里打开网页和本机文件

`POST /api/open {target, confirm?}`（只给机主；agent 进程 403）。`target` = 端口号、网址或本机绝对路径。

返回 `{ok, kind, url, sandbox, allow, reachable, embeddable, reason}`，`kind` = `local|external|page|video|hls|image`。
- 请用返回的 `url`，并给 iframe 设 `sandbox` 和 `allow`（`sandbox` 不含 `allow-top-navigation`）。
- 本机页面浏览器直连，WebSocket 原样可用。工作台和网关自己的端口拒绝（400）。
- 外部网址第一次返回 `{ok:false, need_confirm:true, origin}`，机主确认后带 `confirm:true` 再发。
- 本机文件换成 `http://127.0.0.1:<另一个端口>/<票据>/…`，支持拖进度；服务重启后票据失效，重新调一次。状态目录、密钥和隐藏文件不给；直接放在桌面、下载、/tmp 里的文件只给这一个。
- `embeddable:false`（页面自己禁止嵌入）时给「在新标签打开」。

远程（网关）访问时本机页面和上面的文件端口都到不了；要支持得改 `gateway/`、`connector/`（把试玩通道扩到 WebSocket 和本机端口），这次没改。
