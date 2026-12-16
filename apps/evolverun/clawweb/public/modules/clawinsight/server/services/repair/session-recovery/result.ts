import { redactEvidenceValue, redactText } from "@avernet/clawweb-shared/server/services/redaction";
import type { DeliveryReceipt, RecoveryRequest, RecoveryResult } from "./contracts.js";
import type { AgentToolCall } from "../../../repositories/repair/agent-tool-call-record.js";
import type { RecoveryInterventionStatus, RecoveryStoredTask, RecoveryTimelineEvent } from "./task-contracts.js";

/** Reconciliation references have already been resolved against this task's audit ledger. */
export { recoveryToolResult, recoveryResult } from "../common/tool-result.js";
export function recoveryMessagePending(task: Pick<RecoveryStoredTask, "delivery"> & Partial<Pick<RecoveryStoredTask, "timeline">>): boolean {
  const message = [...(task.timeline ?? [])].reverse().find(event => event.kind === "operation"
    && typeof (event.payload.result as Record<string, unknown> | undefined)?.initial_message === "boolean");
  if (message) {
    const receipt = message.payload.result as Record<string, unknown>;
    return receipt.dry_run !== true && receipt.dispatched !== false
      && !(message.payload.status === "failed" && receipt.status === "failed");
  }
  return task.delivery?.delivery.status === "accepted" || task.delivery?.delivery.status === "unknown";
}

/** Complete task audit, including prior executions. Acceptance alone does not confirm message presence. */
export function recoveryInterventionStatus(
  calls: readonly AgentToolCall[], delivery?: RecoveryResult["delivery"], timeline: readonly RecoveryTimelineEvent[] = [],
): RecoveryInterventionStatus {
  // Only the durable accepted permission-handling receipt counts, not card dispatch or Plan approval.
  if (timeline.some(event => event.kind === "owner_decision" && event.actor === "owner"
    && typeof event.payload.owner_request_id === "string" && event.payload.owner_request_id.trim())) return "performed";
  const confirmedMessages = new Set(calls.filter(call => call.status === "succeeded" && !call.isWrite
    && ["session_read", "trajectory_read"].includes(call.toolName))
    .map(call => call.result as Record<string, unknown> | null)
    .filter(result => result?.delivery_confirmed === true && typeof result.delivery_key === "string")
    .map(result => result!.delivery_key));
  const reconciled = new Map(calls.filter(call => call.status === "succeeded" && call.toolName === "reconcile_write" && !call.isWrite)
    .map(call => call.result as Record<string, unknown> | null)
    .filter(result => typeof result?.sourceToolCallId === "string" && ["applied", "not_applied"].includes(String(result.outcome)))
    .map(result => [result!.sourceToolCallId, result!.outcome]));
  if (delivery && confirmedMessages.has(delivery.delivery_key)) return "performed";
  // A legacy delivery without its source audit is not evidence that nothing was sent.
  let uncertain = !!delivery && delivery.status !== "failed" && !calls.some(call => call.isWrite && call.toolName === "retry_message"
    && (call.result as Record<string, unknown> | null)?.delivery_key === delivery.delivery_key);
  for (const call of calls) {
    if (!call.isWrite) continue;
    const result = call.result as Record<string, unknown> | null;
    if (result?.dry_run === true || call.status === "pending" || result?.dispatched === false) continue;
    if (call.toolName === "apply_action" && call.status === "unknown" && reconciled.has(call.callId)) {
      if (reconciled.get(call.callId) === "applied") return "performed";
      continue;
    }
    if (call.toolName === "retry_message") {
      if (typeof result?.delivery_key === "string" && confirmedMessages.has(result.delivery_key)) return "performed";
      if (call.status === "failed" && result?.status === "failed") continue;
    } else if (call.toolName === "apply_action" && call.status === "succeeded" && result?.status === "success"
      && (result.exitCode === 0 || typeof result.httpStatus === "number" && result.httpStatus >= 200 && result.httpStatus < 300)) return "performed";
    // A failed command may have partly run; missing receipts and active calls remain uncertain.
    uncertain = true;
  }
  return uncertain ? "unknown" : "none";
}

/** Whitelist actual receipt metadata; never forward advice, diagnosis or arbitrary provider fields. */
