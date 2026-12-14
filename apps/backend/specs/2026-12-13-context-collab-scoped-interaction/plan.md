# 实施切片与验收计划

状态：待评审，**未启动实施**。本文件描述未来工作，不代表已完成测试或已部署。

## 1. 顺序与依赖

```text
P0 合同确认
 → P1 typed target / v2 schema / read model
 → P2 持久化 reader / scoped stop / Stage revision / engine adapters
 → P3 规划上下文 / Bot parser / session fence
 → P4 统一 interact 事务编排
 → P5 Todo API、状态同步与 timeline
 → P6 前端范围交互
 → P7 新 skill、联合验证与分阶段启用
```

P6 在 Todo schema 冻结后可基于契约实现；不在 backend writer 未可用时启用。实现者是否委派并行开发另行决定，本次不启动 agent。

## 2. 切片与交付边界

### P0：确认本稿推荐默认

- 明确动作基线、Stage revision/依赖影响、局部停不升级、所有有效头而非所有历史、停止后不恢复。
- 确认新 `interact` 与旧 `interactive` 共存，及 `todo-interactive@1` 新 skill/会话隔离。
- 列出现行合同需要演进的具体章节，更新 Service API propagation：消费者、引擎实现、配置、兼容与回退。
- 验收：没有把草案写成当前合同，没有遗留“局部 SHUTDOWN 自动全局取消”的歧义。

### P1：合同、模型与边界

- 在 collaboration 领域定义 target/command/result/context/operation 的独立值对象和 Protocol；用 api 层 re-export，HTTP 只做 DTO 转换。
- 新 schema 严格校验 target variant、ID、unknown fields、版本、稀疏操作集及摘要一致性。
- 保留既有 public 对象字段约束；控制/lineage 信息使用显式 wrapper/context DTO，不往 canonical Collet/Stage 对象随意塞字段。
- 添加 Service API conformance 和最小隔离 double；更新领域 Context Boundary 与依赖声明。

### P2：引擎能力和持久化 reader 先行

- 实现 scoped stop/read guard，旧 stop Event 始终读为全局停止；覆盖 dispatch、report、review、harness、恢复与旧 v1 writer。
- Stage 局部 revision：新行、predecessor/active-head Event、依赖闭包、旧 report fence 失效与完整历史读取。
- 关系表、snapshot MultiRollout、DSL 分别实现有效头、预算、lineage、聚合、局部取消与 successor；禁止单 current fallback。
- DSL 继续通过自有 Task/dispatch UoW，不双写 legacy authority；snapshot controller 维护 selection/evaluation 失效与重新选优。
- 新控制元数据不能被旧 decoder 静默忽略；写端启用前验证 reader 兼容，无法滚动兼容则停写/停 worker 升级。
- Todo additive migration 包含 target/effects/protocol version；TEXT JSON codec、长度限制、NULL 旧行读取及显式部署说明一起交付。

### P3：新版规划上下文与会话

- 准备记录冻结目标、head 集合、base_revision、最小完整快照与停止授权范围；新增只读 context Protocol/HTTP。
- `context_id` 不承担认证；读路由维持受信网络入口/G1/tenant/env 隔离，不新增匿名写权限。
- 每次 v2 Bot 消息都发 trusted envelope；规划配置由 DI/验证配置选择，不在 core 增加环境读取或默认真实 Bot。
- 会话 keyed by Collet+协议版本；独立 v2 reservation/binding、run 关联、单 run lease/fence，未知 run 先对账。
- 新 parser 不接受旧 stages schema；所有 STOP 再查服务端 consent，不信任 Bot 的 action/reason 自授权。

### P4：统一 interact 提交

- UUID replay 先于过期目标拒绝；准备后的重试保持原目标集合，不随 focus 变化重定位。
- 明确 stop 直接生成 typed operation，可抢占普通规划；规划结果仍由相同权限/预算/闭包验证。
- 同 Collet 一次 UoW 写全部 replacements、停止/失效、预算、intent、effects 和 receipt；任一失败无部分成功。
- provider IO 事务外进行；按真实 route/request key 追踪取消状态，未知发送/取消不能盲重试。
- v1 旧 schema、旧 receipts、旧全局停止语义原样保留；共享新的控制屏障，不能穿透局部停止。

### P5：Todo 与状态同步

- create API 加版本化 target/intent；创建本地行即固定用户选择，保存原始目标与解析结果。
- Todo 调用 `interact`，按 effects 判断是否取消整 Todo；局部 stop 显示节点/分支停止及依赖 blocker。
- gate failure 使用实际失败 Stage ID，并按 Stage/rollout replacement 判断成功；不要求 current_rollout_id 必变。
- platform_auto/DSL 适配 guard、多 root parser、pending 无 rollout 情况及实际 Stage revision；不制造 legacy current。
- timeline 关联 interaction → Stage replacement / rollout successor；同名跨 root、同轮 Stage 重做不混卡。
- Product 成功/Todo 回写失败使用同 UUID 对账，watchdog 不以超时推断未提交、不自动新建干预。

### P6：前端

- composer 和 Stage/rollout 卡片固定 target，范围标签、全任务默认、历史只读、三种停止文案及确认。
- 类型/client/mapper/store/乐观消息一起演进；错误恢复保留 target 与 UUID，过期目标不自动切换。
- 局部停止不把 Todo 显示为取消；完整展示依赖影响和 provider 取消 unknown，不谎报终止。
- 保留现有审核入口、待办助手身份、语义 design tokens 与统一错误处理。

### P7：外部 skill 与联合交付

- 在外部 aiworkbench 新建 `context-collab-interactive`，保留旧目录及无关工作树改动。
- 编写最小 SKILL.md、输出契约、标准库只读 context 工具及行为测试；配置地址，无私有 endpoint 缺省回退。
- 使用隔离 fixture 验证“仅规划/只读”、多头选择、scope containment、咨询和停止授权；不要只断言文档字符串。
- 发布/挂载/精确激活、Bot 配置、网络 ingress 和目标数据库升级作为独立环境门禁；不把生成文件当作部署成功。

## 3. 引擎能力验收矩阵

每格都要有实际 adapter/SQL 测试；不支持时明确错误，不能把其它格的通过当作支持证据。

| 引擎 | STAGE | ROLLOUT | COLLET |
| --- | --- | --- | --- |
| 关系表单当前头 | 同轮 Stage revision，兄弟原运行不动 | 该头 successor/局部停 | 单头整体调整/全局停 |
| snapshot MultiRollout | 指定候选 Stage，预算/选优失效同步 | 非焦点有效候选可定位，兄弟继续 | 同 generation 全体有效候选一致调整，terminal 不重开 |
| DSL 多 root | Task/Stage revision、真实依赖闭包 | 指定 root head，兄弟 root 不动 | 全部 root head 一致提交；pending 全局停 |

## 4. 验收标准

| ID | 场景与必须观察的结果 |
| --- | --- |
| AC-01 | Stage target 归属错误、跨租户/环境、bool ID、旧 Stage head、未知字段均拒绝；无写入/派发 |
| AC-02 | Stage OPTIMIZE 只改指定指令，真实消费者闭包重做，独立兄弟/上游 ID、会话与证据不变 |
| AC-03 | Stage RE_DO 使用新 Stage/Task/report fence 与新 worker session；OPTIMIZE 续接不换 Bot owner/runtime |
| AC-04 | 对非焦点但有效 rollout 干预成功；历史 predecessor 写拒绝；focus 不参与范围推断 |
| AC-05 | 多 root 同名 Stage 定位不串，COLLET 一次 Bot 调用/一次提交覆盖全部有效头，不改历史 |
| AC-06 | 多目标任一校验/预算/数据库写失败：其它目标、receipt、stop、intent 全部回滚 |
| AC-07 | Stage SHUTDOWN 不生成父级 stop，兄弟继续，依赖者阻塞且旧失效运行被取消；Todo 不全局取消 |
| AC-08 | rollout SHUTDOWN 只屏蔽该头/候选，剩余候选可重新选优；旧 winner 不能继续生效 |
| AC-09 | COLLET SHUTDOWN 包括 pending 决策及全部未来推进；同 receipt 重放不重复取消；Todo 可补投影取消 |
| AC-10 | 已自然终态/已停新停止分别返回无效果结果；不把已完成结果改取消，不借此自动恢复 |
| AC-11 | 引述/否定/条件/历史/产物里的停止和 Bot 自造 STOP 无效；typed stop 仍须 G1；scope 不符不扩大 |
| AC-12 | 已确认本次分层授权可接受 Bot SHUTDOWN，摘要不升级父级；混合停止/执行调整计划明确拒绝、分次提交，不按优先级静默吞操作 |
| AC-13 | progress/review/stop/另一干预抢占后旧提案 CAS 失败；旧 report 不复活新 revision；无关 Stage 新报告仍可正常提交 |
| AC-14 | 同 UUID 同 target/正文重放；不同 scope/Stage/正文/intent 冲突，actor 隔离；COLLET 重试不重新选头 |
| AC-15 | 规划 session 重启复用、协议版本隔离、Bot identity 改变冲突；单 session 不混并发目标/结果 |
| AC-16 | 规划超时或未知派发先对账原 message/run；provider 取消 unknown/失败不显示“已终止”，不盲补发 |
| AC-17 | 咨询/聊天/澄清即使面对失败任务也只答疑，不建 successor/Stage revision 或停止事实 |
| AC-18 | 同轮 Stage revision 的自动 gate replan 可被识别成功；timeline 正确关联原互动与新 Stage，不依赖 rollout 变化 |
| AC-19 | Todo 乐观消息、错误重试、stale target 刷新、多头范围、局部停止 UI、旧客户端路径均正确 |
| AC-20 | 重建服务/worker 后 scoped stop/active heads/预算保持；G2 不补跑被停止目标，坏 lineage fail closed |
| AC-21 | 旧 v1 parser、全部 Stage coverage、旧全局 stop、旧 UUID receipt、原 message 原样可读/回放 |
| AC-22 | 新 skill 工具不取单 current、不越权写、不跟登录跳转、不跨环境 fallback；不完整快照不输出可执行提案 |

## 5. 测试落点与执行策略

现有测试位置与源证据见 [research.md](research.md)。实施时读 Backend 测试指南，先执行最窄单测，再运行以下范围；命令中的新文件名由实际实现确定，不声称现在已经存在：

- Backend：ProductProfileService target/idempotency、stage replanning/stop、MultiRollout controller、DSL runtime/commands、Todo service/HTTP/repository/projection。
- SQLite：真实事务、多目标回滚、Stage heads/stop Event 重建、receipt/fence 竞争；不得仅用 mock 声称存储原子性。
- 目标 MySQL/OceanBase：Todo additive migration、Collet lock/CAS、多头/候选并发、升级与回退检查；SQLite 不替代此门禁。
- 架构：`DEPLOY_PROFILE=test uv run --no-sync pytest tests/community/architecture -q`（从 `apps/backend/`）；协议与边界变化同时更新 conformance。
- HTTP：Backend README 指定 fast gate、OpenAPI/schema docs 和显式用户身份测试；新受信 context read 增加隔离/认证负例。
- Frontend Nextgen：target 序列化/mapper、TodoProductInteraction、timeline、review 不回归；`npm run check:open-core`，随后 typecheck、受影响 Jest；交付前完整 `npm run ci`。
- 外部 skill：新 context 工具 pytest、skill 结构校验，以及真实输入 fixture 的行为评估；测试不调用真实生产服务。
- 本地完整 Backend CI 与真实 Bot/取消联合验收单独记录，不能用 parser 单测替代。

## 6. 上线与回退门禁

1. 确认实例引擎、实际 schema 和旧未决 planning/provider run，备份与停止窗口由环境维护者决定。
2. 部署能读新旧控制事实、具备所有停止屏障的兼容版本，执行 Todo additive migration；不自动改历史事实。
3. 安装新 skill/准备受治理的规划 Bot 配置；验证读取快照的 ingress，真实会话与当前 runtime 精确激活。
4. 按“分层停止 → Stage revision → 多头整体调整”逐项启用与验收；启用前同时验证该能力对应的全部引擎。
5. 回退先停新 admissions/writers/workers 并对账外部 IO；保留已写事实，只能回退到兼容 scoped stop/Stage revision 的 reader，不能让旧 writer 重开已停工作。
6. 分别记录代码实现、测试结果、部署版本、数据库升级、skill 生效和真实业务验收；无证据项如实列为未验证。
