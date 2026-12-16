import { logRepairEvent, repairLogError } from '../../services/repair/common/logging.js';
import { readRecoveryScheduleRouting, assertRecoveryScheduleRouting, deferRecoverySchedule, recoverySchedulePredicate, usesRecoverySchedule } from './session-recovery-schedule-migration.js';
import { scheduleConflict } from '../../services/repair/session-recovery/errors.js';
import { readRecoveryQuotaUsage, resolveLegacyRecoveryPool } from './session-recovery-quota-usage.js';
import { parseRecoveryQuota, SESSION_RECOVERY_QUOTA_KEY } from '../../services/repair/session-recovery/quota.js';
import { refreshRecoverySchedulePolicy } from './session-recovery-schedule-policy.js';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from '../../services/repair/common/task-control-plane.js';
import type { RecoveryMaintenanceTask, RecoveryMaintenanceScan, RecoveryMaintenancePolicy } from '../../services/repair/session-recovery/task-contracts.js';
import { recoveryTaskFinished, type RecoveryMaintenanceKind, type RecoveryScheduleState } from '../../services/repair/session-recovery/schedule.js';
import { SessionRecoveryScheduleRepository, type RecoveryScheduleCursor, type RecoveryScheduleRow } from './session-recovery-schedule-repository.js';

const compact = (task: RecoveryScheduleState): RecoveryMaintenanceTask => ({ compact: true, taskId: task.taskId, target: task.request.target,
  status: task.status, phase: task.phase, controlPlaneEnvironment: task.controlPlaneEnvironment, publicBaseUrl: task.publicBaseUrl,
  observationDeadlineAt: task.observationDeadlineAt, effectWait: task.effectWait, effectResumeSlot: task.effectResumeSlot,
  execution: task.execution, executionRetry: task.executionRetry, requiresFreshObservation: task.requiresFreshObservation, ownerDeadlineAt: task.ownerDeadlineAt,
  ownerCardExpiryUpdate: task.ownerCardExpiryUpdate, completionReason: task.completionReason });

/** The temporary old/new read switch lives here. Business maintenance does not inspect the rollout flag. */
export async function openRecoveryMaintenance(db: IDatabase, schedules: SessionRecoveryScheduleRepository,
  environment: AgentControlPlaneEnvironment, jobEnded: (jobId: string) => Promise<boolean>, assertLease: () => void, readLegacy: (limit: number, cursor: string) => Promise<RecoveryMaintenanceTask[]>, policy: RecoveryMaintenancePolicy): Promise<RecoveryMaintenanceScan> {
  const route = await readRecoveryScheduleRouting(db).catch(error => {
    logRepairEvent('session-recovery', 'session_recovery_maintenance', 'routing_unavailable', { environment, ...repairLogError(error) });
    return undefined;
  });
  if (route && policy.available) await refreshRecoverySchedulePolicy(db, schedules, environment, route, assertLease, policy.config);
  const cutoff = Date.now();
  let deadline: number | undefined;
  let oldCursor = '', oldDone = !route || route.all, remaining = 100;
  const queues = (['normal', 'owner_expiry', 'cleanup'] as const).map(kind => ({ kind,
    remaining: kind === 'normal' ? 60 : 20, millis: kind === 'normal' ? 30_000 : 15_000,
    cursor: undefined as RecoveryScheduleCursor | undefined, pending: [] as RecoveryScheduleRow[], done: false }));
  let turn = 0, active: typeof queues[number] | undefined, activeSince = 0;
  const seen = new Set<string>();
  const account = () => { if (active) { active.millis -= Date.now() - activeSince; active = undefined; } };
  const selected = new Map<string, { version: number; id: number; scheduled: boolean; kind?: RecoveryMaintenanceKind }>();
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
    if (!route || !quota.available || !quota.config || !['running', 'waiting_effect'].includes(task.status) || (task.execution && task.execution.state !== 'ended')) return;
    const row = await schedules.row(task.taskId);
    if (row?.capacity_state !== 'free') return;
    const pool = task.quotaPool ?? await resolveLegacyRecoveryPool(db, task.request.target);
    const key = JSON.stringify([pool, task.request.target.entity_id, task.request.target.bot_id, task.request.target.env]);
    if (!fullPools.has(pool) && !fullBots.has(key)) {
      const usage = await readRecoveryQuotaUsage(db, task.request.target, pool, route);
      if (usage.poolUsed >= quota.config[pool === "repair" ? "normal" : pool].total) fullPools.add(pool);
      if (usage.botUsed >= quota.config[pool === "repair" ? "normal" : pool].bot) fullBots.add(key);
    }
    if (fullPools.has(pool) || fullBots.has(key)) await deferRecoverySchedule(db, schedules, task.taskId, task.version, route);
  };
  const assertRoute = () => route ? assertRecoveryScheduleRouting(route, db) : Promise.resolve();
  return {
    async next() {
      account();
      assertLease();
      await assertRoute();
      // During gray rollout this intentionally retains the old indexed keyset scan for non-migrated Bots.
      while (!oldDone) {
        const rows = await readLegacy(200, oldCursor);
        if (rows.length) oldCursor = rows.at(-1)!.taskId;
        oldDone = rows.length < 200;
        const tasks = rows.filter(task => resolveTaskControlPlaneEnvironment(task) === environment
          && (!task.target || !usesRecoverySchedule(route!, task.target)));
        for (const task of tasks) { selected.set(task.taskId, { version: 0, id: 0, scheduled: false }); if (task.effectResumeSlot) legacySlots++; }
        if (tasks.length) return tasks;
      }
      deadline ??= Date.now() + 60_000;
      while ((remaining > 0 || queues.some(queue => queue.pending.length)) && Date.now() < deadline) {
        const queue = queues[turn++ % queues.length];
        if (queue.kind !== 'cleanup' && (!route || !route.all && !route.bots.length)) queue.done = true;
        const available = (item: typeof queue) => (!item.done || item.pending.length > 0) && item.millis > 0;
        const reserved = queues.some(item => available(item) && (item.remaining > 0 || item.pending.length));
        if (!queues.some(available)) break;
        if (!available(queue) || reserved && queue.remaining <= 0 && !queue.pending.length) continue;
        const started = Date.now();
        const withinBudget = () => Date.now() < deadline! && Date.now() - started < queue.millis;
        if (!queue.pending.length) {
          if (remaining <= 0) { queue.done = true; continue; }
          const scope = queue.kind === 'cleanup' ? { sql: '1 = 1', params: [] } : recoverySchedulePredicate(db, route!);
          const limit = Math.min(20, remaining, reserved ? queue.remaining : 20);
          queue.pending = await schedules.due(environment, cutoff, limit, queue.cursor, scope, queue.kind);
          if (queue.pending.length < limit) queue.done = true;
          remaining -= queue.pending.length; queue.remaining -= queue.pending.length;
        }
        // Prepare one candidate at a time so dependency latency cannot consume the other queues' shares.
        const row = queue.pending[0];
        if (!row) { queue.millis -= Date.now() - started; continue; }
        if (!withinBudget()) { queue.millis = 0; continue; }
        const advance = () => {
          queue.pending.shift(); queue.cursor = { at: Number(row.next_check_at_ms), taskId: row.task_id };
          seen.add(row.task_id);
        };
        if (seen.has(row.task_id)) { advance(); continue; }
        try {
          assertLease();
          const [raw] = await db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ?', [row.task_id]);
          if (!raw) throw new Error('Scheduled recovery Task is missing');
          const task = JSON.parse(raw.config_json) as RecoveryScheduleState;
          if (resolveTaskControlPlaneEnvironment(task) !== environment) throw scheduleConflict();
          if (queue.kind === 'cleanup' && !recoveryTaskFinished(task)) {
            await schedules.refresh(task.taskId, Number(row.version)); advance(); continue;
          }
          if (queue.kind !== 'cleanup' && !usesRecoverySchedule(route!, task.request.target)) { advance(); continue; }
          if (!withinBudget()) { queue.millis = 0; continue; }
          if (!task.execution || task.execution.state === 'ended' || recoveryTaskFinished(task))
            await schedules.reconcile(task.taskId, jobEnded);
          assertLease();
          if (!withinBudget()) { queue.millis = 0; continue; }
          if (queue.kind === 'normal') await deferIfFull(task);
          if (!withinBudget()) { queue.millis = 0; continue; }
          const current = await schedules.row(task.taskId);
          advance();
          if (!current) { queue.millis -= Date.now() - started; continue; }
          selected.set(task.taskId, { version: Number(current.version), id: current.id, scheduled: true, kind: queue.kind });
          active = queue; activeSince = started;
          return [{ ...compact(task), maintenanceKind: queue.kind, capacityState: current.capacity_state }];
        } catch (error) {
          logRepairEvent('session-recovery', 'session_recovery_maintenance', 'task_prepare_failed', { environment, taskId: row.task_id, ...repairLogError(error) });
          assertLease();
          await schedules.retryFailedCheck(row.task_id, row.id, Number(row.version));
          advance(); queue.millis -= Date.now() - started;
        }
      }
      return [];
    },
    async beforeAction(taskId) {
      const item = selected.get(taskId);
      if (!item) throw scheduleConflict();
      if (item.kind !== 'cleanup') await assertRoute();
      const queue = queues.find(queue => queue.kind === item.kind);
      if (queue) {
        if (active && active !== queue) account();
        if (!active) { active = queue; activeSince = Date.now(); }
        if (Date.now() >= deadline! || queue.millis <= Date.now() - activeSince) return false;
      }
      return true;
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
      account();
    },
    async occupiedEffectSlots() {
      await assertRoute();
      const rows = await db.query<{ owner_id: string; bot_id: string; target_env: 'pre' | 'prod' }>(
        'SELECT owner_id, bot_id, target_env FROM insight_session_recovery_schedule WHERE control_plane_env = ? AND effect_slot_held = 1', [environment]);
      return legacySlots + rows.filter(row => route && usesRecoverySchedule(route, { entity_id: row.owner_id, bot_id: row.bot_id, env: row.target_env })).length;
    },
  };
}
