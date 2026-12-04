import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { NodeExecutionCompletion } from './node-execution-repository.js';
import { hasNoNodeCompletion, readDispatchContext, readDispatchEpoch, readResultSaveParents, resultSaveInteger,
  resultSaveVersion, RESULT_SAVE_BLOCK_REASON, type ResultSaveNodeRow } from './node-result-save-block.js';

type LegacyTarget = Omit<ResultSaveNodeRow, 'version'> & { flow_id: string; node_id: string };
const terminalStatuses = new Set(['succeeded', 'failed', 'rejected', 'skipped', 'cancelled', 'canceled']);

/** Use the legacy mutation's collation here: a broader alias must not bypass the fence. */
export function readLegacyResultSaveTargets(tx: IDatabase, where: string, params: unknown[]): Promise<LegacyTarget[]> {
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  return tx.query<LegacyTarget>(`SELECT id, flow_id, node_id, workflow_id, status, completed_at, error_text,
    system_context_json FROM node_executions WHERE ${where}${lock}`, params);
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
  for (const key of ['resultSaveDispatchToken', 'resultSaveRetryEpoch', 'resultSaveDispatchPrepared']) {
    if (Object.hasOwn(current, key)) merged[key] = current[key];
    else delete merged[key];
  }
  return { cas, contextJson: completion.systemContextJson == null ? row.system_context_json : JSON.stringify(merged) };
}
