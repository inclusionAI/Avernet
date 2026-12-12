/**
 * SqliteDatabase — local development adapter using node:sqlite (Node 22+).
 *
 * Uses DatabaseSync with WAL mode for concurrent read support.
 * All methods use parameterized queries to prevent SQL injection.
 */
import { AsyncLocalStorage } from "node:async_hooks";
import { existsSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import type { IDatabase, Row, ExecResult } from "./types.js";

type DatabaseSync = import("node:sqlite").DatabaseSync;
type TransactionScope = { active: boolean };

export type SqliteDatabaseOptions = {
  /** Path to the SQLite database file. Created if it doesn't exist. */
  path: string;
};

export class SqliteDatabase implements IDatabase {
  readonly dbType = "sqlite" as const;

  private db: DatabaseSync | null = null;
  private closed = false;
  private tail: Promise<unknown> = Promise.resolve();
  private readonly transactionScope = new AsyncLocalStorage<TransactionScope>();

  constructor(private options: SqliteDatabaseOptions) {}

  /** Open (or return existing) database connection with WAL mode enabled. */
  async connect(): Promise<void> {
    return this.exclusive(async () => {
      if (this.db) return;
      if (this.closed) throw new Error("SqliteDatabase: cannot reconnect after close()");

      const dir = dirname(this.options.path);
      if (!existsSync(dir)) {
        mkdirSync(dir, { recursive: true });
      }

      const sqlite = await import("node:sqlite");
      this.db = new sqlite.DatabaseSync(this.options.path);

      // Enable WAL mode for concurrent read support
      this.db.exec("PRAGMA journal_mode=WAL");
      // Enable foreign keys
      this.db.exec("PRAGMA foreign_keys=ON");
      // Busy timeout: wait up to 5s when another process holds the write lock
      // instead of immediately throwing SQLITE_BUSY. Essential when Claude Code
      // (stdio) and TeClaw (HTTP-SSE) processes write to the same DB file.
      this.db.exec("PRAGMA busy_timeout=5000");
    });
  }

  /** Queue unrelated work; only the owning async context may join a transaction. */
  private async exclusive<T>(fn: () => T | Promise<T>): Promise<T> {
    if (this.transactionScope.getStore()?.active) return fn();
    const next = this.tail.then(fn);
    this.tail = next.catch(() => undefined);
    return next;
  }

  private ensureOpen(): DatabaseSync {
    if (!this.db || this.closed) {
      throw new Error("SqliteDatabase: database is not open. Call connect() first or after close().");
    }
    return this.db;
  }

  async query<T = Row>(sql: string, params: unknown[] = []): Promise<T[]> {
    return this.exclusive(() => {
      const stmt = this.ensureOpen().prepare(sql);
      return stmt.all(...params as import("node:sqlite").SQLInputValue[]) as T[];
    });
  }

  async exec(sql: string, params: unknown[] = []): Promise<ExecResult> {
    return this.exclusive(() => {
      const db = this.ensureOpen();
      if (params.length > 0) {
        const stmt = db.prepare(sql);
        const result = stmt.run(...params as import("node:sqlite").SQLInputValue[]) as { lastInsertRowid: number; changes: number };
        return { affectedRows: result.changes, insertId: result.lastInsertRowid };
      }
      // For DDL or parameterless statements, use db.exec()
      db.exec(sql);
      return { affectedRows: 0 };
    });
  }

  private transactionView(scope: TransactionScope): IDatabase {
    const assertActive = () => {
      if (!scope.active || this.transactionScope.getStore() !== scope) {
        throw new Error("SqliteDatabase: transaction view is not active in this context");
      }
    };
    const tx: IDatabase = {
      dbType: this.dbType,
      query: async <T = Row>(sql: string, params?: unknown[]) => {
        assertActive();
        return this.query<T>(sql, params);
      },
      exec: async (sql, params) => {
        assertActive();
        return this.exec(sql, params);
      },
      // Nested calls join the owning transaction, without an independent commit.
      transaction: async fn => {
        assertActive();
        return fn(tx);
      },
      close: async () => { throw new Error("SqliteDatabase: cannot close a transaction view"); },
    };
    return tx;
  }

  async transaction<T>(fn: (db: IDatabase) => Promise<T>): Promise<T> {
    const owner = this.transactionScope.getStore();
    if (owner?.active) return fn(this.transactionView(owner));

    return this.exclusive(async () => {
      const db = this.ensureOpen();
      db.exec("BEGIN IMMEDIATE");
      const scope = { active: true };
      try {
        const result = await this.transactionScope.run(scope, () => fn(this.transactionView(scope)));
        db.exec("COMMIT");
        return result;
      } catch (error) {
        db.exec("ROLLBACK");
        throw error;
      } finally {
        scope.active = false;
      }
    });
  }

  async close(): Promise<void> {
    if (this.transactionScope.getStore()?.active) throw new Error("SqliteDatabase: cannot close inside a transaction");
    return this.exclusive(() => {
      if (this.closed || !this.db) return;
      this.db.close();
      this.db = null;
      this.closed = true;
    });
  }
}
