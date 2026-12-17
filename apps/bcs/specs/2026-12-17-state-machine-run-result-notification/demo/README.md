# Issue #2610 演示视频

文件：`issue-2610-fault-recovery-demo.mp4`（77 秒，1280×720）

本视频为 `oss-camp2026` 基线上的自动化 headless 故障注入演示，录制内容包括：

1. 注入 Chat StateMachine run 节点失败后，运行进入 Failed 并在同一事务写入
   `run-result:{run_id}` 检查点、发出 `state_machine.run.failed` 事件；
2. 脱敏 Bot-only 结果消息投递给 `run.created_by`；
3. 投递失败由恢复扫描补投、重放/竞态只投递一次、会话结束/群关闭/接收者移除跳过、
   迟到节点产物不推进阶段；
4. 主持人技能自动重开当前阶段（最多两次，`user_aborted` 不自动重试）；
5. 连续 10 次故障注入：10/10 投递 manager 结果恰好一次、0 卡死。

视频中展示的命令（Linux/WSL）：

```bash
cargo test -p bcs-collaboration-runtime --test runtime_progression run_result_tests
cargo test -p bcs-message-flow --test state_machine_run_result
python -m unittest test_retry_limit -v   # under referee skill tests directory
```
