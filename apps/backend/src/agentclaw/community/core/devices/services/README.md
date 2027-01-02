# `agentclaw.community.core.devices.services` — DeviceContextResolver

全仓**唯一** provider 解析点。caller 用 `(bot_id, user_id)` 入参，
resolver 查 `binding.device_provider` 拿 provider，委托对应
`ConnInfoBuilder` 算 `conn_info`，包成 typed `DeviceContext` 出口；
下游 dispatcher 只看 `ctx.provider` 选 plugin 实例。

## 架构

```
        caller (bot_management / cron / expert_chat / yuque / sync_bot_config / ...)
                │  (bot_id, user_id)
                ▼
        ┌───────────────────────────┐
        │  DeviceContextResolver    │  ← 唯一 provider 解析点
        │  (device_context_resolver │     binding.device_provider 单源
        │   .py)                    │     委托 builder + schema 归一
        └────────────┬──────────────┘
                     │  DeviceContext(provider, conn_info, binding_id, bot_id, user_id)
                     ▼
        ┌───────────────────────────┐
        │  Dispatcher               │
        │  ├─ FilesystemDispatcher  │  ← di/modules/skill_center_module.py
        │  └─ DeviceSyncDispatcher  │  ← plugins/prod/device_sync.py
        └────────────┬──────────────┘
                     │  ctx.provider → 选 plugin 实例
                     ▼
        Baas / Arca / Teclaw / Local Plugin → 拨号
```


## 入参规范

```python
ctx = resolver.resolve_for_bot(bot_id: str, user_id: str) -> DeviceContext
```

- `bot_id` — 业务 bot ID。
- `user_id` — 操作者身份（非 owner 时 caller 须自行权限校验，
  resolver 不做权限判断）。

可能抛出：

- `DeviceNotBoundError` — bot 无 active binding（未 apply / 已 release）。
- `UnknownProviderError` — `binding.device_provider` 是未知值（DB 异常）。
- `ConnInfoBuildError` — 底层 conn_info 计算失败。
- `DeviceOfflineError` — provider 明确确认当前没有 active device；属于等待设备上线的正常状态。
- `DeviceConnectionUnavailableError` — timeout、5xx 等无法确认设备状态的暂时连接故障。

## `DeviceContext` 字段

| 字段          | 含义                                       |
| ------------- | ------------------------------------------ |
| `provider`    | `arca` / `baas` / `teclaw` / `local`       |
| `conn_info`   | 拨号字段 dict（命名经 resolver schema 归一）|
| `binding_id`  | `ac_entity_device_binding.id`              |
| `bot_id`      | caller 透传                                |
| `user_id`     | caller 透传（用于 device_affinity / 审计）|

frozen dataclass，不可变。

## 4 个 ConnInfoBuilder（`conn_info_builders/`）

| Builder                | 复用底层逻辑                                                       |
| ---------------------- | ------------------------------------------------------------------ |
| `ArcaConnInfoBuilder`  | 复用 `ArcaDeviceService` proxy 配置                                |
| `BaasConnInfoBuilder`  | 委托 `baas_conn_info.build_baas_conn_info_for_http`（baas /http-info）|
| `TeclawConnInfoBuilder`| 复用现 teclaw plugin 内 OSS 装配逻辑                                |
| `LocalConnInfoBuilder` | 兼容期 fallback（无 binding 场景；含 desktop pathlib path）         |

builder 仅算 conn_info，不做权限判断。BaaS builder 会把边界层结构化
`NO_ACTIVE_DEVICES` 转为 provider-neutral `DeviceOfflineError`，并把网络/5xx
转为 `DeviceConnectionUnavailableError`；不得靠异常字符串识别。

离线与暂态按响应结构和状态码区分：`404 NO_ACTIVE_DEVICES` 或非 2xx 响应中
携带 `MACHINE_OFFLINE`、`MACHINE_NOT_CONNECTED`、`MACHINE_NOT_FOUND`、
`INSTANCE_NOT_ASSIGNED`、`DEVICE_OFFLINE` 等离线标记时，BaaS builder 将
`BaasNoActiveDevicesError` 和 `BaasBotNotFoundError`（Bot 已回收、过期或未
发布）转为 `DeviceOfflineError`；`503 NO_ACTIVE_DEVICES` 仍是启动窗口内的
暂态，按网络/5xx 处理，不能判为离线。`DeviceContextResolver.binding_status()` 只读取持久化的绑定状态，不解析连接或访问 provider（记录不存在
返回 `None`）；健康对账写入的持久化 `OFFLINE` 可供 MCP 投递在解析连接前
直接短路为 `DeviceOfflineError`。

旧渠道配置生成和资源文件下载/预览使用 `CheckedDeviceFileSystem` 可选能力：
已确认缺失才返回 `None`，运行时离线或网络暂不可用抛出对应的 typed error，
由旧 HTTP 适配层返回 503。权限和来源不明的错误不得伪装为文件缺失或暂态。
未实现该能力的旧 provider 在预览或配置读取时可以返回实际内容，但返回 `None`
时会失败，因为无法区分缺失与故障；受大小限制的下载则直接失败，避免跳过预检。其他
`read_file` 调用保留原契约。企业部署需要同时更新公共版本与企业 provider。

`DevicePathIsNotDirectoryError`（`NotADirectoryError` 子类）表示目录列表命中
已存在的文件路径。已分类 provider 抛出该错误：BaaS 文件系统将引擎列表请求
的 HTTP 400 转为该错误；404（非 proxy routing）仍表示缺失并返回 `None`；
上游 5xx（状态码 >= 500）按上文"timeout、5xx 等暂时连接故障"分类为
`DeviceConnectionUnavailableError`，与 `read_file` 的同型分类一致。其余
HTTP 错误（401/403 客户端裁定、proxy routing 404）保留原异常。旧 provider
仍可能把未分类失败折叠为 `None`。
OpenAPI 资源列表将其映射为 HTTP 400 `path must refer to a directory`；通用
400 只有经额外探测确认路径为文件时才返回该错误，404 返回空列表。

该分类同样作用于 `list_dir` 的全部消费方：console 资源列表（`file_router`）
按同文件 read/download/preview 分支映射为 503；公开面 openapi 删除路径经
`ResourceFileService.lookup_path_is_dir` 调用父目录列举，列表 5xx 由
openapi 错误映射表按 `DeviceConnectionUnavailableError` 输出 502 "Device
connection temporarily unavailable"（业务 code 502000 不变），legacy preview
的 advisory 列表豁免 typed 失败；未走该分类的路径（旧 provider、Teclaw）
保持原裸异常形态。

Teclaw 的 `delete_file` 与 `delete_tree` 共用 `/api/v1/file/remove`。每轮最多
尝试 2 次；`httpx.RequestError` 与引擎自身的 5xx（其递归尝试失败，而非拒绝一个
幂等删除）在 1 秒后共用这唯一一次重试，引擎返回的其余 HTTP 状态判定不重放。
删除幂等性按"已缺失即成功"的契约记账：任意一次尝试（首次或重试）拿到引擎对
**本次请求路径**的证明性 404 即记成功并以 INFO 回报。判别式为：404 响应体
`detail` 必须是引擎 `FileNotFoundError` 文本且把本次要删的 `engine_path` 作为
**整段路径 token** 点名（两端落在引号/空白/串首串尾边界上；`/` 不作为后边界，
故对子路径 `engine_path + "/child"` 与超串 `engine_path + ".bak"` 一律不命中）。
通用路由缺失 `Not Found`、不可解析正文、点名他路径或仅以 `engine_path` 为
后缀的转换路径均为歧义，fail-closed 返回 `False`。其余失败同样返回 `False`。见
[文件系统测试](../../../../../../tests/community/plugins/prod/test_teclaw_device_filesystem.py)。

### `list_dir` 重试与 checked 列举

BaaS 文件系统对幂等读操作 `list_dir` / `read_file` 的 `httpx.TimeoutException`
做一次有界重试：最多 2 次尝试，每次超时 25 秒，失败后等待
`0.5 * U[0.5, 1.5)` 秒抖动退避（最坏约 51 秒，低于约 60 秒的网关切断）；注入的
错误映射只应用一次。`HTTPStatusError` 和非超时的传输错误不重试；重试耗尽后
原样抛出最后一次超时。上传、删除、`rmtree` 等变更操作仍只尝试一次。

`list_dir_checked` 与 `read_file_checked` 对齐：状态码裁定沿用 `list_dir`
分类，剩余失败经 `raise_if_unavailable` 判定；desktop 透明代理返回带
`NO_DEVICES_FOUND` 的 404 归类为 `DeviceOfflineError`。新增
`CheckedDirectoryListing` 协议和 `checked_list_dir` 辅助函数用于给支持该能力的
BaaS provider 提供分类列表；旧 provider 继续使用普通 `list_dir`。

`ResourceFileService.list_dir(..., checked=True)` 让公开面 OpenAPI 资源列表
（`adapters/http/openapi_v1/resources/router.py` 中的 `_list_dir_or_empty`）
走 checked 路径，`DeviceOfflineError` / `DeviceConnectionUnavailableError`
沿用既有响应包络 502 语义；console `file_router.list_files` 也走 checked，
并将两者映射为 HTTP 503。默认 `checked=False`，保留既有调用方行为。

## BaaS 连接查询的环境隔离与错误分级

`BaasDeviceService.get_device_connection` 经 `fetch_baas_ws_info`（`baas_connection_guard.py`）统一校验和归类。传入 binding 记录时，先归一化其 `env`（`prod`/`gray`→`prod`，`pre`/`prepub`→`pre`，`stable`/`dev`→`dev`，其余转小写）并与当前环境比较：不一致记录 WARNING 并抛 `DeviceNotFoundError`；`RELEASED` 状态抛 `InvalidDeviceStatusError`。BaaS `get_ws_info` 失败按类型分级：`BaasNoActiveDevicesError` 与 `BaasNoDevicesFoundError`（后者记 WARNING）转 `BaasDeviceUnavailableError`；`BaasBotNotFoundError`、`BaasTransientServiceError` 记 WARNING 后转 `BaasDeviceServiceError`；其他 `BaasServiceError` 记 ERROR 后转 `BaasDeviceServiceError`。`path` 仅在提供时原样透传（保留前导斜杠）。

两条内部连接路由（`GET /api/v1/devices/{binding_id}/connection` 和 `GET /api/v1/devices/bots/{bot_id}/connection`）在 `DeviceNotFoundError` 时返回 HTTP 404，body 仍为 `ApiResponse(success=false, error_code=40403, data=null)`；`InvalidDeviceStatusError`→40301、`ValueError`→40001、`NO_ACTIVE_DEVICES`→40303、其他 `DeviceServiceError`→50000，原有映射不变。

## 适配器 transport 边界的离线翻译

`DeviceAdapterTransport`（`plugin_api/device_adapter_transport.py`）是拨号到
engine adapter 的 HTTP 边界，按 profile 装配对应实现。`invoke` /
`invoke_multipart` 的契约是 provider-neutral 的：owning transport 负责把**确定性**
的"device/runtime 已不可用"判定翻译成 `DeviceOfflineError`，而不是把链路 5xx 当
`DeviceAdapterHTTPStatusError` 一路上抛落 ERROR。本仓的 community transport
（`CommunityDeviceAdapterTransport`）保持 runtime-agnostic，不内嵌任何部署的
网关专属错误码；corp / local-k8s / singlebox 等 transport 不在本仓，企业发行版
各自在 transport 边界落地同款 `DeviceOfflineError` 翻译即可。

下游 caller 对 `DeviceOfflineError`（`RuntimeError`，非 `DeviceAdapterHTTPStatusError`）
统一降级而非 ERROR：cron 读路径（`cron_runtime_targets` 的
`classify_cron_fetch_exception` / `_fetch_runtime_target_crons`）与多实例写路径
（`_forward_multi_instance_request`）降级 `device_unavailable` + WARNING；engine
运行时 relay（`core/engine_runtime/relay.py`）降级为 `EngineDeviceNotReadyError`，
与 resolve 阶段 `ConnInfoBuildError` 同口径；notify probe、skills mapping apply、
expert-chat session 创建按各自已有"暂不可用 / 可重试"语义降级。`device_unavailable`
已是 OpenAPI routines 与 `/api/cron` 允许的 `failed_target` reason，不引入新契约值，
两个接口面与前端标签保持一致。

注意覆盖边界：`invoke` / `invoke_multipart` 经各 transport 翻译；`stream` 是原始
流式透传（不 `raise_for_status`、不读 body），**不**在此翻译——非 2xx 以
`DeviceAdapterStreamResponse.status_code` 透出给 caller 自行解读。

## 2 个 Dispatcher

| Dispatcher                  | 入口                              | 出口                       |
| --------------------------- | --------------------------------- | -------------------------- |
| `DeviceFilesystemDispatcher`| `dispatch(ctx) -> DeviceFileSystem` | filesystem plugin 实例 |
| `DeviceSyncDispatcher`      | `dispatch(ctx) -> DeviceSyncPlugin`       | device-sync plugin 实例 |

dispatcher 是纯机械工厂 — 只看 `ctx.provider` 选实例，不做 provider
判断之外的任何业务逻辑。

## 使用模式

```python
# caller 注入 resolver + dispatcher（DI 已配齐）

ctx = resolver.resolve_for_bot(bot_id, user_id)
plugin = dispatcher.dispatch(ctx)
plugin.<method>(ctx.conn_info, ...)   # 例：plugin.list_files / plugin.sync_bot_config
```

caller 必须走 `resolver.resolve_for_bot + dispatcher.dispatch(ctx)`
显式两行模式，无 `for_bot` 兼容入口。

## 已知限制（本期边界）

- **`DeviceFilesystemDispatcher.for_bot` legacy callers** —
  `core/skill_center/services/skill_symlink_verify_service.py` 和
  `adapters/http/service_bot/router_build.py` 仍调用该兼容入口；新增代码必须
  使用 `resolver.resolve_for_bot + dispatcher.dispatch(ctx)`。
- **desktop `url` 字段语义历史债** — `conn_info["url"]` 在 desktop
  bot 链路上语义与其它 provider 不一致（历史延续），待独立 task 跟进。
- **`bind_id` ↔ `binding_id` alias** — `BaasConnInfoBuilder` 输出
  `bind_id`，v2 desktop/local 出 `binding_id`。resolver 在
  `_normalize_schema` 加 alias 让两端 caller 都生效；终态应让
  baas_builder 直接写 `binding_id`，但涉及多处 plugin 测试，留独立 task。
