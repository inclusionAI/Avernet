/**
 * Repository for bot_workflow_permissions table — bot-to-workflow access control.
 * Read queries do NOT filter by env (workflows are shared across environments).
 * Write operations still record env for future extensibility.
 */
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { getCurrentEnv } from "@avernet/clawweb-shared/server/env";
import { exactText } from "../db/exact-text.js";
import { checkBotWorkflowExecutePermission, type BotExecuteDecision } from "./bot-workflow-execute-permission.js";
import type { BotDirectory, DirectoryBot, ExactBotMembershipDirectory } from "../services/bot-directory.js";
import type { RunViewBot, RunViewPermissions, RunViewScope } from "../services/run-view-permissions.js";

export type BotWorkflowPermissionRow = {
  id: number;
  bot_id: string | null;
  bot_owner_id: string;
  workflow_id: string;
  env: string;
  can_view: number;
  can_execute: number;
  can_edit: number;
  gmt_create: number;
  gmt_modified: number;
};

export type BotWorkflowPermissionUpsert = {
  bot_id: string | null;
  bot_owner_id: string;
  workflow_id: string;
  can_view: number;
  can_execute: number;
  can_edit: number;
};

export type BotWorkflowPermissionVersionRow = BotWorkflowPermissionRow & {
  binding_enabled: number | null;
  version_mode: "follow" | "lock" | null;
  primary_release_id: string | null;
  binding_revision: string | null;
  /** A future service-Bot publication target; never an execution selector. */
  pending_release_id?: string | null;
};

export type BotWorkflowPermissionVersionInput = {
  binding_enabled: 0 | 1;
  version_mode: "follow" | "lock";
  primary_release_id: string | null;
  expected_revision: string | null;
};

export class InvalidWorkflowVersionConfiguration extends Error {}
export class WorkflowBindingAccessDenied extends Error {}
export class WorkflowVersionConfigurationConflict extends Error {}
export class BotPermissionAlreadyExists extends Error {}

export type WorkflowReleaseValidator = (workflowId: string, releaseId: string) => Promise<boolean>;

type BotIdentity = { botId: string; ownerId: string };
type BindingPrincipal = BotIdentity & { actorId: string; env: string };
type BindingRole = { botType: 'personal' | 'service'; canManage: boolean };

export type WorkflowBindingTarget = Readonly<{
  permissionId: string; workflowId: string; expectedRevision: string;
  primaryReleaseId: string; targetReleaseId: string;
}>;

/** Supplied by the host that owns the Bot catalog. Never infer a role or type from a client claim. */
export interface WorkflowBindingTargets {
  environment: string;
  resolveTarget(input: BindingPrincipal, tx?: IDatabase): Promise<BindingRole | null>;
  canFollowPublished?(target: BotIdentity): Promise<boolean>;
  /** Store only a future selection in the existing Bot draft metadata. The transaction
   * already holds the exact grant and rechecked Bot management permission. Equal
   * primary/target IDs cancel that permission's pending selection. */
  stageFixedRelease?(tx: IDatabase, target: BindingPrincipal, selection: WorkflowBindingTarget): Promise<boolean>;
  readFixedReleaseTarget?(target: BindingPrincipal, permissionId: string): Promise<WorkflowBindingTarget | null>;
  serviceBots(tx: IDatabase, targets: ReadonlyArray<BotIdentity>): Promise<ReadonlyArray<BotIdentity>>;
}

export type WorkflowBindingAccess = BindingPrincipal & BindingRole & { grant: BotWorkflowPermissionVersionRow };

/** View scope for a user on a specific workflow. */
export type WorkflowViewScope =
  | "all" // user can view all runs of this workflow
  | "deny" // user has no view permission
  | { botIds: string[] }; // user can only view runs from these specific bot_ids

const SELECT_COLUMNS = "id, bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified" as const;

const VERSION_CONFIG_COLUMNS = `${SELECT_COLUMNS}, binding_enabled, version_mode,
  CAST(primary_release_id AS CHAR) AS primary_release_id, CAST(binding_revision AS CHAR) AS binding_revision`;

const isExactBotPermission = (row: Pick<BotWorkflowPermissionRow, "bot_id" | "bot_owner_id">) =>
  Boolean(row.bot_id?.trim() && row.bot_id.trim() !== "*" && row.bot_owner_id.trim() && row.bot_owner_id.trim() !== "*");

const normalizeVersionConfiguration = (row: BotWorkflowPermissionVersionRow) => ({
  ...row,
  primary_release_id: row.primary_release_id == null ? null : String(row.primary_release_id),
  binding_revision: row.binding_revision == null ? null : String(row.binding_revision),
});

/** v175 is operator-managed on shared databases. Legacy renames must not
 * require that migration. Do not suppress permission, lock or syntax errors. */
async function linkedPhase(tx: IDatabase, id: string): Promise<string | undefined> {
  const mysql = tx.dialect.driver === 'mysql2';
  try {
    const [link] = await tx.query<{ phase: string }>(`SELECT phase FROM workflow_instance_rollouts
      WHERE permission_id = CAST(? AS ${mysql ? 'SIGNED' : 'INTEGER'})${mysql ? ' FOR UPDATE' : ''}`, [id]);
    return link?.phase;
  } catch (error) {
    const { code, errno, message } = error as { code?: string; errno?: number; message?: string };
    if (tx.dbType === 'sqlite' && code === 'SQLITE_ERROR' && message === 'no such table: workflow_instance_rollouts') return;
    if (mysql && (code === 'ER_NO_SUCH_TABLE' || errno === 1146)
      && /^Table '[^']+\.workflow_instance_rollouts' doesn't exist$/i.test(message ?? '')) return;
    throw error;
  }
}

export class BotWorkflowPermissionRepository implements RunViewPermissions {
  constructor(
    private db: IDatabase,
    private botDirectory?: Pick<BotDirectory, "listBots">,
    private exactMemberships?: ExactBotMembershipDirectory,
    readonly bindingTargets?: WorkflowBindingTargets,
  ) {}

  /** Rebind persistence without dropping the host's permission-policy dependencies. */
  withDatabase(db: IDatabase): BotWorkflowPermissionRepository {
    return new BotWorkflowPermissionRepository(db, this.botDirectory, this.exactMemberships, this.bindingTargets);
  }

  /** Web users inherit only exact Bot grants, never the Bot owner's personal grants.
   * Directory failures remove this additional access path; direct grants still work.
   * Do not cache relationships here: membership removal must take effect on the next check.
   */
  private async inheritedGrants(
    userId: string,
    workflowId?: string,
    identityMatch: "legacy" | "exact" = "legacy",
  ): Promise<BotWorkflowPermissionRow[]> {
    if (!this.botDirectory) return [];
    let bots: DirectoryBot[];
    try {
      bots = await this.botDirectory.listBots(userId, "all");
    } catch {
      console.warn("[workflow-permissions] Bot directory unavailable; using direct grants only", { userId });
      return [];
    }
    const identities = new Map<string, { botId: string; ownerId: string }>();
    for (const bot of bots) {
      // Run scope must not normalize a directory identity into someone else's grant.
      const botId = identityMatch === "exact" ? bot.botId : bot.botId?.trim();
      const ownerId = identityMatch === "exact" ? bot.ownerId : bot.ownerId?.trim();
      if (!botId?.trim() || botId === "*" || !ownerId?.trim() || ownerId === "*") continue;
      identities.set(JSON.stringify([botId, ownerId]), { botId, ownerId });
    }
    const pairs = [...identities.values()];
    const grants: BotWorkflowPermissionRow[] = [];
    // Bound SQL placeholders for users with many Bots on both SQLite and MySQL.
    for (let offset = 0; offset < pairs.length; offset += 100) {
      const batch = pairs.slice(offset, offset + 100);
      const conditions = batch.map(() => "(bot_id = ? AND (bot_owner_id = ? OR bot_owner_id = '*'))");
      const params = batch.flatMap(({ botId, ownerId }) => [botId, ownerId]);
      if (workflowId) params.push(workflowId);
      const rows = await this.db.query<BotWorkflowPermissionRow>(
        `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions
         WHERE (${conditions.join(" OR ")})${workflowId ? " AND workflow_id = ?" : ""}`,
        params,
      );
      for (const row of rows) {
        if (identityMatch === "legacy" || ((!workflowId || row.workflow_id === workflowId) && batch.some(({ botId, ownerId }) =>
          row.bot_id === botId && (row.bot_owner_id === ownerId || row.bot_owner_id === "*")))) {
          grants.push(row);
        }
      }
    }
    return grants;
  }

  async findByWorkflowId(workflowId: string): Promise<BotWorkflowPermissionRow[]> {
    return this.db.query<BotWorkflowPermissionRow>(
      `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions
       WHERE workflow_id = ? AND id IN (
         SELECT MAX(id) FROM bot_workflow_permissions
         WHERE workflow_id = ?
         GROUP BY COALESCE(bot_id, ''), bot_owner_id
       )`,
      [workflowId, workflowId],
    );
  }

  async listVersionConfigurations(workflowId: string): Promise<BotWorkflowPermissionVersionRow[]> {
    const text = (value: string) => exactText(this.db, value);
    // Bindings live on physical grant rows. A newer legacy upsert in another
    // environment must not hide an older row that still holds a saved binding.
    const rows = await this.db.query<BotWorkflowPermissionVersionRow>(
      `SELECT ${VERSION_CONFIG_COLUMNS} FROM bot_workflow_permissions
       WHERE workflow_id = ? AND ${text('workflow_id')} = ${text('?')} ORDER BY id DESC`, [workflowId, workflowId],
    );
    return rows.map(normalizeVersionConfiguration);
  }

  /** Bot configuration is a separate capability from editing the workflow or enumerating its ACL. */
  async bindingAccess(workflowId: string, actorId: string, target: BotIdentity | undefined, permissionId?: number): Promise<WorkflowBindingAccess | null> {
    const authority = this.bindingTargets;
    if (!authority || (!target && !permissionId)) return null;
    const env = authority.environment;
    const rows = await this.db.query<BotWorkflowPermissionVersionRow>(
      `SELECT ${VERSION_CONFIG_COLUMNS} FROM bot_workflow_permissions
       WHERE workflow_id = ? AND env = ? AND can_execute = 1
         ${target ? 'AND bot_id = ? AND bot_owner_id = ?' : ''} ${permissionId ? 'AND id = ?' : ''} LIMIT 2`,
      [workflowId, env, ...(target ? [target.botId, target.ownerId] : []), ...(permissionId ? [permissionId] : [])],
    );
    const row = rows[0];
    if (rows.length !== 1 || row.workflow_id !== workflowId || row.env !== env || row.can_execute !== 1
      || !row.bot_id || !isExactBotPermission(row) || (permissionId && row.id !== permissionId)
      || (target && (row.bot_id !== target.botId || row.bot_owner_id !== target.ownerId))) return null;
    const identity = { actorId, env, botId: row.bot_id, ownerId: row.bot_owner_id };
    const role = await authority.resolveTarget(identity);
    if (!role || (role.botType !== 'service' && role.botType !== 'personal') || typeof role.canManage !== 'boolean') return null;
    const grant = normalizeVersionConfiguration(row);
    if (role.botType === 'service' && authority.readFixedReleaseTarget) {
      const pending = await authority.readFixedReleaseTarget(identity, String(grant.id));
      grant.pending_release_id = pending && pending.permissionId === String(grant.id) && pending.workflowId === workflowId
        && pending.expectedRevision === grant.binding_revision && pending.primaryReleaseId === grant.primary_release_id
        && pending.targetReleaseId !== grant.primary_release_id ? pending.targetReleaseId : null;
    }
    return { ...identity, ...role, grant };
  }

  /** Management sees one grant per exact identity across envs. Never upsert here:
   * even an existing grant from a different env makes this a duplicate. */
  async createManagedPermission(data: BotWorkflowPermissionUpsert): Promise<number | null> {
    return this.db.transaction(async tx => {
      // Serialize competing creates on a stable parent, including owner-only
      // grants: the composite unique index permits more than one NULL bot_id.
      const lock = tx.dialect.driver === "mysql2" ? " FOR UPDATE" : "";
      const text = (value: string) => exactText(tx, value);
      const [workflow] = await tx.query<{ workflow_id: string }>(
        `SELECT workflow_id FROM workflow_specs WHERE workflow_id = ? AND ${text('workflow_id')} = ${text('?')}${lock}`,
        [data.workflow_id, data.workflow_id],
      );
      if (!workflow) return null;
      const [existing] = await tx.query<{ id: number }>(
        `SELECT id FROM bot_workflow_permissions WHERE workflow_id = ? AND ${text('workflow_id')} = ${text('?')}
           AND ${text('bot_owner_id')} = ${text('?')} AND ${text("COALESCE(bot_id, '')")} = ${text('?')} LIMIT 1`,
        [data.workflow_id, data.workflow_id, data.bot_owner_id, data.bot_id ?? ""],
      );
      if (existing) throw new BotPermissionAlreadyExists();
      const now = tx.dialect.now();
      // A new managed grant is eligibility, not activation. Preserve the legacy
      // NULL policy on old rows and on hosts without Bot-side binding control.
      const inactive = this.bindingTargets && isExactBotPermission(data);
      try {
        const result = await tx.exec(
          `INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified${inactive ? ', binding_enabled' : ''})
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?${inactive ? ', 0' : ''})`,
          [data.bot_id, data.bot_owner_id, data.workflow_id, getCurrentEnv(), data.can_view, data.can_execute, data.can_edit, now, now],
        );
        if (!result.insertId) throw new Error("Permission insert did not return an ID");
        return result.insertId;
      } catch (error) {
        // A collation-equivalent key can still collide at the storage boundary.
        const code = (error as { code?: string } | null)?.code;
        if (code === "ER_DUP_ENTRY" || code === "SQLITE_CONSTRAINT_UNIQUE") throw new BotPermissionAlreadyExists();
        throw error;
      }
    });
  }

  async deleteManagedPermission(id: number, workflowId: string): Promise<boolean> {
    const result = await this.db.exec(
      `DELETE FROM bot_workflow_permissions WHERE id = ? AND ${exactText(this.db, 'workflow_id')} = ${exactText(this.db, '?')}`,
      [id, workflowId],
    );
    return result.affectedRows > 0;
  }

  async updateVersionConfiguration(
    permissionId: number,
    workflowId: string,
    input: BotWorkflowPermissionVersionInput,
    isSelectedRelease: WorkflowReleaseValidator,
    access?: WorkflowBindingAccess,
  ): Promise<BotWorkflowPermissionVersionRow | null> {
    if (this.bindingTargets && (!access?.canManage || access.grant.id !== permissionId || access.grant.workflow_id !== workflowId)) {
      throw new WorkflowBindingAccessDenied();
    }
    if (input.version_mode === "follow" && input.primary_release_id !== null) {
      throw new InvalidWorkflowVersionConfiguration("Follow mode cannot lock a specific release");
    }
    if (input.version_mode === "lock") {
      if (!input.primary_release_id || !/^[1-9]\d{0,18}$/.test(input.primary_release_id)) {
        throw new InvalidWorkflowVersionConfiguration("Lock mode requires a valid release id");
      }
      // Published releases are immutable. Validate before taking an ACL lock or
      // holding a second connection from the same pool.
      if (!await isSelectedRelease(workflowId, input.primary_release_id)) {
        throw new InvalidWorkflowVersionConfiguration("Locked release is not selectable for this workflow");
      }
    }
    const updated = await this.db.transaction(async tx => {
      const lock = tx.dbType === "mysql" || tx.dbType === "zdas" ? " FOR UPDATE" : "";
      // Serialize a draft-only follow with activation, which locks the workflow before its grants.
      if (access?.botType === 'service' && input.version_mode === 'follow' && input.binding_enabled === 1) {
        const [workflow] = await tx.query<{workflow_id: string}>(
          `SELECT workflow_id FROM workflow_specs WHERE workflow_id = ?${lock}`, [workflowId]);
        if (workflow?.workflow_id !== workflowId) throw new WorkflowBindingAccessDenied();
        const prior = await tx.query(`SELECT id FROM workflow_deploy_history WHERE workflow_id = ?
          AND (action = 'deploy' OR is_active = 1) LIMIT 1${lock}`, [workflowId]);
        if (prior.length) throw new InvalidWorkflowVersionConfiguration('服务 Bot 必须锁定已发布版本');
      }
      // Use the same order as the publication-backed gate: lock the Bot first,
      // then its exact permission. A concurrent publish cannot deadlock with a
      // version draft edit merely because each holds the other's first lock.
      const liveTarget = this.bindingTargets && access ? await this.bindingTargets.resolveTarget({
        actorId: access.actorId, botId: access.botId, ownerId: access.ownerId, env: access.env,
      }, tx) : undefined;
      if (this.bindingTargets && access && (liveTarget?.canManage !== true || liveTarget.botType !== access.botType)) {
        throw new WorkflowBindingAccessDenied();
      }
      // The v171 management API must also work before v173 is installed. Read
      // the locked row privately without naming the optional column in SQL.
      // Never expose the extra columns or compare a BIGINT via a JS number.
      const rows = await tx.query<BotWorkflowPermissionVersionRow & { exact_revision: string | null; exact_release: string | null; previous_release_id?: unknown }>(
        `SELECT *, CAST(binding_revision AS CHAR) AS exact_revision, CAST(primary_release_id AS CHAR) AS exact_release FROM bot_workflow_permissions WHERE id = ?${lock}`, [permissionId],
      );
      const row = rows[0];
      if (!row || row.workflow_id !== workflowId) return null;
      if (this.bindingTargets && access) {
        if (row.bot_id !== access.botId || row.bot_owner_id !== access.ownerId || row.env !== access.env || row.can_execute !== 1) {
          throw new WorkflowBindingAccessDenied();
        }
        if (liveTarget?.botType === 'service' && input.version_mode === 'follow' && row.version_mode === 'lock') {
          throw new InvalidWorkflowVersionConfiguration('服务 Bot 不能将锁定版本改为跟随');
        }
      }
      if (row.previous_release_id != null || row.exact_revision !== input.expected_revision) {
        throw new WorkflowVersionConfigurationConflict();
      }
      if (!isExactBotPermission(row)) {
        throw new InvalidWorkflowVersionConfiguration("Version configuration requires an exact Bot and owner");
      }
      const phase = Object.hasOwn(row, 'previous_release_id') ? await linkedPhase(tx, String(permissionId)) : undefined;
      if (phase && !['closed', 'restored'].includes(phase)) throw new WorkflowVersionConfigurationConflict();
      const unchangedConfig = row.binding_enabled === input.binding_enabled && row.version_mode === input.version_mode
        && row.exact_release === input.primary_release_id;
      const serviceSameRelease = access?.botType === 'service' && row.version_mode === 'lock' && input.version_mode === 'lock'
        && row.exact_release !== null && row.exact_release === input.primary_release_id;
      if (serviceSameRelease && row.exact_revision && this.bindingTargets?.stageFixedRelease) {
        // Selecting the already-live release cancels a pending future target.
        // Do not bump the binding revision for a pure draft cancellation.
        const cancellation = { permissionId: String(permissionId), workflowId, expectedRevision: row.exact_revision,
          primaryReleaseId: row.exact_release!, targetReleaseId: row.exact_release! };
        if (!await this.bindingTargets.stageFixedRelease(tx, access!, cancellation)) throw new WorkflowVersionConfigurationConflict();
      }
      if ((phase || serviceSameRelease) && unchangedConfig) {
        const [unchanged] = await tx.query<BotWorkflowPermissionVersionRow>(
          `SELECT ${VERSION_CONFIG_COLUMNS} FROM bot_workflow_permissions WHERE id = ?`, [permissionId]);
        return serviceSameRelease ? { ...unchanged, pending_release_id: null } : unchanged;
      }
      // A service Bot that already has a fixed release must not switch it in
      // place. Stage a target for the next Bot publication (or fail closed if
      // the host has not wired draft persistence). The online binding/revision
      // remain unchanged until the authoritative rollout transaction.
      if (access?.botType === 'service' && row.version_mode === 'lock' && input.version_mode === 'lock'
        && row.exact_release !== null && row.exact_release !== input.primary_release_id) {
        if (row.binding_enabled !== 1 || input.binding_enabled !== 1 || !row.exact_revision || !input.primary_release_id
          || !this.bindingTargets?.stageFixedRelease) {
          throw new InvalidWorkflowVersionConfiguration('服务 Bot 固定版本需要通过 BOT 发布切换；请先启用现有绑定');
        }
        const selection: WorkflowBindingTarget = { permissionId: String(permissionId), workflowId,
          expectedRevision: row.exact_revision, primaryReleaseId: row.exact_release, targetReleaseId: input.primary_release_id };
        if (!await this.bindingTargets.stageFixedRelease(tx, access, selection)) throw new WorkflowVersionConfigurationConflict();
        const [unchanged] = await tx.query<BotWorkflowPermissionVersionRow>(
          `SELECT ${VERSION_CONFIG_COLUMNS} FROM bot_workflow_permissions WHERE id = ?`, [permissionId]);
        return { ...unchanged, pending_release_id: selection.targetReleaseId };
      }
      const now = tx.dialect.now();
      const result = await tx.exec(
        `UPDATE bot_workflow_permissions
         SET binding_enabled = ?, version_mode = ?, primary_release_id = ?,
             binding_revision = COALESCE(binding_revision, 0) + 1, gmt_modified = ?
         WHERE id = ? AND workflow_id = ?`,
        [input.binding_enabled, input.version_mode, input.primary_release_id, now, permissionId, workflowId],
      );
      if (result.affectedRows !== 1) return null;
      const updatedRows = await tx.query<BotWorkflowPermissionVersionRow>(
        `SELECT ${VERSION_CONFIG_COLUMNS} FROM bot_workflow_permissions WHERE id = ? AND workflow_id = ?`,
        [permissionId, workflowId],
      );
      return updatedRows[0] ?? null;
    });
    return updated ? normalizeVersionConfiguration(updated) : null;
  }

  async updateAccessById(
    permissionId: number,
    workflowId: string,
    access: Pick<BotWorkflowPermissionUpsert, "can_view" | "can_execute" | "can_edit">,
  ): Promise<boolean> {
    return this.db.transaction(async tx => {
      const lock = tx.dbType === "sqlite" ? "" : " FOR UPDATE";
      const [row] = await tx.query<Pick<BotWorkflowPermissionRow, "workflow_id">>(
        `SELECT workflow_id FROM bot_workflow_permissions WHERE id = ?${lock}`, [permissionId],
      );
      if (!row || row.workflow_id !== workflowId) return false;
      await tx.exec(
        `UPDATE bot_workflow_permissions SET can_view = ?, can_execute = ?, can_edit = ?, gmt_modified = ? WHERE id = ?`,
        [access.can_view, access.can_execute, access.can_edit, tx.dialect.now(), permissionId],
      );
      return true;
    });
  }

  async upsert(data: BotWorkflowPermissionUpsert): Promise<BotWorkflowPermissionRow> {
    const env = getCurrentEnv();
    const now = this.db.dialect.now();

    // Normalize: empty string → null for owner-level permissions
    const normalizedBotId = (data.bot_id === "" || data.bot_id === undefined) ? null : data.bot_id;

    // Use IS NULL for null bot_id comparison (= NULL never matches in SQL)
    const botIdCondition = normalizedBotId === null ? "bot_id IS NULL" : "bot_id = ?";
    const existing = await this.db.query<BotWorkflowPermissionRow>(
      `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions WHERE ${botIdCondition} AND bot_owner_id = ? AND workflow_id = ? AND env = ?`,
      normalizedBotId === null ? [data.bot_owner_id, data.workflow_id, env] : [normalizedBotId, data.bot_owner_id, data.workflow_id, env],
    );

    if (existing.length > 0) {
      await this.db.exec(
        `UPDATE bot_workflow_permissions SET can_view = ?, can_execute = ?, can_edit = ?, gmt_modified = ? WHERE ${botIdCondition} AND bot_owner_id = ? AND workflow_id = ? AND env = ?`,
        normalizedBotId === null
          ? [data.can_view, data.can_execute, data.can_edit, now, data.bot_owner_id, data.workflow_id, env]
          : [data.can_view, data.can_execute, data.can_edit, now, normalizedBotId, data.bot_owner_id, data.workflow_id, env],
      );
      return { ...existing[0], can_view: data.can_view, can_execute: data.can_execute, can_edit: data.can_edit, gmt_modified: now as number };
    }

    await this.db.exec(
      "INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      [normalizedBotId, data.bot_owner_id, data.workflow_id, env, data.can_view, data.can_execute, data.can_edit, now, now],
    );

    const rows = await this.db.query<BotWorkflowPermissionRow>(
      `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions WHERE ${botIdCondition} AND bot_owner_id = ? AND workflow_id = ? AND env = ?`,
      normalizedBotId === null ? [data.bot_owner_id, data.workflow_id, env] : [normalizedBotId, data.bot_owner_id, data.workflow_id, env],
    );
    return rows[0];
  }

  /** Clone-only union of exact-Bot grants; admin replacement stays in upsert.
   * Requires the provisioned UNIQUE(bot_id, bot_owner_id, workflow_id, env).
   * Conflict updates use database-current bits, never a caller's stale snapshot.
   */
  async mergeGrants(data: BotWorkflowPermissionUpsert & { bot_id: string }): Promise<BotWorkflowPermissionRow> {
    const dbType = this.db.dbType;
    if (dbType !== "sqlite" && dbType !== "mysql" && dbType !== "zdas") {
      throw new Error(`Permission grant merge unsupported for database type: ${dbType}`);
    }
    const env = getCurrentEnv();
    const now = this.db.dialect.now();
    const incoming = (field: string) => dbType === "sqlite" ? `excluded.${field}` : `VALUES(${field})`;
    const updates = ["can_view", "can_execute", "can_edit"].map(field =>
      `${field} = CASE WHEN bot_workflow_permissions.${field} <> 0 OR ${incoming(field)} <> 0 THEN 1 ELSE 0 END`,
    );
    const conflict = dbType === "sqlite"
      ? "ON CONFLICT (bot_id, bot_owner_id, workflow_id, env) DO UPDATE SET"
      : "ON DUPLICATE KEY UPDATE";
    await this.db.exec(
      `INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
       ${conflict} ${updates.join(", ")}, gmt_modified = ${incoming("gmt_modified")}`,
      [data.bot_id, data.bot_owner_id, data.workflow_id, env,
        data.can_view ? 1 : 0, data.can_execute ? 1 : 0, data.can_edit ? 1 : 0, now, now],
    );

    // An unchanged MySQL duplicate may report affectedRows=0; read back by key,
    // not insertId (which is not a reliable identity for a conflict update).
    const rows = await this.db.query<BotWorkflowPermissionRow>(
      `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions WHERE bot_id = ? AND bot_owner_id = ? AND workflow_id = ? AND env = ?`,
      [data.bot_id, data.bot_owner_id, data.workflow_id, env],
    );
    if (!rows[0]) throw new Error("Permission grant missing after merge");
    return rows[0];
  }

  async delete(botId: string | null, botOwnerId: string, workflowId: string): Promise<boolean> {
    const env = getCurrentEnv();
    const normalizedBotId = (botId === "" || botId === undefined) ? null : botId;
    const botIdCondition = normalizedBotId === null ? "bot_id IS NULL" : "bot_id = ?";
    const result = await this.db.exec(
      `DELETE FROM bot_workflow_permissions WHERE ${botIdCondition} AND bot_owner_id = ? AND workflow_id = ? AND env = ?`,
      normalizedBotId === null ? [botOwnerId, workflowId, env] : [normalizedBotId, botOwnerId, workflowId, env],
    );
    return result.affectedRows > 0;
  }

  async deleteById(id: number, workflowId: string): Promise<boolean> {
    const result = await this.db.exec(
      "DELETE FROM bot_workflow_permissions WHERE id = ? AND workflow_id = ?",
      [id, workflowId],
    );
    return result.affectedRows > 0;
  }

  /**
   * Exact-bot rows for one (owner, bot). Reads do NOT filter env (workflows
   * are shared across environments), so the caller must de-duplicate by
   * workflow_id and merge with widest-rule-wins before writing.
   * Used by the permission-clone endpoint to read the source bot's grants.
   */
  async listRowsForBot(botOwnerId: string, botId: string): Promise<BotWorkflowPermissionRow[]> {
    return this.db.query<BotWorkflowPermissionRow>(
      `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions
       WHERE bot_id = ? AND bot_owner_id = ?
       ORDER BY gmt_modified DESC, id DESC`,
      [botId, botOwnerId],
    );
  }

  /**
   * Owner-level rows (bot_id NULL / '' / '*') for one owner, across envs.
   * These grant "all bots under this owner"; the clone endpoint materializes
   * them into explicit target-bot rows only under scope="exact+owner-rows".
   */
  async listOwnerLevelRows(botOwnerId: string): Promise<BotWorkflowPermissionRow[]> {
    return this.db.query<BotWorkflowPermissionRow>(
      `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions
       WHERE bot_owner_id = ? AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*')
       ORDER BY gmt_modified DESC, id DESC`,
      [botOwnerId],
    );
  }

  async checkExecutePermission(botId: string, botOwnerId: string, workflowId: string, includeLaunchPolicy = false): Promise<BotExecuteDecision> {
    return checkBotWorkflowExecutePermission(this.db, botId, botOwnerId, workflowId, this.bindingTargets, includeLaunchPolicy);
  }

  async checkPermission(
    botId: string,
    botOwnerId: string,
    workflowId: string,
    permission: "view" | "execute" | "edit",
  ): Promise<boolean> {
    if (permission === "execute") {
      return (await this.checkExecutePermission(botId, botOwnerId, workflowId)).allowed;
    }
    const fieldMap = { view: "can_view", edit: "can_edit" } as const;
    const field = fieldMap[permission];

    // Step 1: Check global wildcard permission.
    // bot_owner_id='*' grants the permission to everyone.
    // Treat bot_id='*' the same as NULL/empty: owner-level / all-bots grant.
    const globalRows = await this.db.query<Pick<BotWorkflowPermissionRow, typeof field>>(
      `SELECT ${field} FROM bot_workflow_permissions WHERE bot_owner_id = '*' AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*') AND workflow_id = ? AND ${field} = 1 LIMIT 1`,
      [workflowId],
    );
    if (globalRows.length > 0) return true;

    // Step 2: Check owner-level permission (bot_id IS NULL, empty, or '*')
    // Owner-level permission grants access to all bots under that owner
    const ownerRows = await this.db.query<Pick<BotWorkflowPermissionRow, typeof field>>(
      `SELECT ${field} FROM bot_workflow_permissions WHERE bot_owner_id = ? AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*') AND workflow_id = ? AND ${field} = 1 LIMIT 1`,
      [botOwnerId, workflowId],
    );
    if (ownerRows.length > 0) return true;

    // Step 3: Check bot-level permission (bot_id = specific bot)
    const botRows = await this.db.query<Pick<BotWorkflowPermissionRow, typeof field>>(
      `SELECT ${field} FROM bot_workflow_permissions WHERE bot_id = ? AND bot_owner_id = ? AND workflow_id = ? AND ${field} = 1 LIMIT 1`,
      [botId, botOwnerId, workflowId],
    );
    if (botRows.length > 0) return true;

    return false;
  }

  /**
   * Check if any permission records exist for a workflow.
   * Used by the engine to decide whether to fallback to YAML allowedBots.
   */
  async hasRecordsForWorkflow(workflowId: string): Promise<boolean> {
    const countRows = await this.db.query<{ cnt: number }>(
      "SELECT COUNT(*) as cnt FROM bot_workflow_permissions WHERE workflow_id = ?",
      [workflowId],
    );
    return countRows[0].cnt > 0;
  }

  /**
   * Resolve view scope for a user on a specific workflow.
   * A workflow may have multiple permission rows; this method merges them
   * using the widest-rule-wins strategy.
   *
   * Returns:
   *   - "all"              : user can view all runs of this workflow
   *   - "deny"             : user has no view permission
   *   - { botIds: string[] }: user can only view runs from these specific bot_ids
   */
  async resolveViewScope(workflowId: string, userId: string): Promise<WorkflowViewScope> {
    const scope = await this.resolveRunViewScope(workflowId, userId);
    return typeof scope === "string" ? scope : { botIds: [...new Set(scope.bots.map(bot => bot.botId))] };
  }

  /** Run reads must preserve owner identity; the legacy botIds-only scope cannot authorize them. */
  async resolveRunViewScope(workflowId: string, userId: string): Promise<RunViewScope> {
    return (await this.listRunViewScopes(userId, workflowId)).get(workflowId) ?? "deny";
  }

  async listRunViewScopes(userId: string, workflowId?: string): Promise<Map<string, RunViewScope>> {
    type Grant = Pick<BotWorkflowPermissionRow, "workflow_id" | "bot_id" | "bot_owner_id" | "can_view" | "can_edit">;
    // Keep the SQL predicates for indexed candidate lookup only; a non-binary
    // table collation can equate distinct actor, workflow, Bot and wildcard keys.
    const directCandidates = await this.db.query<Grant>(
      `SELECT workflow_id, bot_id, bot_owner_id, can_view, can_edit FROM bot_workflow_permissions
       WHERE (can_view = 1 OR can_edit = 1)
         AND (bot_owner_id = ? OR (bot_owner_id = '*' AND bot_id IS NOT NULL))
         ${workflowId !== undefined ? "AND workflow_id = ?" : ""}`,
      workflowId !== undefined ? [userId, workflowId] : [userId],
    );
    const direct = directCandidates.filter(row => row.bot_owner_id === userId ||
      (row.bot_owner_id === "*" && Boolean(row.bot_id?.trim())));
    const inherited = await this.inheritedGrants(userId, workflowId, "exact");
    const scopes = new Map<string, RunViewScope>();
    const seen = new Set<string>();
    for (const row of [...direct, ...inherited]) {
      if (workflowId !== undefined && row.workflow_id !== workflowId) continue;
      if (row.can_view !== 1 && row.can_edit !== 1) continue;
      if (scopes.get(row.workflow_id) === "all") continue;
      if (!row.bot_id || row.bot_id === "*") {
        scopes.set(row.workflow_id, "all");
        continue;
      }
      if (!row.bot_owner_id) continue;
      const bot: RunViewBot = { botId: row.bot_id, ownerId: row.bot_owner_id };
      const key = JSON.stringify([row.workflow_id, bot.botId, bot.ownerId]);
      if (seen.has(key)) continue;
      seen.add(key);
      const scope = scopes.get(row.workflow_id);
      if (scope && typeof scope !== "string") scope.bots.push(bot);
      else scopes.set(row.workflow_id, { bots: [bot] });
    }
    return scopes;
  }

  /**
   * Get view permission info for a given owner (and optional bot).
   * Two-level logic matching hasEditPermission:
   *   - Owner-level (bot_id IS NULL OR '') grants access to all bots under that owner
   *   - Bot-level (bot_id = specific) grants access only for that bot
   *
   * Returns null if no permission records exist at all (unrestricted — all workflows viewable).
   * Otherwise returns { restrictedIds, viewableIds }:
   *   - restrictedIds: workflow IDs that have permission records (under access control)
   *   - viewableIds: workflow IDs the owner/bot can view (can_view=1)
   *
   * Whitelist model: a workflow is visible ONLY if it IS in viewableIds.
   *   - In restrictedIds AND in viewableIds → has record, has can_view=1 → show
   *   - In restrictedIds but NOT in viewableIds → has record, no can_view → hide
   *   - NOT in restrictedIds → no permission record → hide (whitelist)
   */
  async getViewByIdsForOwner(ownerId: string, botId?: string): Promise<{ restrictedIds: Set<string>; viewableIds: Set<string> } | null> {
    // All workflow IDs that have permission records (under access control)
    const restrictedRows = await this.db.query<Pick<BotWorkflowPermissionRow, "workflow_id">>(
      "SELECT DISTINCT workflow_id FROM bot_workflow_permissions",
      [],
    );
    const restrictedIds = new Set(restrictedRows.map((r) => r.workflow_id));
    if (restrictedIds.size === 0) return null;

    // Viewable workflows for this owner, considering wildcards.
    // When botId is not provided (Web UI / owner-level query):
    //   Query ALL viewable or editable records under this owner, regardless of bot_id value.
    //   Also include global wildcard (bot_owner_id='*' AND bot_id='*') grants.
    // When botId is provided (engine runtime / bot-specific query):
    //   Two-level check: owner-level all-bots (bot_id IS NULL/''/'*') OR bot-level match, union both.
    //   Also include global wildcard grants for the specific bot (bot_owner_id='*' AND bot_id matches).
    let viewRows: Pick<BotWorkflowPermissionRow, "workflow_id">[];
    if (botId) {
      viewRows = await this.db.query<Pick<BotWorkflowPermissionRow, "workflow_id">>(
        `SELECT DISTINCT workflow_id FROM bot_workflow_permissions
         WHERE can_view = 1
           AND (
             (bot_owner_id = ? AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*' OR bot_id = ?))
             OR (bot_owner_id = '*' AND (bot_id = ? OR bot_id = '*'))
           )`,
        [ownerId, botId, botId],
      );
    } else {
      viewRows = await this.db.query<Pick<BotWorkflowPermissionRow, "workflow_id">>(
        `SELECT DISTINCT workflow_id FROM bot_workflow_permissions
         WHERE (can_view = 1 OR can_edit = 1)
           AND (
             (bot_owner_id = ? AND (bot_id = '*' OR bot_id IS NULL OR bot_id = ''))
             OR (bot_owner_id = ? AND bot_id IS NOT NULL AND bot_id != '')
             OR (bot_id = '*' AND bot_owner_id = '*')
           )`,
        [ownerId, ownerId],
      );
    }
    const viewableIds = new Set(viewRows.map((r) => r.workflow_id));
    if (!botId) {
      // Authorization decisions require exact directory identities; collation
      // aliases must not adopt grants belonging to another Bot identity.
      for (const row of await this.inheritedGrants(ownerId, undefined, "exact")) {
        if (row.can_view === 1 || row.can_edit === 1) viewableIds.add(row.workflow_id);
      }
    }

    return { restrictedIds, viewableIds };
  }

  /**
   * Get executable permission IDs for a user. Unlike execute runtime checks, web
   * task-list visibility unions direct user grants with exact-Bot inheritance.
   *
   * Execute visibility is deny-by-default even when the permission table is
   * empty; view lists retain their unrestricted compatibility path. The result is
   * intentionally independent of an asset `botOwnerId`; callers must intersect
   * it with the selected Bot scope when one is present.
   */
  async getExecuteIdsForOwner(ownerId: string): Promise<{ restrictedIds: Set<string>; executableIds: Set<string> }> {
    const restrictedRows = await this.db.query<Pick<BotWorkflowPermissionRow, "workflow_id">>(
      "SELECT DISTINCT workflow_id FROM bot_workflow_permissions",
      [],
    );
    const restrictedIds = new Set(restrictedRows.map((r) => r.workflow_id));
    const executableIds = new Set<string>();
    if (restrictedIds.size === 0) return { restrictedIds, executableIds };

    const executeRows = await this.db.query<Pick<BotWorkflowPermissionRow, "workflow_id">>(
      `SELECT DISTINCT workflow_id FROM bot_workflow_permissions
       WHERE can_execute = 1
         AND (
           (bot_owner_id = ? AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*'))
           OR (bot_owner_id = ? AND bot_id IS NOT NULL AND bot_id != '')
           OR (bot_owner_id = '*' AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*'))
         )`,
      [ownerId, ownerId],
    );
    for (const row of executeRows) executableIds.add(row.workflow_id);
    for (const row of await this.inheritedGrants(ownerId, undefined, "exact")) {
      if (row.can_execute === 1) executableIds.add(row.workflow_id);
    }

    return { restrictedIds, executableIds };
  }

  /** Asset filtering only, NOT authorization. Zero-valued Bot grants must not
   * override a user's separate grant when listing workflows in a Bot context.
   */
  async getWorkflowIdsInBotScope(ownerId: string, botId: string): Promise<Set<string>> {
    const rows = await this.db.query<{ workflow_id: string }>(
      `SELECT DISTINCT workflow_id FROM bot_workflow_permissions
       WHERE (bot_owner_id = ? AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*' OR bot_id = ?))
          OR (bot_owner_id = '*' AND (bot_id = ? OR bot_id = '*' OR bot_id IS NULL OR bot_id = ''))`,
      [ownerId, botId, botId],
    );
    return new Set(rows.map(row => row.workflow_id));
  }

  /** Authorization for the signed internal workflow read contract. This must
   * use the same viewable-workflow predicate for discovery and detail so the
   * caller can never see a workflow identifier that its read request rejects.
   * An absent grant is denied; it is never an unrestricted-access sentinel. */
  async getViewableWorkflowIdsForBot(
    botOwnerId: string,
    botId: string,
    workflowId?: string,
  ): Promise<Set<string>> {
    const text = (value: string) => exactText(this.db, value);
    const rows = await this.db.query<{ workflow_id: string }>(
      `SELECT DISTINCT workflow_id FROM bot_workflow_permissions
       WHERE can_view = 1
         AND (
           (${text("bot_owner_id")} = ${text("?")}
             AND (bot_id IS NULL
               OR ${text("bot_id")} = ${text("''")}
               OR ${text("bot_id")} = ${text("'*'")}
               OR ${text("bot_id")} = ${text("?")}))
           OR (${text("bot_owner_id")} = ${text("'*'")}
             AND (bot_id IS NULL
               OR ${text("bot_id")} = ${text("''")}
               OR ${text("bot_id")} = ${text("'*'")}
               OR ${text("bot_id")} = ${text("?")}))
         )${workflowId !== undefined ? ` AND ${text("workflow_id")} = ${text("?")}` : ""}`,
      workflowId !== undefined
        ? [botOwnerId, botId, botId, workflowId]
        : [botOwnerId, botId, botId],
    );
    return new Set(rows.map(row => row.workflow_id));
  }

  /**
   * Shared helper: check a boolean permission field on a workflow using the
   * whitelist model. Mirrors hasEditPermission but for any permission column.
   */
  private async hasPermission(
    workflowId: string,
    userId: string,
    field: "can_view" | "can_execute" | "can_edit",
    botId?: string,
  ): Promise<boolean> {
    // Step 1: No permission records → deny (whitelist model)
    const countRows = await this.db.query<{ cnt: number }>(
      "SELECT COUNT(*) as cnt FROM bot_workflow_permissions WHERE workflow_id = ?",
      [workflowId],
    );
    if (countRows[0].cnt === 0) return false;

    // Step 2: Check global wildcard (bot_owner_id='*') → allow if permission = 1
    const globalRows = await this.db.query<Record<string, number>>(
      `SELECT ${field} FROM bot_workflow_permissions WHERE workflow_id = ? AND bot_owner_id = '*' AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*') AND ${field} = 1 LIMIT 1`,
      [workflowId],
    );
    if (globalRows.length > 0) return true;

    // Step 3: Web user check (no botId): any matching row whose bot_owner_id matches.
    if (!botId) {
      const userRows = await this.db.query<Record<string, number>>(
        `SELECT ${field} FROM bot_workflow_permissions WHERE workflow_id = ? AND bot_owner_id = ? AND ${field} = 1 LIMIT 1`,
        [workflowId, userId],
      );
      if (userRows.length > 0) return true;
      // Inherited grants authorize only exact directory Bot and owner identities.
      return (await this.inheritedGrants(userId, workflowId, "exact")).some(row => row[field] === 1);
    }

    // Step 4: A concrete bot can inherit owner-level permission.
    const ownerRows = await this.db.query<Record<string, number>>(
      `SELECT ${field} FROM bot_workflow_permissions WHERE workflow_id = ? AND bot_owner_id = ? AND (bot_id IS NULL OR bot_id = '' OR bot_id = '*') AND ${field} = 1 LIMIT 1`,
      [workflowId, userId],
    );
    if (ownerRows.length > 0) return true;

    // Step 5: Or receive permission through its exact bot-level row.
    const botRows = await this.db.query<Record<string, number>>(
      `SELECT ${field} FROM bot_workflow_permissions WHERE workflow_id = ? AND bot_owner_id = ? AND bot_id = ? AND ${field} = 1 LIMIT 1`,
      [workflowId, userId, botId],
    );
    if (botRows.length > 0) return true;

    // Step 6: Has records but no permission.
    return false;
  }

  async hasViewPermission(workflowId: string, userId: string, botId?: string): Promise<boolean> {
    return this.hasPermission(workflowId, userId, "can_view", botId);
  }

  async hasExecutePermission(workflowId: string, userId: string, botId?: string): Promise<boolean> {
    return this.hasPermission(workflowId, userId, "can_execute", botId);
  }

  /**
   * Check if a user has edit permission on a workflow (whitelist model).
   *   1. No permission records for this workflow → deny (whitelist)
   *   2. Check global wildcard (bot_owner_id='*') → allow if can_edit = 1
   *   3. Web user check (no botId): any editable row whose bot_owner_id matches.
   *   4. Bot runtime check (botId provided): owner-level or exact bot-level row.
   *   5. Otherwise deny.
   */
  async hasEditPermission(workflowId: string, userId: string, botId?: string): Promise<boolean> {
    return this.hasPermission(workflowId, userId, "can_edit", botId);
  }

  /** Privileged browser writes use verified IDs, not database collation aliases. */
  async hasExactEditPermission(workflowId: string, userId: string): Promise<boolean> {
    if (!workflowId || !userId || userId === '*') return false;
    const rows = await this.db.query<BotWorkflowPermissionRow>(
      `SELECT ${SELECT_COLUMNS} FROM bot_workflow_permissions
       WHERE workflow_id = ? AND bot_owner_id IN (?, '*') AND can_edit = 1`, [workflowId, userId],
    );
    if (rows.some(row => row.workflow_id === workflowId && row.can_edit === 1 && (row.bot_owner_id === userId
      || (row.bot_owner_id === '*' && (row.bot_id === null || row.bot_id === '' || row.bot_id === '*'))))) return true;
    return (await this.inheritedGrants(userId, workflowId, 'exact')).some(row => row.can_edit === 1);
  }

  /** Workflow management operations authenticated by a verified principal must
   * not inherit MySQL's case-insensitive or trailing-space identity aliases. */
  async hasBindingManagementEditPermission(workflowId: string, actorId: string): Promise<boolean> {
    if (!actorId.trim() || actorId === "*") return false;
    const text = (expression: string) => exactText(this.db, expression);
    const direct = await this.db.query<{ id: number }>(
      `SELECT id FROM bot_workflow_permissions WHERE workflow_id = ? AND ${text('workflow_id')} = ${text('?')}
         AND can_edit = 1 AND ((${text('bot_owner_id')} = ${text('?')}) OR
           (${text('bot_owner_id')} = ${text("'*'")} AND (bot_id IS NULL OR ${text('bot_id')} IN (${text("''")}, ${text("'*'")}))))
       LIMIT 1`,
      [workflowId, workflowId, actorId],
    );
    if (direct.length > 0) return true;
    // listBots is a presentation directory: it can normalize Bot IDs or match a
    // collation alias of the actor. Never use it as evidence of membership here.
    if (!this.exactMemberships) return false;
    const pairs = await this.exactMemberships.listExactMemberships(actorId);
    const ownersByBot = new Map<string, Set<string>>();
    for (const { botId, ownerId } of pairs) {
      if (!botId.trim() || !ownerId.trim() || botId === "*" || ownerId === "*") continue;
      const owners = ownersByBot.get(botId) ?? new Set<string>();
      owners.add(ownerId);
      ownersByBot.set(botId, owners);
    }
    if (!ownersByBot.size) return false;
    const grants = await this.db.query<Pick<BotWorkflowPermissionRow, "bot_id" | "bot_owner_id">>(
      `SELECT bot_id, bot_owner_id FROM bot_workflow_permissions WHERE workflow_id = ?
       AND ${text('workflow_id')} = ${text('?')} AND can_edit = 1 AND bot_id IS NOT NULL`, [workflowId, workflowId],
    );
    return grants.some(({ bot_id, bot_owner_id }) => {
      const owners = bot_id === null ? undefined : ownersByBot.get(bot_id);
      return !!owners && (bot_owner_id === "*" || owners.has(bot_owner_id));
    });
  }

  /** Cascade update workflow_id in permissions when a workflow is renamed */
  async updateWorkflowId(oldWorkflowId: string, newWorkflowId: string): Promise<void> {
    const env = getCurrentEnv();
    if (oldWorkflowId === newWorkflowId) return;
    await this.db.transaction(async tx => {
      const mysql = tx.dialect.driver === 'mysql2';
      const type = mysql ? 'SIGNED' : 'INTEGER';
      const rows = await tx.query<{ permission_id: string; previous_release_id?: unknown }>(
        `SELECT *, CAST(id AS CHAR) AS permission_id FROM bot_workflow_permissions WHERE workflow_id = ?
         AND ${exactText(tx, 'workflow_id')} = ${exactText(tx, '?')}
         ORDER BY id${mysql ? ' FOR UPDATE' : ''}`, [oldWorkflowId, oldWorkflowId]);
      for (const row of rows) {
        if (!Object.hasOwn(row, 'previous_release_id') || !await linkedPhase(tx, row.permission_id)) continue;
        // Specs are shared across environments. Retire all linked deployments
        // of the vanished ID, but keep legacy ACL renaming local to this env.
        // The new name cannot inherit authority for an older deployment. Keep
        // prior receipts by their original key and require explicit ACL repair.
        const removed = await tx.exec(`DELETE FROM workflow_instance_rollouts WHERE permission_id = CAST(? AS ${type})`, [row.permission_id]);
        const fenced = await tx.exec(`UPDATE bot_workflow_permissions SET previous_release_id=NULL, binding_enabled=0,
          binding_revision=binding_revision+1 WHERE id = CAST(? AS ${type})`, [row.permission_id]);
        if (removed.affectedRows !== 1 || fenced.affectedRows !== 1) throw new WorkflowVersionConfigurationConflict();
      }
      await tx.exec('UPDATE bot_workflow_permissions SET workflow_id = ? WHERE workflow_id = ? AND env = ?',
        [newWorkflowId, oldWorkflowId, env]);
    });
  }
}
