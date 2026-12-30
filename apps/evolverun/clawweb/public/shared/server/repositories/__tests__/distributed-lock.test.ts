import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import type { IDatabase } from '../../db.js';
import { mysqlDialect } from '../../db/dialect.js';
import { SqliteDatabase } from '../../db/sqlite-database.js';
import { lockFixture, lockOptions } from '../../__tests__/distributed-lock-fixture.js';
import {
  DistributedLeaseLostError,
  DistributedLockRepository,
  resetDistributedLockSchemaCache,
} from '../distributed-lock-repository.js';

const fixtures: Array<Awaited<ReturnType<typeof lockFixture>>> = [];
async function fixture() { const f = await lockFixture(); fixtures.push(f); return f; }
afterEach(async () => { vi.restoreAllMocks(); for (const f of fixtures.splice(0)) await f.close(); });

it('arbitrates concurrent first acquisition across independent database connections', async () => {
  const f = await fixture();
  const claims = await Promise.all([f.a.claim(lockOptions), f.b.claim(lockOptions)]);
  expect(claims.filter(Boolean)).toHaveLength(1);
  const rows = await f.db.query<{ id: number; owner_token: string; lease_ms: number }>('SELECT id, owner_token, lease_ms FROM clawweb_distributed_locks');
  expect(rows).toHaveLength(1);
  expect(rows[0].id).toBeGreaterThan(0);
  expect(rows[0].owner_token).toBe(claims.find(Boolean)!.ownerToken);
  expect(rows[0].lease_ms).toBe(120_000);
});

it('reuses the auto-increment row while issuing a fresh token for each acquisition', async () => {
  const f = await fixture(), first = (await f.a.claim(lockOptions))!;
  const before = await f.db.query('SELECT id FROM clawweb_distributed_locks');
  expect(await f.a.release(first)).toBe(true);
  const next = (await f.b.claim(lockOptions))!;
  expect(next.ownerToken).not.toBe(first.ownerToken);
  expect(next.version).toBeGreaterThan(first.version);
  expect(await f.db.query('SELECT id FROM clawweb_distributed_locks')).toEqual(before);
  await f.a.claim({ ...lockOptions, resourceKey: 'other' });
  const rows = await f.db.query<{ id: number }>('SELECT id FROM clawweb_distributed_locks ORDER BY id');
  expect(rows[1].id).toBeGreaterThan(rows[0].id);
});

it.each([{ environment: 'pre' }, { scene: 'other' }, { tenantId: 'tenant-b' }, { resourceKey: 'other' }])(
  'isolates the lock by scope %j', async scope => {
    const f = await fixture();
    expect(await f.a.claim(lockOptions)).not.toBeNull();
    expect(await f.b.claim({ ...lockOptions, ...scope })).not.toBeNull();
    expect(await f.db.query('SELECT id FROM clawweb_distributed_locks')).toHaveLength(2);
  });

it('keeps tuple boundaries unambiguous even when identifiers contain separators', async () => {
  const f = await fixture();
  expect(await f.a.claim({ ...lockOptions, scene: 'a:b', resourceKey: 'c' })).not.toBeNull();
  expect(await f.b.claim({ ...lockOptions, scene: 'a', resourceKey: 'b:c' })).not.toBeNull();
});

it('renews the current acquisition using its persisted custom lease duration', async () => {
  const f = await fixture();
  const lease = (await f.a.claim({ ...lockOptions, leaseMs: 30_000 }))!;
  f.clock.now += 20_000;
  const next = await f.a.renew(lease);
  expect(next.leaseMs).toBe(30_000);
  expect(next.remainingMs).toBe(30_000);
  f.clock.now += 29_000;
  expect(await f.b.claim(lockOptions)).toBeNull();
  expect(await f.a.release(next)).toBe(true);
});

it('allows expired takeover and fences both stale renewal and stale release in SQL', async () => {
  const f = await fixture(), old = (await f.a.claim(lockOptions))!;
  f.clock.now += 120_001;
  const next = (await f.b.claim(lockOptions))!;
  expect(next.ownerToken).not.toBe(old.ownerToken);
  await expect(f.a.renew(old)).rejects.toBeInstanceOf(DistributedLeaseLostError);
  expect(await f.a.release(old)).toBe(false);
  // Even a caller that knows the new revision cannot use the old token.
  await expect(f.a.renew({ ...old, version: next.version })).rejects.toBeInstanceOf(DistributedLeaseLostError);
  expect(await f.a.release({ ...old, version: next.version })).toBe(false);
  expect(await f.db.query('SELECT owner_token FROM clawweb_distributed_locks')).toEqual([{ owner_token: next.ownerToken }]);
});

it('does not revive an expired lease even when nobody else has claimed it yet', async () => {
  const f = await fixture(), old = (await f.a.claim(lockOptions))!;
  f.clock.now += 120_000;
  await expect(f.a.renew(old)).rejects.toBeInstanceOf(DistributedLeaseLostError);
  expect(await f.a.release(old)).toBe(false);
  expect(await f.b.claim(lockOptions)).not.toBeNull();
});

it('retains the start-based cooldown after a quick release across staggered replicas', async () => {
  const f = await fixture(), start = f.clock.now;
  const lease = (await f.a.claim({ ...lockOptions, minIntervalMs: 60_000 }))!;
  f.clock.now += 5_000;
  expect(await f.a.release(lease)).toBe(true);
  f.clock.now = start + 8_000;
  expect(await f.b.claim(lockOptions)).toBeNull();
  f.clock.now = start + 59_999;
  expect(await f.b.claim(lockOptions)).toBeNull();
  f.clock.now = start + 60_000;
  expect(await f.b.claim(lockOptions)).not.toBeNull();
});

it('uses the database clock despite a large application wall-clock jump', async () => {
  const f = await fixture();
  const now = vi.spyOn(Date, 'now').mockReturnValue(0);
  const lease = (await f.a.claim(lockOptions))!;
  now.mockReturnValue(9_000_000_000_000);
  expect(await f.b.claim(lockOptions)).toBeNull();
  expect((await f.a.renew(lease)).remainingMs).toBe(120_000);
});

it('propagates storage failures instead of reporting contention', async () => {
  const f = await fixture();
  const failure = new Error('write unavailable'), exec = f.db.exec.bind(f.db);
  vi.spyOn(f.db, 'exec').mockImplementation((sql, params) => sql.startsWith('UPDATE clawweb_distributed_locks')
    ? Promise.reject(failure) : exec(sql, params));
  await expect(f.a.claim(lockOptions)).rejects.toBe(failure);
});

it('rejects a partial table without an effective unique lock key before any claim', async () => {
  const f = await fixture();
  await f.db.exec('DROP TABLE clawweb_distributed_locks');
  await f.db.exec('CREATE TABLE clawweb_distributed_locks (id INTEGER PRIMARY KEY AUTOINCREMENT, lock_id TEXT)');
  await expect(new DistributedLockRepository(f.db).claim(lockOptions)).rejects.toThrow('Incompatible clawweb_distributed_locks');
});

it.each([{ tenantId: '' }, { scene: 'x'.repeat(65) }, { leaseMs: 0 }, { leaseMs: 1.5 }, { minIntervalMs: -1 }])(
  'rejects invalid scope/duration before database access: %j', async invalid => {
    const f = await fixture(), query = vi.spyOn(f.db, 'query'), exec = vi.spyOn(f.db, 'exec');
    await expect(f.a.claim({ ...lockOptions, ...invalid })).rejects.toThrow('Invalid distributed lock');
    expect(query).not.toHaveBeenCalled(); expect(exec).not.toHaveBeenCalled();
  });

it('preserves creation time and refreshes the standard audit timestamp on claim, renewal and release', async () => {
  const f = await fixture();
  let lease = (await f.a.claim(lockOptions))!;
  const [created] = await f.db.query<{ gmt_create: number; gmt_modified: number; db_now: number }>(
    'SELECT gmt_create, gmt_modified, unixepoch() AS db_now FROM clawweb_distributed_locks');
  expect(created.gmt_create).toBeGreaterThan(0);
  expect(created.gmt_modified).toBeGreaterThanOrEqual(created.gmt_create);
  expect(created.gmt_modified).toBeLessThanOrEqual(created.db_now);
  for (const action of ['renew', 'release', 'claim'] as const) {
    await f.db.exec('UPDATE clawweb_distributed_locks SET gmt_create = 1, gmt_modified = 1');
    if (action === 'renew') lease = await f.a.renew(lease);
    else if (action === 'release') expect(await f.a.release(lease)).toBe(true);
    else expect(await f.b.claim(lockOptions)).not.toBeNull();
    const [row] = await f.db.query<{ gmt_create: number; gmt_modified: number; db_now: number }>(
      'SELECT gmt_create, gmt_modified, unixepoch() AS db_now FROM clawweb_distributed_locks');
    expect(row.gmt_create).toBe(1);
    expect(row.gmt_modified).toBeGreaterThan(1);
    expect(row.gmt_modified).toBeLessThanOrEqual(row.db_now);
  }
});

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function createMysqlMockDb(onFirstSchemaQuery?: () => Promise<void>): {
  db: IDatabase;
  schemaQueries: string[];
} {
  const schemaQueries: string[] = [];
  const columns = [
    { name: 'id', data_type: 'bigint', capacity: null, is_nullable: 'NO', extra: 'auto_increment', generation_expression: null },
    { name: 'lock_id', data_type: 'varchar', capacity: 64, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'environment', data_type: 'varchar', capacity: 16, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'scene', data_type: 'varchar', capacity: 64, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'tenant_id', data_type: 'varchar', capacity: 128, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'resource_key', data_type: 'varchar', capacity: 256, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'owner_token', data_type: 'varchar', capacity: 64, is_nullable: 'YES', extra: '', generation_expression: null },
    { name: 'lease_ms', data_type: 'bigint', capacity: null, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'expires_at_ms', data_type: 'bigint', capacity: null, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'next_acquire_at_ms', data_type: 'bigint', capacity: null, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'version', data_type: 'bigint', capacity: null, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'gmt_create', data_type: 'timestamp', capacity: null, is_nullable: 'NO', extra: '', generation_expression: null },
    { name: 'gmt_modified', data_type: 'timestamp', capacity: null, is_nullable: 'NO', extra: '', generation_expression: null },
  ];
  const indexes = [
    { name: 'PRIMARY', column_name: 'id', sub_part: null, seq: 1 },
    { name: 'uk_clawweb_distributed_lock', column_name: 'lock_id', sub_part: null, seq: 1 },
  ];
  const rows = new Map<string, {
    lock_id: string; owner_token: string | null; version: number; lease_ms: number;
    expires_at_ms: number; next_acquire_at_ms: number; db_now_ms: number;
  }>();
  const db: IDatabase = {
    dbType: 'mysql',
    dialect: mysqlDialect,
    async query<T>(sql: string, params?: unknown[]): Promise<T[]> {
      if (sql.includes('information_schema.COLUMNS')) {
        schemaQueries.push('COLUMNS');
        if (schemaQueries.length === 1 && onFirstSchemaQuery) await onFirstSchemaQuery();
        return columns as T[];
      }
      if (sql.includes('information_schema.STATISTICS')) {
        schemaQueries.push('STATISTICS');
        return indexes as T[];
      }
      if (sql.includes('information_schema.TABLES')) {
        schemaQueries.push('TABLES');
        return [{ engine: 'InnoDB' }] as T[];
      }
      if (sql.includes('FROM clawweb_distributed_locks WHERE lock_id = ?')) {
        const row = rows.get(String(params?.[0]));
        return (row ? [{ ...row }] : []) as T[];
      }
      return [] as T[];
    },
    async exec(sql: string, params?: unknown[]) {
      if (sql.startsWith('INSERT INTO clawweb_distributed_locks')) {
        const lockId = String(params?.[0]);
        if (rows.has(lockId)) {
          throw Object.assign(new Error('Duplicate entry'), { code: 'ER_DUP_ENTRY', errno: 1062 });
        }
        rows.set(lockId, {
          lock_id: lockId, owner_token: null, version: 0, lease_ms: 0,
          expires_at_ms: 0, next_acquire_at_ms: 0, db_now_ms: 1_000_000,
        });
        return { affectedRows: 1, insertId: rows.size };
      }
      if (sql.startsWith('UPDATE clawweb_distributed_locks SET owner_token = ?')) {
        const [ownerToken, leaseMs, expiresDelta, nextDelta, lockId, expectedVersion] = params as [
          string, number, number, number, string, number,
        ];
        const row = rows.get(lockId);
        if (!row || row.version !== expectedVersion || row.expires_at_ms > row.db_now_ms || row.next_acquire_at_ms > row.db_now_ms) {
          return { affectedRows: 0 };
        }
        row.owner_token = ownerToken;
        row.lease_ms = leaseMs;
        row.expires_at_ms = row.db_now_ms + expiresDelta;
        row.next_acquire_at_ms = row.db_now_ms + nextDelta;
        row.version += 1;
        return { affectedRows: 1 };
      }
      return { affectedRows: 0 };
    },
    async transaction<T>(fn: (tx: IDatabase) => Promise<T>) { return fn(db); },
    async close() {},
  };
  return { db, schemaQueries };
}

it('caches schema readiness per db across sequential and concurrent repository instances', async () => {
  const f = await fixture();
  const query = vi.spyOn(f.db, 'query');
  const concurrent = await Promise.all([
    new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'k1' }),
    new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'k2' }),
    new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'k3' }),
  ]);
  expect(concurrent.every(Boolean)).toBe(true);
  expect(await new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'k4' })).not.toBeNull();
  const pragmaChecks = query.mock.calls.filter(([sql]) => sql.includes('PRAGMA table_xinfo(clawweb_distributed_locks)'));
  expect(pragmaChecks).toHaveLength(1);
});

it('shares one in-flight information_schema check across concurrent and subsequent MySQL callers', async () => {
  const gate = deferred();
  const entered = deferred();
  const { db, schemaQueries } = createMysqlMockDb(async () => {
    entered.resolve();
    await gate.promise;
  });
  const pending = Promise.all([
    new DistributedLockRepository(db).claim({ ...lockOptions, resourceKey: 'm1' }),
    new DistributedLockRepository(db).claim({ ...lockOptions, resourceKey: 'm2' }),
    new DistributedLockRepository(db).claim({ ...lockOptions, resourceKey: 'm3' }),
  ]);
  await entered.promise;
  expect(schemaQueries).toEqual(['COLUMNS']);
  gate.resolve();
  const results = await pending;
  expect(results.every(Boolean)).toBe(true);
  expect(await new DistributedLockRepository(db).claim({ ...lockOptions, resourceKey: 'm4' })).not.toBeNull();
  expect(schemaQueries).toEqual(['COLUMNS', 'STATISTICS', 'TABLES']);
});

it('evicts a rejected schema check so subsequent retries recover cleanly', async () => {
  const f = await fixture();
  const failure = new Error('transient metadata timeout');
  const originalQuery = f.db.query.bind(f.db);
  let failOnce = true;
  const query = vi.spyOn(f.db, 'query').mockImplementation((sql, params) => {
    if (failOnce && sql.includes('PRAGMA table_xinfo(clawweb_distributed_locks)')) {
      failOnce = false;
      return Promise.reject(failure);
    }
    return originalQuery(sql, params);
  });
  const firstWave = await Promise.allSettled([
    new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'r1' }),
    new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'r2' }),
  ]);
  expect(firstWave).toEqual([
    { status: 'rejected', reason: failure },
    { status: 'rejected', reason: failure },
  ]);
  expect(await new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'r1' })).not.toBeNull();
  expect(await new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'r2' })).not.toBeNull();
  const pragmaChecks = query.mock.calls.filter(([sql]) => sql.includes('PRAGMA table_xinfo(clawweb_distributed_locks)'));
  expect(pragmaChecks).toHaveLength(2);
});

it('does not delete a newer cached readiness promise when an older in-flight check rejects', async () => {
  const f = await fixture();
  const staleCheck = deferred<unknown[]>();
  const staleStarted = deferred();
  const originalQuery = f.db.query.bind(f.db);
  let interceptFirst = true;
  const query = vi.spyOn(f.db, 'query').mockImplementation((sql, params) => {
    if (interceptFirst && sql.includes('PRAGMA table_xinfo(clawweb_distributed_locks)')) {
      interceptFirst = false;
      staleStarted.resolve();
      return staleCheck.promise as ReturnType<typeof originalQuery>;
    }
    return originalQuery(sql, params);
  });

  const staleAttempt = new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'stale' });
  await staleStarted.promise;
  resetDistributedLockSchemaCache(f.db);

  expect(await new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'fresh' })).not.toBeNull();

  const staleError = new Error('stale schema reflection failed');
  staleCheck.reject(staleError);
  await expect(staleAttempt).rejects.toBe(staleError);

  expect(await new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'after' })).not.toBeNull();
  const pragmaChecks = query.mock.calls.filter(([sql]) => sql.includes('PRAGMA table_xinfo(clawweb_distributed_locks)'));
  expect(pragmaChecks).toHaveLength(2);
});

it('isolates cached schema readiness across distinct db instances', async () => {
  const f = await fixture();
  const dbQuery = vi.spyOn(f.db, 'query');
  const otherQuery = vi.spyOn(f.other, 'query');

  expect(await new DistributedLockRepository(f.db).claim({ ...lockOptions, resourceKey: 'a' })).not.toBeNull();
  expect(await new DistributedLockRepository(f.other).claim({ ...lockOptions, resourceKey: 'b' })).not.toBeNull();
  expect(dbQuery.mock.calls.filter(([sql]) => sql.includes('PRAGMA table_xinfo(clawweb_distributed_locks)'))).toHaveLength(1);
  expect(otherQuery.mock.calls.filter(([sql]) => sql.includes('PRAGMA table_xinfo(clawweb_distributed_locks)'))).toHaveLength(1);

  const invalidDb = new SqliteDatabase(new Database(':memory:'));
  try {
    await expect(new DistributedLockRepository(invalidDb).claim(lockOptions)).rejects.toThrow('Incompatible clawweb_distributed_locks');
  } finally {
    await invalidDb.close();
  }
});
