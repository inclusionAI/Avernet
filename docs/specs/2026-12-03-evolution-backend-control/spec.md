# RSI 控制面回归 Backend：交付与验收边界

**状态：迁移开发中，未切流。** 源码回归锚点 `8ebb1ab6ef4f76ca5f2b84c0695b7f1f8f42dc2f`；部署仓的提交和当时的 gitlink 单独固定，两者不必相等。默认 legacy 拓扑见 [ADR 0021](../../adr/0021-evolution-control-plane-in-apps-evolution.md)，目标见 [ADR 0029 提案](../../adr/0029-backend-control-isolated-evolution-execution.md)。

分步交付顺序与预发首跑验收见[实施计划](plan.md)。

| 谁持有 | 目标目录（相对所属仓库） | 做什么，不做什么 |
| --- | --- | --- |
| Gateway | `apps/gateway/configs/schemas/` | 发布 Bot OpenAPI；沿用身份、Bot 权限。CI 发布器不通过 Gateway；此通道没有 Worker 领单接口。 |
| Backend | `apps/backend/src/agentclaw/community/core/evolution_*`、对应的 `adapters` / `di` | 唯一的发布目录、Binding、Run、Job 与 Verdict 状态；通过 ARCA API 创建和销毁沙箱，不加载作者 Python。 |
| 执行面 | `apps/evolution/` | 独立构建沙箱运行时和插件，在临时 ARCA 实例内执行；按登记的镜像 digest 执行；不再对用户提供第二套控制 API。共用的 SDK/线协议单向依赖，不复制整份业务代码。 |
| 协作仓 | `plugins/strategies/<name>/`、`plugins/evaluators/<name>/`（建议） | 每个插件独立的源码、清单、锁文件、测试与 Dockerfile；基础镜像构建不依赖作者代码。 |

## 先在源码跑通，再从合入的版本发预发

1. **热登记和配置**：[策略与评测 SPI](../../../apps/evolution/docs/strategy-api-reference.zh-CN.md) 各有自己的发布描述、镜像和发布身份。[Backend 目录](../../../apps/backend/src/agentclaw/community/core/evolution_catalog/README.md)只登记不可变元数据，[Binding](../../../apps/backend/src/agentclaw/community/core/evolution_bindings/README.md) 用 ETag 固定版本和两个 digest。目录可见不是对任意 Bot 的执行授权。
2. **已接通的运行路径**：`catalog_source: backend` 不 relay 到旧应用。额外配置单个预发测试 Bot、Backend 使用的 ARCA 凭据和已验证镜像对，才允许 `persona-heading-smoke@1`。同一测试 Bot 可额外放行一对独立的会议策略/IFEval digest 和固定模型，使用 `eval-only/meeting-ifeval-mini@1`：8 题评父版、模型生成单文件候选、同 8 题评候选。它是冻结 Skill 的模型投影，不是完整 Bot 会话。Backend [Run 领域](../../../apps/backend/src/agentclaw/community/core/evolution_runs/README.md)用共享 SQL 的唯一键和条件更新冻结快照，保证同一阶段只采纳一次。顺序是父评测 → 策略交候选 → 候选评测。评测共享 case/seed，不共享文件或执行身份。只留候选，不能 Apply。
3. **执行与证据**：Backend 内的 [ARCA 客户端](../../../apps/evolution/src/avernet_evolution/plugins/arca_agent.py)在共享 SQL 领单后，用 Backend 服务身份创建指定镜像的 ARCA 实例、通过 terminal 传有界输入、读取单个结果、确认销毁后回报。插件没有平台凭据、浏览器 Cookie、Worker fence 或网络回调。重启/超时/返回不确定不重新派发；外部候选写入和 SQL 不是分布式事务，不确定时按 Run 对账。
4. **发布与放行**：见[预发手册](preflight.md)。合入 Avernet `dev` 并更新 OCB gitlink 后，分别发布基础设施、策略和评测。真实测试先用两个目标 digest 做无 Bot 数据的 ARCA 探测，再给指定 Bot 放行；检查权限、证据、资源与 active。
5. **不能删旧服务的边界**：`legacy` 是默认，仅它仍支持原全量能力。新部署不双写/迁移历史，未批准的 Run 和审核/晋升关闭，不回退旧服务。要全面替代旧部署还需迁移历史 Run/Binding/Ledger、模型与 Skill 能力、评测与审核交付语义，核实等价性并演练排空与恢复。新通道不需要启动旧服务，不等于旧服务可以全局下线。

## 预发镜像身份与沙箱边界

ARCA 支持基础安全模板与自定义镜像分别选择。安全模板由部署侧管理，插件登记固定预发目标仓的不可变镜像；策略和评测各自发版，不需要逐版本创建模板。CI 的源镜像仅用于追溯，异步同步提交成功不是可运行状态；不能核实目标 digest 时不登记。Backend 调度器用受信模板和冻结的目标镜像创建临时沙箱，不能按用户传来的镜像或模板启动，也不能回退到本机 Kube。实际租户授权、能否按 digest 创建并回读精确 digest、出网隔离和清理均须预发验收；平台文档不是运行证据。

## 验证入口

- [控制面 HTTP → SQL → 实际插件 → Genome 候选与证据](../../../apps/backend/tests/community/contracts/test_evolution_offline_run.py)：测试数据库与合成 Bot，覆盖幂等、双领取、取消、过期和交接冻结。不是部署测试。
- [ARCA 适配器契约](../../../apps/evolution/tests/contracts/test_arca_host.py)：模拟平台 HTTP 检查 digest、身份、超时、回报及清理。真实镜像同步、模板和网络隔离仍待预发验证。

- [预发首跑双插件本地契约](../../../apps/evolution/tests/contracts/test_persona_heading_smoke.py)：从真实提交的候选 patch 得到评测输入，验证补标题前后分数、重复执行不交候选、无范围或未授权时拒绝。不代替 Backend Run/Job、容器和平台验收。

- [两版策略、无控制面工厂、排队重启与执行](../../../apps/evolution/tests/test_experience_hardening.py)；[同策略多个作业、错误身份和重试隔离](../../../apps/evolution/tests/contracts/test_dispatch_claim.py)。均是本地契约，不是远端沙箱压测。
- [镜像插件入口](../../../apps/evolution/tests/contracts/test_image_strategy.py)、[组合评测与失败判定](../../../apps/evolution/tests/unit/plugins/test_composed_verifier.py)、[Gateway 策略契约](../../../apps/gateway/tests/contracts/test_evolution_strategy_surface.py)。

- [策略发布 → Backend 目录验收](../../../apps/backend/tests/community/contracts/test_evolution_release_catalog.py)：真实应用和测试数据库，无旧上游，覆盖重复发布、冲突、租户/环境隔离和不可信请求。

- [双插件 → Binding 草稿验收](../../../apps/backend/tests/community/contracts/test_evolution_binding_drafts.py)：发布到选择、版本固定、并发 CAS 和持久化；[评测镜像进程验收](../../../apps/evolution/tests/contracts/test_evaluation_image.py)：固定方法、用例和修订，不赋予 Verdict 权限。
