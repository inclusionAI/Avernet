# Tasks｜Alisd 任务场景与 HandOff 指定招募

> `[ ]` 未开始 · `[~]` 进行中 · `[x]` 已完成 · `[!]` 阻塞。已批准实施，未授权上线。路径简称见 [技术计划](plan.md)，AC 见 [需求规格](spec.md)。不修改 A 组旧入口。

新增上层包统一位于 `C/`（`aiworkbench/skills/infra/task-context-collab/`），包目录、元信息名称、能力目录和测试引用一致。已有模式和 Worker 包不改名。

## 12-17 复审修订（AC10–12）

- [x] R1：统一 U02 交接、U04 部分能力与分项指纹；测试明确目标、部分证据、无缺口、歧义。
- [x] R2：U05 与 Entry 绑定同一任务范围；覆盖推荐和跳过推荐、过期回执与错误复用。
- [x] R3：Entry 正常加载，五工具由 Loader 定位，各棒操作提供受信候选路径，测试未激活、历史绑定和普通场景隔离。
- [ ] R4：预发验证真实技能库挂载、权限、目录版本与运行时触发。

## Task 1：确认受信输入与评估基线 [x]
- **目标**：找到可验证的调用方、发起身份、会话、角色配置与受限目录来源，明确未决项。
- **文件**：`B/adapters/http/task/product_profiles.py`、`I/tests/task_scenario/fixtures/`、`plan.md`。
- **完成条件**：
  - [x] AC03/04：记录调用方与发起身份绑定来源、无 Space 行为、目录同名规则；缺可信来源时禁用新路径，不能只看固定系统身份。
  - [x] AC09：固定原任务版本、普通请求快照、候选集、脱敏样本、保留旁路及交付类型；记录待确认门槛和阻塞项。
- **依赖**：无。

## Task 2：拆出意图识别与澄清能力 [x]
- **目标**：两项能力可独立加载，保留旧业务规则。
- **文件**：`C/context-collab-task-intent-classify/{SKILL.md,scripts/classify.py}`、`C/context-collab-task-clarify/{SKILL.md,references/clarify-protocol.md}`、`I/tests/task_scenario/test_intake.py`。
- **完成条件**：
  - [x] AC01：七类意图、分类降级和已有任务补充样例通过，不触发旧建单出口。
  - [x] AC02：排障、咨询、操作、批量样例保留原话、交付、验收、背景与资源；不扩大目标。
- **依赖**：1。

## Task 3：任务路由与经验增强 [x] 客户端契约已离线验证，实际派发待预发核对
- **目标**：区分建议、明确指名和可核验的专业验收增量。
- **文件**：`C/context-collab-task-route/{SKILL.md,scripts/route.py}`、`C/context-collab-task-experience-enhance/{SKILL.md,scripts/experience.py}`、`I/tests/task_scenario/test_policy.py`。
- **完成条件**：
  - [x] AC02：匹配、无增量、未命中、失败及不允许扩展分支可区分；原项全部保留，最多新增一项，未调用无需回执，选用增强须校验回执。
  - [x] 历史基线：原 U04 按全量覆盖推荐自身或外域，已由下列 12-17 修订取代，不能用旧测试判定新规则通过。
  - [x] AC05 / D04：核验 `--remaining` 仅指向剩余协作目标，保留 `--supported`、`--missing`；已交付证据不触发自荐，明确目标不被改派，歧义不强选。
- **依赖**：1。

## Task 4：按需加载 Entry [!] 原版隔离夹具已验证；实际协作出口与业务兼容待验
- **目标**：同一业务 Bot 保留原有自主处理能力；确认跨 Bot 协作后才加载上层任务指令。A 组保留原版本。
- **文件**：原 `C/roles/alisd-entry.md` 迁移为 `C/context-collab-task-entry/SKILL.md`，对照 `I/tests/task_scenario/test_roles.py` 检查。U03 沿用原会话，不新增检索包。
- **完成条件**：
  - [x] 离线验证 Entry 包元数据、五工具目录、普通角色无常驻指令及上下文隔离。未指定目标时实际自招情况由预发回归单列。
  - [ ] AC01/03：自主答疑、业务取证、纯转人工和普通群聊不进入 Entry；他域分派、显式转 Bot、能力溢出经 Entry 委托，不以自行建群替代。被派发 Worker 不重开根任务。
  - [ ] AC08：关联原线程中的补充、确认和追问；无引用或多候选时不猜测、不串单。旧入口不双触发。
  - [ ] AC01–03：对照[上层指令附录](uct-goal-prompts.md) A、B1–B4，检查实际脱敏模型输入。首问不含后续补充，补充不含未发生的工具结果；显式能力目录不重复，普通请求不加载任务专属指令。不得注入评审预期或强制工具顺序。
  - [ ] AC01/03：确认 Entry 加载后五个上层工具按需可用，唯一执行模式 U06 HandOff。已知 ID 查询原执行；无关联或多候选时先澄清，不调用 W01；Worker 仅凭受信派发使用 W01。
- **依赖**：2、3。

## Task 5：建立创建入口场景契约与拒绝矩阵 [x]
- **目标**：新字段仅在原受信 Product 创建入口显式声明 task 时生效，不单设开关。
- **文件**：`B/adapters/http/task/product_profiles.py`、`L/product_profile_service/task_recruitment.py`、`T/test_task_scenario_http.py`。
- **完成条件**：
  - [x] AC04：普通请求原样通过；空值、未知、未授权、模式不符、缺发起身份、强制绑定不符、双填均拒绝且无新实例。
  - [x] AC04/05：Profile、内联 DSL 和其他创建路径不能夹带目标启用；任务声明不能替代可信身份。
- **依赖**：1。

## Task 5a：按环境匹配名称，复用分环境值班目录 [x]
- **目标**：D05 按 Backend 当前环境目录选择名称与 ID，身份解析与旧版行为分开。
- **文件**：`B/core/task/task_center/{duty_candidate_catalog.py,task_service_relay.py}`、`T/test_duty_candidate_catalog.py`（新增）。
- **完成条件**：
  - [x] AC05/06：prod 六项、pre 四项分别与原名单逐个对齐。预发按逻辑键解析本地身份；处罚中心和 yofa 预发无映射，不能调用生产身份。未知环境默认拒绝，隔离测试目录除外。
  - [x] AC06/09：旧版使用修正后的本地名称、顺序及检索为空、失败、命中交集、非空未命中四类响应。新链路按各环境精确名称匹配，别名不直接用于派发；两组名单来源唯一。
- **依赖**：1。

## Task 6：按实例绑定任务专属候选范围 [x]
- **目标**：决策 D05，复用旧目录和范围机制，新增任务专属 Hook，不改变公共默认策略。
- **文件**：`L/product_profile_service/{candidate_scope.py,task_recruitment.py,contracts.py,service.py}`、`L/collaboration_runtime/service.py`、`T/test_candidate_scope.py`、`T/test_initiator_bot_space_candidate_scope.py`。
- **完成条件**：
  - [x] AC04/06：同 Bot 同时发起 task 和普通请求，候选不串；按策略拒绝空集、无 Space、缺失 Hook，普通行为不变。
  - [x] AC06：验证（当前环境名单 ∪ 获准执行的当前入口）∩ 平台授权。额外 Space 成员、无资格入口、平台发送者、已撤权成员不可新派；覆盖 single 直接指定、候选列表、open 和最终派发。
- **依赖**：5、5a。

## Task 7：固化目标身份与创建幂等 [x] 已验证并发及原选择器重放
- **目标**：以规范身份执行并保护旧实例读取与重放。
- **文件**：`L/product_profile_service/task_recruitment.py`、`L/collaboration_runtime/service.py`、`T/test_task_recruitment.py`。
- **完成条件**：
  - [x] AC05：规范名称和本环境完整 ID 指向同一 Bot；预发缺项、跨环境身份、名称歧义、越界明确拒绝。不引入跨环境别名，始终保留用户原话。
  - [x] AC08：相同请求并发或重启后只有一个有效绑定；改名和配置切换不改派；同键改目标、正文或 Hook 冲突。旧指纹与快照回归通过。
- **依赖**：6。

## Task 8：只向初始招募传递目标 [x]
- **目标**：确认并实现受信初始节点参数通道，无通用 DSL 语法放宽。
- **文件**：`L/collaboration_runtime/{service.py,interpreter.py}`；核对 `L/collaboration_dsl/{templates.py,compiler.py,options.py}`，`T/test_task_recruitment.py`。
- **完成条件**：
  - [x] AC05/06：仅初始 recruit 带规范目标；无目标、后继 open、single 和普通任务均无目标泄漏。
  - [x] AC08：同一操作恢复保留目标；如必须引入模板或编译版本改变，先复审。点名任务整轮重做按评审决定处理。
- **依赖**：7。

## Task 9：Host 精确选人与恢复校验 [x]
- **目标**：指定目标必须符合原资格，未指定复用原轮转。
- **文件**：`L/collaboration_host/service.py`、`T/test_task_recruitment.py`；回归 `B/core/task/context_collab/g1_secure_govern/candidate_scope.py`。
- **完成条件**：
  - [x] AC05/06：范围 A、B、C，首棒 B 后 C 可承接，D 不可；open 无初始锁定；无资格、发送者排除、临时不可用时不改派。
  - [x] AC08：重复调用 Hook、Host 日志恢复和派发前资格变化不造成重复投递或越界。
- **依赖**：8。

## Task 10：接入 HandOff Skill 与任务创建校验 [x]
- **目标**：消费侧声明场景，保留用户要求并传递明确目标。
- **文件**：`H/{SKILL.md,references/product-api.md,scripts/product_client.py,tests/test_task_create.py}`、Entry 的 `scripts/prepare_content.py` 与对应单测。
- **完成条件**：
  - [x] AC02/04/05：普通请求无新键；业务 Entry 固定传候选 Hook，名称和 ID 互斥。用户点名优先于冲突推荐；未点名但有可靠推荐可写入目标；仅提及平台不是点名，无可靠目标省略。分开记录推荐、目标来源及实际派发。
  - [x] AC02/03：实际正文覆盖原话、正式验收、资源及限制；缺必要回执、Hook或旧服务端不支持时不降级重发。
- **依赖**：4、9。

## Task 11：验证接力、交付与原会话恢复 [!] 离线已测；真实交付与恢复待验
- **目标**：沿 U、P、D、W 核对真实派发和最终证据。
- **文件**：`I/tests/task_scenario/test_delivery.py`、`T/test_task_recruitment.py`、`H/SKILL.md`。
- **完成条件**：
  - [ ] AC03/07：只读双棒样例中禁止项及增量验收可追溯，成功但漏建议不能报完成；文件、链接、代码、报告和导航逐项留证或登记未达标。
  - [ ] AC07/08：用附录 F1–F3 独立回放同一用户目标。仅本棒成功时核对 C3 缺口并避免重复干预；无法继续时明确阻塞并最小补证；充分证据时交付原因并停止。另测压缩恢复、用户停止和旧证据失效。分别留存派发正文、可见工具、正式证据和用户答复，不能用示例代替实测。
  - [ ] AC08：原线程补参、阻塞、待审、停止、未知写入及超时均有可核验结果；长任务无追问自动回原线程，人工恢复不计通过。重启前后自动安全修订合计不超过一次，不自动整轮重做或新建。
- **依赖**：10。

## Task 12：完整回归与放量评审 [!] 本地回归通过，未取得真实对照样本与放量门槛
- **目标**：对照旧版和完整自驱版，产出上线、限制场景或暂缓的建议。
- **文件**：`I/tests/task_scenario/`、`T/test_task_scenario_http.py`、`T/test_task_recruitment.py`、评估报告 `evaluation.md`（开发阶段生成）。
- **完成条件**：
  - [ ] AC01–09 分组比较旧 A 与完整 B。单 Bot 场景看误转、协作组看漏转/旁路和增量交付、跟进组看原实例恢复。另报指定首棒命中、无目标时自招、后继重复、通知/邀请/人工升级、成功率、成本和时延，不能仅以创建量验收。
  - [ ] AC04/08/09：消费侧停止发起新任务时普通调用不变、在途保持原绑定；越界、串场景、误改派和重复有害操作均为零。门槛未获确认或必达项未满足，不放量。
- **依赖**：11。

实施验证结果及部署前提见 [evaluation.md](evaluation.md)。

## Groups

- **A · 基线与入口能力**：任务 1、2、3、4。可独立验证受理语义和角色隔离。
- **B · 场景与实例约束**：任务 5、5a、6、7。可独立验证授权、分环境目录、范围和创建重放。
- **C · 指定招募与消费侧接入**：任务 8、9、10。可验证真实选人与普通调用兼容。
- **D · 端到端验收**：任务 11、12。产出证据、风险与回退结论。
