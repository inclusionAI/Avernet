import type { RecoveryStoredTask, RecoveryAssessment, RecoveryJudgment } from "../session-recovery/task-contracts.js";
import { SessionRecoveryError } from "../session-recovery/errors.js";

export type RepairGoals = Partial<Record<"session" | "runtime", {
  effect: "recovered" | "not_recovered" | "unknown"; evidence_ids: string[];
}>>;

function invalid(message: string): never {
  throw new SessionRecoveryError(422, "invalid_repair_goals", message);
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
    const sources = name === "session" ? ["session_read", "trajectory_read"] : ["runtime_inspect", "logs_search", "session_read", "trajectory_read"];
    if (!task.evidence.some(item => result.evidence_ids.includes(item.evidence_id) && sources.includes(item.source)
      && task.timeline.some(event => event.kind === "operation" && event.payload.status === "succeeded"
        && (event.payload.raw_tool_call_id ?? event.payload.tool_call_id) === item.tool_call_id))) invalid("确认恢复须引用成功的现场读取");
  }
  const effects = Object.values(goals).map(goal => goal.effect);
  const overall = effects.includes("unknown") ? "unknown" : effects.includes("not_recovered") ? "not_recovered" : "recovered";
  if ("effect" in report ? report.effect !== overall : report.decision === "no_recovery_needed" && overall !== "recovered")
    invalid("整体效果必须与每项验收结果一致，仍有待核实时继续观察");
}
