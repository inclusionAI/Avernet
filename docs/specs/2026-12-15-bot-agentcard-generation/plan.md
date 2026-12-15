# 改造计划

状态：Draft，全部实现步骤尚未执行。需求与已确认决策以 [spec](spec.md) 为准；验证清单见 [tasks](tasks.md)。

## 1. 实施前置

1. 落实已确认的 spec D1/D2：维护 revision、允许自动时间戳，每次重建并覆盖 Card；不再新增旧 Card 来源／内容判断。
2. 按 spec §8 落实 AgentCard 管理路径、token 推导 Provider 及 V1 envelope；按已确认 D4 排除 switch-bot（含补注册分支）；显式 Card 来源优先级按已确认 D5 执行。Backend 能力来源与接线交由另一会话，不作为本次 BCS 实施前置。
3. 更新实施分支的代码基线，复查本计划中的源文件是否移动；本次文档基线为 `98cc1a44684a`，不是实施时永远最新的分支。
4. 核对内部宿主 PRE／PROD 的 URL 注入与 Fuse v2 配置。地址值属于部署配置，公共代码使用注入值，测试使用 fake。
5. 实施和回归继续在专用 worktree 完成，不修改主工作目录的既有 WIP。

## 2. 实施切片

### P1：共享读取兼容、模板和校验

- 提取／复用纯 bot_info 读取兼容函数：对象文本、字符串包裹对象文本，最多解包一次，不做任何持久化。
- 明确 missing／null 简介与损坏 JSON／非法类型的区别；模板字段按 spec 映射。
- 将 Card.description 的管理校验及共享 projection 改为必填字符串、允许空；同步相邻读取／发布校验与测试。
- 通过已有配置体系向 builder 注入解析后的 RPC URL，不在 core 读 env 或硬编码公司域名。
- 复用现有 BCS interface policy，不另写独立的 interface 重排／替换逻辑。
- 原生 Card、skill.description 等其他校验不顺手放宽。

### P2：窄写入契约与数据库实现

- 在既有 outbound repo port 增加表达 Card-document-only 写入语义的窄方法，不能让调用者传一整行陈旧状态。
- 明确输入为目标身份、Provider／环境边界、当前业务资料快照或受保护读取、生成的 Card 及既有 revision CAS 条件；不要求解析旧 Card。
- MySQL／SQLite／Memory 的相同业务语义都要覆盖；缓存失效遵循已有 store 实现。
- 回刷单条在短事务中完成读取校验与写入，或采用等价 CAS；Provider 转移／软删除／资料更新不能在检查后被无条件覆盖。
- 不能只锁住回刷线程而忽略旧 Card writer：旧 writer 在回刷前读取 revision 后提交的场景必须由 D1 方案识别。
- 不调用 synchronize_card_projection；禁止任何 bot_info／labels／状态／URL 副作用。
- 相同内容也写入并递增 revision；零影响行检查并发／生命周期条件，不作为内容相同成功处理。每次提交均发异步通知。

### P3：BCS 正常创建／修改接线（Backend 外部协作）

- 本次不修改 Backend。向另一会话交付两个 BCS 入口的字段契约与请求样本，由其实施能力判断／client 参数及测试；本次用旧 payload 验证 BCS 向后兼容。
- BCS 两个 HTTP DTO、application command、core 方法传播同一个含义；不把 HTTP DTO 引入 core。switch-bot 不增加该参数或模板生成逻辑，保留其现有行为。
- Provider 注册先沿用显式 agent_card／agent_card_url 来源选择。有来源则忽略 is_support_a2a，走原生 Card 流程，不调用模板 builder；只有无显式来源且 true 才生成。显式来源非法／URL 获取失败不能回退到模板，原来源互斥校验保留。
- 未选择显式 Card 来源且 true 时，将 Bot 业务资料变更与 Card 生成组合在已有事务能力内；不使用两次 REST 调用拼成功。
- 核对当前 profile 更新的“已有 Card 时保留 name”分支，确保 true 的资料更新不会留下旧名称。
- 保留既有注册重放／幂等约束；true 的重放若承诺模板维护，必须在正确权限下完成，不能把冲突当普通覆盖。
- false／省略、纯状态修改不触发模板生成／删除；显式来源仍可按原生管理契约写 Card，不受该开关控制。
- 卡片构造必须读取最终合并后的资料，而不是把未传的 summary 误当作显式清空。

### P4：AgentCard 管理链路批量回刷用例及 HTTP

- 在 `bcs-api-http` 的 V1 A2A 管理路由增加 `POST /api/v1/collaboration/a2a/agents/agent-card:backfill`；单独 handler 复用其 body/Bearer/error/envelope 边界，通过 A2aService facade 调用新增管理用例，不挂 Provider Bot legacy router。
- 只从有效 provider_admin token 推导 Provider。保留禁用检查，不要求 StaticBearer、slug、default_owner 或已有有效 Card；不复用会限制 Gateway 或读取旧 Card 的目标 helper。
- adapter 只做协议翻译；认证／目标范围与窄字段更新走既有 application/core 分层。
- 服务层做 1..=1000 输入限制和串行编排；非法批次先拒绝，运行中单条失败继续。
- 每 10 个输入项（含失败／重复／相同内容写入）暂停 500ms，事务释放后暂停。
- 使用 P1 和 P2；成功提交后通知既有 CatalogChangePort；不等待 Fuse worker。
- 返回有序 DB 结果，错误不泄露其他 Provider 的存在性或凭证。
- 不新增任务表、后台调度、分布式锁、集群限流、全表扫描或可任意调高的 QPS 参数。

### P5：Fuse v2-only 与状态同步

- 修正部署级版本默认值和校验；启用 Fuse 时 v1 配置明确拒绝，无请求级 fallback。
- 审计 bootstrap catalog/lifecycle/resource builders、旧 visibility/offline 入口与发现／推荐客户端，确保没有残留 v1 运行分支。
- 同一部署所有相关 core 使用同一实际被消费的队列，特别是 TeamClaw 内部宿主装配，不仅验证 standalone server。宿主需要升级公共依赖、提供模板配置、验证 Provider admin REST 入口并发布；它不是新的独立管理服务。
- 保持完整 Card 原样发布（既有控制面 name 优先规则除外）、无 Card 基础投影、系统标签合并及 GroupCard 语义。
- 状态变化触发重读最新状态后发布；worker 使用当前 DB，不携带旧请求快照覆盖标签。
- v2 DELETE 保留在既有删除路径；不因开关 false／空 description／普通可见性变化新增删除。

### P6：文档、回归和交付证据

- 同步 BCS 请求契约、供 Backend 另一会话使用的交接说明、Card 空简介契约、配置说明和 AgentCard 回刷文档。
- 契约测试覆盖 HTTP DTO 与 Service API，存储 conformance 覆盖真实数据库语义；不只写模板单测。
- 按根 AGENTS 和 BCS 规则运行受影响 BCS／Fusion 测试、架构检查和 Singlebox 门禁；本次请求兼容测试不依赖 Backend 改码，Backend 自身测试由另一会话执行。
- 单独记录源码、局部单测、完整 CI、宿主集成与线上版本，不用其中一层证明其他层。

## 3. 预计修改点（导航，不是预先承诺的文件清单）

| 边界 | 当前入口 |
| --- | --- |
| Backend 请求构造（只读交接，不在本次改动范围） | `apps/backend/src/agentclaw/community/core/bot_management/services/bcn_service.py` |
| Backend 创建／资料修改调用（只读交接） | 同目录 `bot_service.py`，以及实际委托到它的引擎调用链 |
| Backend 身份复用（只读交接） | `core/bot_management/bcn_identity.py`；不改身份算法 |
| BCS HTTP 协议 | `apps/bcs/crates/contracts/bcs-protocol/src/http/onboard.rs`、`provider.rs` |
| BCS HTTP adapter | `apps/bcs/crates/adapters/http/bcs-http/src/routes/onboard.rs`、`providers/`；新回刷在 `apps/bcs/crates/adapters/http/bcs-api-http/src/v1/a2a/` |
| inbound/core/outbound 契约 | `apps/bcs/crates/service-api/bcs-service-api/`，已有 Bot onboarding、Provider、A2A 管理边界 |
| 模板／解包／用例 | 现有 `services/bcs-bot` 及相应 application crate；按职责拆分小文件 |
| 描述校验 | `contracts/bcs-domain/src/a2a_management.rs`、`service-api/bcs-service-api/src/types/a2a_card_projection.rs` |
| 窄字段存储与缓存 | `services/bcs-bot-store/src/a2a.rs`、既有 provider/profile store 和 conformance 测试 |
| 标签读取兼容 | `service-api/bcs-service-api/src/types/catalog_labels.rs`；优先复用已有 NULL 行为 |
| Fuse 投影／队列 | `services/bcs-fusion/src/core/card_sync.rs` |
| v2 客户端／配置／装配 | `external-clients/bcs-fuse-client`、`service-api/bcs-config-api/src/bcsfuse.rs`、`bootstrap/bcs/src/server/` 和 `http_adapter.rs` |

不在本 spec 中建立新通用框架、不为便于测试扩大 optional 类型、不全局格式化 BCS。新增／修改源文件遵守 1000 行上限，接近上限按职责拆分。

## 4. 数据库与压力预算

- 每条回刷：目标范围内一次受保护读取 + 至多一次 Card UPDATE + 单条提交；具体 provider/token/cache 查询按实现核算，不把“调用一次 repo”假定为“一次 SQL”。
- 模板生成不需要远端请求，不抓 agent_card_url，不抓取引擎能力。
- 不逐条读取整套 Provider／全表扫描；只查询所需字段，不查询 token／整个凭证配置。
- 1000 条时约 1000 次目标读取和至多 1000 次 Card 写入，另计鉴权、事务和独立 Fuse worker 的重读；以 query-count 测试给出真实值。
- 100 次 500ms 暂停共 50 秒；不持锁暂停。单次请求最大并行条数为 1。
- 服务端串行不等于 Fuse 全局限流，也不保证多请求／多副本总 QPS；这是用户明确接受的范围，不扩展集群协调。
- 取消／重试／数据库持续故障测试需要证明无忙循环、无无限重试、无事务跨条目持有。

## 5. 发布与历史回刷顺序（后续执行需授权）

1. 按已确认 D1/D2 完成回归，确认接口契约和配置；先确保目标 Fuse v2 服务及其消费接口可用。
2. 发布 BCS 的空简介兼容、模板／窄存储、回刷接口和 v2-only 装配；尚未升级的 Backend 省略 flag 仍为 false。
3. 另一会话交付并发布 Backend 接线，仅对明确支持 A2A 的资料调用传 true；联合验证 PRE 的正常创建／修改和状态单独更新。
4. 由运营／调用方准备同 Provider、支持 A2A 的完整 bot_uuid 名单；先小批，再最多 1000 一批。
5. 以回刷响应判定 DB 成败；Fuse 异步健康通过既有日志／监控单独观察，不能把它增加到响应等待中。
6. PROD 需要独立版本／配置确认与执行授权，不把 PRE 成功推广为 PROD 已发布。

回退首先停止新的 true 调用和回刷，不自动删除已有 Card、不反向清洗 bot_info、不把新流程退回 v1。旧版本可能拒绝空 description，因此回滚二进制前需验证已写入 Card 的读取兼容；不能把简单回滚当无条件安全措施。

## 6. 本次文档交付验证

只计划进行 Markdown 链接、JSON 示例、任务一致性、文档差异检查。未运行代码测试／CI，未调用回刷接口、未修改数据库。实际文档检查结果在最终交付回复记录，不提前填“全部通过”。
