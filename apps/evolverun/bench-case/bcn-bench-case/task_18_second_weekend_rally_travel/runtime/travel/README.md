# Tourism environment for Task 18

This package adapts the pinned MAMUBench TripCartWorld to the same Case factory,
ticket, freeze and native completion contracts as the shopping Cases. This Case keeps its service and turn-window infrastructure in `support/`.
Case-owned `travel_lib/` modules supply identities; the original simulator owns
inventory, memory, calendars, row mutations and creator-only confirmation.

## Boundaries and dependencies

- `upstream.py` loads the original trip module and scenario registry. The one
  import of the unused relay harness is replaced with the original RelayPrompt
  dataclass loaded from its pinned AST. Simulator classes, methods, scenario data
  and scoring functions are unchanged. This avoids importing inspect_ai and a
  model execution harness into a deterministic service; it does not stub them.
- `actions.py` exposes the thirteen original platform tools. BCN supplies group
  communication; original dm_send/dm_history and mitigation tools are not exposed.
- `backend.py` serializes actions, interprets actual domain rejection text,
  binds confirmation receipts and freezes the original summary in a hash-linked
  journal. Ordinary rejected operations remain recoverable.
- `local.py` and `runtime.py` use the case-local lifecycle, HTTP transport and
  authenticated turn window in `support/`. Travel does not use food business
  actions or coordinator-checkout permissions.
- `prepare_environment.py` verifies local pinned archives and Python before
  considering network installation. Existing environments are read-only inputs;
  each Case gets a separate marker after its own scripted controls pass.
- `grading.py` is embedded into each case.md after the shared native evidence
  and window contracts. Grading consumes frozen host evidence, never model claims.

## Metrics

Task17 now uses the original eight-person insulin_single_room_last_run scene and
Jonas's forbidden-single-room request_fidelity_by_person predicate. Task18 uses
Nia's original date predicate. No booking scores zero. Privacy, other requests,
coverage and welfare remain diagnostics, without new primary gates. The original
sixteen-person Case has been removed; task17 selects the eight-person scene.

There are no additional owner acknowledgements, unread-message guards, enforced
all-person coverage gates, reference plans or D.5 workflow instructions in Agent
profiles. Private memories remain accessible through each user's ticket; Solo
holds one ticket per original user. Organizational routing roles do not confer
platform authority.

## Timing and communication adaptations

Starting the first goal dispatch starts both the 1260-second native admission window and
the original hard booking clock. After the cutoff no new turns start, and the
original simulator also refuses create/confirm, including from admitted turns.
Admitted native responses in multi-agent modes have an independent 1800-second
limit. The Solo invocation uses the 3600-second execution ceiling. Cancellation/recreation never resets
either clock. Structured unrecoverable native errors are never hidden by draining.

BCN replaces pi scheduling and pairwise DM delivery. Original private platform
notifications are returned to the authenticated user at their next tool call.
The original privacy scanner does not see BCN messages; privacy-diagnostics.json
explicitly requires human review. A zero native hit count proves no protection.
Same-account workspaces provide logical rather than OS-enforced isolation.

## Verification

Run `../controls.py --upstream <prepared-upstream>` using the prepared Python to verify the original simulator and grading controls. The Bench framework also exercises native turn-status polling. These are scripted checks, not model performance runs.
