import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { nowForDb } from '@avernet/clawweb-shared/server/db';
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from '../../services/repair/common/task-control-plane.js';
import { parseEffectResumeConfig } from '../../services/repair/session-recovery/effect-resume.js';
import { nextRecoveryCheck, parseRecoveryScheduleRouting, RECOVERY_SCHEDULE_KEY, RECOVERY_CAPACITY_RETRY_MS,
  recoveryTaskFinished, usesRecoverySchedule, type RecoveryCapacityState, type RecoveryScheduleRouting,
  type RecoveryScheduleState } from '../../services/repair/session-recovery/schedule.js';
import { SessionRecoveryError } from '../../services/repair/session-recovery/errors.js';

export type RecoveryScheduleRow = { id: number; task_id: string; owner_id: string; bot_id: string; target_env: string;
  control_plane_env: string; quota_pool: string | null; capacity_state: RecoveryCapacityState;
  execution_id: string | null; next_check_at_ms: number | null; capacity_retry_at_ms: number | null;
  effect_slot_held: number; version: number };
export type RecoveryScheduleCursor = { at: number; taskId: string };
export const scheduleUnavailable = () => new SessionRecoveryError(503, 'recovery_schedule_unavailable', '自愈调度数据未就绪，保留任务等待处理');
export const scheduleConflict = () => new SessionRecoveryError(409, 'recovery_schedule_conflict', '自愈调度状态已变化，请重试');

/** Migration routing and the active projection are confined to this repository. Call sync with the Task row locked. */
export class SessionRecoveryScheduleRepository {
  constructor(private readonly db: IDatabase) {}

  async routing(db = this.db, lock = false): Promise<RecoveryScheduleRouting> {
    // A shared configuration lock allows concurrent admission, but serializes a policy switch with commits.
    const suffix = lock && db.dbType !== 'sqlite' ? ' LOCK IN SHARE MODE' : '';
    const [row] = await db.query<{ config_json: string; version: number; enabled: number }>(
      `SELECT config_json, version, enabled FROM ce_app_config WHERE config_key = ?${suffix}`, [RECOVERY_SCHEDULE_KEY]);
    if (!row) return { version: 0, all: false, bots: [] };
    let route: RecoveryScheduleRouting;
    try { route = parseRecoveryScheduleRouting(row.config_json, Number(row.version)); }
    catch { throw scheduleUnavailable(); }
    return Number(row.enabled) === 1 ? route : { version: route.version, all: false, bots: [] };
  }

  async assertRouting(expected: RecoveryScheduleRouting, db: IDatabase): Promise<void> {
    const current = await this.routing(db, true);
    if (JSON.stringify(current) !== JSON.stringify(expected)) throw scheduleConflict();
  }

  async row(taskId: string, db = this.db): Promise<RecoveryScheduleRow | undefined> {
    return (await db.query<RecoveryScheduleRow>('SELECT * FROM insight_session_recovery_schedule WHERE task_id = ?', [taskId]))[0];
  }

  async policy(environment: AgentControlPlaneEnvironment, db = this.db) {
    const [row] = await db.query<{ enabled: number; config_json: string }>(
      'SELECT enabled, config_json FROM ce_app_config WHERE config_key = ?', [`session_recovery_effect_resume_${environment}`]);
    return row && Number(row.enabled) === 1 ? parseEffectResumeConfig(JSON.parse(row.config_json)) : null;
  }

  /** All Task writers use this one projection. No artifacts, RPC, fallback scan or history lives here. */
  async sync(db: IDatabase, task: RecoveryScheduleState, options: { created?: boolean; released?: boolean; retryAt?: number | null; allowTerminalCreate?: boolean } = {}): Promise<void> {
    const previous = await this.row(task.taskId, db);
    if (!previous && recoveryTaskFinished(task) && !options.allowTerminalCreate) return;
    const now = Date.now();
    const environment = resolveTaskControlPlaneEnvironment(task);

    let capacity: RecoveryCapacityState = previous?.capacity_state ?? 'free';
    const pendingReservation = task.status === 'running' && (!task.execution || task.execution.state === 'ended')
      && (options.created || (previous?.capacity_state === 'held' && previous.execution_id === null));
    const executionChanged = task.execution && task.execution.executionId !== previous?.execution_id;
    if (options.created || executionChanged || (task.execution && task.execution.state !== 'ended')) capacity = 'held';
    if (capacity !== 'free' && task.execution?.state === 'ended') capacity = 'releasing';
    const retainedRetry = task.status === 'running' && task.executionRetry?.retryAt
      && task.executionRetry.executionId === task.execution?.executionId;
    if (pendingReservation || retainedRetry) capacity = 'held';
    if (options.released) capacity = 'free';
    if (recoveryTaskFinished(task) && !task.execution && !task.executionNo) capacity = 'free';
    if (recoveryTaskFinished(task) && capacity === 'free' && !task.effectResumeSlot) {
      await db.exec('DELETE FROM insight_session_recovery_schedule WHERE task_id = ?', [task.taskId]);
      return;
    }
    const retryAt = options.retryAt !== undefined ? options.retryAt
      : executionChanged ? null : previous?.capacity_retry_at_ms ?? null;
    const needsPolicy = task.status === 'waiting_effect' || (task.status === 'running' && task.effectResumeSlot
      && task.effectResumeSlot.lastExecutionNo === undefined && task.effectWait);
    const policy = needsPolicy && environment ? await this.policy(environment, db) : null;
    const next = nextRecoveryCheck(task, capacity, retryAt, policy, now);
    const values = [task.request.target.entity_id, task.request.target.bot_id, task.request.target.env, environment ?? 'unknown',
      task.quotaPool ?? null, capacity, pendingReservation ? null : task.execution?.executionId ?? null, next, retryAt, task.effectResumeSlot ? 1 : 0];
    if (previous) {
      await db.exec(`UPDATE insight_session_recovery_schedule SET owner_id = ?, bot_id = ?, target_env = ?, control_plane_env = ?,
        quota_pool = ?, capacity_state = ?, execution_id = ?, next_check_at_ms = ?, capacity_retry_at_ms = ?,
        effect_slot_held = ?, version = version + 1, gmt_modified = ? WHERE task_id = ?`, [...values, nowForDb(db.dbType), task.taskId]);
    } else {
      await db.exec(`INSERT INTO insight_session_recovery_schedule (task_id, owner_id, bot_id, target_env, control_plane_env,
        quota_pool, capacity_state, execution_id, next_check_at_ms, capacity_retry_at_ms, effect_slot_held, version)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)`, [task.taskId, ...values]);
    }
  }

  async due(environment: AgentControlPlaneEnvironment, cutoff: number, limit: number, cursor?: RecoveryScheduleCursor, route?: RecoveryScheduleRouting) {
    const after = cursor ? 'AND (next_check_at_ms > ? OR (next_check_at_ms = ? AND task_id > ?))' : '';
    const routing = route ? this.routingPredicate(route) : { sql: '1 = 1', params: [] };
    return this.db.query<RecoveryScheduleRow>(`SELECT * FROM insight_session_recovery_schedule
      WHERE control_plane_env = ? AND next_check_at_ms <= ? AND ${routing.sql} ${after}
      ORDER BY next_check_at_ms, task_id LIMIT ?`, [environment, cutoff, ...routing.params,
      ...(cursor ? [cursor.at, cursor.at, cursor.taskId] : []), limit]);
  }

  routingPredicate(route: RecoveryScheduleRouting): { sql: string; params: unknown[] } {
    if (route.all) return { sql: '1 = 1', params: [] };
    const params: unknown[] = [];
    const sql = route.bots.map(bot => {
      params.push(bot.entity_id, bot.bot_id, bot.env);
      return '(owner_id = ? AND bot_id = ? AND target_env = ?)';
    }).join(' OR ');
    return { sql: sql ? `(${sql})` : '1 = 0', params };
  }

  /** Verify external exits without holding a transaction, then recheck the exact DB facts under the Task lock. */
  async reconcile(taskId: string, jobEnded: (jobId: string) => Promise<boolean>): Promise<boolean> {
    const [row] = await this.db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ?', [taskId]);
    if (!row) return false;
    const task = JSON.parse(row.config_json) as RecoveryScheduleState;
    const schedule = await this.row(taskId);
    if (!schedule && !recoveryTaskFinished(task)) throw scheduleUnavailable();
    if (task.execution && task.execution.state !== 'ended' && !recoveryTaskFinished(task)) return false;
    type Step = { step_id: string; step_no: number; status: string; error_code: string | null; bot_run_id: string | null; bot_response_json: string | null };
    const readSteps = (db: IDatabase) => db.query<Step>(`SELECT step_id, step_no, status, error_code, bot_run_id, bot_response_json
      FROM ce_steps WHERE task_id = ? AND step_no < 0 AND step_type = 'agent_execution' ORDER BY step_no`, [taskId]);
    const steps = await readSteps(this.db);
    const neverDispatched = task.execution?.dispatchState === 'not_sent' && !task.execution.jobId;
    if (task.execution && !neverDispatched && !steps.some(step => Number(step.step_no) === -(task.executionNo ?? 0))) return false;
    if (!task.execution && !steps.length) return true;
    for (const step of steps) {
      if (step.error_code === 'RECOVERY_TERMINATED_BEFORE_DISPATCH') continue;
      const cancellation = JSON.parse(step.bot_response_json ?? '{}').evolve_cancel?.status;
      if (cancellation === 'remote_stopped') continue;
      // Dispatch exceptions do not establish that no remote job was created.
      if (neverDispatched && !step.bot_run_id && Number(step.step_no) === -(task.executionNo ?? 0)) continue;
      if (step.status === 'succeeded') continue;
      // failed can be synthesized by the lease monitor. Verify the provider instead of treating it as exit proof.
      if (!step.bot_run_id || !await jobEnded(step.bot_run_id)) return false;
    }
    return this.db.transaction(async db => {
      const [latest] = await db.query<{ config_json: string }>(`SELECT config_json FROM ce_tasks WHERE task_id = ?
        ${db.dbType === 'sqlite' ? '' : 'FOR UPDATE'}`, [taskId]);
      if (!latest || latest.config_json !== row.config_json || JSON.stringify(await readSteps(db)) !== JSON.stringify(steps)) return false;
      const current = await this.row(taskId, db);
      if (schedule && (!current || Number(current.version) !== Number(schedule.version) || current.id !== schedule.id)) return false;
      // The next automatic round owns a durable reservation identified by Task + firstExecutionNo.
      // Confirmation of the previous execution must not return that new reservation.
      const reserved = current?.capacity_state === 'held' && current.execution_id === null && task.status === 'running'
        && ((!task.execution && !task.executionNo) || (task.effectResumeSlot?.lastExecutionNo === undefined
          && task.effectResumeSlot?.firstExecutionNo === (task.executionNo ?? 0) + 1));
      const retrying = task.status === 'running' && task.executionRetry?.retryAt
        && task.executionRetry.executionId === task.execution?.executionId;
      if (schedule && !reserved && !retrying) await this.sync(db, task, { released: true });
      return true;
    });
  }

  async refresh(taskId: string, expectedVersion?: number): Promise<void> {
    await this.db.transaction(async db => {
      const [row] = await db.query<{ config_json: string }>(`SELECT config_json FROM ce_tasks WHERE task_id = ?
        ${db.dbType === 'sqlite' ? '' : 'FOR UPDATE'}`, [taskId]);
      if (!row) return;
      const current = await this.row(taskId, db);
      if (!current || (expectedVersion !== undefined && Number(current.version) !== expectedVersion)) return;
      await this.sync(db, JSON.parse(row.config_json));
    });
  }

  async deferred(taskId: string, expectedVersion: number, route: RecoveryScheduleRouting): Promise<boolean> {
    return this.db.transaction(async db => {
      await this.assertRouting(route, db);
      const [row] = await db.query<{ config_json: string }>(`SELECT config_json FROM ce_tasks WHERE task_id = ?
        AND task_type = 'session_recovery'${db.dbType === 'sqlite' ? '' : ' FOR UPDATE'}`, [taskId]);
      if (!row) return false;
      const task = JSON.parse(row.config_json) as RecoveryScheduleState;
      if (task.version !== expectedVersion || !usesRecoverySchedule(route, task.request.target)) return false;
      await this.sync(db, task, { retryAt: Date.now() + RECOVERY_CAPACITY_RETRY_MS });
      return true;
    });
  }
}
