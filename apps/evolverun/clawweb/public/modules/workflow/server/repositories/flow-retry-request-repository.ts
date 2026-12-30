/**
 * FlowRetryRequestRepository — mailbox table for cross-engine retry handoff.
 *
 * When a retry command lands on an engine instance that does not hold the
 * flow's TaskFlow state (different host), the requester posts a row here;
 * every engine polls, claims via CAS (exactly one winner), checks its LOCAL
 * openclaw registry for the flow, and either executes (state is local) or
 * releases for the next engine. A claimed row whose lease expires becomes
 * claimable again, so an engine dying mid-execution cannot wedge a request.
 */
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { hasResultSaveFailure, isResultSaveFailureMarked } from "./result-save-failure-marker.js";
import { resumeWithCheckpoint } from "./flow-run-retry-checkpoint.js";
import { hasOpenWebRetry, hasWebRetryPrefix, LEGACY_REQUEST_ID_SQL, RunIdRetryMailboxRepository,
  type WebRetryClaim } from "./run-id-retry-mailbox.js";

export type RetryExecutionOptions = { useCurrentDef?: boolean; debug?: boolean; inputOverrides?: Record<string, string> };

export type FlowRetryRequestRow = {
  options_json?: string | null;
  id: number;
  request_id: string;
  flow_id: string;
  node_id: string | null;
  reason: string | null;
  requester: string | null;
  status: string; // pending | claimed | completed | failed
  claim_engine: string | null;
  claimed_at: number | null;
  attempts: number;
  result_message: string | null;
  gmt_create: number;
  gmt_modified: number | null;
};

export type FlowRetryRequestInsert = {
  options?: RetryExecutionOptions;
  requestId: string;
  flowId: string;
  nodeId?: string | null;
  reason?: string | null;
  requester?: string | null;
};

export class RetryRequestCancelledError extends Error {
  constructor(flowId: string) {
    super(`Flow run "${flowId}" is cancelled and cannot be retried`);
    this.name = 'RetryRequestCancelledError';
  }
}

export class RetryRequestManagedElsewhereError extends Error {
  constructor(message = 'An audited retry is already open for this run') {
    super(message);
    this.name = 'RetryRequestManagedElsewhereError';
  }
}

export class FlowRetryRequestRepository {
  readonly webMailbox: RunIdRetryMailboxRepository;

  constructor(private db: IDatabase) {
    this.webMailbox = new RunIdRetryMailboxRepository(db);
  }

  admitWebRetry(flowId: string, nextEpoch: number, stateJson: string, claim: WebRetryClaim) {
    return resumeWithCheckpoint(this.db, flowId, nextEpoch, stateJson, undefined, claim);
  }

  /**
   * Post a retry request. If the same flow already has an open (pending or
   * claimed) request, returns that one instead of duplicating — duplicate
   * retry commands for one flow must not multiply executions.
   */
  async create(input: FlowRetryRequestInsert): Promise<FlowRetryRequestRow | null> {
    if (hasWebRetryPrefix(input.requestId)) throw new RetryRequestManagedElsewhereError('Reserved retry request ID');
    // Fast path: a run already carrying the terminal result-save-failure marker can never be
    // retried, so refuse before opening the parent-locked transaction and avoid contending on
    // the flow_runs row lock when concurrent retry requests pile up on the same stuck run. A
    // negative read is not authoritative; the in-transaction hasResultSaveFailure re-checks.
    if (await isResultSaveFailureMarked(this.db, input.flowId)) throw new RetryRequestManagedElsewhereError('Unconfirmed execution result; this run cannot be retried');
    try {
      return await this.db.transaction(async tx => {
        // Lock the same run row as abort and other creators before deduping.
        // Missing runs remain allowed; cancelled runs must not be touched.
        await tx.exec("UPDATE flow_runs SET flow_id = flow_id WHERE flow_id = ? AND status NOT IN ('cancelled', 'canceled')", [input.flowId]);
        const rejectCancelled = async () => {
          const cancelled = await tx.query<{ flow_id: string }>(
            "SELECT flow_id FROM flow_runs WHERE flow_id = ? AND status IN ('cancelled', 'canceled')",
            [input.flowId],
          );
          if (cancelled.length) throw new RetryRequestCancelledError(input.flowId);
        };
        await rejectCancelled();
        if (await hasResultSaveFailure(tx, input.flowId)) throw new RetryRequestManagedElsewhereError('Unconfirmed execution result; this run cannot be retried');
        // Uses the existing status column so this remains compatible before DDL.
        const [managed] = await tx.query<{ request_id: string }>(
          "SELECT request_id FROM flow_retry_requests WHERE flow_id = ? AND status = 'v2_managed' LIMIT 1", [input.flowId]);
        if (managed) throw new RetryRequestManagedElsewhereError();
        if (await hasOpenWebRetry(tx, input.flowId)) throw new RetryRequestManagedElsewhereError('A Web retry is already open for this run');
        const open = await tx.query<FlowRetryRequestRow>(
          `SELECT * FROM flow_retry_requests WHERE flow_id = ? AND ${LEGACY_REQUEST_ID_SQL} AND status IN ('pending','claimed')
           AND NOT EXISTS (SELECT 1 FROM flow_runs WHERE flow_id = ? AND status IN ('cancelled', 'canceled'))
           ORDER BY id ASC LIMIT 1`,
          [input.flowId, input.flowId],
        );
        if (open[0]) return open[0];
        const now = tx.dialect.now();
        const result = await tx.exec(
          `INSERT INTO flow_retry_requests (request_id, flow_id, node_id, reason, requester, options_json, status, attempts, gmt_create, gmt_modified)
           SELECT ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?
           WHERE NOT EXISTS (SELECT 1 FROM flow_runs WHERE flow_id = ? AND status IN ('cancelled', 'canceled'))`,
          [input.requestId, input.flowId, input.nodeId ?? null, input.reason ?? null, input.requester ?? null, input.options ? JSON.stringify(input.options) : null, now, now, input.flowId],
        );
        if (result.affectedRows === 0) {
          await rejectCancelled();
          throw new Error(`Failed to create retry request for flow ${input.flowId}`);
        }
        const rows = await tx.query<FlowRetryRequestRow>(
          "SELECT * FROM flow_retry_requests WHERE request_id = ?",
          [input.requestId],
        );
        return rows[0] ?? null;
      });
    } catch (error) {
      if (error instanceof RetryRequestCancelledError || error instanceof RetryRequestManagedElsewhereError) throw error;
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRetryRequestRepository.create failed: ${msg} (dbType=${this.db.dbType}, flowId=${input.flowId})`);
      return null;
    }
  }

  /**
   * Claim open requests. Two-step: select candidates, then CAS each one.
   * Only rows where the CAS lands (affectedRows > 0) are returned, so
   * concurrent engine processes never execute the same request twice.
   * `leaseSecs` makes a dead claimer's row claimable again.
   */
  async claimPending(limit: number, leaseSecs: number, claimEngine: string, nowSecs: number, flowIds?: string[], supportsOptions = true): Promise<FlowRetryRequestRow[]> {
    try {
      const leaseCutoff = nowSecs - leaseSecs;
      const flowFilter = flowIds && flowIds.length > 0
        ? `flow_id IN (${flowIds.map(() => "?").join(", ")}) AND `
        : "";
      const candidates = await this.db.query<FlowRetryRequestRow>(
        `SELECT * FROM flow_retry_requests
         WHERE NOT EXISTS (SELECT 1 FROM flow_runs WHERE flow_runs.flow_id = flow_retry_requests.flow_id AND flow_runs.status IN ('cancelled', 'canceled'))
           AND ${LEGACY_REQUEST_ID_SQL} AND ${supportsOptions ? "" : "(options_json IS NULL OR options_json = '{}') AND "}${flowFilter}(status = 'pending' OR (status = 'claimed' AND claimed_at IS NOT NULL AND claimed_at < ?))
         ORDER BY id ASC LIMIT ?`,
        [...(flowIds ?? []), leaseCutoff, limit],
      );
      const claimed: FlowRetryRequestRow[] = [];
      for (const row of candidates) {
        const result = await this.db.transaction(async tx => {
          // Serialize against a concurrent result-save failure projection.
          const [run] = await tx.query<{ flow_id: string }>(`SELECT flow_id FROM flow_runs WHERE flow_id = ?${tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [row.flow_id]);
          const parentFlowId = run?.flow_id ?? row.flow_id;
          if (await hasResultSaveFailure(tx, parentFlowId) || await hasOpenWebRetry(tx, parentFlowId)) return { affectedRows: 0 };
          return tx.exec(
          `UPDATE flow_retry_requests SET status = 'claimed', claim_engine = ?, claimed_at = ?
           WHERE request_id = ? AND ${LEGACY_REQUEST_ID_SQL} AND (status = 'pending' OR (status = 'claimed' AND claimed_at IS NOT NULL AND claimed_at < ?))
             AND NOT EXISTS (SELECT 1 FROM flow_runs WHERE flow_runs.flow_id = flow_retry_requests.flow_id AND flow_runs.status IN ('cancelled', 'canceled'))`,
          [claimEngine, nowSecs, row.request_id, leaseCutoff],
          );
        });
        if (result.affectedRows > 0) claimed.push({ ...row, status: "claimed", claim_engine: claimEngine, claimed_at: nowSecs });
      }
      return claimed;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRetryRequestRepository.claimPending failed: ${msg} (dbType=${this.db.dbType})`);
      return [];
    }
  }

  /** Mark a claimed request finished (ok=true → completed, ok=false → failed). */
  async complete(requestId: string, ok: boolean, message: string): Promise<boolean> {
    if (hasWebRetryPrefix(requestId)) return false;
    try {
      const result = await this.db.exec(
        `UPDATE flow_retry_requests SET status = ?, result_message = ? WHERE request_id = ? AND ${LEGACY_REQUEST_ID_SQL}
          AND status IN ('pending','claimed','completed','failed')`,
        [ok ? "completed" : "failed", message, requestId],
      );
      return result.affectedRows > 0;
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRetryRequestRepository.complete failed: ${msg} (dbType=${this.db.dbType}, requestId=${requestId})`);
      return false;
    }
  }

  /** Hand a claimed request back to the pool (state not on this host). */
  async release(requestId: string): Promise<boolean> {
    if (hasWebRetryPrefix(requestId)) return false;
    try {
      const [claim] = await this.db.query<Pick<FlowRetryRequestRow, 'request_id' | 'flow_id' | 'claim_engine' | 'claimed_at'>>(
        `SELECT request_id, flow_id, claim_engine, claimed_at FROM flow_retry_requests
          WHERE request_id = ? AND ${LEGACY_REQUEST_ID_SQL} AND status = 'claimed'`, [requestId]);
      if (!claim || claim.claim_engine == null || claim.claimed_at == null) return false;
      return await this.db.transaction(async tx => {
        const [run] = await tx.query<{ flow_id: string }>(`SELECT flow_id FROM flow_runs WHERE flow_id = ?${tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [claim.flow_id]);
        if (await hasOpenWebRetry(tx, run?.flow_id ?? claim.flow_id)) return false;
        // Releasing is not authority to reopen terminal rows or to change a lease
        // that rotated after the discovery read. Legacy callers only supply requestId.
        const result = await tx.exec(`UPDATE flow_retry_requests SET status = 'pending', attempts = attempts + 1, claim_engine = NULL, claimed_at = NULL
          WHERE request_id = ? AND flow_id = ? AND ${LEGACY_REQUEST_ID_SQL} AND status = 'claimed' AND claim_engine = ? AND claimed_at = ?`,
        [claim.request_id, claim.flow_id, claim.claim_engine, claim.claimed_at]);
        return result.affectedRows === 1;
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.warn(`[db] FlowRetryRequestRepository.release failed: ${msg} (dbType=${this.db.dbType}, requestId=${requestId})`);
      return false;
    }
  }
}
