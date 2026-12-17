import { createHash, randomBytes } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isExactRolloutIdentifier, isRolloutDecimalId } from '../contracts/workflow-instance-rollout.js';
import {
  WorkflowLaunchError, type AdmitInput, type BindInput, type BoundWorkflowRelease, type LaunchCandidate,
  type LaunchInput, type LaunchReceipt, type LaunchFollow, type WorkflowLaunchHost,
} from '../contracts/workflow-launch.js';
import {
  bindAdmission, insertAdmission, lockLaunchMirror, readAdmission, readLaunchDeployment, readLaunchGrant,
  type AdmissionRow,
} from '../repositories/workflow-launch.js';
import { assertLosslessJson } from './lossless-json-validation.js';
import { validPackGitId } from './pack-git-prepared.js';
import { projectWorkflowSnapshot } from './workflow-snapshot-projection.js';

type Scope = Pick<WorkflowLaunchHost, 'tenantId' | 'env' | 'botId' | 'ownerId'> & { workflowId: string };
type Launch = { scope: Scope; launchHash: string; requestHash: string };
type Evidence = Scope & Omit<BoundWorkflowRelease, 'specJson'> & {
  permissionId: string; generation: string; bindingRevision: string; specHash: string;
};
type Descriptor = Evidence & Pick<AdmitInput, 'candidateHash' | 'packDigest' | 'workflowDigest'>;

const sha256 = (text: string) => createHash('sha256').update(text).digest('hex');
const identifier = (value: unknown) => isExactRolloutIdentifier(value) && !/[\u0000-\u001f\u007f\ufffd]/.test(value);
const positive = (value: number) => Number.isSafeInteger(value) && value > 0;
const hash = (value: unknown) => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const digest = (value: unknown) => typeof value === 'string' && /^sha256:[0-9a-f]{64}$/.test(value);
const denied = () => new WorkflowLaunchError(403, 'LAUNCH_NOT_AUTHORIZED');
const conflict = () => new WorkflowLaunchError(409, 'LAUNCH_BIND_CONFLICT');
const unavailable = () => new WorkflowLaunchError(503, 'LAUNCH_UNAVAILABLE');

function launchFor(host: WorkflowLaunchHost, { workflowId, launchKey, requestHash }: LaunchInput): Launch {
  if (!host || typeof host.authorizeReceipt !== 'function') throw denied();
  const { tenantId, env, botId, ownerId } = host;
  if (![tenantId, env, botId, ownerId].every(identifier)) throw denied();
  const scope = { tenantId, env, botId, ownerId, workflowId };
  // A retry survives replacement of the serving process or physical permission.
  const launchHash = sha256(JSON.stringify(['workflow-launch-v1', tenantId, env, botId, ownerId, workflowId, launchKey]));
  return { scope, launchHash, requestHash };
}

function fingerprint(launch: Launch, e: Evidence): string {
  return sha256(JSON.stringify(['workflow-launch-candidate-v1', launch.launchHash, launch.requestHash,
    e.permissionId, e.generation, e.bindingRevision, e.releaseId, e.packId, e.deployNumber, e.version,
    e.tagName, e.specHash, e.commit]));
}

async function candidateFor(tx: IDatabase, host: WorkflowLaunchHost, launch: Launch, write: boolean) {
  const { scope } = launch;
  const { workflowId } = scope;
  const authority = await host.authorizeNew(tx, workflowId);
  if (!authority || !isRolloutDecimalId(authority.permissionId) || !identifier(authority.generation)) throw denied();
  const { permissionId, generation } = authority;
  const grant = await readLaunchGrant(tx, permissionId, write);
  // SQL collation, inherited grants and wildcard identities are not authority.
  if (!grant || grant.permission_id !== permissionId || grant.bot_id !== scope.botId || grant.bot_owner_id !== scope.ownerId
    || grant.workflow_id !== workflowId || grant.env !== scope.env || grant.can_execute !== 1) throw denied();
  const { primary_release_id: releaseId, binding_revision: bindingRevision } = grant;
  // Only a confirmed *executable* grant can mean follow. Never reinterpret a
  // partially corrupted lock, missing authorization, or failed query as a default.
  if (!write && releaseId === null && grant.previous_release_id === null) {
    if (grant.version_mode === null && grant.binding_enabled === null && bindingRevision === null) {
      return { follow: { kind: 'follow', source: 'unconfigured' } as const };
    }
    if (grant.version_mode === 'follow' && (grant.binding_enabled === 0 || grant.binding_enabled === 1)
      && isRolloutDecimalId(bindingRevision)) {
      return { follow: { kind: 'follow', source: 'configured' } as const };
    }
  }
  if (grant.binding_enabled !== 1 || grant.version_mode !== 'lock' || grant.previous_release_id !== null
    || !isRolloutDecimalId(bindingRevision) || !isRolloutDecimalId(releaseId)) {
    throw new WorkflowLaunchError(409, 'STABLE_BINDING_REQUIRED');
  }

  const deployment = await readLaunchDeployment(tx, releaseId, write);
  if (!deployment || deployment.release_id !== releaseId || deployment.workflow_id !== workflowId
    || deployment.action !== 'deploy' || !validPackGitId(workflowId) || !validPackGitId(deployment.pack_id)
    || !positive(deployment.deploy_number) || !positive(deployment.version)
    || typeof deployment.spec_json !== 'string' || deployment.spec_json.includes('\uFFFD')
    || deployment.tag_name !== `deploy/${workflowId}/#${deployment.deploy_number}`) {
    throw new WorkflowLaunchError(409, 'BOUND_RELEASE_INVALID');
  }
  const { pack_id: packId, tag_name: tagName, deploy_number: deployNumber, version, spec_json: specJson } = deployment;
  // Validate the exact workflow document but never replace the deployed bytes
  // with a normalized or reserialized snapshot, or persist them in the journal.
  try {
    assertLosslessJson(specJson);
    const spec = JSON.parse(specJson);
    if (spec.packId !== undefined && spec.packId !== packId) throw new Error('Pack mismatch');
    projectWorkflowSnapshot(workflowId, spec);
  } catch { throw new WorkflowLaunchError(409, 'BOUND_RELEASE_INVALID'); }
  const published = Object.freeze({ workflowId, releaseId, packId, deployNumber, version, tagName, specJson });
  const commit = await host.resolveCommit(tx, published);
  if (typeof commit !== 'string' || !/^[0-9a-f]{40}$/.test(commit)) throw new WorkflowLaunchError(503, 'RELEASE_COMMIT_UNAVAILABLE');
  const evidence: Evidence = { ...scope, permissionId, generation, bindingRevision, releaseId, packId,
    deployNumber, version, tagName, specHash: sha256(specJson), commit };
  const candidate: LaunchCandidate = { kind: 'candidate', candidateHash: fingerprint(launch, evidence),
    bindingRevision, release: { ...published, commit } };
  return { candidate, evidence };
}

function decodeAdmission(launch: Launch, row: AdmissionRow) {
  if (row.launch_hash !== launch.launchHash || !hash(row.admission_id)) throw unavailable();
  if (row.request_hash !== launch.requestHash) throw new WorkflowLaunchError(409, 'LAUNCH_INTENT_CONFLICT');
  const d: Descriptor = JSON.parse(row.descriptor_json);
  const { scope } = launch;
  if (!d || d.tenantId !== scope.tenantId || d.env !== scope.env || d.botId !== scope.botId
    || d.ownerId !== scope.ownerId || d.workflowId !== scope.workflowId || !isRolloutDecimalId(d.permissionId)
    || !identifier(d.generation) || !isRolloutDecimalId(d.releaseId) || !isRolloutDecimalId(d.bindingRevision)
    || !digest(d.packDigest) || !digest(d.workflowDigest) || d.candidateHash !== fingerprint(launch, d)) throw unavailable();
  const receipt: LaunchReceipt = { kind: 'admitted', created: false, admissionId: row.admission_id,
    releaseId: d.releaseId, bindingRevision: d.bindingRevision, flowId: row.flow_id };
  return { receipt, descriptor: d };
}

// A MySQL snapshot can miss the winner even after a locking grant read has
// observed a later revision. Recheck the key with a current read in both races.
async function replayWinner(tx: IDatabase, launch: Launch, failure: WorkflowLaunchError): Promise<LaunchReceipt> {
  const winner = await readAdmission(tx, launch.launchHash, true);
  if (!winner) throw failure;
  return decodeAdmission(launch, winner).receipt;
}

// ClawMind packs/digest.ts: sort each object without reordering arrays, then
// let JSON.stringify enumerate integer keys and include the final LF in the hash.
function workflowSnapshotDigest(snapshot: unknown): string {
  const json = JSON.stringify(snapshot, (_key, value: unknown) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return value;
    const record = value as Record<string, unknown>;
    return Object.fromEntries(Object.keys(record).sort().map(key => [key, record[key]]));
  });
  return `sha256:${sha256(`${json}\n`)}`;
}

async function verifyMirror(tx: IDatabase, flowId: string, admissionId: string, d: Descriptor) {
  const run = await lockLaunchMirror(tx, flowId);
  if (!run || run.flow_id !== flowId || run.status !== 'pending' || run.workflow_id !== d.workflowId
    || run.workflow_version !== d.version || run.workflow_deploy_number !== d.deployNumber
    || typeof run.state_json !== 'string') throw conflict();
  let state;
  try {
    assertLosslessJson(run.state_json);
    state = JSON.parse(run.state_json);
  } catch { throw conflict(); }
  const admission = state?.workflowAdmission;
  const pin = state?.workflowPin;
  if (state?.workflowId !== d.workflowId || state.workflowVersion !== d.version || state.runRegistration !== 'pending'
    || state.workflowSnapshot?.id !== d.workflowId || admission?.admissionId !== admissionId || admission.releaseId !== d.releaseId
    || admission.bindingRevision !== d.bindingRevision || pin?.workflowId !== d.workflowId
    || pin.releaseId !== d.releaseId || pin.publishedWorkflowId !== d.workflowId
    || pin.source !== 'deploy-history' || pin.publishedCommit !== d.commit || pin.packId !== d.packId
    || pin.deployNumber !== d.deployNumber || pin.workflowVersion !== d.version || pin.tagName !== d.tagName
    || pin.packDigest !== d.packDigest || pin.workflowDigest !== d.workflowDigest
    || workflowSnapshotDigest(state.workflowSnapshot) !== d.workflowDigest) throw conflict();
}

/** Stable, opted-in locks only. A candidate or replay is never an execution right. */
export class WorkflowLaunchService {
  constructor(private readonly db: IDatabase) {}

  private async authorized<T>(host: WorkflowLaunchHost, input: LaunchInput,
    operation: (tx: IDatabase, launch: Launch) => Promise<T>): Promise<T> {
    const launch = launchFor(host, input);
    try {
      return await this.db.transaction(async tx => {
        if (await host.authorizeReceipt(tx, launch.scope.workflowId) !== true) throw denied();
        return operation(tx, launch);
      });
    } catch (error) {
      if (error instanceof WorkflowLaunchError) throw error;
      throw unavailable(); // Do not expose SQL, host diagnostics or snapshot contents.
    }
  }

  prepare(host: WorkflowLaunchHost, input: LaunchInput): Promise<LaunchCandidate | LaunchReceipt | LaunchFollow> {
    return this.authorized(host, input, async (tx, launch) => {
      const row = await readAdmission(tx, launch.launchHash, false);
      if (row) return decodeAdmission(launch, row).receipt;
      const result = await candidateFor(tx, host, launch, false);
      return result.follow ?? result.candidate;
    });
  }

  admit(host: WorkflowLaunchHost, input: AdmitInput): Promise<LaunchReceipt> {
    const { candidateHash, packDigest, workflowDigest } = input;
    return this.authorized(host, input, async (tx, launch) => {
      // Don't gap-lock an absent key before taking the grant lock. The unique
      // insert decides the winner even if another transaction also saw a miss.
      const existing = await readAdmission(tx, launch.launchHash, false);
      if (existing) return decodeAdmission(launch, existing).receipt;
      let evidence: Evidence;
      try {
        const fresh = await candidateFor(tx, host, launch, true);
        if (!fresh.candidate || candidateHash !== fresh.candidate.candidateHash) throw new WorkflowLaunchError(409, 'LAUNCH_CANDIDATE_CHANGED');
        evidence = fresh.evidence;
      } catch (error) {
        if (!(error instanceof WorkflowLaunchError)) throw error;
        return replayWinner(tx, launch, error);
      }
      if (!digest(packDigest) || !digest(workflowDigest)) throw new WorkflowLaunchError(400, 'INVALID_LAUNCH_INPUT');
      const descriptor: Descriptor = { ...evidence, candidateHash, packDigest, workflowDigest };
      const admissionId = randomBytes(32).toString('hex');
      const result = await insertAdmission(tx, { launch_hash: launch.launchHash, request_hash: launch.requestHash,
        admission_id: admissionId, descriptor_json: JSON.stringify(descriptor) });
      if (result === 'duplicate') return replayWinner(tx, launch, unavailable());
      return { kind: 'admitted', created: true, admissionId, releaseId: evidence.releaseId,
        bindingRevision: evidence.bindingRevision, flowId: null };
    });
  }

  bind(host: WorkflowLaunchHost, input: BindInput): Promise<LaunchReceipt> {
    const { admissionId, flowId } = input;
    return this.authorized(host, input, async (tx, launch) => {
      const row = await readAdmission(tx, launch.launchHash, true);
      if (!row || row.admission_id !== admissionId) throw conflict();
      const { receipt, descriptor } = decodeAdmission(launch, row);
      if (receipt.flowId === flowId) return receipt;
      if (receipt.flowId !== null) throw conflict();
      await verifyMirror(tx, flowId, admissionId, descriptor);
      if (!await bindAdmission(tx, row, flowId)) throw conflict();
      return { ...receipt, flowId };
    });
  }
}
