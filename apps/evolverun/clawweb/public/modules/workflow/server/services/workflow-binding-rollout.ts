import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isDeepStrictEqual } from 'node:util';
import { WorkflowLaunchError } from '../contracts/workflow-launch.js';
import { isExactRolloutIdentifier, isExactWorkflowInstanceRolloutScope, isRolloutDecimalId } from '../contracts/workflow-instance-rollout.js';
import { readLaunchGrant } from '../repositories/workflow-launch.js';
import { readPublishedLaunchRelease } from './workflow-launch-release.js';
import type { RolloutAuthority, RolloutEvent, RolloutPlan } from './workflow-rollout-lifecycle.js';
import type { RolloutSide } from './workflow-instance-release-selection.js';

export type BindingRolloutPhase = 'rolling' | 'draining' | 'closed' | 'rolling_back' | 'restored';
/** Store this in the existing publication's ext, not a new workflow table. */
export type BindingRolloutState = { restoredOnlineId: string | null; plan: RolloutPlan; phase: BindingRolloutPhase; revision: string };
const conflict = () => new WorkflowLaunchError(409, 'ROLLOUT_STATE_CONFLICT');
const integer = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? 'SIGNED' : 'INTEGER';
const complete = (phase: BindingRolloutPhase) => phase === 'closed' || phase === 'restored';
const winner = (record: BindingRolloutState) => record.phase === 'restored'
  ? { ...record.plan.previous, baasOnlinePublishId: record.restoredOnlineId! } : record.plan.target;
const sameAttempt = (a: Pick<RolloutSide, 'botPublicationId' | 'baasOnlinePublishId'>, b: RolloutSide) =>
  a.botPublicationId === b.botPublicationId && a.baasOnlinePublishId === b.baasOnlinePublishId;
export function validateBindingRolloutPlan(plan: RolloutPlan) {
  const { previous, target } = plan;
  if (!isExactRolloutIdentifier(plan.tenantId) || !plan.scope || !isExactWorkflowInstanceRolloutScope(plan.scope)
    || !isRolloutDecimalId(plan.expectedRevision) || !previous || !target
    || ![previous, target].every(side => isRolloutDecimalId(side.workflowReleaseId)
      && isExactRolloutIdentifier(side.botPublicationId) && isExactRolloutIdentifier(side.baasOnlinePublishId))
    || previous.workflowReleaseId === target.workflowReleaseId || previous.botPublicationId === target.botPublicationId
    || previous.baasOnlinePublishId === target.baasOnlinePublishId) throw conflict();
}

const phaseFor: Record<RolloutEvent, BindingRolloutPhase> = {
  online_started: 'rolling', online_succeeded: 'draining', old_traffic_stopped: 'closed',
  stop_target: 'rolling_back', previous_restored: 'restored',
};
const successors: Record<BindingRolloutPhase, BindingRolloutPhase[]> = {
  rolling: ['draining', 'rolling_back'], draining: ['closed', 'rolling_back'],
  rolling_back: ['restored', 'draining'], restored: [], closed: ['rolling_back'],
};

/** Change the existing permission under its row lock. The caller must hold
 * the publication/retirement fence in this same transaction, and persist the
 * returned state in the existing publication ext BEFORE committing. No launch,
 * instance-rollout or intent table is accessed by this transition. */
export async function applyBoundWorkflowRollout(tx: IDatabase, input: RolloutPlan,
  current: BindingRolloutState | null, event: RolloutEvent, authority: RolloutAuthority,
  restoredOnlineId?: string): Promise<BindingRolloutState> {
  return transitionBindingRollout(tx, input, async () => current, event, authority, restoredOnlineId);
}

/** Shared transition for the historical journal adapter. New callers use the
 * publication-backed API above. */
export async function transitionBindingRollout(tx: IDatabase, input: RolloutPlan,
  readState: () => Promise<BindingRolloutState | null>, event: RolloutEvent, authority: RolloutAuthority,
  restoredOnlineId?: string): Promise<BindingRolloutState> {
  const plan = structuredClone(input);
  validateBindingRolloutPlan(plan);
  const { scope, target, previous } = plan;
  if (!Object.hasOwn(phaseFor, event)) throw conflict();
  const phase = phaseFor[event];
  if (phase === 'restored' ? (!isExactRolloutIdentifier(restoredOnlineId) || restoredOnlineId.length > 128
    || [previous.baasOnlinePublishId, target.baasOnlinePublishId].includes(restoredOnlineId)) : restoredOnlineId !== undefined) throw conflict();
  if (await authority.confirm(tx, structuredClone(plan), event, restoredOnlineId) !== true) throw new WorkflowLaunchError(403, 'ROLLOUT_EVENT_NOT_VERIFIED');
  const grant = await readLaunchGrant(tx, scope.permissionId, true);
  if (!grant || grant.permission_id !== scope.permissionId || grant.bot_id !== scope.botId || grant.bot_owner_id !== scope.ownerId
    || grant.workflow_id !== scope.workflowId || grant.env !== scope.env || !isRolloutDecimalId(grant.binding_revision)) throw conflict();
  const current = await readState();
  if (current) {
    validateBindingRolloutPlan(current.plan);
    if (current.plan.tenantId !== plan.tenantId || !isDeepStrictEqual(current.plan.scope, scope)
      || !isRolloutDecimalId(current.revision) || !Object.hasOwn(successors, current.phase)
      || (current.phase === 'restored' ? (!isExactRolloutIdentifier(current.restoredOnlineId)
        || [current.plan.previous.baasOnlinePublishId, current.plan.target.baasOnlinePublishId].includes(current.restoredOnlineId))
        : current.restoredOnlineId !== null)) throw conflict();
  }
  const same = current && isDeepStrictEqual(current.plan, plan);
  if (same && current.phase === phase && current.revision === grant.binding_revision) {
    if (current.restoredOnlineId !== (restoredOnlineId ?? null)) throw conflict();
    return current;
  }
  // The first poll may occur after a small deployment has already
  // completed. Start directly in target-only mode, never reopen old traffic.
  const stopping = phase === 'rolling_back';
  const recoveredBeforeStart = phase === 'draining' && same && current.phase === 'rolling_back'
    && grant.previous_release_id === null && grant.binding_revision === plan.expectedRevision;
  const firstObservation = phase === 'rolling' || ((phase === 'draining' || stopping) && !same) || recoveredBeforeStart;
  const locked = grant.version_mode === 'lock' && grant.binding_enabled === 1;
  // A separately edited policy after successful cutover belongs to its
  // editor. Withdraw the target process, never undo that policy on rollback.
  // A missed transition also starts stopped; never expose a temporary target.
  const keepPolicy = (stopping && (firstObservation || (current?.phase === 'closed'
    && (current.revision !== grant.binding_revision || !locked || grant.primary_release_id !== target.workflowReleaseId))))
    || (phase === 'restored' && current?.phase === 'rolling_back' && grant.previous_release_id === null);
  if (firstObservation) {
    if (!locked || grant.binding_revision !== plan.expectedRevision || grant.previous_release_id !== null
      || (!stopping && grant.can_execute !== 1) || grant.primary_release_id !== previous.workflowReleaseId
      || (current && !recoveredBeforeStart && (!complete(current.phase) || !sameAttempt(previous, winner(current))))) throw conflict();
  } else {
    if (!same || !successors[current.phase].includes(phase)) throw conflict();
    const afterClose = stopping && current.phase === 'closed';
    if ((!afterClose && current.revision !== grant.binding_revision)
      || (afterClose && BigInt(grant.binding_revision) < BigInt(current.revision))
      || (!keepPolicy && (current.revision !== grant.binding_revision || !locked || grant.primary_release_id !== target.workflowReleaseId))
      || grant.previous_release_id !== (afterClose || keepPolicy ? null : previous.workflowReleaseId)) throw conflict();
  }
  const next = phase === 'restored' ? previous : target;
  const check = stopping ? [] : firstObservation ? [previous, target] : keepPolicy ? [] : [next];
  for (const side of check) await readPublishedLaunchRelease(tx, scope.workflowId, side.workflowReleaseId, true,
    (db, release) => authority.resolveCommit(db, release));
  // A policy-only withdrawal needs no ACL mutation; the row lock makes
  // the denial visible at exactly the same boundary as the host intent.
  const revision = keepPolicy ? grant.binding_revision : String(BigInt(grant.binding_revision) + 1n);
  if (!isRolloutDecimalId(revision)) throw conflict();
  const now = tx.dialect.now();
  const type = integer(tx);
  if (!keepPolicy) {
    const acl = await tx.exec(`UPDATE bot_workflow_permissions SET previous_release_id = CAST(? AS ${type}),
      primary_release_id = CAST(? AS ${type}), binding_revision = CAST(? AS ${type}), gmt_modified = ?
      WHERE id = CAST(? AS ${type}) AND binding_revision = CAST(? AS ${type})`,
    [complete(phase) ? null : previous.workflowReleaseId, next.workflowReleaseId, revision, now, scope.permissionId, grant.binding_revision]);
    if (acl.affectedRows !== 1) throw conflict();
  }
  return { plan, phase, revision, restoredOnlineId: restoredOnlineId ?? null };
}
