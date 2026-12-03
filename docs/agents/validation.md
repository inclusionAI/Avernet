# Push and CI validation

Read before pushing or changing test/CI gates. Commands below run from the
repository root. Backend and other module guides select the affected checks.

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
detection job then reports success. BCS-only edits to the shared workflow
therefore do not run full Backend tests, while Backend workflow edits still run
the unchanged gate.

The hook only checks committed changes in the pushed ref. Uncommitted working
tree changes are outside the natural boundary of a pre-push hook.

GitHub's `Singlebox Coverage` workflow detects relevant changes and calls
[Backend Singlebox](../../.github/workflows/backend-singlebox.yml) and
[BCS Singlebox](../../.github/workflows/bcs-singlebox.yml) on separate runners.
Each can also be dispatched individually from Actions. The existing
`Singlebox coverage` required check waits for both results. A failure,
cancellation, or unexpected skip fails the check. Relevant PRs and pushes
run both workflows so cross-service acceptance retains its existing trigger
scope.

Backend Singlebox runs `singlebox/ci/singlebox_coverage.sh --backend-only`.
It starts the shared stack, including BCS for ownership and repair fixtures,
then gates Backend acceptance and Backend/BaaS coverage.
BCS Singlebox runs `apps/bcs/scripts/e2e_coverage.sh` with the standalone
BCS, BCSFuse and Bot stack. It gates the BCS stories, at least 54% runtime line
coverage, at least 48% method coverage, and 100% HTTP endpoint and bcs-cli
leaf-command coverage. The changed-line gate requires above 65% once a change
has at least 20 instrumentable lines in scope. PRs use the merge commit's
first parent and pushes use the event's before ref. The BCS CI report measures
profiles from its own E2E run.

The local and pre-push default remains the combined
`bash singlebox/ci/singlebox_coverage.sh` entrypoint. It shares the stack and
combines BCS profiles collected across the full run. BCS reports merge
profiles with `--failure-mode all` and fail when no usable profiles remain.

Both GitHub workflows start `qdrant/qdrant:v1.20.0` and export
`QDRANT_MODE=server`, `QDRANT_URL` and `QDRANT_GRPC_PORT` because native
multilingual BM25 requires a Qdrant server. When running these paths locally,
provide the equivalent server and connection settings.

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

The per-module results, JUnit and Python coverage reports are written to
`singlebox/.dependencies/coverage/singlebox/reports/` and uploaded by the
Backend workflow as `backend-singlebox-artifacts-attempt-N`. The BCS workflow
uploads from `apps/bcs/target/cov-e2e/` as `bcs-singlebox-artifacts-attempt-N`.
Job reruns create reports under a new attempt number, preserving earlier
reports. Each workflow checks its own reports with
`verify_singlebox_coverage_artifacts.py`.

In the combined local run, Backend and BaaS coverage combines run concurrently
with BCS aggregation. `python_backend_report` and `python_baas_report` are the actual
per-component report durations. `python_coverage_reports` instead measures the
overlap-to-join window, from the first combine launch through the last join, so
it covers essentially `max(Python, BCS)` and is not pure Python producer time.
`bcs_coverage_report` is the independent BCS aggregate duration. None of these
rows should be summed as serial wall-clock time. Before either combine starts,
live Python writers must receive the pre-stop USR1 save (it is mandatory for
BaaS, which has no SIGTERM coverage handler) and `python_services_stop` must
finish, because `coverage combine` deletes the raw `.coverage*` inputs those
writers produce at exit.

The shared CI setup action caches Cargo dependencies through `Swatinem/rust-cache`;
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
