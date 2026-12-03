import { reconcileTerminalNodes } from './node-reconcile.js';
import { blockNodeResultSave, hasNoNodeCompletion, resultSaveInteger, RESULT_SAVE_BLOCK_REASON, type ResultSaveBlockInput, type ResultSaveBlockOutcome } from './node-result-save-block.js';
import { failNodeResultSave, type ResultSaveFailedInput } from './node-result-save-failed.js';
import { registerNodeResultSaveDispatch, registerRecoveryNodeResultSaveDispatch, type ResultSaveDispatchInput } from './node-result-save-dispatch.js';
import { isFencedRetryTarget, isPreparedOrBlocked, isResultSaveProtected, matchingResultSaveEpoch, protectedCompletionCas,
  readLegacyResultSaveParent, readLegacyResultSaveTargets, selectLegacyResultSaveTarget,
  stripResultSaveServerProof } from './node-result-save-legacy-fence.js';
import { hasAuditedRetryOwner, legacyFlowScope, withLegacyFlowWrite } from './legacy-retry-write-fence.js';
/**
 * NodeExecutionRepository — reads and writes node_executions table via raw SQL.
 * No dependency on ClawFlow; shares the same database schema.
 */
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { ExecutionRecordNodeExecution } from "../../shared/execution-record.js";

const MAX_ERROR_LENGTH = 4000;

function truncateError(errorText: string | null | undefined): string | null {
  if (!errorText) return null;
  if (errorText.length <= MAX_ERROR_LENGTH) return errorText;
  return errorText.slice(0, MAX_ERROR_LENGTH - 3) + "...";
}

export type NodeExecutionRow = {
  id: number;
  flow_id: string;
  workflow_id: string;
  node_id: string;
  executor_type: string | null;
  node_title: string | null;
  triggered_by: string | null;
  session_key: string | null;
  session_id: string | null;
  embedded_session_key: string | null;
  status: string;
  attempt: number;
  input_json: string | null;
  output_json: string | null;
  error_text: string | null;
  duration_ms: number | null;
  token_usage_json: string | null;
  system_context_json: string | null;
  // Template-resolved prompt text (agent-family nodes). Written by ClawMind.
  resolved_prompt: string | null;
  version: number;
  started_at: number;
  completed_at: number | null;
  progress_message: string | null;
  gmt_create: number;
};

export type NodeExecutionInsert = {
  flowId: string;
  workflowId: string;
  nodeId: string;
  executorType?: string | null;
  status: string;
  attempt: number;
  inputJson?: string | null;
  outputJson?: string | null;
  errorText?: string | null;
  durationMs?: number | null;
  tokenUsageJson?: string | null;
  nodeTitle?: string | null;
  progressMessage?: string | null;
  sessionKey?: string | null;
  sessionId?: string | null;
  embeddedSessionKey?: string | null;
  systemContextJson?: string | null;
  resolvedPrompt?: string | null;
  version?: number;
  startedAt: number;
  completedAt?: number | null;
};

export type NodeExecutionCompletion = {
  status: string;
  outputJson?: string | null;
  errorText?: string | null;
  durationMs?: number | null;
  tokenUsageJson?: string | null;
  embeddedSessionKey?: string | null;
  systemContextJson?: string | null;
  resolvedPrompt?: string | null;
  completedAt: number;
  /** Expected version for optimistic locking. When provided, the UPDATE will
   *  only succeed if the current version matches (WHERE version = ?). */
  expectedVersion?: number;
};

export type FindNodeExecutionsOptions = {
  nodeId?: string;
  status?: string;
  limit?: number;
  offset?: number;
};

export class LegacyNodeWriteConflict extends Error {
  constructor(message = 'Run is managed by audited retry or protected by an unconfirmed result-save failure; legacy node writes are not allowed') { super(message); }
}

async function writeLegacyNode<T>(db: IDatabase, flowId: string, write: (tx: IDatabase, parentFlowId: string | undefined) => Promise<T>): Promise<T> {
  const blocked = Symbol('audited-retry-owner');
  const result = await withLegacyFlowWrite<T | typeof blocked>(db, flowId, blocked, write);
  if (result === blocked) throw new LegacyNodeWriteConflict();
  return result;
}

export class NodeExecutionRepository {
  constructor(private db: IDatabase) {}

  // ── Read methods ──

  async findById(id: number): Promise<NodeExecutionRow | null> {
    try {
      const rows = await this.db.query<NodeExecutionRow>(
        "SELECT * FROM node_executions WHERE id = ?",
        [id],
      );
      return rows[0] ?? null;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.findById failed: ${msg}`);
      return null;
    }
  }

  async findByFlowId(flowId: string, options: FindNodeExecutionsOptions = {}): Promise<NodeExecutionRow[]> {
    const limit = options.limit ?? 20;
    const offset = options.offset ?? 0;

    try {
      if (options.nodeId && options.status) {
        return await this.db.query<NodeExecutionRow>(
          "SELECT * FROM node_executions WHERE flow_id = ? AND node_id = ? AND status = ? ORDER BY started_at DESC LIMIT ? OFFSET ?",
          [flowId, options.nodeId, options.status, limit, offset],
        );
      }
      if (options.nodeId) {
        return await this.db.query<NodeExecutionRow>(
          "SELECT * FROM node_executions WHERE flow_id = ? AND node_id = ? ORDER BY started_at DESC LIMIT ? OFFSET ?",
          [flowId, options.nodeId, limit, offset],
        );
      }
      if (options.status) {
        return await this.db.query<NodeExecutionRow>(
          "SELECT * FROM node_executions WHERE flow_id = ? AND status = ? ORDER BY started_at DESC LIMIT ? OFFSET ?",
          [flowId, options.status, limit, offset],
        );
      }
      return await this.db.query<NodeExecutionRow>(
        "SELECT * FROM node_executions WHERE flow_id = ? ORDER BY started_at DESC LIMIT ? OFFSET ?",
        [flowId, limit, offset],
      );
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.findByFlowId failed: ${msg}`);
      return [];
    }
  }

  /** All persisted attempts in callback order, with stable ties and no limit or fallback. */
  async findExecutionRecordsByFlowIdStrict(
    flowId: string,
    includeNodeOutput = false,
  ): Promise<ExecutionRecordNodeExecution[]> {
    return this.db.query<ExecutionRecordNodeExecution>(
      `SELECT id, flow_id, workflow_id, node_id, executor_type, status, attempt,
              input_json, error_text, duration_ms, token_usage_json, node_title,
              triggered_by, branch_id, progress_message, session_key, session_id,
              system_context_json, embedded_session_key, started_at, completed_at,
              gmt_create, gmt_modified${includeNodeOutput ? ", output_json" : ""}
       FROM node_executions WHERE flow_id = ? ORDER BY started_at DESC, id DESC`,
      [flowId],
    );
  }

  /** Audited retries keep the persisted row order even in the recovery picker. */
  async findLatestByFlowId(flowId: string, ordering: "persisted" | "execution-time" | "recovery-display" = "persisted"): Promise<NodeExecutionRow[]> {
    try {
      if (ordering === "execution-time" || (ordering === "recovery-display" && !await hasAuditedRetryOwner(this.db, flowId, false))) {
        return await this.db.query<NodeExecutionRow>(
          `SELECT ne.* FROM node_executions ne
           WHERE ne.flow_id = ? AND ne.id = (
             SELECT candidate.id FROM node_executions candidate
             WHERE candidate.flow_id = ne.flow_id AND candidate.node_id = ne.node_id
             ORDER BY candidate.started_at DESC, candidate.id DESC LIMIT 1
           ) ORDER BY ne.started_at ASC, ne.id ASC`,
          [flowId],
        );
      }
      return await this.db.query<NodeExecutionRow>(
        `SELECT ne.* FROM node_executions ne
         INNER JOIN (
           SELECT MAX(id) AS max_id
           FROM node_executions
           WHERE flow_id = ?
           GROUP BY node_id
         ) latest ON ne.id = latest.max_id
         ORDER BY ne.started_at ASC`,
        [flowId],
      );
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.findLatestByFlowId failed: ${msg}`);
      return [];
    }
  }

  blockResultSave(input: ResultSaveBlockInput): Promise<ResultSaveBlockOutcome> {
    return blockNodeResultSave(this.db, input);
  }

  registerResultSaveDispatch(input: ResultSaveDispatchInput): Promise<ResultSaveBlockOutcome> {
    return registerNodeResultSaveDispatch(this.db, input);
  }

  registerRecoveryResultSaveDispatch(input: ResultSaveDispatchInput): Promise<ResultSaveBlockOutcome> {
    return registerRecoveryNodeResultSaveDispatch(this.db, input);
  }

  failResultSave(input: ResultSaveFailedInput): Promise<ResultSaveBlockOutcome> {
    return failNodeResultSave(this.db, input);
  }

  // ── Write methods (best-effort: catch errors, log, return false/-1) ──

  async insert(exec: NodeExecutionInsert): Promise<number> {
    try {
      return await writeLegacyNode(this.db, exec.flowId, async (tx, parentFlowId) => {
        const scope = legacyFlowScope(tx, exec.flowId, parentFlowId);
        const targets = await readLegacyResultSaveTargets(tx, `${scope.sql} AND node_id = ? AND attempt = ?`,
          [...scope.params, exec.nodeId, exec.attempt]);
        const parent = parentFlowId === undefined ? undefined : await readLegacyResultSaveParent(tx, parentFlowId);
        if (parent === null) throw new LegacyNodeWriteConflict('Ambiguous parent for node execution');
        if (targets.some(isPreparedOrBlocked) || ((targets.length > 1 || exec.status !== 'running') && targets.some(isResultSaveProtected))
          || (parent && parentFlowId === exec.flowId && await isFencedRetryTarget(tx, exec.flowId, exec.nodeId, parent))) {
          const row = selectLegacyResultSaveTarget(targets, exec.flowId, exec.nodeId, exec.systemContextJson);
          const epoch = row && matchingResultSaveEpoch(row, exec.systemContextJson);
          const id = row && resultSaveInteger(row.id);
          if (row && id !== undefined && Number.isSafeInteger(id) && id > 0 && epoch !== undefined && parent
            && resultSaveInteger(parent.retry_epoch ?? 0) === epoch && parent.workflow_id === row.workflow_id
            && parent.status !== 'cancelled' && parent.status !== 'canceled'
            && row.workflow_id === exec.workflowId && row.status === 'running' && hasNoNodeCompletion(row.completed_at)
            && exec.status === 'running' && hasNoNodeCompletion(exec.completedAt ?? null)) return id;
          throw new LegacyNodeWriteConflict('A fenced result-save dispatch must be registered before a tracker insert');
        }
        const now = tx.dialect.now();
        const result = await tx.exec(
          `INSERT INTO node_executions (flow_id, workflow_id, node_id, executor_type, status, attempt, input_json, output_json, error_text, duration_ms, token_usage_json, node_title, progress_message, session_key, session_id, embedded_session_key, system_context_json, resolved_prompt, version, started_at, completed_at, gmt_create, gmt_modified)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
          [
            exec.flowId,
            exec.workflowId,
            exec.nodeId,
            exec.executorType ?? null,
            exec.status,
            exec.attempt,
            exec.inputJson ?? null,
            exec.outputJson ?? null,
            truncateError(exec.errorText),
            exec.durationMs ?? null,
            exec.tokenUsageJson ?? null,
            exec.nodeTitle ?? null,
            exec.progressMessage ?? null,
            exec.sessionKey ?? null,
            exec.sessionId ?? null,
            exec.embeddedSessionKey ? exec.embeddedSessionKey.substring(0, 512) : null,
            stripResultSaveServerProof(exec.systemContextJson),
            exec.resolvedPrompt ?? null,
            exec.version ?? 1,
            exec.startedAt,
            exec.completedAt ?? null,
            now,
            now,
          ],
        );
        return result.insertId ?? -1;
      });
    } catch (error) {
      if (error instanceof LegacyNodeWriteConflict) throw error;
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.insert failed: ${msg}`);
      return -1;
    }
  }

  async updateCompletion(id: number, completion: NodeExecutionCompletion): Promise<boolean> {
    try {
      // Resolve the parent without taking a child lock (parent-first ordering).
      const [target] = await this.db.query<{ flow_id: string }>('SELECT flow_id FROM node_executions WHERE id = ?', [id]);
      if (!target) return false;
      return await writeLegacyNode(this.db, target.flow_id, async tx => {
        const now = tx.dialect.now();
        const embeddedKey = completion.embeddedSessionKey
          ? completion.embeddedSessionKey.substring(0, 512)
          : undefined;
        const exactFlow = tx.dialect.driver === 'mysql2' ? 'BINARY flow_id = BINARY ?' : 'flow_id COLLATE BINARY = ?';
        const [row] = await readLegacyResultSaveTargets(tx, `id = ? AND ${exactFlow}`, [id, target.flow_id]);
        if (!row) return false;
        const protectedRow = isResultSaveProtected(row);
        if (protectedRow) {
          const targets = await readLegacyResultSaveTargets(tx, `${exactFlow} AND node_id = ? AND attempt = ?`, [row.flow_id, row.node_id, row.attempt]);
          if (selectLegacyResultSaveTarget(targets, row.flow_id, row.node_id, completion.systemContextJson)?.id !== row.id) return false;
        }
        const guarded = protectedRow ? await protectedCompletionCas(tx, row, completion) : undefined;
        const cas = guarded?.cas;
        if (protectedRow && !cas) return false;
        const result = await tx.exec(
          `UPDATE node_executions SET status = ?, output_json = ?, error_text = ?, duration_ms = ?, token_usage_json = ?, embedded_session_key = COALESCE(?, embedded_session_key), system_context_json = COALESCE(?, system_context_json), resolved_prompt = COALESCE(?, resolved_prompt), completed_at = ?, gmt_modified = ?${cas ? ', version = version + 1' : ''} WHERE id = ? AND ${exactFlow}
            AND (status <> 'blocked' OR COALESCE(error_text, '') <> ?)${cas ? ' AND version = ?' : ''}`,
          [
            completion.status,
            completion.outputJson ?? null,
            truncateError(completion.errorText),
            completion.durationMs ?? null,
            completion.tokenUsageJson ?? null,
            embeddedKey ?? null,
            guarded?.contextJson ?? stripResultSaveServerProof(completion.systemContextJson),
            completion.resolvedPrompt ?? null,
            completion.completedAt,
            now,
            id,
            target.flow_id,
            RESULT_SAVE_BLOCK_REASON,
            ...(cas ? [cas[1]] : []),
          ],
        );
        return result.affectedRows > 0;
      });
    } catch (error) {
      if (error instanceof LegacyNodeWriteConflict) throw error;
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.updateCompletion failed: ${msg}`);
      return false;
    }
  }

  async updateCompletionByFlowNode(flowId: string, nodeId: string, attempt: number, completion: NodeExecutionCompletion): Promise<boolean> {
    try {
      return await writeLegacyNode(this.db, flowId, async (tx, parentFlowId) => {
        const scope = legacyFlowScope(tx, flowId, parentFlowId);
        const now = tx.dialect.now();
        // Use COALESCE for embedded_session_key: if the completion payload
        // doesn't include it (undefined/null), preserve the existing value
        // that was set during onNodeStart INSERT — otherwise the UPDATE
        // would overwrite it with NULL.
        const embeddedKey = completion.embeddedSessionKey
          ? completion.embeddedSessionKey.substring(0, 512)
          : undefined; // undefined → use COALESCE in SQL

        // Fence only an already protected attempt. Keep the historical update for unmarked rows.
        const targets = await readLegacyResultSaveTargets(tx, `${scope.sql} AND node_id = ? AND attempt = ?`,
          [...scope.params, nodeId, attempt]);
        let guarded: Awaited<ReturnType<typeof protectedCompletionCas>>;
        if (targets.some(isResultSaveProtected)) {
          const row = selectLegacyResultSaveTarget(targets, flowId, nodeId, completion.systemContextJson);
          if (!row) return false;
          guarded = await protectedCompletionCas(tx, row, completion);
          if (!guarded) return false;
        }
        const cas = guarded?.cas;

        // Build WHERE clause dynamically — add version check when expectedVersion is provided
        const whereClause = completion.expectedVersion !== undefined
          ? `WHERE ${scope.sql} AND node_id = ? AND attempt = ? AND status = 'running' AND version = ?`
          : `WHERE ${scope.sql} AND node_id = ? AND attempt = ? AND status = 'running'`;

        const params: any[] = [
          completion.status,
          completion.outputJson ?? null,
          truncateError(completion.errorText),
          completion.durationMs ?? null,
          completion.tokenUsageJson ?? null,
          embeddedKey ?? null,
          guarded?.contextJson ?? stripResultSaveServerProof(completion.systemContextJson),
          completion.resolvedPrompt ?? null,
          completion.completedAt,
          now,
          ...scope.params,
          nodeId,
          attempt,
        ];

        // Append version parameter when optimistic locking is active
        if (completion.expectedVersion !== undefined) {
          params.push(completion.expectedVersion);
        }

        if (cas) params.push(...cas);
        const result = await tx.exec(
          `UPDATE node_executions SET status = ?, output_json = ?, error_text = ?, duration_ms = ?, token_usage_json = ?, embedded_session_key = COALESCE(?, embedded_session_key), system_context_json = COALESCE(?, system_context_json), resolved_prompt = COALESCE(?, resolved_prompt), completed_at = ?, version = version + 1, gmt_modified = ? ${whereClause}${cas ? ' AND id = ? AND version = ?' : ''}`,
          params,
        );
        return result.affectedRows > 0;
      });
    } catch (error) {
      if (error instanceof LegacyNodeWriteConflict) throw error;
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.updateCompletionByFlowNode failed: ${msg}`);
      return false;
    }
  }

  /** Reset all failed node executions for a flow back to pending (for retry-failed). */
  async resetFailedByFlowId(flowId: string, db: IDatabase = this.db): Promise<number> {
    return withLegacyFlowWrite(db, flowId, 0, async (tx, parentFlowId) => {
      const scope = legacyFlowScope(tx, flowId, parentFlowId);
      const now = tx.dialect.now();
      const result = await tx.exec(
        `UPDATE node_executions SET status = 'pending', error_text = NULL, duration_ms = NULL, completed_at = NULL, gmt_modified = ? WHERE ${scope.sql} AND status = 'failed'`,
        [now, ...scope.params],
      );
      return result.affectedRows;
    });
  }

  async deleteByFlowId(flowId: string): Promise<number> {
    try {
      return await withLegacyFlowWrite(this.db, flowId, 0, async (tx, parentFlowId) => {
        const scope = legacyFlowScope(tx, flowId, parentFlowId);
        const result = await tx.exec(
          `DELETE FROM node_executions WHERE ${scope.sql}`,
          scope.params,
        );
        return result.affectedRows;
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.deleteByFlowId failed: ${msg}`);
      return 0;
    }
  }

  async updateProgressMessage(flowId: string, nodeId: string, attempt: number, message: string): Promise<boolean> {
    try {
      return await writeLegacyNode(this.db, flowId, async (tx, parentFlowId) => {
        const scope = legacyFlowScope(tx, flowId, parentFlowId);
        const where = `${scope.sql} AND node_id = ? AND attempt = ?`;
        const params = [...scope.params, nodeId, attempt];
        const [matched] = await tx.query<{ count: string | number }>(`SELECT COUNT(*) AS count FROM node_executions WHERE ${where}`, params);
        // Progress has no token; do not broadcast a stale write over protected history.
        if (Number(matched?.count) > 1 && (await readLegacyResultSaveTargets(tx, where, params)).some(isResultSaveProtected)) return false;
        const now = tx.dialect.now();
        const result = await tx.exec(
          `UPDATE node_executions SET progress_message = ?, gmt_modified = ? WHERE ${where}`,
          [message, now, ...params],
        );
        return result.affectedRows > 0;
      });
    } catch (error) {
      if (error instanceof LegacyNodeWriteConflict) throw error;
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] NodeExecutionRepository.updateProgressMessage failed: ${msg}`);
      return false;
    }
  }

  /** Reconcile stale "running" node_executions when a flow reaches a terminal state.
   *  Any node still in "running" status after the flow has completed is marked
   *  as "skipped" (if flow succeeded or was cancelled/aborted) or "failed" (if flow failed).
   *  When customErrorText is provided (e.g. for user-initiated abort), it
   *  overrides the default error message so the abort reason is recorded in
   *  the node_executions table. */
  async reconcileStaleRunning(flowId: string, flowStatus: string, customErrorText?: string, retryEpoch?: number): Promise<number> {
    return reconcileTerminalNodes(this.db, flowId, flowStatus, customErrorText, retryEpoch);
  }
}
