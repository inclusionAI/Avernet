# ClawWeb 会话自愈接入 AI Coding 与 Verifier

归属模块为 Evolverun / ClawWeb（CW）/ ClawInsight。设计日期为 2026-12-23，验证记录更新于 2026-12-24。对应 [Avernet #5608](https://github.com/inclusionAI/Avernet/pull/5608)。

本次接入沿用[会话自愈 API](../../clawweb/public/modules/clawinsight/docs/session-recovery-api.md)和[自愈业务约定](../../clawweb/public/modules/clawinsight/docs/session-recovery-contract.md)，不改变公开接口。

## 1. 为什么只开放查询和展示

分页有确定的预期。例如，23 条记录按时间倒序排列，每页 20 条，第二页必须恰好返回剩余 3 条。自愈时，Agent 根据具体会话、当时的运行环境和权限决定是否干预。即使历史任务的查询结果完全相同，修改 Skill 或手册也可能让下一次干预做出不同选择。

允许 AI Coding 修复自愈控制面中行为可预期的纯查询和纯展示缺陷。任何可能改变真实任务执行、可见范围、审批权限或恢复结论的修改都交人工处理。查询接口通过只能证明记录的读取和呈现符合约定，无法证明 Agent 诊断正确或干预安全。

本轮交付独立的自动合入保护策略、CODEOWNERS、策略回归检查和自愈 Simulator 用例。沿用 [#5573](https://github.com/inclusionAI/Avernet/pull/5573) 的 CW 公共策略，不改公共评分规则，不修改 Verifier、Simulator、业务运行时、Skill 或手册。没有新增表、依赖、权限接口或任务执行机制。

| 场景 | 处理 |
| --- | --- |
| 筛选后翻页丢条件、列表展示的恢复效果和记录不一致 | 可修复纯读文件，例如 `task-list.ts`、`SessionRecoveryList.tsx`。只恢复已有行为，页面交互需另有页面证据。 |
| 实际状态没有变化、应该执行的干预没有执行、回传与事实不符 | 交人工定位。禁止通过改展示、改测试或改判断条件把结果显示为成功。 |
| 任务创建、调度、执行、重试、审批、干预、验效、结果回传、通知、转交、身份和可见性 | 禁止自动修改。混合读写文件按整个文件保护，包括任务路由、仓储和含操作按钮的详情页。 |
| 自愈 Skill、手册、提示词、Runner、执行环境、工具以及执行依赖 | 禁止自动修改。其他仓库中的执行资产不受本仓库策略保护。 |
| 存在语义疑问、新增未分类文件、需要修改验收标准 | 先人工确认。不得因分数高、用例通过或仅修改一行就放宽边界。 |

## 2. 独立策略怎样生效

公共 [clawweb.yml](../../../../.github/auto-merge/clawweb.yml) 已覆盖 `apps/evolverun/clawweb/**`。现有引擎只支持正向路径，不支持以 `!` 排除。把保护路径追加在同一模块内仍只会命中一个模块，因此单独新增 [clawweb-recovery.yml](../../../../.github/auto-merge/clawweb-recovery.yml)，并用 [CODEOWNERS](../../../../.github/CODEOWNERS) 沿用 CW 的审批人列表。

1. Verifier 从目标分支基线加载启用的策略，收集所有变更文件命中的不同模块。任何文件没有策略覆盖都会停止自动合入。
2. 保护文件同时命中 `clawweb` 和 `clawweb-recovery`。独立策略配置 `allow_cross_module: false`，引擎在评分前返回 `SKIP_CROSS_MODULE_DISABLED`。单改一个受保护文件即可触发。只要 PR 混入保护文件，整个 PR 都转人工。
3. 配置格式要求 `rules` 非空，保护策略保留一条要求 T1、90 分、CI 和 E2E 的规则。正常重叠时不会进入这条规则。**独立策略单独生效时不能保证拒绝自动合入**。停用公共策略、更改模块名或收窄路径前必须联合验证两份配置。
4. 只命中公共策略的文件继续按 #5573 判断。指定作者 `avernet-bot`，目标分支 `dev`，要求对应最新提交的 QR 评审、CI 通过、P0/P1 为零，无阻断风险、未解决讨论或平台合入阻塞。下表任一档满足即可进入后续合入检查。

| 等级 | QR 最低分 | 该档是否要求 E2E |
| --- | ---: | --- |
| T1 | 90 | 否 |
| T1 或 T2 | 85 | 是 |
| T2 | 95 | 否 |

### 保护范围与维护

文件清单以独立 YAML 为准。在 Avernet `7351477503` 基线上，用 Verifier 的策略解析器对 2,399 个 CW 文件逐一比较加入保护策略前后的判断。192 个路径转人工，另 2,207 个保留原策略判断。全部 1,375 个 Workflow 模块文件保持原判断。

| 演练输入 | 结果 |
| --- | --- |
| 仅任务查询 `task-list.ts`、其单测或列表页 | 仅命中 CW，保留公共规则 |
| `session-recovery/` 下除查询文件外的 36 个服务源文件 | 双重命中，全部转人工 |
| 查询加 `task-service.ts`，或单改执行路由、回传、混合仓储、详情操作 | 双重命中，转人工 |
| 单改锁表校验 `public/shared/server/schema-distributed-lock.ts` 或建表脚本 `scripts/sql/distributed-locks-v158.mysql.sql` | 两个文件分别验证，均双重命中并返回 `SKIP_CROSS_MODULE_DISABLED` |
| 共享文件，例如宿主启动、AIS 执行、Bot Runtime、任务存储、通知和环境配置 | 命中保护清单的文件整份转人工，即使该次改动只服务其他功能 |
| 新增或移动文件 | 未命中保护路径时仍可能只走 CW。新增实现必须同步审查路径覆盖和执行依赖。 |

[回归检查](../../../../tests/e2e/test_clawweb_recovery_policy.py) 随 E2E 框架自检运行，检查两份配置同时启用、模块名不同、公共覆盖、核心目录的非测试 TS 文件、锁表校验和建表脚本、关键混合文件及查询例外。它无法判定新代码的业务语义，也不能穷举目录外的传递依赖。

**编码和合入分别管控。** YAML 只决定 Verifier 是否自动审批和合入，不能禁止 AI Coding 写文件。平台侧还需在计划、写入和完整差异复核环节执行第 1 节边界，未核实前不将禁改要求标为已实现。人工审批仍由仓库原有门禁负责。

## 3. Simulator 实机回归

[自愈用例](../../tests/e2e/test_clawweb_recovery.py)只读访问独立 Simulator。前两条通过 `SIM_CLAWWEB_URL` 请求真实服务。第三条通过 `SIM_GATEWAY_URL` 和 `SIM_REFERER_URL` 使用框架的开发登录，依赖该用户至少两条稳定的已完成任务。测试不创建任务，不发送干预或通知。

| 用例 | 用户行为与预期 | 能防止的回归 | 实测 |
| --- | --- | --- | --- |
| 001 | 未提供网关用户身份时，浏览任务列表或打开详情链接均被拒绝，返回约定的 401 错误。 | 任务入口漏掉身份检查。此断言仅覆盖入口鉴权。 | 两轮业务和清理均通过，ready |
| 002 | 查询诊断自愈记录时，任务状态 completed 与恢复效果 recovered 可以组合，未登录时进入鉴权。调换两者或请求第 0 页应返回参数错误。 | 混淆任务完成和实际恢复，或放过非法页码。 | 两轮业务和清理均通过，ready |
| 003 | 登录后浏览本人已完成任务，比较不同页大小下第二条记录的 ID，分别改变 Bot、环境和状态并确认原任务被排除，再核对详情中的任务、会话和恢复效果。 | 翻页重复、筛选失效、跨 Owner 返回或列表与详情不一致。 | 网关返回 502，未取得业务结果，draft |

Avernet 的 [选例注册表](../../../../tests/e2e/avernet_e2e/domain_registry.py) 将自愈任务路由、任务查询、列表页、监控路由、诊断记录服务和记录仓储映射到 `clawweb-recovery`。单改其中任一源码时，`select-cases` 只选中 ready 的 001 和 002。选例不代表分页、筛选、详情或页面交互已经实测通过。

按[仓库 E2E 规范](../../../../docs/verify/e2e-standard.md)设置环境和 `E2E_ARTIFACT_DIR`，运行 `python -m pytest apps/evolverun/tests/e2e/test_clawweb_recovery.py`。缺少目标环境时记录 NOT_RUN。用例 003 仍需网关转发到 ClawWeb、可用的自愈查询服务和测试数据。当前镜像直接查询返回 503（`recovery_not_ready`），隔离库内该用户的已完成任务数为 0。保留现有开关，待前置条件具备并实机通过后才能将 003 标为 ready。

## 4. 策略核验和上线

运行 `python3 -m pytest tests/e2e/test_clawweb_recovery_policy.py` 检查路径覆盖，并用 `python3 tests/e2e/cli.py check-map` 核对清单。诊断自愈记录、摘要可见性、Bot 目录、空间参数和故障标签目录均涉及读取权限、配置写入对象或触发资格，按混合职责文件保护。

- 策略合入 dev 后，核对 Verifier 实际加载的两份配置和受保护文件的拒绝原因。新增或移动文件时同步审查覆盖范围。若保护失效，转人工评审并协调暂停自动合入，避免单独移除保护策略。
- 启动依赖修复已通过独立的 [Avernet #5574](https://github.com/inclusionAI/Avernet/pull/5574) 合入并完成预发验证。该修复移除了自愈结果回传客户端在初始化时对开发环境 HTTP 地址的重复限制，保留宿主地址校验、固定回传路径、禁止重定向、回执校验和回调信任规则。
