import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { nowForDb } from '@avernet/clawweb-shared/server/db';
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from '../../services/repair/common/task-control-plane.js';
import { parseEffectResumeConfig } from '../../services/repair/session-recovery/effect-resume.js';
import { nextRecoveryCheck,
  recoveryTaskFinished, type RecoveryCapacityState,
  type RecoveryScheduleState } from '../../services/repair/session-recovery/schedule.js';

export type RecoveryScheduleRow = { id: number; task_id: string; owner_id: string; bot_id: string; target_env: string;
  control_plane_env: string; quota_pool: string | null; capacity_state: RecoveryCapacityState;
  execution_id: string | null; next_check_at_ms: number | null; capacity_retry_at_ms: number | null;
  effect_slot_held: number; version: number };
/** Active projection only. Call sync inside the transaction holding the Task row lock. */
export class SessionRecoveryScheduleRepository {
  constructor(private readonly db: IDatabase) {}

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

}
