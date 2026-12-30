import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { createAgentExecutionStep } from "../../services/repair/common/agent-execution.js";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { nowForDb } from "@avernet/clawweb-shared/server/db";
import {
  resolveTaskControlPlaneEnvironment,
  type AgentControlPlaneEnvironment,
} from "../../services/repair/common/task-control-plane.js";
import type { AgentExecution } from "../../services/repair/common/agent-execution.js";

export type TaskKind = "session_recovery" | "runtime_repair";
export type Capacity = "free" | "held" | "releasing";
export type Maintenance = "normal" | "owner_expiry" | "cleanup";
export interface Scheduled {
  taskId: string;
  status: string;
  quotaPool?: string;
  controlPlaneEnvironment?: AgentControlPlaneEnvironment;
  request: { target: { entity_id: string; bot_id: string; env: string } };
  execution?: AgentExecution & { dispatchState?: string };
  executionNo?: number;
  executionRetry?: { retryAt: number; executionId?: string };
  ownerCardExpiryUpdate?: unknown;
  effectResumeSlot?: { firstExecutionNo: number; lastExecutionNo?: number };
}
export function taskFinished(task: Pick<Scheduled, "status">) {
  return ["completed", "failed", "canceled"].includes(task.status);
}
export const CAPACITY_RETRY_MS = 30_000;
export type RecoveryScheduleRow = {
  id: number;
  task_id: string;
  task_type: TaskKind;
  owner_id: string;
  bot_id: string;
  target_env: string;
  control_plane_env: string;
  quota_pool: string | null;
  capacity_state: Capacity;
  execution_id: string | null;
  next_check_at_ms: number | null;
  capacity_retry_at_ms: number | null;
  effect_slot_held: number;
  maintenance_kind: Maintenance;
  version: number;
};
export type RecoveryScheduleCursor = { at: number; taskId: string };
/** Active scheduling projection. Call sync with the Task row locked. */
export abstract class TaskScheduleRepository<T extends Scheduled> {
  constructor(
    protected readonly db: IDatabase,
    readonly type: TaskKind,
  ) {}
  protected abstract nextCheck(
    db: IDatabase,
    task: T,
    capacity: Capacity,
    retryAt: number | null,
    now: number,
  ): Promise<{ at: number; kind: Maintenance } | null>;
  protected abstract unavailable(): Error;

  async row(taskId: string, db = this.db, lock = false): Promise<RecoveryScheduleRow | undefined> {
    return (
      await db.query<RecoveryScheduleRow>(
        "SELECT * FROM insight_session_recovery_schedule WHERE task_id = ? AND task_type = ?" +
          (lock && db.dbType !== "sqlite" ? " FOR UPDATE" : ""),
        [taskId, this.type],
      )
    )[0];
  }

  /** All Task writers use this one projection. No artifacts, RPC, fallback scan or history lives here. */
  async sync(
    db: IDatabase,
    task: T,
    options: { created?: boolean; released?: boolean; retryAt?: number | null; allowTerminalCreate?: boolean } = {},
  ): Promise<void> {
    const previous = await this.row(task.taskId, db);
    if (!previous && taskFinished(task) && !options.allowTerminalCreate) return;
    const now = Date.now();
    const environment = resolveTaskControlPlaneEnvironment(task);

    let capacity: Capacity = previous?.capacity_state ?? "free";
    const pendingReservation =
      task.status === "running" &&
      (!task.execution || task.execution.state === "ended") &&
      (options.created || (previous?.capacity_state === "held" && previous.execution_id === null));
    const executionChanged = task.execution && task.execution.executionId !== previous?.execution_id;
    if (options.created || executionChanged || (task.execution && task.execution.state !== "ended")) capacity = "held";
    if (capacity !== "free" && task.execution?.state === "ended") capacity = "releasing";
    const retainedRetry =
      task.status === "running" &&
      task.executionRetry?.retryAt &&
      task.executionRetry.executionId === task.execution?.executionId;
    if (pendingReservation || retainedRetry) capacity = "held";
    if (options.released) capacity = "free";
    if (taskFinished(task) && !task.execution && !task.executionNo) capacity = "free";
    if (taskFinished(task) && capacity === "free" && !task.effectResumeSlot && !task.ownerCardExpiryUpdate) {
      await db.exec("DELETE FROM insight_session_recovery_schedule WHERE task_id = ? AND task_type = ?", [
        task.taskId,
        this.type,
      ]);
      return;
    }
    const retryAt =
      options.retryAt !== undefined ? options.retryAt : executionChanged ? null : (previous?.capacity_retry_at_ms ?? null);
    const check = await this.nextCheck(db, task, capacity, retryAt, now);
    const values = [
      task.request.target.entity_id,
      task.request.target.bot_id,
      task.request.target.env,
      environment ?? "unknown",
      task.quotaPool ?? null,
      capacity,
      pendingReservation ? null : (task.execution?.executionId ?? null),
      check?.at ?? null,
      retryAt,
      task.effectResumeSlot ? 1 : 0,
      check?.kind ?? "normal",
    ];
    if (previous) {
      await db.exec(
        `UPDATE insight_session_recovery_schedule SET owner_id = ?, bot_id = ?, target_env = ?, control_plane_env = ?,
        quota_pool = ?, capacity_state = ?, execution_id = ?, next_check_at_ms = ?, capacity_retry_at_ms = ?,
        effect_slot_held = ?, maintenance_kind = ?, version = version + 1, gmt_modified = ? WHERE task_id = ? AND task_type = ?`,
        [...values, nowForDb(db.dbType), task.taskId, this.type],
      );
    } else {
      await db.exec(
        `INSERT INTO insight_session_recovery_schedule (task_type, task_id, owner_id, bot_id, target_env, control_plane_env,
        quota_pool, capacity_state, execution_id, next_check_at_ms, capacity_retry_at_ms, effect_slot_held, maintenance_kind, version)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)`,
        [this.type, task.taskId, ...values],
      );
    }
  }

  async due(
    environment: AgentControlPlaneEnvironment,
    cutoff: number,
    limit: number,
    cursor?: RecoveryScheduleCursor,
    scope = { sql: "1 = 1", params: [] as unknown[] },
    kind?: Maintenance,
  ) {
    const after = cursor ? "AND (next_check_at_ms > ? OR (next_check_at_ms = ? AND task_id > ?))" : "";
    return this.db.query<RecoveryScheduleRow>(
      `SELECT * FROM insight_session_recovery_schedule
      WHERE task_type = ? AND control_plane_env = ? ${kind ? "AND maintenance_kind = ?" : ""} AND next_check_at_ms <= ? AND ${scope.sql} ${after}
      ORDER BY next_check_at_ms, task_id LIMIT ?`,
      [
        this.type,
        environment,
        ...(kind ? [kind] : []),
        cutoff,
        ...scope.params,
        ...(cursor ? [cursor.at, cursor.at, cursor.taskId] : []),
        limit,
      ],
    );
  }

  /** Verify external exits without holding a transaction, then recheck the exact DB facts under the Task lock. */
  async reconcile(taskId: string, jobEnded: (jobId: string) => Promise<boolean>): Promise<boolean> {
    const [row] = await this.db.query<{ config_json: string }>(
      "SELECT config_json FROM ce_tasks WHERE task_id = ? AND task_type = ?",
      [taskId, this.type],
    );
    if (!row) return false;
    const task = JSON.parse(row.config_json) as T;
    const schedule = await this.row(taskId);
    if (!schedule && !taskFinished(task)) throw this.unavailable();
    if (task.execution && task.execution.state !== "ended" && !taskFinished(task)) return false;
    type Step = {
      step_id: string;
      step_no: number;
      status: string;
      error_code: string | null;
      bot_run_id: string | null;
      bot_response_json: string | null;
      ext_json: string | null;
    };
    const readSteps = (db: IDatabase, lock = false) =>
      db.query<Step>(
        `SELECT step_id, step_no, status, error_code, bot_run_id, bot_response_json, ext_json
      FROM ce_steps WHERE task_id = ? AND step_no < 0 AND step_type = 'agent_execution' ORDER BY step_no${lock && db.dbType !== "sqlite" ? " FOR UPDATE" : ""}`,
        [taskId],
      );
    const steps = await readSteps(this.db);
    const neverDispatched = task.execution?.dispatchState === "not_sent" && !task.execution.jobId;
    if (task.execution && !neverDispatched && !steps.some((step) => Number(step.step_no) === -(task.executionNo ?? 0)))
      return false;
    if (!task.execution && !steps.length) return true;
    const confirmed = new Map<string, string>();
    for (const step of steps) {
      const metadata = JSON.parse(step.ext_json ?? "{}");
      const proof = metadata.recoveryExit;
      if (
        proof &&
        ["not_sent", "provider_terminal"].includes(proof.kind) &&
        proof.jobId === step.bot_run_id &&
        proof.executionId === (metadata.executionId ?? null)
      )
        continue;
      if (step.error_code === "RECOVERY_TERMINATED_BEFORE_DISPATCH") continue;
      const cancellation = JSON.parse(step.bot_response_json ?? "{}").evolve_cancel?.status;
      if (cancellation === "remote_stopped") continue;
      // Dispatch exceptions do not establish that no remote job was created.
      if (neverDispatched && !step.bot_run_id && Number(step.step_no) === -(task.executionNo ?? 0)) {
        confirmed.set(step.step_id, "not_sent");
        continue;
      }
      // A late AIS job cannot use a revoked ticket. This proves only local invalidation, not remote exit.
      if (this.type === "session_recovery" && step.status === "failed" &&
          step.error_code === "AIS_DISPATCH_FAILED" && !step.bot_run_id && metadata.executionId) {
        const execution = task.execution;
        const attempt = -Number(step.step_no);
        const revoked = proof?.kind === "ticket_invalidated" && proof.executionId === metadata.executionId && !proof.jobId;
        if (attempt < (task.executionNo ?? 0) && revoked) continue;
        if (attempt === task.executionNo && execution?.state === "ended" && execution.invalidatedAt != null &&
            execution.dispatchState === "unknown" && !execution.jobId &&
            execution.executionId === metadata.executionId && task.executionRetry?.executionId === execution.executionId) {
          if (!revoked) confirmed.set(step.step_id, "ticket_invalidated");
          continue;
        }
      }
      if (step.status === "succeeded") continue;
      // failed can be synthesized by the lease monitor. Verify the provider instead of treating it as exit proof.
      if (!step.bot_run_id || !(await jobEnded(step.bot_run_id))) return false;
      confirmed.set(step.step_id, "provider_terminal");
    }
    return this.db.transaction(async (db) => {
      const [latest] = await db.query<{ config_json: string }>(
        `SELECT config_json FROM ce_tasks WHERE task_id = ? AND task_type = ?
        ${db.dbType === "sqlite" ? "" : "FOR UPDATE"}`,
        [taskId, this.type],
      );
      if (
        !latest ||
        latest.config_json !== row.config_json ||
        JSON.stringify(await readSteps(db, true)) !== JSON.stringify(steps)
      )
        return false;
      const current = await this.row(taskId, db);
      if (schedule && (!current || Number(current.version) !== Number(schedule.version) || current.id !== schedule.id))
        return false;
      // Keep exit evidence on its own execution Step so later generations never depend on an expired provider record.
      if (neverDispatched && task.executionNo && !steps.some((step) => Number(step.step_no) === -task.executionNo!)) {
        const contract = await createAgentExecutionStep(new EvolveRepository(db), {
          taskId,
          executionId: task.execution!.executionId,
          executionNo: task.executionNo,
          handler: this.type,
        });
        await db.exec(
          "UPDATE ce_steps SET status = 'canceled', error_code = 'RECOVERY_TERMINATED_BEFORE_DISPATCH' WHERE step_id = ?",
          [contract.stepId],
        );
      }
      for (const step of steps) {
        const kind = confirmed.get(step.step_id);
        if (!kind) continue;
        const metadata = JSON.parse(step.ext_json ?? "{}");
        metadata.recoveryExit = { kind, jobId: step.bot_run_id, executionId: metadata.executionId ?? null };
        await db.exec("UPDATE ce_steps SET ext_json = ? WHERE step_id = ?", [JSON.stringify(metadata), step.step_id]);
      }
      // The next automatic round owns a durable reservation identified by Task + firstExecutionNo.
      // Confirmation of the previous execution must not return that new reservation.
      const reserved =
        current?.capacity_state === "held" &&
        current.execution_id === null &&
        task.status === "running" &&
        ((!task.execution && !task.executionNo) ||
          (task.effectResumeSlot?.lastExecutionNo === undefined &&
            task.effectResumeSlot?.firstExecutionNo === (task.executionNo ?? 0) + 1));
      const retrying =
        task.status === "running" &&
        task.executionRetry?.retryAt &&
        task.executionRetry.executionId === task.execution?.executionId;
      if (schedule && !reserved && !retrying) await this.sync(db, task, { released: true });
      return true;
    });
  }

  /** Leave failed work retryable without letting it monopolize every bounded due scan. */
  async retryFailedCheck(taskId: string, id: number, version: number): Promise<void> {
    await this.db.exec(
      `UPDATE insight_session_recovery_schedule SET next_check_at_ms = ?, version = version + 1,
      gmt_modified = ? WHERE task_id = ? AND id = ? AND version = ? AND task_type = ?`,
      [Date.now() + CAPACITY_RETRY_MS, nowForDb(this.db.dbType), taskId, id, version, this.type],
    );
  }

  async refresh(taskId: string, expectedVersion?: number): Promise<void> {
    await this.db.transaction(async (db) => {
      const [row] = await db.query<{ config_json: string }>(
        `SELECT config_json FROM ce_tasks WHERE task_id = ? AND task_type = ?
        ${db.dbType === "sqlite" ? "" : "FOR UPDATE"}`,
        [taskId, this.type],
      );
      if (!row) return;
      const current = await this.row(taskId, db);
      if (!current || (expectedVersion !== undefined && Number(current.version) !== expectedVersion)) return;
      await this.sync(db, JSON.parse(row.config_json));
    });
  }
}
