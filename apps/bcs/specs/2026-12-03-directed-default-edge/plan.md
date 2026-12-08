# 单向关系实施与验收进度

以 [spec.md](spec.md) §0、§7.1 和 [REST 契约](directed-rest-api.md) 为准。
数据修复、旧好友严格双边门禁和第二期不在本实现包中。

## 已落地的代码

- [x] Provider-admin 应用鉴权、Bot-only core 校验、独立单向 repo 契约。
- [x] GET / PUT / POST revoke 路由及 SQL bootstrap 装配；服务端环境、不暴露 edge_id。
- [x] default 缺失补建与边写入同事务，稳定 Bot 锁顺序、事务内状态守卫和有界冲突重试。
- [x] GET/revoke 不补 default；退役可查可撤、不可新增/恢复；不改变其它授权或反向边。
- [x] 独立 text 输出 edge-grants.log：业务结果与 DAL 提交事实；入口生成/继承一次 traceId。
- [x] singlebox 定向故事进入 runner 和 HTTP 覆盖清单；正反操作独立断言、失败也清理自建资源。

## 当前证据（2026-12-08，工作树结果，不代表远端 CI）

- 组件及 BCS 二进制编译通过。
- 定向存储测试 13/13：闭环、默认值保持、原子回滚、非法行、环境/Provider、退役、并发首次建立、退役竞争、不同来源共用 default、PUT/revoke 两种初态交错、两端分别退役及非法引用/策略；新增已有 default 时写边失败保持其完整原记录的反例。
- DAL 日志测试 3/3：失败不冒充提交、trace 贯通、日志写失败不撤销 DB 成功、提交回复丢失不重放且不谎报已提交。
- 应用鉴权测试 1/1；HTTP 契约测试 3/3（包括无 exporter 的 trace 生成）。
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
- [ ] 统一 singlebox 完整 gate 及 artifact verifier 通过：已完整执行，但最新五项失败及方法/HTTP 覆盖缺口仍需解决。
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
| `bcs-edge-permission-store/src/edge_grants.rs` | insert_grant、revoke_grant、revoke_grant_if_active、revoke_relation_if_active；已有前态无法确认时如实记 unknown |
| `bcs-edge-permission-store/src/authority/{lifecycle,managers,ownership_sync,transfers}.rs` | 不自动经过上述边界；交后续 writer 统一，不声明已覆盖 |
| `bcs-bot-store/src/{bot_provider_reactivation,ownership_managers}.rs` | 不自动经过上述边界，含物理 DELETE；交后续统一，不漏计为“无需日志” |

修正既存状态机故事的终态断言时，将超长 `stories.sh` 的 Provider/协作工作流部分原样抽入
`stories_provider_collaboration.sh`，两文件均低于 1,000 行；只改变 cancel 的错误预期，未修改生产运行时。
