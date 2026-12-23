import { createHash, randomUUID } from "node:crypto";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";
import type { ArtifactRef } from "./task-artifact-store.js";

const hash = (value: string) => createHash("sha256").update(value).digest("hex");
const table = "insight_session_recovery_plan_observation";

function scope(task: RecoveryStoredTask, at: number) {
  const day = new Date(at + 8 * 3600000).toISOString().slice(0, 10);
  const { entity_id: owner, bot_id: bot, env } = task.request.target;
  const plane = task.controlPlaneEnvironment;
  const card = hash(JSON.stringify([plane, owner, day]));
  return { day, card, plane, owner, bot, env };
}

type RecordRow = {
  task_id: string; first_task_id: string; issue_id: string; observed_at_ms: number;
  operation: "create" | "append" | "merge";
};
type PendingRow = Pick<RecordRow, "task_id" | "issue_id"> & {
  artifact_ref: string; sessions: number;
};

function pendingSql(db: IDatabase) {
  const approval = db.dbType === "sqlite" ? "JSON_TYPE(t.config_json, '$.plan.approvedAt') = 'null'"
    : "JSON_TYPE(JSON_EXTRACT(t.config_json, '$.plan.approvedAt')) = 'NULL'";
  return `t.status = 'waiting_owner' AND JSON_EXTRACT(t.config_json, '$.status') = 'waiting_owner'
    AND ${approval} AND JSON_EXTRACT(t.config_json, '$.ownerDeadlineAt') > ?`;
}

/** The observation ledger never writes Task, Step or scheduling state. */
export class SessionRecoveryPlanObservations {
  constructor(private readonly db: IDatabase,
    readonly put: (taskId: string, payload: unknown) => Promise<ArtifactRef>,
    readonly get: (ref: ArtifactRef) => Promise<unknown>) {}

  async candidates(task: RecoveryStoredTask, at: number) {
    const { card, bot, env } = scope(task, at);
    // One pending representative per issue. Closed members still count towards historical impact.
    return this.db.query<PendingRow>(
      `SELECT o.task_id, o.issue_id, o.artifact_ref, issues.sessions
       FROM (SELECT MAX(CASE WHEN ${pendingSql(this.db)} THEN m.id END) AS representative,
                    COUNT(DISTINCT m.session_hash) AS sessions
             FROM ${table} m JOIN ce_tasks t ON t.task_id = m.task_id AND t.task_type = 'session_recovery'
             WHERE m.card_id = ? AND m.bot_id = ? AND m.target_env = ?
             GROUP BY m.issue_id) issues
       JOIN ${table} o ON o.id = issues.representative
       ORDER BY o.id DESC LIMIT 8`, [at, card, bot, env]);
  }

  async find(taskId: string, db = this.db) {
    const [row] = await db.query<RecordRow>(
      `SELECT task_id, operation, first_task_id, issue_id, observed_at_ms FROM ${table} WHERE task_id = ?`, [taskId]);
    return row;
  }

  async record(task: RecoveryStoredTask, at: number, mergeInto: string | null, ref: ArtifactRef, now: number) {
    const { day, card, plane, owner, bot, env } = scope(task, at);
    return this.db.transaction(async tx => {
      const lock = tx.dbType === "sqlite" ? "" : " FOR UPDATE";
      const [current] = await tx.query<{ task_id: string }>(
        `SELECT t.task_id FROM ce_tasks t WHERE t.task_id = ? AND t.task_type = 'session_recovery'
           AND ${pendingSql(tx)}${lock}`, [task.taskId, now]);
      if (!current || await this.find(task.taskId, tx)) return;
      // Lock a still-pending member, retaining the original link even after its own approval expires.
      const [source] = mergeInto ? await tx.query<{ first_task_id: string }>(
        `SELECT o.first_task_id FROM ${table} o JOIN ce_tasks t ON t.task_id = o.task_id AND t.task_type = 'session_recovery'
         WHERE o.card_id = ? AND o.bot_id = ? AND o.target_env = ? AND o.issue_id = ?
           AND ${pendingSql(tx)} ORDER BY o.id DESC LIMIT 1${lock}`, [card, bot, env, mergeInto, now]) : [];
      const first = source?.first_task_id;
      const issue = first && mergeInto ? mergeInto : randomUUID();
      const insert = async (operation: RecordRow["operation"]) => {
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
