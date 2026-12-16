import type { RecoveryEffectResumeConfig } from '../../services/repair/session-recovery/task-contracts.js';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { AgentControlPlaneEnvironment } from '../../services/repair/common/task-control-plane.js';
import type { RecoveryScheduleRouting } from './session-recovery-schedule-migration.js';
import { SessionRecoveryScheduleRepository } from './session-recovery-schedule-repository.js';

/** Resume an interrupted policy refresh using one private config record, under the existing maintenance lease. */
export async function refreshRecoverySchedulePolicy(db: IDatabase, schedules: SessionRecoveryScheduleRepository,
  environment: AgentControlPlaneEnvironment, route: RecoveryScheduleRouting, assertLease: () => void, effect: RecoveryEffectResumeConfig | null): Promise<void> {
  if (!route.all && !route.bots.length) return;
  const key = `session_recovery_schedule_cursor_${environment}`;
  // Effect slot claims increment ce_app_config.version; only actual policy values trigger this walk.
  const policy = JSON.stringify({ ownerWaitHours: 24, route: { all: route.all, bots: route.bots }, effect: effect ? { concurrency: effect.concurrency, intervalSeconds: effect.intervalSeconds, windowSeconds: effect.windowSeconds, maxResumes: effect.maxResumes } : null });
  const [row] = await db.query<{ version: number; config_json: string }>(
    'SELECT version, config_json FROM ce_app_config WHERE config_key = ?', [key]);
  const state: { policy: string; cursor: string | null } = row ? JSON.parse(row.config_json) : { policy: '', cursor: '' };
  if (state.policy === policy && state.cursor === null) return;
  const cursor = state.policy === policy ? state.cursor ?? '' : '';
  const records = await db.query<{ task_id: string; version: number; control_plane_env: string }>(`SELECT task_id, version, control_plane_env FROM insight_session_recovery_schedule
    WHERE task_type = 'session_recovery' AND task_id > ? ORDER BY task_id LIMIT 200`, [cursor]);
  for (const item of records) { assertLease(); if (item.control_plane_env === environment) await schedules.refresh(item.task_id, Number(item.version)); }
  assertLease();
  const next = JSON.stringify({ policy, cursor: records.length < 200 ? null : records.at(-1)!.task_id });
  if (row) {
    const result = await db.exec('UPDATE ce_app_config SET config_json = ?, version = version + 1 WHERE config_key = ? AND version = ?',
      [next, key, row.version]);
    if (result.affectedRows !== 1) throw new Error('Recovery policy refresh checkpoint changed');
  } else {
    await db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)', [key, next]);
  }
}
