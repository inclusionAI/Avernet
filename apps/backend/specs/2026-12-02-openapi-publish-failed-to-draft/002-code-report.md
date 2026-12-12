---
agent: tc-code
status: implemented
created: 2026-12-02
iteration: 1
---

# Coding report

## Worktree and scope

- Worktree: `/Users/helloworld/Desktop/codes/teamclaw_worktrees/Avernet_worktrees/openapi-publish-failed-to-draft`
- Branch: `feat/openapi-publish-failed-to-draft`
- Base: GitHub `inclusionAI/Avernet` `dev`.
- Existing chain: legacy status endpoint -> `BotPublishService.update_publish_status_with_ext` -> repository status/ext CAS.
- Allowed additions: existing lifecycle router/request schema; existing facade/API method; exact route admission/authorization rows; owning docs and behavioral/inventory tests.
- No OCB/gitlink, runtime/provider, relay, scheduler, legacy status endpoint, new service/router group, DI or repository schema change.

## Implementation

`POST /openapi/v1/bots/{bot_id}/lifecycle/reset-to-draft?user_id=...&entity_id=...` takes a strict positive integer `version`. It returns the existing `ServicePublication` envelope, including resolved `publication_id` and draft status.

The facade resolves the explicit entity through `BotAddressResolver`, authorizes with the existing MEMBER policy, reads the version through the stable source Bot PK and current environment, verifies source relations, and checks the collaborative edit lock using the canonical entity. It deep-copies ext, sets `source_status` to an empty string, and invokes the existing generic `failed -> draft` service with the original ext snapshot. A non-failed version or failed CAS returns the established conflict. It starts no build, deployment, restart or provider action.

The private `_resolve_bot` helper gains an optional explicit entity argument, consumed only by the new operation. Existing callers retain legacy addressing. Source files remain below the 1,000-line limit (facade: 920; policy tables: 1,000 each). Only a local blank line in each full policy table was removed to accommodate its new row.

## Changed files and necessity

- `service_publications/router.py`, `schemas.py`: thin HTTP adapter, required entity query, strict version DTO, response conversion and boundary logs.
- `api/service_publication_facade.py`, `core/service_bot/services/service_publication_facade.py`: contract and minimal domain orchestration/reuse.
- `admission_routes.py`, `authorization_rules.py`: addressed-Bot application grant and MEMBER/edit-lock declarations.
- Core facade tests: generic-service arguments/deep copies, exact entity lookup, missing/mismatched/non-failed/racing/unsupported/denied/locked refusals and canonical lock coordinates.
- New adapter/framework tests: actual HTTP and SQLite publication state, entity/version isolation, validation, repeat conflicts, optimistic race, safe logs, and registered happy/error cases.
- Explicit-user, owner-address and edit-lock inventories: exact new endpoint coverage, preserving existing checks.
- Owning core README and lifecycle contract: verified operation, error contract and compatibility scope.

## Diagnostic evidence

Events: `service_publication.reset.request`, `.succeeded`, `.failed`.

Request fields: system=backend, direction=inbound, operation, method, route, request trace ID, actor, Bot, entity, version, failed source and draft target. Success adds resolved publication ID, HTTP status, complete public response projection and elapsed milliseconds. Failure records controlled exception type, mapped HTTP status and elapsed milliseconds; it does not dump raw exceptions or ext. No new outbound system call exists.

The HTTP log test injects a short placeholder credential into persisted ext, exercises success and conflict, and asserts all three event names/business fields exist while the placeholder and signed principal never appear in captured logs.

## Verification

- TDD RED: 9 added facade cases failed because the new method did not exist.
- Facade GREEN: those 9 cases passed after implementation.
- Initial HTTP/facade/framework selection: 22 passed. It proved real same-Owner multi-entity publication isolation, preserved ext, strict inputs, logs and actual registered wire cases.
- Additional final tests add HTTP ext-CAS competition and legacy collision refusal with zero reset writes. Final focused rerun is recorded below once complete.
- HTTP fast gate first run: 617 passed, 2 inventory failures. The route correctly required entity while the deprecated owner alias remained optional; the test inventory had mistakenly marked owner as required. The edit-lock expected inventory also needed the new route. Both test inventories were corrected without production changes.
- A missing-entity test with two same-Owner entities correctly hit the existing pre-handler ambiguity refusal; its schema-specific test was changed to an unambiguous seed. Dual-entity success and collision fail-closed cases remain separate.
- Ruff unused-import/variable checks and `git diff --check`: passed.
- Full Backend CI and remote PR gates are owned/reported by the parent orchestrator; no claim here of deployment or remote PASS.

## Compatibility scope

The existing HTTP authorization and lock services still accept legacy Owner/entity locators. An explicit entity colliding with another same-id Bot's Owner remains fail-closed before the handler; a real HTTP experiment demonstrated it. A targeted authorization-only experiment exposed the same limitation in the lock service and was fully reverted. This endpoint does not expand into a shared authorization/lock migration. Actual same-Owner distinct entities with the same Bot id/version are tested independently and cannot cross-write.

### Final targeted results

- Combined final focused selection (HTTP/real repository CAS and credential logs, facade, endpoint registry, two inventory assertions): 27 passed plus one owner-inventory assertion failure; the assertion was then corrected to retain the optional deprecated owner alias.
- Final complete owner/stage addressing and authorization inventory files: **58 passed**, 19 existing warnings, 17.11 seconds. This rerun covers the corrected assertion and the new edit-lock row; all earlier 617-passing fast-gate checks had no production changes afterward.
- Final Ruff check with preview enabled (`F401,F841,E203,E265`) on changed feature source/new tests: **PASS**. `git diff --check`: **PASS**.
- Source/tests frozen before the parent's final full-CI run. No deployment or production state mutation performed.

### Full-CI contract feedback

The parent full Backend CI reported one failure with 37,633 passing tests and
41 skips. The async/threadpool AST contract treated the synchronous facade
callable as async because its name matched the async HTTP handler. The handler
was renamed to `reset_failed_publication_to_draft`; the route, facade method,
logging operation, behavior and gate remain unchanged. No tests imported the
old handler symbol. Only that function-name line changed in production code.
The actual contract plus HTTP/framework reset rerun is recorded below.

- Rename regression: `DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/contract/test_async_no_run_in_threadpool.py tests/community/adapters/http/openapi_v1/test_failed_publication_reset.py tests/community/endpoints/test_endpoint_runner.py -k 'threadpool or reset' --disable-warnings`: **18 passed**, 2,282 deselected, 33.86 seconds. `git diff --check`: PASS.
