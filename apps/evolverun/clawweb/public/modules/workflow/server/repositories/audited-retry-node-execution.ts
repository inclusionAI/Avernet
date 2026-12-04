import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { AuditedRetryError, isAuditedRetryFlowId, type AuditedRetryDagProfile } from '../contracts/audited-retry.js';
import {
  isRetryNodeOutcome, type RetryNodeOutcome, type AuditedRetryNodeExecution, type AuthorizeRetryNodeDispatch, type CompleteRetryNode, type GrantRetryExecution,
  type RegisterRetryNode, type RetryExecutionGrant, type RetryNodeCompletion, type RetryNodeDispatchAuthorization, type RetryNodeRegistration, type RetryNodeUnknownOutcome,
} from '../contracts/audited-retry-node.js';
import { readAuditedRetryDagAdmission, requireAuditedRetryDagGrantScope } from './audited-retry-ledger.js';
import { isAuditedApprovalCardCreate, type ApprovalAttempt, type AuditedApprovalStatus, type AuditedApprovalCardCreate, type AuditedRetryApprovalExecution } from '../contracts/audited-retry-approval.js';
import { readOrCreateRetryCard, requireRetryApprovalOutput } from './audited-retry-approval.js';
import { readDagRetryCheckpoint, retryDagDependencyAllows, retryDagMatchedBranch, type RetryDagState } from './audited-retry-scoped-checkpoint.js';
import { lockRetryRun, RetryCheckpointInvalid, validateRetryCheckpoint } from './flow-run-retry-checkpoint.js';
import { appendRetryAudit, findRetryAuditEvent, matchesPersistedRetryObservation, type RetryAuditEvent } from './retry-audit-repository.js';

type OwnerInput = Pick<GrantRetryExecution, 'flowId' | 'retryId' | 'retryEpoch' | 'engineId' | 'executionToken'>;
type RequestRow = {
  request_id: string; flow_id: string; node_id: string; status: string; retry_state: string; admitted_retry_epoch: number | string | null;
  admission_fingerprint: string | null; claim_token: string | null; claim_engine: string | null; audit_next_seq: number | string | null;
};
type OwnerRow = { retry_id: string; token_digest: string };
type Binding = {
  execution_id: string; retry_id: string; node_execution_id: number | string; node_id: string; attempt: number; registration_digest: string;
  completion_digest: string | null;
};
type NodeRow = {
  id: number | string; flow_id: string; workflow_id: string; node_id: string; attempt: number; version: number | string;
  status: string; executor_type: string | null; input_json: string | null; output_json: string | null; error_text: string | null;
  duration_ms: number | string | null; started_at: number | string; completed_at: number | string | null;
};
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const identifier = /^[A-Za-z0-9_.:/-]{1,190}$/;
const signedIntMax = 2_147_483_647;
const matches = (pattern: RegExp, value: unknown): value is string => typeof value === 'string' && pattern.test(value);
const digest = (value: unknown) => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const ownerDigest = (i: OwnerInput) => digest([i.flowId, i.retryId, i.retryEpoch, i.engineId, i.executionToken]);
const invalid = () => new AuditedRetryError('invalid_request');
const ownerConflict = () => new AuditedRetryError('stale_execution_owner');
const executionConflict = () => new AuditedRetryError('execution_conflict');
const currentRead = (db: IDatabase) => db.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
const positiveInt = (value: unknown, max = Number.MAX_SAFE_INTEGER): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value > 0 && value <= max;

function validateOwner(input: OwnerInput): void {
  if (!isAuditedRetryFlowId(input.flowId) || !matches(uuid, input.retryId) || !matches(uuid, input.executionToken)
    || !matches(identifier, input.engineId) || !positiveInt(input.retryEpoch, signedIntMax)) throw invalid();
}
function isNullableText(value: unknown, maxBytes: number): boolean {
  // Reject lone UTF-16 surrogates that do not round-trip to a shared UTF-8 column.
  return value === null || (typeof value === 'string' && Buffer.byteLength(value) <= maxBytes && Buffer.from(value).toString() === value);
}
function isNullableJson(value: unknown): boolean {
  if (value === null) return true;
  if (typeof value !== 'string' || !isNullableText(value, 65_535)) return false;
  try { JSON.parse(value); return true; } catch { return false; }
}
function requiredInt(value: number | string | null | undefined): number {
  const number = Number(value);
  if (!positiveInt(number)) throw new Error('Invalid persisted retry execution integer');
  return number;
}
async function dbClock(tx: IDatabase): Promise<number> {
  const [row] = await tx.query<{ now_ms: number | string }>(`SELECT ${tx.dialect.nowMsSql} AS now_ms`);
  return requiredInt(row?.now_ms);
}
function one(affectedRows: number): void {
  if (affectedRows !== 1) throw new Error('Retry execution write did not affect exactly one row');
}

/** Lock the parent run, then its retry request, then the exact node row. The request lock serializes its side-table writes. */
async function activeRequest(tx: IDatabase, input: OwnerInput, dagProfile?: AuditedRetryDagProfile) {
  const run = await lockRetryRun(tx, input.flowId);
  if (!run) throw new AuditedRetryError('run_not_found');
  const [request] = await tx.query<RequestRow>(`SELECT request_id, flow_id, node_id, status, retry_state, admitted_retry_epoch,
    admission_fingerprint, claim_token, claim_engine, audit_next_seq FROM flow_retry_requests
    WHERE request_id = ?${currentRead(tx)}`, [input.retryId]);
  if (!request || request.flow_id !== input.flowId || request.request_id !== input.retryId) throw new AuditedRetryError('retry_not_found');
  if (run.status !== 'running' || run.completed_at !== null || request.status !== 'v2_managed'
      || request.retry_state !== 'admitted' || !request.admission_fingerprint) throw new AuditedRetryError('not_retryable');
  if (Number(run.retry_epoch) !== input.retryEpoch || Number(request.admitted_retry_epoch) !== input.retryEpoch) {
    throw new AuditedRetryError('epoch_conflict');
  }
  if (request.claim_engine !== input.engineId) throw ownerConflict();
  // Scope comes from the immutable audit, not the checkpoint marker. Parse the DAG
  // for dependency/branch evaluation only after its persisted bytes have been proven.
  const authority = await readAuditedRetryDagAdmission(tx, { ...input, targetNodeId: request.node_id, admittedCheckpointJson: run.state_json });
  let checkpoint: ReturnType<typeof validateRetryCheckpoint>;
  try { checkpoint = validateRetryCheckpoint(run.state_json, input.retryEpoch); }
  catch (error) {
    if (error instanceof RetryCheckpointInvalid) throw executionConflict();
    throw error;
  }
  if (checkpoint.workflowId !== run.workflow_id || checkpoint.recoveryRetryRequestId !== input.retryId
    || checkpoint.recoveryRetryTargetNodeId !== request.node_id) throw executionConflict();
  const assignment = dagProfile?.forFlow(input.flowId);
  if (assignment && (!authority || assignment.workflowId !== run.workflow_id || assignment.engineId !== input.engineId
    || assignment.definitionDigest !== authority.definitionDigest)) throw executionConflict();
  if (!authority) {
    // A marker can only disqualify a leaf; it can never grant DAG authority.
    if (Object.hasOwn(checkpoint, 'recoveryRetryScope')) throw executionConflict();
    return { run: { ...run, dag: undefined }, request };
  }
  const dag = readDagRetryCheckpoint(run.state_json, request.node_id);
  if (!dag || dag.nodes.size !== authority.initialBindings.length || [...dag.nodes.values()].some((node, i) => {
    const planned = authority.initialBindings[i];
    return node.id !== planned.nodeId || node.executionId !== planned.executionId
      || node.attempt !== planned.attempt || node.executor !== planned.executorKind;
  })) throw executionConflict();
  return { run: { ...run, dag }, request };
}
async function readOwner(tx: IDatabase, input: OwnerInput) {
  // The request is already locked; no other operation can insert this owner.
  const [owner] = await tx.query<OwnerRow>('SELECT retry_id, token_digest FROM audited_retry_execution_owners WHERE retry_id = ?', [input.retryId]);
  if (owner && (owner.retry_id !== input.retryId || owner.token_digest !== ownerDigest(input))) throw ownerConflict();
  return owner;
}
async function readBinding(tx: IDatabase, executionId: string): Promise<Binding | undefined> {
  const [binding] = await tx.query<Binding>('SELECT * FROM audited_retry_node_executions WHERE execution_id = ?', [executionId]);
  return binding;
}
async function readNode(tx: IDatabase, binding: Binding, input: OwnerInput, workflowId: string, nodeId: string) {
  const [node] = await tx.query<NodeRow>(`SELECT id, flow_id, workflow_id, node_id, attempt, version, status, executor_type,
    input_json, output_json, error_text, duration_ms, started_at, completed_at FROM node_executions
    WHERE id = ?${currentRead(tx)}`, [binding.node_execution_id]);
  if (!node || requiredInt(node.id) !== requiredInt(binding.node_execution_id) || node.flow_id !== input.flowId
      || node.workflow_id !== workflowId || node.node_id !== nodeId || node.node_id !== binding.node_id || node.attempt !== binding.attempt) {
    throw new Error('Persisted retry execution does not match its bound node');
  }
  return node;
}
const registrationDigest = (nodeId: string, attempt: number, executorType: string | null, inputJson: string | null) =>
  digest([nodeId, attempt, executorType, inputJson]);
const completionDigest = (nodeExecutionId: number, version: number, status: string, outputJson: string | null,
  errorText: string | null, durationMs: number | null) => digest([nodeExecutionId, version, status, outputJson, errorText, durationMs]);
function verifyNodeRegistration(node: NodeRow, fingerprint: string): void {
  if (registrationDigest(node.node_id, node.attempt, node.executor_type, node.input_json) !== fingerprint) {
    throw new Error('Retry node registration no longer matches persisted input');
  }
}
function verifyRunningNode(node: NodeRow, timestamp = requiredInt(node.started_at)): void {
  if (node.status !== 'running' || node.completed_at !== null || requiredInt(node.version) !== 1
      || requiredInt(node.started_at) !== timestamp) throw new Error('Retry node registration did not persist a running row');
}
function verifyNodeCompletion(node: NodeRow, fingerprint: string, timestamp = requiredInt(node.completed_at)): void {
  const duration = node.duration_ms === null ? null : Number(node.duration_ms);
  if (!isRetryNodeOutcome(node.status) || requiredInt(node.version) !== 2 || requiredInt(node.completed_at) !== timestamp
      || completionDigest(requiredInt(node.id), 1, node.status, node.output_json, node.error_text, duration) !== fingerprint) {
    throw new Error('Retry node completion did not persist the expected result');
  }
}
function nodeAudit(input: OwnerInput & { executionId: string }, nodeId: string, nodeExecutionId: number,
  attempt: number, timestamp: number, completion?: { version: number; outcome: CompleteRetryNode['status'] }): RetryAuditEvent {
  return { flowId: input.flowId, retryId: input.retryId, retryEpoch: input.retryEpoch, nodeId, timestamp,
    eventType: completion ? 'retry_node_finished' : 'retry_node_registered', logicalId: input.executionId,
    message: completion ? 'Retry target node result committed' : 'Retry target node execution registered',
    details: { attempt, executionId: input.executionId, nodeExecutionId, ...(completion ?? { version: 1 }) } };
}
async function verifyAudit(tx: IDatabase, event: RetryAuditEvent) {
  const original = await findRetryAuditEvent(tx, event, true);
  if (!original || !matchesPersistedRetryObservation(original, event)) throw new Error('Missing or inconsistent retry execution audit');
  return original;
}
async function appendNewEvidence(tx: IDatabase, event: RetryAuditEvent) {
  const appended = await appendRetryAudit(tx, event);
  if (!appended.inserted) throw new Error('Retry execution evidence exists without its state transition');
  return appended;
}

type RegisteredExecution = Awaited<ReturnType<typeof readRegisteredExecution>>;
async function readRegisteredExecution(tx: IDatabase, input: OwnerInput & { executionId: string }, binding: Binding,
  workflowId: string, nodeId: string) {
  const node = await readNode(tx, binding, input, workflowId, nodeId);
  verifyNodeRegistration(node, binding.registration_digest);
  const registration = nodeAudit(input, nodeId, requiredInt(node.id), binding.attempt, requiredInt(node.started_at));
  const original = await verifyAudit(tx, registration);
  return { node, registration, registrationSeq: requiredInt(original.retry_seq) };
}

async function boundExecution(tx: IDatabase, input: OwnerInput & { executionId: string; nodeExecutionId: number }) {
  const binding = await readBinding(tx, input.executionId);
  if (!binding || binding.execution_id !== input.executionId || binding.retry_id !== input.retryId
    || requiredInt(binding.node_execution_id) !== input.nodeExecutionId) throw executionConflict();
  return binding;
}

async function latestBinding(tx: IDatabase, retryId: string, nodeId: string): Promise<Binding | undefined> {
  const [latest] = await tx.query<Binding>('SELECT * FROM audited_retry_node_executions WHERE retry_id = ? AND node_id = ? ORDER BY attempt DESC LIMIT 1', [retryId, nodeId]);
  return latest;
}

function dispatchAudit(input: OwnerInput, binding: Binding, registered: RegisteredExecution, timestamp: number, sequence: number): RetryAuditEvent {
  return { ...registered.registration, timestamp, eventType: 'retry_dispatch_authorized', message: 'Retry target node dispatch authorized',
    details: { ...registered.registration.details,
      // Bind the exact authorization and its registration without exposing a payload digest or token.
      dispatchFingerprint: digest([ownerDigest(input), binding.registration_digest, registered.registration.timestamp,
        registered.registrationSeq, timestamp, sequence]) } };
}

type DispatchEvidence = { timestamp: number; sequence: number };
async function readDispatchAudit(tx: IDatabase, input: OwnerInput, binding: Binding, registered: RegisteredExecution,
  nextSeq: number, expected?: DispatchEvidence) {
  const { flowId, retryId, logicalId } = registered.registration;
  // Only lock the key when a row must exist; don't gap-lock other retries' append paths.
  const saved = await findRetryAuditEvent(tx, { flowId, retryId, logicalId, eventType: 'retry_dispatch_authorized' }, !!expected);
  if (!saved) return null;
  const timestamp = requiredInt(saved.timestamp);
  const sequence = requiredInt(saved.retry_seq);
  if (timestamp < registered.registration.timestamp || sequence <= registered.registrationSeq || sequence >= nextSeq
    || (expected && (timestamp !== expected.timestamp || sequence !== expected.sequence))
    || !matchesPersistedRetryObservation(saved, dispatchAudit(input, binding, registered, timestamp, sequence))) {
    throw new Error('Inconsistent retry dispatch audit');
  }
  return { timestamp, sequence };
}

/** If a dispatch row is absent, an audit gap could be a lost authorization.
 * Refuse to issue a fresh permission in that case. Other producers may have
 * appended between the registration and dispatch, but may not skip a sequence.
 */
async function verifyDispatchTail(tx: IDatabase, registered: RegisteredExecution, nextSeq: number) {
  const { registration, registrationSeq } = registered;
  const expected = nextSeq - registrationSeq - 1;
  if (expected < 0) throw new Error('Retry dispatch registration is ahead of the audit counter');
  if (expected === 0) return;
  const [tail] = await tx.query<{ entries: number | string }>(`SELECT COUNT(DISTINCT retry_seq) AS entries FROM run_logs
    WHERE flow_id = ? AND retry_id = ? AND retry_seq > ? AND retry_seq < ?`,
  [registration.flowId, registration.retryId, registrationSeq, nextSeq]);
  if (!tail || Number(tail.entries) !== expected) throw new Error('Retry dispatch has an incomplete audit tail');
}

async function requireDispatchAudit(tx: IDatabase, input: OwnerInput, binding: Binding, registered: RegisteredExecution,
  nextSeq: number): Promise<DispatchEvidence> {
  const dispatch = await readDispatchAudit(tx, input, binding, registered, nextSeq);
  if (!dispatch) throw executionConflict();
  return dispatch;
}

async function verifyCompletedAudit(tx: IDatabase, event: RetryAuditEvent, dispatch: DispatchEvidence, nextSeq: number) {
  const saved = await verifyAudit(tx, event);
  const sequence = requiredInt(saved.retry_seq);
  if (event.timestamp < dispatch.timestamp || sequence <= dispatch.sequence || sequence >= nextSeq) {
    throw new Error('Retry node completion does not follow dispatch authorization');
  }
  return sequence;
}

async function verifyLatestBinding(tx: IDatabase, input: OwnerInput & { executionId: string }, nodeId: string) {
  const latest = await latestBinding(tx, input.retryId, nodeId);
  if (!latest || latest.retry_id !== input.retryId || latest.execution_id !== input.executionId) throw executionConflict();
}

function assertBoundNode(run: { dag: ReturnType<typeof readDagRetryCheckpoint> }, request: RequestRow, binding: Binding) {
  const { dag } = run;
  if (!dag) {
    if (binding.node_id !== request.node_id) throw executionConflict();
    return;
  }
  const plan = dag.nodes.get(binding.node_id);
  if (!plan || plan.executionId !== binding.execution_id || plan.attempt !== binding.attempt) throw executionConflict();
}

function verifyBoundExecutor(run: { dag: ReturnType<typeof readDagRetryCheckpoint> }, { node }: RegisteredExecution) {
  if (run.dag && run.dag.nodes.get(node.node_id)?.executor !== node.executor_type) throw executionConflict();
}

async function assertDagRegistration(tx: IDatabase, input: RegisterRetryNode, workflowId: string,
  request: RequestRow, dag: NonNullable<ReturnType<typeof readDagRetryCheckpoint>>) {
  const plan = dag.nodes.get(input.nodeId);
  if (!plan || plan.executionId !== input.executionId || plan.attempt !== input.attempt || plan.executor !== input.executorType) throw executionConflict();
  const outcomes = new Map<string, RetryDagState>();
  for (const scoped of dag.nodes.values()) {
    if (scoped.id === input.nodeId) break;
    if (!retryDagDependencyAllows(scoped, id => dag.nodes.has(id) ? outcomes.get(id) : dag.states.get(id), dag.spec)) {
      outcomes.set(scoped.id, { status: 'skipped', matchedBranchId: null });
      continue;
    }
    const predecessor = await latestBinding(tx, input.retryId, scoped.id);
    if (!predecessor?.completion_digest) throw executionConflict();
    assertBoundNode({ dag }, request, predecessor);
    const priorInput = { ...input, executionId: predecessor.execution_id };
    const registered = await readRegisteredExecution(tx, priorInput, predecessor, workflowId, scoped.id);
    verifyBoundExecutor({ dag }, registered);
    verifyNodeCompletion(registered.node, predecessor.completion_digest);
    const nextSeq = requiredInt(request.audit_next_seq);
    const dispatch = await requireDispatchAudit(tx, priorInput, predecessor, registered, nextSeq);
    const { node } = registered;
    const outcome = node.status;
    if (outcome !== 'succeeded' && outcome !== 'failed') throw executionConflict();
    await verifyCompletedAudit(tx, nodeAudit(priorInput, scoped.id, requiredInt(node.id), scoped.attempt, requiredInt(node.completed_at),
      { version: 2, outcome }), dispatch, nextSeq);
    outcomes.set(scoped.id, { status: outcome, matchedBranchId: retryDagMatchedBranch(dag.spec.get(scoped.id), outcome,
      node.output_json === null ? null : JSON.parse(node.output_json)) });
  }
  if (!retryDagDependencyAllows(plan, id => dag.nodes.has(id) ? outcomes.get(id) : dag.states.get(id), dag.spec)) throw executionConflict();
}

async function verifyExecutionAfterAppend(tx: IDatabase, input: AuthorizeRetryNodeDispatch | CompleteRetryNode,
  binding: Binding, registered: RegisteredExecution, expectedCompletion: string | null, sequence: number) {
  const { run, request } = await activeRequest(tx, input);
  if (run.workflow_id !== registered.node.workflow_id || binding.node_id !== registered.node.node_id
    || requiredInt(request.audit_next_seq) !== sequence + 1 || !await readOwner(tx, input)) {
    throw new Error('Retry execution audit did not persist its request sequence and owner');
  }
  assertBoundNode(run, request, binding);
  await verifyLatestBinding(tx, input, binding.node_id);
  const persisted = await boundExecution(tx, input);
  if (persisted.attempt !== binding.attempt || persisted.registration_digest !== binding.registration_digest
    || persisted.completion_digest !== expectedCompletion) throw new Error('Retry execution audit did not persist its binding');
  const result = await readRegisteredExecution(tx, input, persisted, run.workflow_id, binding.node_id);
  verifyBoundExecutor(run, result);
  if (result.registrationSeq !== registered.registrationSeq || result.registration.timestamp !== registered.registration.timestamp) {
    throw new Error('Retry execution audit changed its registration');
  }
  return { binding: persisted, registered: result, nextSeq: sequence + 1 };
}

function runningAtVersionOne(node: NodeRow): boolean {
  return node.status === 'running' && node.completed_at === null && requiredInt(node.version) === 1;
}
function duplicateKey(error: unknown): boolean {
  const { code, errno } = (error ?? {}) as { code?: string; errno?: number };
  return code === 'SQLITE_CONSTRAINT_PRIMARYKEY' || code === 'SQLITE_CONSTRAINT_UNIQUE' || code === 'ER_DUP_ENTRY' || errno === 1062;
}

/** Persistence only; no legacy write, executor call, or side-effect replay.
 * Construct with the root database, not a transaction connection: its first
 * MySQL snapshot read must happen after locking the parent and retry request.
 */
async function auditedApprovalDecisionEvent(tx: IDatabase, input: CompleteRetryNode, binding: Binding, workflowId: string,
  pinnedNode: unknown, timestamp: number): Promise<RetryAuditEvent> {
  const scope = { flowId: input.flowId, retryId: input.retryId, retryEpoch: input.retryEpoch, executionId: input.executionId,
    nodeId: binding.node_id, attempt: binding.attempt };
  const card = requireRetryApprovalOutput(await readOrCreateRetryCard(tx, scope, workflowId, timestamp, pinnedNode), input.outputJson);
  if (card.resolvedAt > Math.floor(timestamp / 1000)) throw executionConflict();
  return { ...scope, eventType: 'retry_approval_decided', logicalId: scope.executionId, timestamp,
    message: 'Retry approval received an authoritative card decision', details: { cardId: card.cardId, decision: card.status, attempt: binding.attempt } };
}

export class SqlAuditedRetryNodeExecution implements AuditedRetryNodeExecution, AuditedRetryApprovalExecution {
  constructor(private readonly db: IDatabase, private readonly dagProfile?: AuditedRetryDagProfile) {}

  async grant(input: GrantRetryExecution): Promise<RetryExecutionGrant> {
    validateOwner(input);
    if (!matches(uuid, input.claimToken) || input.claimToken === input.executionToken) throw invalid();
    return this.db.transaction(async tx => {
      const { run, request } = await activeRequest(tx, input, this.dagProfile);
      if (request.claim_token !== input.claimToken) throw ownerConflict();
      const owner = await readOwner(tx, input);
      const receipt = { retryId: input.retryId, retryEpoch: input.retryEpoch };
      const evidence = { ...receipt, flowId: input.flowId, nodeId: request.node_id, eventType: 'retry_execution_granted',
        logicalId: 'owner', message: 'Retry execution owner bound', details: {} };
      if (owner) {
        const original = await findRetryAuditEvent(tx, evidence);
        if (!original || !matchesPersistedRetryObservation(original, { ...evidence, timestamp: requiredInt(original.timestamp) })) {
          throw new Error('Missing or inconsistent retry owner audit');
        }
        return { ...receipt, status: 'already_granted' };
      }
      if (run.dag) {
        const authority = await requireAuditedRetryDagGrantScope(tx, { ...input, targetNodeId: request.node_id,
          workflowId: run.workflow_id, checkpointJson: run.state_json }, this.dagProfile);
        if (!authority) throw executionConflict();
      }
      // Admission already consumed the live preparation lease. Granting requires
      // the original claim credential AND a still-current persisted admission.
      // Expiry in the gap after admission neither permits takeover nor strands the owner.
      const now = await dbClock(tx);
      one((await tx.exec('INSERT INTO audited_retry_execution_owners (retry_id,token_digest) VALUES (?,?)',
        [input.retryId, ownerDigest(input)])).affectedRows);
      await appendNewEvidence(tx, { ...evidence, timestamp: now });
      if (run.dag) await activeRequest(tx, input, this.dagProfile);
      return { ...receipt, status: 'granted' };
    });
  }

  async registerNode(input: RegisterRetryNode): Promise<RetryNodeRegistration> {
    validateOwner(input);
    if (!matches(uuid, input.executionId) || !matches(identifier, input.nodeId) || !positiveInt(input.attempt, signedIntMax)
      || (input.executorType !== null && !matches(identifier, input.executorType)) || !isNullableJson(input.inputJson)) throw invalid();
    const fingerprint = registrationDigest(input.nodeId, input.attempt, input.executorType, input.inputJson);
    const receipt = { retryId: input.retryId, retryEpoch: input.retryEpoch, executionId: input.executionId, version: 1 as const };
    return this.db.transaction(async tx => {
      const { run, request } = await activeRequest(tx, input, this.dagProfile);
      if (!await readOwner(tx, input)) throw ownerConflict();
      const { dag } = run;
      if (!dag && (request.node_id !== input.nodeId || input.executorType !== 'cli-script')) throw executionConflict();
      if (dag) await assertDagRegistration(tx, input, run.workflow_id, request, dag);
      const binding = await readBinding(tx, input.executionId);
      if (binding) {
        if (binding.execution_id !== input.executionId || binding.retry_id !== input.retryId || binding.registration_digest !== fingerprint
            || binding.attempt !== input.attempt || binding.node_id !== input.nodeId) throw executionConflict();
        const node = await readNode(tx, binding, input, run.workflow_id, input.nodeId);
        verifyNodeRegistration(node, fingerprint);
        if (binding.completion_digest === null) verifyRunningNode(node);
        else verifyNodeCompletion(node, binding.completion_digest);
        const nodeExecutionId = requiredInt(node.id);
        await verifyAudit(tx, nodeAudit(input, input.nodeId, nodeExecutionId, input.attempt, requiredInt(node.started_at)));
        return { ...receipt, status: 'already_registered', nodeExecutionId };
      }
      const prior = await latestBinding(tx, input.retryId, input.nodeId);
      if (prior) {
        if (dag) throw executionConflict();
        if (prior.retry_id !== input.retryId || input.attempt <= prior.attempt || !prior.completion_digest) throw executionConflict();
        const priorInput = { ...input, executionId: prior.execution_id };
        const registered = await readRegisteredExecution(tx, priorInput, prior, run.workflow_id, request.node_id);
        const previousNode = registered.node;
        if (previousNode.status !== 'failed' || previousNode.completed_at === null || requiredInt(previousNode.version) !== 2) {
          throw executionConflict();
        }
        verifyNodeCompletion(previousNode, prior.completion_digest);
        const nextSeq = requiredInt(request.audit_next_seq);
        const dispatch = await requireDispatchAudit(tx, priorInput, prior, registered, nextSeq);
        await verifyCompletedAudit(tx, nodeAudit(priorInput, input.nodeId, requiredInt(previousNode.id),
          prior.attempt, requiredInt(previousNode.completed_at), { version: 2, outcome: 'failed' }), dispatch, nextSeq);
      }
      const now = await dbClock(tx);
      const stamp = tx.dialect.now();
      const inserted = await tx.exec(`INSERT INTO node_executions
        (flow_id,workflow_id,node_id,executor_type,status,attempt,input_json,version,started_at,gmt_create,gmt_modified)
        VALUES (?,?,?,?,'running',?,?,1,?,?,?)`, [input.flowId, run.workflow_id, input.nodeId, input.executorType,
        input.attempt, input.inputJson, now, stamp, stamp]);
      one(inserted.affectedRows);
      const nodeExecutionId = requiredInt(inserted.insertId);
      const newBinding = { execution_id: input.executionId, retry_id: input.retryId, node_execution_id: nodeExecutionId,
        node_id: input.nodeId, attempt: input.attempt, registration_digest: fingerprint, completion_digest: null };
      const node = await readNode(tx, newBinding, input, run.workflow_id, input.nodeId);
      verifyNodeRegistration(node, fingerprint);
      verifyRunningNode(node, now);
      try {
        one((await tx.exec(`INSERT INTO audited_retry_node_executions
          (execution_id,retry_id,node_execution_id,node_id,attempt,registration_digest) VALUES (?,?,?,?,?,?)`,
        [input.executionId, input.retryId, nodeExecutionId, input.nodeId, input.attempt, fingerprint])).affectedRows);
      } catch (error) {
        if (duplicateKey(error)) throw executionConflict(); // Also rolls back the node insert.
        throw error;
      }
      await appendNewEvidence(tx, nodeAudit(input, input.nodeId, nodeExecutionId, input.attempt, now));
      if (dag) await activeRequest(tx, input, this.dagProfile);
      return { ...receipt, status: 'registered', nodeExecutionId };
    });
  }

  async authorizeDispatch(input: AuthorizeRetryNodeDispatch): Promise<RetryNodeDispatchAuthorization> {
    validateOwner(input);
    if (!matches(uuid, input.executionId) || !positiveInt(input.nodeExecutionId) || input.expectedVersion !== 1) throw invalid();
    const receipt = { retryId: input.retryId, retryEpoch: input.retryEpoch, executionId: input.executionId,
      nodeExecutionId: input.nodeExecutionId, version: 1 as const };
    return this.db.transaction(async tx => {
      const { run, request } = await activeRequest(tx, input, this.dagProfile);
      if (!await readOwner(tx, input)) throw ownerConflict();
      const binding = await boundExecution(tx, input);
      assertBoundNode(run, request, binding);
      const registered = await readRegisteredExecution(tx, input, binding, run.workflow_id, binding.node_id);
      verifyBoundExecutor(run, registered);
      const nextSeq = requiredInt(request.audit_next_seq);
      const original = await readDispatchAudit(tx, input, binding, registered, nextSeq);
      const { node } = registered;
      if (binding.completion_digest !== null) {
        // Only a historical acknowledgement is possible after completion. Never create a missing dispatch retroactively.
        if (!original) throw executionConflict();
        verifyNodeCompletion(node, binding.completion_digest);
        await verifyCompletedAudit(tx, nodeAudit(input, binding.node_id, input.nodeExecutionId, binding.attempt,
          requiredInt(node.completed_at), { version: 2, outcome: node.status as RetryNodeOutcome }), original, nextSeq);
        return { ...receipt, status: 'already_authorized' };
      }
      if (!runningAtVersionOne(node)) throw executionConflict();
      await verifyLatestBinding(tx, input, binding.node_id);
      if (await findRetryAuditEvent(tx, { ...registered.registration, eventType: 'retry_node_finished' })) {
        throw new Error('Retry dispatch found orphaned completion evidence');
      }
      if (original) return { ...receipt, status: 'already_authorized' };
      // Do not issue a new permit for a row staged by an older v2 leaf writer.
      if (!run.dag && node.executor_type !== 'cli-script') throw executionConflict();
      await verifyDispatchTail(tx, registered, nextSeq);

      const timestamp = await dbClock(tx);
      if (timestamp < registered.registration.timestamp) throw new Error('Retry dispatch clock precedes node registration');
      const evidence = dispatchAudit(input, binding, registered, timestamp, nextSeq);
      const appended = await appendNewEvidence(tx, evidence);
      const persisted = await verifyExecutionAfterAppend(tx, input, binding, registered, null, appended.retrySeq);
      verifyRunningNode(persisted.registered.node, registered.registration.timestamp);
      if (appended.retrySeq !== nextSeq || !await readDispatchAudit(tx, input, persisted.binding, persisted.registered,
        persisted.nextSeq, { timestamp, sequence: appended.retrySeq })) throw new Error('Retry dispatch authorization did not persist its audit');
      return { ...receipt, status: 'dispatch_authorized' };
    });
  }

  async recordUnknownOutcome(input: AuthorizeRetryNodeDispatch): Promise<RetryNodeUnknownOutcome> {
    validateOwner(input);
    if (!matches(uuid, input.executionId) || !positiveInt(input.nodeExecutionId) || input.expectedVersion !== 1) throw invalid();
    const receipt = { retryId: input.retryId, retryEpoch: input.retryEpoch, executionId: input.executionId,
      nodeExecutionId: input.nodeExecutionId, version: 1 as const };
    return this.db.transaction(async tx => {
      const { run, request } = await activeRequest(tx, input, this.dagProfile);
      if (!await readOwner(tx, input)) throw ownerConflict();
      const binding = await boundExecution(tx, input);
      assertBoundNode(run, request, binding);
      const registered = await readRegisteredExecution(tx, input, binding, run.workflow_id, binding.node_id);
      verifyBoundExecutor(run, registered);
      const nextSeq = requiredInt(request.audit_next_seq);
      const dispatch = await requireDispatchAudit(tx, input, binding, registered, nextSeq);
      const { node } = registered;
      const event = (timestamp: number): RetryAuditEvent => ({ ...registered.registration, timestamp,
        eventType: 'retry_dispatch_outcome_unknown', message: 'Retry dispatch outcome needs reconciliation',
        details: { ...registered.registration.details, dispatchSeq: dispatch.sequence, reason: 'dispatch_result_unconfirmed' } });
      const verifyUnknown = async (afterSeq: number, expectedSeq?: number, expectedTime?: number) => {
        const saved = await findRetryAuditEvent(tx, event(0), !!expectedSeq);
        if (!saved) return null;
        const timestamp = requiredInt(saved.timestamp);
        const sequence = requiredInt(saved.retry_seq);
        if (timestamp < dispatch.timestamp || sequence <= dispatch.sequence || sequence >= afterSeq
          || (expectedSeq !== undefined && sequence !== expectedSeq) || (expectedTime !== undefined && timestamp !== expectedTime)
          || !matchesPersistedRetryObservation(saved, event(timestamp))) throw new Error('Inconsistent retry uncertainty audit');
        return sequence;
      };
      if (binding.completion_digest !== null) {
        verifyNodeCompletion(node, binding.completion_digest);
        const terminalSeq = await verifyCompletedAudit(tx, nodeAudit(input, binding.node_id, input.nodeExecutionId, binding.attempt,
          requiredInt(node.completed_at), { version: 2, outcome: node.status as RetryNodeOutcome }), dispatch, nextSeq);
        if (!await verifyUnknown(terminalSeq)) throw executionConflict();
        return { ...receipt, status: 'already_recorded' };
      }
      if (!runningAtVersionOne(node)) throw executionConflict();
      await verifyLatestBinding(tx, input, binding.node_id);
      if (await findRetryAuditEvent(tx, { ...registered.registration, eventType: 'retry_node_finished' })) {
        throw new Error('Retry uncertainty found orphaned completion evidence');
      }
      if (await verifyUnknown(nextSeq)) return { ...receipt, status: 'already_recorded' };
      await verifyDispatchTail(tx, registered, nextSeq);
      const timestamp = await dbClock(tx);
      if (timestamp < dispatch.timestamp) throw new Error('Retry uncertainty clock precedes dispatch authorization');
      const appended = await appendNewEvidence(tx, event(timestamp));
      const persisted = await verifyExecutionAfterAppend(tx, input, binding, registered, null, appended.retrySeq);
      verifyRunningNode(persisted.registered.node, registered.registration.timestamp);
      const authorization = await readDispatchAudit(tx, input, persisted.binding, persisted.registered, persisted.nextSeq, dispatch);
      if (!authorization || appended.retrySeq !== nextSeq || !await verifyUnknown(persisted.nextSeq, nextSeq, timestamp)) {
        throw new Error('Retry uncertainty did not persist its audit');
      }
      return { ...receipt, status: 'outcome_unknown_recorded' };
    });
  }

  async approvalCard(input: ApprovalAttempt, card?: AuditedApprovalCardCreate): Promise<AuditedApprovalStatus | null> {
    validateOwner(input);
    if (!matches(uuid, input.executionId) || !positiveInt(input.nodeExecutionId) || input.expectedVersion !== 1
      || (card !== undefined && !isAuditedApprovalCardCreate(card))) throw invalid();
    return this.db.transaction(async tx => {
      const { run, request } = await activeRequest(tx, input);
      if (!await readOwner(tx, input)) throw ownerConflict();
      const binding = await boundExecution(tx, input);
      if (!run.dag) throw executionConflict();
      assertBoundNode(run, request, binding);
      const registered = await readRegisteredExecution(tx, input, binding, run.workflow_id, binding.node_id);
      if (registered.node.executor_type !== 'approval') throw executionConflict();
      verifyBoundExecutor(run, registered);
      await requireDispatchAudit(tx, input, binding, registered, requiredInt(request.audit_next_seq));
      if (card && (!runningAtVersionOne(registered.node) || binding.completion_digest !== null)) throw executionConflict();
      if (card) await verifyLatestBinding(tx, input, binding.node_id);
      return readOrCreateRetryCard(tx, { flowId: input.flowId, retryId: input.retryId, retryEpoch: input.retryEpoch,
        executionId: input.executionId, nodeId: binding.node_id, attempt: binding.attempt }, run.workflow_id, await dbClock(tx),
        run.dag.spec.get(binding.node_id), input, card);
    });
  }

  async completeNode(input: CompleteRetryNode): Promise<RetryNodeCompletion> {
    validateOwner(input);
    if (!matches(uuid, input.executionId) || !positiveInt(input.nodeExecutionId) || !positiveInt(input.expectedVersion, signedIntMax - 1)
      || !isRetryNodeOutcome(input.status) || !isNullableJson(input.outputJson) || !isNullableText(input.errorText, 4000)
      || (input.durationMs !== null && (!Number.isSafeInteger(input.durationMs) || input.durationMs < 0))) throw invalid();
    const fingerprint = completionDigest(input.nodeExecutionId, input.expectedVersion, input.status, input.outputJson, input.errorText, input.durationMs);
    const version = input.expectedVersion + 1;
    const receipt = { retryId: input.retryId, retryEpoch: input.retryEpoch, executionId: input.executionId,
      nodeExecutionId: input.nodeExecutionId, version, outcome: input.status };
    return this.db.transaction(async tx => {
      const { run, request } = await activeRequest(tx, input);
      if (!await readOwner(tx, input)) throw ownerConflict();
      const binding = await boundExecution(tx, input);
      assertBoundNode(run, request, binding);
      const registered = await readRegisteredExecution(tx, input, binding, run.workflow_id, binding.node_id);
      verifyBoundExecutor(run, registered);
      const { node } = registered;
      if (input.status === 'skipped' && run.dag) throw executionConflict();
      const isAuditedApproval = node.executor_type === 'approval' && !!run.dag;
      const pinnedApproval = run.dag?.spec.get(binding.node_id);
      const nextSeq = requiredInt(request.audit_next_seq);
      const event = (timestamp: number) => nodeAudit(input, binding.node_id, input.nodeExecutionId, binding.attempt,
        timestamp, { version, outcome: input.status });
      if (binding.completion_digest !== null) {
        if (binding.completion_digest !== fingerprint) throw executionConflict();
        verifyNodeCompletion(node, fingerprint);
        const dispatch = await requireDispatchAudit(tx, input, binding, registered, nextSeq);
        const completedAt = requiredInt(node.completed_at);
        const completionSeq = await verifyCompletedAudit(tx, event(completedAt), dispatch, nextSeq);
        if (isAuditedApproval) {
          const approval = await verifyAudit(tx, await auditedApprovalDecisionEvent(tx, input, binding, run.workflow_id, pinnedApproval, completedAt));
          if (requiredInt(approval.retry_seq) !== completionSeq - 1 || requiredInt(approval.retry_seq) <= dispatch.sequence) throw executionConflict();
        }
        return { ...receipt, status: 'already_completed' };
      }
      if (input.expectedVersion !== 1 || !runningAtVersionOne(node)) throw executionConflict();
      await verifyLatestBinding(tx, input, binding.node_id);
      const dispatch = await requireDispatchAudit(tx, input, binding, registered, nextSeq);
      const now = await dbClock(tx);
      if (now < dispatch.timestamp) throw new Error('Retry completion clock precedes dispatch authorization');
      if (isAuditedApproval) await appendNewEvidence(tx, await auditedApprovalDecisionEvent(tx, input, binding, run.workflow_id, pinnedApproval, now));
      const update = await tx.exec(`UPDATE node_executions SET status=?,output_json=?,error_text=?,duration_ms=?,
        completed_at=?,version=version+1,gmt_modified=? WHERE id=? AND status='running' AND completed_at IS NULL AND version=?`,
      [input.status, input.outputJson, input.errorText, input.durationMs, now, tx.dialect.now(), input.nodeExecutionId, input.expectedVersion]);
      if (update.affectedRows === 0) throw executionConflict();
      one(update.affectedRows);
      one((await tx.exec(`UPDATE audited_retry_node_executions SET completion_digest=?
        WHERE execution_id=? AND retry_id=? AND node_execution_id=? AND completion_digest IS NULL`,
      [fingerprint, input.executionId, input.retryId, input.nodeExecutionId])).affectedRows);
      const appended = await appendNewEvidence(tx, event(now));
      const expectedCompletionSequence = nextSeq + (isAuditedApproval ? 1 : 0);
      const persisted = await verifyExecutionAfterAppend(tx, input, binding, registered, fingerprint, appended.retrySeq);
      verifyNodeCompletion(persisted.registered.node, fingerprint, now);
      const persistedDispatch = await readDispatchAudit(tx, input, persisted.binding, persisted.registered, persisted.nextSeq,
        dispatch);
      if (isAuditedApproval) {
        const approval = await verifyAudit(tx, await auditedApprovalDecisionEvent(tx, input, persisted.binding, run.workflow_id, pinnedApproval, now));
        if (requiredInt(approval.retry_seq) !== nextSeq) throw executionConflict();
      }
      if (!persistedDispatch || appended.retrySeq !== expectedCompletionSequence
        || await verifyCompletedAudit(tx, event(now), persistedDispatch, persisted.nextSeq) !== appended.retrySeq) {
        throw new Error('Retry node completion did not persist its audit');
      }
      return { ...receipt, status: 'completed' };
    });
  }
}
