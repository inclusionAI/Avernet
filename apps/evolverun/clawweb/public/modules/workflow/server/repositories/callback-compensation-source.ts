import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { HttpCallbackConfigRow } from './http-callback-config-repository.js';
import type { PreviewInput } from '../services/callback-compensation/types.js';
import { CompensationError } from '../services/callback-compensation/types.js';
import { terminalCallbackEventsSql } from '../services/callback-compensation/terminal.js';
import { hash } from '../services/callback-compensation/protection.js';

type Row = Record<string, any>;
export const runFields = `id, flow_id, parent_flow_id, root_flow_id, workflow_id, workflow_title,
  status, params_json, input_json, result_json, node_count, succeeded_count, failed_count,
  total_duration_ms, total_token_usage, triggered_by, identity_key, current_phase,
  started_at, completed_at, origin_session_key, origin_session_id, origin_bot_id, user_id,
  plugin_version, gmt_create, gmt_modified`;
export const nodeFields = `id, flow_id, workflow_id, node_id, executor_type, status, attempt,
  input_json, output_json, error_text, duration_ms, token_usage_json, node_title, triggered_by,
  branch_id, progress_message, session_key, session_id, system_context_json, embedded_session_key,
  started_at, completed_at, gmt_create, gmt_modified`;
export interface RunSnapshot { run: Row; nodes: Row[]; trial: boolean; snapshotHash: string }

// These columns are BIGINT Unix seconds / retry fences, never SQL TIMESTAMPs.
// mysql2 currently returns safe integers by default; server adapters may return canonical
// decimal strings. Accept only exact safe integers, not Date.parse guesses or coercions.
function unsignedInteger(value: unknown): number | null {
  const numeric = typeof value === 'string' && /^(?:0|[1-9]\d*)$/.test(value) ? Number(value) : value;
  return typeof numeric === 'number' && Number.isSafeInteger(numeric) && numeric >= 0 ? numeric : null;
}

/** No catch-to-empty or default retry fence. Database read errors are fatal. */
export class CallbackCompensationSource {
  constructor(private readonly db: IDatabase) {}
  async configs(workflowId: string): Promise<HttpCallbackConfigRow[]> {
    return this.db.query('SELECT * FROM http_callback_configs WHERE workflow_id = ? ORDER BY config_id', [workflowId]);
  }
  async config(workflowId: string, configId: string): Promise<HttpCallbackConfigRow | null> {
    const rows = await this.db.query<HttpCallbackConfigRow>(
      'SELECT * FROM http_callback_configs WHERE workflow_id = ? AND config_id = ?', [workflowId, configId]);
    return rows.find(r => r.workflow_id === workflowId && r.config_id === configId) ?? null;
  }
  async candidates(workflowId: string, input: PreviewInput): Promise<{ flowIds: string[]; nextCursor?: string }> {
    if (input.flowIds) {
      if (input.limit !== undefined || input.cursor !== undefined) throw new CompensationError('AMBIGUOUS_RANGE', 400);
      const rows = await this.db.query<Row>(`SELECT flow_id FROM flow_runs WHERE workflow_id = ?
        AND flow_id IN (${input.flowIds.map(() => '?').join(',')})`, [workflowId, ...input.flowIds]);
      const present = new Set(rows.map(r => r.flow_id));
      if (input.flowIds.some(id => !present.has(id))) throw new CompensationError('RUN_NOT_FOUND_IN_WORKFLOW', 404);
      return { flowIds: [...input.flowIds] };
    }
    const limit = input.limit === undefined ? 20 : input.limit;
    if (!Number.isSafeInteger(limit) || limit < 1 || limit > 50) throw new CompensationError('INVALID_PAGE_LIMIT', 400);
    const from = Date.parse(input.from!) / 1000, to = Date.parse(input.to!) / 1000;
    let after: [number, string] | undefined;
    if (input.cursor !== undefined) {
      try {
        if (typeof input.cursor !== 'string' || input.cursor.length > 2048 || !/^[A-Za-z0-9_-]+$/.test(input.cursor)) throw new Error();
        const bytes = Buffer.from(input.cursor, 'base64url');
        if (bytes.toString('base64url') !== input.cursor) throw new Error();
        const value: unknown = JSON.parse(bytes.toString('utf8'));
        if (!Array.isArray(value) || value.length !== 2 || typeof value[0] !== 'number'
          || unsignedInteger(value[0]) === null || !Number.isFinite(new Date(value[0] * 1000).getTime())
          || value[0] < from || value[0] > to
          || typeof value[1] !== 'string' || !value[1].trim() || value[1].length > 255) throw new Error();
        after = value as [number, string];
      } catch { throw new CompensationError('INVALID_CURSOR', 400); }
    }
    // Existing indexes only; result and loaded-detail counts are bounded, not the
    // database scan cost. completed_at is BIGINT Unix seconds, NOT a SQL TIMESTAMP.
    const rows = await this.db.query<Row>(`SELECT r.flow_id, r.completed_at FROM flow_runs r WHERE r.workflow_id = ?
      AND r.completed_at >= ? AND r.completed_at <= ?
      AND r.status IN ('succeeded', 'completed', 'failed', 'cancelled', 'canceled', 'aborted')
      AND NOT EXISTS (SELECT 1 FROM http_callback_logs h WHERE h.workflow_id = r.workflow_id
        AND h.flow_id = r.flow_id AND h.notify_event IN (${terminalCallbackEventsSql}))
      ${after ? 'AND (r.completed_at > ? OR (r.completed_at = ? AND r.flow_id > ?))' : ''}
      ORDER BY r.completed_at, r.flow_id LIMIT ?`,
    [workflowId, from, to, ...(after ? [after[0], after[0], after[1]] : []), limit + 1]);
    const page = rows.slice(0, limit);
    let nextCursor: string | undefined;
    if (rows.length > limit) {
      const last = page[page.length - 1];
      const completedAt = unsignedInteger(last.completed_at);
      if (completedAt === null || typeof last.flow_id !== 'string' || !last.flow_id.trim() || last.flow_id.length > 255)
        throw new Error('Invalid database pagination boundary');
      nextCursor = Buffer.from(JSON.stringify([completedAt, last.flow_id])).toString('base64url');
    }
    return { flowIds: page.map(r => r.flow_id), ...(nextCursor ? { nextCursor } : {}) };
  }
  async snapshot(workflowId: string, flowId: string): Promise<RunSnapshot | null> {
    const runs = await this.db.query<Row>(`SELECT ${runFields}, env, retry_epoch, state_json
      FROM flow_runs WHERE workflow_id = ? AND flow_id = ?`, [workflowId, flowId]);
    const run = runs.find(r => r.workflow_id === workflowId && r.flow_id === flowId);
    if (!run) return null;
    // Normalize only a canonical representation, never infer a generation from this fence.
    run.retry_epoch = unsignedInteger(run.retry_epoch) ?? run.retry_epoch;
    const nodes = await this.db.query<Row>(`SELECT ${nodeFields} FROM node_executions
      WHERE flow_id = ? ORDER BY id`, [flowId]);
    const trials = await this.db.query<Row>(`SELECT record_id FROM workflow_repair_release_records
      WHERE record_kind IN ('trial', 'trial_run') AND record_id = ?`, [flowId]);
    const trial = trials.length > 0;
    return { run, nodes, trial, snapshotHash: hash({ run, nodes, trial }) };
  }
  completedAt(snapshot: RunSnapshot): number | null {
    const seconds = unsignedInteger(snapshot.run.completed_at);
    return seconds !== null && Number.isFinite(new Date(seconds * 1000).getTime()) ? seconds : null;
  }
  async hasTerminalCallbackLog(workflowId: string, flowId: string): Promise<boolean> {
    const rows = await this.db.query<{ found: number }>(`SELECT 1 AS found FROM http_callback_logs
      WHERE workflow_id = ? AND flow_id = ? AND notify_event IN (${terminalCallbackEventsSql}) LIMIT 1`, [workflowId, flowId]);
    return rows.length > 0;
  }
}
