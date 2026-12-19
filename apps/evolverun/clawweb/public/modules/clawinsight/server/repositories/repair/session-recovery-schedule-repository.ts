import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from '../../services/repair/common/task-control-plane.js';
import { parseEffectResumeConfig } from '../../services/repair/session-recovery/effect-resume.js';
import { nextRecoveryMaintenance, type RecoveryCapacityState, type RecoveryScheduleState } from '../../services/repair/session-recovery/schedule.js';
import { scheduleUnavailable } from '../../services/repair/session-recovery/errors.js';
import { TaskScheduleRepository } from './task-schedule-repository.js';
export type { RecoveryScheduleCursor, RecoveryScheduleRow } from './task-schedule-repository.js';

export class SessionRecoveryScheduleRepository extends TaskScheduleRepository<RecoveryScheduleState> {
  constructor(db: IDatabase) { super(db, 'session_recovery'); }
  protected unavailable = scheduleUnavailable;
  async policy(environment: AgentControlPlaneEnvironment, db = this.db) {
    const [row] = await db.query<{ enabled: number; config_json: string }>(
      'SELECT enabled, config_json FROM ce_app_config WHERE config_key = ?', [`session_recovery_effect_resume_${environment}`]);
    return row && Number(row.enabled) === 1 ? parseEffectResumeConfig(JSON.parse(row.config_json)) : null;
  }

  protected async nextCheck(db: IDatabase, task: RecoveryScheduleState, capacity: RecoveryCapacityState,
    retryAt: number | null, now: number) {
    const environment = resolveTaskControlPlaneEnvironment(task);
    const needsPolicy = task.status === 'waiting_effect' || (task.status === 'running' && task.effectResumeSlot
      && task.effectResumeSlot.lastExecutionNo === undefined && task.effectWait);
    const policy = needsPolicy && environment ? await this.policy(environment, db) : null;
    return nextRecoveryMaintenance(task, capacity, retryAt, policy, now);
  }
}
