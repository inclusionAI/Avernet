# Internal context collaboration HTTP adapter

This package provides the existing context collaboration routes, two product
creation routes, stage rollout detail queries and signed product-event reporting.
The HTTP composition root mounts its exported `router` through
[collaboration registration](../collaboration_registration.py). The former
`task.context_collab` module import and its public handler exports remain valid.

## Product creation

Both routes require the normal internal HTTP authentication. The shared
[product handlers](../product_profiles.py) inject `ProductProfileServiceProtocol`
and bind `ActorContext(PrincipalRef("human", user.staffId), "api")` for the call.
Actor, tenant/environment and authorization facts cannot be supplied in JSON.

| Method and path | JSON body | Service call |
| --- | --- | --- |
| `POST /api/v1/collaboration/task/context_collab/product_profiles` | `name`, `stages` | `create_product_profile(name, stages)` |
| `POST /api/v1/collaboration/task/context_collab/collets` | `profile_id`, `content` | `create_product_collet(profile_id, content)` |

Profile example:

```json
{
  "name": "coding",
  "stages": "stages:\n  - name: build\n    candidates: [{type: bot, uuid: worker}]\n    depends_on: []\n    acceptance: {condition: tests pass}\n"
}
```

The service installs MultiRollout NEST Swarm with a static YAML workflow;
`composition` is not a request field. The response still contains the complete
generated composition. Use the returned Profile `id` to create a Collet:

```json
{
  "profile_id": 1,
  "content": "Implement the feature and run its tests"
}
```

Successful responses use the existing HTTP 200 Envelope. Profile data contains
`id`, `name`, `composition`, `stages`; Collet data contains `id`, `profile_id`,
`content`, `status`. `profile_id` is a positive integer, not a boolean or numeric
string. Missing/invalid fields and unknown fields fail with 422. `name` is
bounded to 256 characters; `stages` and `content` to 262144 characters at the HTTP
schema boundary, with domain UTF-8 byte limits still enforced by the service.
The pre-parse body limit is 2 MiB, including streamed requests (413 on overflow).

Profile creation reuses an existing scoped name without changing that Profile;
Collet creation is an independent invocation, not an idempotent retry API.
Publication, Profile use and execution capability checks remain service responsibilities.
Authentication failure prevents service invocation; domain authorization,
not-found, conflict and validation failures retain the shared error mapping.
Inline configuration and content remain redacted in error logs. Both creation
handlers also emit an INFO entry diagnostic (`product_profile.http.create.start`
or `product_collet.http.create.start`) containing only the actual route, the
response `request_id`, the caller `X-Request-ID` and bounded metadata/byte sizes.

## Stage rollout details

`GET /api/v1/collaboration/task/context_collab/stages/{stage_rollout_id}/messages`
exposes `ProductProfileServiceProtocol.query_stage_rollout_details`. It reuses the
[existing product handler](../product_profiles.py) and the same authenticated
human actor dependency as creation; the original
`GET /api/v1/collaboration/task/products/stages/{stage_rollout_id}/messages`
remains supported. `stage_rollout_id` identifies a persisted stage and must be a
positive integer. The optional query parameter `limit` defaults to 50 and accepts
integers from 1 through 200.

Example request (using the normal authenticated internal HTTP session):

```http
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

## Product event reporting and task advancement

`POST /api/v1/collaboration/task/context_collab/events` is the product-runtime
alias of `POST /api/v1/collaboration/task/product-progress`. Both use the same
strict `ProgressReport` schema, signed Bot dependency, 2 MiB body guard and
`RolloutProgressServiceProtocol.report` implementation. This route is **not**
the legacy `POST /context_collab/{collab_context_id}/events` endpoint, which
continues to operate on L4 Task/Collet events rather than product rollouts.

Authentication requires a verified `X-Avernet-Principal` carrying exactly one
Bot, its owner and tenant. Human SSO, `x-user-id` and JSON actor/tenant values are
not substitutes. Delivery binds that Bot as the task-local actor; it never
promotes the Bot to its owner. A matching signed accountable owner permits the
internal aggregate read needed for report verification only; ordinary Bot reads
and owner operations remain denied. Allocation, attempt, revision, completion
and trusted evidence are still checked before writes.

Example JSON body (IDs/revision/attempt must be from the actual current run):

```json
{
  "request_id": "stage-report-1",
  "attempt": "stage-execution:3",
  "expected_revision": 4,
  "event": {
    "type": "ACCEPTANCE_SUCCEED",
    "stage_rollout_id": 3,
    "artifacts": [
      {"type": "document", "name": "design", "content": {"text": "Reviewed design"}}
    ],
    "acceptances": [
      {"condition": "design accepted", "passed": true, "reason": "Verified"}
    ],
    "error_msg": ""
  }
}
```

Only `RUN_FAILED`, `ACCEPTANCE_SUCCEED` and `ACCEPTANCE_FAILED` are valid event
types. Successful acceptance needs actual artifact evidence and exact coverage
of the frozen acceptance conditions; failed acceptance must include a failed
condition and reason. Acceptance requires an already observed `RUN_FINISHED`
stage. `RUN_FINISHED` itself is a provider observation, not a caller-controlled
event type. The host's explicit worker must observe the run before acceptance;
reporting an event does not invent runtime completion.

For the current five-table binding, the report commits a
`product_runtime.stage.progress` row to `ac_context_collab_event`, containing the
full event, request ID, attempt and claimed aggregate revision under
`product-runtime-progress@1`. The row references the real rollout/stage, records
the authenticated Bot and committed revision, and has private visibility. Stage,
rollout/Collet state, the receipt and any advance intent commit atomically.
Persistence failures roll everything back. An identical report replay, including
across the two HTTP aliases, adds no event and does not redispatch work.

| Accepted fact | Progression |
| --- | --- |
| `ACCEPTANCE_SUCCEED` | Swarm marks the stage accepted and unlocks YAML successors. The five-table path attempts the next ready stage after committing the fact. |
| Last stage accepted | Rollout status aggregates from its stages; a separate owner acceptance policy is not bypassed. |
| `RUN_FAILED` / `ACCEPTANCE_FAILED` | The current execution is failed. Default interactive MultiRollout waits for human feedback; the event alone never asks an Agent to create a successor. |
| Human feedback | Use `POST /api/v1/collaboration/task/products/rollouts/{rollout_id}/interactive` with a stable `interactive_uuid` and `interactive_context`; a validated RE_DO/OPTIMIZE can create and dispatch a bounded successor. |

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
flow; this alias does not implement the remaining durable parallel selection,
budget or deadline-control gaps described in the
[storage boundary](../../../../core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md).

### Report diagnostics

Both signed report aliases emit INFO messages prefixed `CONTEXT_COLLAB， `.
`http.progress.entered` includes the route, signed Bot/tenant, request ID and claimed
revision; `http.progress.returned` includes the stage, event type, committed
revision and immediate advance-attempt result. `http.progress.failed` records the
exception type without serializing the request or exception message. These markers
start after authentication/body validation, not before it. Follow the core
[runtime diagnostics](../../../../core/task/context_collab/l5_methods/README.md#runtime-diagnostics)
for commit, replay, stage dispatch, Worker recovery and MultiRollout decisions.

## Compatibility and runtime boundary

The original `POST /api/v1/collaboration/task/products/profiles` and
`POST /api/v1/collaboration/task/products/collets` paths remain supported. Both
path pairs use the same handlers, schemas, authentication scope and body limits.
The original legacy context create/event/status routes are unchanged. The canonical
product adapter also exposes `PATCH /products/profiles/{profile_id}` for
Profile updates; it is not duplicated under this alias in this phase. There are
no new public `/openapi/v1` routes, but the Service API now includes the
restricted `update_product_profile` method and uses the same DI bindings.

Creation and stage detail routes call the currently bound ProductProfileService;
event reporting calls the separately bound RolloutProgressServiceProtocol. They do not switch
its persistence to the relational-storage foundation or start a worker. The
[product runtime contract](../../../../core/task/context_collab/l6_products/product_profile_service/README.md)
owns required host capabilities, authorization, storage and scheduling. Public
unconfigured capabilities still fail closed; example Bot IDs are not grants.

## Change impact and verification

Consumers can use the new context-collab paths without changing the creation
payload, and query stage messages through either HTTP alias. Future changes to
shared handlers affect both surfaces and must keep their authentication, request
guards, serialization and error behavior aligned.
Tests cover injected service calls and actor provenance, strict request schemas,
auth failures, domain failures, size guards and original route registration;
registered endpoint cases exercise real services. Signed event-ingress tests use
real DI, signature verification and the five-table SQLite repository, checking
full event persistence, Bot provenance, cross-alias replay, next-stage dispatch,
failed-report rollback, authorization, CAS and failure-without-automatic-retry.

Stage detail tests additionally cover shared route registration, OpenAPI limit
bounds, authenticated actor restoration, actual message serialization, unbound
sessions, domain/provider failures and real-service SQL not-found/owner checks.
