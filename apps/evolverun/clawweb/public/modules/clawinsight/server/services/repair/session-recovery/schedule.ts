import type { RecoveryStoredTask } from './task-contracts.js';
import type { EffectResumePolicy } from './effect-resume.js';

export type RecoveryScheduleTarget = Pick<RecoveryStoredTask['request']['target'], 'entity_id' | 'bot_id' | 'env'>;
export const RECOVERY_CAPACITY_RETRY_MS = 30_000;
export type RecoveryCapacityState = 'free' | 'held' | 'releasing';
export type RecoveryMaintenanceKind = 'normal' | 'owner_expiry' | 'cleanup';
export type RecoveryMaintenanceCheck = { at: number; kind: RecoveryMaintenanceKind };
export type RecoveryScheduleState = Pick<RecoveryStoredTask, 'taskId' | 'request' | 'status' | 'phase' | 'version'
  | 'quotaPool' | 'controlPlaneEnvironment' | 'execution' | 'executionNo' | 'executionRetry'
  | 'effectWait' | 'effectResumeSlot' | 'observationDeadlineAt' | 'requiresFreshObservation'
  | 'ownerDeadlineAt' | 'ownerCardExpiryUpdate' | 'completionReason'> & { publicBaseUrl?: string };

export function recoveryTaskFinished(task: Pick<RecoveryScheduleState, 'status'>): boolean {
  return ['completed', 'failed', 'canceled'].includes(task.status);
}

/** Independent deadlines must not be postponed by capacity backoff. No polling for dormant Owner waits. */
export function nextRecoveryCheck(task: RecoveryScheduleState, capacity: RecoveryCapacityState, retryAt: number | null,
  policy: EffectResumePolicy | null, now: number): number | null {
  return nextRecoveryMaintenance(task, capacity, retryAt, policy, now)?.at ?? null;
}

/** Classification describes only the earliest work; all independent obligations stay on the Task. */
export function nextRecoveryMaintenance(task: RecoveryScheduleState, capacity: RecoveryCapacityState, retryAt: number | null,
  policy: EffectResumePolicy | null, now: number): RecoveryMaintenanceCheck | null {
  const checks: RecoveryMaintenanceCheck[] = [];
  const add = (at: number, kind: RecoveryMaintenanceKind = 'normal') => checks.push({ at, kind });
  const startAt = (at: number) => add(Math.max(at, retryAt ?? 0));
  if (capacity !== 'free' && task.execution) add(now + RECOVERY_CAPACITY_RETRY_MS);
  if (task.effectResumeSlot) add(now + RECOVERY_CAPACITY_RETRY_MS);
  if (task.status === 'waiting_owner' && typeof task.ownerDeadlineAt === 'number' && Number.isFinite(task.ownerDeadlineAt))
    add(task.ownerDeadlineAt, 'owner_expiry');
  if (recoveryTaskFinished(task) && task.ownerCardExpiryUpdate) add(task.ownerCardExpiryUpdate.nextAttemptAt, 'cleanup');
  if (task.status === 'running') {
    if (task.executionRetry?.retryAt && task.execution?.state !== 'ended'
      && task.executionRetry.executionId === task.execution?.executionId) add(now);
    if (['observe', 'verify'].includes(task.phase) && task.observationDeadlineAt !== null && !task.requiresFreshObservation)
      add(task.observationDeadlineAt);
    if (!task.execution || task.execution.state === 'ended') startAt(task.executionRetry?.retryAt || now);
    if (task.effectResumeSlot?.lastExecutionNo === undefined && task.effectResumeSlot && task.effectWait)
      add(policy ? task.effectWait.firstAt + policy.windowSeconds * 1000 : now);
  }
  if (task.status === 'waiting_effect' && policy) {
    const wait = task.effectWait;
    // Legacy waits need their existing report reconstruction once selected by maintenance.
    if (!wait) add(now);
    else {
      const deadline = wait.firstAt + policy.windowSeconds * 1000;
      const next = wait.sinceAt + policy.intervalSeconds * 1000;
      add(wait.resumes >= policy.maxResumes || next >= deadline ? now : deadline);
      if (!task.effectResumeSlot && wait.resumes < policy.maxResumes && next < deadline) startAt(next);
    }
  }
  if (!checks.length) return null;
  const earliest = checks.reduce((left, right) => right.at < left.at ? right : left);
  return { at: Math.max(now, earliest.at), kind: recoveryTaskFinished(task) ? 'cleanup' : earliest.kind };
}
