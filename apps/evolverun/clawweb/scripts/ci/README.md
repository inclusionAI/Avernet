# ClawWeb test CI

From `apps/evolverun/clawweb`, use Node 20.19.0:

```sh
npm ci --no-audit --no-fund
npm run ci:build
npm run ci:check
node --test scripts/ci/run-tests.test.mjs scripts/ci/detect-changes.test.mjs
npm run test:ci
```

This workflow only needs this repository. Packages are discovered from the existing
workspace list. Build precedes tests because package exports reference `dist`.
The local runner runs packages serially and retains every package result.
Within each package, Vitest uses the available CPU parallelism, capped at four
isolated workers. Timeouts, missing reports and failed suites return a nonzero
status. A package with no tests is `NO_TESTS`, not a passing test.

The Workflow test subprocess has a bounded 15-minute budget, including JUnit
and V8 coverage serialization; other test packages retain 10 minutes. A timeout
or signal remains a failure even if all JSON assertion counts passed. Preserve
the original subprocess error when incomplete reports also fail to parse.

Passing test console logs are retained in JUnit rather than streamed to the CI
console. Failing test logs remain visible in both places. Workflow server/shared
suites use Node; browser suites continue to use jsdom. These reduce test-runner
overhead without changing test selection, coverage or timeout budgets.

Reports: `test-results/summary.{md,json}`, `junit.xml`, `coverage/` (LCOV,
Cobertura and Istanbul JSON), and `packages/*/` (individual JSON/JUnit/HTML).
Coverage measures each package's own server/web/src source, including untouched
files, excluding tests, fixtures and generated output. Shared code executed only
through another package is not counted as that package's own coverage. Incomplete
coverage is labelled explicitly; do not interpret it as complete application coverage.

## GitHub parallel test groups

GitHub runs the Workflow package in its own job, in parallel with another job
for the remaining workspace packages. Each package still runs its entire suite
in one Vitest invocation, so V8 coverage denominators and test counts remain
comparable. Package check and runner self-tests run in the remaining-packages
job. Worker limits are unchanged; the package budgets above also apply to these jobs.

The public-only `--ci-group` option is for these jobs; normal `test:ci` and OCB
`--scope internal` runs are unchanged. The `ClawWeb unit tests` check requires
both jobs and every package report. All jobs use the same commit and checkout
path because V8 coverage references absolute source paths. The collector
publishes the combined `clawweb-test-results` artifact in its existing formats,
even on test failures when reports are available. A missing report or failed
job cannot satisfy the check. No coverage threshold is introduced or relaxed.

## PR scope detection

`ClawWeb Unit Tests` runs on every `pull_request` without a top-level path
filter, keeping the `ClawWeb unit tests` check present. Only the heavy steps are
skipped when neither `apps/evolverun/clawweb/` nor
`.github/workflows/clawweb-ci.yml` changed. Deletions and renames out of scope
still count. Manual `workflow_dispatch` runs always execute the full gate,
including on non-merge commits.

The repository-root Bash detector compares the tested PR merge (`GITHUB_SHA`)
with that merge's first parent. These endpoints belong to the same merge;
the event payload's base SHA may be stale after the target branch advances and
would incorrectly include target-only changes. PR detection requires a two-parent
merge with both parent commits available. Missing or invalid commits, unexpected
merge shapes and Git failures fail the check instead of reporting a successful
skip.

Run the scope regression tests from the repository root with Node's built-in
test runner and Git; no npm installation is needed:

```sh
node --test apps/evolverun/clawweb/scripts/ci/detect-changes.test.mjs
```

## Local entry

From this repository's `apps/evolverun/clawweb` directory:

```sh
./scripts/test-clawweb.sh
```

The script installs dependencies, builds and checks packages, then runs every
public package test with coverage. Existing test failures remain visible and
produce a nonzero exit status.

To test the internal composition, pass the OCB repository path:

```sh
./scripts/test-clawweb.sh --ocb /path/to/open_ocb
```

This uses the same local symlink association as `start-clawweb.sh`; it does not
checkout, copy, or switch either repository.
