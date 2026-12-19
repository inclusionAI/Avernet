import type { IDatabase } from "../db.js";
import { getCurrentEnv } from "../env.js";
import type { WorkflowBindingTargets } from './bot-workflow-permission-repository.js';

export type BotExecuteDecision = { allowed: boolean; hasRecords: boolean };

type Candidate = {
  workflow_id: string | null;
  bot_id: string | null;
  bot_owner_id: string | null;
  env: string | null;
  can_execute: number | null;
  binding_enabled?: number | null;
  version_mode?: string | null;
};

/** Legacy new starts only. Existing Run actions use their own ACL and checkpoint checks. */
export async function checkBotWorkflowExecutePermission(
  db: IDatabase, botId: string, ownerId: string, workflowId: string,
  targets?: WorkflowBindingTargets,
): Promise<BotExecuteDecision> {
  if (db.dbType === "noop") throw new Error("Permission database unavailable");
  const env = getCurrentEnv();
  // Read fallback eligibility and all relevant grants in one snapshot. The left
  // join preserves a policy owned solely by someone else as a denial, without
  // loading every Bot. p.* privately supports pre-v171; never retry a failed read.
  const rows = await db.query<Candidate>(
    `SELECT p.* FROM (SELECT workflow_id FROM bot_workflow_permissions WHERE workflow_id = ? LIMIT 1) policy
     LEFT JOIN bot_workflow_permissions p ON p.workflow_id = policy.workflow_id
       AND p.bot_owner_id IN (?, '*') AND (p.bot_id IS NULL OR p.bot_id IN (?, '', '*'))`,
    [workflowId, ownerId, botId],
  );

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
      if (row.binding_enabled === 0) return { allowed: false, hasRecords: true };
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
  return { allowed, hasRecords: rows.length > 0 };
}
