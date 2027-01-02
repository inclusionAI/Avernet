# Guardian RSI：按原方案验收 P0–P5

核对日期：2027-01-02。基准：ClawMind `docs/2026-12-31-clawmind-rsi-clawweb-plan.html` 第 5–11 节。核对对象是 ClawMind `codex/guardian-publication-contract` 与 Avernet `codex/guardian-rsi-traceable-pairs` **工作树**，不是远端主干、发布包或 PROD。以下 ClawMind 路径相对引擎仓库；本仓库链接相对本文。

**结论：尚未全部完成。** 已能从真实 controller 的一次运行内救援，走到 ClawWeb 有签名、有幂等约束、有工作流权限边界的证据视图。线上跨运行推广、引擎版本回滚和论文实验结果不能从这条链路推出。

| 阶段 | 可以复验的实现 | 达到方案验收还缺什么 |
|---|---|---|
| P0 可信实时救援 | 精确命中的 verified typed lesson 可直接执行；controller 保留有界 retry；proposed 与 settled 各有稳定身份。使用已配置的本地 outbox 时，接收端不可用和提交后响应丢失均有跨进程补发回归。 | 本机临时 SQLite、合成故障不是生产秒级恢复分位数，也不是主机掉电、磁盘不可写时的无损保证。 |
| P1 受限 Repair Agent | `typed-repair-operators.ts` 校验预算与允许字段；`repair-workspace.ts` / `repair-worktree.ts` 提供隔离的工作空间。已验证真实 `patch-prompt` 执行，不把提案计为成功。 | 将预批准工具切换、optional 跳过、剩余图重排等逐个接入正式 executor；在真实有副作用节点证明失败补偿与超时降级。仅有算子或 workspace 不能算动作已执行。 |
| P2 Overlay / Canary | `runtime-overlay-admission.ts` 将 attempt/run 的 scope、TTL、次数和持久化授权接入 dispatch；存在稳定分桶、阈值和 circuit 决策组件。 | 让两个**不同正式 run** 的短期 canary 通过宿主分流；实测退化停止、后续流量回 baseline、审批候选生成。单 run 内的第二次 attempt 不算灰度。 |
| P3 可追溯证据 | [Dashboard](../web/pages/GuardianRsiDashboard.tsx)、机制登记、[Paper View](../web/components/GuardianRsiExperimentPaperView.tsx)、[证据导出](../server/services/guardian-rsi-evidence-export.ts)。本地跨仓验证了签名、落库、范围统计、JSON 导出与详情；可从每组胜负下钻到实际选中的两条结算记录，CSV 有逐列解析回归。 | 从正式实验的一项结论，经 Episode 到**可读取且校验 digest 的原始 artifact**，验证授权、脱敏及版本；补齐原方案各图表与真实数据分母。引用存在不等于原件可用。 |
| P4 机制自进化 | `mechanism-rsi-orchestrator.ts`、revision ledger、replay scheduler 将候选、训练/holdout、固定安全门禁、离线准入和回滚记录串联；job 接管与旧 owner 的提交以存储锁隔离。 | 对冻结基线在未见故障族上实测增益与安全回归，并对接受控发布器。`canary-admitted` 仍需外部发布，不会自动切流。 |
| P5 引擎韧性 | 单机 host 可显式启用持久 overlay；worker 隔离、supervisor 的判定，以及运行中和重启后的授权约束已有针对性覆盖。 | 同时运行两个真实引擎版本，隔离故障 worker，演练 shadow/canary 自动回滚；给出受影响 run 数量和恢复 SLO。单机租约不等于跨主机 exactly-once。 |

## 运行时安全边界

- 默认仍是内存模式。宿主设置 `CLAWMIND_GUARDIAN_RUNTIME_OVERLAY_PERSISTENCE=ndjson`、`CLAWMIND_GUARDIAN_RUNTIME_OVERLAY_DIR` 指向已存在、由服务用户拥有的私有目录（建议 `0700`），才启用持久授权。目录可能含执行用 prompt，不是可公开的 telemetry。配置错误或收不到持久扣次确认时，不允许悄悄改用内存授权。
- `register → acquire lease → fenced consume` 不是执行成功。派发前还要检查实际时效与运行约束；独立业务重试可退回原节点与原截止时间，**仅限救援**的重试不得借用 baseline 多跑一次。持久扣次不代表重启后可以自动重放旧 repair。
- Episode `scope=run` 表示该修复在这次运行里的授权范围，并非已经推广到别的 run；`rescued` 也不等于 workflow 已正式修复或 lesson 已验证。

## ClawWeb 的统计口径

- [配对](../server/services/guardian-rsi-experiment-view.ts)只取已结算的 `rescued` / `failed`。单对可有点估计，不返回无法估计方差的 95% 区间。带部分 immutable assignment 的记录可追溯，但不计配对胜负；同一配对键、同一 arm 有冲突 revision 时，只排除有歧义的配对；仅含 arm 的历史记录保留在独立 legacy 范围内，不与正式实验混配。
- [配对键契约](../server/contracts/guardian-rsi-experiment.ts)区分内外层：显式键或由原始字段以 U+001F 连接的默认键是一个整体；再连同 workflow、作用域等外层字段逐项编码，以 `|` 分隔。JSON 的 `pairKey` 与 CSV Episode 行的 `episodePairKey` 是实际键，不是汇总行的策略名称。
- **配对结论 → 两条原始结算记录**：[Paper View](../web/components/GuardianRsiPairEvidence.tsx) 和 JSON 证据包的 `experiment.pairedComparison.pairs` 使用同一批记录，按 `pairKey` 排序。每行包含实际入选的 baseline/candidate Episode ID 与观察胜负；同臂多条合格记录先取最早，有时间戳并列时取 ID 较小者。页面通过当前权限范围内的详情接口读取脱敏字段，不打开上报的任意 URL；旧服务没返回 `pairs` 和新服务返回 `[]` 分别显示。统计没有因果归因的含义。若历史 JSON 写的 Episode ID 与用于详情查找的 SQL `event_key` 冲突，完整实验/导出返回 409，而不是链接到另一条真实记录。
- [Learning Gain](../server/repositories/guardian-rsi-repository.ts) 允许 baseline 与 candidate 采用不同 revision，但同一 arm 须唯一；计算同一 experiment/manifest 下的已结算救回率差。它是观察差值，**不是**方案要求的冻结 holdout 因果增益。缺失的 blast radius 不显示成零。
- [有界实验查询](../server/routes/guardian-rsi-experiment.ts)对损坏历史快照拒绝出结论；超过 200 条需缩小时间范围，显示与导出使用同一范围。可选机制登记失败不会清空正常的工作流统计。历史行的 workflow 身份必须与查询列一致；历史 `bot_id` 规范为 `botId`，冲突不作有效数据。配对键中断裂的 UTF-16 码元在新写入时返回 400，含此类旧行的实验范围返回 409，不产生伪造的替换键。

### Repair Episode 补发契约

- 对同一个 `episodeId`，首次写入返回 `201`；相同补发返回 `200` 和 `duplicate: true`。`evidence.botId`、`evidence.bot_id` 都可使用；同时出现时必须是相同的合法标识，否则返回 `400`，不写库。
- 接收端先比较完整快照。若不一致，仅对没有写入格式标记的行，额外比较去掉本次 `evidence.botId` 后的完整 JSON。#5881 之前的写入器忽略 bot；#5881 的写入器保存 bot，但同样没有格式标记。因此，对两者写下的无 bot 记录，系统不能区分“当时丢弃了 bot”和“当时没有提供 bot”。匹配时返回 `200` 确认原记录，不确认补报的 bot 身份，不改写历史或影响范围统计。
- 新写入在同一行的 `note` 中记录接收格式，不改变 `evidence_json` 或对外响应。对新记录补加、更换或删除 bot 标识，或改变任何记录的其他已存字段，仍返回 `409`。

## 可复现检查

在两个仓库分别安装其锁文件对应的依赖。下列命令使用本地测试数据，不访问业务数据库。

```sh
# ClawMind 根目录
node_modules/.bin/tsc --noEmit
node --import tsx --test --test-concurrency=1 tests/guardian-*.test.ts \
  tests/evolution-replay-engine.test.ts tests/replay-evidence-harness.test.ts \
  tests/causal-repair-evidence.test.ts tests/node-attempt.test.ts \
  tests/recovery-restart-handoff-store.test.ts tests/recovery-restart-safe-retry.test.ts \
  tests/recovery-result-save-dispatch.test.ts tests/platform/adapter-to-deps.test.ts

# 宿主 CLI、发布包及真实工具清单；不使用强制退出
node --import tsx --test --test-concurrency=1 tests/platform/{hermes-entry,mcp-entry,cli-entry}.test.ts \
  tests/published-pack-hosts.test.ts tests/manifests-tool-whitelist.test.ts

# Avernet/apps/evolverun/clawweb
npm run check
npm test --workspace @avernet/workflow -- guardian-rsi guardian-mechanism-registry GuardianRsi --maxWorkers=4 --minWorkers=1
npm test --workspace @avernet/clawweb-shared -- server/__tests__/guardian-rsi-schema.test.ts

# 在同一 ClawWeb 根目录，先 export CLAWMIND_CHECKOUT=已安装依赖的引擎源码绝对路径
(cd public/modules/workflow && npm exec -- vitest run --config e2e/guardian-rsi/vitest.config.ts)
```

[跨仓联调说明](../e2e/guardian-rsi/README.md)：临时密钥、真实 Ed25519 中间件、完整 SQLite 迁移和 scoped API；业务 executor、Guardian 提案、宿主业务状态、聊天通知和 viewer 权限使用 fixture，不测试宿主业务状态恢复。正常路径最终只有 1 条 proposal 和 1 条 rescued settlement。服务返回 503 后在独立的新引擎进程补发，接收端得到两个 `201`；数据库已提交但响应断开时，重启补发得到两个幂等 `200`，记录仍只有两条。两种恢复均不重跑业务节点，再次排空为 0。这里没有模拟整机断电。

### 本次验证结果（本地，不是远端 CI）

| 范围 | 证据 |
|---|---|
| ClawMind | 功能工作树的 Guardian/恢复聚焦 766/766；宿主 CLI、发布包与工具清单 129/129（自然退出）；`tsc --noEmit` 通过。不是全库测试或部署结果。 |
| 旧版进程恢复 | 旧 outbox 半行在 ingress 与 `.processing` 的独立复验 8/8；已观测边界并确认后缀才补发。旧版仅限救援的 reservation 缺失前次凭据且本地已写 `running` 时，进入持久人工核对，不重跑业务；涵盖保存阻塞前中断、保存后丢回执。该单节点结论不覆盖与其他节点的未派发业务重试并存时的人工重试。 |
| ClawWeb | workflow 聚焦 12 文件、114/114；共享 schema 5/5；public bootstrap 权限 1/1。`npm run check` 和 workflow build 通过。共享 schema 的受管数据库分支检查不等同于真实 MySQL。 |
| 跨仓 | 正常、503、已提交但断连共 3/3。恢复场景使用两个进程、同一 outbox 与同一接收端数据库。 |
| 写锁跨越租约到期 | 独立线程持有 SQLite 写锁。在独立复验中，提交分别越过租约期限 276 ms / 243 ms，只有原业务允许重试时才执行基线；纯救援没有派发。该数字是人为施加的阻塞，不是恢复延迟 SLO。 |

## 尚不能做出的论文结论

尚无本轮可核验的 WorkflowReliabilityBench 发布物、预注册的对照组与消融结果、跨引擎/跨 workflow 的 holdout、transfer/negative-transfer 与带置信区间的真实收益。下一项有判别力的验收是：固定故障集、种子、修订版本与预算；在相同样本上比较 retry-only、parent rerun 和 candidate repair；保存可校验 artifact，并分别报告恢复耗时、业务副作用和回滚前影响范围。不能用单测数量或演示中的一次成功替代这些指标。
