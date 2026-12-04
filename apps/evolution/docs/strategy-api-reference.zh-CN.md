# RSI 策略开发接口参考：注册、运行与验收（SDK 1 / OpenAPI v1）

**两种交付方式，共用一份执行 SPI。** 策略都实现 `async run(ctx) -> RunSummary`；Bot 选择不可变的 `策略 ID@版本`，不是选择镜像标签。发布代码、授权 Bot 使用、运行、把候选写回 Bot 是四个操作。本文描述仓内契约，不代表部署已经切流。

## 0. 独立镜像策略：作者、CI 和平台各做什么

1. **作者**：复制[最小插件目录](../examples/image-strategies/hello/)，也可以放到协作仓。`strategy.json` 声明 `sdk: 1`、`id: owner/name`、`version: 1.0.0`、`entrypoint: hello_strategy:Strategy`。类可无参构造；从 `avernet_evolution.strategy_sdk` 导入 `StrategyContext`、`RunSummary`，不导入 Backend。代码、依赖或清单有变化就升版；`dev/`、`sim-dev/` 留给 §1 的快照。
   要调用模型，见[会议策略实现](../examples/image-strategies/meeting-llm/meeting_strategy.py)及同目录清单：声明 `models@1` 和 `candidates@1`，通过 `ctx.models.complete(messages=..., max_tokens=512)` 获取文本，只提交 `skill.update`。对应的[IFEval 评测](../examples/image-evaluators/meeting-ifeval/meeting_ifeval.py)通过 `evaluation_sdk.complete_text` 读取固定模型的单次回复。两个 SPI 在这个预发 profile 中都是请求/恢复两次进入，模型调用前不可做非幂等写入或生成随机提示；不在插件内读 key、连模型端点或重试。独立制品构建和准入配置见[预发手册 §6](../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md)。

   如要看**真正提交候选**而不是仅返回摘要的例子，见[补标题策略](../examples/image-strategies/persona-heading/)和[独立标题评测](../examples/image-evaluators/persona-heading/)。策略只需 `candidates@1`，只更新冻结范围内已有的 `persona/SOUL.md`。
2. **作者声明能力，平台负责授权**：`needs` 默认 `{}`；镜像清单 v1 接受 `experience.sessions@1`、`experience.feedback@1`、`models@1`、`candidates@1`，参数均为 `{}`。可选的 `params_schema` 和 `mutation_capability` 与下文含义一致；未支持上传 agent definition 部件。策略不得从请求指定导入路径，也不要在 Run 启动时安装第三方依赖。
3. **CI 打镜像**：从包含本版 SDK 和入口的受信 Worker 基础镜像（按 digest 固定，无预设 `EVOLUTION_WORKER_STRATEGIES`）构建。平台在 Avernet 仓根运行 `docker build -f apps/evolution/Dockerfile --target worker-base -t "$BASE_TAG" .`，推送并记录基础镜像 digest；不要省略 `--target`，默认目标仍启动旧控制服务。插件示例 [Dockerfile](../examples/image-strategies/hello/Dockerfile) 将代码和清单一起复制进镜像；有依赖的插件在构建时按锁文件安装。每个策略产出自己的镜像，不重新打包 Backend 或其他插件。普通 Dockerfile 用于通用容器宿主；预发 ARCA 改用示例的 `Dockerfile.arca`，保留平台终端服务入口，具体 build-arg 与镜像内测试见[预发手册](../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md)。
4. **CI 输出描述文件**：在安装对应版本 `avernet-evolution` 的 CI 环境，使用**推送后镜像仓库返回的 manifest digest**（不是 tag 或本地 image ID）和源码完整 Git SHA。若预发平台另有目标镜像仓，应在推送后等待异步同步完成，核实最终目标产物，以目标镜像的地址和 digest 生成两类描述文件；不可用源仓 digest 拼接目标地址。以下从插件目录运行：

   ```sh
   docker build --build-arg WORKER_BASE="$WORKER_BASE_AT_DIGEST" -t "$IMAGE_TAG" .
   docker push "$IMAGE_TAG"
   # IMAGE_AT_DIGEST 是最终执行仓已核实的不可变引用，格式为 registry/repo@sha256:…
   python -m avernet_evolution.strategy_release strategy.json \
     --image "$IMAGE_AT_DIGEST" --commit "$GIT_SHA" > strategy-release.json
   ```

   `strategy-release.json` 含 `kind`、`sdk`、`entrypoint`、`source_commit`、`registration`；其中 `registration.runtime` 固定为 `job_worker` 和镜像 digest。命令校验元数据，不导入作者代码、不访问镜像仓库、不调用注册 API。CI 应归档该文件并单独在构建出的镜像里做加载/运行测试。
5. **CI 登记到 Backend**：将这一步放在**受保护的发布任务**，不要在有发布凭据的进程里执行作者代码或可被作者改写的脚本。CI 使用不可变构建产物，在可信工作目录用平台固定版本工具校验；源码 SHA 取自实际插件 checkout。登记使用内部 HTTPS，不走 Bot Gateway，不把凭据写入归档或构建日志。

   ```sh
   curl --silent --show-error --fail-with-body \
     --header "Authorization: Bearer $PUBLISHER_TOKEN" \
     --header 'Content-Type: application/json' \
     --data-binary @strategy-release.json \
     "${BACKEND_INTERNAL_ORIGIN}/api/internal/evolution-publisher/v1/strategies"
   ```

   `201` 表示新版本已入库；超时可用**原文件**重试，完全相同返回 `200`。`409` 表示同 ref 已固定其他内容，不要覆盖或强制重试，要改版本重建。`404` 查发布器配置，`401` 查凭据，`403` 查命名空间与镜像路径，`413/415/422` 查大小（32 KiB）、媒体类型及描述格式。启用 `catalog_source: backend` 的预演环境中，再用有权限的 **Bot 身份**通过 §3 的 GET 查 `id@version`。登记和读通不等于可执行：当前此目录的版本均为 `enabled=false, conformance=pending`。不要将此请求发给 §1 的快照接口。
6. **执行与验收**：沙箱入口从镜像内 `EVOLUTION_STRATEGY_MANIFEST` 读取唯一 ref，通过现有作业协议认领一次，匹配后才加载作者类，执行并回报结果。该变量不是用户提交 Run 时的参数，不能同时配置旧策略表。隔离服务端按本次作业 ID、策略 ref、worker 身份和有效期验证凭据；镜像自报的 ref 不是权限。源码已覆盖重试隔离，预发仍需用真实镜像验收。完成注册与派发接线后，Bot 侧使用 §3 所列流程，不传镜像地址。

### 独立评测镜像：怎么写、怎么登记、怎么选

- 复制[最小评测插件](../examples/image-evaluators/persona-heading/)。在 `evaluator.json` 固定 `sdk`、`id`、`version`、`gene` 和无参工厂 `entrypoint`。工厂返回 [`VerificationMethod`](../src/avernet_evolution/evaluation_sdk.py)：`name` 等于清单的 `id@version`，提供固定 `cases`；`execute(bot, revision_id, case, seed)` 只观测本次输入，`grade(case, rollout)` 输出 `[0, 1]` 评分。示例只检查文件标题，是接入冒烟，不代替行为质量判断。
- 在**评测专属**发布任务中使用同一个按 digest 固定的 Worker 基础镜像，每个评测单独构建（第三方依赖在镜像构建时从锁文件安装）。用上面的 build/push 步骤，换成评测目录与评测镜像仓。在有发布凭据之前完成镜像内测试；受保护步骤运行：

  ```sh
  python -m avernet_evolution.evaluation_release evaluator.json \
    --image "$EVALUATOR_IMAGE_AT_DIGEST" --commit "$GIT_SHA" > evaluator-release.json
  curl --silent --show-error --fail-with-body \
    -H "Authorization: Bearer $EVALUATOR_PUBLISHER_TOKEN" -H 'Content-Type: application/json' \
    --data-binary @evaluator-release.json "${BACKEND_INTERNAL_ORIGIN}/api/internal/evolution-publisher/v1/evaluators"
  ```

  登记、重试和版本冲突语义与策略相同；策略发布凭据不能登记评测。镜像版本只由 CI 登记，Bot 不直接写镜像地址。
- **先登记并保存草稿，再按部署授权运行。** 用 Bot 身份分别从 `/strategies` 和 `/evaluators` 查到版本，GET `/bindings` 后用原样的 ETag 作 `If-Match`，PUT 完整列表，例如：

  ```json
  {"bindings":[{"id":"hello-smoke","strategy":"examples/hello@1.0.0","evaluator":"examples/persona-heading@1.0.0","allowed_genes":["persona"],"verification_profile":"behavior-quality@1","budget":{"max_usd":1,"max_wall_clock_s":60}}]}
  ```

  这里的路径都在 §3 的 Bot 前缀下。成功返回 `state=draft`；选择评测不取代平台 verification profile。草稿还不证明 profile 或参数可执行。新模式可按[预发手册](../../../docs/specs/2026-12-03-evolution-backend-control/preflight.md)在获准的测试 Bot 上用两份固定镜像启动标题样例；未放行返回 503，不能拿草稿去旧服务执行。
- **执行面如何消费评测**：平台用冻结的清单、镜像 digest、已审核的用例和沙箱适配器构造 [`image_method`](../src/avernet_evolution/plugins/verifiers/image.py)，交给现有配对验证器；控制面和配对验证器不导入作者的工厂。每次只给一个 Bot、revision、case 和 seed，父版本和候选版本各用新的 `assignment_id`。协作者实现 `execute` / `grade` 即可，标准镜像入口负责回显本次 assignment。
- **谁能决定结果**：受信调用方只从成功退出的进程接收至多 4 KiB 的单个 JSON，逐项核对 assignment，只接受 `[0,1]` 数字分数，不接受 Verdict。串单、超时、额外字段或非零退出都不能生成有效分数；组合验证器把这次评测记为 `inconclusive`。校验回包只能证明它对应本次调用，不能证明作者的评分公允，方法和用例仍须审核。
- **预发执行契约**：宿主通过 ARCA terminal 启动 `offline_step`；沙箱只收到本阶段快照和输入，返回 patch 或评分，不持有回调凭据。先父评测，再策略，再候选评测。通用回调型 Worker 与此离线入口不能互换；真实模板、digest 和清理需平台探测。

## 1. 开发快照注册：策略作者 → 本地 Evolution（既有通道）

`POST /openapi/v1/evolution/strategies` 直接发往启用了注册的本机 Evolution；不带 `bot_id`。使用 `Content-Type: application/json` 和专用 `Authorization: Bearer <registration-token>`，不是 Bot 登录凭据，也不是 Worker token。

最小的只读 Hello 请求体（完整 JSON）：

```json
{
  "manifest": {"sdk": 1, "id": "dev/hello"},
  "source": "from avernet_evolution.core.evolution_strategy.models import RunSummary\n\nclass Strategy:\n    async def run(self, ctx):\n        return RunSummary(summary='hello from a registered strategy')\n"
}
```

要选通用镜像里已安装的类，仍发到**同一个 URL**，用 `entrypoint` 代替 `source`。例如仅允许更新 Persona 的策略：

```json
{
  "manifest": {
    "sdk": 1, "id": "dev/persona-edit",
    "needs": {"experience.sessions@1": {}, "models@1": {}},
    "mutation_capability": [{"gene": "persona", "include": "all", "operations": ["update"]}]
  },
  "entrypoint": "avernet_evolution.core.evolution_strategy.strategies:BehaviorRefinement"
}
```

| 字段 | 契约 |
| --- | --- |
| `manifest.sdk`、`manifest.id` | 必填。SDK 是整数 `1`；新 ID 用 `dev/<name>`，name 匹配 `[a-z0-9][a-z0-9._-]{0,62}`。已有 `sim-dev/` 兼容。 |
| `needs` | 清单内可选，默认 `{}`；当前注册器仅接受 `experience.sessions@1`、`models@1`、`candidates@1`，各自的值必须为 `{}`。声明不能代替运行授权。 |
| `params_schema`、`mutation_capability` | 清单内可选。前者是根 `type: object` 的 JSON Schema，不允许 `$ref`、`$dynamicRef`、`$recursiveRef`；后者声明能改哪些基因、对象及操作，Binding 须与之匹配。 |
| `source` / `entrypoint` | 必须二选一。前者是单文件 Python 文本，不是路径；后者是 Worker 可导入的 `module:Class`。不能指定镜像、版本、依赖安装命令或下载 URL；不接受额外清单字段。 |

成功为 **HTTP 200**，读取 `data.strategy_ref`，形如 `dev/hello@0.0.0-dev.h<64位小写十六进制>`。版本取决于规范化的清单、源码（预装入口转换为源码适配器）和平台固定的镜像 digest。相同输入重试返回相同 ref；内容变更得到新 ref，**不改旧 Binding 或历史 Run**。服务只做静态校验；类能否导入、依赖是否齐全，要实际跑 Run 才知道。

不想自己组 JSON，可直接注册仓库中的只读 HelloWorld：[策略源码](../examples/strategies/hello-world/strategy.py)和[清单](../examples/strategies/hello-world/strategy.json)。从 Avernet 仓库根目录，在装有本版本 SDK 的环境运行：

```bash
python -m avernet_evolution.register_strategy --token-file "$AVERNET_STRATEGY_TOKEN_FILE" --port 18091 apps/evolution/examples/strategies/hello-world
```

CLI 只连接本机回环地址。令牌文件和端口也可由环境变量 `AVERNET_STRATEGY_TOKEN_FILE`、`AVERNET_STRATEGY_PORT` 提供，默认端口为 `18091`。

每个目录放一份 `strategy.json`（即 manifest）；源码方式同目录放 `strategy.py`，预装方式则在 `strategy.json` 另加 `entrypoint`。目录只是 CLI 约定，不要求仓内“一策略一文件夹”。传几个目录就逐个发几次 POST，非原子批量；每次成功输出一行 ref。自包含源码迭代无需重建镜像；新依赖或预装类本身变了才需更新通用镜像。

**排错：** `401` 检查专用令牌；`404` 检查版本和部署是否启用；`413` 请求超过 128 KiB；`415` 不是 JSON 内容类型；`422`（`error.code=invalid_strategy_bundle`）检查字段、能力、源码和发布数量。内置发布库最多保存 512 个不同快照。`GET /healthz` 只是健康检查，不能证明注册或执行成功。[HTTP 路由](../src/avernet_evolution/adapters/strategy_registration.py) · [发布校验](../src/avernet_evolution/plugins/strategy_releases.py) · [CLI](../src/avernet_evolution/register_strategy.py)

## 2. 实现：策略作者的 Python SPI

唯一必需方法：`async def run(self, ctx: StrategyContext) -> RunSummary`。源码模式要求恰好一个名为 `Strategy` 的顶层类，自己实现异步 `run` 或继承实现；Worker 能无参构造它。返回 `RunSummary(summary="非空说明", metrics={...})`，`metrics` 可省略，键为非空名称、值为数值。只读策略不需要提交候选。

| `ctx` 成员 | 用途 |
| --- | --- |
| `run_id`, `attempt`, `params`, `granted`, `mutation_scope` | 本次运行身份、参数、已授能力和冻结的修改范围。 |
| `parent.id/seq/spec/paths`, `parent.read(path)`, `parent.lineage(depth)` | 读父版本视图。不是当前 Bot 的可写文件系统。 |
| `workspace.materialise(revision, key=…)` | 获取工作副本；`read(path)`、`write(path, bytes)`，再 `to_patch(rationale=…, evidence=…)` 生成变更。 |
| `candidates.submit(candidate)`, `candidates.verdict(candidate_id)` | 将 patch 封成 `Candidate` 后提交并查询判定；不等于 Apply。 |
| `experience.sessions(days=…, limit=…, revision=…)`, `experience.feedback(days=…, kinds=…, limit=…)` | 查询运行获准使用的经验数据；不要假定部署提供所有数据源。 |
| `models.complete(messages=…, model=…, max_tokens=…)` | 使用平台提供的模型能力，不向作者或 Worker 分发模型凭据。 |
| `budget.remaining()/charge(usd, reason)`, `log.info/warn`, `artifacts.put(name, bytes)`, `cancelled.is_set()` | 预算、日志、产物和取消检查；日志及摘要不要写凭据或原始私密会话。 |
| `agents.start(…)`, `evaluation.add_train_cases(…)/start_train(…)`, `operations.get/cancel/wait` | 完整 SDK 的可选接口，不代表当前热注册清单允许申请 Agent 或训练能力。 |

完整参数、返回类型以 [SDK 协议](../src/avernet_evolution/core/evolution_strategy/protocols.py) 和 [数据模型](../src/avernet_evolution/core/evolution_strategy/models.py) 为准；[Worker 的上下文组装](../src/avernet_evolution/core/evolution_run/worker.py)决定实际注入的实现。

## 3. 使用：Bot 操作者如何把 Hello 跑通

本节所有相对路由的前缀是 **`/openapi/v1/bots/{bot_id}/evolution`**。通过正常的 Bot 授权入口调用（例如已登录的同源网页），不要把注册令牌带来。以下示例假定已有测试 Bot 和可用的基线、验证 profile。控制面 JSON 信封含 `code`、`message`、`data`、`request_id`；下文说的字段均在 `data` 内。

1. `GET /strategies`：在 `strategies` 里用 `id + "@" + version` 核对刚注册的完整 ref，同时可查看 `enabled`、`conformance`、能力与参数声明。不要仅按策略名字选版本。
2. `GET /bindings`：读取现有绑定，以及响应头 **ETag（保留双引号）**。`PUT /bindings` 用这个 `If-Match` 提交**完整**列表（最多 100 条）。空 Bot 可用下例；已有 Bot 只合并自己的条目，不要覆盖他人的 Binding。缺头为 `428`，过期为 `412`，重新读、合并、保存。

   ```json
   {"bindings":[{"id":"hello-manual","strategy":"REPLACE_WITH_RETURNED_REF","trigger":{"manual":true},"parent":"active","allowed_genes":["persona/SOUL.md"],"verification_profile":"behavior-quality@1","budget":{"max_usd":0.1,"max_wall_clock_s":60},"params":{},"auto_promote_ceiling":null}]}
   ```

   把占位符替换为第 1 节返回的 ref。`behavior-quality@1` 是示例，须选本部署已提供的 profile；`allowed_genes` 不会让 Hello 自动产生修改。仅在缺基线时走 §6 的初始化。
3. `POST /runs`：请求体 `{"binding_id":"hello-manual"}`，请求头 `Idempotency-Key` 必填（非空白、最长 200 字符；同一次提交重试复用，新的测试换新 key）。可选 `params` 和 `budget`，预算不能超过 Binding 上限。**202** 返回 `data.run`（Run ID 字符串），不是执行成功。
4. `GET /runs/{run_id}`：验收 `data.run.strategy` 等于本次 ref、`status` 为 `completed`，且 `summary` 含 `hello from a registered strategy`。Hello 不需要模型、Skill、候选或人工 Apply。改一句摘要、重新注册、只替换这个 Binding 的 ref，再发新 Run，即可验证新旧版本互不干扰。

同镜像跑 Skill 和 Persona 也走这四步：注册两个清单得到两个 ref，分别保存为两个 Binding，发两次 `POST /runs`，用两个 Run ID 核对实际执行的版本。不要重建两个 Worker 镜像，也不必反复改同一个 Binding。

## 4. 接入：部署者实现的注册 SPI（不是作者的 `Strategy.run`）

| 接口 | 平台实现者的责任 |
| --- | --- |
| `StrategyPublisher.publish(bundle: dict) -> str`（async） | 校验、持久化并返回不可变 ref；控制面不得导入或执行提交的代码。内置实现为 `SnapshotPublisher(Releases(path), pinned_image)`。 |
| `Platform.registry` | 提供能发现新发布的目录。内置 `LiveRegistry` 在查询时从同一发布库存取已注册版本。 |
| `Platform.snapshot_lane` | 隔离执行通道；实现 `owns(ref)`、`refs()`、`release(ref) -> (原镜像 digest 引用, snapshot)`，提供 `sandbox` 和 `command`。只给本次获准领取的 Worker 一个冻结版本。 |
| `Platform.strategy_publisher` + `EVOLUTION_REGISTRATION_TOKEN` | 挂载发布器并单独配置至少 32 字符的随机令牌；没有发布器或令牌，注册返回 404。默认无隔离 Worker 的 fixture 不开放注册。只向受信任本机开发者开放，不把令牌分给 Worker。 |

Worker 启动后未认领任务时，宿主按 ref 暂缓重试，让其他待运行版本继续派发；恢复后仍用原 digest，不替换已绑定的版本。

发布库与运行库要一致备份，并保留旧 digest；否则已有 ref 仍可在历史中出现，却无法重放。扩展平台请从 [Platform / StrategyPublisher](../src/avernet_evolution/plugin_api.py)、[SnapshotLane](../src/avernet_evolution/core/evolution_run/snapshot_host.py) 和 [Worker 加载入口](../src/avernet_evolution/plugins/strategy_worker.py) 入手。

## 5. 控制面其余 API：查询、候选、评审、交付

除第一行外，前缀同 §3。身份仍为获准访问该 Bot 的调用者，写操作需相应权限。

| 方法和路径 | 关键输入、结果或副作用 |
| --- | --- |
| `GET /openapi/v1/evolution/strategies` | Evolution 兼容目录入口，需要 `?bot_id=…` 及同样的 Bot 授权；不是注册 POST 对应的免 Bot 列表。新集成用 §3 的 `GET /strategies`。 |
| `GET /runs` | `page`、`page_size`（1–100）；返回 `runs`、总数和分页信息。 |
| `POST /runs/{run_id}:cancel` | JSON `{}` 或 `{"reason":"…"}`；请求取消，不删除历史。 |
| `GET /runs/{run_id}/candidates` | 该 Run 的候选 ID、版本、判定；为空不代表 Run 失败。 |
| `GET /runs/{run_id}/strategy-output` | 返回本次 attempt 受保护的最终产物 `output`，无产物为 `null`；`Cache-Control: no-store`。与 Run 的 `summary` 不同。 |
| `GET /runs/{run_id}/evidence` | `after` 为非负游标（默认 0）；读取运行证据元数据。 |
| `GET /candidates/{candidate_id}` | 读取候选报告，核对修改、父版本和验证依据。 |
| `GET /review-queue` | 按 `status`（默认 `open`）、`min_tier`、`page`、`page_size` 查询。 |
| `POST /candidates/{candidate_id}:approve`、`POST /candidates/{candidate_id}:reject` | 必填 `reason`；可带 `Idempotency-Key`（最长 200 字符）。评审决定不是下面的人工交付授权。 |
| `POST /candidates/{candidate_id}:authorize-promotion` | 人工操作者提交精确的 `revision_id`、`parent_revision_id`（均为 `sha256:<64hex>`）及 `reason`；必须有 `Idempotency-Key`。仅授权，不修改原判定，不 Apply。 |
| `POST /candidates/{candidate_id}:apply` | 人工操作者提交已获批的 `authorization_id`；这是可能真实改变 Bot 的独立操作，不是测试 Hello 的步骤。 |

[请求 DTO](../src/avernet_evolution/control_contract.py) · [Evolution 路由](../src/avernet_evolution/adapters/control.py) · [Backend Bot 鉴权入口](../../backend/src/agentclaw/community/adapters/http/openapi_v1/evolution.py)

## 6. Bot 配套 API：Genome 和 Local Skill

以下前缀是 **`/openapi/v1/bots/{bot_id}`**，没有 `/evolution`。仅按需调用：只读 Hello 不需要上传、激活 Skill 或晋升版本。

| 方法和路径 | 何时使用 |
| --- | --- |
| `POST /genome/baseline:initialize` | 新 Bot 缺基线时初始化，不用于重置已有 Bot。 |
| `GET /genome/refs`、`GET /genome/drift` | 确认 active 等引用、当前 Bot 与基线是否发生漂移。 |
| `GET /genome/revisions`、`POST /genome/revisions:capture` | 浏览历史或记录当前快照；capture 不移动 active。 |
| `GET /genome/revisions/{rev}/diff` | 传 `against` 对比精确父版本与候选。 |
| `GET /genome/promotions`、`GET /genome/promotions/{promotion_id}` | 查询交付记录和实际结果。 |
| `POST /genome/promotions` | 通用 Genome 晋升入口，使用 `revision`、`expected_revision`、`reason`；不是 RSI 候选人工授权/Apply 的替代接口。 |
| `GET /skills`、`POST /skills` | 前者用 `?source=LOCAL` 分页查重；后者发原始 ZIP 字节，`Content-Type: application/zip`，不是 multipart。 |
| `POST /skills/{skill_id}/activate`、`GET /skills/{skill_id}/content` | 用上传返回的 ID 激活本地 Skill，再回查内容。 |

[Genome 路由](../../backend/src/agentclaw/community/adapters/http/openapi_v1/bots/genome.py) · [RSI 前端调用（含分页与 Diff 参数）](../../frontend-nextgen/src/services/rsi/service.ts)

## 7. 内部 HTTP：仅供平台实现者和排障

**Worker → Evolution**：主应用挂载前缀 **`/openapi/v1/evolution/jobs`**，表中路径必须接在它后面；因此完整领取地址是 `/openapi/v1/evolution/jobs/jobs:claim`。独立测试应用可挂载在空前缀。普通策略使用 §2 的 `ctx`，不自行拼 URL 或领取别人的任务。除领取外，每次都需要本次作业的 `fencing_token`（JSON POST 在 body；GET 和二进制 PUT 在 query）。

| 方法和相对路径 | 协议数据 / 结果 |
| --- | --- |
| `POST /jobs:claim` | `worker_id`、一次领取用的 `token`、`strategy_refs`；204 表示无任务，200 返回 grant，快照通道包含本次 ref 的快照。 |
| `POST /jobs/{job_id}:heartbeat`、`POST /jobs/{job_id}/files` | 续租 / 查询任务状态；读取冻结的父版本文件。 |
| `POST /jobs/{job_id}/candidates`、`GET /jobs/{job_id}/candidates/{candidate_id}/verdict` | 提交 `patch`；查询候选判定。 |
| `POST /jobs/{job_id}:complete`、`POST /jobs/{job_id}:fail` | 分别提交 `summary` 对象或 `reason`，成功均为 204。 |
| `POST /jobs/{job_id}/experience/sessions`、`POST /jobs/{job_id}/experience/feedback` | `days`、`limit`；会话可传 `revision`，反馈可传 `kinds`。 |
| `POST /jobs/{job_id}/models:complete` | `messages`、可选 `model`、`max_tokens`。 |
| `POST /jobs/{job_id}/agents:start` | `definition`、`workspace_id`、`idempotency_key`、`prompt`、`timeout_s`；回 `operation_id`。协议存在不等于开发清单有该权限。 |
| `GET /jobs/{job_id}/operations/{operation_id}`、`POST /jobs/{job_id}/operations/{operation_id}:cancel` | 查询或取消已派发操作。 |
| `POST /jobs/{job_id}/log`、`PUT /jobs/{job_id}/artifacts/{name}` | 提交 `lines` 或上传原始字节；后者回 `artifact_id`。 |

**Evolution → Backend**：内部前缀 **`/api/internal/evolution-data/v1/bots/{bot_id}`**，使用与 Bot、用途及运行上下文匹配的服务授权，不使用注册令牌或浏览器 Cookie。这些接口不由策略作者实现。

| 方法和相对路径 | 用途 |
| --- | --- |
| `GET /genome/drift`、`GET /genome/revisions/{rev:path}`、`GET /genome/content/{digest}` | 读取目标 Bot 漂移、版本、内容。 |
| `POST /genome/revisions` | 记录候选版本，不直接切换 active。 |
| `GET /sessions`、`GET /sessions/{session_id}/messages` | 提供经授权的会话和消息。 |
| `POST /models:complete` | 在受信任服务侧调用 Bot 模型。 |
| `GET /genome/manual-promotions/{authorization_id}`、`POST /genome/manual-promotions` | 查询或执行专用人工交付，不能跨用途复用授权。 |

[Worker 路由](../src/avernet_evolution/adapters/jobs.py) · [真实 HTTP 客户端](../src/avernet_evolution/plugins/job_http.py) · [Backend 回调路由](../../backend/src/agentclaw/community/adapters/http/openapi_v1/evolution_data.py) · [注册与选跑契约测试](../tests/contracts/test_strategy_registration_http.py) · [Worker HTTP 契约测试](../tests/contracts/test_worker_http.py)
