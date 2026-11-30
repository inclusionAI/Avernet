import mysql, { type Pool } from 'mysql2/promise';
import { randomUUID } from 'node:crypto';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { SessionRecoveryAdmissionRepository } from '../../../../repositories/repair/session-recovery-admission-repository.js';
import { RecoveryCreationQueue } from '../creation-queue.js';
import { logRepairEvent } from '../../common/logging.js';
import type { RecoveryStoredTask } from '../task-contracts.js';

vi.mock('../../common/logging.js', async original => ({ ...await original<typeof import('../../common/logging.js')>(), logRepairEvent: vi.fn() }));
const socketPath = process.env.CLAWWEB_QUOTA_TEST_MYSQL_SOCKET;
function deferred() { let resolve!: () => void; const promise = new Promise<void>(done => { resolve = done; }); return { promise, resolve }; }
const admissionConfig = { max_waiting: 100, wait_timeout_ms: 10000 };

/** Explicit socket, disposable schema; injected separate workers simulate process boundaries only. */
describe.skipIf(!socketPath)('recovery quota MySQL concurrency', () => {
  const schema = 'cw_quota_test_' + randomUUID().replaceAll('-', '');
  let admin: mysql.Connection, pool: Pool, otherPool: Pool, db: MysqlDatabase, other: MysqlDatabase;
  beforeAll(async () => {
    admin = await mysql.createConnection({ socketPath, user: 'root' });
    await admin.query('CREATE DATABASE ' + schema + ' CHARACTER SET utf8mb4 COLLATE utf8mb4_bin');
    pool = mysql.createPool({ socketPath, user: 'root', database: schema, connectionLimit: 8 });
    otherPool = mysql.createPool({ socketPath, user: 'root', database: schema, connectionLimit: 8 });
    db = new MysqlDatabase(pool); other = new MysqlDatabase(otherPool);
    await db.exec(`CREATE TABLE ce_tasks (id BIGINT AUTO_INCREMENT PRIMARY KEY, task_id VARCHAR(128) NOT NULL,
      task_type VARCHAR(64) NOT NULL, user_id VARCHAR(128), bot_id VARCHAR(128), status VARCHAR(32), config_json LONGTEXT,
      UNIQUE KEY uk_ce_tasks_task_id(task_id), KEY idx_ce_tasks_type_task_id_status(task_type, task_id, status)) ENGINE=InnoDB`);
    await db.exec('CREATE TABLE ce_app_config (config_key VARCHAR(128) PRIMARY KEY, config_json LONGTEXT, enabled INT) ENGINE=InnoDB');
  });
  beforeEach(async () => {
    await db.exec('DELETE FROM ce_tasks'); await db.exec('DELETE FROM ce_app_config');
    await db.exec('INSERT INTO ce_app_config VALUES (?, ?, 1)', ['session_recovery_quota', JSON.stringify({
      normal: { bot: 1, total: 1 }, high: { bot: 2, total: 1 }, admission: admissionConfig })]);
  });
  afterAll(async () => {
    await pool?.end(); await otherPool?.end();
    if (admin) { await admin.query('DROP DATABASE IF EXISTS ' + schema); await admin.end(); }
  });
  function task(id: string, high = false, prod = false): RecoveryStoredTask {
    return { taskId: id, quotaPool: high ? 'high' : 'normal', controlPlaneEnvironment: prod ? 'prod' : 'pre',
      request: { event_id: id, target: { entity_id: 'owner', bot_id: 'bot', env: 'prod' } } } as RecoveryStoredTask;
  }
  async function insert(tx: IDatabase, value: RecoveryStoredTask) {
    await tx.exec('INSERT INTO ce_tasks (task_id, task_type, user_id, bot_id, status, config_json) VALUES (?, ?, ?, ?, ?, ?)',
      [value.taskId, 'session_recovery', value.request.target.entity_id, value.request.target.bot_id, 'running', JSON.stringify(value)]);
  }

  it('shares the default process worker across stores and pre/prod without a lease table', async () => {
    const a = new SessionRecoveryAdmissionRepository(db), b = new SessionRecoveryAdmissionRepository(other);
    const results = await Promise.allSettled(Array.from({ length: 12 }, (_, i) => {
      const value = task('attempt-' + i, false, i % 2 === 0);
      return (i % 2 ? a : b).create(value, tx => insert(tx, value));
    }));
    expect(results.filter(r => r.status === 'fulfilled')).toHaveLength(1);
    for (const result of results) if (result.status === 'rejected') expect(result.reason.code).toBe('recovery_quota_exceeded');
    expect(await db.query('SELECT task_id FROM ce_tasks')).toHaveLength(1);
    expect(await db.query("SHOW TABLES LIKE 'clawweb_distributed_locks'")).toEqual([]);
  });

  it('permits exactly the N-1 extra task when two process workers check the final slot together', async () => {
    const a = new SessionRecoveryAdmissionRepository(db, new RecoveryCreationQueue());
    const b = new SessionRecoveryAdmissionRepository(other, new RecoveryCreationQueue());
    const both = deferred(), release = deferred(); let checked = 0;
    const prepare = async () => { if (++checked === 2) both.resolve(); await release.promise; };
    const one = task('one'), two = task('two', false, true);
    const first = a.create(one, tx => insert(tx, one), prepare), second = b.create(two, tx => insert(tx, two), prepare);
    await both.promise; release.resolve(); expect(await Promise.all([first, second])).toEqual([true, true]);
    expect(await db.query('SELECT task_id FROM ce_tasks')).toHaveLength(2);
    const third = task('three'); await expect(a.create(third, tx => insert(tx, third))).rejects.toMatchObject({ status: 429, reason: 'bot_full' });
    const high = task('high', true); high.request.target.bot_id = 'high-bot';
    await expect(b.create(high, tx => insert(tx, high))).resolves.toBe(true);
    expect(await db.query('SELECT task_id FROM ce_tasks')).toHaveLength(3);
  });

  it('does not reject normal concurrent creation when both process workers have sufficient capacity', async () => {
    await db.exec('UPDATE ce_app_config SET config_json = ?', [JSON.stringify({ normal: { bot: 20, total: 20 },
      high: { bot: 20, total: 20 }, admission: admissionConfig })]);
    const a = new SessionRecoveryAdmissionRepository(db, new RecoveryCreationQueue());
    const b = new SessionRecoveryAdmissionRepository(other, new RecoveryCreationQueue());
    const results = await Promise.all(Array.from({ length: 12 }, (_, i) => {
      const value = task('spare-' + i); return (i % 2 ? a : b).create(value, tx => insert(tx, value));
    }));
    expect(results.every(value => value)).toBe(true); expect(await db.query('SELECT task_id FROM ce_tasks')).toHaveLength(12);
  });

  it('rolls back failed writes before allowing the next local creation', async () => {
    const a = new SessionRecoveryAdmissionRepository(db), value = task('rolled-back'), failure = new Error('Step write failed');
    await expect(a.create(value, async tx => { await insert(tx, value); throw failure; })).rejects.toBe(failure);
    expect(await db.query('SELECT task_id FROM ce_tasks')).toEqual([]);
    const next = task('accepted'); await expect(a.create(next, tx => insert(tx, next))).resolves.toBe(true);
    expect(await db.query('SELECT task_id FROM ce_tasks')).toEqual([{ task_id: next.taskId }]);
  });

  it('resolves a cross-process duplicate race without duplicate Task or rejection counts', async () => {
    const a = new SessionRecoveryAdmissionRepository(db, new RecoveryCreationQueue());
    const b = new SessionRecoveryAdmissionRepository(other, new RecoveryCreationQueue());
    const both = deferred(), release = deferred(); let checked = 0;
    const prepare = async () => { if (++checked === 2) both.resolve(); await release.promise; };
    const value = task('same'), before = vi.mocked(logRepairEvent).mock.calls.length;
    const first = a.create(value, tx => insert(tx, value), prepare), second = b.create(value, tx => insert(tx, value), prepare);
    await both.promise; release.resolve();
    expect((await Promise.all([first, second])).sort()).toEqual([false, true]);
    expect(await db.query('SELECT task_id FROM ce_tasks')).toHaveLength(1);
    expect(vi.mocked(logRepairEvent).mock.calls.slice(before).filter(([, , , fields]) => fields?.count === 1)).toEqual([]);
  });
});
