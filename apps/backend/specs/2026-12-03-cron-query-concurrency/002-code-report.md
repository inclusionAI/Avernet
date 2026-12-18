---
agent: tc-code
status: completed
created: 2026-12-03
iteration: 1
---

# Coding report

## Plan and scope

1. Reproduce event-loop blocking with controlled dependency events and test preparation diagnostics.
2. Offload only the synchronous expansion device read and targeted context resolution; retain the existing bounds and release preparation capacity before transport.
3. Run the new cases, the complete Cron core suite, source lint and changed-line coverage checks.

The implementation follows the existing service, resolver and transport chain.
Only Cron runtime-target preparation, its owning README and focused tests change.
No repository, authorization, provider transport, schema, executor configuration,
cache, pipeline or initial target-building changes are included.

## Changes

| File | Necessary behavior |
| --- | --- |
| `core/cron/services/cron_runtime_targets.py` | Move expansion `get_device` into `asyncio.to_thread`; move targeted `_resolve_runtime_context` into a thread under the existing preparation semaphore; add preparation diagnostics |
| `core/cron/README.md` | Explain bounds, preparation timing and cancellation limits |
| `tests/community/core/cron/services/test_cron_preparation_concurrency.py` | Add 16 behavior cases covering event-loop progress, bounded parallelism, stable ordering, permit lifetime, supplied devices, failure propagation, payloads and credential-free diagnostics |

Production source diff: 39 insertions and 3 deletions in one source file.
The source remains 670 lines; the new test file is 318 lines.

## Compatibility matrix

| Runtime / stage | Routing and identity |
| --- | --- |
| Ordinary draft | Existing current-Bot resolver selection remains unchanged |
| Ordinary verify / online | Existing stage binding and selected instance remain unchanged |
| Independent Caller online | Authenticated actor remains separate from owner; fixed binding and instance are preserved |
| Teclaw service stages | Existing service-stage bindings and shared-runtime semantics remain unchanged |
| Explicit GET / POST / PATCH / DELETE | Same resolver and request payload; GET retains its read timeout and writes retain transport defaults |

No IAM refresh, Caller provisioning, ASC expiry ledger or outbound-update logic
is changed. Existing targeted and stage suites exercise these routing boundaries;
this change does not claim live provider or deployed-environment validation.

## Verification

All commands run from `apps/backend/` unless stated otherwise.

- RED: `DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/core/cron/services/test_cron_preparation_concurrency.py -k 'blocked_preparation or preparation_diagnostics'` — 6 failed against the unmodified baseline. Both event-loop cases observed the blocked dependency reach its finite deadline before the loop could release it; four diagnostic cases lacked the required events.
- GREEN: `DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/core/cron/services/test_cron_preparation_concurrency.py` — 16 passed.
- Cron core suite: `DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/core/cron --cov=agentclaw.community.core.cron.services.cron_runtime_targets --cov-report=json:/tmp/cron-preparation-coverage.json --cov-report=term-missing` — 322 passed, zero failed. Existing deprecation warnings remain.
- Module line coverage: 234/242 = 96.69%; changed executable source lines: 16/16 = 100%, obtained by intersecting added diff ranges with coverage executed/missing lines. No exclusions added.
- `DEPLOY_PROFILE=test uv run --no-sync ruff check --preview --select F,E203,E211,E265 src/agentclaw/community/core/cron/services/cron_runtime_targets.py tests/community/core/cron/services/test_cron_preparation_concurrency.py` — passed.
- `git diff --check` — passed.

Independent review, full Backend CI and actual PR-head remote checks remain
separate pending gates owned by the orchestrator.

## Diagnostics and external boundaries

`cron.prepare.request`, `cron.prepare.succeeded` and `cron.prepare.failed`
identify `operation=expand|targeted`, Bot, binding and stage. Targeted events also
identify method/path. Completion events include monotonic `elapsed_ms`; failures
include exception type without dumping exception text or connection data.
Targeted success includes semaphore-only `queue_ms`; total elapsed time also
includes executor scheduling and preparation, and is not HTTP duration.

These are internal preparation diagnostics, not new external boundaries. The
existing transport request/response/failure behavior and targeted request logging
are retained. Four new diagnostics cases verify success and failure identity and
that a credential-bearing connection or exception does not leak the placeholder
into these events. No connection objects, headers, tokens or credential values
are added to logs.

## Limits

The initial Bot target-building loop and aggregate wait remain unchanged.
Cancellation does not terminate synchronous provider work already executing in a
thread. The implementation preserves the existing bounded-await pattern and
does not claim a deployed latency target or hard cancellation of provider I/O.
