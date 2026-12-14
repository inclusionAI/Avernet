import { originalMcpOrigin } from "./session-mcp-source.js";
import { ASSESSMENT_REVIEW_PROTOCOL, ASSESSMENT_REVIEW_CORRECTIONS, bindAssessmentReview, currentAssessmentReviews } from "./assessment-review.js";
import { heartbeatRecoveryExecution, verifyRecoveryExecution } from "./execution-control.js";
import { recoveryTargetFingerprint, recoveryTargetSnapshot, messageTargetChange } from "./runtime-target.js";
export { recoveryTargetSnapshot } from "./runtime-target.js";
import { recoveryModelCredentials } from "./bot-configuration.js";
import { definitiveEffect, effectRecheckPhase, effectRecheckReadTools, recheckError, recheckUnavailable } from "./effect-recheck.js";
import { effectResumeDispatchExpired } from "./effect-resume.js";
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from "../common/task-control-plane.js";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import { simulationReadTools, type RecoverySimulationAssessment } from "./simulation.js";
import { assertActionScope, engineActionScope, recoveryActionOperations, validateRecoveryAction } from "./action-scope.js";
import { comparableRequestPayload } from "../../../repositories/repair/agent-tool-call-record.js";
import { withRecoveryHttpLogging } from '../common/http-logging.js';
import { createHash, randomUUID } from "node:crypto";
import type { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import type { AisExecutor } from "@avernet/clawevolve/server/contracts/ais-executor";
import type { AisStatusHandler } from "@avernet/clawevolve/server/services/ais/status-handler";
import { BotEngineOperations, BotRuntimeError, type BotSessionTrajectoryReader as RecoveryTrajectoryReader, type BotRuntime, type BotTarget, type BotTargetResolver, type ResolvedBotTarget, type EngineOperation } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { AgentToolCallRepository } from "../../../repositories/repair/agent-tool-call-repository.js";
import { sameAgentExecutionReport, AgentExecutionService, createAgentExecutionStep, agentExecutionContract } from "../common/agent-execution.js";
import { AgentToolError } from "../common/agent-tools/errors.js";
import { AgentRuntimeTool } from "../common/agent-tools/runtime-tool.js";
import type { AgentLogTool } from "../common/agent-tools/log-tool.js";
import type { AgentToolContext, AgentRuntimeInspectInput, AgentRuntimeTargetSnapshot, AgentPlanAction } from "../common/agent-tools/contracts.js";
import { redactEvidenceValue, redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { SessionRecoveryError } from "./errors.js";
import { parseOwnerHandoffContent, validateCronWaitEvidence } from "./validation.js";
import { RecoverySessionReader } from "./session-reader.js";
import { redactSessionReadEvidence, visibleSessionEvidence } from "./session-argument-evidence.js";
import { bootstrapEvidence } from "./bootstrap-evidence.js";
import { bootstrapRequest, bootstrapCreatedEvent } from "./bootstrap-context.js";
import { addSessionReadCoverage, boundedSessionReadCoverage } from "./session-read-coverage.js";
import { cronJobId, cronRunSessionId, originalRecoverySessionId } from "./session-identity.js";
import { savedRecoveryHandbook } from "./handbook.js";
import { hasAssessmentDelivery, ownerContinuationState } from "./owner-cooperation.js";
import { recoveryTaskResult, validateRecoveryEvidenceReferences } from "./task-state.js";
import { recoveryMessagePending, recoveryResult, recoveryToolResult } from "./result.js";
import { RECOVERY_NO_RECOVERY_REASONS, RECOVERY_SELF_RECOVERY_TIMINGS } from "./task-contracts.js";
import type { RecoveryAgentExecutor } from "./task-service.js";
import type { RecoveryActionNotifier, RecoveryExecutionView, RecoveryTermination, SessionRecoveryTaskApi, SessionRecoveryAgentApi } from "./contracts.js";
import type { RecoveryAssessment, RecoveryEffectConfigCheck, RecoveryEffectRecheckAck, RecoveryStoredTask, RecoveryTaskResult, RecoveryTaskStore, RecoveryJudgment, RecoveryPlan } from "./task-contracts.js";
function fail(status: number, message: string): never { throw new SessionRecoveryError(status, "recovery_execution_conflict", message); }
function recoveryToolRequest(body: Record<string, unknown>): Record<string, unknown> {
  return { ...redactEvidenceValue(body) as Record<string, unknown>,
    requestDigest: createHash("sha256").update(comparableRequestPayload(body)).digest("hex") };
}
/** Business adapter over existing AIS dispatch, workload tickets, tool ledger and Bot runtime. */
export class SessionRecoveryAgentService implements RecoveryAgentExecutor, SessionRecoveryAgentApi {
  private readonly executions: AgentExecutionService;
  private readonly reader: RecoverySessionReader;
  private readonly runtimeTool: AgentRuntimeTool;
  private readonly now: () => number;
  constructor(private readonly deps: {
    controlPlaneEnvironment: AgentControlPlaneEnvironment;
    tasks: RecoveryTaskStore; repo: EvolveRepository; audit: AgentToolCallRepository;
    ais: AisExecutor; runtime: BotRuntime; targets: BotTargetResolver; trajectory?: RecoveryTrajectoryReader; logs?: AgentLogTool; runtimeTool?: AgentRuntimeTool;
    business: () => SessionRecoveryTaskApi; publicBaseUrl: string; snapshotId: number;
    packageId?: string; nasRoots?: readonly string[]; leaseSeconds: number; launchGraceSeconds: number; observationMs: number;
    actionNotifier?: RecoveryActionNotifier;
    resolveModelApiKey?: (reference: string) => Promise<string>;
    now?: () => number;
  }) {
    this.now = deps.now ?? Date.now;
    this.executions = new AgentExecutionService({ leaseSeconds: deps.leaseSeconds, nowSeconds: () => Math.floor(this.now() / 1000) });
    this.reader = new RecoverySessionReader(deps.runtime); this.runtimeTool = deps.runtimeTool ?? new AgentRuntimeTool(deps.runtime);
  }
  async start(input: RecoveryStoredTask): Promise<void> { await this.launch(input); }
  async startEffectRecheck(input: RecoveryStoredTask, requestId: string): Promise<RecoveryEffectRecheckAck> {
    const task = await this.required(input.taskId);
    const accepted = (executionId: string): RecoveryEffectRecheckAck => ({ task_id: task.taskId, execution_id: executionId, status: "accepted" });
    const prior = task.timeline.find(event => event.kind === "execution" && event.payload.effect_recheck_request_id === requestId);
    if (prior) {
      if (typeof prior.payload.execution_id === "string") return accepted(prior.payload.execution_id);
      return { task_id: task.taskId, status: "result_queued", result_version: Number(prior.payload.result_version) };
    }
    const environment = this.deps.controlPlaneEnvironment;
    if (resolveTaskControlPlaneEnvironment(task) !== environment) recheckError("wrong_control_plane");
    const policy = await this.deps.tasks.effectResumeConfig!(environment);
    const reason = recheckUnavailable(task, policy, this.now());
    if (reason && !(reason === "execution_pending" && task.effectResumeSlot?.lastExecutionNo !== undefined)) recheckError(reason);
    const steps = await this.listExecutions(task.taskId);
    if (task.effectResumeSlot?.lastExecutionNo !== undefined && this.deps.tasks.settleEffectResumeSlot) {
      // Historical or disabled control planes can retain a settled slot from an older deployment.
      await this.deps.tasks.settleEffectResumeSlot(task.taskId, task.effectResumeSlot, jobId => this.effectResumeJobEnded(jobId));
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
    const reported = await this.deps.tasks.latestDiagnosisEffect!(task);
    if (!reported) recheckError("diagnosis_missing");
    if (definitiveEffect(reported.effect)) recheckError("effect_already_known");
    const check = { environment, config: policy, recheck: { register: true, diagnosisVersion: reported.version } };
    if (definitiveEffect(task.judgment?.effect)) {
      let resultVersion = 0;
      let result: RecoveryTaskResult | undefined;
      const saved = await this.deps.tasks.update(task.taskId, task.version, value => {
        resultVersion = value.version + 1;
        const next = { ...value, version: resultVersion, timeline: [...value.timeline, this.event("execution", "补传已确认的效果结果", {
          effect_recheck_request_id: requestId, result_version: resultVersion })] };
        result = { ...recoveryTaskResult(next), result_text: next.judgment!.summary };
        return { ...next, resultToReport: result };
      }, { ...check, recheck: { ...check.recheck, register: false } });
      if (!saved) recheckError("recheck_conflict");
      this.deps.business().reportResult(saved, result!);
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
  private async launch(input: RecoveryStoredTask, recheck?: { requestId: string; check: RecoveryEffectConfigCheck }): Promise<string | undefined> {
    let task = await this.required(input.taskId);
    if ((recheck ? task.version !== input.version : task.status !== "running") || resolveTaskControlPlaneEnvironment(task) !== this.deps.controlPlaneEnvironment) return;
    // Only the lifecycle monitor may retire an expired execution; never overlap live jobs.
    if (task.execution && task.execution.state !== "ended") return;
    if ((task.executionRetry?.retryAt ?? 0) > this.now()) return;
    if (this.deps.tasks.reconcileExecution && !await this.deps.tasks.reconcileExecution(task.taskId, job => this.effectResumeJobEnded(job))) return;
    // Exit reconciliation may refresh scheduling facts, but never replaces the current business snapshot.
    if (task.executionRetry?.retryAt) {
      if (task.executionRetry.executionId !== task.execution?.executionId) return;
      if (task.execution?.jobId) {
        try {
          const remote = await this.deps.ais.getJobStatusDetail(task.execution.jobId);
          if (remote.status === "running" || remote.rawStatus === "notfound") return;
        } catch (error) {
          logRepairEvent("session-recovery", "session_recovery_execution", "retry_status_unavailable", { environment: this.deps.controlPlaneEnvironment,
            taskId: task.taskId, executionId: task.execution.executionId, jobId: task.execution.jobId, ...repairLogError(error) });
          return;
        }
      }
      if (!await this.settleInterruptedTools(task)) return;
    }
    if ((!task.simulation && !task.runtimeTarget) || !task.current || !task.authorizationScopeDigest) fail(503, "目标快照未配置");
    if (!Number.isSafeInteger(this.deps.snapshotId) || this.deps.snapshotId <= 0) fail(503, "自愈 AIS Base Snapshot 未配置");
    const autoResume = !recheck && Boolean(task.effectResumeSlot && task.effectResumeSlot.lastExecutionNo === undefined);
    const policy = autoResume ? await this.deps.tasks.effectResumeConfig?.(this.deps.controlPlaneEnvironment) ?? null : null;
    const executionNo = (task.executionNo ?? 0) + 1;
    const issued = this.executions.issue(`exec-${randomUUID()}`, task.current.stepId, this.deps.launchGraceSeconds);
    const identity = { taskId: task.taskId, executionId: issued.execution.executionId, executionNo, handler: "session_recovery" };
    const contract = agentExecutionContract(identity);
    const reserve = this.deps.tasks.reserveExecution
      ? (change: (value: RecoveryStoredTask) => RecoveryStoredTask) => this.deps.tasks.reserveExecution!(task, change, issued.execution.executionId, recheck?.check)
      : (change: (value: RecoveryStoredTask) => RecoveryStoredTask) => this.deps.tasks.update(task.taskId, task.version, change, recheck?.check);
    const reserved = await reserve(value => ({ ...value, version: value.version + 1,
      execution: { ...issued.execution, dispatchState: "not_sent", ...(recheck ? { effectRecheck: { requestId: recheck.requestId, phase: effectRecheckPhase(value) } } : {}) }, executionNo, aisExecution: contract,
      ...(value.executionRetry ? { executionRetry: { ...value.executionRetry, retryAt: 0 } } : {}),
      timeline: [...value.timeline, this.event("execution", recheck ? "启动只读效果补验" : "启动自愈 Agent", { execution_id: issued.execution.executionId,
        ...(recheck ? { effect_recheck_request_id: recheck.requestId } : {}) })] }));
    if (!reserved) return; // Another dispatcher/decision owns the current state; never launch a second job.
    task = reserved;
    try { if (!recheck) await createAgentExecutionStep(this.deps.repo, identity); }
    catch (error) {
      logRepairEvent("session-recovery", "session_recovery_execution", "registration_failed", { environment: this.deps.controlPlaneEnvironment,
        taskId: task.taskId, executionId: issued.execution.executionId, stepId: contract.stepId, attempt: executionNo, ...repairLogError(error) });
      await this.deps.business().executionFailure(task.taskId, "自愈执行登记失败", issued.execution.executionId, false, undefined, "EXECUTION_REGISTRATION_FAILED");
      throw error;
    }
    const beforeDispatch = await this.required(task.taskId);
    if (recheck && (beforeDispatch.execution?.executionId !== issued.execution.executionId || beforeDispatch.execution.state === "ended")) {
      await this.cancelEffectRecheck(task);
      return issued.execution.executionId;
    }
    if (!recheck && beforeDispatch.status === "canceled") {
      await this.stopTerminatedExecution(contract.stepId, null, task.request.target.entity_id, autoResume);
      return;
    }
    if (autoResume && effectResumeDispatchExpired(beforeDispatch, this.now(), policy)) {
      await this.release(beforeDispatch);
      await this.deps.repo.updateStepStatus(contract.stepId, { status: "failed", retryable: false, errorCode: "EFFECT_RESUME_DISPATCH_EXPIRED",
        expectedStep: { status: "created", output_json: null } });
      return;
    }
    // Persist the dispatch boundary so a restart followed by cancellation can distinguish an unstarted Step.
    if (autoResume && !await this.deps.tasks.claimEffectResumeDispatch?.(contract.stepId)) return;
    if (recheck && !await this.deps.tasks.claimRecheckDispatch!(contract.stepId)) return issued.execution.executionId;
    const envelope = { taskType: "session_recovery", taskId: task.taskId, stepId: contract.stepId, attempt: executionNo,
      input: { taskId: task.taskId, executionId: issued.execution.executionId,
        ...(task.simulation ? { simulation: true } : {}), ...(recheck ? { effectRecheck: true } : {}),
        toolsBaseUrl: `${this.deps.publicBaseUrl}/api/insight/v1/internal/monitoring/session-recoveries/${encodeURIComponent(task.taskId)}/executions/${issued.execution.executionId}`,
        credentials: { executionTicket: issued.ticket } },
      runtime: { clawwebUrl: this.deps.publicBaseUrl, package: { packageId: this.deps.packageId ?? "clawevolve-session-recovery" }, llm: { max_tokens: 16384 } } };
    let jobId: string;
    const dispatchStartedAt = this.now();
    logRepairEvent("session-recovery", "session_recovery_execution", "dispatching", { environment: this.deps.controlPlaneEnvironment,
      taskId: task.taskId, eventId: task.request.event_id, executionId: issued.execution.executionId,
      stepId: contract.stepId, attempt: executionNo, phase: task.phase });
    try {
      Object.assign(envelope.input.credentials, await recoveryModelCredentials(task, this.deps.resolveModelApiKey));
      const dispatch = await this.deps.tasks.updateExecution(task.taskId, current => {
        if (!current.execution || current.execution.executionId !== issued.execution.executionId
          || current.execution.state === "ended" || (!recheck && current.status !== "running")) return undefined;
        return { ...current.execution, dispatchState: "unknown" };
      });
      if (dispatch?.execution?.executionId !== issued.execution.executionId || dispatch.execution.dispatchState !== "unknown") return;
      jobId = await this.deps.ais.execute(task.request.target.entity_id, { "${clawevolve_params}": JSON.stringify(envelope) }, this.deps.snapshotId); }
    catch (error) {
      const reason = task.modelApiKeyRef ? "模型凭据读取或 AIS 派发失败"
        : redactPersistableText(error instanceof Error ? error.message : "未取得 AIS 派发回执", 1500);
      // Provider exceptions can contain complete response bodies; retain classification here, not the message.
      logRepairEvent("session-recovery", "session_recovery_execution", "dispatch_failed", { environment: this.deps.controlPlaneEnvironment,
        taskId: task.taskId, executionId: issued.execution.executionId, stepId: contract.stepId, attempt: executionNo,
        elapsedMs: this.now() - dispatchStartedAt, errorCode: repairLogError(error).errorCode });
      if (recheck) await this.release(task);
      else await this.deps.business().executionFailure(task.taskId, `自愈 Agent 派发失败：${reason}`, issued.execution.executionId, true, undefined, "AIS_DISPATCH_FAILED");
      await this.deps.repo.updateStepStatus(contract.stepId, { status: "failed", errorCode: "AIS_DISPATCH_FAILED", errorMessage: reason, retryable: !recheck });
      return recheck ? issued.execution.executionId : undefined;
    }
    logRepairEvent("session-recovery", "session_recovery_execution", "dispatched", { environment: this.deps.controlPlaneEnvironment,
      taskId: task.taskId, eventId: task.request.event_id, executionId: issued.execution.executionId,
      stepId: contract.stepId, jobId, attempt: executionNo, phase: task.phase, elapsedMs: this.now() - dispatchStartedAt });
    const receipt = { executionId: issued.execution.executionId, jobId, submittedBy: task.request.target.entity_id };
    if (recheck) await this.deps.tasks.recordRecheckJob!(contract.stepId, jobId, receipt);
    else await this.deps.repo.markExternalDispatched(contract.stepId, jobId, receipt);
    const latest = await this.required(task.taskId);
    if (!recheck && latest.status === "canceled") { await this.stopTerminatedExecution(contract.stepId, jobId, task.request.target.entity_id); return; }
    if (latest.execution?.executionId !== issued.execution.executionId || latest.execution.state === "ended") {
      if (recheck && latest.execution?.executionId !== issued.execution.executionId) {
        await this.stopTerminatedExecution(contract.stepId, jobId, task.request.target.entity_id, true);
      } else if (!recheck) await this.deps.ais.stopExecution(jobId, task.request.target.entity_id);
      return recheck ? issued.execution.executionId : undefined;
    }
    const saved = await this.save(latest, value => ({ ...value, execution: { ...value.execution!, jobId, dispatchState: "submitted" } }), issued.execution.executionId);
    if (!recheck && saved.status === "canceled") await this.stopTerminatedExecution(contract.stepId, jobId, task.request.target.entity_id);
    else if (recheck && saved.execution?.executionId !== issued.execution.executionId) await this.stopTerminatedExecution(contract.stepId, jobId, task.request.target.entity_id, true);
    else if (!recheck && (saved.execution?.executionId !== issued.execution.executionId || saved.execution.state === "ended")) await this.deps.ais.stopExecution(jobId, task.request.target.entity_id);
    return issued.execution.executionId;
  }
  async cancelEffectRecheck(task: RecoveryStoredTask): Promise<void> {
    if (!task.execution?.effectRecheck || !task.aisExecution) return;
    const step = await this.deps.repo.findStep(task.aisExecution.stepId);
    if (!step || ["succeeded", "failed"].includes(step.status)) return;
    await this.stopTerminatedExecution(step.step_id, step.bot_run_id, task.request.target.entity_id, true);
  }
  async release(input: RecoveryStoredTask, requestedByAgent = false): Promise<void> {
    const task = await this.required(input.taskId);
    const owner = resolveTaskControlPlaneEnvironment(task);
    if (owner && owner !== this.deps.controlPlaneEnvironment) return;
    if (!task.execution || task.execution.state === "ended" || (input.execution && input.execution.executionId !== task.execution.executionId)) return;
    await this.save(task, value => {
      if (requestedByAgent) {
        const canRelease = value.status === "waiting_owner" || (value.status === "running"
          && (value.phase === "observe" || value.phase === "verify" || (value.phase === "assess" && value.cronWait)));
        if (!canRelease || value.status !== input.status || value.phase !== input.phase) {
          fail(409, "任务阶段或等待状态已变化，请刷新任务后继续");
        }
      }
      return { ...value, execution: this.executions.end(value.execution!),
        timeline: [...value.timeline, this.event("execution", "本次执行结束，已保存任务上下文", { execution_id: value.execution!.executionId })] };
    }, task.execution.executionId);
    // The wrapper sees ended on its next control poll and exits for Base to archive.
    // Forced cancellation is reserved for expired leases / the outer hard timeout.
  }
  async effectResumeJobEnded(jobId: string): Promise<boolean> {
    const remote = await this.deps.ais.getJobStatusDetail(jobId);
    return remote.status !== "running" && remote.rawStatus !== "notfound";
  }
  async listExecutions(taskId: string): Promise<RecoveryExecutionView[]> {
    const steps = await this.deps.repo.listSteps(taskId);
    return steps.filter(step => step.step_type === "agent_execution").flatMap(step => {
      const { executionId, effectRecheckRequestId } = JSON.parse(step.ext_json ?? "{}");
      if (typeof executionId !== "string") return [];
      const cancellation = step.error_code === "RECOVERY_TERMINATED_BEFORE_DISPATCH" ? { status: "remote_stopped" as const }
        : JSON.parse(step.bot_response_json ?? "{}").evolve_cancel;
      return [{ executionId, ...(typeof effectRecheckRequestId === "string" ? { effectRecheckRequestId } : {}), attempt: -step.step_no, status: step.status, jobId: step.bot_run_id,
        jobUrl: step.bot_run_id ? this.deps.ais.jobUrl?.(step.bot_run_id) ?? null : null,
        ...(cancellation?.status === "remote_stopped" || cancellation?.status === "remote_stop_failed"
          ? { termination: { status: cancellation.status, aisJobId: step.bot_run_id } } : {}) }];
    }).sort((left, right) => left.attempt - right.attempt);
  }
  async terminate(input: RecoveryStoredTask): Promise<RecoveryTermination> {
    let task = await this.required(input.taskId);
    if (task.status !== "canceled" || resolveTaskControlPlaneEnvironment(task) !== this.deps.controlPlaneEnvironment) fail(409, "任务尚未停止或不属于当前环境");
    if (task.execution && task.execution.state !== "ended") {
      task = await this.save(task, value => ({ ...value, execution: this.executions.end(value.execution!) }), task.execution.executionId);
    }
    const stepId = task.aisExecution?.stepId;
    const step = stepId ? await this.deps.repo.findStep(stepId) : null;
    const jobId = task.execution?.jobId ?? step?.bot_run_id ?? null;
    const slot = task.effectResumeSlot;
    const isAutoResumeStep = Boolean(slot && step && -step.step_no >= slot.firstExecutionNo && -step.step_no <= (slot.lastExecutionNo ?? Infinity));
    const termination = stepId ? await this.stopTerminatedExecution(stepId, jobId, task.request.target.entity_id, isAutoResumeStep)
      : { status: "stop_pending" as const, aisJobId: null };
    // Retain interrupted writes as unknown; cancellation never claims to roll back a dispatched operation.
    for (;;) {
      const calls = await this.deps.audit.listActiveToolCalls(task.taskId, 500);
      if (!calls.length) break;
      for (const call of calls) {
        const result = { dispatched: call.status === "executing", recorded_at_ms: this.now(),
          error: { code: "RECOVERY_TERMINATED_BY_USER", message: "用户停止自愈任务，已发出的操作需核对实际结果" } };
        try {
          if (call.status === "pending") await this.deps.audit.cancelPendingToolCall(call.callId, call.executionId, call.authorizationScopeDigest, result);
          else await this.deps.audit.completeToolCall({ callId: call.callId, executionId: call.executionId,
            authorizationScopeDigest: call.authorizationScopeDigest, leaseOwner: call.leaseOwner ?? undefined,
            status: call.isWrite ? "unknown" : "failed", result });
        } catch (error) {
          const latest = await this.deps.audit.findToolCall(call.callId);
          if (!latest || ["pending", "executing"].includes(latest.status)) throw error;
        }
      }
    }
    return termination;
  }
  private async stopTerminatedExecution(stepId: string, jobId: string | null, userId: string, autoResume = false): Promise<RecoveryTermination> {
    const step = await this.deps.repo.findStep(stepId);
    if (step?.error_code === "RECOVERY_TERMINATED_BEFORE_DISPATCH") return { status: "remote_stopped", aisJobId: null };
    if (step && !["succeeded", "failed", "canceled"].includes(step.status)) {
      const beforeDispatch = autoResume && step.status === "created" && !jobId && !step.bot_run_id;
      const canceled = await this.deps.repo.updateStepStatus(stepId, { status: "canceled", retryable: false,
        errorCode: beforeDispatch ? "RECOVERY_TERMINATED_BEFORE_DISPATCH" : "RECOVERY_TERMINATED_BY_USER",
        errorMessage: "用户停止本次自愈任务", expectedStep: { status: step.status, output_json: step.output_json } });
      if (canceled && beforeDispatch) return { status: "remote_stopped", aisJobId: null };
    }
    if (!jobId) return { status: "stop_pending", aisJobId: null };
    let status: "remote_stopped" | "remote_stop_failed" = "remote_stopped";
    try { await this.deps.ais.stopExecution(jobId, userId); }
    catch {
      status = "remote_stop_failed";
      try {
        const remote = await this.deps.ais.getJobStatusDetail(jobId);
        if (remote.status !== "running" && remote.rawStatus !== "notfound") status = "remote_stopped";
      } catch { /* Keep the failed stop visible when remote state is unavailable. */ }
    }
    await this.deps.repo.recordCancellationAttempt(stepId, { status,
      ...(status === "remote_stop_failed" ? { error: "AIS stopExecution failed" } : {}) });
    if (status === "remote_stop_failed") logRepairEvent("session-recovery", "session_recovery_execution", "stop_unconfirmed", {
      environment: this.deps.controlPlaneEnvironment, taskId: step?.task_id, stepId, jobId, outcome: status });
    return { status, aisJobId: jobId };
  }
  private async settleInterruptedTools(task: RecoveryStoredTask, allSettledExecutions = false): Promise<boolean> {
    // An interrupted HTTP request may still finish. Wait for its existing lease before
    // marking an abandoned write unknown; the next Agent must reconcile, never replay it.
    const calls = await this.deps.audit.listActiveToolCalls(task.taskId, 500);
    for (const call of calls) {
      if (!allSettledExecutions && call.executionId !== task.execution?.executionId) continue;
      if (call.status === "executing" && (call.leaseExpiresAt ?? Infinity) > Math.floor(this.now() / 1000)) return false;
      const result = { dispatched: call.status === "executing", recorded_at_ms: this.now(),
        error: { code: "AGENT_EXECUTION_INTERRUPTED", message: "原执行已中断，写入需读取现场后核实" } };
      try {
        if (call.status === "pending") await this.deps.audit.cancelPendingToolCall(call.callId, call.executionId, call.authorizationScopeDigest, result);
        else await this.deps.audit.completeToolCall({ callId: call.callId, executionId: call.executionId,
          authorizationScopeDigest: call.authorizationScopeDigest, leaseOwner: call.leaseOwner ?? undefined,
          status: call.isWrite ? "unknown" : "failed", result });
      } catch (error) {
        // A late receipt or another reconciler may have finalized the immutable call.
        const latest = await this.deps.audit.findToolCall(call.callId);
        if (!latest || ["pending", "executing"].includes(latest.status)) throw error;
      }
    }
    return calls.length < 500; // Continue settling a larger ledger on the next maintenance pass.
  }
  async verify(taskId: string, executionId: string, ticket: string, control = false, forBootstrap = false): Promise<RecoveryStoredTask> {
    const task = await this.required(taskId, forBootstrap);
    verifyRecoveryExecution(task, executionId, ticket, this.executions, control);
    return task;
  }
  async bootstrap(task: RecoveryStoredTask) {
    const { execution: rawExecution, aisExecution: _ais, interventionStatus: _intervention, interventionAuditComplete: _auditCoverage, effectWait: _effectWait, effectResumeSlot: _effectSlot, sessionReadCoverage, noRecoveryReadFacts: _reasonFacts, trajectoryIndexReads, ...business } = task;
    const recheck = rawExecution?.effectRecheck;
    const { ticketDigest: _digest, effectRecheck: _recheck, ...execution } = task.status === "canceled" && !recheck ? this.executions.end(rawExecution!) : rawExecution!;
    const latestMessage = [...business.timeline].reverse().find(event => event.kind === "operation"
      && typeof (event.payload.result as Record<string, unknown> | undefined)?.initial_message === "boolean");
    const timeline = business.timeline.filter(event => event.payload.channel !== "group_webhook").slice(-60);
    // Keep the latest send fact available even after many observation reads, within the existing bound.
    if (latestMessage && !timeline.includes(latestMessage)) timeline.splice(0, 1, latestMessage);
    const engine = task.runtimeTarget?.target.activeEngine ?? { OC: "openclaw", CC: "claude_code", TE: "teclaw" }[task.request.target.engine] as "openclaw" | "claude_code" | "teclaw";
    return { ...(recheck ? { effectRecheck: true } : {}), taskId: task.taskId, stepId: task.current!.stepId, executionId: execution.executionId, deliveryKey: this.latestDeliveryKey(task), task: { ...business, request: bootstrapRequest(business.request), execution,
        ...(recheck ? { status: "running", phase: recheck.phase, observationDeadlineAt: null, requiresFreshObservation: false,
          ownerRequest: undefined, cronWait: undefined } : {}),
        sessionReadCoverage: boundedSessionReadCoverage(sessionReadCoverage ?? []),
        timeline: timeline.map(event => bootstrapCreatedEvent(event, business.request)).map(event => ({ ...event, payload: event.kind === "operation" ? { tool_call_id: event.payload.tool_call_id, status: event.payload.status, evidence_id: event.payload.evidence_id,
          ...(event === latestMessage ? { result: Object.fromEntries(["status", "delivery_key", "initial_message", "dry_run", "dispatched"].map(key => [key, (event.payload.result as Record<string, unknown>)[key]])) } : {}) } : event.payload })),
        evidence: bootstrapEvidence(business.evidence, trajectoryIndexReads, business.timeline),
      }, handbook: savedRecoveryHandbook(task),
      ...(!recheck && !task.simulation && task.level !== "debug" && task.interventionStatus === "none" && !recoveryMessagePending(task)
        ? { noRecoveryReasons: RECOVERY_NO_RECOVERY_REASONS, selfRecoveryTimings: RECOVERY_SELF_RECOVERY_TIMINGS } : {}),
      assessmentReviewProtocol: ASSESSMENT_REVIEW_PROTOCOL, assessmentReviewCorrections: ASSESSMENT_REVIEW_CORRECTIONS,
      assessmentReviews: currentAssessmentReviews(task),
      timings: { heartbeatSeconds: 20, decisionPollSeconds: 20 }, blockedReasons: ["insufficient_evidence"], ownerCooperationProtocol: "session-recovery-owner/v1", ownerHandoffProtocol: "session-recovery-handoff/v1", ownerHandoffReasons: ["owner_material_needed"], planProtocol: {
        allowedOperations: recoveryActionOperations,
        operationScope: "所有 Agent 执行动作需在方案内提供参考 Engine 请求或结构化 operationScope: { operation, target? }。operation 必须取自 allowedOperations，不自行构造动作名；定时任务启用和禁用使用 cron.update，target 填定时任务ID，文件操作的 target 填绝对路径。合法动作名不代表目标支持该操作，实际接口与工具以 tools.engine 和 supportedActionTypes 为准。参数内容可调整，主要动作和对象不可更换。MCP 和用户 Skill 的全部变更交给 Owner，写入 owner_cooperation；无需 Agent 操作时 actions 用空数组。Owner 完成配合后再继续验证和重试。Cron 必须使用声明的接口工具。Shell 仅承载其余获批环境动作，不得绕过接口或变更 MCP／Skill；服务不解析完整 Shell 业务语义。",
        unknownWrite: "未知写入先读取现场，用 reconcile_write 提交 applied / not_applied 和后续读取证据。原调用记录保持不可变；核实后可继续方案，不会自动重放。",
      }, tools: { logs_search: !!this.deps.logs, knowledge_read: true,
        runtime_inspect: true, session_read: task.request.target.engine !== "TE", supportedActionTypes: recheck ? [] : task.request.target.engine === "TE" ? ["engine_operation"] : ["container_command", "engine_operation"], engine: BotEngineOperations.capabilities(engine), trajectory_read: !!this.deps.trajectory && (!task.simulation || this.deps.trajectory.supportsHistoricalBoundary === true), nasSessionRead: task.request.target.engine !== "TE", nasRoots: this.deps.nasRoots ?? [], ocb_operation: false, apply_action: !recheck && !task.simulation && task.plan?.approvedAt != null, retry_message: !recheck && !task.simulation, reconcile_write: !recheck && !task.simulation } };
  }
  async heartbeat(taskId: string, executionId: string, ticket: string, sessionId?: string) {
    return heartbeatRecoveryExecution(this.deps.tasks, this.executions, taskId, executionId, ticket, sessionId);
  }
  async sessionRead(task: RecoveryStoredTask, body: Record<string, unknown>) {
    if (task.request.target.engine === "TE") throw new SessionRecoveryError(422, "unsupported_session_read", "TE 通过 trajectory_read 读取 AIVision，不提供会话 API 读取");
    return this.tool(task, body, "session_read", false, async () => {
      const output = body.nas_evidence ? this.nasEvidence(task, body.nas_evidence) : await this.reader.read({ target: task.simulation ? await this.historicalSessionTarget(task) : task.runtimeTarget!.target, sessionKey: task.request.session_key,
        ...(task.simulation ? { cutoff: { messageId: task.simulation.cutoffNode.messageId!, atMs: task.simulation.cutoffAtMs } } : {}),
        deliveryKey: this.latestDeliveryKey(task), expectedSessionId: this.originalSessionId(task),
        ...(body.from_line === undefined ? {} : { fromLine: body.from_line as number }), ...(body.offset === undefined ? {} : { offset: body.offset as number }), ...(body.limit === undefined ? {} : { limit: body.limit as number }) });
      if (!task.simulation && !task.execution?.effectRecheck && task.requiresFreshObservation) {
        const latest = await this.required(task.taskId);
        await this.save(latest, value => ({ ...value, requiresFreshObservation: false, observationDeadlineAt: this.now() + this.deps.observationMs }), task.execution!.executionId);
      }
      return { ...output, delivery_key: this.latestDeliveryKey(task),
        session_read_coverage: boundedSessionReadCoverage(addSessionReadCoverage(task.sessionReadCoverage ?? [], output)) };
    });
  }
  private nasEvidence(task: RecoveryStoredTask, value: unknown): Record<string, unknown> {
    const evidence = value as Record<string, unknown>, target = task.runtimeTarget?.target ?? {
      ...this.logicalTarget(task), entityId: task.request.target.entity_id, entityType: "staff",
      activeEngine: { OC: "openclaw", CC: "claude_code", TE: "teclaw" }[task.request.target.engine],
    };
    const storage = [target.environment, target.entityType || "staff", target.entityId || target.ownerId, target.activeEngine, target.botId].join("_");
    if (task.request.target.engine === "TE" || !evidence || typeof evidence.source !== "string" || !Array.isArray(evidence.messages)
      || evidence.messages.length > 500 || JSON.stringify(evidence).length > 100000 || evidence.source.includes("..")
      || !(this.deps.nasRoots ?? []).some(root => String(evidence.source).startsWith(`${root}/${target.environment}/${storage}/`))) fail(422, "NAS 证据不属于本任务的只读会话范围");
    if (task.simulation) {
      if (task.request.target.runtime_identity) fail(422, "服务实例 NAS 读取需要原始权威定位，不能推断个人目录");
      const boundary = evidence.historical_boundary as Record<string, unknown> | undefined;
      if (!boundary || boundary.message_id !== task.simulation.cutoffNode.messageId || boundary.cutoff_at_ms !== task.simulation.cutoffAtMs
        || !Number.isSafeInteger(boundary.end_line) || Number(boundary.end_line) < 1
        || evidence.next_line != null && (!Number.isSafeInteger(evidence.next_line) || Number(evidence.next_line) > Number(boundary.end_line))
        || evidence.messages.some((item: { line_no?: number; record?: { timestamp?: unknown } }) => !Number.isSafeInteger(item.line_no)
          || Number(item.line_no) < 1 || Number(item.line_no) > Number(boundary.end_line)
          || this.recordAfterCutoff(item.record?.timestamp ?? (item.record as { message?: { timestamp?: unknown } })?.message?.timestamp, task.simulation!.cutoffAtMs))
        || Array.isArray(evidence.failure_context) && evidence.failure_context.length) fail(422, "NAS 证据超出任务历史边界");
    }
    const originalId = this.originalSessionId(task);
    if (originalId && originalId !== evidence.session_id) fail(409, "原会话已变化");
    const key = this.latestDeliveryKey(task);
    if (evidence.delivery_key !== key) fail(409, "NAS 读取不对应当前投递，请刷新任务后重读");
    const marker = `[会话自愈：${key}]\n`;
    const records = [...(Array.isArray(evidence.failure_context) ? evidence.failure_context : []), ...evidence.messages];
    const matches = records.flatMap(item => {
      const record = item?.record, message = record?.message;
      if (!record || (message?.role ?? record.type) !== "user") return [];
      const content = typeof message?.content === "string" ? message.content : Array.isArray(message?.content)
        ? message.content.filter((part: { type?: string; text?: string }) => part?.type === "text" && typeof part.text === "string").map((part: { text: string }) => part.text).join("\n") : "";
      return content.includes(marker) ? [{ message_id: record.id ?? record.uuid ?? null, line_no: item.line_no, text: content }] : [];
    });
    return redactSessionReadEvidence({ ...evidence, delivery: matches[0] ?? null, delivery_confirmed: matches.length > 0, delivery_matches: matches }, task.request.target.engine === "CC");
  }
  async trajectoryRead(task: RecoveryStoredTask, body: Record<string, unknown>) {
    if (!this.deps.trajectory) fail(503, "轨迹读取未配置");
    if (task.simulation && !this.deps.trajectory.supportsHistoricalBoundary) fail(503, "轨迹读取器未声明历史边界能力");
    const offset = body.offset ?? 0, limit = body.limit ?? 20;
    if (!Number.isSafeInteger(offset) || Number(offset) < 0 || !Number.isSafeInteger(limit) || Number(limit) < 1 || Number(limit) > 100
      || body.trace_id !== undefined && (typeof body.trace_id !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(body.trace_id))
      || body.observation_id !== undefined && (typeof body.observation_id !== "string" || !/^[A-Za-z0-9_.:-]{1,255}$/.test(body.observation_id))
      || body.field !== undefined && (typeof body.field !== "string" || !["input", "output"].includes(body.field) || !body.trace_id)
      || body.observation_id !== undefined && !body.field
      || body.content_offset !== undefined && (!Number.isSafeInteger(body.content_offset) || Number(body.content_offset) < 0 || !body.field)
      || body.content_limit !== undefined && (!Number.isSafeInteger(body.content_limit) || Number(body.content_limit) < 1 || Number(body.content_limit) > 12000 || !body.field)) fail(422, "轨迹范围无效");
    return this.tool(task, body, "trajectory_read", false, async () => {
      const deliveryKey = this.latestDeliveryKey(task);
      const sent = [...task.timeline].reverse().find(event => event.kind === "operation"
        && (event.payload.result as Record<string, unknown>)?.delivery_key === deliveryKey
        && typeof (event.payload.result as Record<string, unknown>)?.initial_message === "boolean");
      const call = sent ? await this.deps.audit.findToolCall(String(sent.payload.tool_call_id)) : null;
      const receipt = call?.taskId === task.taskId && call.toolName === "retry_message" ? call.result as Record<string, unknown> : undefined;
      const startedAt = receipt?.dry_run !== true && typeof receipt?.started_at_ms === "number" ? receipt.started_at_ms : undefined;
      const sentMessage = task.request.target.engine === "TE" && typeof receipt?.message === "string" ? receipt.message : undefined;
      const diagnosisTraceId = task.simulation ? undefined : task.request.trace_id;
      const diagnosisTaskCreatedAtMs = diagnosisTraceId ? task.timeline.find(event => event.kind === "created")?.at_ms : undefined;
      const notBeforeMs = startedAt ?? diagnosisTaskCreatedAtMs;
      const ocAssessmentEvidence = !task.simulation && task.phase === "assess"
        && task.request.target.engine === "OC" && startedAt === undefined;
      const originalTeTrace = task.request.target.engine === "TE" && diagnosisTraceId !== undefined
        && body.trace_id === diagnosisTraceId;
      const faultAtMs = originalTeTrace ? task.request.fault_at_ms ?? diagnosisTaskCreatedAtMs
        : ocAssessmentEvidence && body.trace_id === undefined ? task.request.fault_at_ms : undefined;
      const result = await this.deps.trajectory!.read({ target: task.runtimeTarget?.target ?? this.logicalTarget(task),
        sessionKey: task.request.session_key, offset: Number(offset), limit: Number(limit), traceId: body.trace_id as string | undefined, maxBytes: 128 * 1024,
        observationId: body.observation_id as string | undefined, field: body.field as "input" | "output" | undefined,
        contentOffset: body.content_offset as number | undefined, contentLimit: body.content_limit as number | undefined,
        ...(ocAssessmentEvidence ? { ocAssessmentEvidence } : {}),
        ...(faultAtMs === undefined ? {} : { faultAtMs }),
        ...(task.simulation ? { until: { atMs: task.simulation.cutoffAtMs, traceId: task.simulation.cutoffNode.traceId,
          observationId: task.simulation.cutoffNode.observationId, sessionId: this.originalSessionId(task) } } : {}),
        ...(!task.simulation && startedAt !== undefined ? {
          messageMarker: `[会话自愈：${deliveryKey}]\n`, ...(sentMessage !== undefined ? { sentMessage } : {}),
        } : {}),
        ...(!task.simulation && notBeforeMs !== undefined ? { notBeforeMs } : {}) });
      if (Buffer.byteLength(JSON.stringify(result), "utf8") > 128 * 1024) {
        throw new SessionRecoveryError(422, "recovery_trajectory_page_too_large", "轨迹页过大，请缩小读取范围；正文使用 field 和 content_offset 分段读取");
      }
      if (!task.simulation && !task.execution?.effectRecheck && task.requiresFreshObservation) {
        const latest = await this.required(task.taskId);
        await this.save(latest, value => ({ ...value, requiresFreshObservation: false, observationDeadlineAt: this.now() + this.deps.observationMs }), task.execution!.executionId);
      }
      return { ...result, delivery_key: this.latestDeliveryKey(task), ...(diagnosisTraceId ? { diagnosis_trace_id: diagnosisTraceId } : {}) };
    });
  }
  async inspect(task: RecoveryStoredTask, body: Record<string, unknown>) {
    if (body.operation === "trajectory_read") {
      if (body.sessionKey !== task.request.session_key) fail(403, "轨迹必须属于原会话");
      return this.trajectoryRead(task, { clientRequestId: body.clientRequestId, purpose: body.purpose,
        offset: body.offset, limit: body.limit, trace_id: body.traceId });
    }
    if (body.operation === "shell_exec") fail(403, "调查阶段只开放结构化读取；环境命令经方案操作入口执行");
    if (task.execution?.effectRecheck && body.operation === "http_get") fail(403, "离线补验仅允许声明的受控读取");
    if (task.simulation) {
      const candidate = JSON.stringify(body.operation === "engine_read" ? body.request : body.path ?? "");
      if (body.operation === "http_get" || /(?:\.openclaw\/agents\/[^/]+\/sessions|\.claude\/projects|\/(?:sessions|trajectories)(?:[\/?."\s]|$))/i.test(candidate)) {
        fail(403, "历史会话和轨迹须通过专用受控工具读取，环境接口使用已声明的结构化只读操作");
      }
    }
    return this.tool(task, body, "runtime_inspect", false, async (_, sessionReads) => {
      if (task.request.target.engine === "TE" && body.operation === "engine_read") {
        const request = body.request as EngineOperation | undefined;
        const cronAlias = /^agent:[^:]+:cron:(c_[A-Za-z0-9_-]+)(?=:|$)/u.exec(task.request.session_key)?.[1];
        if (cronAlias && request?.method === "GET") {
          const detailPath = `/api/v1/bot/cron/${cronAlias}`;
          if (request.path === detailPath || request.path === detailPath + "/runs") {
            throw new SessionRecoveryError(422, "invalid_teclaw_cron_task_id", "TeClaw 会话键中的 Cron 标识不能用作任务 ID。先用 GET /api/v1/bot/cron 查询列表（不带参数），确认任务 ID 后再查详情或执行历史。");
          }
        }
      }
      const context = this.context(task, task.simulation ? await this.currentTarget(task) : task.runtimeTarget!.target);
      let mcpOrigin;
      let request = body as AgentRuntimeInspectInput;
      if (request.operation === "mcp_schema" && task.request.target.engine !== "TE") {
        if (typeof request.path === "string" && /^\/api\/mcp(?:\/|$)/u.test(request.path)) {
          fail(422, "这是接口地址，请省略 path 并引用原调用的配置上下文");
        }
        mcpOrigin = originalMcpOrigin(sessionReads, request.serverName, request.toolName);
        if (!mcpOrigin || request.path !== undefined && request.path !== (mcpOrigin.explicit ?? mcpOrigin.source)) {
          return { status: "failed", error: "mcp_original_config_unresolved", readCoverage: { complete: false },
            message: "读取原 mcporter 调用和对应工具回执，核实工作目录或配置来源后用新 clientRequestId 重试；缺证时保留未知。" };
        }
        request = { ...request, path: mcpOrigin.explicit };
      }
      const result = await this.runtimeTool.inspect(context, request, { allowSessionHistory: !task.simulation, mcpOrigin });
      return task.simulation ? { ...result, temporal_context: "current_environment", observed_at_ms: this.now() } : result;
    });
  }
  async logs(task: RecoveryStoredTask, body: Record<string, unknown>) {
    if (!this.deps.logs) fail(503, "日志工具未配置");
    const end = task.simulation?.cutoffAtMs ?? this.now();
    const context = { taskId: task.taskId, target: this.logicalTarget(task),
      issue: { traceId: null, relatedTaskId: null, errorText: null,
        timeRange: { from: Math.max(1, Math.floor(end / 1000) - 86400), to: Math.floor(end / 1000) } },
      ...(task.simulation ? { notAfterMs: task.simulation.cutoffAtMs } : {}) };
    return this.tool(task, body, "logs_search", false, () => this.deps.logs!.search(context, body));
  }
  async apply(task: RecoveryStoredTask, body: Record<string, unknown>) {
    this.requireLiveTask(task);
    if (task.status !== "running" || task.phase !== "apply" || !task.plan?.approvedAt || task.level === "debug") fail(403, "环境修改需要有效的完整方案授权");
    const action = task.plan.actions.find(item => item.actionId === body.actionId);
    if (!action) fail(422, "操作不属于获批方案");
    validateRecoveryAction(action);
    const command = body.command;
    const engineOperation = body.engineOperation;
    if (command !== undefined && engineOperation !== undefined) fail(422, "一次调用只能提交一种实际执行操作");
    const actualCommand = engineOperation === undefined ? (command !== undefined ? command : action.command) : undefined;
    const actualEngine = command === undefined ? (engineOperation !== undefined ? engineOperation : action.engineOperation) : undefined;
    if (actualCommand === undefined && actualEngine === undefined) fail(422, "请提交落实获批动作的实际命令或 Engine 请求");
    let actualAction: AgentPlanAction;
    let actualRequest: Record<string, unknown>;
    if (actualEngine !== undefined) {
      if (!actualEngine || typeof actualEngine !== "object" || Array.isArray(actualEngine)
        || Object.keys(actualEngine).some(key => !["method", "path", "body", "upload", "query"].includes(key))) fail(422, "Engine 请求只能包含 method、path、body、upload 或受支持的 query");
      const request = actualEngine as EngineOperation;
      BotEngineOperations.validate(task.runtimeTarget!.target.activeEngine, request, true);
      assertActionScope(action, request);
      actualAction = { ...action, type: "engine_operation", command: undefined, operation: undefined, engineOperation: request };
      actualRequest = { ...body, engineOperation: request };
    } else {
      if (task.request.target.engine === "TE") fail(422, "TE 不提供 Shell，请使用声明的 Engine 接口");
      if (typeof actualCommand !== "string" || !actualCommand.trim() || actualCommand.length > 16384 || actualCommand.includes("\0")) fail(422, "命令格式无效");
      const shellAction = { ...action, type: "container_command" as const, operationScope: action.operationScope ?? (action.engineOperation ? engineActionScope(action.engineOperation) : undefined), engineOperation: undefined, operation: undefined, command: actualCommand };
      validateRecoveryAction(shellAction);
      actualAction = shellAction;
      actualRequest = { ...body, command: actualCommand };
    }
    const current = await this.deps.targets.resolve({ environment: task.request.target.env, ownerId: task.request.target.entity_id, botId: task.request.target.bot_id, ...(task.request.target.runtime_identity ? { runtimeIdentity: task.request.target.runtime_identity } : {}) });
    if (recoveryTargetSnapshot(current).fingerprint !== task.runtimeTarget!.fingerprint) fail(409, "目标现场已变化，需上报方案不再适用");
    // Approval identifies the business action; actual transport details are audited, not equality-fenced.
    return this.tool(task, actualRequest, "apply_action", true, markDispatched => { markDispatched(); return this.runtimeTool.applyApprovedAction(this.context(task), actualAction); });
  }
  async retryMessage(task: RecoveryStoredTask, body: Record<string, unknown>) {
    this.requireLiveTask(task);
    const ownerRequest = task.ownerRequest?.status === "confirmed" && task.phase === "assess" ? task.ownerRequest : undefined;
    if (ownerRequest) {
      if (task.requiresFreshObservation) fail(409, "Owner 反馈后先读取原会话最新进展并核验条件，再决定是否续接");
      body = { ...body, owner_request_id: ownerRequest.requestId };
    }
    const prior = task.timeline.find(event => event.kind === "operation" && (event.payload.request as Record<string, unknown>)?.clientRequestId === body.clientRequestId
      && (event.payload.result as Record<string, unknown>)?.initial_message === true);
    const initial = !ownerRequest && (task.phase === "assess" || !!prior);
    if (!prior && (task.status !== "running" || (!ownerRequest && (initial ? !!task.plan : task.phase !== "apply" || !task.plan?.approvedAt)))) fail(409, "消息只能在初始判断、Owner 反馈核验或获批方案执行阶段由 Agent 决定");
    if (typeof body.message !== "string" || !body.message.trim() || body.message.length > 8000) fail(422, "重试消息格式无效");
    // Keep the same provider delivery identity across separate audited attempts.
    const deliveryId = ownerRequest ? `owner-${ownerRequest.requestId}` : String(body.clientRequestId);
    const key = initial ? task.request.delivery_key : `retry-${createHash("sha256").update(`${task.taskId}:${deliveryId}`).digest("hex").slice(0, 48)}`;
    return this.tool(task, body, "retry_message", task.level !== "debug", async markDispatched => {
      if (task.level === "debug") return { status: "not_intervened", dry_run: true, delivery_key: key, message: body.message, initial_message: initial };
      const currentTarget = await this.deps.targets.resolve({ environment: task.request.target.env, ownerId: task.request.target.entity_id, botId: task.request.target.bot_id, ...(task.request.target.runtime_identity ? { runtimeIdentity: task.request.target.runtime_identity } : {}) });
      const frozen = task.runtimeTarget!;
      let deliveryTarget: ResolvedBotTarget = frozen.target;
      if (recoveryTargetFingerprint(currentTarget) !== frozen.fingerprint) {
        const versionChanged = currentTarget.runtimeIdentity?.version !== frozen.target.runtimeIdentity?.version;
        if (!initial || task.phase !== "assess" || task.request.target.runtime_identity?.version || !versionChanged
          || recoveryTargetFingerprint(currentTarget, true) !== recoveryTargetFingerprint(frozen.target, true)) {
          fail(409, messageTargetChange(frozen.target, currentTarget));
        }
        deliveryTarget = { ...frozen.target, runtimeIdentity: currentTarget.runtimeIdentity };
      }
      const cronId = task.request.target.engine === "OC" ? cronJobId(task.request.session_key) : undefined;
      if (cronId) {
        const state = await new BotEngineOperations(this.deps.runtime).execute(task.runtimeTarget!.target, { method: "GET", path: "/api/cron/running" }, false)
          .catch((error: unknown) => {
            if (error instanceof BotRuntimeError && error.code === "target_unavailable") throw new SessionRecoveryError(410, error.code, "目标运行环境已不可用，消息未发送");
            throw new SessionRecoveryError(503, "cron_state_unavailable", "无法核实 Cron 运行状态，消息未发送；保留未知，不将读取失败解释为任务结束");
          });
        const running = (state.body as { data?: { running?: Array<{ id?: string; running_at_ms?: number }> } } | undefined)?.data?.running;
        if (state.status !== "success" || !Array.isArray(running) || running.some(job => !job || typeof job.id !== "string")) throw new SessionRecoveryError(503, "cron_state_unavailable", "无法核实 Cron 运行状态，消息未发送；保留未知，不将读取失败解释为任务结束");
        const active = running.find(job => job.id === cronId);
        if (active) {
          const faultAt = task.request.fault_at_ms;
          const later = typeof faultAt === "number" && Number.isSafeInteger(faultAt) && faultAt > 0
            && typeof active.running_at_ms === "number" && Number.isSafeInteger(active.running_at_ms) && active.running_at_ms > faultAt;
          throw new SessionRecoveryError(409, "cron_run_running", later
            ? "同一 Cron 的后续轮次正在运行，消息未发送。不能据此 wait_cron；请核实原故障轮次的剩余步骤及可投递性。"
            : "同一 Cron 正在运行，消息未发送。先核对原轮次身份；仅在确认原故障轮次仍运行时按 Skill 做有界观察。");
        }
      }
      const originalId = this.originalSessionId(task);
      let deliverySessionKey = task.request.session_key;
      if (originalId && task.request.target.engine !== "TE") {
        const original = await this.reader.read({ target: task.runtimeTarget!.target, sessionKey: task.request.session_key,
          deliveryKey: this.latestDeliveryKey(task), expectedSessionId: originalId, requireIndex: true, limit: 1 });
        if (typeof original.session_key === "string") deliverySessionKey = original.session_key;
      }
      const marker = `[会话自愈：${key}]`;
      const startedAt = this.now();
      const message = `${marker}\n${body.message}`;
      const deliveryContext = { environment: this.deps.controlPlaneEnvironment, targetEnvironment: task.request.target.env,
        taskId: task.taskId, executionId: task.execution?.executionId, botId: task.request.target.bot_id,
        ownerId: task.request.target.entity_id, deliveryKey: key, phase: task.phase };
      logRepairEvent("session-recovery", "session_recovery_message", "sending", deliveryContext);
      markDispatched();
      const receipt = await this.deps.runtime.sendMessage({ target: deliveryTarget, expectedEngine: { OC: "openclaw", CC: "claude_code", TE: "teclaw" }[task.request.target.engine] as "openclaw" | "claude_code" | "teclaw", sessionKey: deliverySessionKey,
        deliveryKey: key, messageMarker: marker, message }).catch(error => {
        const causeCode = error && typeof error === "object" ? error.cause?.code : undefined;
        const transportCode = typeof causeCode === "string" && /^[A-Z0-9_]{1,64}$/.test(causeCode) ? causeCode : undefined;
        logRepairEvent("session-recovery", "session_recovery_message", "send_failed", { ...deliveryContext,
          outcome: "failed", status: "unknown", dispatched: true, errorCode: repairLogError(error).errorCode, transportCode });
        return { status: "unknown" as const };
      });
      logRepairEvent("session-recovery", "session_recovery_message", "send_result", { ...deliveryContext,
        status: receipt.status, outcome: receipt.status, dispatched: true, elapsedMs: this.now() - startedAt });
      return { ...receipt, session_key: deliverySessionKey, delivery_key: key, message, initial_message: initial,
        started_at_ms: startedAt, finished_at_ms: this.now() };
    });
  }
  async toolGet(task: RecoveryStoredTask, id: string) {
    const call = await this.deps.audit.findToolCall(id);
    if (!call || call.taskId !== task.taskId) fail(404, "操作记录不存在");
    if (call.toolName === "session_read") {
      const { nas_evidence: _nas, ...request } = call.request as Record<string, unknown>;
      return { ...call, toolCallId: call.callId, result: call.result ? visibleSessionEvidence(call.result as Record<string, unknown>) : call.result,
        request };
    }
    return { ...call, toolCallId: call.callId };
  }
  async reconcileWrite(task: RecoveryStoredTask, body: Record<string, unknown>) {
    this.requireLiveTask(task);
    const source = await this.toolGet(task, String(body.sourceToolCallId));
    if (!source.isWrite || source.status !== "unknown" || source.stepId !== task.current!.stepId) fail(409, "只能核实当前步骤的未知写入结果");
    if (!["applied", "not_applied"].includes(String(body.outcome)) || typeof body.summary !== "string" || !body.summary.trim()
      || !Array.isArray(body.evidenceToolCallIds) || !body.evidenceToolCallIds.length) fail(422, "核实需要明确结果、依据和后续读取证据");
    for (const id of body.evidenceToolCallIds) {
      const evidence = await this.toolGet(task, String(id));
      if (evidence.isWrite || evidence.status !== "succeeded" || evidence.id <= source.id
        || evidence.executionId !== task.execution!.executionId
        || !["session_read", "trajectory_read", "runtime_inspect", "logs_search"].includes(evidence.toolName)) fail(422, "必须引用本次执行中、未知操作之后的成功读取证据");
    }
    return this.tool(task, body, "reconcile_write", false, async () => ({ sourceToolCallId: source.callId,
      outcome: body.outcome, summary: body.summary, evidenceToolCallIds: body.evidenceToolCallIds }));
  }
  async conclusion(task: RecoveryStoredTask, body: Record<string, unknown>) {
    if (task.execution?.effectRecheck) fail(403, "离线补验只接受验效回报");
    const source = await this.toolGet(task, String(body.sourceToolCallId));
    if (source.executionId !== task.execution!.executionId || !["succeeded", "failed", "unknown"].includes(source.status)) fail(409, "只能总结当前执行的终态来源");
    if (typeof body.conclusionZh !== "string" || !body.conclusionZh.trim() || body.conclusionZh.length > 1000
      || !Array.isArray(body.evidenceToolCallIds) || !body.evidenceToolCallIds.includes(source.callId)) fail(422, "结论需要来源、证据与文字判断");
    for (const id of body.evidenceToolCallIds) await this.toolGet(task, String(id));
    const current = await this.required(task.taskId);
    if (body.assessmentReview !== undefined) body = await bindAssessmentReview(current, body, id => this.toolGet(current, id));
    const existing = current.timeline.find(event => event.kind === "observation" && event.payload.sourceToolCallId === source.callId
      && event.payload.reviewWatermark === body.reviewWatermark);
    if (existing) { if (JSON.stringify(existing.payload) !== JSON.stringify(body)) fail(409, "结论不能被不同内容覆盖"); return { ok: true, reviewId: existing.event_id }; }
    const reviewId = randomUUID();
    await this.save(current, value => ({ ...value, timeline: [...value.timeline, { event_id: reviewId, at_ms: this.now(), kind: "observation", actor: "agent", summary: body.conclusionZh as string, payload: body }] }));
    return { ok: true, reviewId };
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
        const call = await this.deps.audit.findToolCall(id.slice("evidence-".length));
        if (call?.taskId === task.taskId && call.executionId === task.execution.executionId && !call.isWrite
          && call.status === "succeeded" && effectRecheckReadTools.has(call.toolName)) fresh.add(id);
      }
      await this.deps.business().finishEffectRecheck(task.taskId, task.execution.executionId, judgment, fresh);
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
      if (!task.simulation && body.decision === "wait_cron") await validateCronWaitEvidence(task, id => this.deps.audit.findToolCall(id));
      if (task.simulation) await this.deps.business().assessSimulation(task.taskId, task.version,
        { decision: body.decision, summary: body.summary, evidence_ids: body.evidence_ids, assessment_review_id: body.assessment_review_id, ...(body.knowledge === undefined ? {} : { knowledge: body.knowledge }), ...(body.message === undefined ? {} : { message: body.message }) } as RecoverySimulationAssessment, body.final_summary, source);
      else await this.deps.business().assess(task.taskId, task.version, { decision: body.decision as RecoveryAssessment["decision"], summary: body.summary as string, evidence_ids: body.evidence_ids as string[], assessment_review_id: body.assessment_review_id as string | undefined,
        ...(body.no_recovery_reason === undefined ? {} : { no_recovery_reason: body.no_recovery_reason as RecoveryAssessment["no_recovery_reason"] }),
        ...(body.self_recovery_timing === undefined ? {} : { self_recovery_timing: body.self_recovery_timing as RecoveryAssessment["self_recovery_timing"] }) }, body.final_summary, source);
    } else if (body.kind === "observation") {
      const judgment = body.judgment as RecoveryJudgment;
      if (!judgment || !["recovered", "not_recovered", "unknown"].includes(judgment.effect)
        || typeof judgment.summary !== "string" || !Array.isArray(judgment.evidence_ids)) fail(422, "效果回报格式无效");
      this.validateDeliveryResponse(task, judgment.delivery, judgment.response);
      await this.deps.business().observe(task.taskId, task.version, judgment, [], body.final_summary, source);
    } else if (body.kind === "plan") {
      const plan = body.plan as RecoveryPlan;
      if (Array.isArray(plan?.actions)) for (const action of plan.actions) {
        if (!action || typeof action !== "object") fail(422, "方案操作格式无效");
        if (task.request.target.engine === "TE" && (action.type === "container_command" || action.command !== undefined)) fail(422, "TE 不提供 Shell，需使用声明接口或在方案中说明 Owner 配合事项");
        if (task.request.target.engine === "TE" && !action.engineOperation && !action.operationScope) fail(422, "TE 方案动作必须声明 operationScope 或参考 Engine 请求");
        if (action.engineOperation) BotEngineOperations.validate(task.runtimeTarget?.target.activeEngine ?? { OC: "openclaw", CC: "claude_code", TE: "teclaw" }[task.request.target.engine] as "openclaw" | "claude_code" | "teclaw", action.engineOperation, true);
      }
      await this.deps.business().plan(task.taskId, task.version, plan, body.final_summary, source);
    }
    else if (body.kind === "apply") {
      if (typeof body.applicable !== "boolean" || typeof body.success !== "boolean" || typeof body.summary !== "string") fail(422, "执行回报格式无效");
      await this.deps.business().finishApply(task.taskId, task.version, { applicable: body.applicable, success: body.success, summary: body.summary }, body.final_summary, source);
    } else if (body.kind === "owner_handoff") {
      if (typeof body.summary !== "string" || !body.summary.trim()) fail(422, "Owner 转交需要保留完整调查说明");
      const handoff = body.handoff === undefined ? undefined : parseOwnerHandoffContent(body.handoff);
      if (body.owner_request !== undefined) {
        if (handoff?.reason === "owner_material_needed") fail(422, "补材料属于普通转交，不能同时请求权限反馈");
        if (body.effect === "recovered") fail(422, "原任务已恢复，请按正常效果流程回报；优化建议不属于 Owner 转交");
        const request = body.owner_request as { reason?: unknown; instructions?: unknown };
        if (!request || typeof request !== "object" || Array.isArray(request) || Object.keys(request).some(key => !["reason", "instructions"].includes(key))) fail(422, "Owner 续接事项格式无效");
        if (handoff && request.instructions !== undefined && request.instructions !== handoff.instructions) fail(422, "Owner 处理事项有冲突，请统一使用 handoff.instructions");
        await this.deps.business().requestOwner(task.taskId, task.version, { reason: request.reason as "permission", instructions: handoff?.instructions ?? request.instructions as string,
          summary: handoff?.summary ?? body.summary as string, ...(handoff ? { reportSummary: body.summary as string } : {}), evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId }, source);
        return { ok: true };
      }
      const hasJudgment = body.delivery !== undefined || body.response !== undefined;
      if (hasJudgment) this.validateDeliveryResponse(task, body.delivery, body.response);
      await this.deps.business().finishForOwnerHandoff(task.taskId, task.version,
        { summary: body.summary as string, ...(handoff ? { handoff } : {}), evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId,
          ...(hasJudgment ? { delivery: body.delivery as RecoveryJudgment["delivery"], response: body.response as RecoveryJudgment["response"] } : {}),
          effect: body.effect as Exclude<RecoveryJudgment["effect"], "not_intervened"> | undefined }, body.final_summary, source);
    } else if (body.kind === "blocked" && typeof body.summary === "string") {
      if (task.simulation && body.reason === "user_continued") await this.deps.business().assessSimulation(task.taskId, task.version,
        { decision: "user_continued", summary: body.summary, evidence_ids: body.evidence_ids as string[] }, body.final_summary, source);
      else if (body.reason === "user_continued") await this.deps.business().finishForUserContinuation(task.taskId, task.version,
        { summary: body.summary, evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId }, body.final_summary, source);
      else if (body.reason === "target_unavailable") await this.deps.business().finishForTargetUnavailable(task.taskId, task.version,
        { summary: body.summary, evidence_ids: body.evidence_ids as string[], executionId: task.execution!.executionId }, body.final_summary, source);
      else if (body.reason !== undefined && body.reason !== "insufficient_evidence") fail(422, "未知的结束原因。普通受阻请省略 reason；证据不足可使用 insufficient_evidence，保留当前阶段及证据缺口。user_continued 用于已核实的用户续聊，target_unavailable 需要 Provider 明确回执。按当前阶段回报，不改造业务判断以结束任务。");
      else {
        const insufficientEvidence = body.reason === "insufficient_evidence";
        if (insufficientEvidence) {
          if (task.simulation || task.level === "debug" || !["assess", "plan"].includes(task.phase)) fail(422, "证据不足收口仅适用于真实任务的 assess 或 plan；observe/verify 仍按实际效果观察");
          if (!Array.isArray(body.evidence_ids)) fail(422, "证据不足需保留已有读取回执引用，可为空数组，并在 summary 说明缺口");
          validateRecoveryEvidenceReferences(task, body.evidence_ids as string[]);
        }
        if (!task.simulation && task.level !== "debug") {
          if (task.phase === "assess" && hasAssessmentDelivery(task)) fail(422, "已有本轮消息投递记录，不能用普通 blocked 跳过效果回收。请回报 kind=assessment、decision=message 进入 observe；保留实际投递和执行事实，不重复发送。投递结果未知不代表已触达，随后按读取证据判断。");
          if (task.phase === "observe" || task.phase === "verify") fail(422, "当前阶段需要 kind=observation，分别回报触达、响应及 recovered / not_recovered / unknown 效果；原任务未恢复不等于自愈执行失败，不能用普通 blocked 代替效果判断。证据不足用 unknown，不能补造恢复或未恢复。observe 中确认未恢复将进入完整方案；verify 中确认未恢复将结束处理。");
        }
        await this.deps.business().executionFailure(task.taskId, redactPersistableText(body.summary, 8000), task.execution!.executionId, false, body.final_summary,
          insufficientEvidence ? "INSUFFICIENT_EVIDENCE" : undefined, source);
      }
    }
    else fail(422, "未知业务回报类型");
    return { ok: true };
  }
  readonly handleAisStatus: AisStatusHandler = async ({ task: row, step, report }) => {
    const task = await this.required(row.task_id);
    const owner = resolveTaskControlPlaneEnvironment(task);
    if (owner && owner !== this.deps.controlPlaneEnvironment) return { applied: false };
    if (step.step_type !== "agent_execution" || step.task_id !== task.taskId) return { applied: false };
    const recheck = typeof JSON.parse(step.ext_json ?? "{}").effectRecheckRequestId === "string";
    if ((task.status === "canceled" && !recheck) || step.status === "canceled") return { applied: false };
    const currentExecution = task.execution?.state !== "ended" && task.aisExecution?.stepId === step.step_id && task.aisExecution.aisBase.executionId === task.execution?.executionId;
    if (["succeeded", "failed"].includes(step.status)) {
      const identical = sameAgentExecutionReport(step, report);
      return { applied: identical, duplicate: identical };
    }
    if (currentExecution && report.status !== "running") {
      if (recheck) {
        if (report.errorCode === "AGENT_LEASE_EXPIRED" && task.execution?.jobId && !await this.effectResumeJobEnded(task.execution.jobId)) return { applied: false };
        await this.release(task);
      } else if (task.status === "running") {
        if (report.errorCode === "AGENT_LEASE_EXPIRED" && task.execution!.jobId) {
          const remote = await this.deps.ais.getJobStatusDetail(task.execution!.jobId);
          if (remote.status === "running" || remote.rawStatus === "notfound") return { applied: false };
        }
        const detail = redactPersistableText(report.errorMessage ?? report.summary ?? "未取得有效运行回报", 1500);
        const reason = redactPersistableText(`自愈 AIS 执行中断${task.execution!.jobId ? `（作业 ${task.execution!.jobId}）` : ""}${report.errorCode ? ` [${report.errorCode}]` : ""}：${detail}`, 2000);
        const failureCode = typeof report.errorCode === "string" && /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(report.errorCode)
          ? report.errorCode : "AIS_EXECUTION_FAILED";
        await this.deps.business().executionFailure(task.taskId, reason, task.execution!.executionId, report.retryable !== false, undefined, failureCode);
      }
      else await this.release(task);
    }
    return { applied: await this.deps.repo.updateStepStatus(step.step_id, { ...report, expectedStep: { status: step.status, output_json: step.output_json } }) };
  };
  private async tool(task: RecoveryStoredTask, body: Record<string, unknown>, name: string, write: boolean, run: (markDispatched: () => void, sessionReads: unknown[]) => Promise<unknown>) {
    if (task.execution?.effectRecheck && (write || !effectRecheckReadTools.has(name))) fail(403, "离线补验只允许读取现场");
    if (task.simulation && (write || !simulationReadTools.has(name))) fail(403, "仿真只允许受控只读调查，不允许真实干预");
    if (typeof body.clientRequestId !== "string" || !body.clientRequestId.trim() || body.clientRequestId.length > 128
      || typeof body.purpose !== "string" || !body.purpose.trim()) fail(422, "工具调用需要稳定 clientRequestId 与 purpose");
    const scope = task.authorizationScopeDigest!, execution = task.execution!;
    const ownerRequestId = name === "retry_message" && typeof body.owner_request_id === "string" ? body.owner_request_id : undefined;
    const clientRequestId = execution.effectRecheck ? `recheck-${createHash("sha256").update(JSON.stringify([execution.executionId, body.clientRequestId])).digest("hex")}` : ownerRequestId
      ? `owner-attempt-${createHash("sha256").update(JSON.stringify([ownerRequestId, execution.executionId, body.clientRequestId])).digest("hex")}`
      : body.clientRequestId;
    let sessionReads: unknown[] = [];
    const { call, created } = await this.deps.audit.createToolCall({ callId: `tc-${randomUUID()}`, taskId: task.taskId, stepId: task.current!.stepId,
      executionId: execution.executionId, authorizationScopeDigest: scope, clientRequestId,
      toolName: name, operation: String(body.operation ?? name), actionId: typeof body.actionId === "string" ? body.actionId : null,
      request: recoveryToolRequest(body), isWrite: write, toolCallLedgerGuard: (calls, locked) => {
        if (name === "runtime_inspect" && body.operation === "mcp_schema") {
          const sessionId = this.originalSessionId(task);
          sessionReads = calls.filter(prior => prior.toolName === "session_read" && prior.status === "succeeded"
            && prior.executionId === execution.executionId && sessionId
            && (prior.result as Record<string, unknown> | null)?.session_id === sessionId).map(prior => prior.result);
        }
        const config = locked.taskConfig as RecoveryStoredTask | undefined;
        if (config?.simulation && (write || !simulationReadTools.has(name))) fail(403, "仿真只允许受控只读调查，不允许真实干预");
        if (config?.execution?.effectRecheck && (write || !effectRecheckReadTools.has(name))) fail(403, "离线补验只允许读取现场");
        if (!config || (config.status === "canceled" && !config.execution?.effectRecheck) || config.execution?.executionId !== execution.executionId || config.execution.state === "ended"
          || config.execution.leaseExpiresAt <= Math.floor(this.now() / 1000)) fail(409, "执行授权已变化");
        if (name === "reconcile_write" && calls.some(item => item.toolName === "reconcile_write" && item.status === "succeeded"
          && (item.result as Record<string, unknown>)?.sourceToolCallId === body.sourceToolCallId
          && (item.result as Record<string, unknown>)?.outcome !== body.outcome)) fail(409, "已核实的写入结果不能被相反结论覆盖");
        if (write && (config.level === "debug" || config.status !== "running")) fail(403, "当前不能执行实际干预");
        const ownerResume = ownerRequestId !== undefined && config.phase === "assess"
          && config.ownerRequest?.status === "confirmed" && config.ownerRequest.requestId === ownerRequestId;
        if (ownerRequestId !== undefined && !ownerResume) fail(409, "Owner 处理事项已变化，不能继续旧指引");
        if (name === "retry_message" && config.phase === "assess") {
          if (ownerResume) {
            if (config.requiresFreshObservation) fail(409, "Owner 反馈后需先核验最新原会话");
            const prior = calls.find(item => item.toolName === "retry_message" && ownerContinuationState(ownerRequestId, item));
            if (prior) return prior;
          } else if (config.ownerRequest?.status === "confirmed") {
            fail(409, "Owner 处理事项已变化，不能继续旧指引");
          } else if (config.plan || calls.some(item => item.toolName === "retry_message"
            && item.status !== "canceled" && !(item.status === "failed" && (item.result as Record<string, unknown>)?.dispatched === false)
            && !calls.some(check => check.toolName === "reconcile_write" && check.status === "succeeded"
              && (check.result as Record<string, unknown>)?.sourceToolCallId === item.callId
              && (check.result as Record<string, unknown>)?.outcome === "not_applied"))) fail(409, "初始消息已领取，不能再次发送");
        } else if (write && (config.phase !== "apply" || !config.plan?.approvedAt)) fail(403, "当前没有方案操作授权");
        if (write && name === "apply_action" && (config.plan?.digest !== task.plan?.digest
          || !config.plan?.actions.some(action => action.actionId === body.actionId))) fail(403, "当前操作不属于有效获批方案");
        if (write && calls.some(item => item.isWrite && item.status === "unknown"
          && !calls.some(check => check.toolName === "reconcile_write" && check.status === "succeeded"
            && (check.result as Record<string, unknown>)?.sourceToolCallId === item.callId))) fail(409, "已有写操作结果未知，不能盲目重放");
      } });
    if (!created) {
      const evidenceId = ["succeeded", "failed", "unknown"].includes(call.status)
        ? await this.recordToolEvidence(task.taskId, call.callId, name, body, call.status, call.result) : undefined;
      return { toolCallId: call.callId, status: call.status, result: call.result, evidenceId };
    }
    const leaseOwner = `worker-${randomUUID()}`;
    const claimed = await this.deps.audit.claimToolCall({ callId: call.callId, executionId: execution.executionId,
      authorizationScopeDigest: scope, leaseOwner, leaseExpiresAt: Math.floor(this.now() / 1000) + 180 });
    if (!claimed) fail(409, "工具调用已被领取");
    let dispatched = false;
    let result: unknown, status: "succeeded" | "failed" | "unknown" = "succeeded";
    let failure: ReturnType<typeof repairLogError> | undefined;
    try {
      const current = await this.required(task.taskId);
      if ((current.status === "canceled" && !current.execution?.effectRecheck) || current.execution?.executionId !== execution.executionId || current.execution.state === "ended") fail(409, "执行授权已变化");
      result = recoveryToolResult(name, await withRecoveryHttpLogging(task, this.deps.controlPlaneEnvironment, call.callId,
        () => run(() => { dispatched = true; }, sessionReads)));
      if ((result as Record<string, unknown>)?.status === "failed") status = "failed";
      else if ((result as Record<string, unknown>)?.status === "unknown") status = "unknown";
    } catch (error) {
      failure = repairLogError(error);
      status = write && dispatched ? "unknown" : "failed";
      result = { dispatched, error: error instanceof SessionRecoveryError || error instanceof BotRuntimeError || error instanceof AgentToolError ? { code: error.code, message: redactPersistableText(error.message, 1000) }
        : { code: "controlled_operation_unconfirmed", message: "受控操作未确认，需核对现场与审计" } };
    }
    // This server-generated ID links the receipt to the confirmed Owner request.
    result = { ...result as Record<string, unknown>, ...(ownerRequestId ? { owner_request_id: ownerRequestId } : {}), recorded_at_ms: this.now() };
    try {
      await this.deps.audit.completeToolCall({ callId: call.callId, executionId: execution.executionId, authorizationScopeDigest: scope,
        status, leaseOwner, result });
    } catch (error) {
      logRepairEvent("session-recovery", "session_recovery_tool", "receipt_failed", { environment: this.deps.controlPlaneEnvironment,
        taskId: task.taskId, executionId: execution.executionId, toolCallId: call.callId, operation: name, outcome: status,
        ...repairLogError(error) });
      const current = await this.required(task.taskId), settled = await this.deps.audit.findToolCall(call.callId);
      if (current.status !== "canceled" || !settled || ["pending", "executing"].includes(settled.status)) throw error;
      return { toolCallId: settled.callId, status: settled.status, result: settled.result };
    }
    if (write || status !== "succeeded") logRepairEvent("session-recovery", "session_recovery_tool", "tool_settled", {
      environment: this.deps.controlPlaneEnvironment, taskId: task.taskId, executionId: execution.executionId,
      toolCallId: call.callId, operation: name, phase: task.phase, outcome: status, ...failure });
    if (name === "reconcile_write" && status === "succeeded") {
      const reconciled = result as { sourceToolCallId: string; outcome: string };
      logRepairEvent("session-recovery", "session_recovery_tool", "write_reconciled", {
        environment: this.deps.controlPlaneEnvironment, taskId: task.taskId, executionId: task.execution?.executionId,
        toolCallId: reconciled.sourceToolCallId, requestId: call.callId, operation: name, outcome: reconciled.outcome });
    }
    const evidenceId = await this.recordToolEvidence(task.taskId, call.callId, name, body, status, result);
    return { toolCallId: call.callId, status, result, evidenceId };
  }
  private async recordToolEvidence(taskId: string, callId: string, name: string, body: Record<string, unknown>, status: string, result: unknown) {
    const current = await this.required(taskId), evidenceId = `evidence-${callId}`;
    const receipt = result as Record<string, unknown>;
    const initialDelivery = name === "retry_message" && receipt.initial_message === true && receipt.dry_run !== true
      ? recoveryResult(current.request, receipt as unknown as Parameters<typeof recoveryResult>[1], Number(receipt.started_at_ms), Number(receipt.finished_at_ms)) : undefined;
    // Tool requests, results and evidence are projected from the existing audit ledger.
    const latestInitial = [...current.timeline].reverse().find(event => event.kind === "operation" && (event.payload.result as Record<string, unknown>)?.initial_message === true);
    if (initialDelivery && latestInitial?.payload.tool_call_id === callId && JSON.stringify(initialDelivery) !== JSON.stringify(current.delivery)) await this.save(current, value => ({ ...value,
      delivery: initialDelivery, observationDeadlineAt: initialDelivery.delivery.finished_at_ms + this.deps.observationMs }));
    if (name === "retry_message" && receipt.dry_run !== true) {
      try { this.deps.actionNotifier?.after({ taskId, eventId: callId, kind: "message" }); }
      catch (error) {
        logRepairEvent("session-recovery", "session_recovery_notification", "hook_failed", { environment: this.deps.controlPlaneEnvironment,
          taskId, toolCallId: callId, operation: "message", ...repairLogError(error) });
      }
    }
    return evidenceId;
  }
  private context(task: RecoveryStoredTask, target = task.runtimeTarget!.target): AgentToolContext {
    return { taskId: task.taskId,
      issue: { traceId: null, relatedTaskId: null, errorText: null,
        timeRange: { from: Math.floor(this.now() / 1000) - 86400, to: Math.floor(this.now() / 1000) } },
      target };
  }
  private requireLiveTask(task: RecoveryStoredTask): void {
    if (task.execution?.effectRecheck) fail(403, "离线补验只允许读取现场");
    if (task.simulation) fail(403, "仿真不允许实际干预或核实真实写入");
  }
  private logicalTarget(task: RecoveryStoredTask): BotTarget {
    return { environment: task.request.target.env, ownerId: task.request.target.entity_id, botId: task.request.target.bot_id,
      ...(task.request.target.runtime_identity ? { runtimeIdentity: task.request.target.runtime_identity } : {}) };
  }
  private async currentTarget(task: RecoveryStoredTask) {
    return recoveryTargetSnapshot(await this.deps.targets.resolve(this.logicalTarget(task))).target;
  }
  private async historicalSessionTarget(task: RecoveryStoredTask) {
    const target = await this.currentTarget(task);
    const engine = { OC: 'openclaw', CC: 'claude_code', TE: 'teclaw' }[task.request.target.engine];
    if (target.activeEngine !== engine) fail(409, '当前引擎已变化，不能用于读取原会话');
    return target;
  }
  private recordAfterCutoff(timestamp: unknown, cutoffAtMs: number): boolean {
    const at = typeof timestamp === "number" ? timestamp : typeof timestamp === "string" ? Date.parse(timestamp) : NaN;
    return Number.isFinite(at) && at > cutoffAtMs;
  }
  private validateDeliveryResponse(task: RecoveryStoredTask, delivery: unknown, response: unknown): void {
    if (!["confirmed", "unconfirmed"].includes(delivery as string) || !["acted", "replied", "none", "unknown"].includes(response as string)) fail(422, "效果回报格式无效");
    if (delivery === "confirmed" && !task.timeline.some(event => event.kind === "operation" && (event.payload.result as Record<string, unknown>)?.delivery_confirmed === true && (event.payload.result as Record<string, unknown>)?.delivery_key === this.latestDeliveryKey(task))) fail(422, "触达确认必须来自受控会话或轨迹读取核实的本次实际用户消息");
    if (["acted", "replied"].includes(response as string) && delivery !== "confirmed") fail(422, "响应指 Bot 对本次自愈消息的回复或采纳，acted/replied 需要先核实本次触达。本次未发消息时用 response=none；关联证据不足时用 unknown。Bot 自行执行或回应用户不等于响应自愈指引，effect 仍按实际业务证据判断，不重复发送消息。");
  }
  private latestDeliveryKey(task: RecoveryStoredTask): string {
    const event = [...task.timeline].reverse().find(item => item.kind === "operation" && typeof (item.payload.result as Record<string, unknown>)?.delivery_key === "string");
    return event ? String((event.payload.result as Record<string, unknown>).delivery_key) : task.request.delivery_key;
  }
  private originalSessionId(task: RecoveryStoredTask): string | undefined {
    return originalRecoverySessionId(task);
  }
  private async required(id: string, forBootstrap = false) {
    const task = await this.deps.tasks.find(id, { forBootstrap });
    if (!task) fail(404, "自愈任务不存在"); return task;
  }
  private async save(task: RecoveryStoredTask, change: (value: RecoveryStoredTask) => RecoveryStoredTask, executionId?: string) {
    for (let attempt = 0; attempt < 5; attempt++) {
      if (executionId && task.execution?.executionId !== executionId) return task;
      const saved = await this.deps.tasks.update(task.taskId, task.version, value => {
        if (executionId && value.execution?.executionId !== executionId) fail(409, "旧执行不能更新新执行");
        return { ...change(value), version: value.version + 1 };
      });
      if (saved) return saved;
      task = await this.required(task.taskId);
    }
    fail(409, "任务并发更新，请重试");
  }
  private event(kind: "operation" | "execution", summary: string, payload: Record<string, unknown>) {
    return { event_id: randomUUID(), at_ms: this.now(), kind, actor: "service" as const, summary, payload };
  }
}
