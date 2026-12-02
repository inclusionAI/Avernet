# BCS 群 A2A 调用方扩展 v1（一期设计，未上线）

URI（下文记为 `U`）：`https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/specs/2026-12-01-group-a2a-publication/group-caller.v1.md`

仅适用于 [BCS 群 HTTP+JSON 调用](spec.md)。每次操作只自报一个 `caller`，形状为 `{"id":"order-service","name":"订单服务"}`；它可以指应用或 Bot，不需要注册，不是凭据，也不构成访问控制。没有 `callerTenant`。标准 `AgentInterface.tenant` 是目标路由标识，与扩展无关；一期群接口不声明它，客户端不传。不要把本扩展用于注册时的 [Agent 来源分类](../../../../docs/specs/a2a/extensions/source-agent/v2.md)。

## 声明与使用

- Gateway 与 Fuse 发布相同的 `capabilities.extensions` 声明：`uri=U`，`required=true`。Card 中不填写某次请求的 `caller`；`AgentExtension.params` 是静态说明，可用 `params.metadataSchema.$ref` 指向[参数 Schema](group-caller.v1.schema.json) 的 `$id`，不是调用参数。公开读卡无需协商、传 caller 或鉴权。
- 调用六类操作时，按 [A2A 1.0 扩展约定](https://a2a-protocol.org/v1.0.1/specification/#46-extensions) 在请求头 `A2A-Extensions` 的 URI 列表中包含 `U`。该头只表示本次使用哪些扩展，不携带调用方标识。
- 扩展的参数对象为 `{"caller":{"id":"order-service","name":"订单服务"}}`。`caller` 必须为对象，`id` 必填、`name` 可省略；出现的值须为含非空白字符的字符串。区分调用方仅使用原样的 `id`，不把展示名作为身份键。字符串版 caller 不再接受；不得用 token、Bot ID 查询、`tenant`、裸 `caller` 或群 ID 补齐。其他命名空间的 metadata 不属于本扩展。

| 操作 | 参数对象的唯一位置 |
| --- | --- |
| `POST /message:send`、`POST /message:stream`、`POST /tasks/{id}:cancel` | **请求级** `metadata[U]`。不是 `message.metadata`、顶层 `caller` 或 `metadata.caller`。 |
| `GET /tasks`、`GET /tasks/{id}`、`POST /tasks/{id}:subscribe` | 这些请求没有标准的请求级 metadata；本扩展的 HTTP 绑定使用单个 `BCS-Group-Caller-Params` 请求头，值为同一个 JSON 对象。不另造 GET body 或裸 query `caller`；头内非 ASCII 字符用 JSON 转义。 |

**示例：发送消息**（省略群基址，同时启用[可选进展扩展](call-metadata.v1.md)；只使用 caller 时去掉第二个 URI 并省略 `includeProgress`）：

```http
POST /message:send HTTP/1.1
Content-Type: application/a2a+json
A2A-Version: 1.0
A2A-Extensions: https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/specs/2026-12-01-group-a2a-publication/group-caller.v1.md, https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/specs/2026-12-01-group-a2a-publication/call-metadata.v1.md
```

```json
{
  "message": {"messageId":"order-42","role":"ROLE_USER","parts":[{"text":"检查订单"}]},
  "metadata": {
    "includeProgress": true,
    "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/specs/2026-12-01-group-a2a-publication/group-caller.v1.md": {"caller":{"id":"order-service"}}
  }
}
```

**示例：查询列表**（同一调用方，不传 tenant）：

```http
GET /tasks HTTP/1.1
Accept: application/a2a+json
A2A-Version: 1.0
A2A-Extensions: https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/specs/2026-12-01-group-a2a-publication/group-caller.v1.md
BCS-Group-Caller-Params: {"caller":{"id":"order-service"}}
```

客户端未声明支持 `U`（包括只发送旧版本 URI）时，操作返回 HTTP 400 / `FAILED_PRECONDITION`，标准 reason `EXTENSION_SUPPORT_REQUIRED`。已协商但值缺失、null、类型错误、空白、重复、错位或同时使用两种载体，返回 HTTP 400 `INVALID_ARGUMENT`，不选择某一份值继续。即使两个值相同也不例外：外层 Gateway 在折叠原始 header 列表前拒绝重复的单值 `BCS-Group-Caller-Params`，直连服务同样拒绝。`A2A-Extensions` 为 URI 列表，合法多值合并后透传。正确协商并传参后才进入群操作用例；一期缺执行器的 503 不代表调用身份不合法。此 URI 是拟发布的版本标识，运行时无需访问它。
