# 从单 Agent Goal 到多 Agent Task-loop：任务 Harness 机制调研与半月试验建议

- 状态：调研与试验提案；不是已采纳的架构决策，不改变现有协议。
- 调研日期：2026-12-09。
- 本地任务代码基线：Avernet `REL20261029_task_3`，`4b5df69ab5`。
- DSH 基线：运行时 Inspect 与安装包均核实为 `0.2.3-alpha.4`，读取当前安装包文档和 TypeScript 源码。
- Claude Code 基线：调研当日官方在线文档；核心闭源，本文不声称检查了核心实现源码。文档明确要求的版本单独注明。
- Codex 基线：官方 `openai/codex` 固定提交 `a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37`；不把主线能力等同于任意已安装发行版。
- 核验方式：一手文档、公开源码、本机已安装 DSH 源码、Avernet 源码。未安装依赖、未运行原型或 benchmark、未读取线上日志和最终部署配置。
- 修订说明：上一轮偏重分布式工作流底座。本版按用户指出的定位重新组织：**task-loop 更接近“单 Agent Goal 外层循环的多 Agent 协作扩展”**；Temporal 等降为可靠执行底座参考，不再作为本轮主选型。

## 一、结论与建议

上一轮没有充分研究 DSH、Claude Code、Codex 本体的 Goal 机制，这是调研范围的缺口。补查后确认：三者都值得作为目标控制循环的直接参照，而且当前 Claude Code 与 Codex 都已有真正的 Goal 功能，不能沿用“Claude Code 只有 Ralph 插件、Codex 只有普通工具循环”的旧判断。

用户的类比成立，但必须区分两个尺度：

- 单 Agent Goal：一个目标跨多个会话轮次持续推进。
- 多 Agent task-loop：一个目标跨多个执行节点和 Bot 会话持续推进；每个节点内部仍可能包含多个普通轮次。

**不能简单把单 Agent 的一个 turn 映射成一棒，也不能把每次未完成都变成换 Bot。**最值得借鉴的是一个薄的外层目标控制器：保持目标、识别当前工作是否结束、判断证据是否足够、决定等待／同节点继续／交接／收口；由宿主保证准入、版本、取消和预算，Skill 负责本棒业务推理与工具操作。

半个月优先做：

1. 区分 turn 结束、节点完成、整个任务验收通过，增加轻量目标控制决策 seam。
2. 在已有回投基础上做任务级完成评估，先影子运行，不立刻接管线上终态。
3. 把 `progress / verified_wait / no_progress` 用于续跑判断，避免后台工作未结束时反复唤醒。
4. 给续跑增加明确授权、revision 与预算边界；不复制一套新的任务库。
5. 用同样本对照检验是否减少提前完成、无效接力和恢复空转；没有收益的脚手架应删除。

## 二、先统一三个循环，避免把问题放错层

### 2.1 内层：模型—工具循环

一次用户输入或受控任务触发后，Agent 反复请求模型、执行工具、将结果交回模型，直到本次 turn 结束。这主要由 Engine／Agent runtime 持有。它能自主调用很多次工具，但不意味着跨 turn 继续追求目标。

### 2.2 外层：Goal 持续执行循环

一个 turn 结束后，目标控制器判断是否继续。常见动作是：再给同一 Agent 一个 continuation turn、等待后台结果、暂停、阻塞或完成。目标状态与聊天输出分离，不能因为模型写出 final answer 就当目标达成。

### 2.3 协作层：节点与执行者交接

当前执行者是否已完成本棒、下一棒由谁执行、如何持久交接、跨 Bot 传什么事实，是多 Agent 才额外引入的问题。单 Agent Goal 没有替我们解决执行者发现、候选来源、历史执行者限制、跨会话权限和交接投递。

建议职责映射：

| 层次 | 建议所有者 | 不应承担的职责 |
| --- | --- | --- |
| 模型／工具内循环 | Engine／Bot runtime | 不凭普通 turn 结束决定整个业务任务成功 |
| 本棒业务策略 | task-loop Skill | 不通过提示词替代并发准入、取消和预算硬约束 |
| 任务目标控制 | Backend 的薄 Goal controller | 不重做所有 Bot 的工具循环，不自行规划每个业务步骤 |
| 多 Bot 交接 | 现有 TaskGraph／搜索／派发 | 不把观察超时等同于需要创建新后继 |
| 运行故障监护 | 现有 Harness 的窄化监督职责 | 不把每种业务未完成都解释为 runtime 故障 |

这不是要求另建一个 Planner Agent，而是把现在隐含在 Skill、回投和恢复逻辑中的决策边界明确化。

## 三、DSH：目标状态、续轮驱动、模型工具分开

### 3.1 实际机制

当前安装版本把 Goal 拆成三个模块：

1. `dsh-goal`：保存一个 Session 的当前目标及状态。
2. `dsh-goal-round-driver`：在适合时机给同一 Session 排入下一轮目标提示。
3. `dsh-tool-goal`：提供 `get_goal/create_goal/update_goal`，执行调用权限与 revision 检查。

运行时 Inspect 的 `goals` 服务核实了这一划分：目标服务只拥有状态，不自行调度。

### 3.2 状态和授权正交

持久状态为 `active / paused / blocked / complete`；自动续行另有进程内 `armed / disarmed`。

- 目标修改写入 Session log，按 `{goalId, revision}` 做比较更新。
- Session log 是目标状态唯一持久权威，不单开 Goal 数据库。
- 目标可以在 resume／fork／重启后仍为 active，但续行授权会 disarm。
- 用户授权 resume 后才重新自动续行。

**值得借鉴的原则：保存了“还想做什么”，不等于还持有“现在可以自动执行”的授权。**但不要机械照抄“重启一律人工恢复”：无人值守企业任务可以有运营明确授予、限定范围的持久执行授权；必须先确定产品策略，而非把授权和目标状态混为一谈。

### 3.3 续轮如何准入

源码 `drive()` 的关键条件是：

- 对应的 live Agent 全局 idle；
- 当前 Goal active 且 armed；
- 没有竞争输入；
- 子 Agent 仍在推进时先等它们收敛；
- 目标修改先 flush，再复核状态；
- 为 `{goalId, revision, round}` 预留唯一下一轮；
- pre-step 在下游监听器前后检查预留，拒绝旧 revision／取消的输入。

只有目标消息真正进入模型历史才消耗轮数，排队失败或陈旧预留不应当作有效业务尝试。

### 3.4 如何结束与局限

模型读取当前 Goal 后标 complete；自主 blocked 需满足配置的最低连续轮次，默认 3。宿主能检查轮次身份和数量，但“是否真的完成”“阻塞是否同一个条件”仍由模型判断。

当前 DSH 明确不提供独立 evaluator；轮数预算也不是 token、金额或时间预算。max-tokens、取消、持久化错误等不会被无限自动重试掩盖。

续轮提示非常薄：保持完整目标、读取当前工作区／工具／持久状态、做真实进展、收集完成证据，不复制业务阶段机。

### 3.5 对 task-loop 的启发

- 将“任务状态”与“谁有权发下一轮／下一棒”分开。
- 自动续跑使用带来源和版本的控制消息，而不是普通业务聊天或可复制的文字标记本身作为授权。
- 用户更新目标后，旧的续跑、评估和交接结果需要围栏。
- 后台执行者仍在工作时不额外触发无意义模型轮次。
- 目标服务、续跑驱动、业务 Skill 分开，不让一个模块全包。

证据：[DSH Goal 文档导航](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/goal/goal/README.zh.md)、[续轮驱动](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/goal/goal-round-driver/README.zh.md)、[驱动源码](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/goal/goal-round-driver/src/index.ts)、[Goal 工具](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/goal/tool-goal/README.zh.md)。网页 master 仅作公开导航；上述本次结论依据本机 `0.2.3-alpha.4` 文件，不假定 master 与安装包完全一致。

## 四、Claude Code：轮次结束后由独立模型检查完成条件

### 4.1 当前核心 `/goal`，不是只有 Ralph

官方当前文档明确提供 `/goal <condition>`：立即开始执行，在每轮结束后评估条件。它是 **Session 范围的 prompt-based Stop hook**，向配置的 small-fast model 提供目标条件与会话内容，返回：

- `not yet met`：继续，并将原因反馈给下一轮；
- `met`：清除 Goal，记录 achieved；
- `impossible`：清除 Goal，记录 failed 与原因。

它与权限模式正交。自动批准工具并不启动下一轮；Goal 启动下一轮也不自动提升工具权限。

### 4.2 evaluator 的真实能力边界

这个 evaluator **不独立读文件、不运行命令**，只看执行 Agent 已经在对话中展示的内容。因此它是独立模型判断，不是独立现场验证。

值得借鉴的是“执行者不独占完成判定”，而不是据此声称它能发现所有假成功。若主执行者没有呈现证据，第二个模型仍可能误判。

Claude Code 另支持 command／agent 等 hook。需要独立命令验证时应使用适合的机制；agent-based hooks 当前官方标为实验性，不宜直接当稳定默认依赖。

### 4.3 后台等待不是未完成重试

有子 Agent 或后台 shell 仍运行时，Goal 推迟本轮评估；后台结果到达后作为新轮次交回。长时间等待有退避 check-in，官方文档区分交互与非交互宿主，以及 idle check-in 次数限制。

这比“没有新消息就再发一句继续”更接近我们需要的任务监督：先确认有具体活跃工作，再决定等待、检查或介入。

### 4.4 无进展、错误和恢复

- 多轮没有工具调用、只回答 evaluator 时，会触发防空转限制；底层 Stop hook 默认连续无工具阻挡上限为 8，可配置。
- 用户中断不等同普通 Stop；API 错误有独立事件，不应一律触发普通完成评估。
- 当前文档对认证／余额／无法压缩的上下文等错误清除 Goal，对部分临时错误重试或暂停；交互自动重试的部分行为要求 v2.1.269+。
- resume 可以恢复未结束 Goal，但计时和轮数重置；通过 session picker 恢复的相关行为要求 v2.1.239+。
- 时间或轮数可写进完成条件，由模型根据对话判断；不应把这种软约束当作宿主硬预算。

### 4.5 Ralph 的位置

Ralph 是另一种插件式 Stop-loop 方案，不应与核心 `/goal` 混为一谈。当前官方实现位于 `anthropics/claude-plugins-official/plugins/ralph-loop`；旧的 `claude-code/plugins/ralph-wiggum` 主线路径已不能作为当前源码引用。

实际读取的 Stop hook 保存项目内状态文件、检查 Session ID、迭代上限和最后输出的 `<promise>` 标志；未结束时递增迭代并返回 `decision=block`，将相同任务提示作为 reason 送回。**这是循环与显式终止标志，不是独立完成 evaluator，也不证明业务验收或外部副作用成功。**其文件状态／终止文本的简易方案适合原型参照，不宜直接复制成多 Agent 分布式任务权威。

### 4.6 对 task-loop 的启发

- 候选 terminal PLAN 先经过一个可插拔的完成评估 seam，最初影子运行。
- 评估器输入根目标与跨棒证据，不只最后一棒的自述。
- 将“不够完成”反馈成具体缺项，而不只是重发整个目标。
- 等待真实执行句柄时跳过无意义评估；长等待单独 check-in。
- 不把 `impossible` 自动等同当前业务 HUNG；先做人工／影子校准。

证据：[核心 Goal 官方文档](https://code.claude.com/docs/en/goal.md)、[Hooks 指南与防空转](https://code.claude.com/docs/en/hooks-guide.md#stop-hook-hits-the-block-cap)、[Hooks 类型与边界](https://code.claude.com/docs/en/hooks.md)、[Ralph Stop hook 固定版本](https://github.com/anthropics/claude-plugins-official/blob/028eccf5447b1f226f5c98a575dad6ee704b2bca/plugins/ralph-loop/hooks/stop-hook.sh)。补充核验固定该脚本证据；其循环行为仍受 Claude Code 宿主与 Stop hook 策略约束。该脚本没有 `stop_hook_active` 短路，不宜照搬默认无限续行；递归保护与业务完成判断应分别设计。

## 五、Codex：持久 Thread Goal、idle 自动续轮与预算记账

### 5.1 当前公开源码已有真正 Goal 扩展

固定提交中存在 `codex-rs/ext/goal`，不是 OpenAI Agents SDK 的替代推断：

- 固定主线的 feature registry 将 Goals 标为 Stable、默认启用；这不证明所有发行版都已具备该实现。
- 目标保存在 state DB；
- 提供目标工具及外部设置／查询／清除接口；
- Goal extension 接入 thread resume／idle、turn start／stop／abort／error、token usage 和 tool finish 等生命周期；
- `continue_if_idle()` 在目标状态锁内检查持久 deferral、live thread、active Goal，再调用 `start_goal_turn_if_idle()`，带 `turn_trigger=goal`；
- resume 恢复 active Goal 的记账状态；是否真的自动执行，还受宿主、deferral 和工具能力等检查约束。

这已经是跨 turn 的目标驱动，不只是普通 model-tool loop。

当前工具定义要求用户或 system／developer 显式提出 Goal，不允许从普通任务自行推断；与 DSH 可从直接人类长期请求中推断目标意图的策略不同。是否创建长期任务，本身也是产品策略，不应由各 Bot 随意决定。

### 5.2 continuation 的提示策略

固定版本的模板强调：

1. 不因为一轮结束就缩小目标；
2. 当前工作区与外部状态比之前的叙述更权威；
3. 逐项审计原始目标、引用文档、测试和交付物；
4. 证据不足视为未完成，而不是“没发现剩余工作”；
5. 每轮识别 `progress / verified wait / no progress`。

尤其值得借鉴的是 verified wait：必须有现在仍活跃的 process／session／job／tool handle。旧日志、意图或一个锁文件本身不够；观测超时也不能当执行结束，更不能仅因此重新启动。

### 5.3 预算与状态

源码包含 `active / paused / blocked / usage_limited / budget_limited / complete` 等 Goal 状态，记录 `token_budget / tokens_used / time_used_seconds`。

- token 使用进入持久记账；后代使用量也有汇入根记账的机制。
- 达预算有单独收尾提示，不能将“预算耗尽”包装成完成。
- 时间字段是已消耗时间记账，不能仅因存在该字段就声称支持目标时间上限。
- 每轮错误、usage limit、重复空响应／执行不可用有独立处理，不无限继续消耗 token。

跨 Bot 的外部执行量不一定都能采集。迁移这种预算设计时，必须标明覆盖率；缺失用量不能按零处理，也不能宣称预算已完整硬限制。

### 5.4 完成审计主要仍由执行模型遵循

模板要求严谨完成审计并调用 `update_goal`，但本次所读执行路径没有证明存在 Claude Code 那样每轮独立 small-fast evaluator。

自然语言“同一阻塞连续三轮”的语义要求，也不能仅凭模板就声称被程序完整校验。机械轮次／空响应检查与语义阻塞判断是两回事。

### 5.5 宿主差异不能忽略

不能把交互式／app-server Goal 自动续轮，直接外推成默认 `codex exec --json` 一直运行。当前 exec 有监听所属 task 的 TurnCompleted 后 shutdown 的控制逻辑；Goal、ephemeral、fork／resume 和宿主生命周期需要分别验证。

### 5.6 对 task-loop 的启发

- 给根任务独立的目标上下文和预算投影，跨棒保留，而不是只看当前节点。
- 引入 verified wait，明确什么证据支持“不介入”。
- 收口审计按原始根目标逐项核验，防止最后一棒把实际完成的子集当作成功。
- 把配额、预算、真正阻塞、业务失败的原因分账；不必立刻扩张公开状态枚举，可以先作为原因码／内部控制投影。
- Engine／前端／后端的宿主契约要写清：什么事件能让 Goal controller 知道 turn 已结束、什么宿主可以接受下一轮。

证据（固定提交）：[Goal runtime](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/ext/goal/src/runtime.rs)、[生命周期扩展](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/ext/goal/src/extension.rs)、[续轮提示](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/ext/goal/templates/goals/continuation.md)、[预算耗尽提示](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/ext/goal/templates/goals/budget_limit.md)、[exec 宿主](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/exec/src/lib.rs)。

补充源码：[Goal 工具创建权限与状态契约](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/tools/src/goal_spec.rs#L37-L105)、[feature registry](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/features/src/lib.rs#L2529-L2539)、[turn 结束与 idle 的顺序](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/core/src/tasks/mod.rs#L1091-L1162)、[压缩后的历史恢复](https://github.com/openai/codex/blob/a5a21d451a9cbccae5c8221f9ecf7042b8bf7a37/codex-rs/core/src/session/rollout_reconstruction.rs#L563-L646)。上下文恢复、Goal 状态恢复与重新准入执行是三个不同动作。

## 六、三者对比：哪些是机制，哪些只是提示约束

| 问题 | DSH（已安装版） | Claude Code（官方文档） | Codex（固定主线提交） |
| --- | --- | --- | --- |
| 目标持久性 | Session log 唯一事实源 | Session 范围，恢复可带回目标 | Thread Goal state DB |
| 何时续跑 | active＋armed＋idle＋无竞争输入，等待后代工作收敛 | turn 结束后评估；后台未结束推迟评估，有 check-in | idle 生命周期驱动，检查 active／deferral／宿主能力 |
| 完成判断 | 当前执行模型调用 complete，无独立 evaluator | 独立小模型看会话证据，不自行读现场 | 执行模型按 completion audit 调工具，未证明独立 evaluator |
| 预算 | 目标轮数硬边界，其他资源独立 | 条件中的时间／轮次通常由模型判断，另有防空转与错误策略 | token 预算和已消耗用量记账，预算不足单独收尾 |
| 恢复授权 | durable active 不等于 armed；恢复后需重新授权 | 官方说明恢复目标，轮数和计时重置 | 恢复 active，仍受持久 deferral 和宿主准入约束 |
| 防无限循环 | 轮数、取消、异常止损；语义阻塞由模型判断 | 无工具 Stop block cap；错误重试／暂停 | 预算、空响应／执行失败处理；语义无进展审计主要在提示 |
| 与权限关系 | 目标工具有运行时来源与权限检查 | Goal 不改变工具权限模式 | Goal 扩展也受工具能力与宿主配置制约 |
| 不提供什么 | 业务独立认证、分布式副作用 exactly-once | evaluator 现场独立验证、跨 Bot 持久交接 | 任意宿主无限续跑、模型审计等同程序证明 |

共同点：它们都没有把“长期执行”实现成一个庞大业务阶段 DAG；核心是目标状态、轮次边界、继续／停止决策、上下文维护与止损。

## 七、映射到现有 task-loop：保留什么，补什么

### 7.1 已有能力不应推倒重来

现有 Relay 已有：根目标、当前节点 context、已接纳 EXECUTION_RESULT／PLAN_RESULT、唯一后继、代次 token、投递意图、产物和恢复。它们已经承担一部分 Goal 与 checkpoint 功能。

- [两事件与回放](../../apps/backend/src/agentclaw/community/core/task/task_context/relay_report.py#L296-L340)
- [执行事实与完成／交接分支](../../apps/backend/src/agentclaw/community/core/task/task_context/relay_report.py#L388-L719)
- [现有投递准入](../../apps/backend/src/agentclaw/community/core/task/task_center/task_service_delivery.py#L199-L362)
- [运行观测](../../apps/backend/src/agentclaw/community/core/task/task_harness/relay_runtime_monitor.py#L22-L169)
- [同会话续跑](../../apps/backend/src/agentclaw/community/core/task/task_harness/relay_session_recovery.py#L25-L48)

现在更缺的是把这些机制组织成清晰的外层目标控制面，而不是另建 Goal 表复制 TaskGraph。

### 7.2 最小控制模型

不先新增公开状态机，先定义内部决策结果：

```text
CONTINUE_CURRENT：同节点还有可安全推进的工作，继续当前会话
WAIT：有当前仍活跃的受控句柄／明确输入请求，等待对应事件
HANDOFF：本棒已收口，需要符合现有协议的后继
COMPLETE：根目标的完成证据足够，进入既有终态回投路径
BLOCKED：确实需要外部变化或用户输入；记录具体原因
RECONCILE：动作结果未知，先对账，禁止猜测重发
```

这些是我们的工程提案，不是三种产品共同实现的枚举。`HANDOFF` 必须沿现有搜索来源、执行者身份、唯一后继和投递事务，不绕开这些守卫。

### 7.3 单 Agent 多轮与多 Agent 多棒分开

- 同一个节点可以经历多次普通 turn；单纯 turn 结束不能自动创建新后继。
- 已接纳 EXECUTION_RESULT 后，续跑不得重做已记录业务动作；依据 context 进入后续规划。
- 已接纳 PLAN_RESULT 后，续跑遵循其回执，不重新规划第二个后继。
- 当前协议要求更换执行者时仍遵守，不能把借鉴单 Agent Goal 当成允许复用历史 Bot 的理由。
- 以后若要解除换人限制，必须单独立契约变更，并分开测“自由路由任务”和“指定链路任务”。

### 7.4 完成评估使用跨棒证据包

不要将所有聊天历史无限拼给 evaluator。由现有权威 context、回执和产物生成有界投影：

- 根目标及验收版本；
- 每项验收的证据引用和结果；
- 前序已接纳输出与最终产物引用；
- 未决／UNKNOWN 动作；
- 当前是否还有活跃后继／后台句柄；
- 剩余预算与来源覆盖率。

评估结果可以是“完成／未完成＋缺项／无法判断”，但只在已规定的完成候选点运行，不每次 tool call 运行。若需要独立读取现场，采用单独受控 verifier，而不是声称第二个模型天然能验证外部事实。

### 7.5 事件驱动为主，watchdog 为后备

单 Agent 产品拥有 turn／tool／job 事件，能在准确边界续跑；我们的控制器处在远端 Bot 之外，不能凭空拥有这些事件。

两周内先复用已经可获取的 runtime 终态、callback 和 delivery 结果，形成规范化事件入口。无事件时仍保留现有探针兜底，不承诺一次改造消除所有轮询。调度时复核 graph version、node generation、取消、当前任务和已接纳回执。

### 7.6 保留分布式保证，但不让它喧宾夺主

报告幂等不覆盖远端动作幂等；投递租约不证明远端 exactly-once；启动恢复已有 task lease，但运行期同会话恢复仍有文档所述多进程边界。[恢复边界](../../apps/backend/src/agentclaw/community/core/task/README.md#L302-L327)。

这些是 Goal 多 Agent 化必须补的底座，不是本次目标控制设计的全部。不能因补完锁和重试就宣称任务效果问题解决。

### 7.7 新增硬约束：外置控制，尽可能泛化，对 Bot 执行少侵入

根据用户追加要求，本节优先约束后续试验：**不能以安装 task-loop Skill、理解节点状态机、调用自定义 report API 或输出固定阶段／终止标记，作为新 Bot 接入的必要条件。**现有 task-loop 作为增强协作路径保留，而非新 Harness 的唯一入口。

#### 控制位置

- 外层 Harness 拥有目标、验收、调度、等待、预算与交接控制；复用既有权威事实，不另建第二套 Task 真源。
- Bot 继续使用原有模型、工具、Skill、会话及压缩机制；不要求我们接管其 model-tool loop。
- Adapter 翻译运行时已有的提交、观测、结果、产物与取消能力；不得把某个 Bot 名称或聊天措辞写入核心控制逻辑。
- 给 Bot 的输入是自然语言任务、必要上下文及交付要求。内部 token、lease、controller revision 与调度协议由宿主／Adapter 持有；有原生 metadata 时使用 metadata，否则用宿主关联表。不靠可伪造的文本标记产生执行授权。
- Bot 的普通完成回答与原生产物只是待验收证据，不要求 Bot 自己判整个根任务完成；下一棒的决策由外层策略产生。已有协议报告可作为额外可信来源，但普通文本解析不能冒充协议报告。

#### 最小运行契约与能力协商

核心先只依赖两个动作：

```text
submit(work_request, invocation_key) -> execution_handle 或结果未知
observe(execution_handle, cursor) -> observation + result/artifact refs + next cursor
```

这里是设计语义，不代表当前所有 Provider 都支持远端幂等键。`invocation_key` 首先关联宿主意图；目的端不支持去重时，不能据此宣称可安全重发。

取消、同会话 follow-up、事件流、原生结构化回投、原生幂等、产物查询是可选能力，通过能力声明决定策略。首期只为已有差异抽取 seam，不创建庞大通用插件注册框架。

| 接入模式 | Bot 需要改变什么 | Harness 能保证什么 |
| --- | --- | --- |
| 黑盒基础模式 | 不改画像／Skill／工具，正常接受任务并回复 | 关联执行、外层等待与预算、结果收集与验收；精度受原生观测限制 |
| 原生运行时增强 | 不改 Bot 行为，Adapter 复用原生 run／event／artifact／cancel | 更准确的活性、完成与中止回执；仍不等于业务完成 |
| 协作协议增强 | Bot 自愿支持既有 task-loop／结构化回投 | 更精确的检查点和交接事实；这是增强能力，不应污染基础接入路径 |

两种可用的黑盒结果来源包括原生最终响应事件，以及按 session／run 关联读取的普通回复与文件；不能用“最后一句像完成了”确认执行终态。缺少权威终态时返回 UNKNOWN，停止盲重试，允许升级处理，不把猜测变成完成事实。

#### 少侵入带来的能力上限

1. 无工具级回执，无法知道 Bot 内部每个写操作是否提交，不能保证任意业务副作用不重复。
2. 无原生 checkpoint，无法恢复到内部某一步；follow-up 只能在已有安全边界继续，不是精确 replay。
3. 无原生取消，最多禁止后续调度并发起可用的 best-effort 中止，不能声称远端已经停止。
4. 无可靠 token 用量，只能限制外层可控预算并显示计量缺失。
5. 宿主若允许 Bot 内部启动自己的 Goal driver，外层不要同时反复注入 continuation；Adapter 应将其视为仍在执行的一个 handle，避免双重目标驱动。

因此首期默认策略应保守：执行仍 active 就等待；结果 unknown 先对账；已确认终态才评估；同会话续跑仅在原生能力支持且没有未知副作用时使用。不能用“少侵入”作为降低权限、忽略证据或自动重放业务动作的理由。

#### 迁移边界

新机制先在独立任务类型／试验入口运行，旧任务保持当前 EXECUTION_RESULT／PLAN_RESULT 契约。新 Adapter 不得为了兼容而伪造 Bot 的验收声明、搜索回执或签名事件。若要把交接选择与终态决定从 Skill 正式迁到外层，必须明确制定新的宿主决策命令／契约和迁移方式，而不是悄悄调用旧 Bot report 面模拟其行为。

**泛化验收：同一个 Harness 控制逻辑至少驱动两个原有运行时，Bot 画像／Skill／业务工具零改动；换运行时只改 Adapter 和能力配置，不复制目标状态机。**

## 八、未来半个月：建议三项试验，而不是重写框架

以下是约 10 个工作日的规划估算，不是已验证工期。单人需缩减验收器和样本量，双人可并行控制面与评测。

### 试验 A：完成候选点的独立评估，先影子运行（P0）

借鉴 Claude Code Goal，把最后一棒的完成声明与根任务验收分开。

- 选择 1～2 类任务，从原生运行完成与产物收集构造证据包；既有 terminal PLAN 仅作为兼容路径证据，不是唯一完成候选入口。
- 先做确定性约束：缺最终产物、存在未决副作用、仍有活跃节点等，不应无条件完成。
- 对语义验收加轻量 evaluator，输出缺项与证据引用。
- 影子模式不阻断现有业务，不自动把 impossible 改成 HUNG。
- 用人工标注校准 evaluator 的误报、漏报和误判；再决定是否进入正式 gate。

预计：2～3 开发日，评测运行成本另计。

### 试验 B：规范化续跑决策与 verified wait（P0）

借鉴 DSH 的 driver／domain 分离和 Codex 的进展分类。

- 先用 submit／observe Adapter 接两个已有运行时，不修改 Bot 画像、Skill 或工具；将 provider 状态确认差异留在 Adapter。
- 从现有恢复路径拆出纯决策函数。输入是执行代次、原生 runtime 观测、真实等待句柄、取消和预算；已接纳报告是可选增强，不作为基础路径硬依赖。
- 区分进展、已核实等待、无进展、观察不可用，不把没有消息直接解释成需要介入。
- 每次续跑使用稳定身份和 revision／generation 围栏，持久记录是否被受理。
- 用户修改目标或停止后，丢弃旧版本评估与续跑。
- UNKNOWN 先对账，不因普通超时换 Bot 或重新执行业务。

预计：3～4 开发日，仅替换一条路径；不与旧 driver 同时主动发恢复消息。

### 试验 C：根任务预算与有界止损（P1）

借鉴 Codex 的任务级记账和 DSH 的续轮计数边界。

- 先硬限制能可靠观测的任务续跑数／交接数与总时长，再记录可获取的 token／成本。
- 区分“已经排队”与“已被当前执行者受理”的轮次；明确预算是否包含在途工作。
- token 覆盖不足时显示 unknown／部分覆盖，不伪称全任务硬 token 预算。
- budget exhausted、usage limit、需要用户输入、真正业务失败分原因码收口，不伪造 complete。
- 已发送外部动作不因预算到期而被假定已撤销；停止的是新动作准入，远端取消单独确认。

预计：1～2 开发日，优先一个任务类型与一个执行宿主。

### 10 工作日安排

| 时间 | 主要事项 | 交付 |
| --- | --- | --- |
| D1～D2 | 冻结目标／轮次／节点／棒语义；定义 submit／observe 和能力边界，选两个运行时 | Bot 零改动接入约束、小型控制契约、失败分类与基线 |
| D3～D4 | 完成评估证据包与影子 evaluator | 误判分析，不改变线上终态 |
| D5～D7 | 两个 Adapter 复用同一续跑／等待决策，加入准入围栏 | Bot 零改动；无双重 driver；停止／更新／迟到事件竞态测试 |
| D8 | 已覆盖资源预算与止损原因 | 预算耗尽不冒充完成，显示采集覆盖率 |
| D9～D10 | 同样本对照、删减实验和是否启用 gate 的决策 | 保留有效机制，删除未贡献收益的提示与分支 |

## 九、如何证明不是又造了一层定制

至少比较：

- A：当前 task-loop；
- B：A＋任务级完成影子评估／证据反馈；
- C：B＋规范化续跑与 verified wait。

另加基础泛化用例：不安装 task-loop Skill、不调用任务专用回投工具的普通 Bot，仍能经过原生执行、结果收集、外层验收完成一条任务；在两个运行时验证相同契约。此路径属于新增试验，不能在未改契约时冒充已有 Relay 的验收通过。

保持同模型、工具权限、任务初始状态和预算。选择 20～30 个代表样本，条件允许每个方案重复 3 次，保留未调参样本。这是探索性证据，不足以证明生产 SLO 或很小的统计提升。

分别报告：

1. 真实验收成功率、提前完成率、虚假完成率；
2. 有用接力／无效接力数量；指定链路任务单独算命中；
3. 恢复成功、重复唤醒、重复业务副作用；
4. verified wait 误判及对正常后台工作的干扰；
5. evaluator 误报／漏报／无法判断比例；
6. 每成功任务成本、总耗时和 P95；
7. UNKNOWN／证据缺失、人工介入及预算采集覆盖率。

故障矩阵至少包含：执行已结束但没回投、回投成功响应丢失、后台仍运行但当前 turn 结束、用户停止／修改目标与评估并发、续跑已受理但回包丢失、上下文压缩后继续、重启后授权／句柄缺失、预算耗尽。

采纳条件：新控制层能够替换旧判断而不是并行叠加；第二种运行时复用同一控制契约；假成功和重复副作用不增加；收益超过额外评估成本。没有证据收益，就不增加更多 planner／evaluator／reflector。

## 十、上一轮资料仍有价值，但现在属于辅线

- [Temporal](https://docs.temporal.io/workflow-definition)：持久定时器、外部 callback、确定性控制／Activity 分离；不能替代目标完成判断，也不保证外部副作用天然 exactly-once。[幂等边界](https://docs.temporal.io/activity-definition)。
- [LangGraph](https://docs.langchain.com/oss/python/langgraph/fault-tolerance)：checkpoint／interrupt／retry；恢复可能重入节点，仍需外部幂等与 UNKNOWN 对账。适合接管单 Agent 内循环，不是远端 task-loop 的即插即用替换。
- [Anthropic 长任务实践](https://www.anthropic.com/research/harness-design-long-running-apps)：交接、独立评估与逐项删掉过时脚手架，支撑本次消融实验；不要把旧模型补丁永久固化。
- [Magentic-One](https://arxiv.org/html/2411.04468v1#S4.SS1)：事实／猜测与进展分开、有界重规划；认知 ledger 不是事务日志。
- [SWE-agent](https://proceedings.neurips.cc/paper_files/paper/2024/hash/5a7c947568c1b1328ccc5230172e1e7c-Abstract-Conference.html)：改善 Agent-facing 工具与反馈，而不是无限加工具和角色。
- [MAST](https://arxiv.org/html/2503.13657v1)：规格、协作对齐、验证终止等失败分类，帮助按失败类型选机制。
- [τ-bench](https://arxiv.org/html/2406.12045v1)：最终业务状态、政策约束和重复成功；不能只看某次 DONE 或看似合理的 transcript。
- [AWS callback 模式](https://docs.aws.amazon.com/step-functions/latest/dg/connect-to-resource.html)：提交、完成、等待外部输入分开；取消远端工作是 best-effort。
- [DBOS](https://docs.dbos.dev/python/tutorials/workflow-tutorial)：较轻量的持久执行候选，但数据库适配和等待资源语义需独立评估；本轮不建议占据主要研发工期。

## 十一、实际核验与未验证事项

已核验：

- DSH Runtime Inspect 版本、Goal Service 契约；安装包 Goal／driver／tool-goal／agent-loop 文档；driver 的 `drive`、flush、预留、pre-step 围栏、idle／cancel 处理与续轮提示源码。
- Claude Code 官方核心 Goal、Stop hook／防空转文档；不把闭源核心文档描述冒充源码复现。
- Codex 固定提交的 Goal runtime／extension／continuation／budget-limit 文件与专项源码调查。
- Avernet 当前 Relay 回投、派发、runtime 观测和同会话恢复的所属代码。

未验证：

- 本机或线上 Claude Code／Codex 安装版本是否具备所读主线功能；
- 线上 Engine 是否完整提供 Goal controller 所需轮次／后台事件；
- 当前业务样本上的 evaluator 准确率、增益和 token 成本；
- 跨 Bot token 预算的实际采集覆盖率；
- 任意框架在企业数据库／权限／部署组合中的集成；
- 真实双进程竞态、业务副作用幂等或故障注入测试。

后续若实施，应按仓库规则形成明确 Spec 与验收，更新拥有契约的知识。本文不批准依赖引入、不修改 DSH 配置、不触发真实任务或外部业务写入。

**最终建议：把 task-loop 定位为“Goal-driven collaboration harness”。优先借鉴单 Agent Goal 的外层控制机制，把多 Agent 特有能力保持为明确扩展，而不是让每种 Bot 都长出一套恢复／终止协议。**
