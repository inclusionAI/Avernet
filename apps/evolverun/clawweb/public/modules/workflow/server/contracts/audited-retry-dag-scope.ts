import { isDeepStrictEqual } from 'node:util';
import { readPinnedAuditedApprovalAuthorization } from './audited-retry-approval.js';

export const AUDITED_RETRY_LEAF_SCOPE_VERSION = 'owner-local-sync-v1';
export const AUDITED_RETRY_DAG_SCOPE_VERSION = 'owner-local-dag-v1';
export type AuditedRetryScopeVersion = typeof AUDITED_RETRY_LEAF_SCOPE_VERSION | typeof AUDITED_RETRY_DAG_SCOPE_VERSION;
export type AuditedRetryDagScopeManifest = Readonly<{
  version: typeof AUDITED_RETRY_DAG_SCOPE_VERSION;
  nodeIds: readonly string[];
}>;

export type AuditedRetryStaticExecutorKind = 'cli-script' | 'embedded-agent' | 'approval';
export type AuditedRetryScope = Readonly<{
  version: AuditedRetryScopeVersion;
  targetNodeId: string;
  /** Whole-snapshot canonical topological order, filtered to the exact mutable scope. */
  mutableNodeIds: readonly string[];
  /** In pinned snapshot order. */
  keptNodeIds: readonly string[];
  /** Pinned executor kinds for mutable nodes, not runtime delivery types or dispatch permits. */
  executorKindByNodeId: Readonly<Partial<Record<string, AuditedRetryStaticExecutorKind>>>;
}>;

export type AuditedRetryScopeBasis = Readonly<{
  /** From the caller's established scope version, never inferred from the submitted checkpoint. */
  version: unknown;
  /** Decoded immutable snapshot from a trusted pin/admitted record, not a request-supplied replacement. */
  workflowSnapshot: unknown;
  /** The registered target, independent of the submitted checkpoint. */
  targetNodeId: unknown;
}>;

export class AuditedRetryScopeError extends Error {
  constructor(readonly code: 'unsupported_scope_version' | 'invalid_graph' | 'invalid_target' | 'unsupported_executor' | 'unsupported_static_feature'
    | 'checkpoint_conflict' | 'scope_manifest_conflict' | 'node_states_conflict' | 'active_nodes_conflict') {
    super(code);
    this.name = 'AuditedRetryScopeError';
  }
}

type JsonObject = Record<string, unknown>;
function isRecord(value: unknown): value is JsonObject {
  if (!value || typeof value !== 'object') return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

const exactApprovalResultPath = /^\{\{result\.([\w@-]+(?:\.[\w@-]+|\[(?:0|[1-9]\d*)\])*)\}\}$/;
const unsafePathSegment = (key: string) => key === 'prototype' || Object.hasOwn(Object.prototype, key);
const scalarApprovalResultFields = new Set(['approved', 'reviewer', 'reviewTime', 'source', 'comment']);
const jsonApprovalResultFields = new Set(['note', 'detail']);

/** Keep this owner-local-dag-v1 rule identical in ClawMind and ClawWeb. Check
 * the entire pinned roster: a kept branch or approval cannot bypass the rule. */
function isStaticDagDefinition(nodes: readonly JsonObject[]): boolean {
  const destinations = new Set<string>();
  for (const node of nodes) {
    const { onResult, executor } = node;
    if (onResult !== undefined) {
      if (!isRecord(onResult) || Object.hasOwn(onResult, 'llmEvaluate')) return false;
      const { branches } = onResult;
      if (branches !== undefined) {
        if (!Array.isArray(branches)) return false;
        for (const branch of branches) {
          if (!isRecord(branch) || Object.hasOwn(branch, 'llmEvaluate')) return false;
        }
      }
    }
    if (!isRecord(executor)) return false;
    if (executor.type !== 'approval' || executor.saveAs === undefined) continue;
    if (!isRecord(executor.saveAs)) return false;
    for (const [destination, template] of Object.entries(executor.saveAs)) {
      const [root, ...keys] = destination.split('.');
      if (root !== 'workflowData' || keys.length === 0 || keys.some(key => !key.trim() || unsafePathSegment(key))) return false;
      const match = typeof template === 'string' ? exactApprovalResultPath.exec(template) : null;
      if (!match || match[0] !== template) return false;
      const segments = match[1]!.replace(/\[(\d+)\]/g, '.$1').split('.');
      const field = segments[0]!;
      // Only fields in the server-attested card result are meaningful. note
      // and detail can be JSON values recovered from the durable comment.
      if (segments.some(unsafePathSegment) || (!jsonApprovalResultFields.has(field)
        && (segments.length !== 1 || !scalarApprovalResultFields.has(field)))) return false;
      destinations.add(destination);
    }
  }
  // An exact result value can contain an object. A nested write through a
  // saveAs alias would mutate a previously verified result (even across nodes).
  for (const destination of destinations) {
    for (let dot = destination.lastIndexOf('.'); dot > 0; dot = destination.lastIndexOf('.', dot - 1)) {
      if (destinations.has(destination.slice(0, dot))) return false;
    }
  }
  return true;
}

function isNodeId(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,189}$/.test(value)
    && value !== 'prototype' && !Object.hasOwn(Object.prototype, value);
}

function isStaticExecutorKind(value: unknown): value is AuditedRetryStaticExecutorKind {
  return value === 'cli-script' || value === 'embedded-agent' || value === 'approval';
}

function readGraph(snapshot: unknown) {
  if (!isRecord(snapshot) || !Array.isArray(snapshot.nodes) || snapshot.nodes.length === 0) {
    throw new AuditedRetryScopeError('invalid_graph');
  }
  const index = new Map<string, number>();
  const nodes = Array.from(snapshot.nodes, (value: unknown, position) => {
    if (!isRecord(value) || !isNodeId(value.id) || index.has(value.id) || !Array.isArray(value.dependsOn)) {
      throw new AuditedRetryScopeError('invalid_graph');
    }
    index.set(value.id, position);
    return { id: value.id, definition: value, dependencies: value.dependsOn as unknown[], kind: isRecord(value.executor) ? value.executor.type : undefined };
  });
  const children = nodes.map(() => [] as number[]);
  const parents = nodes.map(({ dependencies }, position) => {
    const seen = new Set<number>();
    for (const id of dependencies) {
      const parent = isNodeId(id) ? index.get(id) : undefined;
      if (parent === undefined || parent === position || seen.has(parent)) {
        throw new AuditedRetryScopeError('invalid_graph');
      }
      seen.add(parent);
      children[parent].push(position);
    }
    return [...seen];
  });
  return { nodes, index, children, parents };
}

type Graph = ReturnType<typeof readGraph>;

/** Ready-node min-heap, keyed by position in the pinned snapshot. */
class ReadyNodes {
  private readonly heap: number[] = [];

  push(position: number): void {
    const heap = this.heap;
    let i = heap.length;
    heap.push(position);
    while (i > 0) {
      const parent = Math.floor((i - 1) / 2);
      if (heap[parent] <= position) break;
      heap[i] = heap[parent];
      i = parent;
    }
    heap[i] = position;
  }

  pop(): number | undefined {
    const heap = this.heap;
    const first = heap[0];
    const last = heap.pop();
    if (heap.length === 0) return first;
    let i = 0;
    while (2 * i + 1 < heap.length) {
      const left = 2 * i + 1;
      const right = left + 1;
      const child = right < heap.length && heap[right] < heap[left] ? right : left;
      if (heap[child] >= last!) break;
      heap[i] = heap[child];
      i = child;
    }
    heap[i] = last!;
    return first;
  }
}

function topologicalOrder(graph: Graph): number[] {
  const order: number[] = [];
  const ready = new ReadyNodes();
  const indegrees = graph.parents.map((parents, node) => {
    if (parents.length === 0) ready.push(node);
    return parents.length;
  });
  for (let node = ready.pop(); node !== undefined; node = ready.pop()) {
    order.push(node);
    for (const child of graph.children[node]) {
      if (--indegrees[child] === 0) ready.push(child);
    }
  }
  if (order.length !== graph.nodes.length) throw new AuditedRetryScopeError('invalid_graph');
  return order;
}

/** Derive a scope from the pinned normalized graph only. Do not use it to authorize execution. */
export function deriveAuditedRetryScope({ version, workflowSnapshot, targetNodeId }: AuditedRetryScopeBasis): AuditedRetryScope {
  if (version !== AUDITED_RETRY_LEAF_SCOPE_VERSION && version !== AUDITED_RETRY_DAG_SCOPE_VERSION) {
    throw new AuditedRetryScopeError('unsupported_scope_version');
  }
  const graph = readGraph(workflowSnapshot);
  const { nodes, index, children } = graph;
  if (!isNodeId(targetNodeId)) throw new AuditedRetryScopeError('invalid_target');
  const target = index.get(targetNodeId);
  if (target === undefined) throw new AuditedRetryScopeError('invalid_target');
  // Validate the entire graph, including disconnected kept components.
  const order = topologicalOrder(graph);

  const mutable = new Set([target]);
  // Set iteration visits newly added descendants and never visits a node twice.
  for (const node of mutable) {
    for (const child of children[node]) mutable.add(child);
  }
  if (version === AUDITED_RETRY_LEAF_SCOPE_VERSION) {
    if (mutable.size !== 1) throw new AuditedRetryScopeError('invalid_target');
    if (nodes[target].kind !== 'cli-script') throw new AuditedRetryScopeError('unsupported_executor');
  } else {
    // A kept dynamic executor can also have changed the effective graph.
    if (nodes.some(node => !isStaticExecutorKind(node.kind))) throw new AuditedRetryScopeError('unsupported_executor');
    if (!isStaticDagDefinition(nodes.map(node => node.definition))) throw new AuditedRetryScopeError('unsupported_static_feature');
  }

  const ordered = order.filter(position => mutable.has(position)).map(position => nodes[position]);
  const executorKindByNodeId = Object.fromEntries(ordered.map(({ id, kind }) => [id, kind as AuditedRetryStaticExecutorKind]));
  return Object.freeze({
    version,
    targetNodeId,
    mutableNodeIds: Object.freeze(ordered.map(node => node.id)),
    keptNodeIds: Object.freeze(nodes.filter((_, position) => !mutable.has(position)).map(node => node.id)),
    executorKindByNodeId: Object.freeze(executorKindByNodeId),
  });
}

const nodeStatuses = new Set<unknown>(['pending', 'running', 'postActionsRunning', 'waiting',
  'succeeded', 'failed', 'rejected', 'blocked', 'skipped']);

function readCheckpoint(value: unknown, basis: AuditedRetryScopeBasis, scope: AuditedRetryScope, admission: boolean) {
  if (!isRecord(value) || value.recoveryRetryTargetNodeId !== scope.targetNodeId
    || !isDeepStrictEqual(value.workflowSnapshot, basis.workflowSnapshot)) {
    throw new AuditedRetryScopeError('checkpoint_conflict');
  }
  // Decline known runtime extensions to the pinned graph, even if the submitted
  // nodeStates omits their nodes. Normal empty bookkeeping containers are OK.
  for (const key of ['dynamicTemplates', 'loopGroups', 'runtimeNodeMeta', 'orchestrationState', 'subworkflowFanouts']) {
    if (Object.hasOwn(value, key)) {
      const state = value[key];
      if (!isRecord(state) || Object.keys(state).length !== 0) throw new AuditedRetryScopeError('checkpoint_conflict');
    }
  }
  if (['goalLoopState', 'continuedWithCurrentDef'].some(key => Object.hasOwn(value, key))
    || (Object.hasOwn(value, 'injectedNodes') && (!Array.isArray(value.injectedNodes) || value.injectedNodes.length !== 0))) {
    throw new AuditedRetryScopeError('checkpoint_conflict');
  }

  if (scope.version === AUDITED_RETRY_DAG_SCOPE_VERSION) {
    const expected: AuditedRetryDagScopeManifest = { version: scope.version, nodeIds: scope.mutableNodeIds };
    if (!isDeepStrictEqual(value.recoveryRetryScope, expected)) throw new AuditedRetryScopeError('scope_manifest_conflict');
  } else if (Object.hasOwn(value, 'recoveryRetryScope')) {
    throw new AuditedRetryScopeError('scope_manifest_conflict');
  }

  const states = value.nodeStates;
  if (!isRecord(states) || Object.keys(states).length !== scope.mutableNodeIds.length + scope.keptNodeIds.length) {
    throw new AuditedRetryScopeError('node_states_conflict');
  }
  const kept = new Map<string, 'succeeded' | 'skipped'>();
  for (const id of scope.keptNodeIds) {
    const node = Object.hasOwn(states, id) ? states[id] : undefined;
    if (!isRecord(node) || (node.status !== 'succeeded' && node.status !== 'skipped')) {
      throw new AuditedRetryScopeError('node_states_conflict');
    }
    kept.set(id, node.status);
  }
  for (const id of scope.mutableNodeIds) {
    const node = Object.hasOwn(states, id) ? states[id] : undefined;
    if (!isRecord(node) || (admission ? node.status !== 'pending' : !nodeStatuses.has(node.status))) {
      throw new AuditedRetryScopeError('node_states_conflict');
    }
  }

  const active = value.activeNodes;
  if (!Array.isArray(active) || (admission && active.length !== 0)) throw new AuditedRetryScopeError('active_nodes_conflict');
  const mutable = new Set(scope.mutableNodeIds);
  const seen = new Set<string>();
  for (const id of active as unknown[]) {
    if (!isNodeId(id) || !mutable.has(id) || seen.has(id)) throw new AuditedRetryScopeError('active_nodes_conflict');
    seen.add(id);
  }
  return kept;
}

/** Workload preflight, separate from topology: approvals already kept from the
 * predecessor cannot dispatch again. The same pinned authorization is used
 * for card creation, so an invalid roster blocks even the first DAG node. */
export function assertAuditedRetryDagApprovalWorkload(workflowSnapshot: unknown, scope: AuditedRetryScope, executionMode: unknown): void {
  if (scope.version !== AUDITED_RETRY_DAG_SCOPE_VERSION) throw new AuditedRetryScopeError('unsupported_scope_version');
  const approvalIds = scope.mutableNodeIds.filter(id => scope.executorKindByNodeId[id] === 'approval');
  if (approvalIds.length === 0) return;
  if (executionMode !== 'private' || !isRecord(workflowSnapshot) || !Array.isArray(workflowSnapshot.nodes)) {
    throw new AuditedRetryScopeError('unsupported_static_feature');
  }
  const byId = new Map(workflowSnapshot.nodes.filter(isRecord).map(node => [node.id, node]));
  if (approvalIds.some(id => !readPinnedAuditedApprovalAuthorization(byId.get(id), id))) {
    throw new AuditedRetryScopeError('unsupported_static_feature');
  }
}

/** Check a decoded admission against the independently supplied immutable snapshot and registered target. */
export function validateAuditedRetryAdmissionScope(input: AuditedRetryScopeBasis & Readonly<{ checkpoint: unknown }>): AuditedRetryScope {
  const scope = deriveAuditedRetryScope(input);
  readCheckpoint(input.checkpoint, input, scope, true);
  return scope;
}

/** Check scope invariants against the immutable admitted checkpoint, not a last-writer's mutable checkpoint.
 * This is not a transition, readiness, ownership, dispatch, approval, or closeout authorization check.
 */
export function validateAuditedRetryProgressScope(input: AuditedRetryScopeBasis & Readonly<{
  admittedCheckpoint: unknown;
  checkpoint: unknown;
}>): AuditedRetryScope {
  const scope = deriveAuditedRetryScope(input);
  const admitted = readCheckpoint(input.admittedCheckpoint, input, scope, true);
  const progress = readCheckpoint(input.checkpoint, input, scope, false);
  for (const [id, status] of admitted) {
    if (progress.get(id) !== status) throw new AuditedRetryScopeError('node_states_conflict');
  }
  return scope;
}
