import type { RecoveryStoredTask, RecoveryAssessment, RecoveryJudgment } from "../session-recovery/task-contracts.js";
import { targetsSessionHistory } from "../session-recovery/session-identity.js";
import { SessionRecoveryError } from "../session-recovery/errors.js";

export type RepairGoals = Partial<Record<"session" | "runtime", {
  effect: "recovered" | "not_recovered" | "unknown"; evidence_ids: string[];
}>>;

function invalid(message: string): never {
  throw new SessionRecoveryError(422, "invalid_repair_goals", message);
}

function provesGoal(task: RecoveryStoredTask, goal: string, ids: string[]) {
  // Resolve each reference against its successful ledger entry. A session can be read through runtime_inspect too.
  return task.timeline.some(event => {
    const payload = event.payload;
    if (event.kind !== "operation" || payload.status !== "succeeded" || typeof payload.evidence_id !== "string"
      || !ids.includes(payload.evidence_id)) return false;
    if (goal === "session") return payload.tool_name === "session_read" || payload.tool_name === "trajectory_read";
    if (payload.tool_name === "logs_search") return true;
    const request = payload.request as Record<string, unknown> | undefined;
    return payload.tool_name === "runtime_inspect" && typeof request?.operation === "string"
      && request.operation !== "bcs_session" && request.operation !== "trajectory_read" && !targetsSessionHistory(request);
  });
}

/** Only new Repair executions negotiate per-goal evidence. Preserve all previously declared objectives. */
export function validateRepairGoals(task: RecoveryStoredTask, report: RecoveryAssessment | RecoveryJudgment) {
  if (!task.request.ticket?.inputDigest) return;
  const goals = report.goals;
  if (!goals || typeof goals !== "object" || Array.isArray(goals) || !Object.keys(goals).length
    || Object.keys(goals).some(key => key !== "runtime" && key !== "session")) invalid("请逐项说明 session 或 runtime 目标和证据");
  const previous = task.timeline.findLast(event => event.kind === "assessment" && event.payload.goals)?.payload.goals as RepairGoals | undefined;
  if (((previous?.session || task.judgment?.goals?.session) && !goals.session) || ((previous?.runtime || task.judgment?.goals?.runtime) && !goals.runtime)) invalid("不能省略已确认的修复目标");
  if (goals.session && !task.request.session_key) invalid("未定位原会话，请报告证据缺口");
  if ("decision" in report && report.decision === "message" && !goals.session) invalid("会话干预需确认原会话目标");
  for (const [name, result] of Object.entries(goals)) {
    if (!result || !["recovered", "not_recovered", "unknown"].includes(result.effect)
      || Object.keys(result).some(key => key !== "effect" && key !== "evidence_ids")
      || !Array.isArray(result.evidence_ids) || result.evidence_ids.some(id => !report.evidence_ids.includes(id))
      || (result.effect !== "unknown" && !result.evidence_ids.length)) invalid("各目标须引用本次回报内的真实证据");
    if (result.effect !== "recovered") continue;
    if (!provesGoal(task, name, result.evidence_ids)) invalid(name === "session"
      ? "确认会话恢复须引用成功的原会话或轨迹读取"
      : "确认运行故障恢复须引用独立的 runtime_inspect 或 logs_search 成功回执，会话记录只能作为辅助证据");
  }
  const effects = Object.values(goals).map(goal => goal.effect);
  const overall = effects.includes("unknown") ? "unknown" : effects.includes("not_recovered") ? "not_recovered" : "recovered";
  if ("effect" in report ? report.effect !== overall : report.decision === "no_recovery_needed" && overall !== "recovered")
    invalid("整体效果必须与每项验收结果一致，仍有待核实时继续观察");
}
