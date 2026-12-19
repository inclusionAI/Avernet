# 沙箱实例探活

**Backend 内部定时任务**：注入 `SandboxInstanceProbe`，对去重后的完整 `sandbox_id` 分别调用 `probe(sandbox_id=...)`。这是进程内调用，不需要登录态、超级管理员权限，也不用请求自己的 HTTP 接口。只传当前 Backend 环境的沙箱；`probe` 是同步 I/O，异步任务应在有界线程池中执行，避免阻塞事件循环或无限并发。

**手工联调**：

```http
GET /api/system/health/sandbox-instance?sandbox_id=ARCA-SANDBOX-11111111-2222-3333-4444-555555555555%402&env=prod
```

只有这个手工 HTTP 入口需要超级管理员权限。将示例 ID 换成实际 `sandbox_id`，保留 `@2` 等路由后缀；`env` 必须与当前 Backend 的环境一致（`dev`、`pre` 或 `prod`）。企业版 Backend 通过 SandboxRuntimeClient 的 Arca SDK 命令执行能力，在指定沙箱内调用固定的本地 HTTP 接口，不走 BaaS，不按 Bot 查找实例，也不会触发重启。

| 引擎 | 探测方式 |
| --- | --- |
| 新版 AICoding | 读取 Relay 的 `:20003/api/engine/status`，通过顶层 `engine: "aicoding"` 识别引擎，`process.running` 为布尔 `true` 时返回 `ready`，其他情况保守返回 `unknown`；不要求顶层 `ready`、`status` 或内层 `process.engine`，不依赖 `relayNew`；不查 Adapter `/readiness`。 |
| OpenClaw | 只查 `:20003/api/engine/status`。`process.running` 为布尔 `true` / `false` 时分别返回 `ready` / `not_ready`；缺失或非布尔返回 `unknown`。该字段反映 Adapter 内部探测（默认 `:18789/readyz`），`false` 不等于进程退出，也不能区分启动中与启动后故障。 |
| Hermes | 只查 `:20003/api/engine/status`。`process.running` 为布尔 `true` / `false` 时分别返回 `ready` / `not_ready`；缺失或非布尔返回 `unknown`。默认的底层 `:18765/health` 可能只返回 Dashboard HTML，这里只表示该探针通过，不代表 Hermes 能处理消息。保留 Adapter `/readiness` 供按需排障。 |
| Claude Code | 识别引擎后，只有 `process.running` 为布尔 `true` 才查同一沙箱的 `:18900/health`，否则返回 `unknown`。第二跳 HTTP 200 且 `ok: true` 返回 `ready`，只表示 Gateway 存活，不代表引擎就绪。 |
| DeepSeek Harness | 只查 `:20003/api/engine/status`，读取已有的 `process.running`。布尔 `true` / `false` 分别返回 `ready` / `not_ready`；缺失或非布尔返回 `unknown`。`ready` 仅表示 Adapter 报告 `running=true`，不能证明 SDK 子进程存活或已就绪。 |

Backend 不使用 `transition` 判断健康；即使切换或重启中，也只按上表报告当次观测结果，不据此触发恢复。

现有 Adapter、镜像及旧接口行为保持不变，不要求 DeepSeek Harness 返回新字段。

`ready` 统一表示该引擎配置的探测通过，并不保证引擎业务可用。具体通过了哪项检查，看 `engine.reason` 和 `engine.source`。

看结果时，以 `engine.state` 和 `engine.reason` 为准，不要把接口 HTTP 200 当成引擎健康。上游返回非 200、请求超时或回包无法确认时，返回 `unknown`；若收到上游 HTTP 错误，可看 `engine.upstream_http_status`。不支持的探测返回 `unsupported`。这条接口不判断沙箱是否已销毁，也不验证消息能否正常收发。

返回的 `engine.trace_id` 是 Backend 当前链路的 Trace ID；内部定时任务没有链路上下文时为 `null`。每次探测仍会返回单独的 `engine.probe_id`。每次非 `ready` 探测记录 `sandbox_probe.non_ready`，包含 `sandbox_id`、`reason`、请求端口和路径、上游 HTTP 状态以及这两个关联 ID。SDK 执行失败、Trace 获取及未预期异常也记录 `sandbox_id` 和异常类型，不打印异常正文、签名头或上游原始回包。

## SDK 探测链路

`Backend → SandboxRuntimeClient.exec_command → Arca SDK → 沙箱内 curl → 本地探活接口`。不经过 HTTP 代理，不生成代理 token；SDK 继续使用既有运行时凭证及租户配置。完整 ID 的 `@N` 后缀拆为 `tenant_idx=N`，SDK 接收不带后缀的原始沙箱 ID，无后缀默认租户 0。

只执行固定只读命令，不接受自定义 URL 或命令；curl 禁用代理环境，不跟随重定向，单次 HTTP 最长 5 秒，SDK 命令超时参数为 10 秒（不保证包含 SDK 连接阶段的总耗时）。分别校验 SDK 返回错误、命令退出码、HTTP 状态和 JSON；SDK 返回 `TIMEOUT` / `TIMED_OUT` 或抛出 `TimeoutError` 时为 `timeout`；curl 退出码 28 也为 `timeout`，即使同时带有 SDK 错误标记也优先按超时分类。其他 SDK 失败为 `sdk_execution_failed`，没有 SDK 失败标记的其他非零退出码为 `request_failed`。这些失败均不能作为沙箱已销毁的依据。原始输出与 stderr 不写日志。

本次只替换探活传输，不增加生命周期查询、调度或重启行为；生命周期查询应由后续巡检编排按需调用。

### 校验日志

按响应中的 `engine.probe_id` 搜索，可关联同一次探测的目标校验、SDK 执行结果或异常、响应校验与最终结果。Claude Code 的两跳探测使用同一个 `probe_id`，按端口和路径区分。

- `sandbox_probe.validation`：目标校验通过时记录完整/原始沙箱 ID、租户编号、端口、路径及 `transport=sdk`；响应校验通过时记录 HTTP 状态和 JSON 对象校验结果。此日志为 INFO。
- `sandbox_probe.execution_result`：记录命令退出码、SDK 是否返回错误、stdout/stderr 是否存在，不记录实际输出。此日志为 INFO。
- `sandbox_probe.validation_failed`：WARNING，包含 `sandbox_id`、端口、路径、失败阶段 `stage`、`reason` 和 HTTP 状态（未取得时为 null/None）。阶段区分 `target_validation`、`sdk_execute`、`command_exit`、`http_status_parse`、`http_status`、`json_decode`、`json_object`。
- 原有 `sandbox_probe.non_ready` 保留，带 Backend `trace_id` 和每次探测的 `probe_id`。SDK 调用失败不等同于鉴权失败；没有明确证据时不记录“鉴权失败”或“鉴权已通过”。
