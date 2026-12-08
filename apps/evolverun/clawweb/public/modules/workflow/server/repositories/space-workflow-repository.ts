import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { SpaceWorkflowError, type SpaceWorkflowBot, type SpaceWorkflowItem,
  type SpaceWorkflowReader } from "../contracts/space-workflows.js";

type GrantSummary = {
  workflow_id: string;
  title: string | null;
  pack_id: string | null;
  owner_id: string | null;
  gmt_modified: Date | string | number | null;
  grant_workflow_id: string;
  grant_bot_id: string | null;
  grant_owner_id: string;
  grant_can_view: number;
  grant_can_edit: number;
};

/** Workflow storage adapter. Enterprise identity/space tables are owned by the host. */
export class SpaceWorkflowRepository implements SpaceWorkflowReader {
  constructor(private readonly db: IDatabase) {}

  async listForBots(bots: SpaceWorkflowBot[]): Promise<SpaceWorkflowItem[]> {
    if (this.db.dbType === "noop") throw new SpaceWorkflowError("DEPENDENCY_UNAVAILABLE");
    // Nested sets preserve identities containing colons or any other delimiters.
    const identities = new Map<string, Set<string>>();
    const candidates: SpaceWorkflowBot[] = [];
    for (const bot of bots) {
      if (typeof bot.botId !== "string" || !bot.botId || bot.botId === "*" ||
          typeof bot.ownerId !== "string" || !bot.ownerId || bot.ownerId === "*") continue;
      let ids = identities.get(bot.ownerId);
      if (!ids) identities.set(bot.ownerId, ids = new Set());
      if (ids.has(bot.botId)) continue;
      ids.add(bot.botId);
      candidates.push(bot);
    }

    const workflows = new Map<string, SpaceWorkflowItem>();
    for (let offset = 0; offset < candidates.length; offset += 100) {
      const batch = candidates.slice(offset, offset + 100);
      const clauses = batch.map(() => "(p.bot_id = ? AND (p.bot_owner_id = ? OR p.bot_owner_id = '*'))");
      const params = batch.flatMap(bot => [bot.botId, bot.ownerId]);
      const rows = await this.db.query<GrantSummary>(`
        SELECT w.workflow_id, w.title, w.pack_id, w.owner_id, w.gmt_modified,
               p.workflow_id AS grant_workflow_id, p.bot_id AS grant_bot_id,
               p.bot_owner_id AS grant_owner_id,
               p.can_view AS grant_can_view, p.can_edit AS grant_can_edit
        FROM workflow_specs w
        JOIN bot_workflow_permissions p ON p.workflow_id = w.workflow_id
        WHERE (p.can_view = 1 OR p.can_edit = 1)
          AND p.bot_id IS NOT NULL AND p.bot_id <> '' AND p.bot_id <> '*'
          AND (${clauses.join(" OR ")})`, params);
      for (const row of rows) {
        // SQL collations may be NOCASE. A join match alone never establishes identity.
        const workflowId = column(row, "workflow_id");
        const grantBotId = column(row, "grant_bot_id");
        const grantOwnerId = column(row, "grant_owner_id");
        if (column(row, "grant_workflow_id") !== workflowId ||
            typeof grantBotId !== "string" || !grantBotId || grantBotId === "*" ||
            (Number(column(row, "grant_can_view")) !== 1 && Number(column(row, "grant_can_edit")) !== 1) ||
            !batch.some(bot => bot.botId === grantBotId &&
              (grantOwnerId === "*" || bot.ownerId === grantOwnerId))) continue;
        workflows.set(workflowId, {
          workflowId,
          title: column(row, "title") || workflowId,
          packId: column(row, "pack_id") ?? null,
          updatedAt: toEpochMs(column(row, "gmt_modified")),
          ownerId: column(row, "owner_id") ?? null,
        });
      }
    }
    return [...workflows.values()];
  }
}

/** Drivers may uppercase result labels, never the identity values themselves. */
function column<K extends keyof GrantSummary>(row: GrantSummary, key: K): GrantSummary[K] {
  return Object.hasOwn(row, key) ? row[key] : row[key.toUpperCase() as K];
}

function toEpochMs(value: Date | string | number | null): number {
  if (value == null) return 0;
  if (value instanceof Date) return finite(value.getTime());
  if (typeof value === "number") return finite(Math.abs(value) >= 1e12 ? value : value * 1000);
  const text = value.trim();
  if (!text) return 0;
  if (/^-?\d+(?:\.\d+)?$/.test(text)) return toEpochMs(Number(text));
  // SQL DATETIME and zone-less ISO values are interpreted consistently as UTC.
  const iso = text.replace(" ", "T");
  const zoned = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(iso) ? `${iso}Z` : iso;
  return finite(Date.parse(zoned));
}

function finite(value: number): number {
  return Number.isFinite(value) ? value : 0;
}
