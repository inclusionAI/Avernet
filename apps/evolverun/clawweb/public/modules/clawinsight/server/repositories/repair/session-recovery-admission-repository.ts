import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { DistributedLockRepository } from '@avernet/clawweb-shared/server/repositories/distributed-lock-repository';
import { DistributedLockService } from '@avernet/clawweb-shared/server/services/distributed-lock';
import type { RecoveryStoredTask } from '../../services/repair/session-recovery/task-contracts.js';
import { SessionRecoveryError } from '../../services/repair/session-recovery/errors.js';
import { SESSION_RECOVERY_QUOTA_KEY, invalidQuotaConfiguration, parseRecoveryQuota, recoveryQuotaUsage,
  type RecoveryQuotaCounts } from '../../services/repair/session-recovery/quota.js';
import { logRepairEvent } from '../../services/repair/common/logging.js';

/** Coordinates admission only. Artifacts are already prepared; AIS starts after this returns. */
export class SessionRecoveryAdmissionRepository {
  private readonly locks: DistributedLockService;
  constructor(private readonly db: IDatabase) {
    this.locks = new DistributedLockService(new DistributedLockRepository(db));
  }

  private async configuration(db = this.db) {
    const [row] = await db.query<{ enabled: number; config_json: string }>(
      'SELECT enabled, config_json FROM ce_app_config WHERE config_key = ?', [SESSION_RECOVERY_QUOTA_KEY]);
    if (!row || Number(row.enabled) === 0) return null;
    if (Number(row.enabled) !== 1) return invalidQuotaConfiguration();
    return parseRecoveryQuota(row.config_json);
  }

  async create(task: RecoveryStoredTask, save: (db: IDatabase) => Promise<void>): Promise<void> {
    // Missing/disabled configuration preserves the original admission path.
    if (!await this.configuration()) return this.db.transaction(save);
    const context = { taskId: task.taskId, botId: task.request.target.bot_id, ownerId: task.request.target.entity_id,
      teamKey: task.teamKey, pool: task.quotaPool, environment: task.controlPlaneEnvironment,
      targetEnvironment: task.request.target.env };
    const started = performance.now();
    let lockWaitMs: number | undefined, transactionMs: number | undefined, connectionWaitMs: number | undefined;
    let check: { botUsed: number; poolUsed: number; botLimit: number; poolLimit: number; elapsedMs: number; reason?: string } | undefined;
    let failure: unknown, existingTask = false;
    try {
      const result = await this.locks.withLease({ environment: 'shared', scene: 'session_recovery_quota',
        tenantId: '__global__', resourceKey: 'admission', leaseMs: 30_000, renewEveryMs: 10_000 }, async lease => {
        lockWaitMs = Math.round(performance.now() - started);
        const transactionStarted = performance.now();
        try {
          await this.db.transaction(async tx => {
            await lease.lockInTransaction(tx);
            const existing = await tx.query('SELECT task_id FROM ce_tasks WHERE task_id = ?', [task.taskId]);
            // The caller rereads the original request and retains its existing conflict rules.
            if (existing.length) { existingTask = true; throw new Error('Recovery task was already created'); }
            const config = await this.configuration(tx);
            if (config) {
              if (task.quotaPool !== 'high' && task.quotaPool !== 'normal') return invalidQuotaConfiguration();
              const text = (path: string) => tx.dbType === 'sqlite'
                ? `JSON_EXTRACT(config_json, '${path}')` : `JSON_UNQUOTE(JSON_EXTRACT(config_json, '${path}'))`;
              const queryStarted = performance.now();
              const rows = await tx.query<RecoveryQuotaCounts>(`SELECT ${text('$.quotaPool')} AS pool, COUNT(*) AS pool_used,
                SUM(CASE WHEN user_id = ? AND bot_id = ? AND ${text('$.request.target.env')} = ? THEN 1 ELSE 0 END) AS bot_used
                FROM ce_tasks WHERE task_type = 'session_recovery'
                AND status IN ('pending','running','waiting_owner','waiting_effect') GROUP BY pool`,
              [task.request.target.entity_id, task.request.target.bot_id, task.request.target.env]);
              const usage = recoveryQuotaUsage(rows, task.quotaPool), limits = config[task.quotaPool];
              const reason = usage.botUsed >= limits.bot ? 'bot_full' : usage.poolUsed >= limits.total ? 'pool_full' : undefined;
              check = { ...usage, botLimit: limits.bot, poolLimit: limits.total, reason,
                elapsedMs: Math.round(performance.now() - queryStarted) };
              if (reason) throw new SessionRecoveryError(429, 'recovery_quota_exceeded',
                reason === 'bot_full' ? '此 Bot 的未结束自愈任务已达上限，未创建新任务' : '所属池的未结束自愈任务已达上限，未创建新任务');
            }
            lease.assertHeld();
            await save(tx);
            lease.assertHeld();
          }, { isolationLevel: 'READ COMMITTED', onConnectionWait: ms => { connectionWaitMs = Math.round(ms); } });
        } finally { transactionMs = Math.round(performance.now() - transactionStarted); }
      });
      if (!result.acquired) throw new SessionRecoveryError(503, 'recovery_quota_busy', '自愈接收暂时繁忙，任务尚未受理');
    } catch (error) { failure = error; throw error; }
    finally {
      // File logging runs after transaction and lease cleanup, never while holding DB row locks.
      if (check) logRepairEvent('session-recovery', 'session_recovery_quota', check.reason ? 'rejected' : 'checked', {
        ...context, ...check, ...(check.reason ? { count: 1 } : {}) });
      const busy = failure instanceof SessionRecoveryError && failure.code === 'recovery_quota_busy';
      const rejected = failure instanceof SessionRecoveryError && failure.code === 'recovery_quota_exceeded';
      logRepairEvent('session-recovery', 'session_recovery_quota', existingTask ? 'existing_task' : busy ? 'busy'
        : rejected ? 'rejection_finished' : failure ? 'admission_failed' : 'admitted', {
        ...context, lockWaitMs, transactionMs, connectionWaitMs, elapsedMs: Math.round(performance.now() - started),
        ...(busy ? { count: 1 } : {}), ...(failure && !busy && !rejected && !existingTask ? { outcome: 'failed' } : {}) });
    }
  }
}
