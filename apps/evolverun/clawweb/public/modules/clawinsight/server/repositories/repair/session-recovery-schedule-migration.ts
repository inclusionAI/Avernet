import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { RECOVERY_CAPACITY_RETRY_MS, type RecoveryScheduleState, type RecoveryScheduleTarget } from '../../services/repair/session-recovery/schedule.js';
import { scheduleConflict, scheduleUnavailable } from '../../services/repair/session-recovery/errors.js';
import type { SessionRecoveryScheduleRepository } from './session-recovery-schedule-repository.js';

// Temporary cutover boundary. Remove this module and its callers' legacy branches after full migration.
export const RECOVERY_SCHEDULE_KEY = 'session_recovery_schedule';
export type RecoveryScheduleRouting = { version: number; all: boolean; bots: RecoveryScheduleTarget[] };

export function parseRecoveryScheduleRouting(raw: string, version: number): RecoveryScheduleRouting {
  const value = JSON.parse(raw);
  if (!value || typeof value !== 'object' || Array.isArray(value) || typeof value.all !== 'boolean'
    || !Array.isArray(value.bots) || value.bots.length > 100
    || Object.keys(value).some(key => !['all', 'bots'].includes(key))) throw new Error('Invalid recovery schedule routing');
  for (const bot of value.bots) {
    if (!bot || typeof bot !== 'object' || Object.keys(bot).some(key => !['entity_id', 'bot_id', 'env'].includes(key))
      || typeof bot.entity_id !== 'string' || !bot.entity_id || bot.entity_id.length > 128
      || typeof bot.bot_id !== 'string' || !bot.bot_id || bot.bot_id.length > 128
      || !['pre', 'prod'].includes(bot.env)) throw new Error('Invalid recovery schedule Bot identity');
  }
  return { version, all: value.all, bots: value.bots };
}

export function usesRecoverySchedule(route: RecoveryScheduleRouting, target: RecoveryScheduleTarget): boolean {
  return route.all || route.bots.some(bot => bot.entity_id === target.entity_id && bot.bot_id === target.bot_id && bot.env === target.env);
}

export async function readRecoveryScheduleRouting(db: IDatabase, lock = false): Promise<RecoveryScheduleRouting> {
  const suffix = lock && db.dbType !== 'sqlite' ? ' LOCK IN SHARE MODE' : '';
  const [row] = await db.query<{ config_json: string; version: number; enabled: number }>(
    `SELECT config_json, version, enabled FROM ce_app_config WHERE config_key = ?${suffix}`, [RECOVERY_SCHEDULE_KEY]);
  if (!row) return { version: 0, all: false, bots: [] };
  let route: RecoveryScheduleRouting;
  try { route = parseRecoveryScheduleRouting(row.config_json, Number(row.version)); }
  catch { throw scheduleUnavailable(); }
  return Number(row.enabled) === 1 ? route : { version: route.version, all: false, bots: [] };
}

/** Shared lock is taken only for the final DB commit, after remote preparation. */
export async function assertRecoveryScheduleRouting(expected: RecoveryScheduleRouting, db: IDatabase, lock = false): Promise<void> {
  if (JSON.stringify(await readRecoveryScheduleRouting(db, lock)) !== JSON.stringify(expected)) throw scheduleConflict();
}

export const exactRecoveryIdentity = (db: IDatabase, expression: string) => db.dbType === 'sqlite'
  ? `(${expression}) COLLATE BINARY` : `CONVERT(${expression} USING utf8mb4) COLLATE utf8mb4_bin`;

/** Column expressions are internal constants; values always use bindings. Schedule columns already have binary collation. */
export function recoverySchedulePredicate(db: IDatabase, route: RecoveryScheduleRouting,
  columns?: { owner: string; bot: string; env: string }): { sql: string; params: unknown[] } {
  if (route.all) return { sql: '1 = 1', params: [] };
  const fields = columns ? [columns.owner, columns.bot, columns.env].map(value => exactRecoveryIdentity(db, value))
    : ['owner_id', 'bot_id', 'target_env'];
  const params: unknown[] = [];
  const sql = route.bots.map(target => {
    params.push(target.entity_id, target.bot_id, target.env);
    return `(${fields[0]} = ? AND ${fields[1]} = ? AND ${fields[2]} = ?)`;
  }).join(' OR ');
  return { sql: sql ? `(${sql})` : '1 = 0', params };
}

export async function deferRecoverySchedule(db: IDatabase, schedules: SessionRecoveryScheduleRepository,
  taskId: string, expectedVersion: number, route: RecoveryScheduleRouting): Promise<boolean> {
  return db.transaction(async tx => {
    await assertRecoveryScheduleRouting(route, tx, true);
    const [row] = await tx.query<{ config_json: string }>(`SELECT config_json FROM ce_tasks WHERE task_id = ?
      AND task_type = 'session_recovery'${tx.dbType === 'sqlite' ? '' : ' FOR UPDATE'}`, [taskId]);
    if (!row) return false;
    const task = JSON.parse(row.config_json) as RecoveryScheduleState;
    if (task.version !== expectedVersion || !usesRecoverySchedule(route, task.request.target)) return false;
    await schedules.sync(tx, task, { retryAt: Date.now() + RECOVERY_CAPACITY_RETRY_MS });
    return true;
  });
}
