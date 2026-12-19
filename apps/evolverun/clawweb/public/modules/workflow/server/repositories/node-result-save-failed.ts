import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { syncReadyForFlow } from './approval-ready-write.js';
import { hasAuditedRetryOwner } from './legacy-retry-write-fence.js';
import { exactRecoveryColumn } from './run-recovery-retry-admission.js';
import { hasNoNodeCompletion, isMissingFenceColumn, readDispatchContext, readDispatchEpoch, readResultSaveTarget,
  RESULT_SAVE_BLOCK_REASON, resultSaveInteger, resultSaveVersion, type ResultSaveBlockInput, type ResultSaveBlockOutcome,
  type ResultSaveParentRow } from './node-result-save-block.js';
import { readResultSaveFailure, resultSaveFailureId, RESULT_SAVE_FAILURE_CODE, RESULT_SAVE_FAILURE_REASON } from './result-save-failure-marker.js';

type Target = Pick<ResultSaveBlockInput, 'nodeId' | 'attempt' | 'dispatchToken'>;
export type ResultSaveFailedInput = ResultSaveBlockInput & Readonly<{ targets?: readonly Target[]; stateJson?: string }>;
type Parent = ResultSaveParentRow & { result_json: string | null; state_json?: string | null; params_json?: string | null };
class FailureCasConflict extends Error {}

// Match the direct SQL adapter's canonical receipt. Tokens are correlation
// identifiers, not credentials; keep them out of log messages.
function matchesFailure(marker: Record<string, unknown> | undefined, epoch: number, failureId: string, targets: readonly Target[]): boolean {
  return marker?.failureId === failureId && marker.error === RESULT_SAVE_FAILURE_REASON && marker.retryEpoch === epoch && Array.isArray(marker.attempts)
    && marker.attempts.length === targets.length && targets.every((target, i) => {
      const actual = (marker.attempts as unknown[])[i] as Record<string, unknown> | undefined;
      return actual?.nodeId === target.nodeId && actual.attempt === target.attempt && actual.dispatchToken === target.dispatchToken;
    });
}

function validateState(input: ResultSaveFailedInput, workflowId: string, targets: readonly Target[]): boolean {
  if (input.stateJson === undefined) return true;
  const state = readDispatchContext(input.stateJson);
  if (!state || state.workflowId !== workflowId || (state.flowId !== undefined && state.flowId !== input.flowId)) return false;
  const epochs = ['retryEpoch', 'recoveryEpoch'].filter(k => Object.hasOwn(state, k)).map(k => state[k]);
  if ((!epochs.length && input.retryEpoch !== 0) || epochs.some(e => e !== input.retryEpoch)) return false;
  if (!Array.isArray(state.activeNodes) || state.activeNodes.length !== 0) return false;
  const nodes = state.nodeStates as Record<string, unknown> | undefined;
  if (!nodes || typeof nodes !== 'object' || Array.isArray(nodes)) return false;
  return targets.every(target => {
    const node = nodes[target.nodeId] as Record<string, unknown> | undefined;
    return Object.hasOwn(nodes, target.nodeId) && !!node && node.status === 'failed' && node.attempts === target.attempt
      && node.waitKind === 'recovery-result-save' && node.error === RESULT_SAVE_FAILURE_REASON;
  });
}

const fanoutAuthorityKeys = ['subworkflowFanouts', 'fanoutOrigin', '_fanoutIdentity', '_fanoutRevision', '_fanoutStarted'];
function hasFanoutAuthority(value: unknown): boolean {
  const state = typeof value === 'string' ? readDispatchContext(value) : value;
  return !!state && typeof state === 'object' && fanoutAuthorityKeys.some(k => Object.hasOwn(state, k));
}

/** Native state is optional; this endpoint cannot serve as a fanout state CAS. */
function mayMirrorState(parent: Parent, incoming: string | undefined): boolean {
  if (incoming === undefined) return false;
  const embedded = readDispatchContext(parent.params_json)?._clawmind_state;
  return ![parent.state_json, embedded, incoming].some(hasFanoutAuthority);
}

export async function failNodeResultSave(db: IDatabase, input: ResultSaveFailedInput): Promise<ResultSaveBlockOutcome> {
  if (db.dbType === 'noop') return 'unsupported';
  const targets = [...(input.targets ?? [input])].sort((a, b) => a.nodeId < b.nodeId ? -1 : a.nodeId > b.nodeId ? 1 : 0);
  if (!targets.length || targets.length > 1000 || new Set(targets.map(t => t.nodeId)).size !== targets.length
    || !targets.some(t => t.nodeId === input.nodeId && t.attempt === input.attempt && t.dispatchToken === input.dispatchToken)) return 'conflict';
  const failureId = resultSaveFailureId(input.flowId, input.retryEpoch, targets);
  try {
    return await db.transaction<ResultSaveBlockOutcome>(async tx => {
      const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
      const exact = (column: string) => exactRecoveryColumn(tx, column);
      const [parent, duplicate] = await tx.query<Parent>(`SELECT workflow_id, status, retry_epoch, completed_at, result_json${input.stateJson === undefined ? '' : ', state_json, params_json'}
        FROM flow_runs WHERE flow_id = ? AND ${exact('flow_id')} LIMIT 2${lock}`, [input.flowId, input.flowId]);
      if (!parent) return 'not_found';
      if (duplicate || resultSaveInteger(parent.retry_epoch ?? 0) !== input.retryEpoch || await hasAuditedRetryOwner(tx, input.flowId)) return 'conflict';
      if (!validateState(input, parent.workflow_id, targets)) return 'conflict';
      const prior = readResultSaveFailure(parent.result_json);
      const terminalAt = typeof parent.completed_at === 'string' ? Number(parent.completed_at) : parent.completed_at;
      const replay = parent.status === 'failed' && typeof terminalAt === 'number' && Number.isSafeInteger(terminalAt) && terminalAt > 0
        && matchesFailure(prior, input.retryEpoch, failureId, targets);
      if (!replay && (prior || !['running', 'waiting', 'blocked'].includes(parent.status) || parent.completed_at !== null)) return 'conflict';
      const mirror = mayMirrorState(parent, input.stateJson);
      if (replay && mirror && parent.state_json !== input.stateJson) return 'conflict';

      const pending: { target: Target; cas: [number, number]; contextJson: string; status: string }[] = [];
      for (const target of targets) {
        const { row, duplicate: duplicateNode, hasCurrentHigherAttempt } = await readResultSaveTarget(tx, { ...input, ...target });
        if (!row) return replay ? 'conflict' : 'not_found';
        const context = readDispatchContext(row.system_context_json);
        if (duplicateNode || row.workflow_id !== parent.workflow_id || !context || context.resultSaveDispatchToken !== target.dispatchToken
          || readDispatchEpoch(context) !== input.retryEpoch || await hasCurrentHigherAttempt()) return 'conflict';
        if (replay) {
          if (row.status !== 'failed' || row.error_text !== RESULT_SAVE_FAILURE_REASON || Number(row.completed_at) !== terminalAt) return 'conflict';
          continue;
        }
        const cas = resultSaveVersion(row);
        if (!cas || !hasNoNodeCompletion(row.completed_at) || (row.status !== 'running'
          && !(row.status === 'blocked' && (row.error_text === RESULT_SAVE_BLOCK_REASON || row.error_text === RESULT_SAVE_FAILURE_REASON)))) return 'conflict';
        pending.push({ target, cas, contextJson: row.system_context_json!, status: row.status });
      }
      if (replay) return 'already_applied';
      const completedAt = Math.floor(Date.now() / 1000);
      const now = tx.dialect.now();
      for (const node of pending) {
        const result = await tx.exec(`UPDATE node_executions SET status = 'failed', error_text = ?, completed_at = ?,
          version = version + 1, gmt_modified = ? WHERE id = ? AND version = ? AND ${exact('flow_id')} AND ${exact('node_id')}
          AND attempt = ? AND ${exact('workflow_id')} AND ${exact('status')} AND ${exact('system_context_json')} AND (completed_at IS NULL OR completed_at = 0)`,
        [RESULT_SAVE_FAILURE_REASON, completedAt, now, ...node.cas, input.flowId, node.target.nodeId, node.target.attempt,
          parent.workflow_id, node.status, node.contextJson]);
        if (result.affectedRows === 0) throw new FailureCasConflict();
        if (result.affectedRows !== 1) throw new Error('Invalid result-save failed node affectedRows');
      }
      const marker = JSON.stringify({ reason: RESULT_SAVE_FAILURE_CODE, resultSaveUnconfirmed: true, error: RESULT_SAVE_FAILURE_REASON, retryEpoch: input.retryEpoch, failureId,
        attempts: targets.map(({ nodeId, attempt, dispatchToken }) => ({ nodeId, attempt, dispatchToken })) });
      const sets = ["status = 'failed'", 'result_json = ?', 'completed_at = ?', 'failed_count = failed_count + ?', 'gmt_modified = ?'];
      const values: unknown[] = [marker, completedAt, pending.length, now];
      if (mirror && input.stateJson !== undefined) {
        sets.push('state_json = ?'); values.push(input.stateJson);
        if (parent.params_json !== null) {
          const params = readDispatchContext(parent.params_json);
          if (!params) throw new FailureCasConflict();
          if (Object.hasOwn(params, '_clawmind_state')) {
            params._clawmind_state = typeof params._clawmind_state === 'string' ? input.stateJson : JSON.parse(input.stateJson);
            sets.push('params_json = ?'); values.push(JSON.stringify(params));
          }
        }
      }
      const result = await tx.exec(`UPDATE flow_runs SET ${sets.join(', ')} WHERE flow_id = ? AND ${exact('flow_id')}
        AND ${exact('workflow_id')} AND ${exact('status')} AND COALESCE(retry_epoch, 0) = ? AND completed_at IS NULL`,
      [...values, input.flowId, input.flowId, parent.workflow_id, parent.status, input.retryEpoch]);
      if (result.affectedRows === 0) throw new FailureCasConflict();
      if (result.affectedRows !== 1) throw new Error('Invalid result-save failed parent affectedRows');
      await syncReadyForFlow(tx, input.flowId);
      return 'applied';
    });
  } catch (error) {
    if (error instanceof FailureCasConflict) return 'conflict';
    if (isMissingFenceColumn(db, error)) return 'unsupported';
    throw error;
  }
}
