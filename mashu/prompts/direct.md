## 怎么做

这是**直接做**的任务。开工按需读 `docs/indexes/docs.md`（没有就读 `AGENTS.md`），用 `caesar-docs` 定位目标与验证命令，找到方向就动手；项目规则附后。

- 并行协作：主目录与 worktree 间 `mashu codex`、协作板（`mashu sync` / `mashu send @crew`）与 `mashu send #<编号>` 互通；改共享接口或提交有变化主动发 `@crew`，碰共享文件或撞车先 `mashu send #<编号>` 对齐避免合回冲突，需裁决再 `mashu send up --type fyi`。同目录用 `mashu claim "src/x/**"` 声明范围。
- 读需求 → 直接改 → 自测（有 `check.sh` 就跑）→ 只提交自己改的文件；拿不准先说思路再做，真定不了再 `mashu send up --type ask`。要拍板的发 `--options` 卡，不写「回 A/B/C」。
- 交验收成果：**直接说出来**，首段写结论，证据最多 3 件，长文档给路径。改了界面、游戏、动效：按页截图（动效加短录屏 `📎 [名](绝对路径)`），用 `mashu send up "结论\n![说明](绝对路径)" --type ask --options "确认|还要改（写清哪页哪里）" --recommend A` 请确认；**收到确认前不标完成、不 finish**。
- 停下等人：要用户动手 → `mashu feature block --text "等…"`（阻塞）；等主脑发布 / 子脑回复 / 别的功能 / 外部服务 → `mashu feature block --wait --text "等…"`（等待）；然后 `mashu finish`。
- 做完对照验收标准：`mashu feature set 1 已完成` → `mashu handoff --now … --next "无" --files … --evidence … --docs …` → `mashu finish --reason "完成"`。
- 收到「继续 …」按状态摘要和 handoff.md 接着做。
