# Published workflow → Git commit

The [launch host](../server/contracts/workflow-launch.ts) can supply
[`resolveWorkflowLaunchCommit`](../server/services/workflow-launch-commit.ts)
as `resolveCommit`. For a stable lock or either side of a rolling launch, pass
**the selected release and the caller's transaction**. The resolver does not
select the release, authorize a Bot, enable launches, or persist admissions.
The host must isolate the tenant and repository: a deployment has no tenant,
environment or remote argument that this reader could independently verify.

The reader issues only ordinary `SELECT`s. It requires one `deploy` history row
for the workflow and deployment number, with the exact decimal-string history
ID, Pack, version, `deploy/<workflowId>/#<deployNumber>` name and original
`spec_json` bytes. It never consults Git, a current tag target, the active flag,
latest version, workflow draft content, notes or a commit embedded in authored
JSON. Only a nonzero 40-character lowercase hex commit qualifies for launch v1.
A SHA-256 Git repository can still publish; its 64-character IDs are **not**
shortened or accepted by launch v1.

## Current Editor and AutoHeal publications

[Tag-only publication](workflow-wf-save-tag-deploy.md) returns a commit but
`workflow_deploy_history` has no commit column. The normal deployment path does
not write the [retired Pack journal](pack-operation-migration.md). After a
confirmed push, [AutoHealDeployService](../server/services/auto-heal-deploy-service.ts)
now [records the published commit](../server/services/workflow-publication-evidence.ts)
inside the history activation transaction. This covers Editor, snapshot v2 and
AutoHeal, without changing history, notes, response fields or retry semantics.

The existing `workflow_repair_release_records` store (v142) holds one insert-only
`pack_publication` record, not a repair task, setting or recovery operation.
`record_id`, `task_id` and `request_key` are the SHA-256 of
`clawweb-pack-publication/v1:<releaseId>`; `revision` is the deployed version,
`state_version` is zero and `request_digest` hashes the exact UTF-8 `body_json`.
The reader reconstructs and verifies the entire record. The body contains:

- `schemaVersion: "clawweb-pack-publication/v1"`, `status: "succeeded"`;
- `releaseId` (SQL BIGINT as text), `workflowId`, `packId`, `deployNumber`,
  `version`, `tagName`;
- `specHash` (SHA-256 of the unmodified history JSON) and `commit` (the verified
  `releaseCommit`, not the annotated tag object).

No YAML, bundle, remote URL, credentials or user notes are copied. The database
and publication writer are trusted; hashes detect inconsistency, not a privileged
rewrite. If v142 is positively absent, legacy deployments still work without
creating a table or recording evidence. Otherwise a failed receipt write aborts
the DB transaction. Git may already have succeeded; the existing unknown-outcome
handling applies. There is no cross-store rollback or automatic retry.

## Existing journaled releases and limits

Only an already-present `clawweb_pack_operations` table is read. Do **not**
install v149. The [legacy completion callback](../server/services/pack-operation-service.ts)
inserted history and completed the operation in the same DB transaction:

- Require an unlocked, error-free `kind='deploy'`, `phase='completed'` row.
  Its `result_json` must have `ok: true`, `deployed: true`, matching request,
  workflow, Pack, deployment number, version and tag. Its actor must match both
  history actor columns.
- Check `baseline_json.workflow` against the original physical workflow row ID
  and name. Check `payload_json.specJson` byte-for-byte, its Pack/version, and
  `payload_json.git` against the receipt, workflow branch and archived YAML.
  `result_json.commit` must equal both `git.commit` and `git.releaseCommit`.
  `candidateCommit` must agree separately: the old writer could tag a **distinct
  child commit** of the saved candidate.
- Old receipts have no history primary key. This association relies on retained,
  append-only deployment history and a unique workflow/deployment number. It
  cannot detect out-of-band deletion and identical reinsertion. An unsafe
  historical numeric workflow row ID is not rounded to find a match. The reader
  checks completed receipt headers for the workflow and loads only the matching
  operation's baseline and payload, each limited to 8 MiB (including any bundle).

Missing, malformed, conflicting or duplicate evidence, including successes in
both stores, yields `null`. Unexpected SQL errors propagate rather than masking
an unreadable source as absent. There is no backfill. History-only publications,
ordinary external callbacks, repair candidate acknowledgements, saves and
unconfirmed pushes alone cannot establish the released commit. An unavailable
release requires trusted publication evidence, not resolution of today's tag.

[Resolver tests](../server/services/__tests__/workflow-launch-commit.test.ts)
use migrated in-memory SQLite and the real journal completion callback.
[Publication tests](../server/services/__tests__/tag-only-deploy.test.ts) exercise
local bare Git, removal of the remote and DB rollback on receipt-write failure.
These fixtures do not establish managed database, live host or deployment status.
