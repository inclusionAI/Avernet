import { logRepairEvent, repairLogError } from '../../services/repair/common/logging.js';
import { readRecoveryScheduleRouting, assertRecoveryScheduleRouting, deferRecoverySchedule, recoverySchedulePredicate, usesRecoverySchedule } from './session-recovery-schedule-migration.js';
import { scheduleConflict } from '../../services/repair/session-recovery/errors.js';
import { readRecoveryQuotaUsage, resolveLegacyRecoveryPool } from './session-recovery-quota-usage.js';
import { parseRecoveryQuota, SESSION_RECOVERY_QUOTA_KEY } from '../../services/repair/session-recovery/quota.js';
import { refreshRecoverySchedulePolicy } from './session-recovery-schedule-policy.js';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from '../../services/repair/common/task-control-plane.js';
import type { RecoveryMaintenanceTask, RecoveryMaintenanceScan, RecoveryMaintenancePolicy } from '../../services/repair/session-recovery/task-contracts.js';
import { type RecoveryScheduleState } from '../../services/repair/session-recovery/schedule.js';
import { SessionRecoveryScheduleRepository, type RecoveryScheduleCursor } from './session-recovery-schedule-repository.js';

const compact = (task: RecoveryScheduleState): RecoveryMaintenanceTask => ({ compact: true, taskId: task.taskId, target: task.request.target,
  status: task.status, phase: task.phase, controlPlaneEnvironment: task.controlPlaneEnvironment, publicBaseUrl: task.publicBaseUrl,
  observationDeadlineAt: task.observationDeadlineAt, effectWait: task.effectWait, effectResumeSlot: task.effectResumeSlot,
  execution: task.execution, executionRetry: task.executionRetry, requiresFreshObservation: task.requiresFreshObservation });

/** The temporary old/new read switch lives here. Business maintenance does not inspect the rollout flag. */
export async function openRecoveryMaintenance(db: IDatabase, schedules: SessionRecoveryScheduleRepository,
  environment: AgentControlPlaneEnvironment, jobEnded: (jobId: string) => Promise<boolean>, assertLease: () => void, readLegacy: (limit: number, cursor: string) => Promise<RecoveryMaintenanceTask[]>, policy: RecoveryMaintenancePolicy): Promise<RecoveryMaintenanceScan> {
  const route = await readRecoveryScheduleRouting(db);
  if (policy.available) await refreshRecoverySchedulePolicy(db, schedules, environment, route, assertLease, policy.config);
  const cutoff = Date.now();
  let deadline: number | undefined;
  let oldCursor = '', oldDone = route.all, cursor: RecoveryScheduleCursor | undefined, remaining = 100;
  const selected = new Map<string, { version: number; id: number; scheduled: boolean }>();
  let legacySlots = 0;
  const quota = await (async () => {
    try {
      const [row] = await db.query<{ enabled: number; config_json: string }>(
        'SELECT enabled, config_json FROM ce_app_config WHERE config_key = ?', [SESSION_RECOVERY_QUOTA_KEY]);
      return { available: true, config: row && Number(row.enabled) === 1 ? parseRecoveryQuota(row.config_json) : null };
    } catch (error) {
      logRepairEvent('session-recovery', 'session_recovery_maintenance', 'quota_config_unavailable', { environment, ...repairLogError(error) });
      return { available: false, config: null };
    }
  })();
  // Cache only negative prechecks for this bounded round. Actual reservations always count again in the shared worker.
  const fullPools = new Set<string>(), fullBots = new Set<string>();
  const deferIfFull = async (task: RecoveryScheduleState) => {
    if (!quota.available || !quota.config || !['running', 'waiting_effect'].includes(task.status) || (task.execution && task.execution.state !== 'ended')) return;
    const row = await schedules.row(task.taskId);
    if (row?.capacity_state !== 'free') return;
    const pool = task.quotaPool ?? await resolveLegacyRecoveryPool(db, task.request.target);
    const key = JSON.stringify([pool, task.request.target.entity_id, task.request.target.bot_id, task.request.target.env]);
    if (!fullPools.has(pool) && !fullBots.has(key)) {
      const usage = await readRecoveryQuotaUsage(db, task.request.target, pool, route);
      if (usage.poolUsed >= quota.config[pool].total) fullPools.add(pool);
      if (usage.botUsed >= quota.config[pool].bot) fullBots.add(key);
    }
    if (fullPools.has(pool) || fullBots.has(key)) await deferRecoverySchedule(db, schedules, task.taskId, task.version, route);
  };
  const assertRoute = () => assertRecoveryScheduleRouting(route, db);
  return {
    async next() {
      assertLease();
      await assertRoute();
      // During gray rollout this intentionally retains the old indexed keyset scan for non-migrated Bots.
      while (!oldDone) {
        const rows = await readLegacy(200, oldCursor);
        if (rows.length) oldCursor = rows.at(-1)!.taskId;
        oldDone = rows.length < 200;
        const tasks = rows.filter(task => resolveTaskControlPlaneEnvironment(task) === environment
          && (!task.target || !usesRecoverySchedule(route, task.target)));
        for (const task of tasks) { selected.set(task.taskId, { version: 0, id: 0, scheduled: false }); if (task.effectResumeSlot) legacySlots++; }
        if (tasks.length) return tasks;
      }
      if (!route.all && !route.bots.length) return [];
      deadline ??= Date.now() + 60_000;
      while (remaining > 0 && Date.now() < deadline) {
        const rows = await schedules.due(environment, cutoff, Math.min(20, remaining), cursor, recoverySchedulePredicate(db, route));
        if (!rows.length) return [];
        remaining -= rows.length;
        const last = rows.at(-1)!; cursor = { at: Number(last.next_check_at_ms), taskId: last.task_id };
        const tasks: RecoveryMaintenanceTask[] = [];
        for (const row of rows) {
          assertLease();
          if (!usesRecoverySchedule(route, { entity_id: row.owner_id, bot_id: row.bot_id, env: row.target_env as 'pre' | 'prod' })) continue;
          try {
            const [raw] = await db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ?', [row.task_id]);
            if (!raw) throw new Error('Scheduled recovery Task is missing');
            const task = JSON.parse(raw.config_json) as RecoveryScheduleState;
            // Reconcile includes all older execution Steps, not only the most recent execution id.
            if (!task.execution || task.execution.state === 'ended' || ['completed','failed','canceled'].includes(task.status))
              await schedules.reconcile(task.taskId, jobEnded);
            await deferIfFull(task);
            const current = await schedules.row(task.taskId);
            if (!current) continue;
            selected.set(task.taskId, { version: Number(current.version), id: current.id, scheduled: true });
            tasks.push(compact(task));
          } catch (error) {
            logRepairEvent('session-recovery', 'session_recovery_maintenance', 'task_prepare_failed', { environment, taskId: row.task_id, ...repairLogError(error) });
            assertLease();
            await schedules.retryFailedCheck(row.task_id, row.id, Number(row.version));
          }
        }
        if (tasks.length) return tasks;
      }
      return [];
    },
    async beforeAction(taskId) {
      await assertRoute();
      const item = selected.get(taskId);
      if (!item) throw scheduleConflict();
    },
    async complete(taskId) {
      const item = selected.get(taskId);
      if (item?.scheduled) {
        try { await schedules.refresh(taskId, item.version); }
        catch (error) {
          logRepairEvent('session-recovery', 'session_recovery_maintenance', 'task_refresh_failed', { environment, taskId, ...repairLogError(error) });
          assertLease();
          await schedules.retryFailedCheck(taskId, item.id, item.version);
        }
      }
    },
    async occupiedEffectSlots() {
      await assertRoute();
      const rows = await db.query<{ owner_id: string; bot_id: string; target_env: 'pre' | 'prod' }>(
        'SELECT owner_id, bot_id, target_env FROM insight_session_recovery_schedule WHERE control_plane_env = ? AND effect_slot_held = 1', [environment]);
      return legacySlots + rows.filter(row => usesRecoverySchedule(route, { entity_id: row.owner_id, bot_id: row.bot_id, env: row.target_env })).length;
    },
  };
}
