import type { RecoveryMaintenanceTask, RecoveryStoredTask } from "./task-contracts.js";

/** A conservative database-only gate; business actions recheck the full current task. */
export function recoveryMaintenanceNeedsDetails(task: RecoveryMaintenanceTask | RecoveryStoredTask, now: number): boolean {
  if (task.status !== "running") return false;
  if (task.executionRetry?.retryAt && task.execution?.state !== "ended") {
    return task.executionRetry.executionId === task.execution?.executionId;
  }
  return (["observe", "verify"].includes(task.phase) && task.observationDeadlineAt !== null
      && task.observationDeadlineAt <= now && !task.requiresFreshObservation)
    || ((!task.execution || task.execution.state === "ended") && (task.executionRetry?.retryAt ?? 0) <= now);
}
