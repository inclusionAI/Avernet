import type { FlowRunInsert, FlowRunRow } from './flow-run-repository.js';
import { normalizeFlowRunLineage } from '../services/flow-run-lineage.js';

/** Trusted-engine root-launch outcome. `existing` carries the reconciled row so
 * the route can answer from one read-back instead of re-SELECTing the full row;
 * `readback-unavailable` means the duplicate-key row could not be observed and
 * the idempotent registration must be retried (never answered as a write failure). */
export type EngineLaunchOutcome =
  | { status: 'created' }
  | { status: 'existing'; row: FlowRunRow }
  | { status: 'conflict' }
  | { status: 'failed' }
  | { status: 'readback-unavailable' };

/** Replay identity is the immutable registration identity — workflow and the
 * parent/root lineage — never the mutable origin routing tuple: chat delivery
 * rewrites origin_bot_id / origin_session_id / origin_session_key after the
 * first registration (updateSessionInfo), so a re-delivered original message
 * with the original tuple is a legitimate replay and must reconcile instead
 * of conflicting. Rows registered before this rule keep reconciling under it
 * because the identity columns are written by the original INSERT and never
 * change; there is no separate persisted-identity migration to backfill. An
 * origin drift is a diagnostic, not part of the verdict: launch evidence is
 * still captured only by the first INSERT and can never be rewritten by a
 * replay. */
export async function reconcileEngineLaunch(
  run: FlowRunInsert,
  readBack: (flowId: string) => Promise<FlowRunRow | null>,
): Promise<EngineLaunchOutcome> {
  // One full-row read-back now serves both the replay verdict and the route's
  // response payload, instead of a six-column verdict SELECT followed by the
  // route's second full SELECT. Only the flow_runs INSERT's own primary-key
  // duplicate reaches this branch, so the registered row exists: a read that
  // cannot observe it is uncertain — never a write failure — and the
  // idempotent registration is retried by the caller.
  let row: FlowRunRow | null;
  try {
    row = await readBack(run.flowId);
  } catch (error) {
    const msg = error instanceof Error ? error.message : String(error);
    console.warn(`[db] FlowRunRepository.insertEngineLaunch readback failed: flow_id=${run.flowId} ${msg}`);
    return { status: 'readback-unavailable' };
  }
  if (!row) return { status: 'readback-unavailable' };
  const lineage = normalizeFlowRunLineage(run);
  if (row.workflow_id !== run.workflowId || row.parent_flow_id !== lineage.parent_flow_id
    || row.root_flow_id !== lineage.root_flow_id) return { status: 'conflict' };
  if (row.origin_bot_id !== (run.originBotId ?? null) || row.origin_session_id !== (run.originSessionId ?? null)
    || row.origin_session_key !== (run.originSessionKey ?? null)) {
    // Expected after updateSessionInfo rewrote the routing columns: reconcile
    // the row as it exists now and surface the drift for diagnosis.
    console.warn(`[db] FlowRunRepository.insertEngineLaunch origin drift on replay: flow_id=${run.flowId} workflow_id=${run.workflowId}`);
  }
  return { status: 'existing', row };
}
