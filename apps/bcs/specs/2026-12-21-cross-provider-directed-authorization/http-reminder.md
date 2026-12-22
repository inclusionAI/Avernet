# 跨 Provider 授权的 HTTP 提醒

> 状态：Draft，2026-12-22。依赖[核心申请 spec](spec.md)，在其纯 Pull 闭环完成后交付。本文是设计建议，待评审确认；未交付任何实现。

## 1. 定位

提醒只表达一件事：「你的变更流有新内容，来拉」。它缩短等待时间，不承担可靠性：

- 不是决策入口，响应内容不影响申请或边。
- 可以丢失、重复、乱序。Provider 仍须定期拉取[变更流](spec.md#6-变更流)，建议间隔不超过 5 分钟。
- 未启用、投递失败或停用，都不影响创建、批准、取消和撤销。

初稿让通知携带事件内容，并用 `handling × processing` 回执表达接收状态。但接收方无论如何都要回查 BCN，回执对 BCN 也只有「成功、重试、停止」三种作用，却带来初始进度与后续更新的竞争、非法回执和补投权限等问题。本稿取消回执协议，进度只走核心 spec 的 `PATCH .../progress`。

## 2. 启用

在核心 spec 的声明中增加一项，默认关闭：

```json
{
  "directed_authorization": {
    "accept_requests": true,
    "reminder": {"enabled": true}
  }
}
```

- 目标为 Provider 已登记的 `admin_callback_url`。仅有地址不等于启用；启用时必须同时具备合法地址和 `downlink_bcs_to_provider` 凭据，否则拒绝保存。
- 不复用 Bot 的 `webhook_url`，也不受 Provider 运行时协议版本影响。
- 只提交申请、不接受申请的 Provider 也可以启用，用来接收审批结果。

## 3. 请求

```http
POST <admin_callback_url>
Authorization: Bearer <该接收方的 downlink_bcs_to_provider>
Content-Type: application/json; charset=utf-8
X-BCN-Provider-Id: PB
X-BCN-Message-Id: <每次请求新生成>
X-BCN-Timestamp: <发送时的毫秒时间戳>

{"type": "directed_authorization.changes_available", "version": "1.0", "provider_id": "PB"}
```

- 正文不含 Bot、申请或状态。伪造或重放的提醒最多引发一次多余的拉取，也不会因乱序产生错误判断。
- 不发送 `X-BCN-Protocol-Version`。该头在[现有下行协议](../../docs/provider-downlink-protocol.md)中表示运行时协议 1.0 / 2.0，同一网关会混淆；管理消息的版本放在正文。
- 接收方校验凭据和 `provider_id`，返回任意 2xx，然后异步拉取。不必等拉取完成再响应。

## 4. 投递

1. 业务事务提交后由 application 层触发，不在事务内，不延迟接口响应。提醒发给变更涉及的双方中已启用且不是本次操作者的一方；系统动作则双方都提醒。
2. 同一接收方尚未发出的提醒合并为一次。并发数和队列长度有上限，满了就丢弃并计数。
3. 发送前直读接收方的状态、开关、地址和凭据，不使用 30 秒缓存；已停用则不发送。
4. 结果处理：

| 结果 | 处理 |
| --- | --- |
| 2xx | 完成，忽略响应体 |
| 超时、连接失败、408、425、429、5xx | 退避加抖动，连首次最多 3 次；429、503 遵守 `Retry-After`，但单次等待超过 1 分钟就放弃 |
| 其他状态，包括重定向和 410 | 停止本次提醒，记录脱敏原因，不修改 Provider 配置 |

重试只在进程内存中进行，重启即丢失，不建投递表、死信或补投接口。遗漏由下一次提醒或定期拉取补上。连续失败按 Provider 计数并告警。

传输安全复用 [bcs-webhook-client](../../crates/external-clients/bcs-webhook-client/CONTEXT.md)：HTTPS、逐次校验地址与 DNS、禁止重定向、限制时间和响应大小。它目前只能传地址、正文和超时，需要增加受控的请求头，且凭据不得进入日志或 `Debug` 输出。不修改现有 Eventing 的投递行为。

## 5. 其他传输

BCN 定义与传输无关的出站 port，输入只有接收方 Provider ID，输出为「成功、可重试、停止」。组合根选择实现，application 和 core 不感知传输。每次提醒只走一个通道，不自动切换。

SOFA RPC 由企业侧 spec 定义并实现该 port，公开仓不包含：

- 公开仓目前没有 RPC client，`InvocationTarget` 也没有定义，把它写成公开要求无法复现或验证。初稿 `8aae99d3` 中的动态寻址设计可作为企业侧 spec 的底稿：预先约定接口，不为每个 Provider 预注册引用，每次按接收方当前配置构造目标，不改写共享 client 的默认目标，也不沿用上次目标。
- 若需要跨语言契约，在本仓 [`api-contracts/edges/directed`](../../api-contracts/edges/directed/v1/README.md) 定义 proto，`bcnlib` 镜像发布，与一期保持同一方向。提醒没有业务内容，一个方法即可。

## 6. 验收

| 场景 | 必须观察到的结果 |
| --- | --- |
| 提醒全部丢失、进程在发送前退出 | 仅靠定期拉取完成申请，没有数据缺口 |
| 对端超时、断网、限流、返回 410 或重定向 | 业务接口不受影响；按 §4 处理；配置不变 |
| 短时间内大量变更 | 合并发送，队列有界，丢弃有计数 |
| 停用开关、禁用 Provider、更换地址后立即产生变更 | 任一实例都不向旧目标或已停用目标发送 |
| 两个 Provider 并发接收 | 地址和凭据不串用 |
| 响应体为 `{"decision":"approved"}` | 申请和边没有任何变化 |
| 检查日志与错误输出 | 没有凭据和完整地址 |
