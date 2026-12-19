# Verification

## Implemented in this working tree

- Reused existing Team Space roster, Owner authorization and manual/automatic
  editor approval transactions; no new approval system or data migration.
- Extended existing lock API and batched inventory projection to ordinary cloud
  personal Bots in Team Spaces; Coding and desktop flows retain their scope.
- Added explicit `can_edit` standing to lock reads and a Team-personal-only lock
  bar to configuration writes that previously did not require a Bot lock.
  Existing role bars, grant addressing and service publication behavior remain.
- Added list/editor lock actions, read-only handling on unknown/lost permission,
  polling/focus refresh and stale identity response protection. Basic metadata
  save retains the editor's space/permission context.
- Extended `BACKEND-EDITOR-001` Simulator coverage for acquire/steal/release,
  old-holder write rejection and revoked-editor lock rejection; synchronized its
  generated Feature Map.

## Executed verification

- Frontend: Open Core artifact check and TypeScript typecheck passed.
- Frontend: ESLint passed for all changed source files.
- Frontend: 143 related Jest suites / 1,043 tests passed, including Bot Workshop
  services, components, pages and collaboration hooks.
- Frontend: production build passed (Umi/Webpack).
- Backend: current focused inventory, personal-lock, HTTP integration and
  authorization-inventory rerun passed: 162 tests.
- Real test-profile DI / SQLite / signed HTTP integration passed: Owner/editor
  acquire-steal-release cycle, Space reader refusal, old-holder write refusal,
  spoofed locator refusal, and editor revocation. No mock permission/lock service
  is substituted in that integration case.
- Backend final related regression passed: 998 tests, 1 existing skip. The skip
  is the parameterized `PermissionLevel.NONE` case, which cannot be declared as
  an authorization bar; it is not an unexecuted product scenario.
- Backend final OpenAPI error/schema/duplicate-field and architecture/Service API
  conformance checks passed: 316 tests.
- Ruff passed for changed lock/authorization implementations and new tests.
- E2E Feature Map consistency and static Gate 1 lint passed.
- Changed source files are within 1,000 lines; `git diff --check` passed.

Earlier verification exposed an exact inventory action expectation after adding
`view_config`. The implementation was narrowed to emit that standing only when
`edit` is absent, preserving existing running-card actions; the focused rerun
passed. Initial fixture/type/lint setup failures were corrected before the passes
above; they are not waived checks.

## Remaining gaps and delivery

No full-repository test run, live browser two-account acceptance, remote Simulator
run, private host integration/export, merge or deployment is claimed. The changed
Simulator test was statically checked, not executed against live containers.
Compatible Backend must deploy before Frontend because the personal editor
requires `can_edit=true`. Existing service and Coding editor paths do not use
that new personal-editor gate. No commit or push was requested or performed.

Durable behavior is documented in the owning [service domain](../../../apps/backend/src/agentclaw/community/core/service_bot/README.md#team-space-personal-bot-edit-locks),
[inventory domain](../../../apps/backend/src/agentclaw/community/core/bot_inventory/README.md#team-space-personal-bot-lock-projection),
[HTTP contract](../../../apps/backend/docs/openapi-v1/service-bot-openapi-contract.zh-CN.md#团队空间普通个人-bot-的编辑锁扩展)
and [Nextgen README](../../../apps/frontend-nextgen/README.md#personal-bot-collaboration-in-team-spaces).

## CI follow-up: inventory response compatibility (2026-12-16)

The supplied Backend CI log reported one failure after 9,729 passing tests:
`test_app_only_listings.py::test_workshop_inventory_serializes_batched_edit_lock`.
Adding caller-specific `can_edit` to the shared response model had also added
an uncomputed `can_edit=false` to inventory cards. The original inventory wire
shape assertion correctly detected that regression and remains unchanged.

The common fields now live in `EditLockState`, which inventory consumes.
The standalone lock endpoint retains `EditLock` with its caller-specific
`can_edit` field. Inventory continues to advertise permissions through actions
and ownership. Its schema test now checks that separation explicitly.

Final local verification: 268 tests passed across application listings, inventory
handlers/core, service lock handlers, signed-HTTP collaboration integration,
OpenAPI error/schema checks and module boundaries. Ruff and `git diff --check`
also passed. The complete remote CI job has not been rerun by this correction;
no CI gate was disabled or relaxed, and no commit/push is claimed here.

## CI follow-up: declarative HTTP policy classification (2026-12-16)

The next supplied CI log reported one failure after 37,403 passing tests:
`test_http_adapter_layer_is_http_only.py::test_router_files_use_http_machinery`.
The newly introduced `authorization_rules_personal_collaboration.py` is a pure
HTTP route-policy declaration consumed by `PublicAPIRoute`; it was missing from
the architecture gate's non-endpoint infrastructure classification, unlike the
existing authorization-rule tables.

Registered only its exact relative path in `_NON_ENDPOINT_PATHS`. No runtime
behavior, router predicate, broad filename pattern or core-service import check
was changed. The same file remains covered by the all-adapter service-import
scan. The failing gate, module boundaries, authorization inventory, personal-lock
permissions and signed-HTTP collaboration integration passed locally (63 tests).
The complete Backend architecture directory passed locally: 532 tests (four
workers). Ruff and `git diff --check` also passed.
No commit, push or remote-CI rerun is claimed by this correction.
