import { setTimeout as delay } from "node:timers/promises";
import { DistributedLockRepository } from "@avernet/clawweb-shared/server/repositories/distributed-lock-repository";
import { DistributedLockService } from "@avernet/clawweb-shared/server/services/distributed-lock";
import { createHash, randomUUID } from "node:crypto";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";
import type { ArtifactRef } from "./task-artifact-store.js";

const hash = (value: string) => createHash("sha256").update(value).digest("hex");
const table = "insight_session_recovery_plan_observation";

export type PlanNotificationMode = "observe" | "send";

export const planCardDay = (at: number) => new Date(at + 8 * 3600000).toISOString().slice(0, 10);

function scope(task: RecoveryStoredTask, at: number, mode: PlanNotificationMode) {
  const day = planCardDay(at);
  const { entity_id: owner, bot_id: bot, env } = task.request.target;
  const plane = task.controlPlaneEnvironment;
  const card = hash(JSON.stringify([plane, owner, day, mode]));
  return { day, card, plane, owner, bot, env };
}

export type PlanRecord = {
  card_id: string;
  task_id: string; first_task_id: string; issue_id: string; observed_at_ms: number;
  operation: "create" | "append" | "merge";
};
type PendingRow = Pick<PlanRecord, "task_id" | "issue_id"> & {
  id: number | string; artifact_ref: string; sessions: number;
};

function pendingSql(db: IDatabase) {
  const approval = db.dbType === "sqlite" ? "JSON_TYPE(t.config_json, '$.plan.approvedAt') = 'null'"
    : "JSON_TYPE(JSON_EXTRACT(t.config_json, '$.plan.approvedAt')) = 'NULL'";
  return `t.status = 'waiting_owner' AND JSON_EXTRACT(t.config_json, '$.status') = 'waiting_owner'
    AND ${approval} AND JSON_EXTRACT(t.config_json, '$.ownerDeadlineAt') > ?`;
}

/** The observation ledger never writes Task, Step or scheduling state. */
export class SessionRecoveryPlanObservations {
  private readonly locks: DistributedLockService;
  constructor(private readonly db: IDatabase,
    readonly put: (taskId: string, payload: unknown) => Promise<ArtifactRef>,
    readonly get: (ref: ArtifactRef) => Promise<unknown>) {
    this.locks = new DistributedLockService(new DistributedLockRepository(db));
  }

  async candidates(task: RecoveryStoredTask, at: number, mode: PlanNotificationMode,
    before: PendingRow["id"] | undefined, collected: string[]) {
    const { card, bot, env } = scope(task, at, mode);
    // Count impact once per issue, including closed members. Only pending members supply summaries.
    const exclude = collected.length ? `AND issue_id NOT IN (${collected.map(() => "?").join(", ")})` : "";
    return this.db.query<PendingRow>(
      `SELECT m.id, m.task_id, m.issue_id, m.artifact_ref, issues.sessions
       FROM (SELECT card_id, bot_id, target_env, issue_id, COUNT(DISTINCT session_hash) AS sessions
             FROM ${table} WHERE card_id = ? AND bot_id = ? AND target_env = ? ${exclude}
             GROUP BY card_id, bot_id, target_env, issue_id) issues
       JOIN ${table} m ON m.card_id = issues.card_id AND m.bot_id = issues.bot_id
         AND m.target_env = issues.target_env AND m.issue_id = issues.issue_id
       JOIN ce_tasks t ON t.task_id = m.task_id AND t.task_type = 'session_recovery'
       WHERE ${pendingSql(this.db)} ${before === undefined ? "" : "AND m.id < ?"}
       ORDER BY m.id DESC LIMIT 8`, [card, bot, env, ...collected, at, ...(before === undefined ? [] : [before])]);
  }

  // Serialize delivery across service instances. No DB transaction spans a network call.
  async withCard(task: RecoveryStoredTask, at: number, run: (assertHeld: () => void) => Promise<void>) {
    const { plane, owner, card } = scope(task, at, "send");
    const deadline = Date.now() + 15000;
    do {
      const lease = await this.locks.withLease({ environment: plane!, scene: "session_recovery_plan_card",
        tenantId: owner, resourceKey: card, leaseMs: 30000, renewEveryMs: 10000 }, lock => {
        if (Date.now() >= deadline) throw new Error("Plan card is busy");
        return run(() => lock.assertHeld());
      });
      if (lease.acquired) return;
      await delay(150);
    } while (Date.now() < deadline);
    throw new Error("Plan card is busy");
  }

  async stillPending(taskId: string, now: number, db = this.db, lock: "" | " FOR UPDATE" = "") {
    const [row] = await db.query<{ task_id: string }>(
      `SELECT t.task_id FROM ce_tasks t WHERE t.task_id = ? AND t.task_type = 'session_recovery'
         AND ${pendingSql(db)}${lock}`, [taskId, now]);
    return !!row;
  }

  // Include the creator and earlier members of this issue even when no longer actionable.
  // Their delivery receipts establish whether a card exists and which task was notified first.
  async cardMembers(record: PlanRecord, now: number) {
    return this.db.query<{ task_id: string; issue_id: string; session_hash: string;
      create_slot: number | null; pending: number }>(
      `SELECT m.task_id, m.issue_id, m.session_hash, m.create_slot,
              CASE WHEN ${pendingSql(this.db)} THEN 1 ELSE 0 END AS pending
       FROM ${table} m JOIN ce_tasks t ON t.task_id = m.task_id AND t.task_type = 'session_recovery'
       WHERE m.card_id = ? AND (m.create_slot = 1 OR m.issue_id = ? OR t.status = 'waiting_owner')
       ORDER BY m.id`, [now, record.card_id, record.issue_id]);
  }

  // Only the reservation belonging to this attempt can be withdrawn, before dispatch is possible.
  async discardUnsent(record: PlanRecord) {
    await this.db.exec(`DELETE FROM ${table} WHERE task_id = ? AND card_id = ? AND issue_id = ?`,
      [record.task_id, record.card_id, record.issue_id]);
  }

  async find(taskId: string, db = this.db) {
    const [row] = await db.query<PlanRecord>(
      `SELECT task_id, card_id, operation, first_task_id, issue_id, observed_at_ms FROM ${table} WHERE task_id = ?`, [taskId]);
    return row;
  }

  async record(task: RecoveryStoredTask, at: number, mergeInto: string | null, ref: ArtifactRef, now: number, mode: PlanNotificationMode) {
    const { day, card, plane, owner, bot, env } = scope(task, at, mode);
    return this.db.transaction(async tx => {
      const lock = tx.dbType === "sqlite" ? "" : " FOR UPDATE";
      if (!await this.stillPending(task.taskId, now, tx, lock) || await this.find(task.taskId, tx)) return;
      // Lock a still-pending member, retaining the original link even after its own approval expires.
      const [source] = mergeInto ? await tx.query<Pick<PlanRecord, "first_task_id" | "issue_id">>(
        `SELECT o.first_task_id, o.issue_id FROM ${table} o JOIN ce_tasks t ON t.task_id = o.task_id AND t.task_type = 'session_recovery'
         WHERE o.card_id = ? AND o.bot_id = ? AND o.target_env = ? AND o.issue_id = ?
           AND ${pendingSql(tx)} ORDER BY o.id DESC LIMIT 1${lock}`, [card, bot, env, mergeInto, now]) : [];
      const first = source?.first_task_id;
      const issue = source?.issue_id ?? randomUUID();
      const insert = async (operation: PlanRecord["operation"]) => {
        // Only creation occupies the unique daily slot. NULL allows any number of later observations.
        const conflict = tx.dbType === "sqlite" ? "ON CONFLICT(card_id, create_slot) DO NOTHING" : "ON DUPLICATE KEY UPDATE id = id";
        await tx.exec(`INSERT INTO ${table} (task_id, owner_id, bot_id, target_env, control_plane_env, day_key,
          card_id, create_slot, issue_id, first_task_id, session_hash, operation, observed_at_ms, artifact_ref)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ${operation === "create" ? conflict : ""}`,
          [task.taskId, owner, bot, env, plane, day, card, operation === "create" ? 1 : null, issue,
            first ?? task.taskId, hash(task.request.session_key), operation, at, JSON.stringify(ref)]);
      };
      await insert(first ? "merge" : "create");
      if (!first && !await this.find(task.taskId, tx)) await insert("append");
      return this.find(task.taskId, tx);
    });
  }
}
