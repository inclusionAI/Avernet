# 沙箱实例探活

**Backend 内部定时任务**：注入 `SandboxInstanceProbe`，对去重后的完整 `sandbox_id` 分别调用 `probe(sandbox_id=...)`。这是进程内调用，不需要登录态、超级管理员权限，也不用请求自己的 HTTP 接口。只传当前 Backend 环境的沙箱；`probe` 是同步 I/O，异步任务应在有界线程池中执行，避免阻塞事件循环或无限并发。

**手工联调**：

```http
GET /api/system/health/sandbox-instance?sandbox_id=ARCA-SANDBOX-11111111-2222-3333-4444-555555555555%402&env=prod
```

只有这个手工 HTTP 入口需要超级管理员权限。将示例 ID 换成实际 `sandbox_id`，保留 `@2` 等路由后缀；`env` 必须与当前 Backend 的环境一致（`dev`、`pre` 或 `prod`）。企业版 Backend 通过 Arca 代理探测指定沙箱，不走 BaaS，不按 Bot 查找实例，也不会触发重启。

| 引擎 | 探测方式 |
| --- | --- |
| 新版 AICoding | 读取 Relay 的 `:20003/api/engine/status`，要求 `ready: true`、`status: "ready"` 及匹配的进程信息，不依赖 `relayNew`；不查 Adapter `/readiness`。 |
| OpenClaw | 只查 `:20003/api/engine/status`。`process.running` 为布尔 `true` / `false` 时分别返回 `ready` / `not_ready`；缺失或非布尔返回 `unknown`。该字段反映 Adapter 内部探测（默认 `:18789/readyz`），`false` 不等于进程退出，也不能区分启动中与启动后故障。 |
| Hermes | 只查 `:20003/api/engine/status`。`process.running` 为布尔 `true` / `false` 时分别返回 `ready` / `not_ready`；缺失或非布尔返回 `unknown`。默认的底层 `:18765/health` 可能只返回 Dashboard HTML，这里只表示该探针通过，不代表 Hermes 能处理消息。保留 Adapter `/readiness` 供按需排障。 |
| Claude Code | 识别引擎后，只有 `process.running` 为布尔 `true` 才查同一沙箱的 `:18900/health`，否则返回 `unknown`。第二跳 HTTP 200 且 `ok: true` 返回 `ready`，只表示 Gateway 存活，不代表引擎就绪。 |
| DeepSeek Harness | 只查 `:20003/api/engine/status`，读取已有的 `process.running`。布尔 `true` / `false` 分别返回 `ready` / `not_ready`；缺失或非布尔返回 `unknown`。`ready` 仅表示 Adapter 报告 `running=true`，不能证明 SDK 子进程存活或已就绪。 |

Backend 不使用 `transition` 判断健康；即使切换或重启中，也只按上表报告当次观测结果，不据此触发恢复。

现有 Adapter、镜像及旧接口行为保持不变，不要求 DeepSeek Harness 返回新字段。

`ready` 统一表示该引擎配置的探测通过，并不保证引擎业务可用。具体通过了哪项检查，看 `engine.reason` 和 `engine.source`。

看结果时，以 `engine.state` 和 `engine.reason` 为准，不要把接口 HTTP 200 当成引擎健康。上游返回非 200、请求超时或回包无法确认时，返回 `unknown`；若收到上游 HTTP 错误，可看 `engine.upstream_http_status`。不支持的探测返回 `unsupported`。这条接口不判断沙箱是否已销毁，也不验证消息能否正常收发。

返回的 `engine.trace_id` 是 Backend 当前链路的 Trace ID；内部定时任务没有链路上下文时为 `null`。每次探测仍会返回单独的 `engine.probe_id`。每次非 `ready` 探测记录 `sandbox_probe.non_ready`，包含 `sandbox_id`、`reason`、请求端口和路径、上游 HTTP 状态以及这两个关联 ID。代理准备、Trace 获取及未预期异常也记录 `sandbox_id` 和异常类型，不打印异常正文、签名头或上游原始回包。
