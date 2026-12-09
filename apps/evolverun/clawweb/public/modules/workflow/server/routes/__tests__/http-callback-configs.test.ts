// @vitest-environment node
import { once } from "node:events";
import type { Server } from "node:http";
import Database from "better-sqlite3";
import express from "express";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { migrations } from "@avernet/clawweb-shared/server/schema";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { HttpCallbackConfigRepository } from "../../repositories/http-callback-config-repository.js";
import { createWorkflowsRouter } from "../workflows.js";

const WORKFLOW_ID = "callback-route-workflow";
const OTHER_WORKFLOW_ID = "different-workflow";
const CALLBACK_URL = "https://receiver.example.test/hook";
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

function request(workflowId: string, init: RequestInit = {}, configId?: string, projection = "") {
  const suffix = configId ? `/${encodeURIComponent(configId)}` : "";
  return fetch(`${baseUrl}/${encodeURIComponent(workflowId)}/callback-configs${suffix}${projection}`, {
    ...init,
    headers: {
      "Content-Type": "application/json", "X-User-Id": "callback-editor",
      ...(workflowId === "__platform__" ? { "X-Test-Admin": "true" } : {}),
      ...init.headers,
    },
  });
}

function create(workflowId: string, notifyOn: string[], config: Record<string, unknown> = {}, headers?: Record<string, string>) {
  return request(workflowId, {
    method: "POST", headers,
    body: JSON.stringify({ name: "Route callback", url: CALLBACK_URL, notifyOn, ...config }),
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
    expect(await new HttpCallbackConfigRepository(db).findByConfigId(created.configId, workflowId))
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


describe("HTTP callback settings defensive writes", () => {
  it("scopes both route and repository writes to the requested workflow", async () => {
    const repo = new HttpCallbackConfigRepository(db);
    const cfg = await repo.insert({
      configId: "other-config", workflowId: OTHER_WORKFLOW_ID, name: "Other workflow",
      url: CALLBACK_URL, notifyOn: LEGACY_EVENTS, secret: "",
    });
    expect(await repo.update(cfg.config_id, WORKFLOW_ID, { name: "Wrong scope" })).toBeNull();
    expect(await repo.deleteByConfigId(cfg.config_id, WORKFLOW_ID)).toBe(false);

    const put = await request(WORKFLOW_ID, { method: "PUT", body: JSON.stringify({ name: "Wrong scope" }) }, cfg.config_id);
    const remove = await request(WORKFLOW_ID, { method: "DELETE" }, cfg.config_id);
    for (const response of [put, remove]) {
      expect(response.status).toBe(404);
      expect(await response.json()).toEqual({ error: "Not Found", message: "Callback config not found" });
    }
    expect(await repo.findByConfigId(cfg.config_id, OTHER_WORKFLOW_ID)).toEqual(cfg);
  });

  it.each([
    ["file:///tmp/fixture", "absolute HTTP(S)"],
    ["receiver.example.test/hook", "absolute HTTP(S)"],
    ["https:///receiver.example.test/hook", "absolute HTTP(S)"],
    ["https://bad host.test/hook", "absolute HTTP(S)"],
    ["https://@receiver.example.test/hook", "username or password"],
    ["https://test-user:test-password@receiver.example.test/hook", "username or password"],
    ["https://receiver.example.test/hook#fragment", "fragment"],
  ])("rejects %s at both write boundaries without persisting it", async (url, message) => {
    const initial = await (await create(WORKFLOW_ID, LEGACY_EVENTS)).json();
    const post = await create(WORKFLOW_ID, LEGACY_EVENTS, { url });
    const put = await request(WORKFLOW_ID, { method: "PUT", body: JSON.stringify({ url, name: "not saved" }) }, initial.configId);
    for (const response of [post, put]) {
      expect(response.status).toBe(400);
      expect((await response.json()).message).toContain(message);
    }
    expect(await (await request(WORKFLOW_ID)).json()).toEqual([initial]);
  });

  it.each([
    [{ timeoutMs: 999 }, "timeoutMs"],
    [{ maxRetries: 11 }, "maxRetries"],
    [{ retryDelayMs: 100.5 }, "retryDelayMs"],
    [{ retryDelayMs: 2147483648 }, "retryDelayMs"],
    [{ enabled: "false" }, "enabled"],
    [{ notifyOn: ["workflow_canceled"] }, "notifyOn"],
  ])("uses the same validation for create and patch (%j)", async (body, field) => {
    const initial = await (await create(WORKFLOW_ID, LEGACY_EVENTS)).json();
    const post = await create(WORKFLOW_ID, LEGACY_EVENTS, body);
    const put = await request(WORKFLOW_ID, { method: "PUT", body: JSON.stringify(body) }, initial.configId);
    for (const response of [post, put]) {
      expect(response.status).toBe(400);
      expect((await response.json()).message).toContain(field);
    }
    expect(await (await request(WORKFLOW_ID)).json()).toEqual([initial]);
  });

  it("does not save legacy callback masks and accurately projects nullable secrets and URLs", async () => {
    const signingValue = "fixture-signing-value";
    const headers = { "X-Workflow-Management-CSRF": "1" };
    const created = await create(WORKFLOW_ID, ["node_rejected", "workflow_cancelled"], {
      url: "http://receiver.example.test/private-route?opaque=fixture-value",
      secret: signingValue, timeoutMs: 1000, maxRetries: 0, retryDelayMs: 100,
    }, headers);
    expect(created.status).toBe(201);
    const projection = await created.json();
    expect(projection).toMatchObject({ workflowId: WORKFLOW_ID, url: "http://receiver.example.test", hasSecret: true, maxRetries: 0 });
    expect(projection).not.toHaveProperty("secret");
    const { configId } = projection;
    const legacy = (await (await request(WORKFLOW_ID)).json())[0];
    expect(legacy.secret).toBe("****alue");
    const put = await request(WORKFLOW_ID, {
      method: "PUT", headers, body: JSON.stringify({ name: "Edited by ClawWeb", secret: legacy.secret }),
    }, configId);
    expect(put.status).toBe(200);
    expect(await put.json()).toMatchObject({ workflowId: WORKFLOW_ID, configId, hasSecret: true });
    const repo = new HttpCallbackConfigRepository(db);
    expect(await repo.findByConfigId(configId, WORKFLOW_ID)).toMatchObject({ secret: signingValue });
    const maskedPost = await create(WORKFLOW_ID, LEGACY_EVENTS, { secret: legacy.secret });
    expect(maskedPost.status).toBe(400);

    // Older records can contain credentials and a nullable signing secret.
    raw.prepare("UPDATE http_callback_configs SET secret = NULL, url = ? WHERE config_id = ?")
      .run("https://fixture:private@receiver.example.test/legacy?key=sensitive#fragment", configId);
    expect(await (await request(WORKFLOW_ID)).json()).toMatchObject([{ secret: "" }]);
    const reloaded = await request(WORKFLOW_ID, {}, undefined, "?projection=management");
    const [callback] = await reloaded.json();
    expect(callback).toMatchObject({ configId, url: "https://receiver.example.test", hasSecret: false });
    expect(callback).not.toHaveProperty("secret");
    expect((await request(WORKFLOW_ID, { method: "DELETE" }, configId)).status).toBe(200);
    expect(await repo.findByConfigId(configId, WORKFLOW_ID)).toBeNull();
  });

  it("does not return a successful update receipt if the DB write affected no row", async () => {
    const initial = await (await create(WORKFLOW_ID, LEGACY_EVENTS)).json();
    raw.exec(`CREATE TRIGGER ignore_callback_update BEFORE UPDATE ON http_callback_configs
      BEGIN SELECT RAISE(IGNORE); END`);
    const update = await request(WORKFLOW_ID, {
      method: "PUT", body: JSON.stringify({ name: "not saved" }),
    }, initial.configId);
    expect(update.status).toBe(404);
    expect(await (await request(WORKFLOW_ID)).json()).toEqual([initial]);
  });

  it("redacts persistence errors from both API responses and diagnostic logging", async () => {
    const errorLog = vi.spyOn(console, "error").mockImplementation(() => {});
    const privateMessage = "PRIVATE-SQL-DETAIL";
    try {
      raw.exec(`CREATE TRIGGER fail_callback_insert BEFORE INSERT ON http_callback_configs
        BEGIN SELECT RAISE(ABORT, '${privateMessage}'); END`);
      const write = await create(WORKFLOW_ID, LEGACY_EVENTS, { secret: "dummy" });
      expect(write.status).toBe(500);
      expect(await write.json()).toEqual({ error: "Internal Server Error", message: "Internal error" });
      raw.exec("DROP TABLE http_callback_configs");
      const read = await request(WORKFLOW_ID);
      expect(read.status).toBe(500);
      expect(await read.json()).toEqual({ error: "Internal Server Error", message: "Internal error" });
      expect(errorLog.mock.calls).toEqual([
        ["[workflows] POST callback-configs failed:", "CALLBACK_CONFIG_REQUEST_FAILED"],
        ["[workflows] GET callback-configs failed:", "CALLBACK_CONFIG_REQUEST_FAILED"],
      ]);
    } finally {
      errorLog.mockRestore();
    }
  });
});
