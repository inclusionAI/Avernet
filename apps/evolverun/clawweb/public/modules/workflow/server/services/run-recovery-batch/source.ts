import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { trialRunSql } from '@avernet/clawweb-shared/server/services/run-purpose';
import type { FlowRunRow } from '../../repositories/flow-run-repository.js';
import { readDispatchContext, readDispatchEpoch } from '../../repositories/node-result-save-block.js';
import { FENCED_DISPATCH_ADMISSION } from '../../repositories/recovery-result-save-reservation.js';
import { readRunRecoveryLaunchEvidence } from '../../repositories/run-recovery-launch-evidence.js';
import { exactRecoveryColumn, hasNewRecoveryExecution, RECOVERY_RETRY_EVENT, recoveryRetryEventId } from '../../repositories/run-recovery-retry-admission.js';
import { readRecoveryProvenance, requireOriginalBot, requireOriginalSession, RunRecoveryError,
  type RecoveryProvenanceRow } from '../run-recovery-provenance.js';
import { positiveEpoch } from './policy.js';
import { recoveryBatchFingerprintColumns } from './source-schema.js';
import type { RecoveryAttempt, RecoveryMode, RecoveryTarget } from './types.js';

type LaunchEvidenceRow = RecoveryProvenanceRow & Pick<FlowRunRow, 'id' | 'flow_id' | 'root_flow_id'
  | 'input_json' | 'triggered_by' | 'env' | 'tag'>;
export type ReadRecoveryLaunchEvidence = (row: LaunchEvidenceRow) => Promise<string | null>;
type RunControl = {
  workflow_id?: string; origin_bot_id?: string; origin_session_id?: string;
  flow_id: string; status: string; completed_at: number | string | null; retry_epoch: number | string | null;
};
export type RecoveryObservation = {
  state: 'pending' | 'succeeded' | 'failed' | 'unknown';
  newFlowId: string | null;
  target?: RecoveryTarget;
};

function failedTarget(row: RunControl): RecoveryTarget | null {
  const completedAt = positiveEpoch(row.completed_at);
  const epoch = positiveEpoch(row.retry_epoch ?? 0);
  return row.status === 'failed' && completedAt !== null && completedAt > 0 && epoch !== null
    ? { flowId: row.flow_id, completedAt, epoch } : null;
}

/** A reconcile/failure projection can close a reservation, but cannot author this marker. */
function hasExecutorCompletion(json: string | null, epoch: number, receiptId: string): boolean {
  const context = readDispatchContext(json);
  if (context?.resultSaveDispatchPrepared !== true || readDispatchEpoch(context) !== epoch) return false;
  const dispatchId = context.resultSaveDispatchToken;
  if (typeof dispatchId !== 'string' || !dispatchId.trim()) return false;
  const reservation = context[FENCED_DISPATCH_ADMISSION] as { eventId?: unknown; dispatchToken?: unknown } | undefined;
  const completion = context.resultSaveExecutorCompletion as { retryEpoch?: unknown; dispatchToken?: unknown } | undefined;
  return reservation?.eventId === receiptId && reservation.dispatchToken === dispatchId
    && completion?.retryEpoch === epoch && completion.dispatchToken === dispatchId;
}

export class RunRecoveryBatchSource {
  constructor(private readonly db: IDatabase, private readonly options?: {
    exactIds: boolean; launchOrigin?: 'legacy-no-column'; readLaunchEvidence?: ReadRecoveryLaunchEvidence;
  }) {}

  private get legacyLaunchOrigin(): boolean { return this.options?.launchOrigin === 'legacy-no-column'; }

  private readLaunchEvidence(row: LaunchEvidenceRow): Promise<string | null> {
    return this.options?.readLaunchEvidence ? this.options.readLaunchEvidence(row) : readRunRecoveryLaunchEvidence(this.db, row);
  }

  async candidates(workflowId: string, from: number, to: number, limit: number): Promise<RecoveryTarget[]> {
    // Keep the indexed equality, then exclude collation aliases before applying the limit.
    const exact = this.options?.exactIds === true;
    const exactWorkflow = exact ? ` AND ${exactRecoveryColumn(this.db, 'r.workflow_id')}` : '';
    const rows = await this.db.query<RunControl>(`SELECT r.flow_id, r.status, r.completed_at, r.retry_epoch
      FROM flow_runs r WHERE r.workflow_id = ?${exactWorkflow} AND r.status = 'failed' AND r.completed_at BETWEEN ? AND ?
      ORDER BY r.completed_at DESC, r.flow_id DESC LIMIT ?`, [workflowId, ...(exact ? [workflowId] : []), from, to, limit]);
    return rows.map(row => {
      const snapshot = failedTarget(row);
      if (!snapshot) throw new Error('Invalid recovery source');
      return snapshot;
    });
  }

  async rangeCandidates(workflowId: string, from: number, to: number, limit: number, beforeId?: string) {
    const sqlite = this.db.dbType === 'sqlite';
    // Immutable numeric IDs give a strict, collation-independent cursor even if a Run's
    // completion time changes. Round-trip BIGINT as decimal text, not a JS number.
    const id = `CAST(r.id AS ${sqlite ? 'TEXT' : 'CHAR'})`;
    const bound = beforeId === undefined ? '' : ` AND r.id < CAST(? AS ${sqlite ? 'INTEGER' : 'SIGNED'})`;
    const rows = await this.db.query<RunControl & { scan_id: string }>(`SELECT ${id} AS scan_id,
      r.flow_id, r.status, r.completed_at, r.retry_epoch FROM flow_runs r
      WHERE r.workflow_id = ? AND ${exactRecoveryColumn(this.db, 'r.workflow_id')}
      AND r.status = 'failed' AND r.completed_at BETWEEN ? AND ?${bound} ORDER BY r.id DESC LIMIT ?`,
    [workflowId, workflowId, from, to, ...(beforeId === undefined ? [] : [beforeId]), limit]);
    return rows.map(row => {
      const target = failedTarget(row);
      if (!target || !/^[1-9][0-9]*$/.test(row.scan_id)) throw new Error('Invalid recovery range source');
      return { target, id: row.scan_id };
    });
  }

  async failedNodes(workflowId: string, flowId: string): Promise<string[]> {
    const exact = this.options?.exactIds === true;
    const exactScope = exact ? ` AND ${exactRecoveryColumn(this.db, 'flow_id')} AND ${exactRecoveryColumn(this.db, 'workflow_id')}` : '';
    const rows = await this.db.query<{ node_id: string; status: string }>(`SELECT node_id, status FROM node_executions
      WHERE flow_id = ? AND workflow_id = ?${exactScope} ORDER BY started_at DESC, id DESC`,
    [flowId, workflowId, ...(exact ? [flowId, workflowId] : [])]);
    const latest = new Map<string, string>();
    for (const row of rows) if (!latest.has(row.node_id)) latest.set(row.node_id, row.status);
    return [...latest].filter(([, status]) => status === 'failed').map(([id]) => id);
  }

  async failed(workflowId: string, flowId: string): Promise<RecoveryTarget | null> {
    const exact = this.options?.exactIds === true;
    const exactScope = exact ? ` AND ${exactRecoveryColumn(this.db, 'workflow_id')} AND ${exactRecoveryColumn(this.db, 'flow_id')}` : '';
    const rows = await this.db.query<RunControl>(`SELECT flow_id, status, completed_at, retry_epoch FROM flow_runs
      WHERE workflow_id = ? AND flow_id = ?${exactScope}`, [workflowId, flowId, ...(exact ? [workflowId, flowId] : [])]);
    return rows[0]?.flow_id === flowId ? failedTarget(rows[0]) : null;
  }

  // Freeze launch input, routing, and source generation without persisting raw input into the batch queue.
  async sourceFingerprint(workflowId: string, flowId: string): Promise<string | null> {
    const legacy = this.legacyLaunchOrigin;
    const exact = this.options?.exactIds === true;
    const exactScope = exact ? ` AND ${exactRecoveryColumn(this.db, 'r.workflow_id')} AND ${exactRecoveryColumn(this.db, 'r.flow_id')}` : '';
    const rows = await this.db.query<LaunchEvidenceRow>(`SELECT
      ${legacy ? 'r.id, r.workflow_id, ' : ''}${recoveryBatchFingerprintColumns(legacy)} FROM flow_runs r
      WHERE r.workflow_id = ? AND r.flow_id = ?${exactScope} AND r.status = 'failed'
      AND NOT ${trialRunSql('r.flow_id')}`,
    [workflowId, flowId, ...(exact ? [workflowId, flowId] : [])]);
    const row = rows[0];
    if (row?.flow_id !== flowId || row.parent_flow_id) return null;
    const hash = createHash('sha256');
    if (legacy) {
      const evidence = await this.readLaunchEvidence(row);
      if (!evidence) return null;
      // A preview prepared using a different evidence policy cannot dispatch.
      if (this.options?.readLaunchEvidence) hash.update('external-launch-proof-v1\0').update(evidence);
      else {
        // Preserve fingerprints already stored by the built-in legacy event binding.
        const { root_flow_id: _rootFlowId, ...originalFields } = row;
        return hash.update('legacy-launch-event-v1\0').update(evidence).update(JSON.stringify(originalFields)).digest('hex');
      }
    }
    return hash.update(JSON.stringify(row)).digest('hex');
  }

  async observe(mode: RecoveryMode, workflowId: string, attempt: RecoveryAttempt, nodeId: string | null): Promise<RecoveryObservation> {
    if (mode === 'rerun') return this.observeRerun(workflowId, attempt);
    return nodeId === null ? { state: 'unknown', newFlowId: null } : this.observeRetry(workflowId, attempt, nodeId);
  }

  private async observeRetry(workflowId: string, attempt: RecoveryAttempt, nodeId: string): Promise<RecoveryObservation> {
    const nextEpoch = attempt.target.epoch + 1;
    const exact = (column: string) => exactRecoveryColumn(this.db, column);
    // Read the receipt and the exact latest execution together. Even a newer terminal
    // row can be a pre-invocation reservation closed by stale node reconciliation.
    const idText = this.db.dbType === 'sqlite' ? 'TEXT' : 'CHAR';
    const rows = await this.db.query<RunControl & { receipt_id: string | null; receipt: unknown;
      latest_node_id: string | null; latest_node_status: string | null; latest_node_completed_at: number | string | null;
      latest_node_context: string | null }>(`SELECT
      r.flow_id, r.status, r.completed_at, r.retry_epoch, e.event_id AS receipt_id, e.data_json AS receipt,
      CAST(latest.id AS ${idText}) AS latest_node_id, latest.status AS latest_node_status,
      latest.completed_at AS latest_node_completed_at, latest.system_context_json AS latest_node_context
      FROM flow_runs r LEFT JOIN node_executions latest ON latest.id = (
        SELECT MAX(n.id) FROM node_executions n WHERE n.flow_id = r.flow_id
        AND ${exact('n.flow_id')} AND ${exact('n.workflow_id')} AND ${exact('n.node_id')})
      LEFT JOIN flow_events e ON e.flow_id = r.flow_id AND ${exact('e.flow_id')} AND ${exact('e.workflow_id')}
        AND ${exact('e.node_id')} AND ${exact('e.event_type')} AND ${exact('e.event_id')}
      WHERE r.flow_id = ? AND ${exact('r.flow_id')} AND ${exact('r.workflow_id')} AND ${exact('r.origin_bot_id')} LIMIT 2`,
    [attempt.target.flowId, workflowId, nodeId, attempt.target.flowId, workflowId, nodeId, RECOVERY_RETRY_EVENT,
      recoveryRetryEventId(nextEpoch, attempt.requestId), attempt.target.flowId, attempt.target.flowId, workflowId, attempt.botId]);
    const base = { newFlowId: null };
    if (rows.length !== 1) return { ...base, state: 'unknown' };
    const [row] = rows;
    const epoch = positiveEpoch(row.retry_epoch ?? 0);
    if (epoch === attempt.target.epoch) return { ...base, state: 'pending' };
    if (epoch !== nextEpoch || row.receipt_id === null) return { ...base, state: 'unknown' };
    if (!hasNewRecoveryExecution(row.receipt, row.latest_node_id, nextEpoch, attempt.requestId)
      || (row.latest_node_status !== 'succeeded' && row.latest_node_status !== 'failed')
      || (positiveEpoch(row.latest_node_completed_at) ?? 0) === 0
      || !hasExecutorCompletion(row.latest_node_context, nextEpoch, row.receipt_id)) {
      return { ...base, state: 'pending' };
    }
    return this.terminal(row, null, attempt.startedAt);
  }

  private async verifiedRerunSourceCredentials(workflowId: string, attempt: RecoveryAttempt) {
    const exact = (column: string) => exactRecoveryColumn(this.db, column);
    const rows = await this.db.query<LaunchEvidenceRow>(`SELECT r.id, r.workflow_id, ${recoveryBatchFingerprintColumns(true)}
      FROM flow_runs r WHERE r.flow_id = ? AND ${exact('r.flow_id')} AND ${exact('r.workflow_id')}
      AND ${exact('r.origin_bot_id')} AND NOT ${trialRunSql('r.flow_id')} LIMIT 2`,
    [attempt.target.flowId, attempt.target.flowId, workflowId, attempt.botId]);
    if (rows.length !== 1) return null;
    const source = rows[0];
    const digest = await this.readLaunchEvidence(source);
    if (!digest) return null;
    const { credentials } = readRecoveryProvenance({ ...source, recovery_launch_origin_digest: digest });
    return typeof credentials.CLIENT_ID === 'string' && credentials.CLIENT_ID ? credentials : null;
  }

  private async observeRerun(workflowId: string, attempt: RecoveryAttempt): Promise<RecoveryObservation> {
    const legacy = this.legacyLaunchOrigin;
    if (!attempt.sessionId || !attempt.messageId || (legacy && attempt.messageId !== attempt.requestId)) {
      return { state: 'unknown', newFlowId: null };
    }
    // Only the external (device) verifier proves these credentials. The public
    // launch journal proves Bot/session origin, not a specific device or stage.
    const verifyDevice = legacy && Boolean(this.options?.readLaunchEvidence);
    const original = verifyDevice ? await this.verifiedRerunSourceCredentials(workflowId, attempt).catch(() => null) : null;
    if (verifyDevice && !original) return { state: 'unknown', newFlowId: null };
    // BaaS returns a fresh planned key; some adapters and TaskGuard store a
    // shorter form. Accept those aliases only for a known plan format whose
    // UUID is the receipt's exact message ID.
    const session = attempt.sessionId;
    const id = attempt.messageId;
    const agentPlan = /^agent:([^:]+):session:([^:]+):user:[^:]+$/.exec(session);
    const userPlan = /^user:[^:]+:session:([^:]+):agent:[^:]+$/.exec(session);
    const teclawPlan = /^agent:main:default:([^:]+):user:[^:]+$/.exec(session);
    const aliases = [session];
    if (agentPlan?.[2] === id || userPlan?.[1] === id || teclawPlan?.[1] === id) {
      aliases.push(id);
      if (agentPlan?.[1] === 'main') aliases.push(`agent:main:${id}`);
    }
    const exact = (column: string) => exactRecoveryColumn(this.db, column);
    const origin = legacy ? 'input_json, triggered_by, env, tag, ' : 'launch_origin_json, ';
    // Keep trial runs in the two-row ambiguity check, but never attribute a trial to the command.
    const trial = legacy ? `, ${trialRunSql('flow_runs.flow_id')} AS repair_trial` : '';
    const rows = await this.db.query<RunControl & LaunchEvidenceRow & { repair_trial?: number | string }>(`SELECT ${legacy ? 'id, root_flow_id, ' : ''}flow_id, workflow_id, origin_bot_id, origin_session_id,
      origin_session_key, state_json, params_json, credentials_json, ${origin}parent_flow_id, status, completed_at, retry_epoch${trial} FROM flow_runs
      WHERE ${exact('workflow_id')} AND ${exact('origin_bot_id')}
      AND (${aliases.map(() => exact('origin_session_id')).join(' OR ')}) AND flow_id <> ?
      AND parent_flow_id IS NULL AND started_at >= ? ORDER BY id LIMIT 2`,
    [workflowId, attempt.botId, ...aliases, attempt.target.flowId, Math.floor(attempt.startedAt / 1000)]);
    if (rows.length > 1) return { state: 'unknown', newFlowId: null };
    if (!rows.length) return { state: 'pending', newFlowId: null };
    const [row] = rows;
    if (legacy && row.repair_trial !== 0 && row.repair_trial !== '0') return { state: 'unknown', newFlowId: null };
    if (legacy) {
      row.recovery_launch_origin_digest = await this.readLaunchEvidence(row);
      // The direct registration has committed, but a host observer may still be
      // recording its proof. Do not attribute a run, and wait until the deadline.
      if (this.options?.readLaunchEvidence && row.recovery_launch_origin_digest === null) {
        return { state: 'pending', newFlowId: null };
      }
    }
    try {
      const provenance = readRecoveryProvenance(row);
      if (requireOriginalBot(row, provenance) !== attempt.botId || !aliases.includes(requireOriginalSession(row, provenance))) {
        return { state: 'unknown', newFlowId: null };
      }
      const { credentials } = provenance;
      if (original && (credentials.CLIENT_ID !== original.CLIENT_ID || credentials.BOT_TYPE !== original.BOT_TYPE
        || credentials.STAGE !== original.STAGE)) return { state: 'unknown', newFlowId: null };
    } catch (error) {
      if (!(error instanceof RunRecoveryError)) throw error;
      return { state: 'unknown', newFlowId: null };
    }
    if (positiveEpoch(row.retry_epoch ?? 0) !== 0) return { state: 'unknown', newFlowId: row.flow_id };
    return this.terminal(row, row.flow_id, attempt.startedAt);
  }

  private terminal(row: RunControl, newFlowId: string | null, sentAt: number): RecoveryObservation {
    const completedAt = positiveEpoch(row.completed_at);
    if (row.status === 'cancelled' || row.status === 'canceled' || row.status === 'aborted') return { state: 'unknown', newFlowId };
    if (completedAt === null || completedAt < Math.floor(sentAt / 1000)) return { state: 'pending', newFlowId };
    if (row.status === 'succeeded' || row.status === 'completed') return { state: 'succeeded', newFlowId };
    const target = failedTarget(row);
    return target ? { state: 'failed', newFlowId, target } : { state: 'pending', newFlowId };
  }
}
