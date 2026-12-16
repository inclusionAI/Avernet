import { createAgentExecutionStep } from "../../services/repair/common/agent-execution.js";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { nowForDb, type IDatabase } from "@avernet/clawweb-shared/server/db";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { RuntimeTaskError } from "../../services/repair/common/runtime-error.js";
import { logRepairEvent } from "../../services/repair/common/logging.js";
import type { RepairTask } from "../../services/repair/repair-v2/contracts.js";
import { TaskArtifactStore, type RecoveryArtifactStore, type ArtifactRef } from "./task-artifact-store.js";
import {
  TaskScheduleRepository,
  taskFinished,
  CAPACITY_RETRY_MS,
  type Capacity,
  type Maintenance,
} from "./task-schedule-repository.js";
import { reserveTaskCapacity, type QuotaRow } from "./task-capacity.js";

class RepairSchedule extends TaskScheduleRepository<RepairTask> {
  constructor(db: IDatabase) {
    super(db, "runtime_repair");
  }
  protected unavailable() {
    return new RuntimeTaskError(503, "repair_schedule_unavailable", "修复调度数据未就绪");
  }
  protected async nextCheck(_db: IDatabase, task: RepairTask, capacity: Capacity, retryAt: number | null, now: number) {
    const due = (at: number, kind: Maintenance = "normal") => ({ at, kind });
    if (taskFinished(task)) return due(now, "cleanup");
    if (capacity === "releasing") return due(now, "cleanup");
    if (task.status === "waiting_owner") return due(task.ownerDeadlineAt ?? now, "owner_expiry");
    if (task.status === "waiting_effect") return due(task.observationDeadlineAt ?? now);
    if (task.execution && task.execution.state !== "ended")
      return task.execution.dispatchState === "not_sent" && !task.execution.jobId
        ? due(task.execution.leaseExpiresAt * 1000)
        : null;
    return due(Math.max(retryAt ?? 0, task.executionRetry?.retryAt || now));
  }
}

type Limits = { bot: number; total: number };
type Change = (task: RepairTask) => RepairTask;
export class RuntimeRepairRepository extends TaskArtifactStore<RepairTask> {
  readonly reservesExecutionStep = true;
  readonly schedule: RepairSchedule;
  constructor(
    db: IDatabase,
    repo: EvolveRepository,
    artifacts: RecoveryArtifactStore,
    private plane: RepairTask["controlPlaneEnvironment"],
  ) {
    super(db, repo, artifacts, "runtime_repair");
    this.schedule = new RepairSchedule(db);
  }

  async find(id: string, options?: { forBootstrap?: boolean }) {
    const task = await super.find(id, options);
    return task?.controlPlaneEnvironment === this.plane ? task : null;
  }
  protected async lock(tx: IDatabase, id: string) {
    const raw = await super.lock(tx, id);
    return raw && JSON.parse(raw).controlPlaneEnvironment === this.plane ? raw : undefined;
  }
  private limits(row?: QuotaRow): Limits | null {
    if (row && Number(row.enabled) === 1) {
      try {
        const limits = JSON.parse(row.config_json);
        if (
          Object.keys(limits).every((key) => key === "bot" || key === "total") &&
          [limits.bot, limits.total].every((n) => Number.isSafeInteger(n) && n > 0)
        )
          return limits;
      } catch {
        /* Fail closed below. */
      }
    }
    logRepairEvent("runtime-repair", "runtime_repair_quota", "invalid_config", {
      configuration: "runtime_repair_quota",
      outcome: "failed",
    });
    return null;
  }
  private async usage(tx: IDatabase, task: RepairTask) {
    const target = task.request.target;
    const [counts] = await tx.query<{ total: number; bot: number }>(
      "SELECT COUNT(*) AS total, SUM(CASE WHEN owner_id=? AND bot_id=? AND target_env=? THEN 1 ELSE 0 END) AS bot" +
        " FROM insight_session_recovery_schedule WHERE task_type='runtime_repair' AND capacity_state IN ('held','releasing')",
      [target.entity_id, target.bot_id, target.env],
    );
    return { botUsed: Number(counts.bot ?? 0), poolUsed: Number(counts.total) };
  }
  private details(task: RepairTask) {
    return {
      plan: task.plan,
      judgment: task.judgment,
      delivery: task.delivery,
      ownerRequest: task.ownerRequest,
      final_summary: task.final_summary,
    };
  }
  private config(task: RepairTask, detailsRef: ArtifactRef) {
    const { timeline, evidence, sessionReadCoverage, plan, judgment, delivery, ownerRequest, final_summary, ...state } = task;
    const json = JSON.stringify({
      ...state,
      artifactStorage: 2,
      detailsRef,
      plan: plan
        ? { digest: plan.digest, approvedAt: plan.approvedAt, actions: plan.actions.map(({ actionId }) => ({ actionId })) }
        : null,
      ...(ownerRequest && {
        ownerRequest: { requestId: ownerRequest.requestId, status: ownerRequest.status, revision: ownerRequest.revision },
      }),
    });
    this.validateConfig(json);
    return json;
  }
  protected async hydrate(db: IDatabase, raw: string) {
    const { artifactStorage, detailsRef, ...state } = JSON.parse(raw);
    const task: RepairTask = { ...state, ...((await this.get(detailsRef)) as object), timeline: [], evidence: [] };
    const reports = await this.phaseReportOutputs(db, [task.taskId]);
    task.timeline = await this.readPhaseEvents(reports.get(task.taskId) ?? []);
    await this.readLedger(db, task);
    task.timeline.sort((a, b) => a.at_ms - b.at_ms);
    return task;
  }
  async existing(id: string, digest: string, db = this.db) {
    const [row] = await db.query<{ config_json: string }>(
      "SELECT config_json FROM ce_tasks WHERE task_id=? AND task_type='runtime_repair'",
      [id],
    );
    if (!row) return false;
    if (JSON.parse(row.config_json).request.inputDigest !== digest)
      throw new RuntimeTaskError(409, "repair_event_conflict", "同一事件的请求内容不一致");
    return true;
  }
  async create(task: RepairTask, signal?: AbortSignal, onCreate?: (tx: IDatabase, taskId: string) => Promise<void>) {
    if (task.controlPlaneEnvironment !== this.plane) throw new RuntimeTaskError(409, "repair_plane_conflict", "控制面不匹配");
    const { taskId, request } = task;
    if (await this.existing(taskId, request.inputDigest)) return false;
    const details = await this.put(taskId, this.details(task));
    const report = await this.put(taskId, { events: task.timeline, details });
    const configJson = this.config(task, details);
    try {
      return await reserveTaskCapacity<boolean>(this.db, "runtime_repair_quota", async (tx, row) => {
        if (await this.existing(taskId, request.inputDigest, tx)) return { result: false };
        const limits = this.limits(row);
        if (!limits) throw new RuntimeTaskError(503, "repair_quota_unavailable", "任务修复限流配置不可用");
        return {
          quota: {
            limits,
            usage: () => this.usage(tx, task),
            deny: (reason) => {
              throw new RuntimeTaskError(
                429,
                "repair_quota_exceeded",
                reason === "bot_full" ? "此 Bot 修复任务已达上限" : "修复任务已达全局上限",
              );
            },
          },
          commit: async () => {
            signal?.throwIfAborted();
            const stepId = task.current.stepId;
            await new EvolveRepository(tx).createTaskWithStep({
              task: {
                taskId,
                taskType: this.type,
                userId: request.target.entity_id,
                botId: request.target.bot_id,
                taskName: "任务修复",
                remark: redactPersistableText(request.description, 200),
                createdBy: "runtime-repair-service",
                configJson,
              },
              step: { stepId, stepType: "runtime_repair_assess", stepNo: 1, command: this.type },
            });
            await tx.exec("UPDATE ce_steps SET output_json=?,status='running' WHERE step_id=?", [
              JSON.stringify(report),
              stepId,
            ]);
            await this.schedule.sync(tx, task, { created: true });
            await onCreate?.(tx, taskId);
            return true;
          },
        };
      });
    } catch (error) {
      if (await this.existing(taskId, request.inputDigest)) return false;
      throw error;
    }
  }
  reconcileExecution(taskId: string, jobEnded: (id: string) => Promise<boolean>) {
    return this.schedule.reconcile(taskId, jobEnded);
  }
  reserveExecution(task: RepairTask, change: Change, executionId: string) {
    return this.write(task.taskId, task.version, change, executionId);
  }
  update(taskId: string, version: number, change: Change) {
    return this.write(taskId, version, change);
  }
  private async write(taskId: string, version: number, change: Change, executionId?: string) {
    // Keep object-store work outside the global capacity lock.
    const current = await this.find(taskId);
    if (!current || current.version !== version) return null;
    const next = change(current);
    if (next.taskId !== taskId || next.version !== version + 1 || next.request.inputDigest !== current.request.inputDigest)
      throw new Error("Invalid runtime repair mutation");
    const details = await this.put(taskId, this.details(next));
    const config = this.config(next, details);
    const known = new Set(current.timeline.map((e) => e.event_id));
    const fresh = next.timeline.filter((event) => !known.has(event.event_id) && !event.payload.raw_tool_call_id);
    // The locked Task version below covers the phase snapshot and the prewritten immutable report.
    const save = fresh.length ? await this.preparePhase(this.db, next, details, fresh) : undefined;
    const matches = async (tx: IDatabase) => {
      const raw = await this.lock(tx, taskId);
      return raw && JSON.parse(raw).version === version;
    };
    const persist = async (tx: IDatabase) => {
      if (executionId)
        await createAgentExecutionStep(new EvolveRepository(tx), {
          taskId,
          executionId,
          executionNo: next.executionNo!,
          handler: this.type,
        });
      await save?.(tx);
      await tx.exec(
        "UPDATE ce_tasks SET config_json=?,status=?,gmt_modified=? WHERE task_id=? AND task_type='runtime_repair'",
        [
          config,
          taskFinished(next) && next.execution && next.execution.state !== "ended" ? "settling" : next.status,
          nowForDb(tx.dbType),
          taskId,
        ],
      );
      await this.schedule.sync(tx, next);
      return next;
    };
    if (!executionId) return this.db.transaction(async (tx) => ((await matches(tx)) ? persist(tx) : null));
    return reserveTaskCapacity<RepairTask | null>(this.db, "runtime_repair_quota", async (tx, config) => {
      if (next.execution?.executionId !== executionId || current.status !== "running" || !(await matches(tx)))
        return { result: null };
      const row = await this.schedule.row(taskId, tx);
      if (!row || row.capacity_state === "releasing" || Number(row.capacity_retry_at_ms) > Date.now()) return { result: null };
      const commit = () => persist(tx);
      if (row.capacity_state === "held") return { commit };
      const deny = async () => {
        await this.schedule.sync(tx, current, { retryAt: Date.now() + CAPACITY_RETRY_MS });
        return null;
      };
      const limits = this.limits(config);
      if (!limits) return { result: await deny() };
      return { commit, quota: { limits, usage: () => this.usage(tx, current), deny } };
    });
  }
}
