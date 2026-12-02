/**
 * SqliteDatabase — local development adapter using node:sqlite (Node 22+).
 *
 * Uses DatabaseSync with WAL mode for concurrent read support.
 * All methods use parameterized queries to prevent SQL injection.
 */
import { AsyncLocalStorage } from "node:async_hooks";
import { existsSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import type { IDatabase, Row, ExecResult } from "./types.js";

type DatabaseSync = import("node:sqlite").DatabaseSync;
type Queue = { tail: Promise<unknown> };
type TransactionScope = Queue & { accepting: boolean; parent?: TransactionScope };

export type SqliteDatabaseOptions = {
  /** Path to the SQLite database file. Created if it doesn't exist. */
  path: string;
};

export class SqliteDatabase implements IDatabase {
  readonly dbType = "sqlite" as const;

  private db: DatabaseSync | null = null;
  private closed = false;
  private readonly connectionQueue: Queue = { tail: Promise.resolve() };
  private readonly transactionScope = new AsyncLocalStorage<TransactionScope>();
  private nextSavepoint = 0;

  constructor(private options: SqliteDatabaseOptions) {}

  /** Open (or return existing) database connection with WAL mode enabled. */
  connect(): Promise<void> {
    return this.exclusive(async () => {
      if (this.db) return;
      if (this.closed) throw new Error("SqliteDatabase: cannot reconnect after close()");
      const dir = dirname(this.options.path);
      if (!existsSync(dir)) mkdirSync(dir, { recursive: true });
      const sqlite = await import("node:sqlite");
      const db = new sqlite.DatabaseSync(this.options.path);
      try {
        // Wait for other processes sharing this file, including during WAL setup.
        db.exec("PRAGMA busy_timeout=5000");
        db.exec("PRAGMA journal_mode=WAL");
        db.exec("PRAGMA foreign_keys=ON");
        this.db = db;
      } catch (error) {
        db.close();
        throw error;
      }
    });
  }

  private enqueue<T>(queue: Queue, operation: () => T | Promise<T>): Promise<T> {
    const work = queue.tail.then(operation);
    // An operation failure must not poison later, unrelated callers.
    queue.tail = work.catch(() => undefined);
    return work;
  }

  /** Only the owning async scope can join a transaction. Everyone else waits
   * for its entire callback, commit/rollback and admitted statements to finish. */
  private exclusive<T>(operation: () => T | Promise<T>): Promise<T> {
    const scope = this.transactionScope.getStore();
    if (scope && !scope.accepting) return Promise.reject(new Error("SqliteDatabase: transaction scope is no longer active"));
    return this.enqueue(scope ?? this.connectionQueue, operation);
  }

  private ensureOpen(): DatabaseSync {
    if (!this.db || this.closed) {
      throw new Error("SqliteDatabase: database is not open. Call connect() first or after close().");
    }
    return this.db;
  }

  query<T = Row>(sql: string, params: unknown[] = []): Promise<T[]> {
    return this.exclusive(() => {
      const stmt = this.ensureOpen().prepare(sql);
      return stmt.all(...params as import("node:sqlite").SQLInputValue[]) as T[];
    });
  }

  exec(sql: string, params: unknown[] = []): Promise<ExecResult> {
    return this.exclusive(() => {
      const db = this.ensureOpen();
      if (params.length > 0) {
        const result = db.prepare(sql).run(...params as import("node:sqlite").SQLInputValue[]) as { lastInsertRowid: number; changes: number };
        return { affectedRows: result.changes, insertId: result.lastInsertRowid };
      }
      db.exec(sql);
      return { affectedRows: 0 };
    });
  }

  transaction<T>(fn: (db: IDatabase) => Promise<T>): Promise<T> {
    const parent = this.transactionScope.getStore();
    return this.exclusive(() => this.runTransaction(fn, parent));
  }

  private async beginImmediate(db: DatabaseSync): Promise<void> {
    const timeout = Number(db.prepare("PRAGMA busy_timeout").get()?.timeout);
    const deadline = performance.now() + timeout;
    // A synchronous busy wait would block another connection's async callback
    // on this event loop, preventing it from committing and releasing its lock.
    // This connection's queue is held throughout the asynchronous retry.
    db.exec("PRAGMA busy_timeout=0");
    try {
      for (;;) {
        try {
          db.exec("BEGIN IMMEDIATE");
          return;
        } catch (error) {
          const remaining = deadline - performance.now();
          const { errcode } = (error ?? {}) as { errcode?: number };
          if (errcode === undefined || (errcode & 0xff) !== 5 /* SQLITE_BUSY */ || !(remaining > 0)) throw error;
          await delay(Math.min(10, remaining));
        }
      }
    } finally {
      db.exec(`PRAGMA busy_timeout=${timeout}`);
    }
  }

  private async runTransaction<T>(fn: (db: IDatabase) => Promise<T>, parent?: TransactionScope): Promise<T> {
    const db = this.ensureOpen();
    const savepoint = parent ? `taskguard_sp_${++this.nextSavepoint}` : undefined;
    if (savepoint) db.exec(`SAVEPOINT ${savepoint}`);
    else await this.beginImmediate(db);
    const scope: TransactionScope = { accepting: true, tail: Promise.resolve(), parent };
    try {
      let result: T;
      try {
        result = await this.transactionScope.run(scope, () => fn(this.facade(scope)));
      } finally {
        // Expire both facade and inherited async context before draining already
        // admitted work. A detached continuation cannot extend or escape the TX.
        scope.accepting = false;
        await scope.tail;
      }
      db.exec(savepoint ? `RELEASE SAVEPOINT ${savepoint}` : "COMMIT");
      return result;
    } catch (error) {
      try {
        db.exec(savepoint ? `ROLLBACK TO SAVEPOINT ${savepoint}` : "ROLLBACK");
        if (savepoint) db.exec(`RELEASE SAVEPOINT ${savepoint}`);
      } catch (rollbackError) {
        // Unknown transaction state is not authority to acknowledge future
        // writes. Retire this connection rather than leak work into a failed TX.
        this.db = null;
        this.closed = true;
        const errors = [error, rollbackError];
        try { db.close(); } catch (closeError) { errors.push(closeError); }
        throw new AggregateError(errors, "SqliteDatabase: transaction rollback failed; connection closed");
      }
      throw error;
    }
  }

  private withinScope<T>(scope: TransactionScope, operation: () => Promise<T>): Promise<T> {
    let caller = this.transactionScope.getStore();
    if (!scope.accepting || !caller?.accepting) return Promise.reject(new Error("SqliteDatabase: transaction scope is no longer active"));
    // A parent facade is valid inside its nested transaction, but an unrelated
    // caller cannot borrow an active facade to bypass the connection queue.
    while (caller && caller !== scope) caller = caller.parent;
    if (!caller) return Promise.reject(new Error("SqliteDatabase: transaction facade used outside its owning scope"));
    return operation();
  }

  private facade(scope: TransactionScope): IDatabase {
    return {
      dbType: this.dbType,
      query: <T = Row>(sql: string, params?: unknown[]) => this.withinScope(scope, () => this.query<T>(sql, params)),
      exec: (sql, params) => this.withinScope(scope, () => this.exec(sql, params)),
      transaction: fn => this.withinScope(scope, () => this.transaction(fn)),
      close: () => this.withinScope(scope, () => this.close()),
    };
  }

  close(): Promise<void> {
    // Queuing behind our own transaction would deadlock; closing immediately
    // would invalidate accepted work. Only the external owner may close it.
    if (this.transactionScope.getStore()?.accepting) return Promise.reject(new Error("SqliteDatabase: cannot close during a transaction"));
    return this.exclusive(() => {
      if (this.closed || !this.db) return;
      this.db.close();
      this.db = null;
      this.closed = true;
    });
  }
}
