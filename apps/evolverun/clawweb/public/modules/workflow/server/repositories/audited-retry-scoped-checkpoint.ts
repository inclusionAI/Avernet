import { AuditedRetryError } from '../contracts/audited-retry.js';

export type DagRetryNode = {
  id: string;
  executor: 'cli-script' | 'embedded-agent' | 'approval';
  executionId: string;
  attempt: number;
  dependsOn: string[];
  branchId?: string;
  trigger: 'all_success' | 'one_success' | 'all_done';
};

type Obj = Record<string, unknown>;
const isObject = (value: unknown): value is Obj => !!value && typeof value === 'object' && !Array.isArray(value);
const conflict = () => new AuditedRetryError('checkpoint_conflict');
const nodeId = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,189}$/;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

/** Only inspect the already-admitted checkpoint. Admission must independently
 * verify this manifest against the server's pinned release and predecessor run. */
export function readDagRetryCheckpoint(json: string | null, target: string) {
  if (json === null) return undefined;
  const state: unknown = JSON.parse(json);
  if (!isObject(state) || !Object.hasOwn(state, 'recoveryRetryScope')) return undefined;
  const manifest = state.recoveryRetryScope;
  if (!isObject(manifest) || manifest.version !== 'owner-local-dag-v1' || !Array.isArray(manifest.nodeIds)
    || manifest.nodeIds[0] !== target || new Set(manifest.nodeIds).size !== manifest.nodeIds.length
    || !isObject(state.workflowSnapshot) || !Array.isArray(state.workflowSnapshot.nodes) || !isObject(state.nodeStates)) throw conflict();
  const spec = new Map<string, Obj>();
  const states = new Map<string, RetryDagState>();
  const nodes = new Map<string, DagRetryNode>();
  const ids = new Set<unknown>(manifest.nodeIds);
  const executions = new Set<string>();
  for (const item of state.workflowSnapshot.nodes) {
    if (!isObject(item) || typeof item.id !== 'string' || !nodeId.test(item.id) || spec.has(item.id)) throw conflict();
    spec.set(item.id, item);
    if (!Object.hasOwn(state.nodeStates, item.id)) throw conflict();
    const snapshot = state.nodeStates[item.id];
    if (!isObject(snapshot) || typeof snapshot.status !== 'string') throw conflict();
    states.set(item.id, { status: snapshot.status, matchedBranchId: typeof snapshot.matchedBranchId === 'string' ? snapshot.matchedBranchId : null });
  }
  if (Object.keys(state.nodeStates).length !== spec.size) throw conflict();
  for (const id of manifest.nodeIds) {
    if (typeof id !== 'string') throw conflict();
    const item = spec.get(id);
    const saved = state.nodeStates[id];
    if (!item || !isObject(item.executor) || !isObject(saved)) throw conflict();
    const executor = item.executor.type;
    const trigger = item.triggerRule ?? (item.join === 'any' ? 'one_success' : 'all_success');
    const dependencies: unknown = item.dependsOn;
    const { attempts: attempt, executionId } = saved;
    if ((executor !== 'cli-script' && executor !== 'embedded-agent' && executor !== 'approval')
      || (trigger !== 'all_success' && trigger !== 'one_success' && trigger !== 'all_done')
      || !Array.isArray(dependencies) || !dependencies.every(dep => typeof dep === 'string' && spec.has(dep) && (!ids.has(dep) || nodes.has(dep)))
      || typeof attempt !== 'number' || !Number.isInteger(attempt) || attempt < 1 || attempt > 2_147_483_647
      || typeof executionId !== 'string' || !uuid.test(executionId) || executions.has(executionId)) throw conflict();
    executions.add(executionId);
    nodes.set(id, { id, executor, trigger, dependsOn: dependencies, executionId, attempt,
      ...(typeof item.branchId === 'string' && { branchId: item.branchId }) });
  }
  return { nodes, states, spec };
}

export type RetryDagState = { status: string; matchedBranchId: string | null };

/** Mirror the pinned runner's ordered, first-match scalar branch rule. Reject
 * unfenced LLM evaluators, reruns and waits at admission. */
export function retryDagMatchedBranch(spec: Obj | undefined, status: string, output: unknown): string | null {
  if (status !== 'succeeded' || !isObject(spec?.onResult) || !Array.isArray(spec.onResult.branches)) return null;
  const objectOutput = isObject(output) ? output : {};
  for (const branch of spec.onResult.branches) {
    if (!isObject(branch) || !isObject(branch.match) || branch.llmEvaluate) throw conflict();
    if (Object.entries(branch.match).every(([key, expected]) => objectOutput[key] === expected)) {
      return typeof branch.branchId === 'string' ? branch.branchId : null;
    }
  }
  return null;
}

const terminal = (status: unknown) => status === 'succeeded' || status === 'failed' || status === 'rejected' || status === 'skipped';
export function retryDagDependencyAllows(node: DagRetryNode, readState: (id: string) => RetryDagState | undefined,
  spec: ReadonlyMap<string, Obj>): boolean {
  const statuses = node.dependsOn.map(id => readState(id)?.status);
  if (statuses.some(value => !terminal(value))) throw conflict();
  if (node.branchId) {
    const branch = node.branchId;
    // Follow the pinned dependency order and the runner's transitive branch guard.
    const visit = (ids: readonly unknown[], seen: ReadonlySet<string>): boolean | undefined => {
      for (const id of ids) {
        if (typeof id !== 'string' || seen.has(id)) throw conflict();
        const dep = spec.get(id);
        const state = readState(id);
        if (!dep || !state) throw conflict();
        const branchOrigin = isObject(dep.onResult) && Array.isArray(dep.onResult.branches) && dep.onResult.branches.length > 0;
        if (state.status === 'succeeded' && state.matchedBranchId === branch) return true;
        if (state.status === 'succeeded' && state.matchedBranchId != null && (branchOrigin || dep.branchId)) return false;
        if (state.status === 'skipped' && dep.branchId === branch) return false;
        if (state.status === 'succeeded' && !branchOrigin && state.matchedBranchId === null) {
          if (!Array.isArray(dep.dependsOn)) throw conflict();
          const upstream = visit(dep.dependsOn, new Set([...seen, id]));
          if (upstream !== undefined) return upstream;
        }
      }
      return undefined;
    };
    // All dependencies are terminal: no proven match means this branch never
    // runs, even if the trigger is all_done. Do not speculate on an approval.
    if (visit(node.dependsOn, new Set([node.id])) !== true) return false;
  }
  if (!statuses.length || node.trigger === 'all_done') return true;
  return node.trigger === 'all_success' ? statuses.every(s => s === 'succeeded') : statuses.some(s => s === 'succeeded');
}
