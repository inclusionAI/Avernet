# ADR-0019: Accepted device failure (SKIPPED) and SUCCESS ≠ full capacity

## Status

accepted

## Date

2026-11-30

## Applies to

all

## Context

A publish is accepted device-by-device: one failed sandbox fails its batch, and
`_check_stage_advancement` then marks the whole publish `FAILED` and rewrites
every still-`PENDING` record of every batch to `FAILED`.

Retrying a device (ADR for the retry endpoint, PR #4417) recovers the case where
the provider failure is transient. It cannot recover a failure that is not
transient — a broken provider template, a device that cannot be provisioned at
all. Before this decision the only remaining recourse was a whole-publish retry,
which re-provisions every device: expensive, disruptive to healthy devices, and
pointless when the underlying cause persists.

Operators therefore need to *accept* a device failure in order to finish a
publish. The question this ADR settles is what that acceptance is allowed to
change, and what it must not.

Two candidate designs were rejected:

- **Mark the device `ACTIVE`** (the `admin/force-success` approach). It makes the
  fleet look whole while nothing runs, and no later process corrects it:
  health checks are read-only on device status. Permanent, silent capacity loss.
- **Add a terminal `PARTIAL` publish status.** Honest, but touches the publish
  state machine and every consumer that switches on `PublishStatus`.

## Decision

1. **A new terminal record result `SKIPPED`** (`api/publish_manage/_enums.py`).
   It means "executed, failed, and an operator explicitly accepted the failure".
   Transition: `FAILED → SKIPPED`, operator-initiated only.

2. **The device row is not touched.** A skipped device stays `FAILED`; no
   `provider_device_id` is written and no PaaS call is made. Acceptance is
   recorded on the publish record (`extra_config.skip_reason`, `skip_operator`,
   `skip_at`, with the original failure text kept in `result_message`), not by
   rewriting device state.

3. **Only `FAILED` blocks a batch.** `_check_batch_completion` keys its verdict
   on `PublishRecordResult.FAILED` explicitly, so a `SKIPPED` record lets the
   batch reach `COMPLETED` and the normal stage-advancement path continue.

4. **Skip must repair the failure cleanup, not just flip one record.** When a
   stage fails, later batches' records are rewritten to `FAILED` and so are no
   longer `PENDING`. `_resume_after_skip` rolls those never-executed records
   back to `PENDING` (clearing `cleanup_reason`), re-opens `FAILED` batches
   without touching `COMPLETED` ones, moves the publish `FAILED → ACTIVE` by
   compare-and-set, and re-runs `_check_batch_completion`. Without this, a skip
   either leaves the publish failed or completes batches that execute zero
   devices.

5. **`SUCCESS` means the publish finished, not that capacity was reached.**
   Because the skipped device keeps `FAILED`, bot status still follows the
   existing D-04 aggregation (`active_count >= 1 → ACTIVE`); a bot with one
   skipped device and N healthy devices reads `ACTIVE` without any faking, and a
   publish whose only device was skipped leaves the bot `FAILED` — which is
   correct, nothing is running. The publish-side gap is surfaced explicitly via
   `PublishProgressResponse.skipped_devices` and `replica_shortfall`
   (expected minus actually-succeeded records).

6. **`reason` is mandatory** (1–512 chars) on both skip endpoints. Accepting a
   failure without recording why is how silent capacity loss happens.

## Consequences

**Positive:** a publish with an unrecoverable device failure can be finished
without re-provisioning everything; no device state is fabricated, so DB, audit
and health-check surfaces keep telling the truth; the capacity gap remains
queryable (`skipped_devices`, `replica_shortfall`) and is logged at WARNING.

**Negative:** `PublishStatus.SUCCESS` is no longer sufficient to conclude that
`replica_desired` devices are running — consumers that treat `SUCCESS` as
"full capacity" must consult `replica_shortfall` (or the device list) instead.
Two statuses now describe a skipped failure (record `SKIPPED`, device `FAILED`)
and both must be documented.

**Risks:** operators may skip routinely to clear blocked publishes; mitigated
only by the mandatory reason, the recorded operator/time, and the WARNING log —
there is no approval gate on skip. A skipped device is not retried
automatically, so it stays `FAILED` until someone acts; that is intended but
must not be mistaken for "will fix itself".

## Evidence

- community: `src/secbaas/community/api/publish_manage/_enums.py` — `PublishRecordResult.SKIPPED` and its transition note
- community: `src/secbaas/community/core/service/publish_manage/_publish_service.py` — `_check_batch_completion` (only FAILED blocks), `skip_device`, `skip_failed_devices`, `_resume_after_skip`, `replica_shortfall`
- community: `src/secbaas/community/core/repository/publish_record/_orm_repository.py` — `try_mark_skipped` (compare-and-set on FAILED, device untouched)
- community: `src/secbaas/community/api/publish_manage/_models.py` — `PublishProgressResponse.skipped_devices` / `replica_shortfall`
- community: `src/secbaas/community/core/service/bot_manage/_bot_service.py` — D-04 aggregation (`active_count >= 1 → ACTIVE`)
- `PublishRecordResult` is governed by ADR-0004; this ADR extends it with `SKIPPED`
- Stage-failure semantics come from ADR-0005