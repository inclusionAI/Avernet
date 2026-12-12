import { hasResultSaveFailure } from './result-save-failure-marker.js';
import { createHash } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { AuditedRetryError, MAX_CLAIM_GENERATION, isAuditedRetryFlowId, isExpectedClaimGeneration,
  type AdmitAuditedRetry, type AuditedRetryDagLedger, type AuditedRetryTargetAttempts,
  type AuditedRetryDagProfile, type PrepareAuditedRetryDag, type AuditedRetryDagPreparation,
  type AuditedRetryDagAdmissionAuthority, type AuditedRetryDagNodeBinding, type ClaimedAuditedRetry, type ClaimAuditedRetry,
  type ReadAuditedRetryTargetAttempts, type RegisterAuditedRetry, type RegisteredAuditedRetry, type RetryAdmission,
  type RetryRequestIdentity } from '../contracts/audited-retry.js';
import { AUDITED_RETRY_DAG_SCOPE_VERSION, AUDITED_RETRY_LEAF_SCOPE_VERSION, AuditedRetryScopeError, deriveAuditedRetryScope,
  assertAuditedRetryDagApprovalWorkload, validateAuditedRetryAdmissionScope,
  type AuditedRetryScopeBasis } from '../contracts/audited-retry-dag-scope.js';
import { lockRetryRun, RetryCheckpointInvalid, updateRetryCheckpoint, validateRetryCheckpoint,
  type SavedRetryRun } from './flow-run-retry-checkpoint.js';
import { appendRetryAudit, findRetryAuditEvent } from './retry-audit-repository.js';
import { matchesAuditedRetryDagRelease } from './audited-retry-dag-release.js';
import { hasOpenWebRetry } from './run-id-retry-mailbox.js';
import type { AuditedRetryDagAssignment } from '../contracts/audited-retry.js';

type LedgerRow = {
  request_id: string; flow_id: string; node_id: string; status: string; retry_state: RegisteredAuditedRetry['status'];
  request_fingerprint: string | null; admission_fingerprint: string | null; admitted_retry_epoch: number | null;
  claim_token: string | null; claim_engine: string | null; lease_expires_at_ms: number | null; attempts: number;
};
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const sha256 = /^[a-f0-9]{64}$/;
const id = /^[A-Za-z0-9_.:/-]{1,190}$/;
const maxNodeAttempt = 2_147_483_647; // node_executions.attempt is a signed INT.
const matches = (pattern: RegExp, value: unknown): value is string => typeof value === 'string' && pattern.test(value);
const hashBytes = (value: string) => createHash('sha256').update(value).digest('hex');
const hash = (value: unknown) => hashBytes(JSON.stringify(value));
// Keep the full SHA-256 in the existing CHAR(64). A disjoint tag prevents a DAG
// request from being interpreted as a leaf if both audit projections lose scope.
const dagAdmissionTag = 'dag-admit-v1';
const dagAdmissionFormat = /^dag-admit-v1:[A-Za-z0-9_-]{43}$/;
function dagAdmissionFingerprint(input: ReadAuditedRetryDagAdmission, engineId: string, checkpointDigest: string,
  nativeRevisionDigest: string, authority: AuditedRetryDagAdmissionAuthority): string {
  const commitment = [dagAdmissionTag, input.flowId, input.retryId, input.targetNodeId, input.retryEpoch, engineId,
    checkpointDigest, nativeRevisionDigest, authority.definitionDigest,
    [authority.recoveryRetryScope.version, ...authority.recoveryRetryScope.nodeIds],
    authority.initialBindings.map(({ nodeId, attempt, executionId, executorKind }) => [nodeId, attempt, executionId, executorKind])];
  return `${dagAdmissionTag}:${createHash('sha256').update(JSON.stringify(commitment)).digest('base64url')}`;
}
const record = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value);
const checkIdentity = (input: RetryRequestIdentity) => {
  if (!isAuditedRetryFlowId(input.flowId) || !matches(uuid, input.retryId)) throw new AuditedRetryError('invalid_request');
};
const changed = (rowCount: number) => {
  if (rowCount !== 1) throw new Error('Audited retry ledger write did not update exactly one row');
};
function claimGeneration(row: LedgerRow): number {
  if (!Number.isInteger(row.attempts) || row.attempts < 0 || row.attempts > MAX_CLAIM_GENERATION) {
    throw new Error('Invalid persisted retry claim generation');
  }
  return row.attempts;
}
function isTerminalCancellation(status: string): boolean {
  return ['canceled', 'cancelled'].includes(status.trim().toLowerCase());
}
function allowedReason(value: string | null): string | null {
  return value === null || /^cortex-recovery:[a-f0-9]{32,64}$/.test(value) ? value : '[redacted]';
}
/** Shared terminal detail keys match the ClawMind retry audit outbox. */
function rejectedRetryDetails(errorCode: string) {
  return { retryOutcome: 'rejected', targetNodeOutcome: 'not_started', workflowOutcome: 'not_started', errorCode };
}
async function dbClock(tx: IDatabase): Promise<number> {
  const [row] = await tx.query<{ now_ms: number }>(`SELECT ${tx.dialect.nowMsSql} AS now_ms`);
  const now = Number(row?.now_ms);
  if (!Number.isSafeInteger(now) || now < 1) throw new Error('No authoritative retry lease clock');
  return now;
}
const exact = (mysql: boolean, column: 'flow_id' | 'node_id' | 'workflow_id') => mysql
  ? `BINARY ${column} = BINARY ?` : `${column} COLLATE BINARY = ?`;
async function readLockedRequest(tx: IDatabase, requestId: string, flowId?: string): Promise<LedgerRow | undefined> {
  const mysql = tx.dialect.driver === 'mysql2';
  const [row] = await tx.query<LedgerRow>(`SELECT request_id, flow_id, node_id, status, retry_state, request_fingerprint,
    admission_fingerprint, admitted_retry_epoch, claim_token, claim_engine, lease_expires_at_ms, attempts
    FROM flow_retry_requests WHERE request_id = ?${flowId === undefined ? '' : ` AND ${exact(mysql, 'flow_id')}`}${mysql ? ' FOR UPDATE' : ''}`,
  flowId === undefined ? [requestId] : [requestId, flowId]);
  return row;
}
function verifyRequest(row: LedgerRow | undefined, input: RetryRequestIdentity): LedgerRow {
  if (!row || row.flow_id !== input.flowId || row.request_id !== input.retryId || !row.request_fingerprint) {
    throw new AuditedRetryError('retry_not_found');
  }
  return row;
}

async function readMaxAttempt(tx: IDatabase, flowId: string, workflowId: string, nodeId: string): Promise<number> {
  const mysql = tx.dialect.driver === 'mysql2';
  // MySQL adapters may return integral aggregates/BIGINT as decimal strings.
  const integer = (value: unknown) => mysql && matches(/^(?:0|[1-9][0-9]*)$/, value) ? Number(value) : value;
  // Keep indexable predicates, plus exact comparisons independent of DB collation. A malformed
  // lower attempt must not disappear behind a good maximum.
  const [history] = await tx.query<{ maximum: unknown; invalid_count: unknown }>(`SELECT MAX(attempt) AS maximum,
    COUNT(CASE WHEN attempt IS NULL OR attempt < 1 OR attempt > ?${mysql ? '' : " OR typeof(attempt) <> 'integer'"}
      OR workflow_id IS NULL OR NOT (${exact(mysql, 'workflow_id')}) THEN 1 END) AS invalid_count
    FROM node_executions WHERE flow_id = ? AND node_id = ? AND ${exact(mysql, 'flow_id')} AND ${exact(mysql, 'node_id')}`,
  [maxNodeAttempt, workflowId, flowId, nodeId, flowId, nodeId]);
  if (!history || integer(history.invalid_count) !== 0) throw new Error('Invalid persisted target attempt history');
  if (history.maximum === null) return 0;
  const maximum = integer(history.maximum);
  if (typeof maximum !== 'number' || !Number.isSafeInteger(maximum) || maximum < 1 || maximum > maxNodeAttempt) {
    throw new Error('Invalid persisted target attempt maximum');
  }
  return maximum;
}

async function requireLiveDagClaim(tx: IDatabase, row: LedgerRow, input: { engineId: string; claimToken?: string }): Promise<void> {
  const expiry = Number(row.lease_expires_at_ms);
  if (row.claim_engine !== input.engineId || !matches(uuid, row.claim_token)
    || (input.claimToken !== undefined && row.claim_token !== input.claimToken) || claimGeneration(row) === 0
    || !Number.isSafeInteger(expiry) || expiry <= await dbClock(tx)) throw new AuditedRetryError('stale_claim');
}

function requireDagAssignment(profile: AuditedRetryDagProfile | undefined, flowId: string, engineId: string, workflowId: string, definitionDigest: string) {
  const active = profile?.forFlow(flowId);
  if (!active || active.engineId !== engineId || active.workflowId !== workflowId || active.definitionDigest !== definitionDigest) {
    throw new AuditedRetryError('not_retryable');
  }
  return active;
}

async function dagBasis(profile: AuditedRetryDagProfile | undefined, flowId: string, engineId: string, workflowId: string,
  definitionDigest: string, targetNodeId: string): Promise<AuditedRetryScopeBasis & { assignment: AuditedRetryDagAssignment }> {
  const assignment = { ...requireDagAssignment(profile, flowId, engineId, workflowId, definitionDigest) };
  const workflowSnapshot = await profile!.resolvePinnedSnapshot({ workflowId, definitionDigest });
  if (!record(workflowSnapshot) || workflowSnapshot.id !== workflowId) throw new AuditedRetryError('not_retryable');
  // Resolver may have awaited I/O. Do not use a changed or revoked assignment.
  if (!isDeepStrictEqual(assignment, requireDagAssignment(profile, flowId, engineId, workflowId, definitionDigest))) {
    throw new AuditedRetryError('not_retryable');
  }
  return { version: AUDITED_RETRY_DAG_SCOPE_VERSION, workflowSnapshot, targetNodeId, assignment };
}

function buildDagAuthority(basis: AuditedRetryScopeBasis, checkpoint: Record<string, unknown>, definitionDigest: string): AuditedRetryDagAdmissionAuthority {
  const scope = validateAuditedRetryAdmissionScope({ ...basis, checkpoint });
  assertAuditedRetryDagApprovalWorkload(basis.workflowSnapshot, scope, checkpoint.executionMode);
  const states = checkpoint.nodeStates as Record<string, Record<string, unknown>>;
  const usedExecutions = new Set<string>();
  const initialBindings = scope.mutableNodeIds.map(nodeId => {
    const { attempts, executionId } = states[nodeId];
    if (typeof attempts !== 'number' || !Number.isSafeInteger(attempts) || attempts < 1 || attempts > maxNodeAttempt
      || !matches(uuid, executionId) || usedExecutions.has(executionId)) throw new AuditedRetryScopeError('node_states_conflict');
    usedExecutions.add(executionId);
    return { nodeId, attempt: attempts, executionId, executorKind: scope.executorKindByNodeId[nodeId]! };
  });
  return { definitionDigest, recoveryRetryScope: { version: AUDITED_RETRY_DAG_SCOPE_VERSION, nodeIds: scope.mutableNodeIds }, initialBindings };
}

const dagAdmissionChanges = new Set(['nodeStates', 'currentPhase', 'businessStatus', 'recoveryEpoch', 'retryEpoch',
  'recoveryRetryRequestId', 'recoveryRetryTargetNodeId', 'recoveryRetryScope', 'retryStartedAtMs']);
const dagAdmissionDefaults = {
  env: 'prod', tag: '', workflowData: {}, actionOutputs: {}, flowHooks: {}, injectedNodes: [],
  loopGroups: {}, dynamicTemplates: {}, runtimeNodeMeta: {}, orchestrationState: {}, llmEvaluations: {},
};
const dagResetFields = new Set(['status', 'attempts', 'executionId', 'phase', 'executor', 'manualRetries']);
const dagCheckpointConflict = () => new AuditedRetryScopeError('checkpoint_conflict');

function readLockedPinnedCheckpoint(run: SavedRetryRun, previousEpoch: number): Record<string, unknown> {
  // Audited admission needs the canonical predecessor. If a legacy mirror is
  // present, it must agree; do not use it to replace a missing canonical pin.
  const original = validateRetryCheckpoint(run.state_json, previousEpoch);
  if (original.workflowId !== run.workflow_id) throw dagCheckpointConflict();
  if (run.params_json !== null) {
    try {
      const params: unknown = JSON.parse(run.params_json);
      if (!record(params)) throw dagCheckpointConflict();
      if (Object.hasOwn(params, '_clawmind_state')) {
        const mirror = params._clawmind_state;
        if (!isDeepStrictEqual(typeof mirror === 'string' ? JSON.parse(mirror) : mirror, original)) throw dagCheckpointConflict();
      }
    } catch { throw dagCheckpointConflict(); }
  }
  return original;
}

/** The caller's candidate is not topology authority. Prove the leaf against
 * the locked predecessor and keep that exact pin and snapshot on admission. */
function validateLeafAdmission(run: SavedRetryRun, previousEpoch: number, targetNodeId: string,
  checkpoint: Record<string, unknown>, definitionDigest: string): void {
  const original = readLockedPinnedCheckpoint(run, previousEpoch);
  const { workflowSnapshot, workflowPin, nodeStates } = original;
  const reset = checkpoint.nodeStates;
  if (Object.hasOwn(checkpoint, 'recoveryRetryScope')
    || !record(workflowSnapshot) || workflowSnapshot.id !== run.workflow_id
    || !record(workflowPin) || (workflowPin.workflowDigest !== definitionDigest && workflowPin.workflowDigest !== `sha256:${definitionDigest}`)
    || (workflowPin.workflowId !== undefined && workflowPin.workflowId !== run.workflow_id)
    || !isDeepStrictEqual(checkpoint.workflowSnapshot, workflowSnapshot)
    || !isDeepStrictEqual(checkpoint.workflowPin, workflowPin)
    || !record(nodeStates) || !Object.hasOwn(nodeStates, targetNodeId) || !record(nodeStates[targetNodeId])
    || nodeStates[targetNodeId].status !== 'failed'
    || !record(reset) || !Object.hasOwn(reset, targetNodeId) || !record(reset[targetNodeId])
    || reset[targetNodeId].status !== 'pending') throw new AuditedRetryScopeError('checkpoint_conflict');
  deriveAuditedRetryScope({ version: AUDITED_RETRY_LEAF_SCOPE_VERSION, workflowSnapshot, targetNodeId });
}

/** Compare with the failed predecessor under the run lock, for the first DAG admission only. */
function validateDagAdmissionPreservation(run: SavedRetryRun, previousEpoch: number, targetNodeId: string,
  checkpoint: Record<string, unknown>, authority: AuditedRetryDagAdmissionAuthority, assignment: AuditedRetryDagAssignment): void {
  const original = readLockedPinnedCheckpoint(run, previousEpoch);
  if (!matchesAuditedRetryDagRelease(original, assignment)
    || !isDeepStrictEqual(original.workflowSnapshot, checkpoint.workflowSnapshot)) throw dagCheckpointConflict();

  const before = original.nodeStates;
  // The admitted graph, node roster and bindings have already been validated against the server pin.
  const after = checkpoint.nodeStates as Record<string, Record<string, unknown>>;
  const { nodes } = checkpoint.workflowSnapshot as { nodes: Record<string, unknown>[] };
  const byId = new Map(nodes.map(node => [node.id, node]));
  const target = byId.get(targetNodeId)!;
  if (!record(before) || Object.keys(before).length !== nodes.length
    || !record(before[targetNodeId]) || before[targetNodeId].status !== 'failed') throw dagCheckpointConflict();

  const mutable = new Map(authority.initialBindings.map(binding => [binding.nodeId, binding]));
  const previousExecutions = new Set(Object.values(before).filter(record).map(node => node.executionId));
  for (const [nodeId, next] of Object.entries(after)) {
    const prior = before[nodeId];
    if (!Object.hasOwn(before, nodeId) || !record(prior)) throw dagCheckpointConflict();
    const binding = mutable.get(nodeId);
    if (!binding) {
      if (!isDeepStrictEqual(prior, next)) throw dagCheckpointConflict();
      continue;
    }
    // A pending reset can carry only a fresh binding and optional controller fields,
    // never a result, wait identity, or executor recovery payload from the caller.
    const previousAttempts = prior.attempts ?? 0;
    const manualRetries = prior.manualRetries ?? 0;
    if (typeof previousAttempts !== 'number' || !Number.isSafeInteger(previousAttempts) || previousAttempts < 0
      || binding.attempt <= previousAttempts || previousExecutions.has(binding.executionId)
      || Object.keys(next).some(key => !dagResetFields.has(key))
      || (Object.hasOwn(next, 'phase') && next.phase !== byId.get(nodeId)!.phase)
      || (Object.hasOwn(next, 'executor') && next.executor !== binding.executorKind)
      || (Object.hasOwn(next, 'manualRetries') && (nodeId !== targetNodeId || typeof manualRetries !== 'number'
        || !Number.isSafeInteger(manualRetries) || manualRetries < 0 || !Number.isSafeInteger(next.manualRetries)
        || next.manualRetries !== manualRetries + 1))) throw dagCheckpointConflict();
  }

  const businessStatus = target.businessStatus ?? 'RUNNING';
  const start = checkpoint.retryStartedAtMs;
  if (typeof target.phase !== 'string' || checkpoint.currentPhase !== target.phase
    || typeof businessStatus !== 'string' || checkpoint.businessStatus !== businessStatus
    || checkpoint.recoveryEpoch !== previousEpoch + 1
    || Object.hasOwn(checkpoint, 'retryEpoch') !== Object.hasOwn(original, 'retryEpoch')
    || typeof start !== 'number' || !Number.isSafeInteger(start) || start < 1) throw dagCheckpointConflict();

  const retained = (state: Record<string, unknown>) => Object.fromEntries(Object.entries(state)
    .filter(([key]) => !dagAdmissionChanges.has(key)));
  const originalRetained = retained(original);
  const nextRetained = retained(checkpoint);
  for (const [key, value] of Object.entries(dagAdmissionDefaults)) {
    // Permit only Mind's literal defaults on absent/null fields, never erase a
    // populated or malformed value to make an ineligible predecessor look static.
    if (originalRetained[key] == null && isDeepStrictEqual(nextRetained[key], value)) originalRetained[key] = value;
  }
  if (!isDeepStrictEqual(originalRetained, nextRetained)) throw dagCheckpointConflict();
}

/** Phase 1 persistence. No HTTP or executor calls: never enable before fenced node writes and closeout are available. */
export class SqlAuditedRetryLedger implements AuditedRetryDagLedger {
  constructor(private readonly db: IDatabase, private readonly dagProfile?: AuditedRetryDagProfile) {}

  async register(input: RegisterAuditedRetry): Promise<RegisteredAuditedRetry> {
    checkIdentity(input);
    if (!matches(id, input.nodeId) || (input.reason !== null && (typeof input.reason !== 'string' || input.reason.length > 1024))) {
      throw new AuditedRetryError('invalid_request');
    }
    const digest = hash([input.flowId, input.nodeId, input.reason]);
    return this.db.transaction(async tx => {
      const run = await lockRetryRun(tx, input.flowId);
      if (!run) throw new AuditedRetryError('run_not_found');
      const previous = await readLockedRequest(tx, input.retryId);
      if (previous) {
        if (previous.flow_id !== input.flowId || previous.request_id !== input.retryId || previous.request_fingerprint !== digest) {
          throw new AuditedRetryError('identity_conflict');
        }
        return { status: previous.retry_state, retryId: input.retryId, retryEpoch: previous.admitted_retry_epoch,
          claimGeneration: claimGeneration(previous) };
      }
      const active = await tx.query<{ request_id: string }>(`SELECT request_id FROM flow_retry_requests
        WHERE flow_id = ? AND (status IN ('pending','claimed') OR retry_state IN ('received','claimed','admitted')) LIMIT 1`, [input.flowId]);
      const reject = isTerminalCancellation(run.status) ? 'cancelled'
        : await hasResultSaveFailure(tx, input.flowId) ? 'run_not_retryable'
        : (active.length || await hasOpenWebRetry(tx, input.flowId)) ? 'retry_already_open' : run.status !== 'failed' || run.completed_at === null ? 'run_not_retryable' : null;
      const status = reject === null ? 'received' : 'rejected';
      const stamp = tx.dialect.now();
      const timestamp = await dbClock(tx);
      const reason = allowedReason(input.reason);
      changed((await tx.exec(`INSERT INTO flow_retry_requests
        (request_id,flow_id,node_id,reason,status,retry_state,request_fingerprint,audit_next_seq,gmt_create,gmt_modified)
        VALUES (?,?,?,?,?,?,?,1,?,?)`, [input.retryId, input.flowId, input.nodeId, reason,
        reject ? 'v2_rejected' : 'v2_managed', status, digest, stamp, stamp])).affectedRows);
      const event = { flowId: input.flowId, retryId: input.retryId, retryEpoch: null, nodeId: input.nodeId, timestamp };
      await appendRetryAudit(tx, { ...event, eventType: 'retry_received', logicalId: 'received', message: 'Retry request received', details: { reason } });
      if (reject) {
        await appendRetryAudit(tx, { ...event, eventType: 'retry_rejected', logicalId: 'rejected', message: 'Retry request rejected', details: { code: reject } });
        await appendRetryAudit(tx, { ...event, eventType: 'retry_finished', logicalId: 'finished', message: 'Retry finished without execution',
          details: rejectedRetryDetails(reject) });
      }
      return { status, retryId: input.retryId, retryEpoch: null, claimGeneration: 0 };
    });
  }

  async claim(input: ClaimAuditedRetry): Promise<ClaimedAuditedRetry> {
    checkIdentity(input);
    if (!matches(uuid, input.claimToken) || !matches(id, input.engineId) || !Number.isSafeInteger(input.leaseMs)
      || input.leaseMs < 60_000 || input.leaseMs > 600_000 || !isExpectedClaimGeneration(input.expectedClaimGeneration)) {
      throw new AuditedRetryError('invalid_request');
    }
    return this.db.transaction(async tx => {
      const run = await lockRetryRun(tx, input.flowId);
      if (!run) throw new AuditedRetryError('run_not_found');
      if (run.status !== 'failed' || run.completed_at === null || await hasResultSaveFailure(tx, input.flowId)) throw new AuditedRetryError('not_retryable');
      const row = verifyRequest(await readLockedRequest(tx, input.retryId), input);
      if (row.retry_state !== 'received' && row.retry_state !== 'claimed') throw new AuditedRetryError('not_retryable');
      const now = await dbClock(tx);
      const generation = claimGeneration(row);
      const nextGeneration = input.expectedClaimGeneration + 1;
      const eventKey = (round: number) => ({ flowId: input.flowId, retryId: input.retryId, eventType: 'retry_claimed', logicalId: `claim:${round}` });
      if (row.retry_state === 'claimed') {
        const expiry = Number(row.lease_expires_at_ms);
        if (generation === 0 || !Number.isSafeInteger(expiry) || expiry < 1) throw new Error('Invalid persisted retry claim lease');
        if (expiry > now && generation === nextGeneration && row.claim_token === input.claimToken && row.claim_engine === input.engineId) {
          // The claim event committed with the lease contains its original start time.
          // Check the original requested duration too; a replay cannot extend the lease.
          const original = await findRetryAuditEvent(tx, eventKey(generation), true);
          const started = Number(original?.timestamp);
          if (!Number.isSafeInteger(started) || started < 1 || started >= expiry) throw new Error('Missing original retry claim audit');
          if (expiry - started !== input.leaseMs) throw new AuditedRetryError('stale_claim');
          return { retryId: input.retryId, claimGeneration: generation, leaseExpiresAtMs: expiry };
        }
        if (expiry > now || row.claim_token === input.claimToken) throw new AuditedRetryError('stale_claim');
      } else if (generation !== 0) {
        throw new Error('An unclaimed retry has a persisted claim generation');
      }
      if (generation !== input.expectedClaimGeneration) throw new AuditedRetryError('stale_claim');
      if (await hasOpenWebRetry(tx, input.flowId)) throw new AuditedRetryError('not_retryable');
      const leaseExpiresAtMs = now + input.leaseMs;
      changed((await tx.exec(`UPDATE flow_retry_requests SET retry_state='claimed',claim_token=?,claim_engine=?,
        lease_expires_at_ms=?,attempts=?,gmt_modified=? WHERE request_id=? AND status='v2_managed' AND attempts=?`,
      [input.claimToken, input.engineId, leaseExpiresAtMs, nextGeneration, tx.dialect.now(), input.retryId, input.expectedClaimGeneration])).affectedRows);
      await appendRetryAudit(tx, { ...eventKey(nextGeneration), retryEpoch: null, nodeId: row.node_id,
        timestamp: now, message: 'Retry execution lease claimed', details: { claimRound: nextGeneration, leaseExpiresAtMs } });
      return { retryId: input.retryId, claimGeneration: nextGeneration, leaseExpiresAtMs };
    });
  }

  async readTargetAttempts(input: ReadAuditedRetryTargetAttempts): Promise<AuditedRetryTargetAttempts> {
    checkIdentity(input);
    if (!matches(id, input.engineId)) throw new AuditedRetryError('invalid_request');
    return this.db.transaction(async tx => {
      // Serialize the read with admission, claim takeover and fenced node writers.
      const run = await lockRetryRun(tx, input.flowId);
      if (!run) throw new AuditedRetryError('run_not_found');
      const request = verifyRequest(await readLockedRequest(tx, input.retryId, input.flowId), input);
      if (request.status !== 'v2_managed') throw new AuditedRetryError('retry_not_found');
      if (request.retry_state !== 'claimed' || request.admitted_retry_epoch !== null || request.admission_fingerprint !== null
        || run.status !== 'failed' || run.completed_at == null) throw new AuditedRetryError('not_retryable');
      if (request.claim_engine !== input.engineId) throw new AuditedRetryError('stale_claim');
      const mysql = tx.dialect.driver === 'mysql2';
      const integer = (value: unknown) => mysql && matches(/^(?:0|[1-9][0-9]*)$/, value) ? Number(value) : value;
      const expiry = integer(request.lease_expires_at_ms);
      if (!matches(sha256, request.request_fingerprint) || !matches(id, request.node_id) || !matches(uuid, request.claim_token)
        || claimGeneration(request) === 0 || typeof expiry !== 'number' || !Number.isSafeInteger(expiry) || expiry < 1
        || typeof run.workflow_id !== 'string' || !run.workflow_id) throw new Error('Invalid persisted retry preparation scope');
      if (expiry <= await dbClock(tx)) throw new AuditedRetryError('stale_claim');
      const maxAttempt = await readMaxAttempt(tx, input.flowId, run.workflow_id, request.node_id);
      return { retryId: input.retryId, maxAttempt };
    });
  }

  async prepareDag(input: PrepareAuditedRetryDag): Promise<AuditedRetryDagPreparation> {
    checkIdentity(input);
    if (!matches(id, input.engineId)) throw new AuditedRetryError('invalid_request');
    return this.db.transaction(async tx => {
      const run = await lockRetryRun(tx, input.flowId);
      if (!run) throw new AuditedRetryError('run_not_found');
      const row = verifyRequest(await readLockedRequest(tx, input.retryId, input.flowId), input);
      if (row.status !== 'v2_managed' || row.retry_state !== 'claimed' || row.admitted_retry_epoch !== null
        || row.admission_fingerprint !== null || run.status !== 'failed' || run.completed_at === null) {
        throw new AuditedRetryError('not_retryable');
      }
      await requireLiveDagClaim(tx, row, input);
      const definitionDigest = this.dagProfile?.forFlow(input.flowId)?.definitionDigest;
      if (!matches(sha256, definitionDigest)) throw new AuditedRetryError('not_retryable');
      try {
        const basis = await dagBasis(this.dagProfile, input.flowId, input.engineId, run.workflow_id, definitionDigest, row.node_id);
        const scope = deriveAuditedRetryScope(basis);
        if (scope.mutableNodeIds.some(id => scope.executorKindByNodeId[id] === 'approval')) {
          const original = readLockedPinnedCheckpoint(run, Number(run.retry_epoch ?? 0));
          assertAuditedRetryDagApprovalWorkload(basis.workflowSnapshot, scope, original.executionMode);
        }
        const attempts: [string, number][] = [];
        for (const nodeId of scope.mutableNodeIds) {
          const maximum = await readMaxAttempt(tx, input.flowId, run.workflow_id, nodeId);
          if (maximum === maxNodeAttempt) throw new AuditedRetryError('not_retryable');
          attempts.push([nodeId, maximum]);
        }
        await requireLiveDagClaim(tx, row, input);
        requireDagAssignment(this.dagProfile, input.flowId, input.engineId, run.workflow_id, definitionDigest);
        return { retryId: input.retryId, recoveryRetryScope: { version: AUDITED_RETRY_DAG_SCOPE_VERSION, nodeIds: scope.mutableNodeIds },
          nodeMaxAttempts: Object.fromEntries(attempts) };
      } catch (error) {
        if (error instanceof AuditedRetryScopeError || error instanceof RetryCheckpointInvalid) throw new AuditedRetryError('not_retryable');
        throw error;
      }
    });
  }

  admit(input: AdmitAuditedRetry): Promise<RetryAdmission> {
    return this.admitScope(input, false);
  }

  admitDag(input: AdmitAuditedRetry): Promise<RetryAdmission> {
    return this.admitScope(input, true);
  }

  private async admitScope(input: AdmitAuditedRetry, dag: boolean): Promise<RetryAdmission> {
    checkIdentity(input);
    if (!matches(uuid, input.claimToken) || !matches(id, input.engineId) || !Number.isSafeInteger(input.previousEpoch) || input.previousEpoch < 0
      || input.previousEpoch >= 2_147_483_647 || !matches(sha256, input.definitionDigest) || !matches(id, input.nativeRevision)
      || typeof input.checkpointJson !== 'string' || Buffer.byteLength(input.checkpointJson) > 1024 * 1024
      || (dag && Buffer.from(input.checkpointJson).toString() !== input.checkpointJson)) throw new AuditedRetryError('invalid_request');
    const epoch = input.previousEpoch + 1;
    // The engine must resend its original immutable checkpoint bytes, not reserialize current progress.
    const checkpointDigest = hashBytes(input.checkpointJson);
    const nativeRevisionDigest = hashBytes(input.nativeRevision);
    const leafFingerprint = () => hash([input.previousEpoch, input.checkpointJson, input.definitionDigest, input.nativeRevision]);
    const admission = await this.db.transaction<RetryAdmission | AuditedRetryError>(async tx => {
      const run = await lockRetryRun(tx, input.flowId);
      if (!run) throw new AuditedRetryError('run_not_found');
      const row = verifyRequest(await readLockedRequest(tx, input.retryId), input);
      const admissionScope = { flowId: input.flowId, retryId: input.retryId, targetNodeId: row.node_id, retryEpoch: epoch };
      const assignment = dag
        ? requireDagAssignment(this.dagProfile, input.flowId, input.engineId, run.workflow_id, input.definitionDigest)
        : undefined;
      if (row.admitted_retry_epoch !== null) {
        if (row.claim_engine !== input.engineId || row.claim_token !== input.claimToken) throw new AuditedRetryError('stale_claim');
        if (Number(row.admitted_retry_epoch) !== epoch) throw new AuditedRetryError('identity_conflict');
        if (assignment) {
          const evidence = await readAdmissionEvidence(tx, admissionScope);
          // Use the replay bytes only after proving they are the admitted bytes.
          if (evidence.authority?.definitionDigest !== input.definitionDigest || evidence.checkpointDigest !== checkpointDigest
            || evidence.nativeRevisionDigest !== nativeRevisionDigest
            || !matchesAuditedRetryDagRelease(validateRetryCheckpoint(input.checkpointJson, epoch), assignment)) {
            throw new AuditedRetryError('identity_conflict');
          }
        } else if (row.admission_fingerprint !== leafFingerprint()) {
          throw new AuditedRetryError('identity_conflict');
        }
        // A historical receipt never authorizes launching a driver (even if the lease is still valid).
        return { status: 'already_admitted', retryId: input.retryId, retryEpoch: epoch };
      }
      if (!dag && this.dagProfile?.forFlow(input.flowId)) throw new AuditedRetryError('not_retryable');
      const now = await dbClock(tx);
      if (row.retry_state !== 'claimed' || row.claim_engine !== input.engineId || row.claim_token !== input.claimToken || Number(row.lease_expires_at_ms) <= now) {
        throw new AuditedRetryError('stale_claim');
      }
      if (dag) {
        if (row.status !== 'v2_managed' || row.admission_fingerprint !== null) throw new AuditedRetryError('not_retryable');
        await requireLiveDagClaim(tx, row, input);
      }
      const reject = async (code: 'epoch_conflict' | 'not_retryable' | 'checkpoint_conflict') => {
        changed((await tx.exec(`UPDATE flow_retry_requests SET retry_state='rejected',status='v2_rejected',gmt_modified=?
          WHERE request_id=? AND status='v2_managed' AND claim_token=?`, [tx.dialect.now(), input.retryId, input.claimToken])).affectedRows);
        const event = { flowId: input.flowId, retryId: input.retryId, retryEpoch: null, nodeId: row.node_id, timestamp: now };
        await appendRetryAudit(tx, { ...event, eventType: 'retry_admission_failed', logicalId: 'admission_failed',
          message: 'Retry admission rejected', details: { code, previousEpoch: input.previousEpoch } });
        await appendRetryAudit(tx, { ...event, eventType: 'retry_finished', logicalId: 'finished', message: 'Retry finished without execution',
          details: rejectedRetryDetails(code) });
        return new AuditedRetryError(code);
      };
      if (Number(run.retry_epoch ?? 0) !== input.previousEpoch) return reject('epoch_conflict');
      if (run.status !== 'failed' || run.completed_at === null || await hasResultSaveFailure(tx, input.flowId)) return reject('not_retryable');
      // A competing Web request is a temporary fence, not a terminal rejection of this lease.
      if (await hasOpenWebRetry(tx, input.flowId)) throw new AuditedRetryError('not_retryable');
      let authority: AuditedRetryDagAdmissionAuthority | undefined;
      try {
        // v2 requires a checkpoint prepared for this exact locked run and retry target.
        // Validate only after verifying the active lease, so stale callers cannot close a retry.
        const checkpoint = validateRetryCheckpoint(input.checkpointJson, epoch);
        if (checkpoint.workflowId !== run.workflow_id || checkpoint.recoveryRetryRequestId !== row.request_id
          || checkpoint.recoveryRetryTargetNodeId !== row.node_id) return reject('checkpoint_conflict');
        if (dag) {
          const basis = await dagBasis(this.dagProfile, input.flowId, input.engineId, run.workflow_id, input.definitionDigest, row.node_id);
          authority = buildDagAuthority(basis, checkpoint, input.definitionDigest);
          validateDagAdmissionPreservation(run, input.previousEpoch, row.node_id, checkpoint, authority, basis.assignment);
          // Refuse an invalid admission before writing the parent. Leave room for audit metadata.
          if (Buffer.byteLength(JSON.stringify(authority)) > 65_000) throw new AuditedRetryScopeError('scope_manifest_conflict');
          let allAboveHistory = true;
          for (const binding of authority.initialBindings) {
            if (binding.attempt <= await readMaxAttempt(tx, input.flowId, run.workflow_id, binding.nodeId)) {
              allAboveHistory = false;
              break;
            }
          }
          await requireLiveDagClaim(tx, row, input);
          if (!isDeepStrictEqual(basis.assignment,
            requireDagAssignment(this.dagProfile, input.flowId, input.engineId, run.workflow_id, input.definitionDigest))) {
            throw new AuditedRetryError('not_retryable');
          }
          if (!allAboveHistory) return reject('checkpoint_conflict');
        } else {
          validateLeafAdmission(run, input.previousEpoch, row.node_id, checkpoint, input.definitionDigest);
        }
        if (!await updateRetryCheckpoint(tx, input.flowId, run, epoch, input.checkpointJson)) return reject('checkpoint_conflict');
      } catch (error) {
        if (error instanceof RetryCheckpointInvalid || error instanceof AuditedRetryScopeError) {
          if (dag) await requireLiveDagClaim(tx, row, input);
          return reject('checkpoint_conflict');
        }
        throw error;
      }
      const fingerprint = authority
        ? dagAdmissionFingerprint(admissionScope, input.engineId, checkpointDigest, nativeRevisionDigest, authority)
        : leafFingerprint();
      changed((await tx.exec(`UPDATE flow_retry_requests SET retry_state='admitted',admitted_retry_epoch=?,
        admission_fingerprint=?,gmt_modified=? WHERE request_id=? AND status='v2_managed' AND claim_token=?`,
      [epoch, fingerprint, tx.dialect.now(), input.retryId, input.claimToken])).affectedRows);
      const auditScope = { flowId: input.flowId, retryId: input.retryId, nodeId: row.node_id, timestamp: now };
      const prepared = await appendRetryAudit(tx, { ...auditScope, retryEpoch: null, eventType: 'retry_preparation_confirmed',
        logicalId: 'prepared', message: 'Retry preparation confirmed with its admitted checkpoint',
        details: { previousEpoch: input.previousEpoch, definitionDigest: input.definitionDigest,
          checkpointDigest, ...(authority ? { scopeVersion: AUDITED_RETRY_DAG_SCOPE_VERSION, nativeRevisionDigest } : {}) } });
      if (!prepared.inserted) throw new Error('Retry preparation audit already exists before admission');
      const committed = await appendRetryAudit(tx, { ...auditScope, retryEpoch: epoch,
        eventType: 'retry_admitted', logicalId: 'admitted', message: 'Retry admission committed',
        details: { previousEpoch: input.previousEpoch, definitionDigest: input.definitionDigest,
          ...(authority ? { recoveryRetryScope: authority.recoveryRetryScope, initialBindings: authority.initialBindings } : {}) } });
      if (!committed.inserted) throw new Error('Retry admission audit already exists before admission');
      if (authority) {
        // Apply the same proof required by later writers before returning a receipt.
        const savedRun = await lockRetryRun(tx, input.flowId);
        const saved = await readAdmissionEvidence(tx, admissionScope);
        if (savedRun?.state_json !== input.checkpointJson || savedRun.workflow_id !== run.workflow_id
          || Number(savedRun.retry_epoch) !== epoch || savedRun.status !== 'running' || savedRun.completed_at !== null
          || saved.request.retry_state !== 'admitted' || saved.request.claim_token !== input.claimToken
          || saved.request.admission_fingerprint !== fingerprint) throw new AuditedRetryError('execution_conflict');
      }
      return { status: 'admitted', retryId: input.retryId, retryEpoch: epoch };
    });
    if (admission instanceof AuditedRetryError) throw admission;
    return admission;
  }
}

export type ReadAuditedRetryDagAdmission = RetryRequestIdentity & Readonly<{ targetNodeId: string; retryEpoch: number }>;

async function readAdmissionEvidence(tx: IDatabase, input: ReadAuditedRetryDagAdmission) {
  const request = await readLockedRequest(tx, input.retryId, input.flowId);
  if (!request || request.request_id !== input.retryId || request.flow_id !== input.flowId || request.node_id !== input.targetNodeId
    || request.status !== 'v2_managed' || request.admitted_retry_epoch === null
    || Number(request.admitted_retry_epoch) !== input.retryEpoch) throw new AuditedRetryError('execution_conflict');
  const prepared = await findRetryAuditEvent(tx, { ...input, eventType: 'retry_preparation_confirmed', logicalId: 'prepared' }, true);
  const admitted = await findRetryAuditEvent(tx, { ...input, eventType: 'retry_admitted', logicalId: 'admitted' }, true);
  if (!admitted || admitted.retry_epoch === null || Number(admitted.retry_epoch) !== input.retryEpoch
    || admitted.node_id !== input.targetNodeId || admitted.event_type !== 'retry_admitted'
    || !prepared || prepared.retry_epoch !== null || prepared.node_id !== input.targetNodeId
    || prepared.event_type !== 'retry_preparation_confirmed') throw new AuditedRetryError('execution_conflict');
  let admission: unknown;
  let preparation: unknown;
  try {
    admission = JSON.parse(admitted.event_details_json);
    preparation = JSON.parse(prepared.event_details_json);
  } catch { throw new AuditedRetryError('execution_conflict'); }
  if (!record(admission) || !record(preparation) || admission.previousEpoch !== input.retryEpoch - 1
    || preparation.previousEpoch !== admission.previousEpoch || !matches(sha256, admission.definitionDigest)
    || preparation.definitionDigest !== admission.definitionDigest || !matches(sha256, preparation.checkpointDigest)) {
    throw new AuditedRetryError('execution_conflict');
  }
  const { recoveryRetryScope, initialBindings } = admission;
  const { checkpointDigest, nativeRevisionDigest } = preparation;
  if (!Object.hasOwn(preparation, 'scopeVersion') && !Object.hasOwn(preparation, 'nativeRevisionDigest')
    && !Object.hasOwn(admission, 'recoveryRetryScope') && !Object.hasOwn(admission, 'initialBindings')) {
    if (!matches(sha256, request.admission_fingerprint)) throw new AuditedRetryError('execution_conflict');
    return { request, authority: null, checkpointDigest, nativeRevisionDigest: null };
  }
  if (!matches(dagAdmissionFormat, request.admission_fingerprint) || !matches(id, request.claim_engine)
    || !matches(sha256, nativeRevisionDigest) || preparation.scopeVersion !== AUDITED_RETRY_DAG_SCOPE_VERSION || !record(recoveryRetryScope)
    || Object.keys(recoveryRetryScope).length !== 2 || recoveryRetryScope.version !== AUDITED_RETRY_DAG_SCOPE_VERSION
    || !Array.isArray(recoveryRetryScope.nodeIds) || recoveryRetryScope.nodeIds[0] !== input.targetNodeId
    || !Array.isArray(initialBindings) || initialBindings.length !== recoveryRetryScope.nodeIds.length) {
    throw new AuditedRetryError('execution_conflict');
  }
  const seenNodes = new Set<string>();
  const seenExecutions = new Set<string>();
  const bindings: AuditedRetryDagNodeBinding[] = initialBindings.map((binding: unknown, i) => {
    if (!record(binding) || Object.keys(binding).length !== 4 || !matches(id, binding.nodeId) || seenNodes.has(binding.nodeId)
      || binding.nodeId !== recoveryRetryScope.nodeIds[i] || !matches(uuid, binding.executionId) || seenExecutions.has(binding.executionId)
      || typeof binding.attempt !== 'number' || !Number.isSafeInteger(binding.attempt) || binding.attempt < 1 || binding.attempt > maxNodeAttempt
      || (binding.executorKind !== 'cli-script' && binding.executorKind !== 'embedded-agent' && binding.executorKind !== 'approval')) {
      throw new AuditedRetryError('execution_conflict');
    }
    seenNodes.add(binding.nodeId);
    seenExecutions.add(binding.executionId);
    return { nodeId: binding.nodeId, attempt: binding.attempt, executionId: binding.executionId, executorKind: binding.executorKind };
  });
  const authority: AuditedRetryDagAdmissionAuthority = {
    definitionDigest: admission.definitionDigest,
    recoveryRetryScope: { version: AUDITED_RETRY_DAG_SCOPE_VERSION, nodeIds: bindings.map(binding => binding.nodeId) },
    initialBindings: bindings,
  };
  if (request.admission_fingerprint !== dagAdmissionFingerprint(input, request.claim_engine, checkpointDigest, nativeRevisionDigest, authority)) {
    throw new AuditedRetryError('execution_conflict');
  }
  return { request, authority, checkpointDigest, nativeRevisionDigest };
}

/** Validate the DAG audit projections against the locked request's admission commitment. Null means leaf evidence.
 * Stage and node writers must enforce their own current owner, phase and transition checks. */
export async function readAuditedRetryDagAdmission(tx: IDatabase, input: ReadAuditedRetryDagAdmission & Readonly<{
  /** When available, prove these locked baseline bytes against admission. Omit on terminal replay. */
  admittedCheckpointJson?: string | null;
}>): Promise<AuditedRetryDagAdmissionAuthority | null> {
  const { authority, checkpointDigest } = await readAdmissionEvidence(tx, input);
  const checkpoint = input.admittedCheckpointJson;
  if (authority && checkpoint !== undefined && (checkpoint === null || hashBytes(checkpoint) !== checkpointDigest)) {
    throw new AuditedRetryError('execution_conflict');
  }
  return authority;
}

/** Call under the parent/request locks before a first grant. The persisted initial checkpoint must still match
 * the admitted bytes and independently resolved pinned graph, and the exact-flow DAG profile must be active. */
export async function requireAuditedRetryDagGrantScope(tx: IDatabase, input: ReadAuditedRetryDagAdmission & Readonly<{
  workflowId: string; engineId: string; checkpointJson: string | null;
}>, profile?: AuditedRetryDagProfile): Promise<AuditedRetryDagAdmissionAuthority | null> {
  const { authority, checkpointDigest } = await readAdmissionEvidence(tx, input);
  try {
    const checkpoint = validateRetryCheckpoint(input.checkpointJson, input.retryEpoch);
    if (checkpoint.workflowId !== input.workflowId || checkpoint.recoveryRetryRequestId !== input.retryId
      || checkpoint.recoveryRetryTargetNodeId !== input.targetNodeId) throw new AuditedRetryError('execution_conflict');
    if (!authority) {
      if (Object.hasOwn(checkpoint, 'recoveryRetryScope')) throw new AuditedRetryError('execution_conflict');
      return null;
    }
    if (hashBytes(input.checkpointJson!) !== checkpointDigest) throw new AuditedRetryError('execution_conflict');
    const basis = await dagBasis(profile, input.flowId, input.engineId, input.workflowId, authority.definitionDigest, input.targetNodeId);
    if (!matchesAuditedRetryDagRelease(checkpoint, basis.assignment)
      || !isDeepStrictEqual(buildDagAuthority(basis, checkpoint, authority.definitionDigest), authority)) {
      throw new AuditedRetryError('execution_conflict');
    }
    return authority;
  } catch (error) {
    if (error instanceof AuditedRetryScopeError || error instanceof RetryCheckpointInvalid) throw new AuditedRetryError('execution_conflict');
    throw error;
  }
}
