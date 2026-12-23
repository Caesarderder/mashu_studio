# 放进仓库的第三方文件

全部从本地加载，网页不请求外网。升级时换文件、改这张表，再跑 `tests/test_web_next.py`。

| 文件 | 来源 | 协议 | sha256 前 16 位 | 用途 |
| --- | --- | --- | --- | --- |
| preact-htm.js | htm 3.1.1 自带的 `preact/standalone.module.js`（内含 Preact） | Apache-2.0、MIT | 72284e8e9079c878 | 组件和渲染，13 KB |
| markdown-it.min.js | markdown-it 14.4.0 `dist/` | MIT | c5061ab4419c1c00 | Markdown，128 KB |
| mermaid.min.js | mermaid 11.17.2 `dist/` | MIT | 581ed7d74bd9048d | 流程图和思维导图，3.5 MB；页面里真有图时才加载 |

协议原文在 `licenses/`。
