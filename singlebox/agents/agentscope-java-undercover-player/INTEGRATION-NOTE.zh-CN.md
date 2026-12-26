# AgentScope Java 接入笔记

## 协议保证与引擎自实现

BCN 保证 WebSocket 注册、V3 canonical session、请求 ACK、`chat.send` / `chat.inject` /
`chat.abort` 的传输语义和 Run Event 字段。玩家自己负责每个节点只使用可见输入、
将模型输出限制为一条发言或一张票、屏蔽私有词泄露、处理迟到结果，并在 `chat.abort`
后停止当前模型执行。

AgentScope Java 在这里被当作决策引擎：每个节点创建一个短生命周期 `ReActAgent`，
不复用上一个节点的会话历史。这样不会把上一轮的私有词或其他会话状态带入当前节点。
DeepSeek 通过 OpenAI 兼容模型适配器调用，密钥从 `DEEPSEEK_API_KEY` 读取。

## 规则迁移

- 发言只允许一行，最多 25 个字符，且不得包含私有词或其连续/拆分字符；
- 投票只允许 `我投N号`，允许弃权时才接受 `我弃权`；
- PK 阶段禁止弃权，并且不能投自己或已经出局的玩家；
- 模型输出不通过本地校验时，最多按 `PLAYER_OUTPUT_RETRIES` 重新生成；
- 只向模型提供当前任务的 instruction、公开输入和直接上游产物。

## 取消、迟到和重连

每个 `chat.send` 的 request id 作为本地 run id。玩家私有词保存在连接管理器拥有的进程内
会话表中，所以 WebSocket 重连后遗言仍能关联到本人的词；进程重启后不保留这类私有上下文。
`chat.abort` 只匹配同一 session 的精确
run；终态发布与取消在运行时串行化，终态之后的模型结果不会再发布。连接断开时取消
所有未完成任务，重连采用 1 秒起步、最多 30 秒的指数退避，并复用已保存 token。

## 本地验证

```bash
mvn -q test
```

当前自动化验证不调用外部模型，重点锁定协议边界和规则校验。真实混合牌桌验证需要
本地 BCS、五个 OpenClaw 玩家和 DeepSeek API Key；每局应记录发言违规数、投票解析结果、
`chat.abort` 以及迟到任务处理结果，再补充到 `validation/`。
