# Issue #2610 基线复现记录

- 日期：2026-12-17
- 范围：本地 `apps/bcs` StateMachine runtime 基线（未合入本次修复前）
- 环境：Rust 1.94.0 GNU toolchain（Windows）

## 复现步骤（代码路径 + 本地对局操作）

1. 基线 `fail_run`（`runtime/completion.rs`）只调用
   `StateMachineRunRepository::update_run_status(... Failed ...)`，随后
   `supersede_inactive_node_dispatches`、非 Chat 会话的 terminal IM 准备/服务会话完成，
   以及日志输出；没有写 `run-result:{run_id}` 检查点，也没有调用任何结果发布端口。
2. Chat 会话的 one-shot run 在 `complete_run_if_done` 成功路径会调用
   `ensure_chat_result`，把最终产物以 `run.created_by` 身份发回会话并触发
   `state_machine.run.completed`；失败路径没有对应调用。
3. 本地对局复现操作：启动 singlebox 谁是卧底 profile 后，在发言或投票 run 运行期间
   停止一个玩家 Bot（或让人类 HumanInput 节点超过 15 分钟超时），观察：
   - 服务端 run 记录进入 `failed`（节点 `max_attempts=1` 时触发 FailRun）；
   - 主持人（`run.created_by`）没有收到任何 `chat.send` / Send，也没有
     `state_machine.run.failed` 公开事件；
   - 主持人下一次被激活只能等人类发送 `卡住了`，再手动执行
     `uc open-round --retry` / `uc open-vote --retry`。
4. 本地自动化基线验证：运行现有 runtime/store/message-flow 测试，失败分支只断言状态
   变更与节点/派发行为，不存在 run result 投递或 failed/aborted 公开事件断言。

## 修复后对照

修复后同一故障路径在 `FailRun` 事务中写入 `run-result:{run_id}` 检查点并发出
`state_machine.run.failed`；运行时经 Send 队列（队列关闭时 legacy Send）向
`run.created_by` 投递 `[State Machine Run Result]` 结构化消息。主持人收到后按
`uc status` 自动 `--retry`，同一轮最多两次，`user_aborted` 不重试。
