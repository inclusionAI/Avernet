import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isRolloutDecimalId } from '../contracts/workflow-instance-rollout.js';
import { WorkflowLaunchError, type WorkflowLaunchHost } from '../contracts/workflow-launch.js';
import {
  readActiveLaunchDeployment, readLaunchDeployment, readLaunchDeploymentByTag, type Deployment,
} from '../repositories/workflow-launch.js';
import { assertLosslessJson } from './lossless-json-validation.js';
import { validPackGitId } from './pack-git-prepared.js';
import { projectWorkflowSnapshot } from './workflow-snapshot-projection.js';

const positive = (value: number) => Number.isSafeInteger(value) && value > 0;
const invalid = () => new WorkflowLaunchError(409, 'BOUND_RELEASE_INVALID');

export async function readPublishedLaunchRelease(tx: IDatabase, workflowId: string, releaseId: string,
  write: boolean, resolveCommit: WorkflowLaunchHost['resolveCommit']) {
  const deployment = await readLaunchDeployment(tx, releaseId, write);
  if (!deployment || deployment.release_id !== releaseId) throw invalid();
  return verifyPublication(tx, workflowId, deployment, resolveCommit);
}

/** A rollback has its own audit identity, but executes the original deploy's
 * immutable Pack. Neither its audit number nor from_deploy_number is a tag selector. */
export async function readActiveLaunchRelease(tx: IDatabase, workflowId: string, write: boolean,
  resolveCommit: WorkflowLaunchHost['resolveCommit']) {
  const active = await readActiveLaunchDeployment(tx, workflowId, write);
  if (!active || active.workflow_id !== workflowId || !isRolloutDecimalId(active.release_id)
    || !positive(active.deploy_number) || !active.tag_name || (active.action !== 'deploy' && active.action !== 'rollback')
    || (active.from_deploy_number !== null && !positive(active.from_deploy_number))) throw invalid();

  const original = await readLaunchDeploymentByTag(tx, workflowId, active.tag_name, write);
  if (!original || original.tag_name !== active.tag_name || original.from_deploy_number !== null
    || original.pack_id !== active.pack_id || original.version !== active.version || original.spec_json !== active.spec_json
    || (active.action === 'deploy' && original.release_id !== active.release_id)) throw invalid();
  const published = await verifyPublication(tx, workflowId, original, resolveCommit);
  return { published, activation: { activeId: active.release_id, activeAction: active.action,
    activeDeployNumber: active.deploy_number, fromDeployNumber: active.from_deploy_number } };
}

async function verifyPublication(tx: IDatabase, workflowId: string, deployment: Deployment,
  resolveCommit: WorkflowLaunchHost['resolveCommit']) {
  const releaseId = deployment.release_id;
  if (!isRolloutDecimalId(releaseId) || deployment.workflow_id !== workflowId
    || deployment.action !== 'deploy' || !validPackGitId(workflowId) || !validPackGitId(deployment.pack_id)
    || !positive(deployment.deploy_number) || !positive(deployment.version)
    || typeof deployment.spec_json !== 'string' || deployment.spec_json.includes('\uFFFD')
    || deployment.tag_name !== `deploy/${workflowId}/#${deployment.deploy_number}`) {
    throw invalid();
  }
  const { pack_id: packId, tag_name: tagName, deploy_number: deployNumber, version, spec_json: specJson } = deployment;
  // Validate the exact workflow document but never replace the deployed bytes
  // with a normalized or reserialized snapshot, or persist them in the journal.
  try {
    assertLosslessJson(specJson);
    const spec = JSON.parse(specJson);
    if (spec.packId !== undefined && spec.packId !== packId) throw new Error('Pack mismatch');
    projectWorkflowSnapshot(workflowId, spec);
  } catch { throw invalid(); }
  const published = Object.freeze({ workflowId, releaseId, packId, deployNumber, version, tagName, specJson });
  const commit = await resolveCommit(tx, published);
  if (typeof commit !== 'string' || !/^[0-9a-f]{40}$/.test(commit)) throw new WorkflowLaunchError(503, 'RELEASE_COMMIT_UNAVAILABLE');
  return { ...published, commit };
}
