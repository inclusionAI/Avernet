import { createHash } from "node:crypto";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { nowForDb } from "@avernet/clawweb-shared/server/db";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import type { ObjectStore } from "../../services/object-storage/oss-object-store.js";
import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import { AgentToolCallRepository, type AgentToolCall } from "./agent-tool-call-repository.js";
import { sessionReadCoverage } from "../../services/repair/common/session-read-coverage.js";
export type RecoveryArtifactStore = Required<Pick<ObjectStore, "getObject" | "putObject">>;
export type ArtifactRef = { objectKey: string; sha256: string };
const phases = ["assess", "observe", "plan", "apply", "verify"] as const;
import type {
  ExecutionTask,
  RecoveryExecutionControl,
  RecoveryExecution,
  RecoveryTimelineEvent,
} from "../../services/repair/common/execution-contracts.js";
import type { TaskScheduleRepository, TaskKind } from "./task-schedule-repository.js";

export abstract class TaskArtifactStore<T extends ExecutionTask> {
  abstract readonly schedule: TaskScheduleRepository<T>;
  protected abstract hydrate(db: IDatabase, raw: string, forBootstrap?: boolean): Promise<T>;
  constructor(
    protected readonly db: IDatabase,
    protected readonly tasks: EvolveRepository,
    private readonly artifacts: RecoveryArtifactStore,
    protected readonly type: TaskKind,
  ) {}
  async updateExecution(
    taskId: string,
    change: (current: RecoveryExecutionControl) => RecoveryExecution | undefined,
  ): Promise<RecoveryExecutionControl | null> {
    return this.db.transaction(async (tx) => {
      const raw = await this.lock(tx, taskId);
      if (!raw) return null;
      const state = JSON.parse(raw);
      const control: RecoveryExecutionControl = {
        taskId,
        version: state.version,
        status: state.status,
        execution: state.execution,
      };
      const execution = change(control);
      if (!execution) return control;
      // Preserve the latest raw config, including artifact references and scheduler/notification facts.
      state.execution = execution;
      state.version++;
      const json = JSON.stringify(state);
      this.validateConfig(json);
      await tx.exec("UPDATE ce_tasks SET config_json = ?, gmt_modified = ? WHERE task_id = ?", [
        json,
        nowForDb(tx.dbType),
        taskId,
      ]);
      if (
        (control.execution?.state === "ended") !== (execution.state === "ended") ||
        control.execution?.executionId !== execution.executionId
      )
        await this.schedule.sync(tx, state);
      return { ...control, version: state.version, execution };
    });
  }

  async find(taskId: string, options: { forBootstrap?: boolean } = {}): Promise<T | null> {
    const row = await this.tasks.findTask(taskId);
    return row?.task_type === this.type ? this.hydrate(this.db, row.config_json, options.forBootstrap) : null;
  }
  protected async phaseReportOutputs(db: IDatabase, taskIds: string[]): Promise<Map<string, string[]>> {
    const reports = new Map<string, string[]>();
    if (!taskIds.length) return reports;
    const placeholders = taskIds.map(() => "?").join(", ");
    const rows = await db.query<{ task_id: string; output_json: string }>(
      `SELECT task_id, output_json FROM ce_steps WHERE task_id IN (${placeholders}) AND step_type LIKE '${this.type}%' AND output_json IS NOT NULL ORDER BY step_no`,
      taskIds,
    );
    for (const row of rows) {
      const task = reports.get(row.task_id) ?? [];
      task.push(row.output_json);
      reports.set(row.task_id, task);
    }
    return reports;
  }
  protected async readPhaseEvents(outputs: string[]): Promise<RecoveryTimelineEvent[]> {
    const events: RecoveryTimelineEvent[] = [];
    for (const output of outputs) {
      const ref = JSON.parse(output) as ArtifactRef;
      if (ref.objectKey) events.push(...((await this.get(ref)) as { events: RecoveryTimelineEvent[] }).events);
    }
    return events;
  }
  async appendNotification(taskId: string, event: RecoveryTimelineEvent): Promise<boolean> {
    if (event.kind !== "notification" || containsSecret(JSON.stringify(event)))
      throw new Error("Invalid recovery notification event");
    return this.appendEvent(taskId, event);
  }
  protected async appendEvent(taskId: string, event: RecoveryTimelineEvent): Promise<boolean> {
    return this.db.transaction(async (tx) => {
      const raw = await this.lock(tx, taskId);
      if (!raw) throw new Error("Recovery task not found during audit");
      const task = await this.hydrate(tx, raw);
      if (task.timeline.some((item) => item.event_id === event.event_id)) return false;
      const stored = JSON.parse(raw);
      if (stored.artifactStorage !== 2) throw new Error("Recovery task requires artifact storage before audit");
      await this.savePhase(tx, task, stored.detailsRef, [event]);
      return true;
    });
  }
  protected async lock(tx: IDatabase, taskId: string): Promise<string | undefined> {
    return (
      await tx.query<{ config_json: string }>(
        `SELECT config_json FROM ce_tasks WHERE task_id = ? AND task_type = ?${tx.dbType === "sqlite" ? "" : " FOR UPDATE"}`,
        [taskId, this.type],
      )
    )[0]?.config_json;
  }
  protected validateConfig(json: string): void {
    if (Buffer.byteLength(json, "utf8") > 60000) throw new Error("Recovery current state exceeds Task config capacity");
    if (containsSecret(json)) throw new Error("Recovery task state must not contain credentials");
  }
  protected async preparePhase(
    tx: IDatabase,
    value: T,
    details: ArtifactRef,
    added: RecoveryTimelineEvent[],
    results: Array<ArtifactRef & { resultVersion: number }> = [],
  ) {
    const stepNo = phases.indexOf(value.phase) + 1,
      stepId = `${value.taskId}-${stepNo}`;
    const row = (
      await tx.query<{ output_json: string | null }>("SELECT output_json FROM ce_steps WHERE step_id = ?", [stepId])
    )[0];
    const oldRef = row?.output_json ? JSON.parse(row.output_json) : null;
    const previous = oldRef?.objectKey
      ? ((await this.get(oldRef)) as { events: RecoveryTimelineEvent[]; results?: ArtifactRef[] })
      : { events: [] };
    const report = await this.put(
      value.taskId,
      {
        events: [
          ...previous.events,
          ...added.filter((event) => !previous.events.some((item) => item.event_id === event.event_id)),
        ],
        details,
        results: [
          ...(previous.results ?? []),
          ...results.map(({ objectKey, sha256, resultVersion }) => ({ objectKey, sha256, resultVersion })),
        ],
      },
      oldRef,
    );
    return async (connection: IDatabase, verifyPhase = false) => {
      if (verifyPhase) {
        // Notification and delivery audit events can advance a phase without changing task.version.
        const [latest] = await connection.query<{ output_json: string | null }>(
          "SELECT output_json FROM ce_steps WHERE step_id = ?" + (connection.dbType === "sqlite" ? "" : " FOR UPDATE"),
          [stepId],
        );
        if (row?.output_json !== latest?.output_json) return false;
      }
      if (!row)
        await new EvolveRepository(connection).createStep({
          taskId: value.taskId,
          stepId,
          stepType: `${this.type}_${value.phase}`,
          stepNo,
          command: this.type,
        });
      const status = value.status === "completed" ? "succeeded" : value.status === "failed" ? "failed" : value.status;
      await connection.exec(
        "UPDATE ce_steps SET output_json = ?, summary = ?, status = ?, gmt_modified = ? WHERE step_id = ?",
        [
          JSON.stringify(report),
          value.judgment?.summary ?? value.plan?.summary ?? null,
          status,
          nowForDb(connection.dbType),
          stepId,
        ],
      );
      await connection.exec(
        "UPDATE ce_steps SET status = 'succeeded' WHERE task_id = ? AND step_no > 0 AND step_no < ? AND status NOT IN ('succeeded','failed','canceled')",
        [value.taskId, stepNo],
      );
      return true;
    };
  }
  protected async savePhase(
    tx: IDatabase,
    value: T,
    details: ArtifactRef,
    added: RecoveryTimelineEvent[],
    results: Array<ArtifactRef & { resultVersion: number }> = [],
  ) {
    const save = await this.preparePhase(tx, value, details, added, results);
    await save(tx);
  }
  protected async readLedger(db: IDatabase, task: T, legacy = false) {
    const audit = new AgentToolCallRepository(db, this.type);
    const interventionCalls: AgentToolCall[] = [];
    let afterId = 0;
    for (;;) {
      const calls = await audit.listToolCalls(task.taskId, { ...(afterId ? { afterId } : {}), limit: 500 });
      interventionCalls.push(...calls);
      for (const call of calls) {
        afterId = call.id;
        if (!["succeeded", "failed", "unknown", "canceled"].includes(call.status)) continue;
        const result = (call.result ?? {}) as Record<string, unknown>,
          request = (call.request ?? {}) as Record<string, unknown>;
        const evidenceId = `evidence-${call.callId}`;
        if (!task.evidence.some((item) => item.evidence_id === evidenceId))
          task.evidence.push({
            evidence_id: evidenceId,
            tool_call_id: call.callId,
            source: call.toolName,
            location: typeof result.source === "string" ? result.source : `tool-call:${call.callId}`,
            excerpt: JSON.stringify(result).slice(0, 2000),
          });
        const timestamp =
          typeof result.recorded_at_ms === "number"
            ? result.recorded_at_ms
            : typeof call.gmtCreate === "number"
              ? call.gmtCreate * 1000
              : Date.parse(call.gmtCreate);
        if (
          legacy &&
          task.timeline.some((event) => event.event_id === call.callId || event.payload.tool_call_id === call.callId)
        )
          continue;
        task.timeline.push({
          event_id: call.callId,
          at_ms: timestamp,
          kind: "operation",
          actor: "agent",
          summary: String(request.purpose ?? call.toolName),
          payload: {
            tool_call_id: call.callId,
            tool_name: call.toolName,
            request,
            result: {
              status: result.status,
              recorded_at_ms: result.recorded_at_ms,
              delivery_confirmed: result.delivery_confirmed,
              session_id: result.session_id,
              delivery_key: result.delivery_key,
              message: result.message,
              initial_message: result.initial_message,
              finished_at_ms: result.finished_at_ms,
              owner_request_id: result.owner_request_id,
              dry_run: result.dry_run,
              dispatched: result.dispatched,
              error: result.error,
            },
            status: call.status,
            evidence_id: evidenceId,
            raw_tool_call_id: call.callId,
          },
        });
      }
      if (calls.length < 500) break;
    }
    task.sessionReadCoverage = sessionReadCoverage(interventionCalls);
    return interventionCalls;
  }
  protected async put(taskId: string, payload: unknown, previous?: ArtifactRef | null): Promise<ArtifactRef> {
    const content = Buffer.from(JSON.stringify(payload));
    if (content.length > 1024 * 1024 || containsSecret(content.toString()))
      throw new Error("Invalid recovery artifact: capacity or credential constraint");
    const sha256 = createHash("sha256").update(content).digest("hex");
    if (previous?.sha256 === sha256) return previous;
    // The shared Evolve artifact credentials grant access under evolution/.
    const objectKey = `evolution/${this.type.replace("_", "-")}/${taskId}/${sha256}.json`;
    await this.artifacts.putObject(objectKey, content, "application/json");
    return { objectKey, sha256 };
  }
  protected async get(ref: ArtifactRef): Promise<unknown> {
    const object = await this.artifacts.getObject(ref.objectKey);
    if (object.content.length > 1024 * 1024 || createHash("sha256").update(object.content).digest("hex") !== ref.sha256)
      throw new Error("Recovery artifact digest mismatch");
    return JSON.parse(object.content.toString());
  }
}
