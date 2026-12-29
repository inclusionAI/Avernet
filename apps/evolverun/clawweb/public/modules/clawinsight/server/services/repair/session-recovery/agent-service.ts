import { validatePlanTransport } from "../common/report-validation.js";
import { resolveTaskControlPlaneEnvironment } from "../common/task-control-plane.js";
import { recoveryTargetFingerprint } from "../common/runtime-target.js";
import { BotRuntimeError } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { bindAssessmentReview, isReviewProgress } from "./assessment-review.js";
export { recoveryTargetSnapshot } from "../common/runtime-target.js";
import { isRecoveryRelease } from "../../monitoring/bot-config-contracts.js";
import { recoveryModelCredentials } from "./bot-configuration.js";
import { definitiveEffect, effectRecheckPhase, effectRecheckReadTools, recheckError, recheckUnavailable } from "./effect-recheck.js";
import { effectResumeDispatchExpired } from "./effect-resume.js";
import { simulationReadTools, type RecoverySimulationAssessment } from "./simulation.js";
import { createHash, randomUUID } from "node:crypto";
import { SessionRecoveryError } from "./errors.js";
import { parseOwnerHandoffContent, validateCronWaitEvidence } from "./validation.js";
import { recoveryBootstrap } from "./bootstrap-context.js";
import { cronJobId, cronRunSessionId, originalRecoverySessionId, targetsSessionHistory } from "../common/session-identity.js";
import { hasAssessmentDelivery, ownerContinuationState } from "./owner-cooperation.js";
import { recoveryTaskResult, recoveryBlockCode } from "./task-state.js";
import type { RecoveryAgentExecutor } from "./task-service.js";
import type { SessionRecoveryTaskApi, SessionRecoveryAgentApi } from "./contracts.js";
import type { RecoveryAssessment, RecoveryEffectConfigCheck, RecoveryEffectRecheckAck, RecoveryStoredTask, RecoveryTaskResult, RecoveryTaskStore, RecoveryJudgment, RecoveryPlan } from "./task-contracts.js";
function fail(status: number, message: string): never { throw new SessionRecoveryError(status, "recovery_execution_conflict", message); }
import { RuntimeAgent, type RuntimeAgentDeps } from "../common/runtime-agent.js";
import type { RecoveryEffectResumeConfig } from "./task-contracts.js";
type RecoveryDeps = Omit<RuntimeAgentDeps<RecoveryStoredTask, RecoveryEffectConfigCheck, RecoveryEffectResumeConfig>, "business" | "tasks"> & {
  planObserver?: import("./plan-notification.js").PlanNotificationObserver;
  tasks: RecoveryTaskStore; business: () => SessionRecoveryTaskApi;
};
export class SessionRecoveryAgentService extends RuntimeAgent<RecoveryStoredTask, RecoveryEffectConfigCheck, RecoveryEffectResumeConfig> implements RecoveryAgentExecutor, SessionRecoveryAgentApi {
  constructor(private readonly recovery: RecoveryDeps) {
    super(recovery, {
      type:"session_recovery", scope:"session-recovery", marker:"会话自愈", label:"自愈",
      path:"session-recoveries",
      packageId: task => {
        if (task.recoveryRelease === undefined) return recovery.packageId ?? "clawevolve-session-recovery";
        if (!isRecoveryRelease(task.recoveryRelease)) fail(503, "任务自愈灰度包配置无效");
        return task.recoveryRelease;
      },
      hasCustomKey:task => !!task.modelApiKeyRef, allowInitialVersionChange:true, credentials: task => recoveryModelCredentials(task,recovery.resolveModelApiKey),
      logIssue: (_, endMs) => {
        const end = Math.floor(endMs / 1000);
        return {traceId:null,relatedTaskId:null,errorText:null,timeRange:{from:Math.max(1,end-86400),to:end}};
      },
      expireResume:effectResumeDispatchExpired, recheckPhase:effectRecheckPhase, recheckReads:effectRecheckReadTools,
      simulationReads:simulationReadTools, bindReview:bindAssessmentReview, reviewProgress:isReviewProgress,
    });
  }
  async startEffectRecheck(input: RecoveryStoredTask, requestId: string): Promise<RecoveryEffectRecheckAck> {
    const task = await this.required(input.taskId);
    const accepted = (executionId: string): RecoveryEffectRecheckAck => ({ task_id: task.taskId, execution_id: executionId, status: "accepted" });
    const prior = task.timeline.find(event => event.kind === "execution" && event.payload.effect_recheck_request_id === requestId);
    if (prior) {
      if (typeof prior.payload.execution_id === "string") return accepted(prior.payload.execution_id);
      return { task_id: task.taskId, status: "result_queued", result_version: Number(prior.payload.result_version) };
    }
    const environment = this.recovery.controlPlaneEnvironment;
    if (resolveTaskControlPlaneEnvironment(task) !== environment) recheckError("wrong_control_plane");
    const policy = await this.recovery.tasks.effectResumeConfig!(environment);
    const reason = recheckUnavailable(task, policy, this.now());
    if (reason && !(reason === "execution_pending" && task.effectResumeSlot?.lastExecutionNo !== undefined)) recheckError(reason);
    const steps = await this.listExecutions(task.taskId);
    if (task.effectResumeSlot?.lastExecutionNo !== undefined && this.recovery.tasks.settleEffectResumeSlot) {
      // Historical or disabled control planes can retain a settled slot from an older deployment.
      await this.recovery.tasks.settleEffectResumeSlot(task.taskId, task.effectResumeSlot, jobId => this.effectResumeJobEnded(jobId));
      const latest = await this.required(task.taskId);
      if (latest.effectResumeSlot) recheckError("execution_pending");
      return this.startEffectRecheck(latest, requestId);
    }
    for (const step of steps) {
      if (step.status === "succeeded" || step.status === "failed" || step.termination?.status === "remote_stopped") continue;
      if (step.status !== "canceled" || !step.jobId || !await this.effectResumeJobEnded(step.jobId)) recheckError("execution_pending");
    }
    const lastStep = steps.at(-1);
    if (task.execution?.jobId && lastStep?.termination?.status !== "remote_stopped"
      && !await this.effectResumeJobEnded(task.execution.jobId)) recheckError("execution_pending");
    if (!await this.settleInterruptedTools(task, true)) recheckError("execution_pending");
    const reported = await this.recovery.tasks.latestDiagnosisEffect!(task);
    if (!reported) recheckError("diagnosis_missing");
    if (definitiveEffect(reported.effect)) recheckError("effect_already_known");
    const check = { environment, config: policy, recheck: { register: true, diagnosisVersion: reported.version } };
    if (definitiveEffect(task.judgment?.effect)) {
      let resultVersion = 0;
      let result: RecoveryTaskResult | undefined;
      const saved = await this.recovery.tasks.update(task.taskId, task.version, value => {
        resultVersion = value.version + 1;
        const next = { ...value, version: resultVersion, timeline: [...value.timeline, this.event("execution", "补传已确认的效果结果", {
          effect_recheck_request_id: requestId, result_version: resultVersion })] };
        result = { ...recoveryTaskResult(next), result_text: next.judgment!.summary };
        return { ...next, resultToReport: result };
      }, { ...check, recheck: { ...check.recheck, register: false } });
      if (!saved) recheckError("recheck_conflict");
      this.recovery.business().reportResult(saved, result!);
      return { task_id: task.taskId, status: "result_queued", result_version: resultVersion };
    }
    if (task.interventionStatus === "none" || !task.runtimeTarget || !task.current || !task.authorizationScopeDigest) recheckError("intervention_or_target_unverified");
    const target = await this.currentTarget(task).catch(error => {
      if (error instanceof BotRuntimeError && error.status < 500) recheckError("original_target_unavailable");
      throw error;
    });
    if (target.ownerId !== task.request.target.entity_id || target.botId !== task.request.target.bot_id
      || target.environment !== task.request.target.env || target.activeEngine !== task.runtimeTarget.target.activeEngine) recheckError("original_target_changed");
    // OC/CC can use the frozen original transcript or NAS; TE reads the historical session index by identity.
    // A replaced instance must not be used for generic reads of the old Bot environment.
    if (recoveryTargetFingerprint(target, true) !== recoveryTargetFingerprint(task.runtimeTarget.target, true)
      && !task.request.session_id && !task.request.trace_id && !cronRunSessionId(task.request.session_key)) recheckError("original_target_changed");
    const executionId = await this.launch(task, { requestId, check });
    if (!executionId) recheckError("recheck_conflict");
    return accepted(executionId);
  }
  async bootstrap(task: RecoveryStoredTask, assessmentHint = false, planCandidates = false) {
    const context = recoveryBootstrap(task, this.executions, this.latestDeliveryKey(task), this.recovery, assessmentHint);
    if (!planCandidates) return context;
    const planNotificationCandidates = await this.recovery.planObserver?.candidates(task);
    // Keep optional observation data out of the plan protocol retained in compact closeout.
    return planNotificationCandidates ? { ...context, planNotificationCandidates } : context;
  }
  async report(task: RecoveryStoredTask, body: Record<string, unknown>) {
    if (task.execution?.effectRecheck) {
      if (body.effect_recheck !== true) fail(422, "此 AIS 包不支持只读补验回报协议");
      if (body.phase !== task.execution.effectRecheck.phase || body.kind !== "observation") fail(422, "只读补验只接受效果回报");
      const judgment = body.judgment as RecoveryJudgment;
      if (!judgment || !["recovered", "not_recovered", "unknown"].includes(judgment.effect)
        || typeof judgment.summary !== "string" || !Array.isArray(judgment.evidence_ids)) fail(422, "效果回报格式无效");
      this.validateDeliveryResponse(task, judgment.delivery, judgment.response);
      const fresh = new Set<string>();
      for (const id of judgment.evidence_ids) {
        if (typeof id !== "string" || !id.startsWith("evidence-tc-")) continue;
        const call = await this.recovery.audit.findToolCall(id.slice("evidence-".length));
        if (call?.taskId === task.taskId && call.executionId === task.execution.executionId && !call.isWrite
          && call.status === "succeeded" && effectRecheckReadTools.has(call.toolName)) fresh.add(id);
      }
      await this.recovery.business().finishEffectRecheck(task.taskId, task.execution.executionId, judgment, fresh);
      return { ok: true };
    }
    const source = { executionId: task.execution!.executionId, ticketDigest: task.execution!.ticketDigest, phase: task.phase };
    // Compatibility for packages deployed before the generic handoff result.
    if (body.kind === "blocked" && body.reason === "mcp_permission_required") body = { ...body, kind: "owner_handoff", effect: "not_recovered" };
    if (body.phase !== task.phase) fail(409, "回报不对应当前阶段，请重新读取任务");
    if (body.handoff !== undefined && body.kind !== "owner_handoff") fail(422, "handoff 交接说明仅用于 Owner 转交");
    if ((body.no_recovery_reason !== undefined || body.self_recovery_timing !== undefined) && body.kind !== "assessment") {
      fail(422, "无需自愈分类仅在初评顶层或已恢复的 observation.judgment 中填写");
    }
    if (task.simulation && !["assessment", "plan", "blocked", "release"].includes(String(body.kind))) fail(403, "仿真只接受拟议判断和方案，不接受执行或效果回报");
    if (body.kind === "release") {
      await this.release(task, true);
    } else if (body.kind === "assessment") {
      if (!task.simulation && body.decision === "wait_cron") await validateCronWaitEvidence(task, id => this.recovery.audit.findToolCall(id));
      if (task.simulation) await this.recovery.business().assessSimulation(task.taskId, task.version,
        { decision: body.decision, summary: body.summary, evidence_ids: body.evidence_ids, assessment_review_id: body.assessment_review_id, ...(body.knowledge === undefined ? {} : { knowledge: body.knowledge }), ...(body.message === undefined ? {} : { message: body.message }) } as RecoverySimulationAssessment, body.final_summary, source);
      else await this.recovery.business().assess(task.taskId, task.version, { decision: body.decision as RecoveryAssessment["decision"], summary: body.summary as string, evidence_ids: body.evidence_ids as string[], assessment_review_id: body.assessment_review_id as string | undefined,
        ...(body.no_recovery_reason === undefined ? {} : { no_recovery_reason: body.no_recovery_reason as RecoveryAssessment["no_recovery_reason"] }),
        ...(body.self_recovery_timing === undefined ? {} : { self_recovery_timing: body.self_recovery_timing as RecoveryAssessment["self_recovery_timing"] }) }, body.final_summary, source);
    } else if (body.kind === "observation") {
      const judgment = body.judgment as RecoveryJudgment;
      if (!judgment || !["recovered", "not_recovered", "unknown"].includes(judgment.effect)
        || typeof judgment.summary !== "string" || !Array.isArray(judgment.evidence_ids)) fail(422, "效果回报格式无效");
      this.validateDeliveryResponse(task, judgment.delivery, judgment.response);
      await this.recovery.business().observe(task.taskId, task.version, judgment, [], body.final_summary, source);
    } else if (body.kind === "plan") {
      const input = body.plan as RecoveryPlan & { notification?: unknown };
      // Prefer the top-level suggestion and keep notification advice out of the approval digest.
      const { notification = input?.notification } = body;
      const misplaced = !!input && typeof input === "object" && Object.hasOwn(input, "notification");
      const plan = misplaced ? { ...input } : input;
      if (misplaced) delete plan.notification;
      validatePlanTransport(task,plan);
      await this.recovery.business().plan(task.taskId, task.version, plan, body.final_summary, source, notification);
    }
    else if (body.kind === "apply") {
      if (typeof body.applicable !== "boolean" || typeof body.success !== "boolean" || typeof body.summary !== "string") fail(422, "执行回报格式无效");
      await this.recovery.business().finishApply(task.taskId, task.version, { applicable: body.applicable, success: body.success, summary: body.summary }, body.final_summary, source);
    } else if (body.kind === "owner_handoff") {
      if (typeof body.summary !== "string" || !body.summary.trim()) fail(422, "Owner 转交需要保留完整调查说明");
      const handoff = body.handoff === undefined ? undefined : parseOwnerHandoffContent(body.handoff);
      if (body.owner_request !== undefined) {
        if (handoff?.reason === "owner_material_needed") fail(422, "补材料属于普通转交，不能同时请求权限反馈");
        if (body.effect === "recovered") fail(422, "原任务已恢复，请按正常效果流程回报；优化建议不属于 Owner 转交");
        const request = body.owner_request as { reason?: unknown; instructions?: unknown };
        if (!request || typeof request !== "object" || Array.isArray(request) || Object.keys(request).some(key => !["reason", "instructions"].includes(key))) fail(422, "Owner 续接事项格式无效");
        if (handoff && request.instructions !== undefined && request.instructions !== handoff.instructions) fail(422, "Owner 处理事项有冲突，请统一使用 handoff.instructions");
        await this.recovery.business().requestOwner(task.taskId, task.version, { reason: request.reason as "permission", instructions: handoff?.instructions ?? request.instructions as string,
          summary: handoff?.summary ?? body.summary as string, ...(handoff ? { reportSummary: body.summary as string } : {}), evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId }, source);
        return { ok: true };
      }
      const hasJudgment = body.delivery !== undefined || body.response !== undefined;
      if (hasJudgment) this.validateDeliveryResponse(task, body.delivery, body.response);
      await this.recovery.business().finishForOwnerHandoff(task.taskId, task.version,
        { summary: body.summary as string, ...(handoff ? { handoff } : {}), evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId,
          ...(hasJudgment ? { delivery: body.delivery as RecoveryJudgment["delivery"], response: body.response as RecoveryJudgment["response"] } : {}),
          effect: body.effect as Exclude<RecoveryJudgment["effect"], "not_intervened"> | undefined }, body.final_summary, source);
    } else if (body.kind === "blocked" && typeof body.summary === "string") {
      if (task.simulation && body.reason === "user_continued") await this.recovery.business().assessSimulation(task.taskId, task.version,
        { decision: "user_continued", summary: body.summary, evidence_ids: body.evidence_ids as string[] }, body.final_summary, source);
      else if (body.reason === "user_continued") await this.recovery.business().finishForUserContinuation(task.taskId, task.version,
        { summary: body.summary, evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId }, body.final_summary, source);
      else if (body.reason === "target_unavailable") await this.recovery.business().finishForTargetUnavailable(task.taskId, task.version,
        { summary: body.summary, evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId }, body.final_summary, source);
      else {
        const failureCode = recoveryBlockCode(task, body);
        if (!task.simulation && task.level !== "debug") {
          if (task.phase === "assess" && hasAssessmentDelivery(task)) fail(422, "已有本轮消息投递记录，不能用普通 blocked 跳过效果回收。请回报 kind=assessment、decision=message 进入 observe；保留实际投递和执行事实，不重复发送。投递结果未知不代表已触达，随后按读取证据判断。");
          if (task.phase === "observe" || task.phase === "verify") fail(422, "当前阶段需要 kind=observation，分别回报触达、响应及 recovered / not_recovered / unknown 效果；原任务未恢复不等于自愈执行失败，不能用普通 blocked 代替效果判断。证据不足用 unknown，不能补造恢复或未恢复。observe 中确认未恢复将进入完整方案；verify 中确认未恢复将结束处理。");
        }
        await this.recovery.business().executionFailure(task.taskId, redactPersistableText(body.summary, 8000), task.execution!.executionId, false, body.final_summary,
          failureCode, source);
      }
    }
    else fail(422, "未知业务回报类型");
    return { ok: true };
  }
}
