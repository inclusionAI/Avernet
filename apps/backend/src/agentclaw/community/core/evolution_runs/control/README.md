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
  - agentclaw.community.core.content_store
  - agentclaw.community.core.evolution_runs
  - agentclaw.community.core.repository
  - agentclaw.community.core.task_queue.types
  - agentclaw.community.core.workspace
  - agentclaw.community.kernel.lifecycle
  - agentclaw.community.utils.avernet_tenant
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

[Strategy session recovery](strategy_resume.py) is scoped to a mounted
strategy slot with a fresh, verified session and a single permitted send.
After a stream disconnect, the host can reconnect to the same binding and
request `chat.resume` by session key. The adapter must confirm the run began
within the original send window (allowing 15 seconds of clock skew).
Subsequent attachments must match that run ID and start time. Only the matching terminal
event can settle the slot. An expired cache, ambiguous session or missing
identity fails closed. Recovery never sends the prompt again. The host keeps
the original deadline, cancellation checks and lease throughout recovery.
This covers a disconnected worker socket, not a lost worker process.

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

## Read Bot evidence

After run authorization, `GET /runs/{rid}/strategy-output` returns `replies`
in host call order (slot, content and error), `final_reply`, `summary`,
`candidate_id` and `report_md`. The full Bot report is read from
`output/artifacts/report.md` using the digest verified at settlement. Legacy
rows may have only a report preview. A strategy with no host calls has an
empty replies list. Sandbox agent response files are not host receipts.

`GET /evaluations/{eid}/cases/{case_id}` adds `conversation` to the score
when archived. Its `prompts`, `baseline` and `candidate` arrays are in turn
order. Missing replies have no fabricated answer. Older evaluations can
have scores only. Lists omit conversations. [Evidence storage](bot_evidence.py)
writes one object per pair at `rsi/runs/{eid}/eval/conversations/{sha256}.json`
and checks the readback before publishing the comparison. The journal binds
the digests in the pair. A missing or changed indexed object fails the detail
read. Treat these objects as restricted, apply run retention, and keep
credentials, transport metadata and session identifiers out of responses.
The same principal, operator, tenant, run owner and target checks as the run
apply. Responses use the existing redaction policy and disable caching.

## Deliver a reviewed Service Bot draft

Use the original run ID under `/openapi/v1/rsi`. The owner submits
`POST /runs/{rid}/review` with the exact candidate and evaluation IDs, a
decision and reason. After approval, `POST /runs/{rid}:apply` enqueues
[delivery](draft_jobs.py). Use an idempotency key for each write. If the
queue acknowledgement is lost, repeat the same request with the same key.
Poll `GET /runs/{rid}/delivery`. A replay of the same key reads the current
receipt for its attempt. A superseded attempt returns a conflict. The queue
carries identifiers and a review digest only.

Service Bot draft transitions are fenced updates of `ac_evolution_run.payload.delivery`
on the completed, approved run, independent of the execution deadline. No DDL
is required. The list, run, result and evaluation views share this receipt.
An appended evaluation shows the parent delivery only for the reviewed
evaluation. On first authorized access to an older approved run, import its
legacy receipt or pending request into SQL. Drain old workers before switching
writers. An old worker cannot observe the new SQL receipts.

The [editor](draft_editor.py) checks the current owner, edit permission,
publication, active and draft refs, paired evidence, patch and captured
workspace. When collaborative locking is enabled the owner must hold the
edit lock. Only evaluated edits to existing persona Markdown files, local
Skill members and eligible data resources can be written. A local Skill
is replaced as a validated package, preserving its other files. A fresh
capture must match the evaluated revision before moving the Genome draft
ref by compare-and-swap. The active ref and publication are left alone.

- `queued` and `applying` are in progress. Accept only `draft` with
  `editor_verified: true` as evidence of delivery. Open the editor to try
  the draft. The owner publishes separately.
- `failed` or `rolled_back` allows a new attempt with a fresh key after
  checking the error and correcting the cause. Re-evaluate changed inputs.
- Editor writes span multiple services. On failure only changes still
  matching the attempted writes can be restored. Inspect `recovery_required`
  manually against the evaluated diff before continuing. A legacy
  `reference_only` receipt does not attest to editor contents.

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


## Registered Bot evaluations

The [catalog](bot_catalog.py) stores owner-scoped data and declarative rules.
Use the same authenticated RSI prefix and publisher role as strategy publication.
For each collection `/bot/benchmarks` and `/bot/evaluators`, GET lists entries
and POST creates and activates a version. GET `/{name}` returns the current
`etag` and version digests. GET `/{name}/versions/{version}` reads a definition.
POST `/{name}:activate` with `{"version":"1"}` switches to an existing version.
Send a fresh `Idempotency-Key` for each logical write and `If-Match` with the
current etag for every update. Versions are immutable. Each definition is
limited to 512 KiB and each name to 100 versions.

Publish a benchmark with 1–80 unique case IDs and 1–16 turns per case.
References, when supplied, have one answer per turn. Use the
[MT-Bench converter](../../../../../../../evolution/scripts/README.md#mt-bench)
for the public set. For a small trial, POST the following to `/bot/benchmarks`.

```json
{"name":"memory","version":"1","cases":[{"case_id":"a","turns":["Remember 13.","What number?"],"keywords":["13"]}]}
```

POST an evaluator to `/bot/evaluators`. A rule of `{"kind":"keywords"}`
uses the last answer and requires keywords for every case. The
[conversation judge](bot_judge.py) scores the entire conversation once per
side using the server's approved model. It receives the rubric, turns and
optional references without the arm name. Each score is an integer from
1 to 10. Invalid replies or timeouts get one retry, then remain unknown.

```json
{"name":"quality","version":"1","rule":{"kind":"llm_judge","model":"<admitted-model>","rubric":"Check correctness and use of prior turns.","pass_score":7}}
```

Use the following `evaluation` value for a Bot run or add `candidate_id`
when appending an evaluation. A bare name resolves to its active version at
submission. The journal pins both versions, cases, rule and protocol for
retries. A registered evaluator cannot upload executable code or select an
endpoint. Only explicitly trusted condition digests qualify for draft review.

```json
{"profile_ref":"bot-registered@1.0.0","benchmark_ref":"memory@1","evaluator_ref":"quality@1","mode":"paired","timeout_s":86400}
```

One pair serves all cases. Each case opens a fresh session on each side.
Progress includes only finished pairs until both environments retire.
Read `GET /evaluations/{eid}` for pinned references and paired means,
and `GET /evaluations/{eid}/cases` for scores and reasons. Unknown pairs
are excluded from both means and block review. The resulting score uses
this rubric and the whole dialogue. It is not the official FastChat metric.
