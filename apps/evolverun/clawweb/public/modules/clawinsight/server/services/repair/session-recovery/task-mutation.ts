import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import { SessionRecoveryError } from "./errors.js";
import { recoveryTaskResult } from "./task-state.js";
import type { RecoveryReportSource, RecoveryStoredTask, RecoveryTaskChange } from "./task-contracts.js";

/** Business transitions and their result snapshots commit together under the task lock. */
export function changeRecoveryTask(value: RecoveryStoredTask, change: (task: RecoveryStoredTask) => RecoveryStoredTask,
  now: number, finalSummary?: unknown, source?: RecoveryReportSource): RecoveryTaskChange {
  if (source && (value.status !== "running" || value.phase !== source.phase
    || value.execution?.executionId !== source.executionId || value.execution.ticketDigest !== source.ticketDigest
    || value.execution.state === "ended" || value.execution.invalidatedAt !== null
    || value.execution.leaseExpiresAt <= Math.floor(now / 1000))) {
    throw new SessionRecoveryError(409, "recovery_execution_conflict", "执行或阶段已变化，不能提交旧回报");
  }
  const changed = change(value);
  if (changed.status === "waiting_effect" && value.status !== "waiting_effect") {
    changed.effectWait = { firstAt: value.effectWait?.firstAt ?? now, sinceAt: now, resumes: value.effectWait?.resumes ?? 0 };
  }
  if (changed.effectResumeSlot && changed.effectResumeSlot.lastExecutionNo === undefined && changed.status !== "running") {
    changed.effectResumeSlot = { ...changed.effectResumeSlot, lastExecutionNo: value.executionNo ?? 0 };
  }
  // Optional presentation metadata must never invalidate a valid business result.
  if (changed.status !== value.status && ["completed", "failed", "waiting_effect"].includes(changed.status)) {
    const text = typeof finalSummary === "string" ? finalSummary.trim() : "";
    changed.final_summary = text && text.length <= 2000 && !containsSecret(text) ? text : undefined;
  }
  const reportable = !changed.simulation && changed.status !== value.status
    && ["waiting_effect", "completed", "failed", "canceled"].includes(changed.status);
  return { ...changed, resultToReport: reportable ? recoveryTaskResult(changed, changed.status === "canceled"
    ? [...changed.timeline].reverse().find(event => event.kind === "termination")?.summary : undefined) : undefined };
}
