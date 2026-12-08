# Avernet review instructions

## What to report

- Report defects introduced or materially worsened by this PR. For each finding,
  cite the relevant code, describe a reachable trigger and its impact, and
  account for existing guards or compatibility paths. Keep unverified concerns
  out of inline findings; note material verification gaps in the summary.
- Reserve **Important** for demonstrated authorization or data-isolation
  failures, sensitive-data exposure, data loss or corruption, key workflow
  regressions, or a compatibility break that blocks a supported upgrade or
  rollback. Use **Nit** only for a demonstrated, low-impact behavior defect,
  such as a misleading but recoverable error message. Do not report style or
  naming preferences. Post at most two Nits.

## What to check

- **Public reproducibility.** Check that supported community build and runtime
  paths still work without private packages, images, endpoints, or unpublished
  configuration. Flag credentials or private data introduced in source,
  fixtures, examples, logs, or errors; do not quote the sensitive values.
- **Published contracts and persisted state.** When a change affects an API,
  event, configuration key, or stored schema, trace actual callers or readers.
  Check existing clients, configuration, and data against the supported
  upgrade and rollback paths. Look for a regression test that exercises the
  changed behavior at the affected boundary, including rejection or recovery
  when relevant.
- **Ownership and composition.** When behavior moves across domains, services,
  or plugins, check that the authoritative state and policy still belong to
  their owning component. Trace how the affected supported profiles select
  implementations; core code should not select a concrete provider or depend
  on transport details.

## What not to repeat

- Skip formatting, lint, and other mechanical issues already enforced by
  required CI on the PR's target branch. Do not assume a gate runs on every
  branch or that it checks runtime behavior.
- Do not comment on mechanical churn in generated files, snapshots, or
  lockfiles. Review the source change or flag a concrete change to behavior,
  dependency provenance, or reproducibility instead.
