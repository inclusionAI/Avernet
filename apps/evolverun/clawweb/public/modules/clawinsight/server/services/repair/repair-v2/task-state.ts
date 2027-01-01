import { createHash, randomUUID } from "node:crypto";
import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import { RuntimeTaskError } from "../common/runtime-error.js";
import type { RecoveryPlan, RecoveryTimelineEvent } from "../common/execution-contracts.js";
import { validateOwnerHandoffEvidence } from "../common/handoff-evidence.js";
import { hasAssessmentDelivery } from "../common/delivery-receipts.js";
import {
  parseOwnerHandoffContent,
  validateRecoveryEvidenceReferences,
  validatePlan,
  validatePlanTransport,
} from "../common/report-validation.js";
import { freshRuntimeReport, validateRepairGoals, type RepairGoals } from "./outcomes.js";
import type { RepairTask, RepairJudgment } from "./contracts.js";

export const ownerWaitMs = 24 * 60 * 60 * 1000;
export function invalid(message: string): never {
  throw new RuntimeTaskError(422, "invalid_repair_report", message);
}
export function conflict(message: string): never {
  throw new RuntimeTaskError(409, "repair_state_conflict", message);
}
export function text(value: unknown, max = 8000): string {
  if (typeof value !== "string" || !value.trim() || value.length > max || containsSecret(value))
    invalid("请提供有效且不含凭据的说明");
  return value.trim();
}
export function evidence(task: RepairTask, ids: unknown): string[] {
  if (!Array.isArray(ids) || ids.some((id) => typeof id !== "string")) invalid("需要证据引用");
  validateRecoveryEvidenceReferences(task, ids);
  return ids;
}
export function transition(
  task: RepairTask,
  changes: Partial<RepairTask>,
  kind: RecoveryTimelineEvent["kind"],
  summary: string,
  payload: Record<string, unknown>,
  actor: RecoveryTimelineEvent["actor"] = "agent",
): RepairTask {
  // Use the audit cursor, not wall-clock ordering across workers.
  if (
    kind === "resumed" ||
    (kind === "owner_decision" && payload.owner_request_id) ||
    (kind === "operation" && payload.success && payload.applicable)
  )
    payload = { ...payload, evidence_cursor: task.evidence.at(-1)?.evidence_id ?? null };
  return {
    ...task,
    ...changes,
    version: task.version + 1,
    resultVersion: task.resultVersion + 1,
    timeline: [...task.timeline, { event_id: randomUUID(), at_ms: Date.now(), actor, kind, summary, payload }],
  };
}

export function repairReport(task: RepairTask, body: Record<string, unknown>, observationMs: number) {
  if (task.status !== "running" || body.phase !== task.phase) conflict("请读取当前修复进度后回报");
  const now = Date.now();
  if (task.requiresFreshObservation && body.kind !== "blocked") {
    const report = body.kind === "assessment" ? body : body.kind === "observation" ? body.judgment : undefined;
    if (!freshRuntimeReport(task, report as Record<string, unknown> | undefined)) conflict("先核验最新现场");
    task = { ...task, requiresFreshObservation: false, observationDeadlineAt: now + observationMs };
  }
  if (body.kind === "assessment") {
    if (task.phase !== "assess") conflict("当前不能提交初评");
    const summary = text(body.summary),
      ids = evidence(task, body.evidence_ids);
    const decision = String(body.decision),
      goals = body.goals as RepairGoals;
    validateRepairGoals(task, { decision, goals, evidence_ids: ids });
    const record = { decision, goals, evidence_ids: ids };
    if (decision === "no_recovery_needed") {
      if (hasAssessmentDelivery(task)) conflict("已投递消息，需验收实际效果");
      return transition(
        task,
        {
          status: "completed",
          completionReason: "no_recovery_needed",
          final_summary: summary,
          judgment: { effect: "recovered", summary, evidence_ids: ids, goals },
        },
        "assessment",
        summary,
        record,
      );
    }
    if (!["message", "observe", "environment"].includes(decision)) invalid("未知修复方向");
    if (decision === "message" && !hasAssessmentDelivery(task)) invalid("未取得本次投递回执");
    if (decision === "environment" && (!goals.runtime || task.plan)) invalid("环境方案必须对应尚未处理的运行环境目标");
    if (decision !== "message" && hasAssessmentDelivery(task)) conflict("消息已投递，先核验效果");
    return transition(
      task,
      {
        phase: decision === "environment" ? "plan" : task.plan ? "verify" : "observe",
        cronWait: undefined,
        observationDeadlineAt: decision === "environment" ? null : now + observationMs,
      },
      "assessment",
      summary,
      record,
    );
  }
  if (body.kind === "observation") {
    const raw = body.judgment as RepairJudgment;
    if (!raw) invalid("缺少验收结果");
    const { delivery, response, effect, summary: reported, evidence_ids, goals } = raw;
    const judgment: RepairJudgment = {
      ...(delivery !== undefined && { delivery, response }),
      effect,
      summary: reported,
      evidence_ids,
      goals,
    };
    if (!judgment || !["recovered", "unknown", "not_recovered"].includes(judgment.effect)) invalid("验收结果无效");
    if (!["observe", "verify"].includes(task.phase) && !(task.phase === "plan" && judgment.effect === "recovered"))
      conflict("当前不能验收");
    const summary = text(judgment.summary);
    evidence(task, judgment.evidence_ids);
    validateRepairGoals(task, judgment);
    const changes: Partial<RepairTask> = { judgment };
    if (judgment.effect === "recovered") changes.status = "completed";
    else if (judgment.effect === "not_recovered") {
      if (task.phase === "observe" && judgment.goals.runtime?.effect === "not_recovered" && !task.plan) {
        changes.phase = "plan";
        changes.observationDeadlineAt = null;
      } else changes.status = "failed";
    } else if (task.observationDeadlineAt && now >= task.observationDeadlineAt) {
      if (task.effectWait?.resumes) changes.status = "failed";
      else {
        changes.status = "waiting_effect";
        changes.effectWait = { firstAt: now, sinceAt: now, resumes: 0 };
      }
    }
    if (changes.status === "failed") changes.completionReason = "unresolved";
    if (changes.status === "failed" || changes.status === "completed") changes.final_summary = summary;
    return transition(task, changes, "observation", summary, { judgment });
  }
  if (body.kind === "plan") {
    if (task.phase !== "plan" || task.plan) conflict("当前不能提交方案");
    const plan = body.plan as RecoveryPlan;
    validatePlan(plan, task.runtimeTarget.target.deviceUuid);
    validatePlanTransport(task, plan);
    if (plan.actions.some((action) => !action.rollback?.trim())) invalid("环境修复动作需要说明回退方式");
    const digest = createHash("sha256")
      .update(JSON.stringify([task.taskId, task.version, task.runtimeTarget.fingerprint, plan]))
      .digest("hex");
    return transition(
      task,
      { plan: { ...plan, digest, approvedAt: null }, status: "waiting_owner", ownerDeadlineAt: now + ownerWaitMs },
      "plan",
      plan.summary,
      { plan, digest },
    );
  }
  const summary = text(body.summary);
  if (body.kind === "apply") {
    if (task.phase !== "apply" || !task.plan?.approvedAt) conflict("当前没有获批方案");
    if (typeof body.applicable !== "boolean" || typeof body.success !== "boolean") invalid("执行结果无效");
    const success = body.applicable && body.success;
    return transition(
      task,
      success ? { phase: "verify", observationDeadlineAt: now + observationMs } : { status: "failed", final_summary: summary },
      "operation",
      summary,
      { applicable: body.applicable, success: body.success },
    );
  }
  if (body.kind === "owner_handoff") {
    const ids = evidence(task, body.evidence_ids);
    validateOwnerHandoffEvidence(task, ids);
    if (body.effect === "recovered") invalid("已解决的任务请提交验收结果");
    const handoff = body.handoff === undefined ? undefined : parseOwnerHandoffContent(body.handoff);
    if (body.owner_request !== undefined) {
      const input = body.owner_request as Record<string, unknown>;
      if (
        !input ||
        input.reason !== "permission" ||
        Object.keys(input).some((k) => !["reason", "instructions"].includes(k)) ||
        handoff?.reason ||
        task.phase === "apply"
      )
        invalid("仅权限待办支持反馈续接");
      const instructions = text(handoff?.instructions ?? input.instructions, 4000);
      const requestId = randomUUID();
      return transition(
        task,
        {
          status: "waiting_owner",
          ownerDeadlineAt: now + ownerWaitMs,
          observationDeadlineAt: null,
          ownerRequest: {
            requestId,
            reason: "permission",
            status: "pending",
            revision: (task.ownerRequest?.revision ?? 0) + 1,
            summary: handoff?.summary ?? summary,
            instructions,
            evidence_ids: ids,
            resumePhase: task.phase,
            createdAtMs: now,
          },
        },
        "waiting",
        summary,
        { owner_request_id: requestId, evidence_ids: ids },
      );
    }
    return transition(
      task,
      { status: "completed", completionReason: "owner_handoff", final_summary: summary },
      "termination",
      summary,
      { handoff, evidence_ids: ids },
    );
  }
  if (body.kind === "blocked") {
    const ids = evidence(task, body.evidence_ids ?? []);
    const reason = body.reason;
    if (reason === "user_continued") {
      if (
        !task.request.session_key ||
        !ids.some((id) =>
          task.evidence.some((e) => id === e.evidence_id && ["session_read", "trajectory_read"].includes(e.source)),
        )
      )
        invalid("需要原会话续聊证据");
      return transition(
        task,
        { status: "completed", completionReason: reason, final_summary: summary },
        "termination",
        summary,
        { evidence_ids: ids },
      );
    }
    if (reason === "code_defect" && !ids.length) invalid("代码缺陷需要调查证据");
    if (reason !== undefined && !["code_defect", "insufficient_evidence", "target_unavailable"].includes(String(reason)))
      invalid("未知结束原因");
    return transition(
      task,
      { status: "failed", final_summary: summary, completionReason: reason === "insufficient_evidence" ? reason : undefined },
      "termination",
      summary,
      { failure_code: reason === "code_defect" ? "CODE_DEFECT" : reason, evidence_ids: ids },
    );
  }
  invalid("未知修复阶段回报");
}
