import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { RecoveryStoredTask, RecoveryTaskDuplicate } from '../../services/repair/session-recovery/task-contracts.js';
import { SessionRecoveryError } from '../../services/repair/session-recovery/errors.js';
import { SESSION_RECOVERY_QUOTA_KEY, invalidQuotaConfiguration, parseRecoveryQuota, recoveryQuotaUsage,
  RecoveryAdmissionError, type RecoveryQuotaCounts } from '../../services/repair/session-recovery/quota.js';
import { recoveryCreationQueue, type RecoveryCreationQueue } from '../../services/repair/session-recovery/creation-queue.js';
import { sameRecoveryCreation } from '../../services/repair/session-recovery/task-identity.js';
import { logRepairEvent } from '../../services/repair/common/logging.js';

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
            if (current) {
              if (task.quotaPool !== 'high' && task.quotaPool !== 'normal') return invalidQuotaConfiguration();
              const text = (path: string) => this.db.dbType === 'sqlite'
                ? `JSON_EXTRACT(config_json, '${path}')` : `JSON_UNQUOTE(JSON_EXTRACT(config_json, '${path}'))`;
              const queryStarted = performance.now();
              // Autocommit SELECT on the primary: no stale transaction snapshot or held connection during OSS.
              const rows = await this.db.query<RecoveryQuotaCounts>(`SELECT ${text('$.quotaPool')} AS pool, COUNT(*) AS pool_used,
                SUM(CASE WHEN user_id = ? AND bot_id = ? AND ${text('$.request.target.env')} = ? THEN 1 ELSE 0 END) AS bot_used
                FROM ce_tasks WHERE task_type = 'session_recovery'
                AND status IN ('pending','running','waiting_owner','waiting_effect') GROUP BY pool`,
              [task.request.target.entity_id, task.request.target.bot_id, task.request.target.env]);
              const usage = recoveryQuotaUsage(rows, task.quotaPool), limits = current[task.quotaPool];
              const reason = usage.botUsed >= limits.bot ? 'bot_full' : usage.poolUsed >= limits.total ? 'pool_full' : undefined;
              check = { ...usage, botLimit: limits.bot, poolLimit: limits.total, reason,
                elapsedMs: Math.round(performance.now() - queryStarted) };
              if (reason) throw new RecoveryAdmissionError(reason, waited);
            }
            await prepare();
            const transactionStarted = performance.now();
            try { await this.db.transaction(save, { onConnectionWait: ms => { connectionWaitMs = Math.round(ms); } }); }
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
