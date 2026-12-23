/** Trusted-engine flow_runs insert mechanics, split from FlowRunRepository to
 * keep that file under the 1,000-line limit. Owns: the raw flow_runs INSERT
 * with its precise duplicate classification, the launch-origin evidence
 * capture, and the duplicate-reconciliation seam the route answers from. */
import type { KeyObject } from 'node:crypto';
import { syncReadyForFlow } from './approval-ready-write.js';
import { reconcileEngineLaunch, type EngineLaunchOutcome } from './engine-launch-reconciliation.js';
import { normalizeFlowRunLineage } from '../services/flow-run-lineage.js';
import { captureRecoveryLaunchOrigin, recoveryLaunchOriginDigest } from '../services/run-recovery-provenance.js';
import { insertRunRecoveryLaunchEvidence } from './run-recovery-launch-evidence.js';
import { normalizeFlowRunMarkers } from '../services/flow-run-markers.js';
import { WorkflowSnapshotRepository } from '@avernet/clawweb-shared/server/services/workflow-snapshot';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { FlowRunInsert, FlowRunRow } from './flow-run-repository.js';

export type FlowRunLaunchInsertConfig = {
  captureLaunchOrigin: false;
  /** Enable only on the trusted, signature-protected engine registration mount. */
  recordLaunchOriginEvent?: true;
  /** Opt into authenticated journal reads/writes with no legacy fallback. */
  launchEvidenceKey?: KeyObject;
};

// Legacy boolean writes catch storage errors. A ready failure after the parent
// mutation must instead escape even when the caller owns the transaction.
export class ReadySyncFailure extends Error {}
export async function syncReadyForBooleanWrite(tx: IDatabase, flowId: string): Promise<void> {
  try { await syncReadyForFlow(tx, flowId); }
  catch (cause) { throw new ReadySyncFailure('Approval ready sync failed', { cause }); }
}

function isMissingLaunchOriginColumn(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  const { code, errno } = error as Error & { code?: string; errno?: number };
  if (code === 'SQLITE_ERROR') return /\bhas no column named launch_origin_json$/i.test(error.message);
  return (code === 'ER_BAD_FIELD_ERROR' || errno === 1054) && /Unknown column 'launch_origin_json' in 'field list'/i.test(error.message);
}

/** The flow_id primary key makes the raw INSERT the engine launch idempotence
 * point. Only unique-key violations duplicate an existing registration; every
 * other write failure stays a real failure. */
function isDuplicateFlowRunInsert(error: unknown, dbType: IDatabase['dbType']): boolean {
  const { code, errno } = (typeof error === 'object' && error !== null ? error : {}) as { code?: unknown; errno?: unknown };
  if (dbType === 'sqlite') return code === 'SQLITE_CONSTRAINT_PRIMARYKEY' || code === 'SQLITE_CONSTRAINT_UNIQUE';
  return code === 'ER_DUP_ENTRY' || errno === 1062;
}

/** Marker for the only error classified as a duplicate registration: the raw
 * flow_runs INSERT hit its flow_id key. Unique violations raised by later
 * transaction steps (launch evidence, snapshot association) propagate as the
 * original failure, so the replay lookup never misclassifies them. */
class FlowRunInsertDuplicateError extends Error {
  constructor(cause: unknown) {
    super(cause instanceof Error ? cause.message : String(cause));
    this.name = 'FlowRunInsertDuplicateError';
  }
}

type FlowRunInsertOutcome =
  | { status: 'created' }
  | { status: 'duplicate' | 'failed' };

export async function insertFlowRunWithOutcome(
  db: IDatabase, config: FlowRunLaunchInsertConfig | undefined, run: FlowRunInsert, options?: { engineLaunch: true },
): Promise<FlowRunInsertOutcome> {
  try {
    const markers = normalizeFlowRunMarkers(run);
    const lineage = normalizeFlowRunLineage(run);
    const columnMode = config?.captureLaunchOrigin !== false;
    const recordEvent = !columnMode && config?.recordLaunchOriginEvent === true
      && (!config.launchEvidenceKey || run.engine === 'openclaw');
    // The OpenClaw mirror registers normal launches as pending before native
    // promotion. Capture the routing tuple at the original insert, not on updates.
    const initialLaunch = run.status === 'running' || (recordEvent && run.status === 'pending' && run.engine === 'openclaw');
    const launchOrigin = (columnMode || recordEvent) && options?.engineLaunch && lineage.parent_flow_id === null && lineage.root_flow_id === null
      && initialLaunch && (run.triggeredBy === 'workflow' || /^facade:[a-z0-9_][a-z0-9_-]*$/.test(run.triggeredBy ?? ''))
      ? captureRecoveryLaunchOrigin(run) : null;
    // The run must not survive a failed snapshot read/write. Transaction-bound
    // repositories reuse their caller's transaction for purpose registration.
    const dbType = db.dbType;
    return await db.transaction(async tx => {
      const now = tx.dialect.now();
      const insert = (origin: string | null) => tx.exec(
        `INSERT INTO flow_runs (flow_id, workflow_id, workflow_title, status, state_json, params_json, input_json, node_count, triggered_by, identity_key, current_phase, started_at, credentials_json, origin_session_key, origin_session_id, origin_bot_id, user_id, plugin_version, engine, workflow_version, workflow_deploy_number, env, tag, parent_flow_id, root_flow_id, gmt_create, gmt_modified${origin === null ? '' : ', launch_origin_json'})
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?${origin === null ? '' : ', ?'})`,
        [
          run.flowId,
          run.workflowId,
          run.workflowTitle ?? null,
          run.status,
          run.stateJson ?? null,
          run.paramsJson ?? null,
          run.inputJson ?? null,
          run.nodeCount ?? 0,
          run.triggeredBy ?? null,
          run.identityKey ?? null,
          run.currentPhase ?? null,
          run.startedAt,
          run.credentialsJson ?? null,
          run.originSessionKey ?? null,
          run.originSessionId ?? null,
          run.originBotId ?? null,
          run.userId ?? null,
          run.pluginVersion ?? null,
          run.engine ?? null,
          run.workflowVersion ?? null,
          run.workflowDeployNumber ?? null,
          markers.env,
          markers.tag,
          lineage.parent_flow_id,
          lineage.root_flow_id,
          now,
          now,
          ...(origin === null ? [] : [origin]),
        ],
      );
      const columnOrigin = columnMode ? launchOrigin : null;
      // Only the raw flow_runs INSERT can answer "already registered": classify
      // its unique-key violations at this exact statement so foreign unique
      // errors from the evidence write or snapshot association keep their own
      // failure classification and diagnostics.
      const classified = (error: unknown): unknown =>
        isDuplicateFlowRunInsert(error, dbType) ? new FlowRunInsertDuplicateError(error) : error;
      let inserted;
      try { inserted = await insert(columnOrigin); }
      catch (error) {
        if (columnOrigin === null || !isMissingLaunchOriginColumn(error)) throw classified(error);
        // An unprovisioned managed DB must not interrupt ordinary launches.
        // Do not manufacture evidence later from the changeable routing columns.
        console.warn('[db] Run recovery launch origin unavailable: apply the flow_runs migration');
        try { inserted = await insert(null); }
        catch (retryError) { throw classified(retryError); }
      }
      if (inserted.affectedRows !== 1) throw new Error('Expected to insert exactly one flow run');
      if (!columnMode && launchOrigin !== null) {
        const id = inserted.insertId;
        if (id === undefined || !Number.isSafeInteger(id) || id < 1) {
          throw new Error('Run recovery registration identity was not confirmed');
        }
        await insertRunRecoveryLaunchEvidence(tx, { id, flow_id: run.flowId, workflow_id: run.workflowId },
          recoveryLaunchOriginDigest(launchOrigin), config?.launchEvidenceKey);
      }
      await new WorkflowSnapshotRepository(tx).associateRun(run.flowId);
      await syncReadyForBooleanWrite(tx, run.flowId);
      return { status: 'created' as const };
    });
  } catch (error) {
    if (error instanceof FlowRunInsertDuplicateError) return { status: 'duplicate' };
    if (error instanceof ReadySyncFailure) throw error.cause;
    const msg = error instanceof Error ? error.message : String(error);
    console.warn(`[db] FlowRunRepository.insert failed: ${msg}`);
    return { status: 'failed' };
  }
}

/** A child registration owns its flow id through the durable flow_run_links
 * association, not the engine-reported lineage columns. An independent launch
 * reconciles only after proving no child link exists: replaying over a
 * child-registered row is a conflict, never an `existing` 200 that hands the
 * caller the child run as if the independent launch had registered. Child
 * associations are the table's only writers (parent-relation registration,
 * the managed fanout child path, and the host-authorized run-link route), and
 * schema migrations create the table, so a missing table means no link can
 * ever have persisted; any other read failure propagates so the caller
 * answers retryably instead of guessing. */
async function childFlowRegistrationExists(db: IDatabase, flowId: string): Promise<boolean> {
  try {
    const rows = await db.query<{ child_flow_id: string }>(
      'SELECT child_flow_id FROM flow_run_links WHERE child_flow_id = ? LIMIT 1', [flowId]);
    return rows.length > 0;
  } catch (error) {
    const message = String(error).toLowerCase();
    if ((message.includes('no such table') || message.includes("doesn't exist")
      || message.includes('unknown table')) && message.includes('flow_run_links')) return false;
    throw error;
  }
}

/** Trusted-engine root launches must tolerate at-least-once delivery, matching
 * the registration transaction's documented idempotence: a duplicate native
 * flow reconciles the existing row; a competing root identity is rejected;
 * only a genuine write failure reports itself as failed. */
export async function insertTrustedEngineLaunch(
  db: IDatabase, config: FlowRunLaunchInsertConfig | undefined, run: FlowRunInsert,
  readBack: (flowId: string) => Promise<FlowRunRow | null>,
): Promise<EngineLaunchOutcome> {
  const outcome = await insertFlowRunWithOutcome(db, config, run, { engineLaunch: true });
  if (outcome.status !== 'duplicate') return { status: outcome.status };
  return reconcileEngineLaunch(run,
    readBack,
    flowId => childFlowRegistrationExists(db, flowId));
}
