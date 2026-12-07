import { createHash } from "node:crypto";
import type { SpaceDirectory } from "@avernet/clawweb-shared/server/services/space-directory";
import { SpaceWorkflowError, type SpaceWorkflowBotDirectory, type SpaceWorkflowItem,
  type SpaceWorkflowReader, type SpaceWorkflowService } from "../contracts/space-workflows.js";

/** No identity, membership, Bot, or permission results are cached across calls. */
export function createSpaceWorkflowService(deps: {
  spaces: SpaceDirectory;
  bots: SpaceWorkflowBotDirectory;
  reader: SpaceWorkflowReader;
}): SpaceWorkflowService {
  return {
    async list({ identity, spaceId, page, pageSize, search, revision: expectedRevision }) {
      const spaces = await dependency(() => deps.spaces.listAccessibleSpaces({ identity }));
      const space = spaces.find(candidate => candidate.id === spaceId);
      if (!space) throw new SpaceWorkflowError("SPACE_FORBIDDEN");

      const bots = await dependency(() => deps.bots.listAccessibleBots({ identity, space }));
      const rows = bots.length === 0 ? [] : await dependency(() => deps.reader.listForBots(bots));
      const unique = new Map<string, SpaceWorkflowItem>();
      for (const row of rows) {
        const previous = unique.get(row.workflowId);
        if (!previous || row.updatedAt > previous.updatedAt) unique.set(row.workflowId, row);
      }
      const needle = (search ?? "").toLowerCase();
      const matching = [...unique.values()].filter(row =>
        row.workflowId.toLowerCase().includes(needle) || row.title.toLowerCase().includes(needle));
      matching.sort((a, b) => b.updatedAt - a.updatedAt ||
        (a.workflowId < b.workflowId ? -1 : a.workflowId > b.workflowId ? 1 : 0));
      const revision = createHash("sha256")
        .update(JSON.stringify([identity.userId, spaceId, search ?? "", matching])).digest("hex");
      if (expectedRevision !== undefined && expectedRevision !== revision) {
        throw new SpaceWorkflowError("COLLECTION_CHANGED");
      }
      const offset = (page - 1) * pageSize;
      return { items: matching.slice(offset, offset + pageSize), total: matching.length, page, pageSize, revision };
    },
  };
}

async function dependency<T>(read: () => Promise<T>): Promise<T> {
  try {
    return await read();
  } catch {
    // A provider failure is not evidence that the user lacks membership.
    throw new SpaceWorkflowError("DEPENDENCY_UNAVAILABLE");
  }
}
