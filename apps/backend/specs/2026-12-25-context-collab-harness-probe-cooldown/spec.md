# G2 Collet harness: deterministic probe cooldown for fresh nonempty sessions

## Record and scope

- Owner: Backend `core/task/context_collab` (G2 supervision + L6 product facts).
- Baseline: `refs/heads/dev` at `26ed20fc9926a6a16f67114513437f48cfc0773d`.
- Trigger: a RUNNING Stage dispatched for more than ten minutes still re-read the
  remote session history (`limit=1000`) on every tick while its history was
  nonempty and fresh. In that window missing-work is permanently excluded by the
  nonempty fact and the two stale-work gates have not passed, so the remote read
  could only re-confirm "do not intervene" and recorded no claim. Worst case: 50
  Collets per minute each reading up to 1000 messages.
- Intent: add a deterministic skip-until window for the remote read without
  changing any intervention threshold, identity byte, empty-session claiming,
  no-resend semantics, the 12-hour creation window or the ordinary idle clock.
- Authority: [harness contract](../../src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/harness/README.md)
  and the [G2 ownership spec](../2026-12-04-context-collab-g2-harness/spec.md).

## Implementation

1. **Pure policy (`harness/policy.py`)** — add `probe_deferral()` with no IO:

   ```text
   skip_until = max(newest_message_at + 10min, stage_dispatched_at + 20min)
   ```

   - nonempty with a parseable timestamp → the `max` above, reusing
     `STALE_WORK_MESSAGE_AGE` / `STALE_WORK_RUN_AGE` so the instant is exactly the
     first moment the stale-work rule can admit an action;
   - nonempty without a parseable timestamp → `stage_dispatched_at + 20min`
     (staleness can never be proven without a timestamp);
   - empty or exhausted read → `None`, so the existing immediate missing-work
     claim path is untouched.

2. **Process-local cooldown (`harness/service.py`)** — keep
   `(collet_id, product-harness-v1 action_id) -> skip_until`. The action id is the
   same deterministic identity axis as `intervention_id` (scope, Collet, rollout,
   Stage, state-entry, human-activity, action), so a new dispatch or a new human
   message produces a new key and resumes probing immediately. Entries are pruned
   on every tick after expiry and superseded per Collet; the table is capped at
   1024 entries (well below 1 MiB) and cleared when a non-zero keyset cursor
   wraps back to its first page. A single-page fleet keeps cursor 0, so its
   windows survive across ticks rather than being cleared every minute.

3. **Cooldown hit** — `_next_action` still asks SQL for the epoch probe, but
   inside the window it skips `_read_work_history` and falls straight through to
   the ordinary SQL `claim` evaluation. Provider I/O, retries, stale-work
   reservation and the delivery fence are unchanged on a miss.

4. **Durable payload compatibility (`harness/contracts.py`)** — `HarnessAction`
   carries `state_entered_at` as probe-only metadata. `action_audit_payload()`
   strips it, so the persisted `product-harness@1` claim payload keeps exactly the
   old key set and existing reservations remain readable.

## Verification

- Pure policy tests: `tests/community/core/task/context_collab/test_harness_policy.py`
  (new `probe_deferral` cases plus the existing threshold/identity/frozen-byte
  cases).
- Process-local table and fake-repository tests:
  `tests/community/core/task/context_collab/test_harness_probe_cooldown.py`.
- Real SQL/DI consumer tests: `test_harness_stale_work.py`,
  `test_harness_work_messages.py` and `test_collet_harness.py` under
  `tests/community/repository/task/context_collab/product_relational/`.
- Architecture dependency gate:
  `tests/community/architecture/test_context_collab_harness_boundaries.py`.

## Evidence

- `probe_deferral`, cooldown hit/miss, epoch invalidation, expiry, capacity,
  pagination wrap, empty-history immediate claim and ordinary-idle-inside-window
  behaviour are covered by the tests above.
- The five intervention thresholds, `product-harness-v1:` identity construction,
  `creation_window`, missing-work claim path and no-resend fence are untouched;
  the diff only adds the cooldown layer and strips probe-only metadata from the
  durable action payload.

## Remaining gaps

- Full backend CI, live provider behaviour and multi-replica deployment are not
  asserted by this local change. The cooldown table is per process, matching the
  existing harness deployment; a multi-replica deployment can degrade to the old
  per-replica frequency but never to a worse-than-baseline behaviour.
- A provider-skewed future message timestamp can extend the window up to
  `newest_message_at + 10min`; timestamps are taken from the provider as-is, as
  before.
