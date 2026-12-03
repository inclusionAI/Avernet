/**
 * FlowEventRepository — reads and writes flow_events table via raw SQL.
 * No dependency on ClawFlow; shares the same database schema.
 */
import type { IDatabase } from "../db.js";

// Match ClawWeb's private journal namespaces without a dependency on the ClawWeb runtime.
const journalTypes = ["run_recovery_launch_registered", "run_recovery_retry_granted"];
const journalPrefixes = ["cortex-launch-origin:v1:", "cortex-retry-granted:v1:"];
const visibleEventParams = [...journalTypes, ...journalPrefixes.flatMap(prefix => [prefix.length, prefix])];

function visibleEventPredicate(dbType: IDatabase["dbType"]): string {
  // Fold case but compare the result exactly, even under a MySQL accent-insensitive collation.
  const exact = dbType === "mysql"
    ? (value: string) => `CAST(${value} AS BINARY)`
    : (value: string) => `${value} COLLATE BINARY`;
  const prefixMatch = `${exact("SUBSTR(LOWER(event_id), 1, ?)")} = ${exact("?")}`;
  return `${exact("LOWER(event_type)")} NOT IN (${journalTypes.map(() => exact("?")).join(", ")})
    AND NOT (${journalPrefixes.map(() => prefixMatch).join(" OR ")})`;
}

export type FlowEventRow = {
  id: number;
  event_id: string;
  flow_id: string;
  workflow_id: string;
  node_id: string | null;
  event_type: string;
  attempt: number | null;
  time: number;
  data_json: string | null;
  error_text: string | null;
  gmt_create: number;
};

export type FlowEventInsert = {
  id: string;
  time: number;
  type: string;
  flowId: string;
  workflowId: string;
  nodeId?: string | null;
  actionId?: string | null;
  attempt?: number;
  data?: Record<string, unknown>;
  error?: string | null;
};

export type FindFlowEventsOptions = {
  limit?: number;
  offset?: number;
};

export type FindFlowEventsByWorkflowOptions = {
  limit?: number;
  offset?: number;
};

export class FlowEventRepository {
  constructor(private db: IDatabase) {}

  // ── Read methods ──

  async findByFlowId(flowId: string, options: FindFlowEventsOptions = {}): Promise<FlowEventRow[]> {
    const limit = options.limit ?? 50;
    const offset = options.offset ?? 0;
    try {
      return await this.db.query<FlowEventRow>(
        `SELECT * FROM flow_events WHERE flow_id = ? AND ${visibleEventPredicate(this.db.dbType)} ORDER BY time DESC LIMIT ? OFFSET ?`,
        [flowId, ...visibleEventParams, limit, offset],
      );
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowEventRepository.findByFlowId failed: ${msg}`);
      return [];
    }
  }

  async findByWorkflowAndTimeRange(
    workflowId: string,
    startTime: number,
    endTime: number,
    options: FindFlowEventsByWorkflowOptions = {},
  ): Promise<FlowEventRow[]> {
    const limit = options.limit ?? 50;
    const offset = options.offset ?? 0;
    try {
      return await this.db.query<FlowEventRow>(
        `SELECT * FROM flow_events WHERE workflow_id = ? AND time >= ? AND time <= ?
          AND ${visibleEventPredicate(this.db.dbType)} ORDER BY time DESC LIMIT ? OFFSET ?`,
        [workflowId, startTime, endTime, ...visibleEventParams, limit, offset],
      );
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowEventRepository.findByWorkflowAndTimeRange failed: ${msg}`);
      return [];
    }
  }

  // ── Write methods (best-effort: catch errors, log, return false) ──

  async deleteByFlowId(flowId: string): Promise<number> {
    try {
      const result = await this.db.exec(
        "DELETE FROM flow_events WHERE flow_id = ?",
        [flowId],
      );
      return result.affectedRows;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowEventRepository.deleteByFlowId failed: ${msg}`);
      return 0;
    }
  }

  async insert(event: FlowEventInsert): Promise<boolean> {
    const id = typeof event.id === "string" ? event.id.toLowerCase() : "";
    const type = typeof event.type === "string" ? event.type.toLowerCase() : "";
    if (journalTypes.includes(type) || journalPrefixes.some(prefix => id.startsWith(prefix))) return false;
    try {
      const now = this.db.dialect.now();
      await this.db.exec(
        `INSERT INTO flow_events (event_id, flow_id, workflow_id, node_id, event_type, attempt, time, data_json, error_text, gmt_create, gmt_modified)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        [
          event.id,
          event.flowId,
          event.workflowId,
          event.nodeId ?? null,
          event.type,
          event.attempt ?? null,
          event.time,
          event.data ? JSON.stringify(event.data) : null,
          event.error ?? null,
          now,
          now,
        ],
      );
      return true;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowEventRepository.insert failed: ${msg}`);
      return false;
    }
  }
}