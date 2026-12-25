import type { Request, Response } from "express";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { exactText } from "@avernet/clawweb-shared/server/db/exact-text";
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

/** ClawEvolve's knowledge rebuild keeps the run list's parity: unattributed
 * rows (NULL/empty origin: web-triggered, historical or un-logged runs) cannot
 * be attributed to any other Bot, so they stay readable while the scope allows
 * at least one Bot — "NULL/empty origin_bot_id rows are always included when
 * any bot is allowed" (flow-run-repository). The stricter fail-closed shared
 * predicate stays untouched for the raw run-execution-record ACL. */
export function knowledgeRunViewScopeCanRead(scope: Exclude<RunViewScope, "all" | "deny">, originBotId: string | null | undefined): boolean {
  if (!originBotId) return scope.bots.length > 0;
  return runViewScopeCanRead(scope, originBotId);
}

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
 * grant shape runs.sql applies (exact "botId:ownerId", wildcard "botId:*").
 * Both sides compare byte-for-byte case-sensitive: exactText casts the stored
 * column and the granted prefix to BLOB/BINARY, because LIKE is ASCII-case-
 * insensitive on SQLite and MySQL while runViewScopeCanRead compares with
 * case-sensitive `===`/`startsWith` — a granted "bot-1:*" must not admit a
 * stored "BOT-1:owner-a" that the JS predicate rejects. */
export function runViewGrantSql(db: IDatabase, bots: RunViewBot[]): { sql: string; args: unknown[] } {
  const grants: string[] = [];
  const args: unknown[] = [];
  for (const { botId, ownerId } of bots) {
    if (ownerId === "*") {
      // A wildcard grant authorizes exactly the "botId:" prefix followed by a
      // non-empty owner suffix, mirroring runViewScopeCanRead's startsWith plus
      // length guard. substr instead of LIKE removes case-insensitive collations
      // and wildcard escaping from the comparison entirely.
      grants.push(`(${exactText(db, "substr(origin_bot_id, 1, ?)")} = ${exactText(db, "?")} AND length(origin_bot_id) > ?)`);
      args.push(`${botId}:`.length, `${botId}:`, botId.length + 1);
    } else {
      grants.push(`${exactText(db, "origin_bot_id")} = ${exactText(db, "?")}`);
      args.push(`${botId}:${ownerId}`);
    }
  }
  if (!grants.length) return { sql: "1 = 0", args: [] };
  // Unattributed rows (NULL/empty origin) stay readable whenever any Bot is
  // allowed — the same parity the run list guarantees (flow-run-repository).
  return { sql: `(${grants.join(" OR ")} OR origin_bot_id IS NULL OR origin_bot_id = '')`, args };
}

/** flow_id IN (readable runs) SQL fragment, usable inside a WHERE/AND. */
export function runViewFlowGuardSql(db: IDatabase, bots: RunViewBot[]): { sql: string; args: unknown[] } {
  const grants = runViewGrantSql(db, bots);
  return { sql: `flow_id IN (SELECT flow_id FROM flow_runs WHERE ${grants.sql})`, args: grants.args };
}

/** Readable flow ids of one workflow for a Bot-limited scope. Unattributed rows
 * (NULL/empty origin) stay readable while run rows that cannot be attributed to
 * an allowed Bot/owner are still excluded — parity with the run list. */
export async function readableRunFlowIds(db: IDatabase, workflowId: string, scope: Exclude<RunViewScope, "all" | "deny">): Promise<ReadonlySet<string>> {
  const rows = await db.query<{ flow_id: string; origin_bot_id: string | null }>(
    "SELECT flow_id, origin_bot_id FROM flow_runs WHERE workflow_id = ?",
    [workflowId],
  );
  return new Set(rows.filter(row => knowledgeRunViewScopeCanRead(scope, row.origin_bot_id)).map(row => row.flow_id));
}
