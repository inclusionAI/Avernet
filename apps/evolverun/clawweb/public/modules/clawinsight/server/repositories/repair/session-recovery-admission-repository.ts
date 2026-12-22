import { capacityExceeded, reserveTaskCapacity, type QuotaRow } from "./task-capacity.js";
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



/** One process worker covers checking, preparation, persistence and uncertain-result verification. */
export class SessionRecoveryAdmissionRepository {
  constructor(private readonly db: IDatabase, private readonly queue: RecoveryCreationQueue = recoveryCreationQueue) {}

  private async configuration() {
    const [row] = await this.db.query<{ enabled: number; config_json: string }>(
      'SELECT enabled, config_json FROM ce_app_config WHERE config_key = ?', [SESSION_RECOVERY_QUOTA_KEY]);
    return this.parse(row);
  }

  private parse(row?: QuotaRow) {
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
  async reserve<T>(task: RecoveryStoredTask, save: (route: RecoveryScheduleRouting, tx?: IDatabase, requireHeld?: boolean) => Promise<T | null>,
    verify: () => Promise<T | null>, rejectWhenFull = false): Promise<T | null> {
    const schedules = new SessionRecoveryScheduleRepository(this.db);
    const initial = await readRecoveryScheduleRouting(this.db);
    if (!usesRecoverySchedule(initial, task.request.target)) return save(initial);
    const config = await this.configuration();
    const work = async (): Promise<T | null> => {
      const route = await readRecoveryScheduleRouting(this.db);
      if (!usesRecoverySchedule(route, task.request.target)) return save(route);
      try {
        // A slot already owned by this task needs no pool-wide lock. The writer verifies it again under the task lock.
        if ((await schedules.row(task.taskId))?.capacity_state === 'held') return await save(route, undefined, true);
        return await reserveTaskCapacity<T | null>(this.db, SESSION_RECOVERY_QUOTA_KEY, async (tx, configRow) => {
          await assertRecoveryScheduleRouting(route, tx, true);
          const row = await schedules.row(task.taskId, tx);
          if (!row && !recoveryTaskFinished(task)) throw scheduleUnavailable();
          if (row?.capacity_state === 'releasing' || Number(row?.capacity_retry_at_ms) > Date.now()) return { result: null };
          const commit = () => save(route, tx, row?.capacity_state === "held");
          const current = this.parse(configRow);
          if (row?.capacity_state === 'held' || !current) return { commit };
          const pool = task.quotaPool ?? await resolveLegacyRecoveryPool(tx, task.request.target);
          if (pool !== 'high' && pool !== 'normal') return invalidQuotaConfiguration();
          return { commit, quota: {
            limits: current[pool],
            usage: () => readRecoveryQuotaUsage(tx, task.request.target, pool, route),
            deny: reason => { throw new RecoveryAdmissionError(reason); },
          } };
        });
      } catch (error) {
        if (!(error instanceof SessionRecoveryError)) {
          const committed = await verify();
          if (committed) return committed;
        }
        throw error;
      }
    };
    try { return config ? await this.queue.run(config.admission, work) : await work(); }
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
      return await this.queue.run(config.admission, async waited => {
        workStarted = true; queueWaitMs = waited;
        const creationStarted = performance.now();
        try {
          if (await this.existing(task)) { existingTask = true; return false; }
          try {
            const current = await this.configuration();
            // Fast rejection before OSS preparation. The transaction rechecks the last slot.
            const route = await readRecoveryScheduleRouting(this.db);
            if (current) {
              if (task.quotaPool !== 'high' && task.quotaPool !== 'normal') return invalidQuotaConfiguration();
              const queryStarted = performance.now();
              const usage = await readRecoveryQuotaUsage(this.db, task.request.target, task.quotaPool, route);
              const limits = current[task.quotaPool];
              const reason = capacityExceeded(usage,limits);
              check = { ...usage, botLimit: limits.bot, poolLimit: limits.total, reason,
                elapsedMs: Math.round(performance.now() - queryStarted) };
              if (reason) throw new RecoveryAdmissionError(reason, waited);
            }
            await prepare();
            const transactionStarted = performance.now();
            try {
              await reserveTaskCapacity(this.db, SESSION_RECOVERY_QUOTA_KEY, async (tx, configRow) => {
                await assertRecoveryScheduleRouting(route, tx, true);
                const locked = this.parse(configRow);
                const commit = () => save(tx);
                if (!locked) return { commit };
                const pool = task.quotaPool;
                if (pool !== 'high' && pool !== 'normal') return invalidQuotaConfiguration();
                const limits = locked[pool];
                return { commit, quota: {
                  limits,
                  usage: async () => {
                    const started = performance.now();
                    const usage = await readRecoveryQuotaUsage(tx, task.request.target, pool, route);
                    check = { ...usage, botLimit: limits.bot, poolLimit: limits.total,
                      elapsedMs: Math.round(performance.now() - started) };
                    return usage;
                  },
                  deny: reason => { if (check) check.reason = reason; throw new RecoveryAdmissionError(reason, waited); },
                } };
              }, { onConnectionWait: ms => { connectionWaitMs = Math.round(ms); } });
            }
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
      if (check) logRepairEvent('session-recovery', 'session_recovery_quota', 'checked', { ...context, ...check });
      const rejected = failure instanceof RecoveryAdmissionError ? failure : undefined;
      const canceled = failure instanceof SessionRecoveryError && failure.code === 'recovery_creation_canceled';
      const event = existingTask ? 'existing_task' : rejected ? rejected.status === 429 ? 'rejected' : 'busy'
        : canceled ? 'canceled' : failed ? 'admission_failed' : 'admitted';
      logRepairEvent('session-recovery', 'session_recovery_quota', event, {
        ...context, queueWaitMs, creationMs, transactionMs, connectionWaitMs, elapsedMs: Math.round(performance.now() - started),
        ...(rejected ? { reason: rejected.reason, count: 1 } : {}),
        ...(failed && !rejected && !canceled ? { outcome: 'failed' } : {}) });
    }
  }
}
