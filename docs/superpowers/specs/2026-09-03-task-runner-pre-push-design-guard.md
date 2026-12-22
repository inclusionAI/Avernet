# TaskRunner Pull-Request Design Guard

## 1. Decision Summary

The read-only `TaskRunner design guard` job reports structural differences to
reviewers. GitHub CODEOWNERS and the `dev` ruleset, not the script, decide who
must approve. The job never queries the author, maintains exemptions, or writes
commit statuses. A green job is not an approval.

## 2. Trigger Boundary

Run on `pull_request` to `dev` (opened, synchronize, reopened and ready for
review). Keep the native check on unrelated PRs; do not filter workflow paths.
The first step compares the event base and head SHAs. If fewer than 300 files
are returned and neither current nor previous names match a protected source
or control file, the job succeeds without checkout. Missing, capped or
unavailable results require full evaluation. Keep the workflow path set in
sync with the manifest and control files.

## 3. Review Policy

Require code owner review on `dev` for the exact TaskRunner source, workflow,
checker and manifest paths in `.github/CODEOWNERS`. This includes method-body
changes and is independent of the AST result. This change does not assign
owners to CODEOWNERS itself or change existing documentation ownership.

Unlike a target-context workflow, the workflow and checker run from the PR
merge revision. Review of changes to these files is therefore essential. Use
only `contents: read`, no secrets, and no persisted checkout credentials. The
checker reads the manifest from the base SHA and inspects source as Git blobs,
not by importing the backend. The three-dot diff includes both rename paths. During migration only, if the
base lacks the new manifest and the diff moves it from `singlebox/ci/`, the
checker reads the old blob from the base, never the PR's proposed rules.

Backend AST and Git tests live in
`apps/backend/tests/community/architecture/test_task_design_guard.py`.
Run the independent workflow contract with
`python3 -I scripts/test_task_design_guard_workflow.py` (requires Node.js).

## 4. Guard Control Files

Report changes to these files for review, including in mixed source PRs:

- `.github/workflows/task-design-guard.yml`
- `apps/backend/scripts/task_design_guard.json`
- `apps/backend/scripts/task_design_guard.py`
- `docs/superpowers/specs/2026-09-03-task-runner-pre-push-design-guard.md`

## 5. Protected Surface

The protected-surface manifest remains
`apps/backend/scripts/task_design_guard.json`. The initial policy protects:

```text
agentclaw.community.core.task.task_runner.task_runner.TaskRunner
  __init__
  set_delivery
  start_run
```

The manifest identifies symbols only. Parameter lists, annotations,
decorators, fields, and source text are extracted from the trusted base and PR
head revisions.

## 6. Structural Rules

For `TaskRunner`, warn when the head:

- removes or renames the class;
- changes its base classes or class decorators;
- adds, removes, or changes a directly declared class field; or
- adds any directly declared method, including private and dunder methods.

For `__init__`, `set_delivery`, and `start_run`, warn when the head:

- removes or renames the method;
- changes `def` to `async def` or the reverse;
- changes decorators;
- changes parameter names, order, kinds, defaults, or annotations; or
- changes the return annotation.

Method bodies and docstrings are excluded from fingerprints. Comments,
whitespace, local variables, control flow, and called functions may change.

The checker uses Python's standard-library `ast` module and never imports the
Backend module. Normalized AST rendering excludes source locations so
formatting movement does not create a violation.

## 7. Result Contract

| Exit | Meaning | Native check |
| --- | --- | --- |
| 0 | No change, or advisory structural/control changes | Pass, annotate findings |
| 1 | Protected PR source cannot be parsed (`TRG901`) | Fail |
| 2 | Checker cannot establish a comparison | Warn, summarize and pass (fail-open) |

Checkout failures and unexpected exit codes fail the job. No custom status
or `pull_request_target` exception is needed.

## 8. Rollout and Verification

Check unrelated, structural, syntax-error and control-file PRs. Verify owner
review requests and enforcement independently on a PR after the ownership
rules land. If requiring CI, select the native `TaskRunner design guard` check
from GitHub Actions, not a legacy commit status. Before rollback, remove any
requirement for a check that will no longer run.

## 9. Architecture Alignment

This guard supports Architecture Constitution Rules 16 and 17 by distinguishing
a selected constrained surface from flexible implementation details and by
making structural changes visible before they enter `dev`. It remains a narrow
governance policy for a concrete class; it does not reclassify `TaskRunner` as
a Service API or Plugin API and does not replace conformance tests.
