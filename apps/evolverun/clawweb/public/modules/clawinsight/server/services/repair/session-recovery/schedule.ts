import type { RecoveryStoredTask } from './task-contracts.js';
import type { EffectResumePolicy } from './effect-resume.js';

export const RECOVERY_SCHEDULE_KEY = 'session_recovery_schedule';
export const RECOVERY_CAPACITY_RETRY_MS = 30_000;
export type RecoveryScheduleTarget = Pick<RecoveryStoredTask['request']['target'], 'entity_id' | 'bot_id' | 'env'>;
export type RecoveryScheduleRouting = { version: number; all: boolean; bots: RecoveryScheduleTarget[] };
export type RecoveryCapacityState = 'free' | 'held' | 'releasing';
export type RecoveryScheduleState = Pick<RecoveryStoredTask, 'taskId' | 'request' | 'status' | 'phase' | 'version'
  | 'quotaPool' | 'controlPlaneEnvironment' | 'execution' | 'executionNo' | 'executionRetry'
  | 'effectWait' | 'effectResumeSlot' | 'observationDeadlineAt' | 'requiresFreshObservation'> & { publicBaseUrl?: string };

export function parseRecoveryScheduleRouting(raw: string, version: number): RecoveryScheduleRouting {
  const value = JSON.parse(raw);
  if (!value || typeof value !== 'object' || Array.isArray(value) || typeof value.all !== 'boolean'
    || !Array.isArray(value.bots) || value.bots.length > 100
    || Object.keys(value).some(key => !['all', 'bots'].includes(key))) throw new Error('Invalid recovery schedule routing');
  for (const bot of value.bots) {
    if (!bot || typeof bot !== 'object' || Object.keys(bot).some(key => !['entity_id', 'bot_id', 'env'].includes(key))
      || typeof bot.entity_id !== 'string' || !bot.entity_id || bot.entity_id.length > 128
      || typeof bot.bot_id !== 'string' || !bot.bot_id || bot.bot_id.length > 128
      || !['pre', 'prod'].includes(bot.env)) throw new Error('Invalid recovery schedule Bot identity');
  }
  return { version, all: value.all, bots: value.bots };
}

export function usesRecoverySchedule(route: RecoveryScheduleRouting, target: RecoveryScheduleTarget): boolean {
  return route.all || route.bots.some(bot => bot.entity_id === target.entity_id && bot.bot_id === target.bot_id && bot.env === target.env);
}

export function recoveryTaskFinished(task: Pick<RecoveryScheduleState, 'status'>): boolean {
  return ['completed', 'failed', 'canceled'].includes(task.status);
}

/** Independent deadlines must not be postponed by capacity backoff. No polling for dormant Owner waits. */
export function nextRecoveryCheck(task: RecoveryScheduleState, capacity: RecoveryCapacityState, retryAt: number | null,
  policy: EffectResumePolicy | null, now: number): number | null {
  const checks: number[] = [];
  const startAt = (at: number) => checks.push(Math.max(at, retryAt ?? 0));
  if (capacity !== 'free' && task.execution) checks.push(now + RECOVERY_CAPACITY_RETRY_MS);
  if (task.effectResumeSlot) checks.push(now + RECOVERY_CAPACITY_RETRY_MS);
  if (task.status === 'running') {
    if (task.executionRetry?.retryAt && task.execution?.state !== 'ended'
      && task.executionRetry.executionId === task.execution?.executionId) checks.push(now);
    if (['observe', 'verify'].includes(task.phase) && task.observationDeadlineAt !== null && !task.requiresFreshObservation)
      checks.push(task.observationDeadlineAt);
    if (!task.execution || task.execution.state === 'ended') startAt(task.executionRetry?.retryAt || now);
    if (task.effectResumeSlot?.lastExecutionNo === undefined && task.effectResumeSlot && task.effectWait)
      checks.push(policy ? task.effectWait.firstAt + policy.windowSeconds * 1000 : now);
  }
  if (task.status === 'waiting_effect' && policy) {
    const wait = task.effectWait;
    // Legacy waits need their existing report reconstruction once selected by maintenance.
    if (!wait) checks.push(now);
    else {
      const deadline = wait.firstAt + policy.windowSeconds * 1000;
      const next = wait.sinceAt + policy.intervalSeconds * 1000;
      checks.push(wait.resumes >= policy.maxResumes || next >= deadline ? now : deadline);
      if (!task.effectResumeSlot && wait.resumes < policy.maxResumes && next < deadline) startAt(next);
    }
  }
  return checks.length ? Math.max(now, Math.min(...checks)) : null;
}
