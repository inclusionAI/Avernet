import { SessionRecoveryPlanObservations } from "./session-recovery-plan-observation.js";
import { TaskArtifactStore, type ArtifactRef, type RecoveryArtifactStore } from "./task-artifact-store.js";
export type {RecoveryArtifactStore} from "./task-artifact-store.js";
import { openRecoveryMaintenance } from './session-recovery-maintenance-repository.js';
import { recoveryTaskFinished } from '../../services/repair/session-recovery/schedule.js';
import { readRecoveryScheduleRouting, assertRecoveryScheduleRouting, usesRecoverySchedule, type RecoveryScheduleRouting } from './session-recovery-schedule-migration.js';
import { SessionRecoveryScheduleRepository } from './session-recovery-schedule-repository.js';
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from "../../services/repair/common/task-control-plane.js";
import { recoveryEventRemark } from "./recovery-event-remark.js";
import { createHash } from "node:crypto";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { nowForDb } from "@avernet/clawweb-shared/server/db";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import type { RecoveryEffect, RecoveryEffectConfigCheck, RecoveryEffectResumeConfig, RecoveryEffectResumeSlot, RecoveryMaintenanceTask, RecoveryMaintenancePolicy, RecoveryExecutionControl, RecoveryExecution, RecoveryStoredTask, RecoveryTaskChange, RecoveryTaskMutationContext, RecoveryTaskCommitCheck, RecoveryTaskResult, RecoveryTaskStore, RecoveryTimelineEvent } from "../../services/repair/session-recovery/task-contracts.js";
import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import { AgentToolCallRepository, type AgentToolCall } from "./agent-tool-call-repository.js";
import { recoveryInterventionStatus } from "../../services/repair/session-recovery/result.js";
import { noRecoveryReadFacts } from "../../services/repair/session-recovery/no-recovery-evidence.js";
import { createAgentExecutionStep } from "../../services/repair/common/agent-execution.js";
import { parseEffectResumeConfig } from "../../services/repair/session-recovery/effect-resume.js";
import { trajectoryIndexReads } from "../../services/repair/session-recovery/bootstrap-evidence.js";
import { SessionRecoveryAdmissionRepository } from './session-recovery-admission-repository.js';
import { presentRecoveryTask } from "../../services/repair/session-recovery/task-list.js";

export type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";
// Read-only compatibility for failed callback audit written by older versions.
type LegacyStoppedResult = ArtifactRef & { resultVersion: number; attempts: number; stoppedAtMs: number };
const businessEvent = (event: RecoveryTimelineEvent) => !event.payload.raw_tool_call_id;

/** Same ownership as Repair: Task state, Step reports, object artifacts and tool audit. */
export class SessionRecoveryTaskRepository extends TaskArtifactStore<RecoveryStoredTask> implements RecoveryTaskStore {
  readonly planObservations: SessionRecoveryPlanObservations;
  readonly schedule: SessionRecoveryScheduleRepository;
  private readonly admission: SessionRecoveryAdmissionRepository;
  constructor(db: IDatabase, tasks: EvolveRepository, artifacts: RecoveryArtifactStore) {
    super(db, tasks, artifacts,"session_recovery");
    this.planObservations = new SessionRecoveryPlanObservations(db, this.put.bind(this), this.get.bind(this));
    this.schedule = new SessionRecoveryScheduleRepository(db);
    this.admission = new SessionRecoveryAdmissionRepository(db);
  }

  async backupTeclawConfig(taskId: string, config: string): Promise<string> {
    // Reuse the private, content-addressed task store and its credential and size checks.
    if (containsSecret(config)) throw new Error("Cannot back up credentials");
    const ref = await this.put(taskId, config);
    if (await this.get(ref) !== config) throw new Error("Teclaw backup mismatch");
    return ref.sha256;
  }

  async create(value: RecoveryStoredTask, stepId: string): Promise<void> {
    await this.createPrepared(value, stepId, async () => {});
  }

  async createPrepared(value: RecoveryStoredTask, stepId: string, prepare: () => Promise<void>, signal?: AbortSignal): Promise<boolean> {
    let details!: ArtifactRef, report!: ArtifactRef;
    return this.admission.create(value, async tx => {
      await new EvolveRepository(tx).createTaskWithStep({
        task: { taskId: value.taskId, taskType: "session_recovery", userId: value.request.target.entity_id,
          botId: value.request.target.bot_id, taskName: "会话自愈", remark: recoveryEventRemark(value.request.event_id), createdBy: "session-recovery-service", configJson: this.config(value, details) },
        step: { stepId, stepType: "session_recovery_assess", stepNo: 1, command: "session_recovery" },
      });
      await tx.exec("UPDATE ce_steps SET output_json = ?, status = 'running' WHERE step_id = ?", [JSON.stringify(report), stepId]);
      await this.schedule.sync(tx, value, { created: true });
    }, async () => {
      await prepare();
      details = await this.put(value.taskId, this.details({ ...value, interventionAuditComplete: true }));
      report = await this.put(value.taskId, { events: value.timeline, details });
    }, signal);
  }
  async openMaintenance(environment: AgentControlPlaneEnvironment, jobEnded: (jobId: string) => Promise<boolean>, assertLease: () => void, policy: RecoveryMaintenancePolicy) {
    return openRecoveryMaintenance(this.db, this.schedule, environment, jobEnded, assertLease,
      (limit, cursor) => this.listForMaintenance(limit, cursor, environment), policy);
  }

  async listForMaintenance(limit: number, afterTaskId = "", environment?: AgentControlPlaneEnvironment): Promise<RecoveryMaintenanceTask[]> {
    this.limit(limit);
    const rows = await this.db.query<{ task_id: string; config_json: string }>(
      `SELECT task_id, config_json FROM ce_tasks WHERE task_type = 'session_recovery' AND task_id > ?
       AND status IN ('pending','running','waiting_owner','waiting_effect','settling') ORDER BY task_id ASC LIMIT ?`,
      [afterTaskId, limit]);
    return rows.map(row => {
      const { status, phase, request, controlPlaneEnvironment, publicBaseUrl, observationDeadlineAt, effectWait,
        effectResumeSlot, execution, executionRetry, requiresFreshObservation } = JSON.parse(row.config_json);
      return { compact: true as const, taskId: row.task_id, target: request?.target, status, phase, controlPlaneEnvironment, publicBaseUrl,
        observationDeadlineAt, effectWait, effectResumeSlot, execution, executionRetry, requiresFreshObservation };
    });
  }

  async effectResumeConfig(environment: AgentControlPlaneEnvironment, db = this.db, lock = false): Promise<RecoveryEffectResumeConfig | null> {
    const key = `session_recovery_effect_resume_${environment}`;
    const suffix = lock && db.dbType !== "sqlite" ? " FOR UPDATE" : "";
    const [row] = await db.query<{ id: number; version: number; config_json: string; enabled: number }>(
      `SELECT id, version, config_json, enabled FROM ce_app_config WHERE config_key = ?${suffix}`, [key]);
    if (!row?.enabled) return null;
    return { id: row.id, version: row.version, ...parseEffectResumeConfig(JSON.parse(row.config_json)) };
  }

  async latestDiagnosisEffect(task: RecoveryStoredTask, db = this.db, lock = false): Promise<{ version: number; effect: RecoveryEffect } | null> {
    const [row] = await db.query<{ self_healing_results: string | null }>(
      `SELECT self_healing_results FROM insight_monitoring_diagnose WHERE event_id = ?${lock && db.dbType !== "sqlite" ? " FOR UPDATE" : ""}`, [task.request.event_id]);
    if (!row) return null;
    const results = JSON.parse(row.self_healing_results ?? "[]") as RecoveryTaskResult[];
    return results.reduce<{ version: number; effect: RecoveryEffect }>((latest, item) =>
      item.task_id === task.taskId && item.result_version > latest.version
        ? { version: item.result_version, effect: item.effect } : latest, { version: 0, effect: "unknown" });
  }

  async claimRecheckDispatch(stepId: string): Promise<boolean> {
    const result = await this.db.exec(
      "UPDATE ce_steps SET status = 'dispatching', gmt_modified = ? WHERE step_id = ? AND status = 'created'",
      [nowForDb(this.db.dbType), stepId]);
    return result.affectedRows === 1;
  }

  async recordRecheckJob(stepId: string, jobId: string, receipt: Record<string, string>): Promise<void> {
    const result = await this.db.exec(
      `UPDATE ce_steps SET status = CASE WHEN status IN ('created','dispatching') THEN 'dispatched' ELSE status END,
        bot_run_id = ?, bot_response_json = ?, gmt_modified = ? WHERE step_id = ? AND step_type = 'agent_execution'`,
      [jobId, JSON.stringify(receipt), nowForDb(this.db.dbType), stepId]);
    if (result.affectedRows !== 1) throw new Error("Recovery recheck execution not found");
  }

  async claimEffectResumeDispatch(stepId: string): Promise<boolean> {
    const result = await this.db.exec(
      `UPDATE ce_steps SET status = 'dispatching', gmt_modified = ?
       WHERE step_id = ? AND step_type = 'agent_execution' AND status = 'created'
       AND EXISTS (SELECT 1 FROM ce_tasks WHERE ce_tasks.task_id = ce_steps.task_id AND ce_tasks.status = 'running')`,
      [this.db.dialect.now(), stepId],
    );
    return result.affectedRows === 1;
  }

  async settleEffectResumeSlot(taskId: string, slot: RecoveryEffectResumeSlot, jobEnded: (jobId: string) => Promise<boolean>): Promise<boolean> {
    if (slot.lastExecutionNo === undefined) return false;
    const steps = await this.db.query<{ status: string; error_code: string | null; bot_run_id: string | null; bot_response_json: string | null }>(
      "SELECT status, error_code, bot_run_id, bot_response_json FROM ce_steps WHERE task_id = ? AND step_type = 'agent_execution' AND step_no BETWEEN ? AND ?",
      [taskId, -slot.lastExecutionNo, -slot.firstExecutionNo]);
    for (const step of steps) {
      if (step.status === "succeeded" || step.status === "failed") continue;
      if (step.status !== "canceled") return false;
      if (step.error_code === "RECOVERY_TERMINATED_BEFORE_DISPATCH") continue;
      const cancellation = JSON.parse(step.bot_response_json ?? "{}").evolve_cancel?.status;
      if (cancellation === "remote_stopped") continue;
      if (cancellation !== "remote_stop_failed" || !step.bot_run_id || !await jobEnded(step.bot_run_id)) return false;
    }
    return this.db.transaction(async tx => {
      const raw = await this.lock(tx, taskId);
      if (!raw) return false;
      const state = JSON.parse(raw);
      const current = state.effectResumeSlot as RecoveryEffectResumeSlot | undefined;
      if (current?.firstExecutionNo !== slot.firstExecutionNo || current.lastExecutionNo !== slot.lastExecutionNo) return false;
      // Scheduler bookkeeping only. A concurrent business update reads the same locked row.
      delete state.effectResumeSlot;
      // Invalidate older business snapshots so they cannot restore the released slot.
      state.version++;
      await tx.exec("UPDATE ce_tasks SET config_json = ?, status = ? WHERE task_id = ?", [JSON.stringify(state), state.status, taskId]);
      await this.schedule.sync(tx, state);
      return true;
    });
  }
  async findForDedup(taskId: string) {
    const [row] = await this.db.query<{ task_type: string; config_json: string }>(
      'SELECT task_type, config_json FROM ce_tasks WHERE task_id = ?', [taskId]);
    if (row?.task_type !== 'session_recovery') return null;
    const state = JSON.parse(row.config_json) as RecoveryStoredTask;
    return { request: state.request, simulation: state.simulation };
  }
  async listTasks(query: import('../../services/repair/session-recovery/task-list.js').RecoveryTaskListQuery, ownerId: string,
    targets?: readonly import('../../services/repair/session-recovery/task-list.js').RecoveryTaskListTarget[]) {
    if (query.spaceId !== undefined && targets === undefined) throw new Error('Space task targets are required');
    const where = ["task_type = 'session_recovery'", 'user_id = ?'];
    const params: unknown[] = [ownerId];
    if (targets !== undefined) {
      const visible = targets.filter(target => target.entity_id === ownerId && ['dev', 'pre', 'prod', 'gray'].includes(target.env)
        && (!query.botId || target.bot_id === query.botId) && (!query.env || target.env === query.env));
      if (!visible.length) return { items: [], total: 0, page: query.page, pageSize: query.pageSize };
      const byEnv = new Map<string, Set<string>>();
      for (const target of visible) {
        if (!byEnv.has(target.env)) byEnv.set(target.env, new Set());
        byEnv.get(target.env)!.add(target.bot_id);
      }
      const botIds = [...new Set(visible.map(target => target.bot_id))];
      where.push(`bot_id IN (${botIds.map(() => '?').join(', ')})`);
      params.push(...botIds);
      where.push("JSON_EXTRACT(config_json, '$.request.target.entity_id') = ?");
      params.push(ownerId);
      const environments = [...byEnv].map(([env, bots]) => {
        params.push(env);
        if (byEnv.size === 1) return "JSON_EXTRACT(config_json, '$.request.target.env') = ?";
        params.push(...bots);
        return `(JSON_EXTRACT(config_json, '$.request.target.env') = ? AND bot_id IN (${[...bots].map(() => '?').join(', ')}))`;
      });
      where.push(`(${environments.join(' OR ')})`);
    }
    if (query.botId) { where.push('bot_id = ?'); params.push(query.botId); }
    if (query.env) { where.push("JSON_EXTRACT(config_json, '$.request.target.env') = ?"); params.push(query.env); }
    if (query.status) { where.push("JSON_EXTRACT(config_json, '$.status') = ?"); params.push(query.status); }
    const clause = where.join(' AND ');
    const [count] = await this.db.query<{ total: number }>(`SELECT COUNT(*) AS total FROM ce_tasks WHERE ${clause}`, params);
    const rows = await this.db.query<{ task_id: string; config_json: string; gmt_create: number | string }>(
      `SELECT task_id, config_json, gmt_create FROM ce_tasks WHERE ${clause} ORDER BY id DESC LIMIT ? OFFSET ?`,
      [...params, query.pageSize, (query.page - 1) * query.pageSize]);
    const page = rows.map(row => ({ row, value: JSON.parse(row.config_json) }));
    const phaseReports = query.includePresentation
      ? await this.phaseReportOutputs(this.db, page.filter(({ value }) => value.artifactStorage === 2).map(({ row }) => row.task_id))
      : new Map<string, string[]>();
    // The opt-in projection reads phase reports without hydrating the tool audit.
    const items = await Promise.all(page.map(async ({ row, value }) => {
      const details = value.artifactStorage === 2 ? await this.get(value.detailsRef) as { judgment?: RecoveryStoredTask['judgment'] } : value;
      // A partial set of phase events cannot establish the task's first or last event.
      const events = query.includePresentation && value.artifactStorage === 2
        ? await this.readPhaseEvents(phaseReports.get(row.task_id) ?? []).catch(() => [])
        : value.timeline ?? [];
      const presentation = query.includePresentation ? presentRecoveryTask(value, details.judgment, events) : {};
      return { taskId: value.taskId as string, botId: value.request.target.bot_id as string, entityId: value.request.target.entity_id as string,
        env: value.request.target.env as string, sessionKey: value.request.session_key as string,
        status: value.status as RecoveryStoredTask['status'], phase: value.phase as RecoveryStoredTask['phase'],
        effect: details.judgment?.effect ?? 'unknown' as const, createdAt: row.gmt_create, ...presentation };
    }));
    return { items, page: query.page, pageSize: query.pageSize, total: Number(count?.total ?? 0) };
  }
  private storageStatus(task: RecoveryStoredTask): string {
    // Preserve the business result in JSON while the scheduler still owns a permit.
    return task.effectResumeSlot && ["completed", "failed", "canceled"].includes(task.status) ? "settling" : task.status;
  }
  async listForEvent(eventId: string, ownerId: string, isAdmin: boolean): Promise<RecoveryStoredTask[]> {
    const rows = await this.db.query<{ task_id: string }>(
      "SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery' AND remark = ? AND (? = 1 OR user_id = ? OR JSON_EXTRACT(config_json, '$.shared') = true) ORDER BY id DESC LIMIT 100", [recoveryEventRemark(eventId), isAdmin ? 1 : 0, ownerId]);
    return (await Promise.all(rows.map(row => this.find(row.task_id)))).filter((task): task is RecoveryStoredTask => !!task);
  }
  async update(taskId: string, expectedVersion: number, change: (current: RecoveryStoredTask, context: RecoveryTaskMutationContext) => RecoveryTaskChange,
    effectResumeClaim?: RecoveryEffectConfigCheck, check?: RecoveryTaskCommitCheck): Promise<RecoveryStoredTask | null> {
    if (effectResumeClaim && !("recheck" in effectResumeClaim)) {
      const task = await this.find(taskId);
      if (!task || task.version !== expectedVersion) return null;
      return this.updateStored(taskId, expectedVersion, change, effectResumeClaim, undefined, { task, verify: async () => {
        const current = await this.find(taskId);
        return current && current.version === expectedVersion + 1 && current.effectResumeSlot ? current : null;
      } });
    }
    return this.updateStored(taskId, expectedVersion, change, effectResumeClaim, check);
  }

  async reconcileExecution(taskId: string, jobEnded: (jobId: string) => Promise<boolean>): Promise<boolean> {
    const [raw] = await this.db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ? AND task_type = ?', [taskId,this.type]);
    if (!raw) return false;
    const task = JSON.parse(raw.config_json);
    const route = await readRecoveryScheduleRouting(this.db);
    if (!usesRecoverySchedule(route, task.request.target)) return true;
    return this.schedule.reconcile(taskId, jobEnded);
  }

  async reserveExecution(task: RecoveryStoredTask, change: (current: RecoveryStoredTask) => RecoveryTaskChange,
    executionId: string, check?: RecoveryEffectConfigCheck): Promise<RecoveryStoredTask | null> {
    return this.updateStored(task.taskId, task.version, change, check, undefined, { task, verify: async () => {
      const current = await this.find(task.taskId);
      return current?.execution?.executionId === executionId ? current : null;
    } });
  }

  private async updateStored(taskId: string, expectedVersion: number, change: (current: RecoveryStoredTask, context: RecoveryTaskMutationContext) => RecoveryTaskChange,
    effectResumeClaim?: RecoveryEffectConfigCheck, check?: RecoveryTaskCommitCheck,
    reservation?: { task: RecoveryStoredTask; verify: () => Promise<RecoveryStoredTask | null> }): Promise<RecoveryStoredTask | null> {
    const ownerRoute = check?.ownerWait ? await readRecoveryScheduleRouting(this.db) : undefined;
    const prepare = async (db: IDatabase, raw: string, current: RecoveryStoredTask) => {
      const { resultToReport, ...updated } = change(structuredClone(current),
        { ownerExpiryEnabled: Boolean(ownerRoute && usesRecoverySchedule(ownerRoute, current.request.target)) });
      if (updated.taskId !== taskId || updated.version !== expectedVersion + 1) throw new Error("Invalid recovery task transition");
      const priorEvents = current.timeline.filter(businessEvent);
      const events = updated.timeline.filter(businessEvent);
      if (priorEvents.some(event => !events.some(item => item.event_id === event.event_id && JSON.stringify(item) === JSON.stringify(event)))) throw new Error("Recovery timeline facts are immutable");
      const stored = JSON.parse(raw);
      const details = await this.put(taskId, this.details(updated), stored.detailsRef);
      const legacy = stored.artifactStorage !== 2;
      // Older failures were projected from config rather than saved as Step events.
      const stoppedIds = new Set((stored.stoppedResultDelivery ?? []).map((item: LegacyStoppedResult) => `result-stopped-${item.resultVersion}`));
      const fresh = legacy ? events : events.filter(event => stoppedIds.has(event.event_id) || !priorEvents.some(item => item.event_id === event.event_id));
      const snapshots: RecoveryTaskResult[] = legacy ? stored.pending_results ?? [] : [];
      if (resultToReport) {
        if (resultToReport.task_id !== taskId || resultToReport.event_id !== updated.request.event_id
          || resultToReport.result_version !== updated.version) throw new Error("Invalid recovery result snapshot");
        snapshots.push(resultToReport);
      }
      const results: Array<ArtifactRef & { resultVersion: number }> = [];
      for (const result of snapshots) {
        if (["waiting_effect", "completed", "failed", "canceled"].includes(result.status)
          && !results.some(item => item.resultVersion === result.result_version)) {
          results.push({ ...await this.put(taskId, result), resultVersion: result.result_version });
        }
      }
      const save = await this.preparePhase(db, updated, details, fresh, results);
      const config = this.config(updated, details);
      return { raw, current, updated, save, config };
    };

    // Only admission paths enter the shared capacity transaction. Prepare immutable OSS objects
    // before joining the admission queue; the locked snapshot and phase reference fence the write.
    let prepared: Awaited<ReturnType<typeof prepare>> | undefined;
    if (reservation) {
      const row = await this.tasks.findTask(taskId);
      if (!row || row.task_type !== this.type || JSON.parse(row.config_json).version !== expectedVersion) return null;
      const current = await this.hydrate(this.db, row.config_json);
      prepared = await prepare(this.db, row.config_json, current);
    }
    const persist = async (tx: IDatabase, route?: RecoveryScheduleRouting, requireHeld = false) => {
      if (effectResumeClaim) {
        const current = await this.effectResumeConfig(effectResumeClaim.environment, tx, true);
        const expected = effectResumeClaim.config;
        if ("recheck" in effectResumeClaim) {
          // Scheduler slot reservations change the row version without changing policy.
          const policy = (config: RecoveryEffectResumeConfig | null) => config && [config.id, config.concurrency,
            config.intervalSeconds, config.windowSeconds, config.maxResumes].join(":");
          if (policy(current) !== policy(expected)) return null;
        } else if (!current || current.id !== effectResumeClaim.config.id || current.version !== effectResumeClaim.config.version) return null;
      }
      const raw = await this.lock(tx, taskId);
      if (!raw || (prepared && prepared.raw !== raw)) return null;
      if (requireHeld) {
        const slot = await this.schedule.row(taskId, tx, true);
        if (slot?.capacity_state !== 'held' || Number(slot.capacity_retry_at_ms) > Date.now()) return null;
      }
      const current = prepared?.current ?? await this.hydrate(tx, raw);
      if (current.version !== expectedVersion) return null;
      if (effectResumeClaim && "recheck" in effectResumeClaim) {
        const reported = await this.latestDiagnosisEffect(current, tx, true);
        if (!reported || reported.version !== effectResumeClaim.recheck.diagnosisVersion) return null;
        if (effectResumeClaim.recheck.register) {
          const [active] = await tx.query(
            "SELECT call_id FROM ce_repair_tool_calls WHERE task_id = ? AND status IN ('pending','executing') LIMIT 1", [taskId]);
          if (active) return null;
        }
      }
      check?.assertLease?.();
      const { updated, save, config } = prepared ?? await prepare(tx, raw, current);
      if (!await save(tx, Boolean(prepared))) return null;
      if (effectResumeClaim && "recheck" in effectResumeClaim && effectResumeClaim.recheck.register) {
        const execution = updated.execution!;
        await createAgentExecutionStep(new EvolveRepository(tx), { taskId, executionId: execution.executionId,
          executionNo: updated.executionNo!, handler: "session_recovery", metadata: { effectRecheckRequestId: execution.effectRecheck!.requestId } });
      }
      await tx.exec("UPDATE ce_tasks SET config_json = ?, status = ?, gmt_modified = ? WHERE task_id = ?", [config, this.storageStatus(updated), nowForDb(tx.dbType), taskId]);
      await this.schedule.sync(tx, updated, { created: Boolean(route && effectResumeClaim && !("recheck" in effectResumeClaim)),
        allowTerminalCreate: !recoveryTaskFinished(current) || current.execution?.executionId !== updated.execution?.executionId });
      check?.assertLease?.();
      if (ownerRoute) await assertRecoveryScheduleRouting(ownerRoute, tx, true);
      if (route) await assertRecoveryScheduleRouting(route, tx, true);
      // Another dispatcher that scanned before this claim must discard its older slot count.
      if (effectResumeClaim && !("recheck" in effectResumeClaim)) await tx.exec("UPDATE ce_app_config SET version = version + 1 WHERE id = ?", [effectResumeClaim.config.id]);
      return updated;
    };
    if (!reservation) return this.db.transaction(persist);
    return this.admission.reserve(reservation.task, (route, tx, requireHeld) =>
      tx ? persist(tx, route, requireHeld) : this.db.transaction(connection => persist(connection, route, requireHeld)),
      reservation.verify, Boolean(effectResumeClaim && "recheck" in effectResumeClaim));
  }
  async updateOwnerCardExpiry(taskId: string, requestId: string,
    change: (current: import("../../services/repair/session-recovery/owner-wait.js").RecoveryOwnerCardExpiryUpdate | undefined) => import("../../services/repair/session-recovery/owner-wait.js").RecoveryOwnerCardExpiryUpdate | undefined): Promise<boolean> {
    return this.db.transaction(async tx => {
      const raw = await this.lock(tx, taskId);
      if (!raw) return false;
      const task = JSON.parse(raw);
      if (task.status !== "canceled" || task.completionReason !== "owner_timeout"
        || task.ownerRequest?.requestId !== requestId || task.ownerRequest.status !== "expired") return false;
      const pending = change(task.ownerCardExpiryUpdate);
      if (JSON.stringify(pending) === JSON.stringify(task.ownerCardExpiryUpdate)) return false;
      task.ownerCardExpiryUpdate = pending;
      task.version++;
      const json = JSON.stringify(task);
      this.validateConfig(json);
      await tx.exec("UPDATE ce_tasks SET config_json = ?, gmt_modified = ? WHERE task_id = ?", [json, nowForDb(tx.dbType), taskId]);
      await this.schedule.sync(tx, task, { allowTerminalCreate: true });
      return true;
    });
  }

  async appendResultOutcome(taskId: string, resultVersion: number, attempts: number, accepted: boolean): Promise<void> {
    if (!Number.isSafeInteger(resultVersion) || resultVersion < 1 || !Number.isSafeInteger(attempts) || attempts < 1) throw new Error("Invalid recovery callback outcome");
    await this.appendEvent(taskId, { event_id: accepted ? `result-${resultVersion}` : `result-stopped-${resultVersion}`,
      at_ms: Date.now(), kind: "result", actor: "service",
      summary: accepted ? "诊断服务已接收任务结果" : "诊断结果回传失败，已达重试上限，停止自动回传",
      payload: { result_version: resultVersion, attempts, ...(!accepted ? { delivery_status: "exhausted" } : {}) } });
  }
  private details(value: RecoveryStoredTask) {
    const auditedEvidence = new Set(value.timeline.filter(event => event.payload.raw_tool_call_id).map(event => event.payload.evidence_id));
    return { plan: value.plan, judgment: value.judgment, evidence: value.evidence.filter(item => !auditedEvidence.has(item.evidence_id)),
      ...(value.ownerRequest ? { ownerRequest: value.ownerRequest } : {}),
      ...(value.delivery ? { delivery: value.delivery } : {}), ...(value.interventionAuditComplete ? { interventionAuditComplete: true } : {}) };
  }
  private config(value: RecoveryStoredTask, detailsRef: ArtifactRef): string {
    const { timeline: _timeline, evidence: _evidence, interventionStatus: _intervention, interventionAuditComplete: _auditCoverage, sessionReadCoverage: _readCoverage, noRecoveryReadFacts: _reasonFacts, trajectoryIndexReads: _indexReads, plan, delivery: _delivery, judgment: _judgment, ownerRequest, ...state } = value;
    const json = JSON.stringify({ ...state, artifactStorage: 2, detailsRef, displayProjection: { schema: 1, effect: value.judgment?.effect ?? "unknown" },
      ...(ownerRequest ? { ownerRequest: { requestId: ownerRequest.requestId, revision: ownerRequest.revision, status: ownerRequest.status, reason: ownerRequest.reason, resumePhase: ownerRequest.resumePhase, createdAtMs: ownerRequest.createdAtMs } } : {}),
      plan: plan ? { digest: plan.digest, approvedAt: plan.approvedAt, actions: plan.actions.map(action => ({ actionId: action.actionId })) } : null });
    this.validateConfig(json);
    return json;
  }
  protected async hydrate(db: IDatabase, raw: string, forBootstrap = false): Promise<RecoveryStoredTask> {
    const value = JSON.parse(raw);
    delete value.ownerCardSyncPending;
    delete value.displayProjection;
    const legacy = value.artifactStorage !== 2;
    const { artifactStorage: _storage, detailsRef, resultDelivery: _oldQueue, pending_results: _oldResults, stoppedResultDelivery, ...state } = value;
    const details = legacy ? { ...value, interventionAuditComplete: undefined } : await this.get(detailsRef) as Pick<RecoveryStoredTask, "plan" | "judgment" | "delivery" | "evidence" | "interventionAuditComplete">;
    const { pending_results: _legacyQueue, resultDelivery: _legacyDelivery, stoppedResultDelivery: _legacyStopped, ...businessDetails } = details as typeof details & Record<string, unknown>;
    const task = { ...state, ...businessDetails, timeline: legacy ? [...value.timeline ?? []] : [], evidence: details.evidence ?? [] } as RecoveryStoredTask;
    if (!legacy) {
      const reports = await this.phaseReportOutputs(db, [value.taskId]);
      task.timeline.push(...await this.readPhaseEvents(reports.get(value.taskId) ?? []));
    }
    const interventionCalls = await this.readLedger(db, task, legacy);
    const intervention = recoveryInterventionStatus(interventionCalls, task.delivery?.delivery, task.timeline);
    task.noRecoveryReadFacts = noRecoveryReadFacts(interventionCalls);
    if (forBootstrap) task.trajectoryIndexReads = trajectoryIndexReads(interventionCalls);
    task.interventionStatus = intervention === "none" && !task.interventionAuditComplete ? "unknown" : intervention;
    for (const result of (stoppedResultDelivery ?? []) as LegacyStoppedResult[]) {
      if (task.timeline.some(event => event.event_id === `result-stopped-${result.resultVersion}`)) continue;
      task.timeline.push({ event_id: `result-stopped-${result.resultVersion}`, at_ms: result.stoppedAtMs, kind: "result", actor: "service",
        summary: "诊断结果回传失败，已达重试上限，停止自动回传", payload: { result_version: result.resultVersion,
          attempts: result.attempts, delivery_status: "exhausted", result_ref: { objectKey: result.objectKey, sha256: result.sha256 } } });
    }
    task.timeline.sort((a, b) => a.at_ms - b.at_ms);
    return task;
  }
  private limit(value: number): void { if (!Number.isSafeInteger(value) || value < 1 || value > 500) throw new Error("Invalid recovery query limit"); }
}
