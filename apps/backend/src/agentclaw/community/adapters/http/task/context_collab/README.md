# Internal context collaboration HTTP adapter

This package provides the existing context collaboration routes, two product
creation routes, stage rollout detail queries, Collet rollout queries, interactive
feedback, internal product-event reporting, collaboration-template maintenance,
and stage object-file upload/download.
The HTTP composition root mounts its exported `router` through
[collaboration registration](../collaboration_registration.py). The former
`task.context_collab` module import and its public handler exports remain valid.

## Object-file upload and download

The [object-file handlers](artifact_object_files.py) expose a stage-only copy of
the existing Task file transport, without login or execution credentials:

| Method and path | Request | Response |
| --- | --- | --- |
| `POST /api/v1/collaboration/task/context_collab/artifacts/object-file` | Multipart fields below | HTTP 200 Envelope with `ContextCollabArtifactDescriptor` |
| `GET /api/v1/collaboration/task/context_collab/artifacts/{artifact_id}/content` | Stored artifact ID | Original bytes, MIME type, attachment filename and content length |

Neither route resolves a user login or checks a `relay_token`. There is no
`X-Relay-Token` credential branch, execution token, caller-supplied creator or
application-level IP allowlist. These internal endpoints must be restricted at
deployment ingress; their URL prefix does not itself establish network protection.

Upload fields are:

| Field | Required | Meaning |
| --- | --- | --- |
| `stage_rollout_id` | Yes | Positive integer identifying the producing Stage rollout scope |
| `file` | Yes | Uploaded file bytes and filename |
| `artifact_name` | No | Display name, at most 255 characters; defaults to the uploaded filename |
| `is_final_artifact` | No | String enum `true` / `false`, default `false` |

There is no `task_id`, `node_id` or `attempt` request field. The response includes
`artifact_id`, `artifact_name`, fixed `task_id="000000_todo_task"`, `stage_rollout_id`,
`kind="file"`, `content` and `created_at`; it contains no `node_id`, `attempt` or
credential. Removed/unknown multipart fields cannot override the service's scope.

The injected `ContextCollabArtifactObjectFileServiceProtocol` is owned by
[L6 stage file storage](../../../../core/task/context_collab/l6_products/artifact_object_file_service.py).
It shares `task_artifact_storage`, the object-storage plugin and the existing
`task_artifact` table, but does not call the old graph/relay service. Stored
`task_id` is always `000000_todo_task`, `node_id` stores the decimal `stage_rollout_id`,
`attempt` stays SQL NULL and `creator` is `system` (not an authenticated person).
No legacy Task graph, node lookup or retry snapshot is required. The Stage ID is
an object scope, not evidence that a Stage exists or has completed.

The server derives `{key_prefix}/000000_todo_task/{stage_rollout_id}/{basename(file_name)}`
and validates file metadata and the configured byte limit before writing. Bytes
are stored before the artifact row; object-store failure leaves no new row and
database failure propagates. Reuploading the same filename in the same Stage
retains the named object key and appends a new artifact row with no invented
attempt; previously issued IDs for that key see its latest bytes, as with the
original named-key storage. Blocking storage calls run outside the HTTP loop.

The fixed namespace is now `000000_todo_task`. No historical rows or object keys
are migrated automatically; rows still scoped to the former `todo_task` namespace
do not pass the new download namespace check.

Download checks the fixed namespace, stage-only row scope, file kind and exact
deployment/Stage key prefix on every call. **It cannot expose protected legacy
Task artifacts from other task namespaces.** It then reads the object with the
existing FOUND/NOT_FOUND/FAILED semantics. It does not cache download credentials.

The original `POST /api/v1/collaboration/tasks/artifacts/object-file` and
`GET /api/v1/collaboration/tasks/artifacts/{artifact_id}/content` retain their
existing login/relay and graph/attempt contracts. No public `/openapi/v1` alias
is added. Uploading a file does not submit a context-collab Event, report Stage
acceptance or advance a rollout.

New file progress reports must include the upload's `data.artifact_id` as
`event.artifacts[].content.artifact_id`, alongside `storage_path` copied from
`data.content.storage_id`. The Product runtime persists that ID and includes it
in subsequent Stage handoffs, so the downstream Bot can call this download route
without recovering an earlier upload response. See the
[Product file-report contract](../../../../core/task/context_collab/l6_products/product_profile_service/README.md#runtime-and-authority)
for historical-shape compatibility and exact receipt replay. Missing/empty IDs
in a new report return a validation error (HTTP 422), without saving evidence or
advancing work; the same requirement applies to library callers. Reads do not
invent IDs for historical rows. Upload response fields and download lookup
semantics are unchanged; downloading still resolves `artifact_id` through
`task_artifact`, not the reported `storage_path`.

Existing storage errors retain their mapping: 404 for unknown/out-of-namespace
artifacts or missing objects, 422 for invalid IDs/content/key scope, 413 for the
configured upload limit, 502 for object-store failures and 503 for unconfigured
object storage.

## Product creation

The `/context_collab` creation routes require the normal internal HTTP
authentication. Their shared [product handlers](../product_profiles.py) inject
`ProductProfileServiceProtocol` and bind
`ActorContext(PrincipalRef("human", user.staffId), "api")`. Actor,
tenant/environment and authorization facts cannot be supplied in JSON.

The original `POST /api/v1/collaboration/task/products/collets` alias is instead
reserved for **deployment-network trusted callers**. Like
`/context/commands`, it resolves no login, Cookie, Bearer token or
Gateway-signed principal. Delivery binds the fixed
`ActorContext(PrincipalRef("system", "product-runtime-ingress"), "product_create")`;
caller headers, cookies and ambient actors never select identity. Deployment
ingress must restrict that exact write route—the URL prefix is not a network ACL
and the application does not implement one. Tenant/environment and service G1
checks remain server-owned.

| Method and path | Identity | JSON body | Service call |
| --- | --- | --- | --- |
| `POST /api/v1/collaboration/task/context_collab/product_profiles` | authenticated human | `name`, `stages`, optional `collaboration` | `create_product_profile(name, stages, collaboration=collaboration)` |
| `POST /api/v1/collaboration/task/context_collab/collets` | authenticated human | `content`, optional `profile_id`, `collaboration`, `candidate_scope` | `create_product_collet(profile_id, content, collaboration=collaboration, candidate_scope=candidates)` |
| `POST /api/v1/collaboration/task/products/collets` | fixed trusted create actor | `content`, optional `profile_id`, `collaboration`, `candidate_scope`, `initiator_bot_uuid` | `create_product_collet(profile_id, content, collaboration=collaboration, candidate_scope_binding=initiator_binding)` |

Profile example:

```json
{
  "name": "coding",
  "stages": "stages:\n  - name: build\n    candidates: [{type: bot, uuid: worker}]\n    depends_on: []\n    acceptance: {condition: tests pass}\n"
}
```

An explicit collaboration body must select exactly one of:

```json
{
  "mode": "CollabModeReact",
  "parameters": {"max_rollout_num": 1}
}
```

or a complete custom DSL:

```json
{
  "dsl": "single(candidates=[\"bot-a\"])"
}
```

`mode` accepts only `CollabModeWorkflow`, `CollabModeReact`, `CollabModeHandOff`
and `CollabModeOpen`. `parameters` is used only with a mode. Other optional
fields are `product_key`, `bindings` and `request_id`, as required by the product
operation. The old `template` selection is rejected before service invocation.

The service installs MultiRollout NEST Swarm with a static YAML workflow unless the
explicit branch is selected; `composition` is not a request field. The response
still contains the complete generated composition. Use the returned Profile `id`
to create a Collet:

```json
{
  "profile_id": 1,
  "content": "Implement the feature and run its tests"
}
```

Alternatively, select a standard mode directly without preparing any Profile
(the `/products/collets` alias has the same contract):

```json
{
  "content": "Investigate and deliver evidence",
  "collaboration": {
    "mode": "CollabModeReact",
    "request_id": "stable-create-id"
  }
}
```

`profile_id` may be omitted or null only with an explicit `collaboration.mode`.
No Profile is implicitly created, and no mode-prediction Bot is called.
`candidate_scope` is optional and currently has one strict object form:

```json
{"kind": "allowlist", "bot_ids": ["bot-a", "bot-b"]}
```

It contains at most 100 unique nonblank Bot identifiers. Omitting it means public
Bot discovery; an explicitly empty list is rejected before service persistence.
The field is not available to `platform_auto` and cannot be combined with the
server-side candidate hook binding. Delivery maps it to one
`CandidateScope("allowlist", ...)`; actual identity, lifecycle, active skills and
delivery capabilities are still checked by the runtime.

The trusted deployment-network create route additionally accepts
`initiator_bot_uuid: "<bot_id>:<entity_id>"`. Delivery validates the current
actor as the fixed `product_create` ingress and maps the value to the
server-side `initiator_bot_space_candidates` hook binding by default. An
explicit `candidate_scope_hook` must be authorized by the server; see the
[scoped HandOff contract](../../../../core/task/context_collab/l6_products/product_profile_service/TASK-HANDOFF.md).
A live initiator Bot
with a Space gets all candidates from that Space; a live initiator without a
Space resolves to public discovery. The field is rejected on the authenticated
human route and is mutually exclusive with `candidate_scope`; route restriction,
not the JSON value, is the trust boundary.

The runtime freezes the selected DSL definition on the Collet, returning
`product_profile_id:null` and `execution_engine:"collaboration_dsl_v1"`.
`product_key` defaults to `agent_collaboration`, bindings to `{}`. Standard modes
with multi-rollout default to `max_rollout_num=1`; an explicit count wins. Open
discussion has one root and still requires its discussion/participant bounds;
workflow still requires workflow bindings. Inheritance and custom inline DSL
continue to require a Profile. Missing both Profile and standard mode fails 422.
These are invocation defaults; historical frozen definitions are unchanged.

Profile creation also submits the configured prerequisite-skill instruction to
its distinct candidate Bots. The message comes from the environment-scoped
`task_config` key `to_do_task_pre_install_skill` (`single_string`, JSON-encoded
text). Missing/blank values disable notification. A delivery/configuration error
can fail the request **after the Profile has been saved**; retry with the same
name to resume delivery using stable provider message IDs and the stored
candidate list. This neither starts a Collet nor waits for skill installation.
The [owning contract](../../../../core/task/context_collab/l6_products/product_profile_service/README.md#candidate-prerequisite-skill-instructions)
describes retry, identity and failure semantics.

Successful responses use the existing HTTP 200 Envelope. Profile data contains
`id`, `name`, `composition`, `stages`; Collet data contains `id`, `profile_id`,
`content`, `status`; DSL Collets use `product_profile_id` (nullable without a
Profile), `schema` and `execution_engine`. A supplied non-null `profile_id` is a
positive integer, not a boolean or numeric string. Missing/invalid fields and
unknown fields fail with 422. `name` is bounded to 256 characters; `stages` and `content` to 262144 characters at the HTTP
schema boundary, with domain UTF-8 byte limits still enforced by the service.
The pre-parse body limit is 2 MiB, including streamed requests (413 on overflow).

Profile creation reuses an existing scoped name without changing that Profile;
Without a collaboration request ID, Collet creation is an independent invocation.
DSL `collaboration.request_id` provides durable idempotent replay within the
trusted actor/Profile scope (null Profile axis for direct mode creation).
Publication, Profile use and execution capability checks remain service responsibilities.
On login-required routes, authentication failure prevents service invocation.
On the trusted original Collet-create route, ingress/body validation still happens
before the service call; domain authorization, not-found, conflict and
validation failures retain the shared error mapping.
Inline configuration and content remain redacted in error logs. Both creation
handlers also emit an INFO entry diagnostic (`product_profile.http.create.start`
or `product_collet.http.create.start`) containing only the actual route, the
response `request_id`, the caller `X-Request-ID` and bounded metadata/byte sizes.


## Authenticated config-only replacement

`PUT /api/v1/collaboration/task/context_collab/product_profiles/{profile_id}/config`
is an **internal, login-required** operation, separate from the ordinary Profile
lifecycle update. It requires normal authenticated human login, but deliberately
does **not** check super-admin membership, Profile ownership, target permissions,
tenant or environment. Empty/missing `user_config.admin.super_admin` does not
restrict this operation. G1 requires a trusted human actor for direct Service API
and repository callers; unbound Service API callers and non-human actors fail.
The existing `ProductProfileConfigAdminProtocol` name is retained for consumer/DI
compatibility, not as an admin requirement. No `/products` or public `/openapi/v1`
alias is added.

**Access impact:** any authenticated human who can reach this route can replace
any **legacy** Profile config in the connected database, including another tenant's
production-labeled ONLINE Profile. Login is not target-level authorization.
Deployments must account for this capability at ingress; the internal URL alone
does not limit who can reach it. Other endpoints and admin permissions are
unchanged.

PUT replaces the entire `config` subresource at this URL, not the entire Profile.
Other Profile columns remain unchanged; PATCH/POST aliases are not introduced.

The body has exactly one required field, `config`: the **complete YAML string**
for `product-profile/config@2` (compatible `config@1` is also accepted). It is not
a partial configuration merge and does not install current defaults. The existing
strict compiler validates schema, composition/policy limits and the Stage DAG;
unknown JSON fields, duplicate YAML keys, blank/invalid config and content above
65,535 UTF-8 bytes fail with 422. The 2 MiB pre-parse request guard remains active.
The supplied YAML is stored verbatim, including comments and formatting.
Non-legacy execution-engine rows (including config@3 DSL Profiles) fail with 422
before any write; this endpoint cannot downgrade them to config@1/@2.

```json
{
  "config": "schema: product-profile/config@2\ncomposition: ...\nstages: ...\n"
}
```

The ellipses illustrate the wire shape, not an executable configuration. To send
an actual complete document without manually escaping its newlines:

```bash
python3 -c 'import json,sys; print(json.dumps({"config":open(sys.argv[1]).read()}))' \
  profile-config.yaml > /tmp/profile-config-request.json
curl --request PUT \
  "$PRE_API_BASE/api/v1/collaboration/task/context_collab/product_profiles/$PROFILE_ID/config" \
  --header 'Content-Type: application/json' \
  --cookie "$AUTH_COOKIE" \
  --data-binary @/tmp/profile-config-request.json
```

`PRE_API_BASE` and authentication material are local operator inputs, not checked-in
endpoints/credentials. Success is HTTP 200 with Envelope data
`{"profile_id": <id>}`; no Profile contents or other-tenant metadata are returned.
Missing IDs fail with 404 and never create a row. Write/commit failures propagate
and roll back. Repeating the same config is allowed. Writes serialize on the exact
Profile row; there is no expected-version condition, so a later writer replaces
the earlier config.

This narrowly scoped capability resolves the positive signed-64-bit **primary key
only**, without comparing or changing `env` or `avernet_tenant`. It bypasses the
ORM tenant guard on its own SELECT/UPDATE only and does not change any ambient
scope or ordinary endpoint behavior. DRAFT, ONLINE and OFFLINE Profiles may all
be repaired. `name`, `description`, `status`, `creator`, `modifer`, `env`,
`avernet_tenant`, `gmt_create` and **`gmt_modified` remain unchanged**. The UPDATE
explicitly self-assigns `gmt_modified` to suppress SQLAlchemy/MySQL automatic
modification timestamps. Audit is payload-free application logging of actor,
Profile ID, result and config byte count, not a write to those metadata columns.

A pre-environment API can therefore address a prod-labeled row **only if its
injected database connection already reaches that row**. This endpoint adds no
cross-database routing, credentials or network access. It creates no Collet,
rollout, Event, skill instruction or provider dispatch. It does not migrate
existing task state: five-table readers reconstruct execution from the current
Profile, so changes to Stage names/structure can invalidate existing Collets.
Back up the old config and check consumers before replacing an active Profile;
restore the saved complete config through this same operation if rollback is needed.
No DDL or historical row rewrite is required.

The dedicated [Service API](../../../../core/task/context_collab/l6_products/product_profile_service/contracts.py)
and [real DI/SQL regression suite](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_profile_config_admin.py)
cover the exception, metadata preservation, ordinary-scope isolation and rollback.

## Permission-free collaboration-template maintenance

These routes maintain one record at a time in
`ac_context_collab_collaboration_template`. Both deliberately have **neither
login nor caller/tenant/environment authorization**. They must be restricted to
trusted maintenance callers at deployment ingress; an internal URL prefix is not
network protection. Neither route verifies super-admin membership, row ownership,
the current Profile owner or ordinary runtime permissions.

`POST /api/v1/collaboration/task/context_collab/collaboration_templates` creates
only a `product_custom` template row in `DRAFT` status. `origin` is implied and
cannot be supplied; system templates still require the explicit
`install_system` operation. The strict body is the complete definition:

```json
{
  "template_key": "custom-api",
  "template_version": "1",
  "owner_product_key": "todo",
  "name": "Custom API",
  "description": "Created by the internal maintenance route.",
  "dsl": "single(candidates=[\"bot-a\"])",
  "parameter_schema": {"parameters": {}},
  "required_capabilities": []
}
```

`template_key` must match `^[a-z][a-z0-9_.-]{0,127}$`; `template_version` is the
exact immutable version and `"latest"` is rejected; `owner_product_key` is
required and nonempty. The service validates the complete template, performs a
representative expansion with empty invocation bindings, and only then writes the
current tenant/environment row. This create contract therefore accepts complete
binding-independent DSL; binding-dependent workflow definitions remain system
templates installed by their explicit path. A new row starts with `revision=1`
and HTTP 201. Replaying the exact same definition returns the existing
`template_record_id`, `revision` and `definition_digest` without rewriting the
row, with `created=false` and HTTP 200. Supplying the same product/key/version
with a different digest returns 409.

The create response data contains:

```json
{
  "template_record_id": 5,
  "revision": 1,
  "definition_digest": "definition digest",
  "created": true
}
```

The synthetic creator and modifier is `system:collaboration-template-api`. The
new row is not automatically published; use the maintenance PATCH below or the
existing register/publish operations after validating the intended use.

`PATCH /api/v1/collaboration/task/context_collab/collaboration_templates/{template_record_id}`
updates an existing record. The path identifies the positive template record ID.
The strict body always needs the current row revision and at least one mutable
field:

```json
{
  "expected_revision": 1,
  "name": "optional display name",
  "description": "optional description",
  "status": "ONLINE",
  "dsl": "optional replacement context-collab-dsl@1 source",
  "parameter_schema": {},
  "required_capabilities": ["required-capability"]
}
```

Identity namespace (`id`, origin, product, key and exact version) is immutable.
`name`, `description`, `status`, `dsl`, `parameter_schema` and
`required_capabilities` may be replaced; absent fields are unchanged. The service
validates the complete replacement template schema/digest and uses an SQL revision
CAS. Success returns only `template_record_id`, the new `revision` and
`definition_digest`; a missing row is 404 and a stale revision conflicts. The
write is audited with the synthetic modifier `system:collaboration-template-api`.
An ONLINE backing row may be repaired in place, but already frozen Profile/Collet
definitions keep their resolved DSL and digest. No DDL or historical definition
rewrite is performed.

## Stage rollout details

`GET /api/v1/collaboration/task/context_collab/stages/{stage_rollout_id}/messages`
exposes `ProductProfileServiceProtocol.query_stage_rollout_details` with the
authenticated human actor dependency. The original
`GET /api/v1/collaboration/task/products/stages/{stage_rollout_id}/messages`
also remains supported, but is reserved for deployment-network trusted callers:
it resolves no login, Cookie, Bearer token or Gateway-signed principal and binds
the fixed
`ActorContext(PrincipalRef("system", "product-runtime-ingress"), "product_query")`.
`stage_rollout_id` identifies a persisted stage and must be a positive integer.
The optional query parameter `limit` defaults to 50 and accepts integers from 1
through 200.

Examples show the deployment-trusted original path and the authenticated
internal alias:

```http
GET /api/v1/collaboration/task/products/stages/3/messages?limit=50
GET /api/v1/collaboration/task/context_collab/stages/3/messages?limit=50
```

The HTTP 200 Envelope's `data` contains `stage_rollout_id`, `session_id`,
`messages`, `bound`, `limit`, `order` and `complete`. For example, before a stage
has a real session:

```json
{
  "stage_rollout_id": 3,
  "session_id": "",
  "messages": [],
  "bound": false,
  "limit": 50,
  "order": "provider-defined",
  "complete": null
}
```

The service authorizes the caller before reading the persisted session route.
`bound=true` means a real session is bound, not that the task is complete; message
ordering is provider-defined and completeness is unknown. The caller cannot
choose the provider route or session. A missing stage returns 404, denied reads
return 403, and invalid IDs/limits or an untrustworthy route return 422. Provider
failures remain errors rather than fabricated empty messages or collaboration
Event history. This query does not write state, advance stages or start a worker.

## Collet rollout queries and interactive feedback

`GET /api/v1/collaboration/task/context_collab/collets/{collet_id}/rollouts`
exposes `ProductProfileServiceProtocol.query_collet_rollout` and
`POST /api/v1/collaboration/task/context_collab/rollouts/{rollout_id}/interactive`
exposes `ProductProfileServiceProtocol.interactive`. Both reuse the
[existing product handlers](../product_profiles.py) and body guard, but their
identity boundaries differ:

- Both Collet rollout query paths do not resolve browser login or require a
  Cookie. They are reserved for deployment-network trusted callers, including
  planning Bots. Delivery binds the fixed
  `ActorContext(PrincipalRef("system", "product-runtime-ingress"), "product_query")`
  for the read, never a supplied identity or the persisted owner. Caller headers,
  cookies, query claims and ambient actors do not select the read principal.
  Service/repository G1 read authorization and tenant/environment isolation remain
  enforced; the task-local actor is restored on success and failure.
- The context-collab interactive alias and Profile creation retain their authenticated
  human dependency. On the original `/products` surface, `POST ...`, `GET ...`, `GET ...`, and
  `POST .../interactive` all use fixed deployment-network actors and do not resolve
  login, Cookie, Bearer token or ambient actor identity.
- Service/repository G1 interactive authorization, tenant and environment isolation,
  idempotency and Collet scope checks still apply, and the route does not claim the
  persisted owner or any caller-supplied identity.

**Deployment ingress must restrict these no-login product runtime routes.** They
return task content, execution inputs and errors, and the interactive path can
mutate a rollout. They must not be exposed as public anonymous APIs. Their URL
prefixes are not network ACLs, and the application does not implement one. If an
upstream gateway still requires login, its deployment rule must also be updated
for this exact route; removing the application dependency cannot bypass an
upstream redirect. `collet_id` and `rollout_id` are positive integers.

```http
GET /api/v1/collaboration/task/context_collab/collets/3/rollouts?all_rollout=true
```

`all_rollout` defaults to `true` for execution-history consumers. For replanning
or a current-state question, request only the current rollout:

```http
GET /api/v1/collaboration/task/context_collab/collets/3/rollouts?all_rollout=false
```

This follows the persisted `current_rollout_id`, not the last array element or
largest rollout ID. It does not remove the full-history query capability.

The rollout query returns `rollouts`, the aggregate `revision`,
`current_rollout_id` and `stopped`; `multi_rollout_control` is present only for
explicitly selected MultiRollout@1.0 profiles. The query is read-only: it does
not write, advance or dispatch anything. The interactive route takes the strict
`interactive_uuid` + `interactive_context` body (unknown fields fail with 422)
and reuses receipts: retrying the same `interactive_uuid` with identical content
replays without a second intervention, while a competing in-flight operation
returns a retryable conflict.

The interaction response keeps the standard envelope and the two-field
`data: {type, message}` payload. New hosted replanning messages are concise
user-facing summaries, not a dump of the worker plan:

```text
我已经收到你的互动反馈，针对当前任务，作出如下决策:
结论：需要调整，将优化现有方案。
方案：补充新增分析维度，并整合进最终文档。
原因：现有内容尚未覆盖你新增的要求。
```

`type` retains the machine-readable four-way action. `message` starts with the
fixed acknowledgement above, followed by Chinese conclusion/plan/reason labels;
no-op and explicit stop use the same presentation.
The [replanning contract](../../../../core/task/context_collab/l5_methods/REPLANNING.md)
keeps full per-Stage instructions internal and guides the planning Bot to avoid
runtime IDs, status enums and report APIs in the summary. This is a presentation
change, not a new execution result or rollout-query field. Existing idempotent
receipts retain their original messages; a new feedback UUID is needed for a new
evaluation, not merely to retry the old request.

## Product event reporting and task advancement

`POST /api/v1/collaboration/task/context_collab/events` is the sole product-runtime
HTTP report route for the **legacy** runtime. DSL uses the separate internal
task bridge below, never this owner-derived ingress. Its [handler](events.py) uses the strict `ProgressReport`
schema, trusted deployment-network ingress, the 2 MiB body guard and
`RolloutProgressServiceProtocol.report_internal`. It is **not** the legacy
`POST /context_collab/{collab_context_id}/events` endpoint, which continues to
operate on L4 Task/Collet events rather than product rollouts.

This route does **not** resolve a browser login or validate the runtime Bot.
It is reserved for deployment-network trusted callers. Delivery sends only
`event/request_id`; the service resolves the stage and binds its persisted
product owner as the `product_progress` actor for authorization, audit and
receipts. The normal internal middleware still owns tenant isolation, so
body/query/header tenant claims cannot select another tenant.
The report still checks the persisted allocation, lease and acceptance evidence;
neither successful nor failed acceptance requires observed runtime completion.
Attempt and aggregate revision are server-owned: the service loads the stage's
allocation and uses the loaded revision for the atomic CAS write. Actor/tenant/attempt/revision fields are not accepted in JSON; callers
do not discover execution keys or query a revision before reporting.

The former `POST /api/v1/collaboration/task/product-progress` route is removed,
not redirected or retained as an alias (404). Clients must use this internal
route. The request fields remain only `event` and `request_id`; the event vocabulary
now additionally supports `RUN_FINISHED`. The former `attempt` and `expected_revision` fields are removed,
not optional, and are rejected as extra fields (422). Receipts remain actor-scoped:
an old Bot report receipt is not relabeled or replayed as a human receipt; do not
blindly resend a previously committed fact under a new identity.

Example JSON body (`stage_rollout_id` must identify the actual execution being
reported; the service resolves its persisted attempt, not a caller claim):

```json
{
  "request_id": "stage-report-1",
  "event": {
    "type": "ACCEPTANCE_SUCCEED",
    "stage_rollout_id": 3,
    "artifacts": [
      {"type": "text", "name": "design", "content": {"text": "Reviewed design"}}
    ],
    "acceptances": [
      {"condition": "design accepted", "passed": true, "reason": "Verified"}
    ],
    "error_msg": ""
  }
}
```

New reports accept only artifact `type` values `text`, `link` and `file`,
matching their exact content shape. `document`, other arbitrary labels and
mismatches return HTTP 422 before evidence verification, persistence or successor
dispatch, including `RUN_FINISHED` in manual-review mode. The reporting skill
must validate the same constraints before sending, not silently relabel content.
File content must also include the uploaded `artifact_id` as described above.
Historical labels remain readable and exact committed receipts replay unchanged;
a new request ID does not exempt a legacy payload from the new-report rules.

For every accepted event, `event.artifacts: []` means **keep the Stage's current
artifacts**, not clear them. A nonempty list fully replaces the previous list;
artifacts are not merged or appended. Thus a human acceptance report for a
`RUN_FINISHED` Stage can send `[]` without losing the executor's files/text/links
or file `artifact_id`; successful downstream dispatch uses the retained output.
If no output existed, `[]` leaves it empty. The event log and receipt identity
still contain the original submitted event (including `[]`), not a rewritten copy
of the retained output. Evidence checks and acceptance/error-field updates remain
unchanged. Existing receipts replay without reapplying or repairing historical state.

Only `RUN_FAILED`, `RUN_FINISHED`, `ACCEPTANCE_SUCCEED` and `ACCEPTANCE_FAILED`
are valid event types. Acceptance content is trusted caller input: it does not have to exactly
cover the frozen stage conditions, and artifacts are not mandatory for a
successful acceptance. Both `ACCEPTANCE_SUCCEED` and `ACCEPTANCE_FAILED` can be
reported directly for a valid, delivered allocation while its Stage is `CREATE`,
`RUNNING` or `RUN_FINISHED`; neither waits for platform-observed completion.
Success enables successor advancement; failure follows the configured failure or
feedback path, not the success path. Success still rejects a failed condition;
failed acceptance needs at least one failed condition with a reason. Neither
invents a provider completion fact. An explicit `RUN_FINISHED` event is a separate
execution-completion report: it saves actual artifacts and requires empty
`acceptances`, claims no approval and never triggers successor dispatch. After
manual review, use a new `request_id` for the acceptance event on the same Stage.
Trusted human acceptance of a completed manual-review Stage may outlive its
execution lease; revoked/historical/stopped allocations, controller deadlines,
evidence and CAS checks remain enforced.

Each Stage's YAML accepts optional `need_manual_review` (strict boolean, default
`false`). The actual value accompanies `stage_rollout_id` in the Bot task text.
With `true`, normal completion is reported as `RUN_FINISHED` and waits for human
review; with `false`, the Bot reports its own acceptance result as before.
Execution failure remains `RUN_FAILED`. Only `ACCEPTANCE_SUCCEED` unblocks
dependents. This flag does not add an HTTP body field or change the existing
trusted-ingress authorization. See the
[Stage policy and YAML example](../../../../core/task/context_collab/l6_products/product_profile_service/README.md#stage-level-manual-review).

For the current five-table binding, the report commits a
`product_runtime.stage.progress` row to `ac_context_collab_event`, containing the
full event, request ID, server-resolved attempt and server-loaded CAS base revision
under `product-runtime-progress@1`. The row references the real rollout/stage, records
the authenticated human caller and committed revision, and has private visibility.
Stage, rollout/Collet state, the receipt and any advance intent commit atomically.
Persistence failures roll everything back. An identical same-caller report replay
adds no event and does not redispatch work. Receipt identity contains the event
and stored attempt, not the server revision, so retries do not require discovering
either value. A successor gets new stage IDs; historical/revoked allocations
cannot submit new facts for a successor, and unbound stages cannot invent a route.
A competing write can still return 409: retry the same request ID and unchanged
body after checking that the allocation remains valid. A concurrent identical
commit replays its receipt; a competing stop/replan is never overwritten.

This is also a breaking library change: use `ReportContext(actor, request_id)`;
neither `attempt` nor `expected_revision` is a constructor field. Existing
revision-free receipts retain their event/stored-attempt identity, so removing
`attempt` from an otherwise identical same-caller request can replay its result.
Older revision-bearing receipts are not rewritten or reinterpreted as
revision-free requests. Reconcile those committed reports from their result/current
state; do not blindly resend them as new facts.

| Accepted fact | Progression |
| --- | --- |
| `ACCEPTANCE_SUCCEED` | Swarm marks the stage accepted and unlocks YAML successors. The five-table path attempts the next ready stage after committing the fact. |
| Last stage accepted | Rollout status aggregates from its stages; a separate owner acceptance policy is not bypassed. |
| `RUN_FAILED` / `ACCEPTANCE_FAILED` | The current execution is failed. Default interactive MultiRollout waits for human feedback; the event alone never asks an Agent to create a successor. |
| Human feedback | Use `POST /api/v1/collaboration/task/context_collab/rollouts/{rollout_id}/interactive` (or the original `/products/rollouts/{rollout_id}/interactive` path) with a stable `interactive_uuid` and `interactive_context`; a validated RE_DO/OPTIMIZE can create and dispatch a bounded successor. |

A 200 response confirms acceptance of the fact, not successful execution of the
next task. `revision` is the report commit revision, not necessarily the newest
revision after dispatch. When present, `advanced_after_progress` describes the
immediate advance attempt, not provider completion. If that attempt fails, the
fact remains committed and its durable advance intent remains for the host pump.

The host must explicitly schedule `RolloutIntentWorker.run_once` for pending
advance/reconciliation/cancellation work and runtime observation. Full durable
MultiRollout installations also schedule `check_deadlines` and supply controller
capabilities. No scheduler or database Event watcher is started by this HTTP
route. The current five-table path supports the static Swarm/human-successor
flow; this route does not implement the remaining durable parallel selection,
budget or deadline-control gaps described in the
[storage boundary](../../../../core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md).

### Report diagnostics

The report route emits normal INFO messages prefixed `CONTEXT_COLLAB， `.
Failures are ERROR messages prefixed `CONTEXT_COLLAB_ERROR, `.
`http.progress.entered` includes the route, authenticated user ID/middleware
tenant and request ID; `rollout.report.loaded` adds the server-loaded CAS revision.
`http.progress.returned` includes the stage, event type, committed revision and
immediate advance-attempt result. `http.progress.failed` records the exception type without serializing the request or exception message. These markers
start after ingress/body validation, not before it. Follow the core
[runtime diagnostics](../../../../core/task/context_collab/l5_methods/README.md#runtime-diagnostics)
for commit, replay, stage dispatch, Worker recovery and MultiRollout decisions.

## Compatibility and runtime boundary

The original `POST /api/v1/collaboration/task/products/profiles` and
`POST /api/v1/collaboration/task/products/collets` paths remain supported. The
original rollout query, interactive and stage-detail product paths also remain
supported. All path pairs use the same handlers, schemas and body limits. Both rollout GET paths replace login with a fixed deployment-network reader. On
the original `/products` surface, `POST /products/collets`,
`GET /products/stages/{stage_rollout_id}/messages` and
`POST /products/rollouts/{rollout_id}/interactive` also replace login with fixed
deployment-network actors. The `/context_collab/collets` alias, context-collab
Stage-message query and context-collab interactive suffix remain authenticated.
The original legacy context create/event/status routes are unchanged. The canonical
product adapter also exposes `PATCH /products/profiles/{profile_id}` for
Profile updates; it is not duplicated under this alias in this phase. There are
no new public `/openapi/v1` routes, but the Service API now includes the
restricted `update_product_profile` method and uses the same DI bindings.

Creation, rollout query, interactive and stage detail routes call the currently bound ProductProfileService;
event reporting calls the separately bound RolloutProgressServiceProtocol. They do not switch
its persistence to the relational-storage foundation or start a worker. The
[product runtime contract](../../../../core/task/context_collab/l6_products/product_profile_service/README.md)
owns required host capabilities, authorization, storage and scheduling. Public
unconfigured capabilities still fail closed; example Bot IDs are not grants.

## Change impact and verification

Consumers can use the new context-collab paths without changing the creation
payload, query rollouts, deliver interactive feedback and query stage messages
through either HTTP alias. Future changes to
shared handlers affect both surfaces and must preserve their documented
route-specific identity boundaries, request guards, serialization and error behavior.
Tests cover injected service calls and server-derived actor provenance, strict request schemas,
tenant and domain failures, size guards and original route registration;
registered endpoint cases exercise real services. Rollout-query and interactive
tests cover shared route registration on both faces, route-specific actor
provenance, view-flag forwarding and strict-schema rejection before any service
call. The [internal rollout-query integration tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_internal_rollout_query.py)
exercise real DI/service/five-table SQL without login, including tenant/environment
isolation, no-login legacy rollouts, G1 denial, validation/not-found errors and the
absence of persistence/provider side effects. Event-ingress tests use normal
user authentication, real DI and the five-table SQLite repository, checking full
event persistence, actual human caller provenance, same-caller replay, next-stage dispatch,
failed-report rollback, non-owner access and tenant isolation, CAS, failure-without-automatic-retry
and removal of the old report route. Missing/malformed Bot signatures do not gate
a normally authenticated user report; a Bot principal alone cannot replace login.

Stage detail tests additionally cover shared route registration, OpenAPI limit
bounds, route-specific actor restoration, actual message serialization, unbound
sessions, domain/provider failures and real-service SQL not-found and non-owner
access. The original product GETs also have direct no-login regression coverage.

Object-file verification covers credential-free upload/download, fixed Task
scope, Stage ID validation, removed legacy/credential inputs, binary download
headers and failure mapping in the
[adapter tests](../../../../../../../tests/community/adapters/http/task/test_context_collab_artifact_object_files.py).
[Core service tests](../../../../../../../tests/community/core/task/context_collab/test_artifact_object_file_service.py)
cover namespace/key isolation, byte limits and storage/database failures. The
[registered endpoint cases](../../../../../../../tests/community/endpoints/test_task_artifact_object_file_endpoints.py)
exercise real DI/SQLite/local object storage without creating a legacy graph,
and prove the new download route cannot expose an old protected Task artifact.


## Trusted-network DSL task bridge

The [production Host](../../../../core/task/context_collab/l6_products/collaboration_host/README.md)
adds `POST /api/v1/collaboration/task/context/commands` and `/context/artifacts` under
this same collaboration router. The original `/dsl/commands` and `/dsl/artifacts`
routes remain registered as aliases to the same trusted-network handlers, so
existing deployment ingress can migrate to the context path without losing its
route. They deliberately require no login, Cookie, Bearer token or
Gateway-signed principal. They are not public product-management routes, and
they are not embedded in Worker task text or Host TaskConfig.
Deployment capability routing maps the task-command skill contract to this bridge; the
server resolves the Collet scope for identity-only bootstrapping and supplies the
attributed frozen member internally.

**Deployment ingress must restrict these read/write APIs to trusted callers.**
No application-level network ACL is implemented. `bot_id` is task-member
attribution, not authenticated caller identity; any reachable caller can name a
frozen member. Removing HTTP authentication does not provide origin proof.
Tenant/environment are server-owned, not selected from body or signature headers.
The service uses a fixed system actor for the scoped read, then checks exact
frozen membership and binds that member for task commands, never the owner.

Both bodies require nonempty `bot_id`, exact `task_id`, `attempt_id` and stable
`request_id` (at most 128 characters). `collet_id` is optional: when omitted, the bridge
resolves the server-owned Collet scope from the exact frozen task attempt. A supplied value
remains accepted and must resolve to the same scope. Commands add `event` and structured
`payload`. Events are `read_dependencies`, `report_final`, `report_error`,
`report_blocked`, `propose_next`, `propose_finish`; existing relay permissions,
coordinator rules, task/attempt fences, receipts and independent acceptance
verification remain. `report_blocked` requires exactly a bounded nonempty `reason`
and records it with the `RUN_BLOCKED` task/stage state. `read_dependencies` additionally
returns a validated task-context bundle containing the frozen handoff, current Stage
Rollout, predecessor Stage Rollouts and current/root Collet Rollouts. Artifacts add `name`
and nonempty UTF-8 `content` (32 KiB), returning immutable `artifact_id`/`content_hash`.
Final reports reference those actual IDs; the service checks scoped provenance, not worker
success claims. For groups, each worker uses its own frozen `bot_id`; only the coordinator
may report aggregate completion/failure. This is structural validation, not auth.

```json
{
  "bot_id": "exact-dispatched-bot-reference",
  "task_id": "actual-task-id",
  "attempt_id": "actual-attempt-id",
  "request_id": "stable-read-request-id",
  "event": "read_dependencies",
  "payload": {}
}
```

Unknown body fields are rejected; the streamed body limit is 64 KiB. Owner,
actor, tenant, environment and provider route cannot be supplied in JSON.
Normal HTTP/domain error mappings apply. Neither request drives the next
planner/dispatch synchronously; the lifecycle harness pumps persisted intents.
Host admission no longer depends on a Gateway signing key. Outbound L1/BCS
credentials, configured skills and a running scheduler remain required.

This changes the internal bridge wire/library contract: callers supply
`bot_id`; the Service API is `invoke(command)`. Deploy HTTP, capability routing,
Host instructions and DI together. No persisted task/snapshot/receipt migration
is performed. Do not rewrite old Worker prompts or substitute a coordinator.
Commission A2A and other login/signed-principal endpoints retain authentication.

The [native bridge tests](../../../../../../../tests/community/core/task/context_collab/collaboration_dsl/test_production_bridge.py)
and registered endpoint cases cover no-credential calls, per-member attribution,
coordinator/attempt fencing, tenant/environment isolation, strict body limits and
immutable artifact/idempotent command handling. The relay completion contract is
**register current-task artifacts → accepted next/finish → report_final**.
Premature relay final reports return HTTP 409 with
`data.reason="relay_decision_required"` and no Task/Stage transition or success
receipt. Terminal execution chains reject new mutations with
`execution_already_terminal` (old attempts retain late-audit behavior); successful
original commands still replay their receipts before terminal checks. These
checks run before evidence I/O and again at commit. No failed root is revived.

`propose_finish` accepts exactly `{"evidence_refs":[...]}` with 1..100 distinct
32-character lowercase hexadecimal artifact IDs. All must belong to the current
Task/attempt and frozen roster. `artifact:` prefixes, prose and prior-task IDs are
rejected. CLI shape validation is not evidence of existence, provenance or
semantic goal completion. Register overall summary text as a current-task artifact
before proposing finish; `report_final` keeps its own strict evidence checks.

Task validation/conflict envelopes retain the existing 422000/409000 codes and
fixed messages, adding only a code-owned `data.reason` token. Allowed tokens are
`invalid_artifact_id`, `invalid_finish_evidence`, `artifact_not_found`,
`artifact_not_in_finish_scope`, `artifact_not_in_task_scope`,
`relay_decision_required` and `execution_already_terminal`. The same token is safe
for payload-free runtime logs. Skills whitelist these values and do not echo
server message/body, task content or exception text; their conservative
`mutation_outcome=unknown` retry policy remains unchanged. Task-context rollout
views additionally expose persisted root `error_msg` tokens for new failures;
invocation and `collaboration_dsl.rollout_failed` events retain the diagnostic
cause without new DDL. Deploy Backend and the corresponding skills together;
historical snapshots/receipts are not rewritten or failed roots auto-repaired.

These tests do not prove deployment
network restrictions or live provider availability.
