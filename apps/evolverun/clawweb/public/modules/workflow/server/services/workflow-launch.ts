import { createHash, randomBytes } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isExactRolloutIdentifier, isRolloutDecimalId } from '../contracts/workflow-instance-rollout.js';
import {
  WorkflowLaunchError, type AdmitInput, type BindInput, type BoundWorkflowRelease, type LaunchCandidate,
  type LaunchInput, type LaunchReceipt, type LaunchFollow, type WorkflowLaunchHost,
} from '../contracts/workflow-launch.js';
import {
  bindAdmission, insertAdmission, lockLaunchMirror, readAdmission, readLaunchGrant,
  type AdmissionRow, type Grant,
} from '../repositories/workflow-launch.js';
import { assertLosslessJson } from './lossless-json-validation.js';
import { readActiveLaunchRelease, readPublishedLaunchRelease } from './workflow-launch-release.js';
import { selectLaunchSide } from './workflow-rollout-lifecycle.js';

type Scope = Pick<WorkflowLaunchHost, 'tenantId' | 'env' | 'botId' | 'ownerId'> & { workflowId: string };
type Launch = { scope: Scope; launchHash: string; requestHash: string };
type Evidence = Scope & Omit<BoundWorkflowRelease, 'specJson'> & {
  permissionId: string; generation: string; bindingRevision: string; specHash: string;
  serving?: { deviceId: string; botPublicationId: string; baasOnlinePublishId: string };
  boundSide?: { side: 'primary' | 'previous'; primary: string | null; previous: string | null };
  follow?: { bindingEnabled: number | null; activeId: string; activeAction: string;
    activeDeployNumber: number; fromDeployNumber: number | null };
};
type Descriptor = Evidence & Pick<AdmitInput, 'candidateHash' | 'packDigest' | 'workflowDigest'>;

const sha256 = (text: string) => createHash('sha256').update(text).digest('hex');
const identifier = (value: unknown) => isExactRolloutIdentifier(value) && !/[\u0000-\u001f\u007f\ufffd]/.test(value);
const hash = (value: unknown) => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const digest = (value: unknown) => typeof value === 'string' && /^sha256:[0-9a-f]{64}$/.test(value);
const denied = () => new WorkflowLaunchError(403, 'LAUNCH_NOT_AUTHORIZED');
const conflict = () => new WorkflowLaunchError(409, 'LAUNCH_BIND_CONFLICT');
const unavailable = () => new WorkflowLaunchError(503, 'LAUNCH_UNAVAILABLE');

export function workflowLaunchIdentityHash(host: WorkflowLaunchHost, { workflowId, launchKey }: LaunchInput): string {
  if (!host) throw denied();
  const { tenantId, env, botId, ownerId } = host;
  if (![tenantId, env, botId, ownerId].every(identifier)) throw denied();
  // A retry survives replacement of the serving process or physical permission.
  return sha256(JSON.stringify(['workflow-launch-v1', tenantId, env, botId, ownerId, workflowId, launchKey]));
}

function launchFor(host: WorkflowLaunchHost, input: LaunchInput): Launch {
  const launchHash = workflowLaunchIdentityHash(host, input);
  const { tenantId, env, botId, ownerId } = host;
  return { scope: { tenantId, env, botId, ownerId, workflowId: input.workflowId }, launchHash, requestHash: input.requestHash };
}

function fingerprint(launch: Launch, e: Evidence): string {
  // Append only for durable follow. Existing lock candidates and stored receipts
  // must retain their v1 fingerprint, even after a host opts in.
  return sha256(JSON.stringify(['workflow-launch-candidate-v1', launch.launchHash, launch.requestHash,
    e.permissionId, e.generation, e.bindingRevision, e.releaseId, e.packId, e.deployNumber, e.version,
    e.tagName, e.specHash, e.commit, ...(e.serving ? [e.serving.deviceId, e.serving.botPublicationId, e.serving.baasOnlinePublishId] : []),
    ...(e.follow ? ['follow', e.follow.bindingEnabled, e.follow.activeId, e.follow.activeAction,
      e.follow.activeDeployNumber, e.follow.fromDeployNumber] : []),
    ...(e.boundSide ? ['bound-run', e.boundSide.side, e.boundSide.primary, e.boundSide.previous] : [])]));
}

function followSource(grant: Grant): LaunchFollow['source'] | undefined {
  if (grant.primary_release_id !== null || grant.previous_release_id !== null) return;
  if (grant.version_mode === null && grant.binding_enabled === null && grant.binding_revision === null) return 'unconfigured';
  if (grant.version_mode === 'follow' && grant.binding_enabled === 1
    && isRolloutDecimalId(grant.binding_revision)) return 'configured';
}

// Older hosts admitted disabled follow grants. Their frozen evidence is valid
// for replay and bind, never for authorizing a new launch.
function validStoredBinding(d: Descriptor): boolean {
  if (d.follow === undefined) return isRolloutDecimalId(d.bindingRevision);
  if (!d.follow || !isRolloutDecimalId(d.follow.activeId)) return false;
  if (d.follow.bindingEnabled === null) return d.bindingRevision === 'unconfigured';
  return (d.follow.bindingEnabled === 0 || d.follow.bindingEnabled === 1) && isRolloutDecimalId(d.bindingRevision);
}

async function candidateFor(tx: IDatabase, host: WorkflowLaunchHost, launch: Launch, write: boolean, boundRun = false) {
  const { scope } = launch;
  const { workflowId } = scope;
  if (boundRun && typeof host.authorizeBoundRun !== 'function') throw unavailable();
  const authority = boundRun ? await host.authorizeBoundRun!(tx, workflowId) : await host.authorizeNew(tx, workflowId);
  if (!authority || !isRolloutDecimalId(authority.permissionId) || !identifier(authority.generation)) throw denied();
  const { permissionId, generation } = authority;
  const grant = await readLaunchGrant(tx, permissionId, write);
  // SQL collation, inherited grants and wildcard identities are not authority.
  if (!grant || grant.permission_id !== permissionId || grant.bot_id !== scope.botId || grant.bot_owner_id !== scope.ownerId
    || grant.workflow_id !== workflowId || grant.env !== scope.env || grant.can_execute !== 1) throw denied();
  // Admission reads the grant under lock. Disabling it invalidates even a
  // previously prepared candidate with the same revision and release.
  if (grant.binding_enabled === 0) {
    throw new WorkflowLaunchError(409, write ? 'LAUNCH_CANDIDATE_CHANGED' : 'STABLE_BINDING_REQUIRED');
  }
  let boundSide: Evidence['boundSide'];
  let side: string | null;
  if (boundRun) {
    if (!('side' in authority) || (authority.side !== 'primary' && authority.side !== 'previous')) throw denied();
    const process = authority.process;
    if (process !== undefined && (!process || process.generation !== generation || process.stage !== 'online' || process.eligibility !== 'admitted'
      || ![process.deviceId, process.botPublicationId, process.baasOnlinePublishId].every(identifier))) throw denied();
    const primary = grant.primary_release_id, previous = grant.previous_release_id;
    if (previous !== null && (!isRolloutDecimalId(previous) || !isRolloutDecimalId(primary) || previous === primary)) throw conflict();
    if (authority.side === 'previous' && previous === null) throw conflict();
    // The host owns process/side eligibility. This path never opens the legacy rollout table.
    boundSide = { side: authority.side, primary, previous };
    side = authority.side === 'primary' ? primary : previous;
  } else {
    side = await selectLaunchSide(tx, { permissionId, botId: scope.botId, ownerId: scope.ownerId, workflowId, env: scope.env },
      scope.tenantId, grant, generation, authority.process, write, host.admitFollow === true);
  }
  // Only a confirmed *executable* grant can mean follow. Never reinterpret a
  // partially corrupted lock, missing authorization, or failed query as a default.
  const source = side === null ? followSource(grant) : undefined;
  // A revoked or foreign-environment grant may have missed first-publication
  // pinning. Do not let a restored service follower float to a later release.
  if (source === 'configured' && (boundRun || authority.process || host.canFollowPublished)
    && await host.canFollowPublished?.(tx) !== true) {
    throw new WorkflowLaunchError(409, write ? 'LAUNCH_CANDIDATE_CHANGED' : 'STABLE_BINDING_REQUIRED');
  }
  const resolveCommit: WorkflowLaunchHost['resolveCommit'] = (db, row) => host.resolveCommit(db, row);
  let published: BoundWorkflowRelease;
  let bindingRevision: string;
  let follow: Evidence['follow'];
  if (source && (boundRun || host.admitFollow === true)) {
    const selection = await readActiveLaunchRelease(tx, workflowId, write, resolveCommit);
    published = selection.published;
    bindingRevision = grant.binding_revision ?? 'unconfigured';
    follow = { bindingEnabled: grant.binding_enabled, ...selection.activation };
  } else if (source && !write) {
    return { follow: { kind: 'follow', source } as const };
  } else if (grant.binding_enabled === 1 && grant.version_mode === 'lock'
    && isRolloutDecimalId(grant.binding_revision) && isRolloutDecimalId(side)) {
    published = await readPublishedLaunchRelease(tx, workflowId, side, write, resolveCommit);
    bindingRevision = grant.binding_revision;
  } else {
    throw new WorkflowLaunchError(409, 'STABLE_BINDING_REQUIRED');
  }

  const { releaseId, packId, deployNumber, version, tagName, specJson, commit } = published;
  const evidence: Evidence = { ...scope, permissionId, generation, bindingRevision, releaseId, packId,
    deployNumber, version, tagName, specHash: sha256(specJson), commit, follow, boundSide,
    ...(authority.process ? { serving: { deviceId: authority.process.deviceId, botPublicationId: authority.process.botPublicationId,
      baasOnlinePublishId: authority.process.baasOnlinePublishId } } : {}) };
  const candidate: LaunchCandidate = { kind: 'candidate', candidateHash: fingerprint(launch, evidence),
    bindingRevision, release: published };
  return { candidate, evidence };
}

function decodeAdmission(launch: Launch, row: AdmissionRow) {
  if (row.launch_hash !== launch.launchHash || !hash(row.admission_id)) throw unavailable();
  if (row.request_hash !== launch.requestHash) throw new WorkflowLaunchError(409, 'LAUNCH_INTENT_CONFLICT');
  const d: Descriptor = JSON.parse(row.descriptor_json);
  const { scope } = launch;
  if (!d || d.tenantId !== scope.tenantId || d.env !== scope.env || d.botId !== scope.botId
    || d.ownerId !== scope.ownerId || d.workflowId !== scope.workflowId || !isRolloutDecimalId(d.permissionId)
    || !identifier(d.generation) || !isRolloutDecimalId(d.releaseId) || !validStoredBinding(d)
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
export function workflowSnapshotDigest(snapshot: unknown): string {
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

/** A prepared release or replay is never an execution right. Only the durable insert winner may dispatch. */
export class WorkflowLaunchService {
  constructor(private readonly db: IDatabase) {}

  private async authorized<T>(host: WorkflowLaunchHost, input: LaunchInput,
    operation: (tx: IDatabase, launch: Launch) => Promise<T>): Promise<T> {
    if (!host || typeof host.authorizeReceipt !== 'function') throw denied();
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

  /** A fresh immutable release selection, never a receipt lookup or execution grant. */
  resolve(host: WorkflowLaunchHost, input: LaunchInput): Promise<LaunchCandidate> {
    return this.db.transaction(tx => this.resolveInTransaction(tx, host, input)).catch(error => {
      if (error instanceof WorkflowLaunchError) throw error;
      throw unavailable();
    });
  }

  /** The registration caller owns tx and must retain it through the Run INSERT.
   * Current reads also fence the selected grant and release on MySQL. */
  async resolveInTransaction(tx: IDatabase, host: WorkflowLaunchHost, input: LaunchInput): Promise<LaunchCandidate> {
    const result = await candidateFor(tx, host, launchFor(host, input), true, true);
    if (!result.candidate) throw unavailable();
    return result.candidate;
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
