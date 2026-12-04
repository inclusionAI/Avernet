// @vitest-environment node
import { once } from "node:events";
import type { Server } from "node:http";
import Database from "better-sqlite3";
import express from "express";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { migrations } from "@avernet/clawweb-shared/server/schema";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { HttpCallbackConfigRepository } from "../../repositories/http-callback-config-repository.js";
import { createWorkflowsRouter } from "../workflows.js";

const WORKFLOW_ID = "callback-route-workflow";
const LEGACY_EVENTS = [
  "workflow_started", "node_started", "node_succeeded", "node_failed", "node_skipped",
  "workflow_succeeded", "workflow_failed",
];
let raw: Database.Database;
let db: SqliteDatabase;
let server: Server;
let baseUrl: string;

beforeEach(async () => {
  raw = new Database(":memory:");
  db = new SqliteDatabase(raw);
  const callbackMigration = migrations.find(migration => migration.version === 63);
  if (!callbackMigration) throw new Error("HTTP callback schema migration is missing");
  for (const sql of callbackMigration.sql) raw.exec(sql);
  raw.exec(`CREATE TABLE bot_workflow_permissions (
    id INTEGER PRIMARY KEY, bot_id TEXT, bot_owner_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL, env TEXT NOT NULL,
    can_view INTEGER NOT NULL, can_execute INTEGER NOT NULL, can_edit INTEGER NOT NULL,
    gmt_create INTEGER NOT NULL, gmt_modified INTEGER NOT NULL
  )`);
  const permissions = new BotWorkflowPermissionRepository(db);
  await permissions.upsert({
    workflow_id: WORKFLOW_ID, bot_id: null, bot_owner_id: "callback-editor", can_view: 1, can_edit: 1, can_execute: 0,
  });
  const app = express();
  app.use(express.json());
  app.use((req, _res, next) => { req.isAdmin = req.header("X-Test-Admin") === "true"; next(); });
  app.use("/api/workflows", createWorkflowsRouter(
    null, null, permissions, null, null, new HttpCallbackConfigRepository(db),
  ));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Callback test server did not bind");
  baseUrl = `http://127.0.0.1:${address.port}/api/workflows`;
});

afterEach(async () => {
  try {
    if (server?.listening) {
      await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
    }
  } finally {
    if (db) await db.close();
  }
});

function request(workflowId: string, init: RequestInit = {}, configId?: string) {
  const suffix = configId ? `/${encodeURIComponent(configId)}` : "";
  return fetch(`${baseUrl}/${encodeURIComponent(workflowId)}/callback-configs${suffix}`, {
    ...init,
    headers: {
      "Content-Type": "application/json", "X-User-Id": "callback-editor",
      ...(workflowId === "__platform__" ? { "X-Test-Admin": "true" } : {}),
      ...init.headers,
    },
  });
}

function create(workflowId: string, notifyOn: string[]) {
  return request(workflowId, {
    method: "POST",
    body: JSON.stringify({ name: "Route callback", url: "https://example.com/callback", notifyOn }),
  });
}

function storedEvents(configId: string) {
  return raw.prepare("SELECT notify_on FROM http_callback_configs WHERE config_id = ?")
    .get(configId) as { notify_on: string } | undefined;
}

describe("HTTP callback configuration route persistence", () => {
  it.each([WORKFLOW_ID, "__platform__"])("creates and reloads a cancellation-only subscription for %s", async workflowId => {
    // Real HTTP, router, permission checks, repository and SQLite; no mocked fetch or storage.
    const response = await create(workflowId, ["workflow_cancelled"]);
    expect(response.status).toBe(201);
    const created = await response.json();
    expect(created).toMatchObject({ workflowId, notifyOn: ["workflow_cancelled"] });
    expect(JSON.parse(storedEvents(created.configId)!.notify_on)).toEqual(["workflow_cancelled"]);

    const reloaded = await request(workflowId);
    expect(reloaded.status).toBe(200);
    expect(await reloaded.json()).toEqual([created]);
    expect(await new HttpCallbackConfigRepository(db).findByConfigId(created.configId))
      .toMatchObject({ workflow_id: workflowId, notify_on: '["workflow_cancelled"]' });
  });

  it("keeps cancellation and failure as independent events in a mixed subscription", async () => {
    const notifyOn = ["workflow_failed", "workflow_cancelled"];
    const response = await create(WORKFLOW_ID, notifyOn);
    expect(response.status).toBe(201);
    const created = await response.json();
    expect(created.notifyOn).toEqual(notifyOn);
    expect(JSON.parse(storedEvents(created.configId)!.notify_on)).toEqual(notifyOn);
    expect(await (await request(WORKFLOW_ID)).json()).toEqual([created]);
  });

  it("preserves a legacy seven-event configuration through create, update and reload", async () => {
    const response = await create(WORKFLOW_ID, LEGACY_EVENTS);
    expect(response.status).toBe(201);
    const created = await response.json();
    expect(created.notifyOn).toEqual(LEGACY_EVENTS);
    expect(await (await request(WORKFLOW_ID)).json()).toEqual([created]);

    const updated = await request(WORKFLOW_ID, {
      method: "PUT", body: JSON.stringify({ name: "Updated legacy callback", notifyOn: LEGACY_EVENTS }),
    }, created.configId);
    expect(updated.status).toBe(200);
    expect((await updated.json()).notifyOn).toEqual(LEGACY_EVENTS);
    const reloaded = await request(WORKFLOW_ID);
    expect(reloaded.status).toBe(200);
    expect(await reloaded.json()).toEqual([expect.objectContaining({
      name: "Updated legacy callback", notifyOn: LEGACY_EVENTS,
    })]);
    expect(JSON.parse(storedEvents(created.configId)!.notify_on)).toEqual(LEGACY_EVENTS);
  });

  it.each([
    { notifyOn: ["workflow_canceled"], invalid: "workflow_canceled" },
    { notifyOn: ["unknown_event"], invalid: "unknown_event" },
    { notifyOn: ["workflow_cancelled", "unknown_event"], invalid: "unknown_event" },
  ])("rejects unknown event values without saving: $notifyOn", async ({ notifyOn, invalid }) => {
    const response = await create(WORKFLOW_ID, notifyOn);
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ error: "Bad Request", message: `Invalid notifyOn events: ${invalid}` });
    expect(raw.prepare("SELECT COUNT(*) AS count FROM http_callback_configs").get()).toEqual({ count: 0 });
    expect(await (await request(WORKFLOW_ID)).json()).toEqual([]);
  });

  it("still rejects an empty subscription without saving", async () => {
    const response = await create(WORKFLOW_ID, []);
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({
      error: "Bad Request", message: "name, url, and notifyOn (non-empty array) are required",
    });
    expect(await (await request(WORKFLOW_ID)).json()).toEqual([]);
  });
});
