import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { matchesPinnedAuditedApprovalAuthorization, readPinnedAuditedApprovalAuthorization,
  type AuditedApprovalDecision } from '../contracts/audited-retry-approval.js';
import { AuditedRetryError } from '../contracts/audited-retry.js';
import { readAuditedRetryDagAdmission } from './audited-retry-ledger.js';
import { readDagRetryCheckpoint } from './audited-retry-scoped-checkpoint.js';
import { appendRetryAudit, findRetryAuditEvent, matchesPersistedRetryObservation, retryAuditEventId, type RetryAuditEvent } from './retry-audit-repository.js';

export type AuditedApprovalVoteScope = {
  flowId: string; retryId: string; retryEpoch: number; nodeId: string; executionId: string; attempt: number; cardId: number;
};
const conflict = () => new AuditedRetryError('execution_conflict');

/** Decisions and node completion must use the same shared clock, not two Web hosts' clocks. */
export async function auditedApprovalClockMs(tx: IDatabase): Promise<number> {
  const [row] = await tx.query<{ now_ms: number | string }>(`SELECT ${tx.dialect.nowMsSql} AS now_ms`);
  const now = Number(row?.now_ms);
  if (!Number.isSafeInteger(now) || now < 1) throw new Error('Invalid audited approval clock');
  return now;
}

/** Caller holds the parent lock. The locking join also holds the active retry request. */
export async function lockAuditedApprovalVoteScope(tx: IDatabase, card: { id: number; flow_id: string; node_id: string;
  created_at: number; approver_ids: string; approval_policy: string }): Promise<AuditedApprovalVoteScope | null> {
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  const evidence = await tx.query<{ flow_id: string; node_id: string; retry_id: string; retry_epoch: number | string;
    event_id: string; event_details_json: string; state_json: string | null; target_node_id: string }>(`SELECT
    l.flow_id,l.node_id,l.retry_id,l.retry_epoch,l.event_id,l.event_details_json,f.state_json,r.node_id AS target_node_id FROM run_logs l
    JOIN flow_retry_requests r ON r.request_id = l.retry_id AND r.flow_id = l.flow_id
    JOIN flow_runs f ON f.flow_id = r.flow_id AND f.retry_epoch = l.retry_epoch
    WHERE l.flow_id = ? AND l.node_id = ? AND l.event_type = 'retry_approval_waiting'
      AND r.status = 'v2_managed' AND r.retry_state = 'admitted' AND r.admitted_retry_epoch = l.retry_epoch LIMIT 2${lock}`,
  [card.flow_id, card.node_id]);
  if (evidence.length !== 1) return null;
  const row = evidence[0];
  const details = JSON.parse(row.event_details_json);
  const retryEpoch = Number(row.retry_epoch);
  if (row.flow_id !== card.flow_id || row.node_id !== card.node_id || details?.cardId !== card.id || details.createdAt !== Number(card.created_at)
    || !Number.isSafeInteger(retryEpoch) || retryEpoch < 1 || !Number.isSafeInteger(details.attempt) || details.attempt < 1
    || typeof details.executionId !== 'string' || !details.executionId) return null;
  const scope = { flowId: card.flow_id, nodeId: card.node_id, retryId: row.retry_id, retryEpoch,
    executionId: details.executionId, attempt: details.attempt, cardId: card.id };
  if (row.event_id !== retryAuditEventId({ ...scope, eventType: 'retry_approval_waiting', logicalId: scope.executionId })) return null;
  try {
    // A mutable mirror is not authority: prove the exact persisted checkpoint
    // against the immutable admission before acting on its reviewer roster.
    const authority = await readAuditedRetryDagAdmission(tx, { ...scope, targetNodeId: row.target_node_id, admittedCheckpointJson: row.state_json });
    const planned = authority?.initialBindings.find(binding => binding.nodeId === scope.nodeId);
    if (!planned || planned.attempt !== scope.attempt || planned.executionId !== scope.executionId || planned.executorKind !== 'approval') return null;
    const dag = readDagRetryCheckpoint(row.state_json, row.target_node_id);
    const authorization = readPinnedAuditedApprovalAuthorization(dag?.spec.get(card.node_id), card.node_id);
    if (!authorization || !matchesPinnedAuditedApprovalAuthorization(authorization, card.approver_ids.split(','), card.approval_policy)) return null;
    return scope;
  } catch (error) {
    if (error instanceof AuditedRetryError) return null;
    throw error;
  }
}

function voteEvent(scope: AuditedApprovalVoteScope, decision: AuditedApprovalDecision, timestamp: number): RetryAuditEvent {
  const { flowId, retryId, retryEpoch, nodeId, executionId, attempt, cardId } = scope;
  const { status, reviewer, resolvedAt, comment } = decision;
  // No raw actor identity, comment, or interactive field values in this audit entry.
  const voteFingerprint = createHash('sha256').update(JSON.stringify([status, reviewer, resolvedAt, comment])).digest('hex');
  return { flowId, retryId, retryEpoch, nodeId, eventType: 'retry_approval_vote_resolved', logicalId: executionId,
    timestamp, message: 'The terminating retry approval vote was stored',
    details: { cardId, attempt, decision: status, voteFingerprint } };
}

/** Persist in the same transaction that changes the card from pending to terminal. */
export async function recordAuditedApprovalVote(tx: IDatabase, scope: AuditedApprovalVoteScope, decision: AuditedApprovalDecision, timestamp: number): Promise<void> {
  const event = voteEvent(scope, decision, timestamp);
  const receipt = await appendRetryAudit(tx, event);
  if (!receipt.inserted) throw conflict();
  await verifyAuditedApprovalVote(tx, scope, decision, timestamp);
}

/** Do not infer an authoritative decision from unbound historical terminal cards. */
export async function verifyAuditedApprovalVote(tx: IDatabase, scope: AuditedApprovalVoteScope, decision: AuditedApprovalDecision,
  expectedTimestamp?: number): Promise<void> {
  const key = { ...scope, eventType: 'retry_approval_vote_resolved', logicalId: scope.executionId };
  const saved = await findRetryAuditEvent(tx, key, true);
  const waiting = await findRetryAuditEvent(tx, { ...key, eventType: 'retry_approval_waiting' }, true);
  const timestamp = Number(saved?.timestamp);
  if (!saved || !waiting || Math.floor(timestamp / 1000) !== decision.resolvedAt
    || (expectedTimestamp !== undefined && timestamp !== expectedTimestamp)
    || !matchesPersistedRetryObservation(saved, voteEvent(scope, decision, timestamp))
    || Number(saved.retry_seq) <= Number(waiting.retry_seq)) throw conflict();
}
