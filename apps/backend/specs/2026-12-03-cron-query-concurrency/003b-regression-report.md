# Independent Backend regression report

## Scope and environment

This change affects only Backend Cron preparation scheduling. The existing Python
3.12.13 Backend virtual environment was used. No Engine, Relay, remote provider,
container, deployed environment or model service was started. Unrelated Engine
regression cases are outside this change's scope.

The run started from `44c75767616ce511183222062f4a81ff9d5fd414` with the task's
uncommitted implementation and tests. During the run, the task was committed as
`aab08f8496e7c1c7ef3b91b58ffe616d0a1dcc90`; the only test-content adjustment was a
credential-test placeholder literal, independently rechecked by the coordinator
with all 16 focused cases passing. Production source was unchanged during the
full run. This distinction preserves the tested snapshot boundary; remote CI
must still validate the final published head.

## Full Backend suite

Command from repository root:

```bash
BACKEND_CI_PYTEST_WORKERS=4 bash apps/backend/scripts/ci_test.sh --base github/dev --head HEAD
```

The suite collected 37,794 top-level cases. Pytest completed in 666.07 seconds:
**37,753 passed, 41 skipped, zero failed, 13 subtests passed**. Architecture,
endpoint, Cron core and targeted-routing suites are included. Existing warnings
were reported; no warnings policy or test gates were changed.

The wrapper exited 1 after successful pytest completion because its report step
selected an older system `python`, which rejected Python 3 type annotations in
`report_check.py`. This is a local report-interpreter issue, not a failing test.
No application or CI source was changed to mask it.

## Coverage preflight

The exact generated JUnit and coverage reports were checked using the suite's
Python 3.12 interpreter, with the changed-line requirement raised from the
repository script's 80% to the task's 90% requirement:

```bash
apps/backend/.venv/bin/python singlebox/ci/report_check.py \
  --junit apps/backend/pytest_report/TEST-junit.xml \
  --coverage apps/backend/pytest_report/TEST-cov.xml \
  --source-root apps/backend/src \
  --min-case-pass-rate 100 --min-line-coverage 75 \
  --base github/dev --head HEAD --min-change-line-coverage 90
```

Result: **PRECHECK PASS** (exit 0).

| Metric | Actual | Threshold |
| --- | --- | --- |
| Case pass rate, report-tool convention | 37,807/37,807 = 100% | 100% |
| Total source line coverage | 181,098/199,317 = 90.86% | 75% repository gate; exceeds 70% workflow floor |
| Changed executable line coverage | 16/16 = 100% | 90% |

The report-tool case denominator includes skipped cases and subtests. The raw
JUnit explicitly records 41 skipped, zero failures and zero errors; the pytest
passed count above is the executed top-level case count. No skipped test is
claimed as an executed pass.

Artifacts are `apps/backend/pytest_report/TEST-junit.xml` and `TEST-cov.xml`.
Generated artifacts and the full local runner log are not published as source.

## Behavior and diagnostics evidence

The full suite includes the 16 new preparation cases. They exercise event-loop
progress while a synchronous dependency blocks, expansion/targeted parallelism
bounded by controlled permits, preparation capacity released before transport,
original supplied-device behavior, failure classification/propagation, Caller
actor selection, and unchanged GET/POST/PATCH/DELETE payload and timeout inputs.
Existing routing suites cover Caller/Teclaw stages, membership and no-provisioning
behavior.

`cron.prepare.request`, `cron.prepare.succeeded` and `cron.prepare.failed`
assertions check operation, Bot, binding, stage, elapsed time, failure class and
absence of connection-credential placeholder values. Targeted queue timing is
separate from preparation-plus-wait elapsed time. No external HTTP boundary or
transport contract changed.

## Delivery status

- Local full Backend tests: **PASS**.
- Local coverage preflight: **PASS**.
- Wrapper execution: report-interpreter failure, isolated with the same generated
  artifacts and the correct interpreter as documented above.
- Remote CI/ACI: **PENDING**; no remote success is inferred from local results.
- Deployment and live environment QA: **NOT RUN**, outside the requested scope.
