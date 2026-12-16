import { DistributedLockRepository } from "@avernet/clawweb-shared/server/repositories/distributed-lock-repository";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { SessionRecoveryError } from "../../services/repair/session-recovery/errors.js";
import type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";
import { exactRecoveryIdentity } from "./session-recovery-schedule-migration.js";

function busy(): never {
  throw new SessionRecoveryError(409, "runtime_write_busy", "同一实例已有环境操作正在执行或结果未核实，请核实回执后重试。");
}

/** The caller owns the entire transaction, including the pending ledger insert. */
export async function guardTicketWrite(db: IDatabase, task: RecoveryStoredTask, tool: string, requestJson?: string) {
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
  // The two admission checks share an exact runtime identity. Self-healing
  // pairs retain their existing rules even when the host registers tickets.
  const scope = " FROM ce_tasks WHERE user_id = ? AND bot_id = ? AND task_type = 'session_recovery'" +
    (ticket ? "" : " AND JSON_EXTRACT(config_json, '$.request.ticket') IS NOT NULL") +
    " AND " + extract("runtimeTarget.fingerprint") + " = ?" +
    " AND " + extract("controlPlaneEnvironment") + " = ?";
  const params = [request.target.entity_id, request.target.bot_id, runtimeTarget.fingerprint,
    task.controlPlaneEnvironment!, task.taskId];

  // A confirmed non-write also clears the same-incident guard. A confirmed
  // application releases the instance but must still suppress duplicate work.
  const receipt = (field: string) => {
    const value = "JSON_EXTRACT(rc.result_json, '$.result." + field + "')";
    return exactRecoveryIdentity(db, db.dbType === "sqlite" ? value : "JSON_UNQUOTE(" + value + ")");
  };
  const reconciled = (notAppliedOnly: boolean) =>
    "EXISTS (SELECT 1 FROM ce_repair_tool_calls rc WHERE rc.task_id = c.task_id" +
    " AND rc.tool_name = 'reconcile_write' AND rc.status = 'succeeded' AND rc.is_write = 0" +
    " AND " + receipt("outcome") + (notAppliedOnly ? " = 'not_applied'" : " IN ('applied','not_applied')") +
    " AND " + receipt("sourceToolCallId") + " = c.call_id)";
  if (same.length) {
    const action = tool === "apply_action" && requestJson ? JSON.parse(requestJson).approvedScope : undefined;
    const scopeField = (key: string) => {
      const json = "JSON_EXTRACT(c.request_json, '$.approvedScope." + key + "')";
      return exactRecoveryIdentity(db, db.dbType === "sqlite" ? json : "JSON_UNQUOTE(" + json + ")");
    };
    // Older receipts lack a declared scope. Keep them conservative until verified.
    const scoped = action?.operation && action.target;
    const sameAction = scoped ? " AND (" + scopeField("target") + " IS NULL OR (" +
      scopeField("operation") + " = ? AND " + scopeField("target") + " = ?))" : "";
    const [prior] = await db.query("SELECT task_id" + scope +
      " AND id < (SELECT id FROM ce_tasks WHERE task_id = ?) AND (" + same.join(" OR ") + ")" +
      " AND (status IN ('pending','running','waiting_owner','waiting_effect')" +
      " OR EXISTS (SELECT 1 FROM ce_repair_tool_calls c WHERE c.task_id = ce_tasks.task_id" +
      " AND c.is_write = 1 AND c.tool_name = ? AND c.status IN ('pending','executing','succeeded','unknown')" +
      " AND (c.status <> 'unknown' OR NOT " + reconciled(true) + ")" + sameAction + ")) LIMIT 1",
      [...params, ...bindings, tool, ...(scoped ? [action.operation, action.target] : [])]);
    if (prior) throw new SessionRecoveryError(409, "related_repair",
      "同一现场已有处理任务。核实已有进展，不重复发送消息或执行变更。");
  }
  if (tool !== "apply_action") return;

  // Use the transaction connection. The version CAS rejects stale snapshots
  // and holds the same row until commit. The ledger owns the slot after commit,
  // independently of workload lease expiry, approval order or task status.
  const locks = new DistributedLockRepository(db);
  const lease = await locks.claim({ environment: task.controlPlaneEnvironment!, scene: "recovery_environment_write",
    tenantId: request.target.entity_id, resourceKey: runtimeTarget.fingerprint, leaseMs: 30000 });
  if (!lease) busy();
  try {
    const [active] = await db.query("SELECT task_id" + scope +
      " AND task_id <> ? AND EXISTS (SELECT 1 FROM ce_repair_tool_calls c WHERE c.task_id = ce_tasks.task_id" +
      " AND c.is_write = 1 AND c.tool_name = 'apply_action' AND (c.status IN ('pending','executing')" +
      " OR (c.status = 'unknown' AND NOT " + reconciled(false) + "))) LIMIT 1", params);
    if (active) busy();
  } finally {
    // Releasing the logical lease advances the version. The row lock is
    // retained by the outer ledger transaction through insert or rollback.
    if (!await locks.release(lease)) busy();
  }
}
