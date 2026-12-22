/**
 * Batched readers for executable-workflow discovery.
 *
 * SQL predicates are candidate lookups only. Exact JavaScript comparisons make
 * the authorization decision so database collation cannot merge identities.
 */
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { getCurrentEnv } from "@avernet/clawweb-shared/server/env";
import type { BotWorkflowPermissionRow } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { normalizeWorkflowSpec } from "../workflow.js";
import { parse as parseYaml } from "yaml";
import { isValidExecutableWorkflowCommand } from "../contracts/executable-workflows.js";
import type {
  ExecutableWorkflowBot,
  ExecutableWorkflowMetadataItem,
  ExecutableWorkflowPermissionSets,
} from "../contracts/executable-workflows.js";

const PERMISSION_COLUMNS = "bot_id, bot_owner_id, workflow_id, can_view, can_execute, can_edit, gmt_create, gmt_modified";

const WORKFLOW_COLUMNS = "workflow_id, pack_id, spec_json, title, gmt_modified";

const FACADE_COLUMNS =
  "id, command, workflow_id, pack_id, remark, gmt_create, gmt_modified";

function chunks<T>(items: T[], size = 100): T[][] {
  const result: T[][] = [];
  for (let offset = 0; offset < items.length; offset += size) {
    result.push(items.slice(offset, offset + size));
  }
  return result;
}

function isAllBotScope(botId: string | null): boolean {
  return !botId || botId === "*";
}

export class ExecutableWorkflowPermissionRepository {
  constructor(private readonly db: IDatabase) {}

  async listExecutableSets(input: {
    userId: string;
    target: ExecutableWorkflowBot;
    accessibleBots: ExecutableWorkflowBot[];
    purpose?: "configuration";
  }): Promise<ExecutableWorkflowPermissionSets> {
    const { userId, target, accessibleBots } = input;
    const env = getCurrentEnv();
    const configuration = input.purpose === "configuration";
    const requestedGrant = configuration ? "(can_execute = 1 OR can_edit = 1)" : "can_execute = 1";
    // Grants remain shared across environments. Also read exact current bindings
    // even without an execute bit. SELECT * privately supports pre-v171 schemas
    // without catching a failed query and retrying as if no overrides existed.
    const directCandidates = await this.db.query<BotWorkflowPermissionRow & { binding_enabled?: number | null }>(
      `SELECT * FROM bot_workflow_permissions
       WHERE (${requestedGrant} AND (bot_owner_id IN (?, ?) OR bot_owner_id = '*'))
          OR (bot_id = ? AND bot_owner_id = ? AND env = ?)`,
      [userId, target.ownerId, target.botId, target.ownerId, env],
    );

    const userWorkflowIds = new Set<string>();
    const targetWorkflowIds = new Set<string>();
    const disabledTargetWorkflowIds = new Set<string>();
    const userEditIds = new Set<string>();
    const targetEditIds = new Set<string>();
    const exactExecuteGrantCounts = new Map<string, number>();
    for (const row of directCandidates) {
      const exactTarget = !isAllBotScope(row.bot_id) && row.bot_id === target.botId && row.bot_owner_id === target.ownerId;
      if (exactTarget && row.env === env && Object.hasOwn(row, "binding_enabled")) {
        if (row.binding_enabled === 0) disabledTargetWorkflowIds.add(row.workflow_id);
        else if (row.binding_enabled !== 1 && row.binding_enabled !== null) throw new Error("Invalid workflow binding flag");
      }
      const globalGrant = row.bot_owner_id === "*" && isAllBotScope(row.bot_id);
      // Direct user grants are additive and do not depend on bot_id. A concrete
      // Bot can inherit its owner's all-Bot grant, not a sibling Bot's grant.
      const userGrant = globalGrant || row.bot_owner_id === userId;
      const targetGrant = globalGrant || exactTarget || (row.bot_owner_id === target.ownerId && isAllBotScope(row.bot_id));
      if (configuration && row.can_edit === 1) {
        if (userGrant) userEditIds.add(row.workflow_id);
        if (targetGrant) targetEditIds.add(row.workflow_id);
      }
      if (row.can_execute !== 1) continue;
      if (userGrant) userWorkflowIds.add(row.workflow_id);
      if (targetGrant) targetWorkflowIds.add(row.workflow_id);
      // The binding API addresses a physical grant in the current environment.
      // Inherited or cross-environment execute access alone cannot supply it.
      if (configuration && exactTarget && row.env === env) {
        exactExecuteGrantCounts.set(row.workflow_id, (exactExecuteGrantCounts.get(row.workflow_id) ?? 0) + 1);
      }
    }

    const pairs = new Map<string, ExecutableWorkflowBot>();
    for (const bot of accessibleBots) {
      if (!bot.botId || !bot.ownerId) continue;
      pairs.set(JSON.stringify([bot.botId, bot.ownerId]), bot);
    }
    for (const batch of chunks([...pairs.values()])) {
      const conditions = batch.map(() => "(bot_id = ? AND (bot_owner_id = ? OR bot_owner_id = '*'))");
      const candidates = await this.db.query<BotWorkflowPermissionRow>(
        `SELECT ${PERMISSION_COLUMNS} FROM bot_workflow_permissions
         WHERE ${requestedGrant} AND (${conditions.join(" OR ")})`,
        batch.flatMap(bot => [bot.botId, bot.ownerId]),
      );
      for (const row of candidates) {
        const matches = batch.some(bot =>
          row.bot_id === bot.botId && (row.bot_owner_id === bot.ownerId || row.bot_owner_id === "*"));
        if (!matches) continue;
        if (row.can_execute === 1) userWorkflowIds.add(row.workflow_id);
        if (configuration && row.can_edit === 1) userEditIds.add(row.workflow_id);
      }
    }

    let configurationWorkflowIds: string[] | undefined;
    if (configuration) {
      // bindingAccess rejects multiple SQL matches before comparing exact IDs.
      // Count with the database's own collation too: legacy schemas may lack the
      // composite unique index, so an exact row plus an alias can be ambiguous.
      const uniqueRows = await this.db.query<{ workflow_id: string }>(
        `SELECT workflow_id FROM bot_workflow_permissions
         WHERE bot_id = ? AND bot_owner_id = ? AND env = ? AND can_execute = 1
         GROUP BY workflow_id HAVING COUNT(*) = 1`,
        [target.botId, target.ownerId, env],
      );
      const unambiguousIds = new Set(uniqueRows.map(row => row.workflow_id));
      configurationWorkflowIds = [...userWorkflowIds].filter(workflowId =>
        targetWorkflowIds.has(workflowId) && userEditIds.has(workflowId) && targetEditIds.has(workflowId)
        && exactExecuteGrantCounts.get(workflowId) === 1 && unambiguousIds.has(workflowId));
    }
    return {
      userWorkflowIds: [...userWorkflowIds],
      targetWorkflowIds: [...targetWorkflowIds],
      disabledTargetWorkflowIds: [...disabledTargetWorkflowIds],
      ...(configurationWorkflowIds === undefined ? {} : { configurationWorkflowIds }),
    };
  }
}

type WorkflowSpecMetadataRow = {
  workflow_id: string;
  pack_id: string | null;
  spec_json: string;
  title: string | null;
  gmt_modified: Date | string | number;
};

type FacadeBindingMetadataRow = {
  id: number;
  command: string;
  workflow_id: string;
  gmt_modified: Date | string | number;
};

function toEpochMs(value: Date | string | number | null | undefined): number {
  if (value == null) return 0;
  if (value instanceof Date) return value.getTime();
  if (typeof value === "number") return value > 1e12 ? value : value * 1000;
  const raw = String(value).trim();
  if (!raw) return 0;
  const parsed = new Date(raw.includes("T") ? raw : `${raw.replace(" ", "T")}Z`).getTime();
  return Number.isNaN(parsed) ? 0 : parsed;
}

function readSpecFacadeCommand(spec: {
  facade?: unknown;
}): string | null {
  if (spec.facade && typeof spec.facade === "object" && !Array.isArray(spec.facade)) {
    const command = (spec.facade as { command?: unknown }).command;
    if (typeof command === "string" && command) return command;
  }
  return null;
}

export class ExecutableWorkflowMetadataRepository {
  constructor(private readonly db: IDatabase) {}

  async listMetadata(workflowIds: string[]): Promise<ExecutableWorkflowMetadataItem[]> {
    validateWorkflowIds(workflowIds);
    const requested = new Set(workflowIds);
    const specRows = new Map<string, WorkflowSpecMetadataRow>();
    for (const batch of chunks([...requested])) {
      const placeholders = batch.map(() => "?");
      const rows = await this.db.query<WorkflowSpecMetadataRow>(
        `SELECT ${WORKFLOW_COLUMNS} FROM workflow_specs WHERE workflow_id IN (${placeholders.join(", ")})`,
        batch,
      );
      for (const row of rows) {
        if (requested.has(row.workflow_id)) specRows.set(row.workflow_id, row);
      }
    }

    const facadeRows = new Map<string, FacadeBindingMetadataRow[]>();
    for (const batch of chunks([...requested])) {
      const placeholders = batch.map(() => "?");
      const rows = await this.db.query<FacadeBindingMetadataRow>(
        `SELECT ${FACADE_COLUMNS} FROM facade_bindings WHERE workflow_id IN (${placeholders.join(", ")})`,
        batch,
      );
      for (const row of rows) {
        if (!requested.has(row.workflow_id)) continue;
        const bindings = facadeRows.get(row.workflow_id) ?? [];
        bindings.push(row);
        facadeRows.set(row.workflow_id, bindings);
      }
    }

    const items: ExecutableWorkflowMetadataItem[] = [];
    for (const [workflowId, row] of specRows) {
      let spec;
      try {
        const parsed = JSON.parse(row.spec_json) as Record<string, unknown>;
        if (typeof parsed.content === "string" && !Array.isArray(parsed.nodes)) {
          spec = normalizeWorkflowSpec(parseYaml(parsed.content) as unknown);
        } else {
          spec = normalizeWorkflowSpec(parsed);
        }
      } catch {
        // A known bad registered record is excluded; storage failures still throw.
        continue;
      }
      if (spec.id !== workflowId) continue;

      const binding = (facadeRows.get(workflowId) ?? [])
        .sort((left, right) => toEpochMs(right.gmt_modified) - toEpochMs(left.gmt_modified) || right.id - left.id)
        .find(row => isValidExecutableWorkflowCommand(row.command));
      const latestCommand = binding?.command ?? null;
      items.push({
        workflowId,
        title: spec.title?.trim() || row.title?.trim() || workflowId,
        packId: row.pack_id,
        updatedAt: toEpochMs(row.gmt_modified),
        facadeBindingCommand: latestCommand,
        specFacadeCommand: readSpecFacadeCommand(spec),
      });
    }
    return items;
  }
}

function validateWorkflowIds(workflowIds: string[]): void {
  if (workflowIds.some(id => typeof id !== "string" || !id || id.length > 255)) {
    throw new Error("Invalid executable workflow identifier");
  }
}
