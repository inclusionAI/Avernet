# Mounted RSI control

The [HTTP adapter](../../../adapters/http/rsi.py) authenticates the caller under
`/openapi/v1/rsi`. The [service](service.py) checks the configured tenant,
caller role and operation before opening storage or runtime. The default
[composition](../../../di/modules/evolution_catalog_module.py) returns
`resource_not_found` for authenticated requests until a deployment binds
`RsiControl` with a trusted [policy](policy.py), runtime, journal and cache.
The Gateway forwards signed requests and serves the generated schema.

## Standard task configuration

With the mounted control enabled, read `GET /task-templates/{kind}` for
`bot` or the host-provided `aicoding` template. Set `config_version` to 1 and
use `target`, `strategy`, `inputs`, `evaluation`, `budget`, `early_stop` and
`delivery`. POST the JSON to `/task-config:preview` to resolve editable defaults
without scheduling work. Submit it to `/runs` with an idempotency key.
[Translation](task_config.py) runs after replay lookup. Existing unversioned
requests retain their defaults and admission checks.

Scope lists replace the template list. A single star matches inside one path
segment. A complete double-star segment matches zero or more segments.
[Published Bot assets](publication.py) are filtered before expansion and
pinned to concrete editable paths. Linked repositories use a tagged SDK rule
to keep legacy wildcard semantics intact. Strategy defaults cannot authorize
delivery. Both write options require an explicit request flag.

## Dataset registration

`GET /datasets` includes the current operator’s source rules in `sources`.
A policy value of `*` accepts a concrete branch or directory for that exact
repository. Clients send literal names to `POST /datasets`. A successful
request queues an import. Use `GET /datasets/{dataset_id}/versions` to find
ready versions and pin a dataset ID and version ID in the task inputs.
`POST /datasets/{dataset_id}/versions` imports a new snapshot using the same
source. The host checks access again when binding a version.

## Management API

[Workbench](workbench.py) reuses the same actor, tenant, ownership checks and
journal as the run endpoints. All paths below are relative to the RSI prefix.

- `GET /tasks` lists root tasks with the latest round and available capabilities.
  Follow `next_cursor` with `cursor`. Incomplete links are counted separately in
  `incomplete_chains` and never yield a partial winner. `GET /tasks/{tid}` includes
  round summaries, reusable V1 settings if present, and the winning round's receipt.
  Review the winning run ID, even when the last round differs.
- `GET /experiments/compare?ids=first,second` accepts two to ten distinct roots.
  Only aligned frozen inputs, evaluation conditions, scope, budget and complete
  results produce passed-count deltas. Otherwise inspect `differences`.
  Additional host templates appear in `capabilities.experiments`.
- `GET /task-configs` returns the latest personal versions. POST a name and
  config to create one. GET `/task-configs/{pid}/versions` for history, or POST
  a new version there with the latest etag in `If-Match`. Both writes require
  `Idempotency-Key`. Saved settings grant no execution rights. Re-submit
  through the regular preview and run endpoints.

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
  - OpenClawBotEvaluation
  - OpenClawWorkspace
  - validate_bot_workspace
  - BotEvalBinding
  - BotEvalPair
  - RuntimeDeployment
  - MountedAgentRelay
  - StrategyBotRuntime
  - ServiceDraftEditor
consumes:
  - PublicationUpgrade
  - BotPublishRepositoryProtocol
  - RunJournal
  - LLMProvider
  - BotPlatform
  - ObjectStoragePlugin
  - GenomePromotionServiceProtocol
internal_dependencies:
  - agentclaw.community.core.service_bot.errors
  - agentclaw.community.core.service_bot.repository.models
  - agentclaw.community.core.agentswarm.domain.models
  - agentclaw.community.core.bot_collaborator.models
  - agentclaw.community.core.bot_collaborator.protocols
  - agentclaw.community.core.bot_management.addressing
  - agentclaw.community.core.bot_management.errors
  - agentclaw.community.core.bot_management.owner_handoff.contracts
  - agentclaw.community.core.bot_management.owner_handoff.guard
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
  - agentclaw.community.plugin_api.agentswarm.llm
  - agentclaw.community.plugin_api.agentswarm.bot
  - agentclaw.community.plugin_api.object_storage
```

[RsiModels](model_provider.py) shares one host LLMProvider between the conversation judge
and strategy calls. The judge uses the evaluator's admitted model and EVAL attribution.
A mounted strategy needs a server-pinned model, an approved plugin with `models@1`
and an active run. [ModelRelay](model_relay.py) checks requests on the host, uses
SUBAGENT attribution and stores claims outside the sandbox. A lost claim expires
as unavailable instead of dispatching the same slot again. Model input and output
are run data. Treat the run mount and private results as sensitive.

## Change impact

A [logical strategy version](catalog.py) can select a new immutable release by
conditional update. Runs freeze the release, inputs, Bot revision and evaluation conditions at
submission. Deployments may implement `RuntimeDigest.runtime_digest(fallback)`
to select the host SDK separately. Older runtimes use `MountRuntime.pin`.
An error from an installed resolver never falls back to an older pin.
The deprecated `bot_review_conditions` constructor argument grants no approval.
Only registered approval profiles authorize Bot delivery.

The base journal still supports single rounds. Automatic rounds require
`RoundJournal.complete_and_enqueue`. If that capability disappears mid-run,
the completed result is retained with `stopped:journal_unavailable`.
Without `DraftJournal.record_delivery`, legacy receipts remain readable and
new draft writes are disabled until the fenced journal is available.

A trusted resolver can bind an allowed repository ref before
sandbox startup. Author code executes in the sandbox.
[Appended evaluations](submissions.py) reuse the frozen candidate. [Reviews](review.py)
bind exact paired evidence, which [delivery](delivery.py) verifies again.
An execution Bot is distinct from the source identity and target Bot.
[Lease reconciliation](strategy_bots.py) retries interrupted creation and cleanup
under the scope lease. A deployment owns its template builder, credentials,
evaluation notification destination and authorized repository scope.

[Strategy session recovery](strategy_resume.py) is scoped to a mounted
strategy slot with a fresh, verified session and one initial prompt.
After a stream disconnect or empty reply, the host can reconnect to the same binding and
request `chat.resume` by session key. The adapter must confirm the run began
within the original send window (allowing 15 seconds of clock skew).
Subsequent attachments must match that run ID and start time. Ignore partial
events. If the confirmed run ends without text, request the latest message
from the same session with `chat.history`. Accept only a stopped assistant
reply dated at or after the run start, with matching identifiers when present
and no tool call. Never search past a newer turn. Allow up to seven checks
15 seconds apart for persistence, subject to the original deadline.
An expired cache, ambiguous session or missing identity fails closed.
Recovery never sends the prompt again. The host keeps
the original deadline, cancellation checks and lease throughout recovery.
### Backend restarts

For new mounted API runs the [driver](driver.py) records a launch intent and
the resulting sandbox identity outside the plugin output directory. Reuse a
confirmed launch. Evaluation forks use a separate immutable receipt with
the first dispatch deadline and request hash. If only the intent exists, wait
for the original receipt under the run deadline. Do not issue a second create.
A non-atomic run store cannot safely resume an uncertain pending launch.

[Execution leases](../recovery.py) use the run journal fence. The owner renews
every 15 seconds. A successor can claim a released lease or take over after
90 seconds without renewal. A stale writer cannot advance the SQL cursor.
Cancellation and the existing deadlines still apply. The dispatch query also
checks for running mounts outside the recent history page.

A recoverable strategy slot persists the session, binding, digest and send
time before dispatch. A replacement worker can reattach to the verified
session or use the completed receipt. Do not resend an uncertain prompt.
The slot fixes one absolute work deadline before preparation: the run deadline
minus a 90-second settlement reserve for prompt slots, or minus 10 seconds and
capped at 600 seconds from claim for ordinary Bot slots. Preparation, the first
exchange and verified reattachment consume that same deadline; a prior marker
can only shorten it, and a legacy non-prompt send proof caps it at its send
time plus 600 seconds. Exhausted budget raises `strategy_deadline` before any
new work starts. A reply still being committed by the live lease owner is
waited out without starting new work; a non-recoverable or non-reattachable
prior becomes `strategy_delivery_uncertain` after a 5-second result grace past
its deadline. The first evaluation claim pins an absolute execution deadline
bounded by the configured run deadline. A restart consumes this budget and
cannot extend it. The built-in keyword profile allows up to 16200 seconds per
evaluation. Direct provider requests without a remote handle can finish during
a short shutdown drain. An unknown result still expires under its original
claim. Dispatcher shutdown marks active evaluation leases before cancelling
their tasks so an adapter can distinguish rollover shutdown from an ordinary
task timeout and preserve live environments accordingly.

[Bot evaluation](bot_evaluation.py) saves private content by hash and commits
the hash under the lease. Check the run, conditions, revisions and patch
before restoring prior turns, grades and outcomes. On a verified replacement
device, replay a complete saved transcript locally for scoring. Start a partial
case in a fresh session and isolate its message receipts from the old attempt.
An unverified binding is never a valid replacement. A sealed SQL completion
can repair a missing result marker without creating an environment. External
repository evaluations keep their existing pinned requests and polling rules.

Drain legacy workers before switching writers. Started slots and evaluations
without recovery metadata cannot be safely reconstructed. Retain private
checkpoints with their run. Do not reset deadlines or reopen terminal runs.

Run the [control tests](../../../../../../tests/community/core/evolution_runs/)
and [mounted lifecycle tests](../../../../../../tests/community/contracts/test_mount_v1_e2e_driver.py)
when changing persistence, dispatch or recovery.

## Versioned file datasets

With a deployment-provided allowlist of (repository, ref, path) triples,
[dataset control](datasets.py) exposes the following owner-scoped operations
beneath the mounted API. Writes require an Idempotency-Key.

- POST /datasets accepts a name and a source object with kind `git`,
  approved HTTPS clone URL or legacy alias, branch `ref` and repository-relative directory `path`.
  Refresh keeps the branch and directory. Earlier stored sources without
  a path use `tasks`. It schedules an initial version and returns
  HTTP 202 with dataset_id, version_id and a Location to poll.
- GET /datasets and GET /datasets/{dataset_id} return definitions.
  POST /datasets/{dataset_id}/versions with an empty body requests a fresh
  snapshot. A new idempotency key creates a new import attempt.
- GET /datasets/{dataset_id}/versions lists attempts. GET on a specific
  version returns pending, expired, failed or ready. Only a matching trusted
  receipt supplies archive_sha, index_sha256 and file_count. Older versions
  retain task_count and their original task index.
- POST /runs accepts an optional dataset object containing exactly dataset_id
  and version_id for a repository strategy declaring `dataset.files@1` or
  `experience.tasks@1`. A file strategy must bind a version. Its file names are
  relative to the selected directory. The task adapter validates task metadata
  on read. File import does not inspect business-specific formats.
  The run and strategy-input views include the resolved version. Existing
  runs without a binding retain the legacy archive behavior. Retry retains
  frozen inputs. Clone retains the version unless explicitly replaced.

Only trusted workers can write the import queue results and shared snapshots.
The host checks the pinned index before starting a strategy. The SDK verifies
the full file inventory before exposing the mounted archive. A shared mount
is suitable only for data approved for all strategies sharing that mount.
Owner-scoped metadata does not isolate the underlying shared files.

Evaluation profiles may require exact repository revisions. A conflicting
root ref or frozen candidate is rejected with HTTP 409. Linked revisions
are checked again at the snapshot checkpoint before sandbox startup.

## Mounted execution

[RuntimeDeployment](deployed_runtime.py) packages the installed SDK, verifies
the requested protocol or template and pins the digest and directory. The
completion receipt is written after every immutable file. Each deployment
supplies its allowed strategies, namespace and release storage.
Bind new submissions to the installed SDK. For execution, pass the same
trusted release store to `approved_runtime(spec, enabled, registry=registry)`.
This verifies the pinned directory and the namespace's matching
`runtimes/<digest>.ready` receipt without republishing. Keep the immutable
files and receipt while queued jobs, retries or later rounds can use them.
Adapters without a registry can verify only their currently installed SDK.
The sandbox verifies the mounted files against the pinned digest.

[MountedAgentRelay](agent_relay.py) owns request validation, the per-run cursor
and response checks. [StrategyBotRuntime](strategy_runtime.py) verifies the
lease and binding, reserves an execution slot and persists the reply outside
the writable sandbox. An uncertain send is never repeated. Adapters supply
transport, workspace delivery, file signing and error classification.

## Bot runs

The [mounted Bot runner](bot_evaluation.py) selects evidence, validates the
patch against the frozen Genome, records the candidate and runs both arms.
It owns session continuity, keyword scoring, diffs and journaled results.
A deployment authorizes the target, provides a trusted release and stage root,
opens two disposable bindings and routes their file reads and messages.
Both bindings must be retired before the host publishes results.

A Bot run without `target.allowlist` keeps the single-file strategy for
`persona/SOUL.md`. A list of canonical gene prefixes such as `persona/**`,
`skills/demo/**` and `resources/data/**` enables the
[multi-file strategy](../../../../../../../evolution/examples/image-strategies/bot-goal-rsi).
The list replaces the default and can contain up to 64 rules. The bundle
must support `allowed_genes`. A cumulative patch may edit up to 32 existing
UTF-8 documents within the frozen rules, subject to Genome policy and pins.
The generic snapshot can expose other text as context. The OpenClaw runner
filters document bytes before writing the snapshot and keeps the complete
text digest inventory for revision checks. Engine configuration, shared skills
and binary members are excluded. A text member larger than 512 KiB, more than
10,000 files or over 128 MiB of text fails the snapshot.

### OpenClaw evaluation workspace

[OpenClawBotEvaluation](bot_evaluation.py) uses the same [document mapping](bot_workspace.py)
for snapshot selection and patch admission. An explicit scope exposes only
selected persona documents, local Skill documents and resources under `data/`.
Skill and resource formats are Markdown, plain text, reStructuredText, CSV,
TSV, JSON, JSON Lines and YAML. Hidden paths and scripts are excluded.
The [strategy workspace check](strategy_bots.py) binds the single `genome.zip`
archive to the frozen rules before transfer.

Use `OpenClawWorkspace(release, staging_root).staged(old, new)` as an async
context manager around both rollouts. It checks the frozen files, preserves
the platform appendix in `AGENTS.md`, copies the release, replaces the selected
documents and verifies both trees. Missing, ambiguous or symlinked write targets
fail the evaluation. Call `verify_runtime` with each binding's logical file reader.
Pool Skills must match both the stored package and the active path. Cleanup waits
for outstanding filesystem work on cancellation and removes only the owned stage.
The [workspace tests](../../../../../../tests/community/core/evolution_runs/test_bot_workspace.py)
run without an external device.

### Repeat evolution from a publication

With a publication resolver, each submission binds the successful publication
ID and version, the existing upgrade draft ID (if any), both Genome refs and
a separate capture of the editor. The strategy sees published bytes only for
supported documents in scope that have an editable counterpart. A draft-only
file or a policy-pinned document is excluded. If a requested scope has no such document, submission fails
closed. Capturing content-addressed revisions never moves a ref.

Local files absent from the published workspace are never strategy inputs
or write targets. They stay in the captured editor revision, so a later
addition or edit still triggers the whole-draft guard. A scope with no
published target returns `no_published_documents`.

A draft must match the current publication across all shared editable documents
or match a verified RSI candidate that started from a clean publication.
The whole-draft check does not expand the strategy's read or write scope.
An older merged draft can contain manual work, so restore or publish it first.
An unchanged, unpublished RSI candidate does not require a reset. Submission checks
the full editor revision against the prior verified delivery for this Bot,
publication and draft. If the user edited it, even outside the requested scope,
submission fails with `draft_edit_conflict` (HTTP 409). The owner can restore
the draft to the published version or publish the edits and start again.
The server never performs either action on the owner's behalf.

The worker rechecks the publication, permissions, editor capture and refs
before writing. A new draft created by this job is pinned across retries.
Only the approved, passing candidate is delivered. Its revision becomes the
draft ref directly. Within the authorized scope, a previous edit omitted by
this winner returns to its published value. Outside that scope the editor
is unchanged. An intervening edit stops delivery.
Failed writes are compensated from the original draft while the guards hold.
A competing edit stops compensation and requires manual recovery. Publishing
the result remains a separate owner action.

### Experience selection

Optionally set `params.include_candidates` to true for a paired Bot run with
a strategy declaring `experience.candidates@1`. The host freezes sanitized
prior changes and candidate scores at submission. The strategy reads them
through `await ctx.experience.candidates(limit=5)`. These observations cannot
select a starting revision. The switch defaults to false.

```json
{
  "params": {
    "goal": "Ask for missing details before diagnosing a problem",
    "include_candidates": true,
    "candidate_history": {"selection": "best_and_recent", "days": 30, "limit": 5}
  }
}
```

The example shows the defaults. The host examines up to 1,000 recent runs
in the Bot scope. Only completed, comparable results for the same tenant,
environment, owner, Bot, document scope and evaluation conditions qualify.
Choose 1–90 days and 1–10 records. `recent` follows creation order, `best`
ranks by the paired gate and score, and `best_and_recent` places the winner
first. For `explicit`, supply a unique ordered `candidate_ids` list within
the limit. An unavailable ID fails the request. With automatic selection,
an empty history is valid. Retries and subsequent rounds use the same
snapshot. A clone makes a fresh selection.


The owner can request `params.include_sessions` and `params.include_feedback`
separately. Both default to false. The window is 1–90 days (default 14), and
`limit` is 1–500 per source (default 50). Feedback is scoped to the current
environment, target Bot and current owner. Web records use the stable
`bot_id:entity_id` address, which can differ from `bot_id:owner_id` after a
handoff. Both addresses and the legacy bare `bot_id` share one time window
and result limit. Only feedback authored by the current owner is included.
Declare the two switches in registered strategies. Existing Bot registrations
with switches may also set the window when a source is enabled. The host
validates both bounds.

```json
{
  "params": {
    "goal": "Ask for the missing incident time before diagnosing",
    "include_sessions": true,
    "include_feedback": true,
    "days": 14,
    "limit": 50
  }
}
```

### Self-service Bot runs

With dynamic targets, temporary Bots, a trusted Bot template and an approved
shared `self_service_bot_profile` enabled, authenticated owners in the configured
tenant can send `POST /openapi/v1/rsi/runs` with an `Idempotency-Key` and this body.

```json
{"target":{"kind":"bot","bot_id":"my-bot"}}
```

The service defaults to one strategy and evaluation round, the shared profile,
a role-preserving accuracy goal and edits to `persona/AGENTS.md`. History and
feedback are opt-in. A bare ID uses the caller's entity for this path.
[Live authorization](bot_access.py) checks the unique editable OpenClaw
service Bot, its owner and explicit address restrictions. The worker rechecks
the source identity before using the target's existing credentials through
the platform identity service to create an isolated temporary child.
The target needs an eligible identity and a published baseline for evaluation.

Owners can review their own final selection and request guarded draft delivery.
For non-operators, `self_service_max_active_runs` defaults to three queued or
running jobs per owner. The service checks capacity under the owner write
lock after replaying idempotent requests. A full queue returns HTTP 409.
The run list skips Bots that are in handoff or no longer eligible.
Repository runs, uploads, custom releases and profile administration retain
their existing operator or publisher requirements. Operators can still use
`bot_strategy_sources` with an explicit strategy and an owned source.
Outside self-service, bare IDs require a unique explicit binding and authorized
admins can target full addresses. Only owners can include history or deliver drafts.

The [experience dataset](experience_dataset.py) freezes at first staging.
For dynamic targets, pass the same [MountedRegistry](registry.py) used by
the API as `snapshot_store` to [ApiMountDriver](driver.py), or supply a mount
bridge implementing [SnapshotStore](experience_dataset.py). The registry
uses atomic create-if-absent and reads the winner after concurrent writes.
Storage errors must raise. Only a missing object reads as `None`.

Static operator loops started on older bridges keep per-run export for
successors and retries, even after an upgrade. New loops on an atomic store
freeze their history. An existing snapshot, manifest or retry pin prevents
fallback. Self-service never falls back. Runs without history require no
snapshot capability.

Sessions contain bounded
turn previews, not observation trees. Feedback comes from the owner's own
submissions. Common secrets and personal identifiers are masked on a best-effort
basis. Treat remaining text as private, untrusted input. The strategy reads
`ctx.experience.sessions()` and `ctx.experience.feedback()` with the selected
window. Prior evaluator feedback stays separate in `ctx.evaluation`.
Successors and retries reuse frozen snapshots. If the first round ended
before capture, its retry can take the first snapshot. Missing evidence for
a successor or pinned retry returns HTTP 409 before queueing. Cloning starts
a new history window.
`GET /runs/{rid}/strategy-input` returns an `experience` summary with root ID,
counts and digest after capture. It does not return the conversation text.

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

The [service editor](service_draft_editor.py) reuses only a unique upgrade
draft linked to the evaluated publication. Creating that draft requires a
restart. A fresh queue attempt rechecks the release and live editor before
writing. Failed restarts may leave a draft for inspection. Compensation
does not delete publications or move the active Genome reference.

The [editor](draft_editor.py) checks the current owner, edit permission,
publication, active and draft refs, paired evidence, patch and captured
workspace. Edit permission is required for every delivery (`owner_required`
otherwise); when the edit-lock service reports `need_lock`, the owner must
hold the edit lock, or delivery fails with `edit_lock_required` before a
draft version is created. Only evaluated edits to existing persona Markdown files, local
Skill members and eligible data resources can be written. A local Skill
is replaced as a validated package, preserving its other files. A fresh
capture must match the evaluated revision before moving the Genome draft
ref by compare-and-swap. The active ref and publication are left alone.

- `queued`, `upgrading` and `applying` are in progress. Accept only `draft` with
  `editor_verified: true` as evidence of delivery. Open the editor to try
  the draft. The owner publishes separately.
- `failed` or `rolled_back` allows a new attempt with a fresh key after
  checking the error and correcting the cause. Re-evaluate changed inputs.
- `upgrading` means the worker is preparing a publication draft or waiting
  for the editor to restart. No candidate files have been written. A transient
  read failure, an expired lock or queue expiry at this stage is retryable
  with a fresh key. A retry rechecks the draft and its parent before reuse.
  A changed publication or conflicting editor content needs inspection.
- `applying` starts immediately before the first editor write. An interrupted
  worker may already have written files. Older `applying` receipts retain
  this conservative interpretation during an upgrade.
- Editor writes span multiple services. On failure only changes still
  matching the attempted writes can be restored. Inspect `recovery_required`
  manually against the evaluated diff before continuing. A legacy
  `reference_only` receipt does not attest to editor contents.

## Bot execution policy

A Bot prompt or bundle registration can provide partial `run_defaults` under
`budget`, `evaluation`, `early_stop` and the `delivery.min_passed_gain` and `delivery.min_judge_gain` thresholds.
Defaults cannot authorize writes. A new Bot run resolves each field in order from the
host defaults, registered defaults and the explicit run request. Read
`bot_policy` on the strategy-input view for the frozen values. A restart or
retry uses the saved budgets. A new evaluation can override its own limits.
These settings do not change the approved cases or grading rubric.

| Run field | Default | Bounds |
| --- | --- | --- |
| `budget.max_rounds` | 1 | 1–10, multi-round requires evaluation feedback |
| `early_stop.consecutive_no_change` | 2 | 1–10 consecutive completed Bot rounds without a candidate |
| `early_stop.stop_on_all_passed` | true | Boolean, stop once every case passes |
| `delivery.min_passed_gain` | 1 | 1–10000 additional passing cases |
| `delivery.min_judge_gain` | 0.5 | Greater than 0 and at most 9 points on the 1–10 scale |
| `budget.max_strategy_wakeups` | 1 | 0–3 per strategy slot |
| `budget.strategy_idle_timeout_s` | 120 | 30–600 |
| `budget.output_retry_count` | 1 | 0–3 format repairs in a supporting strategy |
| `evaluation.case_timeout_s` | 1200 | 30–3600 per inference turn |
| `evaluation.case_max_retries` | 1 | 0–3 confirmed provider timeouts per case and arm |
| `evaluation.empty_answer_max_retries` | 1 | 0–3 confirmed empty answers per case and arm |
| `evaluation.judge_timeout_s` | 90 | 10–600 |
| `evaluation.judge_max_retries` | 1 | 0–3 additional calls on the same transcript |

Wakeups require a verified idle session. Format repair uses another agent
slot and shares the strategy deadline. Registered bundles own their own parser
and must declare the repair parameter to use it. Updating a default never
rewrites a pinned bundle. A lost send acknowledgement only permits reading
the original message. A valid low score is final. The evaluation deadline
bounds all retries. The host controls heartbeats and leases.

Only the owner can opt into `delivery.auto_apply_best_to_draft` on a new
evaluated Bot run. It defaults to false and is never inherited by a clone,
retry or evaluation-only fork. Hosts using the draft reconciler re-read the
settled chain, verify the winning PASS against the approved profile, and
enqueue the normal guarded draft job. A cancellation or incomplete result
holds delivery. Read `auto_draft` on the final run and `delivery_status` on
the selected run. Submission to the queue does not imply draft acceptance.
No official version is published.

## Run timeouts

Set `budget.strategy_timeout_s` on `POST /runs` as an integer number of
seconds. By default a strategy has 3,600 seconds, with an accepted range
of 180 to 10,800 seconds. Deployments can set a different default and
maximum in [MountedPolicy](policy.py). Workspace preparation and the Bot
conversation share the strategy deadline.

For temporary repository prompt Bots with a verified session adapter, `budget.max_strategy_wakeups` is an integer
from 0 to 3, default 1. Zero disables follow-ups. After 120 seconds of inactivity,
the slot owner can send `继续完成上述任务` in the same session if the last turn
stopped or yielded, no decision was delivered, observed children finished,
the history is unchanged and the adapter reports no active run. The quiet
period starts at the latest parent or child event. Missing child timestamps
prevent a follow-up. Each wakeup
shares the original deadline. A reconnect does not consume a wakeup.

The wakeup check recognizes a final JSON object with a top-level `status` of
`candidate`, `blocked`, `no_change` or `候选`. The strategy validates the full
reply. For strategies that finish with plain text, another schema or commentary
after the JSON, set `budget.max_strategy_wakeups` to `0` on creation or clone.
Otherwise a verified idle session can receive a follow-up and its next reply can
replace the original text.

A session probe has a 30-second timeout. A completed decision takes precedence
over a pending probe. Transient probe errors cannot authorize a follow-up or
cancel a running send. Binding and authorization failures still stop the run.
An active parent run or observed child work resets the inconclusive count.
While busy, the owner waits within the original deadline without sending a follow-up.
After five consecutive inconclusive observations, or when another poll would risk exceeding
the deadline, a nonempty completed reply goes back to the strategy for validation.
Truncated or nonterminal parent history prevents a wakeup but still permits
busy detection. If an optional follow-up fails, times out, exhausts its budget
or returns no text, the last nonempty reply remains available for strategy
validation. This includes a terminated or unavailable continuation during
reconnection. An unsuccessful RPC or an unknown resume reason cannot supply a
new answer or authorize a wakeup. An optional continuation with a saved reply
reserves the final 30 seconds for socket cleanup and binding verification within
the original deadline. The original send still fails without a saved reply. Cancellation,
access denial, identity mismatches and binding failures still stop the run.
With no prior reply an empty reconnect result still requires verified recovery
or idle evidence.
A lost worker cannot reclaim a started slot to send another message.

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

### Independent repository candidates

For a published repository strategy declaring `repos.readonly@1`, use
`strategy_only` and put an approved HTTPS clone URL in every
`target.repos[].repository`. Each entry has a unique SDK `name`, an independent
branch or exact commit `ref`, and a nonempty `allowlist`. The request may
narrow the deployment's URL/ref path ceiling. The controller rejects mixed
forms and validates the full receipt before checkpointing the pins. Bundle
keys use a URL digest and commit. Snapshot URLs and credentials stay outside
the SDK job. A strategy requesting task experience must bind a dataset.

The SDK and host enforce path constraints. A final-component wildcard
matches one path segment, and a trailing `/**` covers a directory tree.
The host checks actual Git text hunks against declared paths, frozen base
commits and scope. Empty file additions and deletions have no text hunks.
They still count toward the allowlist and must identify the empty Git blob.
The SDK preserves CRLF in text patches and rejects changes to an existing
file's executable bit before submission. This mode skips shared analysis
state, appended evaluation and PR delivery. A linked target omits every URL.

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
endpoint.

The conditions digest covers the resolved plan and cases. It does not
hash the host's judge prompt separately. When changing the scoring prompt,
drain in-flight evaluations first and publish a new evaluator version
before starting another comparison. Use the model ID returned by the
provider. A mismatched response model is rejected.

```json
{"profile_ref":"bot-registered@1.0.0","benchmark_ref":"memory@1","evaluator_ref":"quality@1","mode":"paired","timeout_s":86400}
```

One pair serves all cases. Each case opens a fresh session on each side.
Progress includes only finished pairs until both environments retire.
Read `GET /evaluations/{eid}` for pinned references and paired means,
and `GET /evaluations/{eid}/cases` for scores and reasons. Unknown pairs
are excluded from both means and block review. The resulting score uses
this rubric and the whole dialogue. It is not the official FastChat metric.

## Bot evaluation profiles

Use the `/openapi/v1/rsi` prefix. The built-in runtime catalog at
`GET /evaluation-profiles` is separate from the approved conditions below.
Profiles are private to the current tenant, environment and owner by default.
A host can map an exact approved registered profile ID to its publisher with
`shared_bot_profiles`. Other admitted operators may select that ID and see its
pinned references. Their run, evidence and review remain scoped to them.
Clones and evaluation retries use the pinned profile ID, publisher and timeout.
A revoked or remapped share blocks replay of that configuration.
Sharing does not grant access to the publisher's other catalog entries.
Disabling the profile prevents subsequent use and delivery. Writes
require operator and publisher access and an `Idempotency-Key`. A publisher
can approve their own profile. Each transition records the operator, time
and reason.

1. Send `POST /bot/evaluation-profiles` with `{"evaluation_id":"<completed-id>"}`
   or `{"evaluation":{...}}` using the same concrete configuration as a Bot run.
   Avernet pins the versions and computes the condition digest. The resulting
   `profile_id` starts with `bp_`. The new profile starts in `draft`.
2. List profiles with `GET /bot/evaluation-profiles` or inspect the pinned
   definition and current `etag` with `GET /bot/evaluation-profiles/{profile_id}`.
3. Send `POST /bot/evaluation-profiles/{profile_id}:transition` with the current
   `etag` in `If-Match` and `{"status":"active","reason":"Checked the cases"}`.
   Use the new tag and a new idempotency key for the next transition.
   An active profile can be referenced by `{"profile_ref":"bp_..."}` in runs
   and appended evaluations. Only mode and timeout may accompany that reference.
   Run and evaluation details expose `evaluation_profile_id` and
   `evaluation_profile_status`. Unregistered conditions report `unregistered`.
4. After inspecting the frozen inputs, transition from `active` to `approved`.
   Both inline keyword cases and registered evaluators require this approval
   for candidate review. Existing completed evaluations can use the same process.
   A change to the cases, evaluator rule, model or pinned versions requires a
   new approval. Direct configurations can still run experiments and loops.
5. Transition to `disabled` to block new submissions with these conditions,
   candidate approval and draft delivery. The draft worker checks again after
   dequeue. The scheduler preserves the current evaluation and stops with
   `stopped:profile_disabled` instead of creating another round. A queued
   successor checks again before launching a sandbox. Reactivation returns the profile to `active` and requires fresh
   approval before review.

Profile approval alone never applies a candidate. A full paired PASS and,
for a loop, selection of the winner are still required. Review the exact
candidate and evaluation, then request draft delivery separately.

## Single-evaluation feedback for repository strategies

The mounted API checks the frozen evaluation request, evaluator, candidate
patches, repository pins, conditions, expected total, unique case IDs,
attempts and final outcomes. Candidate-only receipts contain the cases.
For paired jobs, settlement waits for the final receiver heartbeat bound
to that request and checks counts against the existing report. Comparison
and promotion remain control-plane concerns. Neither feeds the analyzer.

The service constructs a candidate-only projection, validates optional analysis and
archives the result under `rsi/runs/<eid>/eval/feedback/<sha256>.json`.
The journal pins the verified digest. A changed archive is rejected.
No raw logs or trajectory files are mounted by this feature.

The 8 MiB budget applies to the encoded feedback snapshot. Oversized feedback
first loses repeated report content, then per-case Markdown, then all but
the first failed test per case. Duplicate documents and finally trailing
case details can be omitted. Check `summary.truncated`, `omitted_cases`,
`omitted_case_documents` and `omitted_failed_tests` before using detail counts.
Totals, candidate identity, evaluation scores and gate decisions remain intact.
Only names returned by the document listing are available.

- `GET /evaluations/{eid}/feedback` returns summary, root_causes, cases and
  document names. Use `?document=root-causes.json` for the compact view.
  Additional files include report.md, summary.json, cases.json, a document
  for each failed or unscored case and optional installation counts.
- `POST /runs` or clone can include `"feedback":{"evaluation_id":"<eid>"}`.
  The caller must own the completed evaluation in this environment and tenant.
  Only a registered repository plugin with `evaluation.feedback@1` can bind
  it. Repository pins and allowed paths must match. Deferred snapshots are
  checked again before sandbox dispatch. Independent targets and Bot runs
  do not consume repository feedback. Older results without a verified
  snapshot stay unavailable. No automatic latest-run lookup is performed.

A receiver may attach `diagnostics` keyed by case ID. Each entry must repeat
the selected `attempt` and candidate `outcome` (boolean or null).
Optional fields include reason_code, reason, root_cause, failure_stage,
failed_test_count, up to 20 failed_tests, diagnosis and signals. The
projection uses an allowlist and discards unsafe strings. Missing evidence
stays unknown. If optional repository diagnostics fail validation, the
archive drops that block and marks `summary.diagnostics_omitted`. Request,
score, case and installation checks still apply. The control plane makes
no model calls.

A receiver can publish `eval/analysis/root-causes.md` followed by
`eval/analysis/root-causes.json` under the evaluation prefix. Each file
is limited to 64 KiB. The JSON binds version 1, evaluation_id,
request_sha256, markdown_sha256 and groups. Each group has a category,
finding, evidence, next_check and a list of cases with case_id and attempt.
Only distinct failed cases without an explicit cause are eligible. Invalid,
missing or late analysis cannot change the score, gate or original archive.
The server builds the strategy documents from validated fields and limits
the brief to 4096 bytes. Model findings carry `source="model"` and
`status="hypothesis"`. Rules cover remaining cases. A successful retry can
enrich a later GET or run binding. The new binding pins another content
digest and leaves all previously submitted runs intact.

### Upgrading a mounted worker

Pass the submission policy's trusted profile mapping as
`MountRunLoopService(journal, evaluation_profiles=policy.profiles)` before
resuming old repository runs. For queued work, retries and running strategies
without `evaluation_total`, the worker or API freezes the count from the
original profile only when its evaluator and conditions digest still match.
A retired or changed profile yields `evaluation_profile_unavailable` before a
new sandbox starts. Restore the matching definition or submit a new run.
The worker never infers the intended sample size from a receiver report.

For paired evaluations, check the receiver before upgrading the worker.
Publish the SHA-256 digest of the exact request bytes as `request_sha256`
in the final `eval/progress.json` and a positive integer `attempt` per case.
A legacy receiver may put the digest in `eval/output/result.json` alone.
A missing case attempt then defaults to 1. Explicit mismatches, invalid
attempts and results with neither digest are rejected. Upgrade receivers
that emit neither digest first. A poll after the deadline can still settle
a complete, verified pair. Missing output or an unfinished heartbeat times out.

Paired receivers may count fully scored pairs or follow the benchmark
bridge, which counts scored candidates and treats unresolved arms as zero
in the raw full-scope delta. The count, delta and any confirmation IDs must
follow one convention. The host preserves the original report. When a
candidate is scored but its baseline is missing, the host counts only
complete pairs for the gate and excludes that case from the full-scope
delta. Either missing arm blocks promotion and selection. Candidate feedback
still reports the actual candidate outcome.

For an older API evaluation already in `eval_queued`, retain the original
host dispatch marker and request through settlement. Both paired and
candidate-only workers can recover a missing checkpoint digest. The host
checks the marker’s run ID and deadline, the exact request bytes and the
frozen evaluation inputs. A pending run saves the verified digest to its
journal without dispatching again. Receiver output cannot supply the pin
or replace an existing one. Missing markers are retried until the original
deadline. Drain evaluations before rollout if the deployment already
deletes these markers, or restore the original host records first.

The local upgrade tests simulate the strategy boundary and receiver,
then exercise HTTP retry, real paired receipt validation, gate settlement
and feedback storage. They do not deploy a worker or run a live benchmark.

Keyword approvals are now keyed by profile name, evaluator and case digest.
Two aliases can share comparison conditions without sharing approval or
disablement. Keep existing profile IDs opaque. Legacy records remain valid
for their recorded alias. A mismatched record appears as unregistered in
run history and cannot authorize review or delivery.

## Automatic repository rounds

`POST /openapi/v1/rsi/runs` accepts `budget.max_rounds` from 1 through 10
including the first run. The default is 1. A larger budget requires
`strategy_and_eval`, linked repositories, a registered strategy with
`evaluation.feedback@1` and `repos.readonly@1`, and an evaluation profile.
Each round has its own strategy and evaluation deadlines. Use a runtime
with support for the frozen `candidate_diffs_sha256` field.

New multi-round repository submissions use the [shared policy](loop_policy.py).
Read `loop_policy` on the strategy-input endpoint for either target.
Repository host defaults, strategy `run_defaults` and request fields apply
in that order. They support `budget.max_rounds`, `early_stop.consecutive_no_change`
(default 2, range 1–10), `early_stop.stop_on_all_passed` (default true),
`delivery.min_passed_gain` (default 1, range 1–10000) and
`delivery.max_regressions` (default 0, range 0–10000). Thresholds are counts.
An unconfigured single repository run retains its existing review path.

The scheduler verifies the final receipt and archives each evaluation.
A paired PASS can continue while cases remain unsolved. Blocked or
unconfirmed gates stop scheduling. A valid no-change consumes a round and
preserves the last evaluated patch and feedback. The streak resets after a
candidate. Candidate-only scoring stops on unscored-only results and never
authorizes PR delivery. No comparison or gate is passed to the next strategy.

The journal atomically completes the current run and queues one successor.
A stale scheduler cannot create a second child. The child keeps the frozen
release, runtime, input manifest, dataset, pins, permissions and profile.
Only the most recently evaluated candidate and its feedback are bound.
A later change to the archive or the candidate fails closed. A separate
manual feedback binding supplies feedback only.

Follow `next_round_run_id` in each run GET. The response also includes
`loop_root_run_id`, `round`, `max_rounds`, `prior_evaluation_run_id` and
`loop_status`. A completed run can have a queued successor. Cancel the
active run ID. Explicit retries repeat one frozen round. An appended
evaluation only scores that candidate. Neither starts a new chain.

## Best candidate in an automatic loop

Run lists, details, results and evaluation summaries expose the same
`best_candidate` for all members of the chain. Its original `run_id`,
`candidate_id`, `evaluation_id` and optional `candidate_revision` identify the
exact evidence. Each run keeps its own candidate and feedback. To inspect or
review the winner, use its run ID and its two original candidate and evaluation
IDs. Do not substitute the last run ID. No candidate means a null selection.

[Selection](selection.py) follows at most ten linked journal entries and
checks the frozen target, release and evaluation conditions. Existing runs
need no backfill. Only complete, scored evaluations qualify. Paired PASS
takes precedence over FAIL, then more passed cases, then a higher Judge mean.
The first exact tie wins. Both targets first prefer candidates meeting the
configured gain thresholds. If none qualify, the highest ranked complete
candidate remains visible for diagnosis only. The ranking does not change
successor inputs. The final transition persists the selection and
`delivery_decision`, including eligibility, a reason code and an explanation.

For a repository PR, the candidate must pass the existing gate on the full
approval profile, with complete paired results for the same cases. Relative
to both the first complete baseline and its own paired baseline, it must
meet the minimum gain and stay within the regression limit. A threshold
never relaxes the gate. Use the winning run's review endpoint. With the v1
`delivery.create_pr_after_approval` flag, an approval queues the existing PR
worker. [Recovery](auto_pr.py) rechecks the durable decision and evidence
under the owner lock. Otherwise request `:create-pr` after approval. No path
automatically merges the result.
See [Bot delivery criteria](#bot-delivery-criteria) for draft handling.

`selection_final` is true on a normally stopped chain. A running, failed,
expired or cancelled chain can show an earlier best for inspection without
opening review. An untrusted registered evaluator cannot authorize delivery.
A separate explicit evaluation remains subject to its own approval policy.
If a later round fails, expires or is cancelled, run a fresh full evaluation
of the earlier candidate via `POST /runs/{rid}/evaluations`. Review the
original run with its candidate ID and the new evaluation ID. The new
evaluation has its own journal entry and no successor. Only its own verified
PASS and complete approved evidence can authorize that decision. This does
not finalize the interrupted chain or change the automatic winner.

For a Bot, an appended evaluation reads the original candidate revision.
It verifies the source run and target, parent revision, candidate ref,
strategy provenance and canonical patch digest before starting a fresh pair.
It creates no new candidate ref for an already recorded revision. If the
strategy output has never been registered, its first evaluation records it
under the producing run. The new evaluation ID only owns the fresh evidence.
A later strategy run producing identical content cannot take ownership of
an earlier revision. Re-evaluate the original candidate instead.

## Automatic Bot rounds and failure analysis

A Bot run with `strategy_and_eval` and `budget.max_rounds` from 2 to 10
requires a strategy declaring `evaluation.feedback@1`. One round is the
default. The [judge](bot_judge.py) can return a diagnosis in its existing
score response. Invalid optional analysis leaves the grade intact. A judge
failure remains unscored. Keyword grading records the number and positions
of missing terms without sending the expected terms to the optimizer.

After paired evidence verification, [Bot feedback](bot_feedback.py) projects
only candidate outcomes into the existing feedback archive. It checks the
ordered case IDs and recomputes pass criteria from the stored scores or
matches. For questions with a reference answer, the judge withholds all
free text. A failing score produces a fixed score/threshold message and
optionally a validated diagnosis category. The archive enforces the same
rule against the frozen question when processing older judge receipts.
For questions without references, a screened model finding can include
evidence, confidence and a suggested check.

Before upgrading, stop pending rounds that depend on older Bot judge
archives with references. Re-evaluate those candidates before reusing
their feedback. Manual binding and queued dispatch reject these old archives
with `feedback_requires_reevaluation` because they may contain answer fragments.
Existing archives remain immutable. Keyword and reference-free feedback
remain reusable.

The archive does not include the prompt, reference, transcript, other arm
or gate as fields. Output text remains untrusted.
Manual feedback binding checks ownership, Bot identity, original revision
and editing scope. It supplies observations only.

In an automatic loop, the host also pins the evaluated changed files by
digest separately from the observations. Each successor checks the hash
and inherits the latest evaluated candidate. It generates a cumulative patch
against the first frozen revision, preserving draft and approval checks.
A non-regression PASS with failed cases can trigger another round.

A verified Bot strategy completion without a candidate consumes one round.
It never starts an evaluation or replaces the last feedback. The immediate
parent remains the preceding run. `prior_evaluation_run_id` points to the
last evaluated run, or is null until one exists. A candidate resets the
streak. At the configured threshold the loop ends with
`stopped:consecutive_no_change`. The round budget is always a hard limit.
Blocked, incomplete or pending confirmation results, cancellation and
errors cannot authorize an automatic write. Older runs without a frozen
`early_stop` policy keep their prior semantics.

## Bot delivery criteria

Only a complete, comparable PASS can qualify. The [Bot adapter](gain.py)
checks the paired evidence. The [shared benefit checks](loop_gain.py)
use the first complete published-version baseline across the loop and also
check each candidate against its own live paired baseline. Both comparisons
require non-decreasing pass counts and Judge means. Either `delivery.min_passed_gain`
or `delivery.min_judge_gain` must be met for each comparison. Keyword
grading requires the configured pass-count gain. Full comparisons retain both original arms.
A strategy no-change can end the loop with an earlier winner.

The final journal transition records the selection and `delivery_decision`.
Read this object on any member's detail or result for `eligible`, `reason`,
`explanation`, the winning round and the available baseline and candidate
metrics. A decision measures eligibility. Check the final `auto_draft`
receipt and the winner's guarded delivery status separately. A submission to
the queue can still be held by a conflicting draft or lost authorization.
Without owner opt-in an eligible candidate still requires manual review.
No round activates a published version.
