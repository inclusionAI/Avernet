import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasNoNodeCompletion, readDispatchContext, readDispatchEpoch, resultSaveVersion, withResultSaveTarget,
  type ResultSaveBlockInput, type ResultSaveBlockOutcome } from './node-result-save-block.js';
import { isMissingLegacyTable } from './legacy-retry-write-fence.js';
import { hasFencedRetryGeneration } from './run-recovery-retry-admission.js';
import { FENCED_DISPATCH_ADMISSION, isFreshReservationId, readFencedDispatchAdmission } from './recovery-result-save-reservation.js';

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

/** Only the known same-tuple uniqueness conflict is a capability refusal. */
function isLegacyTupleUniqueConflict(db: IDatabase, error: unknown): boolean {
  const { code, message } = (error ?? {}) as { code?: string; message?: string };
  return db.dbType === 'sqlite'
    ? code === 'SQLITE_CONSTRAINT_UNIQUE'
      && message === 'UNIQUE constraint failed: node_executions.flow_id, node_executions.node_id, node_executions.attempt'
    : db.dialect.driver === 'mysql2' && code === 'ER_DUP_ENTRY'
      && /for key '(?:node_executions\.)?uk_node_exec_flow_node_attempt'$/.test(message ?? '');
}

/** Reserve a durable running projection before the engine calls the executor. */
export function registerNodeResultSaveDispatch(db: IDatabase, input: ResultSaveDispatchInput): Promise<ResultSaveBlockOutcome> {
  return registerDispatch(db, input, false);
}

/** Fenced protocol: never confirm or reset a projection from the ordinary writer. */
export function registerRecoveryNodeResultSaveDispatch(db: IDatabase, input: ResultSaveDispatchInput): Promise<ResultSaveBlockOutcome> {
  return registerDispatch(db, input, true);
}

function registerDispatch(db: IDatabase, input: ResultSaveDispatchInput, fenced: boolean): Promise<ResultSaveBlockOutcome> {
  return withResultSaveTarget(db, input, async (tx, { parent, row, olderTokens, hasCurrentHigherAttempt }) => {
    if (parent.workflow_id !== input.workflowId || await hasCurrentHigherAttempt()) return 'conflict';
    if (!fenced && input.retryEpoch > 0) {
      // A journaled epoch belongs exclusively to the versioned writer, even if the
      // admission is missing its watermark. Never confirm or reserve via legacy.
      try { if (await hasFencedRetryGeneration(tx, input.flowId, input.retryEpoch)) return 'conflict'; }
      catch (error) { if (!isMissingLegacyTable(tx, error, 'flow_events')) throw error; }
    }
    const admission = fenced ? await readFencedDispatchAdmission(tx, input.flowId, parent.workflow_id, input.retryEpoch) : undefined;
    if (fenced && (!admission || !olderTokens)) return 'conflict';
    const context = row && readDispatchContext(row.system_context_json);
    const epoch = readDispatchEpoch(context);
    const sameToken = context?.resultSaveDispatchToken === input.dispatchToken;
    const cas = row && resultSaveVersion(row);
    if (row) {
      if (!cas || epoch === undefined || epoch > input.retryEpoch) return 'conflict';
      if (epoch === input.retryEpoch) {
        if (!sameToken || row.executor_type !== input.executorType || row.status !== 'running' || !hasNoNodeCompletion(row.completed_at)) return 'conflict';
        if (admission) {
          const proof = context?.[FENCED_DISPATCH_ADMISSION] as { eventId?: unknown; dispatchToken?: unknown } | undefined;
          return context?.resultSaveDispatchPrepared === true && proof?.eventId === admission.eventId
            && proof.dispatchToken === input.dispatchToken && isFreshReservationId(cas[0], admission) ? 'already_applied' : 'conflict';
        }
        if (context?.resultSaveDispatchPrepared === true) return 'already_applied';
        // Exact legacy proof may be acknowledged, but future callbacks must see the dedicated prepare fence.
        const update = await tx.exec('UPDATE node_executions SET system_context_json = ?, version = version + 1, gmt_modified = ? WHERE id = ? AND version = ?',
          [JSON.stringify({ ...context, resultSaveDispatchPrepared: true }), tx.dialect.now(), ...cas]);
        if (update.affectedRows === 1) return 'applied';
        if (update.affectedRows === 0) return 'conflict';
        throw new Error('Invalid result-save dispatch confirmation affectedRows');
      }
      if (sameToken || olderTokens?.has(input.dispatchToken)) return 'conflict';
    }

    const now = tx.dialect.now();
    const startedAt = Math.floor(Date.now() / 1000);
    const startContext = { ...input.systemContext };
    // Both writers own these fields; request metadata cannot confer reservation or completion proof.
    delete startContext[FENCED_DISPATCH_ADMISSION];
    delete startContext.resultSaveExecutorCompletion;
    if (admission) startContext[FENCED_DISPATCH_ADMISSION] = { eventId: admission.eventId, dispatchToken: input.dispatchToken };
    const metadata = [input.executorType, input.nodeTitle ?? null, input.progressMessage ?? null, input.inputJson ?? null,
      input.sessionKey ?? null, input.sessionId ?? null, input.embeddedSessionKey?.substring(0, 512) || null,
      JSON.stringify({ ...startContext, resultSaveDispatchToken: input.dispatchToken, resultSaveRetryEpoch: input.retryEpoch, resultSaveDispatchPrepared: true }),
      input.resolvedPrompt ?? null];
    if (!cas || fenced) {
      // Never let an SQLite constraint's conflict policy replace the old row.
      const insert = fenced && tx.dbType === 'sqlite' ? 'INSERT OR ABORT' : 'INSERT';
      try {
        const inserted = await tx.exec(`${insert} INTO node_executions (flow_id, node_id, attempt, workflow_id, executor_type,
          node_title, progress_message, input_json, session_key, session_id, embedded_session_key, system_context_json,
          resolved_prompt, status, version, started_at, gmt_create, gmt_modified)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', 1, ?, ?, ?)`,
        [input.flowId, input.nodeId, input.attempt, input.workflowId, ...metadata, startedAt, now, now]);
        if (inserted.affectedRows !== 1) throw new Error('Result-save dispatch was not inserted');
        if (admission && !isFreshReservationId(inserted.insertId, admission)) throw new Error('Result-save reservation has no fresh physical ID');
        return 'applied';
      } catch (error) {
        if (fenced && isLegacyTupleUniqueConflict(tx, error)) return 'unsupported';
        throw error;
      }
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
