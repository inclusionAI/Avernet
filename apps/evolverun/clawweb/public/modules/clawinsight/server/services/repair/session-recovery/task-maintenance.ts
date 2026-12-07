import type { AgentControlPlaneEnvironment } from '../common/task-control-plane.js';
import { logRepairEvent, repairLogError } from '../common/logging.js';
import type { RecoveryMaintenanceTask, RecoveryStoredTask, RecoveryTaskStore, RecoveryMaintenancePolicy } from "./task-contracts.js";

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

/** Unavailable is distinct from disabled: keep cleanup running without making new policy decisions. */
export async function readRecoveryMaintenancePolicy(tasks: RecoveryTaskStore, environment: AgentControlPlaneEnvironment): Promise<RecoveryMaintenancePolicy> {
  try { return { available: true, config: await tasks.effectResumeConfig?.(environment) ?? null }; }
  catch (error) {
    logRepairEvent('session-recovery', 'session_recovery_maintenance', 'effect_resume_config_unavailable', { environment, ...repairLogError(error) });
    return { available: false };
  }
}
