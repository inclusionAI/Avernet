---
agent: tc-code-reviewer
status: completed
created: 2026-12-02
iteration: 1
---

# Independent code review

## Scope and verdict

**Local code review: PASS. Remote ACI/CI: PENDING.**

Reviewed the feature against `github/dev`, initial base `bbc6913440be5a472fefd3a283d372d7accb8b75`, including the final test corrections and the coding report. This verdict covers the implementation and independently exercised local behavior; it does not declare the PR or remote gates ready.

## Findings and resolution

1. The new facade originally passed mutable Owner identity to the collaborative edit-lock lookup. It now passes the canonical entity. The facade test explicitly verifies the lock coordinates, preserving same-Owner multiple-entity isolation.
2. A missing-entity schema test initially used two Bots owned by the same actor. The existing authorization dependency correctly refused the ambiguous default locator before handler validation, returning 404. The schema test now uses an unambiguous seed to prove required-query 422; multi-entity success and collision refusal remain separate tests. No production authorization behavior was weakened.
3. An entity equal to another same-id Bot's Owner remains ambiguous in the existing shared authorization/lock chain. A proposed adapter-only resolver did not resolve the lock limitation and was reverted. The retained implementation fails closed with zero publication changes, with an actual HTTP test and explicit contract documentation. Migrating shared address/lock semantics is outside this feature.

No unresolved blocking code finding remains within that documented scope.

## Checks

| Dimension | Verdict | Evidence |
| --- | --- | --- |
| Exact resource identity | PASS | Strict entity resolver in the facade; publication query by immutable source Bot PK, exact integer version and current environment; source PK/ID/environment validated before writing. Real HTTP/SQLite tests keep another entity's same-version publication failed. |
| Authorization and lock | PASS | New route declares addressed-Bot grant admission and MEMBER/edit-lock authorization, matching lifecycle retry. Facade retains its own permission gate and uses canonical entity for the lock. Existing shared identity behavior remains unchanged. |
| State transition and concurrency | PASS | Only failed -> draft; deep-copied ext with source_status set to an empty string, unchanged expected-ext snapshot, existing generic service/CAS. Real HTTP race writes concurrent ext before the original CAS, receives 409 and preserves that competing write. |
| Boundary and scope | PASS | Existing lifecycle router and facade/API only; no new service/router group/DI, provider call, background action, migration or OCB/gitlink change. The private resolver's optional entity coordinate is consumed only by the new method. |
| Observability and credentials | PASS | request/succeeded/failed events carry safe business coordinates, trace, operation, method, source/target, status and elapsed time. Success logs the existing public projection. HTTP test confirms persisted Authorization placeholder and signed principal are absent from logs. No new outbound call exists. |
| Static checks | PASS | Independent Ruff F401/F841/E9 checks on changed Python files, including final tests; git diff --check. Six changed production files are 1000, 1000, 397, 208, 123 and 920 lines, all within the enforced limit. |
| Documentation | PASS | Owning lifecycle contract and service-Bot README describe request, exact version, generic CAS, unchanged ext, errors, no runtime action and collision compatibility limit. |
| Remote ACI/CI | PENDING | Actual PR head/jobs have not yet been observed by this review. Local focused evidence is not a remote gate result. |

## Independent verification

Commands run from `apps/backend` with `DEPLOY_PROFILE=test`:

- Facade, new HTTP file and new framework endpoint file: initial **96 passed, 1 failed**; failure was the ambiguous missing-entity seed described above.
- Final `tests/community/adapters/http/openapi_v1/test_failed_publication_reset.py`: **13 passed**, including strict version/query validation, actual persistence, repeated reset conflict, safe logging, absent entity, existing collision refusal and real repository CAS race.
- Final `tests/community/core/service_bot/services/test_service_publication_facade.py`: **84 passed**.
- `tests/community/architecture/test_module_boundaries.py`, `tests/community/adapters/http/openapi_v1/test_schema_docs.py`, `tests/community/framework/test_coverage_gate.py`: **36 passed**.
- Independent coverage used a separate temporary coverage file and combined the final HTTP/facade runs. For the two measured implementation modules, **40/40 changed executable lines covered (100%)**: router **22/22**, facade **18/18**. Combined targeted module coverage is **405/454 (89.21%)**. These are focused module/diff metrics, not repository-wide or remote metrics.
- Ruff `--select F401,F841,E9` and `git diff --check`: **PASS**.

## ACI evidence boundary

| Metric | Result | Threshold/status |
| --- | --- | --- |
| Focused final behavior cases | 13/13 HTTP and 84/84 facade; failed=0 | Local only |
| Focused changed implementation lines | 40/40 | >=90%, local measured router/facade only |
| Full repository case pass rate | PENDING | Actual full CI required; 100% pass gate retained |
| Full repository line coverage | PENDING | Repository gate retained; no waiver |
| Full changed-line coverage | PENDING | Full base/head evidence required; >=90% review expectation retained |
| Remote job status | PENDING | Must be checked against the final pushed head |

The orchestrator owns final rebase/single-commit publication and full local/remote CI evidence. No deployment or live production status mutation was performed by this review.
