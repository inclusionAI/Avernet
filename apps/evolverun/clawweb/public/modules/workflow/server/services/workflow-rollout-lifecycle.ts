import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isDeepStrictEqual } from 'node:util';
import { WorkflowLaunchError, type LaunchProcess } from '../contracts/workflow-launch.js';
import { isExactRolloutIdentifier, isExactWorkflowInstanceRolloutScope, isRolloutDecimalId,
  type WorkflowInstanceRolloutScope } from '../contracts/workflow-instance-rollout.js';
import { isMissingLegacyTable } from '../repositories/legacy-retry-write-fence.js';
import { readLaunchGrant, type Grant } from '../repositories/workflow-launch.js';
import { selectWorkflowInstanceRelease, type RolloutSide } from './workflow-instance-release-selection.js';
import { readPublishedLaunchRelease } from './workflow-launch-release.js';

export type RolloutPlan = Readonly<{
  tenantId: string; scope: WorkflowInstanceRolloutScope;
  /** Revision BEFORE the first transition. Identity of this particular plan. */
  expectedRevision: string; previous: RolloutSide; target: RolloutSide;
}>;
type Phase = 'rolling' | 'draining' | 'closed' | 'rolling_back' | 'restored';
type RecordState = { restoredOnlineId: string | null; plan: RolloutPlan; phase: Phase; revision: string };
export type RolloutEvent = 'online_started' | 'online_succeeded' | 'old_traffic_stopped' | 'stop_target' | 'previous_restored';
export type RolloutAuthority = {
  /** Lock and verify the exact publication pair and event, not just the visible Bot status. */
  confirm(tx: IDatabase, plan: RolloutPlan, event: RolloutEvent, restoredOnlineId?: string): Promise<boolean>;
  resolveCommit: Parameters<typeof readPublishedLaunchRelease>[4];
};
const conflict = () => new WorkflowLaunchError(409, 'ROLLOUT_STATE_CONFLICT');
const integer = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? 'SIGNED' : 'INTEGER';
const complete = (phase: Phase) => phase === 'closed' || phase === 'restored';
const winner = (record: RecordState) => record.phase === 'restored'
  ? { ...record.plan.previous, baasOnlinePublishId: record.restoredOnlineId! } : record.plan.target;
const sameAttempt = (a: Pick<RolloutSide, 'botPublicationId' | 'baasOnlinePublishId'>, b: RolloutSide) =>
  a.botPublicationId === b.botPublicationId && a.baasOnlinePublishId === b.baasOnlinePublishId;
function validate(plan: RolloutPlan) {
  const { previous, target } = plan;
  if (!isExactRolloutIdentifier(plan.tenantId) || !plan.scope || !isExactWorkflowInstanceRolloutScope(plan.scope)
    || !isRolloutDecimalId(plan.expectedRevision) || !previous || !target
    || ![previous, target].every(side => isRolloutDecimalId(side.workflowReleaseId)
      && isExactRolloutIdentifier(side.botPublicationId) && isExactRolloutIdentifier(side.baasOnlinePublishId))
    || previous.workflowReleaseId === target.workflowReleaseId || previous.botPublicationId === target.botPublicationId
    || previous.baasOnlinePublishId === target.baasOnlinePublishId) throw conflict();
}

/** Always lock the matching permission first. This also serializes concurrent starts on an absent plan. */
async function readCurrent(tx: IDatabase, scope: WorkflowInstanceRolloutScope, tenantId: string, write: boolean) {
  const lock = write && tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  const [row] = await tx.query<{ phase: Phase; revision: string; plan_json: string; restored_online_id: string | null }>(
    `SELECT phase, restored_online_id, CAST(binding_revision AS CHAR) AS revision, plan_json FROM workflow_instance_rollouts
       WHERE permission_id = CAST(? AS ${integer(tx)})${lock}`, [scope.permissionId]);
  if (!row) return null;
  const plan: RolloutPlan = JSON.parse(row.plan_json);
  validate(plan);
  if (tenantId !== plan.tenantId || !isDeepStrictEqual(plan.scope, scope) || !isRolloutDecimalId(row.revision)
    || !['rolling', 'draining', 'closed', 'rolling_back', 'restored'].includes(row.phase)) throw conflict();
  if (row.phase === 'restored' && (!isExactRolloutIdentifier(row.restored_online_id)
    || [plan.previous.baasOnlinePublishId, plan.target.baasOnlinePublishId].includes(row.restored_online_id))) throw conflict();
  return { plan, phase: row.phase, revision: row.revision, restoredOnlineId: row.restored_online_id };
}

const phaseFor: Record<RolloutEvent, Phase> = {
  online_started: 'rolling', online_succeeded: 'draining', old_traffic_stopped: 'closed',
  stop_target: 'rolling_back', previous_restored: 'restored',
};
const successors: Record<Phase, Phase[]> = {
  rolling: ['draining', 'rolling_back'], draining: ['closed', 'rolling_back'],
  rolling_back: ['restored', 'draining'], restored: [], closed: ['rolling_back'],
};

/** Internal control-plane consumer. Never accept an engine/browser assertion as an event. */
export class WorkflowRolloutLifecycle {
  constructor(private readonly db: IDatabase, private readonly authority: RolloutAuthority) {}
  async apply(input: RolloutPlan, event: RolloutEvent, restoredOnlineId?: string): Promise<RecordState> {
    const snapshot = structuredClone(input);
    return this.db.transaction(tx => this.applyInTransaction(tx, snapshot, event, restoredOnlineId));
  }

  /** Trusted callers can atomically persist the intent and its initial fence.
   * The supplied transaction must be the same connection as the intent writer. */
  async applyInTransaction(tx: IDatabase, input: RolloutPlan, event: RolloutEvent, restoredOnlineId?: string): Promise<RecordState> {
    const plan = structuredClone(input);
    validate(plan);
    const { scope, target, previous } = plan;
    if (!Object.hasOwn(phaseFor, event)) throw conflict();
    const phase = phaseFor[event];
    if (phase === 'restored' ? (!isExactRolloutIdentifier(restoredOnlineId) || restoredOnlineId.length > 128
      || [previous.baasOnlinePublishId, target.baasOnlinePublishId].includes(restoredOnlineId)) : restoredOnlineId !== undefined) throw conflict();
    if (await this.authority.confirm(tx, structuredClone(plan), event, restoredOnlineId) !== true) throw new WorkflowLaunchError(403, 'ROLLOUT_EVENT_NOT_VERIFIED');
    const grant = await readLaunchGrant(tx, scope.permissionId, true);
    if (!grant || grant.permission_id !== scope.permissionId || grant.bot_id !== scope.botId || grant.bot_owner_id !== scope.ownerId
      || grant.workflow_id !== scope.workflowId || grant.env !== scope.env || !isRolloutDecimalId(grant.binding_revision)) throw conflict();
    const current = await readCurrent(tx, scope, plan.tenantId, true);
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
      (db, release) => this.authority.resolveCommit(db, release));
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
    const values = [revision, phase, restoredOnlineId ?? null, JSON.stringify(plan), now, scope.permissionId];
    const saved = current ? await tx.exec(`UPDATE workflow_instance_rollouts SET binding_revision = CAST(? AS ${type}), phase = ?, restored_online_id = ?,
      plan_json = ?, gmt_modified = ? WHERE permission_id = CAST(? AS ${type}) AND binding_revision = CAST(? AS ${type})`,
    [...values, current.revision]) : await tx.exec(`INSERT INTO workflow_instance_rollouts
      (binding_revision,phase,restored_online_id,plan_json,gmt_modified,permission_id) VALUES (CAST(? AS ${type}),?,?,?,?,CAST(? AS ${type}))`, values);
    if (saved.affectedRows !== 1) throw conflict();
    return { plan, phase, revision, restoredOnlineId: restoredOnlineId ?? null };
  }
}

/** Terminal plans are fences, never active rollouts. Even after clearing previous_release_id,
 * a misrouted retired process must not execute the winner's YAML. */
export async function selectLaunchSide(tx: IDatabase, scope: WorkflowInstanceRolloutScope, tenantId: string,
  grant: Grant, generation: string, process: LaunchProcess | undefined, write: boolean, durableFollow: boolean) {
  // v174 hosts predate process enrollment. Only a positively absent v175 table
  // permits their stable path. Never skip a present terminal fence or mask a DB error.
  const current = await readCurrent(tx, scope, tenantId, write).catch(error => {
    if (process === undefined && !durableFollow && grant.previous_release_id === null
      && isMissingLegacyTable(tx, error, 'workflow_instance_rollouts')) return null;
    throw error;
  });
  if (process && (process.generation !== generation || process.stage !== 'online' || process.eligibility !== 'admitted'
    || ![process.deviceId, process.botPublicationId, process.baasOnlinePublishId].every(isExactRolloutIdentifier))) throw conflict();
  if (!current) {
    if (process?.requiresRollout) throw new WorkflowLaunchError(409, 'ROLLOUT_NOT_READY');
    if (grant.previous_release_id !== null) throw conflict();
    return grant.primary_release_id;
  }
  if (!process) throw new WorkflowLaunchError(403, 'PROCESS_EVIDENCE_REQUIRED');
  if (complete(current.phase)) {
    if (grant.previous_release_id !== null || !sameAttempt(process, winner(current))) throw new WorkflowLaunchError(409, 'PROCESS_RETIRED');
    return grant.primary_release_id;
  }
  if (current.phase === 'rolling_back') throw new WorkflowLaunchError(409, 'ROLLOUT_STOPPED');
  const selected = selectWorkflowInstanceRelease({
    binding: { scope, canExecute: grant.can_execute === 1, enabled: grant.binding_enabled === 1, mode: grant.version_mode === 'lock' ? 'lock' : null,
      bindingRevision: grant.binding_revision, primaryReleaseId: grant.primary_release_id, previousReleaseId: grant.previous_release_id },
    rollout: { scope, previous: current.plan.previous, target: current.plan.target, bindingRevision: current.revision, phase: current.phase },
    process: { ...process, scope, bindingRevision: current.revision, rolloutOnlinePublishId: current.plan.target.baasOnlinePublishId },
  });
  if (selected.kind === 'rejected') throw new WorkflowLaunchError(409, selected.reason);
  return selected.workflowReleaseId;
}
