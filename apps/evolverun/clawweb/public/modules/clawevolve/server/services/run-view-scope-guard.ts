import type { Request, Response } from "express";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import type { RunViewScope, RunViewBot } from "@avernet/clawweb-shared/server/services/run-view-permissions";
import { runViewScopeCanRead } from "@avernet/clawweb-shared/server/services/run-view-permissions";
import { resolveWorkflowActorId } from "@avernet/clawweb-shared/server/services/workflow-access";

/** workflow-access.md: inherited (and other Bot-restricted) run viewers may
 * browse the workflow, but every run-derived read is rebuilt from the runs
 * their run view scope allows (flow_runs.origin_bot_id "botId:ownerId"). */

export type RunViewRestriction =
  /** Caller reads the whole workflow (admin, no permission table, or "all" scope). */
  | { restricted: false }
  /** Caller's readable runs are limited to these exact Bot/owner identities. */
  | { restricted: true; scope: Exclude<RunViewScope, "all" | "deny"> };

/**
 * Resolve the caller's run view restriction for one workflow, after the
 * workflow-level view gate has already passed. Writes 401/403 itself when the
 * caller is authenticated but has no run-level scope, and returns null then.
 */
export async function resolveRunViewRestriction(
  req: Request,
  res: Response,
  botPermRepo: BotWorkflowPermissionRepository | null,
  workflowId: string,
): Promise<RunViewRestriction | null> {
  if (!botPermRepo || req.isAdmin) return { restricted: false };
  const actor = resolveWorkflowActorId(req);
  if (!actor) { res.status(401).json({ error: 'Unauthorized', message: 'User identity required' }); return null; }
  const scope = await botPermRepo.resolveRunViewScope(workflowId, actor);
  if (scope === 'deny') { res.status(403).json({ error: 'Forbidden', message: 'No run view permission for this workflow' }); return null; }
  if (scope === 'all') return { restricted: false };
  return { restricted: true, scope };
}

/** SQL predicate over flow_runs.origin_bot_id for a Bot-limited scope — the same
 * grant shape runs.sql applies (exact "botId:ownerId", wildcard "botId:%"). */
export function runViewGrantSql(bots: RunViewBot[]): { sql: string; args: unknown[] } {
  const grants: string[] = [];
  const args: unknown[] = [];
  for (const { botId, ownerId } of bots) {
    if (ownerId === "*") {
      grants.push("origin_bot_id LIKE ? ESCAPE '!'");
      args.push(`${botId.replace(/[!%_]/g, "!$&")}:%`);
    } else {
      grants.push("origin_bot_id = ?");
      args.push(`${botId}:${ownerId}`);
    }
  }
  if (!grants.length) return { sql: "1 = 0", args: [] };
  return { sql: `(${grants.join(" OR ")})`, args };
}

/** flow_id IN (readable runs) SQL fragment, usable inside a WHERE/AND. */
export function runViewFlowGuardSql(bots: RunViewBot[]): { sql: string; args: unknown[] } {
  const grants = runViewGrantSql(bots);
  return { sql: `flow_id IN (SELECT flow_id FROM flow_runs WHERE ${grants.sql})`, args: grants.args };
}

/** Readable flow ids of one workflow for a Bot-limited scope (fail-closed:
 * unattributable rows never match). */
export async function readableRunFlowIds(db: IDatabase, workflowId: string, scope: Exclude<RunViewScope, "all" | "deny">): Promise<ReadonlySet<string>> {
  const rows = await db.query<{ flow_id: string; origin_bot_id: string | null }>(
    "SELECT flow_id, origin_bot_id FROM flow_runs WHERE workflow_id = ?",
    [workflowId],
  );
  return new Set(rows.filter(row => runViewScopeCanRead(scope, row.origin_bot_id)).map(row => row.flow_id));
}
