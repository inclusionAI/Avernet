import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { NodeExecutionCompletion } from './node-execution-repository.js';
import { hasNoNodeCompletion, isMissingFenceColumn, readDispatchContext, readDispatchEpoch, readResultSaveParents, resultSaveInteger,
  resultSaveVersion, RESULT_SAVE_BLOCK_REASON, selectKnownResultSaveGeneration, type ResultSaveNodeRow, type ResultSaveParentRow } from './node-result-save-block.js';
import { isMissingLegacyTable } from './legacy-retry-write-fence.js';
import { FENCED_DISPATCH_ADMISSION, isFreshReservationId, readFencedDispatchAdmission } from './recovery-result-save-reservation.js';
import { exactRecoveryColumn, RECOVERY_RETRY_EVENT, recoveryRetryEventId } from './run-recovery-retry-admission.js';

type LegacyTarget = Omit<ResultSaveNodeRow, 'version'> & { flow_id: string; node_id: string; attempt: number };
const terminalStatuses = new Set(['succeeded', 'failed', 'rejected', 'skipped', 'cancelled', 'canceled']);
const executorCompletionKey = 'resultSaveExecutorCompletion';

/** These keys are server-owned; do not round-trip unrelated legacy metadata. */
export function stripResultSaveServerProof(json: string | null | undefined): string | null {
  const context = readDispatchContext(json);
  if (!context || (!Object.hasOwn(context, executorCompletionKey) && !Object.hasOwn(context, FENCED_DISPATCH_ADMISSION))) return json ?? null;
  delete context[executorCompletionKey];
  delete context[FENCED_DISPATCH_ADMISSION];
  return JSON.stringify(context);
}

/** Use the legacy mutation's collation here: a broader alias must not bypass the fence. */
export function readLegacyResultSaveTargets(tx: IDatabase, where: string, params: unknown[]): Promise<LegacyTarget[]> {
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  return tx.query<LegacyTarget>(`SELECT id, flow_id, node_id, attempt, workflow_id, status, completed_at, error_text,
    system_context_json FROM node_executions WHERE ${where} ORDER BY id${lock}`, params);
}

/** Parent was already locked by withLegacyFlowWrite, including collation aliases. */
export async function readLegacyResultSaveParent(tx: IDatabase, flowId: string): Promise<ResultSaveParentRow | null | undefined> {
  try {
    const [parent, duplicate] = await readResultSaveParents(tx, flowId);
    return duplicate ? null : parent;
  } catch (error) {
    if (!isMissingFenceColumn(tx, error)) throw error;
  }
}

/** Identify the recovery-selected node under its parent lock. Legacy inserts
 * cannot reserve this node or masquerade as a fresh execution. */
export async function isFencedRetryTarget(tx: IDatabase, flowId: string, nodeId: string, parent: ResultSaveParentRow): Promise<boolean> {
  const epoch = resultSaveInteger(parent.retry_epoch ?? 0);
  if (!Number.isSafeInteger(epoch) || epoch <= 0) return false;
  const exact = (column: string) => exactRecoveryColumn(tx, column);
  try {
    return (await tx.query(`SELECT 1 FROM flow_events WHERE flow_id = ? AND ${exact('flow_id')}
      AND ${exact('workflow_id')} AND ${exact('node_id')} AND ${exact('event_type')} AND event_id LIKE ? LIMIT 1`,
    [flowId, flowId, parent.workflow_id, nodeId, RECOVERY_RETRY_EVENT, `${recoveryRetryEventId(epoch, '')}%`])).length > 0;
  } catch (error) {
    if (isMissingLegacyTable(tx, error, 'flow_events')) return false;
    throw error;
  }
}

/** The mutation's wider SQL collation must not turn aliases into a proof. */
export function selectLegacyResultSaveTarget(rows: readonly LegacyTarget[], flowId: string, nodeId: string,
  incomingJson: string | null | undefined,
): LegacyTarget | undefined {
  const first = rows[0];
  if (!first || rows.some(row => row.flow_id !== flowId || row.node_id !== nodeId)) return;
  if (rows.length === 1) return first;
  const epoch = readDispatchEpoch(readDispatchContext(incomingJson));
  if (epoch === undefined) return;
  const current = selectKnownResultSaveGeneration(rows, first.workflow_id, epoch)?.current;
  if (current && isPreparedOrBlocked(current) && matchingResultSaveEpoch(current, incomingJson) === epoch) return current;
}

export function isResultSaveProtected(row: LegacyTarget): boolean {
  if (row.status === 'blocked' && row.error_text === RESULT_SAVE_BLOCK_REASON) return true;
  const context = readDispatchContext(row.system_context_json);
  return !!context && (context.resultSaveDispatchPrepared === true || Object.hasOwn(context, 'resultSaveDispatchToken') || Object.hasOwn(context, 'resultSaveRetryEpoch'));
}

export function matchingResultSaveEpoch(row: LegacyTarget, incomingJson: string | null | undefined): number | undefined {
  const current = readDispatchContext(row.system_context_json);
  const incoming = readDispatchContext(incomingJson);
  if (typeof current?.resultSaveDispatchToken !== 'string' || !current.resultSaveDispatchToken
    || current.resultSaveDispatchToken !== incoming?.resultSaveDispatchToken) return;
  const baseline = Object.hasOwn(current, 'resultSaveRetryEpoch') ? undefined : 0;
  const epoch = readDispatchEpoch(current, baseline);
  if (epoch !== undefined && readDispatchEpoch(incoming, baseline) === epoch) return epoch;
}

export function isPreparedOrBlocked(row: LegacyTarget): boolean {
  return row.status === 'blocked' && row.error_text === RESULT_SAVE_BLOCK_REASON
    || readDispatchContext(row.system_context_json)?.resultSaveDispatchPrepared === true;
}

export async function protectedCompletionCas(tx: IDatabase, row: LegacyTarget, completion: NodeExecutionCompletion): Promise<{
  cas: [number, number]; contextJson: string | null;
} | undefined> {
  const current = readDispatchContext(row.system_context_json);
  const incoming = readDispatchContext(completion.systemContextJson);
  const prepared = isPreparedOrBlocked(row);
  if (!current || (row.status !== 'running' && (prepared || row.status !== 'waiting')) || !hasNoNodeCompletion(row.completed_at) || !terminalStatuses.has(completion.status)
    || !Number.isSafeInteger(completion.completedAt) || completion.completedAt <= 0) return;
  if (completion.systemContextJson != null && !incoming) return;
  const baseline = Object.hasOwn(current, 'resultSaveRetryEpoch') ? undefined : 0;
  const epoch = prepared ? matchingResultSaveEpoch(row, completion.systemContextJson) : readDispatchEpoch(current, baseline);
  if (epoch === undefined || (!prepared && incoming && (
    (Object.hasOwn(incoming, 'resultSaveDispatchToken') && incoming.resultSaveDispatchToken !== current.resultSaveDispatchToken)
    || (Object.hasOwn(incoming, 'resultSaveRetryEpoch') && readDispatchEpoch(incoming) !== epoch)))) return;
  // The legacy writer already locked the parent. Re-read its exact generation;
  // a legitimate terminal callback may trail parent settlement, but not a cancel or retry.
  const [parent, duplicate] = await readResultSaveParents(tx, row.flow_id);
  if (!parent || duplicate || parent.workflow_id !== row.workflow_id || resultSaveInteger(parent.retry_epoch ?? 0) !== epoch
    || parent.status === 'cancelled' || parent.status === 'canceled') return;
  // Older by-ID completions did not depend on a version column. Read it only
  // for protected writes; the exact target is already locked by the caller.
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  const [versionRow] = await tx.query<Pick<ResultSaveNodeRow, 'version'>>(`SELECT version FROM node_executions WHERE id = ?${lock}`, [row.id]);
  const cas = versionRow && resultSaveVersion({ id: row.id, version: versionRow.version });
  if (!cas || (completion.expectedVersion !== undefined && completion.expectedVersion !== cas[1])) return;
  // A callback may contain only its own metadata. It must not erase or forge the stored dispatch proof.
  const merged = { ...current, ...incoming };
  delete merged[executorCompletionKey];
  for (const key of ['resultSaveDispatchToken', 'resultSaveRetryEpoch', 'resultSaveDispatchPrepared', FENCED_DISPATCH_ADMISSION]) {
    if (Object.hasOwn(current, key)) merged[key] = current[key];
    else delete merged[key];
  }
  const dispatchToken = current.resultSaveDispatchToken;
  const reservation = current[FENCED_DISPATCH_ADMISSION] as { eventId?: unknown; dispatchToken?: unknown } | undefined;
  // A terminal projection is not proof of an executor callback: reconciliation
  // and result-save failure may also terminate it. Mint proof only on the normal
  // exact-token CAS for a server-reserved fenced dispatch.
  if ((completion.status === 'succeeded' || completion.status === 'failed') && current.resultSaveDispatchPrepared === true
    && readDispatchEpoch(current) === epoch && typeof dispatchToken === 'string' && dispatchToken.trim()
    && reservation?.dispatchToken === dispatchToken) {
    const admission = await readFencedDispatchAdmission(tx, row.flow_id, row.workflow_id, epoch);
    if (admission && reservation.eventId === admission.eventId && isFreshReservationId(cas[0], admission)) {
      merged[executorCompletionKey] = { retryEpoch: epoch, dispatchToken };
    }
  }
  const contextJson = incoming || Object.hasOwn(current, executorCompletionKey)
    ? JSON.stringify(merged) : row.system_context_json;
  return { cas, contextJson };
}
