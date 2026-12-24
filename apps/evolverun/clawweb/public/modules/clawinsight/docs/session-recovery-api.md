# 会话自愈接口

## 历史离线仿真

登录态 `POST /api/insight/v1/monitoring/session-recoveries/simulations` 发起历史仿真，`cases` 接受 1～10 个 case。每个 case 独立复用现有任务流程；不增加页面创建入口，沿用任务详情展示判断、拟议消息、完整方案和取证过程。

```json
{
  "batch_id": "handbook-review-001",
  "cases": [{
    "request": {
      "event_id": "original-diagnosis-event",
      "delivery_key": "original-delivery-key",
      "diagnosis": "原始诊断文本",
      "tc_fault_label": "TC.MCP.PERMISSION",
      "target": { "entity_id": "example-owner", "bot_id": "default", "env": "prod", "engine": "OC" },
      "session_key": "agent:main:session:original",
      "session_id": "original"
    },
    "cutoff_node": { "message_id": "original-failure-message" },
    "cutoff_at_ms": 1792713600000
  }]
}
```

OC／CC 的 `cutoff_node` 为原会话 `message_id`；TE 使用 `trace_id`，可附 `observation_id`。截止节点包含在可见范围内，`cutoff_at_ms` 是对应的 Unix 毫秒时间，不可晚于当前时间。原目标与原会话沿用既有请求合同。调用方提供原始诊断和稳定节点，不能用当前会话代替原会话。仅 Owner 或管理员可发起；同一批次和 case 输入重试复用任务，输入不同返回 `409`；换批次创建新运行，保留旧结果。

HTTP `202` 返回 `{ "batch_id": "…", "items": [{ "event_id": "…", "delivery_key": "…", "task_id": "SR-…", "status": "accepted" }] }`。创建不要求解析当前 Bot 路由；Agent 按需使用原有会话、轨迹和日志工具，工具强制执行历史边界。允许只读环境调查，回执标明当前环境和查询时点；会话历史不能通过环境工具绕过边界。来源缺失或无法定位截止节点时返回不可取得，不默认读到最新。

消息建议作为 `assessment.message` 保存；环境决策进入原有 plan 阶段，完整方案提交后结束。`completed` 表示仿真产物已生成，effect 为 `not_intervened`；不发送消息、不执行方案、不投递线上业务通知或诊断结果，不允许审批或继续成为在线执行。详情、工具回执、日志归档和停止接口沿用现有实现。输入与边界责任见[离线仿真 Spec](../../../../../docs/clawweb/specs/clawinsight-session-recovery-simulation.md)。

以下在线自愈接口同步确认受理，效果等待超时和任务结束时通过异步结果接口回报。消息投递成功与原故障恢复分别表达；离线仿真不触发该回报。

仿真在 `assess` 和 `plan` 均可提交 `assessment.decision=owner_handoff`，保存拟直接转交 Owner 的说明和读取证据后结束，不强制生成方案。它仍为 `effect=not_intervened`，不设置真实转交的 `completion_reason`、不通知 Owner、不等待反馈。已有仿真决策保持兼容；接收此决策的后端需先部署，再更新会产出该决策的自愈包。

## 实时诊断自动触发（内测）

ClawWeb 在现有 `POST /api/insight/v1/internal/monitoring/diagnosis-events` 完成身份校验和诊断落库后，调用已装配的自愈任务服务。诊断发送端不增加自愈请求，也不修改上报 DTO。

自动触发同时满足：

- [合法 v4 实时诊断](monitoring-diagnosis-actions-v4.md)明确标记 `handlerName = NOT_COMPLETED`。有 TC 标签时为 `ALERT`，无标签时为 `PASS`，两者都可触发。已完成的任务保留原诊断及 TC 标签，但不自动触发；`UNRESOLVED` 和旧协议也不触发。
- `ce_bot_diagnosis_recovery_config` 中目标 Bot 目录身份与环境精确匹配，且 `recovery_enabled = 1`。直接创建入口同样校验；见 [Bot 诊断自愈配置](bot-diagnosis-recovery-config.md)。
- 原诊断有合法的原会话键和非空诊断文本。缺失会话键时，不使用物理 `sessionId` 或 `traceId` 替代。

白名单 JSON：

```json
{
  "allowed_bots": [
    { "bot_id": "example-bot", "entity_id": "example-owner", "env": "prod" }
  ]
}
```

每项仅包含 `bot_id / entity_id / env`，按完整三元组区分大小写精确匹配；环境为 `pre / prod`，不允许通配符、重复项或未知字段。`env` 指目标 Bot 环境。读取现有配置 Repository，使用现有管理员接口 `/api/evolve/app-config` 维护，不新增表、迁移、环境变量或凭据。代码不自动创建配置或填充内测名单。

配置不存在、`enabled = 0` 或名单为空时，诊断正常落库和 ACK，不自动创建任务。每次符合触发条件的上报重新读取配置，修改后即时影响后续自动创建；已创建任务按原流程继续。配置读取失败、启用记录的格式无效或自愈服务暂不可用返回 `503`，不会默认放行。

自动请求使用诊断的 `eventId / tcFaultLabel / botId / entityId / env / engine / sessionKey`；存在物理 `sessionId` 或有效的故障轮次 `traceId` 时，分别保存为可选的 `session_id` 和 `trace_id`。`diagnosis` 按“业务诊断＋系统诊断”保留原文本并校验总长，不静默截断。投递键固定为 `monitoring-<SHA-256(eventId)>`。不发送当前实时诊断未提供的 `error_location`，不发送 `execution_level`，沿用自愈服务默认 `approval`。无合法自愈输入时保存诊断、记录跳过原因并正常 ACK；自愈服务明确拒绝请求时返回不可重试的现有监控错误。

需要自动创建的诊断，只有自愈任务持久化成功后才确认上报；不等待 Agent 执行或最终效果。任务保存失败返回 `503`，复用诊断发送端原有持久队列与退避重试。重复诊断也执行同一触发检查；诊断内容冲突先返回 `409`，不会创建自愈任务。固定投递键复用已有任务，响应丢失、重启或并发上报不创建第二个任务。

诊断上报 ACK 继续使用原 `201 / 200` 和 `duplicate` 契约，不添加自愈状态。业务结果由现有自愈任务记录承载，不用诊断 ACK 表示恢复成功。结果回传由下述接收接口独立归档，不再次调度自愈。

与 2026-09-23《会话自愈对接协议 v2（最小实现版）》相比，创建请求的原必填字段不变；现有接口已增加可选的 `error_location / execution_level`、受理响应的 `task_id`、完整任务结果及其版本和证据，以及继续原任务接口。当前接口不要求新增独立服务 Token；旧文档中仅有 `delivery` 的结果不能代表完整任务结论。

## 创建任务

`POST /api/insight/v1/internal/monitoring/session-recoveries`

```json
{
  "event_id": "evt-20261010-001",
  "tc_fault_label": "TC.MCP.PERMISSION",
  "target": { "bot_id": "default", "entity_id": "example-owner", "env": "prod", "engine": "OC" },
  "session_key": "agent:main:session:original",
  "delivery_key": "evt-20261010-001-send-1",
  "diagnosis": "原 MCP 操作返回权限不足，任务未能继续。",
  "error_location": "原会话消息 m-18 的工具调用",
  "execution_level": "approval"
}
```

| 字段 | 必填 | 含义 |
| --- | --- | --- |
| `event_id` | 是 | 诊断事件编号，关联 `insight_monitoring_diagnose.event_id`。 |
| `tc_fault_label` | 是 | 错误标签；无标签时为 `null`。按一级类别选择手册章节；所有类别由自愈 Agent 判断并组织消息；手册只供自愈 Agent 参考。 |
| `target.bot_id` | 是 | Bot 业务标识。 |
| `target.entity_id` | 是 | Bot 所属实体／Owner 标识。 |
| `target.env` | 是 | 目标环境：`pre` 或 `prod`。 |
| `target.runtime_identity` | 否 | 原运行阶段、设备和发布版本，详见[运行身份字段补充](./session-recovery-runtime-identity.md)。 |
| `target.engine` | 是 | 支持 `OC`、`CC`、`TE`。OC／CC 优先读 NAS，失败时经受控 Shell 读会话文件；TE 只通过 AIVision／TCLog 轨迹调查原会话、验证触达和恢复效果，不调用会话 API，不使用 Shell。各引擎的实际修复效果需真实现场验收。 |
| `session_key` | 是 | 发生故障、需要继续的原会话键；不是会话名称或 `session_id`。 |
| `session_id` | 否 | 上游确认的物理会话 ID，只允许字母、数字、下划线和连字符。用于固定原会话文件，不替代 `session_key`。OpenClaw Cron 键若包含 `:run:<id>`，两者必须一致。 |
| `trace_id` | 否 | 上游诊断所指的故障轮次 ID，支持 1–128 位字母、数字、下划线或连字符。TE 初评据此查找故障轮次。 |
| `fault_at_ms` | 否 | 原故障时间（正整数 Unix 毫秒）。OC 自动触发沿用上报的 `occurredAt`，用于初评列表补查。 |
| `diagnosed_at_ms` | 否 | 本次诊断完成时间（正整数 Unix 毫秒），自动触发取诊断的 `diagnosedAt`。与故障时间、Task 创建时间分别保留；缺失时不推算。 |
| `delivery_key` | 是 | 本次尝试的唯一投递键。同一次请求重试复用，新尝试换新键。 |
| `diagnosis` | 是 | 脱敏诊断摘要，最多 8000 字符。 |
| `error_location` | 否 | 错误的具体位置，例如消息 ID、文件行号或工具调用位置。供 Agent 读取原故障证据。 |
| `execution_level` | 否 | 默认 `approval`；`debug` 只读分析并记录拟操作，`approval` 批准完整方案后修改，`automatic` 自动执行完整方案。需 Owner 配合的事项仍需确认。 |


请求采用 `snake_case`，不接受未定义字段。同一 `event_id + delivery_key` 对应同一任务；内容不同返回 `409`。

OpenClaw 读取优先校验原会话键的索引映射。索引没有该键时，可凭 `session_id`，或旧任务完整 Cron 键 `agent:<agent>:cron:<cron>:run:<id>` 中的 ID，在冻结的目标 Bot 和 Agent 目录读取同名文件，并校验文件头的会话 ID。不会使用已被下一轮覆盖的 Cron 基础键，也不会搜索其他 Bot。历史文件可读不代表消息可投递；发送消息仍要求原会话键存在且指向同一 ID，避免新建或误投会话。

HTTP `202`：

```json
{ "event_id": "evt-20261010-001", "delivery_key": "evt-20261010-001-send-1", "task_id": "SR-…", "status": "accepted" }
```

`task_id` 是后续查询和继续执行的标识；`accepted` 只表示受理。

错误响应为 `{ "error": "错误代码", "message": "原因" }`。`403` 无权操作，`409` 请求或状态冲突，`422` 字段／目标／引擎无效，`503` 执行依赖不可用。创建、继续任务及结果回传不要求额外的独立 Token。

## 异步任务结果

仅在**效果等待超时**或**自愈任务结束（成功、失败或 Debug 结束）**时，自愈服务向诊断服务的 `POST /api/insight/v1/internal/monitoring/session-recovery-results` 发送：

```json
{
  "event_id": "evt-20261010-001",
  "task_id": "SR-…",
  "result_version": 7,
  "status": "waiting_effect",
  "phase": "observe",
  "waiting_reason": "effect",
  "effect": "unknown",
  "intervention_status": "unknown",
  "result_text": "观察期限已到，尚未确认恢复，保存进度等待上游继续。",
  "evidence_ids": ["evidence-tc-example"],
  "evidence": [{ "evidence_id": "evidence-tc-example", "tool_call_id": "tc-example", "source": "session_read", "location": "原会话文件及消息位置", "excerpt": "原失败及重试回执的脱敏摘要" }],
  "delivery": {
    "delivery_key": "evt-20261010-001-send-1",
    "status": "accepted",
    "result_text": "已发送建议；原任务是否恢复仍需验证。",
    "result_payload": { "provider_message_id": "msg-example" },
    "started_at_ms": 1791590400000,
    "finished_at_ms": 1791590401000,
    "error": null
  }
}
```

| 字段 | 含义 |
| --- | --- |
| `event_id`、`task_id` | 关联原诊断事件与自愈任务。 |
| `result_version` | 已保存的结果版本。接收方按 `task_id + result_version` 幂等处理，旧版本不覆盖新版本。 |
| `status` | `waiting_effect` 效果等待超时、任务可继续；`completed` 任务结束；`failed` 执行或方案失败、任务结束；`canceled` 用户手动停止、任务结束。 |
| `phase` | `assess` Agent 判断初始干预方式；`observe` 观察消息或已有进展；`plan` 分析并形成方案；`apply` 执行完整方案；`verify` 验证原任务恢复。 |
| `waiting_reason` | 效果等待超时为 `effect`；任务结束为 `null`。 |
| `completion_reason` | 可选，`user_continued` 表示用户已继续原会话，自愈正常结束；仅与 `status=completed` 一起出现。任务详情使用 `completionReason`，列表和回传使用 `completion_reason`。不代表原任务已恢复，也不决定干预状态。 |
| `effect` | `recovered` 原故障已解除；`not_recovered` 有证据表明未解除；`unknown` 无法判断；`not_intervened` Debug 未实际干预。 |
| `intervention_status` | `none` 完整操作审计确认未实际干预；`performed` 至少一次干预已由实际回执或后续现场核实；`unknown` 无法确认是否发生过干预。新发送器始终提供；旧发送器和历史结果可省略，省略不等于 `none`。 |
| `result_text` | 本次等待结论、最终效果或执行中断原因，供展示。 |
| `evidence_ids` | 当前结论引用的已留存证据。 |
| `evidence` | 上述证据的来源、原文位置及脱敏摘要；完整原文由任务页面按审计引用读取。 |
| `delivery` | Agent 决定、经受控服务发送的初始消息投递明细，取得结果后才提供；其状态不代表效果。 |
| `delivery.delivery_key` | 该次消息的投递键；重试消息可能使用新的投递键，不用它代替任务结果版本去重。 |
| `delivery.status` | `accepted` 通道接受；`failed` 明确投递失败；`unknown` 未取得确定回执。 |
| `delivery.result_text` | 投递结果说明。 |
| `delivery.result_payload` | 已取得的脱敏通道元信息；可包含 `provider_message_id`、`session_id`、`message_id` 等字符串或有限数值。 |
| `delivery.started_at_ms / finished_at_ms` | 处理开始和结束的 Unix 毫秒。 |
| `delivery.error` | `accepted` 为 `null`；其他状态为脱敏原因。 |
| `error` | 可选的顶层错误说明，字符串或 `null`。 |

Owner 等待（包括到期释放容器）、阶段变化、审批、通知和人工标注只记录在任务内，不触发回传。

服务先保存事实与结果，再异步回报。回报失败重送原版本，不重发建议、不重做操作。同一任务可多次效果等待超时，每次生成独立结果版本；恢复和最终完成不会覆盖尚未送达的旧结果，按版本顺序回传。`completed + not_intervened` 是 Debug 演练结束；执行异常可以是 `failed + unknown`。

`intervention_status` 由控制面按整条任务的工具审计和已保存的 Owner 权限处理回执生成，累计所有 AIS 执行和重试，与 `status`、`effect` 独立。恢复消息须由受控原会话或轨迹读取确认本次投递键的实际消息；通道 `accepted` 只证明受理，尚未确认时为 `unknown`。环境操作须有成功执行回执或经现有 `reconcile_write` 核实为 `applied`；通用写入核实不能代替恢复消息的触达证明。超时、回执缺失、执行中的操作以及可能部分执行的失败均保留为 `unknown`；下发前拒绝、未领取操作或核实为 `not_applied` 不计实际干预。

Owner 权限处理回执须通过身份、控制面环境和当前处理事项校验，并成功持久化为带 `owner_request_id` 的 `owner_decision` 事件，才计为 `performed`。仅发出通知、普通转交、等待 Owner、方案审批或一般配合不计；连通性探测、无效或过期回调、保存失败不计，重复回调不新增干预事实。回执保存后即使 AIS 续接失败或再次等待 Owner，已确认的干预事实仍保留；回执本身不证明权限已生效或原任务已恢复，效果仍须后续核验。Debug 为 `none`。

只要已有一次确认干预，后续失败不抹除该事实；`performed` 不代表全部动作成功或原任务恢复。仅新建任务在既有上下文产物中记录完整审计覆盖；历史产物缺少该标记时，即使此前已完成存储迁移，也不能推断 `none`。内部标记不暴露给 Agent，不增加表或数据库字段。回传快照固定生成时的结论，不重写旧版本或补写历史字段。

结果回传使用 ClawWeb 已有服务地址和上述固定接口路径。发送器每条结果首次发送失败后最多重试 3 次，分别退避 1、5、15 分钟；次数与允许时间持久化，发送前通过任务版本条件更新领取资格，避免多实例同时发送。每轮只读取一页最多 5 个候选任务、串行发送最多 5 条请求，下轮从游标继续。超限后停止自动回传，完整结果仍保留，任务时间线记录停止原因与累计尝试次数；历史已超限记录不再发送。回传失败或停止不改变自愈任务的业务状态、恢复效果或干预事实。

接收端每次接收一个结果对象，按 `event_id` 找到原诊断行，将对象追加到 `self_healing_results`（MEDIUMTEXT 中的 JSON 数组；SQL NULL 视为空数组）。不创建空诊断行，不改变原诊断结论、`handler_name` 或原接收时间，也不读写闲置的数据库 `task_completed` 列。

同一行内按 `task_id + result_version` 去重：同键同内容成功但不追加（忽略对象键顺序，保留数组顺序）；同键不同内容返回冲突。不同键的结果均保留，允许版本乱序，按接收顺序追加。数组和 `latest_recovery_effect` 在同一次条件更新中保存。新字段仅存诊断最新效果（`recovered`、`not_recovered`、`unknown`、`not_intervened`），无回传为 SQL NULL。同一任务只有超过已接收最高版本的结果才能更新最新效果；旧版本仍保留在数组中。不同任务不比较版本号，以最后收到的有效新结果为准。重复回传不改变数组或最新效果。条件更新保证并发回传不会直接覆盖另一条结果，竞争重试耗尽则返回失败，由现有发送器重试。存量不是合法结果数组时返回失败，不清空或覆盖它。

HTTP `200`（新结果或重复投递）：

```json
{ "accepted": true, "eventId": "evt-20261010-001", "taskId": "SR-example", "resultVersion": 7, "duplicate": false }
```

重复结果的 `duplicate` 为 `true`。接收端业务错误格式沿用 monitoring：`{ "error": { "code": "MONITORING_…", "requestId": "…" } }`（内部接口不返回详细 message）。

| HTTP | code | 含义 |
| --- | --- | --- |
| 404 | `MONITORING_RESULT_TARGET_NOT_FOUND` | 原诊断行不存在。 |
| 409 | `MONITORING_RESULT_CONFLICT` | 同任务同版本已保存不同内容。 |
| 422 | `MONITORING_INVALID_RESULT` | 字段、类型、枚举或版本无效。 |
| 413 | 沿用请求体中间件 | 超过 128 KiB 请求体限制，不截断证据。 |
| 503 | `MONITORING_NOT_READY` | 数据库或表结构不可用、存量损坏、容量超限或并发重试耗尽。 |

非 JSON、语法错误和压缩请求沿用现有路由规则。结果对象不接受未知字段；`delivery`、`evidence`、`error`、`intervention_status`、`completion_reason` 可省略，其他顶层字段必需。`intervention_status` 提供时只能为 `none`、`performed` 或 `unknown`，接收端原样保留在 `self_healing_results` 中，不根据该字段改变诊断决策。旧结果与新结果可混存，历史缺省值不自动补齐。`result_version` 是正整数。没有新增证据条数限制，但总请求体必须满足上述大小限制。

接收接口尚未部署或回传失败时，任务仍可创建、执行并在任务页面查看；结果保留为待回传，成功响应后才记录为已回传。非 2xx（含 404/409/422）会持续重试，需修复拒收原因。部署须确认内部路径已有访问限制，接收端不单独增加发送方未提供的 Token。生产表需已存在可空的 `self_healing_results MEDIUMTEXT` 和 `latest_recovery_effect VARCHAR(32)`；应用仅校验，不自动执行生产 DDL。联调需确认真实结果体大小、目标数据库兼容性以及内部访问控制。

## AIS 执行恢复

CW 控制面负责 AIS 派发、启动与执行中断后的有限恢复。同一个自愈 Task 内最多自动重试两次，分别退避 20 秒、60 秒；失败次数和下次重试时间保存在现有 Task 配置中，服务重启不重置预算。每次重试创建新的 execution 和辅助 `agent_execution` Step，保留业务阶段、完整方案、Owner 决策、证据和操作审计。辅助执行失败不直接改变业务 Task 的终态。

已取得 AIS 作业编号时，先确认旧作业结束，再创建替代执行；查询失败或状态未确认时保持待重试，不并行启动。租约过期的运行中作业先请求停止，并等待终态。未取得派发回执时不推断作业未创建：先撤销旧执行票据，使旧执行不能继续调用受控工具。旧回调不能推进或终止替代执行。

恢复前等待尚在执行的工具调用回执；租约到期仍无回执的写操作记为 `unknown`，未派发的调用取消。新 Agent 读取已保存进度，未知写入必须通过现有读取和 `reconcile_write` 核实，不能从头重放消息或方案操作。

重试过程只记录任务时间线，不逐次回传上游。重试成功后继续原流程；预算耗尽或 Base 明确回报不可重试时，结束任务并回传 `failed + unknown`，`result_text` 保留脱敏失败原因、作业编号（已取得时）及重试情况。方案执行失败、Agent 明确回报受阻仍按原业务流程结束，不自动增加修复方案。等待 Owner、等待效果或已结束任务不会因 AIS 退出而变为失败；外部停止未过期的作业不自动重建。

Agent 临近 Base 截止时可在 `waiting_owner`、运行中的 `observe / verify`，或已有 Cron 等待窗口的 `assess` 回报 `release`。控制面核对当前执行、状态和阶段，只结束该 execution，保留业务等待窗口，不计入失败重试。仍在运行的任务按原阶段续接；观察窗口到期时按等待效果流程收口。

## 继续等待效果的任务

`POST /api/insight/v1/internal/monitoring/session-recoveries/:taskId/continue`

返回 `202 { "status": "accepted", "task_id": "SR-…" }`。仅用于 `waiting_effect`，恢复同一个 Task 的暂停阶段；可创建新的 execution 和容器，但保留已有方案、操作、判断、证据及待回传结果，先读新现场，不重发初始建议。再次调用创建接口不会代替此继续接口。Owner 等待由任务页面确认完整方案后继续；等待到期释放执行，之后确认会为同一任务启动新容器。

## 单条历史效果补验

`POST /api/insight/v1/monitoring/session-recoveries/:taskId/effect-recheck`

Owner 或管理员在原任务控制面调用，传入 `{ "request_id": "调用方生成的稳定标识" }`。
`202` 返回 `{ "task_id", "execution_id", "status": "accepted" }`。源任务已有确定结论但诊断未收到，且没有待发送的确定结果时，复用结果队列，返回
`{ "task_id", "result_version", "status": "result_queued" }`，不启动 AIS。同任务同请求标识返回原回执。
`409` 的 `error` 区分在线仍可续接（`online_resume_available`）、在途执行或工具（`execution_pending`）、
已有结论（`effect_already_known`）和并发冲突（`recheck_conflict`）。

仅允许读取原会话和证据、提交本次效果判断。新结论需要确证曾经发生干预，并引用本次成功读取的受控证据。
结果为 `unknown` 时只记录本次补验结果。补验不改变业务状态、阶段、结束原因和创建时间；不发消息、群通知或 Owner 卡片。
写回前重新核对在线续接策略、当前执行和最新诊断结论。AIS 执行器必须以 `effect_recheck: true` 提交只读验效回报；旧包的普通观察回报不写入补验结果。

复用既有任务详情查询进度。Owner 或管理员可读 `effectRecheckFacts`，其中有在线占位、执行及干预事实；
`executions[].effectRecheckRequestId` 关联单次调用，时间线的 `effect_recheck_outcome` 区分业务判断，
`result_version` 对应 `result-<version>` 或 `result-stopped-<version>` 回传事件。
诊断接收后，由离线同步按任务原创建日更新指标。回传成功不等于 DI 已同步。

## 任务页面与决策

任务入口：`/insight?module=monitoring&recoveryTaskId=<task_id>`。

页面查询、分享设置、决策和人工标注使用现有用户登录身份。任务 Owner 或管理员可查看。Host 接入 Bot 协作者校验时，当前协作者也可通过链接只读查看对应真实 Bot 的自愈详情及工具证据，按任务的 Bot ID、Owner 和目标环境核对权限。Owner 或管理员可开启分享，让其他登录用户通过任务链接只读查看方案、时间线、效果和工具调用证据。方案确认、配合事项确认、人工标注和修改分享设置仍仅允许 Owner 或管理员。Agent 原始会话日志下载沿用现有日志接口的 Owner／管理员权限。

分享开关沿用自进化的 `ce_tasks.config_json.shared`，未设置视为关闭，不新增表或迁移。详情响应的 `shared / canOperate / canManageShare` 表达当前分享状态及当前用户的操作权限。公开分享或 Bot 协作者权限撤销后，已无其他访问授权的用户读取详情或证据时返回 `403`。分享设置不推进任务阶段、不重新执行 Agent、不触发上游结果回传。

详情的 `executions` 从现有 `agent_execution` Step 只读生成，按执行次数升序返回 `executionId / attempt / status / jobId / jobUrl`，不包含执行票据或归档上传地址。`jobUrl` 由 Host 的现有 AIS 服务生成；未取得作业编号或 Host 未提供链接时相应字段为 `null`。页面以时间线事件的 `payload.execution_id` 关联具体执行，在该条记录旁展示对应 AIS 作业链接；派发失败未取得编号时明确展示，不指向其他轮次的作业。读取不补写历史事件，也不改变任务状态或回传结果。

监控页面展开诊断记录后，在记录顶部展示对应自愈任务的当前状态和一个查看入口。通过诊断的 `diagnosisId`（即 `event_id`）关联，任务编号悬停可见；没有可查看任务时不显示入口。

```text
GET  /api/insight/v1/monitoring/session-recoveries?event_id=…
GET  /api/insight/v1/monitoring/session-recoveries/tasks
GET  /api/insight/v1/monitoring/session-recoveries/:taskId
PATCH /api/insight/v1/monitoring/session-recoveries/:taskId/share
GET  /api/insight/v1/monitoring/session-recoveries/:taskId/tool-calls/:toolCallId
POST /api/insight/v1/monitoring/session-recoveries/:taskId/decision
POST /api/insight/v1/monitoring/session-recoveries/:taskId/annotations
POST /api/insight/v1/monitoring/session-recoveries/:taskId/terminate
```

任务列表按登录用户分页，支持 `page`、`pageSize`、`botId`、`env` 和 `status`。传 `includePresentation=true` 时，根据已保存的诊断报告和处理事件补充 `overview`、`startAtMs`、`endAtMs` 和 `completionReason`。缺少对应记录时省略该字段。

可选的 `spaceId` 使用当前空间标识。宿主核验用户的实时空间访问权限并读取该空间的完整 Bot 目录，列表在原登录用户范围内按 Bot、归属实体和环境精确过滤，再统计总数和分页。空目录返回空列表；空间不可访问、目录未配置或读取失败时拒绝查询，不退回无空间范围。省略 `spaceId` 的现有 ClawWeb 调用保持原行为。TeamClaw 列表始终传当前空间；切换空间时清除上个空间的 Bot 筛选、页码和任务详情，首次直接打开的详情链接仍保留。

列表可复用已核验的空间 Bot 目录，按完整 Bot、归属实体和环境匹配返回可选 `botName`。详情在任务读取授权通过后，由宿主查询同一目标的实际名称；查不到名称或目录读取失败时省略该字段，仍返回已授权的任务。名称仅用于响应展示，不写入任务目标、历史请求或持久化状态。未装配名称查询的宿主保持原有响应。

任务详情可传 `includeDiagnosis=true`。任务鉴权通过后，按任务对应的事件、Bot、目标环境和原会话核对诊断上报。匹配时返回 `diagnosis`，包含诊断时间、问题类型、诊断时的任务状态和诊断原文。

分享设置请求：`{ "shared": true }`（关闭为 `false`），返回更新后的任务详情。仅布尔值合法；重复设置同一状态幂等。

停止请求：`{ "reason": "用户手动停止任务" }`，仅 Owner 或管理员可调用。原因可省略；提供时须为 1–500 字符的非空文本。允许停止 `running / waiting_owner / waiting_effect`；已完成或失败的任务返回 `409`。

服务先保存 `canceled`、停止人、时间和原因，阻止后续干预与自动重试，再结束执行票据并停止 AIS。返回更新后的详情及 `termination: { status, aisJobId }`。状态为 `remote_stopped`（AIS 已结束）、`remote_stop_failed`（停止未确认，可再次调用）或 `stop_pending`（尚未取得作业编号；迟到派发回执返回后补停）。详情及对应 `executions` 也保留实际 AIS 停止状态。

重复停止同一已停止任务不会重新执行业务动作或追加最终回传，只重试停止 AIS。任务停止不自动撤销已完成操作；已有调查、方案、工具审计和效果判断保留，进行中的写操作按结果未知留档。迟到的 Agent／AIS 回报不能推进任务。人工停止以 `canceled` 回传一次终态；上游继续接口不恢复已停止任务。

方案确认请求：`{ "plan_digest": "…", "approved": true, "cooperation_done": true, "feedback": "已处理所需配合事项" }`。配合事项不为空时必须确认完成；决策绑定完整方案摘要，不能改写已确认的决策。

标注请求：`{ "layer": "effect", "correct": true, "reason": "原操作前后已核验", "evidence_ids": ["…"] }`。`layer` 为 `delivery / response / effect`；`correct` 为 `true / false / null`。标注追加保留，不覆盖 Agent 的判断。


### TeClaw Cron 只读调查

使用 `runtime_inspect` 的 `engine_read` 调用 `GET /api/v1/bot/cron` 列出任务，列表请求不带查询参数。用列表或原创建回执中可与当前会话核对的任务 ID 查询详情或 `/runs`，仅 `/runs` 支持 `query.limit`。自愈工具拒绝 TeClaw 的 `/cron/running` 和使用当前 `session_key` 中 `c_…` 标识的详情或历史查询。无法定位任务时，保留 Cron 状态未知并继续核对原会话轨迹。

### Cron 发送前观察

真实非 Debug 的 OpenClaw Cron 尚在运行、且本次未发送恢复指引时，Agent 在现有阶段回报接口提交：

```json
{"kind":"assessment","phase":"assess","decision":"wait_cron","summary":"本轮 Cron 的实际进展、运行状态及等待依据","evidence_ids":["受控现场读取的证据 ID"]}
```

任务仍为 `running / assess`，后端在既有 Task JSON 保存 `cronWait: { startedAt, deadlineAt }`，首次设置固定 5 分钟期限。重复评估、新日志和执行恢复均不延长期限，runner 复用约 60 秒的轮询续跑 Agent。到期再次提交 `wait_cron` 返回 HTTP 422，要求按最新证据收口。窗口内本轮已结束时，仍可使用原评估分支，离开评估后清除 `cronWait`；发送成功后的效果观察沿用原期限。

宿主提供查询能力且 `tools.bcs_session=true` 时，OpenClaw 自愈可按需调用 `runtime_inspect` 的 `bcs_session` 操作。传入本轮 `session_read` 已核实的 `sessions_send` 完整 `sessionKey`，目标身份和环境由任务绑定。返回群 ID 或直聊的历史收发双方、当前好友关系，不返回消息正文。无法唯一确认参与关系时返回 `unknown`，不能据此断定会话失效。仿真和离线补验不开放当前关系查询。

仅运行时 Repair 在支持 mcporter 的引擎上声明 `tools.mcp_list_tools`。通过 `runtime_inspect` 提交 `operation=mcp_list_tools`、`serverName` 和审计字段，不接受客户端配置路径或业务参数。绑定会话时，先在本次执行读取原 mcporter 命令与配对回执，沿用其工作目录或显式配置。OpenClaw 未记录单次工作目录时可核对本轮读取的同会话首行目录。无会话时使用当前目标的有效配置。超过 500 项或 16 KiB 时拒绝标记完整。完整且非空的 `toolNames` 只证明此时可以发现这些工具，不能证明业务调用成功。自愈任务不开放此操作。

`runtime_inspect` 增加只读操作 `mcp_schema`，参数为精确 `serverName` 和 `toolName`；可选 `path` 仅表示已核实的 mcporter 配置文件绝对路径，非 API 地址。省略时用目标 Bot 内固定的 `mcporter config get <server> --json` 读取精确服务的本地来源，校验名称、绝对路径、注册及激活状态后再查 Schema；来源缺失或不支持时返回 `mcp_config_unresolved`，不扫描候选目录或猜路径。配置来源与策略层均接受 JSONC 注释和尾逗号，字符串内容保持不变，语法错误不当作有效配置。自动模式按 HOME/项目或环境覆盖层取最终策略，显式模式只用指定配置；两者统一按原生 mcporter 归一化名单：去除首尾空格，名单为空或未指定时不筛选，非空且启用时仅允许名单内服务，拒绝发生在目录查询之前。显式路径不可读时不替换配置，沿用执行票据、冻结目标和工具审计。仅在支持 Shell/mcporter 的目标中读取元信息：固定 `mcporter list` 参数，会话自愈从同次执行已审计的原会话读取中配对 mcporter 调用和工具回执，按原工作目录、目录头部的项目来源或原命令显式配置查询。来源缺失或冲突返回未覆盖。配置来源解析与 Schema 读取共用 20 秒预算，目录最多 4 MiB，选中定义最多 16 KiB。输入及返回的输出 Schema 均检查引用；未声明 `$schema` 时按 MCP 默认 2020-12 处理；已声明时分别使用 draft4/6/7、2019-09、2020-12 的关键词、引用同级语义和布尔 Schema 规则，不混用草案。现代默认元 Schema 继续将 `definitions` 作为 `$defs` 的兼容别名核对。仅支持同一根资源内的本地 JSON Pointer 与当前草案的唯一命名锚点；示例和默认值不自动作为 Schema 遍历，但显式引用指向的合法 Schema 会按需核对。嵌套资源作用域、动态/递归引用或未支持的词汇表明确返回未覆盖，不当作完整解析。服务未注册/未激活、目标缺失/歧义、引用未解析或读取超限均不提供完整覆盖；只有成功回执的 `readCoverage.complete=true` 可作为当前目标定义依据，不执行 MCP 业务工具。旧后端不支持该操作，先发布后端再更新声明此操作的 Skill 包。

Agent 通过已有 `runtime_inspect` 的 `engine_read` 查询 `GET /api/cron/running`，结合执行历史与原会话核对本轮；空列表、索引缺失或当前文件末尾不证明本轮已完成。消息工具对正在运行的对应 Cron 返回 `cron_run_running`、`dispatched=false`；状态不可核实则返回 `cron_state_unavailable`，均不实际发送。

到期刷新后仍在运行或本轮结果未确认，按 `owner_handoff` 协议转交并结束，说明具体 Cron、已观察时长、实际进展、待核查事项和未发送消息的事实；未知结果使用 `effect=unknown`，不宣称 Cron 已超时失败。用户续聊和其他独立、已核实的转交条件继续适用。Debug／仿真及已 accepted／unknown 投递后的效果回收不进入此等待；没有新增数据库表、业务状态或 AIS Base 配置。

### 用户续聊后正常结束

任何活动阶段核实原始故障后已有真实用户新消息时，Agent 回报
`{"kind":"blocked","phase":"当前阶段","reason":"user_continued","summary":"续聊位置和依据","evidence_ids":["已保存的读取证据ID"]}`。
控制面要求引用成功的 `session_read`／`trajectory_read` 审计，正常收口为 `completed`，记录 `completionReason=user_continued`，结束当前执行并清除等待／重试期限；不新增业务任务状态、不进入方案、不重放动作。
`effect` 保留已有证据结论，缺少判断时为 `unknown`；`intervention_status` 继续由任务全量审计生成，已有干预不会被让路抹除。
页面和群通知显示“用户已接手，自愈已让路”。统计单列该结束原因，不计为执行故障，也不能将 `completed` 直接计为恢复成功。
没有该原因的既有 `blocked` 表示自愈工作流本身无法继续，不表示原业务未恢复。真实非 Debug 任务在 `assess` 已有 `accepted`／`unknown` 的初始消息投递记录时，普通 `blocked` 返回 HTTP 422，要求回报 `assessment`、`decision=message` 后进入效果回收；不重发消息、不把未知投递当作触达。`observe`／`verify` 的普通 `blocked` 同样返回 HTTP 422，要求以 `observation` 如实回报 `recovered`／`not_recovered`／`unknown`。原业务未恢复在 `observe` 进入完整方案，在 `verify` 结束处理；证据不足保持 `unknown`。投递前受阻或明确投递失败、方案分析后确实无法修复等仍可按原失败流程回报普通 `blocked`；用户续聊、明确目标不可用及手册要求的 Owner 转交不受此限制。未知原因拒绝。先部署结果校验后端，再更新自愈包；没有新建数据库表、字段或 AIS Base 配置。

回报引用了不存在的证据 ID，或 `message` 判断缺少已保存的投递／拟发送记录时，返回 HTTP 422 并说明可纠正字段。纠错保留已核实的业务判断，证据引用必须使用工具返回的完整 ID。普通 `blocked` 省略 `reason`；执行归属、阶段或版本冲突继续返回 HTTP 409。

当 bootstrap 的 `blockedReasons` 包含 `insufficient_evidence`，真实非 Debug 任务可在尚无 accepted／unknown 投递的 `assess` 或 `plan` 回报 `blocked.reason=insufficient_evidence`，用 `summary` 说明证据缺口并提供已有 `evidence_ids`（可为空数组）。服务以 `completed` 正常结束本次调查，回传 `completion_reason=insufficient_evidence`，保留已有业务效果（尚未确认则为 `unknown`），记录 termination 事件；不增加执行失败次数，不宣称无需自愈或恢复成功，也不触发该次收口通知。历史 failed 记录不自动改写。`observe`／`verify` 仍提交 `observation` 并沿用效果等待；其他阶段、仿真和 Debug 拒绝此原因。后端先部署，新包按能力声明使用。

权限待办和普通 Owner 转交均要求引用本任务成功的 `session_read`、`trajectory_read` 或 `runtime_inspect` 审计证据。读取成功只证明取得了现场，具体权限及人工处理条件由 Agent 对照适用手册和真实回执核实。

`blocked.reason=target_unavailable` 将自愈流程正常结束为 `completed`，同时回传 `completion_reason=target_unavailable`、`effect=unknown`。该结论必须引用已留存的受控工具证据，且对应审计中有 Provider 明确返回的 `target_unavailable` 错误；普通 HTTP 404、会话缺失、超时或模型断言均不足以成立。页面显示“目标不可用”，不算自愈执行故障，也不宣称业务恢复；是否干预仍由实际工具审计判断。

### Owner 业务交接内容

支持 `bootstrap.ownerHandoffProtocol=session-recovery-handoff/v1` 的服务，在 `kind=owner_handoff` 中接收独立 `handoff={"summary":"具体问题说明","instructions":"Owner处理事项"}`。两项都是非空、无凭据的 Markdown 文本，各最多 1024 个 UTF-8 字节；问题说明简洁呈现仍阻碍原任务的实际问题，处理事项保留全部必要缺项、权限对象和已核实入口。它们由同一次 Agent 判断提供，不增加独立模型调用，不包含通知呈现或互动控制信息。主 `summary` 继续保存完整调查、判断和依据。

普通转交将 `handoff` 保存于终止事件。服务通过 `bootstrap.ownerHandoffReasons=["owner_material_needed"]` 声明可选业务原因；确需 Owner 补材料时填写 `handoff.reason="owner_material_needed"`，后端只对该类普通转交发送 Owner 通知，仍受现有通知开关约束。省略原因的旧结果及其他普通转交不发送 Owner 通知；不按正文关键词推测原因，也不补发历史任务。未知原因或同时提交材料原因与 `owner_request` 返回 422，不改变状态。权限待办复用相同交接内容写入既有 `ownerRequest.summary/instructions`，完整报告保留在 waiting 事件。新协议中的 `owner_request` 仅标明 `{"reason":"permission"}`。旧结果仍可省略 `handoff`，权限待办仍接受原 `owner_request.instructions`；存在冲突的两份处理事项会被拒绝，避免发送含糊指引。新包只在收到协议声明时输出 `handoff`，先部署后端再更新自愈包。

交接内容不从 `effect` 拼接，不从自由 Markdown 标题中猜取，也不把调查报告的开头当作 Owner 事项。交接文本保留完整。补料通知由宿主提供原会话链接，追加在既有 `instructions` 中；合并后超过卡片 1KB 上限时明确指向任务详情中的完整清单并保留可容纳的原会话链接，不截断材料项、操作或 URL。旧结果超长时同样指向完整说明。Bot 和逻辑会话等定位字段沿用原任务身份。没有新增表、业务状态、应用配置或模板变量。

### 普通转交 Owner 自行处理（省略 owner_request）

Agent 根据适用手册及当前现场，确认原任务仍受阻、现有恢复方法无法安全解除且需要 Owner 处理，或满足明确的发送前观察到期条件时，回报
`{"kind":"owner_handoff","phase":"当前阶段","delivery":"confirmed|unconfirmed","response":"acted|replied|none|unknown","effect":"not_recovered|unknown","summary":"原任务实际进展、剩余阻塞、现有恢复路径不可执行的现场依据及具体 Owner 事项（Markdown）","evidence_ids":["受控现场读取返回的完整证据 ID"]}`。
此结果表示处置决定，不使用普通 `blocked` 的错误原因表达；控制面不识别具体故障类别。`assess`、`observe`、`plan`、`verify` 均可提交，不能在 `apply` 执行环境动作中途切换，Debug／仿真禁止真实转交。

服务校验当前任务、执行归属、版本及已保存的现场读取证据，发送不带确认操作的 Owner 卡片并记录回执。必要补料属于普通转交，说明具体缺项及回原会话补充的方法。
不创建方案、不进入等待确认／配合、不再执行或验证，结束为 `status=completed`、
`completion_reason=owner_handoff`；恢复效果独立于转交决定，使用本次 `effect` 更新 `judgment.effect`，干预情况仍由实际审计计算，通知不算干预。`delivery`／`response` 成对提交并保存，复用普通效果回报的校验：`confirmed` 必须有受控读取核实当前投递标识的证据，`acted`／`replied` 必须先确认本次触达；未发指引用 `unconfirmed`／`none`，关联证据不足用 `unknown`，不因转交自动推断触达或行动。旧包同时省略这两个字段时保留已有判断，无判断则为 `unconfirmed`／`unknown`；单字段、无效值或无触达证据的确认返回 422，不结束任务或发送通知。新包明确回报 `not_recovered` 或 `unknown`；旧包省略 `effect` 时沿用已有判断，无判断则记为 `unknown`，不自动推断未恢复；已有恢复结论仍须走正常效果流程。`not_intervened` 不适用于真实转交，其他无效效果值返回 422 且不结束任务或通知。
通知失败或禁用时同样结束，但页面不得显示“已通知”；展示尚未解除的阻塞、Owner 处理指引及真实通知状态。通知回执与任务结束均保存在原时间线，无新增数据库字段或配置。

有现场依据、符合权限的纠正、有限重试或剩余步骤续接路径时必须先执行恢复，不能以优化建议、诊断标签或 Cron 本轮结束代替无法干预的证据。原任务已恢复时按正常效果流程完成，优化建议写入完成总结并随现有结果通知提供，不进入 `owner_handoff`，不等待修改或重跑验证。转交显式回报 `effect=recovered`、省略效果但沿用的已有判断为 `recovered`，或试图直接把已有恢复改成未知／未恢复，均返回 422，任务不结束、不通知、不改变已核实的效果；新的阻塞需先通过正常观察回报实际变化。独立权限申请按下节等待反馈；环境修复所需动作及方案内配合仍进入完整方案；普通消息干预后的 `observe.effect=not_recovered` 仍推进 `plan`，不自动转交 Owner。

兼容与发布顺序：通用转交依赖支持 `owner_handoff` 的结果发送／接收后端和页面。旧包的 `blocked.reason=mcp_permission_required` 在 Agent 回报入口转换为通用转交并明确 `effect=not_recovered`，之后生成 `completion_reason=owner_handoff`；历史任务与待发送结果中的旧原因仍可读取、展示及回传，不迁移既有记录。新 Skill／Wrapper 不再输出或依赖 MCP 专属原因。

本次新通用 Skill 手册需先随自愈包上传，再部署包含 `TC.SKILL` 新候选路径的后端，避免新任务引用旧包中不存在的手册；效果回报与通知行为在配套后端部署后生效。恢复执行继续使用任务创建时保存的手册引用，不给旧任务补入新候选。后端保持兼容旧包省略效果的输入；若回滚到不含新手册的旧包，应先停止后端产生该新候选引用，避免缺失手册导致执行失败。

### 权限申请：Owner 反馈后续接同一任务

保持 `kind=owner_handoff`，增加可选 `owner_request` 对象：

```json
{
  "kind": "owner_handoff",
  "phase": "assess",
  "summary": "原任务所需文档拒绝读取，已核实需 Owner 申请权限",
  "evidence_ids": ["已留存的受控现场读取证据ID"],
  "handoff": { "summary": "当前任务无法读取所需文档，仍缺少访问权限。", "instructions": "请通过原文档页面为任务执行身份申请读取权限。" },
  "owner_request": { "reason": "permission" }
}
```

`reason` 仅接受 `permission`；补材料请省略 `owner_request`，使用普通转交。使用 `handoff` 时待办直接复用它的问题说明和处理事项；旧包的待办 `summary` 与 `instructions` 仍为非空字符串、各最多4,000字符，不含凭据。证据需已留存且至少包含受控 session_read、trajectory_read 或 runtime_inspect。Debug、仿真、apply 和旧执行禁止创建真实待办。其他转交仍省略此字段，保持上节的终止语义。

新增 Task 可选 `ownerRequest`：后台生成 `requestId`、递增 `revision`、`status=pending|confirmed`，保存 `reason/summary/instructions/evidence_ids/resumePhase/createdAtMs` 和可选 `feedback={userId,text,atMs}`。复用 waiting_owner，无新业务状态、表、上游结果字段或空环境Plan。当前身份和状态留在Task配置；完整内容及反馈走已有详情对象。初始待办不会向上游发最终结果，不声明恢复，也不要求先干预Bot。

登录态 `POST /monitoring/session-recoveries/:taskId/owner-requests/:requestId/confirm` 接受 `{ "feedback": "可省略，最多4,000字符，不含凭据" }`，返回 `{"ok":true}`。Owner或管理员沿现有资源权限确认，服务核对当前待办和CW控制面，先持久化再异步启动。重复确认幂等；旧卡、终止任务和其他环境不可重新激活。此接口不调用方案decide、不授予环境操作、不提交业务确认。

反馈后重新assess，但保留历史计划、动作和原阶段。必须先成功重新读取原会话／轨迹。OC／CC 沿用 NAS 优先、不可用时回退受控读取的路径；两种成功读取均解除重新核验标记，不按读取来源额外限制。读取失败或重放反馈前的旧工具回执不解除标记，仿真历史边界不变。原任务已被用户接手时沿原协议让路。需要续接时每个requestId只有一条固定身份消息；重复请求和新execution复用该身份，原初始delivery保持原样。原阶段为verify时，新评估后的观察回到verify，不开启第二套Plan。缺项未齐时刷新现场后提交剩余事项，递增requestId/revision并更新同一张卡。

等待期间由现有wrapper轮询；临近Base期限仅释放execution并保存上下文。反馈可在活执行继续，也可启动新的execution恢复同一Task。原执行票据、CAS启动互斥和未知写入核实保持有效。CW重启后maintenance恢复已保存、尚未启动的确认任务。

续接消息的投递身份绑定本次 Owner 待办，工具请求号标识单次发送尝试。发送前失败后可用新的工具请求号重试，已有进行中、通道已受理或结果未知的尝试时返回原回执。评估提交 `decision=message` 需有当前待办已受理或结果未知的投递回执；原任务已自行推进时提交 `decision=observe`。

Owner 卡片资源独立保存在既有 `ce_app_config` 表的 `session_recovery_cards`，不与 Bot 通知开关混放：

```json
{ "pre": { "template_id": "已发布模板ID", "callback_route_key": "已注册预发路由键" } }
```

通知启用状态从 Bot 诊断自愈配置的 `config_json.notifications.owner.enabled` 读取；旧 enabled 和 Bot override 仅在 Bot 没有新表记录时由统一配置边界兼容。新卡片配置整条不存在时才读取旧 `session_recovery_owner_notifications.card`；新条目禁用、内容错误、缺少当前环境或读取失败均停止发卡，不回退旧值。迁移时原样复制已有 `.card`，不补造未配置环境。按CW控制面选择配置，绝不按目标Bot环境选择回调。Agent不提供模板ID或机器人凭据，普通转交使用同一模板，隐藏确认操作且不配置事件回调。`<env>.callback_route_key` 对普通转交可省略，权限待办发送时必须具备。未配置、失败及未知回执在CW可见，页面仍可确认，不假报已通知。卡片创建及更新复用同一发送器、令牌缓存和现有通知审计；相同待办状态最多三次尝试。创建请求确定未发出时可以重试创建；请求可能已经发出时，后续只更新固定 outTrackId。未知创建之后的成功更新不独立证明Owner已收到卡片。

会话自愈的个人方案通知使用独立配置 `ce_app_config.session_recovery_plan_notifications`，按自愈服务环境读取。

```json
{ "pre": { "mode": "observe" }, "prod": { "mode": "observe" } }
```

- 默认 `observe`，配置缺失、禁用、格式错误或读取失败时保持静默。仅后台记录方案通知判断，不生成任务详情事件，不发送或更新卡片。
- 只有环境明确选择 `send`、Bot 已启用 Owner 通知且卡片资源有效时，才向等待完整方案审批的任务负责人发送通知。复用已发布的卡片模板，不注册权限回调。每位负责人每天最多创建一张卡片，追加和归并更新同一张。以真实投递回执生成 `kind=plan`、`channel=plan_card` 的通知事件，观察记录不占真实发卡名额。
- 发卡模式复用已有分布式锁，按服务环境、负责人、北京时间自然日串行处理同一张卡片。以发送请求时的日期为准，跨日时重新判断。确定未发出时撤销预留，创建结果未知时不再次创建。更新时排除已关闭通知的 Bot 和没有成功回执的历史任务。重复问题的入口指向该问题首次确认通知成功的任务。
- 仅在生成方案时通过 `bootstrap?plan_candidates=1` 请求当天同一负责人、同一 Bot 仍待确认的 `planNotificationCandidates`。工具调用和提交前刷新不重复读取。Agent 在可选的顶层 `notification.problem` 中用脱敏短句描述故障原因、拟执行方案和作用范围，独立判断是否归并。后端核实 `mergeInto` 指向的问题仍在上述范围内并待确认。理由或摘要缺项不影响有效的归并决定。`notification` 不计入方案审批摘要。原任务的确认、执行、转交、权限待办、结果通知和群通知不变。
- 新增通知记录表 `insight_session_recovery_plan_observation`，按任务去重。MySQL 和 ZDAS 使用 `apps/evolverun/clawweb/scripts/sql/session-recovery-plan-observation-v176.mysql.sql`，SQLite 由迁移 v176 创建。审批状态仍读取原任务。卡片草稿和建议通过现有私有对象存储保存。

内部DingTalk适配由OCB组合：现有Gateway验证x-one-id并签名User，CW忽略原始userId／IAM正文与未签名身份头；校验Owner、当前requestId、固定card ID及控制面环境后快速确认，AIS续接异步进行。权限申请显示“已获取权限，继续任务”，普通转交不显示确认按钮；平台模板、应用互动卡片写权限和HTTP回调路由需按OCB接入说明准备，代码提交不代表已发布或真实发卡。新后端在bootstrap声明 `ownerCooperationProtocol=session-recovery-owner/v1`。新包仅在收到该声明时产出owner_request；旧服务未声明时仍用纯转交，并在wrapper解析层拒绝新字段，避免旧服务静默忽略。手册与runtime共包，可先提供新增手册资产，再部署引用它的后端候选。

原生卡片的 `cardData.cardParamMap` 同时用于首次发送与后续更新，值均为字符串：`title`、`summary`、`instructions`、`bot_id`、`session_key`、`task_url`、`session_url`、`status`、`confirm_label`、`confirm_visible`、`confirm_enabled`、`confirm_status`、`task_id`、`request_id`、`control_plane`。`summary` 和 `instructions` 分别映射已验证的交接问题说明及 Owner 处理事项，不发送恢复状态兜底句或完整调查报告的片段。`session_key` 是原任务逻辑会话键，不是物理 `session_id`；超长定位字段按 UTF-8 字节截短，完整身份保留在任务中。`task_url` 对应“查看自愈任务”；`session_url` 对应“查看原会话”，由宿主根据任务保存的 Bot、Owner 和原逻辑会话键解析，首次发送和后续更新均提供。宿主未提供入口或完整 URL 超过 1KB 时传空字符串，模板隐藏该入口，不截断 URL。模板只保留一个确认按钮，其可见性绑定 `confirm_visible`（`"true"`／`"false"`），可点击状态绑定 `confirm_status`（`normal`／`disabled`）。仅权限待办显示确认操作，并在任务未结束且请求为 pending 时启用；普通转交传 `confirm_visible="false"`、`confirm_status="disabled"`，不发送回调参数。`confirm_enabled` 仍作为字符串同步传递，当前设计器导出的按钮实际以 `confirm_status` 控制禁用。所有 Owner 卡片均不显示任务状态。`status` 展示参数已停用，创建和更新时始终传空字符串，避免按字段更新旧卡片时保留历史文字；权限待办、反馈、终态和普通转交均遵循此约定。卡片使用钉钉平台默认布局和宽度，发送与更新均不传额外的布局 `config`。

权限待办私聊卡片首次发送成功且回执已写入任务时间线后，沿用现有群通知配置和 Bot 路由发送一条 Markdown 通知。群消息展示受阻原因、Owner 处理事项、发送状态和任务链接。群通知按任务去重，卡片状态更新、失败和未确认回执均不触发。Owner 通过私聊卡片或任务页确认。

## 任务整体摘要

既有任务详情 `GET /api/insight/v1/monitoring/session-recoveries/:taskId` 增加可选 `final_summary: string`，在线与仿真共用。它由自愈 Agent 在整体收尾时生成，说明原问题、关键判断依据、最终处理方式与实际进展；仿真明确未执行。表格导出可直接读取该字段，无需再从阶段分析、消息与方案拼接摘要。最多 2,000 个 UTF-16 代码单元，支持 Markdown。

字段缺失表示尚未生成或摘要不可用，不代表任务失败。旧任务、外部停止和执行异常可能没有摘要，不自动回填；原判断、消息、方案、证据和效果继续可查。在线等待方案时不提前保存最终摘要；观察到期暂停的摘要只说明截至暂停的进展，恢复观察后清除，后续按新的收尾结果保存。此字段不扩展诊断结果回传协议，也不改变仿真不回传和原统计规则。

## 任务配额与 HTTP 调用观测

配额按未结束 Task 计数，单 Bot 使用目标环境＋Owner＋Bot，两池分别设总上限。团队
`high_protection` 决定新任务属于高保还是普通池，池归属存入 Task 并保持不变。
等待 Owner、效果及 AIS 失败后的重试都占配额；最终完成、失败或取消才归还。
`session_recovery_quota` 缺失或关闭时不限制任务，新任务仍保存池归属。旧任务仅缺少分池字段或为 JSON null 时，统计按 Bot 当前可信团队配置解析，沿用新配置／旧配置兼容／默认团队的既有顺序；不回写任务、不修改版本。已有冻结归属继续保留；非法字段、身份缺失或配置读取失败仍报错。

启用后，所有创建入口共用本进程的一条 FIFO 队列，不获取全局创建锁。
轮到时从主库查重、读取容量配置并统计一次；有余量才解析运行目标和准备 OSS，
最后在同一事务中创建 Task/Step。处理完立即开始下一个，AIS 异步启动。
等待长度由 `admission.max_waiting` 控制（不含正在处理的一个），从入队到开始处理
由 `admission.wait_timeout_ms` 控制；超时或取消的等待者移除，不会之后再开始创建。
两个配置必须显式提供，容量记录关闭时不排队。请求取消信号从诊断上报、直接创建和
仿真入口传递；开始处理后不通过超时竞争让后台继续写入，须等待事务／结果核实结束。

高保任务只用高保池，普通任务只用普通池。两池在同库 pre/prod 共用容量；本地队列独立。
同进程依次创建，跨进程允许竞争导致少量超额。原有占用未超额度、所有入口共用各进程唯一处理者、配置稳定、
直接读取主库已提交数据时，N 个处理者对单 Bot／单池最多多出 N−1 个任务；单 Bot 上限 1
不是严格互斥。扩容、开关切换及新旧版本混跑按 spec 另外评估。

满额返回 `recovery_quota_exceeded`（429），日志原因 `bot_full/pool_full`；本地等待队列满或
排队超时返回 `recovery_quota_busy`（503），日志原因 `queue_full/queue_timeout`，均未创建新任务。
重复投递及提交结果不明确时核实原请求，一致返回原任务，不一致仍 409。
自动诊断入口保留 `MONITORING_RECOVERY_QUOTA_EXCEEDED`、`MONITORING_RECOVERY_BUSY`，
诊断记录已保存，不能按非法输入处理。原有维护锁和续接／结果回传不变。

实际出站日志复用下节文件和格式，`job=session_recovery_http`。`source` 首版为
`baas`、`agentproxy`，允许扩展；`operation` 只含方法及规范化路径，不含查询参数、
具体资源标识、凭据或正文。`pool` 使用 Task 冻结值，旧任务未分池时不猜归属。
`request_started` 带 `count=1`；`request_finished` 带 `elapsedMs`、已取得的
`httpStatus` 和 `outcome`，不带 `count`。每次 HTTP 尝试的两条事件共用 `requestId`，
重试重新生成。按发起事件求调用量，按完成事件统计耗时和失败比例。

任务创建曲线筛选 `job=session_recovery_task`、`event=created`，按分钟、`pool` 对
`count` 求和。事件在 Task/Step 落库后记录 `count=1`、冻结的 `pool/teamKey` 及
Owner/Bot/任务标识；容量配置缺失或关闭时也记录。重复投递返回原任务、AIS 续接
不增加创建数。拒绝曲线分别筛选下述 `rejected` 和 `busy`，按每次被拒绝的创建请求
计数；相同请求再次被拒绝会再计一次。需先配置团队的 `high_protection` 才能区分
高保／普通，容量限制可以保持关闭，关闭期间配额拒绝为 0。

`job=session_recovery_quota` 的 `checked` 记录检查时的 `botUsed`、`poolUsed`、
`botLimit`、`poolLimit` 和 SQL `elapsedMs`，不带 `count`。最终 `rejected/busy` 才带
`count=1`，分别统计容量拒绝、队列满／超时；核实后返回原任务不记拒绝。
结束记录带排队 `queueWaitMs`、实际处理 `creationMs`、创建事务 `transactionMs`，
可用时带连接取得耗时 `connectionWaitMs`。实际处理包含查重、配额、目标／OSS、写入及
异常结果核实；排队和处理分开观察。占用是当次快照，不能当作无新请求时的实时占用。
日志在本地创建处理结束后写入，不占用写入事务。

详细设计及启用条件见 [任务配额、高保与调用观测方案](../../../../../docs/clawweb/specs/clawinsight-session-recovery-quota.md)。

## 失败监控与排障日志

自愈日志由 Repair 的 `common/logging.ts` 写入 `~/logs/clawweb/clawweb-session-recovery.log`，不重复输出到 console。每行以容器本地时间 `yyyy-MM-dd HH:mm:ss.SSS` 开头，随后是大写级别（INFO 或 ERROR）、`[session-recovery]` 和单行 JSON；JSON 内的 `ts` 仍为 UTC ISO 时间。日志字段白名单和错误脱敏保持不变，不依赖工作流日志或继承工作流上下文。Repair 共用执行监测仍通过原 console 入口输出 `[agent-execution-monitor]`。

沿用现有文件日志的写入方式：日志入口确保目录存在，首次追加写入时创建文件，不在启动脚本中单独预建文件。轮转与保留由部署配置管理，应用只追加固定文件，不自行改名或滚动；每次写入重新打开路径，支持 `copytruncate` 及文件替换。写入失败仅报告一次目的文件错误，恢复后可重新报告，不影响任务执行。

内部 Host 的采集路径为 `/home/admin/logs/clawweb/clawweb-session-recovery.log`，已有 `clawweb/*.log` 的 logrotate 规则覆盖此文件。AntMonitor 和日志查询平台需采集这个文件，并确认预发与生产机器覆盖范围。时间戳解析从第 0 位开始，格式为 `yyyy-MM-dd HH:mm:ss.SSS`，与容器本地时区一致；不要使用 JSON 内位置不固定的 UTC `ts` 作为采集时间。

分钟统计仅筛选 `job=session_recovery_task` 且 `event` 为下表两个值，对 `count` 求和；按事件类型、控制面环境和任务池分组。失败语义在 `event` / `outcome` 中，不按日志级别筛选。

创建失败复用本次创建已解析的 `teamKey` / `pool`；执行失败使用任务保存的分池结果，同时记录 `ownerId`。尚未完成团队解析、服务未装配或历史任务未保存分池时，`pool=unknown`，不归入普通池；日志不为补齐这些字段额外查询数据库。历史缺少池子的失败只能计入整体，不能据当前团队配置改写历史归属。

| event | count | 计数边界 |
| --- | --- | --- |
| `CREATE_FAILED` | 1 | 合法在线创建请求因系统异常未取得确认；创建服务负责输出。自动触发或 HTTP 创建入口仅在服务未装配、无法调用创建服务时自行输出。按失败请求次数统计，上游重试再次失败属于另一次请求。正常跳过、参数／权限／幂等冲突、已接受的重复请求、Debug／仿真不计入。 |
| `EXECUTION_FAILED` | 1 | Agent 启动、执行登记、AIS 派发或运行发生技术故障，且任务最终 `failed` 已持久化。可重试的中间失败只记 `retry_scheduled`。重复／旧执行回报不增加终态计数，Debug／仿真、普通 Agent `blocked`、Owner 拒绝、取消、转交、目标不可用和验证未恢复不计入。 |

同一失败只由负责该结果的服务输出计数事件，调用方保留诊断日志，不重复输出计数。日志为持久化后的尽力输出，不承诺数据库写入与日志写入原子一致；进程在两者之间被强杀可能漏记。精确业务统计仍以数据库为准。

排障时按 `taskId` 查询，再用 `executionId` / `stepId` / `jobId` 关联 AIS，或用 `toolCallId` 查询既有工具审计。`eventId` 对应上游诊断；`environment` 是控制面环境，`targetEnvironment` 是目标 Bot 环境，两者可以不同。

有意义的过程事实包括创建确认、AIS 派发开始／回执及耗时、技术故障重试时间、持久化后的阶段／状态变化、写工具终态、读取失败或工具结果未知，以及后台核对／维护／通知失败的有界脱敏原因。既有任务过程日志不逐次记录正常读取成功、心跳和未获锁的维护轮询；HTTP 出站另按上述事件计数。获锁的维护每轮仅用既有格式输出 `scan_started` / `scan_completed` 摘要，`stateVersion` 为该轮获锁时的租约版本（不是任务版本），结束摘要带 `elapsedMs`，环境、实例、PID 和时间戳由现有日志器统一输出；不记录诊断正文、用户会话、完整请求／回执、票据或凭据。结果落库后立即异步回传，失败按 1、5、15 分钟退避，最多 4 次；不定时扫描，重启不恢复内存重试。回传日志记录任务、诊断事件、结果版本、次数、耗时和下次重试时间，区分 HTTP 拒绝（状态码及安全业务码）、超时、网络错误和无效回执；不输出原始响应、URL、凭据或异常内部信息。失败沿用原排障日志，不新增告警指标；成功和转交等业务比例由数据库统计。

新增的过程日志不带告警 `count`：`session_recovery_diagnosis` 记录诊断落库及重复，`session_recovery_trigger/skipped` 记录资格策略版本和未创建原因；二者与任务 `created` 通过诊断事件 ID 关联。

`session_recovery_notification` 区分 `owner_text`、`owner_card`、`group_webhook` 渠道及通知类型。`skipped` 明确策略暂停、普通转交、不具备配置、未干预或重复通知等原因；`sending` 表示发起请求，`request_succeeded` 的 `delivered` 只表示卡片接口确认投递、`updated` 只表示更新成功、`accepted` 只表示通知接口受理，不表示 Owner 已读或原任务已恢复。权限卡片 `owner_card_settled` 另外保留时间线对应的 sent／disabled／unconfirmed 状态，更新成功不补造此前未知的首次投递。日志只记录任务、Owner、卡片及待办标识，不输出消息、卡片参数、Webhook、回调正文或凭据。

任务 `state_changed` 同时记录 effect、delivery、response、interventionStatus 和 handoffReason；completed 不等于 recovered。`session_recovery_message` 保留发送及未知结果分类，工具 `write_reconciled` 关联被核实的原调用和 applied／not_applied。`session_recovery_effect_resume` 区分人工／自动续接、次数、时间及自动收口原因。结果回传的 `callback_exhausted` 与 `callback_canceled(reason=shutdown)` 区分重试耗尽和停机取消。日志级别识别独立的 failed 与以 _failed 结尾的事件；已有失败 outcome 同样记录 ERROR。

AIS 派发异常可能把完整响应正文放在异常消息中，因此派发日志只保留错误分类、执行关联和耗时；重试及最终技术失败日志不复制原因正文，具体已脱敏执行报告仍从原任务与 Step 查询。

配置监控时使用多值多分组／分钟统计，关闭常用服务指标，将日志 `count` 求和为一个数值列 `failureCount`，按 1 分钟采集，以普通静态阈值 `failureCount >= 1` 告警，并完成订阅。生产与预发分别采集、分别告警；任务、执行和工具 ID 仅用于追查，不作为聚合维度。上线时需用实际部署日志调试时间戳解析和字段提取，不能仅凭本地测试认定监控采集已经生效。


### 恢复优先与失败 Cron 续接

Cron 本轮失败、超时、迭代耗尽或退出不代表原会话不能接收恢复消息。即时核实故障、已有业务结果及用户续聊后，存在明确恢复方法时，通过现有 `retry_message` 向冻结的原会话续接剩余步骤；不因 Cron 终态直接转交，不盲目重跑整个业务。运行中的 OpenClaw Cron 仍遵循原有发送前有界等待。

`assess` 已有 accepted／unknown 初始消息时，普通 `owner_handoff` 返回 422，要求先提交 `assessment / decision=message` 进入观察，保留投递与截止时间。用户续聊、目标不可用和独立权限反馈续接仍按各自协议处理。

方案调查中核实已恢复时，可以提交现有 observation 结果形状，`phase=plan`、`judgment.effect=recovered`。服务回到 `observe` 按普通效果条件完成；触达未确认时恢复最后一次消息的原始观察截止时间继续等待，不重发、不重新计时。`plan` 的其他效果仍不可跳过方案流程直接提交观察。无需新增状态、配置或数据字段；先部署校验后端，再更新自愈包，历史转交记录保持可读。

## 最新恢复效果字段发布

现有托管数据库先执行 DDL；应用不会自动修改托管表或回填历史：

```sql
ALTER TABLE insight_monitoring_diagnose
  ADD COLUMN latest_recovery_effect VARCHAR(32) DEFAULT NULL
  COMMENT '诊断最新有效自愈回传效果，无结果时为空';
```

按写入提交、人工补数、读取提交的顺序发布，不引入运行时开关或旧数组查询兜底：

1. 发布同时维护数组与字段的写入提交，读取暂时保持原实现。确认所有使用这张共享诊断表的写入实例均已升级，包括不同控制面环境；仍在运行的旧写入实例会使字段过时。
2. 人工分批读取 `event_id` 和原数组，按数组顺序重放：按大小写敏感的 `task_id` 记录最高版本，仅当当前条目的版本更高时更新候选效果，最终候选即字段值。无回传保持 NULL，损坏历史先核查，不能清空或猜测。
3. 补数使用带原数组条件的更新，防止覆盖读取之后的新回传。MySQL 兼容库的非空数组使用 `CAST(self_healing_results AS BINARY) = CAST(? AS BINARY)`；SQL NULL 使用 `IS NULL`。条件未匹配时重读重算，不能无条件覆盖。字段已经等于期望值时无需更新。
4. 核对存量一致性后发布读取提交。期间新写入已原子维护两者，因此补数与切读之间不需要停服。

回退读取提交可以恢复数组查询；保留写入提交。若写入也回退，下一次切读前必须重新完成上述补数和核对。
