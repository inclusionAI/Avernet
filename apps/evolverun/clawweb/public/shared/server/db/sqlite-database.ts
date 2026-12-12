import { AsyncLocalStorage } from 'node:async_hooks';
import type Database from 'better-sqlite3';
import type { ExecResult, IDatabase } from '../db.js';
import { sqliteDialect } from './dialect.js';

/** One connection must not interleave async transactions or unrelated statements.
 * The facade and repositories already bound to this connection may participate
 * in the current transaction; unrelated callers are queued until it ends. */
export class SqliteDatabase implements IDatabase {
  readonly dbType = 'sqlite' as const;
  readonly dialect = sqliteDialect;
  private tail: Promise<unknown> = Promise.resolve();
  private readonly transactionScope = new AsyncLocalStorage<{ active: boolean }>();

  constructor(private db: Database.Database, private inTransaction = false) {}

  isInTransaction(): boolean {
    return this.inTransaction || this.transactionScope.getStore()?.active === true;
  }

  private exclusive<T>(fn: () => T | Promise<T>): Promise<T> {
    if (this.isInTransaction()) return Promise.resolve().then(fn);
    const next = this.tail.then(fn);
    this.tail = next.catch(() => undefined);
    return next;
  }

  query<T>(sql: string, params?: unknown[]): Promise<T[]> {
    return this.exclusive(() => this.db.prepare(sql).all(...(params ?? [])) as T[]);
  }

  exec(sql: string, params?: unknown[]): Promise<ExecResult> {
    return this.exclusive(() => {
      if (params === undefined) {
        this.db.exec(sql);
        return { affectedRows: 0, insertId: undefined };
      }
      const result = this.db.prepare(sql).run(...params);
      return { affectedRows: result.changes, insertId: Number(result.lastInsertRowid) };
    });
  }

  transaction<T>(fn: (db: IDatabase) => Promise<T>): Promise<T> {
    if (this.isInTransaction()) return fn(this);
    return this.exclusive(async () => {
      this.db.exec('BEGIN IMMEDIATE');
      const scope = { active: true };
      try {
        const result = await this.transactionScope.run(scope, () => fn(new SqliteDatabase(this.db, true)));
        this.db.exec('COMMIT');
        return result;
      } catch (error) {
        this.db.exec('ROLLBACK');
        throw error;
      } finally {
        scope.active = false;
      }
    });
  }

  close(): Promise<void> {
    return this.exclusive(() => { this.db.close(); });
  }
}

/** Reports transaction handles and root handles used inside their own transaction. */
export function isSQLiteInTransaction(db: IDatabase): boolean {
  return db instanceof SqliteDatabase && db.isInTransaction();
}
