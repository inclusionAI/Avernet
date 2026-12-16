import { createHash, type KeyObject } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { trialRunSql } from '@avernet/clawweb-shared/server/services/run-purpose';
import { readRunRecoveryLaunchEvidence } from '../../repositories/run-recovery-launch-evidence.js';
import { exactRecoveryColumn, RECOVERY_RETRY_EVENT, recoveryRetryEventId } from '../../repositories/run-recovery-retry-admission.js';
import { readRecoveryProvenance, requireOriginalBot, requireOriginalSession, RunRecoveryError,
  type RecoveryProvenanceRow } from '../run-recovery-provenance.js';
import { freshMessageFingerprint, type FreshMessageRun } from './fresh-message-source.js';
import { positiveEpoch } from './policy.js';
import { recoveryBatchFingerprintColumns } from './source-schema.js';
import type { RecoveryAttempt, RecoveryMode, RecoveryTarget } from './types.js';

type RunIncarnation = { id: number; flow_id: string; workflow_id: string };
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
  /** Fixed policy for freshMessageSource only; legacy fingerprints and observation are unchanged. */
  readonly sourceEvidence?: 'native-run';

  constructor(private readonly db: IDatabase, private readonly options?: {
    exactIds: boolean; launchOrigin?: 'legacy-no-column'; launchEvidenceKey?: KeyObject;
    sourceEvidence?: 'native-run';
  }) {
    const sourceEvidence = options?.sourceEvidence;
    if (sourceEvidence !== undefined && sourceEvidence !== 'native-run') throw new Error('Unknown recovery source evidence policy');
    Object.defineProperty(this, 'sourceEvidence', { value: sourceEvidence, enumerable: true, writable: false, configurable: false });
  }

  private get legacyLaunchOrigin(): boolean { return this.options?.launchOrigin === 'legacy-no-column'; }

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
    const rows = await this.db.query<RunIncarnation & { parent_flow_id: string | null }>(`SELECT
      ${legacy ? 'r.id, r.workflow_id, ' : ''}${recoveryBatchFingerprintColumns(legacy)} FROM flow_runs r
      WHERE r.workflow_id = ? AND r.flow_id = ?${exactScope} AND r.status = 'failed'
      AND NOT ${trialRunSql('r.flow_id')}`,
    [workflowId, flowId, ...(exact ? [workflowId, flowId] : [])]);
    const row = rows[0];
    if (row?.flow_id !== flowId || row.parent_flow_id) return null;
    const hash = createHash('sha256');
    if (legacy) {
      const evidence = await readRunRecoveryLaunchEvidence(this.db, row, this.options?.launchEvidenceKey);
      if (!evidence) return null;
      // A preview prepared using a different evidence policy cannot dispatch.
      hash.update(this.options?.launchEvidenceKey ? 'authenticated-launch-event-v1\0' : 'legacy-launch-event-v1\0').update(evidence);
    }
    return hash.update(JSON.stringify(row)).digest('hex');
  }

  /** Direct, fresh-message policy only. Unlike a session replay, an absent journal is not a blocker. */
  async freshMessageSource(workflowId: string, target: RecoveryTarget, mode: RecoveryMode, nodeId: string | null) {
    const { flowId } = target;
    const legacy = this.legacyLaunchOrigin;
    const exact = (column: string) => exactRecoveryColumn(this.db, column);
    // Bind the latest execution row, not just the node name: a subsequent failed attempt
    // of the same node must not borrow its predecessor's ticket. Keep BIGINT lossless.
    const idType = this.db.dbType === 'sqlite' ? 'TEXT' : 'CHAR';
    // Check workflow on the latest row, not in WHERE: a newer conflicting workflow
    // record must never fall through to an older eligible execution.
    const execution = mode === 'retry' ? `(SELECT CASE WHEN n.status = 'failed' AND ${exact('n.workflow_id')} THEN CAST(n.id AS ${idType}) END
      FROM node_executions n WHERE n.flow_id = ? AND ${exact('n.flow_id')} AND ${exact('n.node_id')}
      ORDER BY n.started_at DESC, n.id DESC LIMIT 1)` : 'NULL';
    const [row] = await this.db.query<FreshMessageRun & { retry_epoch: number | null; node_row_id: string | null }>(`SELECT ${execution} AS node_row_id,
      r.id, r.workflow_id, r.root_flow_id, ${recoveryBatchFingerprintColumns(legacy)}, r.status, r.completed_at, r.retry_epoch,
      r.result_json FROM flow_runs r WHERE r.workflow_id = ? AND r.flow_id = ? AND ${exact('r.workflow_id')} AND ${exact('r.flow_id')}
      AND r.status = 'failed' AND r.parent_flow_id IS NULL AND NOT ${trialRunSql('r.flow_id')}`,
    [...(mode === 'retry' ? [workflowId, flowId, flowId, nodeId] : []), workflowId, flowId, workflowId, flowId]);
    if (!row || row.workflow_id !== workflowId || row.flow_id !== flowId || (mode === 'retry' && !row.node_row_id)) return null;
    const current = failedTarget(row);
    if (!current || current.completedAt !== target.completedAt || current.epoch !== target.epoch) return null;
    // Native policy delegates authority to the host's native Run checks, not a website journal.
    // Keep column/checkpoint contradictions and all legacy readers intact.
    if (legacy && this.sourceEvidence !== 'native-run') row.recovery_launch_origin_digest = await readRunRecoveryLaunchEvidence(this.db, row,
      this.options?.launchEvidenceKey, { rejectInvalid: true });
    const runFingerprint = freshMessageFingerprint(row, mode);
    return { originBotId: row.origin_bot_id, runFingerprint,
      fingerprint: createHash('sha256').update(JSON.stringify([runFingerprint, nodeId, row.node_row_id])).digest('hex') };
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
    const legacy = this.legacyLaunchOrigin;
    if (!attempt.sessionId || !attempt.messageId || (legacy && attempt.messageId !== attempt.requestId)) {
      return { state: 'unknown', newFlowId: null };
    }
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
    const origin = legacy ? '' : 'launch_origin_json, ';
    // Keep trial runs in the two-row ambiguity check, but never attribute a trial to the command.
    const trial = legacy ? `, ${trialRunSql('flow_runs.flow_id')} AS repair_trial` : '';
    const rows = await this.db.query<RunControl & RunIncarnation & RecoveryProvenanceRow & { repair_trial?: number | string }>(`SELECT ${legacy ? 'id, ' : ''}flow_id, workflow_id, origin_bot_id, origin_session_id,
      origin_session_key, state_json, params_json, credentials_json, ${origin}parent_flow_id, status, completed_at, retry_epoch${trial} FROM flow_runs
      WHERE ${exact('workflow_id')} AND ${exact('origin_bot_id')}
      AND (${aliases.map(() => exact('origin_session_id')).join(' OR ')}) AND flow_id <> ?
      AND parent_flow_id IS NULL AND started_at >= ? ORDER BY id LIMIT 2`,
    [workflowId, attempt.botId, ...aliases, attempt.target.flowId, Math.floor(attempt.startedAt / 1000)]);
    if (rows.length > 1) return { state: 'unknown', newFlowId: null };
    if (!rows.length) return { state: 'pending', newFlowId: null };
    const [row] = rows;
    if (legacy && row.repair_trial !== 0 && row.repair_trial !== '0') return { state: 'unknown', newFlowId: null };
    if (legacy) row.recovery_launch_origin_digest = await readRunRecoveryLaunchEvidence(this.db, row, this.options?.launchEvidenceKey);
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
