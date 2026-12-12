# 预发 RSI：从 OCB gitlink 到第一条可核对的 Run

本手册用于**单个可丢弃测试 Bot** 的 `persona-heading-smoke@1` 和可选的会议 Skill + IFEval 验收（§6），不是生产切流或已经成功的部署记录。新路径无需部署 `evolution serve`。测试主体、租户、实际镜像地址、密钥和运行证据只留在私有部署环境。

## 1. 准备发布单元

先在 Avernet 功能分支完成本地合同和可行的镜像验证；由负责人手动 PR 合入 `dev` 后，再在 OCB 更新 gitlink 并跑平台任务。完整的 [OCB 流水线步骤、参数表与脚本](../../../apps/evolution/deploy/arca/README.md) 是构建发布入口。只新增沙箱基座构建、插件发布两条流水线。前者只推 `base` 镜像，后者分别发布两个 persona 插件；都不创建应用。Gateway、Backend、Frontend 走原应用发布。

## 2. 部署目录，不开放 Run

在独立预发实例/流量范围内先应用三份增量 DDL：[插件版本](../../../apps/backend/sql/2026_12_03_evolution_plugin_release.sql)、[Binding](../../../apps/backend/sql/2026_12_03_evolution_binding.sql)、[Run/当前 Job](../../../apps/backend/sql/2026_12_04_evolution_run.sql)。已有 Genome 表另须在**滚动发布新 Backend 前**检查并执行一次[晋升授权列迁移](../../../apps/backend/src/agentclaw/community/core/bot_genome/sql/2026_11_26_manual_promotion.sql)：普通晋升也使用同一 ORM，即使 RSI 关闭也需要此列。新建库已包含该列，不重复执行；旧行保持 NULL，无需回填。等所有处理晋升/结算的副本更新后再开放审批。各 Backend 副本用同一个数据库和 `user_config.evolution_control` 配置，正常发布 Gateway、Backend、Frontend（启用 `RSI_ENABLED`）。`catalog_source` 默认 `disabled`，是**部署级开关**，不是单 Bot 路由；启用 `backend` 后也只对放行的 Bot 执行，不会回退旧系统。不要直接切换承载旧业务的共享部署。

| 配置 | 值/来处 |
| --- | --- |
| `catalog_source`, `builtin_data_tenant` | `backend`；后者填 **Bot 所在产品租户**，不是 ARCA 租户 |
| `publisher_token_sha256`, `publisher_tenant`, `publisher_namespace`, `publisher_image_prefix` | 策略 CI 专用随机 token 的小写 SHA-256、产品租户、`examples`、最终执行仓的命名空间（含注册域，无结尾 `/`） |
| `evaluator_publisher_token_sha256`, `evaluator_publisher_tenant`, `evaluator_publisher_namespace`, `evaluator_publisher_image_prefix` | 同上但使用独立评测 CI token 与对应镜像范围；两种凭据不可互用 |
| 全部 `smoke_*` | 本步全部留空。只登记、选配，不领单；待第 4 步通过后一次配齐 |

发布器内部 API 只允许受信部署网访问，不通过公共 Gateway。原始随机 token 至少 32 字符，以 secret 注入；只在 Backend 配置放 hash。

## 3. 同一条插件发布线分两次发布策略和评测

按[插件发布后置任务](../../../apps/evolution/deploy/arca/README.md)分别构建、核验目标仓 digest、生成 descriptor 并登记。直推目标仓无需再同步。用两个 Bot 目录分别查到策略和评测的新版本；同版本不同内容为 409。登记不是授权，放行仍按下一节处理。

## 4. 先探测真实 ARCA，再给测试 Bot 放行

控制台的登录权限和页面 URL **不是**执行面 OpenAPI 身份或地址。部署负责人用平台分配的租户 ID、API origin、服务身份/key、已发布模板 ID 和锁定版本；确认同步/查询权限以及该身份的 create、info、terminal exec、destroy 权限和配额。确认目标镜像可用 digest 启动且 info 可回读精确 digest（只回显 tag 就停）。模板需限制 CPU、内存、并发和 TTL；拒绝插件出网，禁止注入凭据/工作负载身份/出站 header、宿主或 NAS 挂载；仅允许所需临时写区，运行时无凭据进入插件进程。创建时省略或传空 `egress_rules` 是继承模板，不表示禁网；需在固定模板版本配置并验证默认拒绝出网。用平台侧检查实际隔离，不以代码中的检查代替。预发**不**回退到 Kube。

先用重构后的现有 Backend 镜像与同一服务身份，在一次性命令中执行 `python -m avernet_evolution.plugins.persona_probe arca`（使用该镜像的 Backend Python）。这不是常驻部署。注入：

- `ARCA_BASE_URL`（HTTPS origin，不带控制台路径）、`ARCA_TENANT_ID`、`ARCA_API_KEY`、`RSI_TEMPLATE_ID`、`RSI_TEMPLATE_VERSION`（正整数）。如需企业 CA，另挂载只读 CA 文件并设置 `RSI_CA_BUNDLE`，不关闭 TLS 校验。
- `STRATEGY_IMAGE`、`EVALUATOR_IMAGE`：上一步两个**目标 digest 引用**。本任务不需要 Backend token，也不读取真实 Bot。

依次看到 `parent`、`strategy`、`candidate` 三个 sandbox id、`cleanup=destroyed fixture=passed` 和退出码 0；宿主核对 info 回显的租户、实例 ID 和 `metadata.rsi_run/rsi_stage/rsi_assignment` 后才允许执行或删除；归属无法证明则停，交平台对账并核实 TTL 回收。平台侧核实 3 个实例均已销毁、使用约定资源与模板。这里验证的是合成数据，第三段输入是固定预期候选；真实 Run 的第三段必须从 Genome 候选修订读取。

通过后，把 Backend 以下配置一次发到所有副本：`smoke_env: pre`、`smoke_entity`（稳定实体，不是发起人工号）、`smoke_bot`、`smoke_strategy_image`、`smoke_evaluator_image`（同一对 digest）。Backend 的数据环境必须为 `pre`，服务身份需能访问 ARCA。将上述平台环境变量注入现有 Backend 后重启；无需独立应用、worker token 或内部领单 API。每个 Backend 进程最多调度一个进行中的阶段，多进程通过共享 SQL 条件更新认领；平台按所有进程的总并发预留配额。策略/评测只在远端运行；Backend 仅做授权、有界 I/O、状态和候选写入。

## 5. Owner 用同一浏览器验收

1. 用原有预发创建流程和 AgentPass（如模板要求）创建可丢弃测试 Bot。用非敏感的 `SOUL.md`：例如 `## Notes` 加一行正文，无 `# ` 一级标题；目标文件已存在且允许更新。在已有 Genome 流程初始化基线，记录 `GET /openapi/v1/bots/{bot_id}/genome/refs` 的 active。不改已有 Bot 的基线来制造成功。
2. 保持同源登录。RSI 面板读取策略/评测，分别选 `examples/add-persona-heading@1.0.0` 和 `examples/persona-heading@1.0.0`，新增手动 Binding 并保存。也可用原接口（前缀 `/openapi/v1/bots/{bot_id}/evolution`）：GET `/bindings`，PUT 带原样 `If-Match` 的**完整列表**，保留其他已有配置；面板的 JSON 编辑区只填内层数组。

   ```json
   {"bindings":[{"id":"smoke","strategy":"examples/add-persona-heading@1.0.0","evaluator":"examples/persona-heading@1.0.0","verification_profile":"persona-heading-smoke@1","allowed_genes":["persona/SOUL.md"],"budget":{"max_usd":0,"max_wall_clock_s":600}}]}
   ```

3. Owner 点击运行，或通过同源客户端 `POST /runs`，请求体 `{"binding_id":"smoke"}`（在 UI 生成 Binding 时用其实际 ID），新提交带唯一 `Idempotency-Key`。`user_id` 是当前登录者，`entity_id` 是稳定实体。`202` 的 `data.run` 是 Run ID；响应丢失只用原 key 和原请求体重试。没有第二套登录；不把 Cookie 传给执行面。显式 MEMBER 可配，显式 ADMIN 才可运行，后台在读数据与写候选前复核权限。
4. 查 `GET /runs/{run_id}`、`/runs/{run_id}/evidence`、`/runs/{run_id}/candidates`。预期：父分 `0` → 有证据的 SOUL.md 补标题候选 → 同 case/seed 候选分 `1`，终态 `completed/improved`。在面板对照候选与冻结父版本的 Genome Diff（`GET /openapi/v1/bots/{bot_id}/genome/revisions/{candidate_revision}/diff?against={parent_revision}`），确认只有预期标题改动；active 前后相同。已有一级标题的输入应 `completed/no_candidate`，不是评测失败。另做取消或超时演练，迟到的 finish 无法采纳，核对 ARCA 最终销毁。保存两仓 SHA、三个阶段及实拉 digest、run/候选/父 ID、得分和 active、平台清理结果、Backend 与沙箱的 CPU/内存对照；不要保存凭据或 Bot 正文。

**人工交付验收**：在两次独立的测试 Run 分别验证拒绝和批准。对已完成的 Run 调用 `POST /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/review`，提交 `decision`（`reject` 或 `approve`）、`reason`、`revision` 和 `expected_parent`。真实 Owner 才能操作，协作 Bot 遵守原编辑锁。拒绝不创建晋升；批准要求评测涨分，且 Genome 复查候选来源、父版本与现场漂移。重复同一决定不重复启动 Apply。请求结果不确定，先读 Run 的 `review`；有 `authorization_id` 时，用它读取 `GET /openapi/v1/bots/{bot_id}/genome/promotions/{id}`。授权存在但查不到晋升不等于已启动；处理前置拒绝后只按原决定重试。`pending/applying` 不是已生效。`applied` 核对 active=候选、previous=父版及现场无漂移；`applied_partial` 须核对 partial 标签和未交付项；`apply_failed` 不移动 refs。

## 6. 在同一个测试 Bot 验证会议 Skill + IFEval（可选，需模型授权）

这条 Binding 与 §5 的零模型费用冒烟**并存**。不需要新建应用、另开 Gateway API 或为每个插件另起一种流水线。它验证「实际模型能产生局部候选，独立评测能对两个冻结版本打分」，不等同于在 OpenClaw 加载 Skill 或证明会议纪要质量提升。

### CI：同一 gitlink，两个新制品

按同一[参数表](../../../apps/evolution/deploy/arca/README.md)发布 `meeting-strategy`、`meeting-evaluator`；后者需要固定 revision 的 IFEval 题库。两者使用包含模型请求/恢复协议的 `base`，现有 Backend 需启用模型代理。使用 meeting fixture 验证实际镜像后，分别登记 `examples/meeting-llm@1.0.0` 和 `examples/meeting-ifeval@1.0.0`。不可覆盖已登记版本。

### 放行：哪些配置放在哪一侧

| 位置 | 配置与检查 |
| --- | --- |
| Backend（所有副本） | 保留 §4 的单 Bot 和 persona digest，**额外**配置 `meeting_strategy_image`、`meeting_evaluator_image`（分别是两个新插件的 ARCA **目标 digest 引用**）、`meeting_model`（固定模型 ID）。服务身份和密钥通过下行的环境变量注入，不放在可展示的业务配置。三项留空则仅 persona 可跑。 |
| Backend 进程环境 | 除 §4 平台配置，注入 `RSI_MODEL_ORIGIN`（独立 HTTPS origin，不含路径）、`RSI_MODEL_TOKEN`（测试 Bot/用途专用的服务凭据）、`RSI_MODEL_ID`（与 Backend 相同）、`RSI_MODEL_CALL_MAX_USD`（部署方核定的每次调用费用上限）。缺配置不降级到假回答。模型端需支持 `POST /v1/chat/completions`、固定模型名回显、评测 `seed`、`temperature=0`、`max_tokens`、非流式单条文本响应；长度截断、工具调用、拒答或超时不算评分。 |
| 模型服务/平台负责人 | 授予宿主而非插件访问模型的权限，核准测试 Skill 可发送到该服务，设置测试专用配额、单次费用上界（包括输入及最多 512 个输出 token）和日志留存策略。`RSI_MODEL_CALL_MAX_USD` 是准入使用的保守上界，不是账单或对模型服务限额的替代。不能确认费用边界或数据授权就先只跑 persona。 |

模型请求经受信宿主发送；一次 assignment 最多推理一次，宿主只把对应答复送回同一沙箱的第二次进程调用，不把模型密钥、ARCA key 或 Cookie 传给插件。模型服务不是从真实 Bot 会话自动继承的，也不需要浏览器再登录。ARCA 模板本身仍须禁出网。

### 同源页面验收

1. 在**可丢弃** Bot 中按现有本地 Skill 流程准备 [meeting-actions-local 样例](../../../apps/backend/docs/flows/examples/rsi-acceptance/meeting-actions-local/SKILL.md)，确保 active Genome 中已有 `origin=local` 的对应技能，`SKILL.md` 允许修改、初始无 `## 会议交接示例`。以实际 active 为准，不把目录条目或未激活的草稿当作基线。仅用合成内容，不使用真实会议记录。
2. RSI 面板选新策略和新评测，填模型费用上限，新增手动绑定并保存（完整列表保留原 persona Binding）。例如若模型端保证每次不超过 **0.02 USD**，完整 run 的预算至少 **0.34 USD**；这是示例而非报价。支持的单条 Binding 如下（非覆盖整个列表）：

   ```json
   {"id":"meeting-if","strategy":"examples/meeting-llm@1.0.0","evaluator":"examples/meeting-ifeval@1.0.0","verification_profile":"eval-only/meeting-ifeval-mini@1","allowed_genes":["skills/meeting-actions-local/SKILL.md"],"budget":{"max_usd":0.34,"max_rollouts":16,"max_wall_clock_s":1800}}
   ```

3. 记录 active ID，选择这个 Binding 发起运行，沿用 §5 的 Gateway 请求及幂等规则。宿主顺序处理：**8 次父版评测 → 1 次策略 → 8 次候选评测**；每次是独立 ARCA 实例，完整 run 共 17 次，须给足连续调度时间和配额。仅向策略提供授权的 Skill 成员；通过 `ctx.models.complete` 生成虚构交接示例并提交 `skill.update`。父版已带示例标题则在策略阶段 `no_candidate`，不继续评候选。
4. 在 Run 查看两个均分和逐题 evidence：同一组 8 个 case ID、同一 seed、父/候选分别使用对应修订；每题严格按无英文逗号或首尾英文双引号判 0/1，汇总为通过数/8。**不要求候选涨分**：`completed/not_improved` 是可核对的有效结果；接口错误、截断或缺失题目不是 0 分，不应接受为完成。核对候选 diff 只有该 `SKILL.md` 追加示例、active 未动，并在 ARCA 核实实例回收。不归档模型响应或正文。

这个 profile 只将冻结的 `SKILL.md` 投影为模型系统消息，不启动完整 OpenClaw、不执行 Skill 工具，不复刻旧 persona Simulator 的额外安全评测。要判断负责人/截止时间提取、工具行为或会议质量，需另行发布会议专用数据与评测，而不是用 IFEval 涨分代替。

## 停止条件与恢复

- `401/403` 分别核对当前会话/服务 secret 和对应角色/命名空间；AgentPass 不代替当前 Bot 权限。`409 no_genome_baseline` 先查 active；`412` 重读 ETag，不盲写；`422 binding_check_failed` 查 profile、目标文件、策略契约和两项 digest。`503` 查放行配置及实际环境/租户/Bot，只有完成且有候选的 Run 才能人工审批。
- `execution_unconfirmed`、创建或销毁超时、digest/模板不匹配：停止提交，按 `rsi_run`、`rsi_stage`、创建前日志中的唯一 `rsi_assignment` 元数据和实例 ID 对账。终端最长 60 秒、实例 TTL 最多 3 分钟；取消会封住回报，**不是同步杀掉正在执行的终端**。不能确认销毁就不能验收成功；不能安全识别实例时由平台负责人核实归属再处理，不重派或误删。
- 数据库/宿主重启不会重放不确定的 attempt。若在登记 Genome 候选与 SQL 完结之间崩溃，按 Run 的 provenance 核对是否留下孤立 candidate；不得改 active 或换 key 碰运气。恢复默认 `disabled` 前先停新提交、排空/取消并核对实例、备份状态；不自动迁移历史记录。首跑通过不等于 meeting Skill、模型推理、人工晋升或 AI Coding 已验收。
