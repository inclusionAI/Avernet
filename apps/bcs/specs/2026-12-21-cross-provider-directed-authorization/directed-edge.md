# `directed_edge`：跨 Provider 单向边授权

> Draft，2026-12-23。本文是 [Provider 授权申请与审批机制](spec.md) 的首个类型契约。公共申请 ID、生命周期、重试、回调和错误处理遵循主文；本页只规定单向边的业务规则及验收。现行 [Directed Edge v1](../../api-contracts/edges/directed/v1/README.md) 尚未开放跨 Provider 直接写入。

## 1. 申请内容与参与方

创建请求示例：

```http
POST /api/v1/collaboration/provider-permission-requests
Content-Type: application/json
Authorization: Bearer <provider_admin_token>
```

```json
{
  "client_request_id": "client-42",
  "permission_type": "directed_edge",
  "permission": {"from_bot_id": "A", "to_bot_id": "B"},
  "message": "申请允许 A 调用 B"
}
```

`permission` 只接受两个必填的 BCS Bot ID 字符串，不接受 Provider 归属、审批人、profile、rules、环境或反向授权标志。保留标识的精确值，按既有 Bot ID 约束校验。申请时不创建 profile 或边。

`A → B` 表示 A 对 B 当前 active default profile 的单向授权。设 A 属于 PA，B 属于 PB，PA ≠ PB。申请方的提交表示本方同意，另一方必须独立决策。

| 申请方向 | 使用自己凭据发起 | 必须提交审批决定 | 只写入 |
| --- | --- | --- | --- |
| A → B | PA | PB | A → B |
| A → B | PB | PA | A → B |

- `from_bot_id`、`to_bot_id` 固定关系方向。BCN 从认证身份和两端 Bot 可信归属推导申请方、审批方，拒绝第三方、同一 Bot、非 Bot 及跨环境组合。不能由请求指定审批方。环境由服务端确定，Bot 自然归属其环境，客户端不传 `env`。
- 两端归属以 `bcs_bots` 为准。缺失不能借 binding 补齐；校验关联记录一致性。保留 Provider 及协作范围的既有安全上界，不将成功授权解释为运行时必然放行。
- 两个不同的 Provider 及两端的归属由 BCN 校验并留存。双方均可查询历史及对方 `provider_bot_ref`；返回的 ref 是只读展示信息，不是客户端提交的授权依据，亦不能用来替换 Bot ID。
- `permission_key` 由有序二元组 `(from_bot_id, to_bot_id)` 无歧义编码得到。任一端发起 A → B 竞争同一名额，不以 requester 区分；B → A 使用另一名额。既有 `connect` 申请不是该名额，也不构成本申请的批准。

详情示例（仅展示候选 V1 `data`，时间示例采用 7 天备选方案）：

```json
{
  "permission_request_id": "req-42",
  "permission_type": "directed_edge",
  "requester_provider_id": "PA",
  "approver_provider_id": "PB",
  "role": "approver",
  "permission": {"from_bot_id": "A", "to_bot_id": "B"},
  "display": {"from_provider_bot_ref": "local-a", "to_provider_bot_ref": "local-b"},
  "status": "pending",
  "message": "申请允许 A 调用 B",
  "created_at": "2026-12-21T02:00:00Z",
  "expires_at": "2026-12-28T02:00:00Z"
}
```

## 2. 申请与关系分别管理

**同一有向关系最多一条有效 pending，不区分由哪一方发起。** PA 与 PB 同时申请 A → B，不得生成两条申请，也不得自动互批。B → A 另算。唯一性必须在存储事务内保证，不能靠单进程锁或先查后插。服务端仍须隔离不同环境的数据。

真正的新申请：当前 A → B 已有效则拒绝；缺失或 revoked 才允许申请。已认证且有权读取的创建重试优先按原幂等键返回原申请，不重新判断是否可以新建。仅有反向边不影响申请。

| 提交前的 A → B | 有效 pending 首次 approve | 任一端 revoke |
| --- | --- | --- |
| absent | approved，创建 | absent，无变化 |
| revoked | approved，恢复 | revoked，无变化 |
| approved | 建议申请完成为 approved，边不重复写入 | revoked，撤销 |

只操作 B 当前 active default 对应的规范边，既有合法 default 原样复用。正确归属、同环境的 `deleted` 历史不复活、不迁移。悬空、错误归属、跨环境引用、未知状态及非法形状须报错，不吞成缺失或自动修复。非 default/rules、反向边、现有群成员和进行中的 run 不由本操作撤销。

- **撤边不撤申请**：R1 pending → 其他入口建边 → 任一端 revoke（或删好友）→ R1 首次通过，仍应建立 A → B。要阻止这次批准，申请方应 cancel 或审批方应 reject。
- **批准不可重放建边**：R1 approved → revoke → 重复 approve(R1)，仅返回历史批准，边仍 revoked。通过本申请流程恢复时须有另一条有效 pending 的首次批准，不能重开 R1。
- **拒绝或取消不撤边**。审批历史不是实时 `effective`，关系查询也不能证明哪次申请曾成功。
- **与好友入口的边界（建议，主文 TBD-4）**：本申请是建立跨 Provider 关系的一条途径，而非所有入口的强制前置审批。拒绝只终止本次申请，不产生全局 deny；若现有好友流程通过自身校验，仍可建立同方向的边。若要求全入口强制审批，必须另行评审好友等所有写入口的权限上界，不能仅靠本申请状态机承诺。
- **revoke 无条件作用于执行时的当前关系**，不绑定某一申请或边版本。旧 revoke 重放可撤销期间重新建立的授权，这是接受的语义，不代表 SDK 应自动重试写请求。
- 任一相关且有权的 Provider 都可查当前方向并独立撤销；无需重新审批。退役 Bot 不得新申请或批准，相关 pending 失效；已存在关系仍可鉴权查询、撤销。
- 两个方向各自独立。一次批准不产生反向申请、反向边或好友工单；若 B → A 本来就有效，两条边会按现有规则派生好友。好友删除可撤销仅存的一条 default 边，不按其建立来源分账。

**关系 API 与申请 API 分离。** 以下路径相对 `/api/v1/collaboration`。不为公共申请资源新增 `/revoke`；不能用取消申请替代关系撤销。

| 请求 | 调用方 / 约束 |
| --- | --- |
| `GET /edges/directed/{from_bot_id}/{to_bot_id}` | 建议扩展现有鉴权到任一相关 Provider，仅返回该方向当前关系 |
| `POST /edges/directed/{from_bot_id}/{to_bot_id}/revoke` | 建议扩展现有鉴权到任一相关 Provider，保持无 body、无来源区分 |
| `PUT /edges/directed/{from_bot_id}/{to_bot_id}` | 保持同 Provider 直接管理，跨 Provider 不得通过 PUT 绕过审批 |

放宽 GET/revoke 的既有同 Provider 限制属于鉴权契约变更，需同步更新 [HTTP 契约](../../api-contracts/v1/internal/directed-edges.yaml)、SDK 和拒绝路径测试。对端禁用时的权限见主文 §2.2，尚未定案。

## 3. 写入、存储与生命周期

申请明细应支持按两端 Bot 分别检索关联待办，保存方向与可信归属快照。批准时复用 `permission_profiles` 和 `edge_grants`，不另设边表。若保存 `edge_id`，仅作本类型的内部关联；禁止在外部申请、关系响应或回调中暴露该 ID。

[现有 directed 写事务](../../crates/services/bcs-edge-permission-store/src/directed/transaction.rs) 的稳定锁序、目标 default 补建和单向写入步骤可复用；须分别验证两端 Provider，不能删除一期同 Provider 守卫，也不能在申请事务外调用已独立提交的 PUT。

1. 创建时在事务内重新检查角色、有效边、幂等键和同方向占位，必要时收敛失效/到期记录；仅创建获胜者产生新申请通知。不得用可空、未持锁的查询结果作为唯一并发保护。
2. approve 可先读取定位信息，但必须在同一事务内重读并守卫端点、归属、凭据/Provider 资格、申请角色、方向、生命周期、pending 和期限。与既有写路径统一锁序：涉及 binding 时先按稳定顺序锁全部 binding，再按稳定顺序锁 Bot；申请、profile、边等后续锁的全局顺序须与 Connect、revoke、退役等路径共同验证。
3. 只有赢得 pending 条件更新的事务可确保 B 当前 active default 存在、创建/恢复 A → B，并按需回填实际 `edge_id`。申请决定、必要的 default 补建、边变更和内部关联同提交或同回滚。不得为外部响应补查内部 ID。reject/cancel/失效/过期只竞争申请，不建边。
4. 条件未命中时严格重读已提交状态，区分幂等、冲突、失效和存储错误，不继续写边。approve 与 reject/cancel 只允许一个终态获胜。与 revoke/好友删除交错时，先批准后撤销则边撤销；先撤销后首次批准则边有效。退役先获胜则不能再批准。
5. 只自动重试已确认回滚且可恢复的冲突，重试有上限。提交结果未知时不谎报成功或回滚：创建按原幂等键找回，决定按 `permission_request_id` 对账；当前边 GET 仅证明现状。日志区分请求、实际提交、幂等无变化和投递，继承真实 trace，不记录凭据或完整进度。

业务前提是 Bot 不转移 Provider、不重新激活。实现前仍须核对[现有重新激活路径](../../crates/services/bcs-bot-store/src/bot_provider_reactivation.rs)：不得仅在审批时读取当前 `is_deleted` 便假定从未退役。退役后原 pending 必须不可审批；若目标部署允许复用同一 Bot ID，应在退役写入边界保证旧申请永久失效或提供等价保护。若发现归属不符，拒绝原决定，不自动改派。技术设计需给出大量关联 pending 时的锁范围和耗时上限；如分批收敛历史状态，退役提交起就必须阻断旧申请，不能等批处理完成。

## 4. 专项验收（待执行）

| 验收场景 | 必须观察到的结果 |
| --- | --- |
| PA、PB 分别发起 A → B；无任何回调服务 | 对端可拉取并处理；方向不倒置；审批只建 A → B；第三方和自批都被拒绝 |
| 同键重试、异内容重用、双方并发申请、反向同时申请 | 同键找回原 ID；冲突不改记录；同方向仅一条有效 pending；反方向独立 |
| 创建响应丢失，期间边已生效或再次撤销，原键重试 | 有权调用方找回原申请；不误报新申请冲突、不重发首次通知、不恢复授权 |
| 申请时目标边已有效 / 缺失 / 已撤销 | 有效拒绝；后两者可申请；pending 时不补 default |
| 首次批准、重放批准、先撤后批、先批后撤、旧 revoke 重放 | 逐一匹配本页 §2；不能通过终态重放重建；撤销后双方仍可读历史 |
| approve 与 reject/cancel/退役/好友删除并发；中途写边失败、提交响应丢失 | 可解释的串行结果、单个获胜者、无孤立 default、无半提交；未知结果可对账 |
| 禁用 Provider、跨环境、已退役、非法引用、历史 deleted、反向边已存在 | 按角色拒绝或失效；不误改历史或反向；验证与[现有好友组合测试](../../crates/bootstrap/bcs/tests/directed_friend_interop.rs)相同的派生语义 |
| Bot 退役后仍有旧待办、并发 approve 或同 ID 再次出现 | 退役先提交则旧申请永久不可批；验证大批量待办时的锁范围和收敛行为 |
| pending 期间其他合法入口已建立同向边，首次审批 | 按最终确认规则验证；建议只完成申请，不重写已有边或修改反向边 |
| 同 Provider 直接 PUT、跨 Provider 直接 PUT、跨 Provider 申请批准 | 保持一期同 Provider 行为；跨 Provider 直接 PUT 拒绝；申请批准由独立事务入口执行 |

上线前需在 SQLite 和真实 MySQL 完整迁移链上与好友、其他 directed writer 和退役交错执行；验证顺序、锁等待、回滚、错误和实际写入。公共协议与回调验收见[主文 §8](spec.md)。
