import { Buffer } from 'node:buffer';
import { AuditedRetryError, isAuditedRetryFlowId, type RetryRequestIdentity } from './audited-retry.js';
import type { RetryExecutionScope } from './audited-retry-node.js';

export const AUDITED_RETRY_FINISH_TYPE = 'audited-retry.finish.v2';
export const AUDITED_RETRY_ABORT_TYPE = 'audited-retry.abort.v2';
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const engineId = /^[A-Za-z0-9_.:/-]{1,190}$/;
const matches = (pattern: RegExp, value: unknown) => typeof value === 'string' && pattern.test(value);
const isEpoch = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value)
  && value > 0 && value <= 2_147_483_647;
export type ExecutedRetryOutcome = 'succeeded' | 'failed';

/** Service API: an independently authorized engine submits its immutable terminal checkpoint. */
export type FinishAuditedRetry = RetryExecutionScope & Readonly<{
  engineId: string;
  executionToken: string;
  /** The latest bound target execution UUID, not the node row's primary key. */
  executionId: string;
  /** Serialized checkpoint for this workflow/retry/target/epoch. activeNodes is
   * empty and nodeStates covers the admitted roster with only succeeded,
   * failed, skipped or rejected states. The target must match its verified
   * succeeded/failed result. DAG retries preserve the admitted inputs, attribution,
   * kept node objects and retained metadata; executed results and rendered workflow
   * outputs must match the server's evidence. Replays must send the original bytes. */
  checkpointJson: string;
  outcome: ExecutedRetryOutcome;
}>;
export type FinishedAuditedRetry = Pick<RetryExecutionScope, 'retryId' | 'retryEpoch'> & {
  status: 'finished' | 'already_finished';
  outcome: ExecutedRetryOutcome;
};

export type RetryPreparationError = 'pack_unavailable' | 'pack_incompatible' | 'checkpoint_invalid'
  | 'native_cas_conflict' | 'prepare_unavailable';
const preparationErrors = new Set<unknown>(['pack_unavailable', 'pack_incompatible', 'checkpoint_invalid', 'native_cas_conflict', 'prepare_unavailable']);

/** No-execution cancellation, or an explicit preparation failure before admission. */
export type AbortAuditedRetry = RetryRequestIdentity & Readonly<{
  engineId: string;
  /** Null before admission; otherwise the exact current admitted epoch. */
  retryEpoch: number | null;
  /** Null only before the first claim; an unadmitted claimed retry requires its live lease for a first abort. */
  claimToken: string | null;
}> & (Readonly<{ outcome: 'cancelled'; errorCode: null }> | Readonly<{ outcome: 'failed'; errorCode: RetryPreparationError }>);
export type AbortedAuditedRetry = Pick<AbortAuditedRetry, 'retryId' | 'retryEpoch' | 'outcome'> & {
  status: 'aborted' | 'already_aborted';
};

export interface AuditedRetryCloseout {
  /** Atomically settle the run and v2 request and emit one retry_finished. No cancellation or dispatch. */
  finish(input: FinishAuditedRetry): Promise<FinishedAuditedRetry>;
  /** An admitted retry can only be cancelled before any execution owner or binding exists. */
  abort(input: AbortAuditedRetry): Promise<AbortedAuditedRetry>;
}

export function isExecutedRetryOutcome(value: unknown): value is ExecutedRetryOutcome {
  return value === 'succeeded' || value === 'failed';
}

/** Shared envelope validation for the delivery boundary and direct repository callers. */
export function isAuditedRetryFinishInput(input: Record<keyof FinishAuditedRetry, unknown>): input is FinishAuditedRetry {
  return isAuditedRetryFlowId(input.flowId) && matches(uuid, input.retryId) && matches(uuid, input.executionToken)
    && matches(uuid, input.executionId) && matches(engineId, input.engineId) && isEpoch(input.retryEpoch) && isExecutedRetryOutcome(input.outcome)
    && typeof input.checkpointJson === 'string' && Buffer.byteLength(input.checkpointJson) <= 1024 * 1024
    && Buffer.from(input.checkpointJson).toString() === input.checkpointJson;
}

export function isAuditedRetryAbortInput(input: Record<keyof AbortAuditedRetry, unknown>): input is AbortAuditedRetry {
  return isAuditedRetryFlowId(input.flowId) && matches(uuid, input.retryId) && matches(engineId, input.engineId)
    && (input.claimToken === null || matches(uuid, input.claimToken))
    && (input.retryEpoch === null || (isEpoch(input.retryEpoch) && input.claimToken !== null))
    && (input.outcome === 'cancelled' ? input.errorCode === null
      : input.outcome === 'failed' && input.retryEpoch === null && preparationErrors.has(input.errorCode));
}

type JsonObject = Record<string, unknown>;
const object = (value: unknown): value is JsonObject => !!value && typeof value === 'object' && !Array.isArray(value);
const wrappedPath = /^\{\{([\w.@-]+(?:\.[\w.@-]+|\[\d+\])*)\}\}$/u;
const embeddedPath = /\{\{([\w.@-]+(?:\.[\w.@-]+|\[\d+\])*)\}\}/gu;
const forbiddenPath = new Set(['__proto__', 'prototype', 'constructor']);
const outputConflict = () => new AuditedRetryError('checkpoint_conflict');

function lookupPath(value: unknown, path: string) {
  for (const segment of path.replace(/\[(\d+)\]/g, '.$1').split('.')) {
    if (value === null || typeof value !== 'object' || !Object.hasOwn(value, segment)) return { found: false, value: undefined };
    value = (value as JsonObject)[segment];
  }
  return { found: true, value };
}
const templateString = (value: unknown) => value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);

function nodeOutputs(nodeStates: JsonObject): JsonObject {
  const values: [string, unknown][] = [];
  for (const [id, state] of Object.entries(nodeStates)) {
    if (!object(state)) throw outputConflict();
    if (state.llmEvaluation) {
      if (state.result && !object(state.result)) throw outputConflict();
      values.push([id, { ...(object(state.result) ? state.result : {}), llmEvaluation: state.llmEvaluation }]);
    } else if (state.result) values.push([id, state.result]);
  }
  return Object.fromEntries(values);
}

/** Match the static owner-side saveAs resolver. Host-only sources (e.g. user
 * and sessionKey) cannot be attested by the server and must fail closed. */
function applyVerifiedSaveAs(workflowData: JsonObject, saveAs: unknown, source: JsonObject, immutable: WeakSet<object>) {
  if (!object(saveAs)) throw outputConflict();
  for (const [dest, template] of Object.entries(saveAs)) {
    const [root, ...segments] = dest.split('.');
    if (root !== 'workflowData' || !segments.length || segments.some(key => !key.trim() || forbiddenPath.has(key))
      || typeof template !== 'string') throw outputConflict();
    const lookup = (path: string) => {
      const [sourceRoot, ...parts] = path.replace(/\[(\d+)\]/g, '.$1').split('.');
      if (!Object.hasOwn(source, sourceRoot) || parts.some(part => forbiddenPath.has(part))) throw outputConflict();
      return lookupPath(source, path).value;
    };
    const wrapped = wrappedPath.exec(template);
    const value = wrapped ? lookup(wrapped[1]!) : template.replace(embeddedPath, (_match, path: string) => templateString(lookup(path)));
    let parent = workflowData;
    for (const key of segments.slice(0, -1)) {
      const next = parent[key];
      if (Object.hasOwn(parent, key) && object(next)) parent = next;
      else {
        if (immutable.has(parent)) throw outputConflict();
        parent = parent[key] = {};
      }
    }
    // A template can alias a retained input or verified result into workflowData.
    // Do not allow a later destination to mutate the evidence through that alias.
    if (immutable.has(parent)) throw outputConflict();
    parent[segments[segments.length - 1]!] = value;
  }
}

function renderOutputs(snapshot: JsonObject, nodeStates: JsonObject, nodes: readonly JsonObject[],
  prior: JsonObject, final: JsonObject, workflowData: JsonObject): void {
  // Mind derives these fields from the last successful node in pinned roster order.
  const lastSucceeded = [...nodes].reverse().find(node => (nodeStates[String(node.id)] as JsonObject).status === 'succeeded');
  const phase = { currentPhase: lastSucceeded ? lastSucceeded.phase : 'P1', businessStatus: lastSucceeded?.businessStatus ?? 'INIT' };
  const computed = final.currentPhase === phase.currentPhase && final.businessStatus === phase.businessStatus;
  const retained = final.currentPhase === prior.currentPhase && final.businessStatus === prior.businessStatus;
  // Older writers may retain both admitted phase fields, but may not invent a
  // third projection or use the retained fields in place of computed outputs.
  if (!computed && !retained) throw outputConflict();
  const specs = snapshot.outputs;
  if (specs == null) return;
  if (!object(specs)) throw outputConflict();
  if (!Object.keys(specs).length) return;
  const { params, input, actionOutputs, flowHooks } = prior;
  const context = { ...phase, params, input: input ?? { params, files: [], digest: 'legacy', digestShort: 'legacy' },
    workflowData, actionOutputs, flowHooks, nodeOutput: nodeOutputs(nodeStates) };
  const warnings: string[] = [];
  const lookup = (name: string, path: string) => {
    const root = path.split(/[.\[]/, 1)[0]!;
    if ((root === 'currentPhase' || root === 'businessStatus') && final[root] !== phase[root]) throw outputConflict();
    const result = lookupPath(context, path);
    if (!result.found) warnings.push(`outputs.${name}: source path "${path}" is missing`);
    return result;
  };
  const values: [string, unknown][] = [];
  for (const [name, spec] of Object.entries(specs)) {
    if (name === '__proto__' || !object(spec) || typeof spec.from !== 'string') throw outputConflict();
    const from = spec.from;
    const wrapped = wrappedPath.exec(from.trim());
    if (!wrapped && from.match(embeddedPath)) {
      const priorWarnings = warnings.length;
      const rendered = from.replace(embeddedPath, (_match, path: string) => templateString(lookup(name, path).value));
      if (warnings.length === priorWarnings) values.push([name, rendered]);
    } else {
      const { found, value } = lookup(name, wrapped?.[1] ?? from);
      if (found) values.push([name, value]);
    }
  }
  workflowData.outputs = Object.fromEntries(values);
  if (warnings.length) workflowData.outputWarnings = warnings;
}

type VerifiedDagResult = Readonly<{ status: ExecutedRetryOutcome; output: unknown }>;

/** Derive the whole workflowData projection, never using the submitted final result
 * or workflowData as input. The caller supplies the admitted scope and verified
 * database completions (unbound nodes are already proved dependency skips). */
export function projectAuditedRetryDagWorkflowData(admitted: JsonObject, final: JsonObject, flowId: string,
  scopedNodeIds: Iterable<string>, completions: ReadonlyMap<string, VerifiedDagResult>): JsonObject {
  const prior = structuredClone(admitted);
  const { workflowSnapshot: snapshot, nodeStates, params, actionOutputs, executionMode, bcsGroupId } = prior;
  const workflowData = prior.workflowData ?? {};
  if (!object(snapshot) || !Array.isArray(snapshot.nodes) || !snapshot.nodes.every(object)
    || !object(nodeStates) || !object(workflowData)) throw outputConflict();
  const spec = new Map(snapshot.nodes.map(node => [node.id, node]));
  try {
    const immutable = new WeakSet<object>();
    const protect = (...pending: unknown[]) => {
      while (pending.length) {
        const value = pending.pop();
        if (value === null || typeof value !== 'object' || immutable.has(value)) continue;
        immutable.add(value);
        for (const child of Object.values(value)) pending.push(child);
      }
    };
    protect(params, actionOutputs, nodeStates);
    for (const nodeId of scopedNodeIds) {
      const state = nodeStates[nodeId];
      if (!object(state)) throw outputConflict();
      const completed = completions.get(nodeId);
      state.status = completed?.status ?? 'skipped';
      if (completed) {
        state.result = structuredClone(completed.output);
        protect(state.result);
      }
      const executor = spec.get(nodeId)?.executor;
      if (completed?.status === 'succeeded' && state.result && object(executor)
        && executor.type === 'approval' && executor.saveAs != null) {
        const nodeOutput = nodeOutputs(nodeStates);
        nodeOutput[nodeId] = state.result;
        applyVerifiedSaveAs(workflowData, executor.saveAs, { result: state.result, input: state.result, params,
          workflowData, nodeOutput, actionOutputs, flowId, nodeId, executionMode, bcsGroupId }, immutable);
      }
    }
    delete workflowData.outputs;
    delete workflowData.outputWarnings;
    renderOutputs(snapshot, nodeStates, snapshot.nodes, prior, final, workflowData);
    // Match checkpoint JSON semantics for undefined keys; refuse circular or
    // otherwise non-serializable projections rather than trust caller data.
    return JSON.parse(JSON.stringify(workflowData)) as JsonObject;
  } catch { throw outputConflict(); }
}
