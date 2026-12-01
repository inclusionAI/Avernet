# RSI 策略开发接口参考：注册、运行与验收（SDK 1 / OpenAPI v1）

**一个通用 Worker 镜像可以运行多个策略。** 策略作者实现 `Strategy.run`，通过同一个 Avernet 注册 API 取得不可变的 `strategy_ref`；Bot 操作者在 Binding 中选择这个 ref，再提交 Run。发布策略、授权 Bot 使用它、运行、把候选改动写回 Bot，是四件不同的事。

本文覆盖这条链路用到的接口，不是部署手册，也不是整个 Avernet 的 API 目录。第一次写策略只需 **§1–3**；实现平台适配器读 §4，排查候选、Worker 和服务间调用再查后面的表。

## 1. 注册：策略作者 → Evolution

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
