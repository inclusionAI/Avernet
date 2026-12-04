import Database from 'better-sqlite3';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { dialectFor, sqliteDialect, zdasDialect } from '@avernet/clawweb-shared/server/db/dialect';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { AISTUDIO_STATE_SCHEMA_CACHE_TTL_MS, resetAIStudioStateSchemaCacheForTests } from '../aistudio-train-state.js';
import { AIStudioTrainWatchRepository } from '../aistudio-train-watch-repository.js';
import { AIStudioTrainManualAuditRepository } from '../aistudio-train-manual-audit-repository.js';
import { watchFixture } from '../../contracts/__tests__/aistudio-train.fixture.js';
import { manualAuditEvent } from './aistudio-train-manual-audit.fixture.js';

const opened: Database.Database[] = [];
afterEach(() => {
  vi.useRealTimers();
  for (const db of opened.splice(0)) db.close();
});
function fixture() {
  const raw = new Database(':memory:'); opened.push(raw);
  // Execute the REAL v71 ZDAS render (round-tripped to SQLite for this fixture).
  // Its standalone indexes become SELECT 0, leaving all columns but no key UNIQUE.
  const ddl = migrations.find(m => m.version === 71)!.sql.map(sql => zdasDialect.renderDdl(sql));
  expect(ddl[1]).toContain('standalone CREATE INDEX skipped');
  for (const sql of ddl) raw.exec(sqliteDialect.renderDdl(sql));
  raw.exec(`CREATE TABLE flow_events(id INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT,flow_id TEXT,workflow_id TEXT,
    node_id TEXT,event_type TEXT,attempt INTEGER,time BIGINT,data_json TEXT,error_text TEXT,gmt_create INTEGER,gmt_modified INTEGER)`);
  const db = new SqliteDatabase(raw);
  return {raw, db, watches: new AIStudioTrainWatchRepository(db), audits: new AIStudioTrainManualAuditRepository(db)};
}

function readinessBarrier() {
  let release!: () => void;
  const reached = new Promise<void>(resolve => { release = resolve; });
  return { reached, release };
}

describe('existing config schema uniqueness is a read-only AIS prerequisite', () => {
  it('does not bless actual ZDAS v71 rendering without its skipped unique index', async () => {
    const {raw, watches, audits} = fixture();
    expect(await watches.isReady()).toBe(false);
    expect(await audits.isReady()).toBe(false);
    // Direct repository calls must fail too, rather than ACK duplicate watches/receipts.
    for (let replay = 0; replay < 2; replay++) {
      await expect(watches.create(watchFixture())).rejects.toThrow(/unique/i);
      await expect(audits.insertAIStudioTrainManualAudit(manualAuditEvent())).rejects.toThrow(/unique/i);
    }
    expect(raw.prepare('SELECT COUNT(*) AS n FROM cm_app_config').get()).toEqual({n: 0});
    expect(raw.prepare('SELECT COUNT(*) AS n FROM flow_events').get()).toEqual({n: 0});
    expect(raw.prepare("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='cm_app_config'").all()).toEqual([]);
  });
  it.each([
    'CREATE INDEX wrong ON cm_app_config(config_key)',
    'CREATE UNIQUE INDEX wrong ON cm_app_config(config_key,version)',
    'CREATE UNIQUE INDEX wrong ON cm_app_config(config_key) WHERE enabled=1',
    'CREATE UNIQUE INDEX wrong ON cm_app_config(lower(config_key))',
  ])('rejects insufficient uniqueness: %s', async sql => {
    const {raw, watches, audits} = fixture(); raw.exec(sql);
    expect(await watches.isReady()).toBe(false); expect(await audits.isReady()).toBe(false);
  });
  it('accepts an already existing full single-column key and preserves exact replay', async () => {
    const {raw, watches, audits} = fixture();
    raw.exec('CREATE UNIQUE INDEX existing_config_key ON cm_app_config(config_key)');
    expect(await watches.isReady()).toBe(true); expect(await audits.isReady()).toBe(true);
    const w = watchFixture(); expect(await watches.create(w)).toEqual(w);
    expect(await watches.create({...w, watchId: 'replay'})).toEqual(w);
    expect(await audits.insertAIStudioTrainManualAudit(manualAuditEvent())).toBe(true);
    expect(await audits.insertAIStudioTrainManualAudit(manualAuditEvent())).toBe(true);
    expect(raw.prepare('SELECT COUNT(*) AS n FROM cm_app_config').get()).toEqual({n: 2});
    expect(raw.prepare('SELECT COUNT(*) AS n FROM flow_events').get()).toEqual({n: 1});
  });
  it.each(['mysql', 'zdas'] as const)('requires full-column unique metadata for %s and fails closed on metadata errors', async dbType => {
    let rows: unknown[] = [];
    const query = vi.fn(async (sql: string) => sql.includes('information_schema.STATISTICS') ? rows : []);
    const db = {dbType, dialect: dialectFor(dbType), query} as any;
    const watches = new AIStudioTrainWatchRepository(db), audits = new AIStudioTrainManualAuditRepository(db);
    for (const invalid of [[], [{index_name:'key',column_name:'config_key',prefix_length:10}],
      [{index_name:'key',column_name:'config_key',prefix_length:null}, {index_name:'key',column_name:'version',prefix_length:null}]]) {
      rows = invalid;
      expect(await watches.isReady()).toBe(false); expect(await audits.isReady()).toBe(false);
    }
    rows = [{index_name:'key',column_name:'config_key',prefix_length:null}];
    expect(await watches.isReady()).toBe(true); expect(await audits.isReady()).toBe(true);
    expect(query.mock.calls.some(([sql]) => /NON_UNIQUE = 0/.test(sql))).toBe(true);
    resetAIStudioStateSchemaCacheForTests(db);
    query.mockRejectedValue(new Error('metadata unavailable'));
    expect(await watches.isReady()).toBe(false); expect(await audits.isReady()).toBe(false);
  });
  it('blocks later mutations if the required unique key is lost, without repairing schema', async () => {
    const {raw, watches} = fixture(); raw.exec('CREATE UNIQUE INDEX existing_config_key ON cm_app_config(config_key)');
    const w = await watches.create(watchFixture()); raw.exec('DROP INDEX existing_config_key');
    await expect(watches.compareAndSwap(1, {...w, version:2})).rejects.toThrow(/unique/i);
    await expect(watches.requestManualPoll(1, {...w, version:2,manualRequestedAt:200,lastManualRequestedAt:200,manualRequestedBy:'owner'})).rejects.toThrow(/unique/i);
    expect(await watches.find(w.flowId,w.nodeId,w.attempt)).toEqual(w);
  });
});

const validRemoteIndexes = [{ index_name: 'key', column_name: 'config_key', prefix_length: null }];

function remoteSource(dbType: 'mysql' | 'zdas') {
  const indexes = vi.fn(async (_connection: 'root' | 'tx') => validRemoteIndexes);
  const exec = vi.fn(async () => ({ affectedRows: 1, insertId: 1 }));
  const transactions: IDatabase[] = [];
  function handle(connection: 'root' | 'tx'): IDatabase {
    return {
      dbType,
      dialect: dialectFor(dbType),
      async query<T>(sql: string): Promise<T[]> {
        if (sql.includes('information_schema.STATISTICS')) return await indexes(connection) as T[];
        return [];
      },
      exec,
      async transaction<T>(fn: (db: IDatabase) => Promise<T>): Promise<T> {
        const tx = handle('tx');
        transactions.push(tx);
        return fn(tx);
      },
      close: vi.fn(),
    };
  }
  const db = handle('root');
  return { indexes, exec, transactions, watches: new AIStudioTrainWatchRepository(db), audits: new AIStudioTrainManualAuditRepository(db) };
}

describe('AIStudio readiness schema probes', () => {
  it('shares an in-flight observation while writes still reject a missing unique key', async () => {
    const { raw, db, watches, audits } = fixture();
    raw.exec('CREATE UNIQUE INDEX existing_config_key ON cm_app_config(config_key)');
    const watch = await watches.create(watchFixture());
    const observed = readinessBarrier();
    const resume = readinessBarrier();
    const runQuery = db.query.bind(db);
    const query = vi.spyOn(db, 'query').mockImplementation(async (sql, params) => {
      const rows = await runQuery(sql, params);
      if (sql.includes('pragma_index_info')) {
        observed.release();
        await resume.reached;
      }
      return rows;
    });

    const first = watches.isReady();
    await observed.reached;
    raw.exec('DROP INDEX existing_config_key');
    const overlapping = audits.isReady();
    try {
      await expect(watches.compareAndSwap(1, { ...watch, version: 2 })).rejects.toThrow(/unique/i);
      expect(await watches.find(watch.flowId, watch.nodeId, watch.attempt)).toEqual(watch);
    } finally {
      resume.release();
    }

    await expect(Promise.all([first, overlapping])).resolves.toEqual([true, true]);
    const indexListCalls = () => query.mock.calls.filter(([sql]) => sql.includes('pragma_index_list')).length;
    expect(indexListCalls()).toBe(1);
    await expect(watches.isReady()).resolves.toBe(false);
    expect(indexListCalls()).toBe(2);
  });

  it('starts a SQLite transaction-local probe even while the outer probe is queued', async () => {
    const { raw, db, watches } = fixture();
    raw.exec('CREATE UNIQUE INDEX existing_config_key ON cm_app_config(config_key)');
    const transactionStarted = readinessBarrier();
    const startInnerProbe = readinessBarrier();
    const query = vi.spyOn(db, 'query');
    let innerProbe: Promise<boolean> | undefined;
    const transaction = db.transaction(async () => {
      transactionStarted.release();
      await startInnerProbe.reached;
      innerProbe = watches.isReady();
      const stateQueries = query.mock.calls.filter(([sql]) => sql.includes('FROM cm_app_config LIMIT 0'));
      // Do not await a shared promise here if it is queued behind this transaction.
      return stateQueries.length === 2 && await innerProbe;
    });

    await transactionStarted.reached;
    const outerProbe = watches.isReady();
    startInnerProbe.release();
    await expect(transaction).resolves.toBe(true);
    await expect(outerProbe).resolves.toBe(true);
    await expect(innerProbe).resolves.toBe(true);
  });

  it('does not expose an uncommitted SQLite schema observation outside its transaction', async () => {
    const { raw, db, watches } = fixture();
    const observed = readinessBarrier();
    const finish = readinessBarrier();
    const runQuery = db.query.bind(db);
    const query = vi.spyOn(db, 'query').mockImplementation(async (sql, params) => {
      const rows = await runQuery(sql, params);
      if (sql.includes('pragma_index_info')) {
        observed.release();
        await finish.reached;
      }
      return rows;
    });
    const transaction = db.transaction(async () => {
      raw.exec('CREATE UNIQUE INDEX uncommitted_config_key ON cm_app_config(config_key)');
      await expect(watches.isReady()).resolves.toBe(true);
      throw new Error('rollback schema change');
    });
    const rolledBack = expect(transaction).rejects.toThrow('rollback schema change');

    await observed.reached;
    const outerProbe = watches.isReady();
    finish.release();
    await rolledBack;
    await expect(outerProbe).resolves.toBe(false);
    expect(query.mock.calls.filter(([sql]) => sql.includes('pragma_index_list'))).toHaveLength(2);
  });

  it.each(['mysql', 'zdas'] as const)('caches successful %s checks across readiness and fresh write transactions for 60s', async dbType => {
    vi.useFakeTimers();
    const { watches, audits, indexes, transactions, exec } = remoteSource(dbType);
    const watch = watchFixture();
    await expect(watches.isReady()).resolves.toBe(true);
    vi.advanceTimersByTime(AISTUDIO_STATE_SCHEMA_CACHE_TTL_MS - 1);
    await expect(watches.isReady()).resolves.toBe(true);
    await expect(audits.isReady()).resolves.toBe(true);
    await expect(watches.create(watch)).resolves.toEqual(watch);
    await expect(watches.compareAndSwap(1, { ...watch, version: 2 })).resolves.toBe(false);
    await expect(watches.requestManualPoll(1, {
      ...watch, version: 2, manualRequestedAt: 200, lastManualRequestedAt: 200, manualRequestedBy: 'owner',
    })).resolves.toBe(false);
    await expect(audits.insertAIStudioTrainManualAudit(manualAuditEvent())).resolves.toBe(true);
    expect(new Set(transactions).size).toBe(4);
    expect(indexes).toHaveBeenCalledExactlyOnceWith('root');

    vi.advanceTimersByTime(1);
    indexes.mockRejectedValue(new Error('metadata unavailable'));
    await expect(watches.create(watch)).rejects.toThrow('metadata unavailable');
    expect(exec).toHaveBeenCalledTimes(4);
    await expect(Promise.all([watches.isReady(), audits.isReady()])).resolves.toEqual([false, false]);
    expect(indexes.mock.calls).toEqual([['root'], ['tx'], ['root']]);
    indexes.mockResolvedValue(validRemoteIndexes);
    await expect(watches.create(watch)).resolves.toEqual(watch);
    await expect(audits.isReady()).resolves.toBe(true);
    expect(indexes.mock.calls).toEqual([['root'], ['tx'], ['root'], ['tx']]);
  });

  it.each(['mysql', 'zdas'] as const)('isolates %s instances and retries after a shared first failure', async dbType => {
    const first = remoteSource(dbType);
    const other = remoteSource(dbType);
    first.indexes.mockRejectedValueOnce(new Error('metadata unavailable'));
    await expect(Promise.all([
      first.watches.isReady(), first.audits.isReady(), other.watches.isReady(),
    ])).resolves.toEqual([false, false, true]);
    expect(first.indexes).toHaveBeenCalledTimes(1);
    expect(other.indexes).toHaveBeenCalledTimes(1);
    await expect(first.watches.isReady()).resolves.toBe(true);
    await expect(first.audits.isReady()).resolves.toBe(true);
    expect(first.indexes).toHaveBeenCalledTimes(2);
  });

  it('lets a connection-holding write finish while a root probe waits for the pool', async () => {
    vi.useFakeTimers();
    const { watches, indexes } = remoteSource('zdas');
    const releasePool = readinessBarrier();
    const poll = readinessBarrier();
    indexes.mockImplementation(async connection => {
      if (connection === 'root') {
        poll.release();
        await releasePool.reached;
      }
      return validRemoteIndexes;
    });
    const readiness = watches.isReady();
    await poll.reached;
    const watch = watchFixture();
    const write = watches.create(watch);
    try {
      await vi.waitFor(() => expect(indexes).toHaveBeenCalledWith('tx'), { timeout: 500 });
      await expect(write).resolves.toEqual(watch);
      await expect(watches.create(watch)).resolves.toEqual(watch);
      expect(indexes.mock.calls).toEqual([['root'], ['tx']]);
      vi.advanceTimersByTime(60_000);
      await expect(watches.create(watch)).resolves.toEqual(watch);
      await expect(watches.create(watch)).resolves.toEqual(watch);
      expect(indexes.mock.calls).toEqual([['root'], ['tx'], ['tx']]);
    } finally {
      releasePool.release();
    }
    await expect(readiness).resolves.toBe(true);
  });

  it('does not cache an overlapping root success after an independent write probe fails', async () => {
    const { watches, indexes } = remoteSource('mysql');
    const rootStarted = readinessBarrier();
    const releaseRoot = readinessBarrier();
    let slowRoot = true;
    indexes.mockImplementation(async connection => {
      if (connection === 'tx') throw new Error('metadata unavailable');
      if (slowRoot) {
        rootStarted.release();
        await releaseRoot.reached;
      }
      return validRemoteIndexes;
    });

    const first = watches.isReady();
    await rootStarted.reached;
    try {
      await expect(watches.create(watchFixture())).rejects.toThrow('metadata unavailable');
    } finally {
      slowRoot = false;
      releaseRoot.release();
    }
    await expect(first).resolves.toBe(true);
    await expect(watches.isReady()).resolves.toBe(true);
    expect(indexes.mock.calls).toEqual([['root'], ['tx'], ['root']]);
  });

  it('invalidates a replacement probe if a slow independent transaction check fails', async () => {
    vi.useFakeTimers();
    const { watches, indexes } = remoteSource('mysql');
    const releaseFirst = readinessBarrier();
    const txStarted = readinessBarrier();
    const releaseTx = readinessBarrier();
    const nextStarted = readinessBarrier();
    const releaseNext = readinessBarrier();
    indexes.mockImplementationOnce(async () => {
      await releaseFirst.reached;
      return validRemoteIndexes;
    }).mockImplementationOnce(async () => {
      txStarted.release();
      await releaseTx.reached;
      throw new Error('metadata unavailable');
    }).mockImplementationOnce(async () => {
      nextStarted.release();
      await releaseNext.reached;
      return validRemoteIndexes;
    });

    const first = watches.isReady();
    const write = expect(watches.create(watchFixture())).rejects.toThrow('metadata unavailable');
    await txStarted.reached;
    releaseFirst.release();
    await expect(first).resolves.toBe(true);
    vi.advanceTimersByTime(AISTUDIO_STATE_SCHEMA_CACHE_TTL_MS);
    const next = watches.isReady();
    await nextStarted.reached;
    releaseTx.release();
    await write;
    releaseNext.release();

    await expect(next).resolves.toBe(true);
    await expect(watches.isReady()).resolves.toBe(true);
    expect(indexes.mock.calls).toEqual([['root'], ['tx'], ['root'], ['root']]);
  });

  it('runs the audit-only probe independently and releases the shared schema probe before it finishes', async () => {
    const { raw, db, watches, audits } = fixture();
    raw.exec('CREATE UNIQUE INDEX existing_config_key ON cm_app_config(config_key)');
    const auditStarted = readinessBarrier();
    const finishAudit = readinessBarrier();
    const runQuery = db.query.bind(db);
    const query = vi.spyOn(db, 'query').mockImplementation(async (sql, params) => {
      if (sql.includes('FROM flow_events LIMIT 0')) {
        auditStarted.release();
        await finishAudit.reached;
        throw new Error('flow_events unavailable');
      }
      return runQuery(sql, params);
    });

    const audit = audits.isReady();
    const overlapping = watches.isReady();
    await auditStarted.reached;
    try {
      await expect(overlapping).resolves.toBe(true);
      await expect(watches.isReady()).resolves.toBe(true);
      expect(query.mock.calls.filter(([sql]) => sql.includes('pragma_index_list'))).toHaveLength(2);
    } finally {
      finishAudit.release();
    }
    await expect(audit).resolves.toBe(false);
  });
});
