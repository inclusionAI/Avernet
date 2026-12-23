import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isDeepStrictEqual } from 'node:util';
import { transitionBindingRollout, validateBindingRolloutPlan } from './workflow-binding-rollout.js';
import { WorkflowLaunchError, type LaunchProcess } from '../contracts/workflow-launch.js';
import { isExactRolloutIdentifier, isRolloutDecimalId,
  type WorkflowInstanceRolloutScope } from '../contracts/workflow-instance-rollout.js';
import { isMissingLegacyTable } from '../repositories/legacy-retry-write-fence.js';
import { type Grant } from '../repositories/workflow-launch.js';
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

/** Always lock the matching permission first. This also serializes concurrent starts on an absent plan. */
async function readCurrent(tx: IDatabase, scope: WorkflowInstanceRolloutScope, tenantId: string, write: boolean) {
  const lock = write && tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  const [row] = await tx.query<{ phase: Phase; revision: string; plan_json: string; restored_online_id: string | null }>(
    `SELECT phase, restored_online_id, CAST(binding_revision AS CHAR) AS revision, plan_json FROM workflow_instance_rollouts
       WHERE permission_id = CAST(? AS ${integer(tx)})${lock}`, [scope.permissionId]);
  if (!row) return null;
  const plan: RolloutPlan = JSON.parse(row.plan_json);
  validateBindingRolloutPlan(plan);
  if (tenantId !== plan.tenantId || !isDeepStrictEqual(plan.scope, scope) || !isRolloutDecimalId(row.revision)
    || !['rolling', 'draining', 'closed', 'rolling_back', 'restored'].includes(row.phase)) throw conflict();
  if (row.phase === 'restored' && (!isExactRolloutIdentifier(row.restored_online_id)
    || [plan.previous.baasOnlinePublishId, plan.target.baasOnlinePublishId].includes(row.restored_online_id))) throw conflict();
  return { plan, phase: row.phase, revision: row.revision, restoredOnlineId: row.restored_online_id };
}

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
    const loaded: { current: RecordState | null } = { current: null };
    const next = await transitionBindingRollout(tx, plan, async () => {
      loaded.current = await readCurrent(tx, plan.scope, plan.tenantId, true);
      return loaded.current;
    }, event, this.authority, restoredOnlineId);
    const current = loaded.current;
    if (current === next) return next;
    const { scope } = plan;
    const { revision, phase } = next;
    const now = tx.dialect.now();
    const type = integer(tx);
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
