# Mounted RSI control

The [HTTP adapter](../../../adapters/http/rsi.py) authenticates the caller under
`/openapi/v1/rsi`. The [service](service.py) checks the configured tenant,
operator and publisher before opening any storage or runtime. The default
[composition](../../../di/modules/evolution_catalog_module.py) returns
`resource_not_found` for authenticated requests until a deployment binds
`RsiControl` with a trusted [policy](policy.py), runtime, journal and cache.
The Gateway forwards signed requests and serves the generated schema.

## Context Boundary

```yaml
purpose: "Control mounted releases, snapshots, candidate evaluations and reviewed delivery."
provides:
  - RsiControl
  - Service
  - MountRuntime
  - ReleaseStore
  - MountedRegistry
  - StrategyBotLease
  - MountedBotEvaluation
  - BotEvalBinding
  - BotEvalPair
consumes:
  - RunJournal
  - BotPlatform
  - ObjectStoragePlugin
  - GenomePromotionServiceProtocol
internal_dependencies:
  - agentclaw.community.core.bot_genome
  - agentclaw.community.core.bot_management.manifest_seam
  - agentclaw.community.core.evolution_runs
  - agentclaw.community.core.repository
  - agentclaw.community.core.task_queue.types
  - agentclaw.community.log
  - agentclaw.community.plugin_api.agentswarm.bot
  - agentclaw.community.plugin_api.object_storage
```

## Change impact

A [logical strategy version](catalog.py) can select a new immutable release by
conditional update. Runs freeze the release, inputs, Bot revision and evaluation conditions at
submission. A trusted resolver can bind an allowed repository ref before
sandbox startup. Author code executes in the sandbox.
[Appended evaluations](submissions.py) reuse the frozen candidate. [Reviews](review.py)
bind exact paired evidence, which [delivery](delivery.py) verifies again.
An execution Bot is distinct from the source identity and target Bot.
[Lease reconciliation](strategy_bots.py) retries interrupted creation and cleanup
under the scope lease. A deployment owns its template builder, credentials,
evaluation notification destination and authorized repository scope.

Run the [control tests](../../../../../../tests/community/core/evolution_runs/)
and [mounted lifecycle tests](../../../../../../tests/community/contracts/test_mount_v1_e2e_driver.py)
when changing persistence, dispatch or recovery.

## Bot runs

The [mounted Bot runner](bot_evaluation.py) selects evidence, validates the
patch against the frozen Genome, records the candidate and runs both arms.
It owns session continuity, keyword scoring, diffs and journaled results.
A deployment resolves authorized targets, validates its storage paths and
supplies a scoped pair of disposable bindings. It must verify the release
and reclaim both environments before results are published.

A Bot run without `target.allowlist` keeps the single-file strategy. A list of
canonical gene prefixes such as `persona/**`, `skills/demo/**` and `resources/**`
enables the [multi-file strategy](../../../../../../../evolution/examples/image-strategies/bot-goal-rsi).
The list limits edits. It does not filter readable text files. The strategy
bundle must support `allowed_genes`. Only existing UTF-8 text members are editable.
The exporter excludes engine configuration, shared skills and binary members.
A text member larger than 512 KiB, more than 10,000 files
or over 128 MiB of text fails the snapshot.

The owner can request `params.include_sessions` and `params.include_feedback`
separately. Both default to false. The window is 1–90 days (default 14), and
`limit` is 1–500 per source (default 50). Feedback is scoped to the current
environment, target Bot and owner. Registered parameter schemas must declare
the options used by the request.

Each keyword case accepts one `prompt` or a list of 1–16 `turns`. Each side has
a separate session per case. Keywords are checked against the final answer.
For new OpenAPI Bot runs, owner-approved delivery moves only the Genome
`draft` ref with a compare-and-swap. An unrelated existing draft or a changed
active revision blocks delivery. No live Bot is published by this operation.

## Run timeouts

Set `budget.strategy_timeout_s` on `POST /runs` as an integer number of
seconds. By default a strategy has 3,600 seconds, with an accepted range
of 180 to 10,800 seconds. Deployments can set a different default and
maximum in [MountedPolicy](policy.py). Workspace preparation and the Bot
conversation share the strategy deadline.

For a combined run, use `evaluation.timeout_s`. For an appended evaluation,
pass `timeout_s` alongside `profile_ref`. Both accept integers from 60 to
the profile's `max_timeout_s`, which defaults to the profile's `timeout_s`.
The latter is also the duration used when the caller omits the field.
This deadline bounds the evaluation stage. Per-case limits belong to the
evaluator and its comparison conditions.

Run details expose the submitted durations as `timeouts.strategy_s` and
`timeouts.evaluation_s` (zero for a strategy-only run's evaluation).
A strategy retry preserves the original durations. To change a duration,
submit a new run or supply a replacement budget on `:clone`.

## Repository snapshots and reference results

[Snapshot resolution](snapshots.py) uses an environment-scoped request and
result per run. A deployment selects the repository names and the allowed
moving ref. A full commit ID requests an exact version. The resolver must
verify ancestry and any nested repository links before publishing a result.
A request has 900 seconds to resolve. The checkpoint moves from
`snapshot_pending` to `snapshot_ready` with the entire set of pins persisted
before any sandbox is started. Recovery preserves the original deadline.
A retry after resolution and an appended evaluation reuse those pins.
A clone submitted against the moving ref resolves again.

A deployment may publish a complete reference receipt per evaluation
conditions digest. `GET /evaluation-profiles` reports the reference as
`baseline` or null. Pass its `baseline_id` for a paired repository evaluation.
The receiver must verify the exact request, repositories and registered scores,
then publish `eval/baseline-check.json` with the request and score digests.
Missing evidence cannot promote a result. The driver checks the final report's
identity again and the review binds the same receipt. Bot evaluations retain
their own case and revision semantics.

### Linked repository candidates

Each entry in `target.repos` specifies a distinct permitted name, a non-empty
relative allowlist and the same root snapshot ref. A dependency-only edit
still resolves the root's linked revision. Independently moving branches are
rejected. The [repository checks](repositories.py) preserve one patch per
changed repository in a single candidate. The diff endpoint returns the
original `diff` for one repository or a `patches` array with the repository,
base, diff and digest for each member. An appended evaluation and any
approved delivery must carry the entire verified set. A project worker must
support that set before enabling multi-repository delivery.

### Independent candidate scores

Repository profiles may advertise `mode: candidate_only` and integer `limits`
with a minimum, maximum and default for each execution option. Submit the
advertised mode explicitly in the run's evaluation or when evaluating an
existing candidate. The service freezes the effective options on submission.
Paired profiles and Bot jobs reject these options. A score-only evaluation
cannot select a baseline, create a comparison or request promotion.

The [driver](driver.py) sends the verified patches, frozen revisions, total
and execution options to the receiver. The receiver writes a final receipt
bound to the request digest, evaluator, conditions and run. The [validator](scoring.py)
requires one distinct outcome per scheduled case. A false score means a failed
test and a null score with `unscored` means no valid result. The journal stores
the final rows so later progress updates cannot change the result. Read
`raw.candidate` and the paginated cases endpoint for outcomes.
