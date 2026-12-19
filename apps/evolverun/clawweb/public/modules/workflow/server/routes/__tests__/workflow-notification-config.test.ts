// @vitest-environment node
import { once } from "node:events";
import type { Server } from "node:http";
import Database from "better-sqlite3";
import express from "express";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { migrations } from "@avernet/clawweb-shared/server/schema";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { WorkflowNotificationConfigRepository } from "../../repositories/workflow-notification-config-repository.js";
import { createWorkflowsRouter } from "../workflows.js";

const WORKFLOW_ID = "notification-workflow";
const actor = "notification-editor";
const initialSecret = "fixture-notification-signing-value";
const initial = {
  robotCode: "robot-fixture",
  onFailureUsers: [{ userId: "user-fixture" }],
  onFailureGroups: [{ openConversationId: "group-fixture" }],
  onFailureMessageTitle: "A fixture title",
  onFailureMessageIncludeRunLink: false,
};
let server: Server;
let raw: Database.Database;
let db: SqliteDatabase;
let notifications: WorkflowNotificationConfigRepository;
let permissions: BotWorkflowPermissionRepository;
let baseUrl: string;

beforeEach(async () => {
  raw = new Database(":memory:");
  db = new SqliteDatabase(raw);
  const schema = migrations.find(migration => migration.version === 33);
  if (!schema) throw new Error("Notification config schema migration is missing");
  for (const sql of schema.sql) raw.exec(sql);
  // These columns are part of the deployed settings repository schema, not migration 33.
  raw.exec(`ALTER TABLE workflow_notification_configs ADD COLUMN notify_on TEXT;
    ALTER TABLE workflow_notification_configs ADD COLUMN event_options TEXT;
    CREATE TABLE bot_workflow_permissions (
      id INTEGER PRIMARY KEY, bot_id TEXT, bot_owner_id TEXT NOT NULL,
      workflow_id TEXT NOT NULL, env TEXT NOT NULL,
      can_view INTEGER NOT NULL, can_execute INTEGER NOT NULL, can_edit INTEGER NOT NULL,
      gmt_create INTEGER NOT NULL, gmt_modified INTEGER NOT NULL
    )`);
  permissions = new BotWorkflowPermissionRepository(db);
  await grant(WORKFLOW_ID, actor, null, 1);
  notifications = new WorkflowNotificationConfigRepository(db);
  const app = express();
  app.use(express.json());
  app.use("/api/workflows", createWorkflowsRouter(null, null, permissions, notifications, null));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Notification test server did not bind");
  baseUrl = `http://127.0.0.1:${address.port}/api/workflows/${WORKFLOW_ID}`;
});

afterEach(async () => {
  try {
    if (server?.listening) await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  } finally {
    if (db) await db.close();
  }
});

function grant(workflowId: string, ownerId: string, botId: string | null = null, canEdit = 0) {
  return permissions.upsert({
    workflow_id: workflowId, bot_id: botId, bot_owner_id: ownerId, can_view: 1, can_edit: canEdit, can_execute: 0,
  });
}
function request(path: string, method = "GET", body?: unknown, userId = actor) {
  return fetch(`${baseUrl}/${path}`, {
    method, body: body === undefined ? undefined : JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-User-Id": userId },
  });
}
const notificationPath = "notification-config";
const managementPath = `${notificationPath}?projection=management`;

describe("workflow DingTalk notification settings", () => {
  it("redacts secrets for management while keeping legacy read and update behavior", async () => {
    expect(await (await request(managementPath)).json()).toBeNull();
    const create = await request(notificationPath, "PUT", { ...initial, appSecret: initialSecret });
    expect(create.status).toBe(200);
    expect(await create.json()).toEqual({ ok: true });
    const get = await request(managementPath);
    expect(get.headers.get("Cache-Control")).toBe("no-store");
    const body = await get.json();
    expect(body).toMatchObject({ workflowId: WORKFLOW_ID, ...initial, hasSecret: true, notifyOn: null });
    expect(body).not.toHaveProperty("appSecret");
    expect(JSON.stringify(body)).not.toContain(initialSecret);
    const legacy = await (await request(notificationPath)).json();
    expect(legacy).toMatchObject({ appSecret: initialSecret, notifyOn: [] });

    const save = await request(notificationPath, "PUT", { ...initial, onFailureMessageTitle: "Updated", notifyOn: [] });
    expect(save.status).toBe(200);
    expect(await notifications.findByWorkflowId(WORKFLOW_ID)).toMatchObject({
      app_secret: initialSecret, notify_on: "[]", on_failure_message_title: "Updated",
    });
    expect(await (await request(managementPath)).json()).toMatchObject({ notifyOn: [], hasSecret: true });

    const rotate = await request(notificationPath, "PUT", { ...initial, appSecret: "placeholder" });
    expect(rotate.status).toBe(200);
    expect(await notifications.findByWorkflowId(WORKFLOW_ID)).toMatchObject({ app_secret: "placeholder", notify_on: null });
  });

  it("rejects an omitted initial secret and never overwrites an existing one with a mask", async () => {
    const missing = await request(notificationPath, "PUT", initial);
    expect(missing.status).toBe(400);
    expect((await missing.json()).message).toContain("appSecret is required");
    expect(await notifications.findByWorkflowId(WORKFLOW_ID)).toBeNull();
    await request(notificationPath, "PUT", { ...initial, appSecret: initialSecret });
    for (const appSecret of ["****alue", "REDACTED", "", null]) {
      const invalid = await request(notificationPath, "PUT", { ...initial, robotCode: "not-saved", appSecret });
      expect(invalid.status).toBe(400);
    }
    expect(await notifications.findByWorkflowId(WORKFLOW_ID)).toMatchObject({ app_secret: initialSecret, robot_code: initial.robotCode });
  });

  it("exposes no raw persistence error in responses or logs", async () => {
    const errorLog = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      raw.exec(`CREATE TRIGGER fail_notification_insert BEFORE INSERT ON workflow_notification_configs
        BEGIN SELECT RAISE(ABORT, 'PRIVATE-SQL-DETAIL'); END`);
      const write = await request(notificationPath, "PUT", { ...initial, appSecret: initialSecret });
      expect(write.status).toBe(500);
      expect(await write.json()).toEqual({ error: "Internal Server Error", message: "Internal error" });
      raw.exec("DROP TABLE workflow_notification_configs");
      const read = await request(managementPath);
      expect(read.status).toBe(500);
      expect(await read.json()).toEqual({ error: "Internal Server Error", message: "Internal error" });
      expect(errorLog.mock.calls).toEqual([
        ["[workflows] PUT notification-config failed:", "NOTIFICATION_CONFIG_REQUEST_FAILED"],
        ["[workflows] GET notification-config failed:", "NOTIFICATION_CONFIG_REQUEST_FAILED"],
      ]);
    } finally {
      errorLog.mockRestore();
    }
  });

  it("applies the workflow edit check equally to the legacy and management reads", async () => {
    await grant(WORKFLOW_ID, "viewer");
    for (const path of [notificationPath, managementPath]) {
      expect((await request(path, "GET", undefined, "viewer")).status).toBe(403);
    }
  });
});

describe("workflow permission writes", () => {
  it("requires numeric flags and persists the TeamClaw wire payload", async () => {
    const target = { botOwnerId: "grantee", botId: "one-bot" };
    const invalid = await request("bot-permissions", "PUT", { ...target, canView: true, canExecute: false, canEdit: true });
    expect(invalid.status).toBe(400);
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).not.toContainEqual(expect.objectContaining({ bot_owner_id: "grantee" }));

    const valid = await request("bot-permissions", "PUT", { ...target, canView: 1, canExecute: 0, canEdit: 1 });
    expect(valid.status).toBe(200);
    expect(await valid.json()).toEqual({ ok: true });
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toContainEqual(expect.objectContaining({
      bot_owner_id: "grantee", bot_id: "one-bot", can_view: 1, can_execute: 0, can_edit: 1,
    }));
  });

  it("uses exact workflow and permission ID, not same-owner or cross-workflow rows", async () => {
    await grant(WORKFLOW_ID, "grantee");
    await grant(WORKFLOW_ID, "grantee", "one-bot");
    const foreignGrant = await grant("other-workflow", "grantee", "one-bot");
    const foreignDelete = await request(`bot-permissions?permissionId=${foreignGrant.id}`, "DELETE");
    expect(foreignDelete.status).toBe(404);
    const botGrant = (await permissions.findByWorkflowId(WORKFLOW_ID)).find(row => row.bot_id === "one-bot")!;
    const deleteBot = await request(`bot-permissions?permissionId=${botGrant.id}`, "DELETE");
    expect(deleteBot.status).toBe(200);
    expect(await permissions.findByWorkflowId("other-workflow")).toEqual([foreignGrant]);
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toContainEqual(expect.objectContaining({
      bot_owner_id: "grantee", bot_id: null,
    }));
  });

  it("does not delete either row when the ID and owner or Bot disagree", async () => {
    const ownerGrant = await grant(WORKFLOW_ID, "grantee");
    const botGrant = await grant(WORKFLOW_ID, "grantee", "one-bot");
    const otherOwnerGrant = await grant(WORKFLOW_ID, "other-owner", "one-bot");
    for (const tuple of ["botOwnerId=grantee&botId=", "botOwnerId=other-owner&botId=one-bot"]) {
      const result = await request(`bot-permissions?permissionId=${botGrant.id}&${tuple}`, "DELETE");
      expect(result.status).toBe(404);
    }
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toEqual(expect.arrayContaining([ownerGrant, botGrant, otherOwnerGrant]));
  });

  it("rejects incomplete or repeated selectors rather than falling back to ID-only deletion", async () => {
    const { id } = await grant(WORKFLOW_ID, "grantee", "one-bot");
    for (const selectors of [
      `permissionId=${id}&botOwnerId=grantee`,
      `permissionId=${id}&botId=one-bot`,
      `permissionId=${id}&permissionId=${id}`,
      `permissionId=${id}&botOwnerId=grantee&botId=one-bot&botId=another-bot`,
    ]) {
      expect((await request(`bot-permissions?${selectors}`, "DELETE")).status).toBe(400);
    }
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toContainEqual(expect.objectContaining({ id }));
  });

  it("accepts matching combined selectors including an explicit empty Bot for owner-level grants", async () => {
    const ownerGrant = await grant(WORKFLOW_ID, "grantee");
    const botGrant = await grant(WORKFLOW_ID, "grantee", "one-bot");
    const result = await request(`bot-permissions?permissionId=${ownerGrant.id}&botOwnerId=grantee&botId=`, "DELETE");
    expect(result.status).toBe(200);
    expect(await result.json()).toEqual({ ok: true });
    const remaining = await permissions.findByWorkflowId(WORKFLOW_ID);
    expect(remaining).not.toContainEqual(expect.objectContaining({ id: ownerGrant.id }));
    expect(remaining).toContainEqual(botGrant);

    expect((await request("bot-permissions?botOwnerId=grantee&botId=one-bot", "DELETE")).status).toBe(200);
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).not.toContainEqual(botGrant);
  });
});
