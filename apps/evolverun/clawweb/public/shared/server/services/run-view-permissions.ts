/** A Bot ID is only unique within its owner. '*' is an explicit all-owner grant. */
export type RunViewBot = { botId: string; ownerId: string };

export type RunViewScope = "all" | "deny" | { bots: RunViewBot[] };

/** flow_runs.origin_bot_id is stored as "botId:ownerId" (an exact grant names the
 * owner; '*' authorizes every owner of that Bot ID). Every reader of that column
 * must go through this shape — a bare Bot ID never matches a stored value. */
export function runViewScopeCanRead(scope: Exclude<RunViewScope, "all" | "deny">, originBotId: string | null | undefined): boolean {
  if (!originBotId) return false;
  return scope.bots.some(({ botId, ownerId }) => ownerId === "*"
    ? originBotId.startsWith(`${botId}:`) && originBotId.length > botId.length + 1
    : originBotId === `${botId}:${ownerId}`);
}

/** Supplied by the host with its configured Bot directory and permission policy. */
export interface RunViewPermissions {
  /** Resolve readable direct and inherited grants together, without per-workflow queries. */
  listRunViewScopes(userId: string, workflowId?: string): Promise<Map<string, RunViewScope>>;
}
