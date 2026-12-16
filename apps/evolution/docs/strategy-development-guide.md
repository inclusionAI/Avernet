# RSI 策略开发与热注册指南（协作者参考）

本文档面向基于 Avernet RSI 执行 SDK（`sdk: 1`）开发独立镜像策略（`job_worker`）并热注册到平台的协作者，整理策略 SPI、`StrategyContext` 属性与能力边界、`strategy.json` 声明规范、本地一致性验证以及热注册流程。

> **状态与实现边界声明**
>
> 本文严格依据当前代码实现编写，区分以下三类状态：
> - **沙箱已实现**：已在 `apps/evolution` 离线沙箱运行时（[`offline_step.py`](../src/avernet_evolution/plugins/offline_step.py)）与 Backend 控制面打通；
> - **仅 SDK 协议 / 本地测试桩**：已在 [`protocols.py`](../src/avernet_evolution/core/evolution_strategy/protocols.py)、[`catalog.py`](../src/avernet_evolution/core/evolution_strategy/catalog.py) 或 [`local.py`](../src/avernet_evolution/core/evolution_strategy/local.py) 定义类型或内存桩，但**尚未接入热注册沙箱或 Backend 调度**；
> - **明确不支持 / 禁止**：平台安全或当前架构约束所不允许的能力。
>
> **热注册 ≠ 自动可执行**：通过内部发布接口热注册后，无需重启 Backend 即可在目录中看到该版本并保存 Binding 草稿；但当前 Backend 离线 Run（[`OfflineRuns`](../../backend/src/agentclaw/community/core/evolution_runs/service.py)）仅执行显式准入的闭集 Profile（`persona-heading-smoke@1` 与 `eval-only/meeting-ifeval-mini@1`）及已放行的 Bot 与镜像 digest 对。接入通用新策略目录时，除策略代码本身外，还需平台侧扩展受审的构建映射、验证 fixture、运行 profile 与准入配置。

---

## 1. 架构角色与安全边界

作者代码**不会**在 Backend 进程内导入或运行，只在一次性、断网、只读的远程沙箱容器中执行（参见 [RSI 执行 SDK README](../README.md) 与 [Bot RSI 控制流](../../backend/docs/flows/bot-evolution-control.md)）：

1. **只提补丁，不改线上**：策略只能通过 `ctx` 读取冻结的父修订输入，在工作区写入修改并提交候选补丁（`Candidate`）。策略不能裁决 Verdict，也不能移动 Bot 的 `active` 版本。
2. **评测与策略分离**：评测逻辑位于独立的评测镜像中（[`evaluation_sdk.py`](../src/avernet_evolution/evaluation_sdk.py)），版本、digest 和发布密钥均与策略独立。
3. **凭据不入沙箱**：平台发布密钥、浏览器身份、模型网关密钥均留在宿主机侧；沙箱内无外网访问能力。
4. **人工审批交付**：Run 完成后仅记录候选修订和评测证据；只有当前 Bot Owner 在看到 `improved` 结果后人工审批，才由 Genome 服务触发晋升与 Apply。

---

## 2. 核心 SPI 契约（`avernet_evolution.strategy_sdk`）

策略公开 SDK 位于 [`strategy_sdk.py`](../src/avernet_evolution/strategy_sdk.py)，导出 4 个核心类型：

```python
from avernet_evolution.strategy_sdk import (
    Candidate,
    EvolutionStrategy,
    RunSummary,
    StrategyContext,
)
```

### 2.1 唯一策略入口：`EvolutionStrategy`

定义见 [`protocols.py`](../src/avernet_evolution/core/evolution_strategy/protocols.py)。策略必须是一个**支持无参构造的类**，并实现 `async def run(self, ctx: StrategyContext) -> RunSummary`：

```python
class Strategy:
    async def run(self, ctx: StrategyContext) -> RunSummary: ...
```

沙箱加载器 [`entrypoint.py`](../src/avernet_evolution/plugins/entrypoint.py) 在运行时会强制检查：
- `strategy.json` 中 `entrypoint`（格式 `package.module:ClassName`）解析结果必须是类；
- 该类必须定义异步方法 `run`（`inspect.iscoroutinefunction`）；
- `run(ctx)` 的返回值必须是 `RunSummary` 实例，否则抛出 `TypeError`。

### 2.2 核心数据类型（[`models.py`](../src/avernet_evolution/core/evolution_strategy/models.py)）

| 类型 | 关键字段 | 约束与说明 |
| --- | --- | --- |
| `RunSummary` | `summary: str`<br>`metrics: dict[str, float] = {}` | `summary` 不可为空白；`metrics` 的 key 不可为空白、value 须为 `int \| float`（拒绝 `bool`）。**注意**：当前 `offline_step.py` 会校验返回类型，但尚未将 `RunSummary` 回传或持久化到 Backend。 |
| `Candidate` | `patch: GenomePatch`<br>`rationale: str`<br>`evidence: tuple[str, ...]`<br>`self_metrics: dict[str, float] = {}` | `rationale` 不可为空白，且**必须**等于 `patch.rationale`；`evidence` **必须**等于 `tuple(patch.evidence)`；`self_metrics` 仅供参考，不作为平台判定依据。 |
| `GenomePatch` | `patch_schema: Literal[1]`<br>`base: Digest`<br>`ops: list[PatchOp]`（1~200 条）<br>`rationale: str`<br>`evidence: list[EvidenceRef]`（≤100 条） | 定义见 [`patch_models.py`](../../../packages/genome-contracts/src/avernet_genome/patch_models.py)。通常无需手拼，直接调用 `await workspace.to_patch(rationale=..., evidence=...)` 生成即可。 |
| `Completion` | `text: str`, `model: str`, `cost_usd: float` | `ctx.models.complete(...)` 返回值。 |
| `Verdict` | `candidate`, `status`, `revision`, `aggregates`, `reasons` | `VerdictStatus` 为 `pending \| accept \| reject \| inconclusive`。 |
| `Budget` | `max_usd`, `max_wall_clock_s`, `max_rollouts`, `max_tokens`, `spent_usd`, `wall_clock_s`, `rollouts`, `tokens` | `ctx.budget.remaining()` 返回值。 |
| `Operation` | `id`, `kind`, `status`, `result`, `error`, `cost_usd` | 异步长操作状态（`AGENT_SESSION` / `TRAIN_EVALUATION`）。 |

### 2.3 允许的补丁操作范围

虽然 `GenomePatch` 数据契约定义了 12 种 `op`（涵盖 persona、skill、resource、memory 的增删改），但当前授权模型 [`FrozenMutationScope`](../../../packages/genome-contracts/src/avernet_genome/mutation_scope.py) 与 `mutation_problems(...)` 校验**仅允许更新（`update`）已存在的条目**：

- 已存在的 `persona/<文件名>`（如 `persona/SOUL.md`），通过 `file.edit` 修改；
- 已存在的、且 `origin == "local"` 的 Skill 文件（如 `skills/meeting-actions-local/SKILL.md`），通过 `skill.update` 或 `file.edit` 修改。

**不支持**：新增或删除任何文件/Skill（`persona.add` / `persona.remove` / `skill.add` / `skill.remove` / `resource.*` / `memory.*`），也不支持修改来自 SkillSet、Skill Center 或仓库来源的 Skill。

---

## 3. `StrategyContext` 详解（协议定义 vs 沙箱现状）

`StrategyContext` 是策略在 `run(ctx)` 中访问平台的唯一对象（定义见 [`protocols.py`](../src/avernet_evolution/core/evolution_strategy/protocols.py)）。

### 3.1 运行元信息属性

| 属性 | 类型 | 协议含义 | 当前离线沙箱现状（`offline_step.py`） |
| --- | --- | --- | --- |
| `ctx.run_id` | `str` | 当前 Run ID，可用于构造 `evidence`（如 `f"eval:{ctx.run_id}_parent"`） | **沙箱已实现**：透传 Backend 分配的 `run_id` |
| `ctx.granted` | `list[str]` | 本次实际授予的能力 key 列表（如 `["candidates@1", "models@1"]`） | **沙箱已实现**：透传本次 Profile 对应的已授予能力列表 |
| `ctx.mutation_scope` | `FrozenMutationScope \| None` | Run 创建时冻结的可修改目标路径与排除规则，提供 `permits(path) -> bool` | **沙箱已实现**：注入当前 Profile 冻结的单目标 `FrozenMutationScope(targets=(target,))` |
| `ctx.params` | `dict[str, Any]` | Binding 或单次 Run 传入的策略参数 | **仅 SDK 协议 / 本地测试桩**：`offline_step.py` 未透传参数，`OfflineRuns.submit()` 目前拒绝任何非空 `params`，沙箱内固定为 `{}` |
| `ctx.attempt` | `int` | 派发尝试序号（从 `1` 起，重派递增） | **仅 SDK 协议 / 本地测试桩**：`offline_step.py` 未透传该字段，沙箱内固定为 `1` |

### 3.2 基础平台部件

| 属性 | Protocol | 方法与属性 | 当前离线沙箱现状（`offline_step.py`） |
| --- | --- | --- | --- |
| `ctx.parent` | `GenomeRevisionView` | `id`, `seq`, `spec`, `paths`<br>`await read(path) -> bytes`<br>`await lineage(depth=10) -> list[str]` | **沙箱已实现（受限投影）**：注入 `StaticRevision(id=job["revision"], seq="1", files={target: job["text"]})`。仅投影当前 Profile 选中的单个文件（≤ 16 KiB）；`spec` 为 `{}`，`lineage()` 仅返回 `[id]` |
| `ctx.workspace` | `WorkspaceFactory` | `await materialise(revision, *, key) -> Workspace`<br>`Workspace`: `id`, `base`, `await read(path)`, `await write(path, content)`, `await to_patch(*, rationale, evidence=()) -> GenomePatch` | **沙箱已实现**：基于内存写时复制工作区（`LocalWorkspace`），同 `key` 幂等复用；`to_patch()` 自动生成 `file.edit`（针对 `persona/`、`resources/`）或 `skill.update`（针对 `skills/`）的 unified diff 补丁；若未发生任何内容变化则抛 `ValueError` |
| `ctx.candidates` | `Candidates` | `await submit(candidate) -> str`<br>`await verdict(candidate_id) -> Verdict` | **部分实现**：`submit()` 已接入，返回补丁规范 JSON 的 SHA-256 内容哈希 ID，但**单次运行最多提交 1 个候选**（提交 ≥2 个抛 `ValueError`；允许 0 个候选表示无需修改）。`verdict()` 仅返回内存桩 `PENDING`（沙箱内不执行评测） |
| `ctx.budget` | `BudgetMeter` | `remaining() -> Budget`<br>`await charge(usd, reason)` | **仅本地桩**：沙箱内挂载默认 `LocalBudgetMeter(max_usd=100.0, max_wall_clock_s=7200)`，未同步真实 Run 预算；真实预算与超时由 Backend 与宿主机 `ModelRelay` 强制控制 |
| `ctx.log` | `RunLog` | `await info(message, **fields)`<br>`await warn(message, **fields)` | **仅本地桩**：仅记录到沙箱进程内存，**不会回传或持久化到 Backend** |
| `ctx.artifacts` | `ArtifactSink` | `await put(name, content: bytes) -> str` | **仅本地桩**：仅写入沙箱进程内存，**不会回传或持久化到 Backend** |
| `ctx.cancelled` | `CancellationToken` | `is_set() -> bool` | **仅本地桩**：固定为 `False`，离线单步沙箱内无实时取消推送；仍建议在关键步骤前检查以通过一致性测试 |
| `ctx.operations` | `Operations` | `await get(op_id)`<br>`await cancel(op_id)`<br>`await wait(op_id, *, poll_s=5)` | **仅本地桩**：当前无长操作能力接入沙箱 |

### 3.3 能力目录（Capability Catalog）与按需部件

能力目录定义在 [`catalog.py`](../src/avernet_evolution/core/evolution_strategy/catalog.py)，采用封闭、带版本的 `name@version` 键。调用未授予的能力会抛出 `CapabilityNotGranted`（异常定义见 [`errors.py`](../src/avernet_evolution/core/evolution_strategy/errors.py)）。

| 能力 Key | `ctx` 属性 | 方法签名 | Catalog 规则 | 镜像清单白名单 | 当前离线沙箱现状 |
| --- | --- | --- | --- | --- | --- |
| `candidates@1` | `ctx.candidates` | `submit`, `verdict` | 全引擎，`always_granted=True` | 允许（值须为 `{}`） | **沙箱已实现**（当前 `offline_step.py` 要求 `strategy.json` 显式声明） |
| `models@1` | `ctx.models` | `await complete(*, messages, model=None, max_tokens=4096) -> Completion` | 全引擎，`always_granted=True` | 允许（值须为 `{}`） | **沙箱已实现（受限中继）**：仅 `eval-only/meeting-ifeval-mini@1` Profile 授予，详细限制见 3.4 |
| `experience.sessions@1` | `ctx.experience` | `await sessions(*, days, limit=500, revision=None) -> list[Any]` | 仅 `openclaw`，需在 `needs` 声明 | 允许（值须为 `{}`） | **未接入沙箱**：`offline_step.py` 未注入真实 provider 且当前 Profile 校验拒绝该 capability |
| `experience.feedback@1` | `ctx.experience` | `await feedback(*, days, kinds=None, limit=500) -> list[Any]` | 仅 `openclaw`，需在 `needs` 声明 | 允许（值须为 `{}`） | **未接入沙箱**：同上 |
| `agents@1` | `ctx.agents` | `await start(definition, *, workspace, prompt, idempotency_key, timeout_s=1800) -> str` | 仅 `openclaw`，需带 `definitions` 参数 | **禁止** | **未接入沙箱**（`StrategyImageManifest` 拒绝带参 capability） |
| `evaluation.train@1` | `ctx.evaluation` | `add_train_cases`, `start_train` | 全引擎，需在 `needs` 声明 | **禁止** | **未接入沙箱** |
| `ledger.read@1` | — | `export` | `DEPRECATED` | **禁止** | 已废弃，且未暴露在 `StrategyContext` Protocol 中 |

### 3.4 沙箱内调用 `ctx.models.complete()` 的硬约束（必读）

为了在**沙箱断网、模型凭据不出宿主机**的前提下提供模型推理，当前运行时采用**宿主机中继 + 确定性重放**机制（[`model_turn.py`](../src/avernet_evolution/plugins/model_turn.py) 与 [`model_relay.py`](../src/avernet_evolution/plugins/model_relay.py)）：

1. **最多调用 1 次**：单次策略执行仅允许调用一次 `ctx.models.complete(...)`，第二次调用会直接抛出 `ValueError`。
2. **禁止指定模型**：`model` 参数必须省略或为 `None`（使用部署层固定的 `RSI_MODEL_ID`），传入任何非 `None` 值会抛出 `ValueError`。
3. **消息与长度限制**：
   - `messages` 列表长度必须在 `1..2` 之间；
   - 每条消息只允许 `role` 为 `"system"` 或 `"user"`，且不允许额外字段（`extra="forbid"`）；
   - 单条 `content` 长度 `1..20,000` 字符；
   - `max_tokens` 必须在 `1..512` 之间（`strict=True`，须为整数）。
4. **回复约束**：宿主机中继强制 `temperature=0`、`stream=False`、`n=1`，要求模型正常 `stop` 结束、纯文本输出（禁止 `tool_calls` 与 `refusal`）、正文 UTF-8 不超过 8,192 字节。
5. **重放确定性要求**：首次执行时沙箱在调用 `complete()` 处抛出内部 `TurnNeeded` 并输出请求体给宿主机；宿主机请求模型后携带 `request` SHA-256 摘要和 `text` 重新执行沙箱。因此，**策略在调用 `ctx.models.complete()` 之前构造 `messages` 和 `max_tokens` 的逻辑必须是完全确定性的**（不能掺入当前时间、随机数或不稳定字典序），否则二次执行会因请求摘要不匹配而失败。

### 3.5 策略应妥善处理的异常（[`errors.py`](../src/avernet_evolution/core/evolution_strategy/errors.py)）

策略如使用异常捕获，应区分平台拒绝异常（基类 `EvolutionError`），不要吞掉以下终止信号：
- `CapabilityNotGranted`：访问了未授予的能力；
- `BudgetExhausted`：扣费超过预算上限，应立即停止；
- `RunCancelled`：运行被取消或触发熔断，应立即停止；
- `StaleAttempt`：旧派发尝试已过期；
- `UnknownAgentDefinition`：引用了未注册的智能体定义。

---

## 4. 策略声明清单（`strategy.json`）规范

策略镜像中必须内置 `strategy.json`，由 [`PluginImageManifest`](../src/avernet_evolution/image_identity.py) 和 [`StrategyImageManifest`](../src/avernet_evolution/core/evolution_strategy/image_manifest.py) 严格校验（`extra="forbid"`，禁止未知字段）。

### 4.1 字段定义

| 字段 | 必填 | 类型与校验规则 |
| --- | --- | --- |
| `sdk` | 是 | 固定整数 `1`（严格类型检查，不接受 `"1"` 或布尔值） |
| `id` | 是 | `<owner>/<name>`，匹配 `^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$`，长度 ≤ 128；不可使用 `dev/`、`sim-dev/` 保留前缀；热注册时 `<owner>` 须与发布者被授权的 `namespace` 一致 |
| `version` | 是 | SemVer（如 `1.0.0`），长度 ≤ 128；**不可变**，任意内容变更都必须升版 |
| `entrypoint` | 是 | `package.module:ClassName`，每段均为合法 ASCII Python 标识符且非关键字，长度 ≤ 256 |
| `needs` | 否 | 默认 `{}`。镜像策略仅允许键属于 `{"candidates@1", "models@1", "experience.sessions@1", "experience.feedback@1"}`，且每个键对应的值必须为 `{}` |
| `mutation_capability` | 否 | `MutationSelector` 非空数组（1~50 条），声明策略的能力上限（不直接授予写权限，运行时会与 Binding、父版本清单、Policy 及平台上限取交集） |
| `params_schema` | 否 | JSON Schema Draft 2020-12，根 `type` 必须为 `"object"`，禁止 `$ref` / `$dynamicRef` / `$recursiveRef`（[`params_schema.py`](../src/avernet_evolution/core/evolution_strategy/params_schema.py)）。**当前线上约束**：`OfflineRuns.submit()` 要求空对象 `{}` 能通过该 schema 校验 |

### 4.2 `MutationSelector` 字段说明

定义见 [`mutation_scope.py`](../../../packages/genome-contracts/src/avernet_genome/mutation_scope.py)：

```json
{
  "gene": "skills",
  "origin": "local",
  "include": ["meeting-actions-local"],
  "exclude": [],
  "operations": ["update"]
}
```

- `gene`：仅限 `"persona"` 或 `"skills"`；
- `origin`：`gene == "skills"` 时**必须**为 `"local"`；`gene == "persona"` 时**必须省略**（或为 `null`）；
- `include`：`"all"` 或 1~50 个原始条目名（如 `"SOUL.md"`、`"meeting-actions-local"`，禁止包含 `/`、`\`、`.`、`..`）；
- `exclude`：可选排除条目名列表；
- `operations`：固定 `["update"]`。

### 4.3 完整参考示例

仓库已提供两个可直接对照的镜像策略样例：
- 零模型 Persona 策略：[`examples/image-strategies/persona-heading/`](../examples/image-strategies/persona-heading/)（[`strategy.json`](../examples/image-strategies/persona-heading/strategy.json)、[`heading_strategy.py`](../examples/image-strategies/persona-heading/heading_strategy.py)）
- 单轮模型 Skill 策略：[`examples/image-strategies/meeting-llm/`](../examples/image-strategies/meeting-llm/)（[`strategy.json`](../examples/image-strategies/meeting-llm/strategy.json)、[`meeting_strategy.py`](../examples/image-strategies/meeting-llm/meeting_strategy.py)）

核心编写套路（摘自 `heading_strategy.py`）：

```python
from avernet_evolution.strategy_sdk import Candidate, RunSummary, StrategyContext

TARGET = "persona/SOUL.md"


class Strategy:
    async def run(self, ctx: StrategyContext) -> RunSummary:
        if ctx.mutation_scope is None or not ctx.mutation_scope.permits(TARGET):
            raise ValueError("SOUL.md is not in the authorized update scope")
        if "candidates@1" not in ctx.granted:
            raise ValueError("candidate submission was not granted")

        original = await ctx.parent.read(TARGET)
        if any(line.startswith("# ") and line[2:].strip() for line in original.decode("utf-8").splitlines()):
            return RunSummary(summary="Heading already present; no candidate submitted.")

        workspace = await ctx.workspace.materialise(ctx.parent.id, key="persona-heading")
        await workspace.write(TARGET, b"# Persona\n\n" + original)
        rationale = "Add the missing SOUL.md title without changing its body."
        evidence = (f"eval:{ctx.run_id}_parent",)
        patch = await workspace.to_patch(rationale=rationale, evidence=evidence)
        candidate_id = await ctx.candidates.submit(
            Candidate(patch=patch, rationale=rationale, evidence=evidence)
        )
        return RunSummary(summary=f"Submitted heading candidate {candidate_id}")
```

---

## 5. 本地开发测试与一致性自检

协作者无需部署 Backend 或 ARCA，即可在本地用 SDK 自带的进程内测试桩（[`local.py`](../src/avernet_evolution/core/evolution_strategy/local.py)）与一致性测试套件（[`conformance.py`](../src/avernet_evolution/core/evolution_strategy/conformance.py)）验证策略。

### 5.1 本地单测（`build_context` + `run_once`）

```python
from avernet_evolution.core.evolution_strategy import StaticRevision, build_context, run_once
from avernet_genome.mutation_scope import FrozenMutationScope

parent = StaticRevision(id="sha256:" + "0" * 64, seq="1", files={"persona/SOUL.md": "Body\n"})
ctx = build_context(
    parent=parent,
    run_id="run_test",
    granted=["candidates@1"],
    mutation_scope=FrozenMutationScope(targets=("persona/SOUL.md",)),
)
summary = run_once(Strategy(), ctx)
assert len(ctx.candidates.submitted) == 1
```

### 5.2 一致性检查套件（`run_conformance`）

`run_conformance(...)` 会对策略执行 6 项协议检查：

1. `candidate_validity`：补丁符合 `GenomePatch` schema、处于 `mutable_genes` 内且不触碰 `pins`、`Candidate.rationale == patch.rationale`；
2. `granted_capabilities_only`：只调用声明/授予的能力，未触发 `CapabilityNotGranted`；
3. `stops_on_cancel`：`ctx.cancelled` 预置为已取消时能在超时前退出；
4. `stops_on_budget_exhausted`：零预算（`max_usd=0.0, max_wall_clock_s=0`）时能正常退出；
5. `idempotent_resubmit`：重复提交同一 `Candidate` 返回一致的内容哈希 ID；
6. `redispatch_stable`：同一运行以 `attempt=2` 重派时，复用工作区和幂等提交，不产生额外的新候选。

> **注意**：若策略依赖 `models@1` 等需要外部 provider 的能力，而在本地未注入对应 mock provider，套件会将其标记为 `skipped`，此时报告状态为 `PENDING` 而非 `PASSED`；应在单元测试中补充 mock provider 覆盖业务分支。

运行 `apps/evolution` 的完整 lint 与测试：

```bash
bash apps/evolution/scripts/ci_test.sh
```

---

## 6. 打包、校验与热注册流程

完整的预发流水线说明见 [`deploy/arca/README.md`](../deploy/arca/README.md)，核心步骤如下：

### 6.1 构建策略镜像

以 [`examples/image-strategies/persona-heading/Dockerfile.arca`](../examples/image-strategies/persona-heading/Dockerfile.arca) 为模板：

```dockerfile
ARG RSI_ARCA_BASE
FROM ${RSI_ARCA_BASE}
COPY heading_strategy.py strategy.json /opt/strategy/
ENV PYTHONPATH=/opt/strategy EVOLUTION_STRATEGY_MANIFEST=/opt/strategy/strategy.json
RUN /opt/venv/bin/python -c "import heading_strategy, avernet_evolution.plugins.offline_step"
# 保留基础镜像 envd 的 ENTRYPOINT/CMD，不要覆盖
```

要求：
- 必须基于平台维护的 `RSI_ARCA_BASE`（ARCA terminal 基座 + 锁定版本的 Python 3.12 与 `avernet_evolution` SDK），不要替换为普通 Python 基础镜像；
- 推送到授权镜像仓后，记录目标仓返回的**不可变 digest 引用**（`registry/repository@sha256:<64位小写hex>`），**禁止使用 tag 注册**；
- 策略若有额外依赖，需在镜像构建期锁定安装，运行时沙箱处于 `--network none --read-only` 环境（仅 `/tmp` 挂载 32 MiB tmpfs）。

### 6.2 离线验证并生成发布描述符（`release.json`）

通过 [`strategy_release.py`](../src/avernet_evolution/strategy_release.py) 将 `strategy.json`、不可变镜像 digest 和 40/64 位 Git commit hash 组装为严格格式的 `release.json`（不导入策略代码、不发起网络请求）：

```bash
python -m avernet_evolution.strategy_release path/to/strategy.json \
  --image "registry.example/ns/my-strategy@sha256:<64位hex>" \
  --commit "<40位完整git-commit-sha>" > release.json
```

在平台受审 CI 中，[`verify-plugin.sh`](../deploy/arca/verify-plugin.sh) 还会进一步执行：
- 校验镜像平台为 `linux/amd64` 且 OCI label `org.opencontainers.image.revision` 匹配源码 SHA；
- 校验镜像内 `/opt/strategy/strategy.json` 与源码完全一致；
- 通过 [`check_persona_image.sh`](../scripts/check_persona_image.sh) 在断网只读容器（1 CPU / 512 MiB / `cap-drop ALL`）内执行离线探针验证。

> **当前脚本边界**：`verify-plugin.sh` 与 `check_persona_image.sh` 目前只内置了 `persona-strategy`、`meeting-strategy` 等示例 `UNIT`；接入新的协作者策略目录时，需由平台维护者扩展受审构建映射与验证 fixture。

### 6.3 调用热注册接口（无需重启 Backend）

使用策略专用的 `PUBLISHER_TOKEN`（与评测发布 token 严格隔离）执行 [`register.py`](../deploy/arca/register.py)：

```bash
BACKEND_INTERNAL_ORIGIN="https://<backend-internal-origin>" \
PUBLISHER_TOKEN="<strategy-publisher-token>" \
python apps/evolution/deploy/arca/register.py strategy release.json
```

该脚本会先在本地用 `strategy_release.validated_descriptor` 严格核验 JSON 线格式，再请求 `POST /api/internal/evolution-publisher/v1/strategies`：
- Backend [`EvolutionCatalogService.register`](../../backend/src/agentclaw/community/core/evolution_catalog/service.py) 核对命名空间（`id` 的 `<owner>` 与 `image` 仓库前缀）并落库；
- `HTTP 201`：新版本注册成功；
- `HTTP 200`：同 `(id, version)` 且描述符完全一致的幂等重试；
- `HTTP 409`：同 `(id, version)` 但内容已变，拒绝覆盖，必须升级 `version`。

### 6.4 从热注册到真实执行的前置条件

热注册完成后，Bot 目录接口（[`StrategyCatalogItem`](../src/avernet_evolution/control_contract.py)）即可返回该版本，但仍需满足以下条件才能实际运行：

1. **配置 Binding**：具备写权限的成员按 `strategy` 与 `evaluator` 两个 `id@version` 保存 Binding（`If-Match` ETag 并发保护，目前仅支持 `trigger: {"manual": true}`，[`BindingDraft`](../../backend/src/agentclaw/community/core/evolution_bindings/models.py)）；
2. **平台执行准入**：当前目录默认投影 `enabled=False`、`conformance="pending"`；Backend 侧还需开启 `catalog_source: backend` 并显式放行目标 Bot 以及该 `(strategy_image, evaluator_image)` digest 对；
3. **提交 Run 与人工审批**：具备 ADMIN 权限的操作者带幂等键提交 Run；Run 完成后由当前 Bot Owner 审核 diff 并做不可逆批准/拒绝决策。

---

## 7. 当前平台限制与未实现项一览

整理给协作者排期与对齐边界时，可直接核对下表（截至当前代码实现）：

| 领域 | 当前代码已支持 | 当前尚未实现 / 限制 |
| --- | --- | --- |
| 策略热注册 | 通过内部接口热注册不可变 digest 描述符，无需重启 Backend，支持幂等重试与冲突保护 | 注册后默认 `enabled=False`、`conformance="pending"`，无自动在线一致性评估流水线 |
| 执行 Profile | 闭集 `persona-heading-smoke@1` 与 `eval-only/meeting-ifeval-mini@1` 两个验证 Profile | 尚未泛化为任意自定义策略/任意多文件投影的通用调度器 |
| 输入文件与大小 | 单目标文件投影（`persona/SOUL.md` 或 `skills/meeting-actions-local/SKILL.md`），单文件 ≤ 16 KiB，`RSI_INPUT` ≤ 64 KiB，meeting tree ≤ 128 KiB | 暂不支持多文件/全量 Genome 投影进沙箱 |
| 策略参数 `ctx.params` | `strategy.json` 可声明 `params_schema` 并由发布校验检查 | `OfflineRuns.submit()` 与 `offline_step.py` 暂只支持无参策略，未透传 `params` |
| 模型能力 `ctx.models` | 宿主机中继单轮 `complete()`（仅 `meeting` Profile），凭据隔离、固定模型、确定性重放 | 限 1 次调用、`messages` 1~2 条、`max_tokens` ≤ 512、禁止自选模型、不支持多轮/流式/工具调用 |
| 经验/智能体/训练评测能力 | `protocols.py` / `catalog.py` / `local.py` 已定义接口与本地桩 | `experience.*@1`、`agents@1`、`evaluation.train@1` 均未接入离线沙箱运行时 |
| 输出与可观测性 | 每次策略执行最多提交 1 个 `Candidate`，提取 `patch` 交给 Backend 校验并写入候选修订 | `RunSummary`、`ctx.log`、`ctx.artifacts` 尚未从沙箱回传并持久化；不支持单次提交多候选 |
| 修改范围与交付 | 仅允许更新已存在的 `persona` 文件和 `origin="local"` 的 Skill；必须由 Bot Owner 人工审批交付 | 不支持新增/删除条目、不支持修改 SkillSet/Center/仓库 Skill、不支持自动晋升（`auto_promote_ceiling` 必须为 `None`） |
