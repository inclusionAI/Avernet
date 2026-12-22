import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { WorkflowLaunchError, type AdmitInput, type LaunchCandidate, type WorkflowLaunchHost } from '../contracts/workflow-launch.js';
import { RepairBatchError } from '../contracts/repair-batch.js';
import type { FlowRunInsert, FlowRunRow } from '../repositories/flow-run-repository.js';
import { assertLosslessJson } from './lossless-json-validation.js';
import { WorkflowLaunchService, workflowLaunchIdentityHash, workflowSnapshotDigest } from './workflow-launch.js';
import { hasHistoricalLaunchAdmission, readBoundLaunchAttempts } from '../repositories/workflow-launch.js';
import { registerRunRequest } from './run-request-registration.js';
import { ParentRelationError, registerParentRelatedRunInTransaction, type ParentRelation } from './parent-related-run-registration.js';

const conflict = () => new WorkflowLaunchError(409, 'LAUNCH_RUN_CONFLICT');
const unavailable = () => new WorkflowLaunchError(503, 'LAUNCH_UNAVAILABLE');
const invalid = () => new WorkflowLaunchError(400, 'INVALID_LAUNCH_INPUT');

function stateFor(json: string | null | undefined): Record<string, unknown> {
  if (typeof json !== 'string') throw conflict();
  try {
    assertLosslessJson(json);
    const state: unknown = JSON.parse(json);
    if (!object(state)) throw conflict();
    return state;
  } catch { throw conflict(); }
}

function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/** Deployment JSON is the lossless authoring document; the engine snapshot adds
 * runtime defaults and migrates aliases. The two full projections are not
 * interchangeable. Node identity, order, dependencies and executor kind are
 * stable across that normalization and provide an independent graph check. */
function graphIdentity(spec: Record<string, unknown>): unknown[] {
  if (!Array.isArray(spec.nodes)) throw conflict();
  return spec.nodes.map(node => {
    if (!object(node) || typeof node.id !== 'string' || !object(node.executor) || typeof node.executor.type !== 'string'
      || (node.dependsOn !== undefined && !Array.isArray(node.dependsOn))) throw conflict();
    return [node.id, node.dependsOn ?? [], node.executor.type];
  });
}

function verifyPin(state: Record<string, unknown>, input: AdmitInput, candidate: LaunchCandidate) {
  const { release } = candidate;
  const pin = state.workflowPin, snapshot = state.workflowSnapshot;
  if (Object.hasOwn(state, 'workflowAdmission') || Object.hasOwn(state, 'runRequest')
    || state.workflowId !== release.workflowId || state.workflowVersion !== release.version
    || !object(snapshot) || snapshot.id !== release.workflowId || !object(pin)
    || pin.workflowId !== release.workflowId || pin.publishedWorkflowId !== release.workflowId
    || pin.releaseId !== release.releaseId || pin.source !== 'deploy-history'
    || pin.packId !== release.packId || pin.deployNumber !== release.deployNumber || pin.workflowVersion !== release.version
    || pin.tagName !== release.tagName || pin.publishedCommit !== release.commit
    || pin.packDigest !== input.packDigest || pin.workflowDigest !== input.workflowDigest
    || workflowSnapshotDigest(snapshot) !== input.workflowDigest) throw conflict();
  const published: unknown = JSON.parse(release.specJson);
  if (!object(published) || !isDeepStrictEqual(graphIdentity(published), graphIdentity(snapshot))) throw conflict();
}

/** An explicitly bound pin without its registration envelope must never be
 * interpreted as a legacy direct insert. An old admission still uses bind. */
export function requiresBoundRunEnvelope(state: Record<string, unknown>): boolean {
  if (Object.hasOwn(state, 'workflowLaunch')) return true;
  if (!object(state.workflowPin) || !Object.hasOwn(state.workflowPin, 'releaseId')) return false;
  const admission = state.workflowAdmission;
  return !object(admission) || typeof admission.admissionId !== 'string' || !/^[a-f0-9]{64}$/.test(admission.admissionId)
    || admission.releaseId !== state.workflowPin.releaseId || typeof admission.bindingRevision !== 'string';
}

/** Only a newly inserted Run owns dispatch. A retained Run also excludes any
 * different native ID with the same launch key. A replay must pass current authority. */
export async function registerBoundWorkflowRun(db: IDatabase, host: WorkflowLaunchHost, input: AdmitInput,
  run: FlowRunInsert, body: Record<string, unknown>, insert: (tx: IDatabase, run: FlowRunInsert) => Promise<boolean>,
  read: (tx: IDatabase, flowId: string) => Promise<FlowRunRow | null>, relation?: ParentRelation,
): Promise<{ created: boolean; row: FlowRunRow; relation?: ParentRelation }> {
  if (typeof run.flowId !== 'string' || run.flowId !== run.flowId.trim() || !/^[A-Za-z0-9_.:-]{1,128}$/.test(run.flowId)
    || run.workflowId !== input.workflowId || run.status !== 'pending') throw invalid();
  try {
    return await db.transaction(async tx => {
      const candidate = await new WorkflowLaunchService(tx).resolveInTransaction(tx, host, input);
      if (candidate.candidateHash !== input.candidateHash) throw new WorkflowLaunchError(409, 'LAUNCH_CANDIDATE_CHANGED');
      const { release } = candidate;
      if (run.workflowVersion !== release.version || run.workflowDeployNumber !== release.deployNumber) throw conflict();
      const originBotId = `${host.botId}:${host.ownerId}`;
      if (run.originBotId != null && run.originBotId !== originBotId) throw conflict();
      const state = stateFor(run.stateJson);
      if (state.runRegistration !== 'pending' || (Object.hasOwn(state, 'workflowLaunch')
        && !isDeepStrictEqual(state.workflowLaunch, input))) throw conflict();
      verifyPin(state, input, candidate);
      // resolveInTransaction has acquired the authoritative grant lock. Never
      // use only the native ID: another delivery can mint a different one.
      const attempts = await readBoundLaunchAttempts(tx, originBotId, input.workflowId, input.launchKey);
      if (attempts.length > 1 || attempts.some(attempt => attempt.flow_id !== run.flowId)) throw conflict();
      if (await hasHistoricalLaunchAdmission(tx, workflowLaunchIdentityHash(host, input))) throw conflict();
      // Prevent a mixed identity (including a legacy saved trial) from claiming
      // this insert. Keep the existing Run-purpose reservation checks in force.
      if (await registerRunRequest(tx, body, async () => { throw conflict(); }) !== null) throw conflict();
      const registeredRun = { ...run, originBotId,
        stateJson: Object.hasOwn(state, 'workflowLaunch') ? run.stateJson : JSON.stringify({ ...state, workflowLaunch: input }) };
      let created: boolean;
      if (relation) {
        // Lock parent before child, validate its existing dispatch/lineage authority
        // and save the Run/link as one part of the already fenced transaction.
        created = (await registerParentRelatedRunInTransaction(tx, body, registeredRun, relation)).created;
      } else {
        const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
        const [existing] = await tx.query<{ flow_id: string }>(`SELECT flow_id FROM flow_runs WHERE flow_id = ?${lock}`, [run.flowId]);
        created = !existing;
        if (created && !await insert(tx, registeredRun)) throw unavailable();
      }
      const row = await read(tx, run.flowId);
      if (!row) throw unavailable();
      if (row.flow_id !== run.flowId || row.workflow_id !== run.workflowId
        || row.origin_bot_id !== originBotId || row.workflow_version !== release.version
        || row.workflow_deploy_number !== release.deployNumber || row.parent_flow_id !== (run.parentFlowId ?? null)
        || row.root_flow_id !== (run.rootFlowId ?? null)) throw conflict();
      const saved = stateFor(row.state_json);
      if (!isDeepStrictEqual(saved.workflowLaunch, input)) throw conflict();
      verifyPin(saved, input, candidate);
      return { created, row, ...(relation ? { relation } : {}) };
    });
  } catch (error) {
    if (error instanceof WorkflowLaunchError) throw error;
    if (error instanceof RepairBatchError) throw conflict();
    if (error instanceof ParentRelationError) throw new WorkflowLaunchError(error.status, error.status === 503 ? 'LAUNCH_UNAVAILABLE' : 'LAUNCH_RUN_CONFLICT');
    throw unavailable();
  }
}
