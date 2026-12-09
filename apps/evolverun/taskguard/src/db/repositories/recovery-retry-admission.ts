import type { RecoveryRetryAdmission } from "../../recovery/retry-request.js";
import { nowForDb, type IDatabase } from "../types.js";
import type { RetryResumeOutcome } from "./flow-run-lifecycle.js";
import { prepareRetryCheckpoint, validateRecoveryRetryAdmission, validateRetryCheckpoint } from "./retry-checkpoint.js";

const EVENT_TYPE = "node_recovery_retry_admitted";
const receiptPrefix = (nextEpoch: number) => `cortex-retry-admitted:${nextEpoch}:`;
const exact = (db: IDatabase, expression: string) => db.dbType === "mysql"
  ? `BINARY ${expression} = BINARY ?` : `${expression} COLLATE BINARY = ?`;

/** An uncorrelated legacy retry must never replay a strict admission. */
export async function hasRecoveryRetryReceiptForEpoch(
  tx: IDatabase, flowId: string, workflowId: string, nextEpoch: number,
): Promise<boolean> {
  const prefix = receiptPrefix(nextEpoch); // A validated integer, never user-controlled LIKE syntax.
  const prefixGuard = tx.dbType === "mysql" ? "BINARY event_id LIKE BINARY ?"
    : `event_id LIKE ? AND ${exact(tx, "substr(event_id, 1, ?)")}`;
  const params = tx.dbType === "mysql" ? [`${prefix}%`] : [`${prefix}%`, prefix.length, prefix];
  const receipt = await tx.query(
    `SELECT event_id FROM flow_events WHERE ${exact(tx, "flow_id")} AND ${exact(tx, "workflow_id")}
     AND ${exact(tx, "event_type")} AND ${prefixGuard} LIMIT 1`,
    [flowId, workflowId, EVENT_TYPE, ...params],
  );
  return receipt.length > 0;
}

/** Strict admission and its durable receipt are one transaction. */
export async function resumeRunForRecoveryRetry(
  db: IDatabase, flowId: string, nextEpoch: number, stateJson: string, recovery: RecoveryRetryAdmission,
): Promise<RetryResumeOutcome> {
  validateRecoveryRetryAdmission(flowId, nextEpoch, stateJson, recovery);
  return db.transaction(async tx => {
    const mysql = tx.dbType === "mysql";
    const matches = (expression: string) => exact(tx, expression);
    type SavedRun = {
      status: string; retry_epoch: number; workflow_id: string; state_json: string | null;
      params_json: string | null; completed_at: number | null;
    };
    const [row] = await tx.query<SavedRun>(
      `SELECT status, retry_epoch, workflow_id, state_json, params_json, completed_at FROM flow_runs
       WHERE ${matches("flow_id")}${mysql ? " FOR UPDATE" : ""}`, [flowId],
    );
    if (!row) return "not_found";
    validateRetryCheckpoint(stateJson, nextEpoch, row.workflow_id);
    const eventId = `${receiptPrefix(nextEpoch)}${recovery.requestId}`;
    if (row.status === "running" && row.retry_epoch === nextEpoch && row.completed_at === null) {
      const receipt = await tx.query(
        `SELECT event_id FROM flow_events WHERE ${matches("flow_id")} AND ${matches("workflow_id")}
         AND ${matches("node_id")} AND ${matches("event_type")} AND ${matches("event_id")} LIMIT 1`,
        [flowId, row.workflow_id, recovery.nodeId, EVENT_TYPE, eventId],
      );
      return receipt.length ? "resumed" : "conflict";
    }
    if (row.status !== "failed" || row.completed_at == null || row.completed_at <= 0 || row.retry_epoch !== nextEpoch - 1) {
      return "conflict";
    }
    const checkpoint = prepareRetryCheckpoint(row, nextEpoch, stateJson);
    // Use execution chronology, not attempt numbers, which can reset on manual retry.
    const latestStatus = `(SELECT status FROM node_executions WHERE ${matches("flow_id")} AND ${matches("workflow_id")}
      AND ${matches("node_id")} ORDER BY started_at DESC, id DESC LIMIT 1)`;
    const now = nowForDb(tx.dbType);
    const result = await tx.exec(
      `UPDATE flow_runs SET status = 'running', retry_epoch = ?, state_json = ?, params_json = ?, completed_at = NULL, gmt_modified = ?
       WHERE ${matches("flow_id")} AND ${matches("workflow_id")} AND retry_epoch = ? AND ${matches("status")} AND completed_at > 0
         AND ${matches(latestStatus)}`,
      [nextEpoch, checkpoint.stateJson, checkpoint.paramsJson, now, flowId, row.workflow_id, nextEpoch - 1, "failed",
        flowId, row.workflow_id, recovery.nodeId, "failed"],
    );
    if (result.affectedRows === 0) return "conflict";
    if (result.affectedRows !== 1) throw new Error("Unexpected number of runs updated by recovery retry");
    const event = await tx.exec(
      `INSERT INTO flow_events (event_id, flow_id, workflow_id, node_id, event_type, time, data_json, gmt_create, gmt_modified)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      [eventId, flowId, row.workflow_id, recovery.nodeId, EVENT_TYPE, Math.floor(Date.now() / 1000),
        JSON.stringify({ retryEpoch: nextEpoch, requestId: recovery.requestId }), now, now],
    );
    if (event.affectedRows !== 1) throw new Error("Recovery retry admission was not journaled");
    return "resumed";
  });
}
