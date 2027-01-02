# agentswarm — Emergent Agent Swarm

LLM orchestrator that decomposes a goal into per-turn decisions and spawns
ephemeral, context-isolated subagents at runtime, converging via termination
conditions rather than a pre-authored plan (Kimi-agent-swarm model, D1).
Design decisions D1–D43 live in `docs/specs/2026-10-08-agentswarm-integration/design.md`.

This file is the module's single doc — architecture, boundary metadata,
runbook, and wire surface.

## Context Boundary

```yaml
purpose: >
  Emergent multi-agent swarm runs — an LLM orchestrator decides turn by
  turn whether to spawn subagents, wait on their result shards, hand off to
  a catalogue persona, or finish, with durable slice execution over the
  ac_agent_swarm_* tables.
provides:
  - AgentSwarmServiceProtocol
  - AgentSwarmService
  - AgentSwarmWorker
  - SwarmRunHandler
  - SliceStore
  - Orchestrator
  - TerminationEvaluator
  - GuardService
  - SubagentRuntime
  - LLMProvider
  - Subagent / SubagentFactory
  - ArtifactStore
  - DecisionParser
  - RunEvents / AgentEvent / RoundEvent / GuardEventSummary
consumes:
  - DatabasePlugin
  - CachePlugin       # reaper sweep lock
  - LifecycleBase
  - BotPlatform (plugin_api.agentswarm; in-process provision seam, BotCreateSpec)
internal_dependencies:
  - agentclaw.community.core.base
  - agentclaw.community.plugin_api.database
  - agentclaw.community.plugin_api.agentswarm  # swarm SPI protocols + seam vocabulary (BotId/IdempotencyKey/BotCreateSpec)
  - agentclaw.community.plugin_api.passport  # the passport SPI the identity-source rule resolves through
  - agentclaw.community.plugin_api.cache  # reaper sweep lock (CachePlugin.acquire_lock_strict)
  - agentclaw.community.plugin_api.agentswarm.bridges  # RunBridgeProtocol: per-run chat/platform pools the worker opens around a slice
  - agentclaw.community.log
  - agentclaw.community.kernel
  - agentclaw.community.utils
  - agentclaw.community.core.agentswarm
```

## Layer placement (arch.rules.md §8)

| Layer | Path | Responsibility |
|---|---|---|
| api/ | `community/api/agentswarm_service.py` | flat re-export of the Service Protocol + DTOs |
| core/ | `community/core/agentswarm/` | Service Protocol + service, runtime, domain, repository |
| adapters/http/ | `community/adapters/http/agentswarm/` | thin router + DTOs (Pydantic) |
| adapters/cli/ | `community/adapters/cli/agentswarm/` | argparse client over the HTTP surface |
| di/modules/ | `community/di/modules/agentswarm/` | composition root |
| plugin_api/ | `community/plugin_api/agentswarm/` | SPI Protocols: LLMProvider, Subagent/Factory, BotPlatform, ArtifactStore |
| plugins/ | `plugins/local/agentswarm/`, `plugins/community/agentswarm/` | concrete impls (LLM client/stub, artifacts, factory, avernet subagent + host adapter) |

## Isolation (D17/D35)

Feature-isolated: no import of `core/task`, `core/task_queue`,
`core/harness`, `plugin_api/object_storage`, or `core/system_config`; kernel
only (`core.base`, `di`, `plugin_api.database`, `plugin_api.agentswarm`,
`plugin_api.cache`, `kernel.*`, `log`). Core holds **zero** transport/test-framework imports —
httpx lives only inside `plugins/*/agentswarm/` (the LLM client). The
avernet subagent reaches the host platform through the in-process
`BotPlatform` seam (one `BotCreateSpec` + idempotency key; the host adapter
composes the platform document) — no socket leaves the module. Enforced by
`tests/community/architecture/agentswarm/test_isolation.py`, which also
gate-checks D18 (closed-set StrEnums in the Protocol surface).

## Domain model (D18, D43)

Domain models use `@dataclass` (zero framework dependency). Transport DTOs
in `adapters/http/agentswarm/schemas.py` are Pydantic BaseModel (FastAPI
boundary). ORM models use SQLAlchemy `Base` from `core/base.py`.

## Chat transport seam (bot-kind legs)

The bot persona leg sits behind `plugins/community/agentswarm/chat/`. `base.py`
is the synchronous `ChatTransport` contract (`chat`, `chat_timeout_seconds`)
plus `SessionMode` (`FRESH` / `CONTINUE`) and the failure vocabulary
`ChatError` → `ChatTimeoutError`, `ChatRefusedError`, `ChatUnavailableError`
(also a `ConnectionError`) and `ChatRateLimitedError`. Each implementation
bounds its own wait and checks the caller's `cancel_event`; an empty reply
means the leg was cancelled, not an empty answer.

| Transport | Module | Path |
| --- | --- | --- |
| `engine_ws` (default) | `chat/engine_ws.py` | engine WebSocket, moved verbatim out of `host_chat.py`; resets the session before each send. `host_chat` re-exports the names so existing imports resolve. |
| `baas_gateway` | `chat/baas_gateway.py` | one authenticated `POST` to BaaS `/openapi/v1/chat/stream`, then consume its SSE `DefaultStreamConverter` frames (`delta` / `final` / `error` / `aborted`); the platform owns bot resolution, session bookkeeping and the engine conversation. A stream that ends without `final` is a failure. |

Selection is the `user_config.agentswarm.chat` block: `transport` is
`engine_ws` or `baas_gateway`, and any other value fails at config parse time
instead of silently downgrading; an absent block keeps `engine_ws`. The
`chat.baas_gateway` sub-block (read only for that channel) carries
`resource_key_prefix` (default `agent_swarm`; the authorized key is
`<prefix>_<tenant>`), `issuer=backend`, `audience=baas` and `key_id=bare`.
Both channels use the deployment default
`agentswarm.executor.bot_chat_timeout_seconds` (1800s); a per-run
`bot_chat_timeout_seconds` may tighten it, and a transport never delegates its
deadline to the engine or platform. Both log one `[chat][leg]` line that
differs only in `transport=`, so one grep names the channel a run used.

The BaaS channel mints its own short-lived service principal
(`core/gateway_principal/baas_service_principal.py`): BaaS authorizes the
`(resource_key, tenant)` row, and when present
`principals[0].app.bot_id` narrows that grant to one exact bot. The claim is
normalized the way the platform normalizes the request body (a zero-padded
entity id matches its memorable form); an absent claim emits no `bot_id`, so an
unconfigured caller's token is unchanged. A claimed bot still needs a grant
naming it — the claim is never a bypass. BaaS owns the verification side in
[ADR 0017 exact bot claim](../../../../../../baas/docs/adr/0017-exact-bot-claim.md)
and [ADR 0016 wildcard mapping](../../../../../../baas/docs/adr/0016-wildcard-bot-mapping.md).

`host.py` delegates `BotPlatform.chat` to the injected transport with
`SessionMode.FRESH`; with no transport injected (the default) it runs the
engine leg with the pre-seam behavior.

## Swarm model

1. **Submit** — `AgentSwarmService.submit_async` creates a `run` row
   (RUNNING) plus a durable `job` row; identical `idempotency_key`s join the
   same run. Tenant admission is capped by
   `tenant_limits.max_concurrent_runs` (429); a missing LLM config fails
   clear (400).
2. **Claim** — a worker claims jobs (`claim_epoch` +1 on every
   claim/reclaim — D28 fencing). Each poll claims up to
   `min(batch_size, worker_concurrency - live)` dispatches and runs them as
   background tasks, so up to `worker_concurrency` slices overlap per pod.
3. **Slice** — `SwarmRunHandler.handle_slice` rehydrates `RunState` from
   durable rows, then loops: orchestrator decision
   (spawn/wait/handoff/finish, repair-bounded D20) → `_dispatch_spawn`
   creates `agent` rows + one `round` row per cohort → completions persist
   agent status + `result_shard` (payload XOR artifact_key, D31) + messages
   (exactly-once D24). Each run gets its own handler/runtime and per-run
   chat/platform pools for the slice.
4. **Converge** — waiting blocks on shard visibility (`all`/`any` refs;
   an empty ref list means every agent still in flight, which is what a
   wave-based body answers once its cohort has returned);
   slice budget exhaustion reschedules the job (D34 resumable slices).
5. **Terminal** — status + termination reason published through the fenced
   write, per-agent message retention applied (D13), job SUCCEEDED. Guard
   events persist every rejected decision; no-results runs poison-breach
   the reclaim counter into terminal STUCK (D40).

### Failed agents, and what `COMPLETED` means

`executor.agent_failure_policy` decides what one subagent's terminal failure
does to the run; a run may override it per submit
(`options.agent_failure_policy`), and an unrecognised value at either layer
resolves to `fail_run` rather than to the default, so a typo never buys
tolerance.

- `continue` (default) — the dead ref leaves the wait, the failure reaches the
  orchestrator's next prompt as `failed_agents` (objective + error), and the
  run finishes with the results it has. Re-spawning that objective is allowed:
  the dedup entry is retired with the agent.
- `fail_run` — an awaited ref that can never deliver ends the run as
  `FAILED`/`error`, naming the agent, its attempt count and its error.

Because the default tolerates failure, a terminal run separates "ended" from
"every dispatch produced a result": run detail carries `failed_agents` (one
entry per FAILED or KILLED dispatch, with objective and error, derived at read
time from the agent rows — no new column). It stops there deliberately: a
re-spawned objective is reworded (measured similarity 0.49–0.59), so "was this
failure replaced?" is not answerable from the rows — a guessed verdict was
tried and falsified by a simulator run it labelled incomplete after every item
had been answered.

### In-flight work, and one worker per subtask

The decision prompt carries `in_flight` — each running agent's name, objective
and key, bounded like `failed_agents` — next to the `in_flight_agents` count.
The count alone cannot say *which* subtasks are already being worked on, and a
run that decided wait-vs-spawn from it alone re-dispatched work that was still
running: 99 agent spawns for 36 subtasks, a third of them overlapping a worker
that had not returned yet.

Objectives are free text and get reworded between turns (the 0.49–0.59
similarity above), so text cannot be the work's identity. A spawn may instead
carry `key`, its unit of work's name: the dedup guard drops a spawn whose key
matches a live or delivered agent, and retires that key when its agent fails,
so the replacement is allowed and a second worker for live work is not. The
retirement is per worker, not per run: a retry that delivers puts its key back
under dedup, and a rehydrated slice subtracts every key a live or delivered row
already holds. A spawn accepted in a turn also holds its key and objective for
the rest of that batch, before any row exists. Both the roster and the key sets
are rebuilt from agent rows at rehydrate, so a resumed slice enforces the same
thing without any in-memory history.

Keys are gated by `orchestration.spawn_keys_enabled` (default off). An image
that predates the field builds `TaskEnvelope(**raw)` and raises on a stored
`key`, so during a rolling upgrade — or a rollback to the previous image — a
row carrying one is unreadable to the other pod. With the switch off, nothing
key-related reaches the prompt, the guard or the rows; a key the model
volunteers anyway is dropped before it is stored. Turn it on only once this
build (whose reader whitelists fields) is on every pod and is the rollback
baseline; the writer is safe in the other direction already, because an unset
key is omitted and a keyless row is byte-identical to the pre-key form.

### Worker recovery model

| Decision | Behavior |
|---|---|
| D34 resumable slices | every slice rehydrates from durable rows; any pod resumes |
| D28 claim fencing | state writes carry `claim_epoch`; a fenced UPDATE matches the job row's current epoch or fails (lost slices exit `retry`) |
| D40 reclaim breaker | `job.reclaims` counts no-progress reclaims; `reclaims > reclaim_max` → terminal `STUCK`; routed-shard growth resets the count (`progress_marker`, progress-aware) |
| D24 exactly-once | shard + terminal message persisted before terminal publish; a completed objective never re-runs |
| D23 fresh context | every attempt constructs a fresh subagent; no cross-attempt leakage |
| D42 valid output | jsonschema-validated `output_schema`s; invalid results retried, never routed |
| D13 retention | terminal applies `message_retention_tail` per agent, keeping shard references readable |
| D16 identity retry | interrupted agents respawn under their original `agent_id` + idempotency key |
| D31 shard XOR | exactly one of payload / artifact_key carries a result |

### Concurrency, cleanup and retries

- **Concurrent runs** — one worker runs up to
  `orchestration.worker_concurrency` (default 32) slices concurrently as
  background tasks, each with its own handler and runtime (own work queue,
  upstream breaker and claim epoch). For each slice the worker opens the run's
  `RunBridgeProtocol` chat/platform pools sized from the run's `max_width`
  (default 16) and closes them in `finally`; the pod-wide pools remain the
  fallback for callers without a run context. See
  [plugin_api/agentswarm/bridges.py](../../plugin_api/agentswarm/bridges.py) and
  `tests/community/core/agentswarm/runtime/worker/test_run_isolation.py`.
- **Terminal cleanup** — every terminal path (finish, failure, cancel, stuck,
  `force_fail`) marks the slice lost before finalizing and calls
  `kill_unfinished` so QUEUED/RUNNING agents become `KILLED`; sweep errors are
  logged and swallowed while the reaper's terminal pass reconciles missed
  teardown.
- **NO_DECISION retries** — a turn whose repair budget is spent is retried up to
  `orchestration.no_decision_retry_max` (default 2) times with exponential
  backoff starting at `no_decision_retry_backoff` (default 5s, capped at 30s and
  the slice deadline); a decodable later turn resets the counter and continues
  the run. Invalid-decision replies persist as `kind: invalid_decision` with
  the error, `finish_reason`, `completion_tokens` and clipped raw reply text.
  When retries are exhausted, the terminal `run.error` distinguishes
  `decision_reply_truncated` (the reply hit `FinishReason.LENGTH`, naming the
  effective `max_tokens`, `completion_tokens` and `agentswarm.llm.max_tokens`
  to raise) from `decision_unparseable: <error>`. See
  `tests/community/core/agentswarm/runtime/handler/test_no_decision_retry.py`
  and `tests/community/core/agentswarm/orchestration/orchestrator/test_orchestrator.py`.
- **Upstream breaker** — an OPEN breaker no longer sheds attempts: the execution
  pool waits in 5s steps (stopping on slice loss) up to 900s, after which the
  attempt fails with `upstream_breaker_open`; failures are recorded on the
  run's own runtime breaker (default threshold 20, open window 60s). See
  `tests/community/core/agentswarm/runtime/pool/test_breaker_waits.py`.
- **Transaction conflict retry** — MySQL/MariaDB REPEATABLE READ conflicts
  (errno 1020, 1205, 1213) now surface when runs execute concurrently.
  `utils/tx_retry.py` wraps every public method of the swarm repositories
  (`@retry_repository`) in up to 5 attempts (linear jittered delay, base 20ms,
  cap 250ms), rerunning the whole method under a fresh snapshot.

## Tables (`ac_agent_swarm_*`, schema in `repository/<table>/model.py`)

All tables carry `id`, `env`, `tenant`, `is_deleted`, `gmt_create`,
`gmt_modified` from `_AgentSwarmBase`. SQL DDL lives in `sql/`.

| Table | Columns (module-specific) |
|---|---|
| `ac_agent_swarm_run` | `run_id`, `goal`, `agent_catalog`, `provider`, `request_metadata`, `status`, `termination_reason`, `root_agent_id`, `final_answer`, `error`, `active_idempotency_key`, `started_at`, `ended_at` |
| `ac_agent_swarm_agent` | `agent_id`, `run_id`, `parent_agent_id`, `depth`, `name`, `role`, `kind`, `task_spec`, `spawn_round`, `status`, `attempts`, `idempotency_key`, `output`, `error`, `bot_id`, `bot_state`, `started_at`, `ended_at` |
| `ac_agent_swarm_agent_attempt` | `agent_id`, `run_id`, `claim_epoch`, `attempt`, `executor_kind`, `executor_id`, `executor_name`, `executor_state`, `started_at`, `ended_at` — per-attempt executor ledger (D-K): one row per attempt per slice, journaled at spawn through the D28 fence; terminal destroy consumes it, with the pre-change deterministic derivation retained as the legacy belt |
| `ac_agent_swarm_message` | `message_id`, `run_id`, `agent_id`, `seq`, `role`, `content`, `decision`, `token_usage`, `artifact_key` |
| `ac_agent_swarm_result_shard` | `shard_id`, `run_id`, `source_agent_id`, `payload`, `artifact_key`, `routed_at` |
| `ac_agent_swarm_round` | `round_id`, `run_id`, `stage_index`, `orchestrator_steps`, `max_subagent_steps`, `cohort_agent_ids`, `started_at`, `ended_at` |
| `ac_agent_swarm_guard_event` | `event_id`, `run_id`, `agent_id`, `kind`, `details` |
| `ac_agent_swarm_job` | `job_id`, `run_id`, `status`, `run_at`, `claimed_by`, `claim_epoch`, `lease_expires_at`, `attempts`, `reclaims`, `progress_marker`, `deadline_at`, `last_error`, `cancel_requested` |

## D14 POC field mapping

### Run level
| POC field | Target | Status |
|---|---|---|
| `requests.id` | `run.run_id` (server-generated) | Mapped |
| `requests.goal`/`runs.goal` | `run.goal` (single column) | Mapped |
| `requests.agents`/`runs.agents` | `run.agent_catalog` (JSON) | Mapped |
| `requests.provider` | `run.provider` | Mapped |
| `requests.payload` | `run.request_metadata` (secrets stripped) | Mapped |
| `requests.created_at`/`runs.created_at` | `run.gmt_create` | Mapped |
| `runs.status` | `run.status` (remapped vocabulary) | Mapped |
| `runs.error` | `run.error` | Mapped |
| `runs.finished_at` | `run.ended_at` | Mapped |
| `plans.plan_json` (DAG prompt/edges) | not persisted → `round`; DAG dropped with the materialized-DAG model D1 | Dropped (swarm is edge-less) |

### Agent/lineage
| POC field | Target | Status |
|---|---|---|
| `AgentSpec.name` | `agent.name` | Mapped |
| `AgentSpec.role`/`instructions` | `agent.task_spec` (TaskEnvelope JSON) | Mapped |
| `AgentSpec.metadata.type` (`"avernet"` string) | `agent.kind` (`AgentKind`: `llm`/`avernet`) | Mapped (typed enum) |
| `node_executions.agent` + `DAGNode.id` | `agent.name` + lineage (`agent_id`, `parent_agent_id`, `depth`) | Mapped |
| instance id (`{name}-{uuid}`) | `agent.agent_id` (fresh uuid per spawn) | Mapped |
| `DAGNode.wave` | `agent.spawn_round` | Mapped |
| Avernet `_bot_id` + lifecycle states | `agent.bot_id` + `agent.bot_state` (POC never persisted bot state) | Mapped — `bot_state` now includes `AWAITING_AUTHORIZATION`, the human passport-authorization park: a consent-required create reports the gate instead of generic `PROVISIONING`, and rides an `authorization` descriptor on the run surfaces (see Bot-create human gate below) |
| `AgentContext.upstream` | structural: lineage via `parent_agent_id` + `result_shard`s | Mapped |

### Messages, shards, rounds, guards
- Messages (new concept): sources `node.input.goal` (→ `TaskEnvelope.objective`), `DAGPlan.prompt`, LLM bodies — stored in `ac_agent_swarm_message` with `role`, `content`, `decision`, `token_usage`, `artifact_key`.
- Result shards: `final_output` → `run.final_answer` + terminal-agent shards.
- Rounds: one row per orchestration round. Guard events (new): `serial_collapse`, `spurious_parallelism`, `dedupe_reject`, `depth_exceeded`, `width_exceeded`, `timeout`, `kill`, `stuck`, `prompt_injection`.

### Dropped (with reasons)
| POC item | Dropped reason |
|---|---|
| `DAGPlan.edges` | Swarm is edge-less (D1); structure = lineage + messages |
| `DAGNode.wave`/topological order | Replaced by `spawn_round` + round timeline |
| `NodeStatus.SKIPPED` | No equivalent swarm state |
| `NodeInput.params` | Dead field (never written by the POC planner) |
| `NodeStatus` enum | Replaced by swarm `AgentStatus` |
| `HaltReason` (`done`/`abort`/`drift`) | Replaced by `TerminationReason` |
| Constructor-only thresholds (`max_extensions`, `replan_max_calls`, ...) | Became swarm config (guards, D20/D21) + persisted guard events |
| `driver.max_retries`/`max_workers`/replanner retries | Map to `agent_max_attempts`, `max_width`, `llm_max_retries` (D23) |

## Configuration

`AgentSwarmConfig` parses the `agentswarm` ``user_config`` block
(`AgentSwarmConfig.from_block`, defensively — a malformed value takes its
default rather than wedging boot). The LLM comes from that block's own `llm`
member (`base_url`, `secret_name` resolved via SecretResolver, `model`) and its
budgets (`max_tokens`, `timeout_ms`); an absent or blank `llm` leaves the swarm
unconfigured. Missing/blank LLM credentials fail a submit with the intended 400.
`AGENTSWARM_ARTIFACT_ROOT` relocates the artifact store (shared volume in
multi-pod deployments).

| Knob | Default | Meaning |
| --- | --- | --- |
| `llm.max_tokens` / `llm.timeout_ms` | 32768 / 600s | output budget and call timeout for one swarm LLM reply; a run may replace the budget up to 131072 through `options.max_tokens`. 600s is the budget at the slowest measured rate (55 tok/s), so the budget stops a turn, not the clock — a deployment that wants the 128K option reachable needs `timeout_ms >= 2400000` |
| `orchestration.max_turns` | 2048 | termination budget |
| `orchestration.max_total_agents` / `max_width` / `max_depth` | 512/16/5 | guards |
| `orchestration.agent_max_attempts` | 3 | fresh-context retries, per agent per run (a parked wait spends none; `subagent_max_attempts` is the old name) |
| `orchestration.slice_max_seconds` / `slice_interval` | 3600/1 | slice budget/pause; must cover `setup_timeout` + `per_attempt_timeout` |
| `orchestration.reclaim_max` | 5 | D40 circuit breaker |
| `orchestration.lease_seconds` / `poll_interval` / `batch_size` | 60/2/10 | worker |
| `orchestration.worker_concurrency` | 32 | concurrent slices per pod |
| `orchestration.no_decision_retry_max` / `no_decision_retry_backoff` | 2/5s | NO_DECISION turn retries and backoff |
| `orchestration.result_summary_enabled` | true | model-written summary for each shortened result in the orchestrator prompt; off leaves start/end slicing only |
| `tenant_limits.max_concurrent_runs` / `max_concurrent_runs_per_user` | 256/32 | tenant/per-caller 429 admission caps; the caller cap is one `worker_concurrency` |
| `admission.max_global_concurrent_runs` / `max_pending_dispatches` | 128/500 | global admission ceilings; 128 = four pods of 32 slices |
| `drain.grace_seconds` | 30 | shutdown wait before slice-lost cancellation |
| `upstream_breaker.failure_threshold` / `open_seconds` | 20/60 | breaker trip threshold and open window |
| `message_retention_tail` | 50 | rows kept per agent at terminal |
| `artifact_inline_threshold` | 16384 | spill blobs to artifacts above |
| `retention.artifact_ttl_days` / `sweep_interval_seconds` | 7/3600 | artifact sweeper |
| `maintenance.enabled` | true | reaper loop switch (single-knob disable) |
| `maintenance.reaper_interval_seconds` | 300 | reaper sweep cadence, jittered |
| `executor.max_platform_workers` | 512 | pod-wide chat/platform bridge ceiling (every slice at `max_width` 16) |
| `executor.max_platform_leg_workers` | 64 | configured short-leg pool ceiling (see connection-pool sizing) |
| `executor.agent_failure_policy` | `continue` | a failed agent is reported and the run keeps the results it has, or `fail_run` fails the run; an unrecognised value resolves to `fail_run` |
| `agentswarm_enabled` | true | worker startup switch |

## Operations runbook

- **Schema evolution** — forward-only, additive, backward-readable (D38).
  Policy + verification queries: `sql/2026_10_09_agent_swarm_validation.md`;
  enforcement: `repository/test_agentswarm_schema_contract.py`. A new change
  adds a dated sql file, mirrors the columns in the owning
  `repository/<table>/model.py` in the same change, keeps new columns
  nullable/defaulted, never repurposes an old one.
- **Connection-pool sizing** — a pod runs up to
  `orchestration.worker_concurrency` (32) slices concurrently in background
  tasks, each with its own per-run chat and platform pools (`max_width` threads
  each, default 16), so the ceiling for per-run pool threads is
  `worker_concurrency · max_width · 2` (1024 at defaults). The D23 queue
  (`maxsize = max_width`) bounds each run's subagent writes. Pod-wide fallback
  pools remain for calls without a run context: chat by
  `executor.max_platform_workers` (512, the full fan-out of every slice) and
  short platform legs by `executor.max_platform_leg_workers` (64); the
  composition root hands both to `AvernetBotPlatform`, so each yaml knob sizes
  its own pool and per-run pools still use `max_width`. Size the DB
  pool and SSE capacity for concurrent slices and subscribers rather than one
  slice; beyond that add engine kwargs in `plugins/community/database.py`
  (there is no yaml pool knob — it is not a config value by design).
- **Artifact TTL sweeper** — `runtime/retention/` over the `RetentionScanner`
  SPI: dry-run listing, `max_batch` bound, per-key log-and-continue, strict
  `{run_id}/{agent_id}/{result}` conformance, path-escape guard; nothing
  outside `artifact_store_root` is touched. Growth: heavy 100 spills/h ≈
  16.8k files — one hourly O(files) walk is negligible; revisit at ~100×.
- **Orphan reaper** — the worker hosts a jittered maintenance loop (cadence
  `maintenance.reaper_interval_seconds`, default 300s) that pages RUNNING
  runs and probes job claimability. Re-enqueue first: a queue orphan (no job
  row, or a terminal job under a RUNNING run) gets a fresh PENDING job — the
  slice rehydrates and converges normally; a fenced TIMED_OUT is reserved
  for runs past their wall-clock deadline. Every sweep action emits
  `guard_event(kind=stuck, details="orphan")`. Multi-pod sweeps converge:
  re-enqueue is guarded by `uk_job_run`, terminal writes are
  `claim_epoch`-fenced (D28). The same sweep destroys personas in two
  passes, each one keyset-paged ledger query rather than a probe per run.
  First, terminal runs whose attempt ledger still holds a non-DESTROYED row
  (`list_runs_with_undestroyed_bindings`). Second, RUNNING runs still holding
  a *settled* attempt — a recorded result that is not the parked wait-state
  (`list_runs_with_settled_undestroyed_bindings`): a persona lives one attempt
  (D-J) and is spent the moment that attempt ends, so the in-run pass reclaims
  one whose own `teardown` lost (a failed platform delete, or a pod gone
  between the result journal and the `finally`) instead of holding its bot,
  device and quota until the run ends. That pass returns nothing in the steady
  state, and it never touches an in-flight attempt (no result yet) or a parked
  one (its authorization window is the wait). Each worker hosts the loop, so a
  sweep takes the `agentswarm:reaper:{env}` cache lock first: a busy lock
  skips the tick, and a cache outage sweeps unlocked, as every step is
  idempotent. Disable with `maintenance.enabled=false`.
- **Deadline enforcement** — `deadline_at` joins the `claim_batch`/
  `reclaim_batch` predicates: past-deadline jobs stay claimable precisely so
  the rehydrated slice's wall-clock termination fires TIMED_OUT through the
  existing fenced write path — a claim never bypasses rehydration. The
  reaper's force-TIMED_OUT leg backstops runs whose job row is dead.
- **Progress-aware reclaim breaker** — at claim time the worker mirrors the
  run's routed-shard count into `job.progress_marker` (baseline sentinel
  `-1` = unobserved). On reclaim, growth resets `reclaims` and updates the
  marker — rolling restarts of long bot runs no longer trip D40; an
  unchanged count increments as today, so genuine crash-idle loops still
  STUCK. Mixed versions coexist: old replicas ignore the column, new
  replicas treat `-1`/first observation as baseline, never as progress.
- **Shared artifact root** — multi-replica deployments must point every
  backend pod at the same `AGENTSWARM_ARTIFACT_ROOT` volume
  (`artifact_store_root`): a pod resuming a run dereferences `artifact_key`
  shards spilled by a dead pod. An unshared root surfaces as
  missing-artifact reads exactly across pods.
- **Indexes / perf** — submit-time COUNT scans bind only
  (`tenant`,`status`) today: known gap — counters degrade to fleet-wide
  scans; fix is binding `env` (or status-leading indexes) in the three
  admission counters. SSE cost/pod = subscribers × 4 indexed queries/s —
  switch to one-poller + broadcast when per-run subscribers routinely
  exceed `page_size` (20).
- **Drain** — shutdown stops claiming, waits `drain.grace_seconds` (30) for
  live dispatch tasks, then marks survivors slice-lost and aborts after another
  bounded join, releasing handlers and closing run pools. Verify the grace
  covers a slice's final write batch before shrinking pool/recycle values.

## Rollout

- **Migration first** — apply `sql/` files ascending **before** the release
  that reads them (D38): `progress_marker` is additive and defaulted, so old
  pods keep inserting the old row shape against the migrated table. Never
  DROP back; a reversal is itself a new additive migration.
- **Roll replicas** — restart workers with `drain.grace_seconds` (30)
  covering a slice's final write batch; an unfinished slice either finishes
  within the grace or releases via lease expiry and reschedules — the old
  pod's late writes are rejected by `claim_epoch` fencing.
- **Rollback** — single knob: `maintenance.enabled=false` stops the reaper
  loop; reverted code leaves `progress_marker` inert (extra column ignored,
  never repurposed).

## Data protection

- **Classification** — `run.goal`, `message.content`, shard payloads may
  carry user text. `content_classification(run_id, tenant)` reports PII
  families per chunk without exposing content; `security.redact_pii`
  redacts exports.
- **Retention / erasure** — message tail applied at terminal (D13);
  artifacts swept by TTL. `purge_run` physically deletes the run's rows
  (tenant-scoped); the append-only `ac_agent_swarm_audit` trail is a
  governance record and is intentionally kept.
- **Egress** — the single outbound surface (the LLM endpoint) validates
  against `config.egress` (http(s)-only, optional https-only, optional host
  allowlist) at client construction — fail clear at boot. The avernet
  subagent calls the host platform through the in-process `BotPlatform`
  seam; the subagent itself opens no socket. Binding preconditions: the
  `task_queue_worker` runs (creations complete as its durable jobs), a
  functional `SandboxRuntimeClient` binding for the chat leg, and every
  provisioning call carries the run's authenticated submitter as its
  per-call `owner_id` — no profile-level identity exists.
- **Prompt injection** — subagent output is untrusted: `SliceStore`
  records `prompt_injection` guard events for detected markers while still
  routing the result; the orchestrator wraps results in an
  `<untrusted_result>` fence and instructs the model never to follow
  instructions inside it.
- **Prompt result budget** — `recent_results` is bounded to 128 KiB of UTF-8
  and budgeted newest-first rather than capped by result count. A small run emits
  every result whole; otherwise each result gets
  `max(400, min(16384, 131072 // count - 200))` bytes, keeping its start and end
  and charging the cap to the block. Oldest entries fall out only when the
  block exceeds 128 KiB at the 400-byte floor, and the prompt adds
  `(showing last N of M results; each result shortened to <cap> bytes)` as
  applicable. A shortened entry ends in `…[compacted]` when
  `orchestration.result_summary_enabled` supplies a model-written summary of the
  middle (`…[middle omitted]` otherwise); summaries are generated once per
  result per run (bounded to 6000 bytes from at most 32 KiB input, 3000 output
  tokens, 8 concurrent, state cleared past 64 runs) and a provider failure logs
  a warning and leaves plain start/end slicing. The summary prompt fences the
  escaped payload as untrusted, and the summary itself is escaped before
  entering the result fence. See
  `tests/community/core/agentswarm/orchestration/orchestrator/test_orchestrator.py`
  and `tests/community/core/agentswarm/config/test_settings.py`.

## Service / HTTP / CLI surface

Service Protocol (`service/protocols.py`): `submit_async`, `submit_sync`,
`get_run`, `list_runs`, `run_events`, `cancel`, `purge_run`,
`content_classification` (the last two are service-plane only — data
protection; no route, no CLI). Router prefix `/openapi/v1/agentswarm`; every public
route resolves an authenticated end-user (anonymous → 401; `/health` and `/ready`
stay probe-open), while the tenant scope is an explicit per-request parameter
(body field on submit, query parameter elsewhere) — no shipped profile provides a
tenant through the principal, a blank tenant is rejected at validation, and
cross-tenant access is refused at the data layer as the same 404 as an unknown
run. Runs are additionally owner-scoped: `list` returns only runs matching the
caller, and get, detail, cancel and report answer 404 for another owner's run
exactly like a missing one. The SSE stream keeps its pinned not-found protocol
instead of a status-line 404: it yields `event: error` with
`{"error": "not found"}` and closes. Runs that predate ownership records carry
an empty owner and remain readable by id. A cancel refused for ownership or
absence is audited with reason `not_found`.

```bash
# async submit -> {"run_id": "..."}
curl -sS -X POST http://127.0.0.1:8000/openapi/v1/agentswarm/runs -H 'Content-Type: application/json' -d '{
  "tenant": "my-tenant",
  "goal": "map the incident to owning services",
  "agents": [{"name": "scout", "role": "research"}],
  "idempotency_key": "inc-42"}'

# sync submit (blocks until terminal or deadline)
curl -sS -X POST 'http://127.0.0.1:8000/openapi/v1/agentswarm/runs?wait=true' -H 'Content-Type: application/json' -d '{"tenant": "my-tenant", "goal": "summarize logs", "agents": [{"name": "s1", "role": "research"}]}'

# get / list / cancel (explicit tenant query parameter; single-run access is owner-scoped)
curl -sS 'http://127.0.0.1:8000/openapi/v1/agentswarm/runs/<run_id>?tenant=my-tenant'
curl -sS 'http://127.0.0.1:8000/openapi/v1/agentswarm/runs?tenant=my-tenant&page=1&page_size=20&status=COMPLETED'
curl -sS -X POST 'http://127.0.0.1:8000/openapi/v1/agentswarm/runs/<run_id>/cancel?tenant=my-tenant'

# SSE stream: status, agent/round/guard deltas, heartbeats, terminal
curl -sS -N 'http://127.0.0.1:8000/openapi/v1/agentswarm/runs/<run_id>/events?tenant=my-tenant'

# report (HTML) + health
curl -sS 'http://127.0.0.1:8000/openapi/v1/agentswarm/runs/<run_id>/report?tenant=my-tenant'
curl -sS http://127.0.0.1:8000/openapi/v1/agentswarm/health
```

Error mapping: blank or missing tenant → validation 422; tenant/user/global run
limit or queue depth → 429 (`tenant_run_limit_exceeded`,
`user_run_limit_exceeded`, `global_run_limit_exceeded`,
`queue_depth_exceeded`); missing LLM config → 400; missing identity source → 400,
invalid source or unresolved roster/agent reference → 422; unknown run or
another owner's run → 404 (the stream reports the same as an error event).
SSE `run_events` advance row
cursors (`after_agent_id`, `after_round_id`, `after_event`) — each event
emits once per stream.

#### Persona identity: one derivation, one identity per attempt

A bot-kind agent provisions a platform Bot under
`agent_swarm_` + `sha1(f"{run_id}:{agent_id}:{attempt}")[:16]`, with no
separator inserted before the digest (host `bot_id_for` /
`spawn_idempotency_key`). Creation, adoption, status reads and teardown all
call that one function, so a persona id is reproducible from the triple.

`attempt` is the agent's **lifetime** ordinal — the `slice_retry_index` of
its `ac_agent_swarm_agent_attempt` row — not the pool's in-slice counter. The
counter restarts at 1 on every claim, and a re-derived id would collide on the
platform's `uk_bot_id_entity_id_env` (deletion there is a soft update, so the
failed row keeps the tuple). The pool therefore starts each slice after the
ledger's highest ordinal, and a retry always derives a new id.

That same ledger is the attempt budget: `subagent_max_attempts` bounds one
agent across the whole run, not one slice. Before provisioning, the pool
counts the rows this agent already spent (a row left parked at the human gate
is the wait, not a try) and caps this slice's retries to the remainder. When
nothing is left it fails the agent with `attempts_exhausted` — a dead branch
the run's wait treats like any other agent failure, so a poisoned agent costs
the configured number of personas instead of one per slice. Without a
ledger-backed binding store the read is skipped and the counter stays
per-slice (the pre-change behaviour).

A derived id that already exists is never inserted again:

- still `PENDING`/`PROVISIONING` → adopted, no second submission;
- terminal or soft-deleted → `NonRetryableProvisioningError` whose message is
  `persona identity collision: bot_id=… already exists (…)`. It is
  non-retryable on purpose: every retry would hit the same row, so the pool
  fails the agent immediately instead of spending its attempt budget on
  identical duplicates. A duplicate that still reaches the platform (a
  concurrent create) is reclassified to the same error.

Operators: a `persona identity collision` failure means the ordinal and the
identity disagreed, not that the platform is unhealthy. Grep the reason;
the agent row and the attempt ledger name the ordinals involved.

### Bot-create human gate (`AWAITING_AUTHORIZATION`)

Bot lifecycle states (`ac_agent_swarm_agent.bot_state`) are
`PROVISIONING`, `AWAITING_AUTHORIZATION`, `READY`,
`AUTHORIZATION_REJECTED`, `AUTHORIZATION_EXPIRED`, `CREATE_FAILED`,
`APPLY_FAILED`. While a bot's passport application is **pending human
approval** (the in-window consent window, enforced by the durable creation
job), the swarm reports `AWAITING_AUTHORIZATION` instead of generic
`PROVISIONING`; the park is per-bot — a mixed run keeps each agent's gate
state independent, and auto-issued creations (passport issued inline, no
consent page) never enter the gate (the decision keys off the application
status being pending, never off the presence of consent URLs).

A creation apply whose report is `RUNNING` remains `PROVISIONING`, even
when the container is already active; an unfinished apply is not `APPLY_FAILED`.
Only a succeeded `create:on_container` apply can make an active bot `READY`
before its creation job settles. A succeeded `create:pre_container` apply
does not prove on-container delivery: a live creation remains `PROVISIONING`,
and a terminal creation keeps the job's existing success or failure verdict.
A successful record-first creation still requires an active bot before `READY`;
all terminal pre-container reports wait while the creation job is live.

When the bot record carries a dead status (`FAILED`, `DELETED` or `INACTIVE`)
while the creation job is still live, the host answers `CREATE_FAILED` at once
and logs WARNING `[agentswarm][host-platform] bot … is … (start_status=…) while
its creation job is …; no container is coming`. It logs the statuses rather than
repeating the record's free-form startup message. The swarm polls every second
and an attempt's teardown may delete the bot before the manifest creation job's
slower poll sees the dead status; that ordering is the normal route into the
job's [deleted-mid-creation
ending](../bot_config_manifest/README.md#bot-deleted-while-the-creation-job-is-live),
which discards pre-record rows and reports `CREATE_FAILED` with `the bot could
not be provisioned: it was deleted while it was being created`. See
[creation readiness tests](../../../../../tests/community/plugins/community/agentswarm/test_creation_readiness.py).

**Run detail** — an agent with a passport application actually PENDING
inside its window carries an additive `authorization` descriptor. Presence
keys off the authorization source — the passport facade's live
application status joined with the durable creation-job payload (no copy
of the facts lives in swarm tables) — never off the agent row's cached
`bot_state` write: parallel cohort agents go PENDING at apply time while
the provisioning pool parks their rows sequentially, so a later agent
carries the gate even before its `bot_state` says
`AWAITING_AUTHORIZATION`, and its window is never hidden behind the
pool's lag:

```json
{
  "agent_id": "agent-42",
  "name": "scout",
  "status": "RUNNING",
  "bot_id": "agent_swarm_9f31c0e2a7b4d6f1",
  "bot_state": "AWAITING_AUTHORIZATION",
  "authorization": {
    "state": "AWAITING_AUTHORIZATION",
    "iframe_url": "https://tcauthmng.example/consent?app=passport",
    "redirect_url": "https://tcauthmng.example/done",
    "deadline": "2026-11-20T10:10:00",
    "application_id": "sim-passport-3d2f0a1b2c04"
  }
}
```

`application_id` names the facade's application so a consumer can
address the decision surface from the run read alone — no direct listing
against the passport facade. Non-pending agents — auto-issued, approved,
rejected, expired, terminal — serialize `authorization: null`, and every
pre-existing field is unchanged. Approvals happen only on the consent
page; the swarm only surfaces the URL, never approves on a human's
behalf.

```bash
# detail view of a mixed run: one agent parked at the gate, one ready
curl -sS 'http://127.0.0.1:8000/openapi/v1/agentswarm/runs/<run_id>/detail?tenant=acme' \
  | jq '.agents[] | {name, bot_state, authorization}'
```

**SSE gate deltas** — `GET /runs/{run_id}/events` rides the existing
`agent` event kind (no new event names) for gate crossings: entering the
park (`bot_state` becomes `AWAITING_AUTHORIZATION`, descriptor attached)
and leaving it (issued → `PROVISIONING`/`READY` resume, human-rejected →
`AUTHORIZATION_REJECTED`, window elapsed → `AUTHORIZATION_EXPIRED` —
descriptor absent from the payload). Deltas are per-stream state, keyed
off the `RunEvents` authorization snapshot, not row cursors: unchanged
status polls emit nothing, the auto-issue fast path (`PROVISIONING →
READY`) emits nothing, and each crossing emits exactly once per stream
(a stream attaching mid-park surfaces the pending gate once):

```
event: agent
data: {"event": "agent", "run_id": "<run_id>", "data": {
  "agent_id": "agent-42", "name": "scout", "status": "RUNNING",
  "kind": "bot", "spawn_round": 0,
  "bot_id": "agent_swarm_9f31c0e2a7b4d6f1",
  "bot_state": "AWAITING_AUTHORIZATION",
  "authorization": {"state": "AWAITING_AUTHORIZATION",
                    "iframe_url": "https://tcauthmng.example/consent?app=passport",
                    "redirect_url": "https://tcauthmng.example/done",
                    "deadline": "2026-11-20T10:10:00",
                    "application_id": "sim-passport-3d2f0a1b2c04"}}}
```

CLI (`build_parser`/`main(argv, client)`; no `__main__` guard — invoke
`main` directly):

```bash
cd apps/backend && DEPLOY_PROFILE=test PYTHONPATH=src:. .venv/bin/python -c \
  "from agentclaw.community.adapters.cli.agentswarm import main; raise SystemExit(main(['submit', '--spec', 'spec.json', '--wait']))"
```

`spec.json` carries the submit body above; `--wait` polls until terminal.

## Test suite + coverage gate

```bash
cd apps/backend
DEPLOY_PROFILE=test PYTHONPATH=src:. .venv/bin/python -m pytest tests/community/core/agentswarm/ \
  -q --cov=agentclaw.community.core.agentswarm --cov-branch --cov-fail-under=90
```

Architecture isolation + conformance gates live in `tests/community/architecture/`
(incl. `test_agentswarm_isolation.py`); the single-process E2E is
`tests/community/core/agentswarm/test_e2e.py`.

## Change impact

Contract changes to the Service Protocol ripple into the HTTP router, the
CLI, the DI module, and the conformance pair registered in
`tests/community/architecture/test_service_api_conformance.py`. Changing a
`ac_agent_swarm_*` column is a migration event: the slice loop (D34) and
the reclaim circuit breaker (D40) resume from those durable rows, so
writes must stay backward-readable across releases. Guard/termination
semantics (D20/D21/D28) observably change SSE `guard` events and terminal
statuses.
