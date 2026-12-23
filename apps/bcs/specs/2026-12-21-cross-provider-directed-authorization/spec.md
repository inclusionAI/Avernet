# BCN 跨 Provider 单向边授权申请

> 状态：Draft，2026-12-23 修订。归属：[BCS](../../README.md) 的授权关系管理域。源码核对基线：`6fb4992681fcf5df6047f6aa88c56c022bc86840`。
> 本文定义待开发能力，不改变现行 [Directed Edge v1 契约](../../api-contracts/edges/directed/v1/README.md)。标为「建议」的协议和实现不是已发布 API；§9 的待定项不得当作默认批准。

## 1. 问题和范围

一期只有同一 Provider 管理的两个 Bot 能通过 directed 接口直接建立单向授权。跨 Provider 时，任何一方都不应单独建立关系，也不应取得对方的管理凭据。

**已确认：** 由 BCN 保存申请、确定审批方、执行状态转换、写入和撤销关系。各 Provider 只与 BCN 交互，在本平台校验申请人和审批人的权限、维护本地工单并提交决定。不要求双方交换短期同意凭证，不需要平台间直连。Pull 必须能独立完成全流程；HTTP Webhook 和 SOFA RPC 是可选的管理通知通道，均不是决策入口。

**架构首选 B（§7.1）**：跨 Provider 申请使用独立的业务服务和申请存储，授权事实仍由现有 `permission_profiles` 和 `edge_grants` 承载。先实现纯 Pull，再按需装配通知。独立申请不等于另建一套授权关系，也不要求先重构好友申请。

本期不新增双向授权接口，不改 A2A、Group、Session、DM 或 `/admission` 运行时门禁，不建设通用审批引擎，不引入新的授权来源或永久拒绝策略。申请记录和投递记录不等于全量持久化操作审计。

## 2. 角色与权限

### 2.1 基本规则（已确认）

`A → B` 表示 A 对 B 当前 active default profile 的单向授权。设 A 属于 PA，B 属于 PB，PA ≠ PB。申请方的提交表示本方同意，另一方必须独立决策。

| 申请方向 | 使用自己凭据发起 | 必须提交审批决定 | 只写入 |
| --- | --- | --- | --- |
| A → B | PA | PB | A → B |
| A → B | PB | PA | A → B |

- `from_bot_id`、`to_bot_id` 固定关系方向。BCN 从认证身份和两端 Bot 可信归属推导申请方、审批方，拒绝第三方、同一 Bot、非 Bot 及跨环境组合。不能由请求指定审批方。环境由服务端确定，Bot 自然归属其环境，客户端不传 `env`。
- 两端归属以 `bcs_bots` 为准。缺失不能借 binding 补齐；校验关联记录一致性。保留 Provider 及协作范围的既有安全上界，不将成功授权解释为运行时必然放行。
- Provider → BCN 一律使用调用方自己的 `provider_admin_token`。每次校验凭据和 Provider 状态，包括重试、历史查询和分页。禁用的 Provider 不能查询或操作；无关方不能凭猜到 ID 获取存在性、进度或对端信息。
- 申请方可取消，审批方可批准、拒绝及更新进度。双方可读本申请和对方 `provider_bot_ref`；申请方可见审批方提交的进度 metadata。撤销关系后双方仍可查历史，不暴露对方凭据、回调目标或内部 `edge_id`。
- 任一相关且有权的 Provider 都可查当前方向并独立撤销；无需重新审批。退役 Bot 不得新申请或批准，相关 pending 失效；已存在关系仍可鉴权查询、撤销。
- 两个方向各自独立。一次批准不产生反向申请、反向边或好友工单；若 B → A 本来就有效，两条边会按现有规则派生好友。好友删除可撤销仅存的一条 default 边，不按其建立来源分账。

### 2.2 对端禁用时的权限建议（TBD-4）

调用方被禁用时一律拒绝，包含历史读取和幂等重试。下表只讨论**调用方仍启用、对端被禁用**，且调用方仍满足原有角色和归属校验的情况，尚未定案。

| 动作 | 建议 | 原因 |
| --- | --- | --- |
| 新申请、首次批准 | 拒绝 | 不新增或恢复授权 |
| 查看本方参与的历史、查询当前关系 | 允许 | 便于核查和收回既有授权，不扩大可见范围 |
| 申请方取消、审批方拒绝 | 允许 | 允许关闭未决事项，不代对方做决定 |
| 撤销当前关系 | 允许 | 不因对方停用而锁死本方撤销能力 |

对端禁用是否直接终止 pending、恢复启用后能否继续原申请仍待定。不能把暂停向禁用方投递等同于拒绝或取消。

## 3. 交互与 Provider 最小能力

```mermaid
sequenceDiagram
    participant R as 申请方 Provider
    participant N as BCN
    participant D as 审批方 Provider
    R->>N: 创建 A → B 申请（本方管理凭据）
    N->>N: 验证、去重、提交 pending
    N-->>R: permission_request_id + pending
    opt 配置管理回调
        N->>D: requested（HTTP Webhook 或 SOFA RPC）
        D->>D: 校验并可靠接收事件
        D-->>N: 可恢复的接收回执，可附进度，不是决策
    end
    D->>N: 拉取 received 或凭 ID 查询详情
    N-->>D: 权威状态、授权方向及必要展示信息
    D->>D: 本地自动判断或异步审批
    D->>N: 主动 approve 或 reject（本方管理凭据）
    N->>N: 竞争 pending，批准时同事务确保 A → B 有效
    N-->>D: 已提交的申请结果
    opt 配置管理回调
        N->>R: approved 或 rejected
        R-->>N: 接收回执
    end
    R->>N: 查询申请历史，按需另查当前关系
```

1. Provider 必须保存 `permission_request_id` 与本地流程的映射；创建响应丢失时按创建幂等键找回原申请。收件箱/发件箱按审批方/申请方划分，不能按 `to`/`from` 划分。
2. 无回调时，审批方拉取待办，申请方拉取结果。双方定期按 ID 对账本地未结束任务；从 pending 列表消失不代表通过。查询失败不视为无记录。
3. 有回调时，Provider 先验证通知，按 §6.3 可靠接收；启动本地审批前须向 BCN 查询权威状态。Pull、回调和补投必须关联同一个本地流程。可立即主动调用决策接口，也可等待本地流程结束。即使决策先于回执到达，回执也不能改写决定。
4. 申请方取消由 BCN 先提交，再可选通知审批方关闭本地工单；对端不可用不阻塞取消。迟到的批准不得绕过终态。无回调时通过对账关闭本地工单。

## 4. 申请与关系的两个状态机

### 4.1 申请（枚举拼写为建议；尚未定案的分支见 §9）

每次新申请由 BCN 生成唯一、稳定、不含敏感信息的 `permission_request_id`。所有后续操作和通知使用此 ID；它不是单次 HTTP `request_id`、`traceId` 或投递 ID。

| 当前状态 | 动作及主体 | 结果 | 对授权边的影响 |
| --- | --- | --- | --- |
| 无 | 任一端创建，当前方向 absent 或 revoked，且无有效 pending | `pending` | 不补 profile，不建边 |
| `pending` | 审批方首次 approve，前提仍成立 | `approved` | 同事务创建、恢复或确认已有 A → B |
| `pending` | 审批方 reject | `rejected` | 无 |
| `pending` | 申请方 cancel | `cancelled` | 无 |
| `pending` | 任一端 Bot 退役 | `invalidated` | 申请失效，不以此操作既有边 |
| `pending` | 达到期限，仅限选用有限期方案 | `expired` | 无 |
| 任一终态 | 同一合法决定重试 | 返回原决定，不覆盖决定人、理由和时间 | 不再写边 |
| 任一终态 | 不相容的决定 | 明确冲突，返回可见的当前状态 | 无 |

**同一有向关系最多一条有效 pending，不区分由哪一方发起。** PA 与 PB 同时申请 A → B，不得生成两条申请，也不得自动互批。B → A 另算。唯一性必须在存储事务内保证，不能靠单进程锁或先查后插。服务端仍须隔离不同环境的数据。

建议创建时要求 `client_request_id`，按认证申请方和服务端环境隔离。先校验当前身份和读取权限，再处理幂等键，最后才对新申请检查边和占位。同键同内容返回原 ID 与当前申请状态，即使首次创建响应丢失后边已生效或再次撤销，也不能重建申请或被“当前边有效”拦截；同键不同内容冲突。对于真正的新申请，当前方向有效则直接拒绝；否则已有有效 pending 时建议返回冲突和有权查看的原 ID。历史终态不占用申请名额；重新申请使用新键和新 ID。不得让去重记录过早清理导致迟到的创建重试变成新申请。

### 4.2 边与其他授权入口

| 提交前的 A → B | 有效 pending 首次 approve | 任一端 revoke |
| --- | --- | --- |
| absent | approved，创建 | absent，无变化 |
| revoked | approved，恢复 | revoked，无变化 |
| approved | 建议申请完成为 approved，边不重复写入 | revoked，撤销 |

只操作 B 当前 active default 对应的规范边，既有合法 default 原样复用。正确归属、同环境的 `deleted` 历史不复活、不迁移。悬空、错误归属、跨环境引用、未知状态及非法形状须报错，不吞成缺失或自动修复。非 default/rules、反向边、现有群成员和进行中的 run 不由本操作撤销。

- **撤边不撤申请**：R1 pending → 其他入口建边 → 任一端 revoke（或删好友）→ R1 首次通过，仍应建立 A → B。要阻止这次批准，申请方应 cancel 或审批方应 reject。
- **批准不可重放建边**：R1 approved → revoke → 重复 approve(R1)，仅返回历史批准，边仍 revoked。通过本申请流程恢复时须有另一条有效 pending 的首次批准，不能重开 R1。
- **拒绝或取消不撤边**。审批历史不是实时 `effective`，关系查询也不能证明哪次申请曾成功。
- **与好友入口的边界（建议，TBD-4）**：本申请是建立跨 Provider 关系的一条途径，而非所有入口的强制前置审批。拒绝只终止本次申请，不产生全局 deny；若现有好友流程通过自身校验，仍可建立同方向的边。若要求全入口强制审批，必须另行评审好友等所有写入口的权限上界，不能仅靠本申请状态机承诺。
- **revoke 无条件作用于执行时的当前关系**，不绑定某一申请或边版本。旧 revoke 重放可撤销期间重新建立的授权，这是接受的语义，不代表 SDK 应自动重试写请求。

### 4.3 有效期（TBD-2）

| 备选 | 生效规则 | 不依赖定时任务的处理 |
| --- | --- | --- |
| 7 天（建议） | 以数据库创建时间加连续 168 小时确定 `expires_at`；仅 pending 在数据库时间 `now >= expires_at` 时过期；查询、回调、进度和重试均不续期 | 详情和列表一致投影 expired，待办排除；决定时事务内拒绝过期请求；新申请事务内释放过期占位后再创建 |
| 永不过期 | 未作决定且未失效就持续 pending，不设到期时间 | 无过期任务；必须接受遗失工单长期占用同方向名额，并明确取消、拒绝及运维对账路径 |

如选择 7 天，**定时任务不是正确性前提**。若唯一约束只识别物理 `pending`，仅在 SELECT 中过滤时间并不够：必须在同一序列化边界内先条件关闭旧行或释放唯一占位，再建立新行。无扫描任务也要通过到期边界、并发创建及迟到审批测试。建议首版由 Pull 感知过期，不承诺实时通知。若要求无访问时也发出过期事件，需另设可靠的时间触发机制。退役失效同样不能依赖通知成功。

## 5. BCN 管理接口（候选契约，路径和 DTO 待定）

以下相对 `/api/v1/collaboration`。建议使用独立申请资源，避免与现有两个动态 Bot 路径段冲突。外层沿用 V1 响应和错误封装；正式发布前更新 [HTTP 契约](../../api-contracts/v1/internal/directed-edges.yaml)、SDK 及兼容测试。

| 请求 | 调用方 / 约束 |
| --- | --- |
| `POST /directed-edge-requests` | 任一端；传 `client_request_id`、`from_bot_id`、`to_bot_id`、可选 `message`；返回 `permission_request_id` 和状态 |
| `GET /directed-edge-requests` | `direction=sent\|received`，可按状态、方向端点过滤；申请方可按创建幂等键找回；有界 `limit` 和稳定 `cursor` |
| `GET /directed-edge-requests/{permission_request_id}` | 双方详情、历史和可见进度；建议返回双方 Bot ID/ref、调用方角色、状态、创建/决定时间及适用的期限 |
| `POST /directed-edge-requests/{permission_request_id}/approve` | 仅审批方，方向和对端从已保存申请读取，禁止请求改写 |
| `POST /directed-edge-requests/{permission_request_id}/reject` | 仅审批方，可附理由 |
| `POST /directed-edge-requests/{permission_request_id}/cancel` | 仅申请方，取消未决申请，非撤销关系 |
| `PATCH /directed-edge-requests/{permission_request_id}/progress` | 建议仅审批方可更新 pending 进度，纯 Pull 也能提供；不改变决定或期限 |
| `GET /edges/directed/{from_bot_id}/{to_bot_id}` | 建议扩展现有鉴权到任一相关 Provider，仅返回该方向当前关系 |
| `POST /edges/directed/{from_bot_id}/{to_bot_id}/revoke` | 建议扩展现有鉴权到任一相关 Provider，保持无 body、无来源区分 |

一期直接 `PUT` 仍只支持同 Provider，不允许因放宽 GET/revoke 而旁路跨 Provider 审批。建议未认证/无效凭据返回 401，不可见资源统一拒绝且不可枚举，状态或幂等冲突用 409。DB/解码失败及未知提交结果绝不能返回成功或伪装成不存在。

## 6. 可选管理回调：HTTP Webhook / SOFA RPC

### 6.1 启用和传输边界

**已确认：** 不扩展 Provider 表列，不以部署白名单作为业务开关。BCN → Provider 使用该接收方的 `downlink_bcs_to_provider` 凭据；Provider → BCN 的主动决策仍使用自己的 `provider_admin_token`。两类凭据不可互换。没有配置回调或投递失败时，Pull 仍可用。

**建议：** 复用现有 `bcs_providers.config` JSON，增加显式的管理事件能力声明，示意如下（不是已支持的注册参数）：

```json
{
  "directed_authorization": {
    "callback": {"enabled": true, "transport": "http", "protocol_version": "1.0"}
  }
}
```

`transport` 是由当前宿主装配的可扩展标识，`http` 为公共标准实现，企业通道由宿主注册，不在公共 Core 中硬编码 `sofa_rpc` 分支。没有显式声明时默认关闭；历史 `admin_callback_url` 非空不视为同意接收新事件。启用、更新和清除均须鉴权，按选定实现校验目标、协议与凭据，保留其它配置。未装配的通道不能启用；读取到不支持的历史配置时停止该通道并报告，不丢弃配置、不影响 Pull、不自动改投 HTTP。

#### 仓库边界和装配

| 归属 | 负责 | 不负责 |
| --- | --- | --- |
| Avernet 公共 BCS | 申请与关系事务、Pull、管理事件/回执、投递调度和重试、传输无关的出站 Port、标准 HTTP 实现 | 不依赖 OCB、SOFA SDK、企业注册中心、私有路由配置或 Java 制品；公共 bootstrap 与 CI 亦如此 |
| OCB 企业宿主 | 实现并注入 SOFA RPC 适配器；管理共享 Client、寻址、服务发现、认证上下文和异常映射 | 不复制申请状态机、业务重试或授权写入 |
| Java `bcnlib` | 定义统一回调接口、事件及回执 DTO，发布 facade JAR 供 Provider 实现 | 不重新定义授权决定或申请生命周期 |

建议以 `ProviderAdminCallbackPort` 表达**一次投递**：输入为接收方、已验证的目标描述、事件、消息标识、超时预算和受保护的下行认证上下文；输出为结构化回执或统一失败分类。调度器决定是否重试，适配器只执行本次调用。凭据在投递时取得，不进入持久化事件、回执或日志。每次只选一个通道。

优先评估沿用 [BcsServerExtensions](../../crates/bootstrap/bcs/src/server/state.rs) 的组合根注入模式；具体扩展字段尚未实现。独立 Worker 若承担投递，也必须装配相同契约。现有 [EventDeliveryPort](../../crates/service-api/bcs-service-api/src/port/event_delivery.rs) 面向 URL、报文字节和投递分类，不直接承载结构化审批回执；可复用传输安全能力，不为宿主协议扩大既有订阅接口的职责。

#### HTTP Webhook（Avernet）

向已登记的 `admin_callback_url` 发起 HTTPS POST，使用 `Authorization: Bearer <downlink token>` 和 §6.2 的 Header。注册及每次投递校验目标、DNS 与出站策略，禁重定向，限制连接/响应时间和报文大小。不得改用 Bot 的 `webhook_url`，也不以运行时协议版本或其他 caller capability 代替管理事件声明。

#### SOFA RPC（OCB 宿主扩展）：预定义接口，逐次动态寻址

Provider 数量动态变化，预先确定的是 `bcnlib` facade 接口，不是各 Provider 的消费端 ref。以下为跨仓约束，具体绑定和验收由 OCB 与 `bcnlib` 承担，不是 Avernet 公共构建或纯 Pull 的前置条件。

1. OCB 复用统一 RPC Client；不逐个预注册 ref，不为每个 Provider 构建 Client。只保存受控的路由描述，不持久化完整 `InvocationTarget`。每次投递（含重试）按事件接收方读取当前有效配置，结合服务端环境和受信 facade 接口、方法动态构造 `InvocationTarget`。新增 Provider 不需重发 JAR。
2. RPC 路由描述由宿主校验，不塞进 HTTP URL 字段，不允许申请正文或进度 metadata 指定任意服务和方法。每次调用独立绑定目标、下行凭据和关联信息，不修改共享默认值；目标失效不得沿用缓存目标或转投其他 Provider。
3. OCB 负责受信服务发现、通道保护和隔离，将下行凭据放入受保护的 RPC 认证上下文，按 §6.2–6.4 映射事件、回执和异常。限制单次超时和报文大小，避免 RPC 框架重试叠加调度器重试。目标订阅缓存的容量、旧目标回收及路由变更由 OCB 专项验证。

### 6.2 事件及请求字段（建议 v1）

| 标准 HTTP Header（宿主映射等价语义） | 约束 |
| --- | --- |
| `X-BCN-Protocol-Version` | 管理事件协议 `1.0`，与正文一致 |
| `X-BCN-Provider-Id` | 接收 Provider，必须与目标及凭据匹配 |
| `X-BCN-Event-Id` | 逻辑事件 ID，同一接收方重试不变，与正文一致 |
| `X-BCN-Message-Id` | 每次投递唯一；重复报文不能触发新工单 |
| `X-BCN-Timestamp` | 发送时 UTC epoch 毫秒，每次重试重新生成；接收方限制时钟偏差及重放窗口 |

下表事件名均加前缀 `directed_authorization.`。只发送已经提交的事实。终态事件不描述之后是否撤边。

| 后缀 | 申请状态 | 接收方 |
| --- | --- | --- |
| `requested` | `pending` | 审批方 |
| `cancelled` | `cancelled` | 审批方 |
| `approved` | `approved` | 申请方 |
| `rejected` | `rejected` | 申请方 |
| `invalidated` | `invalidated` | 双方，是否首发待定 |
| `expired` | `expired` | 仅有限期方案，通知范围及触发方式待定 |

请求示例（RPC 映射相同逻辑字段）：

```json
{
  "protocol_version": "1.0",
  "event_id": "evt-17",
  "event_type": "directed_authorization.requested",
  "permission_request_id": "req-42",
  "occurred_at": "2026-12-21T02:00:00Z",
  "data": {"from_bot_id": "A", "to_bot_id": "B", "status": "pending"}
}
```

示例外层字段必填；`occurred_at` 为 UTC 事件发生时间，重试不变。`data` 只提供必要提示，类型与状态必须匹配。接收端按接收方和 `event_id` 去重，按 `permission_request_id` 关联本地工单。遇到乱序、重复、超窗或状态冲突时，不凭通知做决定，回查 BCN。时间戳和 ID 不能代替身份认证。

### 6.3 回执及进度（建议 v1）

```json
{
  "protocol_version": "1.0",
  "event_id": "evt-17",
  "permission_request_id": "req-42",
  "handling": "accepted",
  "processing": "queued",
  "metadata": {"process_id": "work-8", "display_text": "等待审批"}
}
```

除 `metadata` 外全部必填，版本与两个 ID 必须与本次投递一致。外层只接受已定义字段和下列组合；`decision`、`approved` 等不是回执字段。缺字段、非法组合、ID 不匹配或超限报文属于协议错误，绝不写边或修改申请决定。

| `handling` | `processing` 允许值 | 意义及处理 |
| --- | --- | --- |
| `accepted` | `queued` / `in_progress` / `completed` | 已可靠接收；分别表示排队、处理中或通知处理完成，无需再次投递 |
| `duplicate` | `completed` | 此前已可靠接收或完成该事件，本次去重处理完成，停止重试，不重复创建工单 |
| `ignored` | `completed` | 无本地动作，例如申请已终止，停止重试 |
| `unsupported` | `not_supported` | 事件或版本不支持，停止重试并报告配置/协议不匹配 |

**可靠接收约束（HTTP 与宿主传输一致）：**

- `accepted + queued/in_progress` 之前必须已提交可恢复的 Inbox、持久化任务或本地工单；进程重启后仍能找回并继续。仅入内存队列、启动异步任务、打印日志或记录裸 `event_id` 不满足条件。
- `accepted + completed` 表示本次通知要求的处理已完成且可核实。例如同步决策已由 BCN 确认提交时，不要求为了回执再创建一份空任务。
- 返回 `duplicate` 前必须确认同一接收方、同一事件已经可靠接收或完成。去重标记与本地任务应原子提交，或由有状态 Inbox 保证中断后可续办。若只留下去重键、无可恢复工作，不得以重复为由停止处理。
- `event_id` 去重投递，`permission_request_id` 去重本地工单；Pull 和回调并发、不同事件补投也不得重复建单。未能可靠接收时返回可重试失败（如 HTTP 503 或宿主等价错误），不能先回成功再尝试持久化。

`completed` **不表示审批通过**。`metadata` 仅建议允许审批方在 `requested` 的 `accepted` 回执中提供。BCN 只在申请仍 pending 且未收到更新进度时接纳初始值；迟到、重复的回执不能覆盖新进度或重新打开终态。首个回执丢失后，`duplicate` 不保证补回进度；需可靠展示时由审批方使用进度接口补报。后续更新接口的并发版本规则待定。

进度为开放 JSON object，建议 UTF-8 编码不超过 16 KiB；可选约定 `process_id`、`display_text`、`current_stage` 为字符串，`progress_url` 为 HTTPS URL。自定义字段不设业务 schema，不参与鉴权或状态判断。**整份提交的进度对申请方可见**，审批方不得提交内部专用数据、凭据或敏感个人信息。BCN 不访问其中的 URL；展示端按不可信内容处理，安全转义并校验链接。

### 6.4 投递结果与重试（建议）

| 投递结果 | HTTP 示例 | 宿主适配器等价结果 | 处理 |
| --- | --- | --- | --- |
| 已回执 | 200 / 202 且合法回执 | 正常返回合法回执 | 依 §6.3，不能据此批准 |
| 暂时失败或结果未知 | 超时、连接失败、429、5xx | 超时、暂不可用、限流、连接中断 | 同事件有界指数退避加抖动，遵守总时限；耗尽告警并依靠 Pull 对账 |
| 不可重试或需干预 | 400、401、403、404、重定向、非法回执 | 鉴权失败、服务/方法不匹配、非法回执 | 停止盲重试，记录脱敏原因；配置修复后受控补投 |
| 状态冲突 | 409 | 明确的状态冲突 | 先对账，不按审批拒绝处理 |

三个可靠性边界分别验收：

1. **申请事实**：以 §7.3 的数据库提交为准。只在提交后发起网络调用，不持锁等待 Provider，回调失败不能回滚已提交的业务。
2. **BCN 投递任务**：若承诺可靠通知，须能从“业务已提交、尚未发送即崩溃”恢复，例如使用同事务 outbox。若采用强一致 outbox，任务写入失败须使本次业务事务回滚；若业务必须优先提交，则需另定可恢复来源或明确只保证尽力通知（TBD-7）。调度器逐次检查接收方、目标配置及事件时效；重试保留原事件 ID，使用新消息 ID。耗尽后告警、对账，不承诺网络恰好一次。
3. **Provider 接收**：按 §6.3 确认后由 Provider 负责恢复本地工作。即使回执丢失或旧 `requested` 晚于终态到达，也不得重复建单或重开申请。通知不可用时依靠 Pull 发现待办并核实终态。

## 7. 实现约束和复用评估

### 7.1 首选路线 B：独立申请，复用关系事务原语

按 B 推进详细设计。申请服务、领域模型、状态机和存储端口独立于好友 Connect；优先采用同库独立申请表，不将新类型或终态写入好友 `permission_requests`。**独立的是申请，不是授权边，也不是另一个数据库服务。** 表名、DDL、crate 和接口签名待技术设计，变更首选路线需重新评审。

| 层次 | 路线 B 的职责与边界 |
| --- | --- |
| HTTP / 应用 | 适配协议、复用 Provider 身份认证、按申请角色编排；不串联好友 accept 与 directed PUT |
| 申请业务 | 按 Provider 收发、单向占位和决定，不创建反向镜像，不借用好友自动批准或工单副作用 |
| 申请持久化 | 一个原子操作负责 pending 竞争、必要的 default 补建、单向边变更和申请关联；不向上暴露连接 |
| 共享关系写入 | 只提取语义一致的锁序、身份和环境精确校验、profile 查找/补建、条件写边、结果绑定及提交事实记录。原语不独立提交，权限策略由各用例分别守卫 |

A（扩展好友申请）会扩大旧读写路径和枚举兼容范围；C（先建统一申请基建）还需迁移现有好友流程。两者保留为备选，不作为首版的依赖。不给 Connect 增加跳过审批或反向处理的开关，不为统一接口而重写现有好友事务。

### 7.2 现状和迁移要求

- [申请表](../../migrations/mysql/014_edge_permission.sql) 可表达外部 ID、方向、决定和内部边关联，但现有收发件箱按 Actor。逻辑模型另需两端 Provider 快照、双方申请角色、创建幂等键和内容对比依据、决定时间、可见进度及可选期限。仅在重新评审改为共表时使用独立种类（候选 `directed_edge`），不能把 Provider 数据塞进 `requested_rules` 或 `message`。
- [申请 SQL](../../crates/services/bcs-edge-permission-store/src/requests.rs) 先读取并[解码](../../crates/services/bcs-edge-permission-store/src/mapping.rs)，[好友列表](../../crates/services/bcs-edge-permission/src/connect/lifecycle.rs) 再筛选 Connect。旧实例会因未知 kind/status 解码失败。路线 B 不向该表写新枚举；若改选共表，必须先升级所有受影响的列表、详情、计数、决策和通用更新路径，按业务种类在 SQL 层隔离，再启用新写入。不得忽略未知值或仅在分页后过滤。回滚版本也须安全读取已写入的数据。
- 按实际方案为 Provider 收发件箱、方向占位、幂等键和 ID 详情设计索引；环境隔离、标识精确比较和稳定分页不能依赖默认排序规则。不得每页先扫全平台申请再过滤。给出正常、满页和持续失败时的 SQL 次数、扫描行数、竞争上限及真实 MySQL 执行计划。变更使用新增迁移，验证 SQLite 和 MySQL 完整链，不改历史迁移。
- [Connect 事务](../../crates/services/bcs-edge-permission-store/src/connect_write.rs) 的条件竞争、查询结果绑定和获胜者副作用可参考；`create_connect_requests`、`decide_connect` 的好友判断、反向记录、审批身份和通知不能直接套用。保留 [Connect 事务回归](../../crates/services/bcs-edge-permission/src/tests/atomic_lifecycle.rs)。
- [现有 directed 写事务](../../crates/services/bcs-edge-permission-store/src/directed/transaction.rs) 的稳定锁序、目标 default 补建和单向写入步骤可复用；须分别验证两端 Provider，不能删除一期同 Provider 守卫，也不能在申请事务外调用已独立提交的 PUT。
- [Provider DTO](../../crates/contracts/bcs-protocol/src/http/provider.rs) 和[配置管理](../../crates/services/bcs-bot/src/core/provider_core/management.rs) 已有管理地址及配置更新路径，不等于已支持事件声明。可评估复用 [Webhook 传输安全能力](../../crates/external-clients/bcs-webhook-client/CONTEXT.md)，不把调度或审批策略下沉到传输客户端。

### 7.3 原子决定和故障恢复

1. 创建时在事务内重新检查角色、有效边、幂等键和同方向占位，必要时收敛失效/到期记录；仅创建获胜者产生新申请通知。不得用可空、未持锁的查询结果作为唯一并发保护。
2. approve 可先读取定位信息，但必须在同一事务内重读并守卫端点、归属、凭据/Provider 资格、申请角色、方向、生命周期、pending 和期限。与既有写路径统一锁序：涉及 binding 时先按稳定顺序锁全部 binding，再按稳定顺序锁 Bot；申请、profile、边等后续锁的全局顺序须与 Connect、revoke、退役等路径共同验证。
3. 只有赢得 pending 条件更新的事务可确保 B 当前 active default 存在、创建/恢复 A → B，并按需回填实际 `edge_id`。申请决定、必要的 default 补建、边变更和内部关联同提交或同回滚。不得为外部响应补查内部 ID。reject/cancel/失效/过期只竞争申请，不建边。
4. 条件未命中时严格重读已提交状态，区分幂等、冲突、失效和存储错误，不继续写边。approve 与 reject/cancel 只允许一个终态获胜。与 revoke/好友删除交错时，先批准后撤销则边撤销；先撤销后首次批准则边有效。退役先获胜则不能再批准。
5. 只自动重试已确认回滚且可恢复的冲突，重试有上限。提交结果未知时不谎报成功或回滚：创建按原幂等键找回，决定按 `permission_request_id` 对账；当前边 GET 仅证明现状。日志区分请求、实际提交、幂等无变化和投递，继承真实 trace，不记录凭据或完整进度。

业务前提是 Bot 不转移 Provider、不重新激活。实现前仍须核对[现有重新激活路径](../../crates/services/bcs-bot-store/src/bot_provider_reactivation.rs)：不得仅在审批时读取当前 `is_deleted` 便假定从未退役。退役后原 pending 必须不可审批；若目标部署允许复用同一 Bot ID，应在退役写入边界保证旧申请永久失效或提供等价保护。若发现归属不符，拒绝原决定，不自动改派。技术设计需给出大量关联 pending 时的锁范围和耗时上限；如分批收敛历史状态，退役提交起就必须阻断旧申请，不能等批处理完成。

## 8. 开发顺序与验收

**阶段一：纯 Pull 闭环。** 按路线 B 先评审独立存储、事务原语、有效期、权限和接口，再实现申请收发、决策、取消、退役失效、当前关系查询和撤销。更新正式契约、错误映射、SDK、迁移及跨入口回归。全程禁用回调也应通过。

**阶段二：可选管理回调。** 定稿 Provider 能力声明、公共事件和回执、进度更新、投递保障及传输绑定。Avernet 公共 CI 验证 HTTP 和模拟宿主适配器，无需内部 SDK 或服务。SOFA RPC 与 Java facade 在对应仓库验收后再做跨仓联调；未发布的传输不得声明可用。按实际交付更新[架构与契约索引](../../docs/arch/README.md)，需要长期架构决策时按 [BCS ADR 规则](../../docs/adr/README.md) 单独记录。

| 验收场景 | 必须观察到的结果 |
| --- | --- |
| PA、PB 分别发起 A → B；无任何回调服务 | 对端可拉取并处理；方向不倒置；审批只建 A → B；第三方和自批都被拒绝 |
| 同键重试、异内容重用、双方并发申请、反向同时申请 | 同键找回原 ID；冲突不改记录；同方向仅一条有效 pending；反方向独立 |
| 创建响应丢失，期间边已生效或再次撤销，原键重试 | 有权调用方找回原申请；不误报新申请冲突、不重发首次通知、不恢复授权 |
| 申请时目标边已有效 / 缺失 / 已撤销 | 有效拒绝；后两者可申请；pending 时不补 default |
| 首次批准、重放批准、先撤后批、先批后撤、旧 revoke 重放 | 逐一匹配 §4；不能通过终态重放重建；撤销后双方仍可读历史 |
| approve 与 reject/cancel/退役/好友删除并发；中途写边失败、提交响应丢失 | 可解释的串行结果、单个获胜者、无孤立 default、无半提交；未知结果可对账 |
| 禁用 Provider、跨环境、已退役、非法引用、历史 deleted、反向边已存在 | 按角色拒绝或失效；不误改历史或反向；验证与[现有好友组合测试](../../crates/bootstrap/bcs/tests/directed_friend_interop.rs)相同的派生语义 |
| 7 天方案无定时任务，或无期限方案长期 pending | 前者覆盖恰好到期、旧行仍为 pending、迟到审批与双方并发重申，只产生一个新占位；后者不隐式超时，取消或拒绝后可重新申请 |
| Bot 退役后仍有旧待办、并发 approve 或同 ID 再次出现 | 退役先提交则旧申请永久不可批；验证大批量待办时的锁范围和收敛行为 |
| 新旧实例共存及回滚 | 好友列表、详情、审批和计数不受新申请影响；旧写入不能误操作新类型 |
| Avernet：业务提交后发送前崩溃、未装配通道、禁用回调 | 按选定保障恢复投递或由 Pull 对账；无重复授权、无静默改投，不依赖企业运行时 |
| Provider 契约：去重落库后建单前崩溃、可靠接收后回执丢失、Pull 与不同事件 ID 同时到达 | 未可靠接收不返回成功；重启可续办；同一申请最终只有一个本地流程 |
| Avernet：HTTP 和模拟宿主适配器断网、超时、重复、乱序、错路由、非法回执、迟到 metadata | 不误批、不重复建工单、不覆盖较新进度；停用回调后 Pull 仍可完成申请 |
| `bcnlib`：发布前验证 Java facade 请求、回执和枚举与公共样例的映射 | 正常、未知枚举和非法回执处理一致；不把回执解释为决策 |
| OCB 与 Provider 联调：按 `bcnlib` facade JAR 接入两个 Provider，动态新增、并发投递、变更路由后重试、订阅缓存满、停用目标 | 无需预注册 ref；容量耗尽可诊断并验证回收后可恢复；复用同一 Client，逐次校验 `InvocationTarget`、凭据及消息归属；不串用目标或认证信息，不向已停用目标投递 |

实施验收需分别记录状态机单测、真实 HTTP、SQLite、真实 MySQL 并发/回滚、完整迁移、契约及 Singlebox 结果；每种已启用回调还需真实 Provider 适配联调。回滚时先停新申请及新通知，保留已提交事实和可安全处理存量的读写版本；不得自动撤边、重开申请或恢复不能解码新数据的旧版本。

## 9. 待决策清单

| 编号 | 待定事项 | 决策时点 |
| --- | --- | --- |
| TBD-1 | 路线 B 的独立申请表设计、方向占位约束、共享事务步骤及迁移回滚路径 | 定 Service/Repo 契约与 DDL 前 |
| TBD-2 | 7 天还是永不过期；若有限期，物理状态收敛与主动通知方式 | 定申请状态、唯一占位及测试时钟前 |
| TBD-3 | REST 路径、幂等键生命周期、重复 pending 的返回、已有边时首次批准的响应、错误码及分页游标 | 冻结管理 API 前 |
| TBD-4 | 对端禁用策略（§2.2）、恢复后历史权限与未决申请；退役失效实现；是否要求跨 Provider 审批覆盖其他合法入口（§4.2） | 权限及生命周期评审前 |
| TBD-5 | 申请留言、决定理由、平台名称等展示范围；进度大小、更新接口及并发规则；default 实质变化是否要求重新确认 | 冻结展示及授权范围前 |
| TBD-6 | Avernet：config 启用声明、首发事件、公共投递 Port、目标校验和宿主注入方式 | 回调契约评审前 |
| TBD-7 | BCN 任务持久化与写失败策略、重试总预算、去重与历史保留、过期/退役通知、失败告警与补投权限 | 启用回调前 |
| TBD-8 | OCB / `bcnlib`：facade 签名与版本、受控路由到 `InvocationTarget` 的映射、认证上下文、异常分类和缓存容量 | SOFA RPC 适配实施前，不阻塞公共 Pull |

**交付证据边界：** 本稿只核对了上述基线的契约、源码和既有测试入口。未交付新 API、DDL、Provider 适配器或部署；表中验收场景是待执行要求，不是运行结果。
