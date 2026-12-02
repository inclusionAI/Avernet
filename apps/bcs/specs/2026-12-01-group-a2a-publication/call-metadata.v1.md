# BCS Group A2A 公开进展扩展 v1（一期合同，非部署声明）

URI：`https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/specs/2026-12-01-group-a2a-publication/call-metadata.v1.md`。在 Card 的 `capabilities.extensions` 中声明 `required:false`，`params.metadataSchema.$ref` 为[参数 Schema](call-metadata.v1.schema.json) 的 `$id`。扩展只拥有 **SendMessageRequest 请求级** `metadata.includeProgress`；不拥有 `caller`，也不在普通 A2A 对象上添加顶层字段。

- `POST /message:send` 和 `POST /message:stream`：省略时为 `false`（无需激活本扩展）。显式传 `true` **或 `false`** 均须在 `A2A-Extensions` 中激活本 URI；否则 400 / `INVALID_ARGUMENT`，BCS reason `CALL_METADATA_NOT_ACTIVATED`。已激活但类型不是 JSON boolean（含 null、数字、字符串）或键重复则拒绝，不做转换。与[必需的 caller 扩展](group-caller.v1.md)可在一次请求中分别激活；响应只确认本次实际激活的 URI。
- 首期即解析默认值、校验并将有效值交给执行接缝。后续有执行器时，在本轮首次受理固定该值，相同 messageId 不得借重试改变已接受的语义，下一轮可重新选择。true 允许生成并保存可公开的阶段消息，false 不生成该类消息；两者都不隐藏必要状态、错误或最终 Artifact。不能把内部群聊、原始工具输出作为公开进展。
- Get/List/Subscribe/Cancel 读取或控制原 Task，不能设置/覆盖该标志；拒绝把该保留字段混入这些操作。`historyLength` 只裁剪返回的历史，`returnImmediately` 只决定等待行为，SSE 保活不是进展事件。首期没有执行器，无论 true/false 均不伪造事件或 Task。

完整 wire 示例见 [caller 合同](group-caller.v1.md)；绑定以 [A2A 1.0.1](https://a2a-protocol.org/v1.0.1/specification/) 为准。扩展标识不要求运行时联网。
