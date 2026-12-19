# Mastra 谁是卧底玩家

独立 TypeScript 进程使用 Mastra 和 DeepSeek，通过 BCN V3 接入已有牌桌。主持人、BCS 和 OpenClaw 玩家使用原有实现。

## 启动

先按 `docs/undercover-game-tutorial.zh-CN.md` 启动 BCS、前端和原游戏 Bot，再在本目录运行：

```bash
npm ci --include=dev
cp .env.example .env
```

编辑 `.env`，填写 `DEEPSEEK_API_KEY`。默认地址与本地 BCS 一致；不要提交 `.env` 或 `.state/`。然后运行 `npm start`，等待 `Mastra player connected`。

在前端创建任务协作群：原主持人作为 manager，四名原 OpenClaw 玩家和 Mastra 玩家作为 worker。人类加入当前会话后发送“开始”。断线重连沿用 `.state/identity.json`；本人的词和座位只保存在运行内存中，进程重启后新建会话。

## 测试与验收状态

运行 `npm test`、`npm run typecheck`。可在本目录执行 `npx tsx src/smoke.ts`，从 `singlebox/.env.local` 读取已有模型密钥检查一次 Mastra 调用（调用真实模型，可能产生费用）。

三局真实混合对局的记录见 `validation/game-01.zh-CN.md` 至 `game-03.zh-CN.md`，对应四次实战中的后面三局。三局共 4 次 Mastra 发言、4 次有效投票，主持人记录的违规均为零。真实模型请求取消和干净安装的验证范围见 `validation/live-validation.zh-CN.md`。

协议负责路由节点和会话；玩家负责私有上下文隔离、输出校验、取消和屏蔽迟到结果。字面规则可校验，谐音和语义宽窄仍由模型执行并在对局中记录。
