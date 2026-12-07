import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { EvolveRepository } from '@avernet/clawevolve/server/repositories/evolve-repository';
import { SessionRecoveryTaskRepository } from '../../../../repositories/repair/session-recovery-task-repository.js';
import { nextRecoveryCheck } from '../schedule.js';
import type { RecoveryStoredTask } from '../task-contracts.js';

const databases: SqliteDatabase[] = [];
afterEach(async () => { vi.restoreAllMocks(); for (const db of databases.splice(0)) await db.close(); });
function task(id: string, bot = 'bot'): RecoveryStoredTask {
  return { schemaVersion: 'session-recovery-task/v1', taskId: id, level: 'approval', status: 'running', phase: 'assess', version: 1,
    controlPlaneEnvironment: 'pre', teamKey: 'default', quotaPool: 'normal',
    request: { event_id: id, delivery_key: id, diagnosis: 'Original operation failed', tc_fault_label: 'TC.MCP.PERMISSION',
      session_key: 'agent:main:session:original', target: { entity_id: 'owner', bot_id: bot, env: 'prod', engine: 'OC' } },
    observationDeadlineAt: null, ownerDeadlineAt: null, plan: null, judgment: null, evidence: [], timeline: [] };
}
async function fixture() {
  const db = new SqliteDatabase(new Database(':memory:')); databases.push(db);
  await runMigrations(db, 'sqlite');
  const objects = new Map<string, Buffer>();
  const artifacts = { putObject: async (key: string, content: Buffer) => { objects.set(key, Buffer.from(content)); return { etag: null }; },
    getObject: async (key: string) => ({ content: objects.get(key)!, etag: null, contentType: 'application/json' }) };
  const tasks = new SessionRecoveryTaskRepository(db, new EvolveRepository(db), artifacts);
  const create = async (value: RecoveryStoredTask) => { await tasks.create(value, value.taskId + '-1'); return value; };
  return { db, tasks, create };
}

it('dual-writes atomically and deletes a finished task with no execution instead of retaining history', async () => {
  const f = await fixture(); const value = await f.create(task('done'));
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ capacity_state: 'held', execution_id: null });
  await f.tasks.update(value.taskId, 1, current => ({ ...current, status: 'completed', version: 2 }));
  expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
  expect((await f.tasks.find(value.taskId))?.status).toBe('completed');
  await f.tasks.update(value.taskId, 2, current => ({ ...current, shared: true, version: 3 }));
  expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
});

it('rolls Task creation back if the schedule write fails', async () => {
  const f = await fixture();
  vi.spyOn(f.tasks.schedule, 'sync').mockRejectedValue(new Error('projection failed'));
  await expect(f.create(task('rollback'))).rejects.toThrow('projection failed');
  expect(await f.tasks.find('rollback')).toBeNull();
});

it('does not let capacity backoff postpone an observation or effect window deadline', () => {
  const value = task('timing'); value.status = 'waiting_effect'; value.phase = 'observe';
  value.effectWait = { firstAt: 0, sinceAt: 0, resumes: 0 };
  expect(nextRecoveryCheck(value, 'free', 100_000, { intervalSeconds: 10, windowSeconds: 30, maxResumes: 3 }, 20_000)).toBe(30_000);
  value.status = 'running'; value.observationDeadlineAt = 25_000;
  expect(nextRecoveryCheck(value, 'free', 100_000, null, 20_000)).toBe(25_000);
  value.status = 'waiting_owner'; value.observationDeadlineAt = null;
  expect(nextRecoveryCheck(value, 'free', null, null, 20_000)).toBeNull();
});

it('allows terminal cleanup with an effect slot even when the effect policy is invalid', async () => {
  const f = await fixture(); const value = task('stop-invalid-policy');
  value.effectResumeSlot = { firstExecutionNo: 1, lastExecutionNo: 1 };
  value.executionNo = 1;
  value.execution = { executionId: 'e1', state: 'running' } as RecoveryStoredTask['execution'];
  await f.create(value);
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
    ['session_recovery_effect_resume_pre', '{invalid']);
  const stopped = await f.tasks.update(value.taskId, 1, current => ({ ...current, status: 'canceled', version: 2 }));
  expect(stopped?.status).toBe('canceled');
  expect((await f.tasks.find(value.taskId))?.status).toBe('canceled');
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ effect_slot_held: 1 });
  expect(Number((await f.tasks.schedule.row(value.taskId))?.next_check_at_ms)).toBeGreaterThan(0);
});
