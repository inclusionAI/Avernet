# 上下文压缩产品化开发任务分解

本计划把 ClawMind 运行时证据、ClawWeb 读模型和四个可视化入口拆成可独立验证的任务。所有新字段均为可选；缺失数据展示为“未上报/暂无对照”，不把缺失推断为成功、零收益或 baseline。

## M0 共同数据地基

- [x] M0-1：按真实执行顺序记录 `stepId / technique / inputTokens / outputTokens / durationMs / triggeredRules`。
- [x] M0-2：为 `evidenceCritical` 字段保留 structured、prompt、finalRequest 三层 digest 和字段名，不保存原文。
- [x] M0-3：为 compression observation 标记 `baseline | experiment`，并在读模型保留可聚合的 arm 维度。
- [x] M0-4：ClawWeb projector、repository、API、前端 hooks 对结构化 steps/digest 做白名单归一化。

## A 当前 ClawMind 可直接应用

- [x] A1：轮边界保护，工具回执与首尾窗口一起自检；失败时保守保留全量。
- [x] A2：KV extraction + semantic dedup 的组合出口 fingerprint，冲突时优先关闭 dedup。
- [x] A3：sidecar 写入前做宿主 session header/assistant turn 兼容检查，兼容时才写 sidecar。
- [x] A4：尾部预算优先保留最后一条用户原话，合成记录次之。
- [x] A5：统计 raw saved、prefix cache loss、assembly retry、replay、人等候成本，输出 `netSavedTokens` 和 `cachePrefixStable`。
- [x] A6：workflow 作者声明 `evidenceCritical`，关键字段提高保护等级并进入三层 digest 链。
- [ ] A7：Side Ledger + CAS，提交前核对 riskRef/approvalId/version/valid-to/receipt digest，不完整则 re-query/pause。
- [ ] A8：审批签名票据，提交前校验 cardId/contentDigest/revision/effectIdentity/TTL/锁，兼容旧卡读取。

## B 业界能力吸收

- [ ] B1：raw transcript、derived summary、model context 三通道分离，压缩失败可回退原文。
- [ ] B2：压缩失败冷却状态机（attempting/cooling/fallback），保留最近成功版本。
- [ ] B3：节点级恢复令牌，包含输入摘要、分支、审批卡、工具回执 digest 和版本，避免副作用重放。
- [ ] B4：工具输出展示版与索引版分离，prompt 保留关键数字/一句话，原文按 hash 回读。
- [ ] B5：按距下一个消费节点的 `useDistance` 调度保护与淘汰。
- [ ] B6：空闲窗口轻压、70% 中压、临近超限完整压缩的异步渐进式调度。

## C ClawWeb 四个入口

- [x] C1 Run 详情：结构化六步瀑布、每步技术/输入输出/耗时/规则、digest 完整性、sidecar→宿主恢复→prompt 生效证据链、baseline/experiment 收益小条。
- [x] C2 Dashboard：改动收益卡、baseline/experiment 对比、保护回执率、出口碰撞、宿主恢复率、净收益；无对照数据不伪造 0。
- [x] C3 压缩实验：前后改进对照表、净收益瀑布、凭据保留/出口碰撞/净收益列，并按 arm 分组。
- [x] C4 工作流压缩 Tab：步骤-技术分布、工作流级证据链完整性、sidecar 写入率/宿主恢复率/effective prompt 率，保留现有 CompressionPanel 能力。

## 当前实现状态

- M0 与 A1-A6 已在 ClawMind 的 `codex/clawmind-compression-product` 分支落地，并通过上下文压缩、sidecar restore、egress fingerprint、net benefit、evidenceCritical 回归测试。
- C1-C4 已在 ClawWeb 的 `codex/clawweb-compression-arm-label` 分支落地；四个入口共用同一套安全 read model，缺失值保持 `null` / “未上报”。
- A7-A8、B1-B6 仍作为下一阶段 runtime PR：它们涉及 Side Ledger/CAS、审批签名票据、raw/summary/context 三通道、恢复令牌、双档工具输出、useDistance 与渐进压缩调度，不能仅靠前端展示伪造完成。

## 实施顺序与验收

1. M0-4 先打通读模型，避免四个页面各自解释原始 evidence。
2. A1-A6 采用 ClawMind 已有成熟分支提交合并，A7-A8 与持久化/审批边界另开 PR。
3. C1-C4 共用安全的 `CompressionObservation`/`CompressionDashboardSummary` 类型和小组件；实验离线链路不复用线上观测链路。
4. 验收必须包含：旧 payload 兼容、digest/原文红线、缺失数据语义、baseline/experiment 对照真实性、repository + API + UI tests、`git diff --check` 和源文件行数检查。
