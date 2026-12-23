# BCN Provider 授权申请与审批机制（Provider Permission Requests）

> 状态：Draft，2026-12-23 修订。归属：[BCS](../../README.md) 的授权关系管理域。源码核对基线：`6fb4992681fcf5df6047f6aa88c56c022bc86840`。
> 本文定义待开发能力，不改变现行 [Directed Edge v1 契约](../../api-contracts/edges/directed/v1/README.md)。标为「建议」的协议和实现不是已发布 API；§9 的待定项不得当作默认批准。

## 1. 问题和范围

各 Provider 通过同一组 BCN 接口发起、查询、处理和取消授权申请。BCN 保存申请并协调最终决定，具体授权类型负责解释授权对象、权限和生效条件。各 Provider 自行管理本地用户权限与审批流程，不直接通信或交换管理凭据。

**首期只接入 [跨 Provider 单向边授权 `directed_edge`](directed-edge.md)**。管理资源为 `/api/v1/collaboration/provider-permission-requests`。申请生命周期、收发件箱、进度、事件与回执统一；授权关系的查询和撤销仍归具体业务。先交付无需回调的 Pull 闭环，再按需装配 HTTP Webhook 或宿主传输。回执永远不是审批决定。

**架构首选 B：独立于好友 Connect，按授权类型复用申请流程。** 只实现已确认的类型；不要求迁移好友数据，不假设所有授权都是两个 Bot 或一条边。站内信作为 Provider 侧的可选处理方式，与未来是否迁移好友申请分开评审（§7.4）。

本期不改现有好友 API、鉴权和工单，不新增双向管理接口，不改变 A2A、Group、Session、DM 或 `/admission` 门禁。不建设通用工作流平台、BCN 多方会签或外部异步授权执行器。申请及投递记录不是全量持久化操作审计。

## 2. 角色与权限

### 2.1 平台身份、业务主体与操作人

| 概念 | 职责与约束 |
| --- | --- |
| Provider | 平台认证和路由身份；本期收发件箱按请求方和审批方 Provider 确定，不按资源方向推断 |
| Actor | 具体业务的申请主体或授权对象，由类型定义，不等同于平台账号 |
| Operator | 实际执行申请或决策的人或服务，由接入方按本地权限校验；BCN 只记录可验证的身份，不把平台凭据当作用户审批证明 |

本期 Provider API 每次都用调用方自己的 `provider_admin_token` 认证，包含查询、分页、重试及终态读取。禁用方一律拒绝；无关方不能凭 ID 获知申请是否存在。环境由服务端确定，不能由请求覆盖。

- BCN 按入口、认证主体、类型及可信资源归属解析并固定双方角色。请求不能指定审批方；只有类型明确允许的主体可发起或决策。每次操作都要复核权限，不能只凭 ID、回调或本地工单授权。
- 本期只有申请方能取消，只有审批方能批准、拒绝、更新进度；双方可看申请历史和允许展示的内容，申请方可看到审批方提交的进度 metadata。授权后来撤销不删除申请。双方不交换 Token，也不能读取对方回调配置。
- `directed_edge` 要求两个不同 Provider，任一端可发起、另一端审批，不允许自批。**这是该类型的约束**，不是公共状态机对所有未来主体的假设。同平台好友或用户审批若将来接入，仍须保留独立的主体鉴权，不能仅凭平台相同就授予审批资格。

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
    R->>N: 创建申请（permission_type + permission）
    N->>N: 验证、去重、提交 pending
    N-->>R: permission_request_id + pending
    opt 配置管理回调
        N->>D: permission_request.created（可选传输）
        D->>D: 校验并可靠接收事件
        D-->>N: 可恢复的接收回执，可附进度，不是决策
    end
    D->>N: 拉取 received 或凭 ID 查询详情
    N-->>D: 权威状态、授权类型、不可变申请内容和展示信息
    D->>D: 本地自动判断或异步审批
    D->>N: 主动 approve 或 reject（本方管理凭据）
    N->>N: 竞争 pending，批准时同事务完成类型专属授权动作
    N-->>D: 已提交的申请结果
    opt 配置管理回调
        N->>R: permission_request.approved 或 permission_request.rejected
        R-->>N: 接收回执
    end
    R->>N: 查询申请历史，按需经类型专属接口查当前授权
```

1. Provider 必须保存 `permission_request_id` 与本地流程的映射；创建响应丢失时按创建幂等键找回原申请。收件箱/发件箱按审批方/申请方划分，不能按 `to`/`from` 划分。
2. 无回调时，审批方拉取待办，申请方拉取结果。双方定期按 ID 对账本地未结束任务；从 pending 列表消失不代表通过。查询失败不视为无记录。
3. 有回调时，Provider 先验证通知，按 §6.3 可靠接收；启动本地审批前须向 BCN 查询权威状态。Pull、回调和补投必须关联同一个本地流程。可立即主动调用决策接口，也可等待本地流程结束。即使决策先于回执到达，回执也不能改写决定。
4. 申请方取消由 BCN 先提交，再可选通知审批方关闭本地工单；对端不可用不阻塞取消。迟到的批准不得绕过终态。无回调时通过对账关闭本地工单。

## 4. 公共申请生命周期

### 4.1 状态和转换

每次新申请由 BCN 生成唯一、稳定、不含敏感信息的 `permission_request_id`。所有后续操作和通知使用此 ID；它不是单次 HTTP `request_id`、`traceId` 或投递 ID。

| 原状态 | 触发条件 | 结果 | 对业务授权的影响 |
| --- | --- | --- | --- |
| 无 | 类型准入通过、无有效占位 | `pending` | 不提前授予权限 |
| `pending` | 审批方首次 approve，前提仍成立 | `approved` | 同事务完成授权或按类型规则确认已有授权 |
| `pending` | 审批方 reject | `rejected` | 无 |
| `pending` | 申请方 cancel | `cancelled` | 无 |
| `pending` | 类型定义的授权前提永久失效 | `invalidated` | 无，不自动恢复 |
| `pending` | 达到期限，仅限选用有限期方案 | `expired` | 无 |
| 终态 | 有权主体重复相同决定 | 返回原决定，不覆盖理由和时间 | 不再执行授权动作 |
| 终态 | 提交不相容决定 | 明确冲突 | 无 |

`approved` 是这次申请成功提交的历史事实，不代表权限现在仍然有效。取消仅终止未决申请，不撤销既有业务授权；不能用重复批准恢复后来撤销的权限。额外的撤销、对象失效和其他写入口交互规则由具体类型说明。

### 4.2 两类唯一性与不可变内容

| 目的 | 建议的约束键（服务端环境内） | 行为 |
| --- | --- | --- |
| 找回同一次创建 | `requester_provider_id + client_request_id` | 身份与读取权限通过后先检查幂等；相同键、相同规范化内容返回原 ID 和当前申请状态；更换类型、对象或内容则冲突 |
| 避免同一授权诉求重复待办 | `permission_type + permission_key` | 由类型根据授权对象和范围定义唯一性，BCN 生成无歧义业务键，不接受客户端传入。相同名额最多一条有效 pending，终态释放名额 |

幂等命中优先于“是否已经授权”等新申请校验，不重复创建工单或发送首次通知。新申请与已有待办冲突时建议仅向有权方返回已有 ID，不能自动互批。重申用新键和新 ID；幂等记录保留期需覆盖允许的重试窗口。存储层在同一事务内保证唯一性，不能只依靠进程锁或先查后插。

`permission_type` 与 `permission` 在创建时按类型的版本化 schema 严格校验并固定；不支持的类型、未知授权字段、类型与内容不符一律拒绝。决定接口按持久化类型分派，不能更换授权对象或改变范围；进度、展示字段、回执均不能作为授权输入。版本升级不得改变既有待办的含义或改变同一业务键的唯一性。

### 4.3 有效期（TBD-2）

| 备选 | 生效规则 | 不依赖定时任务的处理 |
| --- | --- | --- |
| 7 天（建议） | 以数据库创建时间加连续 168 小时确定 `expires_at`；仅 pending 在数据库时间 `now >= expires_at` 时过期；查询、回调、进度和重试均不续期 | 详情和列表一致投影 expired，待办排除；决定时事务内拒绝过期请求；新申请事务内释放过期占位后再创建 |
| 永不过期 | 未作决定且未失效就持续 pending，不设到期时间 | 无过期任务；必须接受遗失工单长期占用同一授权名额，并明确取消、拒绝及运维对账路径 |

如选择 7 天，**定时任务不是正确性前提**。若唯一约束只识别物理 `pending`，仅在 SELECT 中过滤时间并不够：必须在同一序列化边界内先条件关闭旧行或释放唯一占位，再建立新行。无扫描任务也要通过到期边界、并发创建及迟到审批测试。建议首版由 Pull 感知过期，不承诺实时通知。若要求无访问时也发出过期事件，需另设可靠的时间触发机制。对象失效同样不能依赖通知成功。

## 5. Provider 管理接口（候选 v1 契约）

统一资源前缀：`/api/v1/collaboration/provider-permission-requests`。下表省略 `/api/v1/collaboration`。所有操作沿用 V1 身份与响应封装。首个类型的[创建请求、详情及关系 API](directed-edge.md)单独定义。

| 请求 | 调用方 / 约束 |
| --- | --- |
| `POST /provider-permission-requests` | 提交 `client_request_id`、`permission_type`、`permission`、可选 `message`；返回 `permission_request_id` 和状态 |
| `GET /provider-permission-requests` | 支持 `direction=sent\|received`、`status`、`permission_type`、有界 `limit` 和稳定 `cursor`；申请方可按 `client_request_id` 找回 |
| `GET /provider-permission-requests/{permission_request_id}` | 相关方可查类型、申请内容、角色、状态、时间、允许展示的详情及进度 |
| `POST /provider-permission-requests/{permission_request_id}/approve` | 审批方原样批准，不能提交替代载荷 |
| `POST /provider-permission-requests/{permission_request_id}/reject` | 审批方拒绝，可附理由 |
| `POST /provider-permission-requests/{permission_request_id}/cancel` | 申请方取消 pending，不是撤销已授予的权限 |
| `PATCH /provider-permission-requests/{permission_request_id}/progress` | 建议仅审批方更新 pending 进度；支持纯 Pull，不改变决定或期限 |

列表先按权限和筛选条件在存储层分页，仅返回通用摘要（至少含 ID、类型、角色、状态和时间）。不要求逐条加载或解码类型明细。旧客户端遇到陌生类型应保留其标识并标为不支持，不得猜测审批语义或使整页不可读。BCN 不认识的类型禁止执行；读取已知类型的明细时，损坏数据须显式报错，不能伪装成未知类型或空结果。

新增类型时先交付类型契约、读取兼容性和接收方支持，再启用写入。滚动升级或回滚时，不支持某类型的实例不得按其他类型处理，也不能绕过类型权限校验。

建议未认证/无效凭据返回 401；不可见资源统一拒绝且不可枚举，状态或幂等冲突用 409。DB/解码失败及未知提交结果绝不返回假成功。实施前补齐[正式 API 契约](../../api-contracts/README.md)、类型化 DTO、SDK 兼容和错误映射测试；本草案不新增已发布接口。

## 6. 可选管理回调：HTTP Webhook / SOFA RPC

### 6.1 启用和传输边界

**已确认：** 不扩展 Provider 表列，不以部署白名单作为业务开关。BCN → Provider 使用该接收方的 `downlink_bcs_to_provider` 凭据；Provider → BCN 的主动决策仍使用自己的 `provider_admin_token`。两类凭据不可互换。没有配置回调或投递失败时，Pull 仍可用。

**建议：** 复用现有 `bcs_providers.config` JSON，增加显式的管理事件能力声明，示意如下（不是已支持的注册参数）：

```json
{
  "permission_request": {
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
| Java `bcnlib` | 定义统一的申请事件回调接口、事件及回执 DTO，发布 facade JAR 供 Provider 实现；类型标识允许未来扩展 | 不重新定义授权决定或申请生命周期 |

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

事件名统一使用 `permission_request.` 前缀，`permission_type` 单独标识业务，不为每种授权重建一套事件或 RPC 方法。只发送已提交的申请事实；终态事件不表示权限此后一直有效。

| 后缀 | 申请状态 | 接收方 |
| --- | --- | --- |
| `created` | `pending` | 审批方 |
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
  "event_type": "permission_request.created",
  "permission_type": "directed_edge",
  "permission_request_id": "req-42",
  "occurred_at": "2026-12-21T02:00:00Z",
  "data": {"status": "pending"}
}
```

示例外层字段必填；`occurred_at` 为 UTC 事件发生时间，重试不变。`data` 只提供必要提示，事件与状态必须匹配。Provider 通过申请详情确认 `permission_type` 和完整权限范围。遇到不支持的授权类型，返回 `unsupported + not_supported` 并报告，不得自动批准、拒绝申请或导致其他类型停收。接收端按接收方和 `event_id` 去重，按 `permission_request_id` 关联本地工单。遇到乱序、重复、超窗或状态冲突时，不凭通知做决定，回查 BCN。时间戳和 ID 不能代替身份认证。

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
| `unsupported` | `not_supported` | 事件、授权类型或版本不支持，停止重试并报告配置/协议不匹配 |

**可靠接收约束（HTTP 与宿主传输一致）：**

- `accepted + queued/in_progress` 之前必须已提交可恢复的 Inbox、持久化任务或本地工单；进程重启后仍能找回并继续。仅入内存队列、启动异步任务、打印日志或记录裸 `event_id` 不满足条件。
- `accepted + completed` 表示本次通知要求的处理已完成且可核实。例如同步决策已由 BCN 确认提交时，不要求为了回执再创建一份空任务。
- 返回 `duplicate` 前必须确认同一接收方、同一事件已经可靠接收或完成。去重标记与本地任务应原子提交，或由有状态 Inbox 保证中断后可续办。若只留下去重键、无可恢复工作，不得以重复为由停止处理。
- `event_id` 去重投递，`permission_request_id` 去重本地工单；Pull 和回调并发、不同事件补投也不得重复建单。未能可靠接收时返回可重试失败（如 HTTP 503 或宿主等价错误），不能先回成功再尝试持久化。

`completed` **不表示审批通过**。`metadata` 仅建议允许审批方在 `permission_request.created` 的 `accepted` 回执中提供。BCN 只在申请仍 pending 且未收到更新进度时接纳初始值；迟到、重复的回执不能覆盖新进度或重新打开终态。首个回执丢失后，`duplicate` 不保证补回进度；需可靠展示时由审批方使用进度接口补报。后续更新接口的并发版本规则待定。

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
3. **Provider 接收**：按 §6.3 确认后由 Provider 负责恢复本地工作。即使回执丢失或旧 `permission_request.created` 晚于终态到达，也不得重复建单或重开申请。通知不可用时依靠 Pull 发现待办并核实终态。

## 7. 实现约束和复用评估

### 7.1 路线 B：独立申请服务，按授权类型分派

独立于好友 Connect 建设 Provider 申请服务、模型和持久化端口。公共层对申请状态负责，具体授权类型对权限含义与生效条件负责。首期只需强类型静态分派，不引入动态插件注册器、工作流 DSL 或任意回调执行器。

| 责任 | 通用申请协调层 | 每个授权类型必须说明 |
| --- | --- | --- |
| 身份与权限 | 入口认证、按角色隔离收发件箱、复核当前权限 | 允许的入口、主体、可信归属来源、申请/审批/取消资格及自动审批条件 |
| 授权内容 | 固定申请 ID、类型和已校验内容，提供公共摘要 | 版本化请求 schema、对象和范围、可见详情及兼容规则 |
| 新申请 | 创建幂等、占位竞争、过期和终态释放 | 规范化 `permission_key`、已授权时的行为、对象失效条件 |
| 审批 | 竞争 pending、原子决定、幂等重读、通知获胜者 | 事务内业务守卫、授权写入步骤、必要的结果关联与回滚验证 |
| 后续操作 | 保留申请历史，统一进度与通知 | 当前授权的查询、撤销和与其他入口的交互；不强制存在 `edge_id` |

公共流程不预设两个 Bot、两个不同平台或一条授权记录。**未来类型必须显式声明准入条件，未声明即不可调用。** 本期只支持一次申请、一次最终决定，且 BCN 能在同一数据库事务内完成授权；Provider 内部可多级审批。多方会签、修改授权范围后再确认、依赖远端异步写入才生效等不能直接套用当前 `approved` 语义。

扩展好友申请（A）及先建设统一基建再迁移好友（C）均不是首版依赖。不把单向申请伪装成 `connect`，不为好友入口增加绕开审批、身份或反向联动的开关。

### 7.2 存储和兼容要求

优先同库独立申请存储，主表候选 `provider_permission_requests`。公共信息包括申请 ID、类型与内容版本、角色、幂等键及内容比对依据、业务占位键、状态、留言、决定、进度与时间。**不新建第二套授权事实**，不在通用主表写死 Bot 字段或单个 `edge_id`。

优先评估主表加类型明细表：按 `permission_request_id` 关联，支持类型专属索引和多条结果关联；备选是严格校验的版本化 JSON 载荷，须证明关键对象查询、失效和约束的可行性。主记录、类型内容及占位必须同事务创建；列表按通用摘要分页，不按页逐条回查明细。物理布局和 DDL 仍属 TBD-1。


- [申请表](../../migrations/mysql/014_edge_permission.sql) 可表达外部 ID、方向、决定和内部边关联，但现有收发件箱按 Actor。仅在重新评审改为共表时使用独立种类（候选 `directed_edge`），不能把 Provider 数据塞进 `requested_rules` 或 `message`。
- [申请 SQL](../../crates/services/bcs-edge-permission-store/src/requests.rs) 先读取并[解码](../../crates/services/bcs-edge-permission-store/src/mapping.rs)，[好友列表](../../crates/services/bcs-edge-permission/src/connect/lifecycle.rs) 再筛选 Connect。旧实例会因未知 kind/status 解码失败。路线 B 不向该表写新枚举；若改选共表，必须先升级所有受影响的列表、详情、计数、决策和通用更新路径，按业务种类在 SQL 层隔离，再启用新写入。不得忽略未知值或仅在分页后过滤。回滚版本也须安全读取已写入的数据。
- 按实际方案为 Provider 收发件箱、类型与业务键占位、幂等键和 ID 详情设计索引；环境隔离、标识精确比较和稳定分页不能依赖默认排序规则。不得每页先扫全平台申请再过滤。给出正常、满页和持续失败时的 SQL 次数、扫描行数、竞争上限及真实 MySQL 执行计划。变更使用新增迁移，验证 SQLite 和 MySQL 完整链，不改历史迁移。
- [Connect 事务](../../crates/services/bcs-edge-permission-store/src/connect_write.rs) 的条件竞争、查询结果绑定和获胜者副作用可参考；`create_connect_requests`、`decide_connect` 的好友判断、反向记录、审批身份和通知不能直接套用。保留 [Connect 事务回归](../../crates/services/bcs-edge-permission/src/tests/atomic_lifecycle.rs)。
- [现有 directed 写事务](../../crates/services/bcs-edge-permission-store/src/directed/transaction.rs) 的稳定锁序、目标 default 补建和单向写入步骤可复用；须分别验证两端 Provider，不能删除一期同 Provider 守卫，也不能在申请事务外调用已独立提交的 PUT。
- [Provider DTO](../../crates/contracts/bcs-protocol/src/http/provider.rs) 和[配置管理](../../crates/services/bcs-bot/src/core/provider_core/management.rs) 已有管理地址及配置更新路径，不等于已支持事件声明。可评估复用 [Webhook 传输安全能力](../../crates/external-clients/bcs-webhook-client/CONTEXT.md)，不把调度或审批策略下沉到传输客户端。

### 7.3 原子决定和故障恢复

1. 在存储事务内守卫创建幂等和业务占位。申请 ID、类型、参与方及内容来自同一份已提交记录，不能在决策请求中替换。重试仅在认证并验证原申请读取权限后返回结果。
2. 首次批准时，按类型规定的稳定锁序重读并验证角色、授权对象、状态、有效期和业务守卫。只有竞争 `pending` 获胜的事务才能执行类型专属授权动作。申请终态、所有授权写入和必要的内部关联整体提交或回滚。组合事务步骤由 store 负责，不向 Core 暴露连接，不允许先提交批准再异步补授权，也不调用独立提交的业务 HTTP 接口。
3. reject、cancel、过期和失效不执行授权动作。竞争未命中时严格重读，区分同决策重放、不相容决定、失效和存储错误。只有获胜者产生一次对应逻辑事件；投递重试不重做决定。
4. 只对确定回滚且可恢复的冲突做有界重试。提交结果未知时按创建键或申请 ID 对账；当前权限状态不能证明是哪一次申请提交。日志区分尝试、提交、无变化及通知，继承真实 trace，不输出凭据及完整业务载荷。

### 7.4 站内信接入与好友迁移（独立后续项）

现有 [BCS 好友通知](../../crates/bootstrap/bcs/src/friend_connect_notification.rs) 向 Backend 发送工单事件；[工单系统](../../../backend/src/agentclaw/community/core/work_orders/README.md) 分别登记 `HUMAN2BOT_FRIEND_APPLIED` 和 `BOT2BOT_FRIEND_APPLIED`，由[审批回调](../../../backend/src/agentclaw/community/core/work_orders/callbacks.py)调用原 `friend-connections` 决策接口。两条演进路径不互为前置：

- **先复用站内信体验**：工作台可作为 Provider，通过 Pull 或回调领取申请，显式登记新的工单事件和处理器。用 `permission_request_id` 幂等关联本地工单；本地确认审批人权限后，由服务端用本方管理凭据主动提交决定。仅以 BCN 确认的结果关闭工单，超时对账；不向浏览器下发管理凭据。无需迁移任何旧好友申请。
- **再评估复用申请生命周期**：保留好友用户/Bot Principal 入口、实际操作人及 Owner/Manager 权限、自动审批和通知策略。Human → Bot 单边、Bot ↔ Bot 双边、反向申请联动及历史重放规则由好友业务负责。先验证原请求 ID、工单映射、旧待办、并发决定和回滚兼容，再单独决定是否迁表；不得双写出两个决策权威。

以上不是现有 `permission_type` 清单。首期 Provider API 不接受好友类型；即使知道旧好友请求 ID，Provider-admin 也不能据此查看或处理用户工单。反之，好友入口不能操作新的 Provider 申请。

## 8. 开发顺序与验收

**阶段一：纯 Pull 闭环。** 按路线 B 先评审独立存储、事务原语、有效期、权限和接口，再实现通用申请收发、决策、取消、失效和首个 [directed_edge 类型](directed-edge.md) 的授权、查询及撤销。更新正式契约、错误映射、SDK、迁移及跨入口回归。全程禁用回调也应通过。

**阶段二：可选管理回调。** 定稿 Provider 能力声明、公共事件和回执、进度更新、投递保障及传输绑定。Avernet 公共 CI 验证 HTTP 和模拟宿主适配器，无需内部 SDK 或服务。SOFA RPC 与 Java facade 在对应仓库验收后再做跨仓联调；未发布的传输不得声明可用。按实际交付更新[架构与契约索引](../../docs/arch/README.md)，需要长期架构决策时按 [BCS ADR 规则](../../docs/adr/README.md) 单独记录。

| 验收场景 | 必须观察到的结果 |
| --- | --- |
| 关闭全部回调，双方分别发起首个类型的申请 | 纯 Pull 覆盖创建、列表、详情、决策、取消、对账；另跑 [directed_edge 专项矩阵](directed-edge.md) |
| 同键重试、替换类型或内容、创建响应丢失、同业务键并发提交 | 同键同内容找回原申请；换内容或类型不能误命中；同一占位只有一条有效 pending |
| 无关或禁用 Provider、错误入口、自批、决定时替换授权范围 | 拒绝且无写入；申请 ID、用户工单 ID 和凭据不可跨入口借用 |
| 未知类型、已知类型非法载荷、旧 SDK 收到陌生类型摘要或回调 | 不创建未知授权、不执行错误动作；旧客户端能处理同页其他受支持的申请；存储损坏不伪装成空列表 |
| approve 与 reject/cancel 并发、授权步骤中途失败、提交响应丢失 | 仅一个终态获胜，原子回滚或可对账；终态重放不再授权 |
| 7 天方案无定时任务，或无期限方案长期 pending | 前者覆盖恰好到期、旧行仍为 pending、迟到审批与双方并发重申，只产生一个新占位；后者不隐式超时，取消或拒绝后可重新申请 |
| 现有好友流程和新 Provider 申请并存 | 好友鉴权、自动审批、双向联动和站内信路由不变；Provider 申请不生成好友工单 |
| 新旧实例共存及回滚 | 好友列表、详情、审批和计数不受新申请影响；旧写入不能误操作新类型 |
| Avernet：业务提交后发送前崩溃、未装配通道、禁用回调 | 按选定保障恢复投递或由 Pull 对账；无重复授权、无静默改投，不依赖企业运行时 |
| Provider 契约：去重落库后建单前崩溃、可靠接收后回执丢失、Pull 与不同事件 ID 同时到达 | 未可靠接收不返回成功；重启可续办；同一申请最多一个本地审批流程 |
| Avernet：HTTP 和模拟宿主适配器断网、超时、重复、乱序、错路由、非法回执、迟到 metadata | 不误批、不重复建工单、不覆盖较新进度；停用回调后 Pull 仍可完成申请 |
| `bcnlib`：发布前验证 Java facade 请求、回执和枚举与公共样例的映射 | 正常、未知枚举和非法回执处理一致；不把回执解释为决策 |
| OCB 与 Provider 联调：按 `bcnlib` facade JAR 接入两个 Provider，动态新增、并发投递、变更路由后重试、订阅缓存满、停用目标 | 无需预注册 ref；容量耗尽可诊断并验证回收后可恢复；复用同一 Client，逐次校验 `InvocationTarget`、凭据及消息归属；不串用目标或认证信息，不向已停用目标投递 |

实施验收需分别记录状态机单测、真实 HTTP、SQLite、真实 MySQL 并发/回滚、完整迁移、契约及 Singlebox 结果；每种已启用回调还需真实 Provider 适配联调。回滚时先停新申请及新通知，保留已提交事实和可安全处理存量的读写版本；不得自动撤边、重开申请或恢复不能解码新数据的旧版本。

## 9. 待决策清单

| 编号 | 待定事项 | 决策时点 |
| --- | --- | --- |
| TBD-1 | 路线 B 的主表与类型明细布局、业务键占位、共享事务步骤及迁移回滚路径 | 定 Service/Repo 契约与 DDL 前 |
| TBD-2 | 7 天还是永不过期；若有限期，物理状态收敛与主动通知方式 | 定申请状态、唯一占位及测试时钟前 |
| TBD-3 | 资源下的 DTO 和类型版本、幂等键生命周期、重复 pending 的返回、已有边时首次批准的响应、错误码及分页游标 | 冻结管理 API 前 |
| TBD-4 | 对端禁用策略（§2.2）、恢复后历史权限与未决申请；退役失效实现；是否要求跨 Provider 审批覆盖其他合法入口（[单向边 §2](directed-edge.md)） | 权限及生命周期评审前 |
| TBD-5 | 申请留言、决定理由、平台名称等展示范围；进度大小、更新接口及并发规则；default 实质变化是否要求重新确认 | 冻结展示及授权范围前 |
| TBD-6 | Avernet：config 启用声明、首发事件、公共投递 Port、目标校验和宿主注入方式 | 回调契约评审前 |
| TBD-7 | BCN 任务持久化与写失败策略、重试总预算、去重与历史保留、过期/退役通知、失败告警与补投权限 | 启用回调前 |
| TBD-8 | OCB / `bcnlib`：facade 签名与版本、受控路由到 `InvocationTarget` 的映射、认证上下文、异常分类和缓存容量 | SOFA RPC 适配实施前，不阻塞公共 Pull |

**交付证据边界：** 本稿只核对了上述基线的契约、源码和既有测试入口。未交付新 API、DDL、Provider 适配器或部署；表中验收场景是待执行要求，不是运行结果。
