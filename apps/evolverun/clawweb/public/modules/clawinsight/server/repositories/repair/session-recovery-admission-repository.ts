import { SessionRecoveryScheduleRepository } from './session-recovery-schedule-repository.js';
import { recoveryTaskFinished } from '../../services/repair/session-recovery/schedule.js';
import { readRecoveryScheduleRouting, assertRecoveryScheduleRouting, deferRecoverySchedule, usesRecoverySchedule, type RecoveryScheduleRouting } from './session-recovery-schedule-migration.js';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { RecoveryStoredTask, RecoveryTaskDuplicate } from '../../services/repair/session-recovery/task-contracts.js';
import { SessionRecoveryError, scheduleUnavailable } from '../../services/repair/session-recovery/errors.js';
import { SESSION_RECOVERY_QUOTA_KEY, invalidQuotaConfiguration, parseRecoveryQuota,
  RecoveryAdmissionError } from '../../services/repair/session-recovery/quota.js';
import { recoveryCreationQueue, RecoveryCreationQueue } from '../../services/repair/session-recovery/creation-queue.js';
import { sameRecoveryCreation } from '../../services/repair/session-recovery/task-identity.js';
import { readRecoveryQuotaUsage, resolveLegacyRecoveryPool } from './session-recovery-quota-usage.js';
import { logRepairEvent } from '../../services/repair/common/logging.js';

const repairQueue = new RecoveryCreationQueue();

/** One process worker covers checking, preparation, persistence and uncertain-result verification. */
export class SessionRecoveryAdmissionRepository {
  constructor(private readonly db: IDatabase, private readonly queue: RecoveryCreationQueue = recoveryCreationQueue) {}

  private async configuration() {
    const [row] = await this.db.query<{ enabled: number; config_json: string }>(
      'SELECT enabled, config_json FROM ce_app_config WHERE config_key = ?', [SESSION_RECOVERY_QUOTA_KEY]);
    if (!row || Number(row.enabled) === 0) return null;
    if (Number(row.enabled) !== 1) return invalidQuotaConfiguration();
    return parseRecoveryQuota(row.config_json);
  }

  private async existing(task: RecoveryStoredTask): Promise<boolean> {
    const [row] = await this.db.query<{ task_type: string; config_json: string }>(
      'SELECT task_type, config_json FROM ce_tasks WHERE task_id = ?', [task.taskId]);
    if (row?.task_type !== 'session_recovery') return false;
    if (!sameRecoveryCreation(JSON.parse(row.config_json) as RecoveryTaskDuplicate, task))
      throw new SessionRecoveryError(409, 'invalid_session_recovery', '同一投递标识的请求内容不一致');
    return true;
  }

  /** Re-entry uses the same process worker as creation, through durable reservation/uncertain commit checks. */
  async reserve<T>(task: RecoveryStoredTask, save: (route: RecoveryScheduleRouting) => Promise<T | null>,
    verify: () => Promise<T | null>, rejectWhenFull = false): Promise<T | null> {
    const schedules = new SessionRecoveryScheduleRepository(this.db);
    const initial = await readRecoveryScheduleRouting(this.db);
    if (!usesRecoverySchedule(initial, task.request.target)) return save(initial);
    const config = await this.configuration();
    const work = async (): Promise<T | null> => {
      const route = await readRecoveryScheduleRouting(this.db);
      if (!usesRecoverySchedule(route, task.request.target)) return save(route);
      const row = await schedules.row(task.taskId);
      if (!row && !recoveryTaskFinished(task)) throw scheduleUnavailable();
      if (row?.capacity_state === 'releasing' || (row?.capacity_retry_at_ms && Number(row.capacity_retry_at_ms) > Date.now())) return null;
      const current = await this.configuration();
      if ((!row || row.capacity_state === 'free') && current) {
        const pool = task.quotaPool ?? await resolveLegacyRecoveryPool(this.db, task.request.target);
        if (pool !== 'high' && pool !== 'normal' && pool !== 'repair') return invalidQuotaConfiguration();
        const usage = await readRecoveryQuotaUsage(this.db, task.request.target, pool, route);
        const limits = current[pool === "repair" ? "normal" : pool];
        const reason = usage.botUsed >= limits.bot ? 'bot_full' : usage.poolUsed >= limits.total ? 'pool_full' : undefined;
        if (reason) {
          if (rejectWhenFull) throw new RecoveryAdmissionError(reason);
          await deferRecoverySchedule(this.db, schedules, task.taskId, task.version, route);
          return null;
        }
      }
      try { return await save(route); }
      catch (error) { const committed = await verify(); if (committed) return committed; throw error; }
    };
    try { return config ? await (task.quotaPool === "repair" ? repairQueue : this.queue).run(config.admission, work) : await work(); }
    catch (error) {
      if (error instanceof SessionRecoveryError && error.code === 'recovery_schedule_conflict') return null;
      if (!rejectWhenFull && error instanceof RecoveryAdmissionError) {
        await deferRecoverySchedule(this.db, schedules, task.taskId, task.version, await readRecoveryScheduleRouting(this.db));
        return null;
      }
      throw error;
    }
  }

  /** False means an existing, matching task; only true is a newly created Task. */
  async create(task: RecoveryStoredTask, save: (db: IDatabase) => Promise<void>,
    prepare: () => Promise<void> = async () => {}, signal?: AbortSignal): Promise<boolean> {
    const config = await this.configuration();
    // No queue or quota scan when disabled. Preserve the existing creation ordering.
    if (!config) {
      try { await prepare(); await this.db.transaction(save); return true; }
      catch (error) { if (await this.existing(task)) return false; throw error; }
    }
    const context = { taskId: task.taskId, botId: task.request.target.bot_id, ownerId: task.request.target.entity_id,
      teamKey: task.teamKey, pool: task.quotaPool, environment: task.controlPlaneEnvironment,
      targetEnvironment: task.request.target.env };
    const started = performance.now();
    let queueWaitMs: number | undefined, creationMs: number | undefined;
    let transactionMs: number | undefined, connectionWaitMs: number | undefined;
    let check: { botUsed: number; poolUsed: number; botLimit: number; poolLimit: number; elapsedMs: number; reason?: string } | undefined;
    let failure: unknown, failed = false, workStarted = false, existingTask = false;
    try {
      return await (task.quotaPool === "repair" ? repairQueue : this.queue).run(config.admission, async waited => {
        workStarted = true; queueWaitMs = waited;
        const creationStarted = performance.now();
        try {
          if (await this.existing(task)) { existingTask = true; return false; }
          try {
            const current = await this.configuration();
            const schedules = new SessionRecoveryScheduleRepository(this.db);
            const route = await readRecoveryScheduleRouting(this.db);
            if (current) {
              if (task.quotaPool !== 'high' && task.quotaPool !== 'normal' && task.quotaPool !== 'repair') return invalidQuotaConfiguration();
              const queryStarted = performance.now();
              const usage = await readRecoveryQuotaUsage(this.db, task.request.target, task.quotaPool, route);
              const limits = current[task.quotaPool === "repair" ? "normal" : task.quotaPool];
              const reason = usage.botUsed >= limits.bot ? 'bot_full' : usage.poolUsed >= limits.total ? 'pool_full' : undefined;
              check = { ...usage, botLimit: limits.bot, poolLimit: limits.total, reason,
                elapsedMs: Math.round(performance.now() - queryStarted) };
              if (reason) throw new RecoveryAdmissionError(reason, waited);
            }
            await prepare();
            const transactionStarted = performance.now();
            try { await this.db.transaction(async tx => { await assertRecoveryScheduleRouting(route, tx, true); await save(tx); }, { onConnectionWait: ms => { connectionWaitMs = Math.round(ms); } }); }
            finally { transactionMs = Math.round(performance.now() - transactionStarted); }
            return true;
          } catch (error) {
            // Hold the local worker until ambiguous commits/conflicts are checked against the original request.
            if (await this.existing(task)) { existingTask = true; return false; }
            throw error;
          }
        } finally { creationMs = Math.round(performance.now() - creationStarted); }
      }, signal);
    } catch (error) {
      failure = error; failed = true;
      if (error instanceof RecoveryAdmissionError && queueWaitMs === undefined) queueWaitMs = error.queueWaitMs;
      // Queue rejections can race a matching task created by another process.
      if (!workStarted) {
        try {
          if (await this.existing(task)) { existingTask = true; failed = false; failure = undefined; return false; }
        } catch (lookupError) { failure = lookupError; throw lookupError; }
      }
      throw error;
    } finally {
      // Logging runs outside the active worker. Only the final rejected result carries count=1.
      if (check) logRepairEvent('session-recovery', task.request.ticket ? 'repair_v2_quota' : 'session_recovery_quota', 'checked', { ...context, ...check });
      const rejected = failure instanceof RecoveryAdmissionError ? failure : undefined;
      const canceled = failure instanceof SessionRecoveryError && failure.code === 'recovery_creation_canceled';
      const event = existingTask ? 'existing_task' : rejected ? rejected.status === 429 ? 'rejected' : 'busy'
        : canceled ? 'canceled' : failed ? 'admission_failed' : 'admitted';
      logRepairEvent('session-recovery', task.request.ticket ? 'repair_v2_quota' : 'session_recovery_quota', event, {
        ...context, queueWaitMs, creationMs, transactionMs, connectionWaitMs, elapsedMs: Math.round(performance.now() - started),
        ...(rejected ? { reason: rejected.reason, count: 1 } : {}),
        ...(failed && !rejected && !canceled ? { outcome: 'failed' } : {}) });
    }
  }
}
