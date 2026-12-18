# Monitoring diagnosis-event/v4：标签与 Action 分离

更新：2026-12-17。本文扩展 v3，不改变运行身份安全契约。
本次接收端同步 `recovery-eligibility/v4`；本地验证不代表合并、部署或真实自愈验收。

## 1. 统一对外定义

- 任务是否完成：截至诊断截止时间，诊断范围内用户要求 Bot 完成的任务，是否已经按要求完成。
- 是否人工纠错：诊断范围内，用户是否发出过针对 Bot 此前响应或执行的纠正、返工或调整指令。正常新任务、补充信息、授权、审批及确认不属于人工纠错。
- TC Code：有证据支持的范围内问题归因，不等同当前未恢复状态。
- `UNRESOLVED`：诊断失败；`ALERT`：诊断成功且任务未完成且有合法 TC；其余成功为 `PASS`。
- 实时自愈业务资格：诊断成功 AND 任务未完成，人工纠错不参与资格判断。仅发送前计算，不新增持久标签。

实时诊断当前轮次；历史诊断其窗口内的有效请求。二者范围不同，告警公式相同；历史不请求自愈，由生产者/路由维持该边界，接收端不从 v4 标签推断诊断来源。人工纠错/Biz_Tag 不参与告警和自愈资格判定。

PASS 不是“无故障”或“已完成”。过程发生问题而最终完成任务，可为 PASS + Code + confidence + Biz_Tag。未完成但没有可支持 Code，也是 PASS。不能通过清空 Code 或伪造完成标签改变 Action。

## 2. 传输和验证

新写 schemaVersion：`claw-monitoring/diagnosis-event/v4`，告警对应 `diagnosis-actions/v1`，自愈资格独立使用 `recovery-eligibility/v4`。

- 沿用完整 v3 字段集，所有键必需，runtimeIdentity 为平铺字符串对象或 null；保持 botId/entityId/env 复合身份。
- 成功标签 handlerName 仅允许 COMPLETED / NOT_COMPLETED，humanIntervention 为严格布尔。
- tcFaultLabel 必须属于 `tc-catalog.ts` 固定的 67 个合法 Code；有 Code 必有有限 `[0,1]` confidence，没有 Code 则 confidence=null。
- 服务端重算 Action 并核对；矛盾事件拒绝，不落库、不触发自愈。
- UNRESOLVED 的 handlerName、Code、confidence 和 finding 业务分类均为 null；humanIntervention=false 为兼容占位，UI 展示“未判定”。
- 生产者负责原始证据引用及业务分类组合的验证；HTTP 层不声称验证未传入的原始证据。
- v2/v3 按原分支验证，v1 仅保留已有读取，不开放新的旧版本写入。
- bot-check、身份解析、鉴权、授权范围与 ACK 格式不变。

`action-policy.ts` 是无 I/O 的策略模块；`validation.ts` 负责 DTO 完整性和一致性；repository 原样存储标签及 schemaVersion，浏览器 DTO 不泄露 runtimeIdentity。

## 3. 自愈发送与幂等

`session-recovery-trigger.ts` 在现有白名单与身份校验前应用资格筛选：

| 场景 | 跳过原因 |
|---|---|
| 旧事件 | legacy_policy |
| 诊断失败 | diagnosis_unresolved |
| 标签组合不合法（防御性） | invalid_tags |
| 已完成（无论有无 Code） | task_completed |

仅合法 v4 成功事件中 `handlerName=NOT_COMPLETED` 继续走身份校验和自愈准入。未完成时，有 Code 的 ALERT 和无 Code 的 PASS 均可创建任务。已完成的 PASS 即使有 Code 也只保存诊断，不自动建单。无 Code 沿用现有 `tc_fault_label=null` 接口，不编造归因。资格不等于已执行或已修复。优先返回的原因只用于定位，不改变公式；跳过日志标记自愈资格版本，不记录运行凭据。

重复上报仍会调用 trigger，补偿“诊断落库成功、首次任务创建失败”的情况；保持稳定 delivery key，由既有任务服务幂等。不允许改成“只有首次插入触发”。拒绝冲突重放、权限隔离和失败传播保持原样。

OC v4 与 v3 一样传完整 `target.runtime_identity`，不改写监控事件身份，不用 traceId 冒充运行身份。TE 不因此伪造 OC 身份。

### 可选的会话 NAS 定位提示

诊断上报可额外携带 `sessionNasPath`（绝对路径，最多 4096 码点；省略或 null 保持原行为）。
生产者传自己实际读取的原会话 `.jsonl` 绝对路径，在诊断作业及 outbox 中冻结，重试保留同一值。
2026-10-27 的落表需求扩展原入口提示约定：字段与完整原始 credentials 随诊断行一并写入
`insight_monitoring_diagnose.session_nas_path`（nullable TEXT，utf8mb4，无新索引），省略／null 存 SQL NULL。
该字段是首次写入不可变的内部元数据，不参与诊断内容相等比较，重复请求不补写或覆盖，
不新增“路径不同一律冲突”的规则；其他诊断内容及 credentials 的冲突检查不变。
字段不返回 ACK／页面、不进入日志。生产列由运维／表负责人预先新增，服务只读检查，不自动 ALTER。
先部署含本次落表逻辑及原路径消费能力的 ClawWeb，再部署生产者；生产者不新增独立开关。

落库成功后，首次和重复请求均继续以本次验证后的原事件调用 trigger，
保留“首次已落库但自愈创建失败”的 503 重试补偿；不新增为触发回查数据库的步骤。
以下自愈定位、授权与执行行为沿用原实现，不属于本次落表修改。

仅当 OC 的 `runtimeIdentity.BOT_TYPE=service` 且 `STAGE=online` 时，入口核对路径的
env、ENTITY_TYPE、ENTITY_ID、Bot、agent 和会话 ID，从实例目录后缀取得 `DEVICE-<32位小写十六进制>`。
online 是生命周期阶段，不是 env=prod 的别名。只有该设备 ID 与 `CLIENT_ID` 不同时，
才复制身份并替换自愈请求副本的 `CLIENT_ID`，同时输出 warning（事件／Bot／旧新设备 ID，
不输出 TOKEN、完整 credentials 或 NAS 路径）。一致时不复制、不告警。

个人 Bot、draft／verify、TE、缺少路径或路径不匹配该会话命名空间时，继续原有定位。
路径格式错误（非绝对路径、控制字符或路径穿越）在上报边界拒绝。
后续自愈解析器、阶段／版本选择、设备归属与有效性校验、会话读取及消息发送均不变。
纠正后的设备 ID 由现有自愈任务保存；重复上报沿原 delivery key 幂等，若后续提示试图切换
已保存任务的实例，仍由原有任务内容一致性检查拒绝。

### 可选的诊断 Token 用量与输入上下文长度

诊断事件 v2、v3 和 v4 可携带 `diagnosticExt`。首版结构为
`{"usage":{"input_tokens":20,"output_tokens":5}}`。两个字段各自为非负安全整数或
`null`，代表本次诊断的各方向合计。任一次模型请求缺少某方向用量，该方向合计
填 `null`。已有 `UNRESOLVED` 结果也可携带已取得的用量。

扩展示例：`{"usage":{"input_tokens":50,"output_tokens":12},"context":{"input_chars":99}}`。
`usage` 仍必填。可选的 `context` 仅接受 `input_chars`：非负安全整数或 `null`。
正式实时诊断以 Unicode 码点计量主证据：同一来源优先取会话文本，否则计紧凑 JSON 结构事件；
不计提示词或修复指令。重试累加 Token，不重复计量上下文。未知长度可省略 `context`；
已知 0 与未知不同。只传数值，不传证据文本。

ClawWeb 在首次写入诊断时将对象存入可空列
`insight_monitoring_diagnose.diagnostic_ext_json`，省略对象时存 SQL NULL。
同一事件重发保留首次写入值，原诊断内容仍按既有规则校验。ACK 与页面沿用原有字段。
部署先准备数据库列，再更新 ClawWeb 接收端，最后更新生产者。

2026-10-26 已 fetch 并核对 `origin/dev@6cd36d885`：接收端自 `dfe3be1e4`（2026-10-22）已支持 `target.runtime_identity`，`75d32bdde` 还补充了集成交接测试。此前基于旧工作树 `91b860c76` 得出的“不支持”结论撤回。fetch 仅更新远端引用，未合并/变基含未提交改动的工作树；最终集成需基于最新代码重跑测试，不能把旧检出的拒绝行为当作当前产品限制。

运行中人工纠错导致暂停的执行器逻辑未改变；入口资格测试不等同执行中竞态暂停的生产验收。

## 4. 前端与统计

- “是否人工干预”改为“是否人工纠错”，内部字段不改名。
- PASS 展示“不告警”，UNRESOLVED 展示“未判定”。失败占位 false 不显示为“无纠错”。
- PASS 的 Code、归因置信度、业务分类照常展示。
- 详情标注“统一口径 v1”或“旧口径 / 版本未知”；旧结果不重新计算。
- 新旧策略分开统计；诊断覆盖、曾有 Code、当前 ALERT、自愈资格、已创建、已执行、已修复不是同一指标。已有 session 去重口径也不能和新轮次统计直接比较。

## 5. 实时自愈轮次过滤

实时保留已有的诊断前过滤：仅检查当前轮首个 user/human 输入的 `[会话自愈` 前缀（允许已有渠道包络）。命中后将内部作业记为 `SKIPPED / SELF_HEALING_ORIGIN`，不调用诊断模型，不生成诊断结果、投影、上报或告警，不触发自愈，也不在 ClawInsight 展示为 UNRESOLVED。它不计入诊断覆盖或诊断失败；仅保留内部跳过记录。

这是沿用发送端标记的业务约定，不是发送者身份认证。本期不新增可信来源字段，也不引入来源不明降级状态。assistant/tool 文本、嵌入历史、正文中引用该标记或后续用户消息均不能导致整个当前轮次被跳过；不会排除整个 session。历史仍可检测自愈消息，但消息本身不证明已执行或已修复，也不能抹去真实人工纠错。

## 6. 测试与发布

共享 `server/fixtures/monitoring/action-policy-v1.json` 保持历史内容，与 CV 一致，继续校验告警及传输；其中自愈列为旧规则，不作为当前资格依据。fixture SHA-256：
`c93d606b4a1b18d571e7f7c1eb2b2568ab6c72a5b1ec3c94df282b272a633bd9`。

当前资格由 `server/fixtures/monitoring/recovery-eligibility-v4.json` 的 9 个向量验证，与 CV 对应 fixture 字节一致，SHA-256：
`2b6d10dddf77619239fb6b381854449fae96fded96bbef7efdde7e499e56ad42`。

覆盖：版本专用解析、Code/confidence/Action 矛盾、PASS 标签、有纠错仍可具备资格、无 Code 请求、旧事件存储 ACK、真实任务落库及重复/并发/丢 ACK/创建失败重试、白名单、运行身份保密、浏览器展示。所有任务执行器使用测试替身，不代表真实干预成功。
本地命令：`npm run test:monitoring`、`npm run check`、`npm run build`、`npm run test:monitoring-preview`、`npm run check:monitoring-preview`、`npm test`。

先接收/UI 后生产者；过渡阶段旧事件不再触发自动自愈，必须明确安排切换窗口。CV 日级历史默认 file-only，只有经确认的新口径独占目标才允许写 ODPS。
回滚先暂停新生产或现有白名单中的自动自愈，保留可读 v4 的服务及 outbox 原始字节；不得改写协议版本来重新投递。最新基线集成回归和真实执行链路验收完成前不宣称可全量上线。
