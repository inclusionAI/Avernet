import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { readDispatchContext } from './node-result-save-block.js';
import { exactRecoveryColumn, isRecoveryRetryAdmission, RECOVERY_RETRY_EVENT, recoveryRetryEventId } from './run-recovery-retry-admission.js';

export const FENCED_RETRY_PROTOCOL = 'clawweb-fenced-retry.v1';
export const FENCED_DISPATCH_ADMISSION = 'resultSaveFencedRecoveryAdmission';

type DispatchAdmission = { eventId: string; priorExecutionId: bigint };

/** Read the unique watermarked recovery admission for the parent's locked generation.
 * The selected node may differ from this dispatch's node (e.g. a downstream step). */
export async function readFencedDispatchAdmission(tx: IDatabase, flowId: string, workflowId: string,
  epoch: number): Promise<DispatchAdmission | undefined> {
  if (!Number.isSafeInteger(epoch) || epoch <= 0) return;
  const exact = (column: string) => exactRecoveryColumn(tx, column);
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  const rows = await tx.query<{ event_id: string; node_id: string | null; data_json: string | null }>(
    `SELECT event_id, node_id, data_json FROM flow_events
     WHERE flow_id = ? AND ${exact('flow_id')} AND ${exact('workflow_id')} AND ${exact('event_type')}
       AND event_id LIKE ? LIMIT 2${lock}`,
    [flowId, flowId, workflowId, RECOVERY_RETRY_EVENT, `${recoveryRetryEventId(epoch, '')}%`]);
  if (rows.length !== 1) return;
  const [row] = rows;
  const data = readDispatchContext(row.data_json);
  const request = { requestId: data?.requestId, nodeId: row.node_id };
  const priorId = data?.priorNodeExecutionId;
  if (!isRecoveryRetryAdmission(request) || data?.retryEpoch !== epoch
    || row.event_id !== recoveryRetryEventId(epoch, request.requestId)
    || typeof priorId !== 'string' || !/^[1-9][0-9]{0,19}$/.test(priorId)) return;
  return { eventId: row.event_id, priorExecutionId: BigInt(priorId) };
}

export function isFreshReservationId(id: unknown, admission: DispatchAdmission): boolean {
  return typeof id === 'number' && Number.isSafeInteger(id) && id > 0 && BigInt(id) > admission.priorExecutionId;
}
