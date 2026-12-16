import type { KeyObject } from 'node:crypto';
import { approvalReadyFlowSql } from './approval-ready-sql.js';
import { syncReadyForFlow } from './approval-ready-write.js';
import { matchesRetryEpoch, withLegacyRetryEpochWrite, withRetryEpochRead } from './flow-run-write-fence.js';
import { withLegacyFlowWrite } from './legacy-retry-write-fence.js';
import { writeRunMirror } from './flow-run-mirror.js';
import { deleteRunWithRelatedData, type RunDeleteOptions, type RunDeleteOutcome } from './run-delete.js';
import { resumeWithCheckpoint, resumeWithoutCheckpoint } from './flow-run-retry-checkpoint.js';
import type { RecoveryRetryAdmission } from './run-recovery-retry-admission.js';
import { writeRunStatus } from './flow-run-status.js';
import { completeFlowRun } from './flow-run-completion.js';
import { writeTimeoutFailure, type CompletionOutcome } from './flow-run-timeout-write.js';
import { normalizeFlowRunLineage } from '../services/flow-run-lineage.js';
import { captureRecoveryLaunchOrigin, recoveryLaunchOriginDigest, RunRecoveryError } from '../services/run-recovery-provenance.js';
import { insertRunRecoveryLaunchEvidence, readRunRecoveryLaunchEvidence } from './run-recovery-launch-evidence.js';
import { normalizeFlowRunMarkers } from '../services/flow-run-markers.js';
import { OrdinaryRunRequestService } from '../services/ordinary-run-request.js';
import { WorkflowSnapshotRepository } from '@avernet/clawweb-shared/server/services/workflow-snapshot';
import { registerRunRequest } from '../services/run-request-registration.js';
import { productionRunSql, trialRunSql, productionRunsSql, isTrialRun, type RunPurpose } from "@avernet/clawweb-shared/server/services/run-purpose";
/**
 * FlowRunRepository — reads and writes flow_runs table via raw SQL.
 * No dependency on ClawFlow; shares the same database schema.
 */
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { ExecutionRecordFlowRun, ExecutionRecordWorkflow } from "../../shared/execution-record.js";
import { ExecutionRecordWorkflowRepository, isMissingExecutionRecordWorkflowAssociation } from "./execution-record-workflow-repository.js";
import { FanoutStateRepository } from "./fanout-state-repository.js";
import { RunLogRepository } from "./run-log-repository.js";
import { registerParentRelatedRun, type ParentRelation } from '../services/parent-related-run-registration.js';

// Legacy boolean writes catch storage errors. A ready failure after the parent
// mutation must instead escape even when the caller owns the transaction.
class ReadySyncFailure extends Error {}
async function syncReadyForBooleanWrite(tx: IDatabase, flowId: string): Promise<void> {
  try { await syncReadyForFlow(tx, flowId); }
  catch (cause) { throw new ReadySyncFailure('Approval ready sync failed', { cause }); }
}

function isMissingEvolutionAnalysisStatusColumn(message: string): boolean {
  const normalized = message.toLowerCase();
  return normalized.includes("unknown column 'evolution_analysis_status'")
    || normalized.includes("no such column: evolution_analysis_status");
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

/** Internal selection for execution-record guards; state is never part of the callback DTO. */
export type ExecutionRecordSnapshot = ExecutionRecordFlowRun & {
  state_json: string | null;
  workflow_version: number | null;
  workflow_deploy_number: number | null;
  workflow_snapshot_json: string | null;
};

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

export type FlowRunRow = {
  id: number;
  flow_id: string;
  workflow_id: string;
  workflow_title: string | null;
  parent_flow_id: string | null;
  root_flow_id: string | null;
  env: string | null;
  tag: string | null;
  status: string;
  retry_epoch?: number | null;
  triggered_by: string | null;
  params_json: string | null;
  input_json: string | null;
  result_json: string | null;
  node_count: number;
  succeeded_count: number;
  failed_count: number;
  total_duration_ms: number | null;
  total_token_usage: number | null;
  started_at: number;
  completed_at: number | null;
  identity_key: string | null;
  current_phase: string | null;
  credentials_json: string | null;
  origin_session_key: string | null;
  origin_session_id: string | null;
  origin_bot_id: string | null;
  /** Strict recovery read only. Absent on pre-migration installations. */
  launch_origin_json?: string | null;
  /** Strict recovery read only. Present (possibly null) in no-column mode. */
  recovery_launch_origin_digest?: string | null;
  user_id: string | null;
  plugin_version: string | null;
  engine: string | null;
  state_json: string | null;
  workflow_version: number | null;
  workflow_deploy_number: number | null;
  gmt_create: number;
  gmt_modified: number | null;
  evolution_analysis_status: string | null;
};

export type RunOriginScope = {
  workflowId: string;
  originBotId: string | null;
};

export type FlowRunInsert = {
  flowId: string;
  workflowId: string;
  workflowTitle?: string | null;
  parentFlowId?: string | null;
  rootFlowId?: string | null;
  env?: string | null;
  tag?: string | null;
  status: string;
  stateJson?: string | null;
  paramsJson?: string | null;
  inputJson?: string | null;
  nodeCount?: number;
  triggeredBy?: string | null;
  identityKey?: string | null;
  currentPhase?: string | null;
  startedAt: number;
  credentialsJson?: string | null;
  originSessionKey?: string | null;
  originSessionId?: string | null;
  originBotId?: string | null;
  userId?: string | null;
  pluginVersion?: string | null;
  engine?: string | null;
  workflowVersion?: number | null;
  workflowDeployNumber?: number | null;
};

export type FlowRunCompletion = {
  status: string;
  /** Omission means legacy epoch zero; positive attempts must explicitly match. */
  retryEpoch?: number;
  resultJson?: string | null;
  inputJson?: string | null;
  totalDurationMs?: number | null;
  totalTokenUsage?: number | null;
  currentPhase?: string | null;
  succeededCount?: number;
  failedCount?: number;
  completedAt: number;
};

export type FindFlowRunsOptions = {
  purpose?: RunPurpose | "all";
  workflowId?: string;
  /** Permission scope: undefined is unrestricted; an empty list denies all. */
  allowedWorkflowIds?: string[];
  status?: string;
  statuses?: string[];
  from?: number;
  to?: number;
  limit?: number;
  offset?: number;
  /** Fuzzy-match against input_json (LIKE %value%) */
  inputQuery?: string;
  /** Literal substring search across run ID, initiator, origin Bot ID and input JSON. */
  query?: string;
  /**
   * Filter by allowed bot_ids (origin_bot_id format: botId:botOwnerId).
   * undefined = no filter; [] = deny all; ['*'] = all bots.
   * NULL/empty origin_bot_id rows are always included when any bot is allowed.
   */
  allowedBotIds?: string[];
};

export type WorkflowTypeRow = {
  workflow_id: string;
  workflow_title: string | null;
  run_count: number;
  last_status: string | null;
  last_run_at: number | null;
};

export type FindWorkflowTypesPageOptions = {
  limit?: number;
  offset?: number;
  status?: string;
  workflowIds?: string[];
};

export type FindWorkflowTypesPageResult = {
  items: WorkflowTypeRow[];
  total: number;
};


/** Caller must hold the parent lock and have checked legacy write admission in this transaction. */
export class FlowRunRepository {
  readonly fanoutState: FanoutStateRepository;
  readonly ordinaryRequests: OrdinaryRunRequestService;
  readonly runLogs: RunLogRepository;

  constructor(private db: IDatabase, private readonly config?: {
    captureLaunchOrigin: false;
    /** Enable only on the trusted, signature-protected engine registration mount. */
    recordLaunchOriginEvent?: true;
    /** Opt into authenticated journal reads/writes with no legacy fallback. */
    launchEvidenceKey?: KeyObject;
  }) {
    this.fanoutState = new FanoutStateRepository(db);
    this.runLogs = new RunLogRepository(db);
    this.ordinaryRequests = new OrdinaryRunRequestService(db, async (tx, run) => {
      if (!await new FlowRunRepository(tx).insert(run)) throw new Error("Run persistence failed");
    });
  }

  registerParentRelatedRun(body: Record<string, unknown>, run: FlowRunInsert, relation: ParentRelation) {
    return registerParentRelatedRun(this.db, body, run, relation);
  }

  insertForRequest(body: Record<string, unknown>, run: FlowRunInsert): Promise<'created' | 'existing' | null> {
    return registerRunRequest(this.db, body, async tx => {
      if (!await new FlowRunRepository(tx).insert(run)) throw new Error('Run persistence failed');
    });
  }

  private flowIdPredicate(flowId: string, expectedScope?: RunOriginScope) {
    const conditions = ["flow_id = ?"];
    const params = [flowId];
    if (expectedScope) {
      // Scope IDs are identities, not text to compare under the table's collation.
      const exact = (column: "workflow_id" | "origin_bot_id") => this.db.dialect.driver === "mysql2"
        ? `BINARY ${column} = BINARY ?`
        : `${column} COLLATE BINARY = ?`;
      conditions.push(exact("workflow_id"));
      params.push(expectedScope.workflowId);
      if (expectedScope.originBotId === null) {
        conditions.push("origin_bot_id IS NULL");
      } else {
        conditions.push(exact("origin_bot_id"));
        params.push(expectedScope.originBotId);
      }
    }
    return { sql: conditions.join(" AND "), params };
  }

  // ── Read methods ──

  /** Propagate lookup errors so conflict/not-found classification cannot hide database failures. */
  async findStatusByFlowId(flowId: string): Promise<{ status: string } | null> {
    const rows = await this.db.query<{ status: string }>(
      "SELECT status FROM flow_runs WHERE flow_id = ?",
      [flowId],
    );
    return rows[0] ?? null;
  }

  /** Strict, small control snapshot. List rows intentionally do not expose retry_epoch. */
  async findForAbort(flowId: string): Promise<{
    workflow_id: string; status: string; completed_at: number | null; retry_epoch?: number | null;
  } | null> {
    type Run = { workflow_id: string; status: string; completed_at: number | null; retry_epoch?: number | null };
    return withRetryEpochRead(this.db, async (db, epoch) => (await db.query<Run>(
      `SELECT workflow_id, status, completed_at${epoch ? ', retry_epoch' : ''} FROM flow_runs WHERE flow_id = ?`,
      [flowId]))[0] ?? null, async (_db, saved) => saved);
  }

  /**
   * Find a flow run by flow_id, returning only lightweight columns (no TEXT blobs).
   * Prefer this method for status checks, UI listings, and metadata-only access.
   */
  async findByFlowId(flowId: string, expectedScope?: RunOriginScope): Promise<FlowRunRow | null> {
    const { sql, params } = this.flowIdPredicate(flowId, expectedScope);
    const tryQuery = async (legacy: boolean): Promise<FlowRunRow[]> => {
      const cols = FlowRunRepository.listColumns(legacy).join(", ");
      return this.db.query<FlowRunRow>(`SELECT ${cols} FROM flow_runs WHERE ${sql}`, params);
    };
    try {
      const rows = await tryQuery(false);
      return rows[0] ?? null;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      if (isMissingEvolutionAnalysisStatusColumn(msg)) {
        try {
          const rows = await tryQuery(true);
          return rows[0] ?? null;
        } catch (error2) {
          const msg2 = error2 instanceof Error ? error2.message : String(error2);
          console.warn(`[db] FlowRunRepository.findByFlowId failed: ${msg2}`);
          if (expectedScope) throw error2;
          return null;
        }
      }
      console.warn(`[db] FlowRunRepository.findByFlowId failed: ${msg}`);
      if (expectedScope) throw error;
      return null;
    }
  }

  /**
   * Find a flow run by flow_id, including large TEXT columns (params_json, input_json,
   * result_json, credentials_json). Use only when you need the full row data.
   */
  async findFullByFlowId(flowId: string): Promise<FlowRunRow | null> {
    try {
      const row = await this.readFullByFlowId(flowId);
      if (!row) return null;
      const { launch_origin_json: _launchOrigin, ...run } = row;
      return run;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.findFullByFlowId failed: ${msg}`);
      return null;
    }
  }

  /** Internal run registration's response read-back: storage failures propagate
   * so the route can answer a retryable 503 instead of confirming with an empty
   * payload, and the launch-evidence column never reaches a response. */
  async findFullByFlowIdForResponse(flowId: string): Promise<FlowRunRow | null> {
    const row = await this.readFullByFlowId(flowId);
    if (!row) return null;
    const { launch_origin_json: _launchOrigin, ...run } = row;
    return run;
  }

  /** Keep storage failures distinct from missing runs. Chat delivery also reads launch evidence. */
  async findFullByFlowIdStrict(flowId: string, { includeRecoveryLaunchEvidence = true, forBotRecovery = false } = {}): Promise<FlowRunRow | null> {
    const run = await this.readFullByFlowId(flowId);
    if (run && forBotRecovery && await this.isTrialRun(flowId)) throw new RunRecoveryError("not_eligible");
    if (run && this.config?.captureLaunchOrigin === false) {
      delete run.launch_origin_json;
      if (includeRecoveryLaunchEvidence) {
        run.recovery_launch_origin_digest = await readRunRecoveryLaunchEvidence(this.db, run, this.config.launchEvidenceKey,
          { rejectInvalid: forBotRecovery });
      }
    }
    return run;
  }

  private async readFullByFlowId(flowId: string): Promise<FlowRunRow | null> {
    const rows = await this.db.query<FlowRunRow>(
      "SELECT * FROM flow_runs WHERE flow_id = ?",
      [flowId],
    );
    if (!rows[0]) return null;
    // SELECT * must retain legacy fields, but internal incarnation markers
    // are never part of a flow-run response or a repository caller's data.
    const { ordinary_run_marker: _ordinaryMarker, parent_run_marker: _parentMarker,
      child_run_marker: _childMarker, ...run } = rows[0] as FlowRunRow & Record<string, unknown>;
    return run as FlowRunRow;
  }

  /** Callback fields plus same-snapshot internal state. Never reads credentials; failures propagate. */
  async findExecutionRecordByFlowIdStrict(flowId: string): Promise<ExecutionRecordSnapshot | null> {
    const select = (association: string) => this.db.query<ExecutionRecordSnapshot>(
      `SELECT id, flow_id, workflow_id, workflow_title, status, params_json, input_json,
              result_json, node_count, succeeded_count, failed_count, total_duration_ms,
              total_token_usage, triggered_by, identity_key, current_phase, started_at,
              completed_at, NULL AS credentials_json, origin_session_key, origin_session_id,
              origin_bot_id, user_id, plugin_version, gmt_create, gmt_modified, state_json,
              workflow_version, workflow_deploy_number, ${association}
       FROM flow_runs WHERE flow_id = ?`,
      [flowId],
    );
    try { return (await select("workflow_snapshot_json"))[0] ?? null; }
    catch (error) {
      if (!isMissingExecutionRecordWorkflowAssociation(error)) throw error;
      return (await select("NULL AS workflow_snapshot_json"))[0] ?? null;
    }
  }

  /** Call only after token, identity and same-snapshot structural guards. */
  readExecutionRecordWorkflow(run: ExecutionRecordSnapshot): Promise<ExecutionRecordWorkflow> {
    return new ExecutionRecordWorkflowRepository(this.db).read(run);
  }

  isTrialRun(flowId: string): Promise<boolean> { return isTrialRun(this.db, flowId); }

  private _buildWhere(
    options: FindFlowRunsOptions,
  ): { sql: string; params: unknown[] } {
    const conds: string[] = options.purpose && options.purpose !== "all" ? [options.purpose === "trial" ? trialRunSql("flow_runs.flow_id") : productionRunSql("flow_runs.flow_id")] : [];
    const params: unknown[] = [];
    if (options.workflowId) { conds.push("workflow_id = ?"); params.push(options.workflowId); }
    if (options.allowedWorkflowIds !== undefined) {
      if (options.allowedWorkflowIds.length === 0) {
        conds.push("1 = 0");
      } else {
        conds.push(`workflow_id IN (${options.allowedWorkflowIds.map(() => "?").join(",")})`);
        params.push(...options.allowedWorkflowIds);
      }
    }
    if (options.statuses?.length) {
      conds.push(`status IN (${options.statuses.map(() => "?").join(",")})`);
      params.push(...options.statuses);
    } else if (options.status) {
      conds.push("status = ?");
      params.push(options.status);
    }
    if (options.from) { conds.push("started_at >= ?"); params.push(options.from); }
    if (options.to) { conds.push("started_at <= ?"); params.push(options.to); }
    if (options.inputQuery) { conds.push("input_json LIKE ?"); params.push(`%${options.inputQuery}%`); }
    if (options.query?.trim()) {
      const pattern = `%${options.query.trim().replace(/[!%_]/g, "!$&")}%`;
      conds.push("(flow_id LIKE ? ESCAPE '!' OR triggered_by LIKE ? ESCAPE '!' OR origin_bot_id LIKE ? ESCAPE '!' OR input_json LIKE ? ESCAPE '!')");
      params.push(pattern, pattern, pattern, pattern);
    }
    // allowedBotIds filtering: origin_bot_id format is "botId:botOwnerId" (e.g. "default:461514")
    // NULL/empty origin_bot_id rows are always included when any bot is allowed.
    if (options.allowedBotIds !== undefined) {
      if (options.allowedBotIds.length === 0) {
        conds.push("1 = 0");
      } else if (!options.allowedBotIds.includes("*")) {
        const patterns = options.allowedBotIds.map((id) => `${id}:%`);
        const placeholders = patterns.map(() => "origin_bot_id LIKE ?").join(" OR ");
        conds.push(`(${placeholders} OR origin_bot_id IS NULL OR origin_bot_id = '')`);
        params.push(...patterns);
      }
    }
    const sql = conds.length > 0 ? ` WHERE ${conds.join(" AND ")}` : "";
    return { sql, params };
  }

  /** Columns returned by list queries (excludes large TEXT columns not needed in list views). */
  private static readonly LIST_COLUMNS = [
    "id", "flow_id", "workflow_id", "workflow_title", "status",
    "parent_flow_id", "root_flow_id",
    "node_count", "succeeded_count", "failed_count",
    "total_duration_ms", "total_token_usage",
    "started_at", "completed_at",
    "triggered_by", "identity_key", "current_phase",
    "origin_session_key", "origin_session_id", "origin_bot_id",
    "user_id", "plugin_version", "engine", "env", "tag",
    "workflow_version", "workflow_deploy_number",
    "gmt_create", "gmt_modified",
    "evolution_analysis_status",
  ] as const;

  /**
   * Return list columns, optionally excluding evolution_analysis_status for legacy DBs
   * where the column has not yet been added by the DBA.
   */
  private static listColumns(legacy = false): readonly string[] {
    if (legacy) {
      return FlowRunRepository.LIST_COLUMNS.filter((c) => c !== "evolution_analysis_status");
    }
    return FlowRunRepository.LIST_COLUMNS;
  }

  async findRuns(options: FindFlowRunsOptions = {}): Promise<FlowRunRow[]> {
    const limit = options.limit ?? 30;
    const offset = options.offset ?? 0;
    const { sql, params } = this._buildWhere(options);

    const tryQuery = async (legacy: boolean): Promise<FlowRunRow[]> => {
      const cols = FlowRunRepository.listColumns(legacy).join(", ");
      return this.db.query<FlowRunRow>(
        `SELECT ${cols} FROM flow_runs${sql} ORDER BY started_at DESC LIMIT ? OFFSET ?`,
        [...params, limit, offset],
      );
    };

    try {
      return await tryQuery(false);
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      if (isMissingEvolutionAnalysisStatusColumn(msg)) {
        try {
          return await tryQuery(true);
        } catch (error2) {
          const msg2 = error2 instanceof Error ? error2.message : String(error2);
          console.warn(`[db] FlowRunRepository.findRuns failed: ${msg2}`);
          return [];
        }
      }
      console.warn(`[db] FlowRunRepository.findRuns failed: ${msg}`);
      return [];
    }
  }

  async countRuns(options: FindFlowRunsOptions = {}): Promise<number> {
    const { sql, params } = this._buildWhere(options);

    try {
      const rows = await this.db.query<{ cnt: number }>(
        `SELECT COUNT(*) AS cnt FROM flow_runs${sql}`,
        params,
      );
      return rows[0]?.cnt ?? 0;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.countRuns failed: ${msg}`);
      return 0;
    }
  }

  // ── Write methods ──

  async insert(run: FlowRunInsert, options?: { engineLaunch: true }): Promise<boolean> {
    return (await this.insertWithOutcome(run, options)).status === 'created';
  }

  /** Trusted-engine root launches must tolerate at-least-once delivery, matching
   * the registration transaction's documented idempotence: a duplicate native
   * flow reconciles the existing row; a competing root identity is rejected;
   * only a genuine write failure reports itself as failed.
   *
   * Replay identity is the immutable registration identity — workflow and the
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
  async insertEngineLaunch(run: FlowRunInsert): Promise<EngineLaunchOutcome> {
    const outcome = await this.insertWithOutcome(run, { engineLaunch: true });
    if (outcome.status !== 'duplicate') return { status: outcome.status };
    // One full-row read-back now serves both the replay verdict and the route's
    // response payload, instead of a six-column verdict SELECT followed by the
    // route's second full SELECT. Only the flow_runs INSERT's own primary-key
    // duplicate reaches this branch, so the registered row exists: a read that
    // cannot observe it is uncertain — never a write failure — and the
    // idempotent registration is retried by the caller.
    let row: FlowRunRow | null;
    try {
      row = await this.findFullByFlowIdForResponse(run.flowId);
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

  private async insertWithOutcome(run: FlowRunInsert, options?: { engineLaunch: true }):
      Promise<{ status: 'created' } | { status: 'duplicate' | 'failed' }> {
    try {
      const markers = normalizeFlowRunMarkers(run);
      const lineage = normalizeFlowRunLineage(run);
      const columnMode = this.config?.captureLaunchOrigin !== false;
      const recordEvent = !columnMode && this.config?.recordLaunchOriginEvent === true
        && (!this.config.launchEvidenceKey || run.engine === 'openclaw');
      // The OpenClaw mirror registers normal launches as pending before native
      // promotion. Capture the routing tuple at the original insert, not on updates.
      const initialLaunch = run.status === 'running' || (recordEvent && run.status === 'pending' && run.engine === 'openclaw');
      const launchOrigin = (columnMode || recordEvent) && options?.engineLaunch && lineage.parent_flow_id === null && lineage.root_flow_id === null
        && initialLaunch && (run.triggeredBy === 'workflow' || /^facade:[a-z0-9_][a-z0-9_-]*$/.test(run.triggeredBy ?? ''))
        ? captureRecoveryLaunchOrigin(run) : null;
      // The run must not survive a failed snapshot read/write. Transaction-bound
      // repositories reuse their caller's transaction for purpose registration.
      const dbType = this.db.dbType;
      return await this.db.transaction(async tx => {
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
            recoveryLaunchOriginDigest(launchOrigin), this.config?.launchEvidenceKey);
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

  async incrementNodeCount(flowId: string, field: "succeeded_count" | "failed_count"): Promise<boolean> {
    try {
      const now = this.db.dialect.now();
      // Completion owns the final counts; late node events must not change them.
      return await withLegacyFlowWrite(this.db, flowId, false, async tx => {
        const result = await tx.exec(
          `UPDATE flow_runs SET ${field} = ${field} + 1, gmt_modified = ? WHERE flow_id = ? AND completed_at IS NULL AND LOWER(TRIM(status)) NOT IN ('succeeded', 'failed', 'cancelled', 'canceled', 'completed')`,
          [now, flowId],
        );
        return result.affectedRows > 0;
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.incrementNodeCount failed: ${msg}`);
      return false;
    }
  }

  /** Compatibility API: accepted identical settlements remain successful boolean writes. */
  async updateCompletion(flowId: string, completion: FlowRunCompletion): Promise<boolean> {
    return await this.updateCompletionOutcome(flowId, completion) !== 'rejected';
  }

  /** Routes distinguish an actual transition from an idempotent settlement acknowledgement. */
  updateCompletionOutcome(flowId: string, completion: FlowRunCompletion): Promise<CompletionOutcome> {
    return completeFlowRun(this.db, flowId, completion);
  }

  /** The engine decides timeout; only the first unsettled snapshot can be claimed. */
  async markFailedIfRunning(flowId: string, fields: {
    reason: string;
    currentPhase?: string | null;
    totalDurationMs?: number | null;
    completedAt: number;
    retryEpoch?: number;
  }): Promise<boolean> {
    return await writeTimeoutFailure(this.db, flowId, { ...fields, resultJson: fields.reason }, completedAt => {
      const sets = ["status = 'failed'", 'result_json = ?', 'total_duration_ms = ?', 'completed_at = ?'];
      const values: unknown[] = [fields.reason, fields.totalDurationMs ?? null, completedAt];
      if (fields.currentPhase !== undefined) { sets.push('current_phase = ?'); values.push(fields.currentPhase); }
      return { sets, values };
    }) === 'updated';
  }

  async updateStatus(flowId: string, status: string, retryEpoch?: number): Promise<boolean> {
    return writeRunStatus(this.db, flowId, status, retryEpoch);
  }

  /** Abort only the selected active generation; omitted epoch is legacy zero. Errors propagate. */
  async abort(flowId: string, reason?: string, retryEpoch?: number): Promise<boolean> {
    type Parent = { status: string; completed_at: number | null; retry_epoch?: number | null };
    return withLegacyRetryEpochWrite(this.db, flowId, false, async (db, epoch) => (await db.query<Parent>(
      `SELECT status, completed_at${epoch ? ', retry_epoch' : ''} FROM flow_runs WHERE flow_id = ?`, [flowId]))[0], async (db, saved) => {
      if (!saved || !['running', 'waiting', 'blocked', 'pending', 'queued', 'postActionsRunning'].includes(saved.status)
        || saved.completed_at !== null || !matchesRetryEpoch(saved, retryEpoch)) return false;
      const exact = (column: string) => db.dialect.driver === 'mysql2'
        ? `BINARY ${column} = BINARY ?` : `${column} COLLATE BINARY = ?`;
      const completedAt = Math.floor(Date.now() / 1000);
      const resultJson = JSON.stringify({ aborted: true, reason: reason ?? "用户手动中止", abortedAt: completedAt });
      const params: unknown[] = [completedAt, resultJson, db.dialect.now(), flowId, saved.status];
      const conditions = [exact('flow_id'), exact('status'), 'completed_at IS NULL'];
      if (Object.hasOwn(saved, 'retry_epoch')) {
        conditions.push(saved.retry_epoch === null ? 'retry_epoch IS NULL' : 'retry_epoch = ?');
        if (saved.retry_epoch !== null) params.push(saved.retry_epoch);
      }
      const result = await db.exec(`UPDATE flow_runs SET status = 'cancelled', completed_at = ?, result_json = ?, gmt_modified = ?
        WHERE ${conditions.join(' AND ')}`, params);
      if (result.affectedRows > 0) await syncReadyForFlow(db, flowId);
      return result.affectedRows > 0;
    });
  }

  // Offline evolution analysis can run after audited settlement. These fields
  // and the row's modification timestamp are not part of execution settlement.
  async updateAnalysisStatus(flowId: string, status: string): Promise<boolean> {
    try {
      const now = this.db.dialect.now();
      const analyzedAt = ["completed", "analyzing"].includes(status) ? now : null;
      const result = await this.db.exec(
        "UPDATE flow_runs SET evolution_analysis_status = ?, evolution_analyzed_at = ?, gmt_modified = ? WHERE flow_id = ?",
        [status, analyzedAt, now, flowId],
      );
      return result.affectedRows > 0;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.updateAnalysisStatus failed: ${msg}`);
      return false;
    }
  }

  async updateCurrentPhase(flowId: string, currentPhase: string, retryEpoch?: number): Promise<boolean> {
    return writeRunMirror(this.db, flowId, 'current_phase', currentPhase, retryEpoch);
  }

  /** @deprecated Retry admission preserves started_at; legacy mutations always fail closed. */
  async resetStartedAt(flowId: string, _startedAt: number): Promise<boolean> {
    await this.findStatusByFlowId(flowId); // Preserve read errors; never touch run timestamps.
    return false;
  }

  /**
   * Mirror the engine's TaskFlow stateJson (written at flow boundaries:
   * start / waiting / terminal). Admission and any embedded sync use the
   * captured execution epoch; terminal mirrors cannot rewrite saved settlement.
   */
  async updateStateJson(flowId: string, stateJson: string, retryEpoch?: number): Promise<boolean> {
    return writeRunMirror(this.db, flowId, 'state_json', stateJson, retryEpoch);
  }

  /** Read back the mirrored TaskFlow stateJson, or null when absent. */
  async getStateJson(flowId: string): Promise<string | null> {
    try {
      const rows = await this.db.query<{ state_json: string | null }>(
        "SELECT state_json FROM flow_runs WHERE flow_id = ?",
        [flowId],
      );
      return rows[0]?.state_json ?? null;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.getStateJson failed: ${msg} (dbType=${this.db.dbType}, flowId=${flowId})`);
      return null;
    }
  }

  /**
   * @deprecated No generation-bearing admission: never reset nodes or reopen a run.
   * Kept as a read-only compatibility entry point so callers get an honest
   * conflict/not_found. Use coordinated resumeForRetry with a captured epoch+1.
   */
  async resetFailedForRetry(
    flowId: string,
    _resetFailedNodes: (tx: IDatabase) => Promise<number>,
  ): Promise<{ status: 'not_found' } | { status: 'conflict' }> {
    const rows = await this.db.query('SELECT flow_id FROM flow_runs WHERE flow_id = ?', [flowId]);
    return { status: rows.length ? 'conflict' : 'not_found' };
  }

  /** Resume a locally authorized manual retry without rewriting node history or started_at. */
  async resumeForRetry(flowId: string, retryEpoch: number, stateJson?: string): Promise<'resumed' | 'not_found' | 'conflict'> {
    if (!Number.isSafeInteger(retryEpoch) || retryEpoch < 1) throw new TypeError('retry_epoch must be a positive safe integer');
    return stateJson === undefined ? resumeWithoutCheckpoint(this.db, flowId, retryEpoch)
      : resumeWithCheckpoint(this.db, flowId, retryEpoch, stateJson);
  }

  async resumeRecoveryRetry(flowId: string, retryEpoch: number, stateJson: string, recovery: RecoveryRetryAdmission) {
    if (!Number.isSafeInteger(retryEpoch) || retryEpoch < 1) throw new TypeError('retry_epoch must be a positive safe integer');
    return resumeWithCheckpoint(this.db, flowId, retryEpoch, stateJson, recovery);
  }

  async deleteByFlowId(flowId: string): Promise<boolean> {
    try {
      return await withLegacyFlowWrite(this.db, flowId, false, async (tx, parentFlowId) => {
        if (parentFlowId === undefined) return false;
        const result = await tx.exec('DELETE FROM flow_runs WHERE flow_id = ?', [parentFlowId]);
        if (result.affectedRows > 0) await syncReadyForBooleanWrite(tx, parentFlowId);
        return result.affectedRows > 0;
      });
    } catch (error) {
      if (error instanceof ReadySyncFailure) throw error.cause;
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.deleteByFlowId failed: ${msg}`);
      return false;
    }
  }

  deleteWithRelatedData(flowId: string, options: RunDeleteOptions): Promise<RunDeleteOutcome> {
    return deleteRunWithRelatedData(this.db, flowId, options);
  }

  async updateNodeCount(flowId: string, nodeCount: number): Promise<boolean> {
    try {
      const now = this.db.dialect.now();
      return await withLegacyFlowWrite(this.db, flowId, false, async tx => {
        const result = await tx.exec(
          "UPDATE flow_runs SET node_count = ?, gmt_modified = ? WHERE flow_id = ?",
          [nodeCount, now, flowId],
        );
        return result.affectedRows > 0;
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.updateNodeCount failed: ${msg}`);
      return false;
    }
  }

  /** @deprecated Only fenced completion owns the final result; never write node output here. */
  async updateResultJson(flowId: string, _nodeId: string, _result: Record<string, unknown>): Promise<boolean> {
    await this.findStatusByFlowId(flowId); // Read-only even for nonterminal epoch-zero rows.
    return false;
  }

  /**
   * Update BaaS session info, optionally only if the stored origin still matches.
   * With a scope, DB errors propagate so a failed write is distinguishable from a denied one.
   */
  async updateSessionInfo(flowId: string, patch: {
    originBotId?: string | null;
    originSessionKey?: string | null;
    originSessionId?: string | null;
  }, expectedScope?: RunOriginScope): Promise<boolean> {
    try {
      const now = this.db.dialect.now();
      const sets: string[] = [];
      const params: unknown[] = [];
      if (patch.originBotId !== undefined) {
        sets.push("origin_bot_id = ?");
        params.push(patch.originBotId ?? null);
      }
      if (patch.originSessionKey !== undefined) {
        sets.push("origin_session_key = ?");
        params.push(patch.originSessionKey ?? null);
      }
      if (patch.originSessionId !== undefined) {
        sets.push("origin_session_id = ?");
        params.push(patch.originSessionId ?? null);
      }
      if (sets.length === 0) return false;
      sets.push("gmt_modified = ?");
      const where = this.flowIdPredicate(flowId, expectedScope);
      return await withLegacyFlowWrite(this.db, flowId, false, async tx => {
        // The parent is locked. Only a real owner change on a live run affects delivery.
        const [active] = patch.originBotId !== undefined && patch.originBotId !== expectedScope?.originBotId
          ? await tx.query<{ flow_id: string; origin_bot_id: string | null }>(`SELECT flow_id, origin_bot_id FROM flow_runs
              WHERE ${where.sql} AND ${approvalReadyFlowSql('flow_runs')}${tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, where.params)
          : [];
        const result = await tx.exec(
          `UPDATE flow_runs SET ${sets.join(", ")} WHERE ${where.sql}`,
          [...params, now, ...where.params],
        );
        if (result.affectedRows > 0 && active && active.origin_bot_id !== patch.originBotId) {
          await syncReadyForBooleanWrite(tx, active.flow_id);
        }
        return result.affectedRows > 0;
      });
    } catch (error) {
      if (error instanceof ReadySyncFailure) throw error.cause;
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.updateSessionInfo failed: ${msg}`);
      if (expectedScope) throw error;
      return false;
    }
  }

  /** Count runs grouped by status for accurate success-rate calculation (avoids pagination skew). */
  async countByStatus(options: FindFlowRunsOptions = {}): Promise<Record<string, number>> {
    const { sql, params } = this._buildWhere({ ...options, purpose: options.purpose ?? "production" });
    try {
      const rows = await this.db.query<{ status: string; cnt: number }>(
        `SELECT status, COUNT(*) AS cnt FROM flow_runs${sql} GROUP BY status`,
        params,
      );
      const result: Record<string, number> = {};
      for (const row of rows) {
        result[row.status] = row.cnt;
      }
      return result;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.countByStatus failed: ${msg}`);
      return {};
    }
  }

  /** Query aggregated run stats per workflow from flow_runs. Used to enrich the workflow list. */
  async findRunStatsByWorkflow(): Promise<WorkflowTypeRow[]> {
    try {
      // Use self-join instead of correlated subquery for O(N) instead of O(N*M)
      return await this.db.query<WorkflowTypeRow>(
        `SELECT fr.workflow_id,
                MAX(fr.workflow_title) AS workflow_title,
                COUNT(*) AS run_count,
                latest.status AS last_status,
                MAX(fr.started_at) AS last_run_at
         FROM ${productionRunsSql()} fr
         LEFT JOIN (
           SELECT fr2.workflow_id, fr2.status
           FROM ${productionRunsSql()} fr2
           INNER JOIN (
             SELECT workflow_id, MAX(started_at) AS max_started
             FROM ${productionRunsSql()} flow_runs
             GROUP BY workflow_id
           ) latest2 ON latest2.workflow_id = fr2.workflow_id AND latest2.max_started = fr2.started_at
         ) latest ON latest.workflow_id = fr.workflow_id
         GROUP BY fr.workflow_id`,
      );
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.findRunStatsByWorkflow failed: ${msg}`);
      return [];
    }
  }

  /**
   * Query workflow-level run statistics with database-side filtering and pagination.
   * A status filter selects workflows that have at least one matching run while the
   * returned counters and latest status still describe all runs of that workflow.
   */
  async findWorkflowTypesPage(
    options: FindWorkflowTypesPageOptions = {},
  ): Promise<FindWorkflowTypesPageResult> {
    const limit = options.limit ?? 50;
    const offset = options.offset ?? 0;

    if (options.workflowIds?.length === 0) {
      return { items: [], total: 0 };
    }

    try {
      const whereClauses: string[] = [];
      const params: unknown[] = [];

      if (options.workflowIds) {
        whereClauses.push(`workflow_id IN (${options.workflowIds.map(() => "?").join(",")})`);
        params.push(...options.workflowIds);
      }
      if (options.status) {
        whereClauses.push(
          `workflow_id IN (SELECT workflow_id FROM ${productionRunsSql()} flow_runs WHERE status = ?)`,
        );
        params.push(options.status);
      }

      const whereSql = whereClauses.length > 0
        ? `WHERE ${whereClauses.join(" AND ")}`
        : "";
      const countRows = await this.db.query<{ cnt: number }>(
        `SELECT COUNT(DISTINCT workflow_id) AS cnt FROM ${productionRunsSql()} flow_runs ${whereSql}`,
        params,
      );
      const total = countRows[0]?.cnt ?? 0;
      if (total === 0) return { items: [], total: 0 };

      const items = await this.db.query<WorkflowTypeRow>(
        `WITH stats AS (
           SELECT workflow_id,
                  MAX(workflow_title) AS workflow_title,
                  COUNT(*) AS run_count,
                  MAX(started_at) AS last_run_at
           FROM ${productionRunsSql()} flow_runs
           ${whereSql}
           GROUP BY workflow_id
         ),
         latest AS (
           SELECT DISTINCT workflow_id,
                  FIRST_VALUE(status) OVER (
                    PARTITION BY workflow_id
                    ORDER BY started_at DESC, id DESC
                  ) AS last_status
           FROM ${productionRunsSql()} flow_runs
           ${whereSql}
         )
         SELECT s.workflow_id,
                s.workflow_title,
                s.run_count,
                l.last_status,
                s.last_run_at
         FROM stats s
         JOIN latest l ON l.workflow_id = s.workflow_id
         ORDER BY s.last_run_at DESC, s.workflow_id ASC
         LIMIT ? OFFSET ?`,
        [...params, ...params, limit, offset],
      );

      return { items, total };
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRunRepository.findWorkflowTypesPage failed: ${msg}`);
      return { items: [], total: 0 };
    }
  }
}
