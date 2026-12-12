// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import express from "express";
import { once } from "node:events";
import type { Server } from "node:http";
import Database from "better-sqlite3";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { adminAuthMiddleware } from "@avernet/clawweb-shared/server/middleware/admin-auth";
import { AdminUserRepository, type AdminRole } from "@avernet/clawweb-shared/server/repositories/admin-user-repository";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { WorkflowSpecRepository } from "../../repositories/workflow-spec-repository.js";
import { createWorkflowsRouter } from "../workflows.js";

const WORKFLOW_ID = "admin-access-regression";
const ADMIN = "roster-admin";
const VIEWER = "workflow-viewer";
const EDITOR = "workflow-editor";
const RECIPIENT_GRANT = {
  botId: "managed-bot",
  botOwnerId: "permission-recipient",
  canView: 1,
  canExecute: 0,
  canEdit: 0,
};
const cleanup: Array<() => Promise<void>> = [];

afterEach(async () => {
  try {
    for (const close of cleanup.splice(0).reverse()) await close();
  } finally {
    vi.restoreAllMocks();
  }
});

async function start() {
  const raw = new Database(":memory:");
  const db = new SqliteDatabase(raw);
  let server: Server | undefined;
  // Register before setup so a failed seed or listen still closes the database.
  cleanup.push(async () => {
    try {
      if (server) {
        const listeningServer = server;
        listeningServer.closeAllConnections();
        await new Promise<void>((resolve, reject) => {
          listeningServer.close(error => error ? reject(error) : resolve());
        });
      }
    } finally {
      await db.close();
    }
  });
  raw.exec(`
    CREATE TABLE clawweb_admin_users (
      id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, role TEXT NOT NULL,
      source TEXT NOT NULL, enabled INTEGER NOT NULL, created_by TEXT,
      gmt_create INTEGER NOT NULL, gmt_modified INTEGER NOT NULL,
      UNIQUE (user_id, role)
    );
    CREATE TABLE bot_workflow_permissions (
      id INTEGER PRIMARY KEY, bot_id TEXT, bot_owner_id TEXT NOT NULL,
      workflow_id TEXT NOT NULL, env TEXT NOT NULL,
      can_view INTEGER NOT NULL, can_execute INTEGER NOT NULL, can_edit INTEGER NOT NULL,
      gmt_create INTEGER NOT NULL, gmt_modified INTEGER NOT NULL
    );
    CREATE TABLE workflow_specs (
      id INTEGER PRIMARY KEY, workflow_id TEXT NOT NULL UNIQUE, pack_id TEXT,
      spec_json TEXT NOT NULL, title TEXT NOT NULL, version INTEGER, owner_id TEXT,
      gmt_create INTEGER NOT NULL, gmt_modified INTEGER NOT NULL
    );
  `);
  const admins = new AdminUserRepository(db);
  const grantRole = (actor: string, role: AdminRole) => db.exec(
    `INSERT INTO clawweb_admin_users
      (user_id, role, source, enabled, created_by, gmt_create, gmt_modified)
     VALUES (?, ?, 'test', 1, NULL, ?, ?)`,
    [actor, role, db.dialect.now(), db.dialect.now()],
  );
  await grantRole(ADMIN, "admin");

  const permissions = new BotWorkflowPermissionRepository(db);
  await permissions.upsert({
    workflow_id: WORKFLOW_ID, bot_id: null, bot_owner_id: VIEWER,
    can_view: 1, can_execute: 0, can_edit: 0,
  });
  const editorGrant = await permissions.upsert({
    workflow_id: WORKFLOW_ID, bot_id: null, bot_owner_id: EDITOR,
    can_view: 1, can_execute: 1, can_edit: 1,
  });
  const specs = new WorkflowSpecRepository(db);
  await specs.upsert(WORKFLOW_ID, null, JSON.stringify({
    id: WORKFLOW_ID, version: "1", title: "Admin access regression", nodes: [
      { id: "step", title: "Step", executor: { type: "shell", command: "echo test" } },
    ],
  }), EDITOR);

  const app = express();
  app.use(express.json());
  app.use(adminAuthMiddleware({
    // Only the real database roster can grant a role in this fixture.
    config: {
      admins: new Set(), logAdmins: new Set(), benchAdmins: new Set(),
      clawEvolveAdmins: new Set(), clawInsightAdmins: new Set(),
    },
    repository: admins,
  }));
  app.use("/api/workflows", createWorkflowsRouter(specs, null, permissions, null, null));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("server did not bind");
  const request = (path: string, actor: string, init: RequestInit = {}) => {
    const headers = new Headers(init.headers);
    headers.set("X-User-Id", actor);
    headers.set("Content-Type", "application/json");
    return fetch(`http://127.0.0.1:${address.port}/api/workflows/${WORKFLOW_ID}${path}`, {
      ...init, headers,
    });
  };
  return { request, db, admins, grantRole, permissions, editorGrant };
}

// These are call-through spies: authorization still uses the real SQLite ACL.
function observeAcl(permissions: BotWorkflowPermissionRepository) {
  return {
    view: vi.spyOn(permissions, "getViewByIdsForOwner"),
    edit: vi.spyOn(permissions, "hasEditPermission"),
  };
}

function expectAclBypassed(acl: ReturnType<typeof observeAcl>) {
  expect(acl.view).not.toHaveBeenCalled();
  expect(acl.edit).not.toHaveBeenCalled();
}

describe("workflow admin HTTP access", () => {
  it("reports view and edit access for a roster admin with no workflow ACL grant", async () => {
    const { request, admins, permissions } = await start();
    expect(await admins.hasRole([ADMIN], "admin")).toBe(true);
    expect(await permissions.hasEditPermission(WORKFLOW_ID, ADMIN)).toBe(false);
    const view = await permissions.getViewByIdsForOwner(ADMIN);
    expect(view?.viewableIds.has(WORKFLOW_ID)).toBe(false);
    const acl = observeAcl(permissions);

    const response = await request("/access", ADMIN);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({
      workflowId: WORKFLOW_ID, canView: true, canEdit: true, canExecute: false, canDeploy: false,
    });
    expect(acl.view).not.toHaveBeenCalled();
    // Settings bypass the ACL, but the separate deployment capability still checks the real edit grant.
    expect(acl.edit).toHaveBeenCalledExactlyOnceWith(WORKFLOW_ID, ADMIN);
    expect((await permissions.findByWorkflowId(WORKFLOW_ID)).map(row => row.bot_owner_id).sort())
      .toEqual([EDITOR, VIEWER].sort());
  });

  it("allows a roster admin to read permission settings without a separate edit grant", async () => {
    const { request, permissions } = await start();
    const acl = observeAcl(permissions);

    const response = await request("/bot-permissions", ADMIN);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual(expect.arrayContaining([
      expect.objectContaining({ botId: null, botOwnerId: VIEWER, canView: 1, canEdit: 0 }),
      expect.objectContaining({ botId: null, botOwnerId: EDITOR, canView: 1, canEdit: 1 }),
    ]));
    expectAclBypassed(acl);
  });

  it("lets a roster admin grant and revoke permission without acquiring a workflow grant", async () => {
    const { request, permissions } = await start();
    const acl = observeAcl(permissions);

    const saved = await request("/bot-permissions", ADMIN, {
      method: "PUT", body: JSON.stringify(RECIPIENT_GRANT),
    });
    expect(saved.status).toBe(200);
    expect(await saved.json()).toEqual({ ok: true });
    const rows = await permissions.findByWorkflowId(WORKFLOW_ID);
    const granted = rows.find(row => row.bot_owner_id === RECIPIENT_GRANT.botOwnerId);
    expect(granted).toMatchObject({
      workflow_id: WORKFLOW_ID, bot_id: RECIPIENT_GRANT.botId,
      can_view: 1, can_execute: 0, can_edit: 0,
    });
    expect(rows.some(row => row.bot_owner_id === ADMIN)).toBe(false);

    const deleted = await request(`/bot-permissions?permissionId=${granted.id}`, ADMIN, { method: "DELETE" });
    expect(deleted.status).toBe(200);
    expect(await deleted.json()).toEqual({ ok: true });
    expect((await permissions.findByWorkflowId(WORKFLOW_ID)).map(row => row.bot_owner_id).sort())
      .toEqual([EDITOR, VIEWER].sort());
    expectAclBypassed(acl);
  });

  it("keeps an ordinary viewer read-only and rejects permission management without writes", async () => {
    const { request, permissions, editorGrant } = await start();
    const before = await permissions.findByWorkflowId(WORKFLOW_ID);
    const acl = observeAcl(permissions);
    const upsert = vi.spyOn(permissions, "upsert");
    const deleteById = vi.spyOn(permissions, "deleteById");

    const access = await request("/access", VIEWER);
    expect(access.status).toBe(200);
    expect(await access.json()).toEqual({
      workflowId: WORKFLOW_ID, canView: true, canEdit: false, canExecute: false, canDeploy: false,
    });
    const read = await request("/bot-permissions", VIEWER);
    expect(read.status).toBe(403);
    expect(await read.json()).toMatchObject({ error: "Forbidden" });
    const saved = await request("/bot-permissions", VIEWER, {
      method: "PUT", body: JSON.stringify(RECIPIENT_GRANT),
    });
    expect(saved.status).toBe(403);
    const deleted = await request(`/bot-permissions?permissionId=${editorGrant.id}`, VIEWER, { method: "DELETE" });
    expect(deleted.status).toBe(403);

    expect(acl.view).toHaveBeenCalledWith(VIEWER);
    expect(acl.edit).toHaveBeenCalledWith(WORKFLOW_ID, VIEWER);
    expect(upsert).not.toHaveBeenCalled();
    expect(deleteById).not.toHaveBeenCalled();
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toEqual(before);
  });

  it("allows an ordinary workflow editor to manage permissions through the real ACL", async () => {
    const { request, admins, permissions } = await start();
    expect(await admins.hasRole([EDITOR], "admin")).toBe(false);
    const acl = observeAcl(permissions);

    const access = await request("/access", EDITOR);
    expect(access.status).toBe(200);
    expect(await access.json()).toEqual({
      workflowId: WORKFLOW_ID, canView: true, canEdit: true, canExecute: true, canDeploy: true,
    });
    const read = await request("/bot-permissions", EDITOR);
    expect(read.status).toBe(200);
    expect(await read.json()).toHaveLength(2);
    const saved = await request("/bot-permissions", EDITOR, {
      method: "PUT", body: JSON.stringify(RECIPIENT_GRANT),
    });
    expect(saved.status).toBe(200);
    expect(await saved.json()).toEqual({ ok: true });
    const granted = (await permissions.findByWorkflowId(WORKFLOW_ID))
      .find(row => row.bot_owner_id === RECIPIENT_GRANT.botOwnerId);
    expect(granted).toMatchObject({ bot_id: RECIPIENT_GRANT.botId, can_view: 1, can_edit: 0 });
    const deleted = await request(`/bot-permissions?permissionId=${granted.id}`, EDITOR, { method: "DELETE" });
    expect(deleted.status).toBe(200);
    expect(await deleted.json()).toEqual({ ok: true });
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toHaveLength(2);
    expect(acl.view).toHaveBeenCalledWith(EDITOR);
    expect(acl.edit).toHaveBeenCalledWith(WORKFLOW_ID, EDITOR);
  });

  it.each([
    "log_admin", "bench_admin", "claw_evolve_admin", "claw_insight_admin",
  ] as const)("does not give workflow admin access to a %s alone", async role => {
    const { request, admins, grantRole, permissions, editorGrant } = await start();
    const actor = "scoped-admin";
    await grantRole(actor, role);
    expect(await admins.hasRole([actor], role)).toBe(true);
    expect(await admins.hasRole([actor], "admin")).toBe(false);
    const before = await permissions.findByWorkflowId(WORKFLOW_ID);
    const acl = observeAcl(permissions);

    const access = await request("/access", actor);
    expect(access.status).toBe(200);
    expect(await access.json()).toEqual({
      workflowId: WORKFLOW_ID, canView: false, canEdit: false, canExecute: false, canDeploy: false,
    });
    expect((await request("/bot-permissions", actor)).status).toBe(403);
    expect((await request("/bot-permissions", actor, {
      method: "PUT", body: JSON.stringify(RECIPIENT_GRANT),
    })).status).toBe(403);
    expect((await request(`/bot-permissions?permissionId=${editorGrant.id}`, actor, { method: "DELETE" })).status)
      .toBe(403);
    expect(acl.view).toHaveBeenCalledWith(actor);
    expect(acl.edit).toHaveBeenCalledWith(WORKFLOW_ID, actor);
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toEqual(before);
  });

  it("removes the admin bypass on the next request after the roster role is disabled", async () => {
    const { request, db, permissions } = await start();
    expect(await (await request("/access", ADMIN)).json())
      .toEqual({
        workflowId: WORKFLOW_ID, canView: true, canEdit: true, canExecute: false, canDeploy: false,
      });
    await db.exec("UPDATE clawweb_admin_users SET enabled = 0 WHERE user_id = ? AND role = ?", [ADMIN, "admin"]);
    const acl = observeAcl(permissions);

    const access = await request("/access", ADMIN);
    expect(access.status).toBe(200);
    expect(await access.json()).toEqual({
      workflowId: WORKFLOW_ID, canView: false, canEdit: false, canExecute: false, canDeploy: false,
    });
    expect((await request("/bot-permissions", ADMIN)).status).toBe(403);
    expect((await request("/bot-permissions", ADMIN, {
      method: "PUT", body: JSON.stringify(RECIPIENT_GRANT),
    })).status).toBe(403);
    expect(acl.view).toHaveBeenCalledWith(ADMIN);
    expect(acl.edit).toHaveBeenCalledWith(WORKFLOW_ID, ADMIN);
    expect(await permissions.findByWorkflowId(WORKFLOW_ID)).toHaveLength(2);
  });
});
