import { isDeepStrictEqual } from 'node:util';
import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { AuditedRetryError } from '../contracts/audited-retry.js';
import { auditedApprovalResult, matchesPinnedAuditedApprovalAuthorization, readPinnedAuditedApprovalAuthorization,
  type ApprovalAttempt, type AuditedApprovalCardCreate, type AuditedApprovalStatus } from '../contracts/audited-retry-approval.js';
import { verifyAuditedApprovalVote } from './audited-retry-approval-vote.js';
import { ApprovalCardRepository, AUDITED_CARD_WEB_MODE } from './approval-card-repository.js';
import { appendRetryAudit, findRetryAuditEvent, matchesPersistedRetryObservation, type RetryAuditEvent } from './retry-audit-repository.js';

type Scope = Omit<AuditedApprovalStatus, 'status' | 'resolvedAt' | 'reviewer' | 'comment' | 'cardId' | 'createdAt' | 'correlationKey' | 'providerNamespace'>;
const hash = (input: unknown) => createHash('sha256').update(JSON.stringify(input)).digest('hex');
// Stable across JSON drivers or encoders that reorder object properties.
const cardFingerprint = (input: unknown) => createHash('sha256').update(JSON.stringify(input, (_key, value: unknown) =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)) : value)).digest('hex');
const conflict = () => new AuditedRetryError('execution_conflict');
const rowLock = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
const keys = ['approvalType', 'workflowTitle', 'message', 'cardFields', 'approverIds', 'approverNames',
  'notificationIds', 'notificationNames', 'approvalPolicy'] as const;

export function verifyApprovalCorrelation(input: Pick<ApprovalAttempt, 'providerNamespace' | 'correlationKey'>, scope: Scope) {
  const provider = input.providerNamespace;
  const value = hash(['ar-approval-v1', 'card-web', provider, scope.flowId, scope.retryId, scope.retryEpoch, scope.nodeId, scope.attempt, scope.executionId]);
  if (!/^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,189}$/.test(provider) || input.correlationKey !== `ar-approval-v1:${value}`) throw conflict();
}

/** Under the parent/request/node locks already held by the audited node store.
 * A fresh card is bound by its immutable audit event and never found by latest
 * flow/node. The card write and event share the same transaction. */
export async function readOrCreateRetryCard(tx: IDatabase, scope: Scope, workflowId: string, now: number,
  pinnedNode: unknown, input?: ApprovalAttempt, card?: AuditedApprovalCardCreate): Promise<AuditedApprovalStatus | null> {
  const authorization = readPinnedAuditedApprovalAuthorization(pinnedNode, scope.nodeId);
  if (!authorization || (card && !matchesPinnedAuditedApprovalAuthorization(authorization, card.approverIds, card.approvalPolicy))) {
    throw conflict();
  }
  if (input) verifyApprovalCorrelation(input, scope);
  const fingerprint = card ? cardFingerprint(keys.map(name => card[name] ?? null)) : undefined;
  const key = { flowId: scope.flowId, retryId: scope.retryId, eventType: 'retry_approval_waiting', logicalId: scope.executionId };
  const original = await findRetryAuditEvent(tx, key, true);
  const audit = (cardId: number, createdAt: number, providerNamespace: string, correlationKey: string,
    creationFingerprint: string, timestamp: number): RetryAuditEvent => ({ ...key, nodeId: scope.nodeId, retryEpoch: scope.retryEpoch, timestamp,
    message: 'Retry approval card is bound and waiting for a durable decision',
    details: { cardId, createdAt, correlationKey, providerNamespace, creationFingerprint, attempt: scope.attempt, executionId: scope.executionId } });
  if (!original && !card) return null;
  let details: { cardId: number; createdAt: number; providerNamespace: string; correlationKey: string; creationFingerprint: string };
  if (original) {
    details = JSON.parse(original.event_details_json);
    const { cardId, createdAt, providerNamespace, correlationKey, creationFingerprint } = details;
    verifyApprovalCorrelation({ providerNamespace, correlationKey }, scope);
    if (input?.correlationKey !== undefined && input.correlationKey !== correlationKey ||
      fingerprint && fingerprint !== creationFingerprint || !Number.isSafeInteger(cardId) || cardId < 1 ||
      !Number.isSafeInteger(createdAt) || createdAt < 1 || !/^[a-f0-9]{64}$/.test(creationFingerprint) ||
      !matchesPersistedRetryObservation(original, audit(cardId, createdAt, providerNamespace, correlationKey, creationFingerprint, Number(original.timestamp)))) {
      throw conflict();
    }
  } else {
    if (!input || !card || !fingerprint) throw conflict();
    // Use the existing card writer on the same transaction connection, without
    // its legacy pending-by-node reuse path.
    const cardId = await new ApprovalCardRepository(tx).create({ ...card, flowId: scope.flowId, nodeId: scope.nodeId, workflowId, deliveryMode: AUDITED_CARD_WEB_MODE });
    const [created] = await tx.query<{ created_at: number | string }>(`SELECT created_at FROM approval_cards WHERE id = ?${rowLock(tx)}`, [cardId]);
    details = { cardId, createdAt: Number(created?.created_at), providerNamespace: input.providerNamespace,
      correlationKey: input.correlationKey, creationFingerprint: fingerprint };
    if (!Number.isSafeInteger(details.createdAt) || details.createdAt < 1) throw new Error('Audited approval card was not persisted');
    const e = audit(cardId, details.createdAt, details.providerNamespace, details.correlationKey, fingerprint, now);
    const receipt = await appendRetryAudit(tx, e);
    const readback = await findRetryAuditEvent(tx, key, true);
    if (!receipt.inserted || !readback || !matchesPersistedRetryObservation(readback, e)) throw new Error('Audited approval binding was not persisted');
  }
  const [row] = await tx.query<{ flow_id: string; node_id: string; workflow_id: string; delivery_mode: string; created_at: number | string;
    status: string; resolved_at: number | string | null; approved_by: string; rejected_by: string; comment: string | null;
    approval_type: string; workflow_title: string; message: string; card_fields_json: string; approver_ids: string; approver_names: string;
    notification_ids: string; notification_names: string; approval_policy: string }>(`SELECT
    flow_id,node_id,workflow_id,delivery_mode,created_at,status,resolved_at,approved_by,rejected_by,comment,
    approval_type,workflow_title,message,card_fields_json,approver_ids,approver_names,notification_ids,notification_names,approval_policy FROM approval_cards WHERE id=?${rowLock(tx)}`,
  [details.cardId]);
  if (!row || row.flow_id !== scope.flowId || row.node_id !== scope.nodeId || row.workflow_id !== workflowId || row.delivery_mode !== AUDITED_CARD_WEB_MODE
    || Number(row.created_at) !== details.createdAt) throw conflict();
  const repo = new ApprovalCardRepository(tx);
  const approvers = repo.parseList(row.approver_ids);
  if (!matchesPinnedAuditedApprovalAuthorization(authorization, approvers, row.approval_policy)
    || cardFingerprint([row.approval_type, row.workflow_title, row.message, JSON.parse(row.card_fields_json), approvers,
    repo.parseList(row.approver_names), repo.parseList(row.notification_ids), repo.parseList(row.notification_names), row.approval_policy]) !== details.creationFingerprint) {
    throw conflict();
  }
  const approved = repo.parseList(row.approved_by);
  const rejected = repo.parseList(row.rejected_by);
  if (new Set([...approved, ...rejected]).size !== approved.length + rejected.length
    || [...approved, ...rejected].some(person => !approvers.includes(person))
    || repo.evaluatePolicy(approvers, approved, rejected, row.approval_policy).status !== row.status) throw conflict();
  const binding = { ...scope, cardId: details.cardId, createdAt: details.createdAt, providerNamespace: details.providerNamespace, correlationKey: details.correlationKey };
  if (row.status === 'pending' && row.resolved_at === null) return { ...binding, status: 'pending', resolvedAt: null, reviewer: null, comment: null };
  if (row.status !== 'approved' && row.status !== 'rejected') throw conflict();
  const resolvedAt = Number(row.resolved_at);
  // The locked terminal vote was appended last, not necessarily cast by the first approver.
  const reviewer = (row.status === 'approved' ? approved : rejected).at(-1);
  if (!reviewer || !Number.isSafeInteger(resolvedAt) || resolvedAt < details.createdAt) throw conflict();
  const decision = { status: row.status, resolvedAt, reviewer, comment: row.comment } as const;
  if (!auditedApprovalResult(decision)) throw conflict();
  await verifyAuditedApprovalVote(tx, binding, decision);
  return { ...binding, ...decision };
}

export function requireRetryApprovalOutput(card: AuditedApprovalStatus | null, outputJson: string | null) {
  if (!card || card.status === 'pending' || outputJson === null) throw conflict();
  const result = auditedApprovalResult(card);
  if (!result || !isDeepStrictEqual(JSON.parse(outputJson), result)) throw conflict();
  return card;
}
