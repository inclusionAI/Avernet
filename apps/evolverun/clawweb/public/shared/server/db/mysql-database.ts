import type mysql from "mysql2/promise";
import type { IDatabase, ExecResult, TransactionOptions } from "../db.js";
import { dialectFor, type Dialect } from "./dialect.js";

export class MysqlDatabase implements IDatabase {
  readonly dbType: "mysql" | "zdas";
  readonly dialect: Dialect;
  private pool: mysql.Pool;

  constructor(pool: mysql.Pool, dbType: "mysql" | "zdas" = "mysql") {
    this.pool = pool;
    this.dbType = dbType;
    this.dialect = dialectFor(dbType);
  }

  async query<T>(sql: string, params?: unknown[]): Promise<T[]> {
    const [rows] = await this.pool.query(sql, params as mysql.QueryValues | undefined);
    return rows as T[];
  }

  async exec(sql: string, params?: unknown[]): Promise<ExecResult> {
    // Use pool.query() (text protocol) instead of pool.execute() (binary protocol).
    // pool.execute() creates server-side Prepared Statements that consume cursors;
    // under high concurrency with OceanBase/MySQL this exhausts open_cursors limits.
    // For one-shot write operations (INSERT/UPDATE/DELETE) there is no performance
    // benefit from prepared statements — the text protocol is just as fast and
    // does not leak cursors. See: maximum open cursors exceeded production incident.
    const [result] = await this.pool.query(sql, params as mysql.QueryValues | undefined);
    const r = result as mysql.ResultSetHeader;
    return { affectedRows: r.affectedRows, insertId: r.insertId || undefined };
  }

  async transaction<T>(fn: (db: IDatabase) => Promise<T>, options?: TransactionOptions): Promise<T> {
    const started = performance.now();
    const conn = await this.pool.getConnection();
    let began = false;
    let discard = false;
    try {
      try { options?.onConnectionWait?.(performance.now() - started); } catch { /* Diagnostics are best effort. */ }
      // SET TRANSACTION (without SESSION) applies only to the next transaction.
      // Never release a connection with an unconsumed next-transaction setting.
      if (options?.isolation) await conn.query('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ');
      await conn.beginTransaction();
      began = true;
      const txDb = new MysqlTransactionDb(conn, this.dbType);
      const result = await fn(txDb);
      await conn.commit();
      return result;
    } catch (err) {
      if (!began && options?.isolation) discard = true;
      try { await conn.rollback(); } catch { discard = true; }
      throw err;
    } finally {
      if (discard) conn.destroy(); else conn.release();
    }
  }

  async close(): Promise<void> {
    await this.pool.end();
  }
}

class MysqlTransactionDb implements IDatabase {
  readonly dbType: "mysql" | "zdas";
  readonly dialect: Dialect;
  private conn: mysql.PoolConnection;

  constructor(conn: mysql.PoolConnection, dbType: "mysql" | "zdas" = "mysql") {
    this.conn = conn;
    this.dbType = dbType;
    this.dialect = dialectFor(dbType);
  }

  async query<T>(sql: string, params?: unknown[]): Promise<T[]> {
    const [rows] = await this.conn.query(sql, params as mysql.QueryValues | undefined);
    return rows as T[];
  }

  async exec(sql: string, params?: unknown[]): Promise<ExecResult> {
    // Use conn.query() instead of conn.execute() to avoid server-side Prepared
    // Statement cursor leaks on OceanBase/MySQL. Same rationale as MysqlDatabase.exec().
    const [result] = await this.conn.query(sql, params as mysql.QueryValues | undefined);
    const r = result as mysql.ResultSetHeader | null;
    if (!r) {
      return { affectedRows: 0 };
    }
    return { affectedRows: r.affectedRows, insertId: r.insertId || undefined };
  }

  async transaction<T>(fn: (db: IDatabase) => Promise<T>, options?: TransactionOptions): Promise<T> {
    if (options?.onConnectionWait || options?.isolation) throw new Error("Cannot change options inside an active transaction");
    return fn(this);
  }

  async close(): Promise<void> {}
}
