import Database from 'better-sqlite3';
import { expect, it } from 'vitest';
import { SqliteDatabase } from '../db/sqlite-database.js';
import { recoveryScheduleMigrations, recoveryMaintenanceColumnDdl, recoveryMaintenanceIndexDdl } from '../schema-session-recovery-schedule.js';

it('upgrades an existing schedule without rewriting its rows and tolerates a manually applied schema', async () => {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  try {
    await recoveryScheduleMigrations[0].migrate!(db);
    raw.prepare(`INSERT INTO insight_session_recovery_schedule
      (task_id,owner_id,bot_id,target_env,control_plane_env,capacity_state,version)
      VALUES ('legacy','owner','bot','prod','pre','free',7)`).run();
    await recoveryScheduleMigrations[1].migrate!(db);
    await recoveryScheduleMigrations[1].migrate!(db);
    expect(raw.prepare('SELECT task_id,maintenance_kind,capacity_state,version FROM insight_session_recovery_schedule').all())
      .toEqual([{ task_id: 'legacy', maintenance_kind: 'normal', capacity_state: 'free', version: 7 }]);
    expect(raw.prepare("PRAGMA index_info('idx_recovery_schedule_kind_due')").all().map((row: any) => row.name))
      .toEqual(['control_plane_env','maintenance_kind','next_check_at_ms','task_id']);
  } finally { raw.close(); }
});

it('does not hide unrelated DDL failures or execute the index before the column', async () => {
  const calls: string[] = [];
  await expect(recoveryScheduleMigrations[1].migrate!({ dbType: 'mysql', dialect: { renderDdl: (sql: string) => sql },
    exec: async (sql: string) => { calls.push(sql); throw new Error('permission denied'); } } as any)).rejects.toThrow('permission denied');
  expect(calls).toEqual([recoveryMaintenanceColumnDdl]);
  calls.length = 0;
  await recoveryScheduleMigrations[1].migrate!({ dbType: 'mysql', dialect: { renderDdl: (sql: string) => sql },
    exec: async (sql: string) => { calls.push(sql); throw new Error(sql === recoveryMaintenanceColumnDdl ? 'Duplicate column name maintenance_kind' : 'Duplicate key name idx_recovery_schedule_kind_due'); } } as any);
  expect(calls).toEqual([recoveryMaintenanceColumnDdl, recoveryMaintenanceIndexDdl.mysql]);
});

it('partitions due scans by task type while preserving active self-healing rows', async () => {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  try {
    for (const migration of recoveryScheduleMigrations.slice(0,2)) await migration.migrate!(db);
    raw.exec("INSERT INTO insight_session_recovery_schedule (task_id,owner_id,bot_id,target_env,control_plane_env,capacity_state,version) VALUES ('old','owner','bot','prod','pre','held',7)");
    await Promise.all([recoveryScheduleMigrations[2].migrate!(db), recoveryScheduleMigrations[2].migrate!(db)]);
    expect(raw.prepare('SELECT task_type, version, capacity_state FROM insight_session_recovery_schedule').get())
      .toEqual({task_type:'session_recovery',version:7,capacity_state:'held'});
    const plan = raw.prepare("EXPLAIN QUERY PLAN SELECT * FROM insight_session_recovery_schedule WHERE control_plane_env='pre' AND task_type='runtime_repair' AND maintenance_kind='normal' AND next_check_at_ms<=10 ORDER BY next_check_at_ms,task_id LIMIT 20").all();
    expect(JSON.stringify(plan)).toContain('idx_repair_schedule_type_due');
  } finally { await db.close(); }
});
