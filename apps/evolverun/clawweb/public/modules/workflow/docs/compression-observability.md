# 上下文压缩可观测入口

> 状态：当前 ClawWeb 源码中的 UI/API 合同。是否已部署到某个环境，以对应部署版本和读 API 能力为准。

线上压缩观测有三个入口。受控实验的结果由独立页面展示，不计入线上压缩观测：

1. **运行实例级**：在 `/runs/:flowId` 的「上下文压缩」页签查看当前实例的结构化事件，包括阶段、算法、输入/输出 token、节省 token、耗时、状态、生效、fallback 和错误/跳过原因。页面不展示原始 prompt、工具输出或压缩正文。
2. **工作流级**：在 `/workflows/workspace?workflowId=<workflowId>&tab=compression` 的工作流侧栏「上下文压缩」入口查看该工作流全部运行实例的聚合大盘。大盘保留未观测实例，并提供算法分布、覆盖率、token 节省、压缩比、P50/P95 延迟、fallback 和实例明细。
3. **全局线上算法对比**：在管理员数据大盘的「任务护航 / 研发效能 / 上下文压缩」顶层页签中比较跨工作流的线上指标。它不是受控实验结果，不用线上样本推断算法的质量、成本或延迟。

## 独立入口：上下文压缩实验

在「任务护航 → 全局 → 上下文压缩实验」（`/workflows/workspace?tab=compression-experiment`）查看，不需要先选工作流。平台管理员和评测管理员可访问；界面和 API 都校验权限。只读，不在页面启动实验，也不往实验表写入。

| 数据表 | 对应页面内容 |
| --- | --- |
| `cm_context_compression_bench_runs` | 实验运行列表和运行头信息，包含状态、数据集、模型、样本与算法数量等。 |
| `cm_context_compression_cases` | 算法对比和样本明细。算法对比说明取样范围，缺失指标不补零；token 保留率为输出 ÷ 输入，缩减率为 1 − 保留率。 |
| `cm_context_compression_metrics` | 实验产生的指标记录，按记录展示层级、算法、split、聚合方式、单位、样本数和置信区间；不把不同口径再次平均。 |

三表以 `bench_run_id` 关联；样本级指标可用 `case_id` 关联样本。不依赖 `cm_bench_runs`，也不把原始上下文、实验配置 JSON 或工具输出返回浏览器。实验写入方需另行提供结果；三表都存在但没有实验记录时，页面显示空态。

API 入口为 `GET /api/bench/compression/runs`、`GET /api/bench/compression/runs/:benchRunId` 和其 `/cases`、`/metrics` 子接口。分页查询由 `limit`、`offset` 和响应中的 `hasMore` 区分下一页与空结果。详情中 `casesHasMore`、`metricsHasMore` 标记还有未返回的记录。列表支持以 `from`、`to` 筛选时间，尚未启动的实验按创建时间筛选。缺少实验表时 API 返回 `503`，不同于没有数据。

## 数据口径

- 事件和实例聚合由 `/api/runs/:flowId/compression`、`/api/compression/overview` 读取。
- `flow_runs` 是实例覆盖率的分母；没有 compression observation 的运行显示为「未观测」，不等同于压缩率为 0。
- `fallback`、`error`、`skipped` 和「已进入 prompt」等状态来自上报事件；前端不会从普通运行日志猜测压缩结果。
- 读 API 不可用时，页面显示能力不可用原因，不展示伪造的指标。

## 入口变更

工作流「运行概览」只保留运行列表、节点分析和异常流程。工作流级压缩统计不再作为运行概览内部子页签，而是通过侧栏独立入口访问；这样可以明确区分运行列表和压缩实验数据。

## 存储与上线核对

- ClawMind 通过 Run Evidence API 上报结构化压缩事件，不直接连接 ClawWeb 数据库。ClawWeb 保留 `workflow_run_evidence_events`，同时将白名单指标投影到 `workflow_compression_observations`。实验三表不参与此链路。
- 实例和工作流观测按可信的运行记录限定访问范围，并可从未投影的历史 evidence 读取结构化事件。页面不将无证据的实例当成压缩效果为 0。
- 执行 DDL 与部署代码是两步：先核对 ClawWeb 数据源中的四张专表，再在预发用一笔实验数据校验列表、详情、指标，另触发一次工作流压缩校验实例和工作流大盘。无需创建或迁移 `cm_bench_runs`。
