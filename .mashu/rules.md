# 项目规则

> 每条都会拼进本项目每个执行者的系统提示。子脑和麻薯可以迭代它。

这个项目就是麻薯系统本身：你改的代码正被你所在的系统运行着。
- 不要运行 `./start.sh stop` / `restart`，不要杀 tmux 会话或 server 进程，也不要自己 `mashu release`。改完代码交付后 `mashu report` 请主脑发布（主脑跑 `mashu-dev release` 过发布检查再上线）；不要请用户点「重启服务」按钮。
- 改动涉及 `status_data` 或 `/api/state` 调用链时：不在每次请求里做全量仓库扫描或起大量 git 子进程，完整扫描只放在交付和检查阶段，状态页用限定范围加缓存。标完成前跑 `bin/mashu-dev state-probe`（工作区代码 + 真实数据只读副本的状态接口测速；check.sh 在改到 studio.py / server.py 时也会自动跑），把耗时写进 handoff 的 evidence；超过 5 秒或「未验证」不标完成。（#21 事故：每次请求全扫嵌套仓库，40 秒）
- 测试只用 `bin/mashu-dev test`（带全机锁的全量单测，排队会打印前面是谁在跑；假 claude + 独立 tmux，不影响运行中的麻薯）；只跑自己的模块加 `discover -s tests -p test_xxx.py`。
- 不要改 `state/` 下的任何文件。
- 全量单测（`bin/mashu-dev test`）以 3 分钟为性能参考，超过时记录并提醒，不单因耗时阻止交付或发布。新增测试要说明能发现的真实问题并验证断言有效。同一行为只测一处，断言查状态和数据，不写死提示文案；起子进程、git 仓库、网关这类重测试要共享夹具（setUpClass），不用真 sleep 等时间。交付时把全量耗时写进 handoff 的 evidence，测试失败仍须修复。
