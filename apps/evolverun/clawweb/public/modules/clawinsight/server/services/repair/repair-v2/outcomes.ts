import type { RepairTask, RepairJudgment, RepairEffect } from "./contracts.js";
import { targetsSessionHistory } from "../common/session-identity.js";
import { RuntimeTaskError } from "../common/runtime-error.js";

export type RepairGoals = Partial<
  Record<
    "session" | "runtime",
    {
      effect: RepairEffect;
      evidence_ids: string[];
    }
  >
>;

function invalid(message: string): never {
  throw new RuntimeTaskError(422, "invalid_repair_goals", message);
}

function isDelivery({ kind, payload }: RepairTask["timeline"][number]) {
  if (kind !== "operation" || payload.tool_name !== "retry_message") return false;
  const result = payload.result as Record<string, unknown> | undefined;
  return (
    result?.dry_run !== true && (result?.status === "accepted" || result?.status === "unknown" || payload.status === "unknown")
  );
}
export function hasRepairDelivery(task: RepairTask) {
  return task.timeline.some(isDelivery);
}

// Ledger entries are ordered by tool call ID, independent of worker clocks or tied timestamps.
function verificationBoundary(task: RepairTask, goal: string, retainPrevious: boolean) {
  const order = new Map(task.evidence.map((entry, index) => [entry.evidence_id, index]));
  let after = -1;
  for (const event of task.timeline) {
    const { kind, payload } = event;
    let cursor: unknown;
    if (goal === "session" && isDelivery(event)) cursor = payload.evidence_id;
    else if (kind === "operation" && payload.applicable === true && payload.success === true) {
      if (goal === "session" && retainPrevious) continue;
      cursor = payload.evidence_cursor;
    } else if (!retainPrevious && (kind === "resumed" || (kind === "owner_decision" && payload.owner_request_id)))
      cursor = payload.evidence_cursor;
    else continue;
    if (cursor === null) continue;
    if (typeof cursor !== "string" || !order.has(cursor)) invalid("无法核对干预前的证据范围");
    after = Math.max(after, order.get(cursor)!);
  }
  return { order, after };
}

function provesGoal(task: RepairTask, goal: string, ids: string[]) {
  return task.timeline.some((event) => {
    const payload = event.payload;
    if (
      event.kind !== "operation" ||
      payload.status !== "succeeded" ||
      typeof payload.evidence_id !== "string" ||
      !ids.includes(payload.evidence_id)
    )
      return false;
    if (goal === "session") return payload.tool_name === "session_read" || payload.tool_name === "trajectory_read";
    if (payload.tool_name === "logs_search") return true;
    const request = payload.request as Record<string, unknown> | undefined;
    return (
      payload.tool_name === "runtime_inspect" &&
      typeof request?.operation === "string" &&
      request.operation !== "bcs_session" &&
      request.operation !== "trajectory_read" &&
      !targetsSessionHistory(request)
    );
  });
}

/** A session hint does not make a runtime-only repair a conversation repair. */
export function freshRuntimeReport(task: RepairTask, report: Record<string, unknown> | undefined) {
  const goals = report?.goals as RepairGoals | undefined;
  if (!goals?.runtime || goals.session || hasRepairDelivery(task) || !Array.isArray(report?.evidence_ids)) return false;
  const { order, after } = verificationBoundary(task, "runtime", false);
  return provesGoal(task, "runtime", report.evidence_ids.filter((id) => (order.get(id) ?? -1) > after));
}

/** Preserve all previously declared objectives. */
export function validateRepairGoals(
  task: RepairTask,
  report: { decision: string; goals: RepairGoals; evidence_ids: string[] } | RepairJudgment,
) {
  const goals = report.goals;
  if (
    !goals ||
    typeof goals !== "object" ||
    Array.isArray(goals) ||
    !Object.keys(goals).length ||
    Object.keys(goals).some((key) => key !== "runtime" && key !== "session")
  )
    invalid("请逐项说明 session 或 runtime 目标和证据");
  const previous = task.timeline.findLast((event) => event.kind === "assessment" && event.payload.goals)?.payload.goals as
    | RepairGoals
    | undefined;
  if (
    ((previous?.session || task.judgment?.goals?.session) && !goals.session) ||
    ((previous?.runtime || task.judgment?.goals?.runtime) && !goals.runtime)
  )
    invalid("不能省略已确认的修复目标");
  if (goals.session && !task.request.session_key) invalid("未定位原会话，请报告证据缺口");
  if ("decision" in report && report.decision === "message" && !goals.session) invalid("会话干预需确认原会话目标");
  for (const [name, result] of Object.entries(goals)) {
    if (
      !result ||
      !["recovered", "not_recovered", "unknown"].includes(result.effect) ||
      Object.keys(result).some((key) => key !== "effect" && key !== "evidence_ids") ||
      !Array.isArray(result.evidence_ids) ||
      result.evidence_ids.some((id) => !report.evidence_ids.includes(id)) ||
      (result.effect !== "unknown" && !result.evidence_ids.length)
    )
      invalid("各目标须引用本次回报内的真实证据");
    if (result.effect === "unknown") continue;
    if (result.effect === "not_recovered" && "decision" in report) continue;
    const prior = task.judgment?.goals?.[name as keyof RepairGoals] ?? previous?.[name as keyof RepairGoals];
    const retained =
      result.effect === "recovered" &&
      prior?.effect === "recovered" &&
      prior.evidence_ids.some((id) => result.evidence_ids.includes(id));
    const { order, after } = verificationBoundary(task, name, retained);
    if (result.effect === "not_recovered" && after < 0) continue;
    const eligible = result.evidence_ids.filter((id) => (order.get(id) ?? -1) > after);
    if (!provesGoal(task, name, eligible))
      invalid(
        name === "session"
          ? "会话验收须引用干预后成功的原会话或轨迹读取"
          : "运行环境验收须引用独立的 runtime_inspect 或 logs_search 成功回执，会话记录只能作为辅助证据",
      );
  }
  const effects = Object.values(goals).map((goal) => goal.effect);
  const overall = effects.includes("unknown") ? "unknown" : effects.includes("not_recovered") ? "not_recovered" : "recovered";
  if ("effect" in report ? report.effect !== overall : report.decision === "no_recovery_needed" && overall !== "recovered")
    invalid("整体效果必须与每项验收结果一致，仍有待核实时继续观察");
}
