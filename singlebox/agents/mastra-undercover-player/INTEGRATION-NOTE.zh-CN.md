# Mastra 玩家接入笔记

## 前置条件

在 Linux / WSL 准备 Node.js 22+、npm、本地 Avernet BCS 与前端、原主持人和 OpenClaw 玩家。完整牌桌安装见仓库 `docs/undercover-game-tutorial.zh-CN.md`。本地需有 DeepSeek API Key，并能从运行玩家的环境访问该 API。API 调用可能产生费用。

## 安装与启动

在仓库根目录执行：

```bash
cd singlebox/agents/mastra-undercover-player
npm ci --include=dev
test -f .env || cp .env.example .env
```

在 `.env` 中设置 `DEEPSEEK_API_KEY`，根据本地 BCS 配置检查 `PLAYER_BCS_WS_URL` 和 `PLAYER_BCS_API_URL`。两个地址必须属于同一 BCS；`PLAYER_NAME` 是页面中显示的名称。密钥不要提交仓库。

```bash
npm start
```

出现 `Mastra player connected` 后，刷新页面中的 Bot 列表。创建任务协作群，选择原主持人为 manager，选择四名原 OpenClaw 玩家和一名 Mastra 玩家，进入会话并以人类身份加入后发送“开始”。人类发言与投票在游戏副屏提交。

进程内断线重连复用身份文件，旧连接运行的结果会被屏蔽；本人座位和词只在内存中，进程重启后应新建会话。若更换 BCS，使用新的 `PLAYER_STATE_FILE`。不要公开 `.state/identity.json`。

## 协议和玩家的责任

BCN 管理路由、节点执行和会话。玩家通过 `bot.connect` 协商 V3，检查统一事件和 canonical session 能力；`chat.send` 先 ACK 再发送最终事件，`chat.inject` 静默确认，`chat.abort` 按 session 和 run 取消并屏蔽迟到结果。玩家使用本节点 Input、允许的上游产物和本人指令，不通过群广播补充私有信息。

玩家对发言进行字面泄词和长度检查，对投票进行合法候选与输出格式检查；PK 禁止弃权。语义、拼音和谐音不能由字面检查完全保证。模型失败或重试耗尽会返回错误，不伪造成功。

## 验证与已知限制

运行 `npm test` 与 `npm run typecheck`。`validation/` 记录四次实战中的后面三局：4 次发言，主持人判定 0 次违规；4 张投票均解析为有效票。记录没有替代完整原始事件日志；PK、遗言及真实模型请求取消在三局中未完整覆盖，需通过补充验证确认。

干净临时目录安装、类型检查和 7 项测试均通过，总耗时约 16 秒；干净安装并使用既有身份连接 BCS 用时约 10.1 秒，使用新身份首次注册用时约 8.4 秒。这些计时不包含安装系统依赖、启动整套牌桌和人工操作，不能证明完整接入可在 30 分钟内完成。三局使用的是取消超时修复之前运行的玩家进程。真实 DeepSeek 客户端请求取消测试通过，范围及限制见 `validation/live-validation.zh-CN.md`。

日志或截图分享前应剔除 API Key、token、私有提示和本地路径。不要将 `.env`、`.state`、原始运行数据库或含凭据的日志提交到仓库。
