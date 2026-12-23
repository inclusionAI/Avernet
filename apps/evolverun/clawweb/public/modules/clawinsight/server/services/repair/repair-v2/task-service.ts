import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { hasRepairDelivery } from "./outcomes.js";
import { createHash, randomUUID } from "node:crypto";
import type { BotTargetResolver } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { MonitoringRepository } from "../../../repositories/monitoring-repository.js";
import type { RuntimeRepairRepository } from "../../../repositories/repair/runtime-repair-repository.js";
import { taskFinished } from "../../../repositories/repair/task-schedule-repository.js";
import { recoveryTargetFingerprint, recoveryTargetSnapshot } from "../common/runtime-target.js";
import { RuntimeTaskError } from "../common/runtime-error.js";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import { RuntimeAgent, type RuntimeAgentDeps } from "../common/runtime-agent.js";
import type { RecoveryActor } from "../common/execution-contracts.js";
import { repairBootstrap } from "./bootstrap-context.js";
import type { RecoveryAppConfigStore } from "../common/card-configuration.js";
import { recoveryLogWindow, relatedRecovery, ticketView, type RelatedTasks } from "./ticket.js";
import { parseRepair, repairTaskId, resolveRepair, type RepairSessionLookup } from "./intake.js";
import { transition, conflict, invalid, repairReport, evidence, text } from "./task-state.js";
import type { RepairTask } from "./contracts.js";
import type { RepairNotifier } from "./notification.js";

// Full-repair (pre 2026-12) task ids: `REPAIR-${randomUUID()}` from the retired
// repair-runtime — canonical UUIDv4 (version nibble 4, variant 8/9/a/b). Seed
// and test literals like "REPAIR-OWNER" must keep the ordinary not-found path.
const LEGACY_REPAIR_TASK_ID =
  /^REPAIR-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export class RepairAgent extends RuntimeAgent<RepairTask> {
  constructor(
    deps: RuntimeAgentDeps<RepairTask, never, never>,
    private service: () => RepairTaskService,
    private peers?: RelatedTasks,
  ) {
    super(deps, {
      scope: "runtime-repair",
      type: "runtime_repair",
      failUnconfirmedDispatch: true,
      packageId: "clawevolve-repair-v2",
      path: "repairs",
      label: "任务修复",
      marker: "任务修复",
      logIssue: ({ request }, end) => ({
        traceId: request.trace_id ?? null,
        relatedTaskId: null,
        errorText: null,
        timeRange: recoveryLogWindow(request, end),
      }),
    });
  }
  async bootstrap(task: RepairTask) {
    return {
      ...repairBootstrap(task, this.executions, this.latestDeliveryKey(task), this.deps),
      ...(this.peers && (await relatedRecovery(task, this.peers))),
    };
  }
  async report(task: RepairTask, body: Record<string, unknown>) {
    if (body.phase !== task.phase) conflict("回报阶段已变化");
    if (body.kind === "release") {
      await this.release(task, true);
      return { ok: true };
    }
    if (body.kind === "observation") {
      const judgment = body.judgment as Record<string, unknown>;
      if (hasRepairDelivery(task)) this.validateDeliveryResponse(task, judgment?.delivery, judgment?.response);
      else if (judgment?.delivery !== undefined || judgment?.response !== undefined) invalid("未投递消息，无需回报触达及响应");
    }
    await this.service().report(task, body);
    return { ok: true };
  }
}

function isAllowlisted(raw: string, userId: string): boolean {
  try {
    const config = JSON.parse(raw);
    const ids: unknown = config?.user_ids;
    return (
      Array.isArray(ids) &&
      Object.keys(config).length === 1 &&
      ids.every((id) => typeof id === "string" && id.length > 0 && id === id.trim()) &&
      ids.includes(userId)
    );
  } catch {
    return false;
  }
}

export class RepairTaskService {
  private pending = new Set<Promise<void>>();
  constructor(
    private store: RuntimeRepairRepository,
    private agent: RepairAgent,
    private notifier: RepairNotifier,
    private targets: BotTargetResolver,
    private plane: "pre" | "prod",
    private monitoring: Pick<MonitoringRepository, "repairIncident">,
    private lookup: RepairSessionLookup,
    private observationMs: number,
    private config: RecoveryAppConfigStore,
  ) {}

  async submit(body: unknown, signal: AbortSignal, onCreate?: (tx: IDatabase, taskId: string) => Promise<void>) {
    const input = parseRepair(body, this.plane);
    const taskId = repairTaskId(input.key);
    if (await this.store.existing(taskId, input.inputDigest)) return { task_id: taskId };
    signal.throwIfAborted();
    const { request, live } = await resolveRepair(input, this.targets, this.monitoring, this.lookup);
    signal.throwIfAborted();
    const runtimeTarget = recoveryTargetSnapshot(live);
    const task: RepairTask = {
      taskId,
      request,
      runtimeTarget,
      controlPlaneEnvironment: this.plane,
      level: "approval",
      version: 1,
      resultVersion: 1,
      status: "running",
      phase: "assess",
      current: { stepId: taskId + "-1" },
      authorizationScopeDigest: createHash("sha256")
        .update(JSON.stringify([taskId, runtimeTarget.fingerprint, input.inputDigest]))
        .digest("hex"),
      observationDeadlineAt: null,
      ownerDeadlineAt: null,
      plan: null,
      judgment: null,
      evidence: [],
      timeline: [
        {
          event_id: randomUUID(),
          at_ms: Date.now(),
          kind: "created",
          actor: "service",
          summary: "收到任务修复派单",
          payload: { event_id: request.event_id },
        },
      ],
    };
    if (await this.store.create(task, signal, onCreate)) this.dispatch(task);
    return { task_id: taskId };
  }

  private dispatch(task: RepairTask) {
    const work = this.agent.start(task).catch((error) => {
      logRepairEvent("runtime-repair", "runtime_repair_execution", "dispatch_failed", {
        taskId: task.taskId,
        ...repairLogError(error),
      });
    });
    this.pending.add(work);
    void work.finally(() => this.pending.delete(work));
  }
  async dispose() {
    await Promise.all(this.pending);
  }

  async requireApiAccess(actor: RecoveryActor) {
    if (actor.isAdmin) return;
    const row = await this.config.findByKey("runtime_repair_api_allowlist");
    if (row?.enabled === 1 && isAllowlisted(row.config_json, actor.userId)) return;
    throw new RuntimeTaskError(403, "repair_forbidden", "没有修复接口访问权限");
  }

  private async loadTask(id: string) {
    const task = /^RR-[a-f0-9]{48}$/.test(id) ? await this.store.find(id) : null;
    if (!task) {
      // The retired full-repair flow minted `REPAIR-<uuid>` task ids. Those rows
      // still exist in ce_tasks but have no v2 view (their config is the old
      // full-repair shape), and every circulation-era ticket link points at the
      // shared /evolve/repair-runs/:id route. Answer with the explicit retired
      // classification instead of the misleading task-missing 404. Shape-based,
      // fail-closed: no store lookup, so no existence information is disclosed.
      if (LEGACY_REPAIR_TASK_ID.test(id)) {
        throw new RuntimeTaskError(410, "repair_legacy_task_gone", "该编号属于2026-12旧修复流程的历史修复任务，其详情视图已下线，不再提供查看");
      }
      throw new RuntimeTaskError(404, "repair_not_found", "修复任务不存在");
    }
    return task;
  }

  async apiResult(id: string, actor: RecoveryActor, publicBaseUrl: string) {
    const task = await this.loadTask(id);
    if (actor.userId !== task.request.target.entity_id) await this.requireApiAccess(actor);
    return ticketView(task, publicBaseUrl);
  }

  async detail(id: string, actor: RecoveryActor) {
    const task = await this.loadTask(id);
    if (actor.userId !== task.request.target.entity_id && !actor.isAdmin)
      throw new RuntimeTaskError(403, "repair_forbidden", "没有该任务的访问权限");
    return task;
  }
  private async ownerTask(id: string, actor: RecoveryActor) {
    const task = await this.detail(id, actor);
    if (actor.userId !== task.request.target.entity_id)
      throw new RuntimeTaskError(403, "repair_forbidden", "仅任务所属 Bot 的 Owner 可操作");
    return task;
  }
  private async currentTarget(task: RepairTask) {
    const target = task.request.target;
    const live = await this.targets.resolve({
      environment: target.env,
      ownerId: target.entity_id,
      botId: target.bot_id,
      runtimeIdentity: target.runtime_identity,
    });
    if (recoveryTargetFingerprint(live) !== task.runtimeTarget.fingerprint) conflict("目标实例已变化，原方案不能继续执行");
  }
  private async change(task: RepairTask, mutate: (value: RepairTask) => RepairTask) {
    const updated = await this.store.update(task.taskId, task.version, mutate);
    if (!updated) conflict("修复任务已更新，请刷新后重试");
    logRepairEvent("runtime-repair", "runtime_repair_task", "state_changed", {
      taskId: updated.taskId,
      phase: updated.phase,
      status: updated.status,
      stateVersion: updated.resultVersion,
      environment: this.plane,
    });
    return updated;
  }
  async report(task: RepairTask, body: Record<string, unknown>) {
    const updated = await this.change(task, (value) => {
      if (
        !value.execution ||
        value.execution.state === "ended" ||
        value.execution.executionId !== task.execution?.executionId ||
        value.execution.ticketDigest !== task.execution.ticketDigest ||
        value.execution.leaseExpiresAt <= Math.floor(Date.now() / 1000)
      )
        conflict("本次执行已失效");
      const next = repairReport(value, body, this.observationMs);
      if (taskFinished(next) && body.final_summary != null) next.final_summary = text(body.final_summary, 16000);
      return next;
    });
    if (updated.status === "waiting_owner") {
      const permission = updated.ownerRequest?.status === "pending";
      await this.notifier.notify(updated, permission ? "permission" : "plan", permission && updated.ownerRequest!.revision > 1);
    } else if (taskFinished(updated) || updated.status === "waiting_effect") {
      await this.agent.release(updated);
      if (
        updated.completionReason === "owner_handoff" &&
        (body.handoff as { reason?: string } | undefined)?.reason === "owner_material_needed"
      )
        await this.notifier.notify(updated, "materials");
    }
  }

  async decide(id: string, digest: string, approved: boolean, actor: RecoveryActor, cooperationDone = false, feedback = "") {
    const task = await this.ownerTask(id, actor);
    if (typeof approved !== "boolean" || typeof digest !== "string" || !digest) invalid("需要方案版本和审批决定");
    if (feedback !== "") feedback = text(feedback, 4000);
    const prior = task.timeline.find((e) => e.kind === "owner_decision" && e.payload.digest === digest);
    if (prior) {
      if (
        prior.payload.approved !== approved ||
        prior.payload.feedback !== feedback ||
        prior.payload.cooperation_done !== cooperationDone
      )
        conflict("该版本已有不同的审批决定");
      return;
    }
    if (
      !task.plan ||
      task.plan.digest !== digest ||
      task.status !== "waiting_owner" ||
      task.ownerRequest?.status === "pending" ||
      task.phase !== "plan" ||
      !task.ownerDeadlineAt ||
      Date.now() >= task.ownerDeadlineAt
    )
      conflict("方案已失效");
    if (approved && task.plan.owner_cooperation.length && !cooperationDone) invalid("请先处理方案中的配合事项");
    if (approved) await this.currentTarget(task);
    const updated = await this.change(task, (t) =>
      transition(
        t,
        {
          ownerDeadlineAt: null,
          ...(approved
            ? { phase: "apply" as const, status: "running" as const, plan: { ...t.plan!, approvedAt: Date.now() } }
            : feedback
              ? { status: "running" as const, plan: null }
              : { status: "failed" as const, final_summary: "方案未获批准" }),
        },
        "owner_decision",
        approved ? "已批准修复方案" : feedback ? "已退回修改" : "已拒绝修复方案",
        { digest, approved, feedback, cooperation_done: cooperationDone, userId: actor.userId },
        "owner",
      ),
    );
    if (updated.status === "running") this.dispatch(updated);
    else await this.agent.release(updated);
  }

  async confirmOwner(id: string, requestId: string, actor: RecoveryActor, feedback = "") {
    const task = await this.ownerTask(id, actor),
      request = task.ownerRequest;
    if (!request || request.requestId !== requestId) conflict("待办事项已变化");
    if (request.status === "confirmed") return;
    if (
      request.status !== "pending" ||
      task.status !== "waiting_owner" ||
      !task.ownerDeadlineAt ||
      Date.now() >= task.ownerDeadlineAt
    )
      conflict("待办已失效");
    if (feedback !== "") feedback = text(feedback, 4000);
    await this.currentTarget(task);
    const updated = await this.change(task, (t) =>
      transition(
        t,
        {
          phase: "assess",
          status: "running",
          requiresFreshObservation: true,
          ownerDeadlineAt: null,
          ownerRequest: {
            ...request,
            status: "confirmed",
            feedback: { userId: actor.userId, text: feedback, atMs: Date.now() },
          },
        },
        "owner_decision",
        "已反馈处理完成，待核验",
        { owner_request_id: requestId, feedback, userId: actor.userId },
        "owner",
      ),
    );
    await this.notifier.notify(updated, "permission", true);
    this.dispatch(updated);
  }

  async annotate(id: string, actor: RecoveryActor, input: Record<string, unknown>) {
    const task = await this.ownerTask(id, actor);
    if (input?.layer !== "effect" || typeof input.correct !== "boolean") invalid("请反馈修复结果是否正确");
    const reason = text(input.reason, 16000),
      ids = evidence(task, input.evidence_ids ?? []);
    await this.change(task, (t) =>
      transition(
        t,
        {},
        "annotation",
        reason,
        { layer: "effect", correct: input.correct, reason, evidence_ids: ids, userId: actor.userId },
        "owner",
      ),
    );
  }

  async terminate(id: string, actor: RecoveryActor, reason?: string) {
    const task = await this.ownerTask(id, actor);
    if (task.status === "canceled" && task.termination) return task.termination;
    if (taskFinished(task) && task.status !== "canceled") conflict("任务已结束");
    const updated =
      task.status === "canceled"
        ? task
        : await this.change(task, (t) =>
            transition(
              t,
              { status: "canceled", final_summary: reason ? text(reason) : "用户停止任务修复" },
              "termination",
              "用户停止任务修复",
              { userId: actor.userId },
              "owner",
            ),
          );
    const termination = await this.agent.terminate(updated);
    const latest = await this.detail(id, actor);
    await this.change(latest, (t) => ({ ...t, termination, version: t.version + 1 }));
    if (updated.ownerRequest?.status === "pending") await this.notifier.notify(updated, "permission", true);
    return termination;
  }

  async executionFailure(
    id: string,
    reason: string,
    executionId: string,
    retryable: boolean,
    _summary: undefined,
    code: string,
  ) {
    const task = await this.store.find(id);
    if (
      !task ||
      task.controlPlaneEnvironment !== this.plane ||
      task.status !== "running" ||
      task.execution?.executionId !== executionId ||
      task.execution.state === "ended" ||
      (code === "DISPATCH_EXPIRED" &&
        (task.execution.dispatchState !== "not_sent" ||
          task.execution.jobId ||
          task.execution.leaseExpiresAt * 1000 > Date.now()))
    )
      return;
    const failures = (task.executionRetry?.failures ?? 0) + 1;
    const delay = retryable ? [20000, 60000][failures - 1] : undefined;
    const updated = await this.change(task, (t) =>
      transition(
        t,
        delay
          ? { executionRetry: { failures, executionId, retryAt: Date.now() + delay } }
          : { status: "failed", final_summary: reason, executionRetry: undefined },
        "execution",
        reason,
        { failure_code: code, execution_id: executionId },
        "service",
      ),
    );
    await this.agent.release(updated);
  }

  async maintenance(assertHeld: () => void) {
    const cutoff = Date.now();
    for (const kind of ["cleanup", "owner_expiry", "normal"] as const) {
      assertHeld();
      const rows = await this.store.schedule.due(this.plane, cutoff, 100, undefined, undefined, kind);
      for (const row of rows) {
        assertHeld();
        try {
          let task = await this.store.find(row.task_id);
          if (!task || task.controlPlaneEnvironment !== this.plane) continue;
          if (row.capacity_state === "releasing" || taskFinished(task)) {
            if (!(await this.store.reconcileExecution(task.taskId, (id) => this.agent.effectResumeJobEnded(id))))
              await this.store.schedule.retryFailedCheck(row.task_id, row.id, row.version);
            continue;
          }
          if (task.status === "waiting_owner" && task.ownerDeadlineAt && task.ownerDeadlineAt <= cutoff) {
            const todo = task.ownerRequest?.status === "pending";
            assertHeld();
            const expired = await this.change(task, (t) =>
              transition(
                t,
                {
                  status: "failed",
                  final_summary: "等待处理已超时",
                  ...(todo ? { ownerRequest: { ...t.ownerRequest!, status: "expired" } } : {}),
                },
                "termination",
                "等待处理已超时",
                {},
                "service",
              ),
            );
            await this.agent.release(expired);
            if (todo) await this.notifier.notify(expired, "permission", true);
            continue;
          }
          if (task.status === "waiting_effect" && task.effectWait) {
            const wait = task.effectWait;
            assertHeld();
            task = await this.change(task, (t) =>
              transition(
                t,
                {
                  status: "running",
                  requiresFreshObservation: true,
                  effectWait: { ...wait, resumes: wait.resumes + 1 },
                  observationDeadlineAt: Date.now() + this.observationMs,
                },
                "resumed",
                "继续核验修复目标",
                {},
                "service",
              ),
            );
          }
          const pending = task.execution;
          if (
            task.status === "running" &&
            pending &&
            pending.state !== "ended" &&
            pending.dispatchState === "not_sent" &&
            !pending.jobId &&
            pending.leaseExpiresAt * 1000 <= cutoff
          ) {
            assertHeld();
            await this.executionFailure(
              task.taskId,
              "执行登记后未能派发",
              pending.executionId,
              true,
              undefined,
              "DISPATCH_EXPIRED",
            );
            continue;
          }
          if (task.status === "running" && (!task.execution || task.execution.state === "ended")) {
            assertHeld();
            await this.agent.start(task, assertHeld);
          } else await this.store.schedule.refresh(task.taskId, row.version);
        } catch (error) {
          assertHeld();
          logRepairEvent("runtime-repair", "runtime_repair_maintenance", "task_failed", {
            taskId: row.task_id,
            ...repairLogError(error),
          });
          await this.store.schedule.retryFailedCheck(row.task_id, row.id, row.version);
        }
      }
    }
  }
}
