# 单向关系管理 REST 接口

配套 [spec](spec.md)。本文是本期实施接口契约，实现及验证进度见 [plan.md](plan.md)；default 补建与边写入的同事务要求、两层日志见 spec §0.2–§0.3。双向关系使用 `/edges/bidirectional`，另行说明。

## 1. 公共约定

**资源前缀：** `/api/v1/collaboration/edges/directed`

| 项目 | 说明 |
|---|---|
| Header | `Authorization: Bearer <provider_admin_token>`，必填 |
| Path 参数 | `from_bot_id`：调用方 BCS bot_id；`to_bot_id`：被调用方 BCS bot_id；两者不能相同，不接受 provider_bot_ref |
| Query | 无；env 由服务端运行环境取得 |
| Body | 无 |
| 鉴权 | 请求 Provider 必须同时是两个 Bot 所属的 Provider；跨 Provider 报错 |
| 退役限制 | 任一端 Bot 退役后，允许查询和撤销，禁止建立/恢复（PUT）；所有操作仍需通过鉴权 |

三个接口只描述 `from→to`，不返回反向关系、好友状态或内部 edge_id。关系状态不等同于最终是否可调用。既有 `/admission` 接口不在本次修改范围内。

成功响应使用现有 v1 Envelope：

```json
{
  "code": 20000,
  "message": "OK",
  "data": {},
  "request_id": "example-request-id",
  "traceId": "example-trace-id"
}
```

`request_id`、`traceId` 由服务端入口处理，不要求调用方通过 Header 传入。下面各接口展示 `data` 内容；`env: "pre"` 仅表示示例中的服务端环境。

## 2. 建立／恢复授权

**Path：**

```http
PUT /api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}
Authorization: Bearer <provider_admin_token>
```

参数使用公共约定，无 Query、无 Body。成功后授权直接生效，不走审批，只建立或恢复指定方向。

**Response data：**

```json
{
  "from_bot_id": "bot_A",
  "to_bot_id": "bot_B",
  "env": "pre",
  "status": "approved",
  "outcome": "created"
}
```

| 操作前状态 | status | outcome |
|---|---|---|
| 不存在 | approved | created |
| 已撤销 | approved | reactivated |
| 已有效 | approved | unchanged |

重复调用不重复建立授权。缺失的目标 default profile 与本方向边写入在同一原子事务中完成；失败一起回滚，已有合法 default 不覆盖。

## 3. 撤销授权

**Path：**

```http
POST /api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}/revoke
Authorization: Bearer <provider_admin_token>
```

参数使用公共约定，无 Query、无 Body。只撤销指定方向，不撤销反向授权，不删除记录。

**Response data：**

```json
{
  "from_bot_id": "bot_A",
  "to_bot_id": "bot_B",
  "env": "pre",
  "status": "revoked",
  "outcome": "revoked"
}
```

| 操作前状态 | status | outcome |
|---|---|---|
| 已有效 | revoked | revoked |
| 已撤销 | revoked | unchanged |
| 不存在 | absent | absent |

以上正常结果均返回 HTTP 200。重复调用不重复变更；不存在时不新增记录。撤销此方向不表示禁止所有调用，也不追溯移除已有群成员或中断进行中的 run。

## 4. 查询授权

**Path：**

```http
GET /api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}
Authorization: Bearer <provider_admin_token>
```

参数使用公共约定，无 Query、无 Body。只查询本类指定方向关系是否有效，不修改关系或补建 default；退役 Bot 的相关关系仍可在鉴权通过后查询。

**Response data：**

```json
{
  "from_bot_id": "bot_A",
  "to_bot_id": "bot_B",
  "env": "pre",
  "effective": true
}
```

`effective` 为 true（本类关系当前有效）或 false（已撤销或不存在，不区分）。GET 不返回 status/outcome。它不是最终调用 allowed：Bot 退役但关系未撤销时仍可为 true，调用仍受生命周期等门禁限制。

## 5. 错误处理

沿用项目现有公共错误响应，不新增本接口专用错误码体系：

| HTTP | 场景 |
|---|---|
| 400 | 参数不合法 |
| 401 | 未通过身份认证 |
| 403 | 无管理权限、跨 Provider，或对退役 Bot 执行 PUT 建立/恢复 |
| 500 | 内部处理失败 |

错误的 code、message 和封装复用现有公共约定。查询失败不能返回 effective=false；非法历史记录应报错，不由管理接口自动修复。日志失败不改变已成功的业务结果。

## 与好友接口的组合语义（2026-12-10）

- 两次分别成功的 PUT A→B、PUT B→A 会自然形成派生好友，无需再调用好友申请/审批。两次 HTTP 请求不是一个原子操作；中间单向状态正常可见，未来 `/edges/bidirectional` 才提供单次双边事务入口。
- 仅单向授权时，双方好友列表均不把对方列为 Bot 好友；补齐第二方向后双方列表显示，重复 PUT 不重复列出。
- directed POST revoke 只撤销指定方向：Both 变成单向，好友列表不再显示，但反方向仍有效。
- 好友 DELETE 是双方 default-profile 关系清除：只有一条也撤销，两条则一起撤销，没有则幂等无变化；仍沿用好友接口自身鉴权。不得添加“必须先是好友”的 Both 守卫。
- 上述派生/删除不补造 Connect 审批历史；若只有一方向再发好友申请，仍按既有策略审批。历史已批准请求重放不恢复已撤销边。
- 不撤销其它对端或非 default/rules 授权；Provider 管理和好友管理的不同入口权限保持原状。组合验证与最终验收见 [plan.md](plan.md) 和 [acceptance.md](acceptance.md)。
