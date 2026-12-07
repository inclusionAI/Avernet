# 0029: Co-release Evolution control with Backend, not its execution

**Status:** Proposed successor to the deployment boundary in [ADR 0021](0021-evolution-control-plane-in-apps-evolution.md). Legacy remains the default deployment; the opt-in candidate-only Backend/ARCA path is implemented in source, not yet accepted in pre-release.

**Context.** Bot authorization already belongs to Backend. A dedicated control app adds a relay and a second release to operate; embedding its entire process would instead bring a scheduler, a process-locked database and verification callbacks into every Backend replica.

**Decision for migration.** Route public operations through Gateway to Backend. Backend owns one durable control state and authorizes narrowly scoped jobs. A Backend lifecycle task claims one stage at a time per process through shared SQL and calls ARCA to create, run and clean up a disposable sandbox. No separate polling service or application is deployed; only sandbox images are released independently. Independently version strategy and evaluation images; register metadata, never author code, in the control process. The strategy can submit a candidate but cannot grant evaluation or promotion authority. Preserve one writer during cutover, not two implementations of the same operations.

**Consequences.** Backend still pays for control requests, persistence and dispatch; resource isolation and capacity must be measured with the actual executor. Releasing a plugin must not require releasing Backend. Replacing the standalone deployment is gated on shared storage, lease/restart behavior, isolation and reversible cutover in the [migration specification](../specs/2026-12-03-evolution-backend-control/spec.md).
