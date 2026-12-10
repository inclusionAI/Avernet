# 单向关系实施与验收进度

以 [spec.md](spec.md) §0、§7.1 和 [REST 契约](directed-rest-api.md) 为准。
数据处置与第二期不在本实现包中；严格好友读和原子 Connect 已由 dev 提供，不再作为本任务待开发项。

## 当前清单（2026-12-10；核对基线 45c01f10bc）

此节是当前执行入口；下方按日期保留的运行结果是历史证据，不代表新工作树或最终提交已完整验收。

- [x] directed HTTP/application/Core/repo、default/边同事务、独立日志上下文及 trace 贯通已有实现。
- [x] dev 已有严格双边好友读、原子 Connect 创建/审批/删除、旧持久化链退役；不重复重构。
- [x] 删除语义已确认：单向状态好友 DELETE 也撤销剩余单边。spec 状态机、旧库存清单和 REST 组合语义已更新。
- [x] 本轮新增 `bcs/tests/directed_friend_interop.rs`：4 个真实 HTTP→应用/Core→SQLite 测试通过（单边删除覆盖 2 个方向 × 2 个调用端）。Provider-admin 采用真实内存 Provider 认证，好友 Principal ingress 是测试夹具；不是完整 server/bootstrap/迁移验收。
- [x] 同样的关键组合断言加入既有 Singlebox directed 故事，包括真实签名 Principal 下的 Owner 删除；保留原鉴权/退役/清理断言。
- [ ] 新增 Singlebox 故事的真实运行、最终提交的全量 unit/架构/Singlebox gate 与 artifact verifier，执行说明见 [acceptance.md](acceptance.md)。本轮未启动全量栈。
- [ ] 最终提交的真实 MySQL 事务/完整迁移链验证；历史旧 head 的结果不可替代。
- [ ] L1 与 Connect writer 交错的额外并发验证；当前四个组合测试是顺序行为回归，不冒充跨 writer 并发证明。
- [ ] 另一会话的目标环境数据处置与联合发布证据交接。

### 本轮实际验证边界

在 `45c01f10bc + 本轮工作树改动` 上执行，不是一个已提交的新 head：

- HTTP interop 4/4 + 既有 friend trace 集成 3/3，同一次 Cargo 命令通过；日志 `/tmp/pr4987-interop-and-trace.log`。
- 日志边界 gate 通过，6 个负向控制测试通过；Python live 故事语法检查通过。
- 工作树新增行凭据扫描 0 命中，Markdown 本地链接检查通过，`git diff --check` 通过；新增/修改 Rust/Python 源文件均不超过 1,000 行。
- 未执行新增 live 故事、完整 Singlebox、真实 MySQL、全 workspace coverage 或部署；未提交/推送本轮改动，不宣称远端 CI 已通过。

### 后续功能，不混入本期验收缺口

双边 REST、方向批量/四态查询、授权入出度列表、方向性 A2A/群/Session 政策、admission 兼容及其余直接 SQL writer 的日志覆盖仍需分别推进；部分政策待确认。跨 Provider/持久化审计/MQ 属第二期。不能把这些都归为当前单向管理 PR 漏实现。

### 跨接口回归矩阵

| 操作序列 | 必须断言 | 当前证据 |
|---|---|---|
| PUT A→B | A→B=true、反向=false，双方好友列表均无对方 | 新 HTTP 集成通过；live 故事待执行 |
| 再 PUT B→A | 两方向=true，双方列表各一项，不生成审批记录 | 同上 |
| 重复 PUT 两方向 | unchanged，不重复列表/审批记录 | HTTP 集成通过 |
| Both 后单向 revoke，再恢复 | 剩余反向=true、列表无好友；恢复后双方重新显示 | HTTP 集成通过；live 故事待执行 |
| 单向时好友 DELETE | 任一方向、任一端调用均能清除；重复 deleted=false，其它对端不受影响 | HTTP 集成四组合通过；live Owner 四组合待执行 |
| Both 时好友 DELETE | 两条同时撤销，双方列表消失 | HTTP 集成通过；live 故事待执行 |
| 单向后申请/批准/撤销/旧批准重放 | pending 不提前补边；批准形成 Both；重放不恢复撤销方向 | HTTP 集成通过 |

## 历史实现与验收记录

保留下列证据用于追溯，不将历史勾选/旧版本的通过率解释为本轮最终 head 的验收状态。

## 已落地的代码

- [x] Provider-admin 应用鉴权、Bot-only core 校验、独立单向 repo 契约。
- [x] GET / PUT / POST revoke 路由及 SQL bootstrap 装配；服务端环境、不暴露 edge_id。
- [x] default 缺失补建与边写入同事务，稳定 Bot 锁顺序、事务内状态守卫和有界冲突重试。
- [x] GET/revoke 不补 default；退役可查可撤、不可新增/恢复；不改变其它授权或反向边。
- [x] 独立 text 输出 edge-grants.log：业务结果与 DAL 提交事实；新 directed 入口继承统一 tracing 的 traceId（原本地生成兜底已在下述修订中移除）；旧好友路径的入口 trace 传播补充见本文件末尾。
- [x] singlebox 定向故事进入 runner 和 HTTP 覆盖清单；正反操作独立断言、失败也清理自建资源。

## 当前证据（2026-12-08，工作树结果，不代表远端 CI）

- 组件及 BCS 二进制编译通过。
- 定向存储测试 13/13：闭环、默认值保持、原子回滚、非法行、环境/Provider、退役、并发首次建立、退役竞争、不同来源共用 default、PUT/revoke 两种初态交错、两端分别退役及非法引用/策略；新增已有 default 时写边失败保持其完整原记录的反例。
- DAL 日志测试 3/3：失败不冒充提交、trace 贯通、日志写失败不撤销 DB 成功、提交回复丢失不重放且不谎报已提交。
- 应用鉴权测试 1/1；HTTP 契约测试 3/3（当时包含本地 trace 生成断言；该行为及断言已在下述修订中纠正）。
- HTTP endpoint 覆盖清单测试 7/7；这不是完整端点覆盖率报告。
- BCS 日志配置/输出回归 25/25，包括独立 text 输出注册、目标隔离和旧日志兼容。
- 独立 singlebox 实例上定向故事通过 63 个断言，结尾关系无有效授权、测试 Bot 已退役、Provider 已禁用。
- 独立故事运行后实际 text 日志核对：业务/DAL trace 对应，无 Authorization/Provider token 字段。
- 首轮退役因缺少 BCSFuse 而失败，测试正确报告清理失败；补齐真实 BCSFuse/Qdrant 后，先前 3 个测试 Bot 已通过正常 API 补清理。不得用忽略清理错误替代通过。

### 完整 gate 与新增反例（不冒充全绿）

- 受影响三个 crate 最新复跑：597 passed / 0 failed / 3 ignored（含新增 4 个存储测试和 1 个提交不确定性日志测试）；3 组 doctest 均为 0 用例、执行成功。定向存储/日志为 15/15。
- 正式 internal OpenAPI：43 个 operation 校验通过，相关契约测试 10/10；Gateway 生成产物未扩大同步，避免夹带既存接口漂移。
- 统一 Singlebox round3：Backend acceptance 通过；BCS shared stories 1109 passed / 3 failed；新增 directed 故事 63 断言通过且自建资源清理通过。
- round3 覆盖：运行时行 113325/182523（62.09%）；方法 13685/24501（55.85%，未达 56%）；HTTP 181/181；CLI 67/67；本次变更行 336/374（89.84%）。artifact verifier 如实失败，不以产物存在替代通过。
- 失败分析：状态机已完成时 cancel 返回原终态，而旧故事仍强制 aborted，导致两个断言失败；已修正测试以匹配现有幂等终态语义，不改运行时。Caller SSE close 日志检查超时；发现宿主继承 RUST_LOG=warn，下一轮明确设 info，保留日志断言。独立 gRPC companion 启动超时，单独原样复跑通过 247 项 HTTP 检查；未修改超时或降级检查。
- 新增 PUT/revoke 交错测试暴露事务 guard 无行时返回 InvalidInput 未重试；已按现有 authority management 约定纳入最多 3 次本地回滚重试。Timeout/backend 未纳入；提交回复丢失测试证明只执行一次且返回错误。
- round3 指标对应此重试修正之前的生产源码，不能冒充最终版本；round4 已在新输出目录重跑最新版本完整 gate，阈值不变（结果如下）。
- 前两轮分别因客户端端口不一致、复用旧端口的 OpenClaw profile 失败，不作为有效覆盖证据。

### round4 实际结果

- Backend acceptance：76 + 5 用例通过。BCS shared stories：1111 passed / 1 failed（runner Total 1113，含未计入 pass/fail 的跳过项）；三个 companion 均成功。directed 故事仍为 63 断言和清理均通过。
- 唯一失败为 `bcs-worker-e2e` 链接时 `errno=28 / No space left on device`；没有把它记作通过或删掉其门禁。
- 最终报告：行覆盖 99515/182523（54.52%），方法 12098/24501（49.38%），均未达全局门槛；HTTP 181/181、CLI 67/67、变更行 336/374（89.84%）。缺少 Worker 生产者的报告不等于完整覆盖验收；artifact verifier 正确报失败。
- 测试 runner 结束后自动释放原始覆盖文件，磁盘回升；单独补跑失败 Worker 已通过 24 项检查，核实链接失败为环境问题。没有手工清理 Rust target 或其它 worktree。

### 最新完整运行 directed-final-2

- `directed-final` 中途终止，无最终结论；恢复本任务独立运行时后执行 `directed-final-2`，基线仍为 `c49b5d46619f59dae1a1c559f442aee5a9a9fb85`，显式 INFO 日志。
- Backend acceptance 76 + 5 通过。BCS shared stories **1107 passed / 5 failed**（Total 1113，含一个未计入 pass/fail 的项）；Caller/OAuth/Cell companion 成功。
- 五项失败：chat-final coordination 等待 manager session-context 超时且清理 BrokenPipe；recent-activity 的 Group 排序断言；queued cancellation 等待 driver lane 占用超时；queued target failures 等待健康接收者超时；manager-worker task handles 等待状态失败。前三项并不是完整失败清单。
- 运行时行覆盖 112992/182523（61.91%，通过）；方法 13649/24501（55.71%，未达 56%）；HTTP 180/181（99.45%，缺 `POST /tasks/dispatch`）；CLI 67/67；本次变更行 336/374（89.84%，通过）。artifact verifier 退出失败，未修改阈值或删用例。
- 新 directed 故事 **63 个正向/逆向断言通过，清理通过**。只读核实本轮 SQLite：3/3 Bot 退役、2/2 边 revoked、2/2 Provider disabled；保留生命周期历史，不冒充物理删除。48 条实际业务/DAL text 日志均带 traceId，未发现 Authorization/Bearer/Provider token 字段。
- 失败发生在既有非 directed 故事，但尚未做相同基线的反事实运行，不能认定为与变更无关。暂不扩改这些生产功能，也不将定向 PASS 等同全量通过。
- 产物：`singlebox/.dependencies/coverage/directed-final-2/reports/summary.json`、`artifact-verification.log`、`fixture-and-failure-readback.json`、`directed-log-readback.txt`。这些是本地忽略产物，不提交日志或数据库。

### 最终定向存储与真实 MySQL 验证

- 最新定向存储 **13/13**、DAL 日志 **3/3**；新增已有 default 时 INSERT 失败不改变原 profile，退役竞争明确断言 Forbidden。此前三个 crate 的 597/0/3 是当时的整组结果，不把单独新增用例拼成一次新的全量结果。
- **真实 MySQL 8.0.46：1/1 集成测试通过**，在空的独立测试库应用现有完整迁移链，再验证原子回滚、default 保持、方向、退役、非法行与并发建立/撤销；不以 SQLite 或静态编译代替。
- 使用官方 ARM 镜像，所有下载 blob 已核对 SHA256；本任务的临时 MySQL 容器及匿名数据卷验证后已删除。凭据未进入源码或命令输出。
- MySQL 结果及镜像 ID 保存在 `directed-final-2/mysql-verification.json`，执行日志在 `singlebox/.dependencies/coverage/directed-mysql-final.log`。

## 尚未完成的验收

- [x] 受影响模块及日志配置回归；补充测试后的最新三 crate 复跑通过。
- [ ] 本轮日志修复后的统一 Singlebox 完整 gate 及 artifact verifier：尚未重跑。更新 PR 时复核到历史 `directed-final-3/reports/summary.json` 为 passed（行 62.23%、方法 56.04%、HTTP/CLI 100%），且修改前 head `3959ecadbb` 的远端 Singlebox 检查通过；这不等于本轮新 head 的验收。以上 final-2 失败记录保留为历史证据。
- [x] 目标数据库方言的事务/并发验证：真实 MySQL 8.0.46 完整迁移链 + 集成测试 1/1 通过。
- [x] 最终工作树 diff/凭据/源码行数复核：`git diff --check` 通过，新增行扫描 0 凭据发现，36 个修改源码文件均不超过 1,000 行；Shell 故事拆分回归再次通过 14/14。
- [ ] 运行时最终收尾：Singlebox 服务已由 runner 停止、MySQL 容器和匿名卷已删除；本任务 Qdrant/Colima 保留供后续失败复核，尚未宣称全部释放。

## 重要实现边界

SQL bootstrap 已装配；legacy memory-only bootstrap 暂无这个原子 store，接口未装配时显式 500，不返回假成功。
底层日志当前覆盖新单向事务，以及共享 DbEdgeGrantStore 的 upsert、单条/关系撤销。
其它 authority/lifecycle 直接 SQL 不自动经过该边界，尚不能宣称全表所有 writer 完整覆盖；按 spec 与另一会话交接实际 writer 清单。

正式开放单向写入仍依赖另一会话的数据处置和门禁切换验收。

### DAL writer 覆盖清单

以下为当前工作树静态 SQL 写入点盘点，不代表数据库外部写入的 CDC：

| 写入点（相对 `crates/services/`） | 本次 edge-grants.log 覆盖 |
|---|---|
| `bcs-edge-permission-store/src/directed/transaction.rs`（由 directed store 事务提交出口记录） | 新建、恢复、撤销及无变化；提交失败不输出已提交成功 |
| `bcs-edge-permission-store/src/edge_grants.rs` | insert_grant、revoke_grant、revoke_friend_relation；shared upsert/无前态 revoke 为 unknown，关系删除只记实际 revoked |
| `bcs-edge-permission-store/src/requests.rs` | create_connect_requests、decide_connect：成功获胜提交后每条审批边记录；pending/拒绝/取消/重放不伪造变更 |
| `bcs-edge-permission-store/src/authority/{lifecycle,managers,ownership_sync,transfers}.rs` | 不自动经过上述边界；交后续 writer 统一，不声明已覆盖 |
| `bcs-bot-store/src/{bot_provider_reactivation,ownership_managers}.rs` | 不自动经过上述边界，含物理 DELETE；交后续统一，不漏计为“无需日志” |

修正既存状态机故事的终态断言时，将超长 `stories.sh` 的 Provider/协作工作流部分原样抽入
`stories_provider_collaboration.sh`，两文件均低于 1,000 行；只改变 cancel 的错误预期，未修改生产运行时。


## PR #4987 日志反馈处置（2026-12-10）

按 2026-12-09 sidechat 的确认范围实施，不改关系/审批语义，不修改部署：

- [x] 两组 V1 好友入口与 legacy create/accept/reject 传递 HTTP request_id 和可信 User/Bot 主体到 shared DAL；User 代 Bot 操作仍记录 User，不用目标 Provider 归属补调用者。
- [x] directed 业务/DAL 日志使用 providerId、actor_id、caller_type；同步日志测试、字段定义及查询示例，不保留 provider_id 日志别名（数据库/API 同名字段不变）。
- [x] 保持 shared writer unknown / revoked / none 语义，不靠 affected_rows 猜 UPSERT outcome。
- [x] 保持专用日志路由，补充实际 logging output 路径说明；不增加 console 开关。
- [x] 原延期 P2：2026-12-10 用户追加要求后，已补齐旧好友路径的入口 traceId → 异步日志上下文 → DAL；未更改网络 tracing/采样，也不生成或伪造 trace。
- 追加 trace 修复前的验证：经用户授权清理本 worktree 的 Rust target 后，以 stable Rust、关闭 debug info/incremental 重新构建，九组定向测试 **72/72** 通过，另行 `cargo test --locked -j 4 -p bcs --lib logging::` 日志路由回归 **25/25** 通过。覆盖 HTTP request ID、可信 User/Bot/Provider、真实 ConnectService + SQLite 写链路、并发/取消/无上下文、失败路径和敏感字段不泄露。
- 架构检查：port purity、forbidden symbols、store boundaries、observability dependencies 四项通过；import rules（LINT-1）仍失败，86 个不同命中源码行均原样存在于本轮起始 HEAD `3959ecadbbdbf32dec03ef6f46b3a04ddd46cbd3`，没有新增命中。不将此描述为完整架构 gate 通过，也不扩大修改既有违规。
- 本轮未重跑统一 singlebox 全量 gate、真实 MySQL 集成或线上验证；历史全量 gate 的未完成项仍保留，不以本轮定向 PASS 代替。以上是本地验证记录，不代表远端 CI 或部署完成；未修改部署或远端观测配置。

说明：[日志字段、查询与观测口径](../../docs/observability/edge-grant-logging.md)。

### 追加：旧好友 traceId 贯通（2026-12-10）

- 保留的 V1 friend-connections 路由与 legacy create/accept/reject 传递可信 `HttpServerTraceId`，DAL 优先入口 ID、其次原有 ambient correlation、最后 missing。上下文仅携带字符串快照，不保存 SDK span/provider，不影响其它业务 tracing。
- 不增加 SQL/网络/身份查询：每次操作新增数据库往返与读写行数均为 0；只在既有上下文中增加一个可选 trace ID。
- 新增 HTTP → 真实应用 facade → DbConnectService → SQLite DAL 集成测试：覆盖 extension-only、NetworkTracer 入口、无 trace 三种装配，好友申请/审批/自动批准/撤销，以及拒绝/取消不伪造边变更日志。
- 最新验证：同一次命令重跑十组定向测试 **76/76** 通过（含上述 HTTP→DAL 集成 3/3、shared writer 3/3）；另行日志路由 **25/25**、真实 server tracing 回归 **5/5** 通过。验证入口 trace 优先、ambient 回退、无上下文 missing、并发隔离、嵌套/错误/取消恢复，原始 trace header 不冒充入口 ID。
- 架构四项再次通过；LINT-1 的 86 个命中逐条复核仍全部原样存在于起始 HEAD，无新增命中。tracked + untracked 新增行凭据扫描 0 发现；diff check 通过；本次累计 20 个新增/修改 Rust 文件均不超过 1,000 行（最大 629）。
- 未重跑全量 Singlebox、真实 MySQL 或线上验证；本节仅记录本地验证，不代表远端 CI 或部署完成。

## 2026-12-10 架构复核与日志上下文隔离

详见 [architecture-review.md](architecture-review.md)。旧章节的结果保留为历史证据，
不能冒充 rebase 后的新版本 Singlebox/部署结果。

- 日志 scope 和隔离测试移入 Tokio-only `bcs-edge-log-context`，Service API 不再导出
  `types::edge_log`，也不依赖此 crate。
- 移除新 Directed application/Core/repo command 中纯日志用途的 request/trace ID；
  Provider 身份仍通过显式业务参数完成授权校验，绝不从日志上下文取授权依据。
- `DirectedEdgeManagement` 移入 `bcs-app-directed-edge`，Core 仅校验并调用 repo。
- 新增三层集中 conformance harness/实现测试；新业务契约对应 Service API 10.1.0
  的 minor 升级与 propagation 文档，日志本身不扩大业务契约。
- 保留新 dev 的严格好友查询、原子 Connect 和旧路由/镜像移除。日志适配到当前
  request-store 事务提交点，不恢复已删接口，不增加 SQL/身份反查或业务重试。
- 新增日志依赖/分层门禁和 6 个负向控制测试；不新增 waiver，不扩 baseline。

### 本轮本地验证

- 四个服务/存储/日志 crate 全套：269 passed，0 failed，4 ignored；doctest 通过。
  4 个 ignored 为需独立空数据库的真实 MySQL 用例，本轮没有运行。
- `bcs-api-http` + `bcs-http` 两 crate 全套：1176 passed，0 failed；doctest 通过。
- HTTP → 真实应用 → Connect → SQLite 日志贯通：3/3。
- bootstrap 日志路由回归：25/25；server tracing 回归：5/5。
- OpenAPI / dump / endpoint inventory：17/17；新增架构门禁负向测试：6/6。
- 新增边界检查、port purity、forbidden symbols、store boundaries、observability 和
  caller identity 依赖检查通过；agent docs 检查通过。
- 全局 import gate 仍有 86 个既有源码命中；逐条对照 fetched dev，新增为零。
  dependency gate 的三条违例也存在于 dev：protocol→domain、service-api→config-api/
  storage-api。本轮不修改这些无关依赖，不声称全局架构全绿。
- 完整 arch-check 尝试运行；其 R25 discovery 会触发 workspace-wide 构建，且扫描已
  报告大量既有 conformance 缺口。为避免继续扩大构建磁盘占用，终止该全量尝试，保留
  原始结果；本 PR 新增三层契约的集中 harness 已补齐且执行通过。
- 全量 Singlebox、新 head 远端 CI、真实 MySQL和部署未在上述本地结果中冒充通过。

### 修订：directed 不再伪造入口 traceId（2026-12-10）

- 删除 directed 专属 `with_directed_trace`，复用 V1 公共响应 middleware；真实入口 ID 原样传到响应和日志上下文，无 ID 时响应省略 `traceId`、日志上下文保持 None，继续使用已有 `request_id` 关联。
- 不改公共 tracing/provider/采样/传播策略，不增加数据库或网络访问。
- HTTP 回归覆盖 GET/PUT/revoke 的真实 ID 继承，以及无入口 ID 的成功/认证失败、原始 trace header 不冒充可信 ID、request_id 保留。
- 本轮定向回归：directed HTTP 3/3、friendship HTTP 16/16、A2A HTTP 8/8；日志边界 gate 通过及其自测 6/6。`git diff --check` 通过，tracked 工作区 diff 凭证扫描 0 项。尚未执行本轮完整 CI/Singlebox。
- 全仓架构扫描已在本轮未修改区域报出依赖/import/conformance 等违规；持续约 6 分钟后停止剩余扫描，未取得完整聚合结果，不计通过、不扩大修复。诊断日志 `/tmp/pr4987-trace-arch-check.log`。
