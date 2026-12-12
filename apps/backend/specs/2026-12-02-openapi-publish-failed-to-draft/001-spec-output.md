---
agent: tc-review
status: completed
created: 2026-12-02
iteration: 1
---

# OpenAPI: reset one failed service publication to draft

## Requirement and scope

Add a public OpenAPI operation accepting Bot ID, entity ID and the integer service-publication version. Resolve its publication ID and reuse the same generic status/ext service called by the existing status endpoint. Only failed -> draft is supported. This task ends at one commit rebased on GitHub dev and a PR; deployment and OCB gitlink changes are excluded.

## Existing chain and permitted changes

The existing service-bot status adapter reads the publication, deep-copies ext, sets ext.source_status to the supplied failed_status (empty in the user example), and calls BotPublishService.update_publish_status_with_ext with source_status and an expected_ext snapshot. That method uses the repository status/ext compare-and-set. Reuse it without changing its semantics.

The existing OpenAPI lifecycle router already injects ServicePublicationFacadeProtocol. The facade owns Bot addressing, collaborator authorization, publication-resource relations and lifecycle orchestration. Add the operation there, rather than a new router group, service, DI binding or repository method. No runtime/provider, build, relay, scheduling or legacy status endpoint changes.

## API contract

POST /openapi/v1/bots/{bot_id}/lifecycle/reset-to-draft?user_id={actor}&entity_id={entity}

Body: {"version": 1}

- bot_id uses BotIdPath. version is required integer >= 1. Body forbids unexpected fields and does not expose source/target status overrides.
- entity_id is explicitly required and nonempty for this operation. Reuse the established OwnerIdDep/addressed-owner semantics, but do not silently fall back to an omitted entity or change other endpoints. The body does not contain actor identity.
- Reuse UserIdDep, PublicAPIRoute, envelope_errors, Envelope and the existing ServicePublication projection. Return the existing publication after its transition, including its resolved publication ID and draft status.
- Follow lifecycle/retry collaborator policy: MEMBER and the existing edit-lock requirement. Declare admission and authorization rows consistently; applications must pass the addressed-Bot grant guard. Never trust an arbitrary body actor/owner.
- Missing Bot/publication or unauthorized target: existing not-found/masking behavior. Non-service Bot: existing unsupported behavior. Non-failed record and compare-and-set conflict: stable conflict, with no successful response or follow-up mutation. Validation errors retain framework 422 behavior.

## Key method

| Method | Layer | Responsibility | Input/output | Effects |
| --- | --- | --- | --- | --- |
| ServicePublicationFacade.reset_failed_to_draft (or equivalent local naming) | Application/domain facade | Resolve and authorize exact Bot/entity, resolve integer version to publication, preserve relation/environment checks, apply failed -> draft through the generic service | Bot ID, actor, addressed entity, version -> existing public publication projection | Read existing Bot/publication; one CAS status/ext update |

Resolve entity using BotAddressResolver with the explicit entity coordinate; do not substitute mutable owner identity for entity. Existing facade methods can be reused where their semantics guarantee the exact entity. Query get_by_source_bot_and_version using the resolved immutable Bot PK and current environment. Validate the returned record source Bot PK/source Bot ID/environment before mutation. Do not select latest or first matching publication. Preserve original ext via deep copy, set source_status to the same empty string as the supplied example, pass the untouched original snapshot as expected_ext, and call update_publish_status_with_ext(target_status='draft', source_status='failed'). Existing fields and JSON semantics are otherwise preserved. Add a # COSEC explanation beside any new authorization/resource binding guard.

## Models and invariants

No persistence model or schema migration. Add a request DTO with required version:int >= 1; reuse ServicePublication response. Entity identifies resource identity, actor identifies the verified caller, version identifies the exact publication belonging to that resource. The chosen publication ID is never caller-controlled. The operation does not restart, build, submit, delete or provision anything. A second request once draft is reached conflicts; it cannot reset another version.

## Observability

Use the existing logger. Stable request/success/failure events include system=backend, direction=inbound, operation, POST route, trace ID when present, actor ID, Bot ID, entity ID, version, resolved publication ID when available, source/target status, outcome/status and elapsed time. Log the complete non-sensitive response projection and controlled failure code/type; never dump headers, tokens, raw ext or authenticated principal objects. No new external network call is introduced; do not invent outbound events. Tests assert request/success/failure events, correlation/business fields and absence of raw credentials. Use short recognizable placeholder credentials to avoid secret-scanner false positives.

## Expected file scope

Paths are relative to apps/backend/.

- src/agentclaw/community/adapters/http/openapi_v1/service_publications/router.py and schemas.py: thin handler and DTO.
- src/agentclaw/community/core/service_bot/services/service_publication_facade.py: orchestration, no unrelated refactor.
- src/agentclaw/community/api/service_publication_facade.py: explicit method contract.
- src/agentclaw/community/adapters/http/openapi_v1/authorization_rules.py and admission_routes.py: exact route policy.
- Owning OpenAPI lifecycle/service-publication documentation and core/service_bot/README.md: verified behavior and boundaries.
- Existing lifecycle facade, HTTP, framework endpoint registry, explicit-user, owner-addressing/schema/admission inventories as required by real gate failures: targeted tests and route registration, without lowering checks.

## Review and QA acceptance

1. Success uses the exact Bot/entity/version publication and the generic update method with failed/draft, copied ext.source_status='' and unchanged expected_ext. Stored unrelated ext survives.
2. Same Bot ID/version under different entities cannot cross-write. Transferred owner uses stable Bot PK/entity. A publication from another Bot or environment fails closed.
3. Missing Bot/version, unsupported personal/default Bot, non-failed record, CAS race, collaborator denial and edit-lock refusal cause no state write. Unknown versions never fall back to latest.
4. Required entity/version schema, malformed/missing/zero/negative version and missing entity are tested through actual HTTP. user_id verification and application grant policy retain existing semantics.
5. Actual HTTP happy and error cases are registered through the repository endpoint_test framework. Tests exercise services through dependencies rather than only mocking the handler's facade.
6. Structured request, success and failure logging is asserted without credentials; logs preserve safe correlation and resource IDs.
7. Focused affected tests, architecture tests, framework coverage gate, explicit-user inventory, schema documentation and no-handler-only-checks pass. Run full Backend CI once and investigate attributable failures; record skipped/external tests separately. Changed lines require >=90% coverage, case pass rate 100%, total repository coverage retains its enforced threshold.
8. No added unused imports/variables, whitespace-before-colon or malformed block comments; git diff --check passes. All changed source files stay <=1000 lines.

## Delivery

Worktree: /Users/helloworld/Desktop/codes/teamclaw_worktrees/Avernet_worktrees/openapi-publish-failed-to-draft
Base: GitHub inclusionAI/Avernet dev; fetch/rebase against verified github/dev before push. Use a single coherent commit. PR title and Problem/Solution/Validation description are English. Observe actual CI and reasonable review comments with tc-pr; pending is not PASS. Do not modify OCB or its mirror/gitlink. Record changes in the private TeamClaw log.md; keep private logs/endpoints out of public artifacts.

Rollback: revert the single feature commit; the endpoint introduces no migration or background operation.

## Rejected authorization experiment (superseded by scope clarification below)

The following was an intermediate experiment, not the final implementation. Both authorization/bot-address changes described here were reverted and are absent from the final diff.

The existing authorization Check resolver always uses a legacy owner locator.
An explicit entity can collide with another row's mutable owner, so the new
operation must carry its precise entity address through authorization as well
as through the facade. Subject to a real HTTP regression demonstrating this
collision, reuse PublicAPIRoute's existing endpoint-dependency selection:

- `openapi_v1/bot_address.py`: a required-entity resolver reuses OwnerIdDep grant
  validation and BotAddressResolver; it supplies the new endpoint's exact Bot.
- `openapi_v1/authorization.py`: select this resolver only for endpoints that
  explicitly consume that dependency, just as collaboration routes already do.

These two changes are necessary to authorize the same physical Bot the action
mutates. Existing endpoints keep their current resolver and behavior; no new
general policy framework, global owner interpretation, or repository lookup
semantics are introduced. Regression covers existing lifecycle routes and the
new endpoint with entity/owner collision through the actual HTTP seam.


## Scope clarification after executable HTTP evidence

The existing public authorization and collaborative lock services accept legacy
Owner/entity locators. An explicit entity equal to another same-id Bot's mutable
Owner is ambiguous there and is refused before the handler. A real HTTP experiment
confirmed the refusal; a targeted authorization resolver alone then exposed the
same legacy limitation in the lock service. That experiment was reverted rather
than broadening this feature into shared authorization/lock migration. The new
facade itself resolves entity strictly, and HTTP tests prove same-Owner, distinct
entity/version isolation and collision refusal with zero publication writes.
Resolving those historical collision addresses is outside this endpoint's scope.
