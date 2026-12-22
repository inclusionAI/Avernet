import type { IDatabase } from "../db.js";
import { getCurrentEnv } from "../env.js";
import type { WorkflowBindingTargets } from './bot-workflow-permission-repository.js';

export type LaunchPolicy = "legacy" | "managed";
export type BotExecuteDecision = { allowed: boolean; hasRecords: boolean; launchPolicy?: LaunchPolicy };

type Candidate = {
  workflow_id: string | null;
  bot_id: string | null;
  bot_owner_id: string | null;
  env: string | null;
  can_execute: number | null;
  binding_enabled?: number | null;
  version_mode?: string | null;
  primary_release_id?: unknown;
  binding_revision?: unknown;
  previous_release_id?: unknown;
  launch_policy_primary_release_id?: unknown;
  launch_policy_binding_revision?: unknown;
  launch_policy_previous_release_id?: unknown;
};

const bindingColumns = ["binding_enabled", "version_mode", "primary_release_id", "binding_revision"] as const;
const bindingIds = ["primary_release_id", "binding_revision", "previous_release_id"] as const;
const maxId = "9223372036854775807";

// Use only lossless SQL text projections, never the raw BIGINT values in p.*.
function positiveBindingId(id: unknown): boolean {
  return typeof id === "string" && /^[1-9]/.test(id) && !/\D/.test(id)
    && (id.length < maxId.length || (id.length === maxId.length && id <= maxId));
}

/** Inspect only this table, before the single ACL + binding data read. Do not
 * cache schema during rolling upgrades or retry a failed data read as legacy. */
async function launchPolicyColumns(db: IDatabase): Promise<ReadonlySet<string>> {
  const rows = await db.query<{ name: string }>(db.dbType === "sqlite"
    ? "PRAGMA table_info(bot_workflow_permissions)"
    : `SELECT COLUMN_NAME AS name FROM information_schema.COLUMNS
       WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bot_workflow_permissions'`);
  const names = new Set(rows.map(row => row.name));
  if (!["workflow_id", "bot_id", "bot_owner_id", "env", "can_execute"].every(column => names.has(column))) {
    throw new Error("Workflow permission schema unavailable");
  }
  return names;
}

function launchPolicyProjection(db: IDatabase, columns: ReadonlySet<string>): string {
  return bindingIds.filter(column => columns.has(column)).map(column => {
    const cast = `CAST(p.${column} AS CHAR)`;
    // SQLite INTEGER affinity can still store REAL or BLOB values; a cast
    // must not turn an invalid storage class into a valid decimal ID.
    const text = db.dbType === "sqlite"
      ? `CASE WHEN typeof(p.${column}) IN ('integer', 'null') THEN ${cast} ELSE '' END`
      : cast;
    return `, ${text} AS launch_policy_${column}`;
  }).join("");
}

/** A routing hint, not an authorization or a release selection. */
function launchPolicyFor(rows: Candidate[], botId: string, ownerId: string, workflowId: string, env: string,
  schema: ReadonlySet<string>): LaunchPolicy {
  const exact = rows.filter(row => {
    if (row.workflow_id !== workflowId || row.bot_id !== botId || row.bot_owner_id !== ownerId) return false;
    if (typeof row.env !== "string") throw new Error("Missing workflow binding environment");
    return row.env === env;
  });
  if (exact.length === 0) return "legacy";
  if (exact.length !== 1) throw new Error("Ambiguous workflow binding");
  const [row] = exact;
  if (row.can_execute !== 0 && row.can_execute !== 1) throw new Error("Invalid execute permission flag");
  // p.* also detects a migration that changed the schema since inspection.
  // Don't classify that exact grant without the selected lossless projections.
  if ([...bindingColumns, "previous_release_id"].some(column => Object.hasOwn(row, column) !== schema.has(column))
    || bindingIds.some(column => Object.hasOwn(row, `launch_policy_${column}`) !== schema.has(column))) {
    throw new Error("Workflow binding schema changed during read");
  }
  const columns = bindingColumns.filter(column => schema.has(column));
  if (columns.length === 0 && !schema.has("previous_release_id")) return "legacy";
  if (columns.length !== bindingColumns.length) throw new Error("Incomplete workflow binding schema");

  const { binding_enabled: enabled, version_mode: mode, launch_policy_primary_release_id: primary,
    launch_policy_binding_revision: revision } = row;
  // v173 is optional for this reader, but a previous release is only valid
  // on a locked policy. It must never turn an invalid row into a legacy one.
  const previous = schema.has("previous_release_id") ? row.launch_policy_previous_release_id : null;
  if (mode === null && primary === null && revision === null && previous === null) {
    if (enabled === null) return "legacy";
    if (enabled === 0) return "managed"; // Newly created inactive managed grant.
  }
  if ((enabled === 0 || enabled === 1) && positiveBindingId(revision)) {
    if (mode === "follow" && primary === null && previous === null) return "managed";
    if (mode === "lock" && positiveBindingId(primary) && (previous === null || positiveBindingId(previous))) return "managed";
  }
  throw new Error("Invalid workflow binding configuration");
}

/** Legacy new starts only. Existing Run actions use their own ACL and checkpoint checks. */
export async function checkBotWorkflowExecutePermission(
  db: IDatabase, botId: string, ownerId: string, workflowId: string,
  targets?: WorkflowBindingTargets,
  includeLaunchPolicy = false,
): Promise<BotExecuteDecision> {
  if (db.dbType === "noop") throw new Error("Permission database unavailable");
  const env = getCurrentEnv();
  const schema = includeLaunchPolicy ? await launchPolicyColumns(db) : undefined;
  const projection = schema ? launchPolicyProjection(db, schema) : "";
  // Read fallback eligibility and all relevant grants in one snapshot. The left
  // join preserves a policy owned solely by someone else as a denial, without
  // loading every Bot. p.* privately supports pre-v171; never retry a failed read.
  const rows = await db.query<Candidate>(
    `SELECT p.*${projection} FROM (SELECT workflow_id FROM bot_workflow_permissions WHERE workflow_id = ? LIMIT 1) policy
     LEFT JOIN bot_workflow_permissions p ON p.workflow_id = policy.workflow_id
       AND p.bot_owner_id IN (?, '*') AND (p.bot_id IS NULL OR p.bot_id IN (?, '', '*'))`,
    [workflowId, ownerId, botId],
  );

  // Classify before the ACL loop (which can return early on a disablement),
  // so duplicate/malformed exact rows cannot be mistaken for a usable policy.
  const policy = schema ? { launchPolicy: launchPolicyFor(rows, botId, ownerId, workflowId, env, schema) } : {};
  let allowed = false;
  let explicitFollow = false;
  for (const row of rows) {
    // SQL collations can equate distinct identities. Grants are shared across
    // environments, but only the exact current binding can veto their union.
    if (row.workflow_id !== workflowId) continue;
    const allBots = row.bot_id === null || row.bot_id === "" || row.bot_id === "*";
    const exact = !allBots && row.bot_id === botId && row.bot_owner_id !== "*" && row.bot_owner_id === ownerId;
    if (exact && typeof row.env !== "string") throw new Error("Missing workflow binding environment");
    if (exact && row.env === env && Object.hasOwn(row, "binding_enabled")) {
      if (row.binding_enabled === 0) return { allowed: false, hasRecords: true, ...policy };
      if (row.binding_enabled === 1 && row.version_mode === 'follow') explicitFollow = true;
      if (row.binding_enabled !== 1 && row.binding_enabled !== null) throw new Error("Invalid workflow binding flag");
    }
    if (row.can_execute === 1 && (exact || (allBots && (row.bot_owner_id === ownerId || row.bot_owner_id === "*")))) {
      allowed = true;
    }
  }
  if (allowed && explicitFollow && targets) {
    const publications = await db.query(`SELECT id FROM workflow_deploy_history
      WHERE workflow_id = ? AND (action = 'deploy' OR is_active = 1) LIMIT 1`, [workflowId]);
    if (publications.length && await targets.canFollowPublished?.({ botId, ownerId }) !== true) allowed = false;
  }
  return { allowed, hasRecords: rows.length > 0, ...policy };
}
