# 真实模型取消与干净安装验证

## DeepSeek 请求取消

使用 WSL 中已配置的 DeepSeek 密钥、Mastra Agent 和玩家 Runtime 发起一次真实模型请求。在进程内观察到向 DeepSeek 域名发起 fetch 后，发送 `chat.abort`。结果：运行时确认取消；发送的唯一终态为 `aborted`；等待 1 秒未观察到 final 或 error。输出不包含密钥、请求内容或模型回复。

本次覆盖真实 Mastra/DeepSeek 客户端与 Runtime，不经过真实 BCN WebSocket，也无法证明服务端一定收到请求或停止计费。模拟测试另覆盖未确认取消和迟到结果。

运行方式：在玩家目录执行 `npx tsx src/live_abort.ts`，脚本读取 `singlebox/.env.local` 中的模型密钥；会调用真实服务，可能产生费用。

## 干净安装与 BCN 连接

将玩家代码复制到临时目录，排除 `.env`、身份文件和 `node_modules`，执行 `npm ci --include=dev`，使用本机已有模型配置和既有 Bot 身份连接运行中的 BCS。安装到输出 `Mastra player connected` 用时约 10.1 秒。临时进程结束后已恢复原玩家进程。

第二次使用干净临时目录和新 Bot 身份，安装并完成首次连接与 onboard 用时约 8.4 秒；本地 BCS 会保留名为“Mastra验收临时玩家”的离线测试注册。

两次计时依赖已经安装的 Node.js、npm 和可用的 BCS 及模型凭据；没有从头安装系统工具、搭建整套牌桌或让独立用户组局，因此不能作为完整 30 分钟接入验收的计时证明。此前从干净目录安装、类型检查与 7 项测试用时约 15.8 秒。
