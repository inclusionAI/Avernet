import { Buffer } from 'node:buffer';
import { createHash } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { unchangedWorkflowLaunch } from '../contracts/workflow-launch.js';
import { syncReadyForFlow } from './approval-ready-write.js';
import {
  AUDITED_RETRY_ABORT_TYPE, AUDITED_RETRY_FINISH_TYPE, isAuditedRetryAbortInput, isAuditedRetryFinishInput, isExecutedRetryOutcome,
  projectAuditedRetryDagWorkflowData,
  type AbortAuditedRetry, type AbortedAuditedRetry, type AuditedRetryCloseout, type ExecutedRetryOutcome,
  type FinishAuditedRetry, type FinishedAuditedRetry,
} from '../contracts/audited-retry-closeout.js';
import { AuditedRetryError, type AuditedRetryDagAdmissionAuthority, type RetryRequestIdentity } from '../contracts/audited-retry.js';
import { readAuditedRetryDagAdmission } from './audited-retry-ledger.js';
import { readDagRetryCheckpoint, retryDagDependencyAllows, retryDagMatchedBranch, type RetryDagState } from './audited-retry-scoped-checkpoint.js';
import { RetryCheckpointInvalid, validateRetryCheckpoint } from './flow-run-retry-checkpoint.js';
import { appendRetryAudit, findRetryAuditEvent, matchesPersistedRetryObservation, type RetryAuditEvent } from './retry-audit-repository.js';

type DbInt = number | string;
type Run = {
  flow_id: string; workflow_id: string; retry_epoch: DbInt | null; status: string; completed_at: DbInt | null;
  state_json: string | null; params_json: string | null; node_count: DbInt; started_at: DbInt;
  current_phase: string | null; result_json: string | null; succeeded_count: DbInt; failed_count: DbInt;
  total_duration_ms: DbInt | null; total_token_usage: DbInt | null;
};
type Request = {
  request_id: string; flow_id: string; node_id: string; status: string; retry_state: string;
  admitted_retry_epoch: DbInt | null; admission_fingerprint: string | null; claim_engine: string | null;
  request_fingerprint: string | null; claim_token: string | null; lease_expires_at_ms: DbInt | null; audit_next_seq: DbInt | null;
};
type Binding = {
  retry_id: string; execution_id: string; node_execution_id: DbInt; attempt: DbInt;
  completion_digest: string | null;
};
type Node = {
  id: DbInt; flow_id: string; workflow_id: string; node_id: string; attempt: DbInt; version: DbInt;
  status: string; completed_at: DbInt | null; output_json: string | null; error_text: string | null; duration_ms: DbInt | null;
};
type JsonObject = Record<string, unknown>;
const object = (value: unknown): value is JsonObject => value !== null && typeof value === 'object' && !Array.isArray(value);
const digest = (values: unknown[]) => createHash('sha256').update(JSON.stringify(values)).digest('hex');
const lock = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
const checkpointConflict = () => new AuditedRetryError('checkpoint_conflict');
const executionConflict = () => new AuditedRetryError('execution_conflict');
const notRetryable = () => new AuditedRetryError('not_retryable');
const terminalNodes = new Set(['succeeded', 'skipped', 'failed', 'rejected']);

function uint(value: unknown, min = 0): number {
  const result = typeof value === 'string' && /^(0|[1-9][0-9]*)$/.test(value) ? Number(value) : value;
  if (typeof result !== 'number' || !Number.isSafeInteger(result) || result < min) throw new Error('Invalid persisted retry closeout integer');
  return result;
}
const nullableUint = (value: DbInt | null) => value === null ? null : uint(value);
function one(affectedRows: number) {
  if (affectedRows !== 1) throw new Error('Retry closeout write did not affect exactly one row');
}

async function readRun(tx: IDatabase, flowId: string): Promise<Run> {
  const exact = tx.dialect.driver === 'mysql2' ? 'BINARY flow_id = BINARY ?' : 'flow_id COLLATE BINARY = ?';
  const [run] = await tx.query<Run>(`SELECT flow_id, workflow_id, retry_epoch, status, completed_at, state_json, params_json,
    node_count, started_at, current_phase, result_json, succeeded_count, failed_count, total_duration_ms, total_token_usage
    FROM flow_runs WHERE flow_id = ? AND ${exact}${lock(tx)}`, [flowId, flowId]);
  if (!run || run.flow_id !== flowId) throw new AuditedRetryError('run_not_found');
  return run;
}

async function readRequest(tx: IDatabase, input: RetryRequestIdentity): Promise<Request> {
  const [request] = await tx.query<Request>(`SELECT request_id, flow_id, node_id, status, retry_state, admitted_retry_epoch,
    admission_fingerprint, claim_engine, request_fingerprint, claim_token, lease_expires_at_ms, audit_next_seq FROM flow_retry_requests WHERE request_id = ?${lock(tx)}`, [input.retryId]);
  if (!request || request.request_id !== input.retryId || request.flow_id !== input.flowId) throw new AuditedRetryError('retry_not_found');
  return request;
}

async function verifyOwner(tx: IDatabase, input: FinishAuditedRetry, run: Run, request: Request): Promise<string> {
  if (request.status !== 'v2_managed' || !request.admission_fingerprint) throw notRetryable();
  if (nullableUint(run.retry_epoch) !== input.retryEpoch || nullableUint(request.admitted_retry_epoch) !== input.retryEpoch) {
    throw new AuditedRetryError('epoch_conflict');
  }
  // Keep the original v2 execution-owner digest byte-for-byte compatible with the grant writer.
  const ownerDigest = digest([input.flowId, input.retryId, input.retryEpoch, input.engineId, input.executionToken]);
  const [owner] = await tx.query<{ retry_id: string; token_digest: string }>(
    `SELECT retry_id, token_digest FROM audited_retry_execution_owners WHERE retry_id = ?${lock(tx)}`, [input.retryId]);
  if (request.claim_engine !== input.engineId || owner?.retry_id !== input.retryId || owner.token_digest !== ownerDigest) {
    throw new AuditedRetryError('stale_execution_owner');
  }
  return ownerDigest;
}

async function verifyCompletedNode(tx: IDatabase, input: FinishAuditedRetry, run: Run, nodeId: string) {
  // Read the latest binding *even if still running*. An older completed attempt cannot settle it.
  const [binding] = await tx.query<Binding>(`SELECT retry_id, execution_id, node_execution_id, attempt, completion_digest
    FROM audited_retry_node_executions WHERE retry_id = ? AND node_id = ? ORDER BY attempt DESC LIMIT 1${lock(tx)}`, [input.retryId, nodeId]);
  if (!binding || binding.retry_id !== input.retryId || binding.execution_id !== input.executionId || !binding.completion_digest) {
    throw executionConflict();
  }
  const nodeExecutionId = uint(binding.node_execution_id, 1);
  const attempt = uint(binding.attempt, 1);
  const [node] = await tx.query<Node>(`SELECT id, flow_id, workflow_id, node_id, attempt, version, status, completed_at,
    output_json, error_text, duration_ms FROM node_executions WHERE id = ?${lock(tx)}`, [nodeExecutionId]);
  if (!node || uint(node.id, 1) !== nodeExecutionId || node.flow_id !== input.flowId || node.workflow_id !== run.workflow_id
    || node.node_id !== nodeId || uint(node.attempt, 1) !== attempt || uint(node.version, 1) !== 2 || node.completed_at === null) {
    throw new Error('Inconsistent bound target completion');
  }
  // A skipped target does not demonstrate that it ran. Await a dedicated protocol for other outcomes.
  if (!isExecutedRetryOutcome(node.status)) throw executionConflict();
  const completionDigest = digest([nodeExecutionId, 1, node.status, node.output_json, node.error_text, nullableUint(node.duration_ms)]);
  if (binding.completion_digest !== completionDigest) throw new Error('Inconsistent bound target completion digest');
  const event: RetryAuditEvent = {
    flowId: input.flowId, retryId: input.retryId, retryEpoch: input.retryEpoch, nodeId,
    eventType: 'retry_node_finished', logicalId: input.executionId, timestamp: uint(node.completed_at, 1),
    message: 'Retry target node result committed',
    details: { attempt, executionId: input.executionId, nodeExecutionId, version: 2, outcome: node.status },
  };
  const original = await findRetryAuditEvent(tx, event, true);
  if (!original || !matchesPersistedRetryObservation(original, event)) throw new Error('Missing or inconsistent target completion audit');
  return { node, nodeExecutionId, targetNodeOutcome: node.status, completionDigest, completedAtMs: event.timestamp, seq: uint(original.retry_seq, 1) };
}

async function verifyDagSettlement(tx: IDatabase, input: FinishAuditedRetry, run: Run, request: Request, final: JsonObject,
  authority: AuditedRetryDagAdmissionAuthority | null, terminalSequence?: number, terminalTime?: number) {
  const dag = readDagRetryCheckpoint(run.state_json, request.node_id);
  if (!dag && !authority) {
    if (Object.hasOwn(final, 'recoveryRetryScope')) throw checkpointConflict();
    return undefined;
  }
  if (!dag || !authority || !isDeepStrictEqual([...dag.nodes.values()].map(plan => ({
    nodeId: plan.id, attempt: plan.attempt, executionId: plan.executionId, executorKind: plan.executor,
  })), authority.initialBindings)) throw executionConflict();
  if (!isDeepStrictEqual(final.recoveryRetryScope, authority.recoveryRetryScope) || !object(final.nodeStates)) throw checkpointConflict();
  const outcomes = new Map<string, RetryDagState>();
  const fingerprints: unknown[] = [];
  const skips: { nodeId: string; executionId: string }[] = [];
  const completions = new Map<string, { status: ExecutedRetryOutcome; output: unknown }>();
  let completedAtMs = 0;
  let lastExecutionSeq = 0;
  for (const plan of dag.nodes.values()) {
    const state = final.nodeStates[plan.id];
    if (!object(state) || state.executionId !== plan.executionId || state.attempts !== plan.attempt) throw checkpointConflict();
    const skipEvent = (timestamp: number): RetryAuditEvent => ({ flowId: input.flowId, retryId: input.retryId,
      retryEpoch: input.retryEpoch, nodeId: plan.id, eventType: 'retry_node_skipped', logicalId: plan.executionId,
      message: 'Retry node did not dispatch because its dependencies did not satisfy its trigger', timestamp,
      details: { executionId: plan.executionId, attempt: plan.attempt, reason: 'dependency_trigger_unsatisfied' } });
    const actualSkip = await findRetryAuditEvent(tx, skipEvent(0));
    if (!retryDagDependencyAllows(plan, id => dag.nodes.has(id) ? outcomes.get(id) : dag.states.get(id), dag.spec)) {
      if (plan.id === request.node_id || state.status !== 'skipped' || Object.hasOwn(state, 'result')
        || state.error != null || state.matchedBranchId != null || Object.hasOwn(state, 'completedAt')) throw checkpointConflict();
      const bindings = await tx.query('SELECT 1 FROM audited_retry_node_executions WHERE retry_id = ? AND node_id = ? LIMIT 1', [input.retryId, plan.id]);
      if (bindings.length) throw executionConflict();
      if (terminalSequence === undefined) {
        if (actualSkip) throw executionConflict();
        skips.push({ nodeId: plan.id, executionId: plan.executionId });
      } else if (!actualSkip || !matchesPersistedRetryObservation(actualSkip, skipEvent(terminalTime!))
        || uint(actualSkip.retry_seq, 1) >= terminalSequence) throw executionConflict();
      outcomes.set(plan.id, { status: 'skipped', matchedBranchId: null });
      fingerprints.push([plan.id, 'skipped']);
      continue;
    }
    if (actualSkip) throw executionConflict();
    const result = await verifyCompletedNode(tx, { ...input, executionId: plan.executionId }, run, plan.id);
    const { node, seq } = result;
    const output: unknown = node.output_json === null ? null : JSON.parse(node.output_json);
    const dispatch = await findRetryAuditEvent(tx, { ...input, eventType: 'retry_dispatch_authorized', logicalId: plan.executionId });
    if (!dispatch || dispatch.node_id !== plan.id || Number(dispatch.retry_epoch) !== input.retryEpoch
      || uint(dispatch.retry_seq, 1) <= lastExecutionSeq || uint(dispatch.retry_seq, 1) >= seq
      || uint(dispatch.timestamp, 1) > result.completedAtMs || (terminalSequence !== undefined && seq >= terminalSequence)
      || uint(node.attempt, 1) !== plan.attempt || state.status !== node.status
      || !isDeepStrictEqual(state.result ?? null, output)
      || (state.error ?? null) !== node.error_text) throw checkpointConflict();
    const spec = dag.spec.get(plan.id);
    const matchedBranchId = retryDagMatchedBranch(spec, node.status, output);
    // Mind's completion timestamp is from its local journal; the Web timestamp is
    // the later database commit. They need not be equal.
    if ((state.matchedBranchId ?? null) !== matchedBranchId || (Object.hasOwn(state, 'completedAt')
      && (typeof state.completedAt !== 'number' || !Number.isSafeInteger(state.completedAt) || state.completedAt < 1))) throw checkpointConflict();
    completions.set(plan.id, { status: result.targetNodeOutcome, output });
    completedAtMs = Math.max(completedAtMs, result.completedAtMs);
    lastExecutionSeq = seq;
    outcomes.set(plan.id, { status: node.status, matchedBranchId });
    fingerprints.push([plan.id, 'executed', plan.executionId, result.completionDigest, seq]);
  }
  return { completedAtMs, fingerprints, skips, scope: dag.nodes, completions };
}

function parseCheckpoint(json: string | null, input: FinishAuditedRetry, run: Run, request: Request): JsonObject {
  const state = validateRetryCheckpoint(json, input.retryEpoch);
  if (state.workflowId !== run.workflow_id || state.recoveryRetryRequestId !== input.retryId
    || state.recoveryRetryTargetNodeId !== request.node_id) throw checkpointConflict();
  return state;
}

function terminalSummary(state: JsonObject, input: FinishAuditedRetry, run: Run, nodeId: string, targetOutcome: ExecutedRetryOutcome) {
  if (!Array.isArray(state.activeNodes) || state.activeNodes.length !== 0 || !object(state.nodeStates)
    || !Object.hasOwn(state.nodeStates, nodeId) || Object.keys(state.nodeStates).length < uint(run.node_count)) throw checkpointConflict();
  let succeededCount = 0;
  let failedCount = 0;
  let hasFailure = false;
  for (const [id, node] of Object.entries(state.nodeStates)) {
    if (!object(node) || typeof node.status !== 'string' || !terminalNodes.has(node.status)
      || (id === nodeId && node.status !== targetOutcome)) throw checkpointConflict();
    if (node.status === 'succeeded' || node.status === 'skipped') succeededCount++;
    else {
      hasFailure = true;
      if (node.status === 'failed') failedCount++;
    }
  }
  if (input.outcome !== (hasFailure ? 'failed' : 'succeeded')) throw checkpointConflict();
  const phase = state.currentPhase;
  if (phase != null && (typeof phase !== 'string' || phase.length > 255 || Buffer.from(phase).toString() !== phase)) throw checkpointConflict();
  return { succeededCount, failedCount, phase: typeof phase === 'string' ? phase : null };
}

/** Compare to the locked admitted checkpoint, never to a roster supplied only at finish. */
function validateCoverage(prior: JsonObject, final: JsonObject, target: string): void {
  const before = prior.nodeStates;
  const after = final.nodeStates;
  if (!object(before) || !Object.hasOwn(before, target) || !object(after)) throw checkpointConflict();
  const roster = new Set(Object.keys(before));
  // Frozen workflow nodes must not disappear, even if an incomplete node map was admitted.
  const snapshot = prior.workflowSnapshot;
  if (!unchangedWorkflowLaunch(prior, final) || !isDeepStrictEqual(snapshot, final.workflowSnapshot) || !isDeepStrictEqual(prior.workflowPin, final.workflowPin)) {
    throw checkpointConflict();
  }
  if (snapshot !== undefined) {
    if (!object(snapshot) || !Array.isArray(snapshot.nodes)) throw checkpointConflict();
    for (const node of snapshot.nodes) {
      if (!object(node) || typeof node.id !== 'string' || !node.id) throw checkpointConflict();
      roster.add(node.id);
    }
  }
  if (Object.keys(after).length !== roster.size || [...roster].some(id => !Object.hasOwn(after, id))) throw checkpointConflict();
  // Nodes already settled and not reset by admission carry their existing outcome forward.
  for (const [id, node] of Object.entries(before)) {
    if (id === target || !object(node) || typeof node.status !== 'string' || !terminalNodes.has(node.status)) continue;
    const saved = after[id];
    if (!object(saved) || saved.status !== node.status) throw checkpointConflict();
  }
  // This target-execution slice cannot settle managed children or confirm fanout side effects.
  for (const state of [prior, final]) {
    if (['_fanoutIdentity', '_fanoutRevision'].some(key => Object.hasOwn(state, key))
      || (Object.hasOwn(state, 'subworkflowFanouts') && (!object(state.subworkflowFanouts) || Object.keys(state.subworkflowFanouts).length !== 0))) {
      throw checkpointConflict();
    }
  }
  if (!isDeepStrictEqual(prior.fanoutOrigin, final.fanoutOrigin) || prior.retryStartedAtMs !== final.retryStartedAtMs) throw checkpointConflict();
}

const dagFinishChanges = new Set(['nodeStates', 'currentPhase', 'businessStatus', 'activeNodes', 'workflowData']);
const dagNodeFinishChanges = new Set(['status', 'result', 'error', 'completedAt', 'matchedBranchId']);
const except = (value: JsonObject, keys: ReadonlySet<string>) => Object.fromEntries(Object.entries(value).filter(([key]) => !keys.has(key)));

/** The baseline is the locked, digest-verified initial checkpoint, not the caller's final projection. */
function validateDagPreservation(prior: JsonObject, final: JsonObject, flowId: string,
  dag: NonNullable<Awaited<ReturnType<typeof verifyDagSettlement>>>): void {
  if (!isDeepStrictEqual(except(prior, dagFinishChanges), except(final, dagFinishChanges))
    || !object(prior.nodeStates) || !object(final.nodeStates)
    || (Object.hasOwn(final, 'businessStatus') && typeof final.businessStatus !== 'string')) throw checkpointConflict();
  for (const [id, before] of Object.entries(prior.nodeStates)) {
    const after = final.nodeStates[id];
    if (!object(before) || !object(after)) throw checkpointConflict();
    if (!dag.scope.has(id)) {
      if (!isDeepStrictEqual(before, after)) throw checkpointConflict();
    } else if (!dag.completions.has(id)) {
      if (!isDeepStrictEqual({ ...before, status: 'skipped' }, after)) throw checkpointConflict();
    } else if (!isDeepStrictEqual(except(before, dagNodeFinishChanges), except(after, dagNodeFinishChanges))) throw checkpointConflict();
  }
  const expected = projectAuditedRetryDagWorkflowData(prior, final, flowId, dag.scope.keys(), dag.completions);
  if (!(prior.workflowData === undefined && final.workflowData === undefined && Object.keys(expected).length === 0)
    && !isDeepStrictEqual(final.workflowData, expected)) throw checkpointConflict();
}

function mirrorParams(paramsJson: string | null, prior: JsonObject, final: JsonObject, finalJson: string): string | null {
  if (paramsJson === null) return null;
  const params: unknown = JSON.parse(paramsJson);
  if (!object(params)) throw new Error('Invalid saved retry params');
  if (!Object.hasOwn(params, '_clawmind_state')) return paramsJson;
  const embedded = params._clawmind_state;
  if (!isDeepStrictEqual(typeof embedded === 'string' ? JSON.parse(embedded) : embedded, prior)) {
    throw new Error('Saved retry checkpoint mirrors disagree');
  }
  params._clawmind_state = typeof embedded === 'string' ? finalJson : final;
  return JSON.stringify(params);
}

// Bind the authoritative settlement projection to the immutable event, including the embedded mirror if present.
function settlementDigest(run: Run): string {
  return digest([run.flow_id, run.workflow_id, nullableUint(run.retry_epoch), run.status, nullableUint(run.completed_at),
    run.state_json, run.params_json, uint(run.node_count), uint(run.started_at), run.current_phase, run.result_json,
    uint(run.succeeded_count), uint(run.failed_count), nullableUint(run.total_duration_ms), nullableUint(run.total_token_usage)]);
}

async function closeoutClock(tx: IDatabase): Promise<number> {
  const [clock] = await tx.query<{ now_ms: DbInt }>(`SELECT ${tx.dialect.nowMsSql} AS now_ms`);
  return uint(clock?.now_ms, 1);
}

async function requireNoExecution(tx: IDatabase, scope: RetryRequestIdentity): Promise<void> {
  // The parent + request locks serialize all legitimate grant and node writers.
  // Also block on orphaned evidence: absence of a side-table row alone is not proof.
  const owner = await tx.query('SELECT 1 FROM audited_retry_execution_owners WHERE retry_id = ?', [scope.retryId]);
  const bindings = await tx.query('SELECT 1 FROM audited_retry_node_executions WHERE retry_id = ? LIMIT 1', [scope.retryId]);
  const evidence = await tx.query(`SELECT 1 FROM run_logs WHERE flow_id = ? AND retry_id = ?
    AND event_type IN ('retry_execution_granted','retry_node_registered','retry_node_finished') LIMIT 1`, [scope.flowId, scope.retryId]);
  if (owner.length || bindings.length || evidence.length) throw executionConflict();
}

function verifyAbortClaim(input: AbortAuditedRetry, request: Request): void {
  if (input.claimToken === null) {
    if (request.claim_token !== null || request.claim_engine !== null || request.lease_expires_at_ms !== null) {
      throw new AuditedRetryError('stale_claim');
    }
  } else if (request.claim_token !== input.claimToken || request.claim_engine !== input.engineId || request.lease_expires_at_ms === null) {
    throw new AuditedRetryError('stale_claim');
  }
}

function abortRequestDigest(request: Request) {
  return digest([request.flow_id, request.request_id, request.node_id, request.status, request.retry_state,
    nullableUint(request.admitted_retry_epoch), request.request_fingerprint, request.admission_fingerprint,
    request.claim_engine, request.claim_token, nullableUint(request.lease_expires_at_ms)]);
}

/** Dormant persistence only. No executor, legacy fallback, observer or external cancellation side effects. */
export class SqlAuditedRetryCloseout implements AuditedRetryCloseout {
  constructor(private readonly db: IDatabase) {}

  async finish(input: FinishAuditedRetry): Promise<FinishedAuditedRetry> {
    if (!isAuditedRetryFinishInput(input)) throw new AuditedRetryError('invalid_request');
    return this.db.transaction(async tx => {
      const run = await readRun(tx, input.flowId);
      const request = await readRequest(tx, input);
      const ownerDigest = await verifyOwner(tx, input, run, request);
      const receipt = { retryId: input.retryId, retryEpoch: input.retryEpoch, outcome: input.outcome };
      const key = { flowId: input.flowId, retryId: input.retryId, eventType: 'retry_finished', logicalId: 'finished' };
      const original = await findRetryAuditEvent(tx, key);
      const live = request.retry_state === 'admitted' && run.status === 'running' && run.completed_at === null;
      const terminal = isExecutedRetryOutcome(request.retry_state) && isExecutedRetryOutcome(run.status) && run.completed_at !== null;
      if (!live && !terminal) throw notRetryable();
      if (live && original) throw new Error('Terminal retry audit exists without its state transition');

      const fingerprint = digest([AUDITED_RETRY_FINISH_TYPE, ownerDigest, input.executionId, input.checkpointJson, input.outcome]);
      if (terminal) {
        if (!original) throw new Error('Missing terminal retry audit');
        const details: unknown = JSON.parse(original.event_details_json);
        if (!object(details) || typeof details.closeoutFingerprint !== 'string') throw new Error('Invalid terminal retry audit');
        if (details.closeoutFingerprint !== fingerprint) throw executionConflict();
      }
      const target = await verifyCompletedNode(tx, input, run, request.node_id);
      let final: JsonObject;
      try { final = parseCheckpoint(input.checkpointJson, input, run, request); }
      catch (error) { if (error instanceof RetryCheckpointInvalid) throw checkpointConflict(); throw error; }
      const authority = await readAuditedRetryDagAdmission(tx, { ...input, targetNodeId: request.node_id,
        ...(live && { admittedCheckpointJson: run.state_json }) });
      const dag = await verifyDagSettlement(tx, input, run, request, final, authority,
        original ? uint(original.retry_seq, 1) : undefined, original ? uint(original.timestamp, 1) : undefined);
      const latestCompletedAt = Math.max(target.completedAtMs, dag?.completedAtMs ?? 0);
      const scopeDigests = dag ? [dag.fingerprints] : [];
      const event = (timestamp: number, settled: Run): RetryAuditEvent => ({
        ...key, retryEpoch: input.retryEpoch, nodeId: request.node_id, timestamp, message: 'Executed retry closeout committed',
        details: { retryOutcome: input.outcome, workflowOutcome: input.outcome, targetNodeOutcome: target.targetNodeOutcome,
          executionId: input.executionId, nodeExecutionId: target.nodeExecutionId, closeoutFingerprint: fingerprint,
          settlementFingerprint: digest([timestamp, settlementDigest(settled), request.admission_fingerprint, target.completionDigest, ...scopeDigests]) },
      });
      const verifyTerminal = (settled: Run, settledRequest: Request, timestamp: number) => {
        if (settled.retry_epoch === null || uint(settled.retry_epoch, 1) !== input.retryEpoch
          || settled.workflow_id !== run.workflow_id || settled.status !== input.outcome
          || settled.state_json !== input.checkpointJson || nullableUint(settled.completed_at) !== Math.floor(timestamp / 1000)
          || settledRequest.status !== 'v2_managed' || settledRequest.retry_state !== input.outcome
          || settledRequest.node_id !== request.node_id || settledRequest.claim_engine !== input.engineId
          || settledRequest.admission_fingerprint !== request.admission_fingerprint
          || nullableUint(settledRequest.admitted_retry_epoch) !== input.retryEpoch || timestamp < latestCompletedAt) {
          throw new Error('Inconsistent authoritative retry settlement');
        }
      };
      if (original) {
        const timestamp = uint(original.timestamp, 1);
        verifyTerminal(run, request, timestamp);
        if (!matchesPersistedRetryObservation(original, event(timestamp, run)) || uint(request.audit_next_seq, 1) <= uint(original.retry_seq, 1)) throw new Error('Inconsistent terminal retry audit');
        return { ...receipt, status: 'already_finished' };
      }

      const prior = parseCheckpoint(run.state_json, input, run, request);
      validateCoverage(prior, final, request.node_id);
      if (dag) validateDagPreservation(prior, final, input.flowId, dag);
      const summary = terminalSummary(final, input, run, request.node_id, target.targetNodeOutcome);
      const now = await closeoutClock(tx);
      if (now < latestCompletedAt) throw new Error('Retry closeout clock precedes target completion');
      const completedAt = Math.floor(now / 1000);
      const anchor = prior.retryStartedAtMs;
      const duration = typeof anchor === 'number' && Number.isSafeInteger(anchor) && anchor > 0 && anchor <= now ? now - anchor : null;
      // Never carry the previous attempt's result, duration or usage forward as the new outcome.
      const resultJson = JSON.stringify({ status: input.outcome, flowId: input.flowId, workflowId: run.workflow_id,
        phase: summary.phase, durationMs: duration });
      const paramsJson = mirrorParams(run.params_json, prior, final, input.checkpointJson);
      const stamp = tx.dialect.now();
      const expected: Run = { ...run, status: input.outcome, completed_at: completedAt, state_json: input.checkpointJson,
        params_json: paramsJson, current_phase: summary.phase, result_json: resultJson, succeeded_count: summary.succeededCount,
        failed_count: summary.failedCount, total_duration_ms: duration, total_token_usage: null };
      one((await tx.exec(`UPDATE flow_runs SET status=?, completed_at=?, state_json=?, params_json=?, current_phase=?, result_json=?,
        succeeded_count=?, failed_count=?, total_duration_ms=?, total_token_usage=NULL, gmt_modified=?
        WHERE flow_id=? AND retry_epoch=? AND status='running' AND completed_at IS NULL`,
      [input.outcome, completedAt, input.checkpointJson, paramsJson, summary.phase, resultJson, summary.succeededCount,
        summary.failedCount, duration, stamp, input.flowId, input.retryEpoch])).affectedRows);
      await syncReadyForFlow(tx, input.flowId);
      one((await tx.exec(`UPDATE flow_retry_requests SET retry_state=?, gmt_modified=?
        WHERE request_id=? AND flow_id=? AND status='v2_managed' AND retry_state='admitted' AND admitted_retry_epoch=?`,
      [input.outcome, stamp, input.retryId, input.flowId, input.retryEpoch])).affectedRows);
      for (const skipped of dag?.skips ?? []) {
        const { nodeId, executionId } = skipped;
        const appended = await appendRetryAudit(tx, { flowId: input.flowId, retryId: input.retryId, retryEpoch: input.retryEpoch,
          nodeId, timestamp: now, eventType: 'retry_node_skipped', logicalId: executionId,
          message: 'Retry node did not dispatch because its dependencies did not satisfy its trigger',
          details: { executionId, attempt: dag!.scope.get(nodeId)!.attempt, reason: 'dependency_trigger_unsatisfied' } });
        if (!appended.inserted) throw new Error('Retry node skip audit already exists');
      }
      const evidence = event(now, expected);
      const appended = await appendRetryAudit(tx, evidence);
      if (!appended.inserted) throw new Error('Terminal retry audit already exists');

      const saved = await readRun(tx, input.flowId);
      const savedRequest = await readRequest(tx, input);
      verifyTerminal(saved, savedRequest, now);
      if (settlementDigest(saved) !== settlementDigest(expected)) throw new Error('Retry closeout did not persist the expected run summary');
      if (dag) {
        const savedAuthority = await readAuditedRetryDagAdmission(tx, { ...input, targetNodeId: request.node_id,
          admittedCheckpointJson: run.state_json });
        if (!isDeepStrictEqual(savedAuthority, authority)) throw executionConflict();
        const rechecked = await verifyDagSettlement(tx, input, saved, savedRequest, final, savedAuthority, appended.retrySeq, now);
        if (!rechecked || !isDeepStrictEqual(rechecked.fingerprints, dag.fingerprints)) throw executionConflict();
      }
      const persisted = await findRetryAuditEvent(tx, key, true);
      if (!persisted || !matchesPersistedRetryObservation(persisted, evidence) || uint(persisted.retry_seq, 1) !== appended.retrySeq
        || uint(savedRequest.audit_next_seq, 1) !== appended.retrySeq + 1) throw new Error('Retry closeout did not persist its audit');
      return { ...receipt, status: 'finished' };
    });
  }

  async abort(input: AbortAuditedRetry): Promise<AbortedAuditedRetry> {
    if (!isAuditedRetryAbortInput(input)) throw new AuditedRetryError('invalid_request');
    return this.db.transaction(async tx => {
      const run = await readRun(tx, input.flowId);
      const request = await readRequest(tx, input);
      if (!request.request_fingerprint || !['v2_managed', 'v2_rejected'].includes(request.status)) throw notRetryable();
      const admitted = input.retryEpoch !== null;
      if (nullableUint(request.admitted_retry_epoch) !== input.retryEpoch
        || (admitted && nullableUint(run.retry_epoch) !== input.retryEpoch)) throw new AuditedRetryError('epoch_conflict');
      if (admitted !== !!request.admission_fingerprint) throw new Error('Inconsistent retry admission at abort');
      verifyAbortClaim(input, request);
      await requireNoExecution(tx, input);

      const receipt = { retryId: input.retryId, retryEpoch: input.retryEpoch, outcome: input.outcome };
      const key = { flowId: input.flowId, retryId: input.retryId, eventType: 'retry_finished', logicalId: 'finished' };
      const original = await findRetryAuditEvent(tx, key);
      // Pre-admission relinquishes only this request's fence; it never edits the failed parent.
      const requestStatus = admitted ? 'v2_managed' : 'v2_rejected';
      const fingerprint = digest([AUDITED_RETRY_ABORT_TYPE, input.flowId, input.retryId, input.retryEpoch,
        input.engineId, input.claimToken, input.outcome, input.errorCode]);
      const event = (timestamp: number, settled: Run, savedRequest: Request): RetryAuditEvent => ({
        ...key, retryEpoch: input.retryEpoch, nodeId: request.node_id, timestamp,
        message: 'Retry finished without execution', details: {
          retryOutcome: input.outcome, targetNodeOutcome: 'not_started', workflowOutcome: admitted ? 'cancelled' : 'not_started',
          ...(input.outcome === 'failed' && { failureStage: 'prepare', errorCode: input.errorCode }),
          abortFingerprint: fingerprint, settlementFingerprint: digest([timestamp, settlementDigest(settled), abortRequestDigest(savedRequest)]),
        },
      });
      const failureEvent = (timestamp: number): RetryAuditEvent => ({
        ...key, retryEpoch: null, nodeId: request.node_id, timestamp,
        eventType: 'retry_preparation_aborted', logicalId: 'prepare-aborted', message: 'Retry preparation failed before execution',
        details: { failureStage: 'prepare', errorCode: input.errorCode },
      });
      const verifyPreparationFailure = async (timestamp: number, terminalSequence: number) => {
        if (input.outcome !== 'failed') return;
        const event = failureEvent(timestamp);
        const saved = await findRetryAuditEvent(tx, event, true);
        if (!saved || !matchesPersistedRetryObservation(saved, event) || uint(saved.retry_seq, 1) + 1 !== terminalSequence) {
          throw new Error('Inconsistent retry preparation failure audit');
        }
      };
      const live = admitted ? request.retry_state === 'admitted' && run.status === 'running' && run.completed_at === null
        : ['received', 'claimed'].includes(request.retry_state) && run.status === 'failed' && run.completed_at !== null;
      if (original) {
        if (live) throw new Error('Terminal retry audit exists without its abort transition');
        const details: unknown = JSON.parse(original.event_details_json);
        if (!object(details) || details.abortFingerprint !== fingerprint) throw executionConflict();
        const timestamp = uint(original.timestamp, 1);
        if (request.status !== requestStatus || request.retry_state !== input.outcome
          || (admitted ? run.status !== 'cancelled' || nullableUint(run.completed_at) !== Math.floor(timestamp / 1000)
            : run.status !== 'failed' || run.completed_at === null)
          || !matchesPersistedRetryObservation(original, event(timestamp, run, request))
          || uint(request.audit_next_seq, 1) <= uint(original.retry_seq, 1)) throw new Error('Inconsistent authoritative retry abort');
        await verifyPreparationFailure(timestamp, uint(original.retry_seq, 1));
        return { ...receipt, status: 'already_aborted' };
      }
      if (request.status !== 'v2_managed' || !live) throw notRetryable();
      if (!admitted && ((request.retry_state === 'received') !== (input.claimToken === null))) throw new AuditedRetryError('stale_claim');
      const now = await closeoutClock(tx);
      if (!admitted && request.retry_state === 'claimed' && uint(request.lease_expires_at_ms, 1) <= now) {
        throw new AuditedRetryError('stale_claim');
      }
      const stamp = tx.dialect.now();
      let expectedRun = run;
      if (admitted) {
        const completedAt = Math.floor(now / 1000);
        const resultJson = JSON.stringify({ aborted: true, reason: 'Audited retry cancelled before execution', abortedAt: completedAt });
        expectedRun = { ...run, status: 'cancelled', completed_at: completedAt, result_json: resultJson };
        one((await tx.exec(`UPDATE flow_runs SET status='cancelled', completed_at=?, result_json=?, gmt_modified=?
          WHERE flow_id=? AND retry_epoch=? AND status='running' AND completed_at IS NULL`,
        [completedAt, resultJson, stamp, input.flowId, input.retryEpoch])).affectedRows);
        await syncReadyForFlow(tx, input.flowId);
      }
      const expectedRequest = { ...request, status: requestStatus, retry_state: input.outcome };
      one((await tx.exec(`UPDATE flow_retry_requests SET status=?, retry_state=?, gmt_modified=?
        WHERE request_id=? AND flow_id=? AND status='v2_managed' AND retry_state=?`,
      [requestStatus, input.outcome, stamp, input.retryId, input.flowId, request.retry_state])).affectedRows);
      if (input.outcome === 'failed' && !(await appendRetryAudit(tx, failureEvent(now))).inserted) {
        throw new Error('Retry preparation failure audit already exists before abort');
      }
      const evidence = event(now, expectedRun, expectedRequest);
      const appended = await appendRetryAudit(tx, evidence);
      if (!appended.inserted) throw new Error('Terminal retry audit already exists');
      const savedRun = await readRun(tx, input.flowId);
      const savedRequest = await readRequest(tx, input);
      const persisted = await findRetryAuditEvent(tx, key, true);
      if (settlementDigest(savedRun) !== settlementDigest(expectedRun) || abortRequestDigest(savedRequest) !== abortRequestDigest(expectedRequest)
        || !persisted || !matchesPersistedRetryObservation(persisted, evidence) || uint(persisted.retry_seq, 1) !== appended.retrySeq
        || uint(savedRequest.audit_next_seq, 1) !== appended.retrySeq + 1) throw new Error('Retry abort did not persist the expected settlement');
      await requireNoExecution(tx, input);
      await verifyPreparationFailure(now, appended.retrySeq);
      return { ...receipt, status: 'aborted' };
    });
  }
}
