# Plan｜按需加载任务指令与 HandOff 协作执行

> 已批准实施。需求编号见 [spec](spec.md)，执行分组见 [tasks](tasks.md)，当前状态见[验证记录](evaluation.md)。代码块为设计草图；实际契约见[受限 HandOff](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/TASK-HANDOFF.md)。

实施基线：aiworkbench `ddef3c1ce4`；Avernet `REL20261029_task_3@19800e7177`。Product 的固定 system actor 不是调用方证明；未发现可直接复用的 Alisd 部署配置。仅可在隔离环境注入经认证的调用方与发起者绑定，缺绑定或无受权 Space 拒绝。名称按本环境授权目录唯一匹配。原线程及恢复须由真实 Runtime 提供。门槛、正式身份接入和真实对照集待补，不放量。

## 本轮增量契约（优先于旧示例）

U02 主文和详细说明统一：原话与全部目标在上层保留，已完成结果随 background/resources 交接；deliverables 是剩余工作有序数组。U04 保留 --remaining，支持逐项传入，推荐指纹使用紧凑 JSON 的结构化数组而非换行拼接。显式缺口优先于自有分类；仅 supported 时不宣称 full。外域证据不足不能猜人。

U05 在召回和校验时从同一份委托规格独立计算范围摘要（目标、补充、交付数组、原始验收、背景、资源、限制、已知影响、选择来源、明确目标及推荐依据）；排除后生成的 final_criteria。U06 必验该摘要，旧回执不能用于新建。独立 U05 仍可无委托进行经验评估，但不能代替正式创建凭证。保持原禁止扩展条件；上层做内容一致性检查而非持有服务端授权。

两个 `skills-repo` 都是全量代码仓库。只读取当前所需 Skill 的完整绝对路径，不枚举目录、不扫描仓库、不搜索同名包。Entry 的 `scripts/skill_loader.py` 是五个上层工具的唯一加载实现；它不查安装接口或激活清单，按固定顺序精确读取并一次返回命中目录与完整指令；仅文件不存在才尝试下一处，受限、包名不符、校验脚本缺失时停止。U06 校验仍由其本地确定性校验器按同一顺序定位 U05，不依赖模型 Loader。Worker 保留原激活检查和双路径；脚本及引用相对命中的实际包目录解析。Worker 仅使用当前冻结操作与预定义名字映射，限定受信 task，不开放任意名称、历史固定版本或显式拒绝；普通协作不变。必需协议不可用则停止并报告阻塞。对照基线保留在版本控制，不修改旧执行器。

| 用途 | 上层本地优先 | 技能池 | 仓库 |
|---|---|---|---|
| task-entry | `/home/admin/.openclaw/workspace/skills/skills-local/context-collab-task-entry/SKILL.md` | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-task-entry/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-task-entry/SKILL.md` |
| task-intent-classify | `/home/admin/.openclaw/workspace/skills/skills-local/context-collab-task-intent-classify/SKILL.md` | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-task-intent-classify/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-task-intent-classify/SKILL.md` |
| task-clarify | `/home/admin/.openclaw/workspace/skills/skills-local/context-collab-task-clarify/SKILL.md` | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-task-clarify/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-task-clarify/SKILL.md` |
| task-route | `/home/admin/.openclaw/workspace/skills/skills-local/context-collab-task-route/SKILL.md` | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-task-route/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-task-route/SKILL.md` |
| task-experience-enhance | `/home/admin/.openclaw/workspace/skills/skills-local/context-collab-task-experience-enhance/SKILL.md` | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-task-experience-enhance/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-task-experience-enhance/SKILL.md` |
| mode-handsoff | `/home/admin/.openclaw/workspace/skills/skills-local/context-collab-mode-handsoff/SKILL.md` | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-mode-handsoff/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-mode-handsoff/SKILL.md` |
| task-context | — | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-task-context/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-task-context/SKILL.md` |
| relay-next | — | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-relay-next/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-relay-next/SKILL.md` |
| task-report | — | `/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-context-collab/context-collab-task-report/SKILL.md` | `/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-context-collab/context-collab-task-report/SKILL.md` |

## Approach｜方案 A

业务 Agent 自主处理原始问题。确认他域分派、显式转 Bot、能力溢出，或跟进已有任务时，在原线程加载 `context-collab-task-entry`（Entry）。值班侧只引用 Entry；保留业务分类、通讯录、人工升级和普通通信，不以 BCS 直接建群替代正式委托。Entry 管理协作目标、执行跟踪和证据验收，原 Bot 综合交付。U06 负责将 task 契约送入原 Product 入口；范围 Hook、首棒指定、后续 `single/open` 及普通协作行为不变。

## Affected Components｜复核基线及路径简称

| 简称 | 仓库与路径 | 责任 |
| --- | --- | --- |
| I | aiworkbench `REL20261209_qz_dev` @ `ddef3c1ce4`，`skills/infra/` | 原 `task-intake` 和 `task-loop` 留作对照，跨包评测放在原测试目录 |
| C | I 下已有 `task-context-collab/`，即 `skills/infra/task-context-collab/` | 所有本期新增的上层 Skill 与已有模式、Worker 包同级。目录名和 Skill 名一致，新增包统一以 `context-collab-task-` 开头 |
| H | C 下 `context-collab-mode-handsoff/` | U06 复用模式 Skill，保留原名及命令 |
| B | Avernet `REL20261029_task_3` @ `19800e7177`，`apps/backend/src/agentclaw/community/` | 可信创建、授权、实例策略 |
| L | B 下 `core/task/context_collab/l6_products/` | DSL 创建与恢复、招募、派发 |
| T | Avernet `apps/backend/tests/community/core/task/context_collab/collaboration_dsl/` | 范围、招募、重放、兼容回归 |

行号为静态复核定位，开发前需在约定分支重验。当前部署中可靠的调用方证明、Bot 目录名称检索、Alisd 按需加载和自动恢复能力尚未确认。先查证再启用，不能把请求正文、固定 actor、环境声明或产品名当授权。

## Data Model Changes｜请求与实例状态分离

不预设新表。复用现有创建回执、操作日志和执行快照。只给任务实例增加可选的版本化数据；若快照读取拒绝未知字段，先调整读写兼容并补旧样本测试。无场景时不序列化新键，不改变普通实例摘要。

```jsonc
// L/collaboration_runtime/service.py:601–625，任务快照草图，引用值为示意
{
  "candidate_scope_binding": {"hook":"task_business_candidates", "reference":"opaque-scope-ref"},
  "task_recruitment": {
    "version": 1, "scenario": "task", "policy_version": "v1",
    "initial_target_uuid": "botB:entity1"
  }
}
```

范围绑定固定，成员动态复核；原始选择器参与创建指纹，目录解析后的身份才进入初始招募。无目标时省略 `initial_target_uuid`。不要从最新配置反算在途绑定；保留旧 Hook 实现直到排空。原线程保留授权主体、原话、正式验收、请求 ID 和 Collet ID 对应关系，不复制底层执行状态。

## API / Interface Changes｜创建协议

```bash
# H/scripts/task_create.py；task-spec 区分用户点名、业务侧已选、可靠推荐及未指定
python3 scripts/task_create.py --scenario task --target-bot-name 'FeaturePro' \
  --request-id "$CREATE_ID" --task-spec-file "$SPEC" --policy-result-file "$RUN/final.json" --dry-run
# 等价：用 --target-bot-id 'botB:entity1' 替换名称参数；两者互斥
# 无点名且未采纳推荐时省略目标选择器。普通调用继续使用 relay.py create --content-file。
```

```jsonc
// B/adapters/http/task/product_profiles.py:433–472，POST /collets（相对 Product 路径）
{
  "content":"原话：通过 FeaturePro 排查特征 98765 无数据。验收：原因、依据与建议。仅只读。",
  "initiator_bot_uuid":"alisd:entity1",
  "collaboration": {
    "mode":"CollabModeHandOff", "scenario":"task",
    "parameters":{"max_rollout_num":1,"max_stages":8,"target_bot":{"bot_name":"FeaturePro"}},
    "bindings":{}, "product_key":"agent_collaboration", "request_id":"example-001"
  }
}
// 成功沿用 code=200000、data.id=Collet ID；不承诺此时已有执行者
```

| 请求 | 结果 |
| --- | --- |
| 两字段均缺省 | 旧路径；保留原有显式白名单与发起身份互斥规则，不引入任务限制 |
| task、合法调用方、HandOff、单根、无目标 | 绑定任务策略，在实时合法候选中沿用原招募 |
| 同上且给出唯一名称或完整 ID | 解析规范身份，只匹配指定 Bot；不支持模糊选人 |
| 空值、未知、目标双填、缺场景带目标、其他模式或 Profile 配置夹带场景 | 请求无效，不进入新执行。显式 null 不当作省略 |
| 未授权入口、缺发起身份 | 明确拒绝，绝不以普通创建重发 |
| 重名、越界、不可用 | 创建前可知则拒绝；运行期资格变化则返回不可招募，不能随机改派；错误不暴露范围外成员 |
| 同请求标识换场景、身份、目标或正文 | 冲突；同主体相同请求重放原回执。错误码沿用项目错误映射，合约测冻结实际值 |

查询和干预沿已有 P03/P04 契约，不再要求调用方重复传场景。首次版本不允许点名任务静默整根重做；明确阻止该操作直至产品确认。局部修订不重新解释历史用户名。

## Key Files & Functions｜变更草图

### 上层模型输入契约｜围绕目标决定下一步（AC01–03、07–08）

[UCT 八份完整任务指令](uct-goal-prompts.md)是业务层输入样例，不是八条串行消息。固定指令描述责任与可行行动，不含特定事件的业务答案；案例事实与用户目标来自当时的动态输入。入口和执行者均明确目标、验收、能力和边界，入口负责最终交付，不以委托完成替代目标验收。

| 来源 | 承载内容 | 装配约束 |
| --- | --- | --- |
| Entry 按需指令 | 从 `C/roles/alisd-entry.md` 迁移到 `C/context-collab-task-entry/SKILL.md`，保留目标、边界、恢复和交付原则 | 同一模型按需读取，不重复注入原角色，不新增 Agent、固定推理轮次或全局业务拦截 |
| 用户消息、授权会话 | 原话、明确补充、交付要求和资源 | 按实际时间追加，保留来源；历史文本不授予新权限。查不到关联时不猜测 |
| Runtime 能力目录 | 四个辅助 Skill、已有 HandOff 和实际可用工具 | 显式给出名称、用途、加载入口或已注册参数。详细协议按需加载，目录不重复注入；没有独立 U03 包 |
| 有效工具回执与运行时状态 | 规格与正式验收、当前执行引用、证据、已发生影响、剩余额度 | 只有真实发生后加入；区分事实、建议、用户陈述。缺失值保留未知，不从示例推断。幂等、授权和修订上限由运行时强制校验 |

模型按实际状态选择调用、关联、等待、追问或交付。不得把测试预期、未来回执或指定的下一动作当本轮事实。恢复后核对原话、补充、有效引用、影响和预算；先恢复事实，不重放未知写入。不新增 Goal 服务或固定阶段控制器。

**F4 边界**：`L/collaboration_runtime/worker.py:256–263` 已把 Collet 正文作为 `overall_objective`，`L/collaboration_host/service.py:303–306,500–524` 随每棒指令追加。验证正文实际可见、补充是否送达、执行者是否正确消费及证据与版本是否匹配；不重复建设背景透传。后到的用户消息不会自动更新已冻结的任务。

### 1. 上层指令与按需工具（AC01–03、07–08）

从 I 的 `task-intake/scripts/intent_classify.py:1–34`、`references/clarify-protocol.md:5–56`、`references/routing-intent.md:3–34`、`scripts/policy_recall.py:235–327`、`scripts/execute_task.py:394–457` 提取语义，不把原建单流程复制过去。拟新增包自包含或构建时显式打包依赖，禁止依赖旧入口同时加载。

```text
# C/ = skills/infra/task-context-collab/；入口与原子能力同级
 context-collab-task-entry/SKILL.md                                      按需加载的上层任务指令
 context-collab-task-intent-classify/{SKILL.md,scripts/classify.py}       U01 七类意图
 context-collab-task-clarify/{SKILL.md,references/clarify-protocol.md}    U02 五要素
 context-collab-task-route/{SKILL.md,scripts/route.py}                   U04 任务路由：推荐首棒执行者
 context-collab-task-experience-enhance/{SKILL.md,scripts/experience.py}  U05 经验核验
```

**1 份 Entry 指令 + 5 个上层工具 + 3 个 Worker 协议 Skill。** 保留原图编号：U01 意图、U02 澄清、U04 推荐按需调用；U05 为正式创建提供本轮核验回执，U06 `context-collab-mode-handsoff` 是本期唯一执行模式，提供创建、查询、产物和干预，不引入模式预测或 React。U03 是原会话能力，不新增检索包。Worker 按派发使用任务上下文、接力和上报，不因工具可见就拥有执行身份。

| 协议 | 调用条件和输入 | 结果与下一步 |
| --- | --- | --- |
| U03 已有 Session / Runtime | 优先读原会话和真实创建回执；只在需要且确有授权工具时补查线程材料。已知 Collet ID 则直接使用 U06 `status` | 没有唯一关联时请用户确认，不猜测、不建新单、不调用 W01。若上下文压缩后丢失引用，记录样例并优先核查原线程与 Collet 的持久关联；本期不新增检索 Skill |
| W01 `context-collab-task-context`（已有，C 下原包 `SKILL.md:8–23`） | 当前 Worker 已收到受信派发及 `read_dependencies` 绑定，使用 `task_id`、`attempt_id` 和请求标识 | 校验冻结 handoff、阶段、依赖和前序产物，供本棒执行、提案及报告。不能用聊天记录或仅有的 Collet ID 拼出执行身份 |

```diff
# H/SKILL.md:17–67、H/references/product-api.md:90–118，拟增任务专属说明
+ task：正文逐项保留原话、交付、背景与资源、正式验收、禁止项、已知影响。
+ 正式创建校验本轮 Policy 回执与原题一致，不用历史候选代替当次证据。
+ 用户点名优先于已采纳的可靠推荐；无可靠目标省略选择器，不得漏传场景降级。
+ status 查各根当前 Stage 与正式产物；messages 不作证据。缺口按授权干预。
```

U06 保留原 TaskSpec：`goal`/`supplement` 原样保留，`background`/`resources` 记录已有工作、证据及来源，`deliverables` 表达剩余协作目标，基础与正式验收核对增量证据和总体交付。`--remaining` 不进入后端，不新增 REST 或快照字段。U05 回执缺失或不匹配时停止，不以普通模式或直接建群替代。值班 Agent 保留原有业务能力；Worker 按受信派发读取上下文、执行、提案与上报。没有自动恢复能力时明确说明。

### 决策 D04｜U04 任务路由推荐，U06 传递，Host 校验并招募（AC05）

`context-collab-task-route` 由入口模型按需调用。职责与能力判断是内部依据，`recommended_bot` 是主要输出。Route 不建单、不派发、不控制工作流；Scope Hook 限定合法范围，Host 在范围内落实已采纳目标。

`--message` 与 `--supplement` 保留原话与补充，`--remaining` 描述待协作目标；`--supported` / `--missing` 仍可表达能力覆盖与缺口，不将已完成工作当作待办。用户已点名或已有可靠目标时可跳过 U04，不伪造用户点名或推荐回执。目标来源与 U06 校验不符时先澄清，不能篡改输入。

本地规格用 `target_source=user_explicit` 配 `user_target`，或 `business_selected` 配 `business_target`，二者互斥且须和 CLI 选择器一致。无固定目标时可用 `external_domain` 或 `none`。缺口模式下 U04 对 `[goal, supplement或空串, deliverables数组]` 的紧凑 UTF-8 JSON 求 SHA-256；U06 重算，不采纳过期推荐。U05 不以缺口分值推断原题资格。U05 以 `task_spec` 接收不含 `final_criteria` 的完整规格，U06 从独立的创建输入重算验证。这些来源与摘要均不进入 REST。

```bash
# 示例：仅下游证据待协作；已完成的定位记录随 U06 资源交接。
python3 scripts/route.py --message "$GOAL" --supplement "$SUPPLEMENT" \
  --remaining '核实 UCT2.0 最终响应及后续核身处理' \
  --missing '下游处理证据'
# 只有可靠映射才采纳；无推荐不等同于能自行解决。
```

```jsonc
// C/context-collab-task-route/SKILL.md：内部语义，bot_key 不进入通用请求
{"capability_coverage":"none","recommended_bot":{"bot_key":"featurepro","bot_name":"FeaturePro"},
 "supported_capabilities":[],"missing_capabilities":["平台侧迁移诊断"],
 "recommendation_source":"external_domain","degraded":false}
```

记录目标来源、已采纳选择器和实际首棒。只发送可核实的当环境 ID 或规范名之一。指定目标不可用不静默替换；剩余目标变化后重新核对推荐与验收。无可靠映射时可省略选择器，但当前框架仍允许符合条件的发起者入选，不能承诺排除自身；若必须由他人执行且无法保证，先确认目标或报告受阻。

### 2. 场景声明与策略选择（AC04、06）

```diff
# H/scripts/product_client.py:102–116,156–205，仅 HandOff create
+ add_optional_task_scenario_and_exclusive_target_flags(parser)
+ if scenario_is_present: collaboration['scenario'] = validate_scenario(args)
+ if selector_is_present: parameters['target_bot'] = validate_selector(args)
# B/adapters/http/task/product_profiles.py:128–155,291–332,413–470
+ class CreateSelection(CollaborationSelection):  # 仅 ColletCreate 使用
+     scenario: Literal['task'] | None = None  # 显式 null 另拒绝
+ intent = extract_create_only_fields(private_body)  # 剥离保留字段，再转为通用 options
+ if intent.is_legacy: return existing_create_path(private_body)
+ return await create_with_trusted_binding(intent, binding)
```

同文件 60–71 的固定 actor 不提供调用方证明。由部署侧保护原有受信创建路由和身份来源；普通创建不可借助任意参数、Profile、内联 DSL 或内部未授权调用触发新能力。`L/collaboration_dsl/options.py:58–96` 严格验证通用选项，推荐单独传服务端私有创建上下文，不向所有 options 增加可选空字段。

```python
# L/product_profile_service/task_recruitment.py（拟新增）
def task_admission_scope(admission: TaskAdmission): ...
def bind_scope(intent, policy_version) -> CandidateScopeBinding: ...
def resolve_unique_target(selector, authorized_directory) -> str: ...
# 复用受信入口和现有租户环境，场景只决定范围和首棒约束。
```

```diff
# L/product_profile_service/{contracts.py:134–161,service.py:367–416}
+ task_intent: TrustedTaskIntent | None = None  # 仅受信内部创建传递
# L/collaboration_runtime/service.py:156–157,362–403
+ register_task_scope_if_configured()  # task 启用时须已注册，缺失拒绝，不覆盖公共默认项
```

### 决策 D05｜任务专属 Hook，旧名单作为单一数据源（AC06）

`B/core/task/task_center/task_service_relay.py:35–93,230–259` 已有分环境候选表及旧搜索后过滤。首期将名单数据与旧搜索行为分开，复用同一目录，保留 A 组名称、顺序和返回语义。下列为目录映射断言，不在 Skill 硬编码生产 ID。预发原名只作内部映射，生产名称是推荐、展示、评测的唯一标准。

```python
# B/core/task/task_center/duty_candidate_catalog.py（环境身份以当前目录实现为准）
# key → 规范名；prod 六项，pre 只含前四项，按逻辑键关联而非数组位置
canonical_names = {'rp_plus':'RiskProfilePlus BOT','uct2':'UCT2.0 值班助手',
                   'aliuct':'aliuct 值班助手','featurepro':'FeaturePro',
                   'penalty':'处罚中心官方答疑助手','yofa':'yofa-agent'}
def resolve_local(env, key_or_canonical_name): ...  # 本环境唯一身份，缺项不跨环境
def duty_candidates(env): ...  # 旧查询所需本地显示名、ID、描述和顺序
```

```python
# L/product_profile_service/candidate_scope.py（任务专属 Hook 草图）
directory = trusted_catalog.require_environment(env)  # 由组合根注入，非客户端输入
allowed = resolve_authorized_scope(reference)  # 不能直接使用 public
entrants = {initiator} if may_execute_duty(initiator, env) else set()
ids = (directory.duty_ids | entrants) & allowed
if not ids: raise Invalid('empty task candidate scope')
return CandidateScope('allowlist', tuple(sorted(ids)))
```

`L/product_profile_service/candidate_scope.py:18–94` 无 Space 时可回公共发现，任务专属 Hook 禁止此回退。入口不属于旧后继名单，必须独立核对可承接资格；平台发送者排除、实时 Skill 检查仍有效。`B/core/task/context_collab/g1_secure_govern/candidate_scope.py:42–154` 约束直接指定和派发。普通路径不改。旧 `search_catalog` 结果为空则空，非空命中只保留交集，非空未命中返回环境名单；`L/collaboration_host/candidates.py:173–185` 白名单不会重新语义检索。后继语义命中与历史执行者排除另做差距回归，不把它们做成全局静态范围或宣称已等价。

### 3. 幂等与初始目标（AC05–06、08）

```diff
# L/collaboration_runtime/service.py:386–444,552–625,653–709
+ # 保留旧 request_key 和原请求指纹分支；任务请求加入已验证主体、场景及原始选择器。
+ # 在动态映射、名称解析前核对原回执；认证和原回执归属校验仍必需。
+ if existing: return replay_or_conflict(existing, original_request_fingerprint)
+ binding = bind_scope(task_intent, policy_version)
+ target = resolve_target_if_present(task_intent, binding)
+ # 仅任务快照写入规范身份、策略版本；与现有回执同事务提交并重算摘要。
```

新请求授权与历史回执访问分开；若创建并发，复用现有事务竞争检查，失败方回读已提交的同一回执。映射升级、目录改名或重启不能将同次初始招募改派。绑定与目标只从受信快照读取，不解析正文。

```diff
# L/collaboration_dsl/templates.py:224–248、compiler.py:9–17；保持公开 open 参数白名单
# L/collaboration_runtime/interpreter.py:185–197,594–621，初始节点专属的内部元数据
+ # 初始 open 由受信 HandOff 创建路径标记；动态后继节点没有此标记。
+ if trusted_initial_recruit_target(record):
+     payload['target_bot'] = trusted_initial_recruit_target(record)
# L/collaboration_host/service.py:166–260，已有操作重放与过滤后、轮转前
+ if kind == 'recruit' and 'target_bot' in payload:
+     require_single_and_eligible(payload['target_bot'], eligible)
+     eligible = [payload['target_bot']]
```

开发前定位真实初始节点物化点，选择可信的执行记录元数据或受信 effect 装配点；不以调用次数、字符串路径猜测首棒，不把目标塞进全局 frame。`compiler.py:14` 当前只允许人数，故不把未获准参数暴露给通用 DSL。若需要修改编译或模板版本，先提交兼容设计复审。确认 Host 操作重放、对账与投递前资格校验均保留指定目标；不能只改正常路径。

### 4. 已确认的试点边界

首期仅灰度 Alisd。Policy 能力按需加载；未确认旧回执不是治理要求前保留 AC02。长任务自动交付须验证原线程恢复与去重，只有有界查询时不得宣称完整通过。每个任务最多一次已授权、无重复副作用的自动局部修订；重启后复用原干预标识并核验回执，不自动整轮重做或新建。

## Dependencies｜依赖

不新增后端依赖或服务。依赖原有身份与候选目录、Entry 按需加载和会话关联能力；缺失项登记阻塞，不用模型输入替代。

## Risks & Mitigations｜主要风险

- 已有固定入口身份不能区别场景：未确认部署侧信任边界前，不在消费侧启用任务请求；普通流量保持原逻辑。
- 任务漏传场景：受信任务消费端校验必传，普通入口不按文本推断。新旧调用方分别测线上的版本兼容前提。
- 任务资格变化：绑定不随默认映射漂移，但实时成员收缩生效。若既有派发恢复路径存在缺口，先补齐范围回归再放量。
- 执行能力差异：旧群组、公开承接、文件、导航、补参恢复与旁路分项评估，未达标不当作已等价；F4 等扩展不自动进入本期。

## Alternatives Considered｜取舍

- 不以 Bot ID 或产品名推断任务场景：相同 Bot 可发起两类协作。客户端不能直接绑定任意 Hook。
- 不用单元素全局白名单锁死后继，不靠 Hook 次数识别首棒；不以业务语义建议替代明确点名。
- 不把初始 open 换成 single 业务节点；不新设工作流、额外目标 Agent 或仅换执行框架的第三实验组。

## Rollout｜发布顺序

任务模式直接复用原 HandOff 的 `trusted_collet_creator` 和 `_trusted_initiator_binding`。不新增开关、五元组或签名请求头。原入口由部署侧限制访问并保证发起身份可信，固定 actor 不证明单个 Bot 身份。所有能使用该受信入口的调用方都可以显式选择 task；Alisd 试点由消费侧装配与既有访问控制实施，不是服务端独立白名单。任务仍需有效 Space、环境候选和实时执行资格。现有干预入口不能区分人工与自动，两者共用一次局部修订上限，整根替换拒绝。详见[实施报告](evaluation.md)。

兼容读取、Hook 注册与拒绝分支先行；确认所有服务实例支持后，灰度可信调用方，再启用 Skill。回退先停新任务创建，保留在途 Hook、快照读取和查询能力；禁止降级重发。跨版本不支持点名时明确告知用户。

## Test Strategy｜测试与验收

```python
# T/test_task_recruitment.py、T/test_task_scenario_http.py、T/test_duty_candidate_catalog.py（拟新增）
def test_canonical_prod_names_resolve_only_local_environment_ids(): ...
def test_legacy_search_empty_intersection_and_fallback_are_preserved(): ...
def test_remaining_work_not_completed_evidence_drives_recommendation(): ...
def test_same_bot_mixed_scenarios_are_isolated(): ...
def test_initial_target_then_open_and_single_obey_live_scope(): ...
def test_no_scope_or_ambiguous_name_never_falls_back(): ...
def test_replay_retains_target_after_directory_or_policy_change(): ...
def test_legacy_request_fingerprint_and_snapshot_unchanged(): ...
```

复跑 T 下候选范围和 H、I 的入口测试。对照同批脱敏问题，单 Bot 自主处理、跨 Bot 需求、已有任务跟进分别统计；仅协作组把漏转列为失败。保留用户端总耗时、首次有效动作、决定委托到 task 受理耗时、交付 P50/P95 和每成功任务成本。分别核实错误改派、未指定时自招、旁路建群、重复建单、通知与升级差异。记录脱敏证据，不推断线上效果。
