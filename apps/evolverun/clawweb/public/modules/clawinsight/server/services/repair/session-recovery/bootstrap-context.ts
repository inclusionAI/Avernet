import { BotEngineOperations, type BotSessionTrajectoryReader } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { AgentExecutionService } from "../common/agent-execution.js";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { supportsBcsLookup } from "./bcs-session.js";
import { recoveryActionOperations } from "./action-scope.js";
import { bootstrapEvidence, reviewCoverage } from "./bootstrap-evidence.js";
import { boundedSessionReadCoverage } from "./session-read-coverage.js";
import { savedRecoveryHandbook } from "./handbook.js";
import { recoveryMessagePending } from "./result.js";
import { ASSESSMENT_REVIEW_PROTOCOL, ASSESSMENT_REVIEW_CORRECTIONS, currentAssessmentReviews } from "./assessment-review.js";
import { RECOVERY_NO_RECOVERY_REASONS, RECOVERY_SELF_RECOVERY_TIMINGS, type RecoveryStoredTask } from "./task-contracts.js";
import type { RecoveryRequest } from "./contracts.js";
import type { RecoveryTimelineEvent } from "./task-contracts.js";

/** Only assessment receives the unverified lead. Keep timeline copies and later phases locator-only. */
export function bootstrapRequest(request: RecoveryRequest, includeDiagnosis = false) {
  const { diagnosis, ...location } = request;
  if (!includeDiagnosis || request.ticket || !diagnosis) return location;
  // Upstream also supplies partially masked addresses. Remove the whole address before general redaction.
  const hint = diagnosis.replace(/(?<![A-Z0-9._%+*-])[A-Z0-9._%+*-]+@[A-Z0-9.*-]+\.[A-Z]{2,}\b/gi, "[REDACTED_EMAIL]");
  return { ...location, diagnosis: redactPersistableText(hint) };
}

export function bootstrapCreatedEvent(event: RecoveryTimelineEvent, request: RecoveryRequest): RecoveryTimelineEvent {
  if (event.kind !== "created") return event;
  return { ...event, summary: request.ticket ? "收到运行时修复派单" : "收到会话自愈请求", payload: {
    request: bootstrapRequest(request),
    ...(event.payload.initial_intervention !== undefined ? { initial_intervention: event.payload.initial_intervention } : {}),
  } };
}

/** One bounded, credential-free projection for the worker and its tools. */
export function recoveryBootstrap(task: RecoveryStoredTask, executions: AgentExecutionService, deliveryKey: string,
  deps: { bcsSessionLookup?: unknown; logs?: unknown; trajectory?: BotSessionTrajectoryReader; nasRoots?: readonly string[] },
  assessmentHint = false) {
  const { execution: rawExecution, aisExecution: _ais, interventionStatus: _intervention, interventionAuditComplete: _auditCoverage, effectWait: _effectWait, effectResumeSlot: _effectSlot, sessionReadCoverage, noRecoveryReadFacts: _reasonFacts, trajectoryIndexReads, ...business } = task;
  const recheck = rawExecution?.effectRecheck;
  const hasSession = !task.request.ticket || !!task.request.session_key;
  const { ticketDigest: _digest, effectRecheck: _recheck, ...execution } = task.status === "canceled" && !recheck ? executions.end(rawExecution!) : rawExecution!;
  // Control authentication also accepts ended workers so they can see the exit signal.
  const includeDiagnosis = assessmentHint && task.status === "running" && task.phase === "assess" && !recheck
    && (execution.state === "dispatching" || execution.state === "running");
  const latestMessage = [...business.timeline].reverse().find(event => event.kind === "operation"
    && typeof (event.payload.result as Record<string, unknown> | undefined)?.initial_message === "boolean");
  const timeline = business.timeline.filter(event => event.payload.channel !== "group_webhook").slice(-60);
  // Keep the latest send fact available even after many observation reads, within the existing bound.
  if (latestMessage && !timeline.includes(latestMessage)) timeline.splice(0, 1, latestMessage);
  const engine = task.runtimeTarget?.target.activeEngine ?? { OC: "openclaw", CC: "claude_code", TE: "teclaw" }[task.request.target.engine] as "openclaw" | "claude_code" | "teclaw";
  return { ...(recheck ? { effectRecheck: true } : {}), taskId: task.taskId, stepId: task.current!.stepId, executionId: execution.executionId, deliveryKey, task: { ...business, request: bootstrapRequest(business.request, includeDiagnosis), execution,
      ...(recheck ? { status: "running", phase: recheck.phase, observationDeadlineAt: null, requiresFreshObservation: false,
        ownerRequest: undefined, cronWait: undefined } : {}),
      ...(task.phase === "assess" ? { reviewCoverage: reviewCoverage(task) } : {}),
      sessionReadCoverage: boundedSessionReadCoverage(sessionReadCoverage ?? []),
      timeline: timeline.map(event => bootstrapCreatedEvent(event, business.request)).map(event => ({ ...event, payload: event.kind === "operation" ? { tool_call_id: event.payload.tool_call_id, status: event.payload.status, evidence_id: event.payload.evidence_id,
        ...(event === latestMessage ? { result: Object.fromEntries(["status", "delivery_key", "initial_message", "dry_run", "dispatched"].map(key => [key, (event.payload.result as Record<string, unknown>)[key]])) } : {}) } : event.payload })),
      evidence: bootstrapEvidence(business.evidence, trajectoryIndexReads, business.timeline),
    }, handbook: savedRecoveryHandbook(task),
    ...(!task.request.ticket && !recheck && !task.simulation && task.level !== "debug" && task.interventionStatus === "none" && !recoveryMessagePending(task)
      ? { assessmentReviewProgress: true, noRecoveryReasons: RECOVERY_NO_RECOVERY_REASONS, selfRecoveryTimings: RECOVERY_SELF_RECOVERY_TIMINGS } : {}),
    assessmentReviewProtocol: ASSESSMENT_REVIEW_PROTOCOL, assessmentReviewCorrections: ASSESSMENT_REVIEW_CORRECTIONS,
    assessmentReviews: currentAssessmentReviews(task),
    timings: { heartbeatSeconds: 20, decisionPollSeconds: 20 }, blockedReasons: task.request.ticket ? ["insufficient_evidence", "code_defect"] : ["insufficient_evidence"], ownerCooperationProtocol: "session-recovery-owner/v1", ownerHandoffProtocol: "session-recovery-handoff/v1", ownerHandoffReasons: ["owner_material_needed"], planProtocol: {
      allowedOperations: recoveryActionOperations,
      operationScope: "所有 Agent 执行动作需在方案内提供参考 Engine 请求或结构化 operationScope: { operation, target? }。operation 必须取自 allowedOperations，不自行构造动作名；定时任务启用和禁用使用 cron.update，target 填定时任务ID，文件操作的 target 填绝对路径。合法动作名不代表目标支持该操作，实际接口与工具以 tools.engine 和 supportedActionTypes 为准。参数内容可调整，主要动作和对象不可更换。MCP 和用户 Skill 的全部变更交给 Owner，写入 owner_cooperation；无需 Agent 操作时 actions 用空数组。Owner 完成配合后再继续验证和重试。Cron 必须使用声明的接口工具。Shell 仅承载其余获批环境动作，不得绕过接口或变更 MCP／Skill；服务不解析完整 Shell 业务语义。",
      unknownWrite: "未知写入先读取现场，用 reconcile_write 提交 applied / not_applied 和后续读取证据。原调用记录保持不可变；核实后可继续方案，不会自动重放。",
    }, tools: { logs_search: !!deps.logs, knowledge_read: true,
      ...(hasSession && deps.bcsSessionLookup && supportsBcsLookup(task) ? { bcs_session: true } : {}),
      runtime_inspect: true, session_read: hasSession && task.request.target.engine !== "TE", supportedActionTypes: recheck ? [] : task.request.target.engine === "TE" ? ["engine_operation"] : ["container_command", "engine_operation"], engine: BotEngineOperations.capabilities(engine), trajectory_read: hasSession && !!deps.trajectory && (!task.simulation || deps.trajectory.supportsHistoricalBoundary === true), nasSessionRead: hasSession && task.request.target.engine !== "TE", nasRoots: deps.nasRoots ?? [], ocb_operation: false, apply_action: !recheck && !task.simulation && task.plan?.approvedAt != null, retry_message: hasSession && !recheck && !task.simulation, reconcile_write: !recheck && !task.simulation } };
}
