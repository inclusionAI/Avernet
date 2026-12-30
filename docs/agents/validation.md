# Push and CI validation

Read before pushing or changing test/CI gates. Commands below run from the
repository root. Backend and other module guides select the affected checks.

## Agent Documentation Gate

Moving guidance can break existing links to files or sections. The E2E quality
workflow checks active agent docs, including the root and app-local
`docs/agents/*.md` guides, for relative links, Markdown heading anchors, and
local script paths. It also checks relative links and anchors in non-historical
Backend/BaaS app Markdown outside historical `specs/`/`tests/` paths and dependency
directories (`.venv`, `node_modules`). Run
`python3 -I scripts/check_agent_docs.py` after moving guidance. The same check
verifies app ADR numbering and flags test-count and coverage snapshots in active
guides and Context Boundary READMEs. Context Boundary READMEs follow the same
historical-path and dependency-directory exclusions. Snapshot detection covers
qualified test-count and coverage labels while allowing date-preposition year
mentions. Keep explicit thresholds in prose and read current results from CI.

Run the remaining documentation checks from the repository root. The
OpenAPI comparison uses the same contract dump as the E2E workflow.

```bash
python3 -I scripts/check_adr_docs.py
python3 -I scripts/check_doc_references.py
for gate in agent_docs adr_docs doc_references openapi_docs; do
  python3 -I "scripts/test_check_${gate}.py" || exit 1
done
spec=$(mktemp)
DEPLOY_PROFILE=test uv run --project apps/backend python apps/backend/scripts/dump_openapi.py "$spec" --contract-prefixes
python3 -I scripts/check_openapi_docs.py --spec "$spec"
rm -f "$spec"
```

## Pre-push Module Selection

Install the repository hooks separately in every Git worktree:

```bash
devops/hook/install_git_hooks.sh
```

The pre-push hook first scans added lines in each pushed commit range for
likely plaintext credentials. It blocks the push on private keys, recognizable
provider tokens (including Alibaba Cloud AccessKey/STS credentials),
bearer/JWT credentials, or high-entropy values assigned to credential-like
fields. When a finding is reported, the hook prints the
corresponding added line with the matched sensitive value partially masked,
alongside its file, line, and rule, so authors can locate and remove it without
leaking the complete credential into terminal or CI logs. This check is always
enabled and is independent of the lint/test mode below.

Use explicit dummy placeholders (for example `dummy`) for test credentials,
not realistic-looking fixed secrets. JavaScript/TypeScript zero-argument
member calls are runtime references only when they occupy the complete
assignment value; literal arguments, fallbacks and concatenations do not
receive that exemption. Recognizable provider tokens remain blocked.

By default the pre-push hook runs in **lint-only** mode: for changed Python
modules it runs the fast `python_sast_local.sh` SAST/lint gate, but skips the
heavier unit tests, changed-line coverage, and Singlebox E2E. Set
`OCB_PRE_PUSH_RUN_CI=1` to run the full gates for a push, or run
`devops/hook/pre_push.sh` manually. The module-gate table below describes the
full behavior; in lint-only mode only the SAST/lint step of each Python module
runs, and modules without a standalone lint step (`apps/gateway`, `apps/frontend`,
`apps/bcs`, and the singlebox coverage paths) run nothing.

```bash
OCB_PRE_PUSH_RUN_CI=1 git push
```

The pre-push hook models the change set of a pull request. Its merge target
defaults to the remote branch `origin/dev`. Override it persistently for the
current worktree or repository when the eventual PR targets another branch:

```bash
git config --worktree avernet.prePush.mergeTarget upstream/release/2026-07
```

Use `AVERNET_PRE_PUSH_MERGE_TARGET` for a one-command override; it has higher
priority than Git config:

```bash
AVERNET_PRE_PUSH_MERGE_TARGET=origin/main git push
```

Target values must use `<remote>/<branch>` form. Before selecting modules, the
hook fetches the target branch, resolves its latest commit SHA, calculates
`git merge-base <target-sha> <local-sha>`, and diffs that merge base against
the local SHA. Do not replace this with a direct `git diff origin/dev HEAD`:
when `dev` has advanced but the feature has not rebased, a direct tree diff
incorrectly includes target-only paths.

The hook fails the push if the configured remote branch cannot be fetched or
resolved, or if it has no merge base with the pushed commit. It must not fall
back to a stale target, the pushed branch's old remote SHA, or the root commit,
because those ranges can run unrelated module tests.

Module gates are selected from the committed files in the resulting diff:

| Changed path | Pre-push gate |
| --- | --- |
| `apps/backend/` | Backend SAST, unit tests, changed-line coverage, and singlebox coverage |
| `apps/baas/` | BaaS SAST, unit tests, changed-line coverage, and singlebox coverage |
| `engine/adapter/` | Engine SAST, unit tests, and changed-line coverage |
| `apps/bcs/` | BCS/BCN unit tests in fast-fail mode, then unified singlebox coverage with BCS user-story E2E |
| `apps/bcsfuse/` | Unified singlebox coverage with BCS user-story E2E |
| `apps/frontend/` | Frontend CI |
| `apps/proxy/` | sandbox-proxy lint, unit tests, and changed-line coverage |
| singlebox scripts and Backend/BaaS acceptance or E2E paths | singlebox coverage |

GitHub's `Backend unit tests` check runs from
`.github/workflows/backend-unit-tests.yml`; the shared `unit-tests.yml` no longer
owns a Backend job. The dedicated workflow has no `on.paths` filter: every
matching `pull_request`/`push` event creates the workflow and its
`Backend unit tests` job, the change-detection step always runs, and only the
setup/test/upload steps are skipped when no Backend-relevant path changed; the
detection job then reports success. Backend-relevant paths include
`apps/backend/`, `apps/evolution/`, `packages/genome-contracts/`, the Legacy
Skill compatibility entrypoint and the dedicated Backend workflow. The workflow
pathspec regression tests live in
`singlebox/ci/tests/test_unit_test_workflow_diff.py`.
BCS-only edits to the shared workflow
therefore do not run full Backend tests, while Backend workflow edits still run
the unchanged gate.

Public OpenAPI, API and WebSocket changes also run the `E2E Quality Gates`
workflow (`.github/workflows/e2e-gates.yml`). Its gates and the `@e2e_case`
metadata contract are defined in the [E2E standard](../verify/e2e-standard.md):
FEATURE-MAP sync, static E2E lint, base-branch anti-tampering, and coverage for
new Backend `/openapi/v1` and `/api` operations, including the
[legacy-debt baseline](../verify/e2e-standard.md#legacy-api-contracts-and-domain-selection).
Run `python3 tests/e2e/cli.py sync-map` after changing the coverage metadata so
`FEATURE-MAP.md` stays in sync.

The hook only checks committed changes in the pushed ref. Uncommitted working
tree changes are outside the natural boundary of a pre-push hook.

The unified `singlebox/ci/singlebox_coverage.sh` starts one standalone product
stack and reuses it for Backend acceptance and BCS user-story E2E. BCS runs as
an LLVM-instrumented server; the gate requires all BCS E2E stories to pass,
runtime line coverage of at least 60%, method coverage of at least 56%,
100% HTTP endpoint and bcs-cli leaf-command coverage, and E2E changed-line
coverage above 65% for changes with at least 20 instrumentable changed lines in
the BCS E2E scope (no exemption; smaller or out-of-scope changes are reported
only). Within measured Rust files, the [item classifier](../../apps/bcs/scripts/rust_test_cfg.py)
excludes complete lines of recognized items only when their `cfg` requires
`test` or a BCS test feature (`test-utils`, `test-support`). For example,
`any(test, unix)` remains in scope because it also builds on production Unix.
Unrecognized conditions and uncertain item boundaries do not justify an exclusion.
BCS reports merge with `--failure-mode all`: one truncated runtime
profile does not poison the remaining valid profiles, and the report still
fails closed when aggregation produces no valid coverage. Its canonical
artifacts are copied to `singlebox/.dependencies/coverage/singlebox/reports/bcs/`
and are
included in `summary.json`, `summary.md`, and `dashboard.html`. Keep pre-push
and `.github/workflows/singlebox-coverage.yml` pointed at this same entrypoint,
then run `verify_singlebox_coverage_artifacts.py` against the generated report
directory so local pushes and GitHub PRs enforce the same artifact baseline.

The GitHub workflow starts `qdrant/qdrant:v1.20.0` on ports 6333/6334 and exports
`QDRANT_MODE=server`, `QDRANT_URL` and `QDRANT_GRPC_PORT`; native multilingual
BM25 does not support Qdrant Python Local. Before running the same entrypoint
locally, provide an equivalent Server and those connection settings. The workflow
also treats `apps/bcsfuse` changes as Singlebox-relevant.

The BCS unit-test CI gate requires a 100% pass rate and overall line coverage
strictly above 87%. Changed-line coverage must be strictly above 85% when
there are more than 50 instrumentable changed lines; changes with 1–50 such
lines are reported only, and zero instrumentable changed lines are N/A. This
exemption never relaxes the pass-rate or overall-line coverage gates.

### Singlebox Coverage Details

`singlebox/ci/singlebox_coverage.sh` reads
`singlebox/ci/singlebox_coverage_modules.yaml`. With no `--module` arguments it
runs every registered module; focused diagnosis can select one or more modules
with repeated `--module <name>` arguments. The runner starts one standalone
product stack, shares it across Backend acceptance stories and BCS user-story
E2E, then calculates the Core, Router API, and Plugin API denominators declared
by each module.

The per-module non-regression results and the shared-stack evidence are written
to `singlebox/.dependencies/coverage/singlebox/reports/`: `summary.json`,
`summary.md`, `dashboard.html`, acceptance JUnit/logs, Backend and BaaS
coverage reports, plus the copied BCS reports under `bcs/`. GitHub's
`singlebox-coverage-artifacts` artifact uploads that same directory. The
artifact verifier must run against this report directory after the coverage
runner, so local pre-push and PR CI enforce the same result.

Backend and BaaS coverage combines run concurrently with the independent BCS
aggregate. `python_backend_report` and `python_baas_report` are the actual
per-component report durations. `python_coverage_reports` instead measures the
overlap-to-join window, from the first combine launch through the last join, so
it covers essentially `max(Python, BCS)` and is not pure Python producer time.
`bcs_coverage_report` is the independent BCS aggregate duration. None of these
rows should be summed as serial wall-clock time. Before either combine starts,
live Python writers must receive the pre-stop USR1 save (it is mandatory for
BaaS, which has no SIGTERM coverage handler) and `python_services_stop` must
finish, because `coverage combine` deletes the raw `.coverage*` inputs those
writers produce at exit.

`singlebox-coverage.yml` owns Cargo caching through `Swatinem/rust-cache` only;
the separate `actions/cache` entry for `~/.cargo/registry` and `~/.cargo/git` is
gone. `rust-cache` retains registry indexes/archives and git databases, but it
re-materializes `registry/src` and git checkouts, so it is not a byte-for-byte
superset of the removed cache. Workspace crates stay excluded
(`cache-workspace-crates: false`) because they are the source under test.
Coverage profiles are not reused across instrumentation changes: `RUSTFLAGS`,
`CARGO_PROFILE_` and `CARGO_INCREMENTAL` participate in the cache key, and
`singlebox_coverage.sh` deletes `.profraw` files before each run, so
instrumentation/profile changes force a rebuild and stale profiles are not
restored.

When adding a module, add meaningful live acceptance stories, declare the
complete Core/Router/Plugin denominators in
`singlebox/ci/singlebox_coverage_modules.yaml`, establish thresholds from a
fresh focused run, then run the default all-module gate to catch shared-stack
interference. Do not inflate a result by excluding production Core paths or by
adding test-only calls to domain logic.
