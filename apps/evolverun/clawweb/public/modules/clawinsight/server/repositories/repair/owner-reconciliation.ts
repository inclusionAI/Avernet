import { randomUUID } from "node:crypto";
import { nowForDb, type IDatabase } from "@avernet/clawweb-shared/server/db";
import { SessionRecoveryError } from "../../services/repair/session-recovery/errors.js";
import type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";
import { forUpdate, resultDigest, serializePayload, terminalEnvelope, toToolCall, type AgentToolCallRow } from "./agent-tool-call-record.js";

type Confirmation = {
  taskId: string; ownerId: string; botId: string; fingerprint: string; plane: string;
  sourceToolCallId: string; evidenceToolCallId: string; outcome: "applied" | "not_applied"; summary: string;
};

function conflict(): never {
  throw new SessionRecoveryError(409, "write_reconciliation_conflict", "原写入或核实状态已变化，请核对回执");
}

/** Append a terminal audit record under the original task lock. No pending call or execution lease is issued. */
export async function appendOwnerReconciliation(db: IDatabase, input: Confirmation) {
  return db.transaction(async tx => {
    const [row] = await tx.query<{ config_json: string }>(
      "SELECT config_json FROM ce_tasks WHERE task_id = ? AND task_type = 'session_recovery'" + forUpdate(tx), [input.taskId]);
    const sameTarget = (task: RecoveryStoredTask) => !task.simulation && task.controlPlaneEnvironment === input.plane
      && task.request.target.entity_id === input.ownerId && task.request.target.bot_id === input.botId
      && task.runtimeTarget?.fingerprint === input.fingerprint;
    const task: RecoveryStoredTask = row && JSON.parse(row.config_json);
    if (!task || task.taskId !== input.taskId || !sameTarget(task) || !["canceled", "failed", "completed"].includes(task.status)
      || (task.execution && task.execution.state !== "ended")) conflict();
    const [sourceRow] = await tx.query<AgentToolCallRow>(
      "SELECT * FROM ce_repair_tool_calls WHERE call_id = ? AND task_id = ? AND is_write = 1" +
      " AND tool_name = 'apply_action' AND status = 'unknown'", [input.sourceToolCallId, input.taskId]);
    if (!sourceRow || sourceRow.call_id !== input.sourceToolCallId || sourceRow.task_id !== input.taskId) conflict();
    const source = toToolCall(sourceRow);
    const request = serializePayload(input, "ownerReconciliation");
    const prior = await tx.query<AgentToolCallRow>(
      "SELECT * FROM ce_repair_tool_calls WHERE task_id = ? AND tool_name = 'reconcile_write' AND status = 'succeeded'", [task.taskId]);
    for (const call of prior.map(toToolCall)) {
      if ((call.result as { sourceToolCallId?: string })?.sourceToolCallId !== source.callId) continue;
      if (call.operation !== "owner_reconciliation" || serializePayload(call.request, "ownerReconciliation") !== request) conflict();
      return { toolCallId: call.callId };
    }
    // Compare start against settlement, not just insertion order. Same-second reads cannot prove ordering.
    const [read] = await tx.query<AgentToolCallRow & { config_json: string }>(
      "SELECT r.*, t.config_json FROM ce_repair_tool_calls r JOIN ce_tasks t ON t.task_id = r.task_id" +
      " WHERE r.call_id = ? AND r.is_write = 0 AND r.tool_name = 'runtime_inspect' AND r.status = 'succeeded'" +
      " AND t.task_type = 'session_recovery' AND r.id > ? AND r.gmt_create >" +
      " (SELECT gmt_modified FROM ce_repair_tool_calls WHERE call_id = ?)", [input.evidenceToolCallId, source.id, source.callId]);
    const resultData = read && toToolCall(read).result as { status?: string; exitCode?: number; httpStatus?: number };
    const validRead = resultData?.status === "success" && (read.operation === "engine_read"
      ? typeof resultData.httpStatus === "number" && resultData.httpStatus >= 200 && resultData.httpStatus < 300
      : resultData.exitCode === 0);
    if (!read || !validRead || read.call_id !== input.evidenceToolCallId || !sameTarget(JSON.parse(read.config_json))
      || read.task_id === task.taskId || !read.result_digest) {
      throw new SessionRecoveryError(422, "invalid_write_evidence", "须引用原写入结果未知后，同一实例后续任务的成功现场读取回执");
    }
    const toolCallId = "tc-" + randomUUID();
    const result = serializePayload(terminalEnvelope({ status: "succeeded", errorCode: null, errorMessage: null,
      downstreamTraceId: null, result: { sourceToolCallId: source.callId, sourceResultDigest: source.resultDigest,
        outcome: input.outcome, summary: input.summary, ownerId: input.ownerId, recorded_at_ms: Date.now(),
        evidenceToolCallIds: [read.call_id], evidenceTaskId: read.task_id, evidenceResultDigest: read.result_digest } }), "terminalEnvelope");
    const now = nowForDb(tx.dbType);
    await tx.exec("INSERT INTO ce_repair_tool_calls (call_id, task_id, step_id, execution_id, authorization_scope_digest," +
      " client_request_id, tool_name, operation, request_json, is_write, status, result_json, result_digest, gmt_create, gmt_modified)" +
      " VALUES (?, ?, ?, ?, ?, ?, 'reconcile_write', 'owner_reconciliation', ?, 0, 'succeeded', ?, ?, ?, ?)",
      [toolCallId, task.taskId, source.stepId, source.executionId, source.authorizationScopeDigest,
        "owner-" + toolCallId, request, result, resultDigest(result), now, now]);
    return { toolCallId };
  });
}
