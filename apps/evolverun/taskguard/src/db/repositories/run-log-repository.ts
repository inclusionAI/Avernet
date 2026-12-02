/**
 * RunLogRepository — persists and queries run_logs records.
 *
 * Stores console log output captured during workflow execution,
 * keyed by flow_id for run archive generation.
 *
 * Best-effort writes: DB failure is logged but doesn't throw.
 */
import type { IDatabase, Row } from "../types.js";
import { nowForDb } from "../types.js";
import type {
  IRunLogRepository,
  RunLogRow,
  RunLogInsert,
} from "./types.js";

const INSERT_SQL = `INSERT INTO run_logs (
  flow_id, node_id, level, source, message, timestamp, seq,
  gmt_create, gmt_modified
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`;

const BATCH_INSERT_SQL = `INSERT INTO run_logs (
  flow_id, node_id, level, source, message, timestamp, seq,
  gmt_create, gmt_modified
) VALUES `;

function rowToRunLog(row: Row): RunLogRow {
  return {
    id: Number(row.id),
    flow_id: String(row.flow_id),
    node_id: row.node_id != null ? String(row.node_id) : null,
    level: String(row.level),
    source: row.source != null ? String(row.source) : null,
    message: String(row.message),
    timestamp: Number(row.timestamp),
    seq: Number(row.seq),
    gmt_create: Number(row.gmt_create),
    gmt_modified: row.gmt_modified != null ? Number(row.gmt_modified) : null,
  };
}

export class RunLogRepository implements IRunLogRepository {
  constructor(private db: IDatabase) {}

  async insertBatch(entries: RunLogInsert[]): Promise<number> {
    if (entries.length === 0) return 0;
    const now = nowForDb(this.db.dbType);
    try {
      const placeholders = entries.map(() => "(?, ?, ?, ?, ?, ?, ?, ?, ?)").join(", ");
      const params: unknown[] = [];
      for (const e of entries) {
        params.push(
          e.flow_id,
          e.node_id,
          e.level,
          e.source,
          e.message,
          e.timestamp,
          e.seq,
          now,
          now,
        );
      }
      await this.db.exec(`${BATCH_INSERT_SQL} ${placeholders}`, params);
      return entries.length;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] RunLogRepository.insertBatch failed: ${msg}`);
      return 0;
    }
  }

  async findByFlowId(flowId: string): Promise<RunLogRow[]> {
    try {
      const rows = await this.db.query<Row>(
        `SELECT * FROM run_logs WHERE flow_id = ? ORDER BY seq ASC`,
        [flowId],
      );
      return rows.map(rowToRunLog);
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] RunLogRepository.findByFlowId failed: ${msg}`);
      return [];
    }
  }

  async deleteByFlowId(flowId: string): Promise<number> {
    return this.deleteOrdinaryLogs("flow_id = ?", flowId, "deleteByFlowId");
  }

  async deleteOlderThan(olderThan: number): Promise<number> {
    return this.deleteOrdinaryLogs("gmt_create < ?", olderThan, "deleteOlderThan");
  }

  private async deleteOrdinaryLogs(predicate: "flow_id = ?" | "gmt_create < ?", value: string | number, operation: string): Promise<number> {
    try {
      try {
        const result = await this.db.exec(`DELETE FROM run_logs WHERE ${predicate} AND retry_id IS NULL`, [value]);
        return result.affectedRows ?? 0;
      } catch (error) {
        const { code, errno, message } = (error ?? {}) as { code?: string; errno?: number; message?: string };
        const missing = this.db.dbType === "sqlite"
          ? code === "ERR_SQLITE_ERROR" && message === "no such column: retry_id"
          : this.db.dbType === "mysql" && (code === "ER_BAD_FIELD_ERROR" || errno === 1054)
            && /^Unknown column ['"]retry_id['"] in ['"]where clause['"]$/i.test(message ?? "");
        if (!missing) throw error;
        // Test for the old schema in the DELETE itself. A migration between
        // the missing-column error and this statement must not expose audit rows.
        const columns = this.db.dbType === "sqlite"
          ? `SELECT 1 FROM pragma_table_xinfo('run_logs') WHERE name = 'retry_id' COLLATE NOCASE`
          : `SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
             AND TABLE_NAME = 'run_logs' AND COLUMN_NAME = 'retry_id'`;
        const result = await this.db.exec(`DELETE FROM run_logs WHERE ${predicate} AND NOT EXISTS (${columns})`, [value]);
        return result.affectedRows ?? 0;
      }
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] RunLogRepository.${operation} failed: ${msg}`);
      return 0;
    }
  }
}
