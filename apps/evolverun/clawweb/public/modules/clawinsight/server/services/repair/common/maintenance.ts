import { type IDatabase } from "@avernet/clawweb-shared/server/db";
import { DistributedLockRepository } from "@avernet/clawweb-shared/server/repositories/distributed-lock-repository";
import { DistributedLockService, DistributedLeaseLostError } from "@avernet/clawweb-shared/server/services/distributed-lock";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import type { AgentControlPlaneEnvironment } from "./task-control-plane.js";

export function createMaintenance(
  db: IDatabase,
  controlPlaneEnvironment: AgentControlPlaneEnvironment,
  scope: "session-recovery" | "runtime-repair",
  intervalMs: number,
  run: (assertHeld: () => void) => Promise<void>,
  operation: "maintenance" | "execution_monitor" = "maintenance",
) {
  const scene = scope.replace("-", "_") + "_" + operation;
  const maintenanceLocks = new DistributedLockService(new DistributedLockRepository(db));
  const maintenance = async (): Promise<void> => {
    let startedAtMs: number | undefined;
    let context: { environment: string; stateVersion?: number } = { environment: controlPlaneEnvironment };
    try {
      await maintenanceLocks.withLease(
        {
          environment: controlPlaneEnvironment,
          scene: scene,
          tenantId: "__global__",
          resourceKey: "scan",
          leaseMs: 120_000,
          renewEveryMs: 20_000,
          minIntervalMs: intervalMs,
        },
        async (lease) => {
          startedAtMs = Date.now();
          context = { environment: controlPlaneEnvironment, stateVersion: lease.version };
          lease.assertHeld();
          logRepairEvent(scope, scene, "scan_started", context);
          await run(() => lease.assertHeld());
          lease.assertHeld();
          // Scan completion is recorded while ownership is held, before release.
          logRepairEvent(scope, scene, "scan_completed", {
            ...context,
            outcome: "succeeded",
            elapsedMs: Date.now() - startedAtMs,
          });
        },
      );
    } catch (error) {
      logRepairEvent(scope, scene, error instanceof DistributedLeaseLostError ? "lease_lost" : "maintenance_failed", {
        ...context,
        outcome: "failed",
        ...(startedAtMs === undefined ? {} : { elapsedMs: Date.now() - startedAtMs }),
        ...repairLogError(error),
      });
      throw error;
    }
  };
  return maintenance;
}
