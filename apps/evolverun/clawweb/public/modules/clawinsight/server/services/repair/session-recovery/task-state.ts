import { validatePlan,validateRecoveryEvidenceReferences } from "../common/report-validation.js";
export {validateRecoveryEvidenceReferences};
import { recoveryMessagePending } from "./result.js";
import { allowOutputChange, outputPlan } from "./teclaw-output-limit.js";
import { createHash } from "node:crypto";
import { containsSecret, redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { SessionRecoveryError } from "./errors.js";
import type { RecoveryJudgment, RecoveryPlan, RecoveryStoredTask, RecoveryTaskResult, RecoveryTaskState } from "./task-contracts.js";
import { RECOVERY_OWNER_WAIT_MS } from "./owner-wait.js";

function conflict(message: string): never {
  throw new SessionRecoveryError(409, "recovery_state_conflict", message);
}
function invalid(message: string): never { throw new SessionRecoveryError(422, "invalid_recovery_result", message); }
function active(state: RecoveryTaskState): void {
  if (state.status !== "running") conflict("任务当前不在执行中");
}
function next(state: RecoveryTaskState, changes: Partial<RecoveryTaskState>): RecoveryTaskState {
  return { ...state, ...changes, version: state.version + 1 };
}


/** Observation timeout preserves the business phase; it never authorizes an environment repair. */
export function observeRecovery(state: RecoveryTaskState & Partial<Pick<RecoveryStoredTask, "timeline">>, judgment: RecoveryJudgment, now: number): RecoveryTaskState {
  active(state);
  if (!["observe", "verify"].includes(state.phase)) conflict("当前阶段不能提交效果判断");
  if (state.ownerRequest?.status === "confirmed" && state.requiresFreshObservation) conflict("Owner 反馈后尚未读取最新现场，不能提交恢复结论");
  validateRecoveryEvidenceReferences(state, judgment.evidence_ids);
  if (judgment.effect !== "unknown" && !judgment.evidence_ids.length) invalid("确定效果结论必须有证据");
  if (state.level === "debug") conflict("Debug 应回报未实际干预，不能回报真实效果");
  if (judgment.effect === "not_intervened") conflict("实际干预任务不能以 Debug 结论收口");
  if (judgment.effect === "recovered") {
    const awaitingDelivery = judgment.delivery !== "confirmed" && recoveryMessagePending(state)
      && state.observationDeadlineAt !== null && now < state.observationDeadlineAt;
    return next(state, { judgment, ...(awaitingDelivery ? {} : { status: "completed" as const }) });
  }
  if (judgment.effect === "not_recovered") {
    return next(state, state.phase === "verify"
      ? { status: "failed", judgment } : { phase: "plan", judgment, observationDeadlineAt: null });
  }
  return next(state, { judgment, ...(state.observationDeadlineAt !== null && now >= state.observationDeadlineAt
    ? { status: "waiting_effect" as const } : {}) });
}

/** One complete environment plan. Owner requests belong to that plan. */
export function submitRecoveryPlan(state: RecoveryTaskState, plan: RecoveryPlan, now: number): RecoveryTaskState {
  active(state);
  if (state.phase !== "plan" || state.plan) conflict("本任务不能自动提交第二套修复方案");
  validatePlan(plan);
  const changeLimit = outputPlan(plan);
  if (changeLimit && (!allowOutputChange(state) || plan.actions.length !== 1)) {
    conflict("本次任务不支持该输出上限方案，或方案包含额外动作");
  }
  const digest = createHash("sha256").update(JSON.stringify(plan)).digest("hex");
  const requiresOwner = state.level !== "debug" && (changeLimit || state.level === "approval" || plan.owner_cooperation.length > 0);
  return next(state, {
    plan: { ...plan, digest, approvedAt: requiresOwner || state.level === "debug" ? null : now },
    status: requiresOwner ? "waiting_owner" : state.level === "debug" ? "completed" : "running",
    phase: state.simulation ? "plan" : "apply", ownerDeadlineAt: requiresOwner ? now + RECOVERY_OWNER_WAIT_MS : null,
    ...(state.level === "debug" ? { judgment: { delivery: "unconfirmed", response: "unknown", effect: "not_intervened", summary: "未实际干预", evidence_ids: [] } as RecoveryJudgment } : {}),
  });
}

export function decideRecoveryPlan(state: RecoveryTaskState, digest: string, approved: boolean, now: number, feedback = ""): RecoveryTaskState {
  if (state.simulation) conflict("仿真方案不可批准执行");
  if (state.status !== "waiting_owner" || !state.plan || state.plan.digest !== digest) conflict("决策不对应当前待确认方案");
  return next(state, approved
    ? { status: "running", ownerDeadlineAt: null, plan: { ...state.plan, approvedAt: now } }
    : { status: "failed", ownerDeadlineAt: null,
        judgment: { delivery: state.judgment?.delivery ?? "unconfirmed", response: state.judgment?.response ?? "unknown",
          effect: state.judgment?.effect ?? "unknown", summary: "方案未获 Owner 批准，本次自愈结束", evidence_ids: state.judgment?.evidence_ids ?? [] } });
}

export function resumeRecoveryObservation(state: RecoveryTaskState): RecoveryTaskState {
  if (state.simulation) conflict("仿真不可等待或恢复在线效果观察");
  if (state.status !== "waiting_effect") conflict("只有等待效果的任务可以由上游继续");
  // Do not reset the deadline here: first consume new evidence and preserve the paused phase.
  return next(state, { status: "running", requiresFreshObservation: true, final_summary: undefined });
}

export function terminateRecoveryTask(state: RecoveryTaskState): RecoveryTaskState {
  if (!["running", "waiting_owner", "waiting_effect"].includes(state.status)) conflict("当前状态不允许停止任务");
  return next(state, { status: "canceled", observationDeadlineAt: null, ownerDeadlineAt: null, requiresFreshObservation: false,
    ...(state.executionRetry ? { executionRetry: { ...state.executionRetry, retryAt: 0 } } : {}) });
}

/** An evidence gap ends the investigation without asserting recovery or an execution failure. */
export function closeRecoveryForInsufficientEvidence(state: RecoveryTaskState, summary: string): RecoveryTaskState {
  active(state);
  if (state.simulation || state.level === "debug" || !["assess", "plan"].includes(state.phase)) conflict("当前阶段不能按证据不足结束调查");
  return next(state, { status: "completed", completionReason: "insufficient_evidence",
    observationDeadlineAt: null, ownerDeadlineAt: null, requiresFreshObservation: false,
    ...(state.executionRetry ? { executionRetry: { ...state.executionRetry, retryAt: 0 } } : {}),
    judgment: { delivery: state.judgment?.delivery ?? "unconfirmed", response: state.judgment?.response ?? "unknown",
      effect: state.judgment?.effect ?? "unknown", summary,
      evidence_ids: state.evidence.map(item => item.evidence_id) } });
}

export function recoveryTaskResult(state: RecoveryTaskState & Pick<RecoveryStoredTask, "interventionStatus">, terminationReason?: string): RecoveryTaskResult {
  if (state.status !== "waiting_effect" && state.status !== "completed" && state.status !== "failed" && state.status !== "canceled") {
    conflict("只有效果等待超时或任务结束才回传上游");
  }
  return { event_id: state.request.event_id, task_id: state.taskId, result_version: state.version,
    status: state.status, phase: state.phase,
    waiting_reason: state.status === "waiting_effect" ? "effect" : null,
    ...(state.completionReason ? { completion_reason: state.completionReason } : {}),
    effect: state.judgment?.effect ?? "unknown", intervention_status: state.level === "debug" ? "none" : state.interventionStatus ?? "unknown",
    result_text: state.status === "canceled" ? terminationReason ?? "用户停止本次自愈任务" : state.judgment?.summary ?? "",
    evidence_ids: state.judgment?.evidence_ids ?? [], evidence: state.evidence.filter(item => state.judgment?.evidence_ids.includes(item.evidence_id)),
    ...(state.delivery ? { delivery: state.delivery.delivery } : {}) };
}

export function recoveryBlockCode(task: RecoveryStoredTask, body: Record<string, unknown>) {
  const reject = (message: string): never => { throw new SessionRecoveryError(422, "recovery_execution_conflict", message); };
  if (body.reason === undefined) return undefined;
  if (body.reason !== "insufficient_evidence") reject("未知的结束原因。普通受阻请省略 reason；证据不足可使用 insufficient_evidence，保留当前阶段及证据缺口。user_continued 用于已核实的用户续聊，target_unavailable 需要 Provider 明确回执。按当前阶段回报，不改造业务判断以结束任务。");
  if (task.simulation || task.level === "debug" || !["assess", "plan"].includes(task.phase))
    reject("证据不足收口仅适用于真实任务的 assess 或 plan；observe/verify 仍按实际效果观察");
  if (!Array.isArray(body.evidence_ids)) reject("证据不足需保留已有读取回执引用，可为空数组，并在 summary 说明缺口");
  validateRecoveryEvidenceReferences(task, body.evidence_ids as string[]);
  return "INSUFFICIENT_EVIDENCE";
}
