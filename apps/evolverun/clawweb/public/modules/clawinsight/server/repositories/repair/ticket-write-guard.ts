import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { SessionRecoveryError } from "../../services/repair/session-recovery/errors.js";
import type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";
import { exactRecoveryIdentity } from "./session-recovery-schedule-migration.js";

/**
 * Inside the existing task/ledger transaction. Consult earlier rows for this
 * owner and Bot only (idx_ce_tasks_object). A later dispatch cannot displace
 * a running one. Unrelated conversations and independent instances stay free.
 */
export async function guardTicketWrite(db: IDatabase, task: RecoveryStoredTask, tool: string) {
  const { request, runtimeTarget } = task;
  if (!runtimeTarget || task.simulation) return;
  const ticket = request.ticket;
  const event = ticket ? ticket.diagnosisEventId : request.event_id;
  const extract = (path: string) => {
    const value = "JSON_EXTRACT(config_json, '$." + path + "')";
    return exactRecoveryIdentity(db, db.dbType === "sqlite" ? value : "JSON_UNQUOTE(" + value + ")");
  };
  const same: string[] = [];
  const bindings: (string | number)[] = [];
  if (event) {
    // A ticket's event_id is a synthetic delivery identity. Compare original diagnoses on both sides.
    const originalEvent = "CASE WHEN JSON_EXTRACT(config_json, '$.request.ticket') IS NULL THEN " +
      extract("request.event_id") + " ELSE " + extract("request.ticket.diagnosisEventId") + " END";
    same.push("(" + originalEvent + ") = ?");
    bindings.push(event);
  }
  if (request.trace_id && request.fault_at_ms) {
    same.push("(" + extract("request.trace_id") + " = ? AND JSON_EXTRACT(config_json, '$.request.fault_at_ms') = ?)");
    bindings.push(request.trace_id, request.fault_at_ms);
  }
  if (!same.length && tool !== "apply_action") return;
  // Exclude self-healing/self-healing pairs, even when the host enables ticket intake.
  const paired = ticket ? "" : " AND JSON_EXTRACT(config_json, '$.request.ticket') IS NOT NULL";
  const incident = same.length ? same.join(" OR ") : "0 = 1";
  const overlap = tool === "apply_action"
    ? " OR (status IN ('pending','running','waiting_owner') AND " + extract("phase") + " = 'apply')" : "";
  const [row] = await db.query<{ task_id: string }>(
    "SELECT task_id FROM ce_tasks WHERE user_id = ? AND bot_id = ? AND task_type = 'session_recovery'" +
    " AND id < (SELECT id FROM ce_tasks WHERE task_id = ?)" + paired +
    " AND " + extract("runtimeTarget.fingerprint") + " = ?" +
    " AND " + extract("controlPlaneEnvironment") + " = ?" +
    " AND (((" + incident + ") AND (status IN ('pending','running','waiting_owner','waiting_effect')" +
    " OR EXISTS (SELECT 1 FROM ce_repair_tool_calls c WHERE c.task_id = ce_tasks.task_id" +
    " AND c.is_write = 1 AND c.tool_name = ? AND c.status IN ('pending','executing','succeeded','unknown'))))" +
    overlap + ") LIMIT 1",
    [request.target.entity_id, request.target.bot_id, task.taskId, runtimeTarget.fingerprint,
      task.controlPlaneEnvironment!, ...bindings, tool]);
  if (row) throw new SessionRecoveryError(409, "related_repair",
    "同一现场已有处理任务。核实已有进展，不重复发送消息或执行变更。");
}
