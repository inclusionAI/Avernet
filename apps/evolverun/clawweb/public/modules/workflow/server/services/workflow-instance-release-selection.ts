import {
  isExactRolloutIdentifier,
  isExactWorkflowInstanceRolloutScope,
  isRolloutDecimalId,
  type WorkflowInstanceRolloutBinding,
  type WorkflowInstanceRolloutScope,
} from '../contracts/workflow-instance-rollout.js';

export type RolloutSide = Readonly<{
  botPublicationId: string;
  baasOnlinePublishId: string;
  workflowReleaseId: string;
}>;

export type InstanceRollout = Readonly<{
  scope: WorkflowInstanceRolloutScope;
  bindingRevision: string;
  previous: RolloutSide;
  target: RolloutSide;
  // These are admission/coordinator phases, not OCB publication status or progress display labels.
  phase: 'rolling' | 'draining' | 'closed' | 'rolling_back';
}>;

/** Internal input assembled by a process-eligibility authority. Never decode this type from a request body. */
export type ServingProcessEvidence = Readonly<{
  scope: WorkflowInstanceRolloutScope;
  deviceId: string;
  generation: string;
  stage: 'verify' | 'online';
  eligibility: 'admitted' | 'not_admitted';
  botPublicationId: string;
  baasOnlinePublishId: string;
  rolloutOnlinePublishId: string;
  bindingRevision: string;
}>;

export type InstanceReleaseSelectionInput = Readonly<{
  binding: WorkflowInstanceRolloutBinding | null;
  rollout: InstanceRollout | null;
  process: ServingProcessEvidence | null;
}>;

type Rejection = 'BINDING_NOT_EXECUTABLE' | 'ROLLOUT_NOT_ACTIVE' | 'BINDING_MISMATCH' |
  'PROCESS_NOT_ELIGIBLE' | 'OLD_PROCESS_RETIRED';

type ReleaseSelection =
  | { kind: 'candidate'; workflowReleaseId: string }
  | { kind: 'rejected'; reason: Rejection };

const sameScope = (left: WorkflowInstanceRolloutScope, right: WorkflowInstanceRolloutScope): boolean => (
  left.permissionId === right.permissionId && left.botId === right.botId && left.ownerId === right.ownerId &&
  left.workflowId === right.workflowId && left.env === right.env
);

const matchesOnlineAttempt = (process: ServingProcessEvidence, side: RolloutSide): boolean => (
  process.botPublicationId === side.botPublicationId && process.baasOnlinePublishId === side.baasOnlinePublishId
);

const reject = (reason: Rejection): ReleaseSelection => ({ kind: 'rejected', reason });

/**
 * Select a candidate for a NEW run during one linked fixed-to-fixed rollout.
 * This neither authenticates a process nor admits/starts a run. The eventual
 * writer must revalidate the binding, linkage and current process eligibility at
 * durable admission. Never use this result to change or recover an existing run.
 */
export function selectWorkflowInstanceRelease({ binding, rollout, process }: InstanceReleaseSelectionInput): ReleaseSelection {
  if (!binding || binding.canExecute !== true || binding.enabled !== true || binding.mode !== 'lock') {
    return reject('BINDING_NOT_EXECUTABLE');
  }
  if (!rollout || (rollout.phase !== 'rolling' && rollout.phase !== 'draining')) {
    return reject('ROLLOUT_NOT_ACTIVE');
  }

  const { scope } = binding;
  const { previous, target } = rollout;
  if (
    !isExactWorkflowInstanceRolloutScope(scope) || !sameScope(scope, rollout.scope) ||
    !isRolloutDecimalId(rollout.bindingRevision) || binding.bindingRevision !== rollout.bindingRevision ||
    ![previous.workflowReleaseId, target.workflowReleaseId].every(isRolloutDecimalId) ||
    ![previous.botPublicationId, target.botPublicationId, previous.baasOnlinePublishId, target.baasOnlinePublishId].every(isExactRolloutIdentifier) ||
    binding.previousReleaseId !== previous.workflowReleaseId || binding.primaryReleaseId !== target.workflowReleaseId ||
    previous.botPublicationId === target.botPublicationId || previous.baasOnlinePublishId === target.baasOnlinePublishId ||
    previous.workflowReleaseId === target.workflowReleaseId
  ) return reject('BINDING_MISMATCH');

  if (
    !process || !sameScope(scope, process.scope) || process.stage !== 'online' || process.eligibility !== 'admitted' ||
    !isExactRolloutIdentifier(process.deviceId) || !isExactRolloutIdentifier(process.generation) ||
    process.bindingRevision !== rollout.bindingRevision || process.rolloutOnlinePublishId !== target.baasOnlinePublishId
  ) return reject('PROCESS_NOT_ELIGIBLE');

  if (matchesOnlineAttempt(process, target)) return { kind: 'candidate', workflowReleaseId: target.workflowReleaseId };
  if (!matchesOnlineAttempt(process, previous)) return reject('PROCESS_NOT_ELIGIBLE');
  return rollout.phase === 'rolling'
    ? { kind: 'candidate', workflowReleaseId: previous.workflowReleaseId }
    : reject('OLD_PROCESS_RETIRED');
}
