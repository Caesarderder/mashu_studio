# Mashu 工作台：设计说明（第一步样板）

**一句话**：打开就是你的 Task 列表。等你的排最前，在那一行就能拍板；其余一行一件；跟麻薯说话在旁边。

## 信息怎么取舍
- **首页只回答三个问题**：有什么等我（红印）、我关心的走到哪了（一句话 + 进度）、怎么交代新的事（顶上写一句，或跟麻薯说）。
- **一次只展开一件**。处理完盖一个印，自动换下一件，不跳页。连点、断网重试都只算一次；内容变了会先换成最新的再让你定。
- **默认收起**：在干活的 worker、今天做完的、先放着的、全部记录，都只占一行数字；过程日志在详情最后折叠。
- **颜色只说一件事**：红色只表示等你处理。其他状态靠形状和字区分，深浅色一样。
- bot 不能往列表里加。它们的提议合成一行「麻薯提议加 N 件」，你勾了才进来。

## 各类型怎么区分
每类有一个字的印（工、功、验、拍、研、版、提……），字由后台给。版式只有五种，后台给每类选一种，**新增类型不用改前端**（样板里的「合同」就是前端没写过的类型）：

| 版式 | 用在 | 记录里以什么为主 | 首页那一行的右侧 |
| --- | --- | --- | --- |
| media | 成品验收 | 大图和张数 | 小图 |
| track | 工单、功能、发版 | 走到哪一步，或做完几项 | 步骤名或 14/18 |
| choice | 拍板 | 几个选项，推荐的加粗 | — |
| report | 调研、合同 | 一段结论 | — |
| line | 提醒 | 只有一行 | — |

## 需要后台补的字段和接口（约定 v1 里没有）
- **ItemCard**：`version`（首页直接拍板要用，**必须有**）、`mark`、`layout`、`workspace {id,title}`、`workers_running`、`media_count`；`cover` 用 `{src,alt,w,h}`；`progress` 加 `steps[]`（步骤名）和 `label`；`ask` 加 `kind`（choose / accept）、`why`、`merged`，选项用 `{id,label,note}`。
- **首页** `GET /api/home`：`manager.brief {text,at}`、`needs_you[]`、`tasks[]`（按机主的顺序）、`done_today[]`、`parked[]`、`proposals[] {id,title,why,from}`、`total`、`workers.running`。
- **动作**：`answer {option}`、`return {text}`、`move {before}`（排序）、`set_status planned`（先放着）。成功回 `{ok,item}`，409 回 `{error,item}`（带最新内容）。
- **加 Task** `POST /api/items {text,key}`；**处理提议** `POST /api/proposals {accept[],reject[],key}`。
- **列表** `GET /api/items`：加 `limit`、`facets`（各状态和类型的数量）。不带状态时，每种状态各给前 12 件。
- **详情**：`steps[] {title,state,workers[]}`。
- **谁在做**：`GET /api/workspaces`（bot 带在做和没动静的 worker 数、等你几件）、`GET /api/workers?bot=&state=`、`GET /api/workers/<id>`（带对话）。
- **聊天**：`GET /api/bots/<id>/messages?before=`、`POST …/messages {text,key,item_id?}`；麻薯把话整理成 Task 时，应答带 `task`。

## 第二步给 Soul 和记忆留的位置
- **聊天里**：bot 那条回复的时间下面一行小字「记下了：…」或「Soul 已改：…」，右边「撤回」，点开看前后差别。消息带 `changes[] {id, file: soul|memory, summary, before, after, undone_at}`，撤回用 `POST /api/bots/<id>/changes/<change_id>/undo {key}`。
- **bot 页**：已有「对话 / Soul 和记忆」两栏。后一栏可直接改（带版本号，冲突回 409），下面是改动历史 `GET /api/bots/<id>/changes?cursor=`，自动整理也记在这里（`by: owner | bot | upkeep`）。
- 这类改动不进 Task 列表，也不弹提醒。
