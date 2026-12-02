import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { exactRecoveryColumn, RECOVERY_RETRY_EVENT, recoveryRetryEventId } from '../../repositories/run-recovery-retry-admission.js';
import { readRecoveryProvenance, requireOriginalBot, requireOriginalSession, RunRecoveryError,
  type RecoveryProvenanceRow } from '../run-recovery-provenance.js';
import { positiveEpoch } from './policy.js';
import type { RecoveryAttempt, RecoveryMode, RecoveryTarget } from './types.js';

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

export class RunRecoveryBatchSource {
  constructor(private readonly db: IDatabase) {}

  async candidates(workflowId: string, from: number, to: number, limit: number): Promise<RecoveryTarget[]> {
    const rows = await this.db.query<RunControl>(`SELECT r.flow_id, r.status, r.completed_at, r.retry_epoch
      FROM flow_runs r WHERE r.workflow_id = ? AND r.status = 'failed' AND r.completed_at BETWEEN ? AND ?
      ORDER BY r.completed_at DESC, r.flow_id DESC LIMIT ?`, [workflowId, from, to, limit]);
    return rows.map(row => {
      const snapshot = failedTarget(row);
      if (!snapshot) throw new Error('Invalid recovery source');
      return snapshot;
    });
  }

  async failedNodes(workflowId: string, flowId: string): Promise<string[]> {
    const rows = await this.db.query<{ node_id: string; status: string }>(`SELECT node_id, status FROM node_executions
      WHERE flow_id = ? AND workflow_id = ? ORDER BY started_at DESC, id DESC`, [flowId, workflowId]);
    const latest = new Map<string, string>();
    for (const row of rows) if (!latest.has(row.node_id)) latest.set(row.node_id, row.status);
    return [...latest].filter(([, status]) => status === 'failed').map(([id]) => id);
  }

  async failed(workflowId: string, flowId: string): Promise<RecoveryTarget | null> {
    const rows = await this.db.query<RunControl>(`SELECT flow_id, status, completed_at, retry_epoch FROM flow_runs
      WHERE workflow_id = ? AND flow_id = ?`, [workflowId, flowId]);
    return rows[0]?.flow_id === flowId ? failedTarget(rows[0]) : null;
  }

  // Freeze launch input, routing, and source generation without persisting raw input into the batch queue.
  async sourceFingerprint(workflowId: string, flowId: string): Promise<string | null> {
    const rows = await this.db.query<{ flow_id: string; parent_flow_id: string | null }>(`SELECT r.flow_id, r.parent_flow_id,
      r.origin_bot_id, r.origin_session_key, r.origin_session_id, r.env, r.tag, r.engine, r.plugin_version,
      r.input_json, r.params_json, r.credentials_json, r.state_json, r.launch_origin_json, r.triggered_by, r.workflow_version, r.workflow_deploy_number FROM flow_runs r
      WHERE r.workflow_id = ? AND r.flow_id = ? AND r.status = 'failed'
      AND NOT EXISTS (SELECT 1 FROM workflow_repair_release_records t
        WHERE t.record_kind IN ('trial', 'trial_run') AND t.record_id = r.flow_id)`, [workflowId, flowId]);
    const row = rows[0];
    if (row?.flow_id !== flowId || row.parent_flow_id) return null;
    return createHash('sha256').update(JSON.stringify(row)).digest('hex');
  }

  async observe(mode: RecoveryMode, workflowId: string, attempt: RecoveryAttempt, nodeId: string | null): Promise<RecoveryObservation> {
    if (mode === 'rerun') return this.observeRerun(workflowId, attempt);
    return nodeId === null ? { state: 'unknown', newFlowId: null } : this.observeRetry(workflowId, attempt, nodeId);
  }

  private async observeRetry(workflowId: string, attempt: RecoveryAttempt, nodeId: string): Promise<RecoveryObservation> {
    const nextEpoch = attempt.target.epoch + 1;
    const exact = (column: string) => exactRecoveryColumn(this.db, column);
    // One SQL snapshot reads the parent attempt and the atomic admission receipt.
    // A legacy retry event is neither a claim nor evidence of this generation.
    const [row] = await this.db.query<RunControl & { correlated: number | string }>(`SELECT r.flow_id, r.status,
      r.completed_at, r.retry_epoch, EXISTS (SELECT 1 FROM flow_events e
        WHERE ${exact('e.flow_id')} AND ${exact('e.workflow_id')} AND ${exact('e.node_id')}
        AND ${exact('e.event_type')} AND ${exact('e.event_id')}) AS correlated
      FROM flow_runs r WHERE ${exact('r.workflow_id')} AND ${exact('r.flow_id')} AND ${exact('r.origin_bot_id')}`,
    [attempt.target.flowId, workflowId, nodeId, RECOVERY_RETRY_EVENT, recoveryRetryEventId(nextEpoch, attempt.requestId),
      workflowId, attempt.target.flowId, attempt.botId]);
    const base = { newFlowId: null };
    if (!row) return { ...base, state: 'unknown' };
    const epoch = positiveEpoch(row.retry_epoch ?? 0);
    if (epoch === attempt.target.epoch) return { ...base, state: 'pending' };
    if (epoch !== nextEpoch || Number(row.correlated) !== 1) return { ...base, state: 'unknown' };
    return this.terminal(row, null, attempt.startedAt);
  }

  private async observeRerun(workflowId: string, attempt: RecoveryAttempt): Promise<RecoveryObservation> {
    if (!attempt.sessionId || !attempt.messageId) return { state: 'unknown', newFlowId: null };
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
    const rows = await this.db.query<RunControl & RecoveryProvenanceRow>(`SELECT flow_id, workflow_id, origin_bot_id, origin_session_id,
      origin_session_key, state_json, params_json, credentials_json, launch_origin_json, parent_flow_id, status, completed_at, retry_epoch FROM flow_runs
      WHERE ${exact('workflow_id')} AND ${exact('origin_bot_id')}
      AND (${aliases.map(() => exact('origin_session_id')).join(' OR ')}) AND flow_id <> ?
      AND parent_flow_id IS NULL AND started_at >= ? ORDER BY id LIMIT 2`,
    [workflowId, attempt.botId, ...aliases, attempt.target.flowId, Math.floor(attempt.startedAt / 1000)]);
    if (rows.length > 1) return { state: 'unknown', newFlowId: null };
    if (!rows.length) return { state: 'pending', newFlowId: null };
    const [row] = rows;
    try {
      const provenance = readRecoveryProvenance(row);
      if (requireOriginalBot(row, provenance) !== attempt.botId || !aliases.includes(requireOriginalSession(row, provenance))) {
        return { state: 'unknown', newFlowId: null };
      }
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
