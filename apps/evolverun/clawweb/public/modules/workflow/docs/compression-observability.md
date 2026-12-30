# 上下文压缩可观测与受控实验入口

> 状态：当前 ClawWeb 源码中的 UI/API 合同。是否已部署到某个环境，以对应部署版本和读/写 API 能力为准。

线上压缩观测有三个入口。受控实验的结果由独立页面展示，不计入线上压缩观测：

1. **运行实例级**：在 `/runs/:flowId` 的「上下文压缩」页签查看当前实例的结构化事件，包括阶段、算法、输入/输出 token、节省 token、耗时、状态、生效、fallback 和错误/跳过原因。页面不展示原始 prompt、工具输出或压缩正文。
2. **工作流级**：在 `/workflows/workspace?workflowId=<workflowId>&tab=compression` 的工作流侧栏「上下文压缩」入口查看该工作流全部运行实例的聚合大盘。大盘保留未观测实例，并提供算法分布、覆盖率、token 节省、压缩比、P50/P95 延迟、fallback 和实例明细。
3. **全局线上算法对比**：在管理员数据大盘的「任务护航 / 研发效能 / 上下文压缩」顶层页签中比较跨工作流的线上指标。它不是受控实验结果，不用线上样本推断算法的质量、成本或延迟。

## 独立入口：上下文压缩实验

在「任务护航 → 全局 → 上下文压缩实验」（`/workflows/workspace?tab=compression-experiment`）查看，不需要先选工作流。平台管理员和评测管理员可访问；界面和 API 都校验权限。

v1 只支持**有界离线合成实验**：浏览器提交固定参数，独立 Worker 调用 TraceComp 研究命令行生成合成样本和指标，不调用真实模型，不读取业务运行、Bot 配置或线上上下文，也不产生任何自动上线动作。没有可用 Worker 时页面可读但不可发起；已配置 Worker 时运行详情会显示 Worker 上报的位置标签（`scene`）。

### 发起合同

- `GET /api/bench/compression/executor` 返回 `{ available, executor }`。`executor` 是 Worker 上报的运营位置标签，不是主机名或内网地址。
- `POST /api/bench/compression/runs` 提交实验。要求已认证的平台管理员或评测管理员、精确同源请求、`Content-Type: application/json` 和 `X-ClawWeb-Compression: v1`。成功返回 `202` 和 `{ runId, status }`；`202` 只表示实验已入队。
- 请求字段固定为 `name`、`cases`、`seed`、`budgetPercent`、`algorithms`、`requestId`。样本数 4–200，随机种子 1–2147483647，预算 1–100，算法必须包含 `full`，最多 7 个且不可重复。`requestId` 必须为 UUID v4，用于幂等重试。
- 终端返回 `403`（未认证/无权限/跨域）、`400`（参数无效）、`409`（UUID 复用但配置不同）、`429`（待运行队列超过 16 个）、`503`（实验表或 Worker 不可用）。错误消息不携带命令行、环境变量、主机或文件系统路径。
- 状态只有 `pending`、`running`、`completed`、`failed`。完成前不展示伪进度、部分 case 数或预估指标；失败时没有结果图表，显式显示失败状态。

### 存储与隔离

| 数据表 | 对应页面内容 |
| --- | --- |
| `cm_context_compression_bench_runs` | 实验运行列表和运行头信息，包含状态、数据集、模型、样本与算法数量等。 |
| `cm_context_compression_cases` | 算法对比和样本明细。算法对比说明取样范围，缺失指标不补零；token 保留率为输出 ÷ 输入，缩减率为 1 − 保留率。 |
| `cm_context_compression_metrics` | 实验产生的指标记录，按记录展示层级、算法、split、聚合方式、单位、样本数和置信区间；不把不同口径再次平均。 |
| `cm_context_compression_worker` | 可选的单例 Worker 租约表：位置标签、活跃 run 和租约到期时间。ClawWeb 只读取可用性，不通过该表下发命令。 |

三张结果表以 `bench_run_id` 关联；样本级指标可用 `case_id` 关联样本。实验运行写入方固定为 `tracecomp-web-v1`、`suite=tracecomp-offline-v1`；读 API 只投影白名单关系列，不返回原始上下文、实验配置 JSON 或工具输出。

ClawWeb 不执行实验，也不在 HTTP 进程内启动后台轮询。独立 Worker 按如下顺序部署：

1. 在已有三张实验表的目标数据库上应用 `apps/evolverun/clawweb/scripts/sql/compression-worker-v1.sql`，添加可选单例租约表。
2. 在能访问同一数据库和 TraceComp 研究仓库的机器启动 `public/modules/clawevolve/dist/server/compression-worker.js`，设置 `DATABASE_MODE`、`SQLITE_PATH` 或受支持的 MySQL 数据库配置、绝对 `TRACECOMP_ROOT` 和 `TRACECOMP_LABEL`。启动时 Worker 会先执行 TraceComp 自检、验证表结构并取得租约，随后串行领取、执行和原子落盘任务。
3. Worker 每 10 秒续约，租约 45 秒。异常退出后，新的 Worker 接管时会把原活跃 run 标记为失败，并拒绝旧 Worker 的迟到结果；结果写入和状态更新在同一个事务内，失败自动回滚。
4. 网页服务通过部署方注入的服务器端身份/权限解析器和精确浏览器外域配置启用提交；没有该组合时保持只读。本机 public dev profile 可显式设置 `TRACECOMP_DEV_ORIGIN` 为唯一的回环 HTTP origin，仅供本地验证，远端部署必须走受信任的部署集成而不是该变量。

### 读 API

API 入口为 `GET /api/bench/compression/runs`、`GET /api/bench/compression/runs/:benchRunId` 和其 `/cases`、`/metrics` 子接口。分页查询由 `limit`、`offset` 和响应中的 `hasMore` 区分下一页与空结果。详情中 `casesHasMore`、`metricsHasMore` 标记还有未返回的记录。列表支持以 `from`、`to` 筛选时间，尚未启动的实验按创建时间筛选。缺少实验表时 API 返回 `503`，不同于没有数据。

页面轮询 pending/running 状态的列表和详情，到达终态后停止；列表翻页、选中 run、case 和指标分页仍保留在 URL 参数中，便于恢复和分享当前视图。

## 数据口径

- 事件和实例聚合由 `/api/runs/:flowId/compression`、`/api/compression/overview` 读取。运行详情单次最多读取 500 条事件，避免运行中新增事件导致分页重复或遗漏；还有未读取事件时，页面标明时间线和指标仅基于已读取的部分。
- 运行时间线在 `evidence.compression.structuredContext.stats.steps` 有上报时，按原顺序展示最多 64 个步骤的技术、输入/输出 token、耗时和触发规则。步骤来自事件记录，合并已有投影时保留；只有旧版 `stepsApplied` 技术名称时，仍显示原有标签，不推断分步指标。步骤不计入事件数或聚合 token。
- 实例覆盖率按本窗口实例表中的授权运行去重计算，包含窗口内上报观测但较早启动的运行。只有有效字段一致性证据的运行也标为「已观测」，不依赖投影或实验分组；未上报的 token 指标保持 `null`（页面显示「—」），这些证据不占数值聚合额度。没有压缩观测的运行才显示为「未观测」，不等同于压缩率为 0。
- `fallback`、`error`、`skipped` 和「已进入 prompt」等状态来自上报事件；前端不会从普通运行日志猜测压缩结果。
- 运行详情的「压缩实验分组」来自该条结构化上下文事件的 `evidence.compression.structuredContext.stats.arm`（`baseline` 或 `experiment`），不是整条运行的全局分组。未上报或取值无效时不显示标签，不据此推断是否压缩、生效或提升质量，不改变既有总览指标或离线实验结果。大盘的 `armSummaries` 仅汇总已标注的结构化观测，不用未标注的旧版统计或投影回填值填补缺项；每项 token 总量、压缩比均值和耗时均值都要求组内对应数据完整，否则返回 `null`（页面显示「—」）。普通 `savedTokens` 仍可按单条事件已知的输入/输出量计算；`rawSavedTokens` 和 `netSavedTokens` 分别使用明确上报的值，不互相填补，也不以普通节省量冒充 raw saved。离线实验同样不以普通节省量填补 raw saved。
- 运行详情只从 `evidence.compression.structuredContext.stats.evidence`（兼容 `evidenceCritical`、`evidence_critical`）读取「关键字段一致性」。单次运行 API 的 `events[].compression.evidenceFields` 最多返回 32 个有效条目，每条包含 `field`、可选的 `consumer`、`status` 和 `missingLayers`。即使同一条结构化观测没有上报数值，有效证据也会保留。仅含证据的条目不替代既有整体指标来源、不继承投影补齐的指标，也不占总览指标行数额度；明确上报的回退等结果仍计入总览；它仍参与分组完整性判断，分组缺项不由旧版统计或投影回填。无论是否有事件投影，都从事件日志读取证据；不从旧版根级统计、会话或投影元数据推断，也不返回摘要、源路径或原值。
- 这项检查只比较**压缩后结构化值 → 构建器序列化的同一字段 → 主调用交给 OpenClaw 宿主的同一字段**；不验证压缩前内容或模型提供商是否收到。三层都观测到才有「一致」(`match`) 或「不一致」(`mismatch`)；任一层缺失则为「无法核对」(`unavailable`)，并列出 `structured`、`prompt`、`finalRequest` 中缺失的观测层。未上报或没有有效条目的历史运行不显示该区块。字段条目不计入聚合指标，也不进入大盘或离线实验。
- 读 API 不可用时，页面显示能力不可用原因，不展示伪造的指标。

## 入口变更

工作流「运行概览」只保留运行列表、节点分析和异常流程。工作流级压缩统计不再作为运行概览内部子页签，而是通过侧栏独立入口访问；这样可以明确区分运行列表、线上压缩观测和离线受控实验三类数据。

## 存储与上线核对

- ClawMind 通过 Run Evidence API 上报结构化压缩事件，不直接连接 ClawWeb 数据库。ClawWeb 保留 `workflow_run_evidence_events`，同时将白名单指标投影到 `workflow_compression_observations`。实验表不参与此链路。
- 实例和工作流观测按可信的运行记录限定访问范围，并可从未投影的历史 evidence 读取结构化事件。页面不将无证据的实例当成压缩效果为 0。
- 执行 DDL 与部署代码是两步：先核对 ClawWeb 数据源中的三张实验表，预发另行配置 Worker 租约表；再用一笔最小合成实验校验提交、位置显示、pending→终态轮询、列表、详情、case 指标分页和失败回滚，另触发一次工作流压缩校验实例和工作流大盘。验证完成后，按部署方权限策略显式开启提交；没有注入身份解析器或 Worker 时保持只读回滚非常简单：不启用 `compressionLaunch`，或停止/下线 Worker。
