# Group as an Agent 第一期：群开放配置、HTTP 入口和 Fuse 注册

**当前设计：一期复用现有的目录通知，不交付分布式 FSM 执行。**

**合同优先级：** [A2A 1.0.1 规范](https://a2a-protocol.org/v1.0.1/specification/)及[同版数据模型](https://github.com/a2aproject/A2A/blob/v1.0.1/specification/a2a.proto) → 不冲突的 [#3979 设计](https://github.com/inclusionAI/Avernet/blob/387cd5c32a4d7c391a298ce6dfc3164cf3c764ab/apps/bcs/specs/2026-11-05-group-as-agent/spec.md) → 本期 BCS 扩展。线上版本为 `1.0`。标准 HTTP 方法、字段、对象、流与错误不得被业务约定、SDK 行为或旧 PR 替换；管理 PATCH、Fuse 写入不是 A2A 协议操作。

## 1. 交付边界

管理员通过现有 Group API 为 public 协作群开启独立的 `supportA2A` 字段，BCS 就提供正式 HTTP+JSON Card，并在配置了通用 Fuse v2 的部署把它注册到原 group ID。**一期验收的是注册：有目录权限的 operator 能按已知 ID 读回新基址；不承诺普通调用方按关键词发现未知群。** 知道 Card URL 的调用方直接匿名从 Gateway 读卡；调用者既可以是 Bot，也可以是未注册为 Bot 的应用系统。群 A2A 操作只通过 BCS 扩展自报 `caller`，不区分调用方租户，一期不做调用者认证或授权，不分发目录管理凭据。

一期没有 FSM 执行器：合法新调用收到 HTTP 503，不创建待执行工作。二期只为 StateMachine 策略接入 FSM 执行，不换 URL、群开关或目录记录；其他策略无对应执行器时继续返回 503，不转发给 FSM 或单机群聊。不保留对外 LOCAL Card，不接旧单机群聊作临时执行器；不新增建群 API、Bot 身份、凭据签发产品、前端 UI 或 Fuse 搜索能力。不做 FSM 编译、节点派发、归档/恢复、D0 冻结或 provider 认证。

## 2. 当前事实与依赖

- [V1 Group DTO](../../crates/adapters/http/bcs-api-http/src/v1/openapi/dto/group.rs) 保留逐群开关，normal create 默认为 private。保留现有 Group 管理授权与可见性约束。
- [Group store 模板](../../crates/services/bcs-group-store/src/card_template.rs) 和 [Group/Card 快照](../../crates/services/bcs-group-store/src/card_snapshot.rs)服务现有 LOCAL 投影；[Fuse 合同](../../docs/bcsfuse-catalog.md)仅在通用 v2 发布 Group，v1 不发。[旧同步器](../../crates/services/bcs-fusion/src/core/card_sync.rs)的 Agent 和 Group 都可能按裸 ID DELETE，不能仅替换 Group 分支就声称隔离。
- [现有分布式 Gateway](../../crates/adapters/http/bcs-dist-gateway-http/src/lib.rs) 是另一条 JSON-RPC 绑定。新群路由在[普通 BCS 宿主](../../crates/adapters/http/bcs-api-http/src/v1/mod.rs)独立挂载；[外层 Gateway](../../../gateway/configs/application.yaml)转发，不负责为 BCS 授予操作权限。约束：[BCS 架构](../../docs/arch/README.md)、[决策索引](../../docs/adr/README.md)、[API 合同](../../api-contracts/README.md)。
- **迁移范围：** 只在 `bcs_groups` 添加 `support_a2a`，不运行数据 UPDATE；存量回填单独执行。SQLite 053 / MySQL 056 不执行 #4285 的 FSM DDL，也不占用两个旧分支的已提交编号。

## 3. 开关、标识和有效发布

`visibility` 表示群是否公开；`supportA2A` 表示该协作群是否配置为 A2A Agent。两者独立持久化，不把 public 当成开关，也不把开关当成执行健康或 Fuse 回执。HTTP 管理字段为 `supportA2A`，Rust/存储为 `support_a2a`，非空布尔值，详情返回实际值。**不变量：开关为 true 必须是 public 协作群；public 群可以是 false。** 依[现有 V1 Group 模型](../../crates/service-api/bcs-service-api/src/application/v1/group.rs)，协作群是 `group_kind=normal`，包括 Chat、ManagerWorker、StateMachine；DM 不属于协作群。策略决定由什么执行器承接，不决定是否可配置或注册。

已有 public 协作群可由管理员调用 `PATCH /openapi/v1/collaboration/groups/{group_id}`，传 `{"supportA2A":true}` 开启，传 `{"supportA2A":false}` 单独关闭。V1 和原生管理入口沿用已有权限、版本冲突与响应封装；A2A 扩展中自报的 `caller` 不授予管理权，也不能用于管理 PATCH。按**本次提交后的** kind/visibility 校验，显式 true 不能替调用方自动改 visibility。

| 管理操作 | 结果 |
| --- | --- |
| 新建时省略字段（包括新建 public 群） | 默认 false。现有 V1 normal create 固定为 private，显式 true 拒绝；原生入口若支持显式创建 public normal 群，可显式同时开启。 |
| private 群只 PATCH true；DM 请求 true | 拒绝整次写入，无字段变更或目录通知。`null` 和非布尔值同样拒绝。 |
| private → public | 只改 visibility 仍为 false；也可在**同一 PATCH** 中显式传 public 和 true，须通过原有转 public 权限、成员等校验才一起提交。 |
| public 群 PATCH false，或 PATCH 其他元数据 | 前者保留 public，只关 A2A；后者省略开关则保持原值。 |
| 已开启的 public 群转 private | 同一事务自动清为 false ，提交后通知撤卡；若显式要求 `private + true` 则整笔拒绝。再次转 public 不自动恢复 true。 |

**开关 PATCH 的两条约束。**

1. 显式修改 `supportA2A` 或修改可见性时，在主库同一提交边界重判当前 kind、visibility、开关和 Group 版本；即便请求看似 no-op 也不能只比对 `Group.version` 后返回进程缓存。返回实际锁定/提交的值。条件已变更时拒绝或报冲突，不通知目录。
2. 管理员单独 `PATCH {"supportA2A":false}` 是撤卡操作。它沿用相同的群管理授权，但不要求存在默认 FSM 定义或 Runner。两条管理入口都返回 200，包含该次提交的回执 `{group_id, version, visibility, supportA2A:false}`；V1 沿用管理 envelope，原生返回裸回执。例：V1 成功响应的 `data` 为 `{"group_id":"orders","version":9,"visibility":"public","supportA2A":false}`。该响应仅用于这个新字段的单独关闭请求；其他 PATCH 成功仍返回原详情。不得伪造必填的 `collaboration` 详情，也不得已提交撤卡再因读不到定义报失败。重复关闭返回主库当前回执，不推进群版本。历史损坏群的普通详情 GET 可以继续按原合同报配置错误。

**历史数据在上线窗口单独初始化一次。** 迁移只加默认 false 的列，BCS 启动和 `db migrate` 都不替历史群打开开关。需要承接历史配置的环境，暂停群写入、完成 DDL 后，在恢复写入前按[目录运行手册](../../docs/bcsfuse-catalog.md)执行[独立回填 SQL](../../scripts/backfill_group_support_a2a.sql)：仅对该环境升级时已有的 `group_kind='normal' AND visibility='public'` 置 true，不按策略、生命周期、ID 或 Fuse 登记筛选。该操作不发目录通知；私有群、DM 和恢复写入后的新群仍默认 false。完成后不得重跑，以免覆盖管理员后续的 PATCH false。已执行旧版自动回填的库跳过，不改写其迁移记录或开关。

**地址限制。** 手工开启只接受 ASCII `[A-Za-z0-9_-]{1,64}` 的 ID（字节），原值和大小写不变；已 public 但 ID 不合格时返回管理面 400 `group_a2a_id_unsupported`。历史 public normal 的字段仍按上条回填；不合格 ID 保留原值，既不发布不可用 URL，也不猜测编码去操作旧源卡。依据见[现有 HTTP 转发](../../../gateway/src/gateway/community/adapters/web/_forward.py)。

群开放资格由入口配置及已提交的群数据决定：normal、public、supportA2A、ID 可寻址、记录 active、群状态 Active/Completed；不依赖目录回执或 Runner。

| 本地状态 | Card GET | 目录目标（通用 v2 启用时） |
| --- | --- | --- |
| 有效发布 | 200；展示更新不换基址 | 原 ID 的 HTTP Card，异步同步 |
| 关闭、隐藏、删除、生命周期不合格 | 404；新调用不得受理 | 在独占目录按群 ID 撤卡，无 LOCAL 回退 |
| 权威存储或快照解码故障 | 503，不能伪造 404 | 不 DELETE、不确认同步 |

## 4. 同一张 HTTP Card，两种读取身份

设 `G=/api/v1/collaboration/a2a/groups/{group_id}`。`GET G/agent-card.json` 是注册表/直接配置发现地址（§8.2），不是每群独占域名的 well-known 路径。支持 `Accept: application/json` 的现有 Card fetcher 和 `application/a2a+json` 客户端，按协商返回 JSON Card（`Vary: Accept`）。`supportedInterfaces[0].url` 为部署配置的**公共 HTTPS 基址 + G**，既不是 Card URL，也不是 `message:send` URL。不取请求 Host、转发头或用户提供的 URL。生产拒绝明文 HTTP（包括公网 HTTP）、内网/loopback、userinfo、query、fragment 或缺失基址。只有显式测试 profile 允许 loopback HTTP；TLS 可在外层 Gateway 终止。

读卡 application 服务把 store/core 结果翻译为 `PublishedGroup`、`NotPublished` 或 `DependencyUnavailable`；HTTP 和发布者不匹配 core 错误。`NotPublished` 表示权威判定（包括确认不存在）：HTTP 404、同步器按现有通知撤卡；`DependencyUnavailable`：HTTP 503、发布者重试。两个出口共用相同的类型化投影/编码器，仅发布展示名（缺失取 ID）、固定非敏感简介、`group.execute`、版本、`HTTP+JSON` / `1.0`、文本模式和 streaming；不声明 Bearer、安全方案或必需凭据。在 `capabilities.extensions` 分别声明必需 caller 扩展 U 和可选进展扩展 P，各有唯一 URI，`params.metadataSchema.$ref` 分别引用协议资产目录中的[调用方 Schema](../../assets/group-a2a/group-caller.v1.schema.json) 和[公开进展 Schema](../../assets/group-a2a/call-metadata.v1.schema.json) 的 `$id`；`documentationUrl` 指向部署的群接入说明。不把具体 caller 或本轮进展选项写进静态 Card。`streaming=true` 声明协议，不表示有 Runner；不支持 push、extended Card。不发群 context、成员、工作流、聊天历史、凭据或旧 required 扩展。目录写另含 `groupId`、`resource_type=group` 和完整 [labels](../../docs/catalog-labels.md)。

[通用 Fuse 源卡 GET](../../../bcsfuse/packages/search-core/src/search_core/adapters/http/cards.py) 是 operator 接口；目录保存和搜索索引就绪是两件事，目录 operator 身份也不是 A2A 调用身份。Gateway 的公开 Card 须通过 [HttpA2aCardFetcher](../../crates/external-clients/bcs-a2a-http/src/card_fetch.rs) 真实拉取和校验：识别该必需扩展的客户端无需 Bearer 就能选中接口；不识别的客户端不能选用。Card GET 本身无需激活扩展或传 caller。

## 5. A2A 操作、调用来源与公开进展

一期支持 [BCS 群调用方扩展 U](../../assets/group-a2a/group-caller.v1.md) 和[公开进展扩展 P](../../assets/group-a2a/call-metadata.v1.md)。每次操作必传 `{"caller":{"id":"order-service","name":"订单服务"}}`：`id` 必填，仅它区分来源；`name` 可省略，仅展示、不参与身份判等。对象的字符串字段不接受 null 或空白；不接受旧字符串版 caller。`caller.id` 可以是应用标识或 Bot 标识，不要求注册或 Bearer。同名 caller 不再按租户区分，也不要引入 `callerTenant`。A2A 标准字段 `tenant` 只用于所选 **目标 AgentInterface** 的路由：接口声明时按协议使用其值，未声明时省略；本期群 Card 不声明 tenant。扩展不消费、不覆盖此字段，业务身份中没有 tenant。

下表的 `U` 是扩展规范定义的完整版本 URI。六类操作均通过 `A2A-Extensions: U` 声明支持，**这个头传 URI，而非 caller 值**。请求级 `metadata` 与 `message.metadata` 不互为别名。

| 群操作 | caller 的唯一位置 |
| --- | --- |
| `POST /message:send`、`POST /message:stream`、`POST /tasks/{id}:cancel` | 请求级 `metadata[U].caller` |
| `GET /tasks`、`GET /tasks/{id}`、`POST /tasks/{id}:subscribe` | 这些操作没有标准的请求级 metadata；扩展规定 `BCS-Group-Caller-Params` HTTP 头传同一 JSON 对象，不另设 query 参数 |
| `GET /agent-card.json` | 不传扩展参数 |

缺少必需扩展协商返回 400 `ExtensionSupportRequiredError`；已协商但 caller 缺失、空白、类型错误、重复或同时使用多个载体，返回 400 `INVALID_ARGUMENT`。外层 Gateway 必须在把原始 header 列表转成字典前拒绝重复的 `BCS-Group-Caller-Params`（值相同也拒绝）；BCS 直连入口执行同一规则。`A2A-Extensions` 是可列多个 URI 的列表头，不受这个单值约束。不从顶层 `caller`、裸 query、消息正文或凭据推断调用方。请求示例和错误规则以扩展文档为准。

应用层的来源上下文为 `DeclaredCaller { id, name? }`，不是经验证的 principal，不转成受信 `GatewayCaller`。知道某个 caller 不证明请求来源，也不授予对 Task 的读写权。群管理、Fuse operator、Provider-admin 和既有 A2A 绑定的安全边界均不变；真实 Task 的鉴权和隔离留给后续专门方案。

**`includeProgress` 从一期支持。** 仅两种发送操作的请求级 `metadata.includeProgress` 接收严格布尔值，省略即 false；显式传 true 或 false 都要在 `A2A-Extensions` 中同时激活 P。响应回显实际激活的扩展，不激活 P 不影响 U。参数位置/例子见扩展文档。解析、校验、默认与向执行接缝透传归一期；未来在本轮首次成功受理时固定，下一轮可重选，查询或订阅不能修改。只控制经筛选的公开阶段消息；必要状态、最终结果/Artifact、错误、标准 `historyLength`/`returnImmediately` 和 SSE 保活不由它控制。没有执行器时 true/false 同样返回 503，不写任务或伪造进展。

**`contextId = Session.id`。** A2A 线上只用 `message.contextId`、`Task.contextId` 等标准字段，不新增 wire `sessionId` 或生成另一套 context ID。实际执行时首次无 `contextId` 才可新建 BCS Session，返回其原 ID；续轮取同一 Session，新一轮对应独立 `Task.id`。拒绝未知、不属于目标或不可接受的 context，不静默换 ID。按规范验证 task/context 引用的一致性。一期无执行器时只按原值透传可选 context 给接缝，不创建或查询真实 Session；503 不分配/返回 Task 或 context。二期的唯一 ID 来源是 BCS Session 创建用例（使用原生 `new_session_id`），持久化事实是 Session 仓库已提交的群 Session。#4285 的 `group_session_id`/`strict_sid` 不能另行生成、校验一个替代的对外 context。二期交接须用真实仓库重启读回：两轮返回同一条群 Session 的 ID、不同 Task.id；一期的 recorder 只验证传参和 wire，不证明此门槛已达成。

**HTTP 绑定。** 六类操作按 §5.3/§11.3；订阅只按 REST 绑定正文使用 `POST /tasks/{id}:subscribe`，不把 GET 注册成订阅/失败重试别名。同版 proto 的 Subscribe 方法 HTTP 注解写为 GET，与绑定正文不一致；消息模型服从 proto，HTTP 方法及错误表示服从相应绑定章节。群客户端发送 `A2A-Version: 1.0`，不支持的版本（含缺省解释为 0.3 时）返回标准版本错误。A2A 请求/响应优先 `application/a2a+json`；成功的流用 `text/event-stream` 和标准 `StreamResponse`，流未打开前的失败直接返回 HTTP 错误。操作/标准字段按官方模型传输，不用 BCS envelope；核心 Get/Cancel 返回 Task 本体，Send（有执行器时）返回 `SendMessageResponse`，List 返回 `ListTasksResponse`。不支持 Push 或扩展 Card 时按 §3.3.4 的能力错误应答，而非伪装支持。

### A2A 错误合同

[§5.4](https://a2a-protocol.org/v1.0.1/specification/#54-error-code-mappings) 定义标准错误的映射，[§11.6](https://a2a-protocol.org/v1.0.1/specification/#116-error-handling) 定义 HTTP 错误体：`error.code` 为 HTTP 数值，`status` 为状态名，`message` 为可公开描述，`details[]` 为带 `@type` 的结构。标准 A2A reason 使用 `google.rpc.ErrorInfo` 和 `a2a-protocol.org`；BCS 自定义 reason 使用独立域 `bcs.avernet.com`。不可只发字符串 code、只看 SDK 内部数值，或把普通服务故障冒充标准 `TaskNotFoundError`。

| 条件 | HTTP / status | ErrorInfo reason |
| --- | --- | --- |
| 缺 U；不支持 A2A 版本 | 400 / FAILED_PRECONDITION | `EXTENSION_SUPPORT_REQUIRED`；`VERSION_NOT_SUPPORTED`（标准） |
| 不支持的输入/输出模式；调用未提供的 push 能力；未支持的操作（含未声明 extended Card） | 400 / INVALID_ARGUMENT 或 FAILED_PRECONDITION（后两种） | `CONTENT_TYPE_NOT_SUPPORTED`；`PUSH_NOTIFICATION_NOT_SUPPORTED`；`UNSUPPORTED_OPERATION`（标准） |
| caller 或进展参数非法；使用 `includeProgress` 却未激活 P | 400 / INVALID_ARGUMENT | `INVALID_CALL_PARAMETERS`；`CALL_METADATA_NOT_ACTIVATED`（BCS） |
| 群未发布；执行器未配置；发布快照读取故障 | 404 / NOT_FOUND；503 / UNAVAILABLE；503 / UNAVAILABLE | `GROUP_NOT_PUBLISHED`；`GROUP_EXECUTION_NOT_CONFIGURED`；`PUBLICATION_UNAVAILABLE`（BCS） |
| 真实执行期：未知 Task；不可取消 Task | 404 / NOT_FOUND；400 / FAILED_PRECONDITION | `TASK_NOT_FOUND`；`TASK_NOT_CANCELABLE`（标准） |
| 真实执行期：context 忙/隔离/未知；同消息语义冲突/结果已清；同步等待超时 | 409 / ABORTED、400 / FAILED_PRECONDITION、404 / NOT_FOUND；400 / INVALID_ARGUMENT、404 / NOT_FOUND；504 / DEADLINE_EXCEEDED | `CONTEXT_BUSY`、`CONTEXT_UNAVAILABLE`、`CONTEXT_NOT_FOUND`；`MESSAGE_ID_CONFLICT`、`MESSAGE_RESULT_EXPIRED`；`SEND_WAIT_TIMEOUT`（沿用 #3979 的业务 reason） |

受理前的请求体上限按部署与 Gateway 对齐，超限返回 413，不占用 messageId；#3979 候选的 `CONTEXT_SOURCE_CONFLICT` 只在将来定义来源绑定且发生真实冲突时使用，不把展示名变化或自报来源当作可信归属。

一期对合法已发布群不区分 Bot/应用、不因无 token 返回 401/403；无执行器不写去重表/Session/Inbox、不发下游请求。错误示例：

```json
{"error":{"code":503,"status":"UNAVAILABLE","message":"Group execution is not configured","details":[{"@type":"type.googleapis.com/google.rpc.ErrorInfo","reason":"GROUP_EXECUTION_NOT_CONFIGURED","domain":"bcs.avernet.com"}]}}
```

## 6. Fuse 发布与升级

群写入提交后沿用 Agent/Group 原有的 v2 内存通知队列。worker 重新读取当前群：符合资格则 PUT HTTP Card；关闭、转私有或删除则按原 ID DELETE；读取故障不撤卡。开启与关闭不是同步目录事务。不提供断电重放、全量启动扫描、永久 ID 账本、部署代次或单独的 `serve` / `settle` 命令。部署必须隔离命名空间、确认旧卡归属，同 ID 不得跨资源类型复用。运维补发、撤旧目录和遗留卡处理见[目录运行手册](../../docs/bcsfuse-catalog.md)。

## 7. 验收

分别验证本地开关与权限、两方言历史回填及重复升级、通知触发的 PUT/DELETE、旧 LOCAL 卡替换、目录和公开投影一致、真实 Gateway 与 SDK 的协议错误，以及无执行器不创建工作。迁移不建任何新增 FSM 执行表或目录管理表。单测与本地端到端通过不等同生产部署。

## 8. 二期接入门槛（实现接口事实，2026-12-02 由 T7 核实）

本节是对实施计划二期接入门槛的接口事实回写：**记录设计门槛，不是已运行验收**。二期接入必须遵守以下从当前代码核实的事实。

- **唯一对外 context ID 分配方**：BCS Session 创建用例（`crates/services/bcs-session/src/application/sessionmanagementserviceimpl_2.rs` 的无 `session_id` 分支）调用 `bcs_service_api::core::session::new_session_id(&group_id)`，在 `bcs_group_sessions` 与 Session repo 已提交后返回原 ID。
- **原生生成器的 ID 边界**（`crates/contracts/bcs-domain/src/group_id.rs` + `crates/service-api/bcs-service-api/src/core/session.rs`）：`new_session_id` 拒绝 **超过 55 个字符** 的 group_id（`MAX_GENERATED_GROUP_ID_CHARS = 55`，按 `chars().count()` 判定），生成形状 `{group_id}:{8 位十六进制}`，并在 `MAX_SESSION_ID_CHARS = 128` 以内校验。而一期可公开的 Group ID 允许 `[A-Za-z0-9_-]{1,64}` 字节——**56..64 字符的合格公开 ID 生成不出原生 Session.id**。二期接入门槛必须包含 55/56/64 边界：要么 BCS Session 所有者在原生 128 字符容量内扩展生成器覆盖该范围并验证全部消费者，要么该 ID 区间不启用真实执行；不可截断、另发 Sid 或修改已发布 URL。
- **#4285 的 Sid 不可当对外 context**（`6b95acbe2b` 的 `crates/application/bcs-app-dist-gateway/src/identity.rs`）：`group_session_id(scope, group, message, shard)` 从 `("group_a2a:v1", tenant, principal, group, message)` 哈希派生 `s{shard:04}.g{8hex}` 形状的自己的 Sid；续轮在 `group_gateway.rs::strict_sid` 只放行来源判定为 GroupA2a 的 Sid。**该内部 Sid 与既有 BCS Session.id 既不同形也不同源**：接入时必须改执行端的来源判定/分片寻址以消费已提交的原生 Session.id，不得把替换服务返回的内部 Sid 当作对外 context，不另发对外 ID，不旁路权限检查。
- **真实存储验收（二期跑分时的必须项）**：第一轮不传 context，查到且仅查到返回 ID 对应的一条群 Session；清进程缓存/重启后携同 ID 与新 messageId 再受理，只增新 Task，两轮 Task 均引用该行；原消息重试不多建 Session/Task；错误群或未知 ID 不建替代记录。Session 受理失败/丢回包的恢复与专门权限方案的验证结果须独立记录；**无此证据不得用 recorder 用例证明可接生产 FSM**。
- **一期 recorder 只证明接缝**：传参（caller/includeProgress/操作）、两轮同 context 不同 Task 的 wire 投影、拒绝 context 不换 ID、替换不改开关/目录，以及不合成 tenant 或 Bot 身份。以上已在一期实现与测试中交付；它们不构成身份验证、访问隔离或执行证据。
