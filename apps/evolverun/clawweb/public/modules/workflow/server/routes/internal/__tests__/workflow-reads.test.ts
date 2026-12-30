// @vitest-environment node
import { once } from "node:events";
import type { Server } from "node:http";
import Database from "better-sqlite3";
import express from "express";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { runMigrations, SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { WorkflowDeployHistoryRepository } from "../../../repositories/workflow-deploy-history-repository.js";
import { WorkflowSpecRepository } from "../../../repositories/workflow-spec-repository.js";
import { createInternalWorkflowReadsRouter } from "../workflow-reads.js";

let raw: Database.Database;
let db: SqliteDatabase;
let repo: WorkflowSpecRepository;
let permissions: BotWorkflowPermissionRepository;
let server: Server;
let base: string;

beforeEach(async () => {
  vi.stubEnv("SERVER_ENV", "prepub");
  raw = new Database(":memory:");
  db = new SqliteDatabase(raw);
  await runMigrations(db, "sqlite");
  repo = new WorkflowSpecRepository(db);
  permissions = new BotWorkflowPermissionRepository(db);

  const app = express();
  app.use(express.json());
  app.use("/reads", createInternalWorkflowReadsRouter(repo, permissions));
  app.use("/unconfigured", createInternalWorkflowReadsRouter(null, null));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

afterEach(async () => {
  await new Promise<void>(resolve => server.close(() => resolve()));
  await db.close();
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

function post(path: string, body: unknown) {
  return fetch(base + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function seedWorkflows(): void {
  const now = 1000;
  db.exec(`INSERT INTO workflow_specs
    (workflow_id, pack_id, spec_json, gmt_create, gmt_modified, title, owner_id, version)
    VALUES
      ('alpha', 'pack-a', '{"id":"alpha","title":"Alpha"}', ${now}, ${now}, 'Alpha', 'owner', 3),
      ('beta', 'pack-b', '{"id":"beta","title":"Beta"}', ${now}, ${now}, 'Beta', 'owner', NULL),
      ('hidden', 'pack-c', '{"id":"hidden","title":"Hidden"}', ${now}, ${now}, 'Hidden', 'owner', NULL)`);
}

function grant(botId: string | null, ownerId: string, workflowId: string, canView = 1): void {
  db.exec(`INSERT INTO bot_workflow_permissions
    (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified)
    VALUES (${botId === null ? "NULL" : `'${botId}'`}, '${ownerId}', '${workflowId}', 'pre', ${canView}, 0, 0, 1000, 1000)`);
}

describe("internal workflow reads", () => {
  it("fails closed when no workflow permission records exist", async () => {
    seedWorkflows();
    const response = await post("/reads/workflows", { botOwnerId: "owner", botId: "bot" });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [] });
  });

  it("returns an empty list without loading the catalog when the requested Bot has no viewable workflows", async () => {
    seedWorkflows();
    const listSummaries = vi.spyOn(repo, "listSummaries");

    const response = await post("/reads/workflows", { botOwnerId: "owner", botId: "bot" });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [] });
    expect(listSummaries).not.toHaveBeenCalled();
  });

  it("lists only workflows granted to the exact Bot and applies optional search", async () => {
    seedWorkflows();
    grant("bot", "owner", "alpha");
    grant(null, "owner", "beta");
    grant("other", "owner", "hidden");

    const list = await post("/reads/workflows", { botOwnerId: "owner", botId: "bot" });
    expect(list.status).toBe(200);
    expect(await list.json()).toEqual({
      success: true,
      data: [
        { workflow_id: "alpha", pack_id: "pack-a", title: "Alpha", gmt_modified: 1000, owner_id: "owner", resolved_owner_id: "owner" },
        { workflow_id: "beta", pack_id: "pack-b", title: "Beta", gmt_modified: 1000, owner_id: "owner", resolved_owner_id: "owner" },
      ],
    });

    const searched = await post("/reads/workflows", { botOwnerId: "owner", botId: "bot", search: " beta " });
    const body = await searched.json() as { success: boolean; data: Array<{ workflow_id: string }> };
    expect(searched.status).toBe(200);
    expect(body.success).toBe(true);
    expect(body.data.map(row => row.workflow_id)).toEqual(["beta"]);
  });

  it.each([
    ["global all-Bot wildcard", null, "*", true],
    ["global matching-Bot wildcard", "bot", "*", true],
    ["global different-Bot wildcard", "other", "*", false],
    ["owner all-Bot wildcard", "*", "owner", true],
    ["specified Bot", "bot", "owner", true],
    ["owner different-Bot", "other", "owner", false],
  ])("keeps list and detail view authorization consistent for a %s grant", async (
    _caseName, grantedBotId, grantedOwnerId, allowed,
  ) => {
    seedWorkflows();
    grant(grantedBotId, grantedOwnerId, "alpha", 1);

    const list = await post("/reads/workflows", { botOwnerId: "owner", botId: "bot" });
    const listBody = await list.json() as { data: Array<{ workflow_id: string }> };
    expect(list.status).toBe(200);
    expect(listBody.data.map(row => row.workflow_id)).toEqual(allowed ? ["alpha"] : []);

    const detail = await post("/reads/workflow-spec", {
      botOwnerId: "owner", botId: "bot", workflowId: "alpha",
    });
    expect(detail.status).toBe(allowed ? 200 : 403);
    if (allowed) {
      expect(await detail.json()).toMatchObject({ success: true, data: { workflow_id: "alpha" } });
    } else {
      expect(await detail.json()).toMatchObject({ success: false, error: "Forbidden" });
    }
  });

  it("resolves the displayed owner through the active deployment history", async () => {
    seedWorkflows();
    grant("bot", "owner", "alpha");
    await new WorkflowDeployHistoryRepository(db).insert({
      packId: "pack-a", workflowId: "alpha", deployNumber: 1, version: 3,
      tagName: "deploy/alpha/#1", action: "deploy", specJson: "{}",
      botId: "bot", ownerId: "deploy-owner", isActive: true,
    });
    const historyApp = express();
    historyApp.use(express.json());
    historyApp.use("/reads", createInternalWorkflowReadsRouter(
      new WorkflowSpecRepository(db, new WorkflowDeployHistoryRepository(db)), permissions));
    const historyServer = historyApp.listen(0, "127.0.0.1");
    await once(historyServer, "listening");
    try {
      const historyBase = `http://127.0.0.1:${(historyServer.address() as { port: number }).port}`;
      const response = await fetch(`${historyBase}/reads/workflows`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ botOwnerId: "owner", botId: "bot" }),
      });
      expect(await response.json()).toEqual({
        success: true,
        data: [{ workflow_id: "alpha", pack_id: "pack-a", title: "Alpha", gmt_modified: 1000, owner_id: "owner", resolved_owner_id: "deploy-owner" }],
      });
    } finally {
      await new Promise<void>(resolve => historyServer.close(() => resolve()));
    }
  });

  it.each([
    [{ botOwnerId: "owner" }, "botId"],
    [{ botId: "bot" }, "botOwnerId"],
    [{ botOwnerId: "owner", botId: "*" }, "botId"],
    [{ botOwnerId: "owner", botId: "bot", unexpected: "x" }, "unexpected"],
    [{ botOwnerId: "owner", botId: "bot", search: "" }, "search"],
  ])("rejects malformed list input %j", async (body, field) => {
    const response = await post("/reads/workflows", body);
    expect(response.status).toBe(400);
    const payload = await response.json();
    expect(payload).toMatchObject({ success: false, error: "Bad Request" });
    expect(payload.message).toContain(field);
  });

  it("returns the raw workflow row only with view permission", async () => {
    seedWorkflows();
    grant("bot", "owner", "alpha");
    grant("bot", "owner", "hidden", 0);

    const allowed = await post("/reads/workflow-spec", {
      botOwnerId: "owner", botId: "bot", workflowId: "alpha",
    });
    expect(allowed.status).toBe(200);
    expect(await allowed.json()).toEqual({
      success: true,
      data: {
        id: expect.any(Number),
        workflow_id: "alpha",
        pack_id: "pack-a",
        spec_json: '{"id":"alpha","title":"Alpha"}',
        gmt_create: 1000,
        gmt_modified: 1000,
        title: "Alpha",
        version: 3,
        owner_id: "owner",
      },
    });

    const denied = await post("/reads/workflow-spec", {
      botOwnerId: "owner", botId: "bot", workflowId: "hidden",
    });
    expect(denied.status).toBe(403);
    expect(await denied.json()).toMatchObject({ success: false, error: "Forbidden" });
  });

  it("returns 404 when a non-binary workflow store returns a collation-aliased row", async () => {
    seedWorkflows();
    grant("bot", "owner", "alpha");
    const row = await repo.findByWorkflowId("alpha");
    if (!row) throw new Error("seeded workflow is missing");
    const exactLookup = vi.spyOn(repo, "findByWorkflowId")
      .mockResolvedValueOnce({ ...row, workflow_id: "ALPHA" });

    const response = await post("/reads/workflow-spec", {
      botOwnerId: "owner", botId: "bot", workflowId: "alpha",
    });
    expect(response.status).toBe(404);
    expect(await response.json()).toMatchObject({ success: false, error: "Not Found" });
    expect(exactLookup).toHaveBeenCalledWith("alpha");
  });

  it("reports an authorized but missing workflow as not found and rejects malformed spec input", async () => {
    seedWorkflows();
    grant("bot", "owner", "alpha");
    grant("bot", "owner", "missing");

    const missing = await post("/reads/workflow-spec", {
      botOwnerId: "owner", botId: "bot", workflowId: "missing",
    });
    expect(missing.status).toBe(404);
    expect(await missing.json()).toMatchObject({ success: false, error: "Not Found" });

    const invalid = await post("/reads/workflow-spec", {
      botOwnerId: "owner", botId: "bot", workflowId: "alpha", extra: true,
    });
    expect(invalid.status).toBe(400);
    const payload = await invalid.json();
    expect(payload.message).toContain("extra");
  });

  it("fails closed without leaking storage diagnostics when the authorization read fails", async () => {
    seedWorkflows();
    grant("bot", "owner", "alpha");
    const failing = vi.spyOn(permissions, "getViewableWorkflowIdsForBot")
      .mockRejectedValueOnce(new Error("private database diagnostic"));
    const error = vi.spyOn(console, "error").mockImplementation(() => {});

    const response = await post("/reads/workflows", { botOwnerId: "owner", botId: "bot" });
    expect(await response.json()).toEqual({
      success: false,
      error: "Internal Server Error",
      message: "Internal workflow read failed",
    });
    expect(response.status).toBe(500);
    expect(failing).toHaveBeenCalledWith("owner", "bot");
    expect(JSON.stringify(error.mock.calls)).not.toContain("private database diagnostic");
  });

  it.each([
    ["/reads/workflows", { botOwnerId: "owner", botId: "bot" }],
    ["/reads/workflow-spec", { botOwnerId: "owner", botId: "bot", workflowId: "alpha" }],
  ])("requires configured repositories on %s", async (path, body) => {
    const response = await post(path.replace("/reads", "/unconfigured"), body);
    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({ success: false, error: "Service Unavailable" });
  });
});

