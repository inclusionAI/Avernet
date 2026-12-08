---
agent: tc-review
status: accepted-simplification
created: 2026-11-30
iteration: 3
---

# Spec: bound candidate pages for queued periodic scans

## User scope and accepted boundary
The user explicitly requests minimum changes and accepts the existing durable
queue's at-least-once behavior in extreme lease/process-pause scenarios. Revert
all added generic execution contexts, claim-attempt checks, unexpired-lease
checks and lease-loss stop notifications. Do not change the existing queue
worker, repository, protocols, registry, heartbeat, outcomes or diagnostics.

## Public changes
- Change list_caller_token_refresh_candidates default limit from100 to20 in
  the expert instance repository implementation and its protocol.
- Retain existing validation bounds, expiry/status/environment predicates, UTC
  cutoff, cursor ordering and row representation.
- Add a real repository pagination regression proving default20 followed by5
  remaining rows, without duplication.

## Corporate integration boundary
The corporate adopter registers an ordinary handle(payload) handler, uses a
fixed active idempotency key and the existing TaskWorker claim/heartbeat/
Reschedule behavior. No generic public queue extension is needed. Corporate
scan callsites pass limit20 and keep existing per-instance IAM/ASC row locks.
Existing engine/provider exclusions remain; no new Teclaw ledger behavior.

## Accepted failure semantics
The existing queue coordinates normal active ownership but can invoke handlers
again after lease expiry or process recovery. There is no new attempts fence,
strict expired-lease renewal guard or handler lease-loss notification. External
outbound installation and SQL commit remain non-atomic. Do not claim exactly-once
external effects or immediate interruption of sync work.

## Verification and delivery
Run caller expiry/pagination regression, unchanged full queue tests and the
source-size architecture gate; Ruff and diff-check. Root independently checks
full CI/coverage at final head. One task commit per repository; source PR uses
GitHub inclusionAI/Avernet to REL20261201, with no merge/deploy. Reports preserve
previous iterations as superseded evidence, not final behavior.
