import mysql, { type Pool } from 'mysql2/promise';
import { randomUUID } from 'node:crypto';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { distributedLockMigrations } from '@avernet/clawweb-shared/server/schema-distributed-lock';
import { DistributedLockRepository } from '@avernet/clawweb-shared/server/repositories/distributed-lock-repository';
import { SessionRecoveryAdmissionRepository } from '../../../../repositories/repair/session-recovery-admission-repository.js';
import type { RecoveryStoredTask } from '../task-contracts.js';

vi.mock('../../common/logging.js', async original => ({ ...await original<typeof import('../../common/logging.js')>(), logRepairEvent: vi.fn() }));
const socketPath = process.env.CLAWWEB_QUOTA_TEST_MYSQL_SOCKET;
const scope = { environment: 'shared', scene: 'session_recovery_quota', tenantId: '__global__', resourceKey: 'admission', leaseMs: 250 };
function deferred() { let resolve!: () => void; const promise = new Promise<void>(done => { resolve = done; }); return { promise, resolve }; }
const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));

/** Explicit socket and disposable schema only; never loads application DB configuration. */
describe.skipIf(!socketPath)('recovery quota MySQL concurrency', () => {
  const schema = 'cw_quota_test_' + randomUUID().replaceAll('-', '');
  let admin: mysql.Connection, pool: Pool, otherPool: Pool, db: MysqlDatabase, other: MysqlDatabase;
  beforeAll(async () => {
    admin = await mysql.createConnection({ socketPath, user: 'root' });
    await admin.query('CREATE DATABASE ' + schema + ' CHARACTER SET utf8mb4 COLLATE utf8mb4_bin');
    pool = mysql.createPool({ socketPath, user: 'root', database: schema, connectionLimit: 8 });
    otherPool = mysql.createPool({ socketPath, user: 'root', database: schema, connectionLimit: 8 });
    db = new MysqlDatabase(pool); other = new MysqlDatabase(otherPool);
    await distributedLockMigrations[0].migrate!(db);
    await db.exec(`CREATE TABLE ce_tasks (id BIGINT AUTO_INCREMENT PRIMARY KEY, task_id VARCHAR(128) NOT NULL,
      task_type VARCHAR(64) NOT NULL, user_id VARCHAR(128), bot_id VARCHAR(128), status VARCHAR(32), config_json LONGTEXT,
      UNIQUE KEY uk_ce_tasks_task_id(task_id), KEY idx_ce_tasks_type_task_id_status(task_type, task_id, status)) ENGINE=InnoDB`);
    await db.exec('CREATE TABLE ce_app_config (config_key VARCHAR(128) PRIMARY KEY, config_json LONGTEXT, enabled INT) ENGINE=InnoDB');
  });
  beforeEach(async () => {
    await db.exec('DELETE FROM ce_tasks'); await db.exec('DELETE FROM clawweb_distributed_locks'); await db.exec('DELETE FROM ce_app_config');
    await db.exec('INSERT INTO ce_app_config VALUES (?, ?, 1)', ['session_recovery_quota', JSON.stringify({ normal: { bot: 1, total: 1 }, high: { bot: 2, total: 1 } })]);
  });
  afterAll(async () => {
    await pool?.end(); await otherPool?.end();
    if (admin) { await admin.query('DROP DATABASE IF EXISTS ' + schema); await admin.end(); }
  });
  function task(id: string, high = false, prod = false): RecoveryStoredTask {
    return { taskId: id, quotaPool: high ? 'high' : 'normal', controlPlaneEnvironment: prod ? 'prod' : 'pre',
      request: { target: { entity_id: 'owner', bot_id: 'bot', env: 'prod' } } } as RecoveryStoredTask;
  }
  async function insert(tx: IDatabase, value: RecoveryStoredTask) {
    await tx.exec('INSERT INTO ce_tasks (task_id, task_type, user_id, bot_id, status, config_json) VALUES (?, ?, ?, ?, ?, ?)',
      [value.taskId, 'session_recovery', value.request.target.entity_id, value.request.target.bot_id, 'running', JSON.stringify(value)]);
  }

  it('does not exceed the last shared pool slot across independent pre/prod connection pools', async () => {
    const a = new SessionRecoveryAdmissionRepository(db), b = new SessionRecoveryAdmissionRepository(other);
    const results = await Promise.allSettled(Array.from({ length: 12 }, (_, i) => {
      const value = task('attempt-' + i, false, i % 2 === 0);
      return (i % 2 ? a : b).create(value, tx => insert(tx, value));
    }));
    expect(results.filter(r => r.status === 'fulfilled')).toHaveLength(1);
    for (const result of results) if (result.status === 'rejected')
      expect(['recovery_quota_exceeded', 'recovery_quota_busy']).toContain(result.reason.code);
    expect(await db.query('SELECT task_id FROM ce_tasks')).toHaveLength(1);
    expect(await db.query('SELECT environment FROM clawweb_distributed_locks')).toEqual([{ environment: 'shared' }]);
    const high = task('high-task', true);
    await a.create(high, tx => insert(tx, high));
    expect(await db.query('SELECT task_id FROM ce_tasks')).toHaveLength(2);
  });

  it('rolls back rejected writes and leaves the slot available for the next task', async () => {
    const admission = new SessionRecoveryAdmissionRepository(db), value = task('rolled-back');
    const failure = new Error('Step write failed');
    await expect(admission.create(value, async tx => { await insert(tx, value); throw failure; })).rejects.toBe(failure);
    expect(await db.query('SELECT task_id FROM ce_tasks')).toEqual([]);
    const next = task('accepted'); await admission.create(next, tx => insert(tx, next));
    expect(await db.query('SELECT task_id FROM ce_tasks')).toEqual([{ task_id: next.taskId }]);
  });

  it('rejects a paused old holder after another worker has acquired the expired lease', async () => {
    const a = new DistributedLockRepository(db), b = new DistributedLockRepository(other);
    const old = (await a.claim(scope))!; await delay(300); const current = (await b.claim(scope))!;
    expect(current.ownerToken).not.toBe(old.ownerToken);
    await expect(db.transaction(async tx => { await a.lockInTransaction(tx, old); await insert(tx, task('stale')); }))
      .rejects.toMatchObject({ code: 'DISTRIBUTED_LOCK_LEASE_LOST' });
    expect(await db.query('SELECT task_id FROM ce_tasks')).toEqual([]);
    await other.transaction(async tx => { await b.lockInTransaction(tx, current); await insert(tx, task('current')); });
    expect(await db.query('SELECT task_id FROM ce_tasks')).toEqual([{ task_id: 'current' }]);
  });

  it('keeps a contender behind the transaction row lock even when the original lease expires', async () => {
    const a = new DistributedLockRepository(db), b = new DistributedLockRepository(other);
    const old = (await a.claim(scope))!, entered = deferred(), finish = deferred();
    const held = db.transaction(async tx => { await a.lockInTransaction(tx, old); entered.resolve(); await finish.promise; await insert(tx, task('first')); });
    await entered.promise; await delay(300);
    let acquired = false;
    const contender = b.claim({ ...scope, leaseMs: 10_000 }).then(value => { acquired = true; return value; });
    try { await delay(40); expect(acquired).toBe(false); }
    finally { finish.resolve(); }
    await held; expect(await contender).not.toBeNull();
    expect(await other.query('SELECT task_id FROM ce_tasks')).toEqual([{ task_id: 'first' }]);
    await expect(db.transaction(tx => a.lockInTransaction(tx, old))).rejects.toMatchObject({ code: 'DISTRIBUTED_LOCK_LEASE_LOST' });
  });
});
