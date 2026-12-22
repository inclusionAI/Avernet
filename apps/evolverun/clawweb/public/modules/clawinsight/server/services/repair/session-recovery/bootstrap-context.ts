import { outputOperation } from "../common/teclaw-output-limit.js";
import { allowOutputChange } from "./teclaw-output-limit.js";
import type { BotSessionTrajectoryReader } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { AgentExecutionService } from "../common/agent-execution.js";
import { bootstrapTimeline, bootstrapTools, planProtocol, redactLead } from "../common/bootstrap-context.js";
import { bootstrapEvidence } from "../common/bootstrap-evidence.js";
import { reviewCoverage } from "./bootstrap-evidence.js";
import { boundedSessionReadCoverage } from "../common/session-read-coverage.js";
import { savedRecoveryHandbook } from "./handbook.js";
import { recoveryMessagePending } from "./result.js";
import { ASSESSMENT_REVIEW_PROTOCOL, ASSESSMENT_REVIEW_CORRECTIONS, currentAssessmentReviews } from "./assessment-review.js";
import { RECOVERY_NO_RECOVERY_REASONS, RECOVERY_SELF_RECOVERY_TIMINGS, type RecoveryStoredTask } from "./task-contracts.js";
import type { RecoveryRequest } from "./contracts.js";
import type { RecoveryTimelineEvent } from "./task-contracts.js";

/** Only assessment receives the unverified lead. Keep timeline copies and later phases locator-only. */
export function bootstrapRequest(request: RecoveryRequest, includeDiagnosis = false) {
  const { diagnosis, ...location } = request;
  if (!includeDiagnosis || !diagnosis) return location;
  return { ...location, diagnosis: redactLead(diagnosis) };
}

export function bootstrapCreatedEvent(event: RecoveryTimelineEvent, request: RecoveryRequest): RecoveryTimelineEvent {
  if (event.kind !== "created") return event;
  return { ...event, summary: "收到会话自愈请求", payload: {
    request: bootstrapRequest(request),
    ...(event.payload.initial_intervention !== undefined ? { initial_intervention: event.payload.initial_intervention } : {}),
  } };
}

/** One bounded, credential-free projection for the worker and its tools. */
export function recoveryBootstrap(task: RecoveryStoredTask, executions: AgentExecutionService, deliveryKey: string,
  deps: { bcsSessionLookup?: unknown; logs?: unknown; trajectory?: BotSessionTrajectoryReader; nasRoots?: readonly string[] },
  assessmentHint = false, teOutputLimit = false) {
  const { execution: rawExecution, aisExecution: _ais, interventionStatus: _intervention, interventionAuditComplete: _auditCoverage, effectWait: _effectWait, effectResumeSlot: _effectSlot, sessionReadCoverage, noRecoveryReadFacts: _reasonFacts, trajectoryIndexReads, ...business } = task;
  const recheck = rawExecution?.effectRecheck;
  const { ticketDigest: _digest, effectRecheck: _recheck, ...execution } = task.status === "canceled" && !recheck ? executions.end(rawExecution!) : rawExecution!;
  // Control authentication also accepts ended workers so they can see the exit signal.
  // Older gray packages cannot resolve the model chapter. Opt in per worker without changing the frozen selection.
  const includeOutputLimit = teOutputLimit && allowOutputChange(task);
  const handbook = savedRecoveryHandbook(task);
  const includeDiagnosis = assessmentHint && task.status === "running" && task.phase === "assess" && !recheck
    && (execution.state === "dispatching" || execution.state === "running");
  return { ...(recheck ? { effectRecheck: true } : {}), taskId: task.taskId, stepId: task.current!.stepId, executionId: execution.executionId, deliveryKey, task: { ...business, request: bootstrapRequest(business.request, includeDiagnosis), execution,
      ...(recheck ? { status: "running", phase: recheck.phase, observationDeadlineAt: null, requiresFreshObservation: false,
        ownerRequest: undefined, cronWait: undefined } : {}),
      ...(task.phase === "assess" ? { reviewCoverage: reviewCoverage(task) } : {}),
      sessionReadCoverage: boundedSessionReadCoverage(sessionReadCoverage ?? []),
      timeline: bootstrapTimeline(business.timeline, event => bootstrapCreatedEvent(event, business.request)),
      evidence: bootstrapEvidence(business.evidence, trajectoryIndexReads, business.timeline),
    }, handbook: includeOutputLimit && handbook && ["TC.MODEL", "TC.ENGINE"].includes(handbook.category ?? "")
      ? { ...handbook, chapters: [...new Set([...handbook.chapters, "common/model/handbook.md"])] } : handbook,
    ...(!recheck && !task.simulation && task.level !== "debug" && task.interventionStatus === "none" && !recoveryMessagePending(task)
      ? { assessmentReviewProgress: true, noRecoveryReasons: RECOVERY_NO_RECOVERY_REASONS, selfRecoveryTimings: RECOVERY_SELF_RECOVERY_TIMINGS } : {}),
    assessmentReviewProtocol: ASSESSMENT_REVIEW_PROTOCOL, assessmentReviewCorrections: ASSESSMENT_REVIEW_CORRECTIONS,
    assessmentReviews: currentAssessmentReviews(task),
    timings: { heartbeatSeconds: 20, decisionPollSeconds: 20 }, blockedReasons: ["insufficient_evidence"], ownerCooperationProtocol: "session-recovery-owner/v1", ownerHandoffProtocol: "session-recovery-handoff/v1", ownerHandoffReasons: ["owner_material_needed"],
    planProtocol: includeOutputLimit ? { ...planProtocol, allowedOperations: [...planProtocol.allowedOperations, outputOperation],
      outputLimit: "model.output_limit 仅调高当前 Bot 输出上限，须 Owner 批准。以 engine_read 和 teOutputLimit=true 读取 /config/teclaw.json，operationScope 的 target 填 configRevision，from 填 outputLimit，to 填新值。单独提交该动作，apply_action 仅引用 actionId。" } : planProtocol,
    tools: bootstrapTools(task, deps, { hasSession: true, readOnly: !!recheck, canWrite: !recheck && !task.simulation,
      canReadTrajectory: !!deps.trajectory && (!task.simulation || deps.trajectory.supportsHistoricalBoundary === true) }) };
}
