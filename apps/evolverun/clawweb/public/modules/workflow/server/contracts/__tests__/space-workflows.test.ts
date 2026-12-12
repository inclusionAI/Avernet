// @vitest-environment node
import { createHash } from "node:crypto";
import { describe, expect, expectTypeOf, it, vi } from "vitest";
import type { AccessibleSpace, SpaceDirectory } from "@avernet/clawweb-shared/server/services/space-directory";
import type { RequestIdentity } from "@avernet/clawweb-shared/server/types/request-identity";
import { SpaceWorkflowError, type SpaceWorkflowBot, type SpaceWorkflowBotDirectory,
  type SpaceWorkflowItem, type SpaceWorkflowListInput, type SpaceWorkflowListResult, type SpaceWorkflowReader, type SpaceWorkflowService } from "../space-workflows.js";
import { createSpaceWorkflowService } from "../../services/space-workflow-service.js";

/** Consumer-level conformance: both Plugin APIs must be invoked via the Service API. */
describe("space workflow v1 contracts", () => {
  it("passes verified identity and the authoritative space unchanged through replaceable ports", async () => {
    const identity: RequestIdentity = { userId: "member:Exact" };
    const space: AccessibleSpace = { id: "0097", name: "Team", type: "TEAM", role: "MEMBER" };
    const candidates: SpaceWorkflowBot[] = [{ ownerId: "Owner:A", botId: "Bot:B" }];
    const item: SpaceWorkflowItem = { workflowId: "wf", title: "Workflow", packId: null, updatedAt: 10, ownerId: null };
    const spaces: SpaceDirectory = { listAccessibleSpaces: vi.fn(async () => [space]) };
    const bots: SpaceWorkflowBotDirectory = { listAccessibleBots: vi.fn(async () => candidates) };
    const reader: SpaceWorkflowReader = { listForBots: vi.fn(async () => [item]) };
    const service: SpaceWorkflowService = createSpaceWorkflowService({ spaces, bots, reader });
    expect(await service.list({ identity, spaceId: "0097", page: 1, pageSize: 100, search: "" }))
      .toEqual({ items: [item], total: 1, page: 1, pageSize: 100,
        revision: createHash("sha256").update(JSON.stringify([identity.userId, "0097", "", [item]])).digest("hex") });
    expect(spaces.listAccessibleSpaces).toHaveBeenCalledExactlyOnceWith({ identity });
    expect(bots.listAccessibleBots).toHaveBeenCalledExactlyOnceWith({ identity, space });
    expect(reader.listForBots).toHaveBeenCalledExactlyOnceWith(candidates);
  });

  it("declares an optional input revision, mandatory output revision, and sanitized collection error", () => {
    expectTypeOf<SpaceWorkflowListInput>().toHaveProperty("revision").toEqualTypeOf<string | undefined>();
    expectTypeOf<SpaceWorkflowListResult>().toHaveProperty("revision").toEqualTypeOf<string>();
    const error = new SpaceWorkflowError("COLLECTION_CHANGED");
    expect(error).toMatchObject({ name: "SpaceWorkflowError", code: "COLLECTION_CHANGED", message: "Workflow collection changed" });
    expect(error).not.toHaveProperty("status");
  });

  it("declares transport-free errors and fails before downstream plugins for a forbidden space", async () => {
    const bots = { listAccessibleBots: vi.fn(async () => []) };
    const reader = { listForBots: vi.fn(async () => []) };
    const service = createSpaceWorkflowService({ spaces: { listAccessibleSpaces: async () => [] }, bots, reader });
    const result = service.list({ identity: { userId: "admin" }, spaceId: "97", page: 1, pageSize: 100 });
    await expect(result).rejects.toBeInstanceOf(SpaceWorkflowError);
    await expect(result).rejects.toMatchObject({ code: "SPACE_FORBIDDEN" });
    expect(bots.listAccessibleBots).not.toHaveBeenCalled();
    expect(reader.listForBots).not.toHaveBeenCalled();
  });
});
