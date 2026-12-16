import { validateRepairGoals } from "../repair-v2/outcomes.js";
import { repairTaskId } from "../repair-v2/intake.js";
import { validateAssessmentReviewReference } from "./assessment-review.js";
import { recoveryMaintenanceNeedsDetails, readRecoveryMaintenancePolicy } from "./task-maintenance.js";
import { changeRecoveryTask } from "./task-mutation.js";
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from "../common/task-control-plane.js";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import { BotRuntimeError } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { AgentRuntimeTargetSnapshot } from "../common/agent-tools/contracts.js";
import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import { createHash, randomUUID } from "node:crypto";
import { RecoveryResultDelivery } from "./result-delivery.js";
import { SessionRecoveryError } from "./errors.js";
import { sameRecoveryCreation } from "./task-identity.js";
import { cronJobId } from "./session-identity.js";
import { effectResumeAction, effectResumeDispatchExpired, recoveryEffectWait } from "./effect-resume.js";
import { definitiveEffect, recheckError, recheckUnavailable, validateEffectRecheckJudgment } from "./effect-recheck.js";
import { recoveryMessagePending } from "./result.js";
import { noRecoveryClassification, parseOwnerHandoffContent, parseRequest, validateNoInterventionRead, validateNoRecoveryClassification } from "./validation.js";
import { confirmOwnerRequest, hasAssessmentDelivery, requestOwnerCooperation, validateOwnerHandoffEvidence } from "./owner-cooperation.js";
import { RecoveryOwnerCards } from "./owner-cards.js";
import { expireOwnerWait, ownerWaitExpired } from "./owner-expiry.js";
import type { RecoveryHandbookConfigStore } from "./handbook.js";
import { recoveryExecutionConfiguration } from "./bot-configuration.js";
import type { BotDiagnosisRecoveryConfigStore } from "../../monitoring/bot-config-contracts.js";
import { parseRecoverySimulationBatch, simulationReadTools, validateSimulationKnowledge, type RecoverySimulation, type RecoverySimulationAssessment } from "./simulation.js";
import { closeRecoveryForInsufficientEvidence, decideRecoveryPlan, validateRecoveryEvidenceReferences, observeRecovery, recoveryTaskResult, resumeRecoveryObservation, submitRecoveryPlan, terminateRecoveryTask } from "./task-state.js";
import type { RecoveryActionNotifier, RecoveryActor, RecoveryAcknowledgment, RecoveryExecutionView, RecoveryRequest, RecoveryResult, RecoveryTaskView, RecoveryTermination, SessionRecoveryTaskApi } from "./contracts.js";
import type { RecoveryAssessment, RecoveryEffectRecheckAck, RecoveryEvidence, RecoveryJudgment, RecoveryLevel, RecoveryPlan, RecoveryTaskResult, RecoveryTimelineEvent, RecoveryStoredTask, RecoveryTaskStore, RecoveryOwnerHandoffContent, RecoveryEffectResumeConfig, RecoveryMaintenanceTask, RecoveryReportSource, RecoveryTaskMutationContext, RecoveryTaskCommitCheck } from "./task-contracts.js";
const EXECUTION_RETRY_DELAYS_MS = [20000, 60000] as const;
const CRON_WAIT_MS = 5 * 60 * 1000;
import type { RecoveryAgentExecutor, RecoveryTaskNotifier, RecoveryTaskReporter } from './task-ports.js';
export type { RecoveryAgentExecutor, RecoveryTaskNotifier, RecoveryTaskReporter } from './task-ports.js';

import { parseRecoveryTaskListQuery, type RecoveryTaskListTarget } from './task-list.js';

/** Owns the self-healing workflow; execution and controlled tools are injected. */
export class SessionRecoveryTaskService implements SessionRecoveryTaskApi {
  private readonly now: () => number;
  private readonly resultDelivery: RecoveryResultDelivery;
  private readonly ownerCards: RecoveryOwnerCards;
  private readonly effectStarts = new Set<string>();
  constructor(private readonly deps: {
    controlPlaneEnvironment: AgentControlPlaneEnvironment;
    tasks: RecoveryTaskStore;
    agent: RecoveryAgentExecutor;
    notifier: RecoveryTaskNotifier;
    actionNotifier?: RecoveryActionNotifier;
    reporter: RecoveryTaskReporter;
    observationMs: number;
    now?: () => number;
    resolveTarget?: (request: RecoveryRequest) => Promise<AgentRuntimeTargetSnapshot>;
    authorizeCreation?: (request: RecoveryRequest) => Promise<void>;
    handbookConfig?: RecoveryHandbookConfigStore;
    botConfigurations?: BotDiagnosisRecoveryConfigStore;
    canReadAsBotCollaborator?: (userId: string, target: RecoveryRequest["target"]) => Promise<boolean>;
    resolveSpaceTaskTargets?: (userId: string, spaceId: string) => Promise<readonly RecoveryTaskListTarget[]>;
    resolveBotName?: (target: RecoveryRequest["target"]) => Promise<string | undefined>;
  }) {
    this.now = deps.now ?? Date.now;
    this.ownerCards = new RecoveryOwnerCards({ tasks: deps.tasks, notifier: deps.notifier, now: this.now,
      controlPlaneEnvironment: deps.controlPlaneEnvironment, afterSent: (task, event) => this.notifyGroup(task, "owner_card_sent", event) });
    this.resultDelivery = new RecoveryResultDelivery({ reporter: deps.reporter, tasks: deps.tasks,
      environment: deps.controlPlaneEnvironment, now: this.now });
  }

  async create(raw: unknown, actor: RecoveryActor, signal?: AbortSignal): Promise<RecoveryAcknowledgment & { task_id: string }> {
    const request = parseRequest(raw);
    const level = request.execution_level ?? "approval";
    const creationLogContext: Pick<RecoveryStoredTask, "teamKey" | "quotaPool"> = {};
    try { return await this.createTask(request, actor, level, undefined, signal, creationLogContext); }
    catch (error) {
      if (!(error instanceof SessionRecoveryError && ['recovery_quota_busy', 'recovery_creation_canceled'].includes(error.code))
        && (!(error instanceof SessionRecoveryError || error instanceof BotRuntimeError) || error.status >= 500)) {
        logRepairEvent("session-recovery", "session_recovery_task", level === "debug" ? "creation_failed" : "CREATE_FAILED", {
          environment: this.deps.controlPlaneEnvironment, eventId: request.event_id, botId: request.target.bot_id,
          ownerId: request.target.entity_id, teamKey: creationLogContext.teamKey, pool: creationLogContext.quotaPool ?? "unknown",
          targetEnvironment: request.target.env, phase: "create", outcome: "failed", ...(level !== "debug" ? { count: 1 } : {}),
          ...repairLogError(error) });
      }
      throw error;
    }
  }

  async createSimulations(raw: unknown, actor: RecoveryActor, signal?: AbortSignal) {
    const batch = parseRecoverySimulationBatch(raw, this.now());
    // Validate all identities before the first persistent write or AIS launch.
    if (batch.cases.some(item => !actor.isAdmin && item.request.target.entity_id !== actor.userId)) this.fail(403, "无权仿真其他目标");
    const items: Array<RecoveryAcknowledgment & { task_id: string }> = [];
    for (const item of batch.cases) {
      const task = await this.createTask(item.request, actor, "debug", item.simulation, signal);
      items.push(task);
    }
    return { batch_id: batch.batch_id, items };
  }

  submitTicket(request: import("../repair-v2/ticket.js").TicketRequest, signal: AbortSignal, expectedTarget?: string) {
    return this.createTask(request, { userId: "repair-service", isAdmin: true }, "approval", undefined, signal, {}, expectedTarget);
  }

  private async createTask(request: RecoveryRequest, actor: RecoveryActor, level: RecoveryLevel, simulation?: RecoverySimulation, signal?: AbortSignal,
    creationLogContext: Pick<RecoveryStoredTask, "teamKey" | "quotaPool"> = {}, expectedTarget?: string): Promise<RecoveryAcknowledgment & { task_id: string }> {
    if (actor.userId !== request.target.entity_id && !actor.isAdmin) this.fail(403, "无权发起目标自愈");
    const taskId = request.ticket ? repairTaskId(request.event_id) : `SR-${createHash("sha256").update(JSON.stringify(simulation
      ? ["simulation", simulation.batchId, request.event_id, request.delivery_key] : [request.event_id, request.delivery_key])).digest("hex").slice(0, 48)}`;
    const existing = await this.findDuplicate(taskId);
    if (existing) {
      if (!sameRecoveryCreation(existing, { request, simulation })) this.fail(409, "同一投递标识的请求内容不一致");
      return { event_id: request.event_id, delivery_key: request.delivery_key, status: "accepted", task_id: taskId };
    }
    if (level !== 'debug' && !simulation) await this.deps.authorizeCreation?.(request);
    const { handbook, modelApiKeyRef, teamKey, quotaPool } = await recoveryExecutionConfiguration(request, this.deps.handbookConfig, this.deps.botConfigurations);
    Object.assign(creationLogContext, { teamKey, quotaPool });
    const task: RecoveryStoredTask = { schemaVersion: "session-recovery-task/v1", taskId, request, level, modelApiKeyRef, teamKey, quotaPool, controlPlaneEnvironment: this.deps.controlPlaneEnvironment,
      status: "running", phase: "assess", version: 1, shared: false, observationDeadlineAt: null, ownerDeadlineAt: null,
      ...(simulation ? { simulation, authorizationScopeDigest: createHash("sha256").update(JSON.stringify({ simulation: simulation.inputDigest, taskId })).digest("hex"), current: { stepId: `${taskId}-1` } } : {}),
      plan: null, judgment: null, evidence: [], timeline: [this.event("created", "service", request.ticket ? "收到运行时修复派单" : "收到诊断并创建自愈任务", { request, handbook, initial_intervention: "agent" }),
        ...(level === "debug" && !simulation ? [this.event("message", "service", "Debug：仅记录干预策略，不实际发送", { initial_intervention: "agent" })] : [])] };
    const prepare = async () => {
      const runtimeTarget = simulation ? undefined : await this.deps.resolveTarget?.(request);
      if (expectedTarget && runtimeTarget?.fingerprint !== expectedTarget) this.fail(409, "修复目标已变化");
      if (runtimeTarget) Object.assign(task, { runtimeTarget, current: { stepId: `${taskId}-1` },
        authorizationScopeDigest: createHash("sha256").update(JSON.stringify({ target: request.target, level })).digest("hex") });
    };
    if (this.deps.tasks.createPrepared) {
      const created = await this.deps.tasks.createPrepared(task, `${taskId}-1`, prepare, signal);
      if (!created) return { event_id: request.event_id, delivery_key: request.delivery_key, status: "accepted", task_id: taskId };
    } else {
      await prepare();
      try { await this.deps.tasks.create(task, `${taskId}-1`); }
      catch (error) {
        const raced = await this.findDuplicate(taskId);
        if (!raced) throw error;
        if (!sameRecoveryCreation(raced, { request, simulation })) this.fail(409, "同一投递标识的请求内容不一致");
        return { event_id: request.event_id, delivery_key: request.delivery_key, status: "accepted", task_id: taskId };
      }
    }
    logRepairEvent("session-recovery", task.request.ticket ? "repair_v2_task" : "session_recovery_task", "created", { environment: this.deps.controlPlaneEnvironment,
      taskId, eventId: request.event_id, botId: request.target.bot_id, targetEnvironment: request.target.env,
      ownerId: request.target.entity_id, teamKey: task.teamKey, pool: task.quotaPool,
      phase: task.phase, status: task.status, count: 1 });
    setImmediate(() => {
      void this.start(task).catch(error => {
        logRepairEvent("session-recovery", task.request.ticket ? "repair_v2_task" : "session_recovery_task", "startup_result_failed", { environment: this.deps.controlPlaneEnvironment,
          taskId, eventId: request.event_id, ...repairLogError(error) });
      });
    });
    return { event_id: request.event_id, delivery_key: request.delivery_key, status: "accepted", task_id: taskId };
  }

  private findDuplicate(taskId: string) {
    return this.deps.tasks.findForDedup ? this.deps.tasks.findForDedup(taskId) : this.deps.tasks.find(taskId);
  }

  private async start(task: RecoveryStoredTask): Promise<void> {
    task = await this.required(task.taskId);
    if (task.status !== "running" || !this.ownsTask(task)) return;
    if (task.effectResumeSlot && task.effectResumeSlot.lastExecutionNo === undefined) {
      const policy = await this.deps.tasks.effectResumeConfig?.(this.deps.controlPlaneEnvironment) ?? null;
      if (effectResumeDispatchExpired(task, this.now(), policy) && (!task.execution || task.execution.state === "ended")) {
        await this.closeEffectWait(task, policy, true);
        return;
      }
    }
    try { await this.deps.agent.start(task); }
    catch (error) {
      logRepairEvent("session-recovery", task.request.ticket ? "repair_v2_task" : "session_recovery_task", "startup_failed", { environment: this.deps.controlPlaneEnvironment,
        taskId: task.taskId, phase: task.phase, executionId: task.execution?.executionId, ...repairLogError(error) });
      if (error instanceof SessionRecoveryError && (error.code.startsWith('recovery_schedule_') || error.code.startsWith('recovery_quota_'))) return;
      const latest = await this.required(task.taskId);
      // A stale dispatcher must not fail a replacement that another worker already owns.
      if (latest.execution?.executionId !== task.execution?.executionId || latest.executionRetry?.retryAt) throw error;
      await this.executionFailure(task.taskId, "自愈 Agent 启动失败", task.execution?.executionId, false, undefined, "AGENT_START_FAILED");
    }
  }

  async recordDelivery(taskId: string, result: RecoveryResult): Promise<void> {
    const task = await this.required(taskId);
    if (result.event_id !== task.request.event_id || result.delivery.delivery_key !== task.request.delivery_key) this.fail(409, "投递结果不属于该任务");
    if (task.delivery && JSON.stringify(task.delivery) === JSON.stringify(result)) return;
    if (task.delivery) this.fail(409, "投递结果不能被不同内容覆盖");
    await this.mutate(taskId, task.version, value => ({ ...value, delivery: result, version: value.version + 1,
      observationDeadlineAt: result.delivery.finished_at_ms + this.deps.observationMs,
      timeline: [...value.timeline, this.event("message", "service", "初始建议发送结果", { result })] }));
  }

  async assess(taskId: string, version: number, input: RecoveryAssessment, finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const task = await this.mutate(taskId, version, value => {
      if (value.simulation) this.fail(409, "仿真必须提交拟议决策");
      if (value.status !== "running" || value.phase !== "assess") this.fail(409, "当前不能提交初始判断");
      if (value.ownerRequest?.status === "confirmed" && value.requiresFreshObservation) this.fail(409, "Owner 反馈后需先读取原会话最新现场，再判断处理条件与恢复效果");
      if (!["message", "environment", "observe", "wait_cron", "no_recovery_needed"].includes(input.decision) || typeof input.summary !== "string" || !input.summary.trim()
        || input.summary.length > 8000 || containsSecret(input.summary) || !Array.isArray(input.evidence_ids) || !input.evidence_ids.length) this.fail(422, "初始判断需要决策、理由及已保存的证据");
      validateRecoveryEvidenceReferences(value, input.evidence_ids);
      validateRepairGoals(value, input);
      validateAssessmentReviewReference(value, input);
      if ((input.no_recovery_reason !== undefined || input.self_recovery_timing != null) && input.decision !== "no_recovery_needed") this.fail(422, "初评仅在 no_recovery_needed 结果中填写细分原因和恢复时段");
      const classification = validateNoRecoveryClassification(value, input.no_recovery_reason, input.evidence_ids, input.self_recovery_timing);
      if (input.decision === "no_recovery_needed") {
        if (value.interventionStatus !== "none" || recoveryMessagePending(value)) {
          this.fail(422, "已有干预、投递或审计状态未确认，不能结束为无需自愈；按现有阶段处理");
        }
        validateNoInterventionRead(value, input);
        return { ...value, ...classification, status: "completed", completionReason: "no_recovery_needed", version: value.version + 1,
          observationDeadlineAt: null, ownerDeadlineAt: null, cronWait: undefined, requiresFreshObservation: false,
          judgment: { delivery: "unconfirmed", response: "unknown", effect: value.judgment?.effect ?? "unknown",
            summary: input.summary, evidence_ids: input.evidence_ids },
          timeline: [...value.timeline, this.event("assessment", "agent", input.summary, input)] };
      }
      if (input.decision === "environment" && value.plan) this.fail(409, "本任务已有完整方案；Owner 反馈不允许重建方案，请核验原方案效果或按实际事项转交");
      if (input.decision === "wait_cron") {
        if (value.level === "debug" || value.request.target.engine !== "OC" || !cronJobId(value.request.session_key) || value.delivery) {
          this.fail(422, "wait_cron 只用于尚未发送指引的真实 OpenClaw Cron；已投递消息仍按原流程回收效果");
        }
        if (value.cronWait && this.now() >= value.cronWait.deadlineAt) this.fail(422, "Cron 观察窗口已到期；按最新证据结束或转交 Owner，不能再次等待");
        return { ...value, version: value.version + 1,
          cronWait: value.cronWait ?? { startedAt: this.now(), deadlineAt: this.now() + CRON_WAIT_MS },
          timeline: [...value.timeline, this.event("assessment", "agent", input.summary, input)] };
      }
      const ownerRequest = value.ownerRequest;
      if (input.decision === "message" && ownerRequest?.status === "confirmed") {
        if (!hasAssessmentDelivery(value)) throw new SessionRecoveryError(422, "recovery_action_required", "message 决策需要本次 Owner 反馈对应的已受理或结果未知的续接投递回执；发送前失败可用新请求号重试，已在推进请选择 observe");
      } else if (input.decision === "message" && !value.delivery && !(value.level === "debug" && value.timeline.some(event =>
        event.kind === "operation" && (event.payload.result as Record<string, unknown>)?.dry_run === true))) throw new SessionRecoveryError(422, "recovery_action_required", "message 决策需要已留存的初始消息或拟发送内容。若 retry_message 在投递前失败且无法继续，请保留受阻结论并返回 blocked；不要改写为已发送，也不要盲目重发结果未知的消息。");
      const debugFinished = value.level === "debug" && input.decision !== "environment";
      const observationPhase = value.ownerRequest?.status === "confirmed" && value.ownerRequest.resumePhase === "verify" ? "verify" as const : "observe" as const;
      return { ...value, version: value.version + 1, cronWait: undefined, phase: input.decision === "environment" ? "plan" : observationPhase,
        ...(debugFinished ? { status: "completed" as const, judgment: { delivery: "unconfirmed" as const, response: "unknown" as const, effect: "not_intervened" as const, summary: input.summary, evidence_ids: input.evidence_ids } } : {}),
        observationDeadlineAt: input.decision === "environment" ? null : value.observationDeadlineAt ?? this.now() + this.deps.observationMs,
        timeline: [...value.timeline, this.event("assessment", "agent", input.summary, input)] };
    }, finalSummary, source);
    if (task.status === "completed") await this.deps.agent.release(task);
    if (task.status === "completed") this.notifyGroup(task, "result");
  }

  async assessSimulation(taskId: string, version: number, input: RecoverySimulationAssessment, finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const task = await this.mutate(taskId, version, value => {
      if (!value.simulation || value.status !== "running" || !["assess", "plan"].includes(value.phase)) this.fail(409, "当前不能提交仿真判断");
      const reads = new Set(value.timeline.filter(event => event.kind === "operation" && event.payload.status === "succeeded")
        .map(event => event.payload.tool_call_id));
      if (!["message", "environment", "observe", "insufficient_evidence", "user_continued", "owner_handoff", "no_recovery_needed"].includes(input.decision)
        || value.phase === "plan" && !["insufficient_evidence", "user_continued", "owner_handoff"].includes(input.decision)
        || typeof input.summary !== "string" || !input.summary.trim() || input.summary.length > 8000
        || !Array.isArray(input.evidence_ids) || input.evidence_ids.some(id => !value.evidence.some(item => item.evidence_id === id && simulationReadTools.has(item.source)
          && (input.decision !== "user_continued" || ["session_read", "trajectory_read"].includes(item.source))
          && (input.decision === "insufficient_evidence" || reads.has(item.tool_call_id))))
        || input.decision !== "insufficient_evidence" && !input.evidence_ids.length
        || input.message !== undefined && (input.decision !== "message" || typeof input.message !== "string" || !input.message.trim() || input.message.length > 8000)
        || input.decision === "message" && !input.message?.trim() || !validateSimulationKnowledge(input.knowledge) || containsSecret(JSON.stringify(input))) this.fail(422, "仿真判断需要有效决策、依据及完整拟发送消息");
      validateAssessmentReviewReference(value, input);
      const planning = input.decision === "environment";
      return { ...value, version: value.version + 1, status: planning ? "running" : "completed", phase: planning ? "plan" : value.phase,
        observationDeadlineAt: null, ownerDeadlineAt: null,
        judgment: { delivery: "unconfirmed", response: "unknown", effect: "not_intervened", summary: input.summary, evidence_ids: input.evidence_ids },
        timeline: [...value.timeline, this.event("assessment", "agent", input.summary, { ...input, phase: value.phase, simulation: true })] };
    }, finalSummary, source);
    if (task.status === "completed") await this.deps.agent.release(task);
  }

  async observe(taskId: string, version: number, judgment: RecoveryJudgment, evidence: RecoveryEvidence[], finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const task = await this.mutate(taskId, version, value => {
      const stored = [...value.evidence];
      for (const item of evidence) {
        const existing = stored.find(record => record.evidence_id === item.evidence_id);
        if (existing && JSON.stringify(existing) !== JSON.stringify(item)) this.fail(409, "同一证据标识的内容不能改变");
        if (!existing) stored.push(item);
      }
      let observing = { ...value, evidence: stored };
      validateRepairGoals(observing, judgment);
      if ((judgment.no_recovery_reason !== undefined || judgment.self_recovery_timing != null) && judgment.effect !== "recovered") this.fail(422, "效果回报仅在已确认恢复且未干预时填写无需自愈细分原因和恢复时段");
      const classification = validateNoRecoveryClassification(observing, judgment.no_recovery_reason, judgment.evidence_ids, judgment.self_recovery_timing);
      const classifiedJudgment = classification ? { ...judgment, no_recovery_reason: classification.noRecoveryReason,
        self_recovery_timing: classification.selfRecoveryTiming } : judgment;
      if (value.phase === "plan" && judgment.effect === "recovered") {
        // Planning can discover recovery; keep the last message's original observation deadline.
        const message = value.timeline.findLast(event => event.kind === "operation"
          && typeof (event.payload.result as Record<string, unknown>)?.initial_message === "boolean");
        const finishedAt = message ? (message.payload.result as Record<string, unknown>).finished_at_ms : value.delivery?.delivery.finished_at_ms;
        observing = { ...observing, phase: "observe", observationDeadlineAt: value.observationDeadlineAt
          ?? (typeof finishedAt === "number" ? finishedAt + this.deps.observationMs : null) };
      }
      return { ...value, ...observeRecovery(observing, classifiedJudgment, this.now()),
        noRecoveryReason: classification?.noRecoveryReason, selfRecoveryTiming: classification?.selfRecoveryTiming,
        timeline: [...value.timeline, this.event("observation", "agent", judgment.summary, { judgment, evidence })] };
    }, finalSummary, source);
    if (["completed", "failed", "waiting_effect"].includes(task.status)) await this.deps.agent.release(task);
    if (["completed", "failed"].includes(task.status)) this.notifyGroup(task, "result");
  }

  async plan(taskId: string, version: number, plan: RecoveryPlan, finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const task = await this.mutate(taskId, version, value => ({ ...value, ...submitRecoveryPlan(value, plan, this.now()),
      timeline: [...value.timeline, this.event("plan", "agent", plan.summary, { plan })] }), finalSummary, source);
    this.notifyGroup(task, "plan");
    if (task.request.ticket && task.status === "waiting_owner") await this.notify(task, "plan", plan.summary);
    else if (task.status === "waiting_owner") this.logTask(task, "session_recovery_notification", "skipped", {
      channel: "owner_text", notificationKind: "plan", reason: "plan_notifications_paused" });
    if (task.status === "completed") await this.deps.agent.release(task);
    if (task.status === "completed") this.notifyGroup(task, "result");
  }

  async decide(taskId: string, digest: string, approved: boolean, actor: RecoveryActor, cooperationDone = false, feedback = ""): Promise<void> {
    const previous = await this.required(taskId); this.owner(previous, actor);
    const decision = previous.timeline.find(event => event.kind === "owner_decision" && event.payload.digest === digest);
    if (decision) {
      if (decision.payload.approved !== approved || decision.payload.cooperation_done !== cooperationDone || decision.payload.feedback !== feedback) this.fail(409, "方案决策不能被不同内容覆盖");
      if ((approved || previous.request.ticket && feedback.trim()) && previous.status === "running") await this.deps.agent.start(previous);
      return;
    }
    if (approved && previous.plan?.owner_cooperation.length && !cooperationDone) this.fail(422, "请先处理方案中的 Owner 配合事项");
    if (typeof feedback !== "string" || feedback.length > 4000 || containsSecret(feedback)) this.fail(422, "反馈格式无效");
    const task = await this.mutate(taskId, previous.version, (value, context) => {
      if (value.plan?.digest !== digest) this.fail(409, "方案已变化，请读取当前方案");
      const expired = expireOwnerWait(value, this.now(), context.ownerExpiryEnabled);
      return expired ?? { ...value, ...decideRecoveryPlan(value, digest, approved, this.now(), feedback),
        timeline: [...value.timeline, this.event("owner_decision", "owner", approved ? "确认方案并完成配合事项" : "拒绝方案", { digest, approved, cooperation_done: cooperationDone, feedback })] };
    }, undefined, undefined, { ownerWait: true });
    await this.rejectExpiredOwnerAction(task);
    if (approved || task.status === "running") await this.deps.agent.start(task);
    else await this.deps.agent.release(task);
    if (task.status === "failed") this.notifyGroup(task, "result");
  }

  async resume(taskId: string): Promise<void> {
    const previous = await this.required(taskId);
    if (!this.ownsTask(previous)) this.fail(409, "任务不属于当前控制面环境");
    let recheck: RecoveryStoredTask | undefined;
    const task = await this.mutate(taskId, previous.version, value => {
      if (definitiveEffect(value.judgment?.effect) && value.timeline.some(event => event.payload.effect_recheck_outcome === value.judgment?.effect)) {
        this.fail(409, "该任务的效果已补验");
      }
      recheck = value.execution?.effectRecheck && value.execution.state !== "ended" ? value : undefined;
      const next = this.resumeEffectObservation(value);
      if (!recheck) return next;
      next.execution = { ...value.execution!, state: "ended", invalidatedAt: Math.floor(this.now() / 1000) };
      next.timeline.push(this.event("execution", "service", "在线续接已接管，停止补验", { execution_id: value.execution!.executionId,
        effect_recheck_outcome: "superseded", reason: "online_task" }));
      return next;
    });
    this.logTask(task, "session_recovery_effect_resume", "resumed", { automatic: false, resumes: task.effectWait?.resumes });
    if (recheck) void this.deps.agent.cancelEffectRecheck?.(recheck).catch(error => logRepairEvent("session-recovery",
      "session_recovery_execution", "recheck_stop_failed", { taskId, ...repairLogError(error) }));
    await this.deps.agent.start(task);
  }

  private resumeEffectObservation(task: RecoveryStoredTask, automatic = false): RecoveryStoredTask {
    const wait = recoveryEffectWait(task);
    const next = resumeRecoveryObservation(task);
    if (!automatic) return { ...task, ...next, effectWait: wait, timeline: [...task.timeline, this.event("resumed", "service", "恢复原观察阶段", {})] };
    if (!wait) this.fail(409, "无法确认本次效果等待的时间");
    const resumes = wait.resumes + 1;
    return { ...task, ...next, effectWait: { ...wait, resumes },
      effectResumeSlot: { firstExecutionNo: (task.executionNo ?? 0) + 1 },
      timeline: [...task.timeline, this.event("resumed", "service", "自动续接原观察阶段", { automatic: true, attempt: resumes })] };
  }

  async startEffectRecheck(taskId: string, requestId: unknown, actor: RecoveryActor): Promise<RecoveryEffectRecheckAck> {
    if (typeof requestId !== "string" || !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId) || containsSecret(requestId)) {
      throw new SessionRecoveryError(422, "invalid_effect_recheck", "需要稳定的 request_id");
    }
    const task = await this.required(taskId);
    this.owner(task, actor);
    if (!this.ownsTask(task)) recheckError("wrong_control_plane");
    if (!this.deps.agent.startEffectRecheck) recheckError("recheck_unavailable", 503);
    return this.deps.agent.startEffectRecheck(task, requestId);
  }

  async finishEffectRecheck(taskId: string, executionId: string, judgment: RecoveryJudgment, freshEvidence: ReadonlySet<string>): Promise<void> {
    const environment = this.deps.controlPlaneEnvironment;
    for (let attempt = 0; attempt < 5; attempt++) {
      const task = await this.required(taskId);
      if (task.timeline.some(event => event.payload.execution_id === executionId && event.payload.effect_recheck_outcome)) {
        if (task.execution?.executionId === executionId) await this.deps.agent.release(task);
        return;
      }
      if (!this.ownsTask(task) || task.execution?.executionId !== executionId || !task.execution.effectRecheck
        || task.execution.state === "ended" || task.execution.leaseExpiresAt <= Math.floor(this.now() / 1000)) recheckError("recheck_execution_changed");
      const policy = await this.deps.tasks.effectResumeConfig!(environment);
      const reason = recheckUnavailable(task, policy, this.now(), executionId);
      const reported = await this.deps.tasks.latestDiagnosisEffect!(task);
      if (!reported) recheckError("diagnosis_missing");
      const superseded = reason || definitiveEffect(task.judgment?.effect) || definitiveEffect(reported.effect);
      if (!superseded) validateEffectRecheckJudgment(task, judgment, freshEvidence);
      let result: RecoveryTaskResult | undefined;
      const saved = await this.deps.tasks.update(taskId, task.version, value => {
        const publish = !superseded && definitiveEffect(judgment.effect);
        const next = { ...value, version: value.version + 1, ...(publish ? { judgment } : {}),
          execution: { ...value.execution!, state: "ended" as const, invalidatedAt: Math.floor(this.now() / 1000) } };
        next.timeline.push(this.event("execution", "agent", "只读效果补验已结束", { execution_id: executionId,
          effect_recheck_outcome: superseded ? "superseded" : judgment.effect,
          ...(superseded ? { reason: reason || "effect_already_known" } : { summary: judgment.summary, evidence_ids: judgment.evidence_ids }),
          ...(publish ? { result_version: next.version } : {}) }));
        if (publish) result = { ...recoveryTaskResult(next), result_text: judgment.summary };
        return { ...next, resultToReport: result };
      }, { environment, config: policy, recheck: { register: false, diagnosisVersion: reported.version } });
      if (saved) { if (result) this.reportResult(saved, result); return; }
    }
    recheckError("recheck_conflict");
  }

  async requestOwner(taskId: string, version: number, input: import("./task-contracts.js").RecoveryOwnerRequestInput & { executionId: string; reportSummary?: string }, source?: RecoveryReportSource): Promise<void> {
    if (input.reportSummary !== undefined && (typeof input.reportSummary !== "string" || !input.reportSummary.trim()
      || input.reportSummary.length > 8000 || containsSecret(input.reportSummary))) this.fail(422, "Owner 转交的完整调查报告无效");
    const requestId = randomUUID();
    await this.mutate(taskId, version, value => {
      if (value.execution?.executionId !== input.executionId || value.execution.state === "ended") this.fail(409, "旧执行不能提交 Owner 处理事项");
      if (value.judgment?.effect === "recovered") this.fail(422, "原任务已恢复，请按正常效果流程回报；优化建议写入完成总结，不再请求 Owner 处理");
      if (!Array.isArray(input.evidence_ids) || !input.evidence_ids.length) this.fail(422, "Owner 处理事项需要现场证据");
      validateOwnerHandoffEvidence(value, input.evidence_ids);
      const { executionId: _execution, reportSummary, ...request } = input;
      return { ...value, ...requestOwnerCooperation(value, request, requestId, this.now()),
        timeline: [...value.timeline, this.event("waiting", "agent", reportSummary ?? request.summary, { owner_request_id: requestId, phase: value.phase })] };
    }, undefined, source);
  }

  async confirmOwner(taskId: string, requestId: string, actor: RecoveryActor, feedback = ""): Promise<void> {
    const previous = await this.required(taskId); this.owner(previous, actor);
    if (!this.ownsTask(previous)) this.fail(409, "处理事项属于另一控制面环境");
    if (previous.completionReason === "owner_timeout") throw ownerWaitExpired();
    if (confirmOwnerRequest(previous, requestId, actor.userId, feedback, this.now()) === previous) {
      this.logTask(previous, "session_recovery_owner_resume", "duplicate_confirmation", { ownerRequestId: requestId, actorId: actor.userId });
      return;
    }
    let accepted = false;
    const task = await this.mutate(taskId, previous.version, (value, context) => {
      if (value.ownerRequest?.requestId !== requestId) this.fail(409, "处理事项已更新");
      const expired = expireOwnerWait(value, this.now(), context.ownerExpiryEnabled);
      if (expired) return expired;
      const confirmed = confirmOwnerRequest(value, requestId, actor.userId, feedback, this.now());
      accepted = confirmed !== value;
      return accepted ? { ...value, ...confirmed, timeline: [...value.timeline,
        this.event("owner_decision", "owner", "Owner 已反馈处理完成，等待自愈核验", { owner_request_id: requestId, feedback, phase: "assess" })] }
        : { ...value, version: value.version + 1 }; // A concurrent duplicate still respects the store CAS contract.
    }, undefined, undefined, { ownerWait: true });
    await this.rejectExpiredOwnerAction(task);
    this.logTask(task, "session_recovery_owner_resume", accepted ? "confirmation_saved" : "duplicate_confirmation", {
      ownerRequestId: requestId, actorId: actor.userId, outcome: accepted ? "accepted" : "duplicate" });
    // The durable state is the queue. Maintenance recovers a crash before this dispatch.
    if (accepted) setImmediate(() => { void this.start(previous).catch(error => logRepairEvent("session-recovery", "session_recovery_owner_resume", "dispatch_failed", { taskId, ...repairLogError(error) })); });
  }

  private async rejectExpiredOwnerAction(task: RecoveryStoredTask): Promise<void> {
    if (task.completionReason !== "owner_timeout") return;
    try { await this.deps.agent.terminate(task); }
    catch (error) { this.logTask(task, "session_recovery_maintenance", "owner_expiry_stop_pending", repairLogError(error)); }
    throw ownerWaitExpired();
  }

  async list(eventId: string, actor: RecoveryActor) {
    if (!eventId || eventId.length > 128) this.fail(422, "event_id 无效");
    const tasks = await this.deps.tasks.listForEvent(eventId, actor.userId, actor.isAdmin);
    return tasks.filter(task => this.canOperate(task, actor) || task.shared === true)
      .map(task => ({ task_id: task.taskId, status: task.status, phase: task.phase, effect: task.judgment?.effect ?? "unknown",
        ...(task.completionReason ? { completion_reason: task.completionReason } : {}) }));
  }
  async listTasks(query: Record<string, unknown>, actor: RecoveryActor) {
    if (!actor.userId) throw new SessionRecoveryError(401, 'recovery_login_required', '需要登录');
    if (!this.deps.tasks.listTasks) throw new SessionRecoveryError(503, 'recovery_not_ready', '自愈任务列表未配置');
    const parsed = parseRecoveryTaskListQuery(query);
    let targets: readonly RecoveryTaskListTarget[] | undefined;
    if (parsed.spaceId !== undefined) {
      if (!this.deps.resolveSpaceTaskTargets) throw new SessionRecoveryError(503, 'recovery_not_ready', '空间任务范围未配置');
      try { targets = await this.deps.resolveSpaceTaskTargets(actor.userId, parsed.spaceId); }
      catch (error) {
        if (error instanceof SessionRecoveryError) throw error;
        throw new SessionRecoveryError(503, 'recovery_not_ready', '空间任务范围暂不可用');
      }
    }
    const page = await this.deps.tasks.listTasks(parsed, actor.userId, targets);
    if (!targets) return page;
    const names = new Map(targets.flatMap(target => target.botName?.trim()
      ? [[JSON.stringify([target.bot_id, target.entity_id, target.env]), target.botName.trim()] as const] : []));
    return { ...page, items: page.items.map(item => {
      const botName = names.get(JSON.stringify([item.botId, item.entityId, item.env]));
      return botName ? { ...item, botName } : item;
    }) };
  }
  async detail(taskId: string, actor: RecoveryActor): Promise<RecoveryTaskView> {
    const task = await this.required(taskId);
    const canOperate = this.canOperate(task, actor);
    if (!canOperate && task.shared !== true
      && (task.simulation || !await this.deps.canReadAsBotCollaborator?.(actor.userId, task.request.target))) {
      this.fail(403, "权限不足，请联系任务 Owner 开启分享");
    }
    const { execution: _execution, authorizationScopeDigest: _scope, aisExecution: _ais, interventionStatus, interventionAuditComplete: _auditCoverage, effectWait, effectResumeSlot, trajectoryIndexReads: _indexReads, noRecoveryReadFacts: _reasonFacts, ...view } = task;
    const executions = await this.deps.agent.listExecutions(taskId);
    const botName = await this.deps.resolveBotName?.(task.request.target).catch(error => {
      logRepairEvent("session-recovery", "session_recovery_bot_name", "unavailable", { taskId, ...repairLogError(error) });
      return undefined;
    });
    const classification = view.noRecoveryReason == null ? undefined : noRecoveryClassification(view.noRecoveryReason, view.selfRecoveryTiming);
    const judgmentClassification = view.judgment?.no_recovery_reason == null ? undefined : noRecoveryClassification(view.judgment.no_recovery_reason, view.judgment.self_recovery_timing);
    return { ...view, ...classification, ...(judgmentClassification && view.judgment ? { judgment: { ...view.judgment,
      no_recovery_reason: judgmentClassification.noRecoveryReason, self_recovery_timing: judgmentClassification.selfRecoveryTiming } } : {}),
      ...(botName?.trim() ? { botName: botName.trim() } : {}), shared: task.shared === true, canOperate, canManageShare: canOperate,
      ...(canOperate ? { effectRecheckFacts: { interventionStatus, effectWait, hasResumeReservation: Boolean(effectResumeSlot),
        executionActive: Boolean(task.execution && task.execution.state !== "ended") } } : {}),
      executions, ...(task.status === "canceled" ? { termination: this.taskTermination(executions) } : {}) };
  }
  private taskTermination(executions: RecoveryExecutionView[]): RecoveryTermination {
    const latest = executions.findLast(execution => !execution.effectRecheckRequestId);
    return latest?.termination ?? { status: "stop_pending", aisJobId: latest?.jobId ?? null };
  }
  async setTaskShared(taskId: string, shared: boolean, actor: RecoveryActor): Promise<RecoveryTaskView> {
    if (typeof shared !== "boolean") this.fail(422, "shared 必须为布尔值");
    const task = await this.required(taskId); this.owner(task, actor);
    if (task.shared !== shared) await this.mutate(taskId, task.version, value => ({ ...value, shared, version: value.version + 1 }));
    return this.detail(taskId, actor);
  }

  async terminate(taskId: string, actor: RecoveryActor, reason: unknown = "用户手动停止任务"): Promise<RecoveryTaskView & { termination: RecoveryTermination }> {
    const previous = await this.required(taskId); this.owner(previous, actor);
    if (!this.ownsTask(previous)) this.fail(409, "请在任务所属的 ClawWeb 环境停止任务");
    if (typeof reason !== "string" || !reason.trim() || reason.length > 500 || containsSecret(reason)) this.fail(422, "停止原因格式无效");
    if (previous.status === "canceled" && previous.execution?.effectRecheck) {
      const view = await this.detail(taskId, actor);
      return { ...view, termination: this.taskTermination(view.executions) };
    }
    let task = previous;
    if (previous.status !== "canceled") {
      try {
        task = await this.mutate(taskId, previous.version, value => {
          return { ...value, ...terminateRecoveryTask(value),
          timeline: [...value.timeline, this.event("termination", actor.isAdmin ? "service" : "owner",
            `${actor.isAdmin ? "管理员" : "Owner"}停止本次自愈：${reason.trim()}`, { actor_id: actor.userId, actor_role: actor.isAdmin ? "admin" : "owner",
              reason: reason.trim(), phase: value.phase, execution_id: value.execution?.executionId })] }; });
        this.notifyGroup(task, "result");
      } catch (error) {
        if (!(error instanceof SessionRecoveryError) || error.status !== 409) throw error;
        task = await this.required(taskId);
        if (task.status !== "canceled") throw error;
      }
    }
    const termination = await this.deps.agent.terminate(task);
    return { ...await this.detail(taskId, actor), termination };
  }

  async annotate(taskId: string, actor: RecoveryActor, input: {
    layer: "delivery" | "response" | "effect"; correct: boolean | null; reason: string; evidence_ids: string[];
  }): Promise<void> {
    const task = await this.required(taskId); this.owner(task, actor);
    if (!input || typeof input !== "object" || !["delivery", "response", "effect"].includes(input.layer)
      || (input.correct !== true && input.correct !== false && input.correct !== null)
      || typeof input.reason !== "string" || !input.reason.trim() || input.reason.length > 4000
      || !Array.isArray(input.evidence_ids) || input.evidence_ids.some(id => !task.evidence.some(item => item.evidence_id === id))) {
      this.fail(422, "标注需要判断层次、结论、理由及已留存的证据引用");
    }
    await this.mutate(taskId, task.version, value => ({ ...value, version: value.version + 1,
      timeline: [...value.timeline, this.event("annotation", "owner", "人工标注", { ...input, reviewer_id: actor.userId })] }));
  }
  async finishApply(taskId: string, version: number, input: { applicable: boolean; success: boolean; summary: string }, finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const task = await this.mutate(taskId, version, value => {
      if (value.status !== "running" || value.phase !== "apply" || !value.plan?.approvedAt) this.fail(409, "当前没有获批执行方案");
      const failed = !input.applicable || !input.success;
      return { ...value, version: value.version + 1, status: failed ? "failed" : "running", phase: failed ? "apply" : "verify",
        observationDeadlineAt: failed ? null : this.now() + this.deps.observationMs,
        judgment: failed ? this.failureJudgment(value, input.summary) : value.judgment,
        timeline: [...value.timeline, this.event("operation", "agent", input.summary, { applicable: input.applicable, success: input.success })] };
    }, finalSummary, source);
    if (task.status === "failed") await this.deps.agent.release(task);
    this.notifyGroup(task, "execution");
    if (task.status === "failed") this.notifyGroup(task, "result");
  }

  async finishForUserContinuation(taskId: string, version: number, input: { summary: string; evidence_ids: string[]; executionId: string }, finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const task = await this.mutate(taskId, version, value => {
      if (value.status !== "running" || value.execution?.executionId !== input.executionId || value.execution.state === "ended") this.fail(409, "当前不能结束自愈任务");
      if (value.ownerRequest?.status === "confirmed" && value.requiresFreshObservation) this.fail(409, "Owner 反馈后需先读取最新原会话，再判断用户续聊");
      const reads = new Set(value.timeline.filter(event => event.kind === "operation" && event.payload.status === "succeeded")
        .map(event => event.payload.raw_tool_call_id ?? event.payload.tool_call_id));
      if (typeof input.summary !== "string" || !input.summary.trim() || input.summary.length > 8000
        || containsSecret(input.summary) || !Array.isArray(input.evidence_ids) || !input.evidence_ids.length
        || input.evidence_ids.some(id => !value.evidence.some(item => item.evidence_id === id
          && ["session_read", "trajectory_read"].includes(item.source) && reads.has(item.tool_call_id)))) this.fail(422, "用户续聊让路需要已保存的原会话或轨迹读取证据");
      return { ...value, status: "completed", completionReason: "user_continued", version: value.version + 1,
        observationDeadlineAt: null, ownerDeadlineAt: null, requiresFreshObservation: false,
        ...(value.executionRetry ? { executionRetry: { ...value.executionRetry, retryAt: 0 } } : {}),
        judgment: { delivery: value.judgment?.delivery ?? "unconfirmed", response: value.judgment?.response ?? "unknown",
          effect: value.judgment?.effect ?? "unknown", summary: input.summary,
          evidence_ids: [...new Set([...(value.judgment?.evidence_ids ?? []), ...input.evidence_ids])] },
        timeline: [...value.timeline, this.event("termination", "agent", input.summary,
          { completion_reason: "user_continued", evidence_ids: input.evidence_ids })] };
    }, finalSummary, source);
    await this.deps.agent.release(task);
    this.notifyGroup(task, "result");
  }

  async finishForOwnerHandoff(taskId: string, version: number, input: { summary: string; handoff?: RecoveryOwnerHandoffContent; evidence_ids: string[]; executionId: string; effect?: Exclude<RecoveryJudgment["effect"], "not_intervened">; delivery?: RecoveryJudgment["delivery"]; response?: RecoveryJudgment["response"] }, finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const handoff = input.handoff === undefined ? undefined : parseOwnerHandoffContent(input.handoff);
    const task = await this.mutate(taskId, version, value => {
      if (value.simulation || value.level === "debug" || value.status !== "running" || value.execution?.executionId !== input.executionId
        || value.execution.state === "ended" || value.phase === "apply") this.fail(409, "当前不能转交 Owner 处理");
      if (value.ownerRequest?.status === "confirmed" && value.requiresFreshObservation) this.fail(409, "Owner 反馈后需先读取最新现场，再决定转交及恢复效果");
      if (typeof input.summary !== "string" || !input.summary.trim() || input.summary.length > 8000 || containsSecret(input.summary)
        || !Array.isArray(input.evidence_ids) || !input.evidence_ids.length) this.fail(422, "Owner 转交需要已核实原因、Owner 处理指引及现场证据");
      if (input.effect !== undefined && !["recovered", "not_recovered", "unknown"].includes(input.effect)) this.fail(422, "Owner 转交效果仅接受 recovered / not_recovered / unknown，按原任务实际执行证据判断");
      const effect = input.effect ?? value.judgment?.effect ?? "unknown";
      if (effect === "recovered" || value.judgment?.effect === "recovered") this.fail(422, "原任务已恢复，不能以 owner_handoff 结束；assess 回报 decision=observe，plan 回报 observation，其他阶段按正常效果流程回报，优化建议写入完成总结");
      if (value.phase === "assess" && hasAssessmentDelivery(value)) this.fail(422, "已有本轮消息投递记录，不能转交结束并跳过效果回收；请回报 assessment、decision=message 进入 observe，不重复发送");
      validateOwnerHandoffEvidence(value, input.evidence_ids);
      return { ...value, status: "completed", completionReason: "owner_handoff", version: value.version + 1,
        observationDeadlineAt: null, ownerDeadlineAt: null, requiresFreshObservation: false,
        ...(value.executionRetry ? { executionRetry: { ...value.executionRetry, retryAt: 0 } } : {}),
        judgment: { delivery: input.delivery ?? value.judgment?.delivery ?? "unconfirmed", response: input.response ?? value.judgment?.response ?? "unknown",
          effect, summary: input.summary, evidence_ids: input.evidence_ids },
        timeline: [...value.timeline, this.event("termination", "agent", input.summary,
          { completion_reason: "owner_handoff", evidence_ids: input.evidence_ids, phase: value.phase, ...(handoff ? { handoff } : {}) })] };
    }, finalSummary, source);
    if (handoff?.reason === "owner_material_needed") await this.notify(task, "result", input.summary, handoff);
    else this.logTask(task, "session_recovery_notification", "skipped", { channel: "owner_card", notificationKind: "result",
      handoffReason: handoff?.reason, reason: "handoff_not_material_needed" });
    await this.deps.agent.release(task);
    this.notifyGroup(await this.required(taskId), "result");
  }

  async finishForTargetUnavailable(taskId: string, version: number, input: { summary: string; evidence_ids: string[]; executionId: string }, finalSummary?: unknown, source?: RecoveryReportSource): Promise<void> {
    const task = await this.mutate(taskId, version, value => {
      if (value.simulation || value.status !== "running" || value.execution?.executionId !== input.executionId || value.execution.state === "ended") this.fail(409, "当前不能结束自愈任务");
      if (typeof input.summary !== "string" || !input.summary.trim() || input.summary.length > 8000 || containsSecret(input.summary)
        || !Array.isArray(input.evidence_ids) || !input.evidence_ids.length) this.fail(422, "目标不可用需要原因和受控工具证据");
      validateRecoveryEvidenceReferences(value, input.evidence_ids);
      const confirmed = value.evidence.some(item => input.evidence_ids.includes(item.evidence_id)
        && ["session_read", "runtime_inspect"].includes(item.source)
        && value.timeline.some(event => event.kind === "operation" && event.payload.status === "failed"
          && (event.payload.raw_tool_call_id ?? event.payload.tool_call_id) === item.tool_call_id
          && ((event.payload.result as Record<string, unknown>)?.error as Record<string, unknown>)?.code === "target_unavailable"));
      if (!confirmed) this.fail(422, "目标不可用需要 Provider 明确的 target_unavailable 回执；普通404、会话缺失和超时不证明目标已销毁");
      return { ...value, status: "completed", completionReason: "target_unavailable", version: value.version + 1,
        observationDeadlineAt: null, ownerDeadlineAt: null, requiresFreshObservation: false,
        ...(value.executionRetry ? { executionRetry: { ...value.executionRetry, retryAt: 0 } } : {}),
        judgment: { delivery: value.judgment?.delivery ?? "unconfirmed", response: value.judgment?.response ?? "unknown",
          effect: "unknown", summary: input.summary, evidence_ids: input.evidence_ids },
        timeline: [...value.timeline, this.event("termination", "agent", input.summary,
          { completion_reason: "target_unavailable", evidence_ids: input.evidence_ids })] };
    }, finalSummary, source);
    await this.deps.agent.release(task);
    this.notifyGroup(task, "result");
  }

  async executionFailure(taskId: string, reason: string, executionId?: string, retryable = false, finalSummary?: unknown, failureCode?: string, source?: RecoveryReportSource): Promise<void> {
    const previous = await this.required(taskId);
    if (!this.ownsTask(previous) || (!source && (previous.status !== "running"
      || (executionId && (previous.execution?.executionId !== executionId || previous.execution.state === "ended"))))) return;
    const task = await this.mutate(taskId, previous.version, value => {
      if (value.status !== "running") this.fail(409, "任务已离开执行阶段");
      if (executionId && (value.execution?.executionId !== executionId || value.execution.state === "ended")) this.fail(409, "旧执行已结束");
      if (failureCode === "INSUFFICIENT_EVIDENCE") return { ...value, ...closeRecoveryForInsufficientEvidence(value, reason),
        timeline: [...value.timeline, this.event("termination", "agent", reason, { completion_reason: "insufficient_evidence", execution_id: executionId })] };
      if (failureCode === "CODE_DEFECT" && value.request.ticket) return { ...value, ...closeRecoveryForInsufficientEvidence(value, reason),
        completionReason: undefined, timeline: [...value.timeline, this.event("termination", "agent", reason, { failure_code: failureCode, execution_id: executionId })] };
      const failures = (value.executionRetry?.failures ?? 0) + 1;
      const failedExecutionId = executionId ?? value.execution?.executionId;
      const delay = retryable ? EXECUTION_RETRY_DELAYS_MS[failures - 1] : undefined;
      const summary = delay !== undefined ? `${reason}；已保存进度，${delay / 1000} 秒后重试 AIS 执行（第 ${failures} 次重试）`
        : retryable ? `${reason}；AIS 执行重试次数已用尽（失败 ${failures} 次），原任务效果未确认` : reason;
      return { ...value, status: delay !== undefined ? "running" : "failed", version: value.version + 1,
        executionRetry: { failures, retryAt: delay !== undefined ? this.now() + delay : 0,
          ...(failedExecutionId ? { executionId: failedExecutionId } : {}) },
        judgment: delay !== undefined ? value.judgment : this.failureJudgment(value, summary),
        timeline: [...value.timeline, this.event("execution", "service", summary, { execution_id: executionId, retryable, failures, retry_at_ms: delay !== undefined ? this.now() + delay : null,
          ...(failureCode ? { failure_code: failureCode } : {}) })] };
    }, finalSummary, source);
    const retrying = !!task.executionRetry?.retryAt;
    logRepairEvent("session-recovery", task.request.ticket ? "repair_v2_task" : "session_recovery_task", retrying ? "retry_scheduled"
      : failureCode && task.status === "failed" && !task.simulation && task.level !== "debug" ? "EXECUTION_FAILED" : "execution_ended", {
      environment: this.deps.controlPlaneEnvironment, taskId, eventId: task.request.event_id,
      ownerId: task.request.target.entity_id, teamKey: task.teamKey, pool: task.quotaPool ?? "unknown",
      botId: task.request.target.bot_id, targetEnvironment: task.request.target.env, phase: task.phase, status: task.status,
      executionId: task.execution?.executionId, jobId: task.execution?.jobId ?? undefined, attempt: task.executionNo ?? task.executionRetry?.failures,
      ...(retrying ? { retryAtMs: task.executionRetry!.retryAt }
        : failureCode && task.status === "failed" && !task.simulation && task.level !== "debug" ? { count: 1 } : {}),
      ...(failureCode ? { errorCode: failureCode } : {}), outcome: task.status === "completed" ? "unknown" : "failed" });
    await this.deps.agent.release(task);
    if (task.status === "failed" && failureCode !== "INSUFFICIENT_EVIDENCE") this.notifyGroup(task, "result");
  }

  private failureJudgment(task: RecoveryStoredTask, summary: string): RecoveryJudgment {
    return { delivery: task.judgment?.delivery ?? "unconfirmed", response: task.judgment?.response ?? "unknown",
      effect: task.judgment?.effect === "recovered" ? "recovered" : "unknown", summary, evidence_ids: task.evidence.map(item => item.evidence_id) };
  }

  async maintenance(assertLease: () => void = () => {}): Promise<void> {
    assertLease();
    const environment = this.deps.controlPlaneEnvironment;
    const policy = await readRecoveryMaintenancePolicy(this.deps.tasks, environment);
    const config = policy.available ? policy.config : null;
    const resume: Array<RecoveryStoredTask | RecoveryMaintenanceTask> = [];
    const close: Array<RecoveryStoredTask | RecoveryMaintenanceTask> = [];
    const slots: Array<RecoveryStoredTask | RecoveryMaintenanceTask> = [];
    const pendingStarts: RecoveryStoredTask[] = [];
    const scan = await this.deps.tasks.openMaintenance?.(environment,
      jobId => this.deps.agent.effectResumeJobEnded?.(jobId) ?? Promise.resolve(false), assertLease, policy);
    const batchSize = 200;
    let cursor = "";
    for (;;) {
      assertLease();
      let batch: Array<RecoveryStoredTask | RecoveryMaintenanceTask>;
      try { batch = scan ? await scan.next() : await this.deps.tasks.listForMaintenance?.(batchSize, cursor, environment) ?? []; }
      catch (error) {
        logRepairEvent("session-recovery", "session_recovery_maintenance", "scan_failed", { environment: this.deps.controlPlaneEnvironment,
          ...repairLogError(error) });
        throw error;
      }
      assertLease();
      if (!batch.length) break;
      for (let task of batch) {
      assertLease();
      cursor = task.taskId;
      try {
        if (!this.ownsTask(task)) continue;
        if (await scan?.beforeAction(task.taskId) === false) continue;
        assertLease();
        if (task.effectResumeSlot) slots.push(task);
        if ("compact" in task && task.maintenanceKind && task.status === "waiting_owner"
          && typeof task.ownerDeadlineAt === "number" && task.ownerDeadlineAt <= this.now()) {
          const full = await this.required(task.taskId);
          assertLease();
          const expired = await this.mutate(task.taskId, full.version, (value, context) =>
            expireOwnerWait(value, this.now(), context.ownerExpiryEnabled) ?? { ...value, version: value.version + 1 },
            undefined, undefined, { ownerWait: true, assertLease });
          if (expired.completionReason === "owner_timeout") {
            assertLease(); await this.deps.agent.terminate(expired);
          }
          continue;
        }
        if (task.completionReason === "owner_timeout" && task.status === "canceled") {
          if (task.ownerCardExpiryUpdate && task.ownerCardExpiryUpdate.nextAttemptAt <= this.now()) {
            assertLease();
            await this.ownerCards.syncExpired(task.taskId, task.ownerCardExpiryUpdate.requestId, assertLease);
          }
          if ("compact" in task && task.capacityState !== "free") {
            const full = await this.required(task.taskId);
            assertLease(); await this.deps.agent.terminate(full);
          }
          continue;
        }
        if (config && task.status === "waiting_effect" && !task.effectWait) {
          // Legacy waits may only have their first/since timestamps in the phase report.
          const full = "compact" in task ? await this.required(task.taskId) : task;
          assertLease();
          task = { ...full, effectWait: recoveryEffectWait(full) };
          if (!this.ownsTask(task)) continue;
        }
        if (config) {
          const action = effectResumeAction(task, this.now(), config);
          if (action) {
            const candidates = action === "close" ? close : resume;
            candidates.push(task);
            candidates.sort((a, b) => (a.effectWait?.sinceAt ?? a.observationDeadlineAt ?? 0)
              - (b.effectWait?.sinceAt ?? b.observationDeadlineAt ?? 0) || a.taskId.localeCompare(b.taskId));
            if (candidates.length > config.concurrency * 2) candidates.pop();
          }
        }
        if (!recoveryMaintenanceNeedsDetails(task, this.now())) continue;
        if ("compact" in task) task = await this.required(task.taskId);
        assertLease();
        if (!this.ownsTask(task)) continue;
        // Persisted retry scheduling also survives a process restart between state save and release.
        if (task.status === "running" && task.executionRetry?.retryAt && task.execution?.state !== "ended") {
          // A retained retry marker must never retire a successor launched by another worker.
          if (task.executionRetry.executionId !== task.execution?.executionId) continue;
          await this.deps.agent.release(task);
          assertLease();
        }
        if (task.status === "running" && ["observe", "verify"].includes(task.phase)
          && task.observationDeadlineAt !== null && task.observationDeadlineAt <= this.now() && !task.requiresFreshObservation) {
          await this.observe(task.taskId, task.version, { delivery: task.judgment?.delivery ?? "unconfirmed", response: task.judgment?.response ?? "unknown",
            effect: task.judgment?.effect === "recovered" ? "recovered" : "unknown",
            summary: task.judgment?.effect === "recovered" ? `${task.judgment.summary}\n\n原任务已恢复；观察期限已到，触达按现有证据记录。${task.request.target.engine === "TE" ? "TE 的 AIVision 轨迹可能延迟，未确认触达不能认定消息未到达。" : ""}`
              : "本轮观察到期，保存进度并等待诊断服务继续", evidence_ids: task.judgment?.evidence_ids ?? [] }, []);
          continue;
        }
        if (task.status === "running" && (!task.execution || task.execution.state === "ended" || task.executionRetry?.retryAt)
          && (task.executionRetry?.retryAt ?? 0) <= this.now()) {
          if (task.effectResumeSlot && task.effectResumeSlot.lastExecutionNo === undefined) pendingStarts.push(task);
          else await this.start(task);
        }
      } catch (error) {
        logRepairEvent("session-recovery", "session_recovery_maintenance", "task_failed", { environment: this.deps.controlPlaneEnvironment,
          taskId: task.taskId, phase: task.phase, executionId: "compact" in task ? undefined : task.execution?.executionId, ...repairLogError(error) });
      } finally { await scan?.complete(task.taskId); }
      }
      if (!scan && batch.length < batchSize) break;
    }
    // Keep the scan and its existing startup/retry work ahead of effect resumption.
    const maintain = async (taskId: string, run: () => Promise<void>) => {
      assertLease();
      if (await scan?.beforeAction(taskId) === false) return;
      try { await this.effectMaintenance(taskId, run); } finally { await scan?.complete(taskId); }
    };
    for (const task of pendingStarts) await maintain(task.taskId, async () => this.startEffectObservation(task));
    await this.maintainEffectWait(config ?? null, slots, close, resume, assertLease,
      scan ? await scan.occupiedEffectSlots() : undefined, maintain);
  }

  private async maintainEffectWait(policy: RecoveryEffectResumeConfig | null,
    slots: Array<RecoveryStoredTask | RecoveryMaintenanceTask>,
    close: Array<RecoveryStoredTask | RecoveryMaintenanceTask>,
    resume: Array<RecoveryStoredTask | RecoveryMaintenanceTask>, assertLease: () => void, occupiedCount: number | undefined,
    maintain: (taskId: string, run: () => Promise<void>) => Promise<void>): Promise<void> {
    let occupied = occupiedCount ?? slots.length;
    for (const { taskId, effectResumeSlot } of slots) {
      assertLease();
      if (effectResumeSlot?.lastExecutionNo === undefined) continue;
      await maintain(taskId, async () => {
        if (await this.deps.tasks.settleEffectResumeSlot?.(taskId, effectResumeSlot,
          jobId => this.deps.agent.effectResumeJobEnded?.(jobId) ?? Promise.resolve(false))) occupied--;
      });
    }
    assertLease();
    if (!policy) return;
    let config: RecoveryEffectResumeConfig = policy;
    for (const candidate of close.slice(0, config.concurrency)) {
      assertLease();
      await maintain(candidate.taskId, async () => {
        const task = await this.required(candidate.taskId);
        assertLease();
        const wait = recoveryEffectWait(task);
        if (wait && this.ownsTask(task) && effectResumeAction({ ...task, effectWait: wait }, this.now(), config) === "close") await this.closeEffectWait(task, config);
      });
    }
    let remainingCloses = Math.max(0, config.concurrency - close.length);
    for (const candidate of resume) {
      assertLease();
      if (occupied >= config.concurrency) break;
      await maintain(candidate.taskId, async () => {
        const task = await this.required(candidate.taskId);
        assertLease();
        const wait = recoveryEffectWait(task);
        if (!wait || !this.ownsTask(task) || task.simulation || task.level === "debug"
          || (task.judgment && task.judgment.effect !== "unknown")) return;
        const action = effectResumeAction({ ...task, effectWait: wait }, this.now(), config);
        if (action === "close" && remainingCloses > 0) {
          await this.closeEffectWait(task, config);
          remainingCloses--;
        } else if (action === "resume" && (!task.execution || task.execution.state === "ended")) {
          const updated = await this.deps.tasks.update(task.taskId, task.version, value => {
            if (effectResumeAction({ ...value, effectWait: wait }, this.now(), config) !== "resume") {
              this.fail(409, "等待效果的续接条件已变化");
            }
            return this.resumeEffectObservation({ ...value, effectWait: wait }, true);
          }, { environment: this.deps.controlPlaneEnvironment, config });
          if (!updated) return;
          occupied++;
          this.logTask(updated, "session_recovery_effect_resume", "resumed", { automatic: true,
            resumes: updated.effectWait?.resumes, nextAtMs: wait.sinceAt + config.intervalSeconds * 1000,
            deadlineAtMs: wait.firstAt + config.windowSeconds * 1000 });
          config = { ...config, version: config.version + 1 };
          assertLease();
          this.startEffectObservation(updated);
        }
      });
    }
    assertLease();
  }

  private async closeEffectWait(task: RecoveryStoredTask, config: RecoveryEffectResumeConfig | null, expiredBeforeDispatch = false): Promise<void> {
    let closeReason: string | undefined;
    const updated = await this.mutate(task.taskId, task.version, value => {
      const wait = recoveryEffectWait(value);
      const now = this.now();
      const ready = expiredBeforeDispatch
        ? value.status === "running" && effectResumeDispatchExpired(value, now, config)
          && (!value.execution || value.execution.state === "ended")
        : wait && config && !value.effectResumeSlot && effectResumeAction({ ...value, effectWait: wait }, now, config) === "close";
      if (!ready || (value.judgment && value.judgment.effect !== "unknown")) this.fail(409, "等待效果的收口条件已变化");
      // Classify the branch that actually closed the task at the eligibility check's timestamp.
      // A reserved final round is still allowed to dispatch when resumes === maxResumes.
      closeReason = !config ? "disabled" : expiredBeforeDispatch
        ? now >= wait!.firstAt + config.windowSeconds * 1000 ? "window_expired" : "resume_limit_reached"
        : wait!.resumes >= config.maxResumes ? "resume_limit_reached"
          : now >= wait!.firstAt + config.windowSeconds * 1000 ? "window_expired" : "next_resume_outside_window";
      const reason = !config ? "自动续接已停用" : `已到自动续接的时间或次数上限（${config.windowSeconds} 秒、${config.maxResumes} 次）`;
      const summary = `${reason}，仍缺少确认恢复的证据，本次自愈已结束。`;
      const judgment: RecoveryJudgment = { delivery: "unconfirmed", response: "unknown", evidence_ids: [], ...value.judgment,
        effect: "unknown", summary: value.judgment?.summary ? `${value.judgment.summary}\n\n${summary}` : summary };
      return { ...value, status: "completed", version: value.version + 1, effectWait: wait,
        observationDeadlineAt: null, requiresFreshObservation: false, judgment,
        timeline: [...value.timeline, this.event("observation", "service", summary, { judgment })] };
    });
    this.logTask(updated, "session_recovery_effect_resume", "closed", { automatic: true,
      resumes: updated.effectWait?.resumes, effect: updated.judgment?.effect,
      reason: closeReason });
    await this.deps.agent.release(updated);
  }

  private startEffectObservation(task: RecoveryStoredTask): void {
    if (this.effectStarts.has(task.taskId)) return;
    this.effectStarts.add(task.taskId);
    // The durable reservation survives restart. AIS RPCs do not hold the next maintenance scan.
    void this.effectMaintenance(task.taskId, () => this.start(task)).finally(() => this.effectStarts.delete(task.taskId));
  }

  private async effectMaintenance(taskId: string, run: () => Promise<void>): Promise<void> {
    try { await run(); }
    catch (error) {
      if (error instanceof SessionRecoveryError && error.status === 409) return;
      logRepairEvent("session-recovery", "session_recovery_maintenance", "effect_resume_failed", {
        environment: this.deps.controlPlaneEnvironment, taskId, ...repairLogError(error),
      });
    }
  }

  private async notify(task: RecoveryStoredTask, kind: "plan" | "result", summary: string, handoff?: RecoveryOwnerHandoffContent): Promise<void> {
    if (task.simulation) return;
    // Notification completion is a timeline fact, independent of Owner approval.
    let sent = false;
    try {
      const result = await this.deps.notifier.notify({ ownerId: task.request.target.entity_id, botId: task.request.target.bot_id,
        targetEnvironment: task.request.target.env, taskId: task.taskId, sessionKey: task.request.session_key, kind, summary, ...(task.request.ticket && { repairTicket: true }),
        ...(kind === "plan" && { planDigest: task.plan?.digest }), ...(handoff ? { handoff } : {}),
        ...(kind === "result" ? { effect: task.judgment?.effect ?? "unknown" } : {}) });
      if (result === false) return;
      sent = true;
    }
    catch (error) {
      this.logTask(task, "session_recovery_notification", "failed", { operation: kind, notificationKind: kind,
        ...(kind === "result" && { channel: "owner_card" }), handoffReason: handoff?.reason,
        outcome: "failed", status: "unconfirmed", ...repairLogError(error) });
    }
    const current = await this.required(task.taskId);
    await this.mutate(task.taskId, current.version, value => ({ ...value, version: value.version + 1,
      timeline: [...value.timeline, this.event("notification", "service", sent ? "钉钉通知已发送" : "钉钉通知未确认，请在任务页面处理", { kind, sent })] }));
  }
  private notifyGroup(task: RecoveryStoredTask, kind: Parameters<RecoveryActionNotifier["after"]>[0]["kind"], source?: RecoveryTimelineEvent): void {
    if (task.simulation) return;
    const event = source ?? (kind === "result" && task.completionReason === "owner_handoff"
      ? task.timeline.findLast(item => item.kind === "termination" && item.payload.completion_reason === "owner_handoff")
      : task.timeline.at(-1));
    if (!event) return;
    try { this.deps.actionNotifier?.after({ taskId: task.taskId, eventId: event.event_id, kind }); }
    catch (error) {
      logRepairEvent("session-recovery", "session_recovery_notification", "hook_failed", { environment: this.deps.controlPlaneEnvironment,
        taskId: task.taskId, operation: kind, ...repairLogError(error) });
    }
  }

  private async mutate(taskId: string, version: number, change: (value: RecoveryStoredTask, context: RecoveryTaskMutationContext) => RecoveryStoredTask, finalSummary?: unknown, source?: RecoveryReportSource, check?: RecoveryTaskCommitCheck): Promise<RecoveryStoredTask> {
    for (let attempt = 0; attempt < 5; attempt++) {
      let previous: Pick<RecoveryStoredTask, "status" | "phase"> | undefined;
      let result: RecoveryTaskResult | undefined;
      let updated: RecoveryStoredTask | null;
      try { updated = await this.deps.tasks.update(taskId, version, (value, context) => {
        previous = { status: value.status, phase: value.phase };
        const changed = changeRecoveryTask(value, task => change(task, context), this.now(), finalSummary, source);
        result = changed.resultToReport;
        return changed;
      }, undefined, check); } catch (error) {
        if (!check || !(error instanceof SessionRecoveryError) || error.code !== "recovery_schedule_conflict") throw error;
        version = (await this.required(taskId)).version;
        continue;
      }
      if (updated) {
        if (result) this.reportResult(updated, result);
        if (updated.ownerRequest) this.ownerCards.schedule(updated);
        if (previous && (previous.status !== updated.status || previous.phase !== updated.phase)) {
          const handoff = updated.timeline.findLast(event => event.kind === "termination")?.payload.handoff as RecoveryOwnerHandoffContent | undefined;
          this.logTask(updated, updated.request.ticket ? "repair_v2_task" : "session_recovery_task", "state_changed", { status: updated.status,
            reason: updated.completionReason, effect: updated.judgment?.effect, delivery: updated.judgment?.delivery,
            response: updated.judgment?.response, interventionStatus: updated.interventionStatus,
            handoffReason: handoff?.reason, ownerRequestId: updated.ownerRequest?.requestId,
            resumes: updated.effectWait?.resumes });
        }
        return updated;
      }
      version = (await this.required(taskId)).version;
    }
    this.fail(409, "任务已变化，请读取当前版本");
  }

  /** Called only after the result snapshot and business state have committed. */
  reportResult(task: RecoveryStoredTask, result: RecoveryTaskResult): void {
    if (task.simulation || !this.ownsTask(task)) return;
    if (!task.request.ticket) this.resultDelivery.send(result);
  }
  async dispose(): Promise<void> { await this.resultDelivery.dispose(); }
  private logTask(task: RecoveryStoredTask, job: string, event: string, fields: Parameters<typeof logRepairEvent>[3] = {}): void {
    logRepairEvent("session-recovery", job, event, { environment: this.deps.controlPlaneEnvironment,
      targetEnvironment: task.request.target.env, taskId: task.taskId, eventId: task.request.event_id,
      botId: task.request.target.bot_id, ownerId: task.request.target.entity_id, teamKey: task.teamKey, pool: task.quotaPool,
      phase: task.phase, executionId: task.execution?.executionId, jobId: task.execution?.jobId ?? undefined,
      stateVersion: task.version, ...fields });
  }
  private ownsTask(task: RecoveryStoredTask | RecoveryMaintenanceTask): boolean {
    return resolveTaskControlPlaneEnvironment(task) === this.deps.controlPlaneEnvironment;
  }
  private async required(taskId: string): Promise<RecoveryStoredTask> {
    const task = await this.deps.tasks.find(taskId); if (!task) this.fail(404, "自愈任务不存在"); return task;
  }
  private owner(task: RecoveryStoredTask, actor: RecoveryActor): void {
    if (!this.canOperate(task, actor)) this.fail(403, "无权查看或操作该任务");
  }
  private canOperate(task: RecoveryStoredTask, actor: RecoveryActor): boolean {
    return task.request.target.entity_id === actor.userId || actor.isAdmin;
  }
  private event(kind: RecoveryTimelineEvent["kind"], actor: RecoveryTimelineEvent["actor"], summary: string, payload: Record<string, unknown>): RecoveryTimelineEvent {
    return { event_id: randomUUID(), at_ms: this.now(), kind, actor, summary, payload };
  }
  private fail(status: number, message: string): never { throw new SessionRecoveryError(status, "invalid_session_recovery", message); }
}
