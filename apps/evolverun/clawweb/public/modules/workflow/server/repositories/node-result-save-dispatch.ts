import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasNoNodeCompletion, readDispatchContext, readDispatchEpoch, resultSaveVersion, withResultSaveTarget,
  type ResultSaveBlockInput, type ResultSaveBlockOutcome } from './node-result-save-block.js';

export type ResultSaveDispatchInput = ResultSaveBlockInput & Readonly<{
  workflowId: string;
  executorType: string;
  nodeTitle?: string | null;
  progressMessage?: string | null;
  inputJson?: string | null;
  sessionKey?: string | null;
  sessionId?: string | null;
  embeddedSessionKey?: string | null;
  systemContext?: Record<string, unknown>;
  resolvedPrompt?: string | null;
}>;

/** Reserve a durable running projection before the engine calls the executor. */
export function registerNodeResultSaveDispatch(db: IDatabase, input: ResultSaveDispatchInput): Promise<ResultSaveBlockOutcome> {
  return withResultSaveTarget(db, input, async (tx, { parent, row, hasCurrentHigherAttempt }) => {
    if (parent.workflow_id !== input.workflowId || await hasCurrentHigherAttempt()) return 'conflict';
    const context = row && readDispatchContext(row.system_context_json);
    const epoch = readDispatchEpoch(context);
    const sameToken = context?.resultSaveDispatchToken === input.dispatchToken;
    const cas = row && resultSaveVersion(row);
    if (row) {
      if (!cas || epoch === undefined || epoch > input.retryEpoch) return 'conflict';
      if (epoch === input.retryEpoch) {
        if (!sameToken || row.executor_type !== input.executorType || row.status !== 'running' || !hasNoNodeCompletion(row.completed_at)) return 'conflict';
        if (context?.resultSaveDispatchPrepared === true) return 'already_applied';
        // Exact legacy proof may be acknowledged, but future callbacks must see the dedicated prepare fence.
        const update = await tx.exec('UPDATE node_executions SET system_context_json = ?, version = version + 1, gmt_modified = ? WHERE id = ? AND version = ?',
          [JSON.stringify({ ...context, resultSaveDispatchPrepared: true }), tx.dialect.now(), ...cas]);
        if (update.affectedRows === 1) return 'applied';
        if (update.affectedRows === 0) return 'conflict';
        throw new Error('Invalid result-save dispatch confirmation affectedRows');
      }
      // Reuse the exact tuple only with proof of an older epoch and a fresh token.
      if (sameToken) return 'conflict';
    }

    const now = tx.dialect.now();
    const startedAt = Math.floor(Date.now() / 1000);
    const metadata = [input.executorType, input.nodeTitle ?? null, input.progressMessage ?? null, input.inputJson ?? null,
      input.sessionKey ?? null, input.sessionId ?? null, input.embeddedSessionKey?.substring(0, 512) || null,
      JSON.stringify({ ...input.systemContext, resultSaveDispatchToken: input.dispatchToken, resultSaveRetryEpoch: input.retryEpoch, resultSaveDispatchPrepared: true }),
      input.resolvedPrompt ?? null];
    if (!cas) {
      const inserted = await tx.exec(`INSERT INTO node_executions (flow_id, node_id, attempt, workflow_id, executor_type,
        node_title, progress_message, input_json, session_key, session_id, embedded_session_key, system_context_json,
        resolved_prompt, status, version, started_at, gmt_create, gmt_modified)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', 1, ?, ?, ?)`,
      [input.flowId, input.nodeId, input.attempt, input.workflowId, ...metadata, startedAt, now, now]);
      if (inserted.affectedRows !== 1) throw new Error('Result-save dispatch was not inserted');
      return 'applied';
    }
    const updated = await tx.exec(`UPDATE node_executions SET executor_type = ?, node_title = ?, progress_message = ?, input_json = ?,
      session_key = ?, session_id = ?, embedded_session_key = ?, system_context_json = ?, resolved_prompt = ?,
      status = 'running', output_json = NULL, error_text = NULL, duration_ms = NULL, token_usage_json = NULL, completed_at = NULL,
      started_at = ?, gmt_modified = ?, version = version + 1 WHERE id = ? AND version = ?`,
    [...metadata, startedAt, now, ...cas]);
    if (updated.affectedRows === 1) return 'applied';
    if (updated.affectedRows === 0) return 'conflict';
    throw new Error('Invalid result-save dispatch affectedRows');
  }, true);
}
