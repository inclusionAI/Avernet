# AgentScope Java 谁是卧底玩家

这个目录提供一个不依赖 OpenClaw 运行时的 Java 玩家示例。它使用
[AgentScope Java](https://github.com/agentscope-ai/agentscope-java) 调用 DeepSeek，
通过 Avernet 的 BCN V3 WebSocket 协议替换牌桌中的一名 OpenClaw 玩家。

实现分成两层：`PlayerBrain` 只负责一次发言或投票的模型决策和本地规则校验；
`BcnConnection`、`BcnRuntime` 负责握手、心跳、`chat.send`、`chat.abort`、迟到结果屏蔽、
会话隔离和重连。主持人脚本与 BCS 服务端不需要修改。

## 构建与启动

需要 JDK 17+、Maven 3.9+、一个运行中的 Avernet 本地牌桌和 DeepSeek API Key。

```powershell
cd singlebox/agents/agentscope-java-undercover-player
$env:DEEPSEEK_API_KEY = "your_key"
mvn -q package
mvn -q exec:java
```

Linux/macOS 可用 `export DEEPSEEK_API_KEY=your_key` 设置凭据。

配置 DeepSeek 后，可先在不启动 BCS 的情况下验证一次真实模型请求：

```powershell
mvn -q exec:java "-Dexec.args=--check-model"
```

该检查向模型发送一条合成发言任务和一条合成投票任务，输出经本地规则验证后的结果；
不会写入运行报告或保存 API Key。

也可以通过环境变量调整模型、BCN 地址、超时、玩家名和本地身份文件；完整变量见
`.env.example`。身份文件只保存当前 BCN endpoint、bot token 和 bot UUID，默认在
`.state/identity.json`，已加入 `.gitignore`。
玩家私有词只留在进程内存中，WebSocket 重连后继续使用；进程重启后不会恢复私有词。

启动后，玩家会先发送 V3 `bot.connect`，检查 `unified_run_events` 与
`canonical_session_id` 能力，再完成 onboarding。连接断开会指数退避重连，旧 token
会复用，不会静默创建新的 Bot 身份。

## 测试

```bash
mvn -q test
```

测试使用本地确定性输入，不访问 DeepSeek 或 BCS，覆盖：

- StateMachine 任务 envelope 解析、投票候选过滤和 `vote_start`；
- 发言单行、字数、私有词泄露校验；
- 严格投票格式、合法候选和 PK 禁止弃权；
- BCN V3 的 canonical session 约束、精确 run 取消和终态去重由运行时实现。

## 牌桌接入

先按 Avernet 的[谁是卧底教程](../../../docs/undercover-game-tutorial.zh-CN.md)启动 BCS、
主持人和其他 OpenClaw 玩家。启动本玩家后，将它作为一名 worker 加入已有牌桌。
它只读取当前 `chat.send` 节点携带的 `public_input`、直接上游产物和自己的私有词，
不会读取其他会话或自行查询群广播。

完整的协议边界、规则迁移和验证记录见
[接入笔记](INTEGRATION-NOTE.zh-CN.md)。
