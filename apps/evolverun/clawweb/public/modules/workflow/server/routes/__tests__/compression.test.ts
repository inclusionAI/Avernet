import express from "express";
import { once } from "node:events";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createCompressionRouter } from "../compression.js";
import type { CompressionRepository } from "../../repositories/compression-repository.js";

let server: ReturnType<express.Application["listen"]> | null = null;

async function start(
  isAdmin: boolean,
  repository: Partial<CompressionRepository>,
  options: Parameters<typeof createCompressionRouter>[1] = {},
) {
  const app = express();
  app.use((req, _res, next) => {
    req.isAdmin = isAdmin;
    next();
  });
  app.use("/api", createCompressionRouter(repository as CompressionRepository, options));
  const instance = app.listen(0, "127.0.0.1");
  await once(instance, "listening");
  server = instance;
  const address = instance.address();
  if (!address || typeof address === "string") throw new Error("test server did not bind");
  return `http://127.0.0.1:${address.port}`;
}

afterEach(async () => {
  const active = server;
  server = null;
  if (active) await new Promise<void>((resolve) => active.close(() => resolve()));
});

const overview = {
  events: [],
  limit: 100,
  offset: 0,
  hasMore: false,
  summary: {
    eventCount: 0,
    flowCount: 0,
    compressedCount: 0,
    compressedEventCount: 0,
    effectiveEventCount: 0,
    fallbackCount: 0,
    inputTokens: 0,
    outputTokens: 0,
    tokensSaved: 0,
    savedTokens: 0,
    averageRatio: null,
    averageDurationMs: null,
    algorithms: [],
  },
};

describe("compression routes", () => {
  it("rejects global overview for non-admins before reading repository data", async () => {
    const repository = { listOverview: vi.fn().mockResolvedValue(overview) };
    const baseUrl = await start(false, repository);

    const response = await fetch(`${baseUrl}/api/compression/overview`);

    expect(response.status).toBe(403);
    expect(await response.json()).toMatchObject({ code: "FORBIDDEN" });
    expect(repository.listOverview).not.toHaveBeenCalled();
  });

  it("allows an admin to read global overview and forwards filters", async () => {
    const repository = { listOverview: vi.fn().mockResolvedValue(overview) };
    const baseUrl = await start(true, repository);

    const response = await fetch(`${baseUrl}/api/compression/overview?from=1700000000&to=1700000100&limit=12`);

    expect(response.status).toBe(200);
    expect(repository.listOverview).toHaveBeenCalledWith({
      limit: 12,
      offset: 0,
      workflowId: undefined,
      fromMs: 1_700_000_000_000,
      toMs: 1_700_000_100_000,
    });
  });

  it("allows a non-admin to read only an authorized workflow overview", async () => {
    const repository = { listOverview: vi.fn().mockResolvedValue(overview) };
    const permissionRepo = {
      getViewByIdsForOwner: vi.fn().mockResolvedValue({ restrictedIds: new Set(["wf-1"]), viewableIds: new Set(["wf-1"]) }),
      resolveRunViewScope: vi.fn().mockResolvedValue("all"),
    };
    const baseUrl = await start(false, repository, { permissionRepo: permissionRepo as never });

    const response = await fetch(`${baseUrl}/api/compression/overview?workflowId=wf-1`, { headers: { "X-User-Id": "viewer-1" } });

    expect(response.status).toBe(200);
    expect(repository.listOverview).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "wf-1" }));
    expect(permissionRepo.getViewByIdsForOwner).toHaveBeenCalledWith("viewer-1");
  });

  it("enforces workflow access before returning per-flow events", async () => {
    const repository = { listByFlowId: vi.fn().mockResolvedValue({ events: [], limit: 100, offset: 0, hasMore: false }) };
    const permissionRepo = {
      getViewByIdsForOwner: vi.fn().mockResolvedValue({ restrictedIds: new Set(["wf-1"]), viewableIds: new Set() }),
    };
    const baseUrl = await start(false, repository, {
      permissionRepo: permissionRepo as never,
      resolveWorkflowId: vi.fn().mockResolvedValue("wf-1"),
    });

    const response = await fetch(`${baseUrl}/api/runs/flow-1/compression`, { headers: { "X-User-Id": "viewer-1" } });

    expect(response.status).toBe(403);
    expect(repository.listByFlowId).not.toHaveBeenCalled();
  });

  it("returns per-flow data for an authorized viewer", async () => {
    const repository = { listByFlowId: vi.fn().mockResolvedValue({ events: [{ eventId: "EVT-1" }], limit: 100, offset: 0, hasMore: false }) };
    const permissionRepo = {
      getViewByIdsForOwner: vi.fn().mockResolvedValue({ restrictedIds: new Set(["wf-1"]), viewableIds: new Set(["wf-1"]) }),
      resolveRunViewScope: vi.fn().mockResolvedValue("all"),
    };
    const baseUrl = await start(false, repository, {
      permissionRepo: permissionRepo as never,
      resolveWorkflowId: vi.fn().mockResolvedValue("wf-1"),
    });

    const response = await fetch(`${baseUrl}/api/runs/flow-1/compression?limit=2&offset=1`, { headers: { "X-User-Id": "viewer-1" } });

    expect(response.status).toBe(200);
    expect(await response.json()).toMatchObject({ flowId: "flow-1", events: [{ eventId: "EVT-1" }] });
    expect(repository.listByFlowId).toHaveBeenCalledWith("flow-1", { limit: 2, offset: 1, allowedBotOrigins: undefined });
  });

  it("filters workflow overview by the viewer's exact bot origins", async () => {
    const repository = { listOverview: vi.fn().mockResolvedValue(overview) };
    const permissionRepo = {
      getViewByIdsForOwner: vi.fn().mockResolvedValue({ restrictedIds: new Set(["wf-1"]), viewableIds: new Set(["wf-1"]) }),
      resolveRunViewScope: vi.fn().mockResolvedValue({ bots: [{ botId: "bot-a", ownerId: "owner-1" }] }),
    };
    const baseUrl = await start(false, repository, { permissionRepo: permissionRepo as never });

    const response = await fetch(`${baseUrl}/api/compression/overview?workflowId=wf-1`, { headers: { "X-User-Id": "viewer-1" } });

    expect(response.status).toBe(200);
    expect(repository.listOverview).toHaveBeenCalledWith(expect.objectContaining({ allowedBotOrigins: ["bot-a:owner-1"] }));
  });

  it("rejects malformed and reversed time windows", async () => {
    const repository = { listOverview: vi.fn().mockResolvedValue(overview) };
    const baseUrl = await start(true, repository);

    const malformed = await fetch(`${baseUrl}/api/compression/overview?from=not-a-time`);
    const reversed = await fetch(`${baseUrl}/api/compression/overview?from=1700000100&to=1700000000`);

    expect(malformed.status).toBe(400);
    expect(reversed.status).toBe(400);
    expect(repository.listOverview).not.toHaveBeenCalled();
  });
});
